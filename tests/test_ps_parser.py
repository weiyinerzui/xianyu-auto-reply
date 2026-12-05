"""选品雷达 A1 parser 单元测试：假数据直测纯函数，不发任何请求。"""

import json
from datetime import datetime

from utils.product_selection.parser import (
    SearchPage,
    parse_detail_response,
    parse_search_response,
    parse_seller_label,
    parse_tag_contents,
    parse_want_count,
)


def _service_ut_json(*contents: str) -> str:
    """构造 serviceUtParams 的 JSON 字符串形态。"""
    return json.dumps([
        {"arg1": f"4_tag_r2_{i}", "args": {"content": content}}
        for i, content in enumerate(contents)
    ])


def _fish_label(*contents: str) -> dict:
    return {"tagList": [{"data": {"content": content}} for content in contents]}


def _make_main(
    item_id: str | int | None = None,
    click_item_id: str | int | None = None,
    title: str | None = "商品",
    price_raw: str | None = None,
    sold_price: str | None = None,
    rich_price: list | None = None,
    publish_time: str | int | None = None,
    cat_id: str | None = None,
    seller_id: str | None = None,
    seller_nick: str | None = None,
    service_ut: str | list | None = None,
    user_fish_shop_label: dict | None = None,
    want_num: str | None = "0",
) -> dict:
    ex_content: dict = {"title": title, "want": ""}
    if item_id is not None:
        ex_content["itemId"] = item_id
    if sold_price is not None:
        ex_content["detailParams"] = {"soldPrice": sold_price}
    if rich_price is not None:
        ex_content["price"] = rich_price
    if seller_nick is not None:
        ex_content["userNickName"] = seller_nick
    if user_fish_shop_label is not None:
        ex_content["userFishShopLabel"] = user_fish_shop_label
    click_args: dict = {}
    if click_item_id is not None:
        click_args["item_id"] = click_item_id
    if price_raw is not None:
        click_args["price"] = price_raw
    if publish_time is not None:
        click_args["publishTime"] = publish_time
    if cat_id is not None:
        click_args["catId"] = cat_id
    if seller_id is not None:
        click_args["seller_id"] = seller_id
    if service_ut is not None:
        click_args["serviceUtParams"] = service_ut
    if want_num is not None:
        click_args["wantNum"] = want_num
    return {"exContent": ex_content, "clickParam": {"args": click_args}}


def _make_response(
    *mains: dict,
    num_found: int | None = None,
    min_price: int | None = None,
    max_price: int | None = None,
    has_next: bool = False,
    extra_entries: list | None = None,
) -> dict:
    result_list = [{"data": {"item": {"main": main}}} for main in mains]
    result_list.extend(extra_entries or [])
    result_info: dict = {"hasNextPage": has_next}
    if num_found is not None or min_price is not None or max_price is not None:
        result_info["searchResControlFields"] = {
            "numFound": num_found,
            "minPrice": min_price,
            "maxPrice": max_price,
        }
    return {"data": {"resultList": result_list, "resultInfo": result_info}}


# ==================== 想要数 ====================

def test_parse_want_count_plain() -> None:
    assert parse_want_count(_service_ut_json("235人想要")) == 235


def test_parse_want_count_wan() -> None:
    assert parse_want_count(_service_ut_json("1.2万人想要")) == 12000
    assert parse_want_count(_service_ut_json("2万人想要")) == 20000


def test_parse_want_count_unparseable() -> None:
    assert parse_want_count(_service_ut_json("10+人想要")) is None
    assert parse_want_count(_service_ut_json("全新未拆封")) is None
    assert parse_want_count(None) is None
    assert parse_want_count("") is None
    assert parse_want_count("not json {{{") is None


def test_parse_want_count_already_parsed_list() -> None:
    tags = [{"arg1": "4_tag_r2_36", "args": {"content": "235人想要"}}]
    assert parse_want_count(tags) == 235


def test_parse_want_count_picks_label_among_tags() -> None:
    tags = [
        {"arg1": "106_tag_r1_13", "args": {"LabelSystem2.0": "1", "content": "freeShippingIcon"}},
        {"arg1": "106_tag_r2_756", "args": {"LabelSystem2.0": "1", "content": "2天内降价"}},
        {"arg1": "106_tag_r3_9", "args": {"LabelSystem2.0": "1", "content": "1.2万人想要"}},
    ]
    assert parse_want_count(tags) == 12000


