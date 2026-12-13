"""账号的凭据服务：测试连接、手动续期、凭据状态。都是只读或只影响凭据本身，不产生签到记录。"""
from __future__ import annotations

import json

from .. import db, security
from ..adapters.base import AdapterResult
from ..adapters.credentials import days_left, jwt_exp, timestamp
from ..adapters.factory import get_adapter
from . import checkin_service as cs


def _adapter(a):
    return get_adapter(a["platform"], credential=security.decrypt(a["credential_ref"]), dry_run=True)


def _public(res) -> dict:
    """给接口用的结果：不带要回写的凭据。"""
    return {"ok": res.result == "ok", "result": res.result, "message": res.message, "code": res.code,
            "data": {k: v for k, v in res.detail.items() if k != "credential_update"}}


def _keep(a, res) -> None:
    if res.detail.get("credential_update"):
        cs.save_credential(a, res.detail["credential_update"])


def _mark(a, res) -> None:
    """登录态确实失效才标记 expired；恢复后（测试通过）自动改回 active，不让账号一直卡在失效状态。"""
    if res.result == "no_session" and not res.session_valid:
        db.update("accounts", a["id"], {"status": "expired"})
    elif res.result == "restricted":
        db.update("accounts", a["id"], {"status": "restricted"})
    elif res.result == "ok":
        db.update("accounts", a["id"], {"status": "active"})


def probe_account(account_id: int) -> dict:
    """测试连接：查登录态（只读），通过后再查余额。不签到、不写签到记录。"""
    a = cs.get_account(account_id)
    if not a:
        raise LookupError(account_id)
    adapter = _adapter(a)
    res = adapter.probe()
    _keep(a, res)
    _mark(a, res)
    out = _public(res)
    if res.result == "ok":
        balance = adapter.balance()
        _keep(a, balance)
        if balance.result == "ok":
            out["data"]["points"] = balance.points_after
    return out


def refresh_account(account_id: int) -> dict:
    """手动续期：用 refreshToken 换新 accessToken，新凭据写回账号。"""
    a = cs.get_account(account_id)
    if not a:
        raise LookupError(account_id)
    adapter = _adapter(a)
    action = getattr(adapter, "refresh", None)
    res = action() if action else AdapterResult(
        result="no_entry", message=f"{adapter.platform_name} 不支持自动续期，请在客户端重新登录后更新凭据")
    _keep(a, res)
    _mark(a, res)
    return _public(res)


def _load(a) -> dict | None:
    """解密并解析账号凭据；没有设置或解析不了返回 None。"""
    if not a["credential_ref"]:
        return None
    try:
        cred = json.loads(security.decrypt(a["credential_ref"]) or "")
    except ValueError:
        return None
    return cred if isinstance(cred, dict) else None


def _can_refresh(cred: dict) -> bool:
    """凭据里带了续期令牌：accessToken 到期时适配器会自动换新。"""
    auth = cred.get("auth") if isinstance(cred.get("auth"), dict) else {}
    return any(source.get(key) for source in (cred, auth) for key in ("refresh_token", "refreshToken"))


def _refresh_expiry(cred: dict) -> int:
    """续期令牌自己的到期时间（JWT 里读 exp）。续期令牌一失效，账号就得重新登录。"""
    auth = cred.get("auth") if isinstance(cred.get("auth"), dict) else {}
    for source in (cred, auth):
        for key in ("refresh_token", "refreshToken"):
            token = source.get(key)
            if isinstance(token, str) and token:
                exp = jwt_exp(token)
                if exp:
                    return int(exp)
    return 0


def credential_status(a) -> dict:
    """凭据是否已设置、哪个版本、距过期多少天。不返回凭据内容。"""
    out = {"has_credential": bool(a["credential_ref"]), "edition": None, "expires_in_days": None,
           "renewable": False, "refresh_expires_in_days": None}
    cred = _load(a)
    if cred is None:
        return out
    out["edition"] = cred.get("edition") or None
    out["renewable"] = _can_refresh(cred)
    auth = cred.get("auth") if isinstance(cred.get("auth"), dict) else cred
    # 过期时间优先看凭据里记下的（秒 / 毫秒 / ISO 都认）；没有再从 JWT 里读
    expires_at = timestamp(auth.get("expiresAt") or auth.get("expires_at"))
    if not expires_at:
        token = auth.get("accessToken") or auth.get("token") or ""
        expires_at = jwt_exp(token) if isinstance(token, str) else 0
    out["expires_in_days"] = days_left(float(expires_at))
    refresh_at = _refresh_expiry(cred)
    out["refresh_expires_in_days"] = days_left(float(refresh_at)) if refresh_at else None
    return out


def expiry_risk_detail(a) -> dict | None:
    """要提醒的凭证风险：{"days_left", "kind"}；不需要提醒返回 None。

    kind=access 是没有续期令牌、accessToken 到期就彻底失效；
    kind=refresh 是虽然能自动续期，但续期令牌本身也有寿命，它一过期同样要重新登录。
    """
    cred = _load(a)
    if cred is None:
        return None
    if _can_refresh(cred):
        refresh_days = credential_status(a)["refresh_expires_in_days"]
        return {"days_left": refresh_days, "kind": "refresh"} if refresh_days is not None else None
    days = credential_status(a)["expires_in_days"]
    return {"days_left": days, "kind": "access"} if days is not None else None


def expiry_risk(a) -> int | None:
    """快过期、过期后签到会失败的凭证，距过期还有多少天（accessToken 或续期令牌，取实际会失效的那个）。"""
    risk = expiry_risk_detail(a)
    return risk["days_left"] if risk else None
