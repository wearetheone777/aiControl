"""动作目录、成长中心设置、按账号执行动作的接口。

按账号执行走和任务同一个入口（runner.run_action），所以每日幂等、写请求额度、只查不做这些规则在这里同样生效；
面板上"执行"一个只查不做的子项会被拒绝。
"""
from __future__ import annotations

import hashlib
import json
import threading
import time

from .. import db
from ..adapters.base import GROWTH_ITEMS
from ..serialize import action_record as action_record_json
from ..services import action_preview, checkin_service as cs, growth_policy, runner
from ..web import ApiError, endpoint, path_int, query_limit, query_offset, redact_payload

# 同账号同动作的短时重复提交去重（进程内，TTL 秒）。面板连点 / 网络重发两次相同请求时只执行一次，
# 避免 force=True 绕过当天终态造成重复执行与重复记账（探针：连点两次 growth 出现两条流水）。
_RAPID_TTL = 3.0
_REQUEST_ID_TTL = 300.0
_MAX_IDEM_ENTRIES = 512
_idem_lock = threading.Lock()
_idem_results: dict = {}          # key -> (expires_at, response_dict)
_idem_inflight: dict = {}         # key -> threading.Event


def _run_deduped(key: tuple, ttl: float, fn, cache: bool = True):
    """串行化同一 key 的执行：缓存的直接返回（第二返回值 True）；并发等待者等第一个完成再取结果。

    cache=False 时不缓存已完成的结果（只合并并发请求）：无参数的单次动作（claim / checkin / probe…）
    重复点两次是按既有契约再走一遍（attempts 递增、审计两条），但同一时刻并发提交只执行一次。
    """
    deadline = time.monotonic() + 30.0
    while True:
        with _idem_lock:
            hit = _idem_results.get(key)
            if hit and hit[0] > time.monotonic():
                return hit[1], True
            event = _idem_inflight.get(key)
            if event is None:
                event = threading.Event()
                _idem_inflight[key] = event
                leader = True
            else:
                leader = False
        if leader:
            try:
                result = fn()
            except BaseException:
                with _idem_lock:
                    _idem_inflight.pop(key, None)
                event.set()
                raise
            with _idem_lock:
                if cache:
                    _idem_results[key] = (time.monotonic() + ttl, result)
                    if len(_idem_results) > _MAX_IDEM_ENTRIES:
                        now = time.monotonic()
                        for stale in [k for k, v in _idem_results.items() if v[0] <= now][:128]:
                            _idem_results.pop(stale, None)
                        while len(_idem_results) > _MAX_IDEM_ENTRIES:
                            _idem_results.pop(next(iter(_idem_results)))
                _idem_inflight.pop(key, None)
            event.set()
            return result, False
        event.wait(max(0.0, deadline - time.monotonic()))


def clear_idempotency() -> None:
    """清空进程内幂等缓存（测试 / 数据重置时调用）。"""
    with _idem_lock:
        _idem_results.clear()
        _idem_inflight.clear()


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
