"""商品监控（E5 最小版）单元测试：判定逻辑用假搜索结果直测，不发真实请求。"""

import sqlite3

import pytest

from utils import listing_monitor as lm
from db_manager import DBManager


# ==================== 搜索结果解析 ====================

def _make_entry(item_id, title="商品", price_raw=None, rich_price=None, target_url=None):
    """构造 mtop 搜索接口 resultList 单项的假数据"""
    ex_content = {"itemId": item_id, "title": title}
    if rich_price is not None:
        ex_content["price"] = rich_price
    click_args = {"item_id": item_id, "price": price_raw}
    if target_url:
        click_args["targetUrl"] = target_url
    return {"data": {"item": {"main": {
        "exContent": ex_content,
        "clickParam": {"args": click_args},
        "targetUrl": target_url,
    }}}}


def test_parse_search_item_with_click_price():
    entry = _make_entry("123", title="_switch 游戏机", price_raw="1299")

    parsed = lm.parse_search_item(entry)

    assert parsed == {
        "item_id": "123",
        "title": "_switch 游戏机",
        "price": 1299.0,
        "item_url": None,
    }


def test_parse_search_item_falls_back_to_rich_text_price():
    """clickParam 无价格时，从 exContent.price 富文本数组拼接价格"""
    entry = _make_entry("456", rich_price=[
        {"type": "symbol", "text": "¥"},
        {"type": "integer", "text": "99"},
        {"type": "decimal", "text": ".9"},
    ])

    parsed = lm.parse_search_item(entry)

    assert parsed["item_id"] == "456"
    assert parsed["price"] == 99.9


def test_parse_search_item_rejects_invalid_entries():
    assert lm.parse_search_item({}) is None
    assert lm.parse_search_item({"data": {"item": {"main": {}}}}) is None
    assert lm.parse_search_item(None) is None


@pytest.mark.parametrize("raw,expected", [
    ("¥123", 123.0),
    ("1,299.50", 1299.5),
    ("", None),
    (None, None),
    ("abc", None),
    ("-5", None),
])
def test_parse_price_text(raw, expected):
    assert lm.parse_price_text(raw) == expected


# ==================== 监控判定（纯函数） ====================

def test_new_monitor_reports_unseen_items():
    snapshots = {"old-1": {"price": 100.0}}
    fetched = [
        {"item_id": "old-1", "title": "旧", "price": 100.0},
        {"item_id": "new-1", "title": "新", "price": 50.0},
    ]

    new_hits, drop_hits = lm.evaluate_monitor_hits("new", None, None, snapshots, fetched)

    assert [h["item_id"] for h in new_hits] == ["new-1"]
    assert drop_hits == []


def test_price_drop_monitor_reports_lower_price_in_range():
    snapshots = {
        "a": {"price": 100.0},
        "b": {"price": 200.0},   # 涨价，不报
        "c": {"price": 150.0},   # 降价但低于价格区间下限，不报
    }
    fetched = [
        {"item_id": "a", "title": "A", "price": 80.0},    # 降价且在区间内 -> 命中
        {"item_id": "b", "title": "B", "price": 250.0},
        {"item_id": "c", "title": "C", "price": 40.0},
        {"item_id": "d", "title": "D", "price": 30.0},    # 新商品，降价监控不报
    ]

    new_hits, drop_hits = lm.evaluate_monitor_hits("price_drop", 50.0, 500.0, snapshots, fetched)

    assert new_hits == []
    assert len(drop_hits) == 1
    assert drop_hits[0]["item_id"] == "a"
    assert drop_hits[0]["old_price"] == 100.0
    assert drop_hits[0]["price"] == 80.0


def test_price_drop_ignores_unknown_prices():
    """当前或快照价格为 None 时不做降价判定，避免误报"""
    snapshots = {"a": {"price": 100.0}, "b": {"price": None}}
    fetched = [
        {"item_id": "a", "title": "A", "price": None},
        {"item_id": "b", "title": "B", "price": 50.0},
    ]

    new_hits, drop_hits = lm.evaluate_monitor_hits("price_drop", None, None, snapshots, fetched)

    assert drop_hits == []


def test_monitor_type_gates_which_hits_are_returned():
    """同一份数据里，new 监控只报新条目，price_drop 监控只报降价条目"""
    snapshots = {"a": {"price": 100.0}}
    fetched = [
        {"item_id": "a", "title": "A", "price": 60.0},
        {"item_id": "b", "title": "B", "price": 30.0},
    ]

    new_hits, _ = lm.evaluate_monitor_hits("new", None, None, snapshots, fetched)
    _, drop_hits = lm.evaluate_monitor_hits("price_drop", None, None, snapshots, fetched)

    assert [h["item_id"] for h in new_hits] == ["b"]
    assert [h["item_id"] for h in drop_hits] == ["a"]


def test_duplicate_fetched_items_are_deduped():
    """同一采集批内重复 item_id 只计一次（保留首见）。"""
    fetched = [
        {"item_id": "a", "title": "A1", "price": 10.0},
        {"item_id": "a", "title": "A2", "price": 12.0},
    ]

    new_hits, _ = lm.evaluate_monitor_hits("new", None, None, {}, fetched)

    assert len(new_hits) == 1
    assert new_hits[0]["title"] == "A1"


