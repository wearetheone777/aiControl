"""网关用量：每次上游调用一条记录（换号重试各记一条），面板据此出统计。

保留 90 天：`prune()` 在服务启动和每次写入后按天粒度清理（不计数、不阻塞请求）。
credits 是上游报的消耗（有的池报小数），token 数从各家的 usage 字段归一而来；
上游没给就是 0，统计里区分"没报"和"0"没有意义，所以面板按"上报值"标注。
"""
from __future__ import annotations

import math

from .. import config, db
from ..services import runlog
from . import pricing

RETENTION_DAYS = 90


def percentile(values, p: float) -> int:
    """最近秩百分位：p=50 是中位数、95 是 P95。空列表返回 0。"""
    vals = sorted(int(v) for v in values if isinstance(v, (int, float)) and v > 0)
    if not vals:
        return 0
    k = max(0, min(len(vals) - 1, int(math.ceil(p / 100.0 * len(vals))) - 1))
    return vals[k]


def record(pool: str, model: str, account_id, key_id, protocol: str, stream: bool, status: str,
           code: str = "", error: str = "", usage: dict | None = None, ms: int = 0, ttft_ms: int = 0,
           owner_id: int | None = None, trace_id: str = "", client_ip: str = "", user_agent: str = "") -> None:
    usage = usage or {}
    data = {
        # 审计补（2026-12-25）：model 是调用方可控字符串（可能被塞进密钥形态），落库前同样过脱敏
        "ts": db.now(), "pool": pool, "model": runlog.redact(str(model or ""))[:80], "account_id": account_id, "key_id": key_id,
        "protocol": protocol, "stream": 1 if stream else 0, "status": status, "code": str(code or "")[:40],
        "error": runlog.redact(str(error or ""))[:300],      # F95 补：上游回的错误文字可能带着请求地址
        "input_tokens": int(usage.get("input") or 0), "output_tokens": int(usage.get("output") or 0),
        # P1-5：推理 tokens 单列；上游没报、由思考链文本估算时 reasoning_estimated=1
        "reasoning_tokens": max(0, int(usage.get("reasoning") or 0)),
        "reasoning_estimated": 1 if usage.get("reasoning_estimated") else 0,
        "cached_tokens": int(usage.get("cached") or 0), "credits": float(usage.get("credits") or 0),
        "ms": int(ms or 0), "ttft_ms": int(ttft_ms or 0),
        "trace_id": str(trace_id or "").strip()[:40],
        # F123：请求来源（客户端 IP 与 User-Agent），按 logging.request_client_info 的口径只记元数据、不记正文
        "client_ip": str(client_ip or "").strip()[:64], "user_agent": str(user_agent or "").strip()[:200]}
    if owner_id is not None:
        data["owner_id"] = owner_id
    db.insert("gateway_usage", data)


def _share(reasoning, output) -> float:
    """推理 token 占出词 token 的比例（0–1，保留 4 位）；出词为 0 返回 0。"""
    reasoning, output = int(reasoning or 0), int(output or 0)
    return round(reasoning / output, 4) if output > 0 else 0.0


def prune(days: int = RETENTION_DAYS) -> int:
    """删掉 days 天前的记录，返回条数。按日期字符串比较，不做全表扫描以外的判断。"""
    from datetime import timedelta
    cutoff = (config.today() - timedelta(days=days)).isoformat()
    with db.tx() as c:
        cur = c.execute("DELETE FROM gateway_usage WHERE ts < ?", (cutoff,))
    return max(cur.rowcount or 0, 0)


