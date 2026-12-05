"""选品雷达 A5 store 单元测试：临时库直测 CRUD，不发真实请求。"""

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Generator

import pytest

from db_manager import DBManager
from utils.product_selection import store


@pytest.fixture()
def manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[DBManager, None, None]:
    """临时库 + 把 store 内部引用的 db_manager 单例换成本次实例。"""
    import db_manager as dbm

    instance = DBManager(db_path=str(tmp_path / "product_selection.db"))
    original = dbm.db_manager
    monkeypatch.setattr(dbm, "db_manager", instance)
    yield instance
    monkeypatch.setattr(dbm, "db_manager", original)
    instance.close()


def _count(manager: DBManager, sql: str, params: tuple) -> int:
    with manager.lock:
        return manager.conn.execute(sql, params).fetchone()[0]


# ==================== 建表 ====================

def test_tables_exist_on_fresh_db(manager: DBManager) -> None:
    conn = sqlite3.connect(manager.db_path)
    try:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        indexes = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
        }
    finally:
        conn.close()
    assert {"selection_scans", "selection_scan_items"} <= tables
    assert "idx_selection_items_scan" in indexes


# ==================== 扫描 CRUD ====================

def test_create_and_get_scan(manager: DBManager) -> None:
    scan_id = store.create_scan(
        user_id=1, cookie_id="acc-1", keywords=["机械键盘", "露营椅"], fetch_detail=True
    )
    assert isinstance(scan_id, int) and scan_id > 0

    scan = store.get_scan(scan_id, user_id=1)
    assert scan is not None
    assert scan["id"] == scan_id
    assert scan["user_id"] == 1
    assert scan["cookie_id"] == "acc-1"
    assert scan["status"] == "running"
    assert scan["keywords"] == ["机械键盘", "露营椅"]
    assert scan["fetch_detail"] is True
    assert scan["result"] is None
    assert scan["error"] is None
    assert scan["finished_at"] is None
    assert scan["created_at"] is not None

    # keywords 以 JSON 数组字符串落库
    with manager.lock:
        raw = manager.conn.execute(
            "SELECT keywords FROM selection_scans WHERE id = ?", (scan_id,)
        ).fetchone()[0]
    assert json.loads(raw) == ["机械键盘", "露营椅"]


def test_finish_scan_writes_result_and_error(manager: DBManager) -> None:
    scan_id = store.create_scan(
        user_id=1, cookie_id="acc-1", keywords=["机械键盘"], fetch_detail=False
    )
    ranking = {"ranking": [{"keyword": "机械键盘", "overall": 81.25}]}
    store.finish_scan(scan_id, status="done", result=ranking)
    scan = store.get_scan(scan_id, user_id=1)
    assert scan["status"] == "done"
    assert scan["finished_at"] is not None
    assert scan["result"] == ranking

    store.finish_scan(scan_id, status="failed", error="cookie 失效")
    scan = store.get_scan(scan_id, user_id=1)
    assert scan["status"] == "failed"
    assert scan["error"] == "cookie 失效"


def test_insert_items(manager: DBManager) -> None:
    scan_id = store.create_scan(
        user_id=1, cookie_id="acc-1", keywords=["机械键盘"], fetch_detail=False
    )
    items = [
        {
            "item_id": "1001", "title": "机械键盘", "price": 300.0, "want_count": 235,
            "browse_count": 1200, "collect_count": 30, "seller_nick": "小王",
            "seller_rating_count": 973, "seller_good_rate": 0.85,
            "seller_sold_total": 53242, "seller_item_count": 486,
            "cat_id": "50025387", "published_at": datetime(2024, 6, 10, 8, 30, 0),
            "tags": ["freeShippingIcon", "2天内降价"],
        },
        {"item_id": "1002", "title": "露营椅", "price": 88.5, "tags": None, "detail_fetched": True},
    ]
    assert store.insert_items(scan_id, "机械键盘", items) == 2
    assert store.insert_items(scan_id, "机械键盘", []) == 0

    with manager.lock:
        rows = manager.conn.execute(
            "SELECT item_id, tags, published_at, detail_fetched, keyword, scan_id "
            "FROM selection_scan_items WHERE scan_id = ? ORDER BY id",
            (scan_id,),
        ).fetchall()
    assert len(rows) == 2
    assert rows[0][0] == "1001"
    assert json.loads(rows[0][1]) == ["freeShippingIcon", "2天内降价"]
    assert rows[0][2] == "2024-06-10 08:30:00"
    assert rows[0][3] == 0  # detail_fetched 缺省为 0
    assert rows[0][4] == "机械键盘"
    assert rows[0][5] == scan_id
    assert rows[1][3] == 1
    assert _count(manager, "SELECT COUNT(*) FROM selection_scan_items WHERE scan_id = ?", (scan_id,)) == 2


def test_list_scans_newest_first_and_limit(manager: DBManager) -> None:
    id1 = store.create_scan(user_id=1, cookie_id="a", keywords=["k1"], fetch_detail=False)
    store.create_scan(user_id=2, cookie_id="b", keywords=["k2"], fetch_detail=False)
    id3 = store.create_scan(user_id=1, cookie_id="a", keywords=["k3"], fetch_detail=True)

    scans = store.list_scans(user_id=1)
    assert [scan["id"] for scan in scans] == [id3, id1]
    assert scans[0]["keywords"] == ["k3"]
    assert scans[0]["fetch_detail"] is True
    assert len(store.list_scans(user_id=1, limit=1)) == 1
    other_user = store.list_scans(user_id=2)
    assert [scan["id"] for scan in other_user] not in ([id1], [id3])


def test_get_scan_missing_and_cross_user(manager: DBManager) -> None:
    scan_id = store.create_scan(user_id=1, cookie_id="a", keywords=["k"], fetch_detail=False)
    assert store.get_scan(scan_id, user_id=2) is None
    assert store.get_scan(scan_id, user_id=1) is not None
    assert store.get_scan(99999, user_id=1) is None


def test_delete_scan_is_user_scoped_and_removes_items(manager: DBManager) -> None:
    scan_id = store.create_scan(user_id=1, cookie_id="a", keywords=["k"], fetch_detail=False)
    store.insert_items(scan_id, "k", [{"item_id": "i1"}, {"item_id": "i2"}])

    # 他人删除无效
    assert store.delete_scan(scan_id, user_id=2) is False
    assert store.get_scan(scan_id, user_id=1) is not None

    # 本人删除 → 显式连带 item 行（不依赖外键级联）
    assert store.delete_scan(scan_id, user_id=1) is True
    assert store.get_scan(scan_id, user_id=1) is None
    assert _count(manager, "SELECT COUNT(*) FROM selection_scan_items WHERE scan_id = ?", (scan_id,)) == 0
    assert store.delete_scan(scan_id, user_id=1) is False
