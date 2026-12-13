"""网关 Key：主 Key 全池可用；子 Key 可设日请求配额与账号白名单。

Key 只在生成那一次以明文返回，库里存 SHA-256 哈希 + 一小段用于辨认的提示；
比对时用哈希查表（数据库索引本身是定长比较，配合 hmac.compare_digest 校验取回的行）。
网关鉴权与面板的 X-AIC-Token 是两套：调用方把 Base URL 指过来时只带 Bearer Key。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets

from .. import db

PREFIX = "aic-gw-"
KINDS = ("master", "sub")
MASTER = "master"


class KeyAuthError(Exception):
    """Key 相关错误：带 HTTP 状态与给调用方的文案。"""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def generate(label: str, kind: str = "sub", daily_limit: int = 0, allow_accounts=None) -> tuple[int, str]:
    """新建 Key，返回 (id, 明文)。明文只有这一次拿得到。"""
    if kind not in KINDS:
        raise ValueError(f"kind 只能是：{' / '.join(KINDS)}")
    if not str(label).strip():
        raise ValueError("label 不能为空")
    if isinstance(daily_limit, bool) or not isinstance(daily_limit, int) or daily_limit < 0:
        raise ValueError("daily_limit 要是不小于 0 的整数（0 表示不限）")
    ids = [int(x) for x in (allow_accounts or []) if str(x).strip().isdigit()]
    key = PREFIX + secrets.token_urlsafe(24)
    row = {"label": str(label).strip()[:40], "kind": kind, "key_hash": _hash(key),
           "key_hint": key[:len(PREFIX) + 4] + "…" + key[-4:], "enabled": 1, "daily_limit": daily_limit,
           "allow_accounts": json.dumps(ids), "created_at": db.now(), "last_used": None}
    return db.insert("gateway_keys", row), key


def public(row) -> dict:
    return {"id": row["id"], "label": row["label"], "kind": row["kind"], "hint": row["key_hint"],
            "enabled": bool(row["enabled"]), "daily_limit": int(row["daily_limit"] or 0),
            "allow_accounts": db.loads(row["allow_accounts"], []), "created_at": db.iso(row["created_at"]),
            "last_used": db.iso(row["last_used"]), "master": row["kind"] == MASTER}


def list_keys() -> list[dict]:
    return [public(r) for r in db.all("SELECT * FROM gateway_keys ORDER BY id")]


def get(key_id: int) -> dict | None:
    row = db.one("SELECT * FROM gateway_keys WHERE id = ?", (key_id,))
    return public(row) if row else None


def update(key_id: int, changes: dict) -> dict:
    if not db.one("SELECT id FROM gateway_keys WHERE id = ?", (key_id,)):
        raise LookupError(key_id)
    fields: dict = {}
    if "label" in changes:
        label = str(changes["label"] or "").strip()
        if not label:
            raise ValueError("label 不能为空")
        fields["label"] = label[:40]
    if "enabled" in changes:
        fields["enabled"] = 1 if changes["enabled"] else 0
    if "daily_limit" in changes:
        value = changes["daily_limit"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("daily_limit 要是不小于 0 的整数（0 表示不限）")
        fields["daily_limit"] = value
    if "allow_accounts" in changes:
        fields["allow_accounts"] = json.dumps([int(x) for x in (changes["allow_accounts"] or [])
                                               if str(x).strip().isdigit()])
    if "kind" in changes:
        if changes["kind"] not in KINDS:
            raise ValueError(f"kind 只能是：{' / '.join(KINDS)}")
        fields["kind"] = changes["kind"]
    if fields:
        db.update("gateway_keys", key_id, fields)
    return get(key_id)


def delete(key_id: int) -> None:
    if not db.one("SELECT id FROM gateway_keys WHERE id = ?", (key_id,)):
        raise LookupError(key_id)
    # 用量记录保留（把 key_id 置空），历史统计不因为删 Key 而失真
    with db.tx() as c:
        c.execute("UPDATE gateway_usage SET key_id = NULL WHERE key_id = ?", (key_id,))
        c.execute("DELETE FROM gateway_keys WHERE id = ?", (key_id,))


def bearer(token: str) -> str:
    header = str(token or "").strip()
    return header[7:].strip() if header.lower().startswith("bearer ") else header


def verify(token: str) -> dict:
    """校验 Bearer Key；不存在 / 已禁用 / 超配额时抛 KeyAuthError（401 / 403 / 429）。"""
    key = bearer(token)
    if not key.startswith(PREFIX) or len(key) < 20:
        raise KeyAuthError(401, "缺少或无效的网关 Key：在 Authorization: Bearer 里带上面板生成的 Key")
    row = db.one("SELECT * FROM gateway_keys WHERE key_hash = ?", (_hash(key),))
    if not row or not hmac.compare_digest(row["key_hash"], _hash(key)):
        raise KeyAuthError(401, "网关 Key 不存在")
    if not row["enabled"]:
        raise KeyAuthError(403, "这个网关 Key 已被禁用")
    limit = int(row["daily_limit"] or 0)
    if limit > 0:
        used = int(db.scalar("SELECT COUNT(*) FROM gateway_usage WHERE key_id = ? AND substr(ts, 1, 10) = ?",
                             (row["id"], db.now()[:10])) or 0)
        if used >= limit:
            raise KeyAuthError(429, f"API Key 已达今日配额上限（{limit} 次/日），明天自动恢复")
    db.update("gateway_keys", row["id"], {"last_used": db.now()})
    return dict(row)


def allows_account(key_row, account_id: int) -> bool:
    """子 Key 的账号白名单：空表示不限；主 Key 始终不限。"""
    if key_row["kind"] == MASTER:
        return True
    try:
        allowed = set(json.loads(key_row["allow_accounts"] or "[]"))
    except ValueError:
        allowed = set()
    return not allowed or int(account_id) in allowed


def has_any() -> bool:
    return bool(db.scalar("SELECT COUNT(*) FROM gateway_keys WHERE enabled = 1"))
