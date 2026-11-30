"""售前 / 售后 / 退款阶段判定。

业务口径（用户确认）：
- **已付款订单是售后最高优先信号**；只要买家存在已付款订单，就按售后处理。
- 退款/取消订单信号比普通售后更具体，优先判定为退款阶段。
- 没有订单和明确信号时返回 unknown，不强行猜测。

该模块只做纯规则判断，不直接访问数据库，便于测试和复用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Sequence, Tuple

PRE_SALE = "pre_sale"
POST_SALE = "post_sale"
REFUND = "refund"
UNKNOWN = "unknown"

VALID_STAGES = frozenset({PRE_SALE, POST_SALE, REFUND, UNKNOWN})
AFTER_SALE_STAGES = frozenset({POST_SALE, REFUND})

STAGE_LABELS = {
    PRE_SALE: "售前",
    POST_SALE: "售后",
    REFUND: "退款处理",
    UNKNOWN: "未知",
}

# 明确的退款/取消动作（没有订单时也足以判定退款阶段）
STRONG_REFUND_KEYWORDS: Tuple[str, ...] = (
    "申请退款",
    "我要退款",
    "发起退款",
    "退款吧",
    "退我钱",
    "退钱",
    "钱退",
    "退款成功",
    "已退款",
    "原路退返",
    "取消订单",
    "不想要了",
    "退订",
    "退款关闭",
    "退款到账",
)

# 表明已经付款/已经收货/已经使用，但未明确退款
STRONG_POST_SALE_KEYWORDS: Tuple[str, ...] = (
    "已付款",
    "付款了",
    "已经付款",
    "已下单",
    "下单了",
    "已经买",
    "收到货",
    "收到了",
    "到货了",
    "没收到",
    "没到账",
    "未到账",
    "用不了",
    "不能用",
    "不好用",
    "坏了",
    "故障",
    "漏发",
    "错发",
    "少发",
    "补发",
    "换货",
    "维修",
    "保修",
    "投诉",
)

# 售后相关但单独出现时可能是售前咨询的词
WEAK_POST_SALE_KEYWORDS: Tuple[str, ...] = (
    "售后",
    "退货",
    "退款",
    "发货",
    "物流",
    "快递",
    "订单",
    "激活",
    "开通",
)

# 售前咨询售后政策：没有订单时仍是售前
PRE_SALE_AFTER_SALE_QUESTION_KEYWORDS: Tuple[str, ...] = (
    "支持退款",
    "可以退",
    "能退",
    "退款政策",
    "退货政策",
    "售后政策",
    "支持退货",
    "支持售后",
    "怎么退",
    "能退货",
)

PRE_SALE_KEYWORDS: Tuple[str, ...] = (
    "在吗",
    "你好",
    "多少钱",
    "便宜",
    "优惠",
    "刀",
    "包邮",
    "价格",
    "参数",
    "配置",
    "怎么买",
    "下单",
    "拍下",
    "支持吗",
    "可以吗",
    "适合",
    "推荐",
    "库存",
    "现货",
    "有货",
    "全新",
    "成色",
    "能用吗",
    "好用吗",
    "教程",
    "说明书",
    "功能",
    "什么时候发货",
    "发什么快递",
    "怎么用",
)

# 售前阶段不应注入的“售后操作型”经验
PRE_SALE_BLOCKED_LESSON_KEYWORDS: Tuple[str, ...] = (
    "申请退款",
    "退款流程",
    "退款操作",
    "退款步骤",
    "怎么退款",
    "退款话术",
    "退款成功",
    "原路退返",
    "退我",
    "退货流程",
    "退货步骤",
    "申请退货",
    "补发流程",
    "换货流程",
    "维修流程",
    "保修流程",
    "售后处理",
    "投诉处理",
    "退订流程",
    "物流单号",
    "发货后",
    "已发货",
)


@dataclass(frozen=True)
class SalesStageResult:
    """一次阶段判定的结果。"""

    stage: str
    confidence: float
    reason: str
    signals: Tuple[str, ...] = ()
    has_paid_order: bool = False
    has_refund_order: bool = False

    @property
    def label(self) -> str:
        return STAGE_LABELS.get(self.stage, self.stage)

    @property
    def is_after_sale(self) -> bool:
        return self.stage in AFTER_SALE_STAGES


@dataclass(frozen=True)
class StageEvent:
    """系统消息中的阶段事件。"""

    stage: str
    reason: str
    confidence: float
    block_ai: bool
    signals: Tuple[str, ...] = ()


def _matched(message_lower: str, keywords: Iterable[str]) -> Tuple[str, ...]:
    return tuple(keyword for keyword in keywords if keyword and keyword.lower() in message_lower)


def _contains_refund_action(message_lower: str) -> Tuple[str, ...]:
    return _matched(message_lower, STRONG_REFUND_KEYWORDS)


def _contains_pre_sale_after_sale_question(message_lower: str) -> Tuple[str, ...]:
    return _matched(message_lower, PRE_SALE_AFTER_SALE_QUESTION_KEYWORDS)


def classify_sales_stage(
    message: str,
    *,
    has_paid_order: bool = False,
    has_refund_order: bool = False,
    recent_event_stage: Optional[str] = None,
    item_id: Optional[str] = None,
) -> SalesStageResult:
    """判定当前消息所处销售阶段。

    优先级：
    1. 退款/取消订单（最具体）
    2. 最近的退款系统事件
    3. 当前消息中的明确退款动作
    4. **已付款订单（售后的最高优先信号）**
    5. 最近的售后系统事件
    6. 明确的已购买/已使用描述
    7. 售前咨询售后政策 / 普通售前关键词
    8. unknown
    """
    text = (message or "").strip()
    lowered = text.lower()

    if has_refund_order:
        return SalesStageResult(
            stage=REFUND,
            confidence=0.99,
            reason="存在退款/取消订单记录",
            signals=("order:refund",),
            has_paid_order=has_paid_order,
            has_refund_order=True,
        )

    if recent_event_stage == REFUND:
        return SalesStageResult(
            stage=REFUND,
            confidence=0.95,
            reason="最近的系统消息显示退款/交易关闭",
            signals=("event:refund",),
            has_paid_order=has_paid_order,
            has_refund_order=has_refund_order,
        )

    refund_signals = _contains_refund_action(lowered)
    if refund_signals:
        return SalesStageResult(
            stage=REFUND,
            confidence=0.88,
            reason=f"消息包含明确退款动作: {', '.join(refund_signals[:3])}",
            signals=refund_signals,
            has_paid_order=has_paid_order,
            has_refund_order=has_refund_order,
        )

    if has_paid_order:
        return SalesStageResult(
            stage=POST_SALE,
            confidence=0.98,
            reason="买家存在已付款订单（售后最高优先信号）",
            signals=("order:paid",),
            has_paid_order=True,
            has_refund_order=has_refund_order,
        )

    if recent_event_stage == POST_SALE:
        return SalesStageResult(
            stage=POST_SALE,
            confidence=0.90,
            reason="最近的系统消息显示已付款/已发货/交易完成",
            signals=("event:post_sale",),
            has_paid_order=has_paid_order,
            has_refund_order=has_refund_order,
        )

    # 先识别“已经收到/用不了/没收到”等强售后描述。
    # 例如“收到了，用不了，能退吗”是售后投诉，不能因为“能退吗”被当成售前政策咨询。
    post_signals = _matched(lowered, STRONG_POST_SALE_KEYWORDS)
    if post_signals:
        return SalesStageResult(
            stage=POST_SALE,
            confidence=0.78,
            reason=f"消息显示已完成购买/使用: {', '.join(post_signals[:3])}",
            signals=post_signals,
            has_paid_order=has_paid_order,
            has_refund_order=has_refund_order,
        )

    question_signals = _contains_pre_sale_after_sale_question(lowered)
    if question_signals:
        return SalesStageResult(
            stage=PRE_SALE,
            confidence=0.65,
            reason=f"未发现订单，按售前咨询售后政策处理: {', '.join(question_signals[:3])}",
            signals=question_signals,
            has_paid_order=has_paid_order,
            has_refund_order=has_refund_order,
        )

    weak_post_signals = _matched(lowered, WEAK_POST_SALE_KEYWORDS)
    pre_signals = _matched(lowered, PRE_SALE_KEYWORDS)
    if pre_signals:
        return SalesStageResult(
            stage=PRE_SALE,
            confidence=0.70,
            reason=f"消息包含售前咨询关键词: {', '.join(pre_signals[:3])}",
            signals=pre_signals,
            has_paid_order=has_paid_order,
            has_refund_order=has_refund_order,
        )

    if weak_post_signals:
        # 单独出现“发货/物流/售后”等词，没有订单时更可能是售前咨询
        return SalesStageResult(
            stage=PRE_SALE if not item_id or not str(item_id).startswith("auto_") else UNKNOWN,
            confidence=0.55,
            reason=f"售后相关词但无订单信号，按{'售前咨询' if not item_id or not str(item_id).startswith('auto_') else '未知'}处理: "
                   f"{', '.join(weak_post_signals[:3])}",
            signals=weak_post_signals,
            has_paid_order=has_paid_order,
            has_refund_order=has_refund_order,
        )

    if is_placeholder_item_id(item_id):
        return SalesStageResult(
            stage=UNKNOWN,
            confidence=0.30,
            reason="无订单信号、无明确关键词，且商品ID为占位值",
            has_paid_order=has_paid_order,
            has_refund_order=has_refund_order,
        )

    return SalesStageResult(
        stage=UNKNOWN,
        confidence=0.40,
        reason="无订单信号和明确阶段关键词",
        has_paid_order=has_paid_order,
        has_refund_order=has_refund_order,
    )


def is_placeholder_item_id(item_id: Optional[str]) -> bool:
    """判断商品ID是否为无法识别商品时的占位值。"""
    return not item_id or str(item_id).strip().startswith("auto_")


def stage_prompt_block(stage: str) -> str:
    """返回阶段化系统提示词。"""
    if stage == PRE_SALE:
        return """【当前阶段：售前】
