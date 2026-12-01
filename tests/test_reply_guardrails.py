"""回复输出护栏测试。"""

from utils import reply_guardrails
from utils.reply_guardrails import (
    calculate_price_floor,
    check_reply,
    parse_banned_words,
    safe_fallback,
)


def test_parse_banned_words_supports_json_and_separators():
    assert parse_banned_words('["微信", "内部提示", "微信"]') == ("微信", "内部提示")
    assert parse_banned_words("微信，内部提示、刷卡") == ("微信", "内部提示", "刷卡")
    assert parse_banned_words("") == ()


def test_empty_reply_is_rejected():
    result = check_reply("   ")
    assert not result.allowed
    assert result.issues[0].code == "empty_reply"


def test_banned_word_detected_case_insensitive():
    result = check_reply("这是内部提示，不要外传", banned_words="内部提示")
    assert not result.allowed
    assert any(issue.code == "banned_word" for issue in result.issues)


def test_credential_and_offsite_patterns():
    credential = check_reply("请把验证码和支付密码发我")
    assert any(issue.code == "credential_request" for issue in credential.issues)

    offsite = check_reply("加我微信 abc12345 聊")
    assert any(issue.code == "offsite_contact" for issue in offsite.issues)


def test_price_floor_blocks_low_pre_sale_quote_but_allows_discount_phrase():
    floor = calculate_price_floor("100", max_discount_percent=10, max_discount_amount=100)
    assert floor == 90.0

    low = check_reply("最低80元给你", stage="pre_sale", item_price="100")
    assert any(issue.code == "price_below_floor" for issue in low.issues)

    discount = check_reply("可以优惠10元，到手90元", stage="pre_sale", item_price="100")
    assert discount.allowed


def test_shipping_fee_and_discount_wording_are_not_treated_as_quotes():
    shipping = check_reply("商品90元，运费10元", stage="pre_sale", item_price="100")
    assert shipping.allowed

    discount = check_reply("给你便宜了10元，到手90元", stage="pre_sale", item_price="100")
    assert discount.allowed

    deposit = check_reply("先付定金20元，尾款80元", stage="pre_sale", item_price="100")
    # 尾款 80 元低于底价，仍应拦截（定金本身不算报价）
    assert any(issue.code == "price_below_floor" for issue in deposit.issues)


def test_price_floor_not_applied_after_sale():
    result = check_reply("退款金额80元", stage="post_sale", item_price="100")
    assert result.allowed


def test_pre_sale_rejects_after_sale_operations():
    result = check_reply("我帮你申请退款并补发", stage="pre_sale")
    assert any(issue.code == "pre_sale_after_sale_language" for issue in result.issues)


def test_rewrite_instruction_contains_floor():
    result = check_reply("最低80元给你", stage="pre_sale", item_price="100")
    instruction = result.rewrite_instruction(price_floor=90)
    assert "90.00 元" in instruction
    assert result.needs_rewrite


def test_safe_fallback_prefers_configured_reply():
    assert safe_fallback({"fallback_reply": "稍等我查一下"}) == "稍等我查一下"
    assert "稍等" in safe_fallback({})


def _guardrail_settings():
    return {
        "fallback_reply": "稍等，我确认一下",
        "max_discount_percent": 10,
        "max_discount_amount": 100,
        "banned_words": "",
    }


def test_engine_retries_once_then_uses_fallback():
    from types import SimpleNamespace
    from ai_reply_engine import AIReplyEngine

    engine = AIReplyEngine()
    calls = []

    def fake_call(*args, **kwargs):
        calls.append(kwargs.get("purpose"))
        return SimpleNamespace(text="最低80元给你")

    engine._call_llm = fake_call
    result = engine._apply_reply_guardrails(
        "最低80元给你",
        settings=_guardrail_settings(),
        stage="pre_sale",
        item_info={"price": "100"},
        messages=[{"role": "user", "content": "能便宜点吗"}],
        cookie_id="cookie-1",
        chat_id="chat-1",
        item_id="item-1",
        max_tokens=500,
        temperature=0.7,
    )
    assert calls == ["guardrail_rewrite"]
    assert result == "稍等，我确认一下"


def test_engine_accepts_rewritten_reply():
    from types import SimpleNamespace
    from ai_reply_engine import AIReplyEngine

    engine = AIReplyEngine()
    engine._call_llm = lambda *args, **kwargs: SimpleNamespace(text="最低90元给你")
    result = engine._apply_reply_guardrails(
        "最低80元给你",
        settings=_guardrail_settings(),
        stage="pre_sale",
        item_info={"price": "100"},
        messages=[],
        cookie_id="cookie-1",
        chat_id="chat-1",
        item_id="item-1",
        max_tokens=500,
        temperature=0.7,
    )
    assert result == "最低90元给你"
