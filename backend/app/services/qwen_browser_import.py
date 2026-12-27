"""千问办公：从本机浏览器登录态导入账号（不依赖浏览器扩展）。

扫描本机 Chrome / Edge / Chromium / Brave / Firefox 里 qwenwork.cn（国内版）/ qwenwork.ai（国际版）的
Cookie → 调网页端 /user/v2/account-context 确认是哪个账号 → 导入为账号（已存在则更新凭据）。
只读浏览器文件；Cookie 只在后端内存与加密凭据库里流转，接口响应、日志都不含明文。
"""
from __future__ import annotations

import json

import httpx

from .. import db, security
from ..adapters import browser_cookies as bc
from ..adapters.local import cookie_header
from ..adapters.qwenwork import CONTEXT_WEB_PATH, CONTEXT_WEB_QUERY, WEB_BASES, WEB_UA, quota_of, unwrap_data
from . import checkin_service as cs
from . import credential_service as creds

HOSTS = {"cn": "qwenwork.cn", "intl": "qwenwork.ai"}
ALL_HOSTS = tuple(HOSTS.values())
_CONTEXT_TIMEOUT = 15.0


def _context(edition: str, cookie: str, timeout: float = _CONTEXT_TIMEOUT) -> dict:
    """用浏览器 Cookie 调一次网页端 account-context，确认是哪个账号、余额多少。不返回/不记录 Cookie。"""
    base = WEB_BASES.get(edition)
    if not base:
        return {"ok": False, "code": "edition", "message": "edition 只能是 cn 或 intl"}
    headers = {"Accept": "application/json", "User-Agent": WEB_UA, "Cookie": cookie,
               "Origin": base, "Referer": base + "/app/"}
    try:
        with httpx.Client(timeout=timeout) as client:
            reply = client.get(base + CONTEXT_WEB_PATH, params=CONTEXT_WEB_QUERY, headers=headers)
    except httpx.HTTPError as e:
        return {"ok": False, "code": "network", "message": f"连不上千问办公（{type(e).__name__}）"}
    if reply.status_code in (401, 403):
        return {"ok": False, "code": "no_session", "message": "登录态无效或已过期"}
    if reply.status_code >= 400:
        return {"ok": False, "code": str(reply.status_code),
                "message": f"account-context 查询失败（HTTP {reply.status_code}）"}
    try:
        body = reply.json()
    except ValueError:
        return {"ok": False, "code": "bad_json", "message": "account-context 响应不是 JSON"}
    data = unwrap_data(body)
    user = data.get("user") if isinstance(data, dict) else None
    if not isinstance(user, dict) or not (user.get("id") or user.get("name")):
        return {"ok": False, "code": "no_user", "message": "account-context 响应里没有账号信息"}
    name = str(user.get("name") or user.get("nickname") or user.get("username") or "").strip()
    email = str(user.get("email") or "").strip()
    uid = user.get("id") or user.get("user_id")
    plan = data.get("plan") if isinstance(data.get("plan"), dict) else {}
    return {"ok": True, "uid": str(uid) if uid is not None else "", "name": name or email, "email": email,
            "balance": quota_of(data).get("balance"), "plan": str(plan.get("name") or "")}


def _cookie_pairs(header: str) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for part in str(header or "").split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name.strip():
            pairs.add((name.strip(), value))
    return pairs


def _same_cookie(a: str, b: str) -> bool:
    left, right = _cookie_pairs(a), _cookie_pairs(b)
    return bool(left) and left == right


def _load_accounts() -> list[dict]:
    rows = db.all("SELECT id, alias, credential_ref FROM accounts WHERE platform = 'qwenwork' "
                  "AND status != 'deleted' ORDER BY id")
    out = []
    for row in rows:
        cred: dict = {}
        if row["credential_ref"]:
            try:
                parsed = json.loads(security.decrypt(row["credential_ref"]) or "{}")
                cred = parsed if isinstance(parsed, dict) else {}
            except Exception:
                cred = {}
        out.append({"id": row["id"], "alias": row["alias"], "cred": cred, "uid": str(cred.get("uid") or "")})
    return out


def _find_existing(accounts: list[dict], uid: str, header: str) -> dict | None:
    """同一个千问账号已导入过（按 uid / Cookie 内容认；扩展导入的老账号没记 uid 时调一次接口认）。"""
    for acct in accounts:
        if uid and acct["uid"] == uid:
            return acct
        stored = str(acct["cred"].get("cookie") or "").strip()
        if stored and _same_cookie(stored, header):
            return acct
    for acct in accounts:
        if acct["uid"]:
            continue
        stored = str(acct["cred"].get("cookie") or "").strip()
        if not stored:
            continue
        info = _context(str(acct["cred"].get("edition") or "cn"), stored)
        if not info.get("ok") or not info.get("uid"):
            continue
        acct["uid"] = info["uid"]
        if info["uid"] == uid:
            return acct
    return None


