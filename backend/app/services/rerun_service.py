"""面板一键补跑：手动重跑的准入、执行、幂等与落账。

三件事，全在这里收口（不碰自动策略）：

1. 准入：能不能重跑只看 rerun_policy（终态失败 / 待完成条件 / 已成功一律拒，并给出原因）。
2. 幂等：同一目标（签到记录 id / 任务 id）在「已发起未结束」窗口内重复调用返回同一结果，不重复执行。
   执行中的重复点击回一条 status=deduped 的「正在执行」；刚结束（DONE_WINDOW_SECONDS 内）的重复点击
   回上一次的结果——面板连点两下不会发两次请求、也不会把尝试次数刷成两次。
3. 落账：签到这一次尝试除了 checkin_service 自己追加的 detail.attempts_log，再补一条
   detail.rerun_log（谁点的、什么时候、令牌、结果码）；任务则是新增一条 kind=rerun 的运行记录，
   日志最前面标一行 [RERUN]。

只写一次：本模块不新增表、不改表结构；重跑写的就是原来那张签到记录 / 那次运行记录。
"""
from __future__ import annotations

import json
import threading
import time
import uuid

from .. import db
from . import checkin_board, checkin_retry, checkin_service as cs, rerun_policy, runlog
from .rerun_policy import failure_layer  # noqa: F401 - 对外出口，测试与调用方从这里取同一份分层口径

#: 完成后这么久之内重复点击仍返回同一结果（防连点）。窗口按目标独立计算，互不影响
DONE_WINDOW_SECONDS = 60
#: 一次批量最多多少个目标（与批量签到同一量级；再大就该拆成几个定时任务）
MAX_BATCH = 50
#: task_runs.kind：与 schedule（定时 / 手动立即运行）/ retry（自动补跑）区分，面板与日志一眼看得出是手动补跑
RERUN_KIND = "rerun"
#: 签到记录 detail 里的补跑账；只留最近几条，不让 detail 无限变大
RERUN_LOG_KEY = "rerun_log"
RERUN_LOG_LIMIT = 10

_lock = threading.Lock()
_inflight: dict[tuple[str, int], dict] = {}


def reset_state() -> None:
    """清空「已发起未结束」窗口（测试与手工排障用）。"""
    with _lock:
        _inflight.clear()


def is_in_flight(kind: str, target_id: int) -> bool:
    """这个目标现在是不是在窗口里（正在执行或刚结束还没过期）。"""
    with _lock:
        return (str(kind), int(target_id)) in _inflight


def _prune(now: float) -> None:
    """清掉已过期的完成记录（调用方已持锁）。"""
    for key, entry in list(_inflight.items()):
        finished = entry.get("finished")
        if entry.get("state") == "done" and finished is not None and now - finished >= DONE_WINDOW_SECONDS:
            _inflight.pop(key, None)


def _window_hit(key: tuple[str, int]) -> dict | None:
    """窗口里有没有这个目标的记录（只读探一下）：重复点击要先在这里被挡住。

    为什么判定前先看窗口：刚补跑成功的那条记录，准入已经变成「已成功」——这时候再点一下，
    用户要的是「刚才那次的结果」，不是一句「已成功、不能跑」；窗口内的重复调用一律返回同一份结果。
    """
    now = time.monotonic()
    with _lock:
        _prune(now)
        return _inflight.get(key)


def _claim(key: tuple[str, int]) -> tuple[dict | None, dict | None]:
    """占位：拿到新的执行令牌返回 (entry, None)；窗口内已经有人跑过返回 (None, 已有 entry)。"""
    now = time.monotonic()
    with _lock:
        _prune(now)
        entry = _inflight.get(key)
        if entry is not None:
            return None, entry
        entry = {"token": uuid.uuid4().hex[:12], "state": "running", "started": now,
                 "finished": None, "result": None}
        _inflight[key] = entry
        return entry, None


def _settle(key: tuple[str, int], entry: dict, payload: dict | None) -> None:
    """收尾：成功后把结果留在窗口里，方便重复点击拿到同一份。"""
    with _lock:
        if payload is None:
            _inflight.pop(key, None)
            return
        entry["state"] = "done"
        entry["finished"] = time.monotonic()
        entry["result"] = payload
        _inflight[key] = entry


