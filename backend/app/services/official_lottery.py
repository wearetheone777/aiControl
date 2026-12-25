"""百度搭子官方抽奖页（充能计划 /app/booster）的同源代理。

官方 H5 页面是 https://dumate.baidu.com/app/booster，页面与 /api/dumate/* 接口同源。
面板直接嵌官方页面会遇到两个问题：跨站 iframe 拿不到所选账号的登录态、我们的严格 CSP 会拦外部脚本。
这里由后端把官方 HTML 和 /api/dumate/* 转发到百度上游，并按所选账号注入 Cookie：
  - 浏览器里 iframe 地址是本地 /app/booster?account_id=...（同源）
  - 页面里的 /api/dumate/* 请求也落在本地，由本模块带上账号 Cookie 转发
  - 抽奖转盘、动效、中奖弹窗全部用官方页面自己的实现
账号 Cookie 只在后端使用，不下发到前端，也不写进页面 HTML。
"""
from __future__ import annotations

import json
import threading
import time
from urllib.parse import parse_qsl, urlencode

import httpx
from starlette.concurrency import run_in_threadpool
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from .. import config, db, security
from ..adapters import http as http_adapter
from ..adapters.badazi import BROWSER_UA, resolve_cookie
from ..web import request_owner
from . import proxy_service

ACCOUNT_COOKIE = "aic_official_acct"
PAGE_UPSTREAM = "https://dumate.baidu.com"
# 官方 H5 的 /api/dumate/* 在 console 域同样可用且通常更快；失败时回落 dumate 域
API_UPSTREAM = "https://console.bce.baidu.com"
API_FALLBACK_UPSTREAM = "https://dumate.baidu.com"
PAGE_PATH = "/app/booster"

_HOP_HEADERS = {
    "host", "cookie", "origin", "referer", "content-length", "connection", "keep-alive",
    "proxy-connection", "transfer-encoding", "upgrade", "accept-encoding", "sec-fetch-site",
    "sec-fetch-mode", "sec-fetch-dest", "sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform",
}


def _client(timeout: float = 30.0, account=None) -> httpx.Client:
    proxy = proxy_service.for_account(account) if account else None
    return httpx.Client(timeout=timeout, follow_redirects=False, verify=http_adapter._ssl_context(),
                        proxy=proxy)


def _account_by_id(value) -> dict | None:
    try:
        account_id = int(value)
    except (TypeError, ValueError):
        return None
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    if not row:
        return None
    account = dict(row)
    return account if account.get("platform") == "badazi" else None


def _default_account() -> dict | None:
    row = db.one("SELECT * FROM accounts WHERE platform = 'badazi' "
                 "ORDER BY CASE WHEN status = 'active' THEN 0 ELSE 1 END, id LIMIT 1")
    return dict(row) if row else None


def _pick_account(request, query_account_id=None) -> tuple[dict | None, bool]:
    """返回 (账号, 是否明确指定了不存在的账号)。优先 query，其次本地 cookie，最后默认第一个百度搭子账号。"""
    if query_account_id is not None and str(query_account_id).strip() != "":
        account = _account_by_id(query_account_id)
        return account, account is None
    cookie_id = request.cookies.get(ACCOUNT_COOKIE)
    if cookie_id:
        account = _account_by_id(cookie_id)
        if account:
            return account, False
    return _default_account(), False


def _credentials(account: dict) -> tuple[str, str] | None:
    try:
        text = security.decrypt(account.get("credential_ref") or "")
        cred = json.loads(text or "{}")
        if not isinstance(cred, dict):
            return None
        return resolve_cookie(cred)
    except Exception:
        return None


def _clean_query(request) -> str:
    # account_id 和前端防缓存参数只给本地代理用，不转给上游
    pairs = [(k, v) for k, v in parse_qsl(request.url.query, keep_blank_values=True)
             if k not in ("account_id", "_r")]
    return urlencode(pairs)


def _fetch_page(url: str, account=None) -> tuple[int, str, str]:
    with _client(20, account) as client:
        resp = client.get(url, headers={"User-Agent": BROWSER_UA, "Accept": "text/html,application/xhtml+xml"})
    return resp.status_code, resp.text, resp.headers.get("content-type", "text/html; charset=utf-8")


