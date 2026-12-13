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
TABLES = ("account_profiles", "gateway_usage", "gateway_keys", "notifications", "lottery_records", "lotteries",
          "action_records", "point_expiries", "balance_snapshots", "point_ledgers", "task_runs", "checkin_records",
          "tasks", "accounts", "custom_platforms", "settings")

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL,
    alias TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    credential_ref TEXT NOT NULL DEFAULT '',
    last_checkin_at DATETIME,
    created_at DATETIME,
    -- 签到通道：'' 自动 / http / rpc / cdp / gui（见 services/channel_service.py）
    channel TEXT NOT NULL DEFAULT ''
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
    attempts INTEGER NOT NULL DEFAULT 1,
    code TEXT NOT NULL DEFAULT '',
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
    -- source：reported 是平台上报的过期日，rule 是按平台积分时效规则估算的（面板要标注）
    -- ref_id：rule 条目的幂等键（rule:账号:过期日），重算时原地更新而不是叠加分
    source TEXT NOT NULL DEFAULT 'reported',
    ref_id TEXT NOT NULL DEFAULT '',
    UNIQUE (account_id, expire_at, points)
);
-- 余额快照：每个账号每天一条（当天再取到余额就更新），余额趋势图只读这张表
CREATE TABLE IF NOT EXISTS balance_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    day DATE NOT NULL,
    balance INTEGER NOT NULL,
    source TEXT NOT NULL DEFAULT 'checkin',
    ts DATETIME,
    UNIQUE (account_id, day)
);
-- 签到之外的动作（领任务奖励、成长中心、抽奖、刷新余额）：与 checkin_records 分开记。
-- 账号 + 日期 + 动作 + 目标 唯一，所以每个账号每天每个动作目标只有一条，补跑时原地更新
CREATE TABLE IF NOT EXISTS action_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    checkin_date DATE NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    result TEXT NOT NULL,
    gained_points INTEGER NOT NULL DEFAULT 0,
    writes INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 1,
    code TEXT NOT NULL DEFAULT '',
    detail_json TEXT,
    started_at DATETIME,
    finished_at DATETIME,
    UNIQUE (account_id, checkin_date, action, target)
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    cron TEXT NOT NULL DEFAULT '0 8 * * *',
    enabled INTEGER NOT NULL DEFAULT 1,
    adapter_actions TEXT NOT NULL DEFAULT '[]',
    options_json TEXT NOT NULL DEFAULT '',
    last_run DATETIME,
    next_run DATETIME,
    retry_at DATETIME,
    retry_step INTEGER NOT NULL DEFAULT 0,
    created_at DATETIME
);
CREATE TABLE IF NOT EXISTS task_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    status TEXT NOT NULL DEFAULT 'running',
    kind TEXT NOT NULL DEFAULT 'schedule',
    step INTEGER NOT NULL DEFAULT 0,
    log TEXT NOT NULL DEFAULT '',
    results_json TEXT NOT NULL DEFAULT '[]',
    started_at DATETIME,
    finished_at DATETIME,
    retry_at DATETIME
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
-- event 是事件类型，dedup_key 用来当日去重：同一个键已有发过 / 待发的记录就不再发
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    level TEXT NOT NULL DEFAULT 'info',
    title TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    error TEXT NOT NULL DEFAULT '',
    sent_at DATETIME,
    event TEXT NOT NULL DEFAULT '',
    dedup_key TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at DATETIME
);
-- 用户在面板里配的自定义平台：请求模板驱动，见 app/adapters/generic.py
CREATE TABLE IF NOT EXISTS custom_platforms (
    key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    fields TEXT NOT NULL DEFAULT '[]',
    template TEXT NOT NULL DEFAULT '{}',
    created_at DATETIME,
    updated_at DATETIME
);
-- 网关 Key：主 Key 全池可用；子 Key 可以设日请求配额与账号白名单。只存哈希，不存明文
CREATE TABLE IF NOT EXISTS gateway_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'sub',
    key_hash TEXT NOT NULL UNIQUE,
    key_hint TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    daily_limit INTEGER NOT NULL DEFAULT 0,
    allow_accounts TEXT NOT NULL DEFAULT '[]',
    created_at DATETIME,
    last_used DATETIME
);
-- 网关用量：每次上游调用一条（换号重试各记一条），面板按日 / 池 / 模型 / 账号聚合
CREATE TABLE IF NOT EXISTS gateway_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts DATETIME,
    pool TEXT NOT NULL,
    model TEXT NOT NULL,
    account_id INTEGER,
    key_id INTEGER,
    protocol TEXT NOT NULL DEFAULT 'openai',
    stream INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    code TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    credits REAL NOT NULL DEFAULT 0,
    ms INTEGER NOT NULL DEFAULT 0,
    ttft_ms INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_gateway_usage_ts ON gateway_usage(ts);
