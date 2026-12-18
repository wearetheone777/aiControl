"""任务可视化 API：任务的增删改查、立即运行、补跑的取消，以及各次运行的动作结果。"""
from __future__ import annotations

import json

from starlette.responses import Response

from .. import db
from ..adapters import registry
from ..serialize import task as task_json, task_run as task_run_json
from ..services import export_service, runner, task_templates as templates
from ..services.task_service import TaskBusy, normalize_options, public_options, run_task, scheduler, validate_cron
from ..web import ApiError, endpoint, path_int, path_key, query_int


def _get_task(task_id: int):
    task = db.one("SELECT * FROM tasks WHERE id = ?", (task_id,))
    if not task:
        raise ApiError(404, "任务不存在")
    return task


def _task_out(task) -> dict:
    return {**task_json(task), "options": public_options(task)}


def _validated_actions(actions) -> str:
    """校验任务的动作清单，返回可落库的 JSON。只保留认识的字段。"""
    if not isinstance(actions, list) or not all(isinstance(a, dict) for a in actions):
        raise ApiError(422, "adapter_actions 必须是对象数组")
    cleaned = []
    for action in actions:
        act = action.get("action", "checkin")
        if act not in (*runner.ACCOUNT_ACTIONS, *runner.GLOBAL_ACTIONS):
            raise ApiError(422, f"未知动作：{act}")
        platform = action.get("platform", "all")
        if not isinstance(platform, str) or not (platform in ("all", "") or registry.get_platform(platform)):
            raise ApiError(422, f"未知平台：{platform}")
        if platform not in ("all", ""):
            from ..services import custom_service
            entry = registry.get_platform(platform) or {}
            if entry.get("custom") and not custom_service.get(platform):
                raise ApiError(422, "平台不存在或不属于当前用户")
        item = {"platform": platform, "action": act}
        if "account_id" in action:
            value = action["account_id"]
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ApiError(422, "account_id 必须是正整数")
            # 任务会由后台调度线程按任务 owner 执行；创建时就校验账号归属，避免把任务指向别人的账号
            # （回收站里的账号也不能绑进任务：软删除视为不存在）
            if not db.one("SELECT 1 FROM accounts WHERE id = ? AND status != 'deleted'", (value,)):
                raise ApiError(422, "账号不存在或不属于当前用户")
            item["account_id"] = value
        if action.get("options"):
            try:
                runner.check_action_options(act, action["options"])
            except ValueError as e:
                raise ApiError(422, str(e))
            item["options"] = action["options"]
        cleaned.append(item)
    return json.dumps(cleaned, ensure_ascii=False)


def _validated(body: dict, *, partial: bool) -> dict:
    """校验任务字段，返回可直接落库的列。partial=True 时只取传入的字段。"""
    cols = {}
    if not partial or "name" in body:
        name = body.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ApiError(422, "name 不能为空")
        cols["name"] = name
    if not partial or "cron" in body:
        try:
            validate_cron(body.get("cron") or "")
        except ValueError as e:
            raise ApiError(422, str(e))
        cols["cron"] = body["cron"]
    if not partial or "adapter_actions" in body:
        cols["adapter_actions"] = _validated_actions(body.get("adapter_actions") or [])
    if not partial or "options" in body:
        try:
            cols["options_json"] = json.dumps(normalize_options(body.get("options")), ensure_ascii=False)
        except ValueError as e:
            raise ApiError(422, str(e))
    if not partial or "enabled" in body:
        enabled = body.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ApiError(422, "enabled 必须是布尔值")
        cols["enabled"] = int(enabled)
    return cols


@endpoint("/api/tasks", methods=("GET", "POST"))
def tasks(request, body: dict):
    if request.method == "GET":
        return [_task_out(r) for r in db.all("SELECT * FROM tasks ORDER BY id")]
    task_id = db.insert("tasks", {**_validated(body, partial=False), "created_at": db.now()})
    scheduler.reload()  # next_run 由调度器回写
    return _task_out(_get_task(task_id))