def test_wantnum_zero_is_not_used() -> None:
    """wantNum 恒为 "0"，不能当想要数；无标签 → None（不是 0）。"""
    main = _make_main(item_id="1", service_ut=None)
    page = parse_search_response(_make_response(main), keyword="k", page_number=1)
    assert page.items[0].want_count is None


def test_want_count_comes_from_label_not_wantnum() -> None:
    main = _make_main(item_id="1", service_ut=_service_ut_json("235人想要"))
    page = parse_search_response(_make_response(main), keyword="k", page_number=1)
    assert page.items[0].want_count == 235


# ==================== 卖家鱼铺标签 ====================

def test_parse_seller_label() -> None:
    label = parse_seller_label(_fish_label("973条评价", "好评率85%"))
    assert label.rating_count == 973
    assert label.good_rate == 0.85


def test_parse_seller_label_wan_rating() -> None:
    label = parse_seller_label(_fish_label("1.2万条评价", "好评率99%"))
    assert label.rating_count == 12000
    assert label.good_rate == 0.99


def test_parse_seller_label_missing_or_malformed() -> None:
    empty = parse_seller_label(None)
    assert empty.rating_count is None and empty.good_rate is None
    weird = parse_seller_label({"tagList": "x"})
    assert weird.rating_count is None and weird.good_rate is None
    no_match = parse_seller_label(_fish_label("卖家信用极好"))
    assert no_match.rating_count is None and no_match.good_rate is None


# ==================== 标签文案 ====================

def test_parse_tag_contents_mixed_json_string() -> None:
    # 结构照抄真实响应：arg1 是不透明的样式槽位 ID，文案与图标标识都在 args.content
    tags = [
        {"arg1": "106_tag_r1_13", "args": {"LabelSystem2.0": "1", "content": "freeShippingIcon"}},
        {"arg1": "106_tag_r3_9", "args": {"LabelSystem2.0": "1", "content": "235人想要"}},
        {"arg1": "106_tag_r5_664", "args": {"LabelSystem2.0": "1", "content": "nfrIcon"}},
        {"arg1": "106_tag_r2_756", "args": {"LabelSystem2.0": "1", "content": "2天内降价"}},
    ]
    out = parse_tag_contents(json.dumps(tags))
    assert out == ["freeShippingIcon", "235人想要", "nfrIcon", "2天内降价"]
    # arg1 是内部样式 ID，不应混进标签文案
    assert not any(tag.startswith("106_tag") for tag in out)


def test_parse_tag_contents_already_parsed_list_and_bad() -> None:
    tags = [{"arg1": "106_tag_r1_13", "args": {"content": "freeShippingIcon"}}]
    assert parse_tag_contents(tags) == ["freeShippingIcon"]
    # 只有 arg1、没有 content 的项不产出任何文案
    assert parse_tag_contents([{"arg1": "106_tag_r3_9", "args": {}}]) == []
    assert parse_tag_contents("broken json") == []
    assert parse_tag_contents(None) == []


# ==================== 搜索页整体 ====================

def test_parse_search_response_full() -> None:
    ts_ms = 1718000000000
    main = _make_main(
        item_id="925850729515",
        title="switch 游戏机",
        price_raw="1299",
        publish_time=str(ts_ms),
        cat_id="50025387",
        seller_id="e:ENCRYPTED",
        seller_nick="卖家小王",
        service_ut=_service_ut_json("235人想要", "2天内降价"),
        user_fish_shop_label=_fish_label("973条评价", "好评率85%"),
    )
    broken_entries = [{"data": {"not_item": True}}, None]  # 取不到 main → 计入 skipped
    res = _make_response(
        main, num_found=11546, min_price=600, max_price=379900, has_next=True,
        extra_entries=broken_entries,
    )
    page = parse_search_response(res, keyword="机械键盘", page_number=1)

    assert isinstance(page, SearchPage)
    assert page.keyword == "机械键盘"
    assert page.page_number == 1
    assert page.num_found == 11546
    assert page.min_price == 6.0        # 分 → 元
    assert page.max_price == 3799.0     # 分 → 元
    assert page.has_next_page is True
    assert page.skipped == 2
    assert len(page.items) == 1

    item = page.items[0]
    assert item.item_id == "925850729515"
    assert item.title == "switch 游戏机"
    assert item.price == 1299.0
    assert item.want_count == 235
    assert item.cat_id == "50025387"
    assert item.seller_id == "e:ENCRYPTED"
    assert item.seller_nick == "卖家小王"
    assert item.seller_rating_count == 973
    assert item.seller_good_rate == 0.85
    assert item.published_at == datetime.fromtimestamp(ts_ms / 1000)
    assert "2天内降价" in item.tag_contents
    assert "235人想要" in item.tag_contents


