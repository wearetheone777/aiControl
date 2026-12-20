"""F53 补：主动模型配额探测（手动触发；会花一点点真实额度）。

已经有的：转发时观测到的 429 记「账号 × 模型」冷却（pool.on_upstream_error），成功只清该模型的冷却
（pool.note_success）。这里补上剩下那半：人点一下「测模型配额」，对指定账号逐个模型发一次最小请求
（`max_tokens=1` 的一句 "hi"），按上游回包给出每个模型现在能不能用，并把结论写回同一套冷却状态：

  - 有正常回帧 → 可用：清该账号该模型的冷却（pool.note_success）
  - 429 → 记该模型的冷却（pool.on_upstream_error(..., model=...)），Retry-After 照旧钳在 [60 秒, 7 天]
  - 401 / 403 / 余额耗尽 / 5xx → 和正常转发一样走账号级处置，并在账号状态上标失效 / 受限
  - 模型未注册 / 参数错（pool 认得的「模型问题」）→ 不算账号故障，不改冷却
  - 缺凭据 / 连不上 / 超时 / 本地异常 → 报 error，不改任何冷却状态

只手动触发（面板「测模型配额」按钮 / POST /api/gateway/pool-health/{id}/probe-models），不挂调度；
探测不计入网关用量与质量统计（不写 gateway_usage）。自动回归用假上游回放
（tests/test_gateway_quota_probe.py），真实调用不进 CI。
"""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta

import httpx

from .. import config, db
from ..services import httpdns, proxy_service
from . import config as gw
from . import internal, pool
from .upstreams import base as upstreams

MAX_MODELS = 10
RECENT_DAYS = 30


def _routes_for(pool_name: str) -> list[str]:
    """gateway_model_routes 里指向这个池的模型：对象形式带 model 时用上游真实名，否则用公开名。"""
    out: list[str] = []
    for name, target in (gw.get("gateway_model_routes") or {}).items():
        if isinstance(target, str):
            target_pool, model = target.strip().lower(), str(name)
        elif isinstance(target, dict):
            target_pool = str(target.get("pool") or "").strip().lower()
            model = str(target.get("model") or "").strip() or str(name)
        else:
            continue
        if target_pool == pool_name and model and model not in out:
            out.append(model)
    return out


def default_models(account_id: int, pool_name: str) -> list[str]:
    """没传 models 时探哪些：账号正冷却着的模型 + 路由里指向本池的模型 + 本池近 30 天用过的模型。

    去重保序、最多 MAX_MODELS 个。最近用过的模型按用量表的公开模型名过一遍路由改写，换成上游真实名。
    """
    out: list[str] = []
    entry = pool.account_state(account_id)
    for model in (entry.get("models") or {}):
        text = str(model or "").strip()
        if text and text not in out:
            out.append(text)
    for model in _routes_for(pool_name):
        if model not in out:
            out.append(model)
    since = (config.now() - timedelta(days=RECENT_DAYS)).isoformat(timespec="seconds")
    for row in db.all("SELECT model, MAX(ts) AS last FROM gateway_usage WHERE pool = ? AND ts >= ? "
                      "GROUP BY model ORDER BY last DESC", (pool_name, since)):
        public = str(row["model"] or "")
        model = (gw.route_for(public).get("model") or public).strip()
        if model and model not in out:
            out.append(model)
    return out[:MAX_MODELS]


def _retry_after(resp) -> float:
    try:
        return float(resp.headers.get("retry-after") or 0)
    except ValueError:
        return 0.0


def _apply_failure(out: dict, account_id: int, pool_name: str, err) -> dict:
    """一次探测失败后的处置：和正常转发的失败政策同一套（pool.on_upstream_error）。"""
    from . import server as gw_server
    if err.code == "no_credential":
        return {**out, "result": "error", "message": err.message}
    decision = pool.on_upstream_error(
        pool_name, account_id, err.upstream_status or err.status or 502, err.code, err.retry_after,
        err.message, bool(getattr(err, "balance_exhausted", False)), model=out["model"])
    result = "error"
    if decision.get("scope") == "model":
        result = "limited"
    elif decision.get("expire"):
        result = "expired"
        gw_server._mark(account_id, "expired", err.message)
    elif decision.get("disable"):
        result = "restricted"
        gw_server._mark(account_id, "restricted", err.message)
    data = {**out, "result": result, "message": err.message}
    if result == "limited":
        data["retry_after"] = int(decision.get("cooldown") or 0)
    return data


