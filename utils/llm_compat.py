"""统一 LLM 调用兼容层。

目标：
- 覆盖 OpenAI 兼容接口、Azure OpenAI、Gemini 原生 REST、Gemini OpenAI 兼容路径、
  DashScope 应用模式（/apps/）；
- 对 content=None / 空字符串 / finish_reason=length 做统一处理；
- 遇到服务商不支持 max_tokens、temperature 等参数时，自动降级并缓存能力；
- 对超时、连接失败、429、5xx 做有限重试；连续失败时熔断；
- 支持备用模型、额外参数 JSON、可读错误提示和调用可观测性。

该模块只依赖 httpx，不依赖 openai SDK，便于在不同 Python 环境运行。
"""

from __future__ import annotations

import base64
import json
import random
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import parse_qs, quote, urlparse

import httpx
from loguru import logger

DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_TIMEOUT = 60.0
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_RETRY_BACKOFF = 0.5
DEFAULT_AZURE_API_VERSION = "2024-02-01"
MAX_PARAM_RETRIES = 4
MAX_IMAGE_BYTES = 8 * 1024 * 1024

PROVIDER_OPENAI = "openai"
PROVIDER_GEMINI_OPENAI = "gemini_openai"
PROVIDER_GEMINI_NATIVE = "gemini_native"
PROVIDER_DASHSCOPE_APP = "dashscope_app"
PROVIDER_AZURE = "azure"

OPENAI_LIKE_PROVIDERS = frozenset({PROVIDER_OPENAI, PROVIDER_GEMINI_OPENAI})


# ==================== 数据结构 ====================


@dataclass(frozen=True)
class LLMConfig:
    """一次 LLM 调用的完整配置。"""

    model: str
    api_key: str = ""
    base_url: str = ""
    timeout: float = DEFAULT_TIMEOUT
    max_tokens: int = 500
    temperature: Optional[float] = 0.7
    extra_body: Mapping[str, Any] = field(default_factory=dict)
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    retry_backoff: float = DEFAULT_RETRY_BACKOFF
    cookie_id: str = ""
    purpose: str = "reply"
    provider: str = ""

    def safe_summary(self) -> str:
        """用于日志的脱敏摘要。"""
        return (
            f"provider={self.provider or 'auto'} model={self.model or '-'} "
            f"base_url={_host(self.base_url) or '-'} api_key={mask_key(self.api_key)}"
        )


@dataclass(frozen=True)
class LLMResult:
    """一次成功的 LLM 调用结果。"""

    text: str
    provider: str
    model: str
    finish_reason: Optional[str] = None
    usage: Mapping[str, int] = field(default_factory=dict)
    latency_ms: int = 0
    attempts: int = 1
    reasoning_text: str = ""
    used_reasoning: bool = False
    fallback_used: bool = False


class LLMCompatError(RuntimeError):
    """统一的可读 LLM 错误。"""

    def __init__(
        self,
        kind: str,
        message: str,
        *,
        hint: str = "",
        status_code: Optional[int] = None,
        provider: str = "",
        model: str = "",
        attempts: int = 0,
        retryable: bool = False,
        response_body: str = "",
        finish_reason: Optional[str] = None,
    ):
        super().__init__(message)
        self.kind = kind
        self.hint = hint
        self.status_code = status_code
        self.provider = provider
        self.model = model
        self.attempts = attempts
        self.retryable = retryable
        self.response_body = response_body
        self.finish_reason = finish_reason

    def user_message(self) -> str:
        return f"{self}。{self.hint}" if self.hint else str(self)


# ==================== 基础工具 ====================


def mask_key(api_key: str) -> str:
    """脱敏 API Key，禁止在日志中输出完整值。"""
    if not api_key:
        return "None"
    if len(api_key) <= 4:
        return "***"
    return f"***{api_key[-4:]}"


def _host(base_url: str) -> str:
    try:
        return urlparse((base_url or "").strip()).hostname or ""
    except Exception:
        return ""


def is_local_base_url(base_url: str) -> bool:
    """判断是否为本机/局域网地址（这类地址通常允许空 API Key）。"""
    host = _host(base_url).lower()
    if not host:
        return False
    if host in {"localhost", "127.0.0.1", "::1", "0.0.0.0", "host.docker.internal"}:
        return True
    if host.startswith("192.168.") or host.startswith("10."):
        return True
    if host.startswith("172."):
        try:
            second = int(host.split(".")[1])
            return 16 <= second <= 31
        except (ValueError, IndexError):
            return False
    return False


def detect_provider(base_url: str, model: str = "") -> str:
    """根据 Base URL 和模型名判断服务商类型。"""
    url = (base_url or "").strip().lower()
    host = _host(url)
    path = urlparse(url).path.lower()
    model_lower = (model or "").lower()

    if "openai.azure.com" in host or "api-version=" in url or "/openai/deployments/" in path:
        return PROVIDER_AZURE

    if "dashscope.aliyuncs.com" in host:
        return PROVIDER_DASHSCOPE_APP if "/apps/" in path else PROVIDER_OPENAI

    if host in {"generativelanguage.googleapis.com", "aiplatform.googleapis.com"}:
        return PROVIDER_GEMINI_OPENAI if "/openai" in path else PROVIDER_GEMINI_NATIVE

    # 未配置 Base URL 且模型名明确是 Gemini 时，沿用旧行为走 Gemini 原生接口
    if not url and "gemini" in model_lower:
        return PROVIDER_GEMINI_NATIVE

    return PROVIDER_OPENAI


def build_openai_chat_url(base_url: str) -> str:
    """把用户填写的 Base URL 规范化为 /chat/completions 完整地址。"""
    base = (base_url or DEFAULT_OPENAI_BASE_URL).strip().rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    lowered = base.lower()
    known_suffixes = (
        "/v1",
        "/compatible-mode/v1",
        "/v1beta/openai",
        "/openai",
    )
    if lowered.endswith(known_suffixes):
        return f"{base}/chat/completions"
    parsed = urlparse(base)
    if parsed.path in {"", "/"}:
        return f"{base}/v1/chat/completions"
    return f"{base}/chat/completions"


