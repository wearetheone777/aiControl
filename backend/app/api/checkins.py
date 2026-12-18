"""签到、积分流水、过期 API。"""
from __future__ import annotations

from .. import db
from ..adapters.base import OK_RESULTS
from ..serialize import checkin as checkin_json, ledger as ledger_json
from ..services import checkin_service as cs
from ..services import credit_service as credit_service
from starlette.responses import Response

from ..services import export_service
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
    results = []
    for index, account_id in enumerate(ids):
        cs.jitter(index, len(ids))
        results.append(cs.run_checkin(account_id))
    ok = sum(1 for r in results if r["result"] in OK_RESULTS)
    return {"ok": ok > 0, "message": f"签到完成：成功{ok}/{len(results)}", "data": results}


@endpoint("/api/credits/ledger")
def list_ledger(request, body: dict):
    account_id = query_int(request, "account_id")
    rows = db.all("SELECT * FROM point_ledgers WHERE (? IS NULL OR account_id = ?) "
                  "ORDER BY id DESC LIMIT 500", (account_id, account_id))
    return [ledger_json(r) for r in rows]


def _csv_response(text: str, filename: str) -> Response:
    return Response(text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@endpoint("/api/credits/ledger.csv")
def ledger_csv(request, body: dict):
    """积分流水 CSV：?account_id=&days=（最近 N 天）。不含任何凭据。"""
    account_id = query_int(request, "account_id")
    days = query_int(request, "days")
    text = export_service.ledger_csv(account_id, days)
    return _csv_response(text, export_service.filename("ledger"))


@endpoint("/api/checkins.csv")
def checkins_csv(request, body: dict):
    """签到记录 CSV：?account_id=&days=。"""
    account_id = query_int(request, "account_id")
    days = query_int(request, "days")
    text = export_service.checkins_csv(account_id, days)
    return _csv_response(text, export_service.filename("checkins"))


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


@endpoint("/api/credits/by-platform")
def credits_by_platform(request, body: dict):
    """分平台汇总（F30）：账号数、余额合计、近 N 天积分进出、N 天内将过期积分。?days=，默认 30。"""
    return credit_service.by_platform(query_int(request, "days") or 30)


@endpoint("/api/credits/expire-check", methods=("POST",))
def expire_check(request, body: dict):
    notify = request.query_params.get("notify", "true") != "false"
    r = cs.check_expiries(do_notify=notify)
    cred = f" 凭证{len(r['cred_expiring'])}" if r["cred_expiring"] else ""
    return {"ok": True, "message": f"扫描完成：紧急{len(r['critical'])} 预警{len(r['warn'])}{cred}",
            "data": {"critical": r["critical"], "warn": r["warn"], "email": r["email"], "feishu": r["feishu"],
                     "channels": r["channels"], "sent": r["sent"], "cred_expiring": r["cred_expiring"]}}
