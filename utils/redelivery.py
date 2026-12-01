"""自动补发货（A4）。

背景
----
本项目原先只有「发现」：定时任务把超时未发货的订单标出来，但不会补发。
上游用 Redis + MySQL 做了一套补发任务；这里按单机 SQLite 重建，只保留必要部分。

为什么扫 orders 而不是 auto_reply_message_logs
---------------------------------------------
`auto_reply_message_logs` 记录的是**自动回复**的发送结果（策略/关键词/AI），
自动发货内容由 `_handle_auto_delivery` 直接发送，根本不写这张表。
照字面扫它只会重发聊天回复，既不解决发货问题，还会给买家刷重复消息。
因此候选来源改为 `orders`：只取「已付款待发货 / 处理中」且未成功发货的订单。

护栏（重复发货 = 直接资损，这是本模块的核心）
--------------------------------------------
1. 状态白名单：只补 pending_ship / processing / 待发货；unknown（无付款证据）、
   已发货、已关闭、退款中一律不补。
2. 每单冷却 10 分钟，次数上限 3 次（都由 `orders.delivery_attempts` /
   `last_redelivery_at` 落库，进程重启也不会丢）。
3. 只补最近 24 小时内创建的订单，避免翻旧账。
4. 复用 `can_auto_delivery` 与 `delivery_sent_orders` 的进程内去重。
5. 成功即停：成功后走 `mark_delivery_sent`，订单状态变为 shipped，下次不再入选。
6. 每次尝试（成功/失败/原因）都回写订单行，便于人工追责。
7. 图片卡券需要在线 WebSocket 才能发送；账号不在线时按失败记账，不盲目重试。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from loguru import logger

# 每单最多补发 3 次；10 分钟冷却；只补最近 24 小时的订单；每轮最多处理 5 单
MAX_ATTEMPTS = 3
COOLDOWN_MINUTES = 10
MAX_AGE_HOURS = 24
BATCH_LIMIT = 5
# 单条消息发送超时：send_msg_once 会临时建连并等待服务端回包，必须有上限
SEND_TIMEOUT_SECONDS = 60
IMAGE_MARKER = "__IMAGE_SEND__"


@dataclass(frozen=True)
class RedeliveryResult:
    """一次补发的结果。

    attempted=False 表示被护栏拦下（不计入尝试次数）：例如已标记发货、
    账号不在线、仍在进程内冷却期。
    """

    attempted: bool
    success: bool
    reason: str = ""


def parse_image_marker(content: str) -> Optional[Tuple[Optional[int], str]]:
    """解析 `__IMAGE_SEND__<card_id>|<url>`，格式非法返回 None。"""
    if not content or not content.startswith(IMAGE_MARKER):
        return None
    payload = content[len(IMAGE_MARKER):]
    if not payload:
        return None
    card_id: Optional[int] = None
    image_url = payload
    if "|" in payload:
        card_id_str, image_url = payload.split("|", 1)
        try:
            card_id = int(card_id_str)
        except (TypeError, ValueError):
            card_id = None
    image_url = image_url.strip()
    if not image_url:
        return None
    return card_id, image_url


def _is_already_delivered(instance: Any, order_id: str) -> bool:
    """进程内去重：该订单已被标记发货。"""
    delivered = getattr(instance, "delivery_sent_orders", None) or set()
    return order_id in delivered


def _cooldown_allows(instance: Any, order_id: str) -> bool:
    checker = getattr(instance, "can_auto_delivery", None)
    if not callable(checker):
        return True
    try:
        return bool(checker(order_id))
    except Exception as exc:  # pragma: no cover - 防御性兜底
        logger.warning(f"补发货冷却检查失败({order_id})，按允许处理: {exc}")
        return True


async def _send_content(instance: Any, buyer_id: str, item_id: str, content: str) -> None:
    """发送发货内容（文本走临时连接，图片需要在线 WebSocket）。"""
    if content.startswith(IMAGE_MARKER):
        parsed = parse_image_marker(content)
        if parsed is None:
            raise ValueError("图片发货内容格式非法")
        card_id, image_url = parsed
        ws = getattr(instance, "ws", None)
        if ws is None or getattr(ws, "closed", False):
            raise RuntimeError("图片卡券需要账号在线连接，当前 WebSocket 不可用")
        await instance.send_image_msg(ws, buyer_id, buyer_id, image_url, card_id=card_id)
        return

    await asyncio.wait_for(
        instance.send_msg_once(buyer_id, item_id, content),
        timeout=SEND_TIMEOUT_SECONDS,
    )


async def redeliver_order(instance: Any, order: Dict[str, Any]) -> RedeliveryResult:
    """对一个订单执行一次补发。

    Args:
        instance: XianyuLive 实例（测试可传鸭子类型替身）
        order: `db_manager.get_redelivery_candidates` 返回的订单字典
    """
    order_id = str(order.get("order_id") or "").strip()
    buyer_id = str(order.get("buyer_id") or "").strip()
    item_id = str(order.get("item_id") or "").strip()
    if not order_id or not buyer_id or not item_id:
        return RedeliveryResult(False, False, "订单信息不完整，跳过")

    if _is_already_delivered(instance, order_id):
        return RedeliveryResult(False, False, "订单已标记发货，跳过")
    if not _cooldown_allows(instance, order_id):
        return RedeliveryResult(False, False, "进程内发货冷却中，跳过")

    try:
        content = await instance._auto_delivery(item_id, None, order_id, buyer_id)
    except Exception as exc:
        logger.error(f"补发货获取内容异常({order_id}): {exc}")
        return RedeliveryResult(True, False, f"获取发货内容异常: {exc}")

    if not content:
        return RedeliveryResult(True, False, "未匹配到发货规则或获取发货内容失败")

    try:
        await _send_content(instance, buyer_id, item_id, content)
    except asyncio.TimeoutError:
        logger.error(f"补发货发送超时({order_id})")
        return RedeliveryResult(True, False, f"发送超时（>{SEND_TIMEOUT_SECONDS}s）")
    except Exception as exc:
        logger.error(f"补发货发送失败({order_id}): {exc}")
        return RedeliveryResult(True, False, f"发送失败: {exc}")

    # 成功即停：状态处理器会写 shipped，下一轮不再入选
    try:
        instance.mark_delivery_sent(order_id)
    except Exception as exc:  # pragma: no cover - 状态处理器异常不影响发货事实
        logger.error(f"补发成功但标记发货失败({order_id}): {exc}")

    logger.info(f"✅ 自动补发货成功: 订单 {order_id} -> 买家 {buyer_id}")
    return RedeliveryResult(True, True, "补发成功")


async def _process_candidate(order: Dict[str, Any], notes: list) -> str:
    """处理单个候选订单，返回 success / failed / skipped。"""
    from db_manager import db_manager
    from XianyuAutoAsync import XianyuLive

    order_id = str(order.get("order_id") or "")
    cookie_id = str(order.get("cookie_id") or "")
    instance = XianyuLive.get_instance(cookie_id) if cookie_id else None
    if instance is None:
        notes.append(f"{order_id}:账号未运行")
        return "skipped"

    try:
        result = await redeliver_order(instance, order)
    except Exception as e:  # pragma: no cover - redeliver_order 已内部兜底
        logger.error(f"[自动补发货] 订单 {order_id} 处理异常: {e}")
        result = RedeliveryResult(True, False, f"处理异常: {e}")

    if result.attempted:
        db_manager.record_redelivery_attempt(order_id, result.success, result.reason)
    if result.success:
        return "success"
    notes.append(f"{order_id}:{result.reason}")
    return "failed" if result.attempted else "skipped"


def _format_summary(counts: Dict[str, int], notes: list) -> str:
    summary = (
        f"补发成功 {counts.get('success', 0)} 单，"
        f"失败 {counts.get('failed', 0)} 单，"
        f"跳过 {counts.get('skipped', 0)} 单"
    )
    if notes:
        summary += "；" + "；".join(notes[:5])
    return summary


async def execute_redelivery() -> str:
    """定时任务入口：扫候选订单并逐个补发（单轮限量，失败不影响其他订单）。"""
    from db_manager import db_manager

    if db_manager.conn is None:
        return "数据库未初始化，跳过"

    try:
        candidates = db_manager.get_redelivery_candidates(
            limit=BATCH_LIMIT,
            cooldown_minutes=COOLDOWN_MINUTES,
            max_attempts=MAX_ATTEMPTS,
            max_age_hours=MAX_AGE_HOURS,
        )
    except Exception as e:
        logger.error(f"[自动补发货] 查询候选订单失败: {e}")
        return f"查询失败: {e}"

    if not candidates:
        return "无待补发订单"

    counts = {"success": 0, "failed": 0, "skipped": 0}
    notes: list = []
    for order in candidates:
        status = await _process_candidate(order, notes)
        counts[status] = counts.get(status, 0) + 1

    summary = _format_summary(counts, notes)
    logger.info(f"[自动补发货] {summary}")
    return summary
