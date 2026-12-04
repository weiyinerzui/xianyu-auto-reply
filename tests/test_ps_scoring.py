"""选品雷达 A3 scoring 单元测试。期望值全部按模块文档里的公式手工计算。"""

import pytest

from utils.product_selection import scoring
from utils.product_selection.scoring import score_keywords

ALL_SLOTS = [
    "want_top10_avg", "want_ge100_count", "new_ratio_7d", "new_listing_ratio", "price_dispersion",
]
NEW_SLOTS = ["new_ratio_7d", "new_listing_ratio"]
UNSCORED_SLOTS = ["want_top10_avg", "price_dispersion"]   # 本文件多数用例不给这两项数据


def _metrics(**overrides: object) -> dict:
    base = {
        "total_listings": 1000,
        "new_ratio_7d": None,
        "sample_count": 30,
        "want_top10_avg": None,
        "want_median": None,
        "want_ge100_count": 0,
        "want_ge10_count": 0,
        "want_tag_ratio": 0.5,
        "new_listing_ratio": None,
        "age_median_days": None,
        "price_p25": None,
        "price_p50": None,
        "price_p75": None,
        "price_dispersion": None,
        "price_drop_ratio": 0.0,
        "free_ship_ratio": 0.0,
        "pro_seller_ratio": None,
        "seller_good_rate_median": None,
    }
    base.update(overrides)
    return base


def _by_keyword(metrics_by_keyword: dict) -> dict:
    return {result["keyword"]: result for result in score_keywords(metrics_by_keyword)}


# ==================== 排名分位 ====================


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({}, {}),
        # 不足两个有数据：无从比较，全部中性
        ({"a": 1.0}, {"a": 0.5}),
        ({"a": 1.0, "b": None}, {"a": 0.5, "b": 0.5}),
        # 两个关键词：最好 1.0、最差 0.0；方向必须是"越大越好"
        ({"a": 10.0, "b": 5.0}, {"a": 1.0, "b": 0.0}),
        ({"a": 5.0, "b": 5.0}, {"a": 0.5, "b": 0.5}),
        # 三个关键词：中间 0.5；缺数据的落在中间
        ({"a": 3.0, "b": 2.0, "c": 1.0}, {"a": 1.0, "b": 0.5, "c": 0.0}),
        ({"a": 4.0, "b": 3.0, "c": 2.0, "d": None}, {"a": 1.0, "b": 0.5, "c": 0.0, "d": 0.5}),
        # 并列取平均名次：并列在末尾 (2+3)/2=2.5 → (3-2.5)/2=0.25
        ({"a": 20.0, "b": 10.0, "c": 10.0}, {"a": 1.0, "b": 0.25, "c": 0.25}),
        # 并列在首位 (1+2)/2=1.5 → (3-1.5)/2=0.75
        ({"a": 20.0, "b": 20.0, "c": 10.0}, {"a": 0.75, "b": 0.75, "c": 0.0}),
        # 全部并列：都是中性
        ({"a": 7.0, "b": 7.0, "c": 7.0}, {"a": 0.5, "b": 0.5, "c": 0.5}),
    ],
)
def test_rank_pcts_table(values: dict, expected: dict) -> None:
    assert scoring._rank_pcts(values) == pytest.approx(expected)


def test_weights_sum_to_one() -> None:
    assert (
        scoring.WEIGHT_DEMAND + scoring.WEIGHT_OPPORTUNITY + scoring.WEIGHT_PRICE
    ) == pytest.approx(1.0)
    assert scoring.DEMAND_WANT_TOP10 + scoring.DEMAND_WANT_GE100 == pytest.approx(1.0)


# ==================== 整体评分 ====================


def test_single_keyword_scores_50() -> None:
    results = score_keywords({"唯一词": _metrics(want_top10_avg=999, want_ge100_count=10)})
    assert len(results) == 1
    result = results[0]
    assert result["overall"] == pytest.approx(50.0)
    assert result["demand"] == pytest.approx(0.5)
    assert result["opportunity"] == pytest.approx(0.5)
    assert result["price_score"] == pytest.approx(0.5)
    # 单关键词排名无意义：全部分项按中性处理并在结果里标注
    assert result["neutral_parts"] == ALL_SLOTS


