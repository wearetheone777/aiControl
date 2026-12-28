"""网关路由与流式转发。

一条请求的走法：鉴权 → 归一 → 按池顺序选号 → 占并发名额 → 连上游 → 事件流按出口协议转发 →
用量落库。上游出错时按 pool.on_upstream_error 的表处置（冷却 / 换号 / 禁用 / 整池冷却）。

两条纪律：
  · **首字已经发给调用方之后不再换号**：那时重发会让调用方看到两段拼接的答复；
  · 上游断流要下发一个明确的错误事件再收尾，不留半截流让调用方干等；空闲按
    gateway_keepalive_seconds 发 SSE 注释帧，连接不会被中间设备判定死掉。

流式响应要一直占着那个账号的并发名额，所以连接的关闭、名额的释放、用量的落库都放在
流生成器的 finally 里，而不是在返回响应的时候。
"""
from __future__ import annotations

import asyncio
import dataclasses
import ipaddress
import json
import secrets
import time

import httpx
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from ..adapters import entries
from ..adapters.workbuddy import WorkBuddyAdapter
from ..services import httpdns, proxy_service, runlog
from .. import config, db
from . import internal, keys, pool, usage
from . import config as gw
from . import tooltext
from .upstreams import base as upstreams

CONNECT_TIMEOUT = 10.0
SENTINEL = object()

# 出站 TLS 用的 CA 上下文：进程内建一次、所有上游请求共用。
# httpx 默认每次构造客户端都会新建 SSLContext 并从 certifi 解析整份 CA 包；Windows（杀软 / 慢盘）上
# 实测每次 0.8–5 秒，而网关是**每个上游尝试**新建一个客户端——等于每个请求先白等几秒才发出去
# （端到端实测：本机上游毫秒级回包，网关侧仍要 5.3 秒）。缓存一份上下文，校验口径与 httpx 默认完全相同。
_verify_ctx = None
_verify_ctx_ready = False


def _verify_context():
    """与 httpx 默认同一份实现（certifi 根证书），只建一次；取不到就返回 None 走 httpx 自己的默认。"""
    global _verify_ctx, _verify_ctx_ready
    if not _verify_ctx_ready:
        _verify_ctx_ready = True
        try:
            _verify_ctx = httpx.create_ssl_context()
        except Exception:      # noqa: BLE001 —— 取不到 CA 包时退回 httpx 默认行为，不能让转发起不来
            _verify_ctx = None
    return _verify_ctx


def make_client(**kwargs):
    """每次调用新建一个异步客户端。测试里替换成带 MockTransport 的，就能用真 httpx 语义跑完整链路。

    没有显式指定 verify 时复用进程内那份 CA 上下文（见 _verify_context）；调用方显式传了就按它的。
    """
    if "verify" not in kwargs:
        ctx = _verify_context()
        if ctx is not None:
            kwargs["verify"] = ctx
    return httpx.AsyncClient(**kwargs)


class Refused(Exception):
    """在发出任何字节之前就能定性的失败：直接回状态码。"""

    def __init__(self, status: int, message: str, code: str = "gateway_error"):
        super().__init__(message)
        self.status, self.message, self.code = status, message, code


def routes() -> list[Route]:
    return [Route("/gateway/v1/models", models, methods=["GET"]),
            Route("/gateway/v1/chat/completions", chat, methods=["POST"]),
            Route("/gateway/v1/messages", messages, methods=["POST"]),
            Route("/gateway/v1/responses", responses, methods=["POST"]),
            Route("/gateway/v1/messages/count_tokens", count_tokens, methods=["POST"])]


# ---------------------------------------------------------------- 鉴权与开关
def authorize(request) -> dict | None:
    if not gw.enabled():
        raise Refused(404, "API 网关未开启：在面板「API 网关」页打开后再用", "gateway_disabled")
    peer = getattr(getattr(request, "client", None), "host", "") or ""
    if gw.ip_blocked(peer):
        raise Refused(403, "来源 IP 在网关 IP 黑名单里", "ip_blocked")
    if not gw.ip_allowed(peer):
        raise Refused(403, "来源 IP 不在网关 IP 白名单里", "ip_not_allowed")
    token = request.headers.get("authorization") or request.query_params.get("api_key") or ""
    if not str(token).strip():
        # 多用户模式不允许匿名使用网关：即使只监听回环，也要先建 Key
        if config.AUTH_MODE != "multi" and gw.listen_is_loopback() and not keys.has_any():
            return None                      # 只监听本机且没建过 Key：零门槛
        raise keys.KeyAuthError(401, "缺少网关 Key：在 Authorization: Bearer 里带上面板生成的 Key")
    key = keys.verify(token)
    _owner_of(key)       # multi 下缺归属立即 403 拒绝；single 校验并按既定口径回落 0
    return key


