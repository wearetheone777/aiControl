"""SQLite 数据访问：只用标准库 sqlite3。

为什么不用 ORM：安卓端通过 Chaquopy 运行同一份后端，它的包仓库没有 SQLAlchemy / pydantic 的 wheel。
每个线程一个连接（Web 线程池与调度线程互不干扰），写事务用 BEGIN IMMEDIATE 串行化。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import contextvars
from contextlib import contextmanager
from pathlib import Path

from . import config

_local = threading.local()

# P11 数据归属：请求作用域里的 owner_id。single 模式恒为 None（不过滤，行为与原来完全一致）。
# multi 模式由 TokenMiddleware 经 owner_scope() 设置，db 层据此给业务 SQL 自动加 owner_id 条件。
_owner_var: contextvars.ContextVar[int | None] = contextvars.ContextVar("aic_owner", default=None)
# 管理员读全部数据时 owner=None，但写入仍应归属管理员自己；这个变量专门给 INSERT 用。
_write_owner_var: contextvars.ContextVar[int | None] = contextvars.ContextVar("aic_write_owner", default=None)

# 需要按 owner 隔离的业务表（认证三张表除外）
OWNED_TABLES = frozenset((
    "accounts", "checkin_records", "point_ledgers", "point_expiries", "balance_snapshots", "balance_samples", "action_records",
    "tasks", "task_runs", "lottery_records", "notifications", "settings", "custom_platforms",
    "gateway_keys", "gateway_usage", "account_profiles", "proxies", "qwen_task_records", "gateway_model_rules",
    "xhx_task_records", "qoder_rotations", "cred_alerts", "backup_drill_runs", "cred_weekly_runs",
))


@contextmanager
def owner_scope(owner_id: int | None, write_owner: int | None = None):
    """multi 模式下把当前 owner 绑到请求上下文；db 查询自动按 owner 过滤/归属。

    owner_id=None 表示不过滤（管理员读全部）。write_owner 给 INSERT 用：管理员
    owner_id=None 但 write_owner=管理员自己的 id，这样新建的账号/任务仍有明确归属。

    write_owner 的作用范围（别以为是空操作）：
    - 显式给出时（含显式 0 = 写全局行），db.insert 与**原生 SQL INSERT** 都按它写 owner_id；
    - 不给（None）时不接管归属：原生 INSERT 仍落表默认值 owner_id=0，只影响管理员「读全部」；
    - 只对 INSERT 生效。SELECT / UPDATE / DELETE 在管理员作用域里仍是读/改全部，不加 owner 条件。
    """
    token = _owner_var.set(owner_id)
    wtoken = _write_owner_var.set(write_owner if write_owner is not None else owner_id)
    try:
        yield
    finally:
        _owner_var.reset(token)
        _write_owner_var.reset(wtoken)


def current_owner() -> int | None:
    return _owner_var.get()


def current_write_owner() -> int | None:
    return _write_owner_var.get()


def write_owner() -> int | None:
    """当前作用域应写入的 owner：普通用户/后台任务本人；管理员本人；无作用域时 None。"""
    owner = current_owner()
    return owner if owner is not None else current_write_owner()


def _scope_active() -> bool:
    """只有 multi 模式且显式进入作用域时才隔离；single 与后台调度线程都不受影响。"""
    return config.AUTH_MODE == "multi" and _owner_var.get() is not None

# 业务表，清空顺序为子表在前（settings 是面板保存的配置，测试间同样要清）
# P11：认证三张表放在最前（无外键依赖），其余业务表都带 owner_id（默认 0 = single 模式的唯一归属）
TABLES = ("audit_logs", "sessions", "users",
          "account_profiles", "gateway_model_rules", "gateway_usage", "gateway_keys", "cred_alerts", "backup_drill_runs", "cred_weekly_runs", "notifications", "lottery_records", "lotteries",
          "xhx_task_records", "qwen_task_records", "qoder_rotations", "action_records", "point_expiries", "balance_samples", "balance_snapshots", "point_ledgers", "task_runs",
          "checkin_records", "tasks", "accounts", "proxies", "custom_platforms", "settings")

SCHEMA = """
-- P11 认证：用户 / 会话 / 审计。密码用 scrypt + 每用户随机盐；会话只存令牌哈希。
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',
    owner_id INTEGER NOT NULL DEFAULT 0,
    disabled INTEGER NOT NULL DEFAULT 0,
    created_at DATETIME,
    last_login DATETIME
);
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL REFERENCES users(id),
    owner_id INTEGER NOT NULL DEFAULT 0,
    expires_at DATETIME NOT NULL,
    created_at DATETIME
);
CREATE INDEX IF NOT EXISTS ix_sessions_token ON sessions(token_hash);
CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts DATETIME,
    user_id INTEGER,
    username TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    ip TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_audit_logs_ts ON audit_logs(ts);

CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL,
    alias TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    credential_ref TEXT NOT NULL DEFAULT '',
    last_checkin_at DATETIME,
    created_at DATETIME,
    -- 凭据（含续期令牌）最近一次写入 / 续期的时刻：F16 按它算令牌年龄，满 N 天主动续一次
    credential_issued_at DATETIME,
    -- 签到通道：'' 自动 / http / rpc / cdp / gui（见 services/channel_service.py）
    channel TEXT NOT NULL DEFAULT '',
    group_name TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    -- F42：账号绑定的出站代理；代理 URL 加密存在 proxies.url_ref
    proxy_id INTEGER,
    -- P1-3：凭据巡视连续续期失败次数与下次可重试时间（指数退避 1h→…→12h）
    renew_fail_count INTEGER NOT NULL DEFAULT 0,
    renew_retry_at DATETIME
);
CREATE TABLE IF NOT EXISTS proxies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    url_ref TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    expires_at DATE,
    last_ip TEXT NOT NULL DEFAULT '',
    last_checked_at DATETIME,
    last_ok INTEGER,
    last_error TEXT NOT NULL DEFAULT '',
    created_at DATETIME,
    owner_id INTEGER NOT NULL DEFAULT 0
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
    -- 这次签到实际走的通道（http / rpc / cdp / gui / browser / mock / none）；老记录为空串
    channel TEXT NOT NULL DEFAULT '',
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
    label TEXT NOT NULL DEFAULT '',
    owner_id INTEGER NOT NULL DEFAULT 0
);
-- 注意：不再对 (account_id, expire_at, points) 做唯一约束——逐包积分（WorkBuddy 平台奖励积分）
-- 可能同一秒到期、分数相同，各包是独立一笔；幂等由 ref_id 唯一索引保证（rule:/pkg:/wbpkg:）。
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
-- F128 余额采样（参考 workbuddy2api-panel 的 internal/balance）：每次观测到余额都记一笔，
-- 同一账号同一个 30 分钟桶只留最后一个值（bucket = 本地时间按 30 分钟取整）；保留 30 天原始点，
-- 更早的看 balance_snapshots 的日粒度。余额趋势的日内走势与「按采样差值估算的进出」读这张表
CREATE TABLE IF NOT EXISTS balance_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    ts DATETIME NOT NULL,
    bucket TEXT NOT NULL,
    balance INTEGER NOT NULL,
    source TEXT NOT NULL DEFAULT 'checkin',
    UNIQUE (account_id, bucket)
);
CREATE INDEX IF NOT EXISTS ix_balance_samples_acc_ts ON balance_samples(account_id, ts);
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
    dedup_key TEXT NOT NULL DEFAULT '',
    -- F24 通知异步重试：瞬时失败后排下一次自动重发的时间；retry_count 记已自动重试几次
    retry_at DATETIME,
    retry_count INTEGER NOT NULL DEFAULT 0
);
-- 凭据告警未读台账（2026-12-29）：没有配通知渠道时，面板首页是告警的唯一出口。
-- 与 notifications 的分工：notifications 记「发出去没有」，这张表记「用户看过没有」——
-- 告警落成 skipped 也照样能在这里被看到、被点掉。
-- 去重键 = (owner_id, account_id, kind, event_date)：同一账号同一事件类型同一天只算一条未读，
-- 日期必须进键（第二天仍未处理就是新的一天、新的未读）；read_at 非空 = 已读，重启不丢。
CREATE TABLE IF NOT EXISTS cred_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL DEFAULT 0,
    account_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    event_date TEXT NOT NULL,
    alias TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    -- 原因的结构化口径（2026-12-29）：reason 存中文原文，reason_code + reason_params 给英文侧按 code 渲染，
    -- reason_detail 是补充说明（如「续期已连续失败 N 次」）。老库由 migrate() 自动补列，历史行为空串。
    reason_code TEXT NOT NULL DEFAULT '',
    reason_params TEXT NOT NULL DEFAULT '',
    reason_detail TEXT NOT NULL DEFAULT '',
    expire_at TEXT,
    expires_in_hours REAL,
    action TEXT NOT NULL DEFAULT '',
    action_label TEXT NOT NULL DEFAULT '',
    seen_at DATETIME,
    read_at DATETIME,
    updated_at DATETIME,
    -- 告警条目一键处理（2026-12-29）：上次尝试的动作 / 时间 / 结论 / 没解决时的原因，以及累计尝试次数。
    -- 与 reason* 分开：那几列说「这条告警是什么」，这五列说「人试过什么、结果如何」。
    -- 老库由 migrate() 自动补列，历史行为空串 / 0（等价于「还没试过」）。
    last_attempt_at DATETIME,
    last_attempt_action TEXT NOT NULL DEFAULT '',
    last_attempt_result TEXT NOT NULL DEFAULT '',
    last_attempt_note TEXT NOT NULL DEFAULT '',
    attempt_count INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_cred_alerts_key ON cred_alerts(owner_id, account_id, kind, event_date);
CREATE INDEX IF NOT EXISTS ix_cred_alerts_read ON cred_alerts(read_at);
-- 每日备份还原演练的结论台账（2026-12-29）：结论要落库、要能按「最近 N 次」查、要能看出降级。
-- （合并说明 2026-12-29）导出批原本另建了一张 drill_runs 记「/api/backup/drill 手动演练」的结论。
-- 演练只应该有一张台账：两张表各有各的写入方，导出的「备份清单」就只看得见手动演练、看不见每日作业
-- 那批结论，等于把「最近一次演练结论」导成错的。所以统一到这张表——每日作业与手动演练都写这里，
-- 导出中心的「备份清单」据 file_name 取最近一次结论。
-- 为什么不复用 task_runs：那是用户任务的执行记录（有 tasks 外键、按用户的任务清单展示）；
-- 演练是设备级常驻作业，没有任务行，塞进 task_runs 会凭空造一个假任务。
-- 为什么不复用进程内的 job_overview 账本：那个不落库，重启就从「从未运行」重来，
-- 而「上次演练是不是一致」恰恰是重启后最需要看的东西。
-- state 与 conclusion 分开：conclusion 是演练本身的结论（ok / inconsistent / error），
-- state 是给界面看的四态口径（ok / degraded / inconsistent / failed）——degraded 是「降级但通过」，
-- 没有 manifest 只能比行数时就是这个状态，它不是失败。
CREATE TABLE IF NOT EXISTS backup_drill_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL DEFAULT 0,
    trigger TEXT NOT NULL DEFAULT 'scheduled',
    run_date TEXT NOT NULL,
    started_at DATETIME,
    finished_at DATETIME,
    elapsed_ms INTEGER NOT NULL DEFAULT 0,
    file_name TEXT NOT NULL DEFAULT '',
    file_size INTEGER NOT NULL DEFAULT 0,
    file_kind TEXT NOT NULL DEFAULT '',
    encryption TEXT NOT NULL DEFAULT '',
    conclusion TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT '',
    degraded INTEGER NOT NULL DEFAULT 0,
    degrade_reason TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    tables_total INTEGER NOT NULL DEFAULT 0,
    tables_ok INTEGER NOT NULL DEFAULT 0,
    differences INTEGER NOT NULL DEFAULT 0,
    detail_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS ix_backup_drill_runs_at ON backup_drill_runs(started_at);
