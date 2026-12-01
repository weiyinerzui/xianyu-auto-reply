"""自动回复暂停管理（会话级 / AI 专用）。

两类暂停
--------
1. **会话级暂停**（旧行为）：键为 ``(cookie_id, chat_id)``，命中后该会话的
   自动回复（关键词、默认回复、AI）全部停手，用于「我正在手打，别插嘴」。
2. **AI 专用暂停**（按 账号 + 买家 + 商品）：只停 AI 生成，关键词与默认回复
   照常生效。之所以需要买家上下文，是因为卖家自己发出的消息只带卖家 ID，
   拿不到买家，所以必须在买家的消息到达时先记下来（``remember_buyer_context``）。

隔离要求
--------
暂停必须按账号隔离。早期实现只用 ``chat_id`` 作键，而 ``chat_id`` 的字符串
形态通常是 ``userId@goofish``（会话 ID 与买家 ID 一致），于是账号 A 与买家 X
手动说话，会把账号 B 与同一买家 X 的自动回复一起静音。现在键里必须带
``cookie_id``。

内存模型
--------
本项目是单进程单事件循环（uvicorn 跑在同一进程的线程里，但暂停表的读写都发生
在 asyncio 任务中），因此这里不加锁；所有方法都做惰性过期清理，另提供
``cleanup_expired_pauses()`` 供后台清理循环定期调用，并对条目数做上限保护，
避免长跑进程内存无界增长。
"""

from __future__ import annotations

import time

from loguru import logger

# 卖家手动回复后默认暂停 AI 的时长（分钟），与数据库设置项默认值保持一致
DEFAULT_MANUAL_PAUSE_MINUTES = 10
# 买家上下文保留时长：超过即视为过期（卖家手动回复通常发生在几分钟内）
BUYER_CONTEXT_TTL_SECONDS = 24 * 60 * 60
# 各表条目上限，防止长跑进程内存无界增长
MAX_PAUSED_CHATS = 2000
MAX_PAUSED_AI_CONTEXTS = 2000
MAX_BUYER_CONTEXTS = 2000