def test_two_keywords_better_one_wins_every_component() -> None:
    metrics_by_keyword = {
        "hot": _metrics(
            want_top10_avg=10000, want_ge100_count=20,
            new_ratio_7d=0.05, new_listing_ratio=0.30, price_dispersion=0.2,
        ),
        "cold": _metrics(
            want_top10_avg=50, want_ge100_count=0,
            new_ratio_7d=0.01, new_listing_ratio=0.05, price_dispersion=2.0,
        ),
    }
    results = score_keywords(metrics_by_keyword)
    assert [result["keyword"] for result in results] == ["hot", "cold"]
    hot, cold = results
    # 想要数更高、上新更多、价格更集中 → 每一项都是最好 = 1.0，最差 = 0.0
    assert hot["demand"] == pytest.approx(1.0)
    assert hot["opportunity"] == pytest.approx(1.0)
    assert hot["price_score"] == pytest.approx(1.0)
    assert hot["overall"] == pytest.approx(100.0)
    assert cold["demand"] == pytest.approx(0.0)
    assert cold["opportunity"] == pytest.approx(0.0)
    assert cold["price_score"] == pytest.approx(0.0)
    assert cold["overall"] == pytest.approx(0.0)
    assert hot["neutral_parts"] == []
    assert cold["neutral_parts"] == []


def test_missing_opportunity_is_neutral() -> None:
    results = score_keywords(
        {
            "hot": _metrics(want_top10_avg=10000, want_ge100_count=20, price_dispersion=0.2),
            "cold": _metrics(want_top10_avg=50, want_ge100_count=0, price_dispersion=2.0),
        }
    )
    hot, cold = results
    assert hot["opportunity"] == pytest.approx(0.5)
    assert cold["opportunity"] == pytest.approx(0.5)
    # 100 × (0.45 × 1.0 + 0.35 × 0.5 + 0.20 × 1.0)
    assert hot["overall"] == pytest.approx(82.5)
    assert cold["overall"] == pytest.approx(17.5)
    assert hot["neutral_parts"] == NEW_SLOTS
    assert cold["neutral_parts"] == NEW_SLOTS


def test_ties_at_the_top_get_average_rank() -> None:
    by_keyword = _by_keyword(
        {
            "a": _metrics(want_top10_avg=20.0),
            "b": _metrics(want_top10_avg=20.0),
            "c": _metrics(want_top10_avg=10.0),
        }
    )
    # a、b 并列首位：分位 0.75；三件 ≥100 的件数都是 0（并列）→ 0.5
    assert by_keyword["a"]["demand"] == pytest.approx(0.6 * 0.75 + 0.4 * 0.5)
    assert by_keyword["c"]["demand"] == pytest.approx(0.6 * 0.0 + 0.4 * 0.5)
    assert by_keyword["a"]["overall"] == by_keyword["b"]["overall"]
    assert by_keyword["c"]["overall"] < by_keyword["a"]["overall"]


def test_ties_at_the_bottom_get_average_rank() -> None:
    by_keyword = _by_keyword(
        {
            "a": _metrics(want_top10_avg=10.0),
            "b": _metrics(want_top10_avg=10.0),
            "c": _metrics(want_top10_avg=20.0),
        }
    )
    # a、b 并列末位：平均名次 2.5 → (3-2.5)/2 = 0.25
    assert by_keyword["a"]["demand"] == pytest.approx(0.6 * 0.25 + 0.4 * 0.5)
    assert by_keyword["b"]["demand"] == pytest.approx(by_keyword["a"]["demand"])
    assert by_keyword["c"]["demand"] == pytest.approx(0.6 * 1.0 + 0.4 * 0.5)
    assert by_keyword["a"]["neutral_parts"] == ["new_ratio_7d", "new_listing_ratio", "price_dispersion"]


def test_keyword_without_data_lands_in_the_middle() -> None:
    by_keyword = _by_keyword(
        {
            "good": _metrics(want_top10_avg=100.0, want_ge100_count=10),
            "bad": _metrics(want_top10_avg=10.0, want_ge100_count=0),
            "none": _metrics(want_top10_avg=None, want_ge100_count=None),
        }
    )
    assert by_keyword["good"]["demand"] == pytest.approx(1.0)
    assert by_keyword["bad"]["demand"] == pytest.approx(0.0)
    assert by_keyword["none"]["demand"] == pytest.approx(0.5)
    assert by_keyword["good"]["overall"] == pytest.approx(72.5)
    assert by_keyword["none"]["overall"] == pytest.approx(50.0)
    assert by_keyword["bad"]["overall"] == pytest.approx(27.5)
    assert by_keyword["none"]["neutral_parts"] == ALL_SLOTS
    assert by_keyword["good"]["neutral_parts"] == NEW_SLOTS + ["price_dispersion"]


def test_slot_only_one_keyword_has_data_is_neutral_for_everyone() -> None:
    by_keyword = _by_keyword(
        {
            "lone": _metrics(want_top10_avg=100.0, want_ge100_count=5),
            "q": _metrics(want_ge100_count=0),
            "r": _metrics(want_ge100_count=0),
        }
    )
    # Top10 均值只有 lone 有数据：无从比较，三个词都是中性，lone 也被标注
    # ≥100 件数：lone=5 → 1.0；q、r=0 并列末位 → 0.25
    assert by_keyword["lone"]["demand"] == pytest.approx(0.6 * 0.5 + 0.4 * 1.0)
    assert by_keyword["q"]["demand"] == pytest.approx(0.6 * 0.5 + 0.4 * 0.25)
    assert "want_top10_avg" in by_keyword["lone"]["neutral_parts"]
    assert "want_top10_avg" in by_keyword["q"]["neutral_parts"]