def _deduped(entry: dict, target: dict) -> dict:
    """窗口内的重复调用：不执行，返回「正在执行」或上一次的结果。"""
    if entry.get("state") == "running":
        return {"ok": False, "status": "deduped", "deduped": True, "token": entry["token"],
                "target": target, "reason_code": rerun_policy.REASON_RUNNING, "http": 200,
                "message": "同一次补跑已经在执行中（同一目标不重复执行），这次没有重复发请求"}
    payload = dict(entry.get("result") or {})
    payload.update({"status": "deduped", "deduped": True, "token": entry["token"], "target": target,
                    "http": 200,
                    "message": f"刚刚这次补跑已经结束（{payload.get('result') or '见结果'}），"
                               "直接返回它的结果，没有重复执行"})
    return payload


def _refused(target: dict, decision: dict) -> dict:
    return {"ok": False, "status": "refused", "deduped": False, "token": "", "target": target,
            "reason_code": decision["reason_code"], "layer": decision.get("layer") or "",
            "message": decision["reason"], "result": "", "http": 409}


# ------------------------------------------------------------------ 签到记录
def _checkin_target(record_id: int):
    """签到记录 + 它属于哪个账号；记录不存在返回 None。只读。"""
    try:
        record_id = int(record_id)
    except (TypeError, ValueError):
        return None
    rec = db.one("SELECT * FROM checkin_records WHERE id = ?", (record_id,))
    if rec is None:
        return None
    account_row = db.one("SELECT * FROM accounts WHERE id = ?", (rec["account_id"],))
    account = dict(account_row) if account_row is not None else {}
    detail = db.loads(rec["detail_json"], {}) or {}
    if not isinstance(detail, dict):
        detail = {}
    keys = rec.keys()
    target = {"kind": "checkin", "id": record_id, "account_id": int(rec["account_id"]),
              "alias": account.get("alias") or f"#{rec['account_id']}",
              "platform": account.get("platform") or "",
              "platform_name": _platform_name(account.get("platform") or ""),
              "account_status": account.get("status") or "active",
              "record_date": rec["checkin_date"], "result": rec["result"] or "",
              "code": (rec["code"] if "code" in keys else "") or "",
              "attempts": int(rec["attempts"] or 1),
              "message": checkin_board._message_of(detail)}
    return target, rec, detail


def _platform_name(platform: str) -> str:
    try:
        from ..adapters import registry
        return registry.platform_name(platform) or platform
    except Exception:                     # noqa: BLE001 - 只影响显示名
        return platform


def _checkin_decision(target: dict, rec, detail: dict) -> dict:
    return rerun_policy.decide_checkin(result=rec["result"], code=target["code"], detail=detail,
                                       account_status=target["account_status"],
                                       message=target["message"])


def decide_checkin(record_id: int) -> dict | None:
    """只判定不执行：{target, allowed, reason_code, reason, layer}；记录不存在返回 None。"""
    found = _checkin_target(record_id)
    if found is None:
        return None
    target, rec, detail = found
    return {"target": target, **_checkin_decision(target, rec, detail)}


def _append_rerun_log(record_id: int, token: str, by: str, out: dict) -> int:
    """这次手动补跑就地落一条账（detail.rerun_log），返回窗口里现在有几条。"""
    rec = db.one("SELECT detail_json FROM checkin_records WHERE id = ?", (record_id,))
    if rec is None:
        return 0
    detail = db.loads(rec["detail_json"], {}) or {}
    if not isinstance(detail, dict):
        detail = {}
    log = [item for item in (detail.get(RERUN_LOG_KEY) or []) if isinstance(item, dict)]
    log.append({"at": db.now(), "by": str(by or "面板"), "token": token,
                "result": str(out.get("result") or ""), "code": str(out.get("code") or ""),
                "attempts": int(out.get("attempts") or 0),
                "message": runlog.redact(str(out.get("message") or ""))})
    detail[RERUN_LOG_KEY] = log[-RERUN_LOG_LIMIT:]
    db.update("checkin_records", record_id,
              {"detail_json": json.dumps(runlog.redact_deep(detail), ensure_ascii=False)})
    return len(detail[RERUN_LOG_KEY])


