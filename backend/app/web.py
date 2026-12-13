"""Starlette 路由辅助：把同步处理函数包成 JSON 接口，以及本地 API 的访问令牌校验。

处理函数签名 fn(request, body) -> dict | list，在线程池里执行（不阻塞事件循环），
错误统一为 {"detail": "..."}。为什么不用 FastAPI：它依赖 pydantic-core（Rust 扩展），
Chaquopy 的包仓库没有对应的安卓 wheel。
"""
from __future__ import annotations

import hmac
import json

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route

_ROUTES: list[Route] = []


class TokenMiddleware:
    """设置了 AICTRL_TOKEN 时，除 /api/health 外的 API 必须带请求头 X-AIC-Token。

    服务只监听 127.0.0.1，但安卓上同一台设备的其他 App 同样能访问回环地址。
    """

    def __init__(self, app, token: str):
        self.app = app
        self.token = token.encode()

    async def __call__(self, scope, receive, send):
        if (scope["type"] == "http" and scope["path"].startswith("/api/")
                and scope["path"] != "/api/health"):
            supplied = dict(scope.get("headers") or []).get(b"x-aic-token", b"")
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


def endpoint(path: str, methods: tuple[str, ...] = ("GET",)):
    def deco(fn):
        async def view(request):
            try:
                raw = await request.body()
                try:
                    body = json.loads(raw) if raw else {}
                except ValueError:
                    raise ApiError(400, "请求体不是合法 JSON")
                if not isinstance(body, dict):
                    raise ApiError(400, "请求体必须是 JSON 对象")
                return JSONResponse(await run_in_threadpool(fn, request, body))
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
