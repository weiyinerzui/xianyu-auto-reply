"""登录审计 / 注册限流 / IP 黑名单（C5）。

本项目没有 Redis，也不打算引入，所以这里采用单进程内的低成本实现：

1. **登录审计**：`login_logs` 表记录账号、邮箱、IP、UA、方式、结果与原因。
   只记录身份标识和结果，**密码与验证码明文永远不落库**。
2. **频控**：进程内滑动窗口，按 ``IP + 邮箱`` 双维度对注册与验证码发送限流。
   窗口在进程重启后归零，对单机部署是可接受的取舍（不引入外部依赖）。
3. **IP 黑名单**：复用 ``system_settings.auth_denied_ips``（逗号分隔），
   读取后做 60 秒进程内缓存，登录 / 注册 / 发码三个入口统一校验。

设计约束：
- 限流器用 ``threading.Lock`` 保护，因为 uvicorn 的同步路由跑在线程池里；
- 同一次请求的多维度检查必须原子完成（全过才占位），避免"一个维度被刷爆、
  另一个维度还放行"的绕过；
- 黑名单/反代开关读取失败时按"不拦截"降级，不能因为配置读不出来把所有人挡在门外。
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Deque, Dict, Iterable, Optional, Tuple

from loguru import logger

# 注册：与上游保持同一量级（同 IP 24h 4 次、同邮箱 24h 2 次）
REGISTER_IP_LIMIT = 4
REGISTER_EMAIL_LIMIT = 2
REGISTER_WINDOW_SECONDS = 24 * 60 * 60

# 验证码发送：比注册宽松，但仍要挡住脚本刷邮件
SEND_CODE_IP_LIMIT = 20
SEND_CODE_EMAIL_LIMIT = 10
SEND_CODE_WINDOW_SECONDS = 60 * 60

# 黑名单缓存时长
DENIED_IPS_TTL_SECONDS = 60
# 限流表条目上限：超过后清掉最久未活跃的一部分，避免长跑进程内存无界增长
MAX_LIMITER_KEYS = 5000

_DENIED_IPS_KEY = 'auth_denied_ips'
_TRUST_FORWARDED_KEY = 'auth_trust_forwarded'


def normalize_ip(ip: Optional[str]) -> str:
    """把常见写法的 IP 归一，便于黑名单与限流键匹配。"""
    text = str(ip or '').strip()
    if not text:
        return ''
    if text.startswith('[') and ']' in text:
        text = text[1:text.index(']')]
    if text.lower().startswith('::ffff:'):
        text = text[7:]
    if text.lower() == 'localhost':
        return '127.0.0.1'
    return text


def parse_denied_ips(raw: Optional[str]) -> frozenset:
    """解析 ``auth_denied_ips``：逗号/分号/空白分隔都接受。"""
    if not raw:
        return frozenset()
    normalized = str(raw).replace(',', ' ').replace(';', ' ').replace('\n', ' ')
    return frozenset(
        normalized_ip for normalized_ip in (normalize_ip(part) for part in normalized.split())
        if normalized_ip
    )


class SlidingWindowLimiter:
    """进程内滑动窗口限流器。

    ``try_consume`` 会先检查全部维度，全部未超限才统一占位，
    保证多维度检查的原子性。
    """

    def __init__(self, max_keys: int = MAX_LIMITER_KEYS):
        self._events: Dict[str, Deque[float]] = {}
        self._lock = threading.Lock()
        self._max_keys = max(100, int(max_keys))

    def try_consume(
        self,
        checks: Iterable[Tuple[str, int, int]],
        now: Optional[float] = None,
    ) -> Tuple[bool, str]:
        """尝试为一次操作占位。

        Args:
            checks: ``(key, limit, window_seconds)`` 的可迭代对象
            now: 测试注入用，默认取 ``time.monotonic()``

        Returns:
            ``(allowed, blocked_key)``；被拒时 blocked_key 是超限维度。
        """
        current = time.monotonic() if now is None else now
        prepared: Dict[str, Tuple[list, int]] = {}
        with self._lock:
            for key, limit, window in checks:
                limit = max(1, int(limit))
                window = max(1, int(window))
                events = [t for t in self._events.get(key, ()) if current - t < window]
                prepared[key] = (events, limit)
                if len(events) >= limit:
                    self._events[key] = deque(events)
                    return False, key

            for key, (events, _limit) in prepared.items():
                events.append(current)
                self._events[key] = deque(events)
            self._prune_locked()
            return True, ''

    def remaining(
        self,
        key: str,
        limit: int,
        window_seconds: int,
        now: Optional[float] = None,
    ) -> int:
        """剩余可用次数（仅供观测/测试）。"""
        current = time.monotonic() if now is None else now
        window = max(1, int(window_seconds))
        with self._lock:
            events = [t for t in self._events.get(key, ()) if current - t < window]
            self._events[key] = deque(events)
            return max(0, int(limit) - len(events))

    def reset(self) -> None:
        """清空所有窗口（测试用）。"""
        with self._lock:
            self._events.clear()

    def _prune_locked(self) -> None:
        if len(self._events) <= self._max_keys:
            return
        # 按最近一次事件时间排序，丢弃最陈旧的一批
        ordered = sorted(
            self._events.items(),
            key=lambda item: item[1][-1] if item[1] else 0.0,
        )
        drop_count = max(1, len(ordered) // 10)
        for key, _ in ordered[:drop_count]:
            self._events.pop(key, None)


_limiter = SlidingWindowLimiter()


def check_register_allowed(client_ip: str, email: str) -> Tuple[bool, str]:
    """注册准入：IP 与邮箱双维度同时占位。"""
    ip = normalize_ip(client_ip) or 'unknown'
    mail = str(email or '').strip().lower() or 'unknown'
    return _limiter.try_consume([
        (f'register:ip:{ip}', REGISTER_IP_LIMIT, REGISTER_WINDOW_SECONDS),
        (f'register:email:{mail}', REGISTER_EMAIL_LIMIT, REGISTER_WINDOW_SECONDS),
    ])


def check_send_code_allowed(client_ip: str, email: str) -> Tuple[bool, str]:
    """验证码发送准入：IP 与邮箱双维度同时占位。"""
    ip = normalize_ip(client_ip) or 'unknown'
    mail = str(email or '').strip().lower() or 'unknown'
    return _limiter.try_consume([
        (f'send_code:ip:{ip}', SEND_CODE_IP_LIMIT, SEND_CODE_WINDOW_SECONDS),
        (f'send_code:email:{mail}', SEND_CODE_EMAIL_LIMIT, SEND_CODE_WINDOW_SECONDS),
    ])


def reset_limiter() -> None:
    """清空限流窗口（测试用）。"""
    _limiter.reset()


# ==================== 系统设置读取（带短缓存） ====================

_settings_cache: Dict[str, Tuple[float, str]] = {}
_settings_lock = threading.Lock()


def _read_setting(key: str, default: str = '') -> str:
    """读取 system_settings，失败时返回默认值（60 秒缓存）。"""
    now = time.monotonic()
    with _settings_lock:
        cached = _settings_cache.get(key)
        if cached and now - cached[0] < DENIED_IPS_TTL_SECONDS:
            return cached[1]
    try:
        from db_manager import db_manager
        value = db_manager.get_system_setting(key)
        text = default if value is None else str(value)
    except Exception as e:  # pragma: no cover - 配置读取失败不应影响登录
        logger.warning(f"读取系统设置 {key} 失败，按默认值处理: {e}")
        text = default
    with _settings_lock:
        _settings_cache[key] = (now, text)
    return text


def clear_settings_cache() -> None:
    """清空设置缓存（修改黑名单后调用，或测试用）。"""
    with _settings_lock:
        _settings_cache.clear()


def get_denied_ips() -> frozenset:
    """当前 IP 黑名单（带缓存）。"""
    return parse_denied_ips(_read_setting(_DENIED_IPS_KEY, ''))


def is_ip_denied(client_ip: Optional[str]) -> bool:
    """判断客户端 IP 是否在黑名单中。"""
    ip = normalize_ip(client_ip)
    if not ip:
        return False
    return ip in get_denied_ips()


def trust_forwarded_header() -> bool:
    """是否信任 X-Forwarded-For（仅反代部署时开启）。"""
    return _read_setting(_TRUST_FORWARDED_KEY, 'false').strip().lower() in (
        'true', '1', 'yes', 'on',
    )


def client_ip_from_request(request) -> str:
    """从请求中取客户端 IP。

    默认只信 ``request.client.host``；显式开启 ``auth_trust_forwarded`` 后
    才读取 ``X-Forwarded-For`` 的第一个地址，避免默认配置下被伪造头绕过限流。
    """
    if request is None:
        return 'unknown'
    if trust_forwarded_header():
        forwarded = request.headers.get('x-forwarded-for', '') if request.headers else ''
        if forwarded:
            first = forwarded.split(',')[0]
            ip = normalize_ip(first)
            if ip:
                return ip
    client = getattr(request, 'client', None)
    return normalize_ip(getattr(client, 'host', '')) or 'unknown'


def user_agent_from_request(request) -> str:
    if request is None:
        return ''
    try:
        return str(request.headers.get('user-agent', ''))[:300]
    except Exception:  # pragma: no cover - 防御性兜底
        return ''


def record_login_event(username: str = None, email: str = None,
                      client_ip: str = None, user_agent: str = None,
                      login_type: str = 'password', success: bool = False,
                      reason: str = None) -> None:
    """写一条审计日志；任何异常都只记日志，绝不影响认证流程。"""
    try:
        from db_manager import db_manager
        db_manager.add_login_log(
            username=username,
            email=email,
            client_ip=client_ip,
            user_agent=user_agent,
            login_type=login_type,
            success=success,
            reason=reason,
        )
    except Exception as e:  # pragma: no cover - 审计失败不应阻断登录
        logger.warning(f"写入登录审计失败，已忽略: {e}")
