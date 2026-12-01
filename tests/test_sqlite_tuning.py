"""SQLite 加固测试：WAL/busy_timeout 生效、开关可回滚。

注：不测「locked 自动重试」——重试逻辑已在 PM 复审后移除（见
utils/sqlite_tuning.py 模块注释），语句层重试在显式事务中对
SQLITE_BUSY_SNAPSHOT 无效，且长时争用会阻塞共享连接与事件循环。
"""

import sqlite3

import pytest

from utils import sqlite_tuning


@pytest.fixture()
def conn(tmp_path):
    connection = sqlite3.connect(tmp_path / "tuning.db")
    connection.execute("CREATE TABLE demo (id INTEGER PRIMARY KEY, name TEXT)")
    yield connection
    connection.close()


def test_configure_enables_wal_and_busy_timeout(conn, monkeypatch):
    monkeypatch.delenv("SQLITE_TUNING", raising=False)

    assert sqlite_tuning.configure(conn, "test") is True
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] > 0


def test_switch_disables_everything(conn, monkeypatch):
    monkeypatch.setenv("SQLITE_TUNING", "0")

    assert sqlite_tuning.is_enabled() is False
    assert sqlite_tuning.configure(conn, "test") is False
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal"