def test_parse_search_response_item_id_fallback() -> None:
    main = _make_main(click_item_id="777")
    page = parse_search_response(_make_response(main), keyword="k", page_number=1)
    assert page.items[0].item_id == "777"


def test_parse_search_response_price_fallback_chain() -> None:
    # 1) clickParam.args.price
    m1 = _make_main(item_id="1", price_raw="1299")
    page1 = parse_search_response(_make_response(m1), keyword="k", page_number=1)
    assert page1.items[0].price == 1299.0
    # 2) detailParams.soldPrice
    m2 = _make_main(item_id="2", sold_price="88.5")
    page2 = parse_search_response(_make_response(m2), keyword="k", page_number=1)
    assert page2.items[0].price == 88.5
    # 3) exContent.price 富文本数组 integer/decimal 段拼接
    m3 = _make_main(item_id="3", rich_price=[
        {"type": "symbol", "text": "¥"},
        {"type": "integer", "text": "99"},
        {"type": "decimal", "text": ".9"},
    ])
    page3 = parse_search_response(_make_response(m3), keyword="k", page_number=1)
    assert page3.items[0].price == 99.9
    # 4) 全部失败 → None
    m4 = _make_main(item_id="4", rich_price=[{"type": "symbol", "text": "面议"}])
    page4 = parse_search_response(_make_response(m4), keyword="k", page_number=1)
    assert page4.items[0].price is None


def test_parse_search_response_missing_fields_are_none() -> None:
    main = {"exContent": {}, "clickParam": {"args": {}}}
    page = parse_search_response(_make_response(main), keyword="k", page_number=1)
    item = page.items[0]
    assert item.item_id is None
    assert item.title is None
    assert item.price is None
    assert item.want_count is None
    assert item.tag_contents == []
    assert item.seller_id is None
    assert item.seller_nick is None
    assert item.seller_rating_count is None
    assert item.seller_good_rate is None
    assert item.published_at is None
    assert item.cat_id is None


def test_parse_search_response_malformed_is_empty_page() -> None:
    for bad in (None, {}, {"data": None}, {"data": "oops"}, {"data": {"resultList": "notalist"}}):
        page = parse_search_response(bad, keyword="k", page_number=2)
        assert page.items == []
        assert page.skipped == 0
        assert page.num_found is None
        assert page.min_price is None
        assert page.max_price is None
        assert page.has_next_page is False


def test_parse_search_response_bad_publish_time_is_none() -> None:
    main = _make_main(item_id="1", publish_time="not-a-number")
    page = parse_search_response(_make_response(main), keyword="k", page_number=1)
    assert page.items[0].published_at is None


# ==================== 详情 ====================

def _detail_json() -> dict:
    return {"data": {
        "itemDO": {
            "browseCnt": 1200,
            "wantCnt": 235,
            "collectCnt": 30,
            "itemLabelExtList": [
                {"propertyText": "分类", "text": "游戏机/掌机"},
                {"propertyText": "品牌", "text": "任天堂"},
            ],
        },
        "sellerDO": {"hasSoldNumInteger": 53242, "itemCount": 486},
    }}


def test_parse_detail_response() -> None:
    detail = parse_detail_response(_detail_json())
    assert detail.browse_count == 1200
    assert detail.want_count == 235
    assert detail.collect_count == 30
    assert detail.seller_sold_total == 53242
    assert detail.seller_item_count == 486
    assert ("分类", "游戏机/掌机") in detail.item_labels
    assert ("品牌", "任天堂") in detail.item_labels


def test_parse_detail_response_malformed() -> None:
    detail = parse_detail_response({})
    assert detail.browse_count is None
    assert detail.want_count is None
    assert detail.collect_count is None
    assert detail.seller_sold_total is None
    assert detail.seller_item_count is None
    assert detail.item_labels == []
    weird = parse_detail_response({"data": {"itemDO": "x", "sellerDO": []}})
    assert weird.want_count is None
    assert weird.item_labels == []
