"""数据库迁移与阶段过滤测试。"""

import sqlite3

from db_manager import DBManager


def _columns(db_path, table):
    conn = sqlite3.connect(db_path)
    try:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    finally:
        conn.close()


def test_ai_phase2_migration_adds_columns_and_tables(tmp_path):
    db_path = tmp_path / "migration.db"
    manager = DBManager(db_path=str(db_path))
    try:
        assert "sales_stage" in _columns(db_path, "ai_conversations")
        assert "sales_stage" in _columns(db_path, "agent_lessons")
        assert "backup_model_name" in _columns(db_path, "ai_reply_settings")
        assert "fallback_reply" in _columns(db_path, "ai_reply_settings")
        assert "sales_stage" in _columns(db_path, "auto_reply_message_logs")

        conn = sqlite3.connect(db_path)
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
        finally:
            conn.close()
        assert {"ai_call_logs", "llm_capability_cache", "sales_stage_events"} <= tables
    finally:
        manager.close()


def test_active_lessons_stage_filter(tmp_path):
    db_path = tmp_path / "lessons.db"
    manager = DBManager(db_path=str(db_path))
    try:
        assert manager.add_lesson(
            "cookie-1", "item-1", "强调性价比，引导下单", "reply_strategy", "[]",
            sales_stage="pre_sale",
        )
        assert manager.add_lesson(
            "cookie-1", "item-1", "先安抚，再说明退款流程", "reply_strategy", "[]",
            sales_stage="post_sale",
        )
        assert manager.add_lesson(
            "cookie-1", "item-1", "发货后告知物流单号", "reply_strategy", "[]",
        )

        pre_sale_lessons = manager.get_active_lessons(
            "cookie-1", "item-1", limit=5, sales_stage="pre_sale"
        )
        texts = [lesson["lesson_text"] for lesson in pre_sale_lessons]
        assert "强调性价比，引导下单" in texts
        assert "先安抚，再说明退款流程" not in texts
        assert "发货后告知物流单号" not in texts
    finally:
        manager.close()


