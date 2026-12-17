"""Starlette 路由辅助：把同步处理函数包成 JSON 接口，以及本地 API 的访问令牌校验。

处理函数签名 fn(request, body) -> dict | list，在线程池里执行（不阻塞事件循环），
错误统一为 {"detail": "..."}。为什么不用 FastAPI：它依赖 pydantic-core（Rust 扩展），
Chaquopy 的包仓库没有对应的安卓 wheel。
"""
from __future__ import annotations

import hmac
import json

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import config, db
from .services import auth

_ROUTES: list[Route] = []


# P11：multi 模式下无需登录就能访问的接口（登录、初始化、探测、健康检查）
_PUBLIC_API = {"/api/auth/config", "/api/auth/init", "/api/auth/login", "/api/auth/register", "/api/health"}


class TokenMiddleware:
    """single 模式校验本地 X-AIC-Token；multi 模式校验 Bearer 会话令牌。

    single：和原来完全一样——设了 AICTRL_TOKEN 时，除 /api/health 外必须带 X-AIC-Token。
    multi：/api/auth/config|init|login|register 与 /api/health 公开；其余 /api/ 接口必须带
           Authorization: Bearer <会话令牌>，解析出的用户与 owner_id 写进 request.state。
    桌面端与 APK 恒为 single，这条分支不会被走到。
    """

    def __init__(self, app, token: str):
        self.app = app
        self.token = token.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return

        path = scope["path"]
        headers = dict(scope.get("headers") or [])

        if config.AUTH_MODE == "multi":
            if path in _PUBLIC_API:
                await self.app(scope, receive, send)
                return
            header = headers.get(b"authorization", b"").decode("latin-1")
            token = header[7:].strip() if header.lower().startswith("bearer ") else ""
            resolved = auth.resolve_session(token) if token else None
            if not resolved:
                await JSONResponse({"detail": "会话无效或已过期，请重新登录"}, status_code=401)(scope, receive, send)
                return
            user, owner_id = resolved
            state = scope.setdefault("state", {})
            # resolve_session 的 s.* 里 id 是会话 id；面板和权限判断要的是用户 id，这里统一成 user_id
            current_user = dict(user)
            current_user["id"] = int(current_user["user_id"])
            state["user"] = current_user
            # 管理员看全部数据：owner=None（db 层不过滤）；普通用户只看自己的
            state["owner_id"] = None if user["role"] == "admin" else owner_id
            state["session_owner_id"] = owner_id
            state["session_token"] = token
            await self.app(scope, receive, send)
            return

        if path != "/api/health":
            supplied = headers.get(b"x-aic-token", b"")
            if not hmac.compare_digest(supplied, self.token):
                await JSONResponse({"detail": "访问令牌缺失或无效"}, status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def routes() -> list[Route]:
    return list(_ROUTES)


def require_admin(request) -> None:
    """multi 模式下宿主级接口只允许管理员；single 模式不做限制。"""
    if config.AUTH_MODE != "multi":
        return
    user = getattr(request.state, "user", None)
    if not user or user.get("role") != "admin":
        raise ApiError(403, "多用户模式下只有管理员可以使用宿主级功能")


def endpoint(path: str, methods: tuple[str, ...] = ("GET",), admin: bool = False):
    def deco(fn):
        async def view(request):
            try:
                if admin:
                    require_admin(request)
                raw = await request.body()
                try:
                    body = json.loads(raw) if raw else {}
                except ValueError:
                    raise ApiError(400, "请求体不是合法 JSON")
                if not isinstance(body, dict):
                    raise ApiError(400, "请求体必须是 JSON 对象")
                # P11 multi 模式：把当前会话的 owner 绑到请求上下文，db 层自动隔离。
                # single 模式没有 owner_id，db.owner_scope(None) 等价于不过滤。
                if config.AUTH_MODE == "multi":
                    owner_id = getattr(request.state, "owner_id", None)
                    # 管理员 owner_id=None（读全部），但写入归属管理员自己，避免新建资源落到 owner_id=0
                    write_owner = getattr(request.state, "session_owner_id", None)
                else:
                    owner_id = write_owner = None
                with db.owner_scope(owner_id, write_owner=write_owner):
                    out = await run_in_threadpool(fn, request, body)
                    if isinstance(out, Response):
                        return out
                    return JSONResponse(out)
            except ApiError as e:
                return JSONResponse({"detail": e.message}, status_code=e.status)

        _ROUTES.append(Route(path, view, methods=list(methods)))
        return fn

    return deco


def path_int(request, name: str) -> int:
    try:
        return int(request.path_params[name])
    except (KeyError, ValueError):
        raise ApiError(404, "资源不存在")


def path_key(request, name: str) -> str:
    """路径里的字符串主键（自定义平台的 key 可能是字母，不能走 path_int）。"""
    value = request.path_params.get(name)
    if not value:
        raise ApiError(404, "资源不存在")
    return str(value)


def query_int(request, name: str, default=None):
    value = request.query_params.get(name)
    if value is None or value == "":
        return default
    try:
        return int(value)
    except ValueError:
        raise ApiError(422, f"{name} 必须是整数")


def require_str(body: dict, key: str) -> str:
    value = body.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ApiError(422, f"{key} 不能为空")
    return value


def optional_str(body: dict, key: str):
    """未传返回 None；传了必须是字符串。"""
    if key not in body or body[key] is None:
        return None
    if not isinstance(body[key], str):
        raise ApiError(422, f"{key} 必须是字符串")
    return body[key]
