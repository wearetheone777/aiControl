"""账号管理 API。"""
from __future__ import annotations

from .. import db, security
from ..services.checkin_service import account_overview
from ..web import ApiError, endpoint, optional_str, path_int, require_str

ACCOUNT_STATUSES = ("active", "disabled")


@endpoint("/api/accounts", methods=("GET", "POST"))
def accounts(request, body: dict):
    if request.method == "GET":
        return [account_overview(r["id"]) for r in db.all("SELECT id FROM accounts ORDER BY id")]

    platform = require_str(body, "platform")
    alias = require_str(body, "alias")
    status = body.get("status") or "active"
    if status not in ACCOUNT_STATUSES:
        raise ApiError(422, "status 只能是 active 或 disabled")
    credential = optional_str(body, "credential_ref") or ""
    new_id = db.insert("accounts", {
        "platform": platform, "alias": alias, "status": status,
        "credential_ref": security.encrypt(credential) if credential else "",
        "created_at": db.now()})
    return account_overview(new_id)


@endpoint("/api/accounts/{account_id}", methods=("GET", "PUT", "DELETE"))
def account_detail(request, body: dict):
    account_id = path_int(request, "account_id")
    if not db.one("SELECT id FROM accounts WHERE id = ?", (account_id,)):
        raise ApiError(404, "账号不存在")

    if request.method == "GET":
        return account_overview(account_id)

    if request.method == "DELETE":
        with db.tx() as c:
            for table in ("checkin_records", "point_ledgers", "point_expiries"):
                c.execute(f"DELETE FROM {table} WHERE account_id = ?", (account_id,))
            c.execute("UPDATE lottery_records SET account_id = NULL WHERE account_id = ?", (account_id,))
            c.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        return {"ok": True, "message": "已删除"}

    changes = {}
    for key in ("alias", "status"):
        value = optional_str(body, key)
        if value is not None:
            if key == "alias" and not value.strip():
                raise ApiError(422, "alias 不能为空")
            if key == "status" and value not in ACCOUNT_STATUSES:
                raise ApiError(422, "status 只能是 active 或 disabled")
            changes[key] = value
    if "credential_ref" in body:
        credential = optional_str(body, "credential_ref") or ""
        changes["credential_ref"] = security.encrypt(credential) if credential else ""
    if changes:
        db.update("accounts", account_id, changes)
    return account_overview(account_id)