-- 凭据健康周报的存档台账（2026-12-29）：定时作业每周一生成**上一个完整自然周**的周报并存档，
-- 面板健康页据此翻历史周。为什么不复用既有台账：
--   · backup_drill_runs 是备份还原演练的结论（按备份文件名记），语义不同；塞进同一张表会让
--     「最近一次演练结论」与导出的「备份清单」读到周报行，等于把演练结论导成错的；
--   · task_runs 是用户任务的执行记录（有 tasks 外键、按任务清单展示），周报是设备级常驻作业，
--     没有任务行，塞进去等于凭空造一个假任务；
--   · 进程内 job_overview 账本不落库，重启就丢——而「上周到底什么结论」正是重启后要翻的东西。
-- 唯一键 (owner_id, week_start)：一个自然周只存一条；同一周重跑是覆盖（upsert），不会堆好几条。
-- state 三态：ok（有事件）/ empty（无相关事件，属**正常态**，不是空白）/ failed（取数失败，另发未读告警）。
-- markdown / headline 存生成当时的两份文本（中英各一份）：历史周读的是存档，不按当前库重算。
CREATE TABLE IF NOT EXISTS cred_weekly_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL DEFAULT 0,
    trigger TEXT NOT NULL DEFAULT 'scheduled',
    week_start TEXT NOT NULL,
    week_end TEXT NOT NULL,
    generated_at DATETIME,
    elapsed_ms INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT '',
    conclusion TEXT NOT NULL DEFAULT '',
    no_events INTEGER NOT NULL DEFAULT 0,
    headline TEXT NOT NULL DEFAULT '',
    headline_en TEXT NOT NULL DEFAULT '',
    markdown TEXT NOT NULL DEFAULT '',
    markdown_en TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    report_json TEXT NOT NULL DEFAULT '{}',
    created_at DATETIME,
    updated_at DATETIME
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_cred_weekly_runs_week ON cred_weekly_runs(owner_id, week_start);
CREATE INDEX IF NOT EXISTS ix_cred_weekly_runs_week ON cred_weekly_runs(week_start);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_at DATETIME,
    owner_id INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (owner_id, key)
);
-- 用户在面板里配的自定义平台：请求模板驱动，见 app/adapters/generic.py
CREATE TABLE IF NOT EXISTS custom_platforms (
    owner_id INTEGER NOT NULL DEFAULT 0,
    key TEXT NOT NULL,
    name TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    fields TEXT NOT NULL DEFAULT '[]',
    template TEXT NOT NULL DEFAULT '{}',
    created_at DATETIME,
    updated_at DATETIME,
    PRIMARY KEY (owner_id, key)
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
    -- P1 子 Key 增强：模型白名单（支持 * 通配）、池范围、到期时间、总请求上限
    models TEXT NOT NULL DEFAULT '[]',
    pool_scope TEXT NOT NULL DEFAULT '[]',
    expires_at TEXT,
    total_limit INTEGER NOT NULL DEFAULT 0,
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
    -- P1-5 推理 token 观测：上游 usage 单列，或按思考链文本估算（reasoning_estimated=1）
    reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_estimated INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    credits REAL NOT NULL DEFAULT 0,
    ms INTEGER NOT NULL DEFAULT 0,
    ttft_ms INTEGER NOT NULL DEFAULT 0,
    -- P0-1 失败诊断：同一次调用方请求（可能换过号）的多次上游尝试共用一个 trace，面板按它检索
    trace_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_gateway_usage_ts ON gateway_usage(ts);
CREATE INDEX IF NOT EXISTS ix_gateway_usage_pool_ts ON gateway_usage(pool, ts);
-- F122 账号级模型规则：一条规则 = 一批模型（支持 * 通配）+ deny/allow 模式 + 一批账号（JSON id 数组）。
-- min_credits 只对 deny 有效：余额低于它的账号才被这条黑名单挡住（余额未知按 0 算）
CREATE TABLE IF NOT EXISTS gateway_model_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'deny',
    models TEXT NOT NULL DEFAULT '[]',
    accounts TEXT NOT NULL DEFAULT '[]',
    min_credits INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    note TEXT NOT NULL DEFAULT '',
    created_at DATETIME,
    updated_at DATETIME
);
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
-- 千问办公任务中心：每个账号每天每个任务一条（任务名 / 状态 / 获得积分 / 消耗积分 / 模型 / 会话）
CREATE TABLE IF NOT EXISTS qwen_task_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    run_date DATE NOT NULL,
    task_id TEXT NOT NULL,
    task_name TEXT NOT NULL DEFAULT '',
    task_desc TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    reward_points INTEGER NOT NULL DEFAULT 0,
    consumed_points REAL NOT NULL DEFAULT 0,
    net_points REAL NOT NULL DEFAULT 0,
    model TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    turn_id TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    started_at DATETIME,
    finished_at DATETIME,
    created_at DATETIME,
    updated_at DATETIME,
    owner_id INTEGER NOT NULL DEFAULT 0,
    UNIQUE (account_id, run_date, task_id)
);
CREATE INDEX IF NOT EXISTS ix_qwen_task_records_date ON qwen_task_records(run_date);
-- 小浣熊每日任务面板：每个账号每天每项任务一条（状态 / 积分 / 原因 / 尝试次数 / 明细）
CREATE TABLE IF NOT EXISTS xhx_task_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    run_date DATE NOT NULL,
    task_key TEXT NOT NULL,
    task_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    points INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 1,
    detail_json TEXT NOT NULL DEFAULT '{}',
    started_at DATETIME,
    finished_at DATETIME,
    updated_at DATETIME,
    owner_id INTEGER NOT NULL DEFAULT 0,
    UNIQUE (account_id, run_date, task_key)
);
CREATE INDEX IF NOT EXISTS ix_xhx_task_records_date ON xhx_task_records(run_date);
-- Qoder 国际版多账号轮换：记今天轮到哪个账号、结果如何（F06 剩余项）
-- 归属语义：表按 owner 隔离（在 OWNED_TABLES 内），唯一键必须带上 owner_id——
-- 否则是「设备全局唯一 + 行按 owner 隔离」的自相矛盾口径，multi 模式下两个用户
-- 同一天同一台设备各写一条会 IntegrityError。口径：每用户每设备每天一条。
CREATE TABLE IF NOT EXISTS qoder_rotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_date DATE NOT NULL,
    device_key TEXT NOT NULL DEFAULT 'default',
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    status TEXT NOT NULL DEFAULT 'scheduled',
    result TEXT NOT NULL DEFAULT '',
    code TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 1,
    created_at DATETIME,
    updated_at DATETIME,
    owner_id INTEGER NOT NULL DEFAULT 0,
    UNIQUE (run_date, device_key, owner_id)
);
CREATE INDEX IF NOT EXISTS ix_qoder_rotations_date ON qoder_rotations(run_date);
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


def init_db() -> list[str]:
    """建表 + 老库升级。返回本次真正补上的迁移标记（"表.列" 与 legacy_owner_backfill:… 等）。

    为什么要把返回值交出去：migrate() 末尾的存量无主行回填会把「跳过多少行」算成
    legacy_owner_backfill:skipped=N，以前在这里被直接丢掉，导致 561 行存量行被悄悄跳过却
    既不在启动日志、也不在 doctor 里（运维看不到就永远不会去处理）。
    """
    conn().executescript(SCHEMA)
    applied = migrate()
    _publish_migration(applied)
    return applied


# 最近一次迁移的记账：进程内内存 + 数据目录状态文件。doctor 只读这两处，不自己跑迁移。
_MIGRATION_STATE_FILE = "migration-state.json"
_LAST_MIGRATION: dict | None = None


def _publish_migration(applied: list[str]) -> None:
    """把本次迁移结果记到内存、状态文件与启动日志（三条都失败也不影响启动）。

    日志只在真的补了东西 / 有标记时写一行：每次启动都刷一条「applied=0」既是噪声，
    也会打乱运行日志里「服务启动」之后的第一条业务记录的预期顺序。
    """
    global _LAST_MIGRATION
    state = {"at": now(), "applied": list(applied)}
    _LAST_MIGRATION = state
    _write_migration_state_file(state)
    if applied:
        _log_migration(state)


def _write_migration_state_file(state: dict) -> None:
    """原子写状态文件：数据目录只读 / 磁盘满时静默（它只是附加的可见性，不是启动依赖）。"""
    try:
        path = Path(config.DATA_DIR) / _MIGRATION_STATE_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError):
        pass


def _log_migration(state: dict) -> None:
    """写进启动日志（面板「运行日志」读的 run.log）：有跳过就用 WARNING，免得又变成"悄悄跳过"。"""
    applied = state["applied"]
    summary = f"迁移完成：applied={len(applied)} 项"
    if applied:
        shown = "、".join(applied[:8]) + ("…" if len(applied) > 8 else "")
        summary += f"（{shown}）"
    skipped = [mark for mark in applied if mark.startswith(_BACKFILL_MARK) and "skipped=" in mark]
    try:
        from .services import runlog          # 懒导入：db 是被 services 依赖的底层模块，避免循环导入
        if skipped:
            runlog.warn("db", summary + "；存量无主行按 no_account / no_owner 跳过（账号已删或账号自己仍无主），"
                                      "这些行原地保留、不写审计：" + "、".join(skipped))
        else:
            runlog.info("db", summary)
    except Exception:                          # 日志永远不能把启动链带崩
        pass


def last_migration_state() -> dict | None:
    """最近一次 init_db() 算出来的迁移结果。只读：内存优先，其次数据目录状态文件。

    状态文件缺失 / JSON 坏 / 形状不对一律当「没有记录」（返回 None），不抛异常——
    doctor 与诊断包都不该因为一个记账文件坏掉而失败。
    """
    if _LAST_MIGRATION is not None:
        return _LAST_MIGRATION
    path = Path(config.DATA_DIR) / _MIGRATION_STATE_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("applied"), list):
        return None
    return {"at": str(data.get("at") or ""), "applied": [str(item) for item in data["applied"]]}