def build_azure_chat_url(base_url: str, model: str) -> str:
    """构造 Azure OpenAI chat/completions 地址。"""
    raw = (base_url or "").strip()
    if not raw:
        raise LLMCompatError("config", "Azure OpenAI 未配置 Base URL", hint="请填写 https://<resource>.openai.azure.com")
    parsed = urlparse(raw)
    query = parse_qs(parsed.query)
    api_version = (query.get("api-version") or [DEFAULT_AZURE_API_VERSION])[0]
    base = raw.split("?", 1)[0].rstrip("/")
    if "/chat/completions" in base.lower():
        return f"{base}?api-version={quote(api_version)}"
    if "/openai/deployments/" in base.lower():
        return f"{base}/chat/completions?api-version={quote(api_version)}"
    if base.lower().endswith("/openai"):
        return f"{base}/deployments/{quote(model)}/chat/completions?api-version={quote(api_version)}"
    return f"{base}/openai/deployments/{quote(model)}/chat/completions?api-version={quote(api_version)}"


def build_gemini_url(base_url: str, model: str) -> str:
    """构造 Gemini 原生 generateContent 地址。"""
    base = (base_url or DEFAULT_GEMINI_BASE_URL).strip().rstrip("/")
    if ":generateContent" in base:
        return base
    if "/models/" in base:
        return f"{base}:generateContent"
    model_name = (model or "").split("/")[-1].strip()
    if not model_name:
        raise LLMCompatError("config", "Gemini 未配置模型名称", hint="例如 gemini-2.5-flash")
    return f"{base}/models/{quote(model_name)}:generateContent"


def parse_extra_body(value: Any) -> Dict[str, Any]:
    """解析额外参数 JSON；非法内容只告警并忽略，避免拖垮全部回复。"""
    if value is None or value == "":
        return {}
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError) as exc:
            logger.warning(f"额外参数 JSON 解析失败，已忽略: {exc}")
            return {}
        if isinstance(parsed, dict):
            return parsed
        logger.warning("额外参数 JSON 必须是对象，已忽略")
    return {}


def extract_text_from_content(content: Any) -> str:
    """从 OpenAI/Gemini 各种 content 形态中提取纯文本。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, Mapping):
                item_type = str(item.get("type") or "")
                # 部分网关省略 type，只返回 {"text": "..."}，也要兼容
                if isinstance(item.get("text"), str) and (
                    not item_type or item_type in {"text", "output_text", "input_text"}
                ):
                    parts.append(item["text"])
                elif isinstance(item.get("content"), str):
                    parts.append(item["content"])
        return "".join(parts).strip()
    if isinstance(content, Mapping):
        if isinstance(content.get("text"), str):
            return content["text"].strip()
        if isinstance(content.get("content"), str):
            return content["content"].strip()
    return str(content).strip()


def extract_openai_message(message: Mapping[str, Any]) -> Tuple[str, str]:
    """返回 (正文, reasoning_content)。兼容 content=None 的服务商。"""
    if not isinstance(message, Mapping):
        return "", ""
    text = extract_text_from_content(message.get("content"))
    reasoning = ""
    for key in ("reasoning_content", "reasoning"):
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            reasoning = value.strip()
            break
    return text, reasoning


def _as_int(value: Any, default: int = 0) -> int:
    """容错整数转换：部分网关会把 token 数返回成字符串或浮点数。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default


def _normalize_usage(usage: Mapping[str, Any]) -> Dict[str, int]:
    """统一不同服务商的 usage 字段名。"""
    if not isinstance(usage, Mapping):
        return {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "reasoning_tokens": 0,
            "total_tokens": 0,
        }
    completion_details = usage.get("completion_tokens_details") or {}
    reasoning_tokens = 0
    if isinstance(completion_details, Mapping):
        reasoning_tokens = _as_int(completion_details.get("reasoning_tokens"))
    if not reasoning_tokens:
        reasoning_tokens = _as_int(usage.get("reasoning_tokens"))
    if not reasoning_tokens:
        reasoning_tokens = _as_int(usage.get("thoughtsTokenCount"))

    prompt_tokens = _as_int(
        usage.get("prompt_tokens") or usage.get("promptTokenCount") or usage.get("input_tokens")
    )
    completion_tokens = _as_int(
        usage.get("completion_tokens")
        or usage.get("candidatesTokenCount")
        or usage.get("output_tokens")
    )
    total_tokens = _as_int(
        usage.get("total_tokens") or usage.get("totalTokenCount") or (prompt_tokens + completion_tokens)
    )
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "reasoning_tokens": reasoning_tokens,
        "total_tokens": total_tokens,
    }


def _positive_float(value: Any, default: float) -> float:
    """把配置值转成正数浮点；非法值回退默认值。"""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def config_from_settings(
    settings: Mapping[str, Any],
    *,
    cookie_id: str = "",
    use_vision: bool = False,
    max_tokens: int = 500,
    temperature: Optional[float] = 0.7,
    purpose: str = "reply",
) -> LLMConfig:
    """从数据库设置构造 LLMConfig。"""
    prefix = "vision_" if use_vision else ""
    model = str(settings.get(f"{prefix}model_name") or "").strip()
    api_key = str(settings.get(f"{prefix}api_key") or "").strip()
    base_url = str(settings.get(f"{prefix}base_url") or "").strip()

    # 视觉模型名称/地址缺失时回退到文本配置；Key 只在视觉配置不完整时借用。
    # 注意：视觉 Key 为空时不会把图片发给主文本模型——调用方应先降级为纯文本。
    if use_vision and (not model or not base_url):
        main_model = str(settings.get("model_name") or "").strip()
        main_api_key = str(settings.get("api_key") or "").strip()
        main_base_url = str(settings.get("base_url") or "").strip()
        model = model or main_model
        base_url = base_url or main_base_url
        if not api_key:
            api_key = main_api_key

    # 推理模型通常不接受 temperature，显式置空由兼容层省略该参数。
    if settings.get("reasoning_model"):
        temperature = None

    return LLMConfig(
        model=model,
        api_key=api_key,
        base_url=base_url,
        timeout=_positive_float(settings.get("request_timeout"), DEFAULT_TIMEOUT),
        max_tokens=max_tokens,
        temperature=temperature,
        extra_body=parse_extra_body(settings.get("extra_body_json")),
        cookie_id=cookie_id,
        purpose=purpose,
    )