- 买家尚未付款，本轮目标是消除顾虑、促成下单。
- 只介绍商品本身、库存、发货时效、优惠和购买方式。
- 不要主动提供退款、退货、补发、维修等售后操作步骤；不要假设买家已经购买。
- 如果买家询问售后政策，只说明政策概况，并自然回到商品价值和下单引导。
- 不承诺无法兑现的权益，不使用虚假紧迫感。"""
    if stage == POST_SALE:
        return """【当前阶段：售后】
- 买家已有已付款订单，本轮目标是解决问题、降低退款和投诉。
- 先安抚情绪，再给可执行步骤；优先核对订单、商品和使用方式。
- 不争论、不推诿；不确定时明确说明会核实，必要时转人工。
- 不主动引导退款；只有买家明确要求退款时，才按知识库/规则说明退款路径。
- 不承诺超出规则或无法兑现的赔偿。"""
    if stage == REFUND:
        return """【当前阶段：退款处理】
- 买家正在退款或订单已退款/关闭，本轮目标是妥善处理、避免升级投诉。
- 先确认原因和订单状态，再按知识库/规则说明退款路径和时效。
- 不争论、不拖延、不刺激买家；无法处理时明确转人工。
- 不承诺无法兑现的退款金额或到账时间。"""
    return """【当前阶段：未确定】
