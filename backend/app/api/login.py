"""浏览器登录 API：发起、轮询进度、粘贴回调链接、取消。

流程：POST /api/login/start → 浏览器登录 → GET /api/login/status 轮询；
状态变成 ok 的那一次，凭据已经写进账号（新建，或覆盖 account_id 指定的账号），响应里带账号信息和测试连接结果。
"""
from __future__ import annotations

from ..services import login_service
from ..web import ApiError, endpoint, optional_str, require_str


def _lookup(fn, *args):
    try:
        return fn(*args)
    except LookupError:
        raise ApiError(404, "登录会话不存在或已经结束，请重新发起") from None


def _target(body: dict) -> int | None:
    """要覆盖凭据的账号 id；没传表示新建账号。表单和脚本传整数、数字字符串都认。"""
    raw = body.get("account_id")
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool) or not (isinstance(raw, int) or isinstance(raw, str) and raw.strip().isdigit()):
        raise ApiError(422, "account_id 必须是整数")
    return int(raw)


@endpoint("/api/login/start", methods=("POST",), admin=True)
def start(request, body: dict):
    platform = require_str(body, "platform")
    try:
        return login_service.start(platform, body.get("options") or {}, _target(body), optional_str(body, "alias") or "")
    except login_service.LoginError as e:
        raise ApiError(422, str(e))


@endpoint("/api/login/status", admin=True)
def status(request, body: dict):
    return _lookup(login_service.status, require_str(request.query_params, "session_id"))


@endpoint("/api/login/callback", methods=("POST",), admin=True)
def callback(request, body: dict):
    session_id = require_str(body, "session_id")
    try:
        return _lookup(login_service.submit_callback, session_id, require_str(body, "url"))
    except login_service.LoginError as e:
        raise ApiError(422, str(e))


@endpoint("/api/login/cancel", methods=("POST",), admin=True)
def cancel(request, body: dict):
    return _lookup(login_service.cancel, require_str(body, "session_id"))