def build_fallback_config(
    settings: Mapping[str, Any],
    *,
    cookie_id: str = "",
    max_tokens: int = 500,
    temperature: Optional[float] = 0.7,
    purpose: str = "reply",
) -> Optional[LLMConfig]:
    """构造备用模型配置；未配置备用模型时返回 None。"""
    backup_model = str(settings.get("backup_model_name") or "").strip()
    backup_api_key = str(settings.get("backup_api_key") or "").strip()
    backup_base_url = str(settings.get("backup_base_url") or "").strip()
    if not (backup_model or backup_api_key or backup_base_url):
        return None
    model = backup_model or str(settings.get("model_name") or "").strip()
    api_key = backup_api_key or str(settings.get("api_key") or "").strip()
    base_url = backup_base_url or str(settings.get("base_url") or "").strip()
    if not model:
        return None
    if settings.get("reasoning_model"):
        temperature = None
    return LLMConfig(
        model=model,
        api_key=api_key,
        base_url=base_url,
        timeout=_positive_float(settings.get("request_timeout"), DEFAULT_TIMEOUT),
        max_tokens=max_tokens,
        temperature=temperature,
        extra_body=parse_extra_body(settings.get("extra_body_json")),
        cookie_id=cookie_id,
        purpose=f"{purpose}_fallback",
    )


# ==================== 熔断与能力缓存 ====================


_circuit_lock = threading.Lock()
_circuit_state: Dict[str, Dict[str, float]] = {}
_CIRCUIT_FAILURE_THRESHOLD = 5
_CIRCUIT_OPEN_SECONDS = 60.0


def _circuit_key(config: LLMConfig, provider: str) -> str:
    return f"{config.cookie_id}|{provider}|{_host(config.base_url)}|{config.model}"


def _check_circuit(key: str) -> None:
    now = time.time()
    with _circuit_lock:
        state = _circuit_state.get(key)
        if not state:
            return
        open_until = state.get("open_until", 0.0)
        if open_until > now:
            raise LLMCompatError(
                "circuit_open",
                "该模型连续失败次数过多，已暂时熔断",
                hint=f"约 {int(open_until - now)} 秒后自动恢复；请检查服务商状态/额度",
                retryable=False,
            )


def _circuit_failure(key: str) -> None:
    with _circuit_lock:
        state = _circuit_state.setdefault(key, {"failures": 0.0, "open_until": 0.0})
        state["failures"] = state.get("failures", 0.0) + 1
        if state["failures"] >= _CIRCUIT_FAILURE_THRESHOLD:
            state["open_until"] = time.time() + _CIRCUIT_OPEN_SECONDS
            state["failures"] = 0.0


def _circuit_success(key: str) -> None:
    with _circuit_lock:
        _circuit_state.pop(key, None)


def _load_param_state(config: LLMConfig) -> Tuple[Dict[str, Any], bool]:
    """加载参数能力缓存。返回 (状态, 是否来自数据库)。"""
    provider = config.provider or detect_provider(config.base_url, config.model)
    key = _circuit_key(config, provider)
    state: Dict[str, Any] = {
        "param_mode": "max_tokens",
        "temperature": config.temperature,
        "dirty": False,
    }
    try:
        from db_manager import db_manager

        cached = db_manager.get_llm_capability(key)
        if cached:
            state["param_mode"] = cached.get("param_mode") or "max_tokens"
            if cached.get("temperature_enabled") is False:
                state["temperature"] = None
            return state, True
    except Exception as exc:
        logger.debug(f"读取 LLM 能力缓存失败（忽略）: {exc}")
    return state, False


def _save_param_state(config: LLMConfig, state: Mapping[str, Any]) -> None:
    provider = config.provider or detect_provider(config.base_url, config.model)
    key = _circuit_key(config, provider)
    try:
        from db_manager import db_manager

        db_manager.save_llm_capability(
            provider_key=key,
            cookie_id=config.cookie_id,
            base_url_host=_host(config.base_url),
            model=config.model,
            param_mode=str(state.get("param_mode") or "max_tokens"),
            temperature_enabled=state.get("temperature") is not None,
        )
    except Exception as exc:
        logger.debug(f"写入 LLM 能力缓存失败（忽略）: {exc}")


# ==================== 错误处理 ====================


def _extract_error_message(body: str) -> str:
    if not body:
        return ""
    try:
        data = json.loads(body)
    except (TypeError, ValueError):
        return body[:300]
    if isinstance(data, Mapping):
        error = data.get("error")
        if isinstance(error, Mapping):
            return str(error.get("message") or error.get("code") or "")[:300]
        if isinstance(error, str):
            return error[:300]
        for key in ("message", "msg", "detail"):
            if isinstance(data.get(key), str):
                return data[key][:300]
    return body[:300]


