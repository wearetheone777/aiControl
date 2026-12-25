"""网关管理 API：开关与设置、Key 增删改、池状态、用量统计。

这里不替用户发真实对话请求做"连通性测试"——那会消耗账号额度。要看通不通，
`GET /api/gateway` 里的池状态会给出可用账号数、正在冷却的账号与整池冷却原因。
唯一例外是 F53 补的「测模型配额」（POST /api/gateway/pool-health/{id}/probe-models）：
只由人手动触发，明确消耗 1 token 级的真实额度，见 gateway/quota_probe.py。
"""
from __future__ import annotations

from .. import config
from ..gateway import keys as gw_keys
from ..gateway import model_rules, pool, pricing, quota_probe, usage
from ..gateway import config as gw
from ..gateway.upstreams import base as upstreams
from ..services import checkin_service as cs
from ..services import client_config, export_service
from ..web import ApiError, endpoint, host_allowed, path_int, query_int
from starlette.responses import Response


@endpoint("/api/gateway", methods=("GET", "PUT"))
def gateway(request, body: dict):
    if request.method == "GET":
        return status(request)
    if config.AUTH_MODE == "multi":
        # 网关开关、选号策略和池状态是全局的，多用户下只允许管理员改
        user = getattr(request.state, "user", None)
        if not user or user["role"] != "admin":
            raise ApiError(403, "只有管理员可以修改网关设置")
    try:
        gw.update(body or {})
    except (ValueError, TypeError) as e:
        raise ApiError(422, str(e)) from None
    return status(request)


# F51 预设：部分上游认这个"别拿我的对话去训练"的头；值没有公开标准，取最直白的 true
PRIVACY_HEADERS = {"X-Private-Data": "true"}


@endpoint("/api/gateway/privacy-headers", methods=("POST",))
def gateway_privacy_headers(request, body: dict):
    """一键加上禁止训练头：把预设并进 gateway_extra_headers（已有的其它头保留，同名以预设为准）。"""
    if config.AUTH_MODE == "multi":
        user = getattr(request.state, "user", None)
        if not user or user["role"] != "admin":
            raise ApiError(403, "只有管理员可以修改网关设置")
    try:
        gw.update({"gateway_extra_headers": gw.extra_headers() | PRIVACY_HEADERS})
    except (ValueError, TypeError) as e:
        raise ApiError(422, str(e)) from None
    return status(request)


