"""选品雷达 B2 sampler 单元测试：猴子补丁替换 fetch 层，不发真实请求。

fixture 要点（任务书 §5 B6）：
- 用真实 RequestLimiter 注入零间隔 + 假 sleep，验证预算/重试计数照常工作；
- fetch_search_page / fetch_detail_page 打桩在 sampler 模块名上，脚本式返回预置响应。
"""

import asyncio
import json
from typing import Any, Dict, List, Optional, Tuple

import pytest

from utils.product_selection import sampler as sampler_mod
from utils.product_selection.limiter import RequestLimiter, ScanBudget
from utils.product_selection.sampler import (
    NEW_7D_SEARCH_FILTER,
    AuthExpiredError,
    CookieRef,
    RiskControlError,
    Sampler,
)

_BUDGET = dict(search_limit=40, detail_limit=0)
_BUDGET_DETAIL = dict(search_limit=40, detail_limit=50)


def _ok(res_json: Dict[str, Any]) -> Dict[str, Any]:
    return {"success": True, "res_json": res_json, "error": "", "risk_ctrl": False,
            "auth_failed": False, "token_expired": False, "new_token": "", "http_status": 200}


def _fail(error: str = "请求失败", **overrides: Any) -> Dict[str, Any]:
    result = {"success": False, "res_json": None, "error": error, "risk_ctrl": False,
              "auth_failed": False, "token_expired": False, "new_token": "",
              "http_status": 200}
    result.update(overrides)
    return result


def _page_json(
    item_specs: List[Tuple[str, Optional[int]]], *, has_next: bool = False, num_found: int = 100
) -> Dict[str, Any]:
    """构造 mtop 搜索响应；item_specs 为 (item_id, 想要数标签) 列表，None 表示无标签。"""
    result_list = []
    for item_id, want in item_specs:
        args: Dict[str, Any] = {
            "item_id": item_id, "price": "100", "publishTime": "1700000000000",
            "catId": "50025387",
        }
        if want is not None:
            args["serviceUtParams"] = json.dumps(
                [{"arg1": "t", "args": {"content": f"{want}人想要"}}], ensure_ascii=False
            )
        result_list.append({"data": {"item": {"main": {
            "exContent": {"itemId": item_id, "title": f"商品{item_id}", "userNickName": "卖家"},
            "clickParam": {"args": args},
        }}}})
    return {"ret": ["SUCCESS::调用成功"], "data": {
        "resultList": result_list,
        "resultInfo": {"hasNextPage": has_next,
                       "searchResControlFields": {"numFound": num_found,
                                                  "minPrice": 1000, "maxPrice": 50000}}}}


def _detail_json(item_id: str, *, want: int = 123, browse: int = 4567) -> Dict[str, Any]:
    """详情成功响应（item_id 仅用于占位）。"""
    return {"ret": ["SUCCESS::调用成功"], "data": {
        "itemDO": {"browseCnt": browse, "wantCnt": want, "collectCnt": 10},
        "sellerDO": {"hasSoldNumInteger": 999, "itemCount": 50}}}


class FakeFetch:
    """脚本式假 fetch：按序弹出预置响应，记录每次调用（脚本耗尽即断言失败）。"""

    def __init__(self, responses: List[Dict[str, Any]]) -> None:
        self.responses = list(responses)
        self.calls: List[Dict[str, Any]] = []

    async def __call__(self, session: Any, cookies_str: str, keyword: str, *,
                       page_number: int = 1, search_filter: str = "") -> Dict[str, Any]:
        self.calls.append({"cookies_str": cookies_str, "keyword": keyword,
                           "page_number": page_number, "search_filter": search_filter})
        assert self.responses, "假 fetch 被调用的次数超出脚本"
        return self.responses.pop(0)

    def search_calls(self, keyword: str) -> List[Dict[str, Any]]:
        return [c for c in self.calls if c["keyword"] == keyword and not c["search_filter"]]

    def new7d_calls(self, keyword: str) -> List[Dict[str, Any]]:
        return [c for c in self.calls if c["keyword"] == keyword
                and c["search_filter"] == NEW_7D_SEARCH_FILTER]


