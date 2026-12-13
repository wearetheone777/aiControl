"""签到、积分流水、过期 API。"""
from __future__ import annotations

from .. import db
from ..adapters.base import OK_RESULTS
from ..serialize import checkin as checkin_json, ledger as ledger_json
from ..services import checkin_service as cs
from ..services import credit_service as credit_service
from ..web import endpoint, query_int


@endpoint("/api/checkins")
def list_checkins(request, body: dict):
    account_id = query_int(request, "account_id")
    rows = db.all("SELECT * FROM checkin_records WHERE (? IS NULL OR account_id = ?) "
                  "ORDER BY checkin_date DESC, id DESC LIMIT 500", (account_id, account_id))
    return [checkin_json(r) for r in rows]


@endpoint("/api/checkins/run", methods=("POST",))
def run_checkins(request, body: dict):
    account_id = query_int(request, "account_id")
    ids = [r["id"] for r in db.all(
        "SELECT id FROM accounts WHERE status = 'active' AND (? IS NULL OR id = ?) ORDER BY id",
        (account_id, account_id))]
    results = [cs.run_checkin(i) for i in ids]
    ok = sum(1 for r in results if r["result"] in OK_RESULTS)
    return {"ok": ok > 0, "message": f"签到完成：成功{ok}/{len(results)}", "data": results}


@endpoint("/api/credits/ledger")
def list_ledger(request, body: dict):
    account_id = query_int(request, "account_id")
    rows = db.all("SELECT * FROM point_ledgers WHERE (? IS NULL OR account_id = ?) "
                  "ORDER BY id DESC LIMIT 500", (account_id, account_id))
    return [ledger_json(r) for r in rows]


@endpoint("/api/credits/expiries")
def list_expiries(request, body: dict):
    # 对外只暴露平台显示名（与前端约定一致）
    return [{"id": e["id"], "account_id": e["account_id"], "platform": e["platform_name"],
             "alias": e["alias"], "points": e["points"], "expire_at": e["expire_at"],
             "days_left": e["days_left"], "level": e["level"], "estimated": e["estimated"],
             "notified_flags": e["notified_flags"], "status": e["status"]}
            for e in cs.expiry_list()]


@endpoint("/api/credits/trend")
def credits_trend(request, body: dict):
    """余额趋势：?account_id=（不传是全部账号合计）&days=7|14|30。"""
    account_id = query_int(request, "account_id")
    days = query_int(request, "days") or 30
    return credit_service.trend(account_id, days)


@endpoint("/api/credits/expire-check", methods=("POST",))
def expire_check(request, body: dict):
    notify = request.query_params.get("notify", "true") != "false"
    r = cs.check_expiries(do_notify=notify)
    cred = f" 凭证{len(r['cred_expiring'])}" if r["cred_expiring"] else ""
    return {"ok": True, "message": f"扫描完成：紧急{len(r['critical'])} 预警{len(r['warn'])}{cred}",
            "data": {"critical": r["critical"], "warn": r["warn"], "email": r["email"], "feishu": r["feishu"],
                     "channels": r["channels"], "sent": r["sent"], "cred_expiring": r["cred_expiring"]}}
