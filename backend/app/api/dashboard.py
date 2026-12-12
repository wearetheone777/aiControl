"""总览 API + 平台目录（含已验证/待验证状态）。"""
from __future__ import annotations

from datetime import timedelta

from .. import config, db
from ..adapters.registry import PLATFORMS
from ..services import checkin_service as cs
from ..web import endpoint


@endpoint("/api/dashboard")
def dashboard(request, body: dict):
    today = config.today()
    todays = today.isoformat()
    recs = db.all("SELECT result, gained_points FROM checkin_records WHERE checkin_date = ?", (todays,))
    today_points = db.scalar(
        "SELECT COALESCE(SUM(change), 0) FROM point_ledgers WHERE substr(ts, 1, 10) = ?", (todays,)) or 0

    expiring = sorted((e for e in cs.expiry_list() if e["days_left"] <= 30), key=lambda x: x["days_left"])

    trend = []
    for back in range(6, -1, -1):
        day = (today - timedelta(days=back)).isoformat()
        row = db.one("SELECT COUNT(*) AS n, COALESCE(SUM(gained_points), 0) AS gain FROM checkin_records "
                     "WHERE checkin_date = ? AND result = 'ok'", (day,))
        trend.append({"date": day, "success": row["n"], "points": int(row["gain"] or 0)})

    return {
        "accounts": {
            "total": db.scalar("SELECT COUNT(*) FROM accounts"),
            "active": db.scalar("SELECT COUNT(*) FROM accounts WHERE status = 'active'"),
        },
        "today": {
            "success": sum(1 for r in recs if r["result"] == "ok"),
            "already": sum(1 for r in recs if r["result"] == "already"),
            "failed": sum(1 for r in recs if r["result"] in ("failed", "no_session")),
            "gained_points": sum(r["gained_points"] for r in recs),
            "ledger_points": int(today_points),
        },
        "expiring": {
            "count": len(expiring),
            "points_7d": sum(e["points"] for e in expiring if e["days_left"] <= 7),
            "items": [{k: e[k] for k in ("account_id", "alias", "points", "expire_at", "days_left", "level")}
                      for e in expiring[:10]],
        },
        "trend": trend,
        "tasks": {
            "total": db.scalar("SELECT COUNT(*) FROM tasks"),
            "enabled": db.scalar("SELECT COUNT(*) FROM tasks WHERE enabled = 1"),
            "last_run": db.iso(db.scalar("SELECT MAX(started_at) FROM task_runs")),
        },
    }


@endpoint("/api/dashboard/platforms")
def platforms(request, body: dict):
    return [{"key": key, **meta} for key, meta in PLATFORMS.items()]