def _execute_checkin(target: dict, token: str, by: str) -> dict:
    """真的跑一次签到：走的就是 cs.run_checkin（口径、幂等、attempts_log 全不变）。

    wait_budget 用与「批量签到」同一个取法（inline_wait_budget），不在这里另定一套等待策略。
    """
    out = cs.run_checkin(int(target["account_id"]), wait_budget=checkin_retry.inline_wait_budget())
    _append_rerun_log(int(target["id"]), token, by, out)
    return out


def _checkin_payload(target: dict, out: dict, token: str, record_id: int, rerun_count: int) -> dict:
    result = str(out.get("result") or "")
    gained = int(out.get("gained_points") or 0)
    if result == "ok":
        message = f"重跑成功：{target['alias']}（{target['platform_name'] or target['platform']}）签到成功" \
            + (f"，+{gained} 积分" if gained else "")
    elif result == "already":
        message = f"重跑完成：{target['alias']} 平台侧已经是签上了，本次没有重复提交"
    else:
        state = f"{result}" + (f"（{out.get('code')}）" if out.get("code") else "")
        message = f"重跑后仍未成功：{state} —— {str(out.get('message') or '').strip()}"
    return {"ok": result in ("ok", "already"), "status": "ran", "deduped": False, "token": token,
            "target": target, "reason_code": "", "message": message, "result": result,
            "code": str(out.get("code") or ""), "attempts": int(out.get("attempts") or 0),
            "gained_points": gained, "rerun_count": rerun_count, "http": 200}


def rerun_checkin(record_id: int, *, by: str = "") -> dict:
    """手动重跑一条签到记录：准入 → 占位（幂等）→ 执行 → 落账 → 返回新结果。

    返回的 status：ran（真的跑了一次）/ refused（不可重跑，带原因）/ deduped（窗口内重复调用）/
    missing（记录不存在）/ error（执行抛错）。http 是接口该回的状码（200 / 409 / 404 / 502）。
    """
    found = _checkin_target(record_id)
    if found is None:
        return {"ok": False, "status": "missing", "deduped": False, "token": "",
                "target": {"kind": "checkin", "id": record_id}, "http": 404,
                "reason_code": rerun_policy.REASON_MISSING, "message": "签到记录不存在"}
    target, rec, detail = found
    key = ("checkin", int(target["id"]))
    hit = _window_hit(key)
    if hit is not None:                        # 窗口内重复点击：不重新判定、不执行，返回同一份结果
        return _deduped(hit, target)
    decision = _checkin_decision(target, rec, detail)
    if not decision["allowed"]:
        return _refused(target, decision)
    entry, existing = _claim(key)
    if existing is not None:                   # 判定与占位之间被人抢了：同样按窗口内处理
        return _deduped(existing, target)
    token = entry["token"]
    try:
        out = _execute_checkin(target, token, by)
    except Exception as e:                     # noqa: BLE001 - 执行抛错要如实报，不留半个窗口
        runlog.exception("task", f"签到记录 #{target['id']} 手动补跑出错")
        _settle(key, entry, None)
        return {"ok": False, "status": "error", "deduped": False, "token": token, "target": target,
                "reason_code": "error", "http": 502,
                "message": f"补跑执行出错：{type(e).__name__}: {runlog.redact(str(e))}"}
    rerun_count = 0
    fresh = db.one("SELECT detail_json FROM checkin_records WHERE id = ?", (int(target["id"]),))
    if fresh is not None:
        fresh_detail = db.loads(fresh["detail_json"], {}) or {}
        if isinstance(fresh_detail, dict):
            rerun_count = len([x for x in (fresh_detail.get(RERUN_LOG_KEY) or []) if isinstance(x, dict)])
    payload = _checkin_payload(target, out, token, int(target["id"]), rerun_count)
    _settle(key, entry, payload)
    return payload


# ------------------------------------------------------------------ 任务
def _task_target(task_id: int):
    """任务 + 最近一次运行（没有跑过是 None）。只读。"""
    try:
        task_id = int(task_id)
    except (TypeError, ValueError):
        return None
    task = db.one("SELECT * FROM tasks WHERE id = ?", (task_id,))
    if task is None:
        return None
    run = db.one("SELECT * FROM task_runs WHERE task_id = ? ORDER BY id DESC LIMIT 1", (task_id,))
    units = db.loads(run["results_json"], []) if run is not None else []
    return task, run, units if isinstance(units, list) else []


