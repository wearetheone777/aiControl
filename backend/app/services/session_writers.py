"""写者占用检测：同一账号是否还有另一个写者（单写多读的「写」这一侧）。

为什么（2026-12-27 WorkBuddy #33 / #67）：同一份登录态被 aiControl、wb2api、官方客户端多方消费，谁都可能去
续期；refreshToken 多为一次性轮换，服务端一旦判定重放就吊销整条会话族。所以续期之前要先回答：
「这个账号还有别人在写吗？」有，就把本处降级为只读——不续期、不发请求，由持有该会话的一方去续。

检测三类持有者（holders）：
- db            本库里另一个账号行持同一平台账号（按 uid / JWT sub 身份比对，跨 owner 也算）。它自己也会续期
                （启用中、来源与归属都允许）时是一个写者；只读来源的行只算消费方。
- external_dir  设置 workbuddy_auth_dirs 里的外部目录（wb2api 的 auths/ 等）有同 uid 的会话：sid 不同是
                另一条会话（另一个写者），sid 相同是共用一条一次性 refreshToken（更糟）。两种都算写者。
- snapshot      账号库凭据与已绑定的客户端快照是同一份会话（switcher.sync.account_shares_client_session）。

只要存在另一个写者 → conflict。报告里只有计数、文件名、账号别名与属主 id，不带任何令牌 / jti。
只读、不联网、不改库；任何一步读不出来都按「没发现」处理，不连带打断签到。
"""
from __future__ import annotations

import json

from .. import db, security
from ..adapters.credentials import identity_claims
from ..switcher import renew
from ..switcher import sync as switcher_sync

READ_ONLY_CODE = "read_only_conflict"
_EXTERNAL_PLATFORMS = ("workbuddy",)
_EXTERNAL_SCAN_LIMIT = 50


def _fingerprinted(cred) -> set[str]:
    try:
        return switcher_sync.credential_fingerprints(cred)
    except Exception:
        return set()


def _db_holders(a, identity: set[str], mine: set[str]) -> list[dict]:
    """本库里持同一平台账号的其它账号行（跨 owner）。"""
    if not identity and not mine:
        return []
    try:
        with db.owner_scope(None):        # 跨 owner 扫表：同一个平台账号被别的属主也加了一行时也要认出来
            rows = db.all("SELECT * FROM accounts WHERE platform = ? AND id != ? AND status != 'deleted'",
                          (a["platform"], int(a["id"])))
    except Exception:
        return []
    from . import channel_service       # 延迟导入：channel_service 的续期判定反过来要用本模块
    out = []
    for row in rows:
        if not row["credential_ref"]:
            continue
        try:
            other = json.loads(security.decrypt(row["credential_ref"]) or "")
        except Exception:
            continue
        if not isinstance(other, dict):
            continue
        shared = bool(_fingerprinted(other) & mine)
        if not shared and not (identity_claims(other) & identity):
            continue
        out.append({"kind": "db", "ref": f"#{row['id']} {row['alias']}",
                    "owner_id": int(row["owner_id"]) if "owner_id" in row.keys() and row["owner_id"] is not None else None,
                    "same_session": shared,
                    "writer": str(row["status"] or "") == "active" and channel_service.refresh_allowed_base(row)})
    return out


def _external_holders(a, cred: dict, uid: str, mine: set[str]) -> list[dict]:
    """外部目录（wb2api 的 auths/ 等）里同 uid 的会话；一个目录最多算一个持有者。"""
    if not uid or str(a["platform"] or "").lower() not in _EXTERNAL_PLATFORMS:
        return []
    try:
        folders = renew.external_auth_dirs()
    except Exception:
        return []
    out = []
    for folder in folders:
        named = folder / f"workbuddy-{uid}.json"
        candidates = [named] if named.is_file() else []
        try:
            candidates += [p for p in sorted(folder.glob("*.json")) if p != named][:_EXTERNAL_SCAN_LIMIT]
        except OSError:
            continue
        for path in candidates:
            found = renew.read_external_auth(path)
            if not found or str(found.get("uid") or "") != uid:
                continue
            out.append({"kind": "external_dir", "ref": path.name, "owner_id": None,
                        "same_session": bool(_fingerprinted(found) & mine), "writer": True})
            break
    return out


def _snapshot_holder(a) -> list[dict]:
    """账号库凭据与已绑定的客户端快照是同一份会话：客户端也在用这份登录态，而且会续它自己那份。"""
    try:
        shared = bool(switcher_sync.account_shares_client_session(a))
    except Exception:
        shared = False
    return [{"kind": "snapshot", "ref": "已绑定的客户端快照", "owner_id": None, "same_session": True, "writer": True}] if shared else []


def detect(a) -> dict:
    """{"conflict": bool, "consumers": int, "holders": [...], "reason": str}。consumers 把本处自己算进去。"""
    empty = {"conflict": False, "consumers": 1, "holders": [], "reason": ""}
    if not hasattr(a, "keys") or "credential_ref" not in a.keys() or not a["credential_ref"]:
        return empty                                   # 没有凭据：没有东西可续，也没有可占用的写者
    from . import credential_service
    cred = credential_service._load(a)
    if not isinstance(cred, dict):
        return empty
    auth = cred.get("auth") if isinstance(cred.get("auth"), dict) else {}
    account = cred.get("account") if isinstance(cred.get("account"), dict) else {}
    uid = str(cred.get("uid") or auth.get("uid") or account.get("uid") or account.get("userId") or "").strip()
    identity, mine = identity_claims(cred), _fingerprinted(cred)
    holders = _db_holders(a, identity, mine) + _external_holders(a, cred, uid, mine) + _snapshot_holder(a)
    return {"conflict": any(h["writer"] for h in holders), "consumers": 1 + len(holders),
            "holders": holders, "reason": describe(holders)}


def describe(holders: list[dict]) -> str:
    """持有者的人话清单（给面板 / 拒绝续期的提示用）。"""
    parts = []
    for h in holders:
        if h["kind"] == "db":
            what = "与本处是同一条会话" if h["same_session"] else "另有一条会话"
            can = "，且它也在续期" if h["writer"] else "（只读）"
            owner = f"，属主 {h['owner_id']}" if h.get("owner_id") else ""
            parts.append(f"本库 {h['ref']}{owner} 持有同一账号（{what}{can}）")
        elif h["kind"] == "external_dir":
            what = "与本处是同一条会话" if h["same_session"] else "另有一条会话（sid 不同）"
            parts.append(f"外部目录 {h['ref']} 持有同一账号（{what}）")
        else:
            parts.append(f"{h['ref']}与本处是同一条会话（客户端会续它自己那份）")
    return "；".join(parts)


def read_only_note(info: dict) -> str:
    """「该账号有 N 个消费方，本处只读」+ 原因。"""
    note = f"该账号有 {int(info.get('consumers') or 1)} 个消费方，本处只读"
    reason = str(info.get("reason") or "")
    return f"{note}：{reason}" if reason else note


def summary(a) -> dict:
    """给面板 / 接口的字段：计数、持有者清单（不含凭据）、是否只读。"""
    info = detect(a)
    return {"read_only": bool(info["conflict"]), "consumer_count": int(info["consumers"]),
            "holders": [dict(h) for h in info["holders"]], "read_only_reason": read_only_note(info) if info["conflict"] else ""}
