"""商品 FAQ 归一化与聚合工具。

目标：
- 把买家不同问法归一到同一个 key，便于统计“同一问题被问了多少次”；
- 不依赖 embedding 服务，使用本地规则 + difflib，部署成本低；
- 纯函数，方便单元测试。
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Iterable, List, Mapping, Sequence, Tuple

_PUNCTUATION_RE = re.compile(r"[\s　，。！？、；：,.!?;:\"'“”‘’（）()\[\]【】<>《》~～]+")
_POLITE_PREFIX_RE = re.compile(
    r"^(?:请问|请问一下|麻烦问一下|想问一下|问一下|咨询一下|你好|您好|在吗|老板)[，,、\s]*"
)
_POLITE_SUFFIX_RE = re.compile(r"(?:吗|呢|啊|呀|吧|嘛|哦|哈|谢谢|謝谢|多谢)+$")
_POLITE_TOKENS = (
    "请问一下", "麻烦问一下", "想问一下", "问一下", "咨询一下", "请问",
    "你好", "您好", "在吗", "老板",
)
_SYNONYMS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"能不能|可不可以|可以吗|能行吗|行不行"), "能"),
    (re.compile(r"多少钱|什么价|啥价|价格多少|怎么卖|卖多少"), "价格"),
    (re.compile(r"包不包邮|包个邮|包邮吗|能包邮"), "包邮"),
    (re.compile(r"有没有|有货吗|还有吗|有吗"), "有货"),
    (re.compile(r"怎么用|如何使用|使用方法|咋用"), "怎么用"),
    (re.compile(r"退款|退钱|退一下|能退"), "退款"),
    (re.compile(r"退货|换货|退换"), "退换"),
    (re.compile(r"发货|多久发|什么时候发|几天到"), "发货"),
    (re.compile(r"正品|真的吗|真假"), "正品"),
)


def normalize_question(text: object) -> str:
    """把问题归一化成一个稳定的 key。

    只做保守的同义词替换，避免把语义不同的问题错误合并。
    """
    value = unicodedata.normalize("NFKC", str(text or "")).strip().lower()
    if not value:
        return ""
    # 先去标点，避免“吗？”因问号导致语气词剥离失败
    value = _PUNCTUATION_RE.sub("", value)
    # 循环剥离口语前缀/后缀，处理“你好在吗”这类连续语气词
    changed = True
    while changed and value:
        changed = False
        for token in _POLITE_TOKENS:
            if value.startswith(token):
                value = value[len(token):]
                changed = True
                break
        if value.endswith("吗") or value.endswith("呢"):
            value = value[:-1]
            changed = True
    value = _POLITE_SUFFIX_RE.sub("", value)
    for pattern, replacement in _SYNONYMS:
        value = pattern.sub(replacement, value)
    # 去掉重复字符造成的噪声（例如“好好好”），保留最多两个连续相同字符
    value = re.sub(r"(.)\1{2,}", r"\1\1", value)
    return value.strip()


def question_similarity(left: str, right: str) -> float:
    """计算两个归一化问题的相似度（0~1）。"""
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    return SequenceMatcher(None, left, right).ratio()


def dedupe_similar(
    rows: Sequence[Mapping[str, object]],
    *,
    threshold: float = 0.86,
    text_key: str = "question",
    limit: int = 200,
) -> List[dict]:
    """按相似度合并问题，保留频次最高的一条作为代表。

    只对前 ``limit`` 条做两两比较，避免 6 万条建议的 O(n²) 开销。
    """
    if not rows:
        return []
    threshold = min(max(float(threshold), 0.0), 1.0)
    sorted_rows = sorted(
        (dict(row) for row in rows),
        key=lambda row: int(row.get("ask_count") or 0),
        reverse=True,
    )
    groups: List[dict] = []
    for row in sorted_rows[: max(1, int(limit))]:
        text = normalize_question(row.get(text_key))
        if not text:
            continue
        merged = False
        for group in groups:
            if question_similarity(text, group["_normalized"]) >= threshold:
                group["ask_count"] = int(group.get("ask_count") or 0) + int(row.get("ask_count") or 0)
                group["_aliases"].append(str(row.get(text_key) or ""))
                merged = True
                break
        if not merged:
            item = dict(row)
            item["_normalized"] = text
            item["_aliases"] = [str(row.get(text_key) or "")]
            groups.append(item)
    for group in groups:
        group.pop("_normalized", None)
        group.pop("_aliases", None)
    return sorted(groups, key=lambda row: int(row.get("ask_count") or 0), reverse=True)


def truncate_text(text: object, limit: int) -> str:
    """按字符数截断，保留可读省略号。"""
    value = str(text or "").strip()
    if limit <= 0:
        return ""
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)].rstrip() + "…"


def group_by_stage(rows: Iterable[Mapping[str, object]]) -> dict:
    """按售前/售后/退款/未知分组。"""
    grouped: dict = {}
    for row in rows:
        stage = str(row.get("sales_stage") or "unknown").strip().lower()
        if stage not in {"pre_sale", "post_sale", "refund", "unknown"}:
            stage = "unknown"
        grouped.setdefault(stage, []).append(dict(row))
    return grouped
