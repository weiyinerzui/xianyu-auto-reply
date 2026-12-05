"""选品雷达 B4 API 测试：FastAPI TestClient + 伪造 SESSION_TOKENS 登录态。

要点（任务书 §5 B6）：
- conftest 已在导入前设置 DB_PATH，reply_server / db_manager 都落在隔离测试库；
- 登录态直接往 reply_server.SESSION_TOKENS 写 token（不带 must_change_password，
  不会触发 _enforce_password_change 拦截）；
- 账号归属用 db_manager.save_cookie(...) 直造；
- 后台扫描不真等节流：给 ScanRunner 换注入零间隔 + 假 sleep 的限流器，
  fetch 层打桩在 sampler 模块名上（用 threading.Event 精确卡住扫描做 409 测试）；
- 退出时 asyncio 报 “Task was destroyed but it is pending!” 是本仓库 TestClient
  的已知现象，不算失败。
"""

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from utils.product_selection.limiter import RequestLimiter

TOKEN_USER1 = "ps-test-token-user1"
TOKEN_USER2 = "ps-test-token-user2"
AUTH1 = {"Authorization": f"Bearer {TOKEN_USER1}"}
AUTH2 = {"Authorization": f"Bearer {TOKEN_USER2}"}


def _page_json() -> Dict[str, Any]:
    """最小可解析的搜索成功响应（1 件商品，无下一页）。"""
    return {
        "ret": ["SUCCESS::调用成功"],
        "data": {
            "resultList": [{"data": {"item": {"main": {
                "exContent": {"itemId": "i1", "title": "商品", "userNickName": "卖家"},
                "clickParam": {"args": {"item_id": "i1", "price": "100",
                                        "publishTime": "1700000000000"}},
            }}}}],
            "resultInfo": {"hasNextPage": False,
                           "searchResControlFields": {"numFound": 99,
                                                      "minPrice": 1000, "maxPrice": 50000}},
        },
    }


@pytest.fixture(scope="module")
def app_module():
    import reply_server

    return reply_server


@pytest.fixture()
def client(app_module):
    """上下文管理器形式的 TestClient：跨请求复用同一事件循环，
    后台扫描任务（asyncio.create_task）才能在请求之间继续跑。"""
    from fastapi.testclient import TestClient

    with TestClient(app_module.app) as test_client:
        yield test_client


@pytest.fixture()
def login(app_module):
    """两个用户的伪造登录态。"""
    app_module.SESSION_TOKENS[TOKEN_USER1] = {
        "user_id": 1, "username": "admin", "timestamp": time.time(),
    }
    app_module.SESSION_TOKENS[TOKEN_USER2] = {
        "user_id": 2, "username": "user2", "timestamp": time.time(),
    }
    yield
    app_module.SESSION_TOKENS.pop(TOKEN_USER1, None)
    app_module.SESSION_TOKENS.pop(TOKEN_USER2, None)


@pytest.fixture()
def cookies() -> List[str]:
    """每个测试独立的账号 id（user1 一个，user2 一个），避免跨测试串扰。"""
    stamp = uuid4_hex()
    from db_manager import db_manager

    own, foreign = f"ps-acct-own-{stamp}", f"ps-acct-foreign-{stamp}"
    assert db_manager.save_cookie(own, "_m_h5_tk=tk_abc; c2=v", user_id=1)
    assert db_manager.save_cookie(foreign, "_m_h5_tk=tk_abc; c2=v", user_id=2)
    return [own, foreign]


def uuid4_hex() -> str:
    import uuid

    return uuid.uuid4().hex[:8]


@pytest.fixture()
def fast_runner(monkeypatch: pytest.MonkeyPatch):
    """给 ScanRunner 注入零间隔、假 sleep 的限流器（测试不真等节流）。"""

    async def _no_sleep(_seconds: float) -> None:
        pass

    from utils.product_selection.scanner import scan_runner

    fast = RequestLimiter(search_gap=(0.0, 0.0), detail_gap=(0.0, 0.0), sleep=_no_sleep)
    monkeypatch.setattr(scan_runner, "limiter", fast)
    return scan_runner


@pytest.fixture()
def fake_search(monkeypatch: pytest.MonkeyPatch):
    """打桩搜索请求：默认成功；release 未置位时挂起（用于卡住扫描做 409）。"""
    from utils.product_selection import sampler as sampler_mod

    release = threading.Event()
    calls: List[tuple] = []

    async def fake_fetch(session: Any, cookies_str: str, keyword: str, *,
                         page_number: int = 1, search_filter: str = "") -> Dict[str, Any]:
        calls.append((keyword, page_number, search_filter))
        while not release.is_set():
            await asyncio.sleep(0.02)
        return {"success": True, "res_json": _page_json(), "error": "", "risk_ctrl": False,
                "auth_failed": False, "token_expired": False, "new_token": "",
                "http_status": 200}

    monkeypatch.setattr(sampler_mod, "fetch_search_page", fake_fetch)
    return SimpleNamespace(release=release, calls=calls)


