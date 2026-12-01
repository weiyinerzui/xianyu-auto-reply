"""通知模板（D2）单元测试：校验 / 渠道配置批量校验 / 渲染回退。"""

import pytest

from utils.notification_template import (
    TEMPLATE_CONFIG_KEYS,
    render_notification_template,
    validate_notification_template,
    validate_notification_templates,
)


# ==================== 单模板校验 ====================

def test_validate_ok_template():
    assert validate_notification_template("买家 {{buyer_nick}}：{{message}}", "chat") is None


def test_validate_placeholder_spacing_tolerated():
    assert validate_notification_template("{{ buyer_nick }}", "chat") is None


@pytest.mark.parametrize("template,expected_fragment", [
    ("买家 {{buyer_nick}} 说 {{what}}", "不支持的占位符: what"),
    ("未闭合 {{price}", "占位符必须使用 {{variable}} 格式"),
    ("结尾残留 }}", "占位符必须使用 {{variable}} 格式"),
])
def test_validate_bad_templates(template, expected_fragment):
    error = validate_notification_template(template, "chat")
    assert error is not None
    assert expected_fragment in error


def test_validate_rejects_non_string_and_unknown_type():
    assert "模板必须是文本" in validate_notification_template(123, "chat")
    assert "不支持的通知模板类型" in validate_notification_template("{{account}}", "monitor")


def test_variable_whitelist_per_event_type():
    """变量白名单按事件类型裁剪：chat/delivery/account 各自可用"""
    assert validate_notification_template("{{result}}", "delivery") is None
    assert "不支持的占位符" in validate_notification_template("{{result}}", "chat")
    assert validate_notification_template("{{verification_url}}", "account") is None
    assert "不支持的占位符" in validate_notification_template("{{verification_url}}", "chat")


def test_monitor_type_not_supported():
    """本项目不引入上游 monitor 模板类型"""
    assert "monitor" not in TEMPLATE_CONFIG_KEYS


# ==================== 渠道配置批量校验 ====================

def test_validate_notification_templates_over_config():
    config = {
        "webhook_url": "https://example.com",
        "chat_template": " Chat: {{message}} ",
        "chat_template_x": None,  # 无关键应被忽略
        "account_template": "{{detail}}",
    }
    assert validate_notification_templates(config) is None


def test_validate_notification_templates_reports_first_error():
    config = {"delivery_template": "{{unknown_var}}"}
    error = validate_notification_templates(config)
    assert error is not None
    assert "自动发货模板无效" in error
    assert "unknown_var" in error


def test_validate_notification_templates_skips_empty():
    assert validate_notification_templates(None) is None
    assert validate_notification_templates({}) is None
    assert validate_notification_templates({"chat_template": ""}) is None
    # 空白模板视为未配置
    assert validate_notification_templates({"chat_template": "   "}) is None


# ==================== 渲染 ====================

def test_render_substitutes_variables():
    config = {"chat_template": "[{{account}}] {{buyer_nick}}: {{message}}"}
    context = {"account": "acc-1", "buyer_nick": "小明", "message": "在吗"}

    assert render_notification_template(config, "chat", context, "默认") == "[acc-1] 小明: 在吗"


def test_render_missing_variable_fills_unknown():
    config = {"delivery_template": "结果 {{result}} / 聊天 {{chat_id}}"}
    context = {"result": "成功"}

    rendered = render_notification_template(config, "delivery", context, "默认")
    assert "结果 成功" in rendered
    assert "未知" in rendered


def test_render_falls_back_when_template_missing_or_blank():
    assert render_notification_template({}, "chat", {}, "默认正文") == "默认正文"
    assert render_notification_template({"chat_template": "  "}, "chat", {}, "默认正文") == "默认正文"


def test_render_falls_back_when_template_invalid():
    """非法模板回退默认正文（发送不中断），而不是抛异常"""
    config = {"chat_template": "{{bad_var}}"}

    assert render_notification_template(config, "chat", {}, "默认正文") == "默认正文"


def test_render_value_zero_is_not_unknown():
    """变量值为 0 / False 是合法值，不应渲染成「未知」"""
    config = {"delivery_template": "{{result}}"}

    assert render_notification_template(config, "delivery", {"result": 0}, "默认") == "0"
