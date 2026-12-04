"""选品雷达 A5：扫描任务与样本的 SQLite 持久化。

沿用 utils/listing_monitor.py 的 DB 访问风格：函数内 `from db_manager import
db_manager`，`with db_manager.lock:` + 裸 cursor，SQL 全部参数化。
写失败时回滚并记日志后重新抛出（delete_scan 除外：按约定返回 False）。
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Optional

from loguru import logger

_SCAN_KEYS = (
    "id", "user_id", "cookie_id", "status", "keywords", "fetch_detail",
    "created_at", "finished_at", "error", "result",
)
_SCAN_COLUMNS = ", ".join(_SCAN_KEYS)
# selection_scan_items 的可写列（id 自增；scan_id / keyword 由函数入参提供）
_ITEM_COLUMNS = (
    "item_id", "title", "price", "want_count", "browse_count", "collect_count",
    "seller_nick", "seller_rating_count", "seller_good_rate", "seller_sold_total",
    "seller_item_count", "cat_id", "published_at", "tags", "detail_fetched",
)


def create_scan(*, user_id: int, cookie_id: str, keywords: list[str], fetch_detail: bool) -> int:
    """创建一次扫描（status=running），keywords 存为 JSON 数组字符串，返回扫描 id。"""
    from db_manager import db_manager

    with db_manager.lock:
        try:
            cursor = db_manager.conn.cursor()
            cursor.execute(
                "INSERT INTO selection_scans (user_id, cookie_id, keywords, fetch_detail) "
                "VALUES (?, ?, ?, ?)",
                (user_id, cookie_id, json.dumps(keywords, ensure_ascii=False), 1 if fetch_detail else 0),
            )
            db_manager.conn.commit()
            return int(cursor.lastrowid)
        except Exception as exc:
            db_manager.conn.rollback()
            logger.error(f"[选品雷达] 创建扫描失败: {exc}")
            raise


def insert_items(scan_id: int, keyword: str, items: list[dict]) -> int:
    """把样本写入 selection_scan_items（dict 键为列名），返回写入条数。

    tags 传 list 会序列化为 JSON；published_at 传 datetime 会转成字符串。
    """
    from db_manager import db_manager

    if not items:
        return 0
    columns_sql = ", ".join(_ITEM_COLUMNS)
    placeholders = ", ".join("?" for _ in _ITEM_COLUMNS)
    sql = (
        f"INSERT INTO selection_scan_items (scan_id, keyword, {columns_sql}) "
        f"VALUES (?, ?, {placeholders})"
    )
    rows = [
        (scan_id, keyword, *(_item_value(item.get(column), column) for column in _ITEM_COLUMNS))
        for item in items
    ]
    with db_manager.lock:
        try:
            cursor = db_manager.conn.cursor()
            cursor.executemany(sql, rows)
            db_manager.conn.commit()
            return len(rows)
        except Exception as exc:
            db_manager.conn.rollback()
            logger.error(f"[选品雷达] 写入样本失败 scan_id={scan_id}: {exc}")
            raise


def finish_scan(
    scan_id: int, *, status: str, result: Optional[dict] = None, error: Optional[str] = None
) -> None:
    """结束扫描：写终态与完成时间（result 为整个榜单 JSON，未传则清空）。"""
    from db_manager import db_manager

    result_json = json.dumps(result, ensure_ascii=False) if result is not None else None
    with db_manager.lock:
        try:
            cursor = db_manager.conn.cursor()
            cursor.execute(
                "UPDATE selection_scans SET status = ?, finished_at = CURRENT_TIMESTAMP, "
                "error = ?, result = ? WHERE id = ?",
                (status, error, result_json, scan_id),
            )
            db_manager.conn.commit()
        except Exception as exc:
            db_manager.conn.rollback()
            logger.error(f"[选品雷达] 结束扫描失败 scan_id={scan_id}: {exc}")
            raise


def get_scan(scan_id: int, user_id: int) -> Optional[dict]:
    """读取扫描（keywords / result 解码回 list / dict）；不存在或属于他人 → None。"""
    from db_manager import db_manager

    with db_manager.lock:
        cursor = db_manager.conn.cursor()
        cursor.execute(
            f"SELECT {_SCAN_COLUMNS} FROM selection_scans WHERE id = ? AND user_id = ?",
            (scan_id, user_id),
        )
        row = cursor.fetchone()
    return _scan_row_to_dict(row) if row else None


def list_scans(user_id: int, limit: int = 20) -> list[dict]:
    """该用户最近的扫描（新 → 旧）。"""
    from db_manager import db_manager

    with db_manager.lock:
        cursor = db_manager.conn.cursor()
        cursor.execute(
            f"SELECT {_SCAN_COLUMNS} FROM selection_scans WHERE user_id = ? "
            f"ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        )
        rows = cursor.fetchall()
    return [_scan_row_to_dict(row) for row in rows]


def delete_scan(scan_id: int, user_id: int) -> bool:
    """删除扫描及其样本（显式先删 selection_scan_items，不依赖外键级联）。"""
    from db_manager import db_manager

    with db_manager.lock:
        try:
            cursor = db_manager.conn.cursor()
            cursor.execute(
                "SELECT id FROM selection_scans WHERE id = ? AND user_id = ?",
                (scan_id, user_id),
            )
            if cursor.fetchone() is None:
                return False
            cursor.execute("DELETE FROM selection_scan_items WHERE scan_id = ?", (scan_id,))
            cursor.execute(
                "DELETE FROM selection_scans WHERE id = ? AND user_id = ?",
                (scan_id, user_id),
            )
            deleted = cursor.rowcount > 0
            db_manager.conn.commit()
            return deleted
        except Exception as exc:
            db_manager.conn.rollback()
            logger.error(f"[选品雷达] 删除扫描失败 scan_id={scan_id}: {exc}")
            return False


# ==================== 内部工具 ====================


def _item_value(value: Any, column: str) -> Any:
    """把调用方给的值规整成 SQLite 能存的形态。"""
    if column == "detail_fetched":
        return 1 if value else 0
    if column == "tags" and isinstance(value, list):
        return json.dumps(value, ensure_ascii=False)
    if column == "published_at" and isinstance(value, datetime):
        return value.isoformat(sep=" ")
    return value


def _json_loads_list(raw: Any) -> list:
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):  # 含 json.JSONDecodeError
        return []
    return value if isinstance(value, list) else []


def _json_loads_dict(raw: Any) -> Optional[dict]:
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):  # 含 json.JSONDecodeError
        return None
    return value if isinstance(value, dict) else None


def _scan_row_to_dict(row: tuple) -> dict:
    scan = dict(zip(_SCAN_KEYS, row))
    scan["keywords"] = _json_loads_list(scan["keywords"])
    scan["result"] = _json_loads_dict(scan["result"])
    scan["fetch_detail"] = bool(scan["fetch_detail"])
    return scan
