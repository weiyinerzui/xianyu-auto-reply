"""P0 安全回归测试：第三方 API 请求不得携带卖家 Cookie。

背景（2026-12-01 PM 审计，对齐上游修复 6be727a）：
XianyuLive.create_session 把卖家完整 Cookie 写进共享 aiohttp session 的默认头，
_get_api_card_content / get_api_reply 复用该 session 请求用户配置的任意外部 URL，
导致卖家闲鱼会话 Cookie 泄露。修复后两处改用独立的纯净 ClientSession。

本测试起本地 HTTP 服务扮演"用户配置的外部 API"，验证到达的请求不带 Cookie。
"""

import asyncio
import json
import socket
import threading

import pytest
from aiohttp import web

import XianyuAutoAsync
from XianyuAutoAsync import XianyuLive


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Receiver:
    """本地 HTTP 接收器：记录收到的请求头。每个测试独占一个端口。"""

    def __init__(self):
        self.headers = []
        self.body = {"code": 200, "data": {"send_msg": "ok"}}
        self.port = _free_port()
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()

    async def _handle(self, request):
        self.headers.append(dict(request.headers))
        return web.json_response(self.body)

    def start(self):
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self._runner = web.AppRunner(app)

        def _run():
            asyncio.set_event_loop(self._loop)
            self._loop.run_until_complete(self._runner.setup())
            site = web.TCPSite(self._runner, "127.0.0.1", self.port)
            self._loop.run_until_complete(site.start())
            self._ready.set()
            self._loop.run_forever()

        threading.Thread(target=_run, daemon=True).start()
        assert self._ready.wait(timeout=10), "本地接收服务启动超时"

    def stop(self):
        self._loop.call_soon_threadsafe(self._loop.stop)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


@pytest.fixture()
def receiver():
    r = _Receiver()
    r.start()
    yield r
    r.stop()


def _cookie_leaked(headers: dict) -> bool:
    cookie = headers.get("Cookie") or headers.get("cookie") or ""
    return "unb" in cookie or "SELLER_COOKIE" in cookie or "_m_h5_tk" in cookie


class _DummyLive:
    """最小 XianyuLive 替身：复用真实方法实现，避免实例化整个 XianyuLive。

    修复后的两个被测方法都不再触碰 self.session，因此替身只声明该属性存在
    （模拟"共享带 Cookie 的 session 仍然在实例上"的攻击面）：如果实现回退到
    复用共享 session，会先因 attributes 缺失/携带 Cookie 而被本测试抓住。
    """

    cookie_id = "test_cookie"
    cookies_str = "unb=123; SELLER_COOKIE_SECRET=abc; _m_h5_tk=x"
    session = None  # 若被测方法尝试复用，会因 None 走 create_session 分支或直接暴露泄露

    get_api_reply = XianyuLive.get_api_reply
    _get_api_card_content = XianyuLive._get_api_card_content
    _replace_api_dynamic_params = XianyuLive._replace_api_dynamic_params
    _safe_str = XianyuLive._safe_str


def test_get_api_reply_does_not_leak_cookie(receiver):
    """get_api_reply 请求外部 API 时不得携带卖家 Cookie。"""
    from unittest.mock import patch

    url = f"{receiver.base_url}/reply"
    dummy = _DummyLive()
    with patch.object(XianyuAutoAsync, "AUTO_REPLY",
                      {"api": {"url": url, "timeout": 5}}):
        result = asyncio.run(
            dummy.get_api_reply(1.0, "u", "buyer1", "买家", "item1", "在吗", "chat1")
        )

    assert len(receiver.headers) == 1, "外部 API 应收到恰好一次请求"
    assert not _cookie_leaked(receiver.headers[0]), \
        f"卖家 Cookie 泄露到外部 API: {receiver.headers[0].get('Cookie')}"
    assert result == "ok"


def test_get_api_card_content_does_not_leak_cookie(receiver):
    """_get_api_card_content 请求第三方卡券 API 时不得携带卖家 Cookie。"""
    receiver.body = {"data": "CARD-CONTENT-123"}

    dummy = _DummyLive()
    rule = {
        "id": 1,
        "card_name": "测试卡券",
        "api_config": json.dumps({
            "url": f"{receiver.base_url}/card",
            "method": "POST",
            "headers": {},
            "params": {"order_id": "O1"},
            "timeout": 5,
        }),
    }
    result = asyncio.run(
        dummy._get_api_card_content(rule, "O1", "item1", "buyer1")
    )

    assert len(receiver.headers) == 1, "卡券 API 应收到恰好一次请求"
    assert not _cookie_leaked(receiver.headers[0]), \
        f"卖家 Cookie 泄露到卡券 API: {receiver.headers[0].get('Cookie')}"
    assert result == "CARD-CONTENT-123"
