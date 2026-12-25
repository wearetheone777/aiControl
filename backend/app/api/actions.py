"""动作目录、成长中心设置、按账号执行动作的接口。

按账号执行走和任务同一个入口（runner.run_action），所以每日幂等、写请求额度、只查不做这些规则在这里同样生效；
面板上"执行"一个只查不做的子项会被拒绝。
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from contextlib import contextmanager

from .. import config, db
from ..adapters.base import GROWTH_ITEMS
from ..serialize import action_record as action_record_json
from ..services import action_preview, checkin_service as cs, growth_policy, runner
from ..web import ApiError, endpoint, path_int, query_limit, query_offset, redact_payload

# 同账号同动作的短时重复提交去重。面板连点 / 网络重发两次相同请求时只执行一次，
# 避免 force=True 绕过当天终态造成重复执行与重复记账（探针：连点两次 growth 出现两条流水）。
# 幂等记录落在 SQLite（action_idempotency 表）：面板重启、多进程 / 多 worker 共用同一份数据目录时
# 同一个 request_id 也只执行一次。写事务走 db.tx() 的 BEGIN IMMEDIATE，跨进程原子占位。
_RAPID_TTL = 3.0
_REQUEST_ID_TTL = 300.0
_RUNNING_LEASE = 120.0     # running 占位租约：持有进程崩溃后，等待者过了租约可接管
_POLL_INTERVAL = 0.05
_table_lock = threading.Lock()
_table_ready_for: str | None = None

_IDEM_DDL = """
CREATE TABLE IF NOT EXISTS action_idempotency (
    owner_id INTEGER NOT NULL DEFAULT 0,
    scope TEXT NOT NULL,
    idem_key TEXT NOT NULL,
    status TEXT NOT NULL,
    result_json TEXT NOT NULL DEFAULT '',
    expires_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (owner_id, scope, idem_key)
)
"""


def _now() -> float:
    return time.time()


@contextmanager
def _idem_tx():
    """幂等表专用写事务：直接用 db.conn() 开 BEGIN IMMEDIATE（和 db.tx 同一个串行化口径）。

    action_idempotency 不在 db.OWNED_TABLES 里（本批不改 db.py），不能走 db.tx() 的 owner SQL 重写；
    表的主键自带 owner_id，下面每条 SQL 都显式带 owner_id 条件，multi 模式下同样按用户隔离。
    """
    c = db.conn()
    c.execute("BEGIN IMMEDIATE")
    try:
        yield c
    except BaseException:
        c.rollback()
        raise
    c.commit()


def _ensure_idem_table() -> None:
    """惰性建幂等表（按当前 DB 路径缓存；老库首次用就自动补上，不让用户手工迁移）。"""
    global _table_ready_for
    target = str(config.DB_PATH)
    if _table_ready_for == target:
        return
    with _table_lock:
        if _table_ready_for == target:
            return
        db.conn().execute(_IDEM_DDL)
        _table_ready_for = target


def _owner_key() -> int:
    """幂等记录的归属：multi 模式按当前写入 owner（管理员回落到自己的 owner），single 恒为 0。"""
    owner = db.current_write_owner()
    if owner is None:
        owner = db.current_owner()
    return int(owner or 0)


def _idem_key(key: tuple) -> str:
    payload = json.dumps(list(key[1:]), sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _claim(owner_id: int, scope: str, idem_key: str, ttl: float, cache: bool):
    """在一个写事务里占位：命中已完成结果返回 ("hit", result)；别人正在跑 ("wait", None)；自己当 leader ("leader", None)。"""
    now = _now()
    with _idem_tx() as c:
        c.execute("DELETE FROM action_idempotency WHERE owner_id = ? AND scope = ? AND idem_key = ? AND expires_at <= ?",
                  (owner_id, scope, idem_key, now))
        row = c.execute("SELECT status, result_json FROM action_idempotency "
                        "WHERE owner_id = ? AND scope = ? AND idem_key = ?",
                        (owner_id, scope, idem_key)).fetchone()
        if row is not None:
            if row["status"] == "done":
                try:
                    return "hit", json.loads(row["result_json"])
                except ValueError:
                    c.execute("DELETE FROM action_idempotency WHERE owner_id = ? AND scope = ? AND idem_key = ?",
                              (owner_id, scope, idem_key))
            else:
                return "wait", None
        c.execute("INSERT INTO action_idempotency (owner_id, scope, idem_key, status, result_json, expires_at, updated_at) "
                  "VALUES (?, ?, ?, 'running', '', ?, ?)",
                  (owner_id, scope, idem_key, now + max(ttl, _RUNNING_LEASE), now))
        return "leader", None


def _finish(owner_id: int, scope: str, idem_key: str, result, ttl: float, cache: bool) -> None:
    now = _now()
    # cache=False：结果记录立即过期——新请求（_claim 先删过期行）会重新执行，保持"只合并并发请求"的旧契约；
    # 正在轮询等待的并发请求直接读 done 行拿结果（不看过期时间），所以交接不会丢。
    expires_at = now + ttl if cache else now
    with _idem_tx() as c:
        c.execute("UPDATE action_idempotency SET status = 'done', result_json = ?, expires_at = ?, updated_at = ? "
                  "WHERE owner_id = ? AND scope = ? AND idem_key = ?",
                  (json.dumps(result, ensure_ascii=False), expires_at, now, owner_id, scope, idem_key))


def _abandon(owner_id: int, scope: str, idem_key: str) -> None:
    with _idem_tx() as c:
        c.execute("DELETE FROM action_idempotency WHERE owner_id = ? AND scope = ? AND idem_key = ? AND status = 'running'",
                  (owner_id, scope, idem_key))


def _poll_result(owner_id: int, scope: str, idem_key: str):
    """等待者轮询：只读当前行，不看 expires_at（cache=False 的 done 行接手即过期，但仍要给等待者结果）。"""
    row = db.conn().execute(
        "SELECT status, result_json FROM action_idempotency WHERE owner_id = ? AND scope = ? AND idem_key = ?",
        (owner_id, scope, idem_key)).fetchone()
    if row is None:
        return "gone", None
    if row["status"] == "done":
        try:
            return "hit", json.loads(row["result_json"])
        except ValueError:
            return "gone", None
    return "wait", None


def _run_deduped(key: tuple, ttl: float, fn, cache: bool = True):
    """串行化同一 key 的执行（跨线程、跨进程）：已完成的直接复用（第二返回值 True）。

    持有者执行完成后把脱敏后的响应落进 action_idempotency；其他线程 / 进程轮询等待并复用同一结果；
    持有者抛异常立即删掉占位，等待者可以接管。TTL 到期后同一个 key 允许再次执行。
    cache=False 时不长期缓存已完成结果：只留 0.5 秒交接窗口给并发等待者，顺序重复提交仍按既有契约再走一遍。
    """
    _ensure_idem_table()
    owner_id = _owner_key()
    scope = str(key[0])
    idem_key = _idem_key(key)
    while True:
        state, payload = _claim(owner_id, scope, idem_key, ttl, cache)
        if state == "hit":
            return payload, True
        if state == "leader":
            break
        while True:                    # 别的线程 / 进程正在执行：轮询等它落结果
            time.sleep(_POLL_INTERVAL)
            pstate, ppayload = _poll_result(owner_id, scope, idem_key)
            if pstate == "hit":
                return ppayload, True
            if pstate == "gone":       # 持有者抛异常清掉了占位：回到 claim 重新抢占
                break
    try:
        result = fn()
    except BaseException:
        try:
            _abandon(owner_id, scope, idem_key)
        except Exception:
            pass
        raise
    try:
        _finish(owner_id, scope, idem_key, result, ttl, cache)
    except Exception:
        try:                       # 落库失败不把已经执行成功的动作变成 500；清掉占位免得等待者干等
            _abandon(owner_id, scope, idem_key)
        except Exception:
            pass
    return result, False


def clear_idempotency() -> None:
    """清空持久化幂等记录（测试 / 数据重置时调用）；表还没建过就安静跳过。"""
    try:
        tables = {row["name"] for row in db.conn().execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
        if "action_idempotency" not in tables:
            return
        with _idem_tx() as c:
            c.execute("DELETE FROM action_idempotency")
    except Exception:
        pass


def _execute(account_id: int, action: str, opts: dict) -> list:
    """执行入口（单独一层，测试可只替换这里而不影响后台调度线程里的 runner）。"""
    return runner.run_action(account_id, action, opts, force=True)


def _request_id(body: dict) -> str:
    """可选幂等键：同一 request_id 的重复提交只执行一次并复用首次结果。"""
    raw = body.get("request_id")
    if raw is None:
        return ""
    if not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > 80:
        raise ApiError(422, "request_id 必须是 1–80 个字符的字符串")
    return raw.strip()

_INACTIVE = {"expired": "登录态已失效：先更新凭据或点「测试」，再执行",
             "restricted": "账号受限：先到 WorkBuddy 客户端里确认账号状态",
             "disabled": "账号已停用：先在账号详情里启用"}


@endpoint("/api/actions")
def catalog(request, body: dict):
    """动作目录 + 成长中心设置。任务编辑器和成长中心设置页据此渲染。"""
    return runner.catalog()


@endpoint("/api/actions/growth", methods=("PUT",))
def save_growth(request, body: dict):
    """保存成长中心的逐项开关和每日写请求上限。"""
    try:
        return growth_policy.update(body)
    except ValueError as e:
        raise ApiError(422, str(e))


@endpoint("/api/accounts/{account_id}/actions")
def account_actions(request, body: dict):
    """一个账号最近的动作记录（不含签到，签到在 /api/checkins）。"""
    account_id = path_int(request, "account_id")
    if not cs.get_account(account_id):
        raise ApiError(404, "账号不存在")
    limit = query_limit(request, 200, 500)
    offset = query_offset(request)
    rows = db.all("SELECT * FROM action_records WHERE account_id = ? ORDER BY checkin_date DESC, id DESC "
                  "LIMIT ? OFFSET ?", (account_id, limit, offset))
    # 出口兜底脱敏：历史脏库 / 备份还原的动作明细里可能夹带 cookie / token 等字段，回前端前按敏感键抹掉。
    return [redact_payload(action_record_json(r)) for r in rows]


@endpoint("/api/accounts/{account_id}/actions/run", methods=("POST",))
def run_account_action(request, body: dict):
    """给一个账号立即执行一个动作。

    成长中心可以带 {"items": [子项], "mode": "inspect" | "auto"}：inspect 一律只查；
    auto 只对设置里本来就是"自动执行"的子项有效，其余的拒绝。
    """
    account_id = path_int(request, "account_id")
    a = cs.get_account(account_id)
    if not a:
        raise ApiError(404, "账号不存在")
    action = body.get("action")
    if action not in runner.ACCOUNT_ACTIONS:
        raise ApiError(422, f"action 必须是：{' / '.join(runner.ACCOUNT_ACTIONS)}")
    if a["status"] != "active":
        raise ApiError(409, _INACTIVE.get(a["status"], "账号未启用"))
    opts = {}
    if action == "growth":
        try:
            opts["items"] = growth_policy.request_modes(body.get("items") or [*GROWTH_ITEMS], body.get("mode", "policy"))
        except ValueError as e:
            raise ApiError(422, str(e))
        if not opts["items"]:
            raise ApiError(422, "这些成长中心子项都已关闭")
    try:
        dry_run = action_preview.parse_dry_run(body)
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    if dry_run:
        return action_preview.preview_account_action(a, action, opts)
    rid = _request_id(body)
    if rid:
        key = ("request_id", rid, account_id, action)
        ttl = _REQUEST_ID_TTL
    else:
        digest = hashlib.sha256(json.dumps(opts, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()[:16]
        key = ("rapid", account_id, str(a["created_at"] or ""), action, digest)
        ttl = _RAPID_TTL

    def execute():
        results = _execute(account_id, action, opts)
        done = sum(1 for r in results if r["result"] in runner.DONE_RESULTS)
        action_preview.audit_run(request, f"确认执行「{runner.ACTION_NAMES[action]}」：账号 #{account_id}，"
                                          f"{done}/{len(results)} 项了结")
        return {"ok": done == len(results), "message": f"执行完成：{done}/{len(results)} 项了结",
                "data": redact_payload(results)}

    result, reused = _run_deduped(key, ttl, execute, cache=bool(rid or opts))
    return ({**result, "idempotent": True} if reused else result)
