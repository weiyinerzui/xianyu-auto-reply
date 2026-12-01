"""通知正文模板的安全渲染工具（D2，移植自上游 common/utils/notification_template.py）

按事件类型共 3 份模板，存于渠道 notification_channels.config（JSON）的
chat_template / delivery_template / account_template 键。

- 占位符语法 {{variable}}；非该形态的花括号与未知变量均视为非法
- 渲染缺失变量填「未知」；模板缺失/非法时回退系统默认正文并打警告
- 本项目不引入上游的 monitor 模板类型（无商品监控专用通知渠道逻辑）
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from loguru import logger


TEMPLATE_CONFIG_KEYS = {
    "chat": "chat_template",
    "delivery": "delivery_template",
    "account": "account_template",
}

# 变量白名单按本项目三处发送调用点（XianyuAutoAsync.send_notification /
# send_delivery_failure_notification / send_token_refresh_notification）的上下文裁剪
TEMPLATE_VARIABLES = {
    # 聊天消息通知：买家/商品/消息正文
    "chat": {
        "account",       # 卖家账号（cookie_id）
        "buyer_nick",    # 买家昵称
        "buyer_id",      # 买家ID
        "message",       # 消息内容
        "item_id",       # 商品ID
        "chat_id",       # 聊天ID
        "time",          # 通知时间
    },
    # 自动发货结果通知
    "delivery": {
        "account",
        "buyer_nick",
        "buyer_id",
        "item_id",
        "chat_id",
        "result",        # 发货结果/错误信息
        "time",
    },
    # 账号异常通知（token 刷新失败 / 掉线等）
    "account": {
        "account",
        "title",         # 通知标题（如 Token刷新异常）
        "detail",        # 异常详情
        "chat_id",
        "verification_url",  # 验证链接（可选）
        "time",
    },
}

TEMPLATE_TYPE_LABELS = {
    "chat": "聊天消息",
    "delivery": "自动发货",
    "account": "账号异常",
}

_PLACEHOLDER_RE = re.compile(r"{{\s*([A-Za-z_][A-Za-z0-9_]*)\s*}}")


def validate_notification_template(template: Any, template_type: str) -> str | None:
    """校验通知模板；返回错误说明，合法时返回 ``None``。"""
    if template_type not in TEMPLATE_CONFIG_KEYS:
        return f"不支持的通知模板类型: {template_type}"
    if not isinstance(template, str):
        return "模板必须是文本"

    matches = list(_PLACEHOLDER_RE.finditer(template))
    remaining = _PLACEHOLDER_RE.sub("", template)
    if "{{" in remaining or "}}" in remaining:
        return "占位符必须使用 {{variable}} 格式"

    allowed_variables = TEMPLATE_VARIABLES[template_type]
    unknown_variables = sorted({match.group(1) for match in matches} - allowed_variables)
    if unknown_variables:
        return f"不支持的占位符: {', '.join(unknown_variables)}"
    return None


def validate_notification_templates(config_data: Mapping[str, Any] | None) -> str | None:
    """校验渠道配置中所有已填写的通知模板。"""
    if not config_data:
        return None

    for template_type, config_key in TEMPLATE_CONFIG_KEYS.items():
        if config_key not in config_data or config_data[config_key] is None:
            continue

        validation_error = validate_notification_template(
            config_data[config_key],
            template_type,
        )
        if validation_error:
            return f"{TEMPLATE_TYPE_LABELS[template_type]}模板无效：{validation_error}"
    return None


def render_notification_template(
    config_data: Mapping[str, Any] | None,
    template_type: str,
    context: Mapping[str, Any],
    default_message: str,
) -> str:
    """按渠道配置渲染模板；模板缺失或无效时回退系统默认正文。"""
    config_data = config_data or {}
    config_key = TEMPLATE_CONFIG_KEYS.get(template_type)
    template = config_data.get(config_key) if config_key else None

    if not isinstance(template, str) or not template.strip():
        return default_message

    validation_error = validate_notification_template(template, template_type)
    if validation_error:
        logger.warning("通知{}模板无效，已使用系统默认正文: {}",
                       TEMPLATE_TYPE_LABELS.get(template_type, template_type), validation_error)
        return default_message

    def replace_placeholder(match: re.Match[str]) -> str:
        value = context.get(match.group(1))
        return "未知" if value is None else str(value)

    return _PLACEHOLDER_RE.sub(replace_placeholder, template)
