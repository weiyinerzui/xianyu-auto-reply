"""选品雷达 A4 limiter 单元测试：注入假 sleep 与假时钟，绝不真等。"""

import asyncio
from datetime import date

import pytest

from utils.product_selection import limiter as lim
from utils.product_selection.limiter import (
    CIRCUIT_BREAK_MINUTES,
    DETAIL_GAP_RANGE,
    MAX_REQUESTS_PER_ACCOUNT_PER_DAY,
    SEARCH_GAP_RANGE,
    CircuitBroken,
    LimiterExceeded,
    RequestLimiter,
    ScanBudget,
)


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.current = start

    def __call__(self) -> float:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current += seconds


class FakeSleeper:
    def __init__(self) -> None:
        self.durations: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.durations.append(seconds)


def _limiter() -> tuple[RequestLimiter, FakeClock, FakeSleeper]:
    clock = FakeClock()
    sleeper = FakeSleeper()
    limiter = RequestLimiter(sleep=sleeper, now=clock)
    return limiter, clock, sleeper


def _acquire(
    limiter: RequestLimiter,
    kind: str,
    cookie_id: str = "c1",
    budget: ScanBudget | None = None,
) -> None:
    if budget is None:
        budget = ScanBudget(search_limit=10, detail_limit=10)
    asyncio.run(limiter.acquire(kind, cookie_id=cookie_id, scan_budget=budget))


# ==================== 间隔 ====================

def test_first_acquire_does_not_sleep() -> None:
    limiter, _, sleeper = _limiter()
    _acquire(limiter, "search")
    assert sleeper.durations == []


def test_search_gap_within_range() -> None:
    limiter, _, sleeper = _limiter()
    _acquire(limiter, "search")
    _acquire(limiter, "search")
    assert len(sleeper.durations) == 1
    assert SEARCH_GAP_RANGE[0] <= sleeper.durations[0] <= SEARCH_GAP_RANGE[1]


def test_detail_gap_within_range() -> None:
    limiter, _, sleeper = _limiter()
    _acquire(limiter, "detail")
    _acquire(limiter, "detail")
    assert len(sleeper.durations) == 1
    assert DETAIL_GAP_RANGE[0] <= sleeper.durations[0] <= DETAIL_GAP_RANGE[1]


def test_gap_follows_current_request_kind() -> None:
    """搜索之后的下一个详情请求等待的是详情间隔（按当前请求类型）。"""
    limiter, _, sleeper = _limiter()
    _acquire(limiter, "search")
    _acquire(limiter, "detail")
    assert len(sleeper.durations) == 1
    assert DETAIL_GAP_RANGE[0] <= sleeper.durations[0] <= DETAIL_GAP_RANGE[1]


# ==================== 扫描预算 ====================

def test_scan_budget_exhaustion_raises() -> None:
    limiter, _, sleeper = _limiter()
    budget = ScanBudget(search_limit=2, detail_limit=1)
    _acquire(limiter, "search", budget=budget)
    _acquire(limiter, "search", budget=budget)
    assert budget.remaining_search == 0
    with pytest.raises(LimiterExceeded):
        _acquire(limiter, "search", budget=budget)
    _acquire(limiter, "detail", budget=budget)  # 详情预算尚未用尽
    with pytest.raises(LimiterExceeded):
        _acquire(limiter, "detail", budget=budget)
    # 失败的请求不计数、不 sleep
    assert budget.search_used == 2
    assert budget.detail_used == 1
    assert len(sleeper.durations) == 2


def test_scan_budget_remaining_read_only() -> None:
    budget = ScanBudget(search_limit=5, detail_limit=3)
    assert budget.remaining_search == 5
    assert budget.remaining_detail == 3
    budget.search_used = 2
    assert budget.remaining_search == 3
    with pytest.raises(AttributeError):
        budget.remaining_search = 0


# ==================== 熔断 ====================

def test_trip_sets_reason_and_blocks_acquire() -> None:
    limiter, _, _ = _limiter()
    limiter.trip("c1", "RGV587 风控")
    assert limiter.is_tripped("c1") == "RGV587 风控"
    with pytest.raises(CircuitBroken) as exc_info:
        _acquire(limiter, "search", cookie_id="c1")
    assert 0 < exc_info.value.remaining_seconds <= CIRCUIT_BREAK_MINUTES * 60
    assert limiter.is_tripped("c2") is None  # 其他账号不受影响


def test_circuit_remaining_seconds_decreases() -> None:
    limiter, clock, _ = _limiter()
    limiter.trip("c1", "RGV587")
    clock.advance(60.0)
    with pytest.raises(CircuitBroken) as exc_info:
        _acquire(limiter, "search", cookie_id="c1")
    assert exc_info.value.remaining_seconds == pytest.approx(CIRCUIT_BREAK_MINUTES * 60 - 60.0)


def test_circuit_auto_clears_after_expiry() -> None:
    limiter, clock, sleeper = _limiter()
    limiter.trip("c1", "RGV587")
    clock.advance(CIRCUIT_BREAK_MINUTES * 60 + 1.0)
    assert limiter.is_tripped("c1") is None
    _acquire(limiter, "search", cookie_id="c1")  # 不再抛 CircuitBroken


def test_is_tripped_unknown_cookie() -> None:
    limiter, _, _ = _limiter()
    assert limiter.is_tripped("nobody") is None


# ==================== 当日预算 ====================

def test_day_counter_limit() -> None:
    limiter, _, _ = _limiter()
    budget = ScanBudget(search_limit=10_000, detail_limit=10_000)
    for i in range(MAX_REQUESTS_PER_ACCOUNT_PER_DAY):
        _acquire(limiter, "search" if i % 2 == 0 else "detail", cookie_id="day", budget=budget)
    with pytest.raises(LimiterExceeded):
        _acquire(limiter, "search", cookie_id="day", budget=budget)
    # 搜索 + 详情共用同一个当日计数
    with pytest.raises(LimiterExceeded):
        _acquire(limiter, "detail", cookie_id="day", budget=budget)
    # 其他账号不受影响
    _acquire(limiter, "search", cookie_id="other")


def test_day_counter_resets_on_calendar_change(monkeypatch: pytest.MonkeyPatch) -> None:
    limiter, _, _ = _limiter()
    budget = ScanBudget(search_limit=10_000, detail_limit=10_000)
    monkeypatch.setattr(lim, "_local_today", lambda: date(2024, 6, 10))
    for _ in range(MAX_REQUESTS_PER_ACCOUNT_PER_DAY):
        _acquire(limiter, "search", cookie_id="day", budget=budget)
    with pytest.raises(LimiterExceeded):
        _acquire(limiter, "search", cookie_id="day", budget=budget)
    monkeypatch.setattr(lim, "_local_today", lambda: date(2024, 6, 11))
    _acquire(limiter, "search", cookie_id="day", budget=budget)  # 新一天计数归零


# ==================== 入参防御 ====================

def test_unknown_kind_rejected() -> None:
    limiter, _, _ = _limiter()
    with pytest.raises(ValueError):
        _acquire(limiter, "publish")