@endpoint("/api/tasks/jobs/now")
def jobs_now(request, body: dict):
    return {"jobs": scheduler.list_jobs(), "running": scheduler._running}


@endpoint("/api/tasks/runs.csv")
def task_runs_csv(request, body: dict):
    """P1：任务运行日志 CSV：?task_id=&days=（最近 N 天）。必须放在 /api/tasks/{task_id} 之前注册。"""
    task_id = query_int(request, "task_id")
    days = query_int(request, "days")
    text = export_service.task_runs_csv(task_id, days)
    return Response(text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{export_service.filename("task-runs")}"'})


@endpoint("/api/tasks/templates")
def task_templates(request, body: dict):
    """F11：内置任务模板清单。必须放在 /api/tasks/{task_id} 之前注册。"""
    return [{**templates.public(tpl), "global": all(a["action"] in runner.GLOBAL_ACTIONS for a in tpl["actions"])}
            for tpl in templates.all_templates()]


@endpoint("/api/tasks/templates/{key}", methods=("POST",))
def task_from_template(request, body: dict):
    """F11：按模板建任务。可以改名称 / 运行时间 / 账号范围，或绑定到指定账号；
    校验与手工新建完全一致（平台、cron、账号归属都再查一遍）。"""
    tpl = templates.get(path_key(request, "key"))
    if not tpl:
        raise ApiError(404, "模板不存在")
    actions = [dict(action) for action in tpl["actions"]]
    platform, account_id = body.get("platform"), body.get("account_id")
    if platform or account_id:
        for action in actions:
            if action["action"] not in runner.GLOBAL_ACTIONS:   # 过期检查对全部账号生效，不看账号范围
                action["platform"] = platform or "all"
                if account_id:
                    action["account_id"] = account_id
    payload = {"name": body.get("name") or tpl["name"], "cron": body.get("cron") or tpl["cron"],
               "adapter_actions": actions, "enabled": body.get("enabled", True)}
    task_id = db.insert("tasks", {**_validated(payload, partial=False), "created_at": db.now()})
    scheduler.reload()  # next_run 由调度器回写
    return _task_out(_get_task(task_id))


@endpoint("/api/tasks/{task_id}", methods=("GET", "PUT", "DELETE"))
def task_detail(request, body: dict):
    task_id = path_int(request, "task_id")
    _get_task(task_id)
    if request.method == "GET":
        return _task_out(_get_task(task_id))
    if request.method == "DELETE":
        with db.tx() as c:
            c.execute("DELETE FROM task_runs WHERE task_id = ?", (task_id,))
            c.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        scheduler.reload()
        return {"ok": True}
    changes = _validated(body, partial=True)
    if changes:
        db.update("tasks", task_id, changes)
    scheduler.reload()
    return _task_out(_get_task(task_id))


@endpoint("/api/tasks/{task_id}/run", methods=("POST",))
def run_now(request, body: dict):
    task_id = path_int(request, "task_id")
    _get_task(task_id)
    try:
        r = run_task(task_id)
    except TaskBusy:
        raise ApiError(409, "任务正在运行，等上一次跑完再试")
    pending = f"，{r['pending']} 项将于 {r['retry_at'][11:16]} 补跑" if r["retry_at"] else ""
    return {"ok": r["status"] in ("success", "partial"), "message": f"执行完成：{r['status']}{pending}", "data": r}


@endpoint("/api/tasks/{task_id}/retry", methods=("DELETE",))
def cancel_retry(request, body: dict):
    """取消还没到点的补跑。"""
    task_id = path_int(request, "task_id")
    _get_task(task_id)
    scheduler.cancel_retry(task_id)
    return _task_out(_get_task(task_id))


@endpoint("/api/tasks/{task_id}/runs")
def list_runs(request, body: dict):
    task_id = path_int(request, "task_id")
    _get_task(task_id)
    rows = db.all("SELECT * FROM task_runs WHERE task_id = ? ORDER BY id DESC LIMIT 50", (task_id,))
    return [task_run_json(r) for r in rows]
