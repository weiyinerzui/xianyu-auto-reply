"""登录审计 / 注册限流 / IP 黑名单（C5）测试。

不依赖真实网络：限流器直接注入时间戳，黑名单与审计走临时 SQLite。
"""

import pytest

from db_manager import db_manager
from utils import login_audit
from utils.login_audit import (
    REGISTER_EMAIL_LIMIT,
    REGISTER_IP_LIMIT,
    SlidingWindowLimiter,
    check_register_allowed,
    check_send_code_allowed,
    client_ip_from_request,
    is_ip_denied,
    normalize_ip,
    parse_denied_ips,
    record_login_event,
    reset_limiter,
)


@pytest.fixture(autouse=True)
def _clean_audit_state():
    login_audit.clear_settings_cache()
    reset_limiter()
    yield
    reset_limiter()
    db_manager.set_system_setting('auth_denied_ips', '')
    db_manager.set_system_setting('auth_trust_forwarded', 'false')
    login_audit.clear_settings_cache()


class FakeClient:
    def __init__(self, host):
        self.host = host


class FakeRequest:
    def __init__(self, host, headers=None):
        self.client = FakeClient(host)
        self.headers = headers or {}


# ==================== 归一化与黑名单 ====================


def test_normalize_ip_variants():
    assert normalize_ip(' 1.2.3.4 ') == '1.2.3.4'
    assert normalize_ip('::ffff:10.0.0.1') == '10.0.0.1'
    assert normalize_ip('[::1]') == '::1'
    assert normalize_ip('localhost') == '127.0.0.1'
    assert normalize_ip(None) == ''


def test_parse_denied_ips_accepts_mixed_separators():
    denied = parse_denied_ips(' 1.1.1.1, 2.2.2.2;3.3.3.3\n::ffff:4.4.4.4 ')
    assert denied == {'1.1.1.1', '2.2.2.2', '3.3.3.3', '4.4.4.4'}
    assert parse_denied_ips('') == frozenset()


def test_is_ip_denied_reads_system_setting():
    db_manager.set_system_setting('auth_denied_ips', '6.6.6.6, ::ffff:7.7.7.7')
    login_audit.clear_settings_cache()

    assert is_ip_denied('6.6.6.6') is True
    assert is_ip_denied('7.7.7.7') is True
    assert is_ip_denied('8.8.8.8') is False
    assert is_ip_denied(None) is False


def test_client_ip_ignores_forwarded_header_by_default():
    req = FakeRequest('10.0.0.9', {'x-forwarded-for': '1.1.1.1, 2.2.2.2'})
    assert client_ip_from_request(req) == '10.0.0.9'


def test_client_ip_trusts_forwarded_header_when_enabled():
    db_manager.set_system_setting('auth_trust_forwarded', 'true')
    login_audit.clear_settings_cache()

    req = FakeRequest('10.0.0.9', {'x-forwarded-for': '1.1.1.1, 2.2.2.2'})
    assert client_ip_from_request(req) == '1.1.1.1'


# ==================== 限流器 ====================


def test_limiter_allows_up_to_limit_then_blocks():
    limiter = SlidingWindowLimiter()
    checks = [('k', 3, 60)]
    for i in range(3):
        assert limiter.try_consume(checks, now=100.0 + i) == (True, '')
    assert limiter.try_consume(checks, now=103.0) == (False, 'k')


def test_limiter_window_slides():
    limiter = SlidingWindowLimiter()
    checks = [('k', 2, 10)]
    assert limiter.try_consume(checks, now=0.0)[0]
    assert limiter.try_consume(checks, now=5.0)[0]
    assert limiter.try_consume(checks, now=9.0)[0] is False
    # 第 1 次发生在 0s，到 10s 已滑出窗口
    assert limiter.try_consume(checks, now=10.1)[0] is True


def test_limiter_multi_dimension_is_all_or_nothing():
    limiter = SlidingWindowLimiter()
    checks = [('ip', 2, 60), ('email', 1, 60)]

    assert limiter.try_consume(checks, now=0.0) == (True, '')
    # 邮箱维度已满：整次请求被拒，IP 维度也不能被偷偷占位
    allowed, blocked = limiter.try_consume(checks, now=1.0)
    assert allowed is False
    assert blocked == 'email'
    assert limiter.remaining('ip', 2, 60, now=1.0) == 1


def test_register_limits_ip_and_email():
    for i in range(REGISTER_EMAIL_LIMIT):
        allowed, _ = check_register_allowed('9.9.9.9', 'A@Example.com')
        assert allowed is True

    # 同邮箱第 3 次被拒
    assert check_register_allowed('9.9.9.9', 'a@example.com')[0] is False
    # 换邮箱后，同 IP 仍可继续，直到 IP 上限
    allowed_same_ip = sum(
        1 for _ in range(REGISTER_IP_LIMIT)
        if check_register_allowed('9.9.9.9', f'other{_}@example.com')[0]
    )
    assert allowed_same_ip == REGISTER_IP_LIMIT - REGISTER_EMAIL_LIMIT


def test_send_code_has_separate_budget():
    # 注册配额被刷爆，不应该影响发码
    for _ in range(REGISTER_IP_LIMIT):
        check_register_allowed('5.5.5.5', f'u{_}@example.com')
    assert check_register_allowed('5.5.5.5', 'new@example.com')[0] is False
    assert check_send_code_allowed('5.5.5.5', 'new@example.com')[0] is True


# ==================== 审计日志 ====================


def test_login_log_roundtrip_and_filters():
    record_login_event(
        username='alice', email='alice@example.com', client_ip='1.2.3.4',
        user_agent='pytest-ua', login_type='password', success=False,
        reason='用户名或密码错误',
    )
    record_login_event(
        username='bob', email='bob@example.com', client_ip='5.6.7.8',
        user_agent='pytest-ua', login_type='email_code', success=True,
    )

    failed = db_manager.get_login_logs(success=False, limit=50)
    assert any(log['username'] == 'alice' for log in failed)
    assert all(log['success'] is False for log in failed)

    bob_logs = db_manager.get_login_logs(login_type='email_code', limit=10)
    assert [log['username'] for log in bob_logs][0] == 'bob'
    assert db_manager.get_login_logs_count(login_type='email_code') >= 1
    assert db_manager.get_login_logs_count(client_ip='1.2.3.4') >= 1


def test_login_log_truncates_long_fields():
    record_login_event(
        username='u' * 200, email='e' * 400, client_ip='i' * 200,
        user_agent='a' * 1000, login_type='password', success=False,
        reason='r' * 500,
    )
    logs = db_manager.get_login_logs(limit=1)
    latest = logs[0]
    assert len(latest['username']) == 64
    assert len(latest['email']) == 254
    assert len(latest['client_ip']) == 64
    assert len(latest['user_agent']) == 300
    assert len(latest['reason']) == 200


def test_record_login_event_never_raises(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError('db down')

    monkeypatch.setattr(db_manager, 'add_login_log', boom)
    # 审计失败不能影响调用方
    record_login_event(username='x', login_type='password', success=True)
