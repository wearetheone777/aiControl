"""Starlette 路由辅助：把同步处理函数包成 JSON 接口，以及本地 API 的访问令牌校验。

处理函数签名 fn(request, body) -> dict | list，在线程池里执行（不阻塞事件循环），
错误统一为 {"detail": "..."}。为什么不用 FastAPI：它依赖 pydantic-core（Rust 扩展），
Chaquopy 的包仓库没有对应的安卓 wheel。
"""
from __future__ import annotations

import hmac
import json
import re
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import config, db
from .services import auth, runlog

_ROUTES: list[Route] = []


# P1：安全响应头。面板是零构建静态页，index.html 有首屏主题内联脚本，样式里有内联 style 属性，
# 所以 script/style 保留 'unsafe-inline'；其余一律只允许同源，不加载任何外部脚本 / 字体 / 图片。
SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "same-origin"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
    ("Content-Security-Policy",
     "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
     "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; object-src 'none'; "
     "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"),
)

# 官方百度搭子 H5 页面（/app/booster 同源代理）需要加载 now.bdstatic.com 的脚本 / 样式与官方接口；
# 仅该路径使用宽松策略，面板自身的严格 CSP 保持不变。
OFFICIAL_APP_CSP = (
    "default-src 'self' 'unsafe-inline' 'unsafe-eval' data: blob: https://*.baidu.com https://*.bdstatic.com https://*.bcebos.com; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' blob: https://*.baidu.com https://*.bdstatic.com; "
    "style-src 'self' 'unsafe-inline' https://*.baidu.com https://*.bdstatic.com; "
    "img-src 'self' data: blob: https:; font-src 'self' data: https:; "
    "connect-src 'self' https: ws: wss:; frame-src 'self' https:; worker-src 'self' blob:; "
    "frame-ancestors 'self'; object-src 'none'; base-uri 'self'; form-action 'self' https://*.baidu.com"
)

_UNSAFE_METHODS = {"POST", "PUT", "DELETE", "PATCH"}
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_HOST_CHECK_EXEMPT = {"/healthz", "/api/health"}
# 浏览器扩展页面的 Origin：Chrome / Edge 是 chrome-extension://<32 位 a–p 扩展 id>，
# Firefox 是 moz-extension://<uuid>，Safari 是 safari-web-extension://<id>
_EXTENSION_SCHEMES = {"chrome-extension", "moz-extension", "safari-web-extension"}
_EXTENSION_ID = re.compile(r"^[a-p]{32}$")