def test_recent_conversations_include_sales_stage(tmp_path):
    db_path = tmp_path / "conversations.db"
    manager = DBManager(db_path=str(db_path))
    try:
        with manager.lock:
            manager.conn.execute(
                """
                INSERT INTO ai_conversations
                (cookie_id, chat_id, user_id, item_id, role, content, intent, sales_stage)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("cookie-1", "chat-1", "buyer-1", "item-1", "user", "能便宜点吗", "price", "pre_sale"),
            )
            manager.conn.commit()

        conversations = manager.get_recent_conversations("1970-01-01 00:00:00")
        assert conversations[-1]["sales_stage"] == "pre_sale"
    finally:
        manager.close()


def test_order_signals_use_latest_order_for_refund(tmp_path):
    db_path = tmp_path / "orders.db"
    manager = DBManager(db_path=str(db_path))
    try:
        with manager.lock:
            cursor = manager.conn.cursor()
            # 旧的已退款订单
            cursor.execute(
                """
                INSERT INTO orders
                (order_id, item_id, buyer_id, order_status, cookie_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, datetime('now', '-2 days'), datetime('now', '-2 days'))
                """,
                ("order-old", "item-1", "buyer-1", "交易关闭", "cookie-1"),
            )
            # 新的已付款订单：不应再被旧退款订单拖入退款阶段
            cursor.execute(
                """
                INSERT INTO orders
                (order_id, item_id, buyer_id, order_status, cookie_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, datetime('now'), datetime('now'))
                """,
                ("order-new", "item-2", "buyer-1", "待发货", "cookie-1"),
            )
            manager.conn.commit()

        signals = manager.get_order_signals("cookie-1", "buyer-1")
        assert signals["has_paid_order"] is True
        assert signals["has_refund_order"] is False
        assert signals["latest_status"] == "待发货"
    finally:
        manager.close()


def test_order_signals_ignore_stale_refund_status(tmp_path):
    db_path = tmp_path / "stale_orders.db"
    manager = DBManager(db_path=str(db_path))
    try:
        with manager.lock:
            manager.conn.execute(
                """
                INSERT INTO orders
                (order_id, item_id, buyer_id, order_status, cookie_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, datetime('now', '-60 days'), datetime('now', '-60 days'))
                """,
                ("order-old-refund", "item-1", "buyer-1", "交易关闭", "cookie-1"),
            )
            manager.conn.commit()

        signals = manager.get_order_signals("cookie-1", "buyer-1")
        assert signals["has_refund_order"] is False
        assert signals["has_paid_order"] is False
    finally:
        manager.close()


def test_ai_reply_settings_roundtrip_new_fields(tmp_path):
    db_path = tmp_path / "settings.db"
    manager = DBManager(db_path=str(db_path))
    try:
        assert manager.save_ai_reply_settings("cookie-1", {
            "ai_enabled": True,
            "model_name": "qwen-plus",
            "api_key": "key",
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "backup_model_name": "backup-model",
            "backup_api_key": "backup-key",
            "backup_base_url": "https://backup.example.com/v1",
            "extra_body_json": '{"top_p": 0.9}',
            "fallback_reply": "稍等，我确认一下",
            "banned_words": "内部提示,微信",
            "reasoning_model": True,
            "request_timeout": 45,
            "max_reply_tokens": 800,
            "temperature": 0.3,
        })
        settings = manager.get_ai_reply_settings("cookie-1")
        assert settings["model_name"] == "qwen-plus"
        assert settings["backup_model_name"] == "backup-model"
        assert settings["extra_body_json"] == '{"top_p": 0.9}'
        assert settings["fallback_reply"] == "稍等，我确认一下"
        assert settings["banned_words"] == "内部提示,微信"
        assert settings["reasoning_model"] is True
        assert settings["request_timeout"] == 45
        assert settings["max_reply_tokens"] == 800
        assert settings["temperature"] == 0.3

        assert manager.save_ai_reply_settings("cookie-1", {
            "banned_words": "新禁用词",
            "reasoning_model": False,
            "temperature": 0.5,
        })
        updated = manager.get_ai_reply_settings("cookie-1")
        assert updated["banned_words"] == "新禁用词"
        assert updated["reasoning_model"] is False
        assert updated["temperature"] == 0.5
    finally:
        manager.close()


def test_ai_call_stats_percentiles_and_empty_rate(tmp_path):
    manager = DBManager(db_path=str(tmp_path / "ai_stats.db"))
    try:
        for latency in (100, 200, 300):
            assert manager.add_ai_call_log(
                cookie_id="cookie-1", provider="openai", model="m1",
                latency_ms=latency, success=True,
            )
        assert manager.add_ai_call_log(
            cookie_id="cookie-1", provider="openai", model="m1",
            success=False, error_type="empty_response",
        )
        stats = manager.get_ai_call_stats("cookie-1", days=7)
        assert stats["total"] == 4
        assert stats["empty_responses"] == 1
        assert stats["empty_rate"] == 0.25
        assert stats["latency_p50_ms"] == 200
        assert stats["latency_p95_ms"] == 300
        assert stats["top_failing_models"] == [{"model": "m1", "failures": 1}]
    finally:
        manager.close()


def test_version_tuple_compares_numerically():
    """版本号按整数元组比较：'1.10' 必须高于 '1.2'（字符串比较会判反）。"""
    assert DBManager._version_tuple("1.10") > DBManager._version_tuple("1.2")
    assert DBManager._version_tuple("1.6") == (1, 6)
    assert DBManager._version_tuple("1.0") < DBManager._version_tuple("1.1")


def test_init_db_adds_notify_types_to_legacy_database(tmp_path):
    """回归：db_version>=1.1 且 message_notifications 缺 notify_types 的老库，
    init_db 必须无条件补列。

    该列的 ALTER 曾只在 update_admin_user_id（仅 db_version=='1.0' 时才被调用）
    里执行，1.1+ 的老库永远补不上，get_account_notifications 持续报
    "no such column: mn.notify_types"。
    """
    db_path = tmp_path / "legacy_notify.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE system_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                description TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            INSERT INTO system_settings (key, value, description)
            VALUES ('db_version', '1.6', '数据库版本号');

            -- D1 功能之前的老结构：没有 notify_types 列
            CREATE TABLE message_notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cookie_id TEXT NOT NULL,
                channel_id INTEGER NOT NULL,
                enabled BOOLEAN DEFAULT TRUE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        conn.commit()
    finally:
        conn.close()

    manager = DBManager(db_path=str(db_path))
    try:
        assert "notify_types" in _columns(str(db_path), "message_notifications")

        # 补列后，读取账号通知配置的 SQL 能正常执行（原来会报 no such column）
        with manager.lock:
            cursor = manager.conn.cursor()
            cursor.execute(
                "INSERT INTO notification_channels (name, type, config) VALUES (?, ?, ?)",
                ("测试渠道", "qq", "{}"),
            )
            channel_id = cursor.lastrowid
            cursor.execute(
                "INSERT INTO message_notifications (cookie_id, channel_id) VALUES (?, ?)",
                ("cookie-legacy", channel_id),
            )
            manager.conn.commit()

        notifications = manager.get_account_notifications("cookie-legacy")
        assert len(notifications) == 1
        # 老行由 ALTER 的 DEFAULT 回填
        assert notifications[0]["notify_types"] == "chat,delivery,account"
    finally:
        manager.close()
