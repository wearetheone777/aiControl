"""总览 API + 平台目录（含已验证/待验证状态）。"""
from __future__ import annotations

from datetime import timedelta

from .. import config, db
from ..adapters.factory import REAL_ADAPTERS
from ..adapters.registry import TIER_LABELS, all_platforms
from ..services import channel_service
from ..services import checkin_service as cs
from ..services import credit_service as credit_service
from ..web import endpoint


@endpoint("/api/dashboard")
def dashboard(request, body: dict):
    today = config.today()
    todays = today.isoformat()
    # 换过凭据后，换之前留下的当天失败记录不算今日失败（与账号概览 / 签到看板同口径）
    recs = [r for r in db.all(
        "SELECT r.result, r.gained_points, r.finished_at, a.credential_issued_at FROM checkin_records r "
        "LEFT JOIN accounts a ON a.id = r.account_id WHERE r.checkin_date = ?", (todays,))
        if not cs.stale_failure(r, r)]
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
            "total": db.scalar("SELECT COUNT(*) FROM accounts WHERE status != 'deleted'"),
            "active": db.scalar("SELECT COUNT(*) FROM accounts WHERE status = 'active'"),
            # 回收站里的账号数（软删除，未过期前可恢复）
            "trashed": db.scalar("SELECT COUNT(*) FROM accounts WHERE status = 'deleted'"),
        },
        "today": {
            "success": sum(1 for r in recs if r["result"] == "ok"),
            "already": sum(1 for r in recs if r["result"] == "already"),
            # 平台没有这个动作（no_entry，例如 unimplemented / 根本没有签到接口）不是「今天没签成」：
            # 与签到页的「无活动」同口径地不进失败，否则首页失败数会凭空虚高（2026-12-28 校对口径时发现）
            "failed": sum(1 for r in recs if r["result"] in cs.PROBLEM_RESULTS and r["result"] != "no_entry"),
            "gained_points": sum(r["gained_points"] for r in recs),
            "ledger_points": int(today_points),
        },
        "expiring": {
            "count": len(expiring),
            "points_7d": sum(e["points"] for e in expiring if e["days_left"] <= 7),
            "items": [{k: e[k] for k in ("account_id", "alias", "points", "expire_at", "days_left", "level",
                                          "estimated")}
                      for e in expiring[:10]],
        },
        "trend": trend,
        "tasks": {
            "total": db.scalar("SELECT COUNT(*) FROM tasks"),
            "enabled": db.scalar("SELECT COUNT(*) FROM tasks WHERE enabled = 1"),
            "last_run": db.iso(db.scalar("SELECT MAX(started_at) FROM task_runs")),
        },
    }


@endpoint("/api/dashboard/todos")
def dashboard_todos(request, body: dict):
    """待办清单：登录失效、账号受限、今天没跑成、在等补跑、积分将过期、凭证将过期、没配通知渠道。"""
    return credit_service.todos()


@endpoint("/api/dashboard/platforms")
def platforms(request, body: dict):
    """平台目录：带分级说明、本版本是否已实装、各版本有无签到活动、添加账号要填的凭据字段、
    这台宿主上能选的签到通道。

    自定义平台（面板里配的请求模板）跟在内置平台后面，tier=X、real=True。
    """
    # 内置平台 + 当前用户看得到的自定义平台（进程级目录含所有 owner 的自定义平台，不能整个给普通用户看）
    from ..services import custom_service
    custom = custom_service.visible_entries()
    catalog_entries = {key: meta for key, meta in all_platforms().items() if not meta.get("custom")}
    catalog_entries.update(custom)
    return [{"key": key, **meta, "tier_label": TIER_LABELS.get(meta.get("tier"), ""),
             "real": key in REAL_ADAPTERS or bool(meta.get("custom")), "local_import": bool(meta.get("local_import")),
             "channels": channel_service.options(key)}
            for key, meta in catalog_entries.items()]