def _wait_scan_done(scan_id: int, user_id: int = 1, timeout: float = 15.0) -> Dict[str, Any]:
    from utils.product_selection import store

    deadline = time.time() + timeout
    while time.time() < deadline:
        scan = store.get_scan(scan_id, user_id)
        assert scan is not None, "扫描记录消失"
        if scan["status"] != "running":
            return scan
        time.sleep(0.05)
    raise AssertionError(f"扫描 {scan_id} 超时未结束")


def _post_scan(client, cookie_id: str, keywords: List[str], auth: Dict[str, str]):
    return client.post(
        "/api/product-selection/scans",
        json={"cookie_id": cookie_id, "keywords": keywords, "fetch_detail": False},
        headers=auth,
    )


# ==================== 认证与权限 ====================

def test_unauthorized_401(client) -> None:
    assert client.get("/api/product-selection/scans").status_code == 401
    assert client.post(
        "/api/product-selection/scans",
        json={"cookie_id": "x", "keywords": ["k"], "fetch_detail": False},
    ).status_code == 401
    assert client.get("/api/product-selection/scans/1").status_code == 401
    assert client.delete("/api/product-selection/scans/1").status_code == 401


def test_create_with_foreign_account_403(client, login, cookies) -> None:
    own, foreign = cookies
    response = _post_scan(client, foreign, ["机械键盘"], AUTH1)
    assert response.status_code == 403
    assert "无权限" in response.json()["detail"]


def test_get_other_users_scan_404(client, login, cookies, fast_runner, fake_search) -> None:
    own, _ = cookies
    fake_search.release.set()
    created = _post_scan(client, own, ["机械键盘"], AUTH1)
    assert created.status_code == 200
    scan_id = created.json()["scan_id"]
    _wait_scan_done(scan_id)

    assert client.get(f"/api/product-selection/scans/{scan_id}",
                      headers=AUTH1).status_code == 200
    # 不是该用户的扫描 → 404（不是 403）
    assert client.get(f"/api/product-selection/scans/{scan_id}",
                      headers=AUTH2).status_code == 404


# ==================== 入参校验 ====================

def test_keyword_validation_422(client, login, cookies) -> None:
    own, _ = cookies
    # 数量超上限（11 个）
    assert _post_scan(client, own, [f"关键词{i}" for i in range(11)], AUTH1).status_code == 422
    # 单个长度超上限（31 字）
    assert _post_scan(client, own, ["长" * 31], AUTH1).status_code == 422
    # 全空白
    assert _post_scan(client, own, ["  ", ""], AUTH1).status_code == 422


# ==================== 创建 / 进度 / 结果 / 删除 ====================

def test_create_scan_happy_path(client, login, cookies, fast_runner, fake_search) -> None:
    own, _ = cookies
    fake_search.release.set()
    response = _post_scan(client, own, ["机械键盘"], AUTH1)
    assert response.status_code == 200
    scan_id = response.json()["scan_id"]

    scan = _wait_scan_done(scan_id)
    assert scan["status"] == "done"
    assert scan["result"] is not None
    assert scan["result"]["ranking"][0]["keyword"] == "机械键盘"
    assert scan["result"]["top_items"]["机械键盘"][0]["item_id"] == "i1"

    # 进度端点：已完成 → {state: "done"}
    progress = client.get(f"/api/product-selection/scans/{scan_id}/progress", headers=AUTH1)
    assert progress.status_code == 200
    assert progress.json() == {"state": "done"}

    # 历史列表包含这条
    listed = client.get("/api/product-selection/scans", headers=AUTH1)
    assert scan_id in [item["id"] for item in listed.json()["scans"]]

    # 删除 → 再读 404
    assert client.delete(f"/api/product-selection/scans/{scan_id}",
                         headers=AUTH1).status_code == 200
    assert client.get(f"/api/product-selection/scans/{scan_id}",
                      headers=AUTH1).status_code == 404


def test_duplicate_start_409(client, login, cookies, fast_runner, fake_search) -> None:
    own, _ = cookies
    first = _post_scan(client, own, ["机械键盘"], AUTH1)   # release 未置位：扫描卡在第一个请求
    assert first.status_code == 200
    assert _post_scan(client, own, ["第二个"], AUTH1).status_code == 409

    fake_search.release.set()
    _wait_scan_done(first.json()["scan_id"])


def test_delete_running_scan_409(client, login, cookies, fast_runner, fake_search) -> None:
    own, _ = cookies
    created = _post_scan(client, own, ["机械键盘"], AUTH1)
    assert created.status_code == 200
    scan_id = created.json()["scan_id"]

    assert client.delete(f"/api/product-selection/scans/{scan_id}",
                         headers=AUTH1).status_code == 409
    fake_search.release.set()
    _wait_scan_done(scan_id)


def test_delete_missing_404(client, login) -> None:
    assert client.delete("/api/product-selection/scans/999999",
                         headers=AUTH1).status_code == 404


def test_create_scan_progress_429(client, login, cookies, fast_runner) -> None:
    own, _ = cookies
    fast_runner.limiter.trip(own, "测试熔断")
    response = _post_scan(client, own, ["机械键盘"], AUTH1)
    assert response.status_code == 429
    body = response.json()
    assert "熔断" in body["detail"]
    assert int(response.headers["Retry-After"]) > 0