def _task_target_out(task, run) -> dict:
    return {"kind": "task", "id": int(task["id"]), "name": task["name"] or f"#{task['id']}",
            "run_id": int(run["id"]) if run is not None else None,
            "run_status": str(run["status"] or "") if run is not None else "",
            "run_finished_at": db.iso(run["finished_at"]) if run is not None else None}


def task_status(task_id: int) -> dict:
    """任务列表要的两块：最近一次运行的摘要 + 能不能补跑；任务不存在时两块都为空。"""
    found = _task_target(task_id)
    if found is None:
        return {"last_run_summary": None, "rerun": None}
    task, run, units = found
    if run is None:
        return {"last_run_summary": None,
                "rerun": rerun_policy.decide_task(has_run=False)}
    live = [u for u in units if isinstance(u, dict)]
    summary = {"id": int(run["id"]), "status": str(run["status"] or ""), "kind": str(run["kind"] or ""),
               "started_at": db.iso(run["started_at"]), "finished_at": db.iso(run["finished_at"]),
               "total": len(live),
               "failed": sum(1 for u in live if str(u.get("result") or "") not in ("ok", "already", "inactive",
                                                                                    "unsupported", "no_entry")),
               "message": ""}
    return {"last_run_summary": summary,
            "rerun": rerun_policy.decide_task(has_run=True, run_status=summary["status"], units=units)}


def decide_task(task_id: int) -> dict | None:
    """只判定不执行；任务不存在返回 None。"""
    found = _task_target(task_id)
    if found is None:
        return None
    task, run, units = found
    return {"target": _task_target_out(task, run),
            **rerun_policy.decide_task(has_run=run is not None,
                                       run_status=str(run["status"] or "") if run is not None else "",
                                       units=units)}


def _execute_task(task_id: int, token: str, by: str, previous_run) -> dict:
    """真的跑一次任务（走 run_task，kind=rerun）；跑完在新运行记录最前面标一行 [RERUN]。"""
    from .task_service import TaskBusy, run_task

    try:
        out = run_task(int(task_id), kind=RERUN_KIND)
    except TaskBusy:
        return {"busy": True}
    previous = ""
    if previous_run is not None:
        previous = f"上次运行 #{int(previous_run['id'])} {previous_run['status']}"
    run_id = int(out["run_id"])
    line = f"[RERUN] 手动补跑（{by or '面板'} · {token}）{('，' + previous) if previous else ''}\n"
    try:
        db.execute("UPDATE task_runs SET log = ? || log WHERE id = ?", (line, run_id))
    except Exception as e:                     # noqa: BLE001 - 标记失败不影响运行本身
        runlog.exception("task", f"补跑标记写入失败：{type(e).__name__}: {e}")
    out["rerun_marked"] = True
    return out


def rerun_task(task_id: int, *, by: str = "") -> dict:
    """手动补跑一个任务：准入（看最近一次运行）→ 占位 → 执行 → 新运行记录就是这次的账。"""
    found = _task_target(task_id)
    if found is None:
        return {"ok": False, "status": "missing", "deduped": False, "token": "",
                "target": {"kind": "task", "id": task_id}, "http": 404,
                "reason_code": rerun_policy.REASON_MISSING, "message": "任务不存在"}
    task, run, units = found
    target = _task_target_out(task, run)
    key = ("task", int(task["id"]))
    hit = _window_hit(key)
    if hit is not None:                        # 窗口内重复点击：返回同一份结果，不重复跑
        return _deduped(hit, target)
    decision = rerun_policy.decide_task(has_run=run is not None,
                                       run_status=str(run["status"] or "") if run is not None else "",
                                       units=units)
    if not decision["allowed"]:
        return _refused(target, decision)
    entry, existing = _claim(key)
    if existing is not None:
        return _deduped(existing, target)
    token = entry["token"]
    try:
        out = _execute_task(int(task["id"]), token, by, run)
    except Exception as e:                     # noqa: BLE001
        runlog.exception("task", f"任务 {task_id} 手动补跑出错")
        _settle(key, entry, None)
        return {"ok": False, "status": "error", "deduped": False, "token": token, "target": target,
                "reason_code": "error", "http": 502,
                "message": f"补跑执行出错：{type(e).__name__}: {runlog.redact(str(e))}"}
    if out.get("busy"):
        _settle(key, entry, None)
        return {"ok": False, "status": "busy", "deduped": False, "token": "", "target": target,
                "reason_code": rerun_policy.REASON_RUNNING, "http": 409,
                "message": "任务正在运行，等上一次跑完再试"}
    status = str(out.get("status") or "")
    ok = status in ("success", "partial")
    message = f"补跑完成：{status}（成功 {out.get('ok', 0)} 失败 {out.get('failed', 0)} 共 {out.get('total', 0)}）"
    payload = {"ok": ok, "status": "ran", "deduped": False, "token": token, "target": target,
               "reason_code": "", "message": message, "result": status, "run_status": status,
               "run_id": int(out["run_id"]), "ok_count": int(out.get("ok") or 0),
               "failed_count": int(out.get("failed") or 0), "total": int(out.get("total") or 0),
               "http": 200}
    _settle(key, entry, payload)
    return payload