def totals(days: int = 7) -> dict:
    since = _since(days)
    row = db.one("SELECT COUNT(*) AS calls, COALESCE(SUM(input_tokens),0) AS input_tokens, "
                 "COALESCE(SUM(output_tokens),0) AS output_tokens, COALESCE(SUM(cached_tokens),0) AS cached_tokens, "
                 "COALESCE(SUM(reasoning_tokens),0) AS reasoning_tokens, "
                 "SUM(CASE WHEN reasoning_estimated = 1 THEN 1 ELSE 0 END) AS reasoning_estimated_calls, "
                 "COALESCE(SUM(credits),0) AS credits, COALESCE(AVG(NULLIF(ms,0)),0) AS avg_ms, "
                 "COALESCE(AVG(NULLIF(ttft_ms,0)),0) AS avg_ttft, "
                 "SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END) AS ok, "
                 "SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END) AS failed "
                 "FROM gateway_usage WHERE ts >= ?", (since,))
    row = dict(row) if row else {}
    spans = db.all("SELECT ms, ttft_ms FROM gateway_usage WHERE ts >= ? AND status = 'ok' AND ms > 0", (since,))
    lat = [r["ms"] for r in spans]
    ttft = [r["ttft_ms"] for r in spans]
    cost, base_cost, unpriced = _summary_cost("FROM gateway_usage WHERE ts >= ?", (since,))
    reasoning = int(row.get("reasoning_tokens") or 0)
    return {"calls": int(row.get("calls") or 0), "input_tokens": int(row["input_tokens"] or 0),
            "output_tokens": int(row["output_tokens"] or 0), "cached_tokens": int(row["cached_tokens"] or 0),
            "reasoning_tokens": reasoning, "reasoning_share": _share(reasoning, row["output_tokens"]),
            "reasoning_estimated_calls": int(row.get("reasoning_estimated_calls") or 0),
            "credits": round(float(row["credits"] or 0), 2), "avg_ms": int(row["avg_ms"] or 0),
            "avg_ttft_ms": int(row["avg_ttft"] or 0), "p50_ms": percentile(lat, 50),
            "p95_ms": percentile(lat, 95), "p50_ttft_ms": percentile(ttft, 50),
            "p95_ttft_ms": percentile(ttft, 95),
            "ok": int(row["ok"] or 0), "failed": int(row["failed"] or 0),
            "cost": cost, "base_cost": base_cost, "unpriced_calls": unpriced}


def by(days: int = 7, dimension: str = "pool") -> list[dict]:
    """按维度聚合。dimension 只接受白名单里的列名，避免把用户输入拼进 SQL。"""
    column = {"pool": "pool", "model": "model", "account": "account_id", "key": "key_id",
              "day": "substr(ts, 1, 10)", "status": "status", "protocol": "protocol"}.get(dimension, "pool")
    rows = db.all(f"SELECT {column} AS name, COUNT(*) AS calls, "
                  "COALESCE(SUM(input_tokens),0) AS input_tokens, COALESCE(SUM(output_tokens),0) AS output_tokens, "
                  "COALESCE(SUM(cached_tokens),0) AS cached_tokens, "
                  "COALESCE(SUM(reasoning_tokens),0) AS reasoning_tokens, "
                  "SUM(CASE WHEN reasoning_estimated = 1 THEN 1 ELSE 0 END) AS reasoning_estimated_calls, "
                  "COALESCE(SUM(credits),0) AS credits, COALESCE(AVG(NULLIF(ms,0)),0) AS avg_ms, "
                  "SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END) AS failed "
                  "FROM gateway_usage WHERE ts >= ? GROUP BY name ORDER BY calls DESC LIMIT 50", (_since(days),))
    spans = _spans_by(column, days)
    costs = _costs_by(column, days)
    m_table = pricing.multipliers()
    out = []
    for r in rows:
        item = {"name": r["name"], "calls": int(r["calls"]), "input_tokens": int(r["input_tokens"] or 0),
                "output_tokens": int(r["output_tokens"] or 0), "cached_tokens": int(r["cached_tokens"] or 0),
                "reasoning_tokens": int(r["reasoning_tokens"] or 0),
                "reasoning_share": _share(r["reasoning_tokens"], r["output_tokens"]),
                "reasoning_estimated_calls": int(r["reasoning_estimated_calls"] or 0),
                "credits": round(float(r["credits"] or 0), 2),
                "avg_ms": int(r["avg_ms"] or 0), "p50_ms": percentile(spans.get(r["name"], []), 50),
                "p95_ms": percentile(spans.get(r["name"], []), 95),
                "failed": int(r["failed"] or 0),
                **(costs.get(r["name"]) or {"cost": 0.0, "base_cost": 0.0, "unpriced_calls": 0})}
        if dimension == "model":
            item["multiplier"] = pricing.lookup_multiplier(r["name"], table=m_table)
        out.append(item)
    return out


