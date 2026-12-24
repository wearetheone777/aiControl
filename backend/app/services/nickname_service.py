"""账号昵称抓取与保存：把平台上的可读昵称写回凭据的 username 字段，供账号列表 / 签到页 / 搜索展示。

只改展示名，不动令牌，也不刷新 credential_issued_at（令牌没换，凭据年龄与终态幂等判定保持不变）。
目前能从平台接口在线取到昵称的是豆包：
  POST /alice/profile/self_brief → data.profile_brief.nickname（可读昵称）/ user_name（内部登录名 user_xxx）。
其它平台的昵称来自凭据本身或本机客户端（见 services/account_identity.py），不在这里发网络请求。
"""
from __future__ import annotations

import json

from .. import db, security
from ..adapters import doubao as doubao_adapter
from ..adapters import local
from ..adapters.credentials import merge_update
from . import account_identity


def fetch_nickname(platform: str, credential_text: str) -> str:
    """在线取平台昵称；取不到或平台没有公开接口抛异常 / 返回空串。"""
    if platform == "doubao":
        return doubao_adapter.DoubaoAdapter(credential_text).nickname()
    return ""


def _store_username(account: dict, name: str) -> bool:
    """把昵称合并进凭据的 username 字段（只改这一个字段）；没有变化返回 False。"""
    try:
        current = json.loads(security.decrypt(account["credential_ref"] or "") or "{}")
    except ValueError:
        return False
    if not isinstance(current, dict) or current.get("username") == name:
        return False
    merged = merge_update(current, {"username": name})
    db.update("accounts", account["id"],
              {"credential_ref": security.encrypt(json.dumps(merged, ensure_ascii=False))})
    return True


def refresh_account(account_id: int) -> dict:
    """抓取并保存一个账号的平台昵称；返回前后对比与是否写回。"""
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    if not row:
        raise LookupError(account_id)
    a = dict(row)
    text = ""
    if a["credential_ref"]:
        try:
            text = security.decrypt(a["credential_ref"])
        except Exception:
            text = ""
    before = account_identity.username_of(a["platform"], text) if text else ""
    name, error = "", ""
    if text:
        try:
            name = fetch_nickname(a["platform"], text).strip()
        except Exception as e:          # 网络 / 登录失效等：保留现有显示名，不因昵称抓取报错
            error = str(e) or type(e).__name__
    if name and local.doubao_internal_username(name):
        name = ""
    saved = _store_username(a, name) if name else False
    return {"account_id": a["id"], "platform": a["platform"], "alias": a["alias"],
            "before": before, "after": name or before, "fetched": name, "saved": saved,
            "error": error}


def sync_all(platform: str = "") -> dict:
    """批量刷新启用中账号的昵称（默认全部平台，只有豆包会发请求）。"""
    rows = db.all("SELECT id, platform FROM accounts WHERE status = 'active' ORDER BY id")
    results = [refresh_account(r["id"]) for r in rows if not platform or r["platform"] == platform]
    return {"ok": True, "total": len(results),
            "fetched": sum(1 for r in results if r["fetched"]),
            "saved": sum(1 for r in results if r["saved"]),
            "items": results}
