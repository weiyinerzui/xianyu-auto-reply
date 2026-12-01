"""Phase 3 商品记忆库：迁移、FAQ 聚合、知识库与漏斗测试。"""

import sqlite3

from db_manager import DBManager
from utils.knowledge_base_builder import build_item_kb


def _columns(db_path, table):
    conn = sqlite3.connect(db_path)
    try:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    finally:
        conn.close()


def test_phase3_migration_adds_columns_and_tables(tmp_path):
    db_path = tmp_path / "phase3.db"
    manager = DBManager(db_path=str(db_path))
    try:
        assert "banned_words" in _columns(db_path, "ai_reply_settings")
        assert "reasoning_model" in _columns(db_path, "ai_reply_settings")
        assert "request_timeout" in _columns(db_path, "ai_reply_settings")
        assert "max_reply_tokens" in _columns(db_path, "ai_reply_settings")
        assert "temperature" in _columns(db_path, "ai_reply_settings")
        assert "sales_stage" in _columns(db_path, "knowledge_suggestions")
        assert "ask_count" in _columns(db_path, "knowledge_suggestions")
        assert "kb_version" in _columns(db_path, "item_info")

        conn = sqlite3.connect(db_path)
        try:
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
        finally:
            conn.close()
        assert {"item_faq_stats", "conversation_outcomes", "memory_evolution_state"} <= tables
    finally:
        manager.close()


def test_add_suggestion_deduplicates_and_counts(tmp_path):
    manager = DBManager(db_path=str(tmp_path / "suggestions.db"))
    try:
        assert manager.add_suggestion(
            "cookie-1", "item-1", "能便宜点吗", "可以小刀", "[]", sales_stage="pre_sale"
        )
        assert manager.add_suggestion(
            "cookie-1", "item-1", "能便宜点呀", "可以小刀", "[]", sales_stage="pre_sale"
        )

        suggestions = manager.get_knowledge_suggestions(
            "cookie-1", item_id="item-1", status="pending"
        )
        assert len(suggestions) == 1
        assert suggestions[0]["ask_count"] == 2

        faq_rows = manager.get_faq_stats("cookie-1", item_id="item-1")
        assert len(faq_rows) == 1
        assert faq_rows[0]["ask_count"] == 2
        assert faq_rows[0]["sales_stage"] == "pre_sale"
    finally:
        manager.close()


