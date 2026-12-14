"""P11 管理员 API：用户管理、审计日志、全局设置。

只有 role=admin 的会话能调用；请求上下文的会话行由 AuthMiddleware 注入 request.state.user。
"""
from __future__ import annotations

from .. import config
from ..services import auth
from ..web import ApiError, endpoint, path_int, require_str


def _guard(request):
    if config.AUTH_MODE != "multi":
        raise ApiError(404, "当前未启用多用户模式")
    user = getattr(request.state, "user", None)
    if not user or user["role"] != "admin":
        raise ApiError(403, "需要管理员权限")


def _ip(request):
    return auth.ip_of(request)


@endpoint("/api/admin/users", methods=("GET", "POST"))
def users(request, body: dict):
    _guard(request)
    if request.method == "GET":
        return auth.list_users()
    role = body.get("role") or "user"
    try:
        user = auth.create_user(require_str(body, "username"), require_str(body, "password"), role)
    except auth.AuthError as e:
        raise ApiError(e.status, e.message) from None
    auth.audit("user.create", f"新建用户 {user['username']}（{role}）", user=request.state.user, ip=_ip(request))
    return user


@endpoint("/api/admin/orphans")
def orphans(request, body: dict):
    _guard(request)
    return auth.orphan_owners()


def _after_orphan_change():
    from ..services import custom_service
    from ..services.task_service import scheduler
    # 数据已提交，刷新注册表 / 调度失败不该让接口报 500：下次启动或改动会再刷新
    try:
        custom_service.refresh()
    except Exception:
        pass
    try:
        scheduler.reload()
    except Exception:
        pass


@endpoint("/api/admin/orphans/{owner_id}/transfer", methods=("POST",))
def orphan_transfer(request, body: dict):
    _guard(request)
    owner_id = path_int(request, "owner_id")
    to_user_id = body.get("to_user_id")
    if isinstance(to_user_id, bool) or not isinstance(to_user_id, int):
        raise ApiError(422, "to_user_id 必须是整数")
    try:
        summary = auth.transfer_owner_data(owner_id, to_user_id)
    except auth.AuthError as e:
        raise ApiError(e.status, e.message) from None
    _after_orphan_change()
    auth.audit("orphan.transfer", f"孤儿数据 #{owner_id} → 用户 #{to_user_id}",
               user=request.state.user, ip=_ip(request))
    return {"ok": True, "summary": summary}


@endpoint("/api/admin/orphans/{owner_id}/purge", methods=("POST",))
def orphan_purge(request, body: dict):
    _guard(request)
    owner_id = path_int(request, "owner_id")
    try:
        summary = auth.purge_owner_data(owner_id)
    except auth.AuthError as e:
        raise ApiError(e.status, e.message) from None
    _after_orphan_change()
    auth.audit("orphan.purge", f"清空孤儿数据 #{owner_id}", user=request.state.user, ip=_ip(request))
    return {"ok": True, "summary": summary}


@endpoint("/api/admin/users/{user_id}", methods=("PUT", "DELETE"))
def user_detail(request, body: dict):
    _guard(request)
    uid = path_int(request, "user_id")
    if request.method == "DELETE":
        if uid == int(request.state.user["id"]):
            raise ApiError(422, "不能删除自己")
        mode = str(request.query_params.get("mode") or "keep")
        raw_to = request.query_params.get("to_user_id")
        try:
            to_id = int(raw_to) if raw_to else None
        except ValueError:
            raise ApiError(422, "to_user_id 必须是整数") from None
        try:
            summary = auth.delete_user(uid, mode, to_id)
        except auth.AuthError as e:
            raise ApiError(e.status, e.message) from None
        if mode in ("transfer", "purge"):
            # 自定义平台注册表和调度器作业都跟着数据归属/存在性变化
            from ..services import custom_service
            from ..services.task_service import scheduler
            custom_service.refresh()
            scheduler.reload()
        detail = f"删除用户 #{uid}（{mode}" + (f" → #{to_id}" if mode == "transfer" else "") + "）"
        auth.audit("user.delete", detail, user=request.state.user, ip=_ip(request))
        return {"ok": True, "mode": mode, "summary": summary}
    changes = {}
    if "password" in body:
        changes["password"] = require_str(body, "password")
    if "role" in body:
        changes["role"] = body["role"]
    if "disabled" in body:
        if not isinstance(body["disabled"], bool):
            raise ApiError(422, "disabled 必须是布尔值")
        if uid == int(request.state.user["id"]) and body["disabled"]:
            raise ApiError(422, "不能停用自己")
        changes["disabled"] = body["disabled"]
    try:
        result = auth.update_user(uid, changes)
    except auth.AuthError as e:
        raise ApiError(e.status, e.message) from None
    auth.audit("user.update", f"修改用户 #{uid}：{','.join(changes)}", user=request.state.user, ip=_ip(request))
    return result


@endpoint("/api/admin/audit")
def audit_log(request, body: dict):
    _guard(request)
    from ..web import query_int
    return auth.audit_list(
        query_int(request, "limit", 50),
        query_int(request, "offset", 0),
        str(request.query_params.get("username") or "").strip(),
        str(request.query_params.get("action") or "").strip())


@endpoint("/api/admin/settings", methods=("GET", "PUT"))
def admin_settings(request, body: dict):
    _guard(request)
    if request.method == "GET":
        return auth.admin_settings()
    changes = {}
    if "registration_enabled" in body:
        if not isinstance(body["registration_enabled"], bool):
            raise ApiError(422, "registration_enabled 必须是布尔值")
        changes["registration_enabled"] = body["registration_enabled"]
    if "session_days" in body:
        changes["session_days"] = body["session_days"]
    try:
        result = auth.save_admin_settings(changes)
    except auth.AuthError as e:
        raise ApiError(e.status, e.message) from None
    auth.audit("settings.update", f"全局设置：{','.join(changes)}", user=request.state.user, ip=_ip(request))
    return result