class FakeDetailFetch:
    """假详情 fetch：默认全部成功，可注入脚本。"""

    def __init__(self, responses: Optional[List[Dict[str, Any]]] = None) -> None:
        self.responses = list(responses or [])
        self.calls: List[str] = []

    async def __call__(self, session: Any, cookies_str: str, item_id: str) -> Dict[str, Any]:
        self.calls.append(item_id)
        return self.responses.pop(0) if self.responses else _ok(_detail_json(item_id))


async def _no_sleep(_seconds: float) -> None:
    pass


@pytest.fixture()
def fast_limiter() -> RequestLimiter:
    """零间隔 + 假 sleep 的真限流器（预算/计数照常工作）。"""
    return RequestLimiter(search_gap=(0.0, 0.0), detail_gap=(0.0, 0.0), sleep=_no_sleep)


@pytest.fixture()
def cookie_ref() -> CookieRef:
    return CookieRef(cookie_id="acct-1", cookies_str="_m_h5_tk=t0_abc; other=1")


def _sample(limiter: RequestLimiter, ref: CookieRef, keyword: str, *, fetch_detail: bool,
            budget: Optional[ScanBudget] = None):
    """跑一次 sample_keyword（便捷封装）。"""
    budget = budget or ScanBudget(**(_BUDGET_DETAIL if fetch_detail else _BUDGET))
    sampler = Sampler(session=object(), limiter=limiter, on_progress=None)
    return asyncio.run(sampler.sample_keyword(ref, keyword, fetch_detail=fetch_detail, budget=budget))


# ==================== 翻页 ====================

def test_stops_when_has_next_page_false(
    monkeypatch: pytest.MonkeyPatch, fast_limiter: RequestLimiter, cookie_ref: CookieRef
) -> None:
    fetch = FakeFetch([_ok(_page_json([("i1", 10)], has_next=False)), _ok(_page_json([]))])
    monkeypatch.setattr(sampler_mod, "fetch_search_page", fetch)
    sample = _sample(fast_limiter, cookie_ref, "机械键盘", fetch_detail=False)
    # 无下一页：只发第 1 页 + 7 天上新页
    assert [c["page_number"] for c in fetch.search_calls("机械键盘")] == [1]
    assert len(fetch.new7d_calls("机械键盘")) == 1
    assert [item.item_id for item in sample.items] == ["i1"]
    assert sample.metrics["total_listings"] == 100
    assert sample.metrics["new_ratio_7d"] is not None


def test_paginates_at_most_3_pages(
    monkeypatch: pytest.MonkeyPatch, fast_limiter: RequestLimiter, cookie_ref: CookieRef
) -> None:
    fetch = FakeFetch([
        _ok(_page_json([("i1", None)], has_next=True)),
        _ok(_page_json([("i2", None)], has_next=True)),
        _ok(_page_json([("i3", None)], has_next=True)),   # 第 3 页仍说有下一页也必须停
        _ok(_page_json([("i4", None)])),                  # 7 天页
    ])
    monkeypatch.setattr(sampler_mod, "fetch_search_page", fetch)
    sample = _sample(fast_limiter, cookie_ref, "露营椅", fetch_detail=False)
    # 若多翻一页，FakeFetch 脚本耗尽会直接断言失败
    assert [c["page_number"] for c in fetch.search_calls("露营椅")] == [1, 2, 3]
    assert [item.item_id for item in sample.items] == ["i1", "i2", "i3"]
    assert len(fetch.new7d_calls("露营椅")) == 1


# ==================== 7 天上新页与普通失败 ====================