def _error_from_status(status_code: int, body: str, *, provider: str, model: str) -> LLMCompatError:
    message = _extract_error_message(body) or f"HTTP {status_code}"
    lowered = f"{message} {body}".lower()

    if status_code in (401, 403):
        return LLMCompatError(
            "auth",
            f"认证失败（HTTP {status_code}）: {message}",
            hint="请检查 API Key 是否正确/过期，以及 Base URL 是否属于同一服务商",
            status_code=status_code,
            provider=provider,
            model=model,
            response_body=body[:500],
        )
    if status_code == 404:
        return LLMCompatError(
            "not_found",
            f"接口或模型不存在（HTTP 404）: {message}",
            hint="请检查模型名称与 Base URL；部分服务商要求 Base URL 包含 /v1 或完整路径",
            status_code=status_code,
            provider=provider,
            model=model,
            response_body=body[:500],
        )
    if status_code == 429:
        quota_words = ("quota", "insufficient", "balance", "额度", "余额", "欠费")
        kind = "quota" if any(word in lowered for word in quota_words) else "rate_limit"
        hint = "请检查账户余额/额度" if kind == "quota" else "请稍后重试或降低并发"
        return LLMCompatError(
            kind,
            f"请求受限（HTTP 429）: {message}",
            hint=hint,
            status_code=status_code,
            provider=provider,
            model=model,
            retryable=True,
            response_body=body[:500],
        )
    if status_code in (408, 409, 425):
        return LLMCompatError(
            "timeout" if status_code == 408 else "server",
            f"服务商暂时不可用（HTTP {status_code}）: {message}",
            hint="已自动重试；如持续失败请稍后再试",
            status_code=status_code,
            provider=provider,
            model=model,
            retryable=True,
            response_body=body[:500],
        )
    if status_code >= 500:
        return LLMCompatError(
            "server",
            f"服务商内部错误（HTTP {status_code}）: {message}",
            hint="已自动重试；如持续失败请检查服务商状态",
            status_code=status_code,
            provider=provider,
            model=model,
            retryable=True,
            response_body=body[:500],
        )
    if status_code in (400, 422):
        return LLMCompatError(
            "bad_request",
            f"请求参数不被服务商接受（HTTP {status_code}）: {message}",
            hint="已尝试自动降级 max_tokens/temperature；如仍失败，请检查模型名称或用“额外参数 JSON”按服务商文档配置",
            status_code=status_code,
            provider=provider,
            model=model,
            response_body=body[:500],
        )
    return LLMCompatError(
        "bad_response",
        f"服务商返回异常状态（HTTP {status_code}）: {message}",
        hint="请检查 Base URL 是否指向 OpenAI 兼容接口",
        status_code=status_code,
        provider=provider,
        model=model,
        response_body=body[:500],
    )


def _downgrade_params(error: LLMCompatError, state: Dict[str, Any]) -> bool:
    """根据 400 错误自动降级参数。返回 True 表示应重试。"""
    if error.kind != "bad_request":
        return False
    body = f"{error.response_body} {error}".lower()

    if "max_completion_tokens" in body and state.get("param_mode") != "max_completion_tokens":
        state["param_mode"] = "max_completion_tokens"
        state["dirty"] = True
        logger.info("服务商要求 max_completion_tokens，已切换参数并重试")
        return True

    if state.get("temperature") is not None and "temperature" in body:
        unsupported = ("unsupported", "not support", "does not support", "不支持", "unknown", "unrecognized", "invalid")
        if any(word in body for word in unsupported):
            state["temperature"] = None
            state["dirty"] = True
            logger.info("服务商不支持 temperature，已移除该参数并重试")
            return True

    if state.get("param_mode") == "max_tokens" and "max_tokens" in body:
        unsupported = ("unsupported", "not support", "does not support", "不支持", "unknown", "unrecognized")
        if any(word in body for word in unsupported):
            state["param_mode"] = "max_completion_tokens"
            state["dirty"] = True
            logger.info("服务商不支持 max_tokens，已切换为 max_completion_tokens 并重试")
            return True

    return False


# ==================== HTTP 调用 ====================


def _post_json(
    url: str,
    headers: Mapping[str, str],
    payload: Mapping[str, Any],
    *,
    timeout: float,
    provider: str,
    model: str,
    transport: Optional[httpx.BaseTransport] = None,
) -> Mapping[str, Any]:
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout), transport=transport) as client:
            response = client.post(url, headers=dict(headers), json=dict(payload))
    except httpx.TimeoutException as exc:
        raise LLMCompatError(
            "timeout",
            f"请求超时（{timeout:g}s）",
            hint="可尝试增大超时时间或检查网络/代理",
            provider=provider,
            model=model,
            retryable=True,
        ) from exc
    except httpx.HTTPError as exc:
        raise LLMCompatError(
            "connection",
            f"连接服务商失败: {exc}",
            hint="请检查 Base URL、网络、代理和 DNS",
            provider=provider,
            model=model,
            retryable=True,
        ) from exc

    if response.status_code >= 400:
        body = response.text[:1000]
        raise _error_from_status(response.status_code, body, provider=provider, model=model)

    try:
        data = response.json()
    except ValueError as exc:
        raise LLMCompatError(
            "bad_response",
            "服务商返回的不是 JSON",
            hint=f"响应片段: {response.text[:200]}",
            status_code=response.status_code,
            provider=provider,
            model=model,
        ) from exc
    if not isinstance(data, Mapping):
        raise LLMCompatError(
            "bad_response",
            "服务商返回的 JSON 结构异常",
            hint="期望顶层为对象",
            status_code=response.status_code,
            provider=provider,
            model=model,
        )
    return data


def _openai_like_messages(messages: Sequence[Mapping[str, Any]], image_urls: Optional[Sequence[str]]) -> List[Dict[str, Any]]:
    normalized = [dict(message) for message in messages]
    if not image_urls:
        return normalized
    for index in range(len(normalized) - 1, -1, -1):
        message = normalized[index]
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, list):
            parts = list(content)
        elif isinstance(content, str):
            parts = [{"type": "text", "text": content}]
        else:
            parts = []
        for url in image_urls:
            if isinstance(url, str) and url.strip():
                parts.append({"type": "image_url", "image_url": {"url": url}})
        normalized[index] = {**message, "content": parts}
        break
    return normalized