@endpoint("/api/gateway/keys", methods=("GET", "POST"))
def gateway_keys(request, body: dict):
    if request.method == "GET":
        return gw_keys.list_keys()
    try:
        daily = body.get("daily_limit") or 0
        total = body.get("total_limit") or 0
        for field, value in (("daily_limit", daily), ("total_limit", total)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
                raise ValueError(f"{field} 要是不小于 0 的整数（0 表示不限）")
        key_id, secret = gw_keys.generate(
            str(body.get("label") or ""), str(body.get("kind") or "sub"),
            int(daily), body.get("allow_accounts") or [],
            models=body.get("models"), pool_scope=body.get("pool_scope", body.get("pools")),
            expires_at=body.get("expires_at"), total_limit=int(total))
    except (ValueError, TypeError) as e:
        raise ApiError(422, str(e)) from None
    return {"ok": True, "id": key_id, "key": secret, "message": "已生成 Key：只显示这一次，库里存的是哈希",
            "data": gw_keys.get(key_id)}


@endpoint("/api/gateway/keys/{key_id}", methods=("PUT", "DELETE"))
def gateway_key(request, body: dict):
    key_id = path_int(request, "key_id")
    if request.method == "DELETE":
        try:
            gw_keys.delete(key_id)
        except LookupError:
            raise ApiError(404, "Key 不存在") from None
        return {"ok": True, "message": "已删除该 Key；它的历史用量保留"}
    try:
        return gw_keys.update(key_id, body or {})
    except LookupError:
        raise ApiError(404, "Key 不存在") from None
    except ValueError as e:
        raise ApiError(422, str(e)) from None


@endpoint("/api/gateway/usage")
def gateway_usage(request, body: dict):
    days = min(max(query_int(request, "days") or 7, 1), 90)
    dimension = str(request.query_params.get("dimension") or "pool")
    return {"days": days, "currency": pricing.currency(), "totals": usage.totals(days),
            "by_pool": usage.by(days, "pool"), "by_model": usage.by(days, "model"),
            "by_account": usage.by(days, "account"), "by_key": usage.by(days, "key"),
            "daily": usage.daily(days), "recent": usage.recent(30)}


@endpoint("/api/gateway/errors")
def gateway_errors(request, body: dict):
    return usage.recent(min(max(query_int(request, "limit") or 50, 1), 200), status="failed")


@endpoint("/api/gateway/requests.csv")
def gateway_requests_csv(request, body: dict):
    """F52 补：按当前筛选导出请求日志 CSV（最新在前，最多 1000 条，不含凭据）。"""
    params = request.query_params
    status = str(params.get("status") or "").strip().lower()
    if status not in ("", "ok", "failed"):
        raise ApiError(422, "status 只能是 ok 或 failed")
    text = export_service.gateway_requests_csv(
        limit=min(max(query_int(request, "limit") or export_service.MAX_GATEWAY_EXPORT_ROWS, 1),
                  export_service.MAX_GATEWAY_EXPORT_ROWS),
        status=status, pool=str(params.get("pool") or "").strip(),
        model=str(params.get("model") or "").strip(),
        account_id=query_int(request, "account_id"), key_id=query_int(request, "key_id"),
        q=str(params.get("q") or "").strip()[:80],
        trace=str(params.get("trace") or "").strip()[:40],
        days=min(max(query_int(request, "days") or 0, 0), 90))
    return Response(text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition":
                             f'attachment; filename="{export_service.filename("gateway-requests")}"'})


@endpoint("/api/gateway/pool-health")
def gateway_pool_health(request, body: dict):
    """F32 账号池健康：每个网关池账号的可用性、余额、冷却倒计时、在途并发、7 日质量与最近失败。"""
    return pool.health()


@endpoint("/api/gateway/pool-health/{account_id}/revive", methods=("POST",))
def gateway_pool_revive(request, body: dict):
    """F53 一键复活：手动解除该账号的冷却 / 熔断计数，放回账号池。"""
    try:
        return pool.revive_account(path_int(request, "account_id"))
    except LookupError:
        raise ApiError(404, "账号不存在") from None


@endpoint("/api/gateway/pool-health/{account_id}/probe", methods=("POST",))
def gateway_pool_probe(request, body: dict):
    """F53 账号级测活：对指定账号做一次只读 probe；通过即解除冷却并通知。"""
    try:
        return pool.probe_account(path_int(request, "account_id"))
    except LookupError:
        raise ApiError(404, "账号不存在") from None


@endpoint("/api/gateway/pool-health/{account_id}/probe-models", methods=("POST",))
def gateway_pool_probe_models(request, body: dict):
    """F53 补：主动模型配额探测（手动）。对指定账号逐个模型发一次最小请求（1 token），
    看每个模型现在能不能用（结论写回同一套模型冷却状态）。会消耗一点真实额度。

    body 可带 {"models": ["hy4", ...]}；不带就探这个账号冷却中的模型 + 路由里指向本池的模型 + 本池最近用过的模型。
    """
    models = body.get("models")
    if models is not None and (not isinstance(models, list) or any(not isinstance(m, str) for m in models)):
        raise ApiError(422, "models 必须是字符串数组")
    try:
        return quota_probe.probe_models_sync(path_int(request, "account_id"), models)
    except LookupError:
        raise ApiError(404, "账号不存在") from None
    except ValueError as e:
        raise ApiError(422, str(e)) from None


def _admin_only(request, message: str) -> None:
    """多用户下模型规则是全局设置：只有管理员能改。"""
    if config.AUTH_MODE == "multi":
        user = getattr(request.state, "user", None)
        if not user or user["role"] != "admin":
            raise ApiError(403, message)


