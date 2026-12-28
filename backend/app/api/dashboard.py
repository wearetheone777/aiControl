"""总览 API + 平台目录（含已验证/待验证状态）。"""
from __future__ import annotations

from datetime import timedelta

from .. import config, db
from ..adapters.factory import REAL_ADAPTERS
from ..adapters import registry
from ..adapters.registry import TIER_LABELS, all_platforms
from ..services import channel_service
from ..services import checkin_service as cs
from ..services import checkin_tally
from ..services import credit_service as credit_service
from ..web import endpoint


@endpoint("/api/dashboard")
def dashboard(request, body: dict):
    today = config.today()
    todays = today.isoformat()
    # 今日结论只从 checkin_tally 取（单一真源）：健康摘要 / 统计卡 / 待办三处是同一个数。
    # 口径 = 在册且启用（status='active'）；回收站与在册但非启用（停用 / 失效 / 受限）
    # 各自一桶单独计数，绝不再混进「今天没签成」（2026-12-28 真实界面验收：三处曾给出 1 / 2 / 5）。
    tally = checkin_tally.day(todays)
    active, inactive, deleted = tally["active"], tally["inactive"], tally["deleted"]
    # 与签到看板 / 积分中心同一口径：回收站与演示账号的流水不计
    today_points = credit_service.ledger_points_for_day(todays)

    expiring = sorted((e for e in cs.expiry_list() if e["days_left"] <= 30), key=lambda x: x["days_left"])

    trend = []
    for back in range(6, -1, -1):
        day = (today - timedelta(days=back)).isoformat()
        # records = 当天有没有任何签到记录：0 条说明那天没跑（未知），不是「成功 0 次」。
        # 面板据此把「没跑的日子」断开，不再画成 0（2026-12-28 趋势批顺手修）。
        row = db.one("SELECT COUNT(*) AS records, "
                     "COALESCE(SUM(CASE WHEN result = 'ok' THEN 1 ELSE 0 END), 0) AS n, "
                     "COALESCE(SUM(CASE WHEN result = 'ok' THEN gained_points ELSE 0 END), 0) AS gain "
                     "FROM checkin_records WHERE checkin_date = ?", (day,))
        trend.append({"date": day, "success": int(row["n"] or 0), "points": int(row["gain"] or 0),
                      "records": int(row["records"] or 0)})

    return {
        "accounts": {
            "total": db.scalar("SELECT COUNT(*) FROM accounts WHERE status != 'deleted'"),
            "active": db.scalar("SELECT COUNT(*) FROM accounts WHERE status = 'active'"),
            # 回收站里的账号数（软删除，未过期前可恢复）
            "trashed": db.scalar("SELECT COUNT(*) FROM accounts WHERE status = 'deleted'"),
        },
        "today": {
            # 口径写进 payload：前端 / 托盘 / 用法文档都照这一句解释
            "scope": tally["scope"],
            "scope_label": tally["scope_label"],
            "definition": tally["definition"],
            "accounts": active["accounts"],
            "success": active["ok"],
            "already": active["already"],
            "signed": active["signed"],
            # 真失败：不含「等补跑」（cooldown，会自动重试）与「平台本来没有签到活动」
            "failed": active["failed"],
            "retrying": active["retrying"],
            "no_activity": active["no_activity"],
            "not_run": active["not_run"],
            # 已出结论但没签成（失败 + 等补跑 + 平台无签到活动）= 待办「今天没签成」那个数
            "concluded_not_signed": active["concluded_not_signed"],
            # 全部没签成，含今天还没开始的
            "not_succeeded": active["not_succeeded"],
            "failed_by_result": active["failed_by_result"],
            # 换过凭据后被剔除的当天失败：不算今天结论，单独给出好解释
            "stale_ignored": active["stale_ignored"],
            "gained_points": active["gained_points"],
            "ledger_points": int(today_points),
            # 这两个桶不进上面的任何数字：回收站 / 在册但非启用（停用、失效、受限）
            "deleted": checkin_tally.lean(deleted),
            "inactive": checkin_tally.lean(inactive),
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
             "real": key in REAL_ADAPTERS or bool(meta.get("custom")),
             "local_import": registry.local_import_allowed(key),
             "channels": channel_service.options(key)}
            for key, meta in catalog_entries.items()]
