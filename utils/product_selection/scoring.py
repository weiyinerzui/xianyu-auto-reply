"""选品雷达 A3：多关键词横向排名与选品分。

用户已认可的权重：0.45 需求 / 0.35 新品机会 / 0.20 价格（见模块常量）。

    需求分 demand      = 0.60 × pct(want_top10_avg) + 0.40 × pct(want_ge100_count)
    机会分 opportunity = pct(new_ratio_7d) 与 pct(new_listing_ratio) 的平均
                         （只有一个有数据时，就用那一个）
    价格分 price       = 1 - pct(price_dispersion)        # 价格越集中分越高
    选品分 overall     = 100 × (0.45 × demand + 0.35 × opportunity + 0.20 × price)

排名分位 pct(x)：只在该槽位有数据的关键词之间排名，最好 = 1.0、最差 = 0.0，
中间线性，即 (N - 平均名次) / (N - 1)，N 为有数据的关键词数；并列取平均名次。
- 全部并列时都是 0.5（中性）；
- 某个关键词在该槽位没有数据 → 记中性 0.5；
- 整个槽位只有一个关键词有数据（无从比较）→ 所有关键词都记中性 0.5。
以上两种情况都把槽位名写进该关键词的 neutral_parts，界面据此提示"这部分是中性填充"。

需求分的两个槽位权重固定：缺的那个按中性 0.5 计，另一个不会因此获得更高权重
（"一件带想要数标签的商品都没有"不等于"需求低"，不能只凭另一项下结论）。
机会分的两个槽位是同一个问题的两种量法，缺一个时另一个单独决定机会分：
- new_ratio_7d       7 天内新上架的商品占全部在售的比例（平台口径，来自 7 天上新页）；
- new_listing_ratio  搜索结果前几页里 7 天内新上架的比例（曝光口径：新品能不能排到前面）。
只有一个关键词时排名无意义，所有槽位都是中性（总分恒为 50）。

不进评分、只展示的指标：want_tag_ratio（想要数标签覆盖率，反映数据可信度）、
浏览量（只有开了详情开关的前几件才有，样本太小）。
"""
from __future__ import annotations

from typing import Optional

# ---- 主权重（和为 1） ----
WEIGHT_DEMAND = 0.45        # 需求分
WEIGHT_OPPORTUNITY = 0.35   # 新品机会分
WEIGHT_PRICE = 0.20         # 价格分
# ---- 需求分内部权重（和为 1） ----
DEMAND_WANT_TOP10 = 0.60    # 想要数 Top10 均值
DEMAND_WANT_GE100 = 0.40    # 想要数 ≥100 的商品件数
# ---- 中性处理 ----
NEUTRAL_SCORE = 0.5         # 无法排名的槽位记这个分

# 排名槽位；neutral_parts 里的名字按这个顺序出现
SLOT_WANT_TOP10 = "want_top10_avg"
SLOT_WANT_GE100 = "want_ge100_count"
SLOT_NEW_RATIO_7D = "new_ratio_7d"
SLOT_NEW_LISTING_RATIO = "new_listing_ratio"
SLOT_PRICE_DISPERSION = "price_dispersion"
_SLOT_NAMES = (
    SLOT_WANT_TOP10,
    SLOT_WANT_GE100,
    SLOT_NEW_RATIO_7D,
    SLOT_NEW_LISTING_RATIO,
    SLOT_PRICE_DISPERSION,
)
_DEMAND_SLOTS = (
    (SLOT_WANT_TOP10, DEMAND_WANT_TOP10),
    (SLOT_WANT_GE100, DEMAND_WANT_GE100),
)
_OPPORTUNITY_SLOTS = (SLOT_NEW_RATIO_7D, SLOT_NEW_LISTING_RATIO)
_LOWER_IS_BETTER_SLOT = SLOT_PRICE_DISPERSION


