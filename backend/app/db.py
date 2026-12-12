"""SQLite 数据访问：只用标准库 sqlite3。

为什么不用 ORM：安卓端通过 Chaquopy 运行同一份后端，它的包仓库没有 SQLAlchemy / pydantic 的 wheel。
每个线程一个连接（Web 线程池与调度线程互不干扰），写事务用 BEGIN IMMEDIATE 串行化。
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager

from . import config

_local = threading.local()

# 业务表，清空顺序为子表在前（settings 是面板保存的配置，测试间同样要清）
TABLES = ("notifications", "lottery_records", "lotteries", "point_expiries", "point_ledgers",
          "task_runs", "checkin_records", "tasks", "accounts", "settings")

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL,
    alias TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    credential_ref TEXT NOT NULL DEFAULT '',
    last_checkin_at DATETIME,
    created_at DATETIME
);
CREATE TABLE IF NOT EXISTS checkin_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    checkin_date DATE NOT NULL,
    result TEXT NOT NULL,
    gained_points INTEGER NOT NULL DEFAULT 0,
    points_before INTEGER NOT NULL DEFAULT 0,
    points_after INTEGER NOT NULL DEFAULT 0,
    streak_days INTEGER NOT NULL DEFAULT 0,
    detail_json TEXT,
    started_at DATETIME,
    finished_at DATETIME,
    UNIQUE (account_id, checkin_date)
);
CREATE INDEX IF NOT EXISTS ix_checkin_records_date ON checkin_records(checkin_date);
CREATE TABLE IF NOT EXISTS point_ledgers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    ts DATETIME,
    change INTEGER NOT NULL DEFAULT 0,
    balance_after INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT 'signin',
    ref_id TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_point_ledgers_account_ts ON point_ledgers(account_id, ts);
CREATE TABLE IF NOT EXISTS point_expiries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    points INTEGER NOT NULL,
    expire_at DATE NOT NULL,
    notified_flags TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending',
    UNIQUE (account_id, expire_at, points)
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    cron TEXT NOT NULL DEFAULT '0 8 * * *',
    enabled INTEGER NOT NULL DEFAULT 1,
    adapter_actions TEXT NOT NULL DEFAULT '[]',
    last_run DATETIME,
    next_run DATETIME,
    created_at DATETIME
);
CREATE TABLE IF NOT EXISTS task_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    status TEXT NOT NULL DEFAULT 'running',
    log TEXT NOT NULL DEFAULT '',
    started_at DATETIME,
    finished_at DATETIME
);
CREATE TABLE IF NOT EXISTS lotteries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL,
    name TEXT NOT NULL,
    cost_points INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    prizes TEXT NOT NULL DEFAULT '[]',
    created_at DATETIME
);
CREATE TABLE IF NOT EXISTS lottery_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lottery_id INTEGER NOT NULL REFERENCES lotteries(id),
    account_id INTEGER,
    ts DATETIME,
    cost_points INTEGER NOT NULL DEFAULT 0,
    won_points INTEGER NOT NULL DEFAULT 0,
    prize TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    level TEXT NOT NULL DEFAULT 'info',
    title TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    error TEXT NOT NULL DEFAULT '',
    sent_at DATETIME
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at DATETIME
);
"""


def conn() -> sqlite3.Connection:
    """当前线程的连接（懒创建）。isolation_level=None 即自动提交，事务一律显式用 tx()。"""
    c = getattr(_local, "conn", None)
    if c is None:
        c = sqlite3.connect(str(config.DB_PATH), timeout=10, check_same_thread=False,
                            isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("PRAGMA journal_mode = WAL")
        _local.conn = c
    return c


def init_db() -> None:
    conn().executescript(SCHEMA)


def reset_data() -> None:
    """清空全部业务表（测试用），表结构保留。"""
    with tx() as c:
        for table in TABLES:
            c.execute(f"DELETE FROM {table}")


@contextmanager
def tx():
    """写事务：BEGIN IMMEDIATE 立刻拿写锁（等待由 busy timeout 处理），异常回滚。不可嵌套。"""
    c = conn()
    c.execute("BEGIN IMMEDIATE")
    try:
        yield c
    except BaseException:
        c.rollback()
        raise
    c.commit()


def all(sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    return conn().execute(sql, params).fetchall()


def one(sql: str, params: tuple = ()) -> sqlite3.Row | None:
    return conn().execute(sql, params).fetchone()


def scalar(sql: str, params: tuple = ()):
    row = one(sql, params)
    return row[0] if row else None


def insert(table: str, data: dict) -> int:
    cols = ", ".join(data)
    marks = ", ".join("?" * len(data))
    cur = conn().execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(data.values()))
    return int(cur.lastrowid)


def update(table: str, row_id: int, data: dict) -> None:
    sets = ", ".join(f"{k} = ?" for k in data)
    conn().execute(f"UPDATE {table} SET {sets} WHERE id = ?", (*data.values(), row_id))


def loads(text, default):
    """读 JSON 列；空值或损坏内容回落到 default。"""
    if not text:
        return default
    try:
        return json.loads(text)
    except ValueError:
        return default


def now() -> str:
    """当前时间字符串，直接落库（ISO 8601，带 T，前端用 new Date 解析）。"""
    return config.now().isoformat(timespec="microseconds")


def iso(value) -> str | None:
    """落库的时间字符串 → ISO 8601（兼容早期用空格分隔的记录）。"""
    return value.replace(" ", "T") if value else None