def _call_openai_compatible(
    config: LLMConfig,
    messages: Sequence[Mapping[str, Any]],
    image_urls: Optional[Sequence[str]],
    state: Mapping[str, Any],
    transport: Optional[httpx.BaseTransport],
) -> LLMResult:
    provider = config.provider
    is_azure = provider == PROVIDER_AZURE
    if is_azure:
        url = build_azure_chat_url(config.base_url, config.model)
        headers = {"Content-Type": "application/json", "api-key": config.api_key}
    else:
        url = build_openai_chat_url(config.base_url)
        headers = {"Content-Type": "application/json"}
        if config.api_key:
            headers["Authorization"] = f"Bearer {config.api_key}"

    payload: Dict[str, Any] = dict(config.extra_body or {})
    payload["model"] = config.model
    payload["messages"] = _openai_like_messages(messages, image_urls)
    payload["stream"] = False
    if config.max_tokens:
        payload[str(state.get("param_mode") or "max_tokens")] = int(config.max_tokens)
    temperature = state.get("temperature")
    if temperature is not None:
        payload["temperature"] = float(temperature)

    data = _post_json(
        url,
        headers,
        payload,
        timeout=config.timeout,
        provider=provider,
        model=config.model,
        transport=transport,
    )

    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LLMCompatError(
            "empty_response",
            "服务商未返回 choices",
            hint="请确认 Base URL 指向的是 chat/completions 接口",
            provider=provider,
            model=config.model,
            response_body=json.dumps(data, ensure_ascii=False)[:500],
        )

    choice = choices[0] if isinstance(choices[0], Mapping) else {}
    message = choice.get("message") if isinstance(choice, Mapping) else {}
    text, reasoning = extract_openai_message(message if isinstance(message, Mapping) else {})
    finish_reason = choice.get("finish_reason") if isinstance(choice, Mapping) else None
    finish_reason = str(finish_reason).lower() if finish_reason else None
    usage = _normalize_usage(data.get("usage") or {})

    # 注意：reasoning_content 是模型思维链，绝不能作为买家可见回复发送。
    # 只有在正文为空时按空回复处理，触发放大 token 预算/备用模型/兜底话术。
    used_reasoning = False

    if not text:
        if finish_reason in {"length", "max_tokens"}:
            raise LLMCompatError(
                "length",
                "模型输出被截断且正文为空（finish_reason=length）",
                hint="推理模型可能把 max_tokens 消耗在隐藏推理上，已尝试放大 token 预算",
                provider=provider,
                model=config.model,
                finish_reason=finish_reason,
            )
        if finish_reason in {"content_filter", "safety"}:
            raise LLMCompatError(
                "content_filtered",
                "模型输出被内容安全策略拦截",
                hint="请调整提问方式或模型；这类空回复不是网络问题",
                provider=provider,
                model=config.model,
                finish_reason=finish_reason,
            )
        raise LLMCompatError(
            "empty_response",
            "服务商返回空内容（content=None/空字符串）",
            hint="常见原因：网关兼容性问题、token 预算不足、内容审核。已记录 finish_reason，便于定位",
            provider=provider,
            model=config.model,
            finish_reason=finish_reason,
            response_body=json.dumps(data, ensure_ascii=False)[:500],
        )

    if finish_reason in {"length", "max_tokens"} and len(text) < 5:
        raise LLMCompatError(
            "length",
            "模型输出过短且被截断（finish_reason=length）",
            hint="已尝试放大 token 预算",
            provider=provider,
            model=config.model,
            finish_reason=finish_reason,
        )

    return LLMResult(
        text=text,
        provider=provider,
        model=config.model,
        finish_reason=finish_reason,
        usage=usage,
        reasoning_text=reasoning,
        used_reasoning=used_reasoning,
    )


def _image_to_gemini_part(
    url: str,
    *,
    timeout: float,
    transport: Optional[httpx.BaseTransport],
) -> Optional[Dict[str, Any]]:
    """把图片 URL/data URI 转为 Gemini inlineData。失败时跳过图片。"""
    try:
        if url.startswith("data:"):
            header, _, data = url.partition(",")
            mime = header[5:].split(";")[0] or "image/png"
            return {"inlineData": {"mimeType": mime, "data": data}}
        with httpx.Client(timeout=httpx.Timeout(min(timeout, 10.0)), transport=transport) as client:
            response = client.get(url)
        if response.status_code >= 400:
            logger.debug(f"Gemini 图片下载失败 HTTP {response.status_code}: {_host(url)}")
            return None
        content = response.content
        if len(content) > MAX_IMAGE_BYTES:
            logger.warning(f"Gemini 图片超过 {MAX_IMAGE_BYTES // 1024 // 1024}MB，已跳过")
            return None
        mime = response.headers.get("content-type", "image/jpeg").split(";")[0]
        if not mime.startswith("image/"):
            logger.debug(f"Gemini 图片类型不是 image/*，已跳过: {mime}")
            return None
        return {"inlineData": {"mimeType": mime, "data": base64.b64encode(content).decode("ascii")}}
    except Exception as exc:
        logger.debug(f"Gemini 图片转换失败（已跳过）: {exc}")
        return None


