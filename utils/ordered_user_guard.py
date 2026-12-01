"""已下单用户 AI 回复开关（B7）。

上游在 AI 生成前检查：账号开关开启且该买家在本账号下有订单时，跳过 AI。
本模块把这段判断单独抽出来，便于测试，也避免在 ``XianyuAutoAsync`` 里再堆逻辑。

几条刻意的取舍：
- 开关默认关闭，读不到设置就当作关闭；
- 只按「账号 + 买家」判断，不按商品：买家已下单说明进入售后语境，
  此时 AI 继续议价容易出事；
- 订单查询失败按「未下单」降级：宁可多回一句 AI，也不要把未下单买家误伤；
- 命中后返回 True，由调用方 ``return None``，让流程落默认回复，而不是整条消息不处理。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from loguru import logger


def should_skip_ai_for_ordered_user(
    ai_settings: Optional[Dict[str, Any]],
    cookie_id: str,
    buyer_id: str,
    db: Any = None,
) -> bool:
    """判断本次是否应该因「买家已下单」跳过 AI 回复。

    Args:
        ai_settings: ``get_ai_reply_settings`` 返回的设置字典
        cookie_id: 当前账号
        buyer_id: 买家 ID（消息发送者）
        db: 可注入的 DB 管理器（测试用），默认使用全局 ``db_manager``
    """
    if not ai_settings or not ai_settings.get('ai_reply_block_ordered_users'):
        return False

    cookie_key = str(cookie_id or '').strip()
    buyer_key = str(buyer_id or '').strip()
    if not cookie_key or not buyer_key:
        return False

    if db is None:
        try:
            from db_manager import db_manager as db
        except Exception as e:  # pragma: no cover - 导入失败按不跳过处理
            logger.warning(f"导入 db_manager 失败，跳过已下单用户判断: {e}")
            return False

    try:
        return bool(db.has_order_for_buyer(cookie_key, buyer_key))
    except Exception as e:
        logger.warning(f"已下单用户判断失败({cookie_key}/{buyer_key})，继续走AI: {e}")
        return False
