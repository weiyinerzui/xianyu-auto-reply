"""自动补发货（A4）测试。

覆盖三层：
1. `orders` 新列迁移与候选查询护栏（状态白名单 / 冷却 / 次数 / 时效）；
2. 补发记账（次数 +1、冷却时间刷新、失败原因落库）；
3. `redeliver_order` 的单订单行为（成功即停、已发货跳过、图片需在线、异常与超时）。

全部使用临时 SQLite 与鸭子类型替身，不连接真实闲鱼。
"""

import asyncio
from datetime import datetime, timezone

import pytest

from db_manager import DBManager
from utils import redelivery as redelivery_mod
from utils.redelivery import (
    RedeliveryResult,
    parse_image_marker,
    redeliver_order,
    MAX_ATTEMPTS,
)


def _utc_now():
    """与 SQLite CURRENT_TIMESTAMP 一致的 UTC 时间字符串。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _insert_order(manager, order_id, status="pending_ship", attempts=0,
                  created_at="datetime('now')", last_redelivery_at=None,
                  buyer_id="buyer-1", item_id="item-1", cookie_id="cookie-1"):
    sql = (
        "INSERT INTO orders "
        "(order_id, item_id, buyer_id, order_status, cookie_id, "
        " delivery_attempts, last_redelivery_at, created_at, updated_at) "
        f"VALUES (?, ?, ?, ?, ?, ?, ?, {created_at}, {created_at})"
    )
    with manager.lock:
        manager.conn.execute(
            sql,
            (order_id, item_id, buyer_id, status, cookie_id,
             attempts, last_redelivery_at),
        )
        manager.conn.commit()


@pytest.fixture()
def manager(tmp_path):
    db = DBManager(db_path=str(tmp_path / "redelivery.db"))
    try:
        yield db
    finally:
        db.close()


class FakeInstance:
    """最小 XianyuLive 替身：只实现补发货用到的接口。"""

    cookie_id = "cookie-1"

    def __init__(self, content="卡密-ABC", send_error=None, delay=0, ws=None,
                 sent_orders=None, cooldown_ok=True):
        self.content = content
        self.send_error = send_error
        self.delay = delay
        self.ws = ws
        self.delivery_sent_orders = set(sent_orders or [])
        self.cooldown_ok = cooldown_ok
        self.sent = []
        self.marked = []

    async def _auto_delivery(self, item_id, item_title=None, order_id=None,
                            send_user_id=None):
        return self.content

    async def send_msg_once(self, toid, item_id, text):
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.send_error:
            raise self.send_error
        self.sent.append((toid, item_id, text))

    async def send_image_msg(self, ws, cid, toid, image_url, width=800,
                            height=600, card_id=None):
        if self.send_error:
            raise self.send_error
        self.sent.append(("image", toid, image_url, card_id))

    def can_auto_delivery(self, order_id):
        return self.cooldown_ok

    def mark_delivery_sent(self, order_id):
        self.marked.append(order_id)
        self.delivery_sent_orders.add(order_id)


def _order(**overrides):
    order = {
        "order_id": "order-1",
        "item_id": "item-1",
        "buyer_id": "buyer-1",
        "cookie_id": "cookie-1",
        "order_status": "pending_ship",
        "delivery_attempts": 0,
    }
    order.update(overrides)
    return order


# ==================== 数据库层 ====================


def test_orders_table_has_redelivery_columns(manager):
    with manager.lock:
        columns = manager._table_columns(manager.conn.cursor(), "orders")
    assert {"delivery_attempts", "last_redelivery_at", "last_delivery_error"} <= columns


def test_candidates_only_include_eligible_orders(manager):
    _insert_order(manager, "ok-fresh", status="pending_ship")
    _insert_order(manager, "ok-processing", status="processing")
    _insert_order(manager, "ok-chinese", status="待发货")
    _insert_order(manager, "bad-unknown", status="unknown")
    _insert_order(manager, "bad-shipped", status="shipped")
    _insert_order(manager, "bad-cancelled", status="cancelled")
    _insert_order(manager, "bad-refunding", status="refunding")
    _insert_order(manager, "bad-maxed", status="pending_ship", attempts=MAX_ATTEMPTS)
    _insert_order(manager, "bad-old", status="pending_ship",
                  created_at="datetime('now', '-2 days')")
    _insert_order(manager, "bad-cooldown", status="pending_ship",
                  last_redelivery_at=_utc_now())
    _insert_order(manager, "bad-no-buyer", status="pending_ship", buyer_id="")

    candidates = manager.get_redelivery_candidates(limit=20)
    ids = {row["order_id"] for row in candidates}

    assert ids == {"ok-fresh", "ok-processing", "ok-chinese"}
    for row in candidates:
        assert row["delivery_attempts"] == 0


def test_record_attempt_increments_and_stores_error(manager):
    _insert_order(manager, "order-1")

    assert manager.record_redelivery_attempt("order-1", False, "网络抖动")

    with manager.lock:
        cursor = manager.conn.cursor()
        cursor.execute(
            "SELECT delivery_attempts, last_delivery_error, last_redelivery_at "
            "FROM orders WHERE order_id = ?",
            ("order-1",),
        )
        attempts, error, redelivery_at = cursor.fetchone()
    assert attempts == 1
    assert error == "网络抖动"
    assert redelivery_at

    # 冷却生效：刚补发过的订单不再入选
    assert manager.get_redelivery_candidates(limit=20) == []

    assert manager.record_redelivery_attempt("order-1", True, "重试成功后仍带着旧错误")
    with manager.lock:
        cursor = manager.conn.cursor()
        cursor.execute(
            "SELECT delivery_attempts, last_delivery_error FROM orders WHERE order_id = ?",
            ("order-1",),
        )
        attempts, error = cursor.fetchone()
    assert attempts == 2
    assert error is None


def test_record_attempt_rejects_missing_order(manager):
    assert manager.record_redelivery_attempt("", False, "x") is False
    assert manager.record_redelivery_attempt("not-exists", False, "x") is False


# ==================== 单订单补发 ====================


def test_parse_image_marker_formats():
    assert parse_image_marker("__IMAGE_SEND__12|https://cdn/x.jpg") == (
        12, "https://cdn/x.jpg")
    assert parse_image_marker("__IMAGE_SEND__https://cdn/x.jpg") == (
        None, "https://cdn/x.jpg")
    assert parse_image_marker("__IMAGE_SEND__") is None
    assert parse_image_marker("普通文本") is None


def test_redeliver_success_sends_and_marks_sent():
    fake = FakeInstance(content="卡密-ABC")
    result = asyncio.run(redeliver_order(fake, _order()))

    assert result == RedeliveryResult(True, True, "补发成功")
    assert fake.sent == [("buyer-1", "item-1", "卡密-ABC")]
    assert fake.marked == ["order-1"]


def test_redeliver_skips_already_sent_order():
    fake = FakeInstance(sent_orders={"order-1"})
    result = asyncio.run(redeliver_order(fake, _order()))

    assert result.attempted is False
    assert result.success is False
    assert fake.sent == []
    assert fake.marked == []


def test_redeliver_skips_inside_cooldown():
    fake = FakeInstance(cooldown_ok=False)
    result = asyncio.run(redeliver_order(fake, _order()))

    assert result.attempted is False
    assert fake.sent == []


def test_redeliver_without_rule_is_attempt_failure():
    fake = FakeInstance(content=None)
    result = asyncio.run(redeliver_order(fake, _order()))

    assert result.attempted is True
    assert result.success is False
    assert "发货规则" in result.reason
    assert fake.marked == []


def test_redeliver_image_without_websocket_fails_softly():
    fake = FakeInstance(content="__IMAGE_SEND__9|https://cdn/x.jpg", ws=None)
    result = asyncio.run(redeliver_order(fake, _order()))

    assert result.attempted is True
    assert result.success is False
    assert "WebSocket" in result.reason
    assert fake.marked == []


def test_redeliver_image_with_websocket_sends():
    class OpenWS:
        closed = False

    fake = FakeInstance(content="__IMAGE_SEND__9|https://cdn/x.jpg", ws=OpenWS())
    result = asyncio.run(redeliver_order(fake, _order()))

    assert result.success is True
    assert fake.sent == [("image", "buyer-1", "https://cdn/x.jpg", 9)]
    assert fake.marked == ["order-1"]


def test_redeliver_send_exception_is_recorded():
    fake = FakeInstance(send_error=RuntimeError("连接被重置"))
    result = asyncio.run(redeliver_order(fake, _order()))

    assert result.attempted is True
    assert result.success is False
    assert "连接被重置" in result.reason
    assert fake.marked == []


def test_redeliver_send_timeout_is_recorded(monkeypatch):
    monkeypatch.setattr(redelivery_mod, "SEND_TIMEOUT_SECONDS", 0.01)
    fake = FakeInstance(delay=0.2)
    result = asyncio.run(redeliver_order(fake, _order()))

    assert result.attempted is True
    assert result.success is False
    assert "超时" in result.reason
    assert fake.marked == []


def test_redeliver_rejects_incomplete_order():
    fake = FakeInstance()
    result = asyncio.run(redeliver_order(fake, {"order_id": "order-1"}))
    assert result.attempted is False
    assert fake.sent == []