def _call_gemini_native(
    config: LLMConfig,
    messages: Sequence[Mapping[str, Any]],
    image_urls: Optional[Sequence[str]],
    state: Mapping[str, Any],
    transport: Optional[httpx.BaseTransport],
) -> LLMResult:
    contents: List[Dict[str, Any]] = []
    system_parts: List[str] = []

    for message in messages:
        role = str(message.get("role") or "user")
        content = message.get("content")
        if role == "system":
            text = extract_text_from_content(content)
            if text:
                system_parts.append(text)
            continue
        parts: List[Dict[str, Any]] = []
        text = extract_text_from_content(content)
        if text:
            parts.append({"text": text})
        if parts:
            contents.append({"role": "model" if role == "assistant" else "user", "parts": parts})

    if not contents:
        raise LLMCompatError(
            "config",
            "Gemini 调用缺少用户内容",
            hint="至少需要一条 user 消息",
            provider=PROVIDER_GEMINI_NATIVE,
            model=config.model,
        )

    if image_urls:
        image_parts = [
            part
            for part in (
                _image_to_gemini_part(url, timeout=config.timeout, transport=transport)
                for url in image_urls
                if isinstance(url, str) and url.strip()
            )
            if part
        ]
        if image_parts:
            contents[-1]["parts"].extend(image_parts)

    generation_config: Dict[str, Any] = {"maxOutputTokens": int(config.max_tokens)}
    temperature = state.get("temperature")
    if temperature is not None:
        generation_config["temperature"] = float(temperature)

    payload: Dict[str, Any] = dict(config.extra_body or {})
    payload["contents"] = contents
    payload["generationConfig"] = {**(payload.get("generationConfig") or {}), **generation_config}
    if system_parts:
        payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}

    url = build_gemini_url(config.base_url, config.model)
    headers = {"Content-Type": "application/json", "x-goog-api-key": config.api_key}
    data = _post_json(
        url,
        headers,
        payload,
        timeout=config.timeout,
        provider=PROVIDER_GEMINI_NATIVE,
        model=config.model,
        transport=transport,
    )

    block_reason = (data.get("promptFeedback") or {}).get("blockReason")
    candidates = data.get("candidates")
    if block_reason or not isinstance(candidates, list) or not candidates:
        raise LLMCompatError(
            "content_filtered" if block_reason else "empty_response",
            f"Gemini 未返回候选内容（blockReason={block_reason or '-'}）",
            hint="请调整提问方式或模型；内容安全拦截会产生空回复",
            provider=PROVIDER_GEMINI_NATIVE,
            model=config.model,
            response_body=json.dumps(data, ensure_ascii=False)[:500],
        )

    candidate = candidates[0] if isinstance(candidates[0], Mapping) else {}
    parts = ((candidate.get("content") or {}).get("parts") or []) if isinstance(candidate, Mapping) else []
    text_parts: List[str] = []
    reasoning_parts: List[str] = []
    for part in parts:
        if not isinstance(part, Mapping) or not isinstance(part.get("text"), str):
            continue
        if part.get("thought") is True:
            reasoning_parts.append(part["text"])
        else:
            text_parts.append(part["text"])

    text = "".join(text_parts).strip()
    reasoning = "".join(reasoning_parts).strip()
    # 思维链不能作为买家可见回复发送
    used_reasoning = False

    finish_reason_raw = candidate.get("finishReason") if isinstance(candidate, Mapping) else None
    finish_reason = str(finish_reason_raw).lower() if finish_reason_raw else None
    usage = _normalize_usage(data.get("usageMetadata") or {})

    if not text:
        if finish_reason in {"max_tokens", "length"}:
            raise LLMCompatError(
                "length",
                "Gemini 输出被截断且正文为空",
                hint="推理模型可能消耗了 maxOutputTokens，已尝试放大 token 预算",
                provider=PROVIDER_GEMINI_NATIVE,
                model=config.model,
                finish_reason=finish_reason,
            )
        raise LLMCompatError(
            "empty_response",
            f"Gemini 返回空内容（finishReason={finish_reason or '-'}）",
            hint="可能是内容审核、token 预算不足或模型不兼容",
            provider=PROVIDER_GEMINI_NATIVE,
            model=config.model,
            finish_reason=finish_reason,
            response_body=json.dumps(data, ensure_ascii=False)[:500],
        )

    if finish_reason in {"max_tokens", "length"} and len(text) < 5:
        raise LLMCompatError(
            "length",
            "Gemini 输出过短且被截断",
            hint="已尝试放大 token 预算",
            provider=PROVIDER_GEMINI_NATIVE,
            model=config.model,
            finish_reason=finish_reason,
        )

    return LLMResult(
        text=text,
        provider=PROVIDER_GEMINI_NATIVE,
        model=config.model,
        finish_reason=finish_reason,
        usage=usage,
        reasoning_text=reasoning,
        used_reasoning=used_reasoning,
    )


