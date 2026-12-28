"""任务可视化 API：任务的增删改查、立即运行（含实时进度）、补跑的取消，以及各次运行的动作结果。"""
from __future__ import annotations

import json
import queue
import threading

from starlette.responses import Response, StreamingResponse

from .. import db
from ..adapters import registry
from ..serialize import task as task_json, task_run as task_run_json
from ..services import export_service, rerun_service, runner, runlog, task_templates as templates
from ..services.task_service import (TaskAborted, TaskBusy, mark_interrupted, normalize_options, public_options,
                                     run_task, scheduler, task_lock, task_running, validate_cron)
from ..web import ApiError, endpoint, path_int, path_key, query_int, query_limit, query_offset, redact_payload


def _get_task(task_id: int):
    task = db.one("SELECT * FROM tasks WHERE id = ?", (task_id,))
    if not task:
        raise ApiError(404, "任务不存在")
    return task


def _task_out(task) -> dict:
    # 最近一次运行的摘要 + 「能不能手动补跑」：面板据 rerun.allowed 决定给不给「重新跑」，
    # 判定与 /api/tasks/{id}/rerun 用的是同一份（services/rerun_policy.py），不会按钮能点、点下去被拒。
    return {**task_json(task), "options": public_options(task), **rerun_service.task_status(task["id"])}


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
    return scheduler.panel_snapshot()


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
    # 删除 / 修改与正在执行的运行互斥：拿不到任务锁说明正在跑，直接 409，不打断执行也不产生孤儿记录
    lock = task_lock(task_id)
    if not lock.acquire(blocking=False):
        raise ApiError(409, BUSY_MESSAGE)
    try:
        if request.method == "DELETE":
            scheduler.remove_retry_job(task_id)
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
    finally:
        lock.release()


@endpoint("/api/tasks/{task_id}/run", methods=("POST",))
def run_now(request, body: dict):
    task_id = path_int(request, "task_id")
    _get_task(task_id)
    try:
        r = run_task(task_id)
    except TaskBusy:
        raise ApiError(409, "任务正在运行，等上一次跑完再试")
    except LookupError:
        # 接口校验之后、开跑之前任务被删了：按资源不存在回 404（原来会冒泡成裸 500）
        raise ApiError(404, "任务不存在") from None
    pending = f"，{r['pending']} 项将于 {r['retry_at'][11:16]} 补跑" if r["retry_at"] else ""
    return {"ok": r["status"] in ("success", "partial"), "message": f"执行完成：{r['status']}{pending}",
            "data": redact_payload(r)}


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


_SUMMARY_KEYS = ("task_id", "run_id", "status", "ok", "failed", "total", "pending", "skipped", "retry_at", "aborted")
BUSY_MESSAGE = "任务正在运行，等上一次跑完再试"


def _stream_events(task_id: int, cancel: threading.Event):
    """「立即执行」的实时进度（SSE 文本）的生成器：在线程池里逐段生成，每段只是把队列里的下一条事件交出去。

    任务本身在独立线程里跑，和同步接口、调度线程走的是同一个 run_task：按任务自己的 owner 绑定作用域。
    这个生成器不碰数据库，所以不需要每段重新绑定（新线程也没有请求的作用域可继承）。

    客户端断开时 cancel 被置上（见 _TaskStreamResponse，不靠关生成器）：工作线程在"正要开始下一项"时看到它就
    抛 TaskAborted。手上的那一项跑完后运行记录照常收尾（状态落成已结束、该补跑的照常排、任务锁释放），
    不会一直挂着「运行中」；收尾在工作线程自己的流程里，不依赖这个生成器还有没有人在读。
    """
    events: queue.Queue = queue.Queue()
    state: dict = {"run_id": None}

    def progress(event: dict) -> None:
        if event["type"] == "check":              # 执行线程在错峰等待之后问一句：只看有没有断开，不往流里写
            if cancel.is_set():
                raise TaskAborted()
            return
        if cancel.is_set() and event["type"] == "running":
            raise TaskAborted()
        events.put(event)

    def worker() -> None:
        try:
            r = run_task(task_id, progress=progress)
            if r.get("run_id") is not None:
                state["run_id"] = r["run_id"]
            events.put({"type": "done", **{key: r[key] for key in _SUMMARY_KEYS if key in r}})
        except TaskBusy:
            events.put({"type": "busy", "message": BUSY_MESSAGE})
        except LookupError as e:                    # 接口校验之后、开跑之前任务被删了
            events.put({"type": "error", "message": str(e)})
        except Exception as e:
            runlog.exception("task", f"任务 {task_id} 流式执行出错")
            events.put({"type": "error", "message": f"{type(e).__name__}: {e}"})
        finally:
            events.put(None)                       # 收尾标记：不管怎样都让生成器停下来

    # 非 daemon：进程退出时要等执行线程把运行记录收尾写完，不在库里留下永久 running
    thread = threading.Thread(target=worker, name=f"aic-task-stream-{task_id}", daemon=False)
    try:
        try:
            thread.start()
        except RuntimeError as e:                  # 起不了线程（系统资源耗尽）：如实报错，不留半截
            yield _sse({"type": "error", "message": f"无法开始执行：{e}"})
            return
        while True:
            try:
                event = events.get(timeout=5)
            except queue.Empty:                    # 手上那一项还没跑完：接着等（超时只是不让线程无限期睡死）
                continue
            if event is None:
                return
            if event.get("type") == "start" and event.get("run_id") is not None:
                state["run_id"] = event["run_id"]
            yield _sse(event)
    finally:
        cancel.set()                               # 兜底：生成器被关掉时也算断开
        # 收尾兜底：执行线程已经不在、运行记录却还挂着 running → 由请求线程补写 interrupted（幂等）
        run_id = state.get("run_id")
        if run_id is not None and not thread.is_alive():
            mark_interrupted(run_id)


