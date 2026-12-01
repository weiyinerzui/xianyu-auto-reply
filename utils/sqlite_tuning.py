"""SQLite 连接加固：WAL + busy_timeout + synchronous。

背景
----
本项目的 SQLite 会被三类执行者同时读写：

1. 主进程的 asyncio 任务（`XianyuAutoAsync` 各账号实例）
2. 主进程的 uvicorn 线程（`reply_server` 的 FastAPI 请求，`db_manager` 共用同一连接）
3. 独立进程（`simple_stats_server`、本地手动跑的脚本、备份任务）

默认 `journal_mode=delete` + `busy_timeout=0` 时，短时锁竞争会立刻抛
``sqlite3.OperationalError: database is locked``，表现为偶发报错与写入丢失。
三件事统一收敛到这里：

- ``journal_mode=WAL``（数据库级、持久化）：读写不互相阻塞
- ``busy_timeout = 5000ms``（连接级）：短时竞争先等再报错
- ``synchronous=NORMAL``：WAL 下推荐档位

为什么没有「locked 自动重试」
---------------------------
PM 实测复审（2026-12-01，真实 SQLite 探针）后移除了重试版本：

- 显式事务（``BEGIN TRANSACTION`` 后先读后写）遇 ``SQLITE_BUSY_SNAPSHOT``
  时，重试同一条语句必然继续失败，只能回滚重做整个事务；
- `db_manager` 的锁 + 事件循环是单点的：持锁方不释放时，带重试的等待
  最坏会把所有账号的消息处理阻塞 20 秒以上（busy_timeout ×(1+重试次数)），
  不带重试则只在 busy_timeout 内等待。
  如确需事务级抗锁，应在**事务外**整体重做，而不是在语句层 sleep 重试。

回滚
----
设置环境变量 ``SQLITE_TUNING=0`` 关闭全部加固，行为回到加此模块之前，
用于排障。

注意：WAL 会在数据目录留下 ``-wal`` / ``-shm`` 文件，`data/` 是目录挂载，
`sqlite3.Connection.backup()`（数据库备份任务）在 WAL 下依然可用。
"""

from __future__ import annotations

import os
import sqlite3

from loguru import logger

DEFAULT_BUSY_TIMEOUT_MS = 5000


def is_enabled() -> bool:
    """返回是否启用加固（``SQLITE_TUNING=0`` 时关闭）。"""
    return os.getenv("SQLITE_TUNING", "1").strip().lower() not in ("0", "false", "off", "no")


def _busy_timeout_ms() -> int:
    try:
        value = int(os.getenv("SQLITE_BUSY_TIMEOUT_MS", DEFAULT_BUSY_TIMEOUT_MS))
    except (TypeError, ValueError):
        return DEFAULT_BUSY_TIMEOUT_MS
    return max(0, value)


def configure(conn: sqlite3.Connection, label: str = "") -> bool:
    """对已建立的 SQLite 连接应用加固设置。

    Args:
        conn: 已连接的 sqlite3.Connection
        label: 日志标识（例如 "db_manager" / "stats"），便于排查是哪个连接

    Returns:
        True 表示已应用，False 表示被开关关闭。
        单个 pragma 失败只记录不抛错，避免拖垮启动流程。
    """
    if not is_enabled():
        return False

    prefix = f"[SQLite加固:{label}] " if label else "[SQLite加固] "
    busy_timeout = _busy_timeout_ms()

    # busy_timeout 是连接级设置，不依赖文件系统能力，先设置。
    try:
        conn.execute(f"PRAGMA busy_timeout={busy_timeout}")
    except sqlite3.Error as exc:
        logger.warning(f"{prefix}busy_timeout 设置失败: {exc}")

    # journal_mode 是数据库级设置，会被持久化；网络文件系统（NFS/SMB）上可能失败
    # 或仍返回 delete，这里只记录不抛错。
    try:
        row = conn.execute("PRAGMA journal_mode=WAL").fetchone()
        mode = str(row[0]).lower() if row else "unknown"
        if mode != "wal":
            logger.warning(f"{prefix}journal_mode 未能切到 WAL（当前 {mode}），继续以原模式运行")
    except sqlite3.Error as exc:
        logger.warning(f"{prefix}journal_mode=WAL 失败，继续以原模式运行: {exc}")

    try:
        conn.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.Error as exc:
        logger.warning(f"{prefix}synchronous 设置失败: {exc}")

    logger.debug(f"{prefix}已应用 busy_timeout={busy_timeout}ms")
    return True