async def official_page(request):
    """本地 /app/booster：返回官方 H5 页面，并把所选百度搭子账号写进本地 cookie。"""
    if config.AUTH_MODE == "multi":
        # 防御性兜底：正常已由 TokenMiddleware 鉴权；直接调用/中间件顺序变化也不能裸奔
        if not getattr(request.state, "user", None):
            return HTMLResponse("<h3>请先登录后再使用官方抽奖页</h3>", status_code=401)
        owner_id, write_owner = request_owner(request)
        with db.owner_scope(owner_id, write_owner=write_owner):
            account, explicit_missing = _pick_account(request, request.query_params.get("account_id"))
    else:
        account, explicit_missing = _pick_account(request, request.query_params.get("account_id"))
    if explicit_missing:
        return HTMLResponse("<h3>账号不存在或不是百度搭子账号</h3>", status_code=404)
    if account:
        _start_prefetch(account)
    query = _clean_query(request)
    url = PAGE_UPSTREAM + request.url.path + (("?" + query) if query else "")
    try:
        status, html, content_type = await run_in_threadpool(_fetch_page, url, account)
    except Exception as e:
        return HTMLResponse(
            "<!doctype html><meta charset='utf-8'><body style='font-family:sans-serif;padding:24px'>"
            "<h3>百度搭子官方页面暂时打不开</h3>"
            f"<p>{type(e).__name__}: {e}</p>"
            "<p>可以稍后重试，或在新窗口打开 "
            "<a href='https://dumate.baidu.com/app/booster' target='_blank' rel='noopener'>官方抽奖页</a>。</p>"
            "</body>", status_code=502)
    response = HTMLResponse(html, status_code=status, media_type=content_type.split(";")[0] or "text/html")
    if account:
        response.set_cookie(ACCOUNT_COOKIE, str(account["id"]), max_age=30 * 24 * 3600, path="/",
                            samesite="lax", httponly=True)
    response.headers["Cache-Control"] = "no-store"
    return response


def _forward(method: str, path_query: str, headers: dict, body: bytes, account=None) -> httpx.Response:
    with _client(30, account) as client:
        resp = client.request(method, API_UPSTREAM + path_query, headers=headers, content=body or None)
        # dumate / console 两条域互为容灾；某个接口在一个域 404 / 裸 403 时换另一条域
        if resp.status_code in (403, 404):
            alt = {**headers, "Origin": API_FALLBACK_UPSTREAM,
                   "Referer": API_FALLBACK_UPSTREAM + "/dumate/enterprise/console"}
            retry = client.request(method, API_FALLBACK_UPSTREAM + path_query, headers=alt, content=body or None)
            if retry.status_code not in (403, 404):
                return retry
        return resp


# ---- 官方页只用来展示抽奖弹窗，读接口做短缓存 + 页面打开时并行预热，避免每次进页面都等 5~6 秒 ----
_CACHE: dict[tuple, tuple[float, int, str, bytes]] = {}
_INFLIGHT: dict[tuple, dict] = {}
_CACHE_LOCK = threading.Lock()


def _cache_ttl(method: str, path_query: str) -> int:
    if method != "GET":
        return 0
    path = path_query.split("?", 1)[0]
    if "/growth-plan/draw" in path:
        return 0                      # 抽奖次数/结果必须实时
    if path.endswith("/activity/growth-plan/tasks"):
        return 120
    if path.endswith("/user/info"):
        return 120
    if "/activity/status" in path:
        return 120
    if path.endswith("/growth-plan/modules") or path.endswith("/growth-plan/page/status"):
        return 300
    if path.endswith("/points/quota_overview"):
        return 20
    if path.endswith("/points/loginBonusInfo"):
        return 120
    if path.endswith("/system/featureControl"):
        return 300
    if path.endswith("/user/profile"):
        return 60
    if path.endswith("/cloudinit") or path.endswith("/location/ip"):
        return 300
    if path.endswith("/token/get"):
        return 60
    return 0


def _fetch_cached(account_id: int, method: str, path_query: str, headers: dict, body: bytes,
                  timeout: float = 35.0, account=None):
    """带短缓存与并发合并的上游请求：同一账号同一请求只打一次上游，页面预热与浏览器请求共享结果。"""
    ttl = _cache_ttl(method, path_query)
    key = (account_id, method, path_query)
    if ttl:
        with _CACHE_LOCK:
            item = _CACHE.get(key)
            if item and item[0] > time.time():
                return item[1], item[2], item[3]
    with _CACHE_LOCK:
        flight = _INFLIGHT.get(key)
        if flight is None:
            flight = {"event": threading.Event(), "result": None, "error": None}
            _INFLIGHT[key] = flight
            owner = True
        else:
            owner = False
    if not owner:
        if not flight["event"].wait(timeout):
            raise TimeoutError("等待预热请求超时")
        if flight["error"]:
            raise flight["error"]
        return flight["result"]
    try:
        if account is None:
            account = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
        upstream = _forward(method, path_query, headers, body, account)
        content_type = upstream.headers.get("content-type", "application/json; charset=utf-8")
        result = (upstream.status_code, content_type, upstream.content)
        flight["result"] = result
        if ttl and 200 <= upstream.status_code < 300:
            with _CACHE_LOCK:
                _CACHE[key] = (time.time() + ttl, result[0], result[1], result[2])
        return result
    except Exception as e:
        flight["error"] = e
        raise
    finally:
        with _CACHE_LOCK:
            _INFLIGHT.pop(key, None)
        flight["event"].set()


