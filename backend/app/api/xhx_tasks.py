"""小浣熊每日任务面板 API：今日任务状态 / 历史 / 手动执行（单账号或全部账号）。"""
from __future__ import annotations

from .. import db
from ..web import ApiError, endpoint, query_int
from ..services import action_preview, xhx_tasks


@endpoint("/api/xiaohuanxiong/task-center")
def xhx_task_center(request, body: dict):
    account_id = query_int(request, "account_id")
    days = query_int(request, "days") or 7
    return xhx_tasks.overview(account_id=account_id, days=days)


@endpoint("/api/xiaohuanxiong/task-center/run", methods=("POST",))
def run_xhx_task_center(request, body: dict):
    from ..services import runner
    opts: dict = {}
    if "tasks" in body:
        try:
            opts["tasks"] = xhx_tasks.select_keys(body.get("tasks"))
        except ValueError as e:
            raise ApiError(422, str(e)) from None
    force = body.get("force", True)
    if not isinstance(force, bool):
        raise ApiError(422, "force 必须是布尔值")
    account_id = body.get("account_id")
    if account_id is not None:
        if isinstance(account_id, bool):
            raise ApiError(422, "account_id 必须是整数")
        try:
            account_id = int(account_id)
        except (TypeError, ValueError):
            raise ApiError(422, "account_id 必须是整数") from None
        account = xhx_tasks.cs.get_account(account_id)
        if not account or account["platform"] != xhx_tasks.PLATFORM:
            raise ApiError(404, "小浣熊账号不存在")
        targets = [account_id]
    else:
        targets = [row["id"] for row in db.all(
            "SELECT id FROM accounts WHERE platform = ? AND deleted_at IS NULL ORDER BY id", (xhx_tasks.PLATFORM,))]
    try:
        dry_run = action_preview.parse_dry_run(body)
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    if dry_run:
        return action_preview.preview_xhx(opts, targets)
    units: list[dict] = []
    for aid in targets:
        units.extend(runner.run_action(aid, "xhx_tasks", opts, force=force))
    ok = sum(1 for u in units if u.get("result") in ("ok", "already", "inactive"))
    failed = len(units) - ok
    message = f"小浣熊每日任务：{len(targets)} 个账号、{len(units)} 项，完成 {ok}、失败或需人工 {failed}"
    session_lost = any(u.get("result") == "no_session" for u in units)
    action_preview.audit_run(request, f"确认执行小浣熊每日任务：{len(targets)} 个账号，"
                                      f"完成 {ok}/{len(units)} 项")
    return {"ok": bool(units) and not session_lost, "message": message, "data": units}
