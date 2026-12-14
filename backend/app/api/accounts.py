"""账号管理 API：增删改查之外，还有真实平台要用的测试连接、手动续期、从本机客户端导入登录态。"""
from __future__ import annotations

from .. import db, security
from ..adapters import local, registry
from ..adapters.local import LocalImportError
from ..services import channel_service
from ..services import credential_service as creds
from ..services.checkin_service import account_overview
from ..web import ApiError, endpoint, optional_str, path_int, require_admin, require_str

ACCOUNT_STATUSES = ("active", "disabled")
# 删账号时要一起清掉的表：这些表的 account_id 都是 NOT NULL 外键，漏掉任何一张，删除就会撞外键约束
ACCOUNT_ROW_TABLES = ("checkin_records", "action_records", "point_ledgers", "point_expiries", "balance_snapshots",
                      "account_profiles")


@endpoint("/api/accounts", methods=("GET", "POST"))
def accounts(request, body: dict):
    if request.method == "GET":
        return [account_overview(r["id"]) for r in db.all("SELECT id FROM accounts ORDER BY id")]

    platform = require_str(body, "platform")
    entry = registry.get_platform(platform)
    if entry is None:
        raise ApiError(422, f"未知平台：{platform}")
    if entry.get("custom"):
        from ..services import custom_service
        if not custom_service.get(platform):
            raise ApiError(422, "平台不存在或不属于当前用户")
    alias = require_str(body, "alias")
    status = body.get("status") or "active"
    if status not in ACCOUNT_STATUSES:
        raise ApiError(422, "status 只能是 active 或 disabled")
    credential = optional_str(body, "credential_ref") or ""
    new_id = db.insert("accounts", {
        "platform": platform, "alias": alias, "status": status,
        "credential_ref": security.encrypt(credential) if credential else "",
        "created_at": db.now()})
    if "channel" in body:
        _save_channel(new_id, body["channel"])
    return account_overview(new_id)


def _save_channel(account_id: int, channel) -> None:
    """账号的签到通道：空串是自动；其余必须是这个平台在这台宿主上能选的。"""
    row = db.one("SELECT platform FROM accounts WHERE id = ?", (account_id,))
    if row is None:
        raise ApiError(404, "账号不存在")
    channel = channel or ""
    if not isinstance(channel, str):
        raise ApiError(422, "channel 必须是字符串")
    try:
        channel_service.check_choice(row["platform"], channel)
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    db.update("accounts", account_id, {"channel": channel})


@endpoint("/api/accounts/import", methods=("POST",))
def import_local(request, body: dict):
    """把本机客户端当前的登录态导入成账号；带 account_id 时改为覆盖那个账号的凭据（重新登录后用）。

    只读客户端文件；凭据加密后入库，不回传给前端。
    """
    require_admin(request)
    platform = require_str(body, "platform")
    source = require_str(body, "source")
    if not (registry.get_platform(platform) or {}).get("local_import"):
        raise ApiError(422, f"{registry.platform_name(platform)} 不支持从本机客户端导入")
    target = optional_str(body, "account_id")
    target_id = int(target) if target else None
    if target_id is not None:
        row = db.one("SELECT platform FROM accounts WHERE id = ?", (target_id,))
        if not row:
            raise ApiError(404, "账号不存在")
        if row["platform"] != platform:
            raise ApiError(422, "账号平台与要导入的平台不一致")
    try:
        credential, _edition, label = local.credential_for(platform, source)
    except (LocalImportError, ValueError) as e:
        raise ApiError(422, str(e) or "account_id 必须是整数")
    alias = (optional_str(body, "alias") or "").strip() or label
    encrypted = security.encrypt(credential)
    if target_id is not None:
        # 重新导入说明已经重新登录：之前因登录失效被标记的账号一并恢复
        db.update("accounts", target_id, {"credential_ref": encrypted, "status": "active"})
        return account_overview(target_id)
    new_id = db.insert("accounts", {
        "platform": platform, "alias": alias, "status": "active",
        "credential_ref": encrypted, "created_at": db.now()})
    return account_overview(new_id)


@endpoint("/api/import/scan")
def scan_local(request, body: dict):
    require_admin(request)
    platform = require_str(request.query_params, "platform")
    if platform not in local.PLATFORMS:
        raise ApiError(422, f"{registry.platform_name(platform)} 不支持从本机客户端导入")
    return local.scan(platform)


@endpoint("/api/accounts/{account_id}", methods=("GET", "PUT", "DELETE"))
def account_detail(request, body: dict):
    account_id = path_int(request, "account_id")
    if not db.one("SELECT id FROM accounts WHERE id = ?", (account_id,)):
        raise ApiError(404, "账号不存在")

    if request.method == "GET":
        return account_overview(account_id)

    if request.method == "DELETE":
        with db.tx() as c:
            for table in ACCOUNT_ROW_TABLES:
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
        # 换了新凭据多半是重新登录过：之前因登录失效被标记的账号自动恢复
        row = db.one("SELECT status FROM accounts WHERE id = ?", (account_id,))
        if credential and row["status"] == "expired" and "status" not in changes:
            changes["status"] = "active"
    if changes:
        db.update("accounts", account_id, changes)
    if "channel" in body:
        _save_channel(account_id, body["channel"])
    return account_overview(account_id)


@endpoint("/api/accounts/{account_id}/probe", methods=("POST",))
def probe(request, body: dict):
    """测试连接：只读。查登录态和余额，不签到；续期产生的新凭据会写回账号。"""
    try:
        return creds.probe_account(path_int(request, "account_id"))
    except LookupError:
        raise ApiError(404, "账号不存在")


@endpoint("/api/accounts/{account_id}/refresh", methods=("POST",))
def refresh(request, body: dict):
    try:
        return creds.refresh_account(path_int(request, "account_id"))
    except LookupError:
        raise ApiError(404, "账号不存在")


@endpoint("/api/accounts/{account_id}/credential")
def credential(request, body: dict):
    """只返回凭据的状态（是否已设置、版本、距过期天数），永不返回凭据本身。"""
    row = db.one("SELECT * FROM accounts WHERE id = ?", (path_int(request, "account_id"),))
    if not row:
        raise ApiError(404, "账号不存在")
    return creds.credential_status(row)