# ==================== 排序与搜索 payload ====================

def test_resolve_sort_defaults_by_monitor_type():
    assert lm.resolve_sort("new", "") == ("create", "desc")
    assert lm.resolve_sort("price_drop", "") == ("reduce", "desc")
    assert lm.resolve_sort("new", "price") == ("price", "asc")
    assert lm.resolve_sort("new", "default") == ("", "")
    assert lm.resolve_sort("new", "非法值") == ("create", "desc")  # 非法值回退默认


def test_build_search_payload_contains_price_filter():
    payload = lm.build_search_payload("键盘", sort_field="create", sort_value="desc",
                                      price_min=50, price_max=200)

    assert '"keyword":"键盘"' in payload
    assert '"sortField":"create"' in payload
    assert "priceRange:50,200;" in payload
    assert '"pageNumber":1' in payload


def test_build_search_payload_without_filters():
    payload = lm.build_search_payload("键盘")

    assert '"fromFilter":false' in payload
    assert "priceRange" not in payload


def test_replace_token_cookie_preserves_other_cookies():
    cookies = "_m_h5_tk=old_token_abc; unb=123; track=xyz"

    replaced = lm._replace_token_cookie(cookies, "new_token")

    assert "_m_h5_tk=new_token" in replaced
    assert "unb=123" in replaced
    assert "track=xyz" in replaced
    assert "old_token" not in replaced


def test_replace_token_cookie_appends_when_missing():
    replaced = lm._replace_token_cookie("unb=123", "tok")

    assert replaced == "unb=123; _m_h5_tk=tok"


# ==================== 通知正文 ====================

def test_build_hit_message_caps_item_lines():
    task = {"cookie_id": "acc-1", "keyword": "键盘", "monitor_type": "new"}
    hits = [{"item_id": str(i), "title": f"商品{i}", "price": 10.0} for i in range(8)]

    message = lm.build_hit_message(task, hits)

    assert "发现 8 个新商品" in message
    assert "其他 3 件" in message
    assert message.count("商品") >= 5  # 前 5 条逐条列出


# ==================== 数据库：任务 CRUD 与快照 upsert ====================

@pytest.fixture()
def manager(tmp_path, monkeypatch):
    """临时库 + 把 utils.listing_monitor 内部引用的 db_manager 单例换成本次实例，
    避免落到 conftest 的会话级临时库"""
    import db_manager as dbm
    m = DBManager(db_path=str(tmp_path / "listing_monitor.db"))
    original = dbm.db_manager
    monkeypatch.setattr(dbm, "db_manager", m)
    yield m
    monkeypatch.setattr(dbm, "db_manager", original)
    m.close()


def _add_cookie(manager, cookie_id="acc-1"):
    with manager.lock:
        cursor = manager.conn.cursor()
        cursor.execute(
            "INSERT OR REPLACE INTO cookies (id, value, user_id) VALUES (?, ?, 1)",
            (cookie_id, "fake_cookie"),
        )
        manager.conn.commit()


def test_task_crud_and_snapshot_upsert(manager):
    _add_cookie(manager)

    task_id = lm.create_task("acc-1", "机械键盘", "new", None, None, "", True)
    assert task_id is not None

    tasks = lm.get_enabled_tasks()
    assert len(tasks) == 1
    assert tasks[0]["keyword"] == "机械键盘"
    assert tasks[0]["monitor_type"] == "new"

    # 更新为降价监控并设价格区间
    assert lm.update_task(task_id, keyword="机械键盘", monitor_type="price_drop",
                          price_min=100.0, price_max=500.0, sort_str="reduce", enabled=True)
    task = lm.get_task(task_id)
    assert task["monitor_type"] == "price_drop"
    assert task["price_min"] == 100.0

    # 快照 upsert：首见插入，再见更新价格且保持唯一
    items = [{"item_id": "it-1", "title": "T1", "price": 300.0}]
    lm.persist_snapshots(task_id, items)
    lm.persist_snapshots(task_id, [{"item_id": "it-1", "title": "T1", "price": 250.0}])

    snapshots = lm.load_snapshots(task_id)
    assert snapshots == {"it-1": {"price": 250.0}}

    with manager.lock:
        count = manager.conn.execute(
            "SELECT COUNT(*) FROM listing_monitor_items WHERE task_id = ?", (task_id,)
        ).fetchone()[0]
    assert count == 1

    # 删除任务连带快照
    assert lm.delete_task(task_id)
    assert lm.get_task(task_id) is None
    assert lm.load_snapshots(task_id) == {}


def test_scheduled_task_config_registered(manager):
    """listing_monitor 定时任务默认配置已写入 scheduled_tasks"""
    with manager.lock:
        row = manager.conn.execute(
            "SELECT interval_seconds FROM scheduled_tasks WHERE task_code = 'listing_monitor'"
        ).fetchone()
    assert row is not None
    assert row[0] >= 600  # 风控克制：默认间隔不低于 600 秒


def test_tables_exist_on_fresh_db(manager):
    conn = sqlite3.connect(manager.db_path)
    try:
        tables = {
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    finally:
        conn.close()
    assert {"listing_monitor_tasks", "listing_monitor_items"} <= tables
