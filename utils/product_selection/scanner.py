"""选品雷达 B3：扫描编排——FastAPI 进程内后台 asyncio.Task（零新增常驻服务）。

ScanRunner 单例负责：
- start：create_task 起后台扫描，同账号并发返回 False（API 层对应 409）；
- 执行：取账号 Cookie → 建 aiohttp session（浏览器头 + Cookie，照 _run_single_task）
  → 逐关键词采样（风控/登录态/预算异常分别对应 aborted/failed/aborted）；
- 落库：每个关键词完成后写 selection_scan_items，结束写终态与 result 榜单；
- 进度：内存 dict，progress() 供 /progress 端点读取（重启后的 running 由
  fail_stale_running_scans 在 startup 时清理）。
"""
from __future__ import annotations

import asyncio
from typing import Any, Callable, Dict, List, Optional

from loguru import logger

from utils.product_selection.limiter import (
    MAX_DETAIL_REQUESTS_PER_SCAN,
    MAX_SEARCH_REQUESTS_PER_SCAN,
    LimiterExceeded,
    RequestLimiter,
    ScanBudget,
)
from utils.product_selection.sampler import (
    AuthExpiredError,
    CookieRef,
    KeywordSample,
    RiskControlError,
    Sampler,
    ScanProgress,
)
from utils.product_selection.parser import ItemDetail, SearchItem
from utils.product_selection.scoring import score_keywords

# result JSON 里每个关键词最多带的 Top 商品数（前端展开列表也只展示 20 条）
RESULT_TOP_ITEMS = 20


