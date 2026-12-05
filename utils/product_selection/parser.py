"""选品雷达 A1：mtop 搜索 / 详情响应解析（纯函数，坏数据不抛异常）。

数据契约与实测样本见 docs/brainstorm/product-selection-tasks.md 与
docs/brainstorm/product-selection-probe-results.md。要点：
- 想要数只存在于 serviceUtParams 标签文案（"N人想要"）里，顶层 wantNum 恒为
  "0"、exContent.want 恒为空，一律不用；
- 没有标签 = 未知（None），绝不当作 0；
- serviceUtParams 可能是 JSON 字符串，也可能是已解析的 list，两种都处理；
- searchResControlFields 的 minPrice / maxPrice 单位是分，解析时除以 100。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from utils.listing_monitor import parse_price_text

# 实测文案形如 "235人想要" / "1.2万人想要" / "2万人想要"；上游的正则
# (\d+)\s*人?想要 处理不了 "万"，这里必须带（万 × 10000）。
_WANT_COUNT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(万)?\s*人?想要")
_RATING_COUNT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(万)?\s*条评价")
_GOOD_RATE_RE = re.compile(r"好评率\s*(\d+(?:\.\d+)?)\s*%")
_RICH_PRICE_TYPES = ("integer", "decimal")


@dataclass(frozen=True)
class SellerLabel:
    """卖家鱼铺标签解析结果：评价数与好评率，缺失为 None。"""

    rating_count: Optional[int] = None
    good_rate: Optional[float] = None


@dataclass(frozen=True)
class SearchItem:
    """搜索结果单个商品；字段缺失一律 None，tag_contents 是全部标签字符串。"""

    item_id: Optional[str] = None
    title: Optional[str] = None
    price: Optional[float] = None
    want_count: Optional[int] = None
    tag_contents: list[str] = field(default_factory=list)
    seller_id: Optional[str] = None
    seller_nick: Optional[str] = None
    seller_rating_count: Optional[int] = None
    seller_good_rate: Optional[float] = None
    published_at: Optional[datetime] = None
    cat_id: Optional[str] = None


@dataclass(frozen=True)
class SearchPage:
    """一页搜索结果：items + 平台侧汇总字段 + 结构坏数据的跳过计数。"""

    items: list[SearchItem] = field(default_factory=list)
    num_found: Optional[int] = None
    min_price: Optional[float] = None
    max_price: Optional[float] = None
    has_next_page: bool = False
    skipped: int = 0
    keyword: str = ""
    page_number: int = 1


@dataclass(frozen=True)
class ItemDetail:
    """详情接口解析结果；item_labels 为 itemLabelExtList 的 (propertyText, text) 对。"""

    browse_count: Optional[int] = None
    want_count: Optional[int] = None
    collect_count: Optional[int] = None
    seller_sold_total: Optional[int] = None
    seller_item_count: Optional[int] = None
    item_labels: list[tuple[str, str]] = field(default_factory=list)


# ==================== 内部小工具 ====================


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _to_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _to_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _wan_count(match: re.Match) -> int:
    """把 (\d+(?:\.\d+)?)(万)? 形态的匹配转成整数（万 × 10000）。"""
    number = float(match.group(1))
    if match.group(2):
        number *= 10000.0
    return int(round(number))


def _load_tag_entries(service_ut_params: Any) -> list[dict]:
    """serviceUtParams 是 JSON 字符串或已解析 list，统一成 dict 列表。"""
    raw: Any = service_ut_params
    if raw is None:
        return []
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            raw = json.loads(text)
        except ValueError:  # 含 json.JSONDecodeError
            return []
    if isinstance(raw, list):
        return [entry for entry in raw if isinstance(entry, dict)]
    return []


# ==================== 公开解析函数 ====================


def parse_want_count(service_ut_params: object) -> Optional[int]:
    """从 serviceUtParams 标签文案解析"想要数"；无标签或解析失败 → None（不是 0）。"""
    for entry in _load_tag_entries(service_ut_params):
        content = _as_dict(entry.get("args")).get("content")
        if isinstance(content, str):
            match = _WANT_COUNT_RE.search(content)
            if match:
                return _wan_count(match)
    return None


def parse_tag_contents(service_ut_params: object) -> list[str]:
    """提取全部标签文案（args.content）。

    实测 serviceUtParams 每项形如 {"arg1": "106_tag_r3_9", "args": {"content": "168人想要"}}：
    arg1 是不透明的样式槽位 ID，对业务无用，不收集；freeShippingIcon / nfrIcon
    等图标标识也是放在 content 里的（实测 125 次 / 56 次，无一例外）。
    """
    contents: list[str] = []
    for entry in _load_tag_entries(service_ut_params):
        content = _as_dict(entry.get("args")).get("content")
        if isinstance(content, str) and content:
            contents.append(content)
    return contents


def parse_seller_label(user_fish_shop_label: object) -> SellerLabel:
    """解析 userFishShopLabel.tagList 里的 "N条评价" 与 "好评率N%"；缺失为 None。"""
    rating: Optional[int] = None
    good_rate: Optional[float] = None
    tag_list = _as_list(_as_dict(user_fish_shop_label).get("tagList"))
    for tag in tag_list:
        content = _as_dict(_as_dict(tag).get("data")).get("content")
        if not isinstance(content, str):
            continue
        if rating is None:
            match = _RATING_COUNT_RE.search(content)
            if match:
                rating = _wan_count(match)
        if good_rate is None:
            match = _GOOD_RATE_RE.search(content)
            if match:
                good_rate = float(match.group(1)) / 100.0
    return SellerLabel(rating_count=rating, good_rate=good_rate)


def parse_detail_response(res_json: dict) -> ItemDetail:
    """解析详情接口响应；结构不对时字段全 None、标签为空，绝不抛异常。"""
    data = _as_dict(_as_dict(res_json).get("data"))
    item_do = _as_dict(data.get("itemDO"))
    seller_do = _as_dict(data.get("sellerDO"))
    labels: list[tuple[str, str]] = []
    for entry in _as_list(item_do.get("itemLabelExtList")):
        entry_dict = _as_dict(entry)
        prop = _to_str(entry_dict.get("propertyText"))
        text = _to_str(entry_dict.get("text"))
        if prop is not None and text is not None:
            labels.append((prop, text))
    return ItemDetail(
        browse_count=_to_int(item_do.get("browseCnt")),
        want_count=_to_int(item_do.get("wantCnt")),
        collect_count=_to_int(item_do.get("collectCnt")),
        seller_sold_total=_to_int(seller_do.get("hasSoldNumInteger")),
        seller_item_count=_to_int(seller_do.get("itemCount")),
        item_labels=labels,
    )


# ==================== 搜索响应 ====================


def _extract_price(ex_content: dict, click_args: dict) -> Optional[float]:
    """价格三级回退：clickParam.args.price → detailParams.soldPrice → 富文本数组拼接。"""
    raw: Any = click_args.get("price")
    if raw is None or raw == "":
        raw = _as_dict(ex_content.get("detailParams")).get("soldPrice")
    if raw is None or raw == "":
        rich = ex_content.get("price")
        if isinstance(rich, list):
            raw = "".join(
                str(seg.get("text", ""))
                for seg in rich
                if isinstance(seg, dict) and seg.get("type") in _RICH_PRICE_TYPES
            )
        elif isinstance(rich, (str, int, float)):
            raw = str(rich)
    if raw is None:
        return None
    return parse_price_text(str(raw))


def _parse_publish_time(value: Any) -> Optional[datetime]:
    """毫秒时间戳（字符串或数字）→ 本地 naive datetime；坏值 → None。"""
    if value is None:
        return None
    try:
        epoch_ms = int(str(value).strip())
        return datetime.fromtimestamp(epoch_ms / 1000.0)
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _parse_item_main(main: dict) -> SearchItem:
    """从 resultList[].data.item.main 解析单个商品（字段缺失 → None）。"""
    ex_content = _as_dict(main.get("exContent"))
    click_args = _as_dict(_as_dict(main.get("clickParam")).get("args"))
    service_ut = click_args.get("serviceUtParams")
    seller_label = parse_seller_label(ex_content.get("userFishShopLabel"))
    return SearchItem(
        item_id=_to_str(ex_content.get("itemId") or click_args.get("item_id")),
        title=_to_str(ex_content.get("title")),
        price=_extract_price(ex_content, click_args),
        want_count=parse_want_count(service_ut),
        tag_contents=parse_tag_contents(service_ut),
        seller_id=_to_str(click_args.get("seller_id")),
        seller_nick=_to_str(ex_content.get("userNickName")),
        seller_rating_count=seller_label.rating_count,
        seller_good_rate=seller_label.good_rate,
        published_at=_parse_publish_time(click_args.get("publishTime")),
        cat_id=_to_str(click_args.get("catId")),
    )


def _extract_main(entry: Any) -> Optional[dict]:
    """取 resultList 单项里的 main dict；取不到返回 None（由调用方计入 skipped）。"""
    data = _as_dict(_as_dict(entry).get("data"))
    item = _as_dict(data.get("item"))
    main = item.get("main")
    if isinstance(main, dict) and main:
        return main
    return None


def parse_search_response(res_json: dict, *, keyword: str, page_number: int) -> SearchPage:
    """解析搜索接口响应；结构不对时返回空页（items=[], skipped=0, 其余 None/False）。"""
    data = _as_dict(_as_dict(res_json).get("data"))
    if not data:
        return SearchPage(keyword=keyword, page_number=page_number)
    items: list[SearchItem] = []
    skipped = 0
    for entry in _as_list(data.get("resultList")):
        main = _extract_main(entry)
        if main is None:
            skipped += 1
            continue
        items.append(_parse_item_main(main))
    result_info = _as_dict(data.get("resultInfo"))
    control = _as_dict(result_info.get("searchResControlFields"))
    min_fen = _to_int(control.get("minPrice"))
    max_fen = _to_int(control.get("maxPrice"))
    return SearchPage(
        items=items,
        num_found=_to_int(control.get("numFound")),
        min_price=min_fen / 100.0 if min_fen is not None else None,
        max_price=max_fen / 100.0 if max_fen is not None else None,
        has_next_page=result_info.get("hasNextPage") is True,
        skipped=skipped,
        keyword=keyword,
        page_number=page_number,
    )