def _group_by_edition(cookies: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {}
    for cookie in cookies:
        domain = str(cookie.get("domain") or "").lstrip(".").lower()
        for edition, host in HOSTS.items():
            if domain == host or domain.endswith("." + host):
                groups.setdefault(edition, []).append(cookie)
                break
    return groups


def _status_of(code: str) -> str:
    return {"browser_running": "browser_running", "app_bound": "app_bound"}.get(code, "error")


def scan() -> dict:
    """扫描本机浏览器里千问办公的登录态。返回候选列表（不含 Cookie 明文）。"""
    profiles = bc.list_profiles()
    accounts = _load_accounts()
    candidates: list[dict] = []
    for profile in profiles:
        base = {"profile_id": profile.id, "browser_id": profile.browser_id,
                "browser": profile.browser_name, "profile": profile.profile_name}
        try:
            result = bc.read_site_cookies(profile, ALL_HOSTS)
        except bc.BrowserCookieError as e:
            if e.code == "no_cookies":
                continue
            candidates.append({**base, "edition": "", "status": _status_of(e.code), "message": e.message,
                               "account": None, "existing_account": None})
            continue
        except Exception as e:
            candidates.append({**base, "edition": "", "status": "error",
                               "message": f"读取浏览器登录态失败（{type(e).__name__}）",
                               "account": None, "existing_account": None})
            continue
        for edition, group in _group_by_edition(result["cookies"]).items():
            header, _ = cookie_header(group, HOSTS[edition], "")
            if not header:
                continue
            entry = {**base, "edition": edition, "account": None, "existing_account": None}
            info = _context(edition, header)
            if not info.get("ok"):
                entry.update(status="invalid", message=info.get("message") or "登录态无效或已过期")
                candidates.append(entry)
                continue
            uid = str(info.get("uid") or "")
            display = info.get("name") or uid or "千问办公"
            entry["account"] = {"uid": uid, "name": info.get("name") or "", "email": info.get("email") or "",
                                "balance": info.get("balance"), "plan": info.get("plan") or ""}
            acct = _find_existing(accounts, uid, header)
            if acct:
                entry.update(status="existing", message=f"已导入为 #{acct['id']}（{acct['alias']}）",
                             existing_account={"id": acct["id"], "alias": acct["alias"]})
            else:
                entry.update(status="ready", message=f"识别到账号 {display}")
            candidates.append(entry)
    return {"candidates": candidates, "profiles": len(profiles)}


def import_candidate(profile_id: str, edition: str = "", *, account_id: int | None = None,
                     alias: str = "") -> dict:
    """把指定浏览器配置里的千问办公登录态导入为账号：没导入过就新建，已存在（或指定了 account_id）就更新凭据。"""
    profile = next((p for p in bc.list_profiles() if p.id == profile_id), None)
    if profile is None:
        raise ValueError("浏览器配置不存在或已经变化，请重新扫描")
    try:
        result = bc.read_site_cookies(profile, ALL_HOSTS)
    except bc.BrowserCookieError as e:
        raise ValueError(e.message) from None
    groups = _group_by_edition(result["cookies"])
    edition = (edition or "").strip().lower()
    if edition:
        if edition not in HOSTS:
            raise ValueError("edition 只能是 cn 或 intl")
        if edition not in groups:
            raise ValueError("这个浏览器配置里没有该版本的千问办公登录态，请重新扫描")
    else:
        edition = "cn" if "cn" in groups else ("intl" if "intl" in groups else "")
        if not edition:
            raise ValueError("这个浏览器配置里没有千问办公登录态，请重新扫描")
    header, _ = cookie_header(groups[edition], HOSTS[edition], "")
    if not header:
        raise ValueError("浏览器里的千问办公 Cookie 为空，请先在浏览器登录")
    info = _context(edition, header)
    if not info.get("ok"):
        raise ValueError(f"千问办公登录态不可用：{info.get('message') or '请先在浏览器重新登录'}")
    uid = str(info.get("uid") or "")
    cred = {"cookie": header, "edition": edition}
    if uid:
        cred["uid"] = uid
    if info.get("name"):
        cred["username"] = info["name"]
    if info.get("email"):
        cred["email"] = info["email"]
    accounts = _load_accounts()
    target = None
    if account_id is not None:
        target = next((a for a in accounts if int(a["id"]) == int(account_id)), None)
        if target is None:
            raise ValueError("要更新的账号不存在，或不是千问办公账号")
    else:
        target = _find_existing(accounts, uid, header)
    stored = creds.credential_fields(json.dumps(cred, ensure_ascii=False))
    display = info.get("name") or uid or "千问办公"
    if target is not None:
        # 覆盖已有账号 = 重新导入：先核对身份——浏览器里登录的若不是这个账号就拒绝（防串号），什么都不写
        creds.assert_same_identity(target["id"], json.dumps(cred, ensure_ascii=False))
        row = db.one("SELECT * FROM accounts WHERE id = ?", (target["id"],)) or {}
        failing = creds.needs_reimport_verify(row)
        old = target["cred"]
        unchanged = (_same_cookie(str(old.get("cookie") or ""), header)
                     and str(old.get("edition") or "cn") == edition)
        if unchanged:
            return {"created": False, "updated": False, "account": cs.account_overview(target["id"]),
                    "message": f"账号 #{target['id']}（{target['alias']}）已经导入过，登录态没有变化"}
        db.update("accounts", target["id"], {**stored, "status": "active"})
        out = {"created": False, "updated": True, "account": cs.account_overview(target["id"]),
               "message": f"已更新账号 #{target['id']}（{target['alias']}）的浏览器登录态"}
        if failing:
            # 导入前是失效 / 已吊销 / 疑似被吊销：导入后主动做一次只读验证并落台账，通过才算真的恢复
            out["reimport_verify"] = creds.verify_reimport(target["id"], was_expired=row["status"] == "expired")
            out["account"] = cs.account_overview(target["id"])
        return out
    name = (alias or "").strip() or display
    new_id = db.insert("accounts", {
        "platform": "qwenwork", "alias": name[:40], "status": "active",
        **stored, "created_at": db.now()})
    return {"created": True, "updated": False, "account": cs.account_overview(new_id),
            "message": f"已从 {profile.browser_name} 导入千问办公账号（{display}）"}
