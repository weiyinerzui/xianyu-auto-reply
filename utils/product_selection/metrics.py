"""选品雷达 A2：单关键词指标计算。

统一规则：取不到的值是 None，绝不填 0；计数类指标（want_ge100_count /
want_ge10_count）是唯二例外——没有就是 0。None 不参与均值/中位数/分位计算。
样本先按 item_id 去重（无 id 的样本互不去重），所有指标都基于去重后的样本。
"""
from __future__ import annotations

import statistics
from datetime import datetime, timedelta
from typing import Optional

from utils.product_selection.parser import SearchItem, SearchPage

_TOP_WANT_SAMPLE_SIZE = 10
_MIN_PRICED_FOR_QUARTILES = 4
_PRO_SELLER_RATING_THRESHOLD = 500
_NEW_LISTING_WINDOW = timedelta(days=7)
_SECONDS_PER_DAY = 86400.0


def _dedupe_by_item_id(items: list[SearchItem]) -> list[SearchItem]:
    """按 item_id 去重（保留首次出现；无 id 的样本视作互不相同）。"""
    seen: set[str] = set()
    unique: list[SearchItem] = []
    for item in items:
        if item.item_id is None:
            unique.append(item)
            continue
        if item.item_id not in seen:
            seen.add(item.item_id)
            unique.append(item)
    return unique


def _median_or_none(values: list[float]) -> Optional[float]:
    return statistics.median(values) if values else None


def _mean_or_none(values: list[float]) -> Optional[float]:
    return statistics.fmean(values) if values else None


def _age_days(item: SearchItem, sampled_at: datetime) -> Optional[float]:
    if item.published_at is None:
        return None
    delta = sampled_at - item.published_at
    return delta.total_seconds() / _SECONDS_PER_DAY


def _new_ratio_7d(new7d_num_found: Optional[int], num_found: Optional[int]) -> Optional[float]:
    """7 天上新页 numFound / 默认页 numFound，裁剪到 [0, 1]；任一缺失 → None。"""
    if new7d_num_found is None or not num_found:
        return None
    ratio = new7d_num_found / num_found
    return min(max(ratio, 0.0), 1.0)


def _new_listing_ratio(
    items: list[SearchItem], sample_count: int, sampled_at: datetime
) -> Optional[float]:
    """发布时间在采样时刻前 0–7 天内的件数 / 样本数；样本数为 0 → None。"""
    if not sample_count:
        return None
    fresh = sum(
        1
        for item in items
        if item.published_at is not None
        and timedelta(0) <= sampled_at - item.published_at <= _NEW_LISTING_WINDOW
    )
    return fresh / sample_count


def _price_metrics(prices: list[float]) -> dict:
    """价格四分位（线性插值）与离散度；有价样本少于 4 个时分位为 None。"""
    result: dict = {
        "price_p25": None,
        "price_p50": None,
        "price_p75": None,
        "price_dispersion": None,
    }
    if len(prices) < _MIN_PRICED_FOR_QUARTILES:
        return result
    p25, p50, p75 = statistics.quantiles(prices, n=4, method="inclusive")
    result.update(price_p25=p25, price_p50=p50, price_p75=p75)
    if p50 != 0:
        result["price_dispersion"] = (p75 - p25) / p50
    return result


def _count_tagged(items: list[SearchItem], needle: str) -> int:
    return sum(1 for item in items if any(needle in tag for tag in item.tag_contents))


def compute_keyword_metrics(
    items: list[SearchItem],
    *,
    first_page: SearchPage,
    new7d_num_found: Optional[int],
    sampled_at: datetime,
) -> dict:
    """计算单个关键词的全部指标（键清单见任务书 §3.2）。"""
    unique = _dedupe_by_item_id(items)
    sample_count = len(unique)
    wants = [item.want_count for item in unique if item.want_count is not None]
    top_wants = sorted(wants, reverse=True)[:_TOP_WANT_SAMPLE_SIZE]
    prices = [item.price for item in unique if item.price is not None]
    ratings = [item.seller_rating_count for item in unique if item.seller_rating_count is not None]
    good_rates = [item.seller_good_rate for item in unique if item.seller_good_rate is not None]
    ages = [age for age in (_age_days(item, sampled_at) for item in unique) if age is not None]
    return {
        "total_listings": first_page.num_found or None,
        "new_ratio_7d": _new_ratio_7d(new7d_num_found, first_page.num_found),
        "sample_count": sample_count,
        "want_top10_avg": _mean_or_none(top_wants),
        "want_median": _median_or_none(wants),
        "want_ge100_count": sum(1 for want in wants if want >= 100),
        "want_ge10_count": sum(1 for want in wants if want >= 10),
        "want_tag_ratio": len(wants) / sample_count if sample_count else 0.0,
        "new_listing_ratio": _new_listing_ratio(unique, sample_count, sampled_at),
        "age_median_days": _median_or_none(ages),
        **_price_metrics(prices),
        "price_drop_ratio": _count_tagged(unique, "降价") / sample_count if sample_count else 0.0,
        "free_ship_ratio": (
            _count_tagged(unique, "freeShippingIcon") / sample_count if sample_count else 0.0
        ),
        "pro_seller_ratio": (
            sum(1 for rating in ratings if rating >= _PRO_SELLER_RATING_THRESHOLD) / len(ratings)
            if ratings
            else None
        ),
        "seller_good_rate_median": _median_or_none(good_rates),
    }