class _TaskStreamResponse(StreamingResponse):
    """SSE 响应。客户端断开要在第一时间让执行线程知道——Starlette 发现断开后只是取消流任务，并不会去关
    生成器（要等垃圾回收），所以这里自己盯着：receive 报 http.disconnect、send 写不出去、或者整个响应被取消
    （服务停机）都置取消标记。只覆写 __call__，流的收发仍交给 StreamingResponse。"""

    def __init__(self, task_id: int):
        self.cancel = threading.Event()
        super().__init__(_stream_events(task_id, self.cancel), media_type="text/event-stream",
                         headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    async def __call__(self, scope, receive, send):
        async def watched_receive():
            message = await receive()
            if message["type"] == "http.disconnect":
                self.cancel.set()
            return message

        async def guarded_send(message):
            try:
                await send(message)
            except OSError:                        # 写不出去 = 连接已经没了
                self.cancel.set()
                raise

        try:
            await super().__call__(scope, watched_receive, guarded_send)
        except BaseException:
            self.cancel.set()
            raise


@endpoint("/api/tasks/{task_id}/run-stream", methods=("POST",))
def run_now_stream(request, body: dict):
    """F12 后续：手动「立即执行」的实时进度（SSE）。执行和 POST /run 是同一条路径（run_task），只是多了进度回调：
    先推 start（预估队列），之后每正要开始一项推 running、每出一条结果推 result（账号、动作、结果、积分、原因），
    最后 done 汇总。同一个任务正在跑时和 POST /run 一样回 409（开跑前查一次；查完到开跑之间撞上的，流里回一条 busy）。
    点「停止」或断开后手上的那一项跑完就停。"""
    task_id = path_int(request, "task_id")
    _get_task(task_id)
    if task_running(task_id):
        raise ApiError(409, BUSY_MESSAGE)
    return _TaskStreamResponse(task_id)


@endpoint("/api/tasks/{task_id}/retry", methods=("DELETE",))
def cancel_retry(request, body: dict):
    """取消还没到点的补跑。"""
    task_id = path_int(request, "task_id")
    _get_task(task_id)
    scheduler.cancel_retry(task_id)
    return _task_out(_get_task(task_id))


@endpoint("/api/tasks/{task_id}/runs")
def list_runs(request, body: dict):
    """任务运行记录（最新在前）：?limit=（默认 50，最大 200）&offset=（默认 0）。"""
    task_id = path_int(request, "task_id")
    _get_task(task_id)
    limit = query_limit(request, 50, 200)
    offset = query_offset(request)
    rows = db.all("SELECT * FROM task_runs WHERE task_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
                  (task_id, limit, offset))
    # 出口兜底脱敏：历史运行记录的 results_json 里可能夹带凭据字段，回前端前按敏感键抹掉。
    return [redact_payload(task_run_json(r)) for r in rows]
