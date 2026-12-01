"""闲鱼官方机器人 / 系统通知识别与拦截（B8）。

为什么要拦：官方机器人（``2223046249624``）和系统通知（``2222880673631``）
会主动发消息，如果进入通用回复流程，轻则自问自答，重则被平台判定异常。
它们不是买家，任何自动回复都没有意义。

实现要点：
- ID 统一归一（去空白、去 ``@goofish`` 后缀）；
- 内置两个不可关闭的 ID，另允许通过 ``system_settings.blocked_message_ids``
  追加（逗号/空白分隔），读取带 60 秒缓存；
- 两个拦截点：``handle_message`` 解析完报文后按发送者/接收者拦截，
  ``send_msg`` 发送前再按 ``toid`` 拦一次，防止别处直接把消息发给机器人；
- 递归解析带深度上限，异常一律按「不拦截」降级，不能把正常买家消息吞掉。
"""

from __future__ import annotations

import threading
import time
from typing import Any, FrozenSet, Iterator, Optional, Tuple

from loguru import logger

# 平台官方机器人 / 系统通知，固定拦截，不提供关闭入口
OFFICIAL_BOT_IDS = frozenset({'2223046249624'})
SYSTEM_NOTICE_IDS = frozenset({'2222880673631'})
BUILTIN_BLOCKED_IDS = OFFICIAL_BOT_IDS | SYSTEM_NOTICE_IDS

# 允许追加的配置项
EXTRA_IDS_SETTING_KEY = 'blocked_message_ids'
EXTRA_IDS_TTL_SECONDS = 60
# 报文递归深度上限：闲鱼报文层级不深，超过基本是脏数据
MAX_WALK_DEPTH = 6

# 报文里可能承载发送者/接收者的字段名
_SENDER_KEYS = frozenset({
    'senderUserId', 'senderId', 'sender_user_id',
    'senderUid', 'senderUidStr',
    'buyer_id', 'buyerId',
    'toid', 'to_user_id', 'receiverUserId',
})
_RECEIVER_KEYS = frozenset({'actualReceivers'})


def normalize_id(value: Any) -> str:
    """归一账号 ID：去空白、去 ``@goofish`` 后缀。"""
    if value is None:
        return ''
    text = str(value).strip()
    if not text:
        return ''
    lower = text.lower()
    suffix = '@goofish'
    if lower.endswith(suffix):
        text = text[: -len(suffix)].strip()
    return text


def parse_extra_ids(raw: Optional[str]) -> FrozenSet[str]:
    """解析配置里的追加 ID（逗号、分号、空白、换行分隔）。"""
    if not raw:
        return frozenset()
    normalized = str(raw).replace(',', ' ').replace(';', ' ').replace('\n', ' ')
    return frozenset(
        item for item in (normalize_id(part) for part in normalized.split()) if item
    )


_cache_lock = threading.Lock()
_cache: Tuple[float, FrozenSet[str]] = (0.0, frozenset())


def get_extra_blocked_ids(force_refresh: bool = False) -> FrozenSet[str]:
    """读取 ``system_settings.blocked_message_ids``（60 秒缓存）。"""
    global _cache
    now = time.monotonic()
    with _cache_lock:
        cached_at, cached_value = _cache
        if not force_refresh and cached_at and now - cached_at < EXTRA_IDS_TTL_SECONDS:
            return cached_value

    try:
        from db_manager import db_manager
        raw = db_manager.get_system_setting(EXTRA_IDS_SETTING_KEY)
        value = parse_extra_ids(raw)
    except Exception as e:  # pragma: no cover - 配置读取失败按无追加处理
        logger.warning(f"读取追加拦截 ID 失败，按内置集合处理: {e}")
        value = frozenset()

    with _cache_lock:
        _cache = (now, value)
    return value


def clear_cache() -> None:
    """清空缓存（配置更新后或测试用）。"""
    global _cache
    with _cache_lock:
        _cache = (0.0, frozenset())


def get_blocked_ids(force_refresh: bool = False) -> FrozenSet[str]:
    """内置 ID + 配置追加 ID。"""
    return BUILTIN_BLOCKED_IDS | get_extra_blocked_ids(force_refresh=force_refresh)


def is_blocked_sender(*values: Any) -> bool:
    """任一 ID 命中拦截集合即返回 True。"""
    blocked = get_blocked_ids()
    if not blocked:
        return False
    for value in values:
        if normalize_id(value) in blocked:
            return True
    return False


def _iter_receiver_ids(value: Any) -> Iterator[Any]:
    """``actualReceivers`` 可能是字符串列表，也可能是 ``[{"id": ...}]``。"""
    if isinstance(value, (str, int)):
        yield value
        return
    if isinstance(value, dict):
        for key in ('id', 'uid', 'userId', 'userIdStr', 'receiverId', 'toid'):
            if key in value:
                yield value[key]
        return
    if isinstance(value, (list, tuple, set)):
        for item in value:
            yield from _iter_receiver_ids(item)


def _walk_message(obj: Any, depth: int = 0) -> Iterator[Any]:
    if depth > MAX_WALK_DEPTH:
        return
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in _RECEIVER_KEYS:
                for receiver in _iter_receiver_ids(value):
                    yield from _walk_message(receiver, depth + 1)
            elif key in _SENDER_KEYS:
                yield from _walk_message(value, depth + 1)
            elif isinstance(value, (dict, list, tuple)):
                yield from _walk_message(value, depth + 1)
    elif isinstance(obj, (list, tuple, set)):
        for item in obj:
            yield from _walk_message(item, depth + 1)
    elif isinstance(obj, (str, int)):
        yield obj


def message_targets_blocked_account(message: Any) -> bool:
    """报文级判断：发送者或 actualReceivers 是否命中官方机器人/系统通知。"""
    if not isinstance(message, dict):
        return False
    try:
        blocked = BUILTIN_BLOCKED_IDS | get_extra_blocked_ids()
        if not blocked:
            return False
        for candidate in _walk_message(message):
            if normalize_id(candidate) in blocked:
                return True
        return False
    except Exception as e:  # pragma: no cover - 异常按不拦截降级
        logger.warning(f"官方账号报文判断失败，按正常消息处理: {e}")
        return False
