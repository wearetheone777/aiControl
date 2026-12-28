"""面板一键补跑的四个接口：单条签到、单个任务、显式批量、今天所有可重跑失败。

都是 POST：写请求带副作用（真的会向平台发一次请求、写一条尝试记录），不能走 GET。
拒绝的语义统一：
  · 404 目标不存在；
  · 409 不可重跑（已成功 / 终态失败 / 待完成条件 / 需重新登录 / 账号在回收站 / 正在运行）——
   响应体里既有 detail（中文原因，直接从面板上看）也有 reason_code（给前端做判断，不解析中文）；
  · 422 参数不合法；
  · 502 执行时抛错（已记运行日志）。
真正跑了一次就回 200，status=ran；窗口内的重复调用回 200，status=deduped（没有重复执行）。
"""
from __future__ import annotations

from starlette.responses import JSONResponse

from ..services import auth, checkin_board, rerun_service
from ..web import ApiError, endpoint, path_int


def _actor(user) -> str:
    """审计与落账里的「谁点的」：多用户模式用用户名，单用户模式写「面板」。"""
    name = str((user or {}).get("username") or "").strip()
    return name or "面板"


def _reply(out: dict):
    """补跑结果 → 响应。http 是 service 定的状码（200 / 404 / 409 / 502）。"""
    status = int(out.get("http") or 200)
    body = {key: value for key, value in out.items() if key != "http"}
    if status == 200:
        return body
    body.setdefault("detail", out.get("message") or "补跑被拒绝")
    return JSONResponse(body, status_code=status)


def _audit(action: str, out: dict, user, ip: str) -> None:
    target = out.get("target") or {}
    label = f"{target.get('kind')}#{target.get('id')}"
    detail = f"{label} → {out.get('status')}"
    if out.get("status") == "ran":
        detail += f"（{out.get('result') or out.get('run_status') or ''}）"
    elif out.get("reason_code"):
        detail += f"（{out.get('reason_code')}）"
    auth.audit(action, detail, user=user, ip=ip)


@endpoint("/api/checkins/{record_id}/rerun", methods=("POST",))
def checkin_rerun(request, body: dict):
    """手动重跑一条签到记录（面板签到页那一行的「重新跑」）。

    已成功 / 终态失败（凭据被吊销、设备被占用…）/ 待完成条件（如「30 日内首次付费」）——一律 409 并说明原因。
    同一记录在「已发起未结束」窗口内重复调用不会重复执行，直接返回同一结果。
    """
    record_id = path_int(request, "record_id")
    user, ip = getattr(request.state, "user", None), auth.ip_of(request)
    out = rerun_service.rerun_checkin(record_id, by=_actor(user))
    _audit("checkin.rerun", out, user, ip)
    return _reply(out)


@endpoint("/api/tasks/{task_id}/rerun", methods=("POST",))
def task_rerun(request, body: dict):
    """手动补跑一个任务（面板自动化任务里那一行的「重新跑」）。

    准入看最近一次运行：有临时失败才放行；已成功 / 终态失败 / 待完成条件 / 需重新登录都 409 拒绝。
    跑完新增一条 kind=rerun 的运行记录，日志最前面一行 [RERUN] 写清谁在什么时候手动补跑。
    """
    task_id = path_int(request, "task_id")
    user, ip = getattr(request.state, "user", None), auth.ip_of(request)
    out = rerun_service.rerun_task(task_id, by=_actor(user))
    _audit("task.rerun", out, user, ip)
    return _reply(out)


def _targets(raw) -> list[dict]:
    """校验批量目标：[{"kind": "checkin"|"task", "id": 正整数}]，重复的只留一个。"""
    if not isinstance(raw, list) or not raw:
        raise ApiError(422, "targets 必须是非空数组")
    if len(raw) > rerun_service.MAX_BATCH:
        raise ApiError(422, f"一次最多补跑 {rerun_service.MAX_BATCH} 个目标")
    unique: list[dict] = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ApiError(422, "targets 里只能是对象数组")
        kind = str(item.get("kind") or "").strip()
        if kind not in ("checkin", "task"):
            raise ApiError(422, "kind 只能是 checkin 或 task")
        value = item.get("id")
        # bool 是 int 的子类、float 会被静默截断：只收真正的正整数
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ApiError(422, "id 必须是正整数")
        if (kind, value) in seen:
            continue
        seen.add((kind, value))
        unique.append({"kind": kind, "id": value})
    return unique


@endpoint("/api/rerun/batch", methods=("POST",))
def rerun_batch(request, body: dict):
    """批量补跑（面板勾选后那一次）：逐条准入，只执行可重跑项。

    返回 results（真的跑了的）与 skipped_items（不可重跑的，带 reason_code 与中文原因）——
    不可重跑绝不带进去执行，这一层过滤在后端做，不依赖面板勾选。
    """
    targets = _targets(body.get("targets"))
    user, ip = getattr(request.state, "user", None), auth.ip_of(request)
    out = rerun_service.rerun_batch(targets, by=_actor(user))
    auth.audit("checkin.rerun_batch",
               f"批量补跑 {out['total']} 个目标 → 执行 {out['ran']} 跳过 {out['skipped']}", user=user, ip=ip)
    return out


@endpoint("/api/checkins/rerun-failures", methods=("POST",))
def rerun_today_failures(request, body: dict):
    """重跑某一天（缺省今天）所有可重跑的失败：目标由后端从签到看板自己挑，面板不用传 id。"""
    day = (request.query_params.get("date") or "").strip() or None
    if day:
        try:
            checkin_board.parse_day(day)
        except ValueError as e:
            raise ApiError(422, str(e)) from None
    user, ip = getattr(request.state, "user", None), auth.ip_of(request)
    out = rerun_service.rerun_failures(day, by=_actor(user))
    auth.audit("checkin.rerun_batch",
               f"重跑 {out.get('date')} 的可重跑失败 → 执行 {out['ran']} 跳过 {out['skipped']}", user=user, ip=ip)
    return out