def _api_headers(account: dict, request_headers=None) -> dict | None:
    creds = _credentials(account)
    if not creds:
        return None
    cookie, csrf = creds
    headers = {}
    for key, value in (request_headers or {}).items():
        if key.lower() not in _HOP_HEADERS:
            headers[key] = value
    headers.update({
        "Cookie": cookie,
        "User-Agent": (request_headers or {}).get("user-agent") or BROWSER_UA,
        "Accept": (request_headers or {}).get("accept") or "application/json",
        "Referer": API_UPSTREAM + "/dumate/enterprise/console",
        "Origin": API_UPSTREAM,
    })
    if csrf:
        headers["csrftoken"] = csrf
    return headers


_PREFETCH_PATHS = (
    "/api/dumate/user/info",
    "/api/dumate/activity/status?activity_id=growth_plan_2026&activity_version=2",
    "/api/dumate/activity/growth-plan/tasks",
    "/api/dumate/activity/growth-plan/modules",
    "/api/dumate/activity/growth-plan/page/status",
    "/api/dumate/activity/growth-plan/draw/status?source=web",
    "/api/dumate/points/loginBonusInfo",
)


def _prefetch_account(account: dict) -> None:
    """页面一打开就并行拉官方首屏需要的只读数据，让浏览器稍后发起的同路径请求直接命中缓存/在途请求。"""
    headers = _api_headers(account)
    if not headers:
        return
    threads = []
    for path_query in _PREFETCH_PATHS:
        def run(pq=path_query):
            try:
                _fetch_cached(int(account["id"]), "GET", pq, dict(headers), b"", timeout=35, account=account)
            except Exception:
                pass
        t = threading.Thread(target=run, daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        t.join(timeout=1.0)


def _start_prefetch(account: dict) -> None:
    threading.Thread(target=_prefetch_account, args=(account,), daemon=True).start()


async def official_api(request):
    """代理官方 H5 发出的 /api/dumate/* 请求，按本地账号 cookie 注入登录态。"""
    if config.AUTH_MODE == "multi":
        if not getattr(request.state, "user", None):
            return JSONResponse({"code": 401, "success": False, "message": "会话无效或已过期，请重新登录"},
                                status_code=401)
        owner_id, write_owner = request_owner(request)
        with db.owner_scope(owner_id, write_owner=write_owner):
            account, _ = _pick_account(request, request.query_params.get("account_id"))
    else:
        account, _ = _pick_account(request, request.query_params.get("account_id"))
    if not account:
        return JSONResponse({"code": 401, "success": False, "message": "还没有可用的百度搭子账号"},
                            status_code=401)
    headers = _api_headers(account, request.headers)
    if not headers:
        return JSONResponse({"code": 401, "success": False, "message": "百度搭子账号凭据不可用"},
                            status_code=401)
    body = await request.body()
    path = request.url.path
    query = request.url.query
    path_query = path + (("?" + query) if query else "")
    # 任务列表只给外层「充能计划」页用；我们只展示抽奖弹窗，任务接口上游要 3~9 秒且会卡住首屏。
    # 直接返回空任务（不影响抽奖次数/转盘/中奖记录），同时后台拉一次真实数据进缓存。
    if request.method == "GET" and path.endswith("/activity/growth-plan/tasks"):
        key = (int(account["id"]), "GET", path_query)
        with _CACHE_LOCK:
            item = _CACHE.get(key)
        if item and item[0] > time.time():
            response = Response(content=item[3], status_code=item[1], media_type=item[2].split(";")[0])
            response.headers["Cache-Control"] = "no-store"
            return response
        threading.Thread(target=lambda: _fetch_cached(int(account["id"]), "GET", path_query,
                                                       dict(headers), b"", timeout=35, account=account),
                         daemon=True).start()
        return JSONResponse({"logId": "", "code": 0, "message": "", "success": True,
                             "result": {"groups": []}})
    try:
        status_code, content_type, content = await run_in_threadpool(
            _fetch_cached, int(account["id"]), request.method, path_query, headers, body, 35.0, account)
    except Exception as e:
        return JSONResponse({"code": 502, "success": False, "message": f"官方接口请求失败：{type(e).__name__}: {e}"},
                            status_code=502)
    response = Response(content=content, status_code=status_code,
                        media_type=content_type.split(";")[0] or "application/json")
    response.headers["Cache-Control"] = "no-store"
    return response


def routes() -> list[Route]:
    methods = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
    return [
        Route("/app", official_page, methods=["GET"]),
        Route("/app/{rest:path}", official_page, methods=["GET"]),
        Route("/api/dumate/{rest:path}", official_api, methods=methods),
        Route("/api/dumate-anonymous/{rest:path}", official_api, methods=methods),
    ]
