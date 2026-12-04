"""选品雷达 A2 metrics 单元测试。"""

import statistics
from datetime import datetime, timedelta

import pytest

from utils.product_selection.metrics import compute_keyword_metrics
from utils.product_selection.parser import SearchItem, SearchPage

SAMPLED_AT = datetime(2024, 6, 15, 12, 0, 0)


def _item(
    item_id: str | None = "i1",
    want: int | None = None,
    price: float | None = None,
    published_days_ago: float | None = None,
    tags: list[str] | None = None,
    rating: int | None = None,
    good_rate: float | None = None,
) -> SearchItem:
    published = (
        SAMPLED_AT - timedelta(days=published_days_ago)
        if published_days_ago is not None
        else None
    )
    return SearchItem(
        item_id=item_id,
        price=price,
        want_count=want,
        tag_contents=tags or [],
        seller_rating_count=rating,
        seller_good_rate=good_rate,
        published_at=published,
    )


def _page(num_found: int | None = None) -> SearchPage:
    return SearchPage(num_found=num_found, keyword="k", page_number=1)


def _metrics(
    items: list[SearchItem],
    *,
    num_found: int | None = None,
    new7d: int | None = None,
    sampled_at: datetime = SAMPLED_AT,
) -> dict:
    return compute_keyword_metrics(
        items, first_page=_page(num_found), new7d_num_found=new7d, sampled_at=sampled_at
    )


def test_long_tail_distribution() -> None:
    """长尾分布：Top10 均值与中位数差异巨大，验证都按各自定义计算。"""
    wants = [100000, 50000, 300, 200, 100, 5, 2, 1, 0, 0]
    items = [_item(f"i{n}", want=w) for n, w in enumerate(wants)]
    metrics = _metrics(items, num_found=11546)

    assert metrics["sample_count"] == 10
    assert metrics["want_top10_avg"] == pytest.approx(15060.8)  # 150608 / 10
    assert metrics["want_median"] == pytest.approx(52.5)
    assert metrics["want_ge100_count"] == 5
    assert metrics["want_ge10_count"] == 5
    assert metrics["want_tag_ratio"] == pytest.approx(1.0)
    assert metrics["total_listings"] == 11546


def test_want_none_never_becomes_zero() -> None:
    items = [_item("a", want=None, price=None), _item("b", want=None, price=None)]
    metrics = _metrics(items)

    assert metrics["want_top10_avg"] is None
    assert metrics["want_median"] is None
    assert metrics["want_ge100_count"] == 0   # 计数类是唯一例外
    assert metrics["want_ge10_count"] == 0
    assert metrics["want_tag_ratio"] == 0.0
    assert metrics["new_listing_ratio"] == 0.0
    assert metrics["age_median_days"] is None
    assert metrics["price_p25"] is None
    assert metrics["price_p50"] is None
    assert metrics["price_p75"] is None
    assert metrics["price_dispersion"] is None
    assert metrics["pro_seller_ratio"] is None
    assert metrics["seller_good_rate_median"] is None
    assert metrics["total_listings"] is None
    assert metrics["new_ratio_7d"] is None


def test_want_top10_avg_takes_only_top10() -> None:
    wants = list(range(1, 16))  # 1..15
    items = [_item(f"i{n}", want=w) for n, w in enumerate(wants)]
    metrics = _metrics(items)
    assert metrics["want_top10_avg"] == pytest.approx(10.5)  # mean(6..15)
    assert metrics["want_median"] == pytest.approx(8.0)


def test_price_quartiles_linear_interpolation() -> None:
    prices = [10, 20, 30, 40, 50, 60, 70, 80]
    items = [_item(f"p{n}", price=p) for n, p in enumerate(prices)]
    metrics = _metrics(items)
    expected = statistics.quantiles(prices, n=4, method="inclusive")
    assert metrics["price_p25"] == pytest.approx(expected[0])
    assert metrics["price_p50"] == pytest.approx(expected[1])
    assert metrics["price_p75"] == pytest.approx(expected[2])
    assert metrics["price_dispersion"] == pytest.approx((expected[2] - expected[0]) / expected[1])


def test_price_quartiles_exactly_4_priced_items() -> None:
    items = [_item(f"q{n}", price=p) for n, p in enumerate([1, 2, 3, 4])]
    metrics = _metrics(items)
    expected = statistics.quantiles([1, 2, 3, 4], n=4, method="inclusive")
    assert metrics["price_p25"] == pytest.approx(expected[0])
    assert metrics["price_p50"] == pytest.approx(expected[1])


def test_price_quartiles_fewer_than_4_priced_are_none() -> None:
    items = [_item(f"r{n}", price=p) for n, p in enumerate([10.0, 20.0, 30.0])]
    metrics = _metrics(items)
    assert metrics["price_p25"] is None
    assert metrics["price_p50"] is None
    assert metrics["price_p75"] is None
    assert metrics["price_dispersion"] is None