class AutoReplyPauseManager:
    """自动回复暂停管理器（按账号隔离，支持只暂停 AI）。"""

    def __init__(self) -> None:
        # key: (cookie_id, chat_id) -> 暂停截止时间戳
        self.paused_chats: dict[tuple[str, str], float] = {}
        # key: (cookie_id, buyer_id, item_id) -> 暂停截止时间戳
        self.paused_ai_contexts: dict[tuple[str, str, str], float] = {}
        # key: (cookie_id, chat_id) -> (buyer_id, item_id, 记录时间戳)
        self.buyer_contexts: dict[tuple[str, str], tuple[str, str, float]] = {}

    # ==================== 会话级暂停 ====================

    def pause_chat(self, chat_id: str, cookie_id: str, minutes: int | None = None) -> None:
        """暂停指定会话的全部自动回复。

        Args:
            chat_id: 会话 ID
            cookie_id: 账号 ID（必须参与键，否则会跨账号误伤）
            minutes: 暂停分钟数；None 表示读取账号的 ``pause_duration`` 设置
        """
        chat_key = str(chat_id or "").strip()
        cookie_key = str(cookie_id or "").strip()
        if not chat_key or not cookie_key:
            return

        if minutes is None:
            minutes = self._load_pause_minutes(cookie_key)
        if not minutes or minutes <= 0:
            logger.info(f"【{cookie_key}】手动发出消息，但暂停时间设置为0，不暂停自动回复")
            return

        pause_until = time.time() + int(minutes) * 60
        self.paused_chats[(cookie_key, chat_key)] = pause_until
        self._trim(self.paused_chats, MAX_PAUSED_CHATS)

        end_time = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(pause_until))
        logger.info(
            f"【{cookie_key}】检测到手动发出消息，chat_id {chat_key} 自动回复暂停{minutes}分钟，"
            f"恢复时间: {end_time}"
        )

    def is_chat_paused(self, chat_id: str, cookie_id: str) -> bool:
        """检查指定账号的指定会话是否处于暂停状态。"""
        key = (str(cookie_id or ""), str(chat_id or ""))
        pause_until = self.paused_chats.get(key)
        if not pause_until:
            return False
        if time.time() >= pause_until:
            self.paused_chats.pop(key, None)
            return False
        return True

    def get_remaining_pause_time(self, chat_id: str, cookie_id: str) -> int:
        """获取会话剩余暂停秒数（已过期返回 0）。"""
        key = (str(cookie_id or ""), str(chat_id or ""))
        pause_until = self.paused_chats.get(key)
        if not pause_until:
            return 0
        remaining = max(0, int(pause_until - time.time()))
        if remaining == 0:
            self.paused_chats.pop(key, None)
        return remaining

    # ==================== 买家上下文 ====================

    def remember_buyer_context(
        self, chat_id: str, cookie_id: str, buyer_id: str, item_id: str
    ) -> None:
        """记住买家发来消息时的 (买家, 商品) 上下文。"""
        chat_key = str(chat_id or "").strip()
        cookie_key = str(cookie_id or "").strip()
        buyer_key = str(buyer_id or "").strip()
        item_key = str(item_id or "").strip()
        if not chat_key or not cookie_key or not buyer_key or not item_key:
            return
        self.buyer_contexts[(cookie_key, chat_key)] = (buyer_key, item_key, time.time())
        self._trim(self.buyer_contexts, MAX_BUYER_CONTEXTS)

    def get_buyer_context(self, chat_id: str, cookie_id: str) -> tuple[str, str] | None:
        """读取未过期的买家上下文，返回 ``(buyer_id, item_id)``。"""
        key = (str(cookie_id or ""), str(chat_id or ""))
        context = self.buyer_contexts.get(key)
        if not context:
            return None
        buyer_id, item_id, recorded_at = context
        if time.time() - recorded_at >= BUYER_CONTEXT_TTL_SECONDS:
            self.buyer_contexts.pop(key, None)
            return None
        return buyer_id, item_id

    # ==================== AI 专用暂停 ====================

    def pause_ai(
        self, cookie_id: str, buyer_id: str, item_id: str, minutes: int
    ) -> bool:
        """按 账号 + 买家 + 商品 暂停 AI 生成。"""
        cookie_key = str(cookie_id or "").strip()
        buyer_key = str(buyer_id or "").strip()
        item_key = str(item_id or "").strip()
        if not cookie_key or not buyer_key or minutes is None or int(minutes) <= 0:
            return False

        pause_until = time.time() + int(minutes) * 60
        key = (cookie_key, buyer_key, item_key)
        self.paused_ai_contexts[key] = pause_until
        self._trim(self.paused_ai_contexts, MAX_PAUSED_AI_CONTEXTS)

        end_time = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(pause_until))
        logger.info(
            f"【{cookie_key}】暂停AI回复：buyer_id={buyer_key}, item_id={item_key or '-'}, "
            f"时长={minutes}分钟，恢复时间: {end_time}"
        )
        return True

    def pause_ai_for_manual_message(
        self, chat_id: str, cookie_id: str, item_id: str, minutes: int
    ) -> tuple[str, str] | None:
        """卖家手动发出消息后，按该会话的买家上下文暂停 AI。

        Returns:
            ``(buyer_id, item_id)`` 表示已暂停；``None`` 表示没有可用上下文，
            调用方应自行决定是否退化为整会话暂停。
        """
        context = self.get_buyer_context(chat_id, cookie_id)
        if not context:
            logger.info(
                f"【{cookie_id}】人工回复暂停AI未生效：未找到会话 {chat_id} 的买家上下文"
            )
            return None

        buyer_key, context_item_id = context
        item_key = str(item_id or context_item_id).strip() or context_item_id
        if not self.pause_ai(cookie_id, buyer_key, item_key, minutes):
            return None
        return buyer_key, item_key

    def get_remaining_ai_pause_time(self, cookie_id: str, buyer_id: str, item_id: str) -> int:
        """获取 AI 专用暂停的剩余秒数（已过期返回 0）。"""
        key = (str(cookie_id or ""), str(buyer_id or ""), str(item_id or ""))
        pause_until = self.paused_ai_contexts.get(key)
        if not pause_until:
            return 0
        remaining = max(0, int(pause_until - time.time()))
        if remaining == 0:
            self.paused_ai_contexts.pop(key, None)
        return remaining

    def is_ai_reply_paused(self, cookie_id: str, buyer_id: str, item_id: str) -> bool:
        """检查指定买家与商品是否仍在 AI 专用暂停期内。"""
        return self.get_remaining_ai_pause_time(cookie_id, buyer_id, item_id) > 0

    # ==================== 清理 ====================

    def cleanup_expired_pauses(self) -> None:
        """清理所有过期条目（由后台清理循环定期调用）。"""
        now = time.time()

        expired_chats = [key for key, until in self.paused_chats.items() if now >= until]
        for key in expired_chats:
            del self.paused_chats[key]

        expired_ai = [key for key, until in self.paused_ai_contexts.items() if now >= until]
        for key in expired_ai:
            del self.paused_ai_contexts[key]

        stale_contexts = [
            key
            for key, (_, _, recorded_at) in self.buyer_contexts.items()
            if now - recorded_at >= BUYER_CONTEXT_TTL_SECONDS
        ]
        for key in stale_contexts:
            del self.buyer_contexts[key]

        if expired_chats or expired_ai or stale_contexts:
            logger.debug(
                f"[暂停管理] 清理过期记录：会话{len(expired_chats)}条、"
                f"AI{len(expired_ai)}条、买家上下文{len(stale_contexts)}条"
            )

    # ==================== 内部工具 ====================

    @staticmethod
    def _trim(store: dict, max_entries: int) -> None:
        """条目数超上限时丢弃最早写入的条目。"""
        while len(store) > max_entries:
            store.pop(next(iter(store)))

    @staticmethod
    def _load_pause_minutes(cookie_id: str) -> int:
        """读取账号级暂停时长（分钟），读取失败回退默认 10 分钟。"""
        try:
            from db_manager import db_manager

            return int(db_manager.get_cookie_pause_duration(cookie_id))
        except Exception as exc:  # pragma: no cover - 依赖数据库，异常路径兜底
            logger.error(f"获取账号 {cookie_id} 暂停时间失败: {exc}，使用默认10分钟")
            return DEFAULT_MANUAL_PAUSE_MINUTES


# 全局单例：整个进程共用一个暂停表（键里已带 cookie_id 做隔离）
pause_manager = AutoReplyPauseManager()
