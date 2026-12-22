"""千问办公任务中心 API：每日任务完成 / 积分收支记录（可视化页面数据源）。"""
from __future__ import annotations

from ..web import ApiError, endpoint, query_int
from ..services import qwen_tasks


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
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    units = runner.run_action(account_id, "qwen_tasks", opts, force=True)
    ok = sum(1 for unit in units if unit.get("result") in ("ok", "already"))
    return {"ok": ok > 0, "message": f"千问任务中心：完成 {ok}/{len(units)}", "data": units}
