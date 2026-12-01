"""已下单用户禁止 AI 回复（B7）测试。

覆盖：ai_reply_settings 新列与默认值、订单存在性查询的账号/买家隔离、
以及 guard 函数在开关开/关、查询异常时的降级行为。
"""

import pytest

from db_manager import DBManager
from utils.ordered_user_guard import should_skip_ai_for_ordered_user


@pytest.fixture()
def manager(tmp_path):
    db = DBManager(db_path=str(tmp_path / "block_ordered.db"))
    try:
        yield db
    finally:
        db.close()


def _insert_order(manager, order_id, cookie_id="cookie-1", buyer_id="buyer-1"):
    with manager.lock:
        manager.conn.execute(
            "INSERT INTO orders (order_id, item_id, buyer_id, order_status, cookie_id) "
            "VALUES (?, ?, ?, ?, ?)",
            (order_id, "item-1", buyer_id, "pending_ship", cookie_id),
        )
        manager.conn.commit()


def test_block_ordered_column_exists_and_defaults_off(manager):
    with manager.lock:
        columns = manager._table_columns(manager.conn.cursor(), "ai_reply_settings")
    assert "ai_reply_block_ordered_users" in columns

    settings = manager.get_ai_reply_settings("cookie-1")
    assert settings["ai_reply_block_ordered_users"] is False


def test_save_and_reload_block_ordered_switch(manager):
    assert manager.save_ai_reply_settings(
        "cookie-1", {"ai_enabled": True, "ai_reply_block_ordered_users": True}
    )
    assert manager.get_ai_reply_settings("cookie-1")["ai_reply_block_ordered_users"] is True

    assert manager.save_ai_reply_settings(
        "cookie-1", {"ai_reply_block_ordered_users": False}
    )
    assert manager.get_ai_reply_settings("cookie-1")["ai_reply_block_ordered_users"] is False

    # 另一个账号不受影响
    assert manager.get_ai_reply_settings("cookie-2")["ai_reply_block_ordered_users"] is False


def test_has_order_for_buyer_is_account_scoped(manager):
    _insert_order(manager, "order-1", cookie_id="cookie-1", buyer_id="buyer-1")

    assert manager.has_order_for_buyer("cookie-1", "buyer-1") is True
    assert manager.has_order_for_buyer("cookie-1", "buyer-other") is False
    assert manager.has_order_for_buyer("cookie-2", "buyer-1") is False


def test_has_order_for_buyer_ignores_blank_inputs(manager):
    _insert_order(manager, "order-1")
    assert manager.has_order_for_buyer("", "buyer-1") is False
    assert manager.has_order_for_buyer("cookie-1", "") is False
    assert manager.has_order_for_buyer("   ", "   ") is False


class FakeOrdersDB:
    def __init__(self, found=True, error=None):
        self.found = found
        self.error = error
        self.calls = []

    def has_order_for_buyer(self, cookie_id, buyer_id):
        self.calls.append((cookie_id, buyer_id))
        if self.error:
            raise self.error
        return self.found


def test_guard_skips_when_switch_on_and_order_exists():
    db = FakeOrdersDB(found=True)
    settings = {"ai_reply_block_ordered_users": True}
    assert should_skip_ai_for_ordered_user(settings, " cookie-1 ", " buyer-1 ", db=db) is True
    assert db.calls == [("cookie-1", "buyer-1")]


def test_guard_does_nothing_when_switch_off():
    db = FakeOrdersDB(found=True)
    assert should_skip_ai_for_ordered_user(
        {"ai_reply_block_ordered_users": False}, "cookie-1", "buyer-1", db=db
    ) is False
    assert should_skip_ai_for_ordered_user(None, "cookie-1", "buyer-1", db=db) is False
    assert db.calls == []


def test_guard_keeps_ai_when_no_order():
    db = FakeOrdersDB(found=False)
    assert should_skip_ai_for_ordered_user(
        {"ai_reply_block_ordered_users": True}, "cookie-1", "buyer-1", db=db
    ) is False


def test_guard_degrades_on_query_error():
    db = FakeOrdersDB(error=RuntimeError("db down"))
    assert should_skip_ai_for_ordered_user(
        {"ai_reply_block_ordered_users": True}, "cookie-1", "buyer-1", db=db
    ) is False


def test_guard_requires_both_ids():
    db = FakeOrdersDB(found=True)
    settings = {"ai_reply_block_ordered_users": True}
    assert should_skip_ai_for_ordered_user(settings, "", "buyer-1", db=db) is False
    assert should_skip_ai_for_ordered_user(settings, "cookie-1", "", db=db) is False
    assert db.calls == []