def _summary_cost(where_sql: str, params: tuple) -> tuple[float, float, int]:
    """按模型分组算倍率后总费用、倍率前基准费用与「未定价模型的调用次数」；模型名是公开模型名（路由改写前的那个）。"""
    table = pricing.catalog()["prices"]
    m_table = pricing.multipliers()
    total, base_total, unpriced = 0.0, 0.0, 0
    for r in db.all(f"SELECT model, COUNT(*) AS calls, COALESCE(SUM(input_tokens),0) AS input_tokens, "
                    f"COALESCE(SUM(output_tokens),0) AS output_tokens, COALESCE(SUM(cached_tokens),0) AS cached_tokens "
                    f"{where_sql} GROUP BY model", params):
        args = (r["model"], r["input_tokens"], r["output_tokens"], r["cached_tokens"])
        one = pricing.cost(*args, table=table, multiplier_table=m_table)
        base = pricing.cost(*args, table=table, multiplier_table={})
        total += one["cost"]
        base_total += base["cost"]
        if not one["priced"]:
            unpriced += int(r["calls"] or 0)
    return round(total, 6), round(base_total, 6), unpriced


def _costs_by(key_expr: str, days: int) -> dict:
    """每个分组（池 / 模型 / 账号 / Key / 日期）的估算费用（cost 含倍率、base_cost 为倍率前基准），SQL 表达式走白名单。"""
    table = pricing.catalog()["prices"]
    m_table = pricing.multipliers()
    out: dict = {}
    for r in db.all(f"SELECT {key_expr} AS name, model, COUNT(*) AS calls, "
                    "COALESCE(SUM(input_tokens),0) AS input_tokens, COALESCE(SUM(output_tokens),0) AS output_tokens, "
                    "COALESCE(SUM(cached_tokens),0) AS cached_tokens "
                    "FROM gateway_usage WHERE ts >= ? GROUP BY name, model", (_since(days),)):
        bucket = out.setdefault(r["name"], {"cost": 0.0, "base_cost": 0.0, "unpriced_calls": 0})
        args = (r["model"], r["input_tokens"], r["output_tokens"], r["cached_tokens"])
        one = pricing.cost(*args, table=table, multiplier_table=m_table)
        base = pricing.cost(*args, table=table, multiplier_table={})
        bucket["cost"] += one["cost"]
        bucket["base_cost"] += base["cost"]
        if not one["priced"]:
            bucket["unpriced_calls"] += int(r["calls"] or 0)
    for bucket in out.values():
        bucket["cost"] = round(bucket["cost"], 6)
        bucket["base_cost"] = round(bucket["base_cost"], 6)
    return out


def _spans_by(column: str, days: int) -> dict:
    """每个分组成功的耗时列表（ms>0），给 by() 算 P50 / P95。column 来自 by() 的白名单。"""
    out: dict = {}
    for r in db.all(f"SELECT {column} AS name, ms FROM gateway_usage WHERE ts >= ? AND status = 'ok' AND ms > 0",
                    (_since(days),)):
        out.setdefault(r["name"], []).append(r["ms"])
    return out


def account_quality(days: int = 7, pool: str = "", owner_id: int | None = None) -> dict:
    """每个账号近 N 天的质量画像：{account_id: {calls, ok, failed, ok_rate, avg_ms, p50_ms}}。

    给选号策略用（加权随机按余额 × 成功率加权，P2C 按成功率 / 延迟比较）。
    多用户下按 owner_id 过滤，不给其他用户的账号出画像。
    """
    sql = ("SELECT account_id, COUNT(*) AS calls, SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END) AS ok, "
           "SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END) AS failed, "
           "COALESCE(AVG(CASE WHEN status = 'ok' AND ms > 0 THEN ms END), 0) AS avg_ms "
           "FROM gateway_usage WHERE ts >= ? AND account_id IS NOT NULL")
    params: list = [_since(days)]
    if pool:
        sql += " AND pool = ?"
        params.append(pool)
    if owner_id is not None:
        sql += " AND owner_id = ?"
        params.append(int(owner_id))
    sql += " GROUP BY account_id"
    out: dict[int, dict] = {}
    for r in db.all(sql, tuple(params)):
        calls = int(r["calls"] or 0)
        ok = int(r["ok"] or 0)
        out[int(r["account_id"])] = {"calls": calls, "ok": ok, "failed": int(r["failed"] or 0),
                                     "ok_rate": (ok / calls) if calls else 0.0,
                                     "avg_ms": int(r["avg_ms"] or 0)}
    return out