CREATE INDEX IF NOT EXISTS ix_gateway_usage_pool_ts ON gateway_usage(pool, ts);
-- 客户端登录态绑定：账号库里的账号 ↔ 某个客户端的某个快照 uid（P9 登录态切换）。
-- 一个账号在一个客户端下只能绑一个快照；换绑更新 uid
CREATE TABLE IF NOT EXISTS account_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    client_key TEXT NOT NULL,
    uid TEXT NOT NULL DEFAULT '',
    snapshot_dir TEXT NOT NULL DEFAULT '',
    files INTEGER NOT NULL DEFAULT 0,
    created_at DATETIME,
    updated_at DATETIME,
    UNIQUE (account_id, client_key)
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
    migrate()


# 老库升级：CREATE TABLE IF NOT EXISTS 不会改已有的表，后来新增的列在这里补
_MIGRATIONS = (
    ("checkin_records", "attempts", "INTEGER NOT NULL DEFAULT 1"),
    ("checkin_records", "code", "TEXT NOT NULL DEFAULT ''"),
    ("tasks", "options_json", "TEXT NOT NULL DEFAULT ''"),
    ("tasks", "retry_at", "DATETIME"),
    ("tasks", "retry_step", "INTEGER NOT NULL DEFAULT 0"),
    ("task_runs", "kind", "TEXT NOT NULL DEFAULT 'schedule'"),
    ("task_runs", "step", "INTEGER NOT NULL DEFAULT 0"),
    ("task_runs", "results_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("task_runs", "retry_at", "DATETIME"),
    ("notifications", "event", "TEXT NOT NULL DEFAULT ''"),
    ("notifications", "dedup_key", "TEXT NOT NULL DEFAULT ''"),
    ("point_expiries", "source", "TEXT NOT NULL DEFAULT 'reported'"),
    ("point_expiries", "ref_id", "TEXT NOT NULL DEFAULT ''"),
    ("accounts", "channel", "TEXT NOT NULL DEFAULT ''"),
)


def migrate() -> list[str]:
    """给已有的表补上新增的列，返回实际补了哪些列（"表.列"）。幂等，每次启动都跑。"""
    applied = []
    c = conn()
    for table, column, ddl in _MIGRATIONS:
        existing = {row["name"] for row in c.execute(f"PRAGMA table_info({table})")}
        if existing and column not in existing:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            applied.append(f"{table}.{column}")
    # 索引放在补列之后建：老库的 notifications 表一开始没有 dedup_key 列
    tables = {row["name"] for row in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "notifications" in tables:
        c.execute("CREATE INDEX IF NOT EXISTS ix_notifications_dedup ON notifications(dedup_key)")
    if "balance_snapshots" in tables:
        c.execute("CREATE INDEX IF NOT EXISTS ix_balance_snapshots_day ON balance_snapshots(day)")
    if "point_expiries" in tables:
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS ix_point_expiries_ref ON point_expiries(account_id, ref_id) "
                  "WHERE ref_id != ''")
    return applied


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
