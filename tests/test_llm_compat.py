"""LLM 兼容层测试。"""

import json
import uuid

import httpx
import pytest

from utils import llm_compat
from utils.llm_compat import LLMCompatError, LLMConfig, chat_completion


def _base_config(**overrides):
    values = {
        "model": f"test-model-{uuid.uuid4().hex[:8]}",
        "api_key": "test-key",
        "base_url": "https://example.com/v1",
        "max_attempts": 2,
        "retry_backoff": 0,
        "cookie_id": f"test-cookie-{uuid.uuid4().hex[:8]}",
    }
    values.update(overrides)
    return LLMConfig(**values)


class JsonHandler:
    """按顺序返回预设 JSON 响应，并记录请求。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(
            {
                "url": str(request.url),
                "headers": dict(request.headers),
                "body": json.loads(request.content or b"{}"),
            }
        )
        response = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        status_code, payload = response
        return httpx.Response(status_code, json=payload)


def _ok(content="你好", finish_reason="stop"):
    return (
        200,
        {
            "choices": [
                {
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": finish_reason,
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        },
    )


def test_detect_provider_variants():
    assert llm_compat.detect_provider("https://api.openai.com/v1") == llm_compat.PROVIDER_OPENAI
    assert llm_compat.detect_provider("https://generativelanguage.googleapis.com/v1beta/openai/") == llm_compat.PROVIDER_GEMINI_OPENAI
    assert llm_compat.detect_provider("https://generativelanguage.googleapis.com/v1beta") == llm_compat.PROVIDER_GEMINI_NATIVE
    assert llm_compat.detect_provider("https://dashscope.aliyuncs.com/api/v1/apps/app123") == llm_compat.PROVIDER_DASHSCOPE_APP
    assert llm_compat.detect_provider("https://dashscope.aliyuncs.com/compatible-mode/v1") == llm_compat.PROVIDER_OPENAI
    assert llm_compat.detect_provider("https://res.openai.azure.com/openai/deployments/dep") == llm_compat.PROVIDER_AZURE


def test_openai_base_url_normalization():
    assert llm_compat.build_openai_chat_url("https://api.example.com") == "https://api.example.com/v1/chat/completions"
    assert llm_compat.build_openai_chat_url("https://api.example.com/v1") == "https://api.example.com/v1/chat/completions"
    assert llm_compat.build_openai_chat_url("https://api.example.com/v1/chat/completions") == "https://api.example.com/v1/chat/completions"
    assert llm_compat.build_openai_chat_url("https://generativelanguage.googleapis.com/v1beta/openai/") == \
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"


def test_azure_url_builder():
    url = llm_compat.build_azure_chat_url("https://res.openai.azure.com", "my-deployment")
    assert url == "https://res.openai.azure.com/openai/deployments/my-deployment/chat/completions?api-version=2024-02-01"


def test_content_none_raises_even_with_reasoning():
    """思维链不能被当成买家可见回复；空正文必须走重试/备用/兜底。"""
    handler = JsonHandler([
        (
            200,
            {
                "choices": [
                    {
                        "message": {"role": "assistant", "content": None, "reasoning_content": "推理内容"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )
    ])
    with pytest.raises(LLMCompatError) as exc:
        chat_completion(
            _base_config(max_attempts=1),
            [{"role": "user", "content": "你好"}],
            transport=httpx.MockTransport(handler),
        )
    assert exc.value.kind == "empty_response"
    assert len(handler.requests) == 1


def test_empty_content_raises_with_finish_reason():
    handler = JsonHandler([
        (200, {"choices": [{"message": {"content": None}, "finish_reason": "stop"}]}),
    ])
    with pytest.raises(LLMCompatError) as exc:
        chat_completion(
            _base_config(max_attempts=1),
            [{"role": "user", "content": "你好"}],
            transport=httpx.MockTransport(handler),
        )
    assert exc.value.kind == "empty_response"
    assert exc.value.finish_reason == "stop"
    assert len(handler.requests) == 1


def test_max_tokens_param_downgrade():
    handler = JsonHandler([
        (
            400,
            {"error": {"message": "Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead."}},
        ),
        _ok("降级成功"),
    ])
    result = chat_completion(
        _base_config(max_attempts=2, max_tokens=300),
        [{"role": "user", "content": "你好"}],
        transport=httpx.MockTransport(handler),
    )
    assert result.text == "降级成功"
    assert "max_tokens" in handler.requests[0]["body"]
    assert "max_completion_tokens" in handler.requests[1]["body"]
    assert "max_tokens" not in handler.requests[1]["body"]
    assert handler.requests[1]["body"]["max_completion_tokens"] == 300


def test_temperature_param_downgrade():
    handler = JsonHandler([
        (400, {"error": {"message": "temperature is not supported for this model"}}),
        _ok("无温度参数"),
    ])
    result = chat_completion(
        _base_config(max_attempts=2, temperature=0.7),
        [{"role": "user", "content": "你好"}],
        transport=httpx.MockTransport(handler),
    )
    assert result.text == "无温度参数"
    assert "temperature" in handler.requests[0]["body"]
    assert "temperature" not in handler.requests[1]["body"]


def test_length_empty_retries_with_larger_budget():
    handler = JsonHandler([
        (200, {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]}),
        _ok("放大预算后成功"),
    ])
    result = chat_completion(
        _base_config(max_attempts=3, max_tokens=100),
        [{"role": "user", "content": "你好"}],
        transport=httpx.MockTransport(handler),
    )
    assert result.text == "放大预算后成功"
    assert handler.requests[0]["body"]["max_tokens"] == 100
    assert handler.requests[1]["body"]["max_tokens"] == 1500


def test_auth_error_is_not_retried():
    handler = JsonHandler([(401, {"error": {"message": "invalid api key"}})])
    with pytest.raises(LLMCompatError) as exc:
        chat_completion(
            _base_config(max_attempts=3),
            [{"role": "user", "content": "你好"}],
            transport=httpx.MockTransport(handler),
        )
    assert exc.value.kind == "auth"
    assert len(handler.requests) == 1


def test_local_gateway_allows_empty_key():
    handler = JsonHandler([_ok("本地模型")])
    result = chat_completion(
        _base_config(api_key="", base_url="http://127.0.0.1:11434/v1", max_attempts=1),
        [{"role": "user", "content": "你好"}],
        transport=httpx.MockTransport(handler),
    )
    assert result.text == "本地模型"
    assert "authorization" not in handler.requests[0]["headers"]


def test_gemini_native_response_and_model_path():
    handler = JsonHandler([
        (
            200,
            {
                "candidates": [
                    {
                        "content": {"parts": [{"text": "Gemini你好"}]},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15},
            },
        )
    ])
    result = chat_completion(
        _base_config(
            model="google/gemini-2.5-flash",
            base_url="https://generativelanguage.googleapis.com/v1beta",
            max_attempts=1,
        ),
        [{"role": "system", "content": "你是助手"}, {"role": "user", "content": "你好"}],
        transport=httpx.MockTransport(handler),
    )
    assert result.text == "Gemini你好"
    assert result.provider == llm_compat.PROVIDER_GEMINI_NATIVE
    assert "/models/gemini-2.5-flash:generateContent" in handler.requests[0]["url"]
    assert handler.requests[0]["body"]["systemInstruction"]["parts"][0]["text"] == "你是助手"
    assert result.usage["total_tokens"] == 15


def test_dashscope_app_mode():
    handler = JsonHandler([
        (
            200,
            {
                "output": {"text": "应用模式回复", "finish_reason": "stop"},
                "usage": {"input_tokens": 8, "output_tokens": 4, "total_tokens": 12},
            },
        )
    ])
    result = chat_completion(
        _base_config(
            model="custom",
            base_url="https://dashscope.aliyuncs.com/api/v1/apps/app123",
            max_attempts=1,
        ),
        [{"role": "system", "content": "你是助手"}, {"role": "user", "content": "你好"}],
        transport=httpx.MockTransport(handler),
    )
    assert result.text == "应用模式回复"
    assert result.provider == llm_compat.PROVIDER_DASHSCOPE_APP
    assert "app123" in handler.requests[0]["url"]


def test_parse_extra_body_ignores_invalid_json():
    assert llm_compat.parse_extra_body('{"top_p": 0.9}') == {"top_p": 0.9}
    assert llm_compat.parse_extra_body("not-json") == {}


def test_content_list_without_type_is_extracted():
    content = [{"text": "第一段"}, {"type": "text", "text": "第二段"}]
    assert llm_compat.extract_text_from_content(content) == "第一段第二段"


def test_usage_accepts_string_and_float_values():
    handler = JsonHandler([
        (
            200,
            {
                "choices": [{"message": {"content": "你好"}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": "10",
                    "completion_tokens": 5.0,
                    "total_tokens": "15.0",
                },
            },
        )
    ])
    result = chat_completion(
        _base_config(max_attempts=1),
        [{"role": "user", "content": "你好"}],
        transport=httpx.MockTransport(handler),
    )
    assert result.usage == {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "reasoning_tokens": 0,
        "total_tokens": 15,
    }


def test_vision_config_falls_back_to_main_credentials():
    settings = {
        "model_name": "main-model",
        "api_key": "main-key",
        "base_url": "https://main.example.com/v1",
        "vision_model_name": "",
        "vision_api_key": "",
        "vision_base_url": "",
    }
    config = llm_compat.config_from_settings(settings, use_vision=True)
    assert config.model == "main-model"
    assert config.api_key == "main-key"
    assert config.base_url == "https://main.example.com/v1"


def test_vision_key_is_not_replaced_by_main_key_when_vision_target_is_complete():
    settings = {
        "model_name": "main-model",
        "api_key": "main-key",
        "base_url": "https://main.example.com/v1",
        "vision_model_name": "vision-model",
        "vision_api_key": "",
        "vision_base_url": "https://vision.example.com/v1",
    }
    config = llm_compat.config_from_settings(settings, use_vision=True)
    assert config.model == "vision-model"
    assert config.api_key == ""
    assert config.base_url == "https://vision.example.com/v1"


def test_fallback_is_tried_after_auth_failure():
    def handler(request: httpx.Request) -> httpx.Response:
        if "primary.example.com" in str(request.url):
            return httpx.Response(401, json={"error": {"message": "invalid api key"}})
        return httpx.Response(200, json=_ok("备用模型回复")[1])

    primary = _base_config(
        model="primary-model",
        api_key="bad-key",
        base_url="https://primary.example.com/v1",
        max_attempts=1,
    )
    fallback = LLMConfig(
        model="backup-model",
        api_key="backup-key",
        base_url="https://backup.example.com/v1",
        max_attempts=1,
    )
    result = chat_completion(
        primary,
        [{"role": "user", "content": "你好"}],
        transport=httpx.MockTransport(handler),
        fallback_config=fallback,
    )
    assert result.text == "备用模型回复"
    assert result.fallback_used is True
    assert result.model == "backup-model"


def test_config_from_settings_honors_timeout_and_reasoning_model():
    config = llm_compat.config_from_settings(
        {
            "model_name": "reasoner",
            "api_key": "key",
            "base_url": "https://example.com/v1",
            "request_timeout": 15,
            "reasoning_model": True,
            "temperature": 0.7,
        }
    )
    assert config.timeout == 15
    assert config.temperature is None


def test_config_from_settings_rejects_invalid_timeout():
    config = llm_compat.config_from_settings(
        {"model_name": "m", "api_key": "k", "base_url": "https://example.com/v1", "request_timeout": "abc"}
    )
    assert config.timeout == llm_compat.DEFAULT_TIMEOUT
