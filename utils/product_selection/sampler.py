"""选品雷达 B2：采样器——单关键词翻页采样 + 7 天上新页 + 可选详情（默认关）。

风控职责划分（见任务书 §5 B1/B2）：
- fetch_search_page / fetch_detail_page 只发单次请求，绝不重试、绝不 sleep；
- 本模块先 RequestLimiter.acquire（间隔 + 扫描预算 + 当日预算 + 熔断）再发请求，
  令牌失效时更新 CookieRef 后再走一轮 acquire 重发（重试同样计入预算）；
- risk_ctrl 一出现立刻抛 RiskControlError（scanner 全停剩余请求并熔断 30 分钟）；
- 登录态失效抛 AuthExpiredError（scanner 标记 failed，不熔断）；
- 连续 2 次 HTTP 5xx 视为风控（单次 5xx / 其它非 200 记为普通失败）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, Optional

from loguru import logger

from utils.listing_monitor import _replace_token_cookie, fetch_search_page
from utils.product_selection.limiter import MAX_PAGES_PER_KEYWORD, RequestLimiter, ScanBudget
from utils.product_selection.metrics import compute_keyword_metrics
from utils.product_selection.parser import (
    ItemDetail,
    SearchItem,
    SearchPage,
    parse_detail_response,
    parse_search_response,
)

# 7 天上新页（个人卖家 + 最近 7 天发布）的 searchFilter 片段，实测 numFound 可用
NEW_7D_SEARCH_FILTER = "quickFilter:filterPersonal;publishDays:7;"
# 开详情开关时，每个关键词只取想要数最高的前 5 件（§3.4 规则 7）
DETAIL_TOP_N = 5

DETAIL_API = "mtop.taobao.idle.pc.detail"
DETAIL_URL = f"https://h5api.m.goofish.com/h5/{DETAIL_API}/1.0/"

ScanStage = str  # "search" | "new7d" | "detail"


class RiskControlError(Exception):
    """命中风控标记：调用方必须立即中止整个扫描并熔断该账号。"""


class AuthExpiredError(Exception):
    """登录态失效（含令牌重试后仍失败）：扫描标记 failed，不熔断。"""


class RequestFailedError(Exception):
    """普通请求失败（非风控、非登录态）：由调用方决定跳过还是中止。"""


@dataclass
class CookieRef:
    """账号 Cookie 引用（可变）：令牌刷新后就地更新，供后续请求复用。"""

    cookie_id: str
    cookies_str: str


@dataclass(frozen=True)
class ScanProgress:
    """采样进度快照（scanner 会补全 done/total_keywords 等扫描级字段）。"""

    keyword: str
    keyword_index: int      # 当前第几个关键词（0 起）
    stage: ScanStage
    requests_used: int      # 本次扫描已用请求（搜索 + 详情）
    items_seen: int         # 当前关键词累计样本数


@dataclass
class KeywordSample:
    """单关键词采样结果：样本 + 指标 +（可选）详情。"""

    keyword: str
    items: list[SearchItem]
    metrics: dict
    sampled_at: datetime
    first_page: SearchPage = field(default_factory=SearchPage)
    new7d_num_found: Optional[int] = None
    details: Dict[str, ItemDetail] = field(default_factory=dict)
    error: Optional[str] = None   # 普通失败不中止扫描，记录原因供展示


async def fetch_detail_page(session: Any, cookies_str: str, item_id: str) -> Dict[str, Any]:
    """单次详情请求，返回与 fetch_search_page 同构的字段集（不重试、不 sleep）。"""
    from utils.xianyu_utils import generate_sign
    from utils.listing_monitor import (
        _finalize_fetch_result,
        _mtop_request_params,
        _new_fetch_result,
        _parse_mtop_body,
        _read_mtop_response,
        _split_token,
    )

    cookies_str = cookies_str or ""
    timestamp = str(int(time.time() * 1000))
    data_val = '{"itemId":"' + str(item_id) + '"}'
    sign = generate_sign(timestamp, _split_token(cookies_str), data_val)
    params = _mtop_request_params(DETAIL_API, 'a21ybx.item.0.0', timestamp, sign)
    result = _new_fetch_result()
    try:
        async with session.post(DETAIL_URL, params=params, data={'data': data_val},
                                headers={'cookie': cookies_str}) as response:
            status, new_token, content_type, body = await _read_mtop_response(response)
    except Exception as e:
        result['error'] = f'详情请求异常: {e}'
        return result
    result['http_status'] = status
    result['new_token'] = new_token
    return _finalize_fetch_result(result, _parse_mtop_body(body, content_type), '详情')


def _dedupe_by_id(items: list[SearchItem]) -> list[SearchItem]:
    """按 item_id 去重（保留首次出现；无 id 的样本互不去重）。"""
    seen: set[str] = set()
    unique: list[SearchItem] = []
    for item in items:
        if item.item_id is None or item.item_id not in seen:
            if item.item_id is not None:
                seen.add(item.item_id)
            unique.append(item)
    return unique


class Sampler:
    """单关键词采样：第 1 页 → 第 2/3 页 → 7 天上新页 → 可选详情，全程过限流器。"""

    def __init__(
        self,
        *,
        session: Any,
        limiter: RequestLimiter,
        on_progress: Optional[Callable[[ScanProgress], Awaitable[None]]] = None,
    ) -> None:
        self._session = session
        self._limiter = limiter
        self._on_progress = on_progress
        self._keyword_index = 0
        self._consecutive_5xx = 0

    async def sample_keyword(
        self, cookies_ref: CookieRef, keyword: str, *, fetch_detail: bool, budget: ScanBudget
    ) -> KeywordSample:
        """采样一个关键词；风控/登录态/预算问题以异常抛出，普通失败降级为部分样本。"""
        items: list[SearchItem] = []
        first_page = SearchPage(keyword=keyword, page_number=1)
        error: Optional[str] = None
        try:
            first_page = await self._fetch_search_pages(cookies_ref, keyword, budget, items)
            new7d_num_found = await self._sample_new7d(cookies_ref, keyword, budget)
            details = await self._fetch_details(cookies_ref, items, budget) \
                if fetch_detail else {}
        except RequestFailedError as exc:
            logger.warning(f"[选品雷达] 关键词「{keyword}」采样失败（不中止扫描）: {exc}")
            new7d_num_found, details, error = None, {}, str(exc)

        items = _dedupe_by_id(items)
        sampled_at = datetime.now()
        metrics = compute_keyword_metrics(
            items, first_page=first_page, new7d_num_found=new7d_num_found, sampled_at=sampled_at
        )
        self._keyword_index += 1
        return KeywordSample(
            keyword=keyword, items=items, metrics=metrics, sampled_at=sampled_at,
            first_page=first_page, new7d_num_found=new7d_num_found, details=details, error=error,
        )

    # ==================== 采样子流程 ====================

    async def _fetch_search_pages(
        self, cookies_ref: CookieRef, keyword: str, budget: ScanBudget, items: list[SearchItem]
    ) -> SearchPage:
        """第 1 页 → 记 numFound/价格带 → 第 2、3 页（has_next_page=False 时停）。"""
        first_page = await self._fetch_search(
            cookies_ref, keyword, page_number=1, search_filter="", budget=budget
        )
        items.extend(first_page.items)
        await self._emit_progress(keyword, "search", budget, len(items))
        current = first_page
        for page_number in range(2, MAX_PAGES_PER_KEYWORD + 1):
            if not current.has_next_page:
                break
            current = await self._fetch_search(
                cookies_ref, keyword, page_number=page_number, search_filter="", budget=budget
            )
            items.extend(current.items)
            await self._emit_progress(keyword, "search", budget, len(items))
        return first_page

    async def _sample_new7d(
        self, cookies_ref: CookieRef, keyword: str, budget: ScanBudget
    ) -> Optional[int]:
        """7 天上新页第 1 页，只取 numFound；普通失败 → None（不中止扫描）。

        该页的商品样本不并入 items：它本身就是“只要新品”的筛选结果，
        混入会把 new_listing_ratio（曝光口径）抬高。"""
        try:
            page = await self._fetch_search(
                cookies_ref, keyword, page_number=1, search_filter=NEW_7D_SEARCH_FILTER, budget=budget
            )
        except RequestFailedError as exc:
            logger.info(f"[选品雷达] 关键词「{keyword}」7 天上新页失败，new_ratio_7d 置空: {exc}")
            return None
        await self._emit_progress(keyword, "new7d", budget, 0)
        return page.num_found

    async def _fetch_details(
        self, cookies_ref: CookieRef, items: list[SearchItem], budget: ScanBudget
    ) -> Dict[str, ItemDetail]:
        """对有想要数标签且想要数最高的前 5 件取详情；单件失败只跳过该件。"""
        ranked = sorted(
            (it for it in items if it.want_count is not None and it.item_id),
            key=lambda it: it.want_count or 0,
            reverse=True,
        )[:DETAIL_TOP_N]
        details: Dict[str, ItemDetail] = {}
        for item in ranked:
            try:
                result = await self._request_with_rotation(
                    "detail", cookies_ref, budget,
                    lambda cookie_str, item_id=item.item_id: fetch_detail_page(
                        self._session, cookie_str, item_id
                    ),
                )
            except RequestFailedError as exc:
                logger.info(f"[选品雷达] 商品 {item.item_id} 详情失败，跳过: {exc}")
                continue
            if result['res_json'] is not None:
                details[item.item_id] = parse_detail_response(result['res_json'])
        return details

    # ==================== 请求与风控 ====================

    async def _fetch_search(
        self, cookies_ref: CookieRef, keyword: str, *, page_number: int,
        search_filter: str, budget: ScanBudget,
    ) -> SearchPage:
        result = await self._request_with_rotation(
            "search", cookies_ref, budget,
            lambda cookie_str: fetch_search_page(
                self._session, cookie_str, keyword,
                page_number=page_number, search_filter=search_filter,
            ),
        )
        return parse_search_response(result['res_json'], keyword=keyword, page_number=page_number)

    async def _request_with_rotation(
        self, kind: str, cookies_ref: CookieRef, budget: ScanBudget, send: Callable[[str], Any]
    ) -> Dict[str, Any]:
        """acquire → 单次请求；令牌失效时更新 CookieRef 再 acquire 重发一次（重试计入预算）。"""
        await self._limiter.acquire(kind, cookie_id=cookies_ref.cookie_id, scan_budget=budget)
        result = await send(cookies_ref.cookies_str)
        if result.get('risk_ctrl'):
            raise RiskControlError(result.get('error') or '命中风控标记')
        if result.get('token_expired') and result.get('new_token'):
            # 风控策略：重试同样先过限流器（间隔 + 预算 + 当日计数都照常）
            cookies_ref.cookies_str = _replace_token_cookie(
                cookies_ref.cookies_str, result['new_token']
            )
            logger.info(f"[选品雷达] 账号 {cookies_ref.cookie_id} 令牌已刷新，重发请求")
            await self._limiter.acquire(
                kind, cookie_id=cookies_ref.cookie_id, scan_budget=budget
            )
            result = await send(cookies_ref.cookies_str)
        self._check_result(result)
        return result

    def _check_result(self, result: Dict[str, Any]) -> None:
        """把 fetch 层的字段翻译成异常：风控 / 登录态 / 连续 5xx / 普通失败。"""
        if result.get('risk_ctrl'):
            raise RiskControlError(result.get('error') or '命中风控标记')
        if result.get('auth_failed') or result.get('token_expired'):
            raise AuthExpiredError(
                result.get('error') or '令牌失效且重试后仍未成功，请重新登录该账号'
            )
        status = int(result.get('http_status') or 0)
        if 500 <= status <= 599:
            self._consecutive_5xx += 1
            if self._consecutive_5xx >= 2:
                raise RiskControlError(f'连续 {self._consecutive_5xx} 次 HTTP 5xx，判定为风控')
            raise RequestFailedError(f'HTTP 状态码 {status}')
        self._consecutive_5xx = 0
        if not result.get('success'):
            raise RequestFailedError(result.get('error') or '请求失败')

    async def _emit_progress(
        self, keyword: str, stage: ScanStage, budget: ScanBudget, items_seen: int
    ) -> None:
        if self._on_progress is None:
            return
        await self._on_progress(ScanProgress(
            keyword=keyword, keyword_index=self._keyword_index, stage=stage,
            requests_used=budget.search_used + budget.detail_used, items_seen=items_seen,
        ))