def test_new7d_failure_tolerated(
    monkeypatch: pytest.MonkeyPatch, fast_limiter: RequestLimiter, cookie_ref: CookieRef
) -> None:
    fetch = FakeFetch([_ok(_page_json([("i1", 10)], has_next=False)), _fail("7 天页挂了")])
    monkeypatch.setattr(sampler_mod, "fetch_search_page", fetch)
    sample = _sample(fast_limiter, cookie_ref, "机械键盘", fetch_detail=False)
    assert sample.new7d_num_found is None
    assert sample.metrics["new_ratio_7d"] is None
    assert sample.error is None          # 7 天页失败不算关键词失败
    assert len(fetch.calls) == 2         # 不重试


def test_generic_page_failure_degrades_to_partial_sample(
    monkeypatch: pytest.MonkeyPatch, fast_limiter: RequestLimiter, cookie_ref: CookieRef
) -> None:
    fetch = FakeFetch([
        _ok(_page_json([("i1", 10)], has_next=True)),
        _fail("第 2 页失败"),
    ])
    monkeypatch.setattr(sampler_mod, "fetch_search_page", fetch)
    sample = _sample(fast_limiter, cookie_ref, "机械键盘", fetch_detail=False)
    assert [item.item_id for item in sample.items] == ["i1"]   # 保留已完成部分
    assert sample.error == "第 2 页失败"
    assert sample.metrics["sample_count"] == 1


# ==================== 详情 ====================

def test_detail_fetches_only_top5_wanters(
    monkeypatch: pytest.MonkeyPatch, fast_limiter: RequestLimiter, cookie_ref: CookieRef
) -> None:
    wants = [("a", 10), ("b", None), ("c", 200), ("d", 5), ("e", 80), ("f", 1), ("g", 500)]
    fetch = FakeFetch([_ok(_page_json(wants, has_next=False)), _ok(_page_json([]))])
    detail = FakeDetailFetch()
    monkeypatch.setattr(sampler_mod, "fetch_search_page", fetch)
    monkeypatch.setattr(sampler_mod, "fetch_detail_page", detail)
    sample = _sample(fast_limiter, cookie_ref, "机械键盘", fetch_detail=True)
    # 只取有想要数标签且最高的 5 件，按想要数降序
    assert detail.calls == ["g", "c", "e", "a", "d"]
    assert set(sample.details) == {"g", "c", "e", "a", "d"}
    assert sample.details["c"].want_count == 123
    assert sample.details["c"].browse_count == 4567


def test_detail_disabled_by_default(
    monkeypatch: pytest.MonkeyPatch, fast_limiter: RequestLimiter, cookie_ref: CookieRef
) -> None:
    fetch = FakeFetch([_ok(_page_json([("a", 10)], has_next=False)), _ok(_page_json([]))])
    detail = FakeDetailFetch()
    monkeypatch.setattr(sampler_mod, "fetch_search_page", fetch)
    monkeypatch.setattr(sampler_mod, "fetch_detail_page", detail)
    _sample(fast_limiter, cookie_ref, "机械键盘", fetch_detail=False)
    assert detail.calls == []


def test_detail_failure_skips_that_item_only(
    monkeypatch: pytest.MonkeyPatch, fast_limiter: RequestLimiter, cookie_ref: CookieRef
) -> None:
    fetch = FakeFetch([_ok(_page_json([("a", 10), ("b", 20)], has_next=False)), _ok(_page_json([]))])
    detail = FakeDetailFetch([_fail("详情失败"), _ok(_detail_json("b"))])
    monkeypatch.setattr(sampler_mod, "fetch_search_page", fetch)
    monkeypatch.setattr(sampler_mod, "fetch_detail_page", detail)
    sample = _sample(fast_limiter, cookie_ref, "机械键盘", fetch_detail=True)
    assert detail.calls == ["b", "a"]
    assert set(sample.details) == {"a"}      # 失败的那件（b）跳过，其余保留


# ==================== 令牌轮换与登录态 ====================