def daily(days: int = 14) -> list[dict]:
    rows = db.all("SELECT substr(ts, 1, 10) AS day, COUNT(*) AS calls, "
                  "COALESCE(SUM(input_tokens),0) AS input_tokens, COALESCE(SUM(output_tokens),0) AS output_tokens, "
                  "COALESCE(SUM(cached_tokens),0) AS cached_tokens, "
                  "COALESCE(SUM(reasoning_tokens),0) AS reasoning_tokens, "
                  "COALESCE(SUM(credits),0) AS credits, "
                  "SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END) AS failed "
                  "FROM gateway_usage WHERE ts >= ? GROUP BY day ORDER BY day", (_since(days),))
    costs = _costs_by("substr(ts, 1, 10)", days)
    return [{"date": r["day"], "calls": int(r["calls"]), "input_tokens": int(r["input_tokens"] or 0),
             "output_tokens": int(r["output_tokens"] or 0), "cached_tokens": int(r["cached_tokens"] or 0),
             "reasoning_tokens": int(r["reasoning_tokens"] or 0),
             "reasoning_share": _share(r["reasoning_tokens"], r["output_tokens"]),
             "credits": round(float(r["credits"] or 0), 2),
             "failed": int(r["failed"] or 0),
             **(costs.get(r["day"]) or {"cost": 0.0, "base_cost": 0.0, "unpriced_calls": 0})} for r in rows]


def token_speed(output_tokens, ms, ttft_ms: int = 0) -> float:
    """输出速率（tokens/s，保留 1 位小数）。

    有 TTFT 记录时只算首字之后的解码时间（总耗时减去首字耗时），否则退回按总耗时算；
    没有输出或没有耗时返回 0（面板显示「—」）。
    """
    tokens = int(output_tokens or 0)
    total = int(ms or 0)
    first = int(ttft_ms or 0)
    if tokens <= 0 or total <= 0:
        return 0.0
    decode = total - first if 0 < first < total else total
    return round(tokens * 1000.0 / max(decode, 1), 1)


def _labels(rows) -> tuple[dict, dict]:
    """把日志里的 account_id / key_id 换成别名与 Key 名称（批量查，没有就回落 #ID）。"""
    account_ids = sorted({int(r["account_id"]) for r in rows if r["account_id"] is not None})
    key_ids = sorted({int(r["key_id"]) for r in rows if r["key_id"] is not None})
    accounts, keys = {}, {}
    if account_ids:
        marks = ",".join("?" * len(account_ids))
        for r in db.all(f"SELECT id, alias FROM accounts WHERE id IN ({marks})", tuple(account_ids)):
            accounts[int(r["id"])] = r["alias"] or ""
    if key_ids:
        marks = ",".join("?" * len(key_ids))
        for r in db.all(f"SELECT id, label FROM gateway_keys WHERE id IN ({marks})", tuple(key_ids)):
            keys[int(r["id"])] = r["label"] or ""
    return accounts, keys


def _log_item(r, accounts: dict, keys: dict) -> dict:
    account_id = r["account_id"]
    key_id = r["key_id"]
    table = pricing.catalog()["prices"]
    m_table = pricing.multipliers()
    args = (r["model"], r["input_tokens"], r["output_tokens"], r["cached_tokens"])
    one = pricing.cost(*args, table=table, multiplier_table=m_table)
    base = pricing.cost(*args, table=table, multiplier_table={})
    trace = r["trace_id"] if "trace_id" in r.keys() else ""
    keys_of_row = r.keys()
    reasoning = int(r["reasoning_tokens"] or 0) if "reasoning_tokens" in keys_of_row else 0
    estimated = bool(r["reasoning_estimated"]) if "reasoning_estimated" in keys_of_row else False
    return {"id": r["id"], "ts": db.iso(r["ts"]), "pool": r["pool"], "model": r["model"],
            "trace": trace,
            # F123 请求来源：老库补列前写入的行读出来是空串（面板显示「未记录」，不倒推）
            "client_ip": r["client_ip"] if "client_ip" in keys_of_row else "",
            "user_agent": r["user_agent"] if "user_agent" in keys_of_row else "",
            "account_id": account_id,
            "account": (accounts.get(int(account_id)) or f"#{account_id}") if account_id is not None else "",
            "key_id": key_id,
            "key": (keys.get(int(key_id)) or f"#{key_id}") if key_id is not None else "",
            "protocol": r["protocol"], "stream": bool(r["stream"]), "status": r["status"],
            # 审计补（2026-12-25）：http_status 从纯数字错误码派生（如 code="429" → 429），否则 0
            "http_status": int(r["code"]) if str(r["code"] or "").isdigit() and str(r["code"]).isdigit() else 0,
            "code": r["code"], "error": r["error"],
            "input_tokens": int(r["input_tokens"] or 0), "output_tokens": int(r["output_tokens"] or 0),
            "reasoning_tokens": reasoning, "reasoning_estimated": estimated,
            "reasoning_share": _share(reasoning, r["output_tokens"]),
            "cached_tokens": int(r["cached_tokens"] or 0), "credits": round(float(r["credits"] or 0), 2),
            "ms": int(r["ms"] or 0), "ttft_ms": int(r["ttft_ms"] or 0),
            "tps": token_speed(r["output_tokens"], r["ms"], r["ttft_ms"]),
            "cost": one["cost"], "base_cost": base["cost"], "priced": one["priced"],
            "multiplier": pricing.lookup_multiplier(r["model"], table=m_table) if one["priced"] else 1.0}


