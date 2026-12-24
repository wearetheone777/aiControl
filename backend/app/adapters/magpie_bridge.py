"""aiControl ↔ magpie 的华为云凭据桥接（只用于 CodeArts / OfficeAce）。

magpie 仍承担这两个平台的模型路由；华为云 refresh_token 是一次性轮换的，
两边各存一份 refresh_token 会互相作废（STS5.1806）。因此约定：
  * aiControl 是签到与续期的拥有者：签到前从 magpie 的 plugin-auth.json 取较新的一份（route 刚续过期也能跟上）；
  * aiControl 每次续期成功后立刻把新令牌写回 magpie 对应的 plugin-auth 条目（保持 magpie 的原始结构），
    magpie 宿主按 mtime 重读文件，模型路由无感继续用新令牌；
  * 若 magpie 先一步续期（expires 更晚），下次 aiControl 使用前自动采用 magpie 的那份。

凭据里的 magpie_key 标明对应 magpie plugin-auth.json 的键（如 codearts#74ac3825 / officeace）。
文件路径可用环境变量 AICTRL_MAGPIE_AUTH 覆盖；文件不存在或没有对应条目时全部静默跳过。
"""
from __future__ import annotations

import copy
import json
import os
import time
from pathlib import Path

from .huawei_oauth import CODEARTS_CLIENT_ID, OFFICEACE_CLIENT_ID, iso_utc, parse_timestamp

DEFAULT_AUTH_PATH = Path.home() / ".config" / "magpie" / "plugin-auth.json"


def auth_path() -> Path:
    raw = os.environ.get("AICTRL_MAGPIE_AUTH")
    return Path(raw) if raw else DEFAULT_AUTH_PATH