# ------------------------------------------------------------------ 批量
def _skip_item(target: dict, decision: dict) -> dict:
    return {"target": target, "reason_code": decision["reason_code"], "layer": decision.get("layer") or "",
            "message": decision["reason"]}


def rerun_batch(targets, *, by: str = "") -> dict:
    """批量补跑：先逐条准入，只执行通过的那几条，不可重跑的进 skipped_items（带原因）。

    targets 是 [{"kind": "checkin"|"task", "id": 整数}]（形状由接口层校验过）。
    这样「重跑今天所有可重跑失败」不会把不可重跑的带进去——过滤在后端做，面板骗不了也漏不了。
    """
    executed: list[dict] = []
    skipped: list[dict] = []
    for item in targets:
        kind = str(item["kind"])
        target_id = int(item["id"])
        if kind == "checkin":
            found = _checkin_target(target_id)
            if found is None:
                skipped.append({"target": {"kind": "checkin", "id": target_id},
                                "reason_code": rerun_policy.REASON_MISSING, "layer": "",
                                "message": "签到记录不存在"})
                continue
            target, rec, detail = found
            decision = _checkin_decision(target, rec, detail)
            if not decision["allowed"]:
                skipped.append(_skip_item(target, decision))
                continue
            executed.append(rerun_checkin(target_id, by=by))
        else:
            found = _task_target(target_id)
            if found is None:
                skipped.append({"target": {"kind": "task", "id": target_id},
                                "reason_code": rerun_policy.REASON_MISSING, "layer": "",
                                "message": "任务不存在"})
                continue
            task, run, units = found
            decision = rerun_policy.decide_task(has_run=run is not None,
                                               run_status=str(run["status"] or "") if run is not None else "",
                                               units=units)
            if not decision["allowed"]:
                skipped.append(_skip_item(_task_target_out(task, run), decision))
                continue
            executed.append(rerun_task(target_id, by=by))
    ran = sum(1 for x in executed if x.get("status") == "ran")
    deduped = sum(1 for x in executed if x.get("status") == "deduped")
    return {"ok": any(x.get("ok") for x in executed),
            "total": len(targets), "ran": ran, "deduped": deduped,
            "skipped": len(skipped), "results": executed, "skipped_items": skipped}


def rerun_failures(day: str | None = None, *, by: str = "") -> dict:
    """重跑某一天（缺省今天）所有可重跑的失败：目标由后端自己从签到看板挑。

    只认看板里 state=failed 且 rerun.allowed 的行——面板显示「未成功」的那些，
    和看板上「重新跑」按钮用的是同一份判定，不会多挑也不会漏挑。
    """
    board = checkin_board.board(day)
    targets = [{"kind": "checkin", "id": item["record_id"]}
               for item in board.get("items") or []
               if item.get("record_id") and item.get("state") == "failed"
               and (item.get("rerun") or {}).get("allowed")]
    if len(targets) > MAX_BATCH:
        targets = targets[:MAX_BATCH]
    out = rerun_batch(targets, by=by)
    out["date"] = board.get("date")
    return out
