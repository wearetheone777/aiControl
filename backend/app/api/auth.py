"""P11 面板鉴权 API：配置探测、初始化、登录、登出、当前用户、开放注册。

single 模式下除 config 返回 {auth: single} 外，其余接口都返回 404/409，前端据此跳过登录流程。
"""
from __future__ import annotations

import hmac

from .. import config
from ..services import auth
from ..web import ApiError, endpoint, require_str


def _auth_or_404():
    if config.AUTH_MODE != "multi":
        raise ApiError(404, "当前未启用多用户模式")


@endpoint("/api/auth/config")
def auth_config(request, body: dict):
    """公开：前端据此决定走登录还是直接进面板。"""
    if config.AUTH_MODE == "single":
        return {"auth": "single", "registration_enabled": False, "initialized": True,
                "setup_required": False}
    return {"auth": "multi",
            "registration_enabled": auth.registration_enabled(),
            "initialized": auth.initialized(),
            "setup_required": bool(config.SETUP_TOKEN)}


@endpoint("/api/auth/init", methods=("POST",))
def init(request, body: dict):
    _auth_or_404()
    if config.SETUP_TOKEN:
        supplied = str(body.get("setup_token") or "")
        if not hmac.compare_digest(supplied, config.SETUP_TOKEN):
            raise ApiError(403, "初始化令牌不正确")
    try:
        result = auth.initialize(require_str(body, "username"), require_str(body, "password"),
                                 auth.ip_of(request))
    except auth.AuthError as e:
        raise ApiError(e.status, e.message) from None
    result["user"]["role"] = "admin"
    return result


@endpoint("/api/auth/register", methods=("POST",))
def register(request, body: dict):
    _auth_or_404()
    try:
        return {"user": auth.register(require_str(body, "username"), require_str(body, "password"),
                                      auth.ip_of(request))}
    except auth.AuthError as e:
        raise ApiError(e.status, e.message) from None


@endpoint("/api/auth/login", methods=("POST",))
def login(request, body: dict):
    _auth_or_404()
    try:
        return auth.login(require_str(body, "username"), require_str(body, "password"),
                          auth.ip_of(request))
    except auth.AuthError as e:
        raise ApiError(e.status, e.message) from None


@endpoint("/api/auth/password", methods=("PUT",))
def change_password(request, body: dict):
    _auth_or_404()
    user = getattr(request.state, "user", None)
    if not user:
        raise ApiError(401, "未登录")
    try:
        return auth.change_password(
            int(user["user_id"]),
            require_str(body, "current_password"),
            require_str(body, "new_password"),
            auth.ip_of(request))
    except auth.AuthError as e:
        raise ApiError(e.status, e.message) from None


@endpoint("/api/auth/logout", methods=("POST",))
def logout(request, body: dict):
    _auth_or_404()
    auth.destroy_session(request.state.session_token or "")
    user = getattr(request.state, "user", None)
    auth.audit("logout", "登出", user=user, ip=auth.ip_of(request))
    return {"ok": True}


@endpoint("/api/auth/me")
def me(request, body: dict):
    _auth_or_404()
    user = getattr(request.state, "user", None)
    if not user:
        raise ApiError(401, "未登录")
    return {"id": int(user["id"]), "username": user["username"], "role": user["role"],
            "owner_id": int(getattr(request.state, "session_owner_id", 0) or 0),
            "disabled": bool(user["disabled"])}
