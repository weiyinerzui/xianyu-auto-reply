"""FAQ 归一化与聚合测试。"""

from utils.faq_utils import (
    dedupe_similar,
    group_by_stage,
    normalize_question,
    question_similarity,
    truncate_text,
)


def test_normalize_question_merges_common_variants():
    assert normalize_question("请问能不能便宜一点吗？") == "能便宜一点"
    assert normalize_question("能便宜一点呀") == "能便宜一点"
    assert normalize_question("  多少钱？？ ") == "价格"
    assert normalize_question("包邮吗") == "包邮"


def test_question_similarity_bounds():
    assert question_similarity("能便宜点", "能便宜点") == 1.0
    assert question_similarity("", "能便宜点") == 0.0
    assert 0 < question_similarity("能便宜点", "能便宜一点") < 1


def test_dedupe_similar_sums_ask_count():
    rows = [
        {"question": "能便宜点吗", "ask_count": 2},
        {"question": "能便宜点呀", "ask_count": 3},
        {"question": "什么时候发货", "ask_count": 1},
    ]
    merged = dedupe_similar(rows, threshold=0.9)
    assert len(merged) == 2
    bargain_row = next(row for row in merged if "便宜" in row["question"])
    assert bargain_row["ask_count"] == 5
    assert any(row["question"] == "什么时候发货" for row in merged)


def test_dedupe_similar_respects_limit():
    rows = [{"question": f"问题{i}", "ask_count": i} for i in range(10)]
    assert len(dedupe_similar(rows, limit=3)) <= 3


def test_truncate_text():
    assert truncate_text("abcdef", 10) == "abcdef"
    assert truncate_text("abcdefgh", 5) == "abcd…"
    assert truncate_text("abc", 0) == ""


def test_group_by_stage_normalizes_unknown():
    grouped = group_by_stage([
        {"sales_stage": "pre_sale"},
        {"sales_stage": "bogus"},
        {"sales_stage": None},
    ])
    assert len(grouped["pre_sale"]) == 1
    assert len(grouped["unknown"]) == 2
