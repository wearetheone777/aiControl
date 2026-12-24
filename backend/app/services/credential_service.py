"""账号的凭据服务：测试连接、手动续期、凭据状态。都是只读或只影响凭据本身，不产生签到记录。"""
from __future__ import annotations

import json
from datetime import datetime

from .. import config, db, security
from ..adapters.base import AdapterResult
from ..adapters.credentials import days_left, jwt_exp, timestamp
from . import channel_service, checkin_service as cs


def _adapter(a):
    return channel_service.build(a, dry_run=True)


def credential_fields(credential: str) -> dict:
    """账号表里"存了一份新凭据"该写的字段：密文 + 写入时刻。

    时刻是 F16 的令牌年龄起点（刷新令牌满 N 天就主动续一次）；空凭据只清值，不刷时间，
    免得把"删掉凭据"记成"刚拿到新令牌"。
    """
    if not credential:
        return {"credential_ref": ""}
    return {"credential_ref": security.encrypt(credential), "credential_issued_at": db.now()}


def _public(res) -> dict:
    """给接口用的结果：不带要回写的凭据。"""
    return {"ok": res.result == "ok", "result": res.result, "message": res.message, "code": res.code,
            "data": {k: v for k, v in res.detail.items() if k != "credential_update"}}


def _keep(a, res) -> None:
    if res.detail.get("credential_update"):
        notes = cs.save_credential(a, res.detail["credential_update"])
        if notes:
            res.detail["snapshot"] = notes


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
    if res.result == "ok" and a["platform"] == "doubao":
        # 豆包账号资料里有真实昵称：测试连接通过时顺手抓一次并保存（失败不影响探活结果）
        try:
            from . import nickname_service
            nickname_service.refresh_account(account_id)
        except Exception:
            pass
    if res.result == "ok":
        balance = adapter.balance()
        _keep(a, balance)
        if balance.result == "ok":
            out["data"]["points"] = balance.points_after
    return out


def refresh_account(account_id: int) -> dict:
    """手动续期：用 refreshToken 换新 accessToken，新凭据写回账号。

    续期归属不在 aiControl 时直接拒绝：客户端正登录着同一份会话 / 凭据与客户端快照同一条会话 /
    从外部工具收编的共享会话，轮换都会把另一边的会话顶掉。
    """
    a = cs.get_account(account_id)
    if not a:
        raise LookupError(account_id)
    if a["credential_ref"] and not channel_service.refresh_allowed_for(a):
        return _public(AdapterResult(result="no_entry", code="renewal_not_ours",
                                     message="这份登录会话不归 aiControl 续期（客户端正用着 / 与客户端快照同一会话 / 外部工具共享会话），已跳过"))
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


# ---------------------------------------------------------------- F16 按令牌年龄续期
# 续期令牌多数是"30 天内没用就作废"或"每次轮换都有寿命"：等 accessToken 过期再续风险太大，
# 满 15 天就主动换一次，让刷新令牌始终保持在年轻状态。每 6 小时巡视一遍。
DEFAULT_RENEW_AGE_DAYS = 15
DEFAULT_PATROL_HOURS = 6
# F125：续期令牌自己的寿命进窗口就提前续（借鉴 wb2api 的 keepalive_refresh_window=168h）。
# WorkBuddy 发的是 30 天的 Offline 令牌；只看"凭据写入满 15 天"会漏掉刚导入但令牌快过期的情况。
DEFAULT_REFRESH_WINDOW_DAYS = 7


def credential_age_days(a, now=None) -> float | None:
    """凭据（含续期令牌）写入 / 续期到现在多少天。

    优先用 credential_issued_at；老账号没有这个值（补列前的数据）回落到 created_at，
    两个都没有就返回 None——"算不出来"比"当成 0 天"安全，不会平白触发一次续期。
    """
    keys = a.keys()
    issued = a["credential_issued_at"] if "credential_issued_at" in keys else None
    base = issued or (a["created_at"] if "created_at" in keys else None)
    if not base:
        return None
    try:
        started = datetime.fromisoformat(str(base).replace(" ", "T"))
    except ValueError:
        return None
    current = now or config.now()
    return round(max(0.0, (current - started).total_seconds() / 86400), 2)


