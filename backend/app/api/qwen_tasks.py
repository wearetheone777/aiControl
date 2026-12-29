"""千问办公任务中心 API：每日任务完成 / 积分收支记录（可视化页面数据源）。"""
from __future__ import annotations

from .. import db
from ..web import ApiError, endpoint, query_int
from ..services import action_preview, qwen_tasks, runlog


@endpoint("/api/qwenwork/task-center")
def qwen_task_center(request, body: dict):
    account_id = query_int(request, "account_id")
    days = query_int(request, "days") or 7
    return qwen_tasks.overview(account_id=account_id, days=days)


@endpoint("/api/qwenwork/task-center/run", methods=("POST",))
def run_qwen_task_center(request, body: dict):
    from ..services import runner
    account_id = body.get("account_id")
    if account_id is None or isinstance(account_id, bool):
        raise ApiError(422, "account_id 必须提供")
    try:
        account_id = int(account_id)
    except (TypeError, ValueError):
        raise ApiError(422, "account_id 必须是整数") from None
    opts = {key: body[key] for key in ("max_tasks", "min_reward", "mode") if key in body}
    try:
        runner.check_action_options("qwen_tasks", opts)
        dry_run = action_preview.parse_dry_run(body)
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    if dry_run:
        return action_preview.preview_qwen(opts, [account_id])
    units = runner.run_action(account_id, "qwen_tasks", opts, force=True)
    ok = sum(1 for unit in units if unit.get("result") in ("ok", "already"))
    action_preview.audit_run(request, f"确认执行千问办公任务中心：账号 #{account_id}，完成 {ok}/{len(units)} 项")
    return {"ok": ok > 0, "message": f"千问任务中心：完成 {ok}/{len(units)}", "data": units}


@endpoint("/api/qwenwork/task-center/reconcile", methods=("POST",))
def reconcile_qwen_task_center(request, body: dict):
    """手工触发迟到对账（奖励 + 消耗侧，只读平台 GET，不发起任务、不消耗积分）。"""
    account_id = body.get("account_id")
    if account_id is None or isinstance(account_id, bool):
        raise ApiError(422, "account_id 必须提供")
    try:
        account_id = int(account_id)
    except (TypeError, ValueError):
        raise ApiError(422, "account_id 必须是整数") from None
    days = body.get("days")
    if days is not None:
        if isinstance(days, bool):
            raise ApiError(422, "days 必须是正整数")
        try:
            days = int(days)
        except (TypeError, ValueError):
            raise ApiError(422, "days 必须是正整数") from None
        if not 1 <= days <= 90:
            raise ApiError(422, "days 必须在 1~90 之间")
    out = qwen_tasks.reconcile_account(account_id, days)
    action_preview.audit_run(request, f"千问任务对账（账号 #{account_id}）：补正 {out.get('reconciled', 0)} 条")
    return out


@endpoint("/api/qwenwork/task-center/run-all", methods=("POST",))
def run_qwen_task_center_all(request, body: dict):
    """对全部千问办公账号依次执行今天任务（每个账号最多 3 个，逐个账号串行）。"""
    from ..services import runner
    opts = {key: body[key] for key in ("max_tasks", "min_reward", "mode") if key in body}
    try:
        runner.check_action_options("qwen_tasks", opts)
        dry_run = action_preview.parse_dry_run(body)
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    targets = [row["id"] for row in db.all(
        "SELECT id FROM accounts WHERE platform = 'qwenwork' AND deleted_at IS NULL ORDER BY id")]
    if dry_run:
        return action_preview.preview_qwen(opts, targets)
    units: list[dict] = []
    errors: list[dict] = []
    for aid in targets:
        try:
            units.extend(runner.run_action(aid, "qwen_tasks", opts, force=True))
        except Exception as e:                      # noqa: BLE001 - 单账号失败不打断整批
            # 一个账号收尾写库炸了（老缺陷就是撞 action_records 唯一键），后面的账号还得跑：
            # 逐账号记下错误并继续，失败可观测，整批不中断。
            detail = f"{type(e).__name__}: {e}"
            errors.append({"account_id": aid, "error": detail})
            runlog.warn("qwen", f"千问任务中心账号 #{aid} 执行失败，跳过该账号继续下一个：{detail}")
            units.append({"account_id": aid, "alias": "", "platform": "qwenwork", "action": "qwen_tasks",
                          "target": "", "target_name": "千问任务中心", "result": "failed", "gained_points": 0,
                          "writes": 0, "attempts": 1, "code": "exception", "retry_after": 0,
                          "checkin_after": "", "message": detail, "skipped": False, "detail": {}})
    ok = sum(1 for unit in units if unit.get("result") in ("ok", "already"))
    failed = len(units) - ok
    message = f"千问任务中心：{len(targets)} 个账号、{len(units)} 项，完成 {ok}、失败或跳过 {failed}"
    if errors:
        message += f"；{len(errors)} 个账号执行异常（{errors[0]['error']}）"
    session_lost = any(unit.get("result") == "no_session" for unit in units)
    action_preview.audit_run(request, f"确认执行千问办公任务中心（全部）：{len(targets)} 个账号，"
                                      f"完成 {ok}/{len(units)} 项")
    return {"ok": bool(units) and not session_lost and not errors, "message": message,
            "data": units, "errors": errors}