def client_ip_of(request) -> str:
    """调用方来源 IP：直连对端是回环 / 私网时采信 X-Forwarded-For 首段，否则用 TCP 对端地址。

    与 wb2api-panel 的 security.ip_blacklist 判定口径一致：只在本机反代（Caddy / nginx 同机）后面
    才认转发头，否则一行 header 就能伪造来源。只用于请求日志记录，不改变白名单 / 黑名单的判定。
    """
    peer = getattr(getattr(request, "client", None), "host", "") or ""
    forwarded = str(request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if not forwarded:
        return peer
    try:
        addr = ipaddress.ip_address(peer.split("%", 1)[0])
    except ValueError:
        return peer
    if addr.is_loopback or addr.is_private:
        return forwarded[:64]
    return peer



def _owner_of(key) -> int | None:
    """网关 Key 的归属 owner_id。

    multi 模式下 Key 必须有有效归属（>0）：缺失即 Refused(403, missing_owner)，不再回落 None
    （None 会让用量记录 / 告警写入退化成无归属或查全部）；single 模式按既定口径回落 owner 0。
    """
    value = None
    if isinstance(key, dict):
        value = key.get("owner_id")
    elif key is not None:
        try:
            value = key["owner_id"]
        except (KeyError, IndexError, TypeError):
            value = None
    if value is not None and str(value).strip() != "":
        try:
            owner = int(value)
        except (TypeError, ValueError):
            owner = 0
        if owner > 0:
            return owner
    if config.AUTH_MODE == "multi":
        raise Refused(403, "网关 Key 缺少有效的用户归属，拒绝访问", "missing_owner")
    return 0


def _error(protocol: str, message: str, code: str, status: int) -> Response:
    # 审计补（2026-12-25）：错误体统一过脱敏——上游把 Authorization / Bearer / JWT 原文回进
    # 错误文字时，不把凭据回显给调用方；普通文案（invariant 等）不受影响。截断防超长回显。
    safe = runlog.redact(str(message or ""))[:500]
    if protocol == "anthropic":
        return JSONResponse({"type": "error", "error": {"type": code, "message": safe}}, status_code=status)
    return JSONResponse(internal.error_body(safe, code, status), status_code=status)


def pool_order(req: internal.ChatRequest, key=None) -> list[str]:
    """这次请求按什么顺序试哪些池：模型前缀 > 模型路由表 > 全局顺序；子 Key 的池范围在这里求交。"""
    all_pools = upstreams.available_pools()
    registered = [name for name in all_pools if keys.allows_pool(key, name)]
    if req.pool and req.pool in all_pools:
        return [req.pool] if req.pool in registered else []
    override = gw.route_for(req.model).get("pool") or ""
    order = [str(p).strip().lower() for p in (gw.get("gateway_pool_order") or [])]
    pools = ([override] if override in registered else []) + [p for p in order if p in registered]
    return pools or registered


# ---------------------------------------------------------------- 路由入口
async def models(request):
    try:
        key = authorize(request)
    except (keys.KeyAuthError, Refused) as e:
        return _error("openai", e.message, getattr(e, "code", "invalid_api_key"), e.status)
    return JSONResponse({"object": "list", "data": _model_list(key)})


async def chat(request):
    return await _dispatch(request, "openai")


async def messages(request):
    return await _dispatch(request, "anthropic")


async def responses(request):
    return await _dispatch(request, "codex")


async def count_tokens(request):
    """Anthropic 客户端会先问一次 token 数：给个粗略估计，别让请求卡在缺路由上。"""
    try:
        authorize(request)
    except (keys.KeyAuthError, Refused) as e:
        return _error("anthropic", e.message, getattr(e, "code", "invalid_api_key"), e.status)
    try:
        body = await _json(request)
    except Refused as e:                 # 请求体不是合法 JSON：和另外三条路由一样回 400，不是 500
        return _error("anthropic", e.message, e.code, e.status)
    if not isinstance(body, dict):
        # 审计补：数组 / 标量 JSON 以前这里 body.get 会 AttributeError 500
        return _error("anthropic", "请求体必须是 JSON 对象", "invalid_request", 400)
    text = json.dumps(body.get("messages") or [], ensure_ascii=False)
    return JSONResponse({"input_tokens": max(1, len(text) // 3)})


async def _json(request):
    raw = await request.body()
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        raise Refused(400, "请求体不是合法 JSON", "invalid_request") from None


def _model_list(key=None) -> list[dict]:
    out = []
    for name in upstreams.available_pools():
        if not keys.allows_pool(key, name):
            continue
        out.append({"id": name, "object": "model", "created": int(time.time()), "owned_by": name})
        # 上游声明了内置模型清单的（如百度搭子云端网关），也一并列出来
        for model_name in getattr(upstreams.get(name), "MODELS", ()) or ():
            out.append({"id": f"{name}/{model_name}", "object": "model", "created": int(time.time()),
                        "owned_by": name})
        for account in pool.candidates(name, key)[:1]:
            out.append({"id": f"{name}/{account.get('model') or 'default'}", "object": "model",
                        "created": int(time.time()), "owned_by": name})
    # 模型路由里的公开模型名也列出来：客户端在 /v1/models 里就能看到可用的别名
    for name, target in (gw.get("gateway_model_routes") or {}).items():
        owner_name = target.get("pool") if isinstance(target, dict) else str(target or "")
        if owner_name and not keys.allows_pool(key, owner_name):
            continue
        out.append({"id": name, "object": "model", "created": int(time.time()),
                    "owned_by": owner_name or "gateway", **gw.route_caps(name)})
    out = [item for item in out
           if keys.allows_model(key, item["id"], item["owned_by"] if item["owned_by"] in upstreams.available_pools() else "")]
    # 子 Key 显式列出的模型名（不含通配）即使没有可用账号也列出来，客户端能看到自己能调什么
    for pattern in keys.model_patterns(key):
        if "*" in pattern or any(item["id"] == pattern for item in out):
            continue
        owner_name = pattern.split("/", 1)[0] if "/" in pattern else ""
        if owner_name and not keys.allows_pool(key, owner_name):
            continue
        out.append({"id": pattern, "object": "model", "created": int(time.time()),
                    "owned_by": owner_name or "gateway"})
    return out or [{"id": "none", "object": "model", "created": int(time.time()), "owned_by": "gateway"}]


# ---------------------------------------------------------------- 主流程
def _summary(trace_id: str, protocol: str, req, response) -> None:
    """审计补（2026-12-25）：每次网关请求写一条运行日志摘要，便于按 trace 定位。

    只写元数据：trace / 协议 / 模型（redact 后）/ HTTP 状态 / 命中的池 / 耗时。
    绝不写请求体、Authorization、Cookie、消息正文；日志写失败吞掉，不影响响应。
    """
    try:
        status = int(getattr(response, "status_code", 0) or 0)
        ms = 0
        if req is not None:
            ms = int((time.monotonic() - getattr(req, "_started", time.monotonic())) * 1000)
        model = runlog.redact(str(getattr(req, "model", "") or ""))[:80] if req is not None else ""
        hit_pool = str(getattr(req, "_pool", "") or getattr(req, "pool", "") or "") if req is not None else ""
        account = getattr(req, "_account_id", None) if req is not None else None
        runlog.info("gateway", f"trace={trace_id} proto={protocol} model={model or '-'} "
                               f"pool={hit_pool or '-'} account={account if account is not None else '-'} "
                               f"status={status} ms={ms}")
    except Exception:
        pass


async def _dispatch(request, protocol: str) -> Response:
    """每个调用方请求一个 trace：换号重试的多次上游尝试共用它，响应头 X-AIC-Trace 也带同一个值，
    面板「失败诊断」和请求日志按 trace 就能把一条请求的多次尝试串起来（P0-1）。"""
    trace_id = secrets.token_hex(4)
    if hasattr(request, "scope"):
        request.scope["_gateway_req"] = None
    response = await _dispatch_traced(request, protocol, trace_id)
    req = request.scope.get("_gateway_req") if hasattr(request, "scope") else None
    try:
        response.headers["X-AIC-Trace"] = trace_id
    except (AttributeError, TypeError):
        pass
    _summary(trace_id, protocol, req, response)
    return response


async def _dispatch_traced(request, protocol: str, trace_id: str) -> Response:
    try:
        key = authorize(request)
        body = await _json(request)
        req = internal.normalize(body, protocol, request.headers)
        req.trace_id = trace_id
        req.client_ip = client_ip_of(request)
        req.user_agent = str(request.headers.get("user-agent") or "")[:200]
        req._started = time.monotonic()
        if hasattr(request, "scope"):
            request.scope["_gateway_req"] = req
    except internal.BadRequest as e:
        return _error(protocol, str(e), "invalid_request", 400)
    except keys.KeyAuthError as e:
        return _error(protocol, e.message, "invalid_api_key", e.status)
    except Refused as e:
        return _error(protocol, e.message, e.code, e.status)

    route = gw.route_for(req.model)
    if route.get("model"):
        req.upstream_model = route["model"]          # 上游用真实模型名；响应与用量仍记公开模型名
    if not keys.allows_model(key, req.model, req.pool):
        return _error(protocol, f"这个网关 Key 不允许使用模型：{req.model}", "model_not_allowed", 403)
    if req.session_hint:
        # F45：客户端没带会话标识——按 Key + 线索派生稳定 id，同一个终端用户的请求才会粘在同一个账号上
        req.session_key = pool.derive_session_id((key or {}).get("id"), req.session_hint)
    if req.pool and req.pool in upstreams.available_pools() and not keys.allows_pool(key, req.pool):
        return _error(protocol, f"这个网关 Key 不允许使用池：{req.pool}", "pool_not_allowed", 403)
    owner = _owner_of(key)
    attempts = max(1, int(gw.get("gateway_max_switches") or 0) + 1)
    tried: list[int] = []
    last = {"message": "没有可用的账号", "status": 503}
    rule_hit: dict = {}
    tried_set: set[int] = set()
    budget_done = False
    for name in pool_order(req, key):
        if budget_done:
            break
        upstream = upstreams.get(name)
        ready, wait = pool.pool_ready(name)
        if not ready:
            last = {"message": f"{name} 池在冷却中（{int(wait)} 秒后恢复）", "status": 503}
            continue
        # 换号预算是全局共享的（gateway_max_switches = 一个请求最多换几个账号），按真正发起的尝试计数；
        # pick 重复选中本轮已试账号或占不到并发名额时，在池内排除重选有限次，不直接放弃池里其余候选。
        while len(tried) < attempts:
            picked = None
            for _ in range(len(tried_set) + 8):
                cand = pool.pick(name, key, req.model_for_upstream, req.session_key)
                if not cand:
                    break
                cid = int(cand["id"])
                if cid in tried_set:
                    continue
                if not pool.acquire(cid):
                    continue
                picked = cand
                break
            if picked is None:
                # 无候选（或本池剩余候选都拿不到名额）时，检查是否候选全被模型规则挡住
                info = pool.rule_block(name, key, req.model_for_upstream)
                if info and not rule_hit:
                    rule_hit = info
                break
            account_id = int(picked["id"])
            tried.append(account_id)
            tried_set.add(account_id)
            outcome = await _attempt(upstream, name, account_id, req, protocol, key)
            if outcome.get("response") is not None:
                return outcome["response"]
            if outcome.get("disable"):
                _mark(account_id, "restricted", outcome.get("message", ""))
            if outcome.get("expire"):
                _mark(account_id, "expired", outcome.get("message", ""))
            if outcome.get("alert"):
                with db.owner_scope(owner):
                    _alert(name, account_id, outcome["alert"], outcome.get("message", ""))
            if outcome.get("fatal"):
                return _error(protocol, outcome.get("message", ""), outcome.get("code", "upstream_error"),
                              outcome.get("status", 502))
            last = {"message": outcome.get("message", ""), "status": outcome.get("status", 502)}
        if len(tried) >= attempts:
            budget_done = True
    if rule_hit:
        return _error(protocol, f"模型 {req.model} 被账号级模型规则挡住（{rule_hit.get('hint', '')}）："
                                f"换一个模型，或在面板「API 网关 → 模型规则」里调整", "model_not_allowed", 400)
    return _error(protocol, f"网关没有可用账号：{last['message']}", "no_available_account", 503)


# 这些头由 HTTP 客户端 / 上游签名管着，不允许从面板里塞（改了会破坏签名或请求本身）
RESERVED_OUTBOUND_HEADERS = {"host", "content-length", "transfer-encoding", "connection"}


def _entry_urls(upstream, ctx, prepared):
    """F43：登记了入口的池（目前是 WorkBuddy）按入口健康给出 [(base, url), ...]。

    没登记入口的池返回 (None, [("", prepared.url)])，和引入入口主备之前完全一样。
    """
    plan_of = getattr(upstream, "entry_plan", None)
    plan = plan_of(ctx, prepared) if plan_of else None
    if not plan:
        return None, [("", prepared.url)]
    platform, edition, bases, suffix = plan
    return plan, [(base, base + suffix) for base in entries.candidates(platform, edition, bases)]


def _entry_report(plan, url, resp=None, failure: str = "") -> None:
    """F43：把一次入口尝试的结果回报给入口熔断状态。plan 为 None 时什么都不做。"""
    if not plan:
        return
    platform, edition, _bases, suffix = plan
    base = url[:-len(suffix)] if suffix and url.endswith(suffix) else url
    if failure:
        entries.note_failure(platform, edition, base, failure)
    elif resp is not None and resp.status_code in entries.DOWN_STATUSES:
        entries.note_failure(platform, edition, base, f"HTTP {resp.status_code}")
    elif resp is not None:
        entries.note_success(platform, edition, base)


def _with_extra_headers(headers: dict) -> dict:
    """F51：补上面板配置的自定义出站头（如 X-Private-Data）。

    上游适配器已经设置的同名头一律不覆盖（大小写不敏感）：Authorization、签名过的头、协议必需的头
    都以适配器为准。适配器设置的头放在后面，即使同名也是适配器的值生效。
    """
    extra = gw.extra_headers()
    if not extra:
        return headers
    taken = {str(name).lower() for name in headers} | RESERVED_OUTBOUND_HEADERS
    return {name: value for name, value in extra.items() if name.lower() not in taken} | dict(headers)


def _usage_for_record(acc) -> dict:
    """P1-5：落库用用量——上游 usage 报了 reasoning 就原样取（即使 0 也标 direct）；
    没报但有思考链文本时按文本估算并标 reasoning_estimated=True。"""
    numbers = dict(acc.usage or {})
    reported = bool(numbers.get("reasoning_reported"))
    direct = max(0, int(numbers.get("reasoning") or 0))
    if reported or direct > 0:
        numbers["reasoning"] = direct
        numbers["reasoning_estimated"] = False
    else:
        estimated = int(getattr(acc, "reasoning_estimate", 0) or 0)
        if estimated > 0:
            numbers["reasoning"] = estimated
            numbers["reasoning_estimated"] = True
    numbers.pop("reasoning_reported", None)
    return numbers


def _over_reasoning_budget(acc, budget: int, chunk) -> bool:
    """P1-5：累计推理估算 + 本帧思考链是否超过预算（超了就整帧丢弃，不下发也不并入答复）。"""
    if budget <= 0 or not getattr(chunk, "reasoning", ""):
        return False
    return acc.reasoning_estimate + internal.estimate_reasoning_tokens(chunk.reasoning) > budget


async def _attempt(upstream, pool_name: str, account_id: int, req, protocol: str, key) -> dict:
    """对一个账号试一次。返回 {"response": Response|None} 或失败信息 + 处置决定。

    上游若提供 prepare_async（如百度搭子要先换 app token），先异步准备请求；上游若提供
    invalidate_token（令牌可刷新），chat 401 时作废令牌并对同一账号重试一次（仍占着并发名额）。
    P1-5 护栏（默认全关）：默认推理档位只对声明 supports_reasoning_effort 的上游注入；
    推理 token 预算与单请求总超时在这里读取一次，透传给非流式 / 流式两条路径。
    """
    acc = internal.Accumulator()
    # 审计补：留给 _summary 写诊断摘要（命中的池 / 账号），失败换号时记录最后一次尝试
    req._pool = pool_name
    req._account_id = account_id
    timeout = float(gw.get("gateway_timeout_seconds") or 180)
    effort_default = str(gw.get("gateway_reasoning_effort_default") or "")
    if effort_default and not req.effort and getattr(upstream, "supports_reasoning_effort", False):
        req = dataclasses.replace(req, effort=effort_default)
    budget = max(0, int(gw.get("gateway_reasoning_token_budget") or 0))
    request_timeout = max(0.0, float(gw.get("gateway_request_timeout_s") or 0))
    refreshed = False
    while True:
        try:
            row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
            ctx = upstream.load(row)
            if hasattr(upstream, "prepare_async"):
                prepared = await upstream.prepare_async(ctx, req)
            else:
                prepared = upstream.prepare(ctx, req)
            prepared.headers = _with_extra_headers(prepared.headers)
        except upstreams.UpstreamError as e:
            pool.release(account_id)
            return await _fail(upstream, pool_name, account_id, req, protocol, key, acc, e)
        except Exception as e:
            runlog.exception("gateway", f"{pool_name} 账号 #{account_id} 的凭据读不出来")   # 异常栈进运行日志（落盘前脱敏）
            pool.release(account_id)
            return {"message": f"账号 #{account_id} 的凭据读不出来（{type(e).__name__}）", "status": 400,
                    "code": "no_credential"}

        client_options = {"timeout": httpx.Timeout(timeout, connect=CONNECT_TIMEOUT)}
        proxy_url = proxy_service.for_account(row)
        if proxy_url:
            client_options["proxy"] = proxy_url
        client = None
        ctx_holder = None
        resp = None
        try:
            payload = ({"content": prepared.body_bytes} if prepared.body_bytes is not None
                       else {"json": prepared.body})
            plan, urls = _entry_urls(upstream, ctx, prepared)
            last_connect_error = None
            for _base, url in urls:
                client = make_client(**client_options)
                # F43 补 HTTPDNS：直连账号先用 DoH 把上游域名解析成 IP 再连（Host / SNI 仍是原域名）；
                # 绑了出站代理的账号交给代理解析，DoH 查询放到线程里做，不堵事件循环
                req_url, req_headers, req_ext = url, prepared.headers, None
                if not proxy_url:
                    req_url, req_headers, req_ext = await asyncio.to_thread(
                        httpdns.rewrite, url, prepared.headers)
                if req_ext:
                    ctx_holder = client.stream("POST", req_url, headers=req_headers, extensions=req_ext, **payload)
                else:
                    ctx_holder = client.stream("POST", req_url, headers=req_headers, **payload)
                try:
                    resp = await ctx_holder.__aenter__()
                except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                    # F43：连接没建起来 = 请求肯定没送达，记入口故障后换下一个健康入口再试
                    last_connect_error = e
                    _entry_report(plan, url, failure=f"{type(e).__name__}: {e}")
                    await _close(ctx_holder, client)
                    client, ctx_holder = None, None
                    continue
                except httpx.HTTPError as e:
                    # 可能已经送达（读超时 / 连接中断）：不换入口重发，只记故障让后续请求避开
                    _entry_report(plan, url, failure=f"{type(e).__name__}: {e}")
                    raise
                _entry_report(plan, url, resp=resp)
                break
            if resp is None:
                raise last_connect_error or httpx.ConnectError("没有可用的入口")
            if (resp.status_code == 401 and not refreshed and hasattr(upstream, "invalidate_token")):
                # 令牌可能被服务端提前作废（同账号在别处登录等）：换新令牌后同账号再试一次
                await _drain(resp)
                await _close(ctx_holder, client)
                upstream.invalidate_token(account_id)
                refreshed = True
                continue
            if resp.status_code >= 400:
                payload, text = await _drain(resp)
                await _close(ctx_holder, client)
                pool.release(account_id)
                raise upstreams.UpstreamError(_reason(payload, text, resp.status_code),
                                              status=_status_of(payload, resp.status_code),
                                              code=str((payload or {}).get("code") or resp.status_code),
                                              retry_after=_retry_after(resp), upstream_status=resp.status_code)
            parser = upstream.parser()
            queue: asyncio.Queue = asyncio.Queue()
            task = asyncio.create_task(_pump(resp, queue))
            break
        except upstreams.UpstreamError as e:
            return await _fail(upstream, pool_name, account_id, req, protocol, key, acc, e)
        except httpx.HTTPError as e:
            await _close(ctx_holder, client)
            pool.release(account_id)
            return await _fail(upstream, pool_name, account_id, req, protocol, key, acc,
                               upstreams.UpstreamError(f"连不上上游（{type(e).__name__}）", code="network"))
        except Exception as e:
            await _close(ctx_holder, client)
            pool.release(account_id)
            runlog.exception("gateway", f"{pool_name} 账号 #{account_id} 网关内部错误")   # 异常栈进运行日志（落盘前脱敏）
            return await _fail(upstream, pool_name, account_id, req, protocol, key, acc,
                               upstreams.UpstreamError(f"网关内部错误（{type(e).__name__}: {e}）", status=500,
                                                       code="internal"))

    if not req.stream:
        error = None
        truncated = False
        timed_out = False
        deadline = time.monotonic() + request_timeout if request_timeout > 0 else None
        try:
            while True:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    item = await asyncio.wait_for(queue.get(), timeout=remaining)
                else:
                    item = await queue.get()
                if item is SENTINEL:
                    break
                if isinstance(item, Exception):
                    error = upstreams.UpstreamError(f"上游连接中断：{type(item).__name__}", code="network")
                    break
                for chunk in parser.feed(item):
                    if _over_reasoning_budget(acc, budget, chunk):
                        acc.finish = "length"
                        truncated = True
                        break
                    acc.add(chunk)
                if truncated:
                    break
            if not truncated and not timed_out:
                for chunk in parser.finish():
                    if _over_reasoning_budget(acc, budget, chunk):
                        acc.finish = "length"
                        truncated = True
                        break
                    acc.add(chunk)
        except asyncio.TimeoutError:
            timed_out = True
        except upstreams.UpstreamError as e:
            error = e
        finally:
            await _close(ctx_holder, client, task)
            pool.release(account_id)
        if timed_out:
            message = f"请求超时（超过 {request_timeout:g} 秒）"
            usage.record(pool_name, req.model, account_id, (key or {}).get("id"), protocol, False, "failed",
                         "timeout", message, usage=_usage_for_record(acc), ms=acc.elapsed_ms,
                         ttft_ms=acc.first_token_ms, owner_id=_owner_of(key),
                         trace_id=getattr(req, "trace_id", ""), client_ip=getattr(req, "client_ip", ""),
                         user_agent=getattr(req, "user_agent", ""))
            return {"message": message, "status": 504, "code": "timeout", "switch": False,
                    "disable": False, "alert": "", "fatal": True}
        if error is not None:
            return await _fail(upstream, pool_name, account_id, req, protocol, key, acc, error)
        if not acc.saw_frame:
            return await _fail(upstream, pool_name, account_id, req, protocol, key, acc,
                               upstreams.UpstreamError("上游返回了空内容", status=599, code="empty"))
        pool.note_success(account_id, pool_name, req.model_for_upstream)
        usage.record(pool_name, req.model, account_id, (key or {}).get("id"), protocol, False, "ok",
                     code="reasoning_budget" if truncated else "", usage=_usage_for_record(acc),
                     ms=acc.elapsed_ms, ttft_ms=acc.first_token_ms, owner_id=_owner_of(key),
                     trace_id=getattr(req, "trace_id", ""), client_ip=getattr(req, "client_ip", ""),
                     user_agent=getattr(req, "user_agent", ""))
        return {"response": _complete(protocol, req, acc)}

    generator = _stream_out(upstream, pool_name, account_id, req, protocol, key, acc, parser, queue, task,
                            ctx_holder, client, budget=budget, request_timeout=request_timeout)
    return {"response": StreamingResponse(generator, media_type="text/event-stream",
                                          headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})}


async def _fail(upstream, pool_name, account_id, req, protocol, key, acc, error) -> dict:
    decision = pool.on_upstream_error(pool_name, account_id, getattr(error, "upstream_status", error.status) or 502,
                                      getattr(error, "code", ""), float(getattr(error, "retry_after", 0) or 0),
                                      str(error), bool(getattr(error, "balance_exhausted", False)),
                                      model=req.model_for_upstream)
    usage.record(pool_name, req.model, account_id, (key or {}).get("id"), protocol, req.stream, "failed",
                 getattr(error, "code", ""), str(error), ms=acc.elapsed_ms, owner_id=_owner_of(key),
                 trace_id=getattr(req, "trace_id", ""), client_ip=getattr(req, "client_ip", ""),
                 user_agent=getattr(req, "user_agent", ""))
    return {"message": str(error), "status": error.status, "code": getattr(error, "code", ""),
            "switch": bool(decision.get("switch")), "disable": bool(decision.get("disable")),
            "alert": decision.get("alert") or "", "fatal": not decision.get("switch")}


async def _pump(resp, queue: asyncio.Queue) -> None:
    try:
        async for line in resp.aiter_lines():
            await queue.put(line)
    except Exception as e:
        await queue.put(e)
    finally:
        await queue.put(SENTINEL)


async def _close(ctx_holder, client, task=None) -> None:
    if task is not None:
        task.cancel()
    if ctx_holder is not None:
        try:
            await ctx_holder.__aexit__(None, None, None)
        except Exception:
            pass
    try:
        await client.aclose()
    except Exception:
        pass


async def _drain(resp):
    text = ""
    try:
        text = (await resp.aread()).decode("utf-8", "replace")
    except Exception:
        pass
    try:
        return json.loads(text), text
    except ValueError:
        return {}, text


def _reason(payload, text, status) -> str:
    if isinstance(payload, dict):
        for key in ("msg", "message", "error", "detail"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:200]
    return " ".join(str(text).split())[:200] or f"上游回了 HTTP {status}"


def _status_of(payload, status) -> int:
    code = str((payload or {}).get("code") or "") if isinstance(payload, dict) else ""
    if code == "11128":
        return 403
    if code == "11140":
        return 403
    return status


def _retry_after(resp) -> float:
    try:
        return float(resp.headers.get("retry-after") or 0)
    except ValueError:
        return 0.0


def _complete(protocol: str, req, acc) -> Response:
    _restore_tool_text(req, acc)
    numbers = acc.usage or {}
    if protocol == "anthropic":
        return JSONResponse(internal.anthropic_message(req.model, acc, numbers))
    if protocol == "codex":
        return JSONResponse(internal.codex_response(req.model, acc, numbers,
                                                    f"resp_{int(time.time() * 1000)}"))
    return JSONResponse(internal.openai_completion(req, acc, req.model))


def _restore_tool_text(req, acc) -> None:
    """F48：把"写在正文里的工具调用"还原成 tool_calls。

    只在请求自己声明了 tools 时做（没声明时正文里的 `<tool_call>` 就是普通文本）。还原后
    正文只留标记之外的内容；一个也没解析出来就什么都不动。
    """
    if not req.tools:
        return
    clean, calls = tooltext.restore(acc.content)
    if not calls:
        return
    acc.text = [clean] if clean else []
    base = (max(acc.tools) + 1) if acc.tools else 0
    for offset, call in enumerate(calls):
        acc.add(internal.Chunk(tool={"index": base + offset, "id": call["id"], "name": call["name"],
                                     "arguments_delta": call["arguments"]}))
    _finish_as_tool_calls(acc)


def _finish_as_tool_calls(acc) -> None:
    """还原出了调用：上游多半收尾成 stop / 空，出口如实改成 tool_calls（length 之类的保留）。"""
    if acc.finish in ("", "stop"):
        acc.finish = "tool_calls"


def _tool_frames(protocol: str, req, call: dict, open_tools: dict, next_index: int, created: int,
                 response_id: str):
    """把一个还原出来的调用拆成"开始 + 参数增量"两帧（上游本来就给 tool 时也是这个形状）。"""
    index = next_index
    chunks = [internal.Chunk(tool={"index": index, "id": call["id"], "name": call["name"], "arguments_delta": ""})]
    frames, next_index = _emit_tool(protocol, req, chunks[0].tool, open_tools, next_index, created, response_id)
    if call["arguments"]:
        tail = internal.Chunk(tool={"index": index, "arguments_delta": call["arguments"]})
        tail_frames, next_index = _emit_tool(protocol, req, tail.tool, open_tools, next_index, created, response_id)
        chunks.append(tail)
        frames = [*frames, *tail_frames]
    return chunks, frames, next_index


# ---------------------------------------------------------------- 流式出口
async def _stream_out(upstream, pool_name, account_id, req, protocol, key, acc, parser, queue, task,
                      ctx_holder, client, budget: int = 0, request_timeout: float = 0.0):
    """把上游事件翻成出口协议的事件序列；结束时释放名额、落用量、关掉连接。

    P1-5 护栏（默认 budget=0 / request_timeout=0 全关）：预算按累计思考链估算拦截，
    收尾给退出协议各自的 length 语义并落 code=reasoning_budget；总超时到点发明确错误。
    """
    idle = float(gw.get("gateway_keepalive_seconds") or 15)
    deadline = time.monotonic() + request_timeout if request_timeout > 0 else None
    created = int(time.time())
    response_id = f"resp_{created}{int(time.time() * 1000) % 1000}"
    sent_any = False
    failed = ""
    fail_code = ""
    truncated = False
    open_tools: dict[int, int] = {}
    next_index = 0
    # F48：请求声明了 tools 时，正文先过一道过滤器，把写成文本的工具调用扣下来还原
    text_filter = tooltext.StreamFilter() if req.tools else None
    restored_any = False
    try:
        if protocol == "anthropic":
            yield internal.anthropic_start(req.model)
        elif protocol == "codex":
            yield internal.codex_created(req.model, response_id)
            yield internal.codex_item_start({"type": "message", "role": "assistant", "content": []}, 0)
        else:
            yield internal.openai_first_chunk(req.model, created)
        while True:
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    failed = f"请求超时（超过 {request_timeout:g} 秒）"
                    fail_code = "timeout"
                    break
                wait = min(idle, remaining)
            else:
                wait = idle
            try:
                item = await asyncio.wait_for(queue.get(), timeout=wait)
            except asyncio.TimeoutError:
                if deadline is not None and time.monotonic() >= deadline:
                    failed = f"请求超时（超过 {request_timeout:g} 秒）"
                    fail_code = "timeout"
                    break
                yield internal.sse_comment("keep-alive")
                continue
            if item is SENTINEL:
                break
            if isinstance(item, Exception):
                failed = f"上游连接中断：{type(item).__name__}"
                break
            try:
                chunks = parser.feed(item)
            except upstreams.UpstreamError as e:
                failed = str(e)
                break
            for chunk in chunks:
                if chunk.done:
                    continue
                if _over_reasoning_budget(acc, budget, chunk):
                    acc.finish = "length"
                    truncated = True
                    break
                if text_filter is not None and chunk.text:
                    acc.add(internal.Chunk(reasoning=chunk.reasoning, usage=chunk.usage, finish=chunk.finish))
                    if chunk.reasoning:
                        yield _emit_reasoning(protocol, chunk.reasoning, req, created, response_id)
                    out_text, calls = text_filter.feed(chunk.text)
                    if out_text:
                        sent_any = True
                        yield _emit_text(protocol, out_text, req, created, response_id)
                    for call in calls:
                        sent_any = True
                        restored_any = True
                        pieces, frames, next_index = _tool_frames(protocol, req, call, open_tools, next_index,
                                                                  created, response_id)
                        for piece in pieces:
                            acc.add(piece)
                        for frame in frames:
                            yield frame
                    continue
                acc.add(chunk)
                if chunk.reasoning:
                    yield _emit_reasoning(protocol, chunk.reasoning, req, created, response_id)
                if chunk.text:
                    sent_any = True
                    yield _emit_text(protocol, chunk.text, req, created, response_id)
                if chunk.tool:
                    sent_any = True
                    frames, next_index = _emit_tool(protocol, req, chunk.tool, open_tools, next_index, created,
                                                    response_id)
                    for frame in frames:
                        yield frame
            if truncated:
                break
        if not truncated:
            for chunk in parser.finish():
                if _over_reasoning_budget(acc, budget, chunk):
                    acc.finish = "length"
                    truncated = True
                    break
                if text_filter is not None and chunk.text:
                    acc.add(internal.Chunk(reasoning=chunk.reasoning, usage=chunk.usage, finish=chunk.finish))
                    if chunk.reasoning:
                        yield _emit_reasoning(protocol, chunk.reasoning, req, created, response_id)
                    out_text, calls = text_filter.feed(chunk.text)
                    if out_text:
                        yield _emit_text(protocol, out_text, req, created, response_id)
                    for call in calls:
                        restored_any = True
                        pieces, frames, next_index = _tool_frames(protocol, req, call, open_tools, next_index,
                                                                  created, response_id)
                        for piece in pieces:
                            acc.add(piece)
                        for frame in frames:
                            yield frame
                    continue
                acc.add(chunk)
                if chunk.reasoning:
                    yield _emit_reasoning(protocol, chunk.reasoning, req, created, response_id)
                if chunk.text:
                    yield _emit_text(protocol, chunk.text, req, created, response_id)
        if text_filter is not None and not truncated:
            tail_text, tail_calls = text_filter.finish()
            if tail_text:
                yield _emit_text(protocol, tail_text, req, created, response_id)
                acc.add(internal.Chunk(text=tail_text))
            for call in tail_calls:
                restored_any = True
                pieces, frames, next_index = _tool_frames(protocol, req, call, open_tools, next_index,
                                                          created, response_id)
                for piece in pieces:
                    acc.add(piece)
                for frame in frames:
                    yield frame
            if restored_any:
                _finish_as_tool_calls(acc)
        if truncated:
            acc.finish = "length"
        if failed:
            yield _stream_failure(protocol, failed, req, acc, created, response_id)
        elif not acc.saw_frame:
            yield _stream_failure(protocol, "上游返回了空内容", req, acc, created, response_id)
        else:
            yield _emit_end(protocol, req, acc, created, response_id)
    finally:
        pool.release(account_id)
        await _close(ctx_holder, client, task)
        if failed or not acc.saw_frame:
            usage.record(pool_name, req.model, account_id, (key or {}).get("id"), protocol, True, "failed",
                         fail_code or "stream", failed or "上游返回了空内容",
                         usage=_usage_for_record(acc) if fail_code == "timeout" else None,
                         ms=acc.elapsed_ms, ttft_ms=acc.first_token_ms,
                         trace_id=getattr(req, "trace_id", ""),
                         owner_id=_owner_of(key), client_ip=getattr(req, "client_ip", ""),
                         user_agent=getattr(req, "user_agent", ""))
        else:
            pool.note_success(account_id, pool_name, req.model_for_upstream)
            usage.record(pool_name, req.model, account_id, (key or {}).get("id"), protocol, True, "ok",
                         code="reasoning_budget" if truncated else "", usage=_usage_for_record(acc),
                         ms=acc.elapsed_ms, ttft_ms=acc.first_token_ms, owner_id=_owner_of(key),
                         trace_id=getattr(req, "trace_id", ""), client_ip=getattr(req, "client_ip", ""),
                         user_agent=getattr(req, "user_agent", ""))


def _emit_reasoning(protocol: str, text: str, req, created: int, response_id: str) -> str:
    """思考链增量：模型可能只出思考不出正文，不下发的话调用方会以为卡住。"""
    if protocol == "anthropic":
        return internal.anthropic_thinking_delta(text)
    if protocol == "codex":
        return internal.codex_reasoning_delta(response_id, text)
    return internal.openai_reasoning_chunk(req.model, text, created)


def _emit_text(protocol: str, text: str, req, created: int, response_id: str) -> str:
    if protocol == "anthropic":
        return internal.anthropic_text(req.model, text)
    if protocol == "codex":
        return internal.codex_text_delta(response_id, 0, text)
    return internal.openai_chunk(req.model, {"content": text}, "", None, created)


def _emit_tool(protocol: str, req, tool: dict, open_tools: dict, next_index: int, created: int,
               response_id: str) -> tuple[list, int]:
    """工具调用增量：同一个上游 index 第一次出现时要先发一帧"开始"。返回要下发的帧与下一个出口索引。"""
    source = int(tool.get("index") or 0)
    frames: list = []
    fresh = source not in open_tools
    if fresh:
        open_tools[source] = next_index
        next_index += 1
    out = open_tools[source]
    if protocol == "anthropic":
        if fresh:
            frames.append(internal.anthropic_tool_start(out, tool))
        if tool.get("arguments_delta"):
            frames.append(internal.anthropic_tool_delta(out, tool["arguments_delta"]))
    elif protocol == "codex":
        if fresh:
            frames.append(internal.codex_item_start({"type": "function_call", "call_id": tool.get("id") or "",
                                                     "name": tool.get("name") or "", "arguments": ""}, out))
        if tool.get("arguments_delta"):
            frames.append(_sse("response.function_call_arguments.delta",
                               {"type": "response.function_call_arguments.delta", "item_id": response_id,
                                "output_index": out, "delta": tool["arguments_delta"]}))
    else:
        call = {"index": out}
        if fresh:
            call.update({"id": tool.get("id") or f"call_{out}", "type": "function",
                         "function": {"name": tool.get("name") or "", "arguments": ""}})
        else:
            call.update({"function": {"arguments": tool.get("arguments_delta") or ""}})
        frames.append(internal.openai_chunk(req.model, {"tool_calls": [call]}, "", None, created))
    return frames, next_index


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _emit_end(protocol: str, req, acc, created: int, response_id: str) -> str:
    numbers = acc.usage or {}
    if protocol == "anthropic":
        return internal.anthropic_stop(acc, numbers)
    if protocol == "codex":
        return internal.codex_completed(req.model, acc, numbers, response_id)
    return internal.openai_final(req.model, acc.finish_reason, _openai_usage(numbers), created)


def _openai_usage(numbers: dict) -> dict | None:
    if not numbers:
        return None
    return {"prompt_tokens": int(numbers.get("input") or 0), "completion_tokens": int(numbers.get("output") or 0),
            "total_tokens": int(numbers.get("input") or 0) + int(numbers.get("output") or 0)}


def _stream_failure(protocol: str, message: str, req, acc, created: int, response_id: str) -> str:
    if protocol == "anthropic":
        return internal.anthropic_error(message)
    if protocol == "codex":
        return internal.codex_error(message)
    return internal.openai_error(message)


# ---------------------------------------------------------------- 副作用
def _mark(account_id: int, status: str, reason: str) -> None:
    """网关侧发现的账号问题落到账号状态上：与签到链路同一套口径，面板与待办都能看到。

    标成受限时同出口兄弟账号的关联冷却（F42 补）由 cs.mark_status 触发；on_upstream_error 那里已经触发过一次，
    同一个触发账号不会把倒计时续上去。
    """
    from ..services import checkin_service as cs
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    if row:
        cs.mark_status(row, status, reason or "网关请求被平台拒绝")


def _alert(pool_name: str, account_id: int, kind: str, message: str) -> None:
    from ..services import notifier
    if kind == "gateway_empty":
        notifier.emit("gateway_empty",
                      notifier.message(f"网关收到空响应（{pool_name} 池）",
                                       [f"账号 #{account_id} 这一次上游回了 200 但没有任何内容，已按失败处理并冷却一分钟",
                                        "这通常是平台侧的限流或风控表现；连续出现时请核对该账号在平台上的状态"],
                                       "warn"),
                      account_id=account_id)
        return
    if kind in ("no_session", "restricted"):
        row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
        if row:
            notifier.account_event(kind, row, message)
        return
    if kind == "gateway_blocked":
        # 去重键必须带日期：以前只有池名（gateway_blocked:workbuddy），同一个池这辈子只会告警一次——
        # 第一次触发之后就永久被去重，第二天又被拦也没人知道。现在「同一个池每天最多一条」。
        notifier.emit("gateway_blocked",
                      notifier.message(f"网关被风控拦截（{pool_name} 池）",
                                       [f"{pool_name} 池已冷却 10 分钟：{message}",
                                        "这是上游按请求指纹拦截非官方客户端，换账号、换模型都无效；"
                                        "反复触发可能导致账号被封"], "critical"),
                      dedup_key=f"gateway_blocked:{pool_name}|{config.today().isoformat()}")


async def refresh_account(account_id: int) -> bool:
    """401 之后先试着续期一次（复用适配器的续期逻辑），续上了就不把这个账号标死。"""
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    if not row or row["platform"] != WorkBuddyAdapter.platform_key:
        return False
    from .. import security
    from ..services import checkin_service as cs
    from ..switcher import sync as switcher_sync
    adapter = WorkBuddyAdapter(credential=security.decrypt(row["credential_ref"]))
    adapter.account_id = row["id"]
    # 客户端正在登录的账号由客户端续期，网关不抢轮换令牌（§3.9）
    adapter.allow_refresh = not switcher_sync.account_is_client_managed(row)
    result = await asyncio.get_event_loop().run_in_executor(None, adapter.refresh)
    if result.detail.get("credential_update"):
        cs.save_credential(row, result.detail["credential_update"])
        return True
    return False
