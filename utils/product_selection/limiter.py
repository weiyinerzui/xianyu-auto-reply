"""选品雷达 A4：请求节流与风控预算（纯内存，无网络）。

间隔与上限是和用户确认过的风控策略，不要"优化"这些数字：
- 搜索请求间隔 4–6 秒随机，详情请求间隔 8–11 秒随机（按当前请求类型取间隔）；
- 单关键词最多 3 页（+1 个 7 天上新页），单次扫描最多 10 个关键词，
  即搜索请求预算 40、详情请求预算 50；
- 每账号每天最多 300 个请求（搜索 + 详情共用一个当日计数）；
- 命中风控调用方应 trip() 熔断该账号 30 分钟。
sleep / now 可注入，测试永不真等；当日自然日翻转用 _local_today（可替换）。
"""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass
from datetime import date, datetime
from typing import Awaitable, Callable, Optional

SEARCH_GAP_RANGE = (4.0, 6.0)        # 搜索请求间隔（秒），随机
DETAIL_GAP_RANGE = (8.0, 11.0)       # 详情请求间隔（秒），随机
MAX_PAGES_PER_KEYWORD = 3
MAX_KEYWORDS_PER_SCAN = 10
MAX_SEARCH_REQUESTS_PER_SCAN = 40
MAX_DETAIL_REQUESTS_PER_SCAN = 50
MAX_REQUESTS_PER_ACCOUNT_PER_DAY = 300
CIRCUIT_BREAK_MINUTES = 30

_REQUEST_KINDS = ("search", "detail")


def _local_today() -> date:
    """本地自然日（测试可替换以模拟跨天）。"""
    return datetime.now().date()


@dataclass
class ScanBudget:
    """单次扫描的请求预算：计数可变，remaining_* 只读。"""

    search_limit: int
    detail_limit: int
    search_used: int = 0
    detail_used: int = 0

    @property
    def remaining_search(self) -> int:
        return self.search_limit - self.search_used

    @property
    def remaining_detail(self) -> int:
        return self.detail_limit - self.detail_used


class LimiterExceeded(Exception):
    """扫描预算或账号当日预算已用尽。"""


class CircuitBroken(Exception):
    """账号已熔断；remaining_seconds 为剩余熔断秒数，reason 为熔断原因。"""

    def __init__(self, reason: str, remaining_seconds: float) -> None:
        super().__init__(f"账号已熔断：{reason}（剩余 {remaining_seconds:.0f} 秒）")
        self.reason = reason
        self.remaining_seconds = remaining_seconds


class RequestLimiter:
    """搜索/详情请求节流器：间隔抖动 + 扫描预算 + 当日预算 + 账号熔断。"""

    def __init__(
        self,
        *,
        search_gap: tuple[float, float] = SEARCH_GAP_RANGE,
        detail_gap: tuple[float, float] = DETAIL_GAP_RANGE,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self._search_gap = search_gap
        self._detail_gap = detail_gap
        self._sleep = sleep
        self._now = now
        self._has_request = False
        self._day: Optional[date] = None
        self._day_counts: dict[str, int] = {}
        self._circuits: dict[str, tuple[str, float]] = {}

    async def acquire(self, kind: str, *, cookie_id: str, scan_budget: ScanBudget) -> None:
        """请求前置检查 + 间隔等待；熔断抛 CircuitBroken，预算用尽抛 LimiterExceeded。"""
        gap = self._gap_for(kind)
        self._ensure_day()
        self._check_circuit(cookie_id)
        self._check_budget(kind, cookie_id, scan_budget)
        if self._has_request:
            await self._sleep(random.uniform(*gap))
        self._has_request = True
        self._charge(kind, cookie_id, scan_budget)

    def trip(self, cookie_id: str, reason: str) -> None:
        """熔断该账号 CIRCUIT_BREAK_MINUTES 分钟。"""
        self._circuits[cookie_id] = (reason, self._now() + CIRCUIT_BREAK_MINUTES * 60)

    def is_tripped(self, cookie_id: str) -> Optional[str]:
        """仍熔断返回原因；到期自动清除并返回 None。"""
        entry = self._circuits.get(cookie_id)
        if entry is None:
            return None
        reason, expiry = entry
        if self._now() >= expiry:
            del self._circuits[cookie_id]
            return None
        return reason

    # ---- 内部 ----

    def _gap_for(self, kind: str) -> tuple[float, float]:
        if kind == "search":
            return self._search_gap
        if kind == "detail":
            return self._detail_gap
        raise ValueError(f"未知的请求类型: {kind!r}（应为 {_REQUEST_KINDS}）")

    def _ensure_day(self) -> None:
        today = _local_today()
        if self._day != today:
            self._day = today
            self._day_counts = {}

    def _check_circuit(self, cookie_id: str) -> None:
        entry = self._circuits.get(cookie_id)
        if entry is None:
            return
        reason, expiry = entry
        if self._now() < expiry:
            raise CircuitBroken(reason, expiry - self._now())

    def _check_budget(self, kind: str, cookie_id: str, scan_budget: ScanBudget) -> None:
        if kind == "search":
            used, limit = scan_budget.search_used, scan_budget.search_limit
        else:
            used, limit = scan_budget.detail_used, scan_budget.detail_limit
        if used >= limit:
            raise LimiterExceeded(f"本次扫描 {kind} 预算已用尽（{used}/{limit}）")
        if self._day_counts.get(cookie_id, 0) + 1 > MAX_REQUESTS_PER_ACCOUNT_PER_DAY:
            raise LimiterExceeded(
                f"账号 {cookie_id} 当日请求已达上限 {MAX_REQUESTS_PER_ACCOUNT_PER_DAY}"
            )

    def _charge(self, kind: str, cookie_id: str, scan_budget: ScanBudget) -> None:
        if kind == "search":
            scan_budget.search_used += 1
        else:
            scan_budget.detail_used += 1
        self._day_counts[cookie_id] = self._day_counts.get(cookie_id, 0) + 1
