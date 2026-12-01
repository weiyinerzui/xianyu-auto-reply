"""暂停管理单元测试：账号隔离 + 人工接管只停 AI。"""

import time

import pytest

from utils.reply_pause import AutoReplyPauseManager


@pytest.fixture()
def manager():
    return AutoReplyPauseManager()


def test_pause_is_isolated_per_account(manager):
    """账号 A 手动回复不能把账号 B 同一 chat_id 的自动回复一起静音。"""
    manager.pause_chat("chat-1", "account-A", minutes=10)

    assert manager.is_chat_paused("chat-1", "account-A") is True
    assert manager.is_chat_paused("chat-1", "account-B") is False
    assert manager.get_remaining_pause_time("chat-1", "account-B") == 0


def test_pause_zero_minutes_does_nothing(manager):
    manager.pause_chat("chat-1", "account-A", minutes=0)

    assert manager.is_chat_paused("chat-1", "account-A") is False


def test_expired_pause_is_cleaned_on_read(manager):
    manager.paused_chats[("account-A", "chat-1")] = time.time() - 1

    assert manager.is_chat_paused("chat-1", "account-A") is False
    assert ("account-A", "chat-1") not in manager.paused_chats


def test_manual_reply_pauses_ai_only(manager):
    """开启「只停 AI」后，暂停命中 AI，但会话级暂停不生效（关键词仍可用）。"""
    manager.remember_buyer_context("chat-1", "account-A", "buyer-1", "item-1")

    paused = manager.pause_ai_for_manual_message("chat-1", "account-A", "item-1", 10)

    assert paused == ("buyer-1", "item-1")
    assert manager.is_ai_reply_paused("account-A", "buyer-1", "item-1") is True
    assert manager.is_chat_paused("chat-1", "account-A") is False
    assert manager.get_remaining_ai_pause_time("account-A", "buyer-1", "item-1") > 0


def test_ai_pause_falls_back_to_remembered_item(manager):
    """人工回复消息没带 item_id 时，用买家上下文里的商品 ID。"""
    manager.remember_buyer_context("chat-1", "account-A", "buyer-1", "item-1")

    paused = manager.pause_ai_for_manual_message("chat-1", "account-A", "", 10)

    assert paused == ("buyer-1", "item-1")
    assert manager.is_ai_reply_paused("account-A", "buyer-1", "item-1") is True


def test_ai_pause_requires_buyer_context(manager):
    """没有买家上下文（卖家主动发起会话）时返回 None，由调用方决定退化策略。"""
    assert manager.pause_ai_for_manual_message("chat-unknown", "account-A", "item-1", 10) is None


def test_ai_pause_is_isolated_per_account_and_item(manager):
    manager.pause_ai("account-A", "buyer-1", "item-1", 10)

    assert manager.is_ai_reply_paused("account-B", "buyer-1", "item-1") is False
    assert manager.is_ai_reply_paused("account-A", "buyer-1", "item-2") is False
    assert manager.is_ai_reply_paused("account-A", "buyer-2", "item-1") is False


def test_stale_buyer_context_expires(manager, monkeypatch):
    manager.remember_buyer_context("chat-1", "account-A", "buyer-1", "item-1")
    key = ("account-A", "chat-1")
    buyer, item, _ = manager.buyer_contexts[key]
    manager.buyer_contexts[key] = (buyer, item, time.time() - 25 * 60 * 60)

    assert manager.get_buyer_context("chat-1", "account-A") is None
    assert key not in manager.buyer_contexts


def test_cleanup_removes_expired_entries(manager):
    now = time.time()
    manager.paused_chats[("account-A", "chat-1")] = now - 1
    manager.paused_ai_contexts[("account-A", "buyer-1", "item-1")] = now - 1

    manager.cleanup_expired_pauses()

    assert manager.paused_chats == {}
    assert manager.paused_ai_contexts == {}


def test_store_is_bounded(manager, monkeypatch):
    monkeypatch.setattr("utils.reply_pause.MAX_PAUSED_CHATS", 3)

    for index in range(5):
        manager.pause_chat(f"chat-{index}", "account-A", minutes=10)

    assert len(manager.paused_chats) == 3
    # 最早写入的被丢弃，最近的仍在
    assert ("account-A", "chat-0") not in manager.paused_chats
    assert ("account-A", "chat-4") in manager.paused_chats