def _load() -> dict | None:
    path = auth_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _parse_json_field(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def read_entry(key: str) -> dict | None:
    if not key:
        return None
    data = _load()
    entry = (data or {}).get(key)
    return copy.deepcopy(entry) if isinstance(entry, dict) else None


def entry_to_credential(platform: str, key: str, entry: dict) -> dict:
    """magpie plugin-auth 条目 → aiControl 规范凭据字段（不泄密、只做字段名映射）。"""
    acc = _parse_json_field(entry.get("access"))
    if not acc:
        return {}
    if platform == "officeace":
        ak = acc.get("access") or acc.get("access_key_id")
        sk = acc.get("secret") or acc.get("secret_access_key")
        st = acc.get("securityToken") or acc.get("security_token")
        expires = acc.get("expiresAt") or acc.get("expires_at") or entry.get("expires")
        refresh = entry.get("refresh") or acc.get("refreshToken") or acc.get("refresh_token")
        verifier = acc.get("codeVerifier") or acc.get("code_verifier") or ""
        dpop = acc.get("dpopPrivateJwk") or acc.get("dpop_private_key_jwk")
        client = acc.get("oauth_client") or (CODEARTS_CLIENT_ID if acc.get("access_key_id") else OFFICEACE_CLIENT_ID)
        mkey = acc.get("modelAppKey") or acc.get("model_app_key") or ""
        msecret = acc.get("modelAppSecret") or acc.get("model_app_secret") or ""
        base = acc.get("maasBaseUrl") or acc.get("maas_base_url") or ""
        project_id = acc.get("projectId") or acc.get("project_id") or ""
        account_id = acc.get("accountId") or acc.get("domain_id") or entry.get("accountId") or ""
        uid = entry.get("uid") or acc.get("uid") or account_id
        phone = acc.get("user_phone") or ""
    else:
        ak = acc.get("access_key_id") or acc.get("ak")
        sk = acc.get("secret_access_key") or acc.get("sk")
        st = acc.get("security_token")
        expires = acc.get("expires_at") or entry.get("expires")
        refresh = entry.get("refresh") or acc.get("refresh_token")
        verifier = acc.get("code_verifier") or ""
        dpop = acc.get("dpop_private_key_jwk")
        client = acc.get("oauth_client") or CODEARTS_CLIENT_ID
        mkey = acc.get("model_app_key") or ""
        msecret = acc.get("model_app_secret") or ""
        base = acc.get("maas_base_url") or ""
        project_id = acc.get("project_id") or ""
        account_id = entry.get("accountId") or acc.get("account_id") or acc.get("domain_id") or acc.get("uid") or entry.get("uid") or ""
        uid = entry.get("uid") or acc.get("uid") or account_id
        phone = acc.get("user_phone") or ""
    out = {
        "ak": ak or "", "sk": sk or "", "security_token": st or "",
        "expires_at": iso_utc(expires), "refresh_token": refresh or "",
        "code_verifier": verifier, "dpop_private_key_jwk": dpop,
        "session_id": acc.get("session_id") or "",
        "oauth_client": client, "uid": uid or "", "account_id": account_id or "",
        "phone": phone or "", "magpie_key": key,
    }
    if mkey or msecret:
        out["model_app_key"] = mkey
        out["model_app_secret"] = msecret
    if base:
        out["maas_base_url"] = base
    if project_id:
        out["project_id"] = project_id
    return {k: v for k, v in out.items() if v not in (None, "")}


def credential_to_entry(platform: str, cred: dict, old_entry: dict | None = None) -> dict:
    """aiControl 规范凭据 → magpie plugin-auth 条目（保持 magpie 原有字段名与结构）。"""
    old = copy.deepcopy(old_entry) if isinstance(old_entry, dict) else {}
    old_acc = _parse_json_field(old.get("access"))
    expires_iso = iso_utc(cred.get("expires_at"))
    expires_ts = parse_timestamp(expires_iso if expires_iso else cred.get("expires_at"))
    expires_ms = int((expires_ts or time.time()) * 1000)
    refresh = cred.get("refresh_token") or old.get("refresh") or ""
    if platform == "officeace":
        acc = {
            **old_acc,
            "modelAppKey": cred.get("model_app_key", old_acc.get("modelAppKey", "")),
            "modelAppSecret": cred.get("model_app_secret", old_acc.get("modelAppSecret", "")),
            "maasBaseUrl": cred.get("maas_base_url", old_acc.get("maasBaseUrl", "")),
            "access": cred.get("ak") or old_acc.get("access", ""),
            "secret": cred.get("sk") or old_acc.get("secret", ""),
            "securityToken": cred.get("security_token") or old_acc.get("securityToken", ""),
            "projectId": cred.get("project_id", old_acc.get("projectId", "")),
            "expiresAt": expires_iso,
            "refreshToken": refresh,
            "codeVerifier": cred.get("code_verifier", old_acc.get("codeVerifier", "")),
            "dpopPrivateJwk": cred.get("dpop_private_key_jwk") or old_acc.get("dpopPrivateJwk"),
            "session_id": cred.get("session_id", old_acc.get("session_id", "")),
            "accountId": old_acc.get("accountId") or cred.get("account_id") or old.get("accountId", ""),
            "user_phone": cred.get("phone") or old_acc.get("user_phone", ""),
            "oauth_client": cred.get("oauth_client") or old_acc.get("oauth_client") or OFFICEACE_CLIENT_ID,
            "uid": old.get("uid") or old_acc.get("uid") or cred.get("uid") or "",
        }
        entry = {**old, "type": "oauth", "refresh": refresh,
                 "access": json.dumps(acc, ensure_ascii=False, separators=(",", ":")),
                 "expires": expires_ms}
        account_id = old.get("accountId") or cred.get("account_id") or ""
        uid = old.get("uid") or cred.get("uid") or account_id
        if account_id:
            entry["accountId"] = account_id
        if uid:
            entry["uid"] = uid
        return entry
    acc = {
        **old_acc,
        "access_key_id": cred.get("ak") or old_acc.get("access_key_id", ""),
        "secret_access_key": cred.get("sk") or old_acc.get("secret_access_key", ""),
        "security_token": cred.get("security_token") or old_acc.get("security_token", ""),
        "expires_at": expires_iso,
        "refresh_token": refresh,
        "code_verifier": cred.get("code_verifier", old_acc.get("code_verifier", "")),
        "dpop_private_key_jwk": cred.get("dpop_private_key_jwk") or old_acc.get("dpop_private_key_jwk"),
        "session_id": cred.get("session_id", old_acc.get("session_id", "")),
        "oauth_client": cred.get("oauth_client") or old_acc.get("oauth_client") or CODEARTS_CLIENT_ID,
        "user_phone": cred.get("phone") or old_acc.get("user_phone", ""),
    }
    if cred.get("model_app_key") or old_acc.get("model_app_key"):
        acc["model_app_key"] = cred.get("model_app_key") or old_acc.get("model_app_key")
        acc["model_app_secret"] = cred.get("model_app_secret") or old_acc.get("model_app_secret")
    if cred.get("maas_base_url") or old_acc.get("maas_base_url"):
        acc["maas_base_url"] = cred.get("maas_base_url") or old_acc.get("maas_base_url")
    if cred.get("project_id") or old_acc.get("project_id"):
        acc["project_id"] = cred.get("project_id") or old_acc.get("project_id")
    entry = {**old, "type": "oauth", "refresh": refresh,
             "access": json.dumps(acc, ensure_ascii=False, separators=(",", ":")),
             "expires": expires_ms}
    uid = old.get("uid") or cred.get("uid") or ""
    account_id = old.get("accountId") or uid
    if uid:
        entry["uid"] = uid
    if account_id:
        entry["accountId"] = account_id
    return entry


def adopt_from_magpie(platform: str, cred: dict) -> dict | None:
    """magpie 里的那份更新（expires 更晚）时返回应合并进 aiControl 凭据的字段，否则 None。"""
    key = str(cred.get("magpie_key") or "")
    if not key:
        return None
    entry = read_entry(key)
    if not entry:
        return None
    fresh = entry_to_credential(platform, key, entry)
    if not fresh or not fresh.get("ak") or not fresh.get("sk"):
        return None
    fresh_ts = parse_timestamp(fresh.get("expires_at")) or 0
    cur_ts = parse_timestamp(cred.get("expires_at")) or 0
    changed_token = fresh.get("refresh_token") and fresh.get("refresh_token") != cred.get("refresh_token")
    if fresh_ts > cur_ts + 1 or (changed_token and fresh_ts >= cur_ts):
        return fresh
    return None


def mirror_to_magpie(platform: str, cred: dict) -> bool:
    """把 aiControl 当前的凭据写回 magpie plugin-auth.json 对应条目；失败不影响签到。"""
    key = str(cred.get("magpie_key") or "")
    if not key:
        return False
    path = auth_path()
    if not path.exists():
        return False
    for _ in range(3):
        data = _load()
        if data is None:
            return False
        old = data.get(key) if isinstance(data.get(key), dict) else None
        data[key] = credential_to_entry(platform, cred, old)
        try:
            tmp = path.with_name(path.name + f".aicontrol-{os.getpid()}.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, path)
            return True
        except OSError:
            time.sleep(0.05)
    return False
