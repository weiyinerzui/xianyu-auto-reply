"""售前/售后阶段判定测试。"""

from utils import sales_stage as stage


def test_paid_order_is_post_sale_even_for_price_question():
    result = stage.classify_sales_stage("能便宜点吗", has_paid_order=True)
    assert result.stage == stage.POST_SALE
    assert result.confidence >= 0.9
    assert "已付款订单" in result.reason


def test_refund_order_beats_paid_order():
    result = stage.classify_sales_stage("你好", has_paid_order=True, has_refund_order=True)
    assert result.stage == stage.REFUND


def test_explicit_refund_action_beats_paid_order():
    result = stage.classify_sales_stage("我要退款", has_paid_order=True)
    assert result.stage == stage.REFUND


def test_recent_refund_event_beats_paid_order():
    result = stage.classify_sales_stage(
        "在吗", has_paid_order=True, recent_event_stage=stage.REFUND
    )
    assert result.stage == stage.REFUND
    assert "系统消息" in result.reason


def test_pre_sale_refund_policy_question_without_order():
    result = stage.classify_sales_stage("支持退款吗")
    assert result.stage == stage.PRE_SALE
    assert "售前咨询售后政策" in result.reason


def test_pre_sale_price_question():
    result = stage.classify_sales_stage("这个多少钱，能包邮吗")
    assert result.stage == stage.PRE_SALE


def test_after_sale_complaint_with_refund_question_is_post_sale():
    # “能退吗”不能把已经收货/无法使用的售后投诉误判成售前咨询
    result = stage.classify_sales_stage("收到了，用不了，能退吗")
    assert result.stage == stage.POST_SALE
    assert result.confidence >= 0.7


def test_not_received_with_refund_question_is_post_sale():
    result = stage.classify_sales_stage("没收到货，能退吗")
    assert result.stage == stage.POST_SALE


def test_placeholder_item_without_signal_is_unknown():
    result = stage.classify_sales_stage("嗯嗯", item_id="auto_user_123")
    assert result.stage == stage.UNKNOWN


def test_system_refund_event_blocks_ai():
    event = stage.detect_system_event("[退款成功，钱款已原路退返]")
    assert event is not None
    assert event.stage == stage.REFUND
    assert event.block_ai is True


def test_system_paid_event_does_not_block_ai():
    event = stage.detect_system_event("[我已付款，等待你发货]")
    assert event is not None
    assert event.stage == stage.POST_SALE
    assert event.block_ai is False


def test_refund_closed_returns_to_post_sale():
    event = stage.detect_system_event("[退款关闭]")
    assert event is not None
    assert event.stage == stage.POST_SALE
    assert event.block_ai is False


def test_plain_buyer_message_is_not_system_event():
    assert stage.detect_system_event("我要退款") is None
    # 买家可能原样粘贴系统文案，不能当成系统事件阻断 AI
    assert stage.detect_system_event("退款成功") is None
    assert stage.detect_system_event("交易关闭") is None


def test_pre_sale_prompt_blocks_after_sale_steps():
    prompt = stage.apply_stage_to_prompt("基础提示词", stage.PRE_SALE)
    assert "【当前阶段：售前】" in prompt
    assert "不要主动提供退款" in prompt


def test_lesson_filter_excludes_after_sale_lessons_in_pre_sale():
    lessons = [
        {"lesson_text": "强调性价比，引导下单", "sales_stage": None},
        {"lesson_text": "先安抚，再说明退款流程", "sales_stage": None},
        {"lesson_text": "发货后告知物流单号", "sales_stage": stage.POST_SALE},
    ]
    filtered = stage.filter_lessons_for_stage(lessons, stage.PRE_SALE)
    assert [lesson["lesson_text"] for lesson in filtered] == ["强调性价比，引导下单"]


def test_lesson_filter_excludes_pre_sale_lessons_in_post_sale():
    lessons = [
        {"lesson_text": "售前强调限时优惠", "sales_stage": stage.PRE_SALE},
        {"lesson_text": "先核对订单再给方案", "sales_stage": stage.POST_SALE},
    ]
    filtered = stage.filter_lessons_for_stage(lessons, stage.POST_SALE)
    assert [lesson["lesson_text"] for lesson in filtered] == ["先核对订单再给方案"]