- 先通过简短提问确认买家是否已下单/已付款，再决定给售前还是售后建议。
- 不要假设买家已经购买，也不要主动提供退款操作步骤。"""


def apply_stage_to_prompt(base_prompt: str, stage: str) -> str:
    """把阶段规则追加到基础提示词末尾。"""
    block = stage_prompt_block(stage)
    base = (base_prompt or "").strip()
    return f"{base}\n\n{block}" if base else block


def build_user_stage_line(result: SalesStageResult) -> str:
    """给用户提示词使用的阶段说明行。"""
    return (
        f"当前销售阶段：{result.label}（{result.stage}，置信度 {result.confidence:.0%}，"
        f"依据：{result.reason}）"
    )


def is_lesson_allowed_for_stage(
    lesson_text: str,
    lesson_stage: Optional[str],
    current_stage: str,
) -> bool:
    """判断一条经验是否适合注入当前阶段。

    - 售前：排除明确标记为售后/退款的经验，以及售后操作型经验；
    - 售后/退款：排除明确标记为售前的经验；
    - unknown：不做限制。
    """
    if current_stage == UNKNOWN:
        return True
    if lesson_stage in AFTER_SALE_STAGES and current_stage == PRE_SALE:
        return False
    if lesson_stage == PRE_SALE and current_stage in AFTER_SALE_STAGES:
        return False
    if current_stage == PRE_SALE:
        lowered = (lesson_text or "").lower()
        return not any(keyword in lowered for keyword in PRE_SALE_BLOCKED_LESSON_KEYWORDS)
    return True


def filter_lessons_for_stage(
    lessons: Sequence[dict],
    current_stage: str,
) -> List[dict]:
    """过滤经验列表（不修改原列表）。"""
    return [
        lesson
        for lesson in lessons
        if is_lesson_allowed_for_stage(
            str(lesson.get("lesson_text") or ""),
            lesson.get("sales_stage"),
            current_stage,
        )
    ]


def _is_bracketed(text: str) -> bool:
    stripped = text.strip()
    return len(stripped) >= 2 and stripped.startswith("[") and stripped.endswith("]")


def detect_system_event(text: str, *, allow_plain: bool = False) -> Optional[StageEvent]:
    """识别系统消息中的阶段事件。

    默认只识别括号包裹的系统消息，避免把买家普通聊天误判成系统事件。
    """
    stripped = (text or "").strip()
    if not stripped:
        return None
    if not allow_plain and not _is_bracketed(stripped):
        # 只接受括号包裹的系统文案。买家可能原样粘贴“退款成功”等文字，
        # 若不要求括号，会把普通聊天误判为系统事件并阻断 AI 回复。
        return None

    lowered = stripped.lower()

    # 退款关闭/取消：退款流程结束，订单回到售后状态
    if "退款关闭" in lowered or "退款取消" in lowered:
        return StageEvent(
            stage=POST_SALE,
            reason="系统消息显示退款流程已关闭/取消",
            confidence=0.85,
            block_ai=False,
            signals=("退款关闭",),
        )

    refund_patterns = (
        "退款成功",
        "钱款已原路退返",
        "你关闭了订单",
        "买家申请退款",
        "申请退款",
        "发起了退款",
        "同意退款",
        "退款已到账",
        "退款完成",
        "买家已退货",
        "退货成功",
        "交易关闭",
    )
    for pattern in refund_patterns:
        if pattern in lowered:
            confidence = 0.99 if pattern in {"退款成功", "钱款已原路退返", "退款已到账", "退款完成"} else 0.90
            return StageEvent(
                stage=REFUND,
                reason=f"系统消息显示退款/关闭: {pattern}",
                confidence=confidence,
                block_ai=True,
                signals=(pattern,),
            )

    post_sale_patterns = (
        "我已付款",
        "买家已付款",
        "付款完成",
        "已付款，待发货",
        "等待卖家发货",
        "你已发货",
        "已发货",
        "等待买家确认收货",
        "买家确认收货",
        "你已确认收货",
        "交易成功",
    )
    for pattern in post_sale_patterns:
        if pattern in lowered:
            return StageEvent(
                stage=POST_SALE,
                reason=f"系统消息显示已付款/已发货/交易完成: {pattern}",
                confidence=0.95,
                block_ai=False,
                signals=(pattern,),
            )

    return None


def normalize_stage(value: Optional[str]) -> Optional[str]:
    """把数据库/模型返回的阶段值规范化。"""
    if not value:
        return None
    normalized = str(value).strip().lower()
    return normalized if normalized in VALID_STAGES else None