def recent(limit: int = 50, status: str = "") -> list[dict]:
    sql = "SELECT * FROM gateway_usage"
    if status == "failed":
        sql += " WHERE status != 'ok'"
    sql += " ORDER BY id DESC LIMIT ?"
    rows = db.all(sql, (limit,))
    accounts, keys = _labels(rows)
    return [_log_item(r, accounts, keys) for r in rows]


def _escape_like(text: str) -> str:
    """LIKE 通配符转义：用户搜 "100%" 只匹配字面量，不把 % 当任意串。"""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _log_where(status: str, pool: str, model: str, account_id, key_id, q: str, days: int, trace: str = "",
               ip: str = "", ua: str = ""):
    clauses: list[str] = []
    params: list = []
    if status == "ok":
        clauses.append("status = 'ok'")
    elif status == "failed":
        clauses.append("status != 'ok'")
    if pool:
        clauses.append("pool = ?")
        params.append(pool)
    if model:
        clauses.append("model = ?")
        params.append(model)
    if account_id is not None:
        clauses.append("account_id = ?")
        params.append(int(account_id))
    if key_id is not None:
        clauses.append("key_id = ?")
        params.append(int(key_id))
    if days:
        clauses.append("ts >= ?")
        params.append(_since(days))
    if trace:
        clauses.append("trace_id = ?")
        params.append(trace)
    if ip:
        clauses.append("client_ip LIKE ? ESCAPE '\\'")
        params.append(f"%{_escape_like(ip)}%")
    if ua:
        clauses.append("user_agent LIKE ? ESCAPE '\\'")
        params.append(f"%{_escape_like(ua)}%")
    if q:
        like = f"%{_escape_like(q)}%"
        clauses.append("(pool LIKE ? ESCAPE '\\' OR model LIKE ? ESCAPE '\\' "
                       "OR code LIKE ? ESCAPE '\\' OR error LIKE ? ESCAPE '\\' "
                       "OR trace_id LIKE ? ESCAPE '\\')")
        params.extend([like, like, like, like, like])
    return clauses, params


def logs(limit: int = 50, offset: int = 0, status: str = "", pool: str = "", model: str = "",
         account_id=None, key_id=None, q: str = "", days: int = 0, trace: str = "", ip: str = "",
         ua: str = "") -> dict:
    """F52 网关请求日志：每请求一行，支持状态 / 池 / 模型 / 账号 / Key / 时间窗 / trace / 关键字筛选与分页。

    时间倒序（最新在前）；total 是符合筛选条件的总条数，给面板分页用。
    """
    limit = max(1, min(int(limit or 50), 200))
    offset = max(0, int(offset or 0))
    clauses, params = _log_where(status, pool, model, account_id, key_id, q, days, trace, ip, ua)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    total = int(db.scalar(f"SELECT COUNT(*) FROM gateway_usage{where}", tuple(params)) or 0)
    rows = db.all(f"SELECT * FROM gateway_usage{where} ORDER BY id DESC LIMIT ? OFFSET ?",
                  (*params, limit, offset))
    accounts, keys = _labels(rows)
    return {"items": [_log_item(r, accounts, keys) for r in rows], "total": total,
            "limit": limit, "offset": offset}


def _since(days: int) -> str:
    from datetime import timedelta
    return (config.today() - timedelta(days=max(1, int(days)) - 1)).isoformat()
