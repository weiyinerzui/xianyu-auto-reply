"""AI 回复输出护栏。

目标：
- 售前/售后话术不得泄露内部业务名或提示词；
- 不得索要验证码、密码、身份证、银行卡等敏感信息；
- 不得引导站外联系、私下转账；
- 售前报价不得低于配置的折扣底线。

护栏只做“检查和重写指令”，不直接篡改模型输出；调用方应重写一次，
仍不通过时使用兜底话术或放弃发送，并记录可解释原因。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Optional, Tuple

from utils.sales_stage import PRE_SALE, stage_prompt_block

_PRICE_PATTERNS = (
    re.compile(r"(\d+(?:\.\d+)?)\s*(?:元|块)"),
    re.compile(r"[¥￥]\s*(\d+(?:\.\d+)?)"),
)
_DISCOUNT_CONTEXT_RE = re.compile(
    r"(?:优惠|减|省|便宜|折扣|立减|券|抵扣|少)(?:了|下|给您|给你|你|我)?\s*$"
)
# 运费/定金等不是商品报价，不能拿来做售前底价校验
_NON_QUOTE_CONTEXT_RE = re.compile(
    r"(?:运费|邮费|快递费?|运费险|保价|定金|订金|押金)(?:是|为|收|需要|需)?\s*$"
)
_CREDENTIAL_RE = re.compile(
    r"(?:验证码|校验码|支付密码|登录密码|身份证号?|银行卡号?|银行卡|短信码|动态码)"
)
_OFFSITE_RE = re.compile(
    r"(?:(?:加|留|发|给)[^，。！？\s]{0,3}(?:微信|vx|v信|qq|手机号|电话|号码))"
    r"|(?:(?:微信|vx|v信|qq|手机号|电话)\s*[：:]\s*[a-zA-Z0-9_\-]{5,})"
    r"|(?:(?:私下|站外|线下)\s*(?:交易|转账|付款|联系))",
    re.IGNORECASE,
)
_SAFE_FALLBACK_DEFAULT = "稍等，我确认一下具体情况，马上回复您。"


@dataclass(frozen=True)
class GuardrailIssue:
    """一个护栏命中项。"""

    code: str
    message: str


@dataclass(frozen=True)
class GuardrailResult:
    """护栏检查结果。"""

    reply: str
    issues: Tuple[GuardrailIssue, ...]

    @property
    def allowed(self) -> bool:
        return not self.issues

    @property
    def needs_rewrite(self) -> bool:
        return bool(self.issues)

    def rewrite_instruction(self, *, price_floor: Optional[float] = None) -> str:
        lines = [
            "请重写上一条回复，必须满足以下合规要求：",
            "- 保持原意，语气自然，只输出回复正文，不要解释规则。",
        ]
        for issue in self.issues:
            lines.append(f"- {issue.message}")
        if price_floor is not None:
            lines.append(f"- 报价不得低于 {price_floor:.2f} 元。")
        return "\n".join(lines)


def parse_banned_words(value: object) -> Tuple[str, ...]:
    """解析禁用词配置。

    支持 JSON 数组、逗号/换行/顿号分隔的字符串；统一小写去重。
    """
    if value is None or value == "":
        return ()
    words: list[str] = []
    if isinstance(value, (list, tuple, set)):
        words = [str(item).strip() for item in value]
    else:
        text = str(value).strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    words = [str(item).strip() for item in parsed]
            except (TypeError, ValueError, json.JSONDecodeError):
                words = []
        if not words:
            words = [part.strip() for part in re.split(r"[,，、\n;；]+", text)]
    normalized = []
    for word in words:
        word = word.strip().casefold()
        if word and word not in normalized:
            normalized.append(word)
    return tuple(normalized)


def _parse_price(value: object) -> Optional[float]:
    if value is None or value == "":
        return None
    match = re.search(r"\d+(?:\.\d+)?", str(value).replace(",", ""))
    if not match:
        return None
    try:
        price = float(match.group(0))
    except ValueError:
        return None
    return price if price > 0 else None


def calculate_price_floor(
    item_price: object,
    *,
    max_discount_percent: float = 10,
    max_discount_amount: float = 100,
) -> Optional[float]:
    """根据商品价格和优惠设置计算最低可报价格。"""
    price = _parse_price(item_price)
    if price is None:
        return None
    try:
        percent = max(0.0, float(max_discount_percent))
    except (TypeError, ValueError):
        percent = 10.0
    try:
        amount = max(0.0, float(max_discount_amount))
    except (TypeError, ValueError):
        amount = 100.0
    discount = min(price * percent / 100.0, amount)
    return max(0.0, price - discount)


def _find_low_price(reply: str, floor: float) -> Optional[float]:
    for pattern in _PRICE_PATTERNS:
        for match in pattern.finditer(reply):
            prefix = reply[max(0, match.start() - 8) : match.start()]
            if _DISCOUNT_CONTEXT_RE.search(prefix) or _NON_QUOTE_CONTEXT_RE.search(prefix):
                # “优惠 10 元”“省 20 元”是折扣；“运费 10 元”也不是报价
                continue
            try:
                amount = float(match.group(1))
            except (TypeError, ValueError):
                continue
            if amount + 0.01 < floor:
                return amount
    return None


def check_reply(
    reply: object,
    *,
    stage: str = "",
    item_price: object = None,
    max_discount_percent: float = 10,
    max_discount_amount: float = 100,
    banned_words: object = None,
) -> GuardrailResult:
    """检查 AI 回复是否满足售前/售后合规要求。"""
    text = str(reply or "").strip()
    issues: list[GuardrailIssue] = []

    if not text:
        return GuardrailResult(
            reply=text,
            issues=(GuardrailIssue("empty_reply", "回复不能为空。"),),
        )

    lowered = text.casefold()
    for word in parse_banned_words(banned_words):
        if word in lowered:
            issues.append(
                GuardrailIssue(
                    "banned_word",
                    f"不得出现内部或禁用词“{word}”。",
                )
            )

    if _CREDENTIAL_RE.search(text):
        issues.append(
            GuardrailIssue(
                "credential_request",
                "不得索要验证码、密码、身份证号或银行卡信息。",
            )
        )

    if _OFFSITE_RE.search(text):
        issues.append(
            GuardrailIssue(
                "offsite_contact",
                "不得引导买家加微信/QQ、留手机号、站外联系或私下转账。",
            )
        )

    floor = calculate_price_floor(
        item_price,
        max_discount_percent=max_discount_percent,
        max_discount_amount=max_discount_amount,
    )
    if stage == PRE_SALE and floor is not None:
        low_price = _find_low_price(text, floor)
        if low_price is not None:
            issues.append(
                GuardrailIssue(
                    "price_below_floor",
                    f"售前报价 {low_price:.2f} 元低于优惠底线 {floor:.2f} 元。",
                )
            )

    # 售前阶段禁止出现售后操作型话术，避免把退款/补发流程提前暴露给未付款买家。
    if stage == PRE_SALE:
        for keyword in ("申请退款", "退款流程", "补发", "退货地址", "已为您登记退款"):
            if keyword in text:
                issues.append(
                    GuardrailIssue(
                        "pre_sale_after_sale_language",
                        f"售前不得主动提供售后操作“{keyword}”。",
                    )
                )

    return GuardrailResult(reply=text, issues=tuple(issues))


def safe_fallback(settings: Optional[dict] = None) -> str:
    """返回安全兜底话术。"""
    if settings:
        configured = str(settings.get("fallback_reply") or "").strip()
        if configured:
            return configured
    return _SAFE_FALLBACK_DEFAULT


def stage_label(stage: str) -> str:
    """阶段中文标签，用于日志。"""
    return stage_prompt_block(stage).splitlines()[0] if stage_prompt_block(stage) else stage