def _model_rules_view() -> dict:
    """面板「模型规则」卡片的全貌：规则列表 + 网关池账号（含当前积分与已挂规则）。"""
    rules = model_rules.list_rules()
    pools = tuple(upstreams.available_pools())
    accounts = []
    if pools:
        marks = ",".join("?" * len(pools))
        rows = db_all_accounts(pools, marks)
        for row in rows:
            _known, balance = cs.last_known_points(row["id"])
            accounts.append({
                "id": row["id"], "alias": row["alias"] or f"#{row['id']}", "platform": row["platform"],
                "status": row["status"], "balance": int(balance or 0),
                "rules": [{"id": rule["id"], "name": rule["name"], "mode": rule["mode"]}
                          for rule in rules if int(row["id"]) in [int(a) for a in rule["accounts"]]],
            })
    return {"rules": rules, "accounts": accounts}


def db_all_accounts(pools, marks):
    from .. import db
    return db.all("SELECT id, alias, platform, status FROM accounts WHERE platform IN (" + marks + ")"
                  " AND status != 'deleted' ORDER BY platform, id", pools)


@endpoint("/api/gateway/model-rules", methods=("GET", "POST"))
def gateway_model_rules(request, body: dict):
    """F122 账号级模型规则：deny（这些模型这个号不能用）/ allow（这个号只能用这些模型）。"""
    if request.method == "GET":
        return _model_rules_view()
    _admin_only(request, "只有管理员可以修改模型规则")
    try:
        rule = model_rules.create(body or {})
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    return {"ok": True, "rule": rule, "rules": model_rules.list_rules()}


@endpoint("/api/gateway/model-rules/{rule_id}", methods=("PUT", "DELETE"))
def gateway_model_rule(request, body: dict):
    _admin_only(request, "只有管理员可以修改模型规则")
    rule_id = path_int(request, "rule_id")
    if request.method == "DELETE":
        try:
            model_rules.remove(rule_id)
        except LookupError:
            raise ApiError(404, "规则不存在") from None
        return {"ok": True, "rules": model_rules.list_rules()}
    try:
        rule = model_rules.update(rule_id, body or {})
    except LookupError:
        raise ApiError(404, "规则不存在") from None
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    return {"ok": True, "rule": rule, "rules": model_rules.list_rules()}


@endpoint("/api/gateway/model-rules/{rule_id}/apply", methods=("POST",))
def gateway_model_rule_apply(request, body: dict):
    """把规则挂到一批账号上 / 摘下来（body: {account_ids: [...], action: attach|detach}）。"""
    _admin_only(request, "只有管理员可以修改模型规则")
    body = body or {}
    try:
        rule = model_rules.apply(path_int(request, "rule_id"), body.get("account_ids"), body.get("action") or "attach")
    except LookupError:
        raise ApiError(404, "规则不存在") from None
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    return {"ok": True, "rule": rule, "rules": model_rules.list_rules()}


@endpoint("/api/gateway/requests")
def gateway_requests(request, body: dict):
    """F52 请求日志：每请求一行（TTFT / 耗时 / token 速率 / 账号 / Key），支持筛选与分页。"""
    status = str(request.query_params.get("status") or "").strip().lower()
    if status not in ("", "ok", "failed"):
        raise ApiError(422, "status 只能是 ok 或 failed")
    params = request.query_params
    return usage.logs(
        limit=min(max(query_int(request, "limit") or 50, 1), 200),
        offset=max(query_int(request, "offset") or 0, 0),
        status=status,
        pool=str(params.get("pool") or "").strip(),
        model=str(params.get("model") or "").strip(),
        account_id=query_int(request, "account_id"),
        key_id=query_int(request, "key_id"),
        q=str(params.get("q") or "").strip()[:80],
        trace=str(params.get("trace") or "").strip()[:40],
        ip=str(params.get("ip") or "").strip()[:64],
        ua=str(params.get("ua") or "").strip()[:80],
        days=min(max(query_int(request, "days") or 0, 0), 90))