def test_token_rotation_updates_cookieref_and_costs_budget(
    monkeypatch: pytest.MonkeyPatch, fast_limiter: RequestLimiter, cookie_ref: CookieRef
) -> None:
    fetch = FakeFetch([
        _fail("令牌失效", token_expired=True, new_token="fresh"),
        _ok(_page_json([("i1", 10)], has_next=False)),
        _ok(_page_json([], num_found=10)),
    ])
    monkeypatch.setattr(sampler_mod, "fetch_search_page", fetch)
    budget = ScanBudget(**_BUDGET)
    _sample(fast_limiter, cookie_ref, "机械键盘", fetch_detail=False, budget=budget)
    # CookieRef 就地更新，重发携带新令牌
    assert "_m_h5_tk=fresh" in cookie_ref.cookies_str
    assert "t0_abc" not in cookie_ref.cookies_str
    assert fetch.calls[0]["cookies_str"] == "_m_h5_tk=t0_abc; other=1"
    assert fetch.calls[1]["cookies_str"] == "_m_h5_tk=fresh; other=1"
    # 令牌重试同样计入预算：第 1 页 2 次 + 7 天页 1 次
    assert budget.search_used == 3


def test_token_retry_twice_raises_auth_expired(
    monkeypatch: pytest.MonkeyPatch, fast_limiter: RequestLimiter, cookie_ref: CookieRef
) -> None:
    fetch = FakeFetch([
        _fail("令牌失效", token_expired=True, new_token="fresh"),
        _fail("令牌仍失效", token_expired=True, new_token="fresh2"),
    ])
    monkeypatch.setattr(sampler_mod, "fetch_search_page", fetch)
    sampler = Sampler(session=object(), limiter=fast_limiter, on_progress=None)

    with pytest.raises(AuthExpiredError):
        asyncio.run(sampler.sample_keyword(
            cookie_ref, "机械键盘", fetch_detail=False, budget=ScanBudget(**_BUDGET)))
    assert len(fetch.calls) == 2


# ==================== 风控 ====================

def test_risk_ctrl_raises_and_stops_all_requests(
    monkeypatch: pytest.MonkeyPatch, fast_limiter: RequestLimiter, cookie_ref: CookieRef
) -> None:
    fetch = FakeFetch([
        _ok(_page_json([("i1", 10)], has_next=True)),
        _fail("命中风控", risk_ctrl=True),
    ])
    monkeypatch.setattr(sampler_mod, "fetch_search_page", fetch)
    sampler = Sampler(session=object(), limiter=fast_limiter, on_progress=None)

    with pytest.raises(RiskControlError):
        asyncio.run(sampler.sample_keyword(
            cookie_ref, "机械键盘", fetch_detail=True, budget=ScanBudget(**_BUDGET_DETAIL)))
    # 第 2 页命中风控后：7 天页、详情一个都不发
    assert len(fetch.calls) == 2


def test_consecutive_5xx_becomes_risk_ctrl(
    monkeypatch: pytest.MonkeyPatch, fast_limiter: RequestLimiter, cookie_ref: CookieRef
) -> None:
    fetch = FakeFetch([
        _fail("HTTP 500", http_status=500),   # 关键词 1 第 1 页：普通失败，跳过该关键词
        _fail("HTTP 500", http_status=500),   # 关键词 2 第 1 页：连续第 2 次 → 风控
        _ok(_page_json([("i1", 10)])),        # 不应触达（FakeFetch 会断言）
    ])
    monkeypatch.setattr(sampler_mod, "fetch_search_page", fetch)
    sampler = Sampler(session=object(), limiter=fast_limiter, on_progress=None)
    budget = ScanBudget(**_BUDGET)
    first = asyncio.run(sampler.sample_keyword(
        cookie_ref, "k1", fetch_detail=False, budget=budget))
    assert first.error is not None           # 单次 5xx 记为普通失败
    with pytest.raises(RiskControlError):
        asyncio.run(sampler.sample_keyword(
            cookie_ref, "k2", fetch_detail=False, budget=budget))
    assert len(fetch.calls) == 2