class ScanRunner:
    """单次扫描的编排器（单例 scan_runner）。"""

    def __init__(self) -> None:
        self.limiter = RequestLimiter()
        self._runs: Dict[str, Dict[str, Any]] = {}   # cookie_id -> {scan_id, user_id, task, progress}

    # ==================== 对外接口 ====================

    def start(
        self, *, scan_id: int, user_id: int, cookie_id: str,
        keywords: List[str], fetch_detail: bool,
    ) -> bool:
        """启动后台扫描；该账号已有扫描在跑 → False。"""
        if cookie_id in self._runs:
            return False
        run: Dict[str, Any] = {
            "scan_id": scan_id,
            "user_id": user_id,
            "task": None,
            "progress": {
                "state": "running", "done_keywords": 0, "total_keywords": len(keywords),
                "requests_used": 0, "current_keyword": "",
            },
        }
        self._runs[cookie_id] = run
        run["task"] = asyncio.create_task(self._run(
            run=run, scan_id=scan_id, user_id=user_id, cookie_id=cookie_id,
            keywords=keywords, fetch_detail=fetch_detail,
        ))
        return True

    def progress(self, user_id: int, scan_id: Optional[int] = None) -> Optional[dict]:
        """读取在跑扫描的进度；scan_id 给定时按扫描匹配，否则取该用户最近一条。"""
        matched = [
            run for run in self._runs.values()
            if (scan_id is None or run["scan_id"] == scan_id)
            and (scan_id is not None or run["user_id"] == user_id)
        ]
        if not matched:
            return None
        return dict(matched[-1]["progress"])

    def cookie_running(self, cookie_id: str) -> bool:
        return cookie_id in self._runs

    def scan_running(self, scan_id: int) -> bool:
        return any(run["scan_id"] == scan_id for run in self._runs.values())

    def circuit_remaining_seconds(self, cookie_id: str) -> float:
        """该账号熔断剩余秒数（未熔断为 0）。limiter 只公开 is_tripped（A4 契约），
        剩余秒数读取其内部到期记录。"""
        entry = getattr(self.limiter, "_circuits", {}).get(cookie_id)
        if entry is None:
            return 0.0
        expiry = entry[1]
        remaining = expiry - self.limiter._now()
        return max(remaining, 0.0)

    # ==================== 后台执行 ====================

    async def _run(
        self, *, run: Dict[str, Any], scan_id: int, user_id: int, cookie_id: str,
        keywords: List[str], fetch_detail: bool,
    ) -> None:
        from utils.product_selection import store

        cancelled = False
        try:
            status, result, error = await self._execute(
                run=run, scan_id=scan_id, cookie_id=cookie_id,
                keywords=keywords, fetch_detail=fetch_detail,
            )
        except Exception as exc:  # 兜底：任何意外都不把 running 留在库里
            logger.error(f"[选品雷达] 扫描 {scan_id} 执行异常: {exc}")
            status, result, error = "failed", None, f"扫描异常: {exc}"
        except asyncio.CancelledError:  # 任务被取消（服务停止）：仍写终态再退出
            cancelled = True
            status, result, error = "failed", None, "扫描任务被取消（服务已停止）"
        finally:
            self._runs.pop(cookie_id, None)
        try:
            store.finish_scan(scan_id, status=status, result=result, error=error)
        except Exception as exc:
            logger.error(f"[选品雷达] 扫描 {scan_id} 终态写入失败（状态={status}）: {exc}")
        logger.info(f"[选品雷达] 扫描 {scan_id} 结束：{status}"
                    + (f"（{error}）" if error else ""))
        if cancelled:
            raise asyncio.CancelledError

    async def _execute(
        self, *, run: Dict[str, Any], scan_id: int, cookie_id: str,
        keywords: List[str], fetch_detail: bool,
    ) -> tuple[str, Optional[dict], Optional[str]]:
        import aiohttp

        from db_manager import db_manager
        from config import DEFAULT_HEADERS

        cookie_info = db_manager.get_cookie_by_id(cookie_id)
        if not cookie_info or not cookie_info.get("cookies_str"):
            return "failed", None, "账号 Cookie 不存在或为空，请重新登录后再试"
        budget = ScanBudget(
            search_limit=MAX_SEARCH_REQUESTS_PER_SCAN,
            detail_limit=MAX_DETAIL_REQUESTS_PER_SCAN if fetch_detail else 0,
        )
        on_progress = self._make_on_progress(run)
        samples: Dict[str, KeywordSample] = {}
        status, error = "done", None
        session_headers = dict(DEFAULT_HEADERS)
        session_headers["cookie"] = cookie_info["cookies_str"]
        timeout = aiohttp.ClientTimeout(total=30)
        cookie_ref = CookieRef(cookie_id=cookie_id, cookies_str=cookie_info["cookies_str"])
        async with aiohttp.ClientSession(headers=session_headers, timeout=timeout) as session:
            sampler = Sampler(session=session, limiter=self.limiter, on_progress=on_progress)
            for keyword in keywords:
                try:
                    sample = await sampler.sample_keyword(
                        cookie_ref, keyword, fetch_detail=fetch_detail, budget=budget
                    )
                except RiskControlError as exc:
                    self.limiter.trip(cookie_id, str(exc))
                    status, error = "aborted", f"命中风控，已中止扫描：{exc}"
                    break
                except AuthExpiredError as exc:
                    status, error = "failed", f"{exc}（请重新登录该账号）"
                    break
                except LimiterExceeded as exc:
                    status, error = "aborted", f"请求预算用尽，已中止扫描：{exc}"
                    break
                samples[keyword] = sample
                self._persist_items(scan_id, keyword, sample)
        run["progress"]["done_keywords"] = len(samples)
        result = self._build_result(samples)
        return status, result, error

    # ==================== 结果与落库 ====================

    def _make_on_progress(self, run: Dict[str, Any]) -> Callable[[ScanProgress], Any]:
        async def on_progress(progress: ScanProgress) -> None:
            run["progress"].update({
                "state": "running",
                "current_keyword": progress.keyword,
                "done_keywords": progress.keyword_index,
                "requests_used": progress.requests_used,
                "items_seen": progress.items_seen,
            })

        return on_progress

    def _build_result(self, samples: Dict[str, KeywordSample]) -> dict:
        ranking = score_keywords({keyword: sample.metrics for keyword, sample in samples.items()})
        top_items = {
            keyword: [self._item_payload(item, sample.details.get(item.item_id or ""))
                      for item in self._top_items(sample)]
            for keyword, sample in samples.items()
        }
        return {"ranking": ranking, "top_items": top_items}

    @staticmethod
    def _top_items(sample: KeywordSample) -> List[SearchItem]:
        ranked = sorted(
            sample.items,
            key=lambda item: item.want_count if item.want_count is not None else -1,
            reverse=True,
        )
        return ranked[:RESULT_TOP_ITEMS]

    @staticmethod
    def _item_payload(item: SearchItem, detail: Optional[ItemDetail]) -> Dict[str, Any]:
        """SearchItem（+ 可选 ItemDetail）→ 落库/榜单行 dict；详情数据优先（§2.2）。"""
        return {
            "item_id": item.item_id,
            "title": item.title,
            "price": item.price,
            "want_count": detail.want_count if detail is not None else item.want_count,
            "browse_count": detail.browse_count if detail is not None else None,
            "collect_count": detail.collect_count if detail is not None else None,
            "seller_nick": item.seller_nick,
            "seller_rating_count": item.seller_rating_count,
            "seller_good_rate": item.seller_good_rate,
            "seller_sold_total": detail.seller_sold_total if detail is not None else None,
            "seller_item_count": detail.seller_item_count if detail is not None else None,
            "cat_id": item.cat_id,
            "published_at": item.published_at.isoformat(sep=" ") if item.published_at else None,
            "tags": item.tag_contents,
            "detail_fetched": detail is not None,
        }

    def _persist_items(self, scan_id: int, keyword: str, sample: KeywordSample) -> None:
        from utils.product_selection import store

        try:
            store.insert_items(scan_id, keyword, [
                self._item_payload(item, sample.details.get(item.item_id or ""))
                for item in sample.items
            ])
        except Exception as exc:
            logger.error(f"[选品雷达] 扫描 {scan_id} 关键词「{keyword}」样本落库失败: {exc}")


def fail_stale_running_scans() -> int:
    """把数据库里残留的 running 扫描标记为 failed（reply_server startup 时调用）。"""
    from db_manager import db_manager

    with db_manager.lock:
        try:
            cursor = db_manager.conn.cursor()
            cursor.execute(
                "UPDATE selection_scans SET status = 'failed', "
                "finished_at = CURRENT_TIMESTAMP, "
                "error = '服务重启导致扫描中断，请重新发起' WHERE status = 'running'"
            )
            count = cursor.rowcount
            db_manager.conn.commit()
        except Exception as exc:
            db_manager.conn.rollback()
            logger.error(f"[选品雷达] 清理残留 running 扫描失败: {exc}")
            return 0
    if count:
        logger.warning(f"[选品雷达] 已把 {count} 条残留 running 扫描标记为 failed")
    return count


# 单例：product_selection_api / reply_server startup 都用这一个实例
scan_runner = ScanRunner()
