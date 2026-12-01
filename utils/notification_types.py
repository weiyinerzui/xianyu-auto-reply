"""通知事件类型公共定义与校验（D1，参照上游 common/services/notification_types.py）

功能：
1. 统一通知事件类型的取值和固定顺序（本项目只做 chat/delivery/account 三种，
   不引入上游为商品监控准备的 monitor 类型）
2. 严格校验新写入的通知类型（账号绑定级）
3. 兼容读取历史缺失或异常配置，避免升级后通知静默中断
"""
from __future__ import annotations

from collections.abc import Iterable

DEFAULT_NOTIFICATION_TYPES = ("chat", "delivery", "account")

# 通知事件类型中文标签（供前端提示与日志使用）
NOTIFICATION_TYPE_LABELS = {
    "chat": "聊天消息",
    "delivery": "自动发货",
    "account": "账号异常",
}

# 数据库存储的默认值（列默认值与此保持一致）
DEFAULT_NOTIFY_TYPES_TEXT = ",".join(DEFAULT_NOTIFICATION_TYPES)


class NotificationTypeValueError(ValueError):
    """通知事件类型取值不合法。"""


def normalize_notification_types(value: object) -> tuple[str, ...]:
    """严格校验并按固定顺序返回通知事件类型。

    Args:
        value: 逗号分隔字符串或通知类型集合。
    Returns:
        去重并按固定顺序排列的通知类型元组。
    Raises:
        NotificationTypeValueError: 类型格式错误、为空或包含未知值。
    """
    if isinstance(value, str):
        items = value.split(",")
    elif isinstance(value, Iterable) and not isinstance(value, (bytes, bytearray, dict)):
        items = list(value)
    else:
        raise NotificationTypeValueError("通知类型格式错误，请重新选择")

    normalized = [str(item).strip() for item in items if str(item).strip()]
    if not normalized:
        raise NotificationTypeValueError("请至少选择一种通知类型")

    invalid = sorted(set(normalized).difference(DEFAULT_NOTIFICATION_TYPES))
    if invalid:
        raise NotificationTypeValueError(f"通知类型包含不支持的值：{', '.join(invalid)}")

    selected = set(normalized)
    return tuple(item for item in DEFAULT_NOTIFICATION_TYPES if item in selected)


def resolve_stored_notification_types(value: object) -> tuple[tuple[str, ...], bool]:
    """兼容解析数据库中的历史通知类型配置。

    Returns:
        二元组：可用通知类型、是否因异常值回退为全类型。
        历史缺失值属于正常兼容场景，不标记为异常回退。
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return DEFAULT_NOTIFICATION_TYPES, False
    try:
        return normalize_notification_types(value), False
    except NotificationTypeValueError:
        return DEFAULT_NOTIFICATION_TYPES, True


def notification_type_enabled(stored_value: object, event_type: str) -> bool:
    """判断某个事件类型是否在存储的订阅配置中（发送侧短路用）。

    历史缺失/脏数据回退全类型，保证升级后通知不会静默中断。
    """
    types_tuple, _ = resolve_stored_notification_types(stored_value)
    return event_type in types_tuple


def format_notification_types(types: Iterable[str]) -> str:
    """把类型集合按固定顺序序列化为逗号分隔存储文本。"""
    try:
        return ",".join(normalize_notification_types(types))
    except NotificationTypeValueError:
        return DEFAULT_NOTIFY_TYPES_TEXT


__all__ = [
    "DEFAULT_NOTIFICATION_TYPES",
    "DEFAULT_NOTIFY_TYPES_TEXT",
    "NOTIFICATION_TYPE_LABELS",
    "NotificationTypeValueError",
    "format_notification_types",
    "normalize_notification_types",
    "notification_type_enabled",
    "resolve_stored_notification_types",
]