def test_rebuild_faq_stats_merges_normalized_questions(tmp_path):
    manager = DBManager(db_path=str(tmp_path / "rebuild.db"))
    try:
        with manager.lock:
            cursor = manager.conn.cursor()
            for question in ("能便宜点吗", "能便宜点呀", "什么时候发货"):
                cursor.execute(
                    """
                    INSERT INTO knowledge_suggestions
                    (cookie_id, item_id, question, suggested_answer, sales_stage, status, ask_count)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    ("cookie-1", "item-1", question, "建议回答", "pre_sale", "pending", 1),
                )
            manager.conn.commit()

        result = manager.rebuild_faq_stats("cookie-1")
        assert result["questions"] == 2

        rows = manager.get_faq_stats("cookie-1", item_id="item-1")
        assert len(rows) == 2
        assert sum(row["ask_count"] for row in rows) == 3
        assert any(row["question"] == "什么时候发货" and row["ask_count"] == 1 for row in rows)
    finally:
        manager.close()


def test_approve_suggestion_syncs_faq_status(tmp_path):
    manager = DBManager(db_path=str(tmp_path / "approve.db"))
    try:
        manager.add_suggestion(
            "cookie-1", "item-1", "什么时候发货", "48 小时内发货", "[]", sales_stage="pre_sale"
        )
        suggestion = manager.get_knowledge_suggestions("cookie-1", status="pending")[0]
        assert manager.update_suggestion_status(suggestion["id"], "approved")

        faq_rows = manager.get_faq_stats("cookie-1", item_id="item-1")
        assert faq_rows[0]["status"] == "approved"
    finally:
        manager.close()


def test_rebuild_faq_stats_preserves_rejected_status(tmp_path):
    manager = DBManager(db_path=str(tmp_path / "rejected.db"))
    try:
        manager.add_suggestion(
            "cookie-1", "item-1", "能便宜多少", "不议价", "[]", sales_stage="pre_sale"
        )
        suggestion = manager.get_knowledge_suggestions("cookie-1", status="pending")[0]
        assert manager.update_suggestion_status(suggestion["id"], "rejected")

        manager.rebuild_faq_stats("cookie-1")
        rows = manager.get_faq_stats("cookie-1", item_id="item-1")
        assert rows and rows[0]["status"] == "rejected"
    finally:
        manager.close()


def test_conversation_outcome_refund_has_priority(tmp_path):
    manager = DBManager(db_path=str(tmp_path / "outcomes.db"))
    try:
        assert manager.record_conversation_outcome(
            "cookie-1", "chat-1", "converted", item_id="item-1",
            order_id="order-1", amount=100,
        )
        assert manager.record_conversation_outcome(
            "cookie-1", "chat-1", "refund", item_id="item-1",
            order_id="order-1", amount=100,
        )
        # 退款后即使再收到成交信号，也应保留退款结果
        assert manager.record_conversation_outcome(
            "cookie-1", "chat-1", "converted", item_id="item-1",
            order_id="order-1", amount=100,
        )

        funnel = manager.get_conversation_funnel("cookie-1")
        assert funnel["total"] == 1
        assert funnel["refund"] == 1
        assert funnel["converted"] == 0
    finally:
        manager.close()


def test_order_outcome_without_chat_id_is_recorded(tmp_path):
    manager = DBManager(db_path=str(tmp_path / "order-outcome.db"))
    try:
        # 订单状态归因拿不到 chat_id，只能用 order_id 作为幂等键
        assert manager.record_conversation_outcome(
            "cookie-1", "", "converted", item_id="item-1",
            order_id="order-1", order_status="已完成", amount=100,
        )
        assert manager.record_conversation_outcome(
            "cookie-1", "", "refund", item_id="item-1",
            order_id="order-2", order_status="已退款", amount=100,
        )
        # 相同订单重复上报不重复计数
        assert manager.record_conversation_outcome(
            "cookie-1", "", "converted", item_id="item-1",
            order_id="order-1", amount=100,
        )

        funnel = manager.get_conversation_funnel("cookie-1")
        assert funnel["total"] == 2
        assert funnel["converted"] == 1
        assert funnel["refund"] == 1
    finally:
        manager.close()


def test_order_status_feedback_records_conversion_and_refund(monkeypatch):
    import order_status_handler as osh
    from db_manager import db_manager as singleton

    handler = osh.OrderStatusHandler()
    captured = {}

    def fake_record(**kwargs):
        captured.update(kwargs)
        return True

    monkeypatch.setattr(
        singleton, "get_order_by_id",
        lambda order_id: {"buyer_id": "buyer-1", "item_id": "item-1", "amount": "¥100"},
    )
    monkeypatch.setattr(singleton, "record_conversation_outcome", fake_record)
    monkeypatch.setattr(
        singleton, "get_customer_type_for_order", lambda *args, **kwargs: None
    )

    handler._feedback_strategy_status("order-1", "cookie-1", "pending_ship")
    assert captured["outcome"] == "converted"
    assert captured["chat_id"] == ""
    assert captured["order_id"] == "order-1"
    assert captured["amount"] == 100.0

    captured.clear()
    handler._feedback_strategy_status("order-1", "cookie-1", "cancelled")
    assert captured["outcome"] == "refund"


def test_recent_conversations_id_cursor_handles_same_timestamp(tmp_path):
    manager = DBManager(db_path=str(tmp_path / "cursor-boundary.db"))
    try:
        with manager.lock:
            cursor = manager.conn.cursor()
            for index in range(3):
                cursor.execute(
                    '''
                    INSERT INTO ai_conversations
                    (cookie_id, chat_id, user_id, item_id, role, content, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ''',
                    ("cookie-1", "chat-1", "buyer-1", "item-1", "user",
                     f"消息{index}", "2026-01-01 00:00:00"),
                )
            manager.conn.commit()

        first_page = manager.get_recent_conversations(
            "2026-01-01 00:00:00", limit=2
        )
        assert len(first_page) == 2
        second_page = manager.get_recent_conversations(
            "2026-01-01 00:00:00", limit=2, after_id=first_page[-1]["id"]
        )
        # 同一秒内的后续消息不能被跳过
        assert len(second_page) == 1
        assert second_page[0]["id"] > first_page[-1]["id"]
    finally:
        manager.close()


def test_memory_evolution_cursor_persists(tmp_path):
    manager = DBManager(db_path=str(tmp_path / "cursor.db"))
    try:
        assert manager.save_memory_evolution_cursor("2026-01-01 00:00:00", 42)
        cursor = manager.get_memory_evolution_cursor()
        assert cursor["last_run_at"] == "2026-01-01 00:00:00"
        assert cursor["last_conversation_id"] == 42
    finally:
        manager.close()


def test_knowledge_base_builder_dedupes_and_sanitizes():
    item_info = {
        "item_id": "item-1",
        "item_title": "测试商品",
        "item_price": "100",
        "item_description": "商品描述",
        "knowledge_base": "【AI建议】\nQ: 旧问题\nA: 旧回答\n【人工知识库】\n人工补充说明",
    }
    faq_rows = [
        {"question": "能便宜点吗", "suggested_answer": "可以小刀", "sales_stage": "pre_sale", "ask_count": 3, "status": "approved"},
        {"question": "能便宜点呀", "suggested_answer": "可以小刀", "sales_stage": "pre_sale", "ask_count": 1, "status": "pending"},
        {"question": "怎么退款", "suggested_answer": "在订单页申请", "sales_stage": "refund", "ask_count": 2, "status": "approved"},
    ]
    draft = build_item_kb(item_info, faq_rows)
    assert draft.version and len(draft.version) == 12
    assert "【售前必答】" in draft.text
    assert "【退款与异常】" in draft.text
    assert draft.faq_count >= 2
    assert draft.text.count("Q: 能便宜点吗") == 1
    assert "AI建议" not in draft.text
    assert "人工补充说明" in draft.text


def test_knowledge_base_builder_excludes_pending_by_default():
    item_info = {"item_title": "测试商品", "item_price": "100"}
    faq_rows = [
        {"question": "已审核问题", "suggested_answer": "已审核回答", "sales_stage": "pre_sale", "status": "approved"},
        {"question": "未审核问题", "suggested_answer": "未审核回答", "sales_stage": "pre_sale", "status": "pending"},
    ]
    approved_only = build_item_kb(item_info, faq_rows)
    assert "已审核问题" in approved_only.text
    assert "未审核问题" not in approved_only.text

    with_pending = build_item_kb(item_info, faq_rows, include_pending=True)
    assert "未审核问题" in with_pending.text


def test_knowledge_base_rebuild_is_idempotent():
    item_info = {
        "item_title": "测试商品",
        "item_price": "100",
        "knowledge_base": "【人工知识库】\n人工补充说明",
    }
    faq_rows = [
        {"question": "能便宜点吗", "suggested_answer": "可以小刀", "sales_stage": "pre_sale", "status": "approved"},
    ]
    first = build_item_kb(item_info, faq_rows)

    # 模拟发布后再次重建：生成内容不能整段变成“人工知识库”
    item_info["knowledge_base"] = first.text
    second = build_item_kb(item_info, faq_rows)
    assert second.text.count("【商品基础信息】") == 1
    assert second.text.count("【人工知识库】") == 1
    assert "人工补充说明" in second.text
    assert second.version == first.version
