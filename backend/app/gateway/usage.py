"""网关用量：每次上游调用一条记录（换号重试各记一条），面板据此出统计。

保留 90 天：`prune()` 在服务启动和每次写入后按天粒度清理（不计数、不阻塞请求）。
credits 是上游报的消耗（有的池报小数），token 数从各家的 usage 字段归一而来；
上游没给就是 0，统计里区分"没报"和"0"没有意义，所以面板按"上报值"标注。
"""
from __future__ import annotations

from .. import config, db

RETENTION_DAYS = 90


def record(pool: str, model: str, account_id, key_id, protocol: str, stream: bool, status: str,
           code: str = "", error: str = "", usage: dict | None = None, ms: int = 0, ttft_ms: int = 0,
           owner_id: int | None = None) -> None:
    usage = usage or {}
    data = {
        "ts": db.now(), "pool": pool, "model": model, "account_id": account_id, "key_id": key_id,
        "protocol": protocol, "stream": 1 if stream else 0, "status": status, "code": str(code or "")[:40],
        "error": str(error or "")[:300],
        "input_tokens": int(usage.get("input") or 0), "output_tokens": int(usage.get("output") or 0),
        "cached_tokens": int(usage.get("cached") or 0), "credits": float(usage.get("credits") or 0),
        "ms": int(ms or 0), "ttft_ms": int(ttft_ms or 0)}
    if owner_id is not None:
        data["owner_id"] = owner_id
    db.insert("gateway_usage", data)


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
                 "COALESCE(SUM(credits),0) AS credits, COALESCE(AVG(NULLIF(ms,0)),0) AS avg_ms, "
                 "COALESCE(AVG(NULLIF(ttft_ms,0)),0) AS avg_ttft, "
                 "SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END) AS ok, "
                 "SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END) AS failed "
                 "FROM gateway_usage WHERE ts >= ?", (since,))
    row = dict(row) if row else {}
    return {"calls": int(row.get("calls") or 0), "input_tokens": int(row["input_tokens"] or 0),
            "output_tokens": int(row["output_tokens"] or 0), "cached_tokens": int(row["cached_tokens"] or 0),
            "credits": round(float(row["credits"] or 0), 2), "avg_ms": int(row["avg_ms"] or 0),
            "avg_ttft_ms": int(row["avg_ttft"] or 0), "ok": int(row["ok"] or 0), "failed": int(row["failed"] or 0)}


def by(days: int = 7, dimension: str = "pool") -> list[dict]:
    """按维度聚合。dimension 只接受白名单里的列名，避免把用户输入拼进 SQL。"""
    column = {"pool": "pool", "model": "model", "account": "account_id", "key": "key_id",
              "day": "substr(ts, 1, 10)", "status": "status", "protocol": "protocol"}.get(dimension, "pool")
    rows = db.all(f"SELECT {column} AS name, COUNT(*) AS calls, "
                  "COALESCE(SUM(input_tokens),0) AS input_tokens, COALESCE(SUM(output_tokens),0) AS output_tokens, "
                  "COALESCE(SUM(credits),0) AS credits, COALESCE(AVG(NULLIF(ms,0)),0) AS avg_ms, "
                  "SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END) AS failed "
                  "FROM gateway_usage WHERE ts >= ? GROUP BY name ORDER BY calls DESC LIMIT 50", (_since(days),))
    return [{"name": r["name"], "calls": int(r["calls"]), "input_tokens": int(r["input_tokens"] or 0),
             "output_tokens": int(r["output_tokens"] or 0), "credits": round(float(r["credits"] or 0), 2),
             "avg_ms": int(r["avg_ms"] or 0), "failed": int(r["failed"] or 0)} for r in rows]


def daily(days: int = 14) -> list[dict]:
    rows = db.all("SELECT substr(ts, 1, 10) AS day, COUNT(*) AS calls, "
                  "COALESCE(SUM(input_tokens),0) AS input_tokens, COALESCE(SUM(output_tokens),0) AS output_tokens, "
                  "COALESCE(SUM(credits),0) AS credits, "
                  "SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END) AS failed "
                  "FROM gateway_usage WHERE ts >= ? GROUP BY day ORDER BY day", (_since(days),))
    return [{"date": r["day"], "calls": int(r["calls"]), "input_tokens": int(r["input_tokens"] or 0),
             "output_tokens": int(r["output_tokens"] or 0), "credits": round(float(r["credits"] or 0), 2),
             "failed": int(r["failed"] or 0)} for r in rows]


def recent(limit: int = 50, status: str = "") -> list[dict]:
    sql = "SELECT * FROM gateway_usage"
    params: tuple = ()
    if status == "failed":
        sql += " WHERE status != 'ok'"
    sql += " ORDER BY id DESC LIMIT ?"
    params = (limit,)
    out = []
    for r in db.all(sql, params):
        out.append({"id": r["id"], "ts": db.iso(r["ts"]), "pool": r["pool"], "model": r["model"],
                    "account_id": r["account_id"], "key_id": r["key_id"], "protocol": r["protocol"],
                    "stream": bool(r["stream"]), "status": r["status"], "code": r["code"], "error": r["error"],
                    "input_tokens": r["input_tokens"], "output_tokens": r["output_tokens"],
                    "credits": round(float(r["credits"] or 0), 2), "ms": r["ms"], "ttft_ms": r["ttft_ms"]})
    return out


def _since(days: int) -> str:
    from datetime import timedelta
    return (config.today() - timedelta(days=max(1, int(days)) - 1)).isoformat()