async def _probe_one(upstream, row, pool_name: str, model: str) -> dict:
    from . import server as gw_server
    account_id = int(row["id"])
    timeout = float(gw.get("gateway_timeout_seconds") or 180)
    req = internal.normalize({"model": model, "messages": [{"role": "user", "content": "hi"}],
                              "max_tokens": 1, "stream": False}, "openai")
    out = {"model": model, "result": "error", "message": "", "http_status": 0}
    client = None
    try:
        ctx = upstream.load(row)
        if hasattr(upstream, "prepare_async"):
            prepared = await upstream.prepare_async(ctx, req)
        else:
            prepared = upstream.prepare(ctx, req)
        prepared.headers = gw_server._with_extra_headers(prepared.headers)
        options = {"timeout": httpx.Timeout(timeout, connect=gw_server.CONNECT_TIMEOUT)}
        proxy_url = proxy_service.for_account(row)
        if proxy_url:
            options["proxy"] = proxy_url
        client = gw_server.make_client(**options)
        body = {"content": prepared.body_bytes} if prepared.body_bytes is not None else {"json": prepared.body}
        # F43 补 HTTPDNS：与网关转发同一条规则——直连账号先用 DoH 解析出的 IP 建连，有代理就交给代理解析
        req_url, req_headers, req_ext = prepared.url, prepared.headers, None
        if not proxy_url:
            req_url, req_headers, req_ext = await asyncio.to_thread(
                httpdns.rewrite, prepared.url, prepared.headers)
        ctx_holder = (client.stream("POST", req_url, headers=req_headers, extensions=req_ext, **body)
                      if req_ext else client.stream("POST", req_url, headers=req_headers, **body))
        async with ctx_holder as resp:
            out["http_status"] = resp.status_code
            if resp.status_code >= 400:
                text = (await resp.aread()).decode("utf-8", "replace")
                try:
                    data = json.loads(text)
                except ValueError:
                    data = {}
                retry_after = _retry_after(resp)
                err = upstream.error(resp.status_code, data if isinstance(data, dict) else {}, text, retry_after)
                if err is None:
                    err = upstreams.UpstreamError(
                        f"上游拒绝（HTTP {resp.status_code}）：{text[:160]}", status=resp.status_code,
                        code=str(resp.status_code), upstream_status=resp.status_code, retry_after=retry_after)
                return _apply_failure(out, account_id, pool_name, err)
            parser = upstream.parser()
            acc = internal.Accumulator()
            error = None
            try:
                async for line in resp.aiter_lines():
                    for chunk in parser.feed(line):
                        acc.add(chunk)
                for chunk in parser.finish():
                    acc.add(chunk)
            except upstreams.UpstreamError as e:
                error = e
            if error is None and not acc.saw_frame:
                error = upstreams.UpstreamError("上游返回了空内容", status=599, code="empty", upstream_status=599)
            if error is not None:
                return _apply_failure(out, account_id, pool_name, error)
            pool.note_success(account_id, pool_name, model)
            return {**out, "result": "ok", "message": "可用"}
    except upstreams.UpstreamError as e:
        return _apply_failure(out, account_id, pool_name, e)
    except httpx.HTTPError as e:
        return {**out, "result": "error", "message": f"连不上上游（{type(e).__name__}）；没有改动冷却状态"}
    except Exception as e:
        return {**out, "result": "error", "message": f"探测出错（{type(e).__name__}: {e}）"}
    finally:
        if client is not None:
            await client.aclose()


async def probe_models(account_id: int, models: list[str] | None = None) -> dict:
    """对一个网关池账号逐个模型发一次最小请求并回报结论。不传 models 时用 default_models()。"""
    row = db.one("SELECT * FROM accounts WHERE id = ? AND status != 'deleted'", (int(account_id),))
    if row is None:
        raise LookupError(account_id)
    pool_name = str(row["platform"] or "")
    upstream = upstreams.get(pool_name)
    if upstream is None:
        raise ValueError(f"账号的平台（{pool_name}）不在网关池里，没有可探测的模型配额")
    wanted: list[str] = []
    for model in (models or []):
        text = str(model).strip()
        if text and text not in wanted:
            wanted.append(text)
    wanted = wanted[:MAX_MODELS] or default_models(int(account_id), pool_name)
    if not wanted:
        return {"ok": True, "account_id": int(account_id), "pool": pool_name, "checked": 0, "results": [],
                "message": "没有可探测的模型：没传 models，这个账号也没有冷却中 / 最近用过的模型"}
    results = []
    for model in wanted:
        results.append(await _probe_one(upstream, row, pool_name, model))
    ok_n = sum(1 for r in results if r["result"] == "ok")
    limited = sum(1 for r in results if r["result"] == "limited")
    failed = len(results) - ok_n - limited
    parts = [f"{ok_n} 个可用"] + ([f"{limited} 个被限流"] if limited else []) + ([f"{failed} 个没测成"] if failed else [])
    return {"ok": True, "account_id": int(account_id), "pool": pool_name, "checked": len(results),
            "results": results, "message": f"探测了 {len(results)} 个模型：" + "，".join(parts)}


def probe_models_sync(account_id: int, models: list[str] | None = None) -> dict:
    """给同步的 HTTP 处理函数用（@endpoint 的函数跑在线程池里，那里没有事件循环）。"""
    return asyncio.run(probe_models(account_id, models))