class SecurityHeadersMiddleware:
    """给所有 HTTP 响应（API、静态页、网关、错误响应）加上安全响应头。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path") or ""
        official_page = path == "/app" or path.startswith("/app/")
        static = not (path.startswith("/api/") or path.startswith("/gateway/")
                      or path in ("/healthz", "/api/health") or official_page)

        api_path = path.startswith("/api/")
        rewrite: dict = {"payload": None}

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for key, value in SECURITY_HEADERS:
                    headers[key] = value
                if official_page:
                    headers["Content-Security-Policy"] = OFFICIAL_APP_CSP
                    headers["X-Frame-Options"] = "SAMEORIGIN"
                if static:
                    # 面板是零构建静态页，JS/CSS 文件名不变；no-cache 让浏览器每次用 ETag 校验，
                    # 避免更新后仍跑内存/缓存里的旧脚本（旧抽奖页曾因此继续显示所有平台账号）。
                    headers["Cache-Control"] = "no-cache"
                # 错误响应一致性：/api 下未匹配路由 / 方法不允许时 Starlette 默认回 text/plain，
                # 这里统一换成与 ApiError 同形的 JSON {"detail": ...}（面板解析失败时也能显示原因）。
                if api_path and message.get("status") in (404, 405):
                    ctype = str(headers.get("content-type") or "").lower()
                    if "application/json" not in ctype:
                        detail = "接口不存在" if message["status"] == 404 else "方法不允许"
                        payload = json.dumps({"detail": detail}, ensure_ascii=False).encode("utf-8")
                        headers["content-type"] = "application/json"
                        headers["content-length"] = str(len(payload))
                        rewrite["payload"] = payload
                await send(message)
                return
            if message["type"] == "http.response.body" and rewrite["payload"] is not None:
                payload = rewrite["payload"]
                rewrite["payload"] = None
                await send({**message, "body": payload, "more_body": False})
                return
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _split_host(value: str) -> tuple[str, str]:
    """把 Host 头拆成 (主机名, 端口)，兼容 [::1]:8000 这种 IPv6 写法。"""
    host = str(value or "").strip().lower()
    if host.startswith("["):
        end = host.find("]")
        if end == -1:
            return host, ""
        name, rest = host[1:end], host[end + 1:]
        return name, rest[1:] if rest.startswith(":") else ""
    if host.count(":") == 1:
        name, port = host.split(":", 1)
        return name, port
    return host, ""


def host_allowed(host_header: str, allowed_hosts) -> bool:
    """Host 头是否在允许列表里。环回地址始终放行（本机反向代理 / 健康检查）。"""
    hostname, port = _split_host(host_header)
    if not hostname:
        return False
    if hostname in _LOOPBACK_HOSTS:
        return True
    for entry in allowed_hosts or ():
        name, entry_port = _split_host(entry)
        if name == hostname and (not entry_port or entry_port == port):
            return True
    return False


def extension_origin(origin: str) -> bool:
    """Origin 是不是浏览器扩展页面的（chrome-extension://<扩展 id> / moz-extension://<uuid> / safari-web-extension://…）。

    扩展弹窗把当前站点的 Cookie 导入本机面板时（fetch 到 127.0.0.1），浏览器带的是扩展自己的 Origin，
    它不可能与面板 Host 同源。扩展是用户本机已安装的代码，和网页跨站请求不是一回事，所以单列出来；
    仍然只认合法的扩展 scheme 与扩展 id 形状，其它 scheme / 随便编的 netloc 一律不认。
    """
    text = str(origin or "").strip()
    if "://" not in text:
        return False
    try:
        parts = urlsplit(text)
    except ValueError:
        return False
    scheme = (parts.scheme or "").lower()
    if scheme not in _EXTENSION_SCHEMES:
        return False
    host = (parts.netloc or "").lower()
    if scheme == "moz-extension":
        return bool(host) and ":" not in host and "/" not in host
    return bool(_EXTENSION_ID.match(host))


def origin_matches_host(origin: str, host_header: str, allowed_hosts) -> bool:
    """浏览器的 Origin 是否与请求 Host 同源；另外放行允许列表里的域名（反向代理改写 Host 时），
    以及面板跑在环回地址时放行浏览器扩展页面的 Origin（aiControl 扩展的「读取并导入」）。"""
    text = str(origin or "").strip()
    if "://" not in text:
        return False
    try:
        parts = urlsplit(text)
    except ValueError:
        return False
    origin_host = parts.netloc.lower()
    request_host = str(host_header or "").strip().lower()
    if origin_host and origin_host == request_host:
        return True
    origin_name, origin_port = _split_host(origin_host)
    request_name, request_port = _split_host(request_host)
    if origin_name and origin_name == request_name and origin_port == request_port:
        return True
    if extension_origin(text) and host_allowed(request_host, ()):
        return True
    origin_netloc = f"{origin_name}:{origin_port}" if origin_port and origin_name else origin_name
    return bool(origin_name and host_allowed(origin_netloc, allowed_hosts))


class HostOriginMiddleware:
    """P1：Host 头校验（AICTRL_ALLOWED_HOSTS，防 DNS 重绑定）与写请求的 Origin 同源校验。

    Origin 校验只针对会改变状态的 API / 网关请求（POST / PUT / DELETE / PATCH），浏览器跨站表单和
    fetch 带上的 Origin 与 Host 不一致就拒绝；没有 Origin 头的命令行 / 脚本调用不受影响。
    例外：面板跑在环回地址时放行浏览器扩展页面的 Origin（chrome-extension://<id> 等，「读取并导入」）。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        allowed = getattr(config, "ALLOWED_HOSTS", ()) or ()
        path = scope.get("path") or ""
        headers = scope.get("headers") or ()
        host = ""
        origin = ""
        for key, value in headers:
            lower = key.lower()
            if lower == b"host":
                host = value.decode("latin-1")
            elif lower == b"origin":
                origin = value.decode("latin-1")
        if allowed and path not in _HOST_CHECK_EXEMPT and not host_allowed(host, allowed):
            await JSONResponse({"detail": "Host 不在允许列表里（检查 AICTRL_ALLOWED_HOSTS）"},
                               status_code=400)(scope, receive, send)
            return
        method = str(scope.get("method") or "GET").upper()
        if (method in _UNSAFE_METHODS and origin
                and (path.startswith("/api/") or path.startswith("/gateway/"))
                and not origin_matches_host(origin, host, allowed)):
            await JSONResponse({"detail": "跨站请求被拒绝（Origin 与 Host 不一致）"},
                               status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)


# P11：multi 模式下无需登录就能访问的接口（登录、初始化、探测、健康检查）
_PUBLIC_API = {"/api/auth/config", "/api/auth/init", "/api/auth/login", "/api/auth/register", "/api/health"}
# F98：入站回调。不走面板令牌（single 的 X-AIC-Token / multi 的会话都不要求），
# 改由 services/inbound.py 自己按 inbound_secret 做 HMAC 验签 + 时间窗 + 重放 + 限流。
INBOUND_PATH = "/api/inbound/event"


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
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        is_api = path.startswith("/api/")
        # multi 模式下官方抽奖页的 /app 入口也要先过会话鉴权（它不走 @endpoint，不能裸奔）
        official_app = config.AUTH_MODE == "multi" and (path == "/app" or path.startswith("/app/"))
        if not is_api and not official_app:
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers") or [])

        if config.AUTH_MODE == "multi":
            if is_api and (path in _PUBLIC_API or path == INBOUND_PATH):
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

        # single 模式只校验 /api/（/app 官方页仍按原行为直接放行，不要求面板令牌）
        if not is_api:
            await self.app(scope, receive, send)
            return
        official_proxy = path.startswith("/api/dumate/") or path.startswith("/api/dumate-anonymous/")
        if path != "/api/health" and not official_proxy and path != INBOUND_PATH:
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


