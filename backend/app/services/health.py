"""健康检查（/healthz）：给反向代理 / 负载均衡 / 监控用的只读快照。

不返回任何账号别名、凭据、Key 或错误详情，只有聚合计数与各池状态；
这个接口不需要登录（与 /api/health 一样），所以多用户模式下也只看得到合计数字。
"""
from __future__ import annotations

from .. import config, db
from ..gateway import config as gw
from ..gateway import pool


def snapshot() -> dict:
    counts = db.one(
        "SELECT COUNT(*) AS total, "
        "COALESCE(SUM(CASE WHEN status = 'active' THEN 1 ELSE 0 END), 0) AS active, "
        "COALESCE(SUM(CASE WHEN status = 'expired' THEN 1 ELSE 0 END), 0) AS expired, "
        "COALESCE(SUM(CASE WHEN status = 'restricted' THEN 1 ELSE 0 END), 0) AS restricted "
        "FROM accounts WHERE status != 'deleted'") or {}
    out = {
        "ok": True,
        "service": "aiControl",
        "time": config.now().isoformat(timespec="seconds"),
        "accounts": {key: int(counts[key] or 0) for key in ("total", "active", "expired", "restricted")},
    }
    gateway = {"enabled": bool(gw.enabled())}
    if gateway["enabled"]:
        state = pool.status()
        last_errors = {}
        try:
            rows = db.all(
                "SELECT u.pool, u.code, u.ts FROM gateway_usage u WHERE u.id IN "
                "(SELECT MAX(id) FROM gateway_usage WHERE status != 'ok' GROUP BY pool)")
            for row in rows:
                last_errors[row["pool"]] = {"code": row["code"] or "", "ts": db.iso(row["ts"])}
        except Exception:
            last_errors = {}
        pools = {}
        for name, info in state["pools"].items():
            pools[name] = {"ready": bool(info["ready"]), "available": int(info["available"]),
                           "total": int(info["total"]), "retry_after": int(info["retry_after"]),
                           "reason": info["reason"] or "", "last_error": last_errors.get(name)}
        gateway.update(pools=pools, cooling=len(state["cooling"]),
                       inflight=int(sum(state["inflight"].values())))
    out["gateway"] = gateway
    try:
        from .task_service import scheduler
        jobs = scheduler.list_jobs()
        next_run = scheduler.next_run()
        enabled = int(db.scalar("SELECT COUNT(*) FROM tasks WHERE enabled = 1") or 0)
        out["scheduler"] = {
            "running": bool(scheduler._running),
            "enabled_tasks": enabled,
            "jobs": len([job for job in jobs if not str(job.get("id", "")).startswith("report_check")]),
            "next_run": next_run.isoformat(timespec="seconds") if next_run else None,
        }
    except Exception:
        out["scheduler"] = {"running": False, "enabled_tasks": 0, "jobs": 0, "next_run": None}
    return out