def _call_dashscope_app(
    config: LLMConfig,
    messages: Sequence[Mapping[str, Any]],
    image_urls: Optional[Sequence[str]],
    state: Mapping[str, Any],
    transport: Optional[httpx.BaseTransport],
) -> LLMResult:
    if image_urls:
        raise LLMCompatError(
            "unsupported",
            "DashScope 应用模式不支持图片输入",
            hint="请为账号配置视觉模型，或改用 DashScope compatible-mode",
            provider=PROVIDER_DASHSCOPE_APP,
            model=config.model,
        )

    base_url = config.base_url or ""
    if "/apps/" not in base_url:
        raise LLMCompatError(
            "config",
            "DashScope 应用模式地址中缺少 /apps/{app_id}",
            hint="示例: https://dashscope.aliyuncs.com/api/v1/apps/<app_id>",
            provider=PROVIDER_DASHSCOPE_APP,
            model=config.model,
        )
    app_id = base_url.split("/apps/", 1)[1].split("/")[0].split("?")[0]
    url = f"https://dashscope.aliyuncs.com/api/v1/apps/{app_id}/completion"

    system_content = ""
    user_contents: List[str] = []
    for message in messages:
        role = message.get("role")
        text = extract_text_from_content(message.get("content"))
        if role == "system":
            system_content = text
        elif role == "user":
            user_contents.append(text)
    user_content = "\n".join([item for item in user_contents if item]).strip()
    if system_content and user_content:
        prompt = f"{system_content}\n\n用户问题：{user_content}\n\n请直接回答用户的问题："
    else:
        prompt = user_content or system_content
    if not prompt:
        raise LLMCompatError(
            "config",
            "DashScope 应用模式缺少 prompt",
            hint="至少需要一条 system 或 user 消息",
            provider=PROVIDER_DASHSCOPE_APP,
            model=config.model,
        )

    parameters: Dict[str, Any] = {"max_tokens": int(config.max_tokens)}
    temperature = state.get("temperature")
    if temperature is not None:
        parameters["temperature"] = float(temperature)
    payload = {
        "input": {"prompt": prompt},
        "parameters": parameters,
        "debug": {},
        **dict(config.extra_body or {}),
    }
    headers = {
        "Authorization": f"Bearer {config.api_key}",
        "Content-Type": "application/json",
    }
    data = _post_json(
        url,
        headers,
        payload,
        timeout=config.timeout,
        provider=PROVIDER_DASHSCOPE_APP,
        model=config.model,
        transport=transport,
    )

    output = data.get("output") or {}
    text = extract_text_from_content(output.get("text")) if isinstance(output, Mapping) else ""
    if not text:
        code = data.get("code") or ""
        message = data.get("message") or ""
        if code or message:
            raise LLMCompatError(
                "bad_response",
                f"DashScope 应用返回错误: {code} {message}".strip(),
                hint="请检查应用 ID、API Key 和应用配置",
                provider=PROVIDER_DASHSCOPE_APP,
                model=config.model,
                response_body=json.dumps(data, ensure_ascii=False)[:500],
            )
        raise LLMCompatError(
            "empty_response",
            "DashScope 应用返回空内容",
            hint="请检查应用是否已发布、是否有输出",
            provider=PROVIDER_DASHSCOPE_APP,
            model=config.model,
            response_body=json.dumps(data, ensure_ascii=False)[:500],
        )

    usage = _normalize_usage(data.get("usage") or {})
    finish_reason = output.get("finish_reason") if isinstance(output, Mapping) else None
    return LLMResult(
        text=text,
        provider=PROVIDER_DASHSCOPE_APP,
        model=config.model,
        finish_reason=str(finish_reason).lower() if finish_reason else None,
        usage=usage,
    )


def _dispatch_provider(
    config: LLMConfig,
    messages: Sequence[Mapping[str, Any]],
    image_urls: Optional[Sequence[str]],
    state: Mapping[str, Any],
    transport: Optional[httpx.BaseTransport],
) -> LLMResult:
    provider = config.provider
    if provider in OPENAI_LIKE_PROVIDERS or provider == PROVIDER_AZURE:
        return _call_openai_compatible(config, messages, image_urls, state, transport)
    if provider == PROVIDER_GEMINI_NATIVE:
        return _call_gemini_native(config, messages, image_urls, state, transport)
    if provider == PROVIDER_DASHSCOPE_APP:
        return _call_dashscope_app(config, messages, image_urls, state, transport)
    raise LLMCompatError(
        "config",
        f"未知的 LLM 服务商类型: {provider}",
        hint="请检查 Base URL 配置",
        provider=provider,
        model=config.model,
    )


def _validate_config(config: LLMConfig) -> LLMConfig:
    provider = config.provider or detect_provider(config.base_url, config.model)
    if provider in OPENAI_LIKE_PROVIDERS and not config.model:
        raise LLMCompatError("config", "未配置模型名称", hint="请在 AI 设置中填写 model_name")
    if provider == PROVIDER_AZURE:
        if not config.model:
            raise LLMCompatError("config", "Azure 未配置部署名（model_name）")
        if not config.base_url:
            raise LLMCompatError("config", "Azure 未配置 Base URL")
        if not config.api_key:
            raise LLMCompatError("config", "Azure 未配置 API Key")
    if (
        provider == PROVIDER_GEMINI_NATIVE
        and not config.api_key
        and not is_local_base_url(config.base_url)
    ):
        raise LLMCompatError("auth", "Gemini 未配置 API Key")
    if (
        provider == PROVIDER_DASHSCOPE_APP
        and not config.api_key
        and not is_local_base_url(config.base_url)
    ):
        raise LLMCompatError("auth", "DashScope 应用模式未配置 API Key")
    return replace(config, provider=provider)


def _backoff_seconds(base: float, attempt: int) -> float:
    if base <= 0:
        return 0.0
    return min(4.0, base * (2 ** max(0, attempt - 1))) + random.uniform(0, base / 2)


def _record_call(
    *,
    config: LLMConfig,
    result: Optional[LLMResult],
    error: Optional[LLMCompatError],
    trace: Mapping[str, Any],
    latency_ms: int,
    attempts: int,
) -> None:
    provider = config.provider or detect_provider(config.base_url, config.model)
    usage = result.usage if result else {}
    try:
        from db_manager import db_manager

        db_manager.add_ai_call_log(
            cookie_id=str(trace.get("cookie_id") or config.cookie_id or ""),
            chat_id=trace.get("chat_id"),
            item_id=trace.get("item_id"),
            purpose=str(trace.get("purpose") or config.purpose or "reply"),
            provider=provider,
            model=config.model,
            base_url_host=_host(config.base_url),
            sales_stage=trace.get("sales_stage"),
            finish_reason=(result.finish_reason if result else (error.finish_reason if error else None)),
            latency_ms=int(latency_ms),
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            reasoning_tokens=int(usage.get("reasoning_tokens") or 0),
            attempts=int(attempts),
            success=result is not None,
            fallback_used=bool(result.fallback_used) if result else False,
            error_type=error.kind if error else None,
            error_message=str(error)[:500] if error else None,
        )
    except Exception as exc:
        logger.debug(f"写入 AI 调用日志失败（忽略）: {exc}")

    model_label = f"{provider}/{config.model}"
    purpose = trace.get("purpose") or config.purpose
    if result is not None:
        logger.info(
            f"LLM调用成功 purpose={purpose} model={model_label} latency={latency_ms}ms "
            f"attempts={attempts} finish={result.finish_reason or '-'} "
            f"tokens={usage.get('total_tokens', 0)}(reasoning={usage.get('reasoning_tokens', 0)})"
            + (" used_reasoning=true" if result.used_reasoning else "")
        )
    else:
        logger.warning(
            f"LLM调用失败 purpose={purpose} model={model_label} latency={latency_ms}ms "
            f"attempts={attempts} kind={error.kind if error else 'unknown'} "
            f"status={error.status_code if error else '-'}"
        )


