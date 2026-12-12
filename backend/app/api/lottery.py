"""抽奖面板 API。"""
from __future__ import annotations

import json

from .. import db
from ..serialize import lottery as lottery_json, lottery_record as lottery_record_json
from ..services.checkin_service import get_account, run_lottery
from ..web import ApiError, endpoint, path_int


def _get_lottery(lottery_id: int):
    lottery = db.one("SELECT * FROM lotteries WHERE id = ?", (lottery_id,))
    if not lottery:
        raise ApiError(404, "抽奖活动不存在")
    return lottery


@endpoint("/api/lottery", methods=("GET", "POST"))
def lotteries(request, body: dict):
    if request.method == "GET":
        return [lottery_json(r) for r in db.all("SELECT * FROM lotteries ORDER BY id")]
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ApiError(422, "name 不能为空")
    prizes = body.get("prizes") or []
    if not isinstance(prizes, list) or not all(isinstance(p, dict) for p in prizes):
        raise ApiError(422, "prizes 必须是对象数组")
    lottery_id = db.insert("lotteries", {
        "platform": str(body.get("platform") or ""),
        "name": name, "cost_points": int(body.get("cost_points") or 0),
        "enabled": int(bool(body.get("enabled", True))),
        "prizes": json.dumps(prizes, ensure_ascii=False), "created_at": db.now()})
    return lottery_json(_get_lottery(lottery_id))


@endpoint("/api/lottery/{lottery_id}", methods=("DELETE",))
def delete_lottery(request, body: dict):
    lottery_id = path_int(request, "lottery_id")
    _get_lottery(lottery_id)
    with db.tx() as c:
        c.execute("DELETE FROM lottery_records WHERE lottery_id = ?", (lottery_id,))
        c.execute("DELETE FROM lotteries WHERE id = ?", (lottery_id,))
    return {"ok": True}


@endpoint("/api/lottery/{lottery_id}/draw", methods=("POST",))
def draw(request, body: dict):
    lottery_id = path_int(request, "lottery_id")
    lottery = _get_lottery(lottery_id)
    try:
        account_id = int(request.query_params.get("account_id"))
    except (TypeError, ValueError):
        raise ApiError(422, "account_id 必须是整数")
    if not get_account(account_id):
        raise ApiError(404, "活动或账号不存在")
    r = run_lottery(account_id, lottery)
    return {"ok": r.get("ok", False), "message": r.get("message", ""), "data": r}


@endpoint("/api/lottery/{lottery_id}/records")
def lottery_records(request, body: dict):
    lottery_id = path_int(request, "lottery_id")
    rows = db.all("SELECT * FROM lottery_records WHERE lottery_id = ? ORDER BY id DESC LIMIT 100",
                  (lottery_id,))
    return [lottery_record_json(r) for r in rows]