def test_price_dispersion_none_when_p50_zero() -> None:
    items = [_item(f"z{n}", price=0.0) for n in range(4)]
    metrics = _metrics(items)
    assert metrics["price_p50"] == 0.0
    assert metrics["price_dispersion"] is None


def test_single_item() -> None:
    item = _item(
        "s1", want=235, price=100.0, published_days_ago=3,
        tags=["freeShippingIcon", "2天内降价"], rating=973, good_rate=0.85,
    )
    metrics = _metrics([item], num_found=500, new7d=50)

    assert metrics["sample_count"] == 1
    assert metrics["new_ratio_7d"] == pytest.approx(0.1)
    assert metrics["want_top10_avg"] == 235
    assert metrics["want_median"] == 235
    assert metrics["want_ge100_count"] == 1
    assert metrics["want_tag_ratio"] == 1.0
    assert metrics["new_listing_ratio"] == 1.0
    assert metrics["age_median_days"] == pytest.approx(3.0)
    assert metrics["price_p25"] is None  # 有价样本 < 4
    assert metrics["price_drop_ratio"] == 1.0
    assert metrics["free_ship_ratio"] == 1.0
    assert metrics["pro_seller_ratio"] == 1.0
    assert metrics["seller_good_rate_median"] == pytest.approx(0.85)
    assert metrics["total_listings"] == 500


def test_empty_items() -> None:
    metrics = _metrics([])
    assert metrics["sample_count"] == 0
    assert metrics["want_ge100_count"] == 0
    assert metrics["want_ge10_count"] == 0
    assert metrics["want_tag_ratio"] == 0.0
    assert metrics["price_drop_ratio"] == 0.0
    assert metrics["free_ship_ratio"] == 0.0
    assert metrics["want_top10_avg"] is None
    assert metrics["want_median"] is None
    assert metrics["new_listing_ratio"] is None
    assert metrics["age_median_days"] is None
    assert metrics["new_ratio_7d"] is None
    assert metrics["total_listings"] is None


def test_dedupe_by_item_id() -> None:
    items = [
        _item("dup", want=100),
        _item("dup", want=100),
        _item("uniq", want=10),
    ]
    metrics = _metrics(items)
    assert metrics["sample_count"] == 2
    assert metrics["want_ge100_count"] == 1
    assert metrics["want_median"] == pytest.approx(55.0)


def test_new_ratio_7d_clipped_and_missing() -> None:
    items = [_item("x")]
    assert _metrics(items, num_found=100, new7d=500)["new_ratio_7d"] == 1.0
    assert _metrics(items, num_found=100, new7d=10)["new_ratio_7d"] == pytest.approx(0.1)
    assert _metrics(items, num_found=100, new7d=None)["new_ratio_7d"] is None
    assert _metrics(items, num_found=None, new7d=10)["new_ratio_7d"] is None


def test_new_listing_ratio_and_age_median() -> None:
    items = [
        _item("a", published_days_ago=1),
        _item("b", published_days_ago=10),
        _item("c", published_days_ago=40),
        _item("d"),  # 无发布时间
    ]
    metrics = _metrics(items)
    assert metrics["new_listing_ratio"] == pytest.approx(1 / 4)
    assert metrics["age_median_days"] == pytest.approx(10.0)


def test_future_published_item_is_not_new() -> None:
    item = _item("f", published_days_ago=-2)  # 发布时间在采样时刻之后
    metrics = _metrics([item])
    assert metrics["new_listing_ratio"] == 0.0
    assert metrics["age_median_days"] == pytest.approx(-2.0)


def test_pro_seller_ratio() -> None:
    items = [_item("a", rating=100), _item("b", rating=800), _item("c", rating=None)]
    metrics = _metrics(items)
    assert metrics["pro_seller_ratio"] == pytest.approx(0.5)
    no_rating = _metrics([_item("x", rating=None)])
    assert no_rating["pro_seller_ratio"] is None


def test_seller_good_rate_median() -> None:
    items = [_item("a", good_rate=0.85), _item("b", good_rate=0.95), _item("c")]
    metrics = _metrics(items)
    assert metrics["seller_good_rate_median"] == pytest.approx(0.9)
    assert _metrics([_item("x")])["seller_good_rate_median"] is None


def test_tag_ratios() -> None:
    items = [
        _item("a", tags=["freeShippingIcon", "3累计降价10%"]),
        _item("b", tags=["包邮"]),
        _item("c"),
    ]
    metrics = _metrics(items)
    assert metrics["price_drop_ratio"] == pytest.approx(1 / 3)
    assert metrics["free_ship_ratio"] == pytest.approx(1 / 3)