# ==================== 对外主入口 ====================


def chat_completion(
    config: LLMConfig,
    messages: Sequence[Mapping[str, Any]],
    *,
    image_urls: Optional[Sequence[str]] = None,
    transport: Optional[httpx.BaseTransport] = None,
    trace: Optional[Mapping[str, Any]] = None,
    fallback_config: Optional[LLMConfig] = None,
) -> LLMResult:
    """执行一次聊天补全，自动处理兼容性、重试、空回复和备用模型。

    Args:
        config: 主模型配置。
        messages: OpenAI 风格消息列表。
        image_urls: 图片 URL/data URI 列表；非空时按多模态发送。
        transport: 可注入的 httpx transport（测试用）。
        trace: 可观测性上下文，如 cookie_id/chat_id/item_id/sales_stage。
        fallback_config: 主模型失败后尝试的备用模型配置。
    """
    trace_dict: Dict[str, Any] = dict(trace or {})
    trace_dict.setdefault("cookie_id", config.cookie_id)
    trace_dict.setdefault("purpose", config.purpose)

    try:
        return _chat_with_retries(config, messages, image_urls, transport, trace_dict)
    except LLMCompatError as primary:
        if fallback_config and fallback_config.model:
            # 主备目标完全相同时不重试，避免同一配置失败两次。
            # 认证/404/配置错误也要尝试备用模型：备用模型可能使用不同的 Key、地址或模型名。
            primary_target = (
                (config.model or "").strip(),
                _host(config.base_url),
                config.api_key,
            )
            fallback_target = (
                (fallback_config.model or "").strip(),
                _host(fallback_config.base_url),
                fallback_config.api_key,
            )
            if fallback_target != primary_target:
                logger.warning(f"主模型失败（{primary.kind}），尝试备用模型 {fallback_config.model}")
                try:
                    result = _chat_with_retries(
                        replace(fallback_config, max_attempts=1),
                        messages,
                        image_urls,
                        transport,
                        {**trace_dict, "purpose": f"{trace_dict.get('purpose', 'reply')}_fallback"},
                    )
                    return replace(result, fallback_used=True)
                except LLMCompatError as fallback_error:
                    raise LLMCompatError(
                        primary.kind,
                        str(primary),
                        hint=f"{primary.hint}；备用模型也失败（{fallback_error.kind}）: {fallback_error}",
                        status_code=primary.status_code,
                        provider=primary.provider,
                        model=primary.model,
                        attempts=primary.attempts + fallback_error.attempts,
                        retryable=False,
                        response_body=primary.response_body,
                        finish_reason=primary.finish_reason,
                    ) from primary
        raise


def _chat_with_retries(
    config: LLMConfig,
    messages: Sequence[Mapping[str, Any]],
    image_urls: Optional[Sequence[str]],
    transport: Optional[httpx.BaseTransport],
    trace: Mapping[str, Any],
) -> LLMResult:
    validated = _validate_config(config)
    provider = validated.provider
    key = _circuit_key(validated, provider)
    _check_circuit(key)

    state, loaded_from_db = _load_param_state(validated)
    attempts = 0
    param_retries = 0
    started = time.monotonic()
    last_error: Optional[LLMCompatError] = None

    while attempts < max(1, int(validated.max_attempts)):
        _check_circuit(key)
        attempts += 1
        call_config = replace(
            validated,
            max_tokens=int(validated.max_tokens),
            temperature=state.get("temperature"),
        )
        try:
            result = _dispatch_provider(call_config, messages, image_urls, state, transport)
            latency_ms = int((time.monotonic() - started) * 1000)
            result = replace(result, attempts=attempts + param_retries, latency_ms=latency_ms)
            _circuit_success(key)
            if state.get("dirty") or not loaded_from_db:
                _save_param_state(validated, state)
            _record_call(
                config=validated,
                result=result,
                error=None,
                trace=trace,
                latency_ms=latency_ms,
                attempts=attempts + param_retries,
            )
            return result
        except LLMCompatError as error:
            error.attempts = attempts + param_retries
            last_error = error

            if error.kind == "bad_request" and param_retries < MAX_PARAM_RETRIES and _downgrade_params(error, state):
                param_retries += 1
                attempts -= 1  # 参数协商不计入网络重试预算
                continue

            if error.kind == "length" and attempts < max(1, int(validated.max_attempts)):
                new_budget = max(1500, int(validated.max_tokens) * 3)
                if new_budget > int(validated.max_tokens):
                    logger.info(f"输出被截断，放大 token 预算 {validated.max_tokens} -> {new_budget} 后重试")
                    validated = replace(validated, max_tokens=new_budget)
                    continue

            if error.retryable and attempts < max(1, int(validated.max_attempts)):
                delay = _backoff_seconds(validated.retry_backoff, attempts)
                logger.info(f"LLM 调用可重试错误（{error.kind}），{delay:.1f}s 后重试 ({attempts}/{validated.max_attempts})")
                time.sleep(delay)
                continue

            break

    latency_ms = int((time.monotonic() - started) * 1000)
    _circuit_failure(key)
    if last_error is None:
        last_error = LLMCompatError("unknown", "LLM 调用失败但未捕获到错误", provider=provider, model=validated.model)
    _record_call(
        config=validated,
        result=None,
        error=last_error,
        trace=trace,
        latency_ms=latency_ms,
        attempts=attempts + param_retries,
    )
    raise last_error
