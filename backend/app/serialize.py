"""数据库行 → API JSON。字段名与前端约定一致，迁移 Web 框架 / 数据层前后保持不变。"""
from __future__ import annotations

from . import db


def account(a) -> dict:
    keys = a.keys()
    return {
        "id": a["id"], "platform": a["platform"], "alias": a["alias"], "status": a["status"],
        "last_checkin_at": db.iso(a["last_checkin_at"]), "created_at": db.iso(a["created_at"]),
        # 签到通道：'' 自动 / http / rpc / cdp / gui
        "channel": a["channel"] if "channel" in keys else "",
        # P0：账号分组（一个分组名）与标签（字符串数组）
        "group_name": (a["group_name"] if "group_name" in keys else "") or "",
        "tags": db.loads(a["tags"], []) if "tags" in keys else [],
        "proxy_id": a["proxy_id"] if "proxy_id" in keys else None,
    }


def checkin(r) -> dict:
    keys = r.keys()
    detail = db.loads(r["detail_json"], {})
    # channel 列是后加的：老记录为空时回落到 detail 里的 channel（客户端通道早就写在那里），都没有就是空串
    channel = (r["channel"] if "channel" in keys else "") or (
        detail.get("channel") if isinstance(detail, dict) else "") or ""
    return {
        "id": r["id"], "account_id": r["account_id"], "checkin_date": r["checkin_date"],
        "result": r["result"], "gained_points": r["gained_points"],
        "points_before": r["points_before"], "points_after": r["points_after"],
        "streak_days": r["streak_days"], "detail_json": detail,
        "attempts": r["attempts"], "code": r["code"], "channel": channel,
        "started_at": db.iso(r["started_at"]), "finished_at": db.iso(r["finished_at"]),
    }


def ledger(r) -> dict:
    return {
        "id": r["id"], "account_id": r["account_id"], "ts": db.iso(r["ts"]),
        "change": r["change"], "balance_after": r["balance_after"],
        "reason": r["reason"], "ref_id": r["ref_id"], "note": r["note"],
    }


def task(r) -> dict:
    return {
        "id": r["id"], "name": r["name"], "cron": r["cron"], "enabled": bool(r["enabled"]),
        "adapter_actions": db.loads(r["adapter_actions"], []),
        "last_run": db.iso(r["last_run"]), "next_run": db.iso(r["next_run"]),
        "retry_at": db.iso(r["retry_at"]),
    }


def task_run(r) -> dict:
    return {
        "id": r["id"], "task_id": r["task_id"], "status": r["status"], "kind": r["kind"], "step": r["step"],
        "log": r["log"], "results": db.loads(r["results_json"], []), "retry_at": db.iso(r["retry_at"]),
        "started_at": db.iso(r["started_at"]), "finished_at": db.iso(r["finished_at"]),
    }


def action_record(r) -> dict:
    return {
        "id": r["id"], "account_id": r["account_id"], "checkin_date": r["checkin_date"],
        "action": r["action"], "target": r["target"], "result": r["result"],
        "gained_points": r["gained_points"], "writes": r["writes"], "attempts": r["attempts"],
        "code": r["code"], "detail_json": db.loads(r["detail_json"], {}),
        "started_at": db.iso(r["started_at"]), "finished_at": db.iso(r["finished_at"]),
    }


def lottery(r) -> dict:
    return {
        "id": r["id"], "platform": r["platform"], "name": r["name"],
        "cost_points": r["cost_points"], "enabled": bool(r["enabled"]),
        "prizes": db.loads(r["prizes"], []),
    }


def lottery_record(r) -> dict:
    return {
        "id": r["id"], "lottery_id": r["lottery_id"], "account_id": r["account_id"],
        "ts": db.iso(r["ts"]), "cost_points": r["cost_points"],
        "won_points": r["won_points"], "prize": r["prize"],
    }


def notification(r) -> dict:
    keys = r.keys()
    return {
        "id": r["id"], "channel": r["channel"], "level": r["level"], "title": r["title"],
        "payload": r["payload"], "status": r["status"], "error": r["error"],
        "sent_at": db.iso(r["sent_at"]), "event": r["event"], "dedup_key": r["dedup_key"],
        # F24：瞬时失败的自动重发计划（retry_at 为空表示不再自动重试）
        "retry_at": db.iso(r["retry_at"]) if "retry_at" in keys else None,
        "retry_count": int(r["retry_count"] or 0) if "retry_count" in keys else 0,
    }