def request_owner(request) -> tuple[int | None, int | None]:
    """当前请求的 owner 作用域 (读, 写)：single 模式不过滤（都是 None）；multi 模式管理员读全部
    （owner=None）但写入归自己，普通用户读写都归自己。接口要离开请求线程继续干活时（流式响应）凭它重新绑定作用域。"""
    if config.AUTH_MODE != "multi":
        return None, None
    # 管理员 owner_id=None（读全部），但写入归属管理员自己，避免新建资源落到 owner_id=0
    return (getattr(request.state, "owner_id", None), getattr(request.state, "session_owner_id", None))


def endpoint(path: str, methods: tuple[str, ...] = ("GET",), admin: bool = False):
    def deco(fn):
        async def view(request):
            try:
                if admin:
                    require_admin(request)
                _check_common_query(request)
                raw = await request.body()
                try:
                    body = json.loads(raw) if raw else {}
                except ValueError:
                    raise ApiError(400, "请求体不是合法 JSON")
                if not isinstance(body, dict):
                    raise ApiError(400, "请求体必须是 JSON 对象")
                # P11 multi 模式：把当前会话的 owner 绑到请求上下文，db 层自动隔离。
                # single 模式没有 owner_id，db.owner_scope(None) 等价于不过滤。
                owner_id, write_owner = request_owner(request)
                with db.owner_scope(owner_id, write_owner=write_owner):
                    out = await run_in_threadpool(fn, request, body)
                    if isinstance(out, Response):
                        return out
                    return JSONResponse(out)
            except ApiError as e:
                return JSONResponse({"detail": e.message}, status_code=e.status)
            except Exception:
                # F76：没预料到的异常最终是 500，把方法和路径连同异常栈记进运行日志（日志写盘前会脱敏）。
                # 不记请求体和查询串：里面可能有凭据。
                # 错误响应一致性：统一回 JSON {"detail": ...}，不再把 Starlette 的 text/plain 裸 500 透给面板。
                runlog.exception("api", f"{request.method} {request.url.path} 未处理异常")
                return JSONResponse({"detail": "服务器内部错误，已记录运行日志"}, status_code=500)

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


# CSV 导出接口的 days 参数上限：超过这个值会做全表扫描，且日期推算会溢出（曾报 500 OverflowError）。
MAX_EXPORT_DAYS = 3650
_CSV_DAYS_PATHS = frozenset({"/api/tasks/runs.csv", "/api/checkins.csv", "/api/credits/ledger.csv"})


def _check_common_query(request) -> None:
    """对所有 @endpoint 统一生效的公共查询参数校验（目前是 CSV 导出的 days 范围）。

    放在装饰器里而不是各路由里：checkins.py / credits 的 CSV 端点不在本批改动范围，但同样会
    受 days 溢出影响，这里集中拦一次（只做参数校验，不改任何业务口径）。
    """
    if request.url.path not in _CSV_DAYS_PATHS:
        return
    raw = request.query_params.get("days")
    if raw is None or raw == "":
        return
    try:
        days = int(raw)
    except ValueError:
        raise ApiError(422, "days 必须是整数")
    if not 0 <= days <= MAX_EXPORT_DAYS:
        raise ApiError(422, f"days 要在 0 到 {MAX_EXPORT_DAYS} 之间（0 = 不限）")


def query_limit(request, default: int = 100, maximum: int = 200, name: str = "limit") -> int:
    """分页 limit：缺省返回默认上限；非正整数 422；超过上限钳到上限（不报错）。"""
    value = query_int(request, name)
    if value is None:
        return min(default, maximum)
    if value < 1:
        raise ApiError(422, f"{name} 必须是正整数")
    return min(value, maximum)


def query_offset(request, name: str = "offset") -> int:
    """分页 offset：缺省 0；负数 / 非整数 422。"""
    value = query_int(request, name)
    if value is None:
        return 0
    if value < 0:
        raise ApiError(422, f"{name} 不能为负数")
    return value


# 凭据类字段名（小写）：API 输出兜底脱敏用。历史脏库 / 备份还原 / 老版本运行记录里的 detail_json /
# results_json 可能夹带 token、cookie 等字段，这类键的值在出口一律抹成 ***（不改库里的原始数据）。
_CREDENTIAL_KEYS = frozenset({
    "token", "access_token", "accesstoken", "access-token", "refresh_token", "refreshtoken", "refresh-token",
    "id_token", "api_key", "apikey", "api-key", "secret", "secret_key", "client_secret", "app_secret",
    "private_key", "password", "passwd", "pwd", "cookie", "cookies", "authorization",
    "credential", "credential_ref", "credential_update", "credential_json"})


def redact_payload(value):
    """API 出口兜底脱敏：敏感键名的值一律抹成 ***，其余字符串过 runlog.redact（JWT / Bearer / k=v 等）。"""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if str(key).lower() in _CREDENTIAL_KEYS:
                out[key] = "***"
            else:
                out[key] = redact_payload(item)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_payload(item) for item in value]
    return value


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