# P0-1 价格目录：GET 看生效价（内置 + 本地覆盖），PUT 保存本地覆盖（整体替换数据目录里的 gateway_pricing.json）
@endpoint("/api/gateway/pricing", methods=("GET", "PUT"))
def gateway_pricing(request, body: dict):
    if request.method == "GET":
        return pricing.catalog()
    if config.AUTH_MODE == "multi":
        user = getattr(request.state, "user", None)
        if not user or user["role"] != "admin":
            raise ApiError(403, "只有管理员可以修改价格目录")
    try:
        return pricing.save_overrides(body or {})
    except ValueError as e:
        raise ApiError(422, str(e)) from None


# P0-2 本机客户端接入：检出 Claude Code / Codex 配置，预览将要改写的字段，一键写入与一键恢复
@endpoint("/api/gateway/clients", admin=True)
def gateway_clients(request, body: dict):
    params = request.query_params
    base_url = str(params.get("base_url") or "").strip() or f"http://{_host(request)}/gateway"
    model = str(params.get("model") or "").strip()[:80]
    try:
        data = client_config.inspect(base_url=base_url, model=model)
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    data["base_url"] = base_url
    return data


@endpoint("/api/gateway/clients/preview", methods=("POST",), admin=True)
def gateway_clients_preview(request, body: dict):
    try:
        data = client_config.preview(body or {})
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    data["base_url"] = str((body or {}).get("base_url") or "").strip().rstrip("/")
    return data


@endpoint("/api/gateway/clients/apply", methods=("POST",), admin=True)
def gateway_clients_apply(request, body: dict):
    try:
        return client_config.apply(body or {})
    except ValueError as e:
        raise ApiError(422, str(e)) from None


@endpoint("/api/gateway/clients/restore", methods=("POST",), admin=True)
def gateway_clients_restore(request, body: dict):
    try:
        return client_config.restore(body or {})
    except ValueError as e:
        raise ApiError(422, str(e)) from None


# 出站头里名字像凭据的头（X-API-Key / Authorization / X-Auth-Token…）：面板只需要知道设了，不回显明文值。
_SENSITIVE_HEADER = ("key", "token", "secret", "auth", "cookie", "password", "credential", "sign", "session")


def _mask_extra_headers(settings: dict) -> dict:
    """把 settings.gateway_extra_headers 里敏感头名的值换成 ***（非敏感头照旧回显，与 F51 面板口径一致）。"""
    headers = settings.get("gateway_extra_headers")
    if isinstance(headers, dict):
        settings = {**settings, "gateway_extra_headers": {
            name: ("***" if any(word in str(name).lower() for word in _SENSITIVE_HEADER) and value else value)
            for name, value in headers.items()}}
    return settings


def status(request=None) -> dict:
    """面板要看的网关全貌。"""
    settings = gw.public()
    settings["settings"] = _mask_extra_headers(settings["settings"])
    state = pool.status()
    return {"enabled": gw.enabled(), "settings": settings["settings"], "strategies": settings["strategies"],
            "cross_domain": settings["cross_domain"],
            "defaults": settings["defaults"], "ranges": settings["ranges"],
            "base_url": f"http://{_host(request)}/gateway", "loopback": settings["loopback"],
            "pools": state["pools"], "cooling": state["cooling"], "inflight": state["inflight"],
            "strategy": state["strategy"], "keep_balance": state["keep_balance"],
            "registered": upstreams.available_pools(),
            "keys": gw_keys.list_keys(), "totals": usage.totals(7),
            "needs_key": (not settings["loopback"]) and not gw_keys.has_any()}


def _host(request=None) -> str:
    """网关自己的地址（给面板与客户端接入用）。

    config.LISTEN_PORT 由 server.start() 写入；run.py 直接起 uvicorn 时它是 0，这时退回请求的 Host 头
    （用户实际访问的 127.0.0.1:端口），Host 必须通过白名单校验（环回始终放行）。
    """
    from .. import config
    host = str(getattr(config, "LISTEN_HOST", "127.0.0.1") or "127.0.0.1")
    port = int(getattr(config, "LISTEN_PORT", 0) or 0)
    if port:
        return f"{host}:{port}"
    if request is not None:
        header = str(request.headers.get("host") or "").strip()
        if header and host_allowed(header, getattr(config, "ALLOWED_HOSTS", ()) or ()):
            return header
    return host
