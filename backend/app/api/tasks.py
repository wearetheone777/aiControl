"""任务可视化 API。"""
from __future__ import annotations

import json

from .. import db
from ..serialize import task as task_json, task_run as task_run_json
from ..services.task_service import run_task, scheduler, validate_cron
from ..web import ApiError, endpoint, path_int


def _get_task(task_id: int):
    task = db.one("SELECT * FROM tasks WHERE id = ?", (task_id,))
    if not task:
        raise ApiError(404, "任务不存在")
    return task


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
        actions = body.get("adapter_actions") or []
        if not isinstance(actions, list) or not all(isinstance(a, dict) for a in actions):
            raise ApiError(422, "adapter_actions 必须是对象数组")
        cols["adapter_actions"] = json.dumps(actions, ensure_ascii=False)
    if not partial or "enabled" in body:
        enabled = body.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ApiError(422, "enabled 必须是布尔值")
        cols["enabled"] = int(enabled)
    return cols


@endpoint("/api/tasks", methods=("GET", "POST"))
def tasks(request, body: dict):
    if request.method == "GET":
        return [task_json(r) for r in db.all("SELECT * FROM tasks ORDER BY id")]
    task_id = db.insert("tasks", {**_validated(body, partial=False), "created_at": db.now()})
    scheduler.reload()  # next_run 由调度器回写
    return task_json(_get_task(task_id))


@endpoint("/api/tasks/jobs/now")
def jobs_now(request, body: dict):
    return {"jobs": scheduler.list_jobs(), "running": scheduler._running}


@endpoint("/api/tasks/{task_id}", methods=("GET", "PUT", "DELETE"))
def task_detail(request, body: dict):
    task_id = path_int(request, "task_id")
    _get_task(task_id)
    if request.method == "GET":
        return task_json(_get_task(task_id))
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
    return task_json(_get_task(task_id))


@endpoint("/api/tasks/{task_id}/run", methods=("POST",))
def run_now(request, body: dict):
    task_id = path_int(request, "task_id")
    _get_task(task_id)
    r = run_task(task_id)
    return {"ok": r["status"] in ("success", "partial"), "message": f"执行完成：{r['status']}", "data": r}


@endpoint("/api/tasks/{task_id}/runs")
def list_runs(request, body: dict):
    task_id = path_int(request, "task_id")
    rows = db.all("SELECT * FROM task_runs WHERE task_id = ? ORDER BY id DESC LIMIT 50", (task_id,))
    return [task_run_json(r) for r in rows]