def _rank_pcts(values: dict[str, Optional[float]]) -> dict[str, float]:
    """越大越好的归一分位：有数据的关键词里最好 = 1.0、最差 = 0.0。

    没有数据的关键词，以及不足两个关键词有数据时（无从比较）的全部关键词，都记中性分。
    """
    pcts: dict[str, float] = {keyword: NEUTRAL_SCORE for keyword in values}
    ordered = sorted(
        ((keyword, value) for keyword, value in values.items() if value is not None),
        key=lambda item: item[1],
        reverse=True,   # 值最大的排第 1 名，"越大越好"的分位越高
    )
    count = len(ordered)
    if count < 2:
        return pcts
    start = 0
    while start < count:
        end = start + 1
        while end < count and ordered[end][1] == ordered[start][1]:
            end += 1
        average_rank = (start + 1 + end) / 2.0   # 名次 start+1 .. end 的平均
        percentile = (count - average_rank) / (count - 1)
        for position in range(start, end):
            pcts[ordered[position][0]] = percentile
        start = end
    return pcts


def _unrankable(values: dict[str, Optional[float]]) -> set[str]:
    """分位是中性填充的关键词：没有数据的那些；不足两个有数据时是全部。"""
    present = {keyword for keyword, value in values.items() if value is not None}
    if len(present) < 2:
        return set(values)
    return set(values) - present


def _slot_scores(
    metrics_by_keyword: dict[str, dict],
) -> tuple[dict[str, dict[str, float]], dict[str, set[str]], dict[str, list[str]]]:
    """计算全部槽位，返回 (分值, 有数据的关键词, 中性槽位名)。

    分值：scores[槽位][关键词]，全部是"越大越好"（price_dispersion 已翻转）。
    有数据的关键词：available[槽位] = {关键词, ...}。
    中性槽位名：neutral[关键词] = [槽位, ...]。
    """
    keywords = list(metrics_by_keyword)
    values_by_slot = {
        slot: {keyword: metrics_by_keyword[keyword].get(slot) for keyword in keywords}
        for slot in _SLOT_NAMES
    }
    scores = {slot: _rank_pcts(values) for slot, values in values_by_slot.items()}
    scores[_LOWER_IS_BETTER_SLOT] = {
        keyword: 1.0 - value
        for keyword, value in scores[_LOWER_IS_BETTER_SLOT].items()
    }
    available = {
        slot: {keyword for keyword, value in values.items() if value is not None}
        for slot, values in values_by_slot.items()
    }
    neutral = {
        keyword: [
            slot for slot in _SLOT_NAMES if keyword in _unrankable(values_by_slot[slot])
        ]
        for keyword in keywords
    }
    return scores, available, neutral


def _demand(keyword: str, scores: dict[str, dict[str, float]]) -> float:
    return sum(weight * scores[slot][keyword] for slot, weight in _DEMAND_SLOTS)


def _opportunity(
    keyword: str, scores: dict[str, dict[str, float]], available: dict[str, set[str]]
) -> float:
    """两种上新量法取平均；该关键词只有一种有数据时，就用那一种。"""
    usable = [slot for slot in _OPPORTUNITY_SLOTS if keyword in available[slot]]
    if not usable:
        return NEUTRAL_SCORE
    return sum(scores[slot][keyword] for slot in usable) / len(usable)


def score_keywords(metrics_by_keyword: dict[str, dict]) -> list[dict]:
    """对多个关键词计算选品分，按选品分从高到低返回（单关键词总分恒为 50）。

    每个元素：keyword、overall（0–100）、demand / opportunity / price_score（0–1）、
    metrics（原样带回）、neutral_parts（按中性填充的槽位名）。
    """
    if not metrics_by_keyword:
        return []
    scores, available, neutral = _slot_scores(metrics_by_keyword)
    results = []
    for keyword, metrics in metrics_by_keyword.items():
        demand = _demand(keyword, scores)
        opportunity = _opportunity(keyword, scores, available)
        price_score = scores[SLOT_PRICE_DISPERSION][keyword]
        results.append(
            {
                "keyword": keyword,
                "overall": 100.0
                * (
                    WEIGHT_DEMAND * demand
                    + WEIGHT_OPPORTUNITY * opportunity
                    + WEIGHT_PRICE * price_score
                ),
                "demand": demand,
                "opportunity": opportunity,
                "price_score": price_score,
                "metrics": metrics,
                "neutral_parts": neutral[keyword],
            }
        )
    return sorted(results, key=lambda result: result["overall"], reverse=True)
