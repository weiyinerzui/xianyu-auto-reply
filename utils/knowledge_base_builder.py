"""商品知识库构建器。

把商品基础信息、人工知识库、已审核 FAQ 和待审核高频问题组织成
结构化、可发布、可版本化的知识库文本。

设计原则：
- 只使用本地数据，不额外调用模型；
- 默认限制 4000 字，避免挤占对话上下文；
- 自动去除内部提示词/保密红线，防止公开商品详情泄露；
- 发布前可预览，发布时写入版本号和来源摘要。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Mapping, Optional, Sequence

from utils.faq_utils import normalize_question, truncate_text

DEFAULT_MAX_CHARS = 4000
SECTION_LIMIT = 12
_ANSWER_LIMIT = 240
_DESCRIPTION_LIMIT = 500
_INTERNAL_MARKERS = (
    "ai 角色",
    "ai角色",
    "最高红线",
    "售前保密",
    "内部提示",
    "系统提示词",
    "system prompt",
    "退款话术",
    "保密红线",
)
_INTERNAL_LINE_RE = re.compile(
    r"^(?:#+\s*)?(?:【)?(?:AI\s*角色|AI角色|最高红线|售前保密|内部提示|系统提示词|退款话术|保密红线).*$",
    re.IGNORECASE,
)

_STAGE_SECTIONS = (
    ("pre_sale", "【售前必答】"),
    ("post_sale", "【售后处理】"),
    ("refund", "【退款与异常】"),
    ("unknown", "【其他常见问题】"),
)


@dataclass(frozen=True)
class KnowledgeBaseDraft:
    """一次知识库构建结果。"""

    text: str
    version: str
    char_count: int
    faq_count: int
    sections: Mapping[str, int] = field(default_factory=dict)
    sources: Mapping[str, object] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "text": self.text,
            "version": self.version,
            "char_count": self.char_count,
            "faq_count": self.faq_count,
            "sections": dict(self.sections),
            "sources": dict(self.sources),
        }


def _sanitize_internal_text(value: object) -> str:
    """去掉商品详情/人工知识库中的内部提示词行。

    同时清理旧版审核逻辑追加的 `【AI建议】` 块；FAQ 会由结构化数据重新生成，
    避免旧文本与新 FAQ 重复。
    """
    lines = []
    skip_legacy_suggestion = False
    for line in str(value or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("【AI建议】"):
            skip_legacy_suggestion = True
            continue
        if skip_legacy_suggestion:
            if stripped.startswith("【") or stripped.startswith("#"):
                skip_legacy_suggestion = False
            else:
                continue
        lowered = stripped.casefold()
        if any(marker in lowered for marker in _INTERNAL_MARKERS):
            continue
        if _INTERNAL_LINE_RE.match(stripped):
            continue
        lines.append(stripped)
    return "\n".join(lines)


def _safe_answer(value: object) -> str:
    text = _sanitize_internal_text(value)
    return truncate_text(text, _ANSWER_LIMIT)


def _extract_manual_kb(item: Mapping[str, object]) -> str:
    """从现有知识库中提取“人工知识库”部分。

    发布后的知识库是完整自动生成结构，不能整段当作人工内容再次追加，
    否则每次重建都会自我复制。旧版纯人工文本（无生成标记）保持原样。
    """
    raw = str(item.get("knowledge_base") or "")
    marker = "【人工知识库】"
    if marker in raw:
        raw = raw.split(marker, 1)[1]
    elif raw.lstrip().startswith("【商品基础信息】"):
        raw = ""
    return _sanitize_internal_text(raw).strip()


def _version_for(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def build_item_kb(
    item_info: Optional[Mapping[str, object]],
    faq_rows: Sequence[Mapping[str, object]],
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    include_pending: bool = False,
) -> KnowledgeBaseDraft:
    """构建商品知识库草稿。"""
    item = dict(item_info or {})
    title = truncate_text(item.get("item_title") or item.get("title") or "未命名商品", 120)
    price = truncate_text(item.get("item_price") or item.get("price") or "未知", 40)
    description = _sanitize_internal_text(
        item.get("item_description") or item.get("desc") or item.get("item_detail") or ""
    )
    description = truncate_text(description, _DESCRIPTION_LIMIT)
    manual_kb = _extract_manual_kb(item)

    lines: List[str] = [
        "【商品基础信息】",
        f"标题：{title}",
        f"价格：{price}",
    ]
    if description:
        lines.append(f"描述：{description}")

    # 同一问题只保留一条：已审核优先，其次按提问次数
    deduped: dict[str, dict] = {}
    for row in faq_rows or []:
        question = str(row.get("question") or "").strip()
        if not question:
            continue
        status = str(row.get("status") or "pending").lower()
        if status != "approved" and not include_pending:
            continue
        key = normalize_question(question) or question.casefold()
        current = deduped.get(key)
        candidate = {
            "question": question,
            "answer": _safe_answer(row.get("suggested_answer") or row.get("answer") or ""),
            "stage": str(row.get("sales_stage") or "unknown").lower(),
            "ask_count": int(row.get("ask_count") or 1),
            "status": status,
        }
        if current is None:
            deduped[key] = candidate
            continue
        # 已审核优先；同状态保留提问次数更高的
        if candidate["status"] == "approved" and current["status"] != "approved":
            deduped[key] = candidate
        elif candidate["status"] == current["status"] and candidate["ask_count"] > current["ask_count"]:
            deduped[key] = candidate

    sections: dict[str, int] = {}
    faq_count = 0
    for stage, heading in _STAGE_SECTIONS:
        section_rows = [
            row for row in deduped.values()
            if row["stage"] == stage and row.get("answer")
        ]
        section_rows.sort(
            key=lambda row: (row["status"] == "approved", row["ask_count"]),
            reverse=True,
        )
        section_rows = section_rows[:SECTION_LIMIT]
        if not section_rows:
            continue
        section_lines = ["", heading]
        for row in section_rows:
            suffix = "（已审核）" if row["status"] == "approved" else "（待审核）"
            section_lines.append(f"Q: {row['question']}{suffix}")
            section_lines.append(f"A: {row['answer']}")
        section_text = "\n".join(section_lines)
        # 预算控制：先保证不超过 max_chars
        if len("\n".join(lines)) + len(section_text) > max_chars:
            remaining = max_chars - len("\n".join(lines)) - 1
            if remaining > 80:
                lines.append(truncate_text(section_text, remaining))
                sections[stage] = len(section_rows)
                faq_count += len(section_rows)
            break
        lines.extend(section_lines)
        sections[stage] = len(section_rows)
        faq_count += len(section_rows)

    if manual_kb:
        manual_section = f"\n【人工知识库】\n{manual_kb}"
        if len("\n".join(lines)) + len(manual_section) <= max_chars:
            lines.append(manual_section)
        else:
            remaining = max_chars - len("\n".join(lines)) - 1
            if remaining > 80:
                lines.append(truncate_text(manual_section, remaining))

    text = "\n".join(lines).strip()
    text = truncate_text(text, max_chars)
    return KnowledgeBaseDraft(
        text=text,
        version=_version_for(text),
        char_count=len(text),
        faq_count=faq_count,
        sections=sections,
        sources={
            "item_id": item.get("item_id") or "",
            "faq_rows": len(faq_rows or []),
            "manual_kb_chars": len(manual_kb),
            "generated_at": datetime.now().isoformat(timespec="seconds"),
        },
    )


def merge_manual_kb(existing: object, generated: str) -> str:
    """兼容旧知识库：生成内容已包含人工部分时不再重复追加。"""
    manual = str(existing or "").strip()
    if not manual or "【人工知识库】" in generated:
        return generated
    return f"{generated}\n\n【人工知识库】\n{manual}".strip()