def owner_zero_census() -> dict | None:
    """只读：**全部**归属表里 owner_id = 0 的行数（doctor 用），与四张回填表的 pending 口径分开。

    为什么需要它：legacy_backfill_pending() 只统计 _BACKFILL_TABLES 四张表，doctor 若把那个数字
    说成「库里还有多少行 0 号行」，会漏掉 notifications / point_ledgers / checkin_records 这些
    「仍受 owner 隔离、但 migrate 不会回填」的表（真库实测 561 vs 1022）。四张回填表清空后
    这个漏计还会让自检显示「没有待归属的存量行」，把仍有 0 号行的库误判成已收口。

    表或列不存在（老库 / 还没建表）时跳过该表，不抛异常；整体读不到 sqlite_master 返回 None。
    库文件不存在时同样返回 None：判断在开连接之前，不建空库（见 _db_file_missing）。
    """
    if _db_file_missing():
        return None
    c = conn()
    try:
        tables = {row["name"] for row in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.Error:
        return None
    counts: dict[str, int] = {}
    for table in sorted(OWNED_TABLES):
        if table not in tables:
            continue
        try:
            columns = {row["name"] for row in c.execute(f"PRAGMA table_info({table})")}
            if "owner_id" not in columns:
                continue
            counts[table] = int(c.execute(f"SELECT COUNT(*) FROM {table} WHERE owner_id = 0").fetchone()[0])
        except sqlite3.Error:
            continue
    return {"tables": counts, "total": sum(counts.values())}


def legacy_backfill_pending() -> dict | None:
    """只读：四张归属表里仍 owner_id = 0 的存量行按「账号已删 / 账号仍无主」分解（doctor 用）。

    判定与 _backfill_owner_rows 同口径（账号不存在 = no_account，账号自己 owner_id = 0 = no_owner），
    但这里只发 SELECT：不改一行、不写审计、不触发迁移。表或列还不存在的老库返回 None；
    库文件不存在同样返回 None（判断在开连接之前，不建空库）。
    """
    if _db_file_missing():
        return None
    c = conn()
    try:
        owners = {int(row["id"]): _int_or(row["owner_id"])
                  for row in c.execute("SELECT id, owner_id FROM accounts")}
        tables = {row["name"] for row in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.Error:
        return None
    rows: dict[str, int] = {}
    no_account = no_owner = 0
    for table in _BACKFILL_TABLES:
        if table not in tables:
            continue
        try:
            data = c.execute(f"SELECT account_id FROM {table} WHERE owner_id = 0").fetchall()
        except sqlite3.Error:
            continue
        rows[table] = len(data)
        for row in data:
            owner = owners.get(_int_or(row["account_id"]))
            if owner is None:
                no_account += 1
            elif owner == 0:
                no_owner += 1
    return {"tables": rows, "no_account": no_account, "no_owner": no_owner,
            "total": sum(rows.values())}


# 老库升级：CREATE TABLE IF NOT EXISTS 不会改已有的表，后来新增的列在这里补
_MIGRATIONS = (
    ("checkin_records", "attempts", "INTEGER NOT NULL DEFAULT 1"),
    ("checkin_records", "code", "TEXT NOT NULL DEFAULT ''"),
    # 签到记录补"这次实际走的通道"（老库自动补列，历史记录为空串，面板显示"未记录"）
    ("checkin_records", "channel", "TEXT NOT NULL DEFAULT ''"),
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
    # 来源标签（如 WorkBuddy 的「Buddy 加油站签到 / 成长计划奖励」）；老库自动补列，值为空
    ("point_expiries", "label", "TEXT NOT NULL DEFAULT ''"),
    ("accounts", "channel", "TEXT NOT NULL DEFAULT ''"),
    ("accounts", "group_name", "TEXT NOT NULL DEFAULT ''"),
    ("accounts", "tags", "TEXT NOT NULL DEFAULT '[]'"),
    ("accounts", "proxy_id", "INTEGER"),
    # F16：凭据写入 / 续期的时刻（令牌年龄），老库自动补列，值留在原处为空（按 created_at 回落）
    ("accounts", "credential_issued_at", "DATETIME"),
    # P1-3：凭据巡视连续失败退避（老库自动补列，默认 0 / NULL）
    ("accounts", "renew_fail_count", "INTEGER NOT NULL DEFAULT 0"),
    ("accounts", "renew_retry_at", "DATETIME"),
    # F61 回收站：软删除时间（NULL = 未删除）与删除前的状态（恢复时回到它）
    ("accounts", "deleted_at", "DATETIME"),
    ("accounts", "deleted_prev_status", "TEXT NOT NULL DEFAULT ''"),
    # F24 通知异步重试：瞬时失败的记录排下一次自动重发的时间（NULL = 不再自动重试）与已重试次数
    ("notifications", "retry_at", "DATETIME"),
    ("notifications", "retry_count", "INTEGER NOT NULL DEFAULT 0"),
    # 凭据告警条的原因改走 code + 参数（2026-12-29 英文界面修复）：老库自动补列，历史行按空串（
    # 空 code 时前端走英文兜底、中文用 reason 原文，表现与改动前一致）
    ("cred_alerts", "reason_code", "TEXT NOT NULL DEFAULT ''"),
    ("cred_alerts", "reason_params", "TEXT NOT NULL DEFAULT ''"),
    ("cred_alerts", "reason_detail", "TEXT NOT NULL DEFAULT ''"),
    # 告警条目一键处理（2026-12-29）：上次尝试的动作 / 时间 / 结论 / 原因与次数。老库自动补列，
    # 历史行按空串 / 0（面板显示「还没试过」，行为与改动前一致）。
    ("cred_alerts", "last_attempt_at", "DATETIME"),
    ("cred_alerts", "last_attempt_action", "TEXT NOT NULL DEFAULT ''"),
    ("cred_alerts", "last_attempt_result", "TEXT NOT NULL DEFAULT ''"),
    ("cred_alerts", "last_attempt_note", "TEXT NOT NULL DEFAULT ''"),
    ("cred_alerts", "attempt_count", "INTEGER NOT NULL DEFAULT 0"),
    ("gateway_keys", "models", "TEXT NOT NULL DEFAULT '[]'"),
    ("gateway_keys", "pool_scope", "TEXT NOT NULL DEFAULT '[]'"),
    ("gateway_keys", "expires_at", "TEXT"),
    ("gateway_keys", "total_limit", "INTEGER NOT NULL DEFAULT 0"),
    # P0-1 失败诊断：请求 trace（老库自动补列，历史行空串）
    ("gateway_usage", "trace_id", "TEXT NOT NULL DEFAULT ''"),
    # F123 请求来源：调用方 IP 与 User-Agent（老库自动补列，历史行为空串）
    ("gateway_usage", "client_ip", "TEXT NOT NULL DEFAULT ''"),
    ("gateway_usage", "user_agent", "TEXT NOT NULL DEFAULT ''"),
    # P1-5 推理 token 观测：上游 usage 有 reasoning 字段时直接取，没有时按思考链估算并标 1
    ("gateway_usage", "reasoning_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("gateway_usage", "reasoning_estimated", "INTEGER NOT NULL DEFAULT 0"),
    # P11 数据归属：所有业务表都加可空 owner_id，老库回填给第一位管理员的 owner_id（见 migrate 末尾）
    *((table, "owner_id", "INTEGER NOT NULL DEFAULT 0") for table in (
        "users", "accounts", "checkin_records", "point_ledgers", "point_expiries", "balance_snapshots", "balance_samples", "action_records",
        "tasks", "task_runs", "lotteries", "lottery_records", "notifications", "settings", "custom_platforms",
        "gateway_keys", "gateway_usage", "account_profiles", "gateway_model_rules")),
)


def pending_columns() -> list[str]:
    """还没补上的列（只读，不执行 ALTER）。doctor 用它检查老库升级状态。"""
    c = conn()
    out = []
    for table, column, _ddl in _MIGRATIONS:
        existing = {row["name"] for row in c.execute(f"PRAGMA table_info({table})")}
        if existing and column not in existing:
            out.append(f"{table}.{column}")
    return out


# 存量无主行回填（本批）：这四张表里 owner_id = 0 的历史行按 account_id 归给账号属主。
# 口径与取舍见 docs/superpowers/specs/2026-12-25-legacy-backfill-design.md。
_BACKFILL_TABLES = ("point_expiries", "balance_snapshots", "balance_samples", "account_profiles")
_BACKFILL_MARK = "legacy_owner_backfill:"
# point_expiries.status 的实际流转：checkin_service.check_expiries 里 pending → notified → expired
_EXPIRY_STATUS_RANK = {"pending": 0, "notified": 1, "expired": 2}


def _ts_key(value) -> str:
    """时间列比较键：空值当最早，合并时不会盖掉有值的行（ISO 字符串可直接比大小）。"""
    return str(value or "")


def _int_or(value, default: int = 0) -> int:
    """脏值保护：老库 / 手工改库留下的非数字余额、分数、文件数一律按 default 处理，不让迁移抛 ValueError。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _db_file_missing() -> bool:
    """库文件不存在？只读诊断 / dry-run 在**打开连接之前**用它判，避免顺手建出一个空库。

    为什么必须判在 conn() 之前：conn() 是 sqlite3.connect(config.DB_PATH)，文件不存在时 SQLite 直接
    建库，随后的 PRAGMA journal_mode = WAL 还会带出 -wal / -shm。一个「只报数、不改库」的 dry-run
    因此会在磁盘上留下三个文件，既违背口径，也会让下一次真跑对着空库报「没有待归属的行」。
    口径与 assign_account_owner 的既有守卫完全一致（同一份 config、同一套 TOCTOU 前提）。
    """
    return not Path(config.DB_PATH).exists()


def _backfill_twin(t, table: str, row, owner: int):
    """找同一账号、同一天然键上的属主行；没有返回 None。

    天然键按表的真实口径显式写死（不从 DDL 反射）：老库的唯一键可能含 owner_id 甚至没有唯一键，
    反射出来的口径反而对不上；显式天然键在两种库形态下都成立。
    point_expiries 非空 ref 用 (account_id, ref_id)（幂等键 pkg:/wbpkg:/rule:）；
    ref_id 为空的是旧版本行，不受部分唯一索引管，只有 (account_id, expire_at, points) 全同才算同一笔
    ——逐包积分允许同账号同日多笔不同分数，分数不同就不判重。
    """
    if table == "point_expiries":
        ref = str(row["ref_id"] or "")
        if ref:
            return t.execute("SELECT * FROM point_expiries WHERE account_id = ? AND ref_id = ? "
                             "AND owner_id = ? ORDER BY id LIMIT 1",
                             (int(row["account_id"]), ref, owner)).fetchone()
        return t.execute("SELECT * FROM point_expiries WHERE account_id = ? AND ref_id = '' "
                         "AND expire_at = ? AND points = ? AND owner_id = ? ORDER BY id LIMIT 1",
                         (int(row["account_id"]), row["expire_at"], row["points"], owner)).fetchone()
    col = {"balance_snapshots": "day", "balance_samples": "bucket", "account_profiles": "client_key"}[table]
    return t.execute(f"SELECT * FROM {table} WHERE account_id = ? AND {col} = ? AND owner_id = ? "
                     f"ORDER BY id LIMIT 1", (int(row["account_id"]), row[col], owner)).fetchone()


def _merge_backfill_row(t, table: str, twin, row) -> bool:
    """把 0 号行合并进属主行（属主行 id / owner_id 不变），返回是否改动了属主行。

    保留的是「有效值 / 较新者」：到期行并提醒状态、余额行与绑定行按时间列取较新者。
    0 号行随后由调用方删除，被删 id 记进审计——不是丢数据，是把同一笔的两份合成一份。
    """
    if table == "point_expiries":
        flags = loads(twin["notified_flags"], {})
        if not isinstance(flags, dict):
            flags = {}
        other = loads(row["notified_flags"], {})
        if isinstance(other, dict):
            for key, value in other.items():
                flags[key] = bool(flags.get(key)) or bool(value)      # 提醒过的不再重发
        # 状态取更靠后的一档；相等时保留属主行原值（未知状态值也原样留住，不擅自改写）
        keep_status, new_status = str(twin["status"] or "pending"), str(row["status"] or "pending")
        status = (new_status if _EXPIRY_STATUS_RANK.get(new_status, 0) > _EXPIRY_STATUS_RANK.get(keep_status, 0)
                  else keep_status)
        points = (_int_or(twin["points"]) or _int_or(row["points"]))    # 属主行是当前写路径在更新的那份
        label = str(twin["label"] or "") or str(row["label"] or "")
        t.execute("UPDATE point_expiries SET points = ?, notified_flags = ?, status = ?, label = ? "
                  "WHERE id = ?", (points, json.dumps(flags, ensure_ascii=False), status, label, int(twin["id"])))
        return True
    if table in ("balance_snapshots", "balance_samples"):
        if _ts_key(row["ts"]) > _ts_key(twin["ts"]):
            t.execute(f"UPDATE {table} SET balance = ?, source = ?, ts = ? WHERE id = ?",
                      (_int_or(row["balance"], _int_or(twin["balance"])), row["source"], row["ts"],
                       int(twin["id"])))
            return True
        return False
    # account_profiles：绑定信息取 updated_at 较新者；created_at 取更早的非空值（首次绑定时间不该被推后）
    stamps = [str(value) for value in (twin["created_at"], row["created_at"]) if value]
    created = min(stamps) if stamps else twin["created_at"]
    if _ts_key(row["updated_at"]) > _ts_key(twin["updated_at"]):
        t.execute("UPDATE account_profiles SET uid = ?, snapshot_dir = ?, files = ?, created_at = ?, "
                  "updated_at = ? WHERE id = ?",
                  (row["uid"], row["snapshot_dir"], _int_or(row["files"], _int_or(twin["files"])), created,
                   row["updated_at"], int(twin["id"])))
        return True
    if created != twin["created_at"]:
        t.execute("UPDATE account_profiles SET created_at = ? WHERE id = ?", (created, int(twin["id"])))
    return False


def _backfill_owner_rows(t) -> dict[str, dict]:
    """把四张表里 owner_id = 0 的存量行按 account_id 归给账号属主，返回逐表统计（供审计）。

    跳过条件（不猜）：账号不存在（归属无可判定）、账号自己仍无主（不能把行归给 0 冒充收口）。
    两种都只在统计里出现、行原地保留。
    """
    owners = {int(item["id"]): _int_or(item["owner_id"]) for item in t.execute("SELECT id, owner_id FROM accounts")}
    stats: dict[str, dict] = {}
    for table in _BACKFILL_TABLES:
        info = {"backfilled": 0, "merged": 0, "merged_ids": [], "no_account": 0, "no_account_ids": [],
                "no_owner": 0, "no_owner_ids": []}
        for row in t.execute(f"SELECT * FROM {table} WHERE owner_id = 0 ORDER BY id").fetchall():
            row_id = int(row["id"])
            owner = owners.get(int(row["account_id"]))
            if owner is None:
                info["no_account"] += 1
                info["no_account_ids"].append(row_id)
                continue
            if owner == 0:
                info["no_owner"] += 1
                info["no_owner_ids"].append(row_id)
                continue
            twin = _backfill_twin(t, table, row, owner)
            if twin is None:
                t.execute(f"UPDATE {table} SET owner_id = ? WHERE id = ? AND owner_id = 0", (owner, row_id))
                info["backfilled"] += 1
            else:
                _merge_backfill_row(t, table, twin, row)
                t.execute(f"DELETE FROM {table} WHERE id = ? AND owner_id = 0", (row_id,))
                info["merged"] += 1
                info["merged_ids"].append(row_id)
        if info["backfilled"] or info["merged"] or info["no_account"] or info["no_owner"]:
            stats[table] = info
    return stats


def _run_legacy_owner_backfill(applied: list[str]) -> None:
    """migrate() 末尾的存量无主行回填（幂等、可审计、跳过条件明确）。

    point_expiries / balance_snapshots / balance_samples / account_profiles 里 owner_id = 0 的历史行
    按 account_id 归给 accounts.owner_id（新写入已由 f7666a9 / a9e45f5 堵住，这里补的是那之前写进去的存量行）。
    设计见 docs/superpowers/specs/2026-12-25-legacy-backfill-design.md。

    为什么不裸 UPDATE：这四张表的现值唯一键都不含 owner_id，改归属本身不会撞键；但老库 / 手工改过的库
    可能把唯一键写成含 owner_id，point_expiries 的 ref_id = '' 行又不受部分唯一索引管——两种情形下
    同一账号同一天然键可以同时有 0 号行与属主行，裸 UPDATE 会把「用户看不到」换成「用户看到两份」。
    合并口径：保留属主行当基底（id 不变、用户已经能看到它），把 0 号行里更新 / 更完整的信息并进去，
    再删 0 号行，被删 id 全部写进审计（可回退）；不同天然键的 0 号行只转移归属，不合并、不删除。

    幂等：回填完候选集为空 → 第二次进来不写审计、不改数据、applied 不再追加。
    跳过条件：账号不存在（归属无可判定）、账号自己仍无主（不把行归给 0 冒充收口）、
    以及正处于 owner 作用域内（tx() 的连接代理会给 UPDATE 补 owner 条件，可能静默改 0 行）。
    """
    if _scope_active():
        return
    stats: dict[str, dict] = {}
    try:
        with tx() as t:
            stats = _backfill_owner_rows(t)
            changed = {name: info for name, info in stats.items() if info["backfilled"] or info["merged"]}
            if changed:
                t.execute("INSERT INTO audit_logs (ts, user_id, username, action, detail, ip) "
                          "VALUES (?, ?, ?, ?, ?, ?)",
                          (now(), None, "system", "legacy_orphan_backfill",
                           json.dumps({"tables": stats, "auth_mode": config.AUTH_MODE,
                                       "skipped": sum(info["no_account"] + info["no_owner"]
                                                      for info in stats.values())},
                                      ensure_ascii=False), ""))
        for name, info in changed.items():
            applied.append(f"{_BACKFILL_MARK}{name}={info['backfilled']}+{info['merged']}m")
        if not changed:
            skipped = sum(info["no_account"] + info["no_owner"] for info in stats.values())
            if skipped:
                # 只有「账号已删 / 账号仍无主」的行：数据不动，也不刷审计，只让 doctor 看到还有多少条待处理
                applied.append(f"{_BACKFILL_MARK}skipped={skipped}")
    except (sqlite3.Error, ValueError) as exc:
        # 未知的旧唯一约束 / 脏数据形态：整批已回滚（数据一行没动），只记一条失败审计，不让启动链挂掉。
        try:
            with tx() as t:
                t.execute("INSERT INTO audit_logs (ts, user_id, username, action, detail, ip) "
                          "VALUES (?, ?, ?, ?, ?, ?)",
                          (now(), None, "system", "legacy_orphan_backfill_failed",
                           json.dumps({"error": str(exc)}, ensure_ascii=False), ""))
        except Exception:
            pass
        applied.append(f"{_BACKFILL_MARK}conflict")


# ── 退出码：审计 detail 与 CLI 共用同一份判定（单一事实源）──────────────────────
# 为什么放在 db：审计 detail 在 db 里写，它要记的 exit_code 必须与 CLI 返回的码是同一个判定；
# 两处各抄一份必然漂移（「常量手抄副本漂移」已作为风险登记）。码值与文案仍由
# cli.EXIT_CODES_HELP 与 docs/MULTI-SWITCH-RUNBOOK.md 第 10 节对外约束，改之前先改那两处。
EXIT_OK = 0          # 该做的都做了，或压根没有候选行
EXIT_SKIPPED = 1     # 有「该处理却没处理」的行（账号仍无主 / 账号已删 / 处于 owner 作用域）
EXIT_MISSING_DB = 2  # 库文件不存在（不建空库）
EXIT_FAILED = 3      # 整批失败（异常回滚，数据一行没动）


def backfill_exit_code(result: dict) -> int:
    """单步可选回填结果的退出码；命令级取各步最严重值（3 > 2 > 1 > 0）。

    为什么 skipped_no_ref / missing_table 不算阻断（与 cli 同口径）：
      · point_ledgers 里 ref_id = '' 的历史行设计上永不动（没有可靠天然键，合并就是真丢流水）；
      · missing_table = 这张表还没有可回填的东西（新库常态），都是无事可做。
    """
    skipped = str(result.get("skipped") or "")
    if skipped == "failed":
        return EXIT_FAILED
    if skipped == "missing_db":
        return EXIT_MISSING_DB
    if skipped == "owner_scope":
        return EXIT_SKIPPED
    if _int_or(result.get("no_owner")) or _int_or(result.get("no_account")):
        return EXIT_SKIPPED
    return EXIT_OK


def owner_assign_exit_code(result: dict) -> int:
    """单个账号的 assign-owner 结果退出码：failed → 3，其余任何 skipped → 1，正常 → 0。"""
    skipped = str(result.get("skipped") or "")
    if skipped == "failed":
        return EXIT_FAILED
    if skipped == "missing_db":
        return EXIT_MISSING_DB
    return EXIT_SKIPPED if skipped else EXIT_OK


# ── 可选回填（本批）：point_ledgers（仅 ref_id != ''）与 checkin_records 的存量 0 号行 ──────────
# 与上面四张表不同：这两张表的合并会删行、有字段取舍，且 point_ledgers 直接决定切 multi 后
# 第一次记账会不会按空基准补 adjust（凭空增减），所以只在显式开关下执行，默认 dry-run 只报数。
# 设计见 docs/superpowers/specs/2026-12-25-ledger-checkin-backfill-design.md。
OPTIONAL_BACKFILL_TABLES = ("point_ledgers", "checkin_records")
_OPTIONAL_BACKFILL_AUDIT = {
    "point_ledgers": ("legacy_ledger_backfill", "legacy_ledger_backfill_failed"),
    "checkin_records": ("legacy_checkin_backfill", "legacy_checkin_backfill_failed"),
}


def _ts_norm(value) -> str:
    """时间列比较键：空格分隔与 T 分隔统一，空值当最早。"""
    return str(value or "").replace(" ", "T")


def _earlier_ts(first, second):
    """取更早的非空时间值；两边都空返回第一个（原样，不造值）。"""
    values = [value for value in (first, second) if value]
    if not values:
        return first
    return min(values, key=_ts_norm)


def _detail_richness(text) -> tuple[bool, int]:
    """detail_json 的「完整度」：能解析就给规范化后的长度，解析不了给 (False, 0)。"""
    if not text:
        return False, 0
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return False, 0
    return True, len(json.dumps(parsed, ensure_ascii=False, sort_keys=True))


def _richer_detail(owner_text, orphan_text):
    """取更完整的一份 detail_json；都解析不了就保留属主行原样（不抛错、不覆盖）。"""
    owner_ok, owner_size = _detail_richness(owner_text)
    orphan_ok, orphan_size = _detail_richness(orphan_text)
    if orphan_ok and (not owner_ok or orphan_size > owner_size):
        return orphan_text
    return owner_text


def _optional_backfill_twin(t, table: str, row, owner: int):
    """同天然键上的属主行；没有返回 None。

    天然键显式写死：point_ledgers 用 (account_id, ref_id)——写入口的 ref 形如
    signin:{账号}:{日期} / adjust:{账号}:{日期}:{记录}:{重试}，天然含账号，且写入口本来就按 ref_id 判重；
    checkin_records 用 (account_id, checkin_date)。两者都不从 DDL 反射：老库的唯一键可能含 owner_id。
    """
    if table == "point_ledgers":
        return t.execute("SELECT * FROM point_ledgers WHERE account_id = ? AND ref_id = ? AND owner_id = ? "
                         "ORDER BY id LIMIT 1",
                         (int(row["account_id"]), str(row["ref_id"] or ""), owner)).fetchone()
    return t.execute("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ? AND owner_id = ? "
                     "ORDER BY id LIMIT 1", (int(row["account_id"]), row["checkin_date"], owner)).fetchone()


def _merge_optional_ledger(t, twin, row) -> None:
    """同 (account_id, ref_id) 的两份流水合并进属主行。

    属主行是当前写路径在维护的那份：change / balance_after / reason 全保留；
    ts 取更早的非空值（同一笔的最早发生时间不该被推后），note 属主行为空才用 0 号行的。
    """
    t.execute("UPDATE point_ledgers SET ts = ?, note = ? WHERE id = ?",
              (_earlier_ts(twin["ts"], row["ts"]),
               str(twin["note"] or "") or str(row["note"] or ""), int(twin["id"])))


def _merge_optional_checkin(t, twin, row) -> None:
    """同 (account_id, checkin_date) 的两份签到记录合并进属主行。

    取舍：gained_points 属主行优先（当前写路径口径）；attempts 取较大者；
    detail_json 取更完整的一份（解析不了保留原样）；started_at / finished_at 取更早的非空值
    （表里没有 created_at 列，口径落在记录开始时间）；code / channel 属主行为空才用 0 号行补。
    """
    t.execute("UPDATE checkin_records SET attempts = ?, detail_json = ?, started_at = ?, finished_at = ?, "
              "code = ?, channel = ? WHERE id = ?",
              (max(_int_or(twin["attempts"], 1), _int_or(row["attempts"], 1)),
               _richer_detail(twin["detail_json"], row["detail_json"]),
               _earlier_ts(twin["started_at"], row["started_at"]),
               _earlier_ts(twin["finished_at"], row["finished_at"]),
               str(twin["code"] or "") or str(row["code"] or ""),
               str(twin["channel"] or "") or str(row["channel"] or ""),
               int(twin["id"])))


def _optional_backfill_result(table: str, apply: bool) -> dict:
    """结果骨架：dry-run / apply / 跳过 / 失败都返回同一套键（调用方不必按情形分支）。

    `same_batch_dup` / `same_batch_dup_ids` 是 `merged` / `merged_ids` 的**子集**：同批 0 号行内部同天然键的
    第二条及以后——它并进「本批刚被转走的那条 0 号行」（那条随后成了属主行），而不是并进库里已有的属主行。
    两种合并的处置完全不同（互并的两条其实是同一笔，数据没有丢），所以计数单列；
    `merged` 仍是两者之和，既有取值口径不变。见 docs/superpowers/specs/2026-12-26-cli-exit-and-count-design.md。
    """
    return {"table": table, "apply": bool(apply), "changed": False, "skipped": "", "error": "",
            "candidates": 0, "backfilled": 0, "merged": 0, "merged_ids": [],
            "same_batch_dup": 0, "same_batch_dup_ids": [],
            "no_account": 0, "no_account_ids": [], "no_owner": 0, "no_owner_ids": [],
            "skipped_no_ref": 0, "audit_action": _OPTIONAL_BACKFILL_AUDIT[table][0]}


def _table_present(t, table: str) -> bool:
    return t.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                     (table,)).fetchone() is not None


def _optional_backfill_rows(t, table: str, apply: bool) -> dict:
    """dry-run 与 apply 共用同一段判定：写操作全部包在 `if apply:` 里，dry-run 一行不写。

    `merged` 混了两种完全不同的合并，报表按 `same_batch_dup` 拆开（它是 merged 的子集）：
      · A 并进**库里已有的属主行**：0 号行的数值被丢弃（属主行才是当前写路径维护的那份）；
      · B **同批互并**：并进「本批刚被转走的那条 0 号行」，那条随后成了属主行——两条其实是同一笔，数据没丢。
    两种最终都落在属主名下、0 号行都会被删；拆开只是因为处置与回退口径不同，不能让读报表的人
    把 B 误读成「内容被丢掉」。判定用 `carriers`（本批已转走的载体 id），dry-run 与 apply 条件一致。
    """
    info = {"candidates": 0, "backfilled": 0, "merged": 0, "merged_ids": [],
            "same_batch_dup": 0, "same_batch_dup_ids": [],
            "no_account": 0, "no_account_ids": [], "no_owner": 0, "no_owner_ids": [],
            "skipped_no_ref": 0}
    owners = {int(item["id"]): _int_or(item["owner_id"])
              for item in t.execute("SELECT id, owner_id FROM accounts")}
    rows = t.execute(f"SELECT * FROM {table} WHERE owner_id = 0 ORDER BY id").fetchall()
    info["candidates"] = len(rows)
    carriers: dict[tuple, int] = {}   # 天然键 → 本批已被转走的 0 号行 id（后续同键行会并进它）
    for row in rows:
        row_id = int(row["id"])
        ref = str(row["ref_id"] or "") if table == "point_ledgers" else ""
        # ref_id 为空的行没有可靠天然键：两条不同时刻的同类流水会被误判成同一条，合并就是真丢流水
        if table == "point_ledgers" and not ref:
            info["skipped_no_ref"] += 1
            continue
        owner = owners.get(_int_or(row["account_id"], -1))
        if owner is None:
            info["no_account"] += 1
            info["no_account_ids"].append(row_id)
            continue
        if owner == 0:
            info["no_owner"] += 1
            info["no_owner_ids"].append(row_id)
            continue
        key = (int(row["account_id"]), ref if table == "point_ledgers" else row["checkin_date"])
        twin = _optional_backfill_twin(t, table, row, owner)
        # dry-run 里同一批 0 号行互相重复时，apply 会把后一条并进先被转走的那条（它那时已经是属主行）；
        # 这里用 carriers 复现同一效果，保证 dry-run 与 apply 的
        # backfilled / merged / same_batch_dup 三项逐条相等（契约测试锁定）。
        same_batch = key in carriers
        if twin is None and not same_batch:
            info["backfilled"] += 1
            carriers[key] = row_id
            if apply:
                t.execute(f"UPDATE {table} SET owner_id = ? WHERE id = ? AND owner_id = 0", (owner, row_id))
        else:
            info["merged"] += 1
            info["merged_ids"].append(row_id)
            if same_batch:
                info["same_batch_dup"] += 1
                info["same_batch_dup_ids"].append(row_id)
            if apply and twin is not None:
                if table == "point_ledgers":
                    _merge_optional_ledger(t, twin, row)
                else:
                    _merge_optional_checkin(t, twin, row)
                t.execute(f"DELETE FROM {table} WHERE id = ? AND owner_id = 0", (row_id,))
    return info


def run_optional_backfill(table: str, apply: bool = False) -> dict:
    """可选回填：把 point_ledgers / checkin_records 的存量 owner_id = 0 行归给账号属主。

    **默认 apply=False 即 dry-run：只报数、不改库、不写审计。** 显式 apply 才在同一个事务里
    改数据 + 写一条审计（legacy_ledger_backfill / legacy_checkin_backfill），异常整批回滚。
    跳过规则与四表回填同口径（账号已删 / 账号仍无主 / owner 作用域内整步跳过），
    point_ledgers 里 ref_id = '' 的行整类不动（没有可靠天然键）。
    幂等：候选集就是 owner_id = 0 的行，跑完能处理的都处理了，第二次进来不改数据、不写审计。
    """
    if table not in OPTIONAL_BACKFILL_TABLES:
        raise ValueError(f"不支持的可选回填表：{table}（可选：{', '.join(OPTIONAL_BACKFILL_TABLES)}）")
    out = _optional_backfill_result(table, apply)
    if _scope_active():
        # 作用域连接会给 UPDATE 补 owner 条件，可能静默改 0 行：整步跳过，离开作用域再跑
        out["skipped"] = "owner_scope"
        return out
    if _db_file_missing():
        # dry-run 与 --apply 都要判：库根本不在时谈不上「写」，更不能先建一个空库再报 missing_table
        # （那会把「库不在这里」误报成「这张表还没有」）。口径与 assign_account_owner 一致。
        out["skipped"] = "missing_db"
        return out
    if not apply:
        if not _table_present(conn(), table):
            out["skipped"] = "missing_table"
            return out
        out.update(_optional_backfill_rows(conn(), table, False))
        return out
    ok_action, fail_action = _OPTIONAL_BACKFILL_AUDIT[table]
    try:
        with tx() as t:
            if not _table_present(t, table):
                out["skipped"] = "missing_table"
                return out
            info = _optional_backfill_rows(t, table, True)
            out.update(info)
            if info["backfilled"] or info["merged"]:
                out["changed"] = True
                t.execute("INSERT INTO audit_logs (ts, user_id, username, action, detail, ip) "
                          "VALUES (?, ?, ?, ?, ?, ?)",
                          (now(), None, "system", ok_action,
                           # 纯加法：既有键名 / 取值口径一个不改，只补「同批互并」的两个点与
                           # 本步自己的退出码（多步命令的整体码取各步最严重值，见 runbook 第 10.3 节）。
                           json.dumps({"table": table, "applied": True, "auth_mode": config.AUTH_MODE,
                                       "backfilled": info["backfilled"], "merged": info["merged"],
                                       "merged_ids": info["merged_ids"],
                                       "same_batch_dup": info["same_batch_dup"],
                                       "same_batch_dup_ids": info["same_batch_dup_ids"],
                                       "exit_code": backfill_exit_code(out),
                                       "no_account": info["no_account"],
                                       "no_account_ids": info["no_account_ids"],
                                       "no_owner": info["no_owner"], "no_owner_ids": info["no_owner_ids"],
                                       "skipped_no_ref": info["skipped_no_ref"]}, ensure_ascii=False), ""))
    except (sqlite3.Error, ValueError) as exc:
        # 未知的旧唯一约束 / 脏数据形态：整批已回滚（数据一行没动），只记一条失败审计
        out = _optional_backfill_result(table, apply)
        out["skipped"] = "failed"
        out["error"] = str(exc)
        try:
            with tx() as t:
                t.execute("INSERT INTO audit_logs (ts, user_id, username, action, detail, ip) "
                          "VALUES (?, ?, ?, ?, ?, ?)",
                          (now(), None, "system", fail_action,
                           json.dumps({"table": table, "error": str(exc),
                                       "same_batch_dup": 0, "same_batch_dup_ids": [],
                                       "exit_code": EXIT_FAILED}, ensure_ascii=False), ""))
        except Exception:
            pass
    return out


# ── 账号归属批量工具（切多用户的前置步骤）──────────────────────────────────────
# 为什么需要它：回填按「行的 account_id → 账号的 owner_id」归位，账号自身 owner_id = 0 时记 no_owner
# 跳过，于是账号归属没落定之前跑回填是空转；而只改 accounts.owner_id 又不会带着子表走——owner_scope
# 按各表自己的 owner_id 过滤，用户照样看不到自己的历史。这里把「账号 + 它的全部归属行」一次改齐。
# 设计见 docs/superpowers/specs/2026-12-25-assign-owner-batch-tool-design.md。
#
# 表口径：OWNED_TABLES 里真正带 account_id 的那批（显式列出，不从 DDL 反射：
# 报告与测试都要能一眼看清口径）。accounts 自身按 id 改，不在这份名单里。
OWNED_ACCOUNT_TABLES = (
    "checkin_records", "point_ledgers", "point_expiries", "balance_snapshots", "balance_samples",
    "action_records", "cred_alerts", "lottery_records", "gateway_usage", "account_profiles",
    "qwen_task_records", "xhx_task_records", "qoder_rotations",
)
# 同库里有 owner_id、但归属不跟账号走的表：报告里要解释清楚为什么不改（别让调用方以为漏改）
OWNED_ACCOUNT_EXCLUDED = {
    "settings": "全局 / 用户级配置，行没有 account_id",
    "custom_platforms": "用户自建平台配置，行没有 account_id",
    "notifications": "按用户扇出的通知（系统广播 / 日报是每人一份），行没有 account_id",
    "tasks": "任务编排按用户归属，行没有 account_id",
    "task_runs": "任务执行记录随任务，行没有 account_id",
    "proxies": "设备级代理池，行没有 account_id",
    "backup_drill_runs": "备份演练结论台账（按备份文件名记，行没有 account_id）",
    "cred_weekly_runs": "凭据健康周报存档（按自然周记，行没有 account_id）",
    "gateway_keys": "网关 Key 的 pool_scope 存账号 id 数组，改它等于改别人的可用池（属配置决策）",
    "gateway_model_rules": "模型规则的 accounts 存账号 id 数组，同上属配置决策",
}
_ASSIGN_AUDIT_OK = "account_owner_assign"
_ASSIGN_AUDIT_FAIL = "account_owner_assign_failed"


def assign_owner_result(apply: bool = False) -> dict:
    """assign-owner 的结果骨架：dry-run / apply / 跳过都返回同一套键（调用方不必按情形分支）。"""
    return {"apply": bool(apply), "skipped": "", "error": "", "changed": False,
            "account": None, "owner": None, "tables": {}, "total_candidates": 0,
            "total_changed": 0, "already": 0, "conflicts": {},
            "excluded": dict(OWNED_ACCOUNT_EXCLUDED), "audit_action": _ASSIGN_AUDIT_OK}


def _account_brief(row) -> dict:
    return {"id": _int_or(row["id"]), "alias": str(row["alias"] or ""),
            "platform": str(row["platform"] or ""), "status": str(row["status"] or ""),
            "owner_id": _int_or(row["owner_id"])}


def find_accounts(ref) -> list[dict]:
    """按「整数 id → 别名精确 → 别名前缀」解析账号；返回候选列表（多于一个 = 前缀歧义，由调用方决定）。

    只读、不猜：解析不到返回空列表，命中多个原样返回全部候选。库文件不存在同样返回空列表
    （判断在开连接之前，不建空库）。
    """
    text = str(ref if ref is not None else "").strip()
    if not text or _db_file_missing():
        return []
    c = conn()
    try:
        tables = {row["name"] for row in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "accounts" not in tables:
            return []
        rows = c.execute("SELECT id, alias, platform, status, owner_id FROM accounts ORDER BY id").fetchall()
    except sqlite3.Error:
        return []
    if text.lstrip("-").isdigit():
        hit = [row for row in rows if _int_or(row["id"], -1) == int(text)]
        if hit:
            return [_account_brief(row) for row in hit]
    exact = [row for row in rows if str(row["alias"] or "") == text]
    if exact:
        return [_account_brief(row) for row in exact]
    return [_account_brief(row) for row in rows if str(row["alias"] or "").startswith(text)]


def _assign_bucket() -> dict:
    return {"total": 0, "candidates": 0, "changed": 0, "already": 0, "conflicts": []}


def _assign_plan(c, account_id: int, target: int) -> tuple[dict[str, dict], dict[str, list[int]]]:
    """算出「会改哪些表的哪些行」：返回逐表统计 + 待改的 id 名单（dry-run 与 apply 共用同一段判定）。"""
    plan: dict[str, dict] = {}
    moves: dict[str, list[int]] = {}
    row = c.execute("SELECT id, owner_id FROM accounts WHERE id = ?", (int(account_id),)).fetchone()
    info = _assign_bucket()
    if row is not None:
        info["total"] = 1
        if _int_or(row["owner_id"]) == int(target):
            info["already"] = 1
        else:
            info["candidates"] = 1
    plan["accounts"] = info
    tables = {item["name"] for item in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    for table in OWNED_ACCOUNT_TABLES:
        info = _assign_bucket()
        plan[table] = info
        moves[table] = []
        if table not in tables:
            continue
        columns = {item["name"] for item in c.execute(f"PRAGMA table_info({table})")}
        if "owner_id" not in columns or "account_id" not in columns:
            continue
        rows = c.execute(f"SELECT id, owner_id FROM {table} WHERE account_id = ? ORDER BY id",
                         (int(account_id),)).fetchall()
        info["total"] = len(rows)
        moving = [_int_or(item["id"]) for item in rows if _int_or(item["owner_id"]) != int(target)]
        info["already"] = len(rows) - len(moving)
        if table == "qoder_rotations" and moving:
            # 唯一键含 owner_id：目标名下已有同 (run_date, device_key) 行时改过去会撞约束，
            # 这些行留在 0 号并计入 conflicts（不拿整批事务去撞约束）
            for row_id in list(moving):
                natural = c.execute("SELECT run_date, device_key FROM qoder_rotations WHERE id = ?",
                                    (row_id,)).fetchone()
                twin = c.execute("SELECT 1 FROM qoder_rotations WHERE run_date = ? AND device_key = ? "
                                 "AND owner_id = ? LIMIT 1",
                                 (natural["run_date"], natural["device_key"], int(target))).fetchone()
                if twin is not None:
                    info["conflicts"].append(row_id)
                    moving.remove(row_id)
        info["candidates"] = len(moving)
        moves[table] = moving
    return plan, moves


def _assign_report(out: dict, plan: dict[str, dict]) -> None:
    out["tables"] = {name: {"total": info["total"], "candidates": info["candidates"],
                            "changed": info["changed"], "already": info["already"],
                            "conflicts": list(info["conflicts"])}
                     for name, info in plan.items()}
    out["total_candidates"] = sum(info["candidates"] for info in plan.values())
    out["total_changed"] = sum(info["changed"] for info in plan.values())
    out["already"] = sum(info["already"] for info in plan.values())
    out["conflicts"] = {name: list(info["conflicts"]) for name, info in plan.items() if info["conflicts"]}
    out["changed"] = bool(out["total_changed"])


def assign_account_owner(account_id: int, owner_id: int, apply: bool = False,
                         include_deleted: bool = False) -> dict:
    """把账号自身与它在全部归属表里的行一次性改到 owner_id 名下。

    **默认 apply=False 即 dry-run：只报「会改哪些表的哪些行」，不写库、不写审计、不建库文件。**
    --apply 才在同一个事务里改数据 + 写一条审计（account_owner_assign），异常整批回滚，
    只写一条 account_owner_assign_failed。

    跳过条件（不猜）：库文件不存在 / 账号不存在 / 别名前缀歧义（CLI 层）/ 账号在回收站且没带
    include_deleted / 目标用户不存在（users 表为空也算）/ 目标 owner 写 0 / 处于 owner 作用域内。
    幂等：候选集就是「owner_id != 目标」的行，第二次进来 candidates = 0，不写审计。
    """
    out = assign_owner_result(apply)
    if _scope_active():
        # 作用域连接会给 UPDATE 补 owner 条件，可能静默改 0 行：整步跳过，离开作用域再跑
        out["skipped"] = "owner_scope"
        return out
    if not Path(config.DB_PATH).exists():
        # dry-run 也不该顺手建一个空库：库不存在直接报 missing_db，由调用方提示路径
        out["skipped"] = "missing_db"
        return out
    c = conn()
    try:
        account = c.execute("SELECT id, alias, platform, status, owner_id FROM accounts WHERE id = ?",
                            (int(account_id),)).fetchone()
    except sqlite3.Error as exc:
        out["skipped"] = "failed"
        out["error"] = str(exc)
        return out
    if account is None:
        out["skipped"] = "no_account"
        out["account"] = {"id": int(account_id)}
        return out
    out["account"] = _account_brief(account)
    if str(account["status"] or "") == "deleted" and not include_deleted:
        out["skipped"] = "deleted_account"
        return out
    if _int_or(owner_id) == 0:
        out["skipped"] = "global_owner"
        return out
    try:
        user = c.execute("SELECT id, username FROM users WHERE id = ?", (int(owner_id),)).fetchone()
    except sqlite3.Error:
        user = None
    if user is None:
        out["skipped"] = "no_user"
        return out
    out["owner"] = {"id": _int_or(user["id"]), "username": str(user["username"] or "")}

    if not apply:
        plan, _moves = _assign_plan(c, int(account_id), int(owner_id))
        _assign_report(out, plan)
        return out

    try:
        with tx() as t:
            plan, moves = _assign_plan(t, int(account_id), int(owner_id))
            if plan["accounts"]["candidates"]:
                cur = t.execute("UPDATE accounts SET owner_id = ? WHERE id = ? AND owner_id != ?",
                                (int(owner_id), int(account_id), int(owner_id)))
                plan["accounts"]["changed"] = max(cur.rowcount or 0, 0)
            for table, ids in moves.items():
                if not ids:
                    continue
                marks = ", ".join("?" * len(ids))
                cur = t.execute(f"UPDATE {table} SET owner_id = ? WHERE account_id = ? AND owner_id != ? "
                                f"AND id IN ({marks})",
                                (int(owner_id), int(account_id), int(owner_id), *ids))
                plan[table]["changed"] = max(cur.rowcount or 0, 0)
            _assign_report(out, plan)
            if out["total_changed"]:
                detail = {"account_id": int(account_id), "alias": out["account"]["alias"],
                          "from_owner": out["account"]["owner_id"], "to_owner": int(owner_id),
                          "auth_mode": config.AUTH_MODE, "include_deleted": bool(include_deleted),
                          "tables": {name: info["changed"] for name, info in plan.items()},
                          "total": out["total_changed"], "already": out["already"],
                          "conflicts": out["conflicts"],
                          # 纯加法：assign-owner 只改 owner_id、从不合并也不删行，所以同批互并恒为 0；
                          # 列出来只是让读审计的一方不必按 action 分支（字段与 backfill 审计同名同义）。
                          "same_batch_dup": 0, "same_batch_dup_ids": [],
                          "exit_code": owner_assign_exit_code(out)}
                t.execute("INSERT INTO audit_logs (ts, user_id, username, action, detail, ip) "
                          "VALUES (?, ?, ?, ?, ?, ?)",
                          (now(), None, "system", _ASSIGN_AUDIT_OK,
                           json.dumps(detail, ensure_ascii=False), ""))
    except (sqlite3.Error, ValueError) as exc:
        # 未知的旧唯一约束 / 脏数据形态：整批已回滚（一行没改），只记一条失败审计，便于事后核对
        failed = assign_owner_result(apply)
        failed["account"] = out["account"]
        failed["owner"] = out["owner"]
        failed["skipped"] = "failed"
        failed["error"] = str(exc)
        try:
            with tx() as t:
                t.execute("INSERT INTO audit_logs (ts, user_id, username, action, detail, ip) "
                          "VALUES (?, ?, ?, ?, ?, ?)",
                          (now(), None, "system", _ASSIGN_AUDIT_FAIL,
                           json.dumps({"account_id": int(account_id), "to_owner": int(owner_id),
                                       "error": str(exc),
                                       "same_batch_dup": 0, "same_batch_dup_ids": [],
                                       "exit_code": EXIT_FAILED}, ensure_ascii=False), ""))
        except Exception:
            pass
        return failed
    return out


def legacy_backfill_collectable() -> dict | None:
    """只读：四张回填表里「现在就能被 migrate 收掉」的 0 号行（doctor 用，不触发迁移）。

    口径与 _backfill_owner_rows 一致：账号不存在（no_account）与账号自身仍无主（no_owner）都收不掉，
    collectable = total - no_account - no_owner。
    """
    pending = legacy_backfill_pending()
    if pending is None:
        return None
    out = dict(pending)
    out["collectable"] = max(pending["total"] - pending["no_account"] - pending["no_owner"], 0)
    return out


def optional_backfill_pending() -> dict | None:
    """只读：可选回填两表（point_ledgers 仅 ref_id != ''、checkin_records）里有多少能收掉。

    判定与 run_optional_backfill 的 dry-run 完全同口径（账号已删 / 账号仍无主 / 无天然键都收不掉），
    这里只发 SELECT：不改一行、不写审计、不触发迁移。整体读不到 accounts 时返回 None；
    库文件不存在同样返回 None（判断在开连接之前，不建空库）。

    2026-12-26 起把「能收掉」的行按写入侧的三分口径拆开（纯加法，`conflicts` 语义不变）：
      · `backfilled`：本批会被转走的行；
      · `merged_into_owner`：并进库里**已有**属主行（0 号行的内容不保留，属主行才是现行那份）；
      · `same_batch_dup`：同批同天然键的第二条及以后，并进本批先被转走的那条（彼此其实是同一笔）；
      · `conflicts`（既有）：上面两种合并的**合计** = merged_into_owner + same_batch_dup；
      · `collectable`（既有）：全部能处理的 0 号行 = backfilled + conflicts。
    三个新字段与同库真跑 run_optional_backfill 的 backfilled / merged-same_batch_dup / same_batch_dup
    逐项相等（tests/test_count_align_and_hints.py 锁定），与 preflight-multi 第五节同口径。
    """
    if _db_file_missing():
        return None
    c = conn()
    try:
        owners = {_int_or(row["id"], -1): _int_or(row["owner_id"])
                  for row in c.execute("SELECT id, owner_id FROM accounts")}
        tables = {row["name"] for row in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.Error:
        return None
    out = {"tables": {}, "candidates": 0, "collectable": 0, "conflicts": 0,
           "backfilled": 0, "merged_into_owner": 0, "same_batch_dup": 0,
           "skipped_no_ref": 0, "no_account": 0, "no_owner": 0}
    for table in OPTIONAL_BACKFILL_TABLES:
        if table not in tables:
            continue
        key = "ref_id" if table == "point_ledgers" else "checkin_date"
        columns = {row["name"] for row in c.execute(f"PRAGMA table_info({table})")}
        if "owner_id" not in columns or "account_id" not in columns or key not in columns:
            continue
        info = {"candidates": 0, "collectable": 0, "conflicts": 0,
                "backfilled": 0, "merged_into_owner": 0, "same_batch_dup": 0,
                "skipped_no_ref": 0, "no_account": 0, "no_owner": 0}
        rows = c.execute(f"SELECT id, account_id, {key} AS natural_key FROM {table} "
                         f"WHERE owner_id = 0 ORDER BY id").fetchall()
        info["candidates"] = len(rows)
        # 本批已被「转走」的天然键（对应 _optional_backfill_rows 的 carriers）：只有真会被转走的行才进这里。
        # 别把「库里已有属主行」的 0 号行也记进来：同一天然键的 twin 在只读期间不变，三条同键 + 属主行
        # 会被错记成同批互并（真跑是 0 条）。见 tests/test_count_align_and_hints.py 的形态 D。
        carriers: set[tuple] = set()
        for row in rows:
            natural = str(row["natural_key"] or "")
            if table == "point_ledgers" and not natural:
                info["skipped_no_ref"] += 1
                continue
            account_id = _int_or(row["account_id"], -1)
            owner = owners.get(account_id)
            if owner is None:
                info["no_account"] += 1
                continue
            if owner == 0:
                info["no_owner"] += 1
                continue
            info["collectable"] += 1
            twin = c.execute(f"SELECT 1 FROM {table} WHERE account_id = ? AND {key} = ? AND owner_id = ? "
                             f"LIMIT 1", (account_id, row["natural_key"], owner)).fetchone()
            # 三分口径与 run_optional_backfill 一致，判定顺序也必须同写入侧：先看「本批是否已转走同键的
            # 0 号行」（那一行随后成了属主行），再看库里本来是否就有属主行。
            # conflicts 仍是合计（既有读取方与锁定测试都按它取值），只是不再把两种合并挤成一个数。
            if (account_id, natural) in carriers:
                info["same_batch_dup"] += 1
            elif twin is not None:
                info["merged_into_owner"] += 1
            else:
                info["backfilled"] += 1
                carriers.add((account_id, natural))
            info["conflicts"] = info["merged_into_owner"] + info["same_batch_dup"]
        out["tables"][table] = info
        for name in ("candidates", "collectable", "conflicts", "backfilled", "merged_into_owner",
                     "same_batch_dup", "skipped_no_ref", "no_account", "no_owner"):
            out[name] += info[name]
    return out


def migrate() -> list[str]:
    """给已有的表补上新增的列，返回实际补了哪些列（"表.列"）。幂等，每次启动都跑。"""
    applied = []
    c = conn()
    for table, column, ddl in _MIGRATIONS:
        existing = {row["name"] for row in c.execute(f"PRAGMA table_info({table})")}
        if existing and column not in existing:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            applied.append(f"{table}.{column}")
    # P11：settings 主键从 key 改为 (owner_id, key)，multi 模式下不同用户能有同名设置。
    # single 模式 owner_id 恒为 0，(0, key) 与原来的 key 主键行为完全等价。
    settings_sql = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='settings'").fetchone()
    if settings_sql and "PRIMARY KEY (owner_id, key)" not in settings_sql["sql"]:
        with tx() as t:
            t.execute("ALTER TABLE settings RENAME TO settings_old")
            t.execute("CREATE TABLE settings (owner_id INTEGER NOT NULL DEFAULT 0, key TEXT NOT NULL, "
                      "value TEXT NOT NULL, updated_at DATETIME, PRIMARY KEY (owner_id, key))")
            t.execute("INSERT INTO settings (owner_id, key, value, updated_at) "
                      "SELECT owner_id, key, value, updated_at FROM settings_old")
            t.execute("DROP TABLE settings_old")
        applied.append("settings.composite_pk")
    # P11：custom_platforms 主键从 key 改为 (owner_id, key)，不同用户可以使用同名平台。
    custom_sql = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='custom_platforms'").fetchone()
    if custom_sql and "PRIMARY KEY (owner_id, key)" not in custom_sql["sql"]:
        with tx() as t:
            t.execute("ALTER TABLE custom_platforms RENAME TO custom_platforms_old")
            t.execute("CREATE TABLE custom_platforms (owner_id INTEGER NOT NULL DEFAULT 0, key TEXT NOT NULL, "
                      "name TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', fields TEXT NOT NULL DEFAULT '[]', "
                      "template TEXT NOT NULL DEFAULT '{}', created_at DATETIME, updated_at DATETIME, "
                      "PRIMARY KEY (owner_id, key))")
            t.execute("INSERT INTO custom_platforms (owner_id, key, name, note, fields, template, created_at, updated_at) "
                      "SELECT owner_id, key, name, note, fields, template, created_at, updated_at FROM custom_platforms_old")
            t.execute("DROP TABLE custom_platforms_old")
        applied.append("custom_platforms.composite_pk")
    # 逐包「平台奖励积分」允许同一时刻到期、相同分数的多个包各记一条：旧的 (account_id, expire_at, points)
    # 唯一约束会吞掉同秒同分的第二个包，这里重建成没有该约束的表（保留 id / owner_id / 通知状态，数据不丢）
    exp_sql = c.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'point_expiries'").fetchone()
    if exp_sql and "UNIQUE (account_id, expire_at, points)" in (exp_sql["sql"] or ""):
        with tx() as t:
            t.execute("ALTER TABLE point_expiries RENAME TO point_expiries_old")
            t.execute("CREATE TABLE point_expiries ("
                      "id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL REFERENCES accounts(id), "
                      "points INTEGER NOT NULL, expire_at DATE NOT NULL, "
                      "notified_flags TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'pending', "
                      "source TEXT NOT NULL DEFAULT 'reported', ref_id TEXT NOT NULL DEFAULT '', "
                      "label TEXT NOT NULL DEFAULT '', owner_id INTEGER NOT NULL DEFAULT 0)")
            t.execute("INSERT INTO point_expiries (id, account_id, points, expire_at, notified_flags, status, "
                      "source, ref_id, label, owner_id) SELECT id, account_id, points, expire_at, notified_flags, "
                      "status, COALESCE(source, 'reported'), COALESCE(ref_id, ''), COALESCE(label, ''), "
                      "COALESCE(owner_id, 0) FROM point_expiries_old")
            t.execute("DROP TABLE point_expiries_old")
        applied.append("point_expiries.drop_unique")
    # 归属语义修正：qoder_rotations 是按 owner 隔离的表（在 OWNED_TABLES 内，initialize() 会回填归属），
    # 唯一键却一直是 UNIQUE(run_date, device_key)——设备全局口径。两个口径自相矛盾：multi 模式下
    # 两个用户同一天同一台设备各写一条轮换记录，第二条直接 IntegrityError（写不进去，轮换状态丢失）。
    # 这里把唯一键改成 UNIQUE(run_date, device_key, owner_id)：每用户每设备每天一条，与隔离口径一致。
    # 老库重建表（rename → recreate → copy），保留 id / owner_id / 结果与消息，数据不丢；
    # 幂等判定看库里现有 DDL 是否已经带 owner_id。
    qoder_sql = c.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'qoder_rotations'").fetchone()
    if qoder_sql and "UNIQUE (run_date, device_key, owner_id)" not in (qoder_sql["sql"] or ""):
        with tx() as t:
            t.execute("ALTER TABLE qoder_rotations RENAME TO qoder_rotations_old")
            t.execute("CREATE TABLE qoder_rotations ("
                      "id INTEGER PRIMARY KEY AUTOINCREMENT, run_date DATE NOT NULL, "
                      "device_key TEXT NOT NULL DEFAULT 'default', "
                      "account_id INTEGER NOT NULL REFERENCES accounts(id), "
                      "status TEXT NOT NULL DEFAULT 'scheduled', result TEXT NOT NULL DEFAULT '', "
                      "code TEXT NOT NULL DEFAULT '', message TEXT NOT NULL DEFAULT '', "
                      "attempts INTEGER NOT NULL DEFAULT 1, created_at DATETIME, updated_at DATETIME, "
                      "owner_id INTEGER NOT NULL DEFAULT 0, UNIQUE (run_date, device_key, owner_id))")
            t.execute("INSERT INTO qoder_rotations (id, run_date, device_key, account_id, status, result, code, "
                      "message, attempts, created_at, updated_at, owner_id) "
                      "SELECT id, run_date, device_key, account_id, status, COALESCE(result, ''), "
                      "COALESCE(code, ''), COALESCE(message, ''), COALESCE(attempts, 1), created_at, updated_at, "
                      "COALESCE(owner_id, 0) FROM qoder_rotations_old")
            t.execute("DROP TABLE qoder_rotations_old")
        applied.append("qoder_rotations.unique_with_owner")
    # 索引放在补列之后建：老库的 notifications 表一开始没有 dedup_key 列
    tables = {row["name"] for row in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    # 归属语义修正：lotteries 是全平台共享的抽奖活动配置（seed 启动建 owner=0 行），
    # 此前误放进 OWNED_TABLES 按 owner 隔离，普通用户看不到平台抽奖配置、用户间互相隔离。
    # 移出 OWNED_TABLES 后，把历史 owner≠0 的行统一为 0（全局口径），保留用户已配的抽奖活动不丢。
    if "lotteries" in tables and c.execute(
        "SELECT COUNT(*) FROM lotteries WHERE owner_id != 0").fetchone()[0]:
        with tx() as t:
            t.execute("UPDATE lotteries SET owner_id = 0 WHERE owner_id != 0")
        applied.append("lotteries.owner_global")
    # 遗留归属收口：multi 下 owner_id = 0 的 gateway_keys 既没有属主也没有出路——面板看不出归属缺失
    # （keys.public() 不带 owner 字段），网关入口 server._owner_of() 一律 403 missing_owner，用户重试
    # 也永远好不了；而 owner_id = 0 本身不带任何属主线索（表里没有 created_by / 账号外键，导出也不带 owner）。
    # 口径：归给「id 最小的启用管理员」——与 initialize() 把老数据回填给第一位管理员的既有口径同构，
    # 这些 Key 立刻恢复可用，管理员能在面板看到并接管。只改 owner_id：不碰 key_hash、不删行。
    # 幂等：迁移后该表 owner_id = 0 归零，下次进来直接 no-op。
    # 可回退：同一事务里写一条 audit_logs（detail 带被迁移的 id 列表与目标 owner），
    # 回退即 UPDATE gateway_keys SET owner_id = 0 WHERE id IN (detail.ids)。
    # 跳过条件：single 模式（0 是唯一合法归属）、库里没有启用管理员（不能把无主 Key 塞给普通用户）、
    # 以及调用时正处于 owner 作用域内（tx() 的连接代理会给 UPDATE 补 owner 条件，可能静默改 0 行）。
    if ("users" in tables and "gateway_keys" in tables and config.AUTH_MODE == "multi"
            and not _scope_active()):
        admin = c.execute("SELECT id, username FROM users WHERE role = 'admin' AND disabled = 0 "
                          "ORDER BY id LIMIT 1").fetchone()
        orphan_ids = [int(row["id"]) for row in
                      c.execute("SELECT id FROM gateway_keys WHERE owner_id = 0 ORDER BY id")]
        if admin and orphan_ids:
            target = int(admin["id"])
            with tx() as t:
                t.execute("UPDATE gateway_keys SET owner_id = ? WHERE owner_id = 0", (target,))
                t.execute("INSERT INTO audit_logs (ts, user_id, username, action, detail, ip) "
                          "VALUES (?, ?, ?, ?, ?, ?)",
                          (now(), target, str(admin["username"] or ""), "gateway_keys_owner_adopt_admin",
                           json.dumps({"to_owner": target, "ids": orphan_ids, "count": len(orphan_ids)}), ""))
            applied.append(f"gateway_keys.owner_adopt_admin:{len(orphan_ids)}")
    # 存量无主行回填：按账号属主收掉四张表的历史 owner_id = 0 行（细节见 _run_legacy_owner_backfill）。
    # 注意：本模块自定义了 all()（通用查询），表存在性判断必须用集合比较，写成内置 all(...) 会 TypeError。
    if set(_BACKFILL_TABLES) <= tables:
        _run_legacy_owner_backfill(applied)
    if "notifications" in tables:
        c.execute("CREATE INDEX IF NOT EXISTS ix_notifications_dedup ON notifications(dedup_key)")
    if "balance_snapshots" in tables:
        c.execute("CREATE INDEX IF NOT EXISTS ix_balance_snapshots_day ON balance_snapshots(day)")
    if "balance_samples" in tables:
        c.execute("CREATE INDEX IF NOT EXISTS ix_balance_samples_acc_ts ON balance_samples(account_id, ts)")
    if "point_expiries" in tables:
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS ix_point_expiries_ref ON point_expiries(account_id, ref_id) "
                  "WHERE ref_id != ''")
    if "qoder_rotations" in tables:
        # 重建表会把老索引一起丢掉（索引跟着被重命名的那张表走，DROP 时删掉），这里补回来
        c.execute("CREATE INDEX IF NOT EXISTS ix_qoder_rotations_date ON qoder_rotations(run_date)")
    return applied


def reset_data() -> None:
    """清空全部业务表（测试用），表结构保留。

    防误用：默认数据目录（backend/data，也就是真实账号库）上禁止调用——忘了设 AICTRL_DATA_DIR
    就在真实目录里跑测试/脚本，会把用户账号清空。真要在本机演示库上清空，先显式设
    AICTRL_ALLOW_DATA_RESET=1。
    """
    default_dir = (config.BASE_DIR / "data").resolve()
    default_db = default_dir / "aicontrol.db"
    try:
        target = config.DATA_DIR.resolve()
    except OSError:
        target = default_dir
    # 连接实际用的是 config.DB_PATH（db.conn）；测试若只 monkeypatch 了 DATA_DIR 到临时目录、
    # DB_PATH 却仍指向默认库，单看 DATA_DIR 会误放行，所以两处都必须拦截。
    try:
        db_target = Path(config.DB_PATH).resolve()
    except OSError:
        db_target = default_db
    if (target == default_dir or db_target == default_db) and os.getenv("AICTRL_ALLOW_DATA_RESET") != "1":
        raise RuntimeError(
            "拒绝清空默认数据目录（真实账号库）：reset_data() 只用于测试，请先设 AICTRL_DATA_DIR 指向临时目录；"
            "config.DB_PATH 指向默认库同样拒绝，确实要清空演示库请显式设 AICTRL_ALLOW_DATA_RESET=1")
    with tx() as c:
        for table in TABLES:
            c.execute(f"DELETE FROM {table}")
    # 自增计数只归零 users：AUTOINCREMENT 的计数存在 sqlite_sequence 里，只 DELETE 行它不会清，反复跑下来
    # users.id 一路累积（test_multiuser 里写死的「删 9999 → 404」会撞上「不能删除自己」）。users 没有任何按 id
    # 建立的进程内状态，清库后从 1 重新编号是安全的。
    # 别的表不归零：任务 / 账号的 id 被进程内按 id 记的锁（task_service._task_locks、runner.account_lock）和
    # 文件锁（DATA_DIR/.task-<id>.lock）记着，而上一个用例收尾时后台线程可能还在跑（调度器的补跑 / 定时作业、
    # 流式执行线程）。id 一旦被新用例复用，新任务一启动就撞上旧线程握着的锁，散成一片 TaskBusy。
    # 这句是清库自身的维护语句，直接走原连接，不经 owner 作用域改写。
    # sqlite_sequence 在建出第一张 AUTOINCREMENT 表时才有，库还没建表就不动它。
    raw = conn()
    has_sequence = raw.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'").fetchone()
    if has_sequence:
        raw.execute("DELETE FROM sqlite_sequence WHERE name = 'users'")


# 原生 INSERT 的 write_owner 注入（条目：write_owner 对原生 SQL 是空操作）。
# db_scope.rewrite 只在 _owner_var 非 None 时激活——管理员「读全部」的作用域是 owner_scope(None, write_owner=管理员)，
# 整条重写链路不激活，于是原生 INSERT 落到表默认值 owner_id=0：调用方以为指定了归属，其实没生效，
# 而 multi 下 owner=0 的行不归任何用户：普通用户按自己的 owner 过滤读不到，只有管理员（读全部）看得到。
# 这里在写入口补上这一处，只补 INSERT；读/改/删仍是管理员全量口径。
# 语句头：INSERT [OR XXX] INTO <table> 之后剩下的部分（列清单 + VALUES ...）
_INSERT_HEAD = re.compile(r"^INSERT\s+(?:OR\s+\w+\s+)?INTO\s+(?P<table>[A-Za-z_]\w*)\s*(?P<rest>.*)$",
                          re.I | re.S)
# 单行 VALUES 形态：<列清单> VALUES <值清单> <尾巴>
_INSERT_BODY = re.compile(r"^\((?P<cols>[^()]*)\)\s*VALUES\s*\((?P<values>[^()]*)\)(?P<tail>.*)$",
                          re.I | re.S)


def _write_owner_insert(sql: str, params: tuple) -> tuple[str, tuple]:
    """显式 write_owner 时给原生单行 INSERT 补 owner_id 列；不适用就原样返回。

    改动的边界（与 owner_scope 的 docstring 一致）：
    - 只认 multi 模式 + owner=None（管理员读全部）+ write_owner 显式给出（含显式 0）；其余交给 db_scope 既有路径。
    - 语句自己列了 owner_id（全局设置 / 全局自定义平台 / 显式归属）一律不动。
    - 受管辖的表 + 解析不了的 INSERT 形态（多行 VALUES / VALUES 之后还有占位符 / 函数调用等）一律 ValueError：
      宁可让写路径报错，也不能又是一次「以为指定了归属、其实落到 0」的静默失效。
    """
    if config.AUTH_MODE != "multi" or _owner_var.get() is not None:
        return sql, params
    owner = _write_owner_var.get()
    if owner is None:
        return sql, params                        # 没声明写入归属：不接管（保持表默认值 0）
    head = _INSERT_HEAD.match(sql)
    if not head or head.group("table").lower() not in OWNED_TABLES:
        return sql, params                        # 不是 INSERT，或不受管辖的表
    body = _INSERT_BODY.match(head.group("rest").strip())
    if not body:
        raise ValueError(f"owner 作用域下无法确定归属的 INSERT（只支持单行 VALUES 写法）：{head.group('table')}")
    if "owner_id" in [c.strip().lower() for c in body.group("cols").split(",")]:
        return sql, params                        # 语句自己写了归属，不覆盖
    from .db_scope import _strip_literals
    tail = body.group("tail")
    if tail.lstrip().startswith(","):
        raise ValueError("owner 作用域下不支持多行 VALUES 的 INSERT")
    if "?" in _strip_literals(tail):
        raise ValueError("owner 作用域下不支持 VALUES 之后还有占位符的 INSERT")
    # 保留原前缀（含 INSERT OR REPLACE / OR IGNORE）：只往列清单里补 owner_id
    prefix = sql[:head.start("table")]
    new_sql = (f"{prefix}{head.group('table')} ({body.group('cols')}, owner_id) "
               f"VALUES ({body.group('values')}, ?){tail}")
    return new_sql, tuple(params) + (owner,)


def _scope_sql(sql: str, params: tuple) -> tuple[str, tuple]:
    """所有写入口（db.execute / tx() 代理）的统一入口：先补 write_owner，再交给 db_scope 重写。"""
    sql, params = _write_owner_insert(sql, params)
    from .db_scope import rewrite
    return rewrite(sql, params)


class _ScopedConnection:
    """tx() 里 yield 的连接代理：multi 模式下所有 execute 都经过 owner 重写。

    single 模式或没有 owner 作用域时完全透明，直接转发给原连接。
    """

    def __init__(self, conn):
        object.__setattr__(self, "_conn", conn)

    def execute(self, sql, params=()):
        sql, params = _scope_sql(sql, tuple(params))
        return self._conn.execute(sql, params)

    def executemany(self, sql, seq):
        out = []
        for params in seq:
            s, p = _scope_sql(sql, tuple(params))
            out.append((s, p))
        for s, p in out:
            self._conn.execute(s, p)
        return self

    def __getattr__(self, name):
        return getattr(self._conn, name)


@contextmanager
def tx():
    """写事务：BEGIN IMMEDIATE 立刻拿写锁（等待由 busy timeout 处理），异常回滚。不可嵌套。"""
    c = conn()
    c.execute("BEGIN IMMEDIATE")
    try:
        yield _ScopedConnection(c)
    except BaseException:
        c.rollback()
        raise
    c.commit()


@contextmanager
def read_tx():
    """只读快照事务：BEGIN（DEFERRED）之后所有 SELECT 都来自同一时刻的库，结束时回滚收尾。

    备份要在一份快照里把十几张表读完：不加这个，边写边读（签到线程正在写 point_ledgers）会拼出
    互相矛盾的一包数据（父表有、子表缺，或行数与 manifest 对不上）。只读，绝不提交。
    """
    c = conn()
    started = not c.in_transaction
    if started:
        c.execute("BEGIN")
    try:
        yield c
    finally:
        if started:
            try:
                c.rollback()
            except sqlite3.ProgrammingError:      # 连接已关闭 / 事务已被别处结束
                pass


def _exec(sql: str, params: tuple):
    sql, params = _scope_sql(sql, params)
    return conn().execute(sql, params)


def execute(sql: str, params: tuple = ()):
    """通用执行（走 owner 重写）。供绕开 all/one 的直连调用改用，避免 multi 模式漏隔离。"""
    return _exec(sql, params)


def all(sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    return _exec(sql, params).fetchall()


def one(sql: str, params: tuple = ()) -> sqlite3.Row | None:
    return _exec(sql, params).fetchone()


def scalar(sql: str, params: tuple = ()):
    row = one(sql, params)
    return row[0] if row else None


def insert(table: str, data: dict) -> int:
    owner = write_owner()
    if config.AUTH_MODE == "multi" and owner is not None and table in OWNED_TABLES and "owner_id" not in data:
        data = {**data, "owner_id": owner}
    cols = ", ".join(data)
    marks = ", ".join("?" * len(data))
    cur = _exec(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(data.values()))
    return int(cur.lastrowid)


def update(table: str, row_id: int, data: dict) -> None:
    sets = ", ".join(f"{k} = ?" for k in data)
    sql = f"UPDATE {table} SET {sets} WHERE id = ?"
    params = (*data.values(), row_id)
    # owner 条件由 db_scope.rewrite 在作用域内统一补，这里不再重复拼一个 owner_id = ?
    _exec(sql, params)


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
