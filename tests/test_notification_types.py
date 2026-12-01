"""通知事件类型订阅（D1）单元测试：normalize / 兼容解析 / 发送侧过滤。"""

import sqlite3

import pytest

from utils.notification_types import (
    DEFAULT_NOTIFICATION_TYPES,
    NotificationTypeValueError,
    format_notification_types,
    normalize_notification_types,
    notification_type_enabled,
    resolve_stored_notification_types,
)
from db_manager import DBManager


# ==================== normalize（严格校验） ====================

def test_normalize_accepts_comma_string_and_dedupes_in_fixed_order():
    assert normalize_notification_types("chat,delivery,account") == ("chat", "delivery", "account")
    # 乱序 + 重复 + 空白 → 固定顺序去重
    assert normalize_notification_types(" account ,chat,,chat ") == ("chat", "account")
    # 可迭代对象输入
    assert normalize_notification_types(["delivery", "chat"]) == ("chat", "delivery")


@pytest.mark.parametrize("value", [
    "monitor",          # 本项目不引入 monitor 类型
    "chat,unknown",
    "",
    "   ",
    123,
    {},
    ["", "  "],
])
def test_normalize_rejects_invalid_values(value):
    with pytest.raises(NotificationTypeValueError):
        normalize_notification_types(value)


def test_default_types_are_exactly_three():
    """本项目只做 chat/delivery/account 三种，monitor 不引入"""
    assert DEFAULT_NOTIFICATION_TYPES == ("chat", "delivery", "account")
    assert "monitor" not in DEFAULT_NOTIFICATION_TYPES


# ==================== 历史数据兼容解析 ====================

def test_resolve_stored_none_or_empty_falls_back_to_all():
    assert resolve_stored_notification_types(None) == (DEFAULT_NOTIFICATION_TYPES, False)
    assert resolve_stored_notification_types("") == (DEFAULT_NOTIFICATION_TYPES, False)
    assert resolve_stored_notification_types("   ") == (DEFAULT_NOTIFICATION_TYPES, False)


def test_resolve_stored_dirty_value_falls_back_to_all_with_flag():
    types_tuple, fell_back = resolve_stored_notification_types("chat,monitor,broken")
    assert types_tuple == DEFAULT_NOTIFICATION_TYPES
    assert fell_back is True


def test_resolve_stored_valid_value_kept():
    types_tuple, fell_back = resolve_stored_notification_types("account,chat")
    assert types_tuple == ("chat", "account")
    assert fell_back is False


# ==================== 发送侧过滤 ====================

def test_notification_type_enabled():
    assert notification_type_enabled("chat", "chat") is True
    assert notification_type_enabled("chat", "delivery") is False
    # 历史缺失/脏数据回退全类型：不静默中断
    assert notification_type_enabled(None, "account") is True
    assert notification_type_enabled("", "account") is True
    assert notification_type_enabled("garbage", "delivery") is True


def test_format_notification_types_sorts_in_fixed_order():
    assert format_notification_types("account,chat") == "chat,account"
    # 非法输入回退全类型文本（防御序列化）
    assert format_notification_types("bad") == "chat,delivery,account"


# ==================== 数据库迁移与读写 ====================

def _columns(db_path, table):
    conn = sqlite3.connect(db_path)
    try:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    finally:
        conn.close()


def test_notify_types_column_on_fresh_db(tmp_path):
    db_path = tmp_path / "fresh.db"
    manager = DBManager(db_path=str(db_path))
    try:
        assert "notify_types" in _columns(db_path, "message_notifications")
    finally:
        manager.close()


def test_notify_types_column_added_on_legacy_db(tmp_path):
    """旧库（无 notify_types 列）启动时自动补列"""
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("""
            CREATE TABLE message_notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cookie_id TEXT NOT NULL,
                channel_id INTEGER NOT NULL,
                enabled BOOLEAN DEFAULT TRUE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(cookie_id, channel_id)
            )
        """)
        conn.commit()
    finally:
        conn.close()

    manager = DBManager(db_path=str(db_path))
    try:
        assert "notify_types" in _columns(db_path, "message_notifications")
    finally:
        manager.close()


def test_set_message_notification_roundtrip_and_preserve(tmp_path):
    db_path = tmp_path / "notify.db"
    manager = DBManager(db_path=str(db_path))
    try:
        # 造一个账号 + 渠道
        with manager.lock:
            cursor = manager.conn.cursor()
            cursor.execute("INSERT OR REPLACE INTO cookies (id, value, user_id) VALUES ('acc-1', 'x', 1)")
            cursor.execute(
                "INSERT OR REPLACE INTO notification_channels (id, name, type, config, user_id) VALUES (1, '钉钉', 'dingtalk', '{}', 1)"
            )
            manager.conn.commit()

        # 显式订阅
        assert manager.set_message_notification("acc-1", 1, True, "chat")
        notifications = manager.get_account_notifications("acc-1")
        assert len(notifications) == 1
        assert notifications[0]["notify_types"] == "chat"

        # 只切启停（notify_types=None）应保留原订阅，而不是被 INSERT OR REPLACE 重置
        assert manager.set_message_notification("acc-1", 1, False)
        notifications = manager.get_account_notifications("acc-1")
        assert notifications[0]["notify_types"] == "chat"
        assert notifications[0]["enabled"] is False

        # 不传订阅的新绑定 → 默认全类型
        with manager.lock:
            cursor = manager.conn.cursor()
            cursor.execute(
                "INSERT OR REPLACE INTO notification_channels (id, name, type, config, user_id) VALUES (3, 'Bark', 'bark', '{}', 1)"
            )
            manager.conn.commit()
        assert manager.set_message_notification("acc-1", 3, True) is True
        with manager.lock:
            row = manager.conn.execute(
                "SELECT notify_types FROM message_notifications WHERE cookie_id='acc-1' AND channel_id=3"
            ).fetchone()
        assert row[0] == "chat,delivery,account"
    finally:
        manager.close()


def test_get_all_message_notifications_contains_notify_types(tmp_path):
    db_path = tmp_path / "all_notify.db"
    manager = DBManager(db_path=str(db_path))
    try:
        with manager.lock:
            cursor = manager.conn.cursor()
            cursor.execute("INSERT OR REPLACE INTO cookies (id, value, user_id) VALUES ('acc-2', 'x', 1)")
            cursor.execute(
                "INSERT OR REPLACE INTO notification_channels (id, name, type, config, user_id) VALUES (2, '飞书', 'feishu', '{}', 1)"
            )
            manager.conn.commit()
        manager.set_message_notification("acc-2", 2, True, "delivery,account")

        all_notifications = manager.get_all_message_notifications()
        assert all_notifications["acc-2"][0]["notify_types"] == "delivery,account"
    finally:
        manager.close()