# ==================== fetch 包装层（假 session 直测，不依赖 Node/execjs） ====================

class FakeResponse:
    def __init__(self, status: int, body: str, content_type: str, new_token: str = "") -> None:
        self.status = status
        self._body = body
        self.headers = {"Content-Type": content_type}
        self.cookies = {"_m_h5_tk": new_token} if new_token else {}

    async def text(self) -> str:
        return self._body


class FakeSession:
    """aiohttp session 最小替身：记录请求并返回预设响应。"""

    def __init__(self, response: FakeResponse) -> None:
        self.response = response
        self.requests: List[Dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> "FakeSession":
        self.requests.append({"url": url, **kwargs})
        return self

    async def __aenter__(self) -> FakeResponse:
        return self.response

    async def __aexit__(self, *exc_info: Any) -> None:
        return None


def _patch_sign(monkeypatch: pytest.MonkeyPatch) -> None:
    from utils import xianyu_utils

    monkeypatch.setattr(xianyu_utils, "generate_sign", lambda *args: "fake-sign")


def test_fetch_search_page_success(monkeypatch: pytest.MonkeyPatch) -> None:
    from utils.listing_monitor import fetch_search_page

    _patch_sign(monkeypatch)
    body = json.dumps({"ret": ["SUCCESS::调用成功"], "data": {"resultList": []}})
    session = FakeSession(FakeResponse(200, body, "application/json"))
    result = asyncio.run(fetch_search_page(session, "_m_h5_tk=t_a; x=1", "机械键盘"))
    assert result == {"success": True, "res_json": {"ret": ["SUCCESS::调用成功"],
                                                    "data": {"resultList": []}},
                      "error": "", "risk_ctrl": False, "auth_failed": False,
                      "token_expired": False, "new_token": "", "http_status": 200}
    # 带 cookie 头（浏览器特征头由 scanner 合并进 session）；payload 含关键词与页码
    assert session.requests[0]["headers"] == {"cookie": "_m_h5_tk=t_a; x=1"}
    assert "机械键盘" in session.requests[0]["data"]["data"]
    assert session.requests[0]["params"]["api"] == "mtop.taobao.idlemtopsearch.pc.search"


def test_fetch_search_page_non_json_is_risk_ctrl(monkeypatch: pytest.MonkeyPatch) -> None:
    from utils.listing_monitor import fetch_search_page

    _patch_sign(monkeypatch)
    session = FakeSession(FakeResponse(200, "<html>滑动验证</html>", "text/html"))
    result = asyncio.run(fetch_search_page(session, "x=1", "机械键盘"))
    assert result["success"] is False
    assert result["risk_ctrl"] is True
    assert "不是 JSON" in result["error"]
    assert result["http_status"] == 200


def test_fetch_search_page_token_expired_carries_new_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from utils.listing_monitor import fetch_search_page

    _patch_sign(monkeypatch)
    body = json.dumps({"ret": ["FAIL_SYS_TOKEN_EXPIRED::令牌过期"], "data": {}})
    # Set-Cookie 带回了新令牌：fetch 只上报，不重试（重试是 sampler 的事）
    session = FakeSession(FakeResponse(200, body, "application/json", new_token="fresh_123"))
    result = asyncio.run(fetch_search_page(session, "_m_h5_tk=old_x", "机械键盘"))
    assert result["token_expired"] is True
    assert result["new_token"] == "fresh"
    assert result["success"] is False
    assert len(session.requests) == 1


def test_fetch_detail_page_status_and_risk_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    from utils.product_selection.sampler import fetch_detail_page

    monkeypatch.setattr("utils.xianyu_utils.generate_sign", lambda *args: "fake-sign")
    session = FakeSession(FakeResponse(503, "Service Unavailable", "text/plain"))
    result = asyncio.run(fetch_detail_page(session, "x=1", "123"))
    assert result["http_status"] == 503
    assert result["risk_ctrl"] is True          # 非 JSON 正文（验证页特征）
    assert result["success"] is False