def _refresh_window_days(window_days: int | None = None) -> int:
    if window_days is not None:
        return max(int(window_days), 0)
    try:
        from . import settings as _settings
        return max(int(_settings.get("credential_refresh_window_days") or 0), 0)
    except Exception:
        return DEFAULT_REFRESH_WINDOW_DAYS


def _in_refresh_window(cred: dict, now, window_days: int) -> bool:
    """续期令牌的 JWT exp 落在窗口内：再不续，令牌本身就过期，账号只能重新登录。"""
    if window_days <= 0:
        return False
    exp = _refresh_expiry(cred)
    if not exp:
        return False
    return exp - float((now or config.now()).timestamp()) <= window_days * 86400


def renew_candidates(age_days: int = DEFAULT_RENEW_AGE_DAYS, now=None,
                     window_days: int | None = None) -> list[dict]:
    """该主动续期的账号：启用中、有凭据、凭据里带续期令牌、不归客户端管，且满足任一条：

    - 凭据写入满 N 天（F16 的令牌年龄）；
    - 续期令牌自己的到期时间进入窗口（F125，默认 7 天）——刚导入/刚登录的老令牌也会被提前续掉。
    """
    window = _refresh_window_days(window_days)
    out = []
    for a in db.all("SELECT * FROM accounts WHERE status = 'active' AND credential_ref != '' ORDER BY id"):
        if not channel_service.refresh_allowed_for(a):
            continue                      # 客户端正在登录：续期归客户端
        cred = _load(a)
        if not cred or not _can_refresh(cred):
            continue                      # 没有续期令牌 / 不支持续期
        age = credential_age_days(a, now)
        due_window = _in_refresh_window(cred, now, window)
        if not due_window and (age is None or age < age_days):
            continue
        out.append({"id": a["id"], "alias": a["alias"], "platform": a["platform"], "age_days": age,
                    "refresh_window": due_window})
    return out


def patrol(age_days: int = DEFAULT_RENEW_AGE_DAYS, do_refresh: bool = True) -> dict:
    """巡视一遍：把满 N 天的凭据续一次。返回计数与逐条结果，供日志 / 面板展示。

    续期成功会刷新 credential_issued_at（年龄从这一刻重新起算）；失败如实记，不重试、不标记失效
    以外的东西（refresh_account 只会在服务端明确拒绝时把账号标成 expired）。
    """
    candidates = renew_candidates(age_days)
    result = {"checked": len(candidates), "renewed": 0, "failed": 0, "items": []}
    for item in candidates:
        if not do_refresh:
            result["items"].append({**item, "ok": None, "message": "演练：只列出不续期"})
            continue
        out = refresh_account(item["id"])
        ok = bool(out.get("ok"))
        result["renewed" if ok else "failed"] += 1
        result["items"].append({**item, "ok": ok, "message": out.get("message", ""), "code": out.get("code", "")})
    return result


def audit(now=None, window_days: int | None = None) -> dict:
    """登录态体检（照 wb2api 的 auth-audit 口径）：待重登 / 续期令牌 ≤N 天 / ≤3 天 / 快过期总数。

    待重登 = 已经失效（status=expired）或根本没有凭据的账号；≤N 天 = 续期令牌进窗口但还没续的。
    只统计，不改状态；给凭据巡视的日志与排错用。
    """
    window = _refresh_window_days(window_days)
    urgent = min(3, window) if window else 3
    out = {"reauth": 0, "expired": 0, "renew_soon": 0, "urgent": 0, "window_days": window, "items": []}
    current = now or config.now()
    for a in db.all("SELECT * FROM accounts WHERE status != 'deleted' ORDER BY id"):
        cred = _load(a)
        if a["status"] == "expired" or not cred:
            out["reauth"] += 1
            if a["status"] == "expired":
                out["expired"] += 1
            out["items"].append({"id": a["id"], "alias": a["alias"], "platform": a["platform"], "kind": "reauth"})
            continue
        exp = _refresh_expiry(cred)
        if not exp:
            continue
        days = (exp - float(current.timestamp())) / 86400
        if window and days <= window:
            out["renew_soon"] += 1
            if days <= urgent:
                out["urgent"] += 1
            out["items"].append({"id": a["id"], "alias": a["alias"], "platform": a["platform"],
                                  "kind": "urgent" if days <= urgent else "soon", "days_left": round(days, 1)})
    return out