# ==================== 机会分：两种量法 ====================


def test_opportunity_averages_the_two_measurements() -> None:
    by_keyword = _by_keyword(
        {
            "a": _metrics(new_ratio_7d=0.02, new_listing_ratio=0.4),
            "b": _metrics(new_ratio_7d=0.04, new_listing_ratio=0.1),
            "c": _metrics(new_ratio_7d=0.04, new_listing_ratio=0.4),
        }
    )
    # 平台口径：a 最差 0.0，b、c 并列首位 0.75；曝光口径：a、c 并列首位 0.75，b 最差 0.0
    assert by_keyword["a"]["opportunity"] == pytest.approx((0.0 + 0.75) / 2)
    assert by_keyword["b"]["opportunity"] == pytest.approx((0.75 + 0.0) / 2)
    assert by_keyword["c"]["opportunity"] == pytest.approx((0.75 + 0.75) / 2)
    assert by_keyword["c"]["overall"] > by_keyword["a"]["overall"] == by_keyword["b"]["overall"]
    for result in by_keyword.values():
        assert result["neutral_parts"] == UNSCORED_SLOTS


def test_opportunity_uses_the_only_available_measurement() -> None:
    # 只有曝光口径（7 天上新页没取到）
    by_keyword = _by_keyword(
        {
            "a": _metrics(new_listing_ratio=0.4),
            "b": _metrics(new_listing_ratio=0.1),
        }
    )
    # 仍然拉开满幅 1.0 / 0.0，而不是被缺的那一半压成 0.75 / 0.25
    assert by_keyword["a"]["opportunity"] == pytest.approx(1.0)
    assert by_keyword["b"]["opportunity"] == pytest.approx(0.0)
    assert by_keyword["a"]["overall"] == pytest.approx(67.5)
    assert by_keyword["b"]["overall"] == pytest.approx(32.5)
    assert by_keyword["a"]["neutral_parts"] == ["want_top10_avg", "new_ratio_7d", "price_dispersion"]

    # 只有平台口径（样本里发布时间全部缺失）
    by_keyword = _by_keyword(
        {
            "a": _metrics(new_ratio_7d=0.04),
            "b": _metrics(new_ratio_7d=0.01),
        }
    )
    assert by_keyword["a"]["opportunity"] == pytest.approx(1.0)
    assert by_keyword["b"]["opportunity"] == pytest.approx(0.0)
    assert by_keyword["a"]["neutral_parts"] == ["want_top10_avg", "new_listing_ratio", "price_dispersion"]


def test_opportunity_missing_entirely_is_neutral_and_listed() -> None:
    by_keyword = _by_keyword({"a": _metrics(), "b": _metrics()})
    assert by_keyword["a"]["opportunity"] == pytest.approx(0.5)
    # want_ge100_count 是计数，默认就是 0：两个词并列 0 → 有数据、分位 0.5，不算中性填充
    assert by_keyword["a"]["neutral_parts"] == [s for s in ALL_SLOTS if s != "want_ge100_count"]


# ==================== 价格分 ====================


def test_lower_price_dispersion_scores_higher_and_missing_stays_in_the_middle() -> None:
    by_keyword = _by_keyword(
        {
            "low": _metrics(price_dispersion=0.1),
            "high": _metrics(price_dispersion=3.0),
            "none": _metrics(price_dispersion=None),
        }
    )
    assert by_keyword["low"]["price_score"] == pytest.approx(1.0)
    assert by_keyword["high"]["price_score"] == pytest.approx(0.0)
    assert by_keyword["none"]["price_score"] == pytest.approx(0.5)
    assert "price_dispersion" not in by_keyword["low"]["neutral_parts"]
    assert "price_dispersion" in by_keyword["none"]["neutral_parts"]


# ==================== 其它 ====================


def test_metrics_dict_passed_through() -> None:
    metrics_by_keyword = {"k": _metrics()}
    result = score_keywords(metrics_by_keyword)[0]
    assert result["metrics"] is metrics_by_keyword["k"]


def test_input_is_not_mutated_and_output_is_sorted() -> None:
    metrics_by_keyword = {
        "low": _metrics(want_top10_avg=10.0, want_ge100_count=1),
        "high": _metrics(want_top10_avg=100.0, want_ge100_count=9),
    }
    before = {keyword: dict(metrics) for keyword, metrics in metrics_by_keyword.items()}
    results = score_keywords(metrics_by_keyword)
    assert [result["keyword"] for result in results] == ["high", "low"]
    assert metrics_by_keyword == before


def test_empty_input() -> None:
    assert score_keywords({}) == []
