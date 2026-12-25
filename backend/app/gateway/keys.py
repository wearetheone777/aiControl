"""网关 Key：主 Key 全池可用；子 Key 可设配额、账号白名单、模型白名单、池范围与到期时间。

Key 只在生成那一次以明文返回，库里存 SHA-256 哈希 + 一小段用于辨认的提示；
比对时用哈希查表（数据库索引本身是定长比较，配合 hmac.compare_digest 校验取回的行）。
网关鉴权与面板的 X-AIC-Token 是两套：调用方把 Base URL 指过来时只带 Bearer Key。

子 Key 限制求交：请求必须同时满足日请求配额、总请求上限、未过期、模型在白名单里、
账号在账号白名单里且属于允许的池；任何一项为空表示该项不限。主 Key 默认不限模型与池，但配置了同样生效（账号白名单除外）。
"""
from __future__ import annotations

import fnmatch
import hashlib
import hmac
import json
import secrets
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

from .. import config, db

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


def _column(row, name: str, default=None):
    """兼容升级前还没补列的老行 / 测试里手工构造的 dict。"""
    try:
        value = row[name]
    except (KeyError, IndexError):
        return default
    return default if value is None else value


def clean_models(value) -> list[str]:
    """模型白名单：字符串数组或逗号分隔字符串；支持 * 通配（如 wb-*、trae/*）。"""
    if value is None:
        return []
    if isinstance(value, str):
        items = [x.strip() for x in value.replace("，", ",").split(",")]
    elif isinstance(value, list):
        items = [str(x).strip() for x in value if isinstance(x, (str, int, float))]
    else:
        raise ValueError("models 必须是字符串数组")
    out: list[str] = []
    for item in items:
        item = item[:80]
        if item and item not in out:
            out.append(item)
    return out[:100]


def clean_pool_scope(value) -> list[str]:
    """池范围：只能填网关认识的池名（workbuddy / trae / qoder / codearts）。"""
    from . import config as gw
    if value is None:
        return []
    if isinstance(value, str):
        items = [x.strip().lower() for x in value.replace("，", ",").split(",") if x.strip()]
    elif isinstance(value, list):
        items = [str(x).strip().lower() for x in value if str(x).strip()]
    else:
        raise ValueError("pool_scope 必须是字符串数组")
    out: list[str] = []
    for item in items:
        if item not in gw.KNOWN_POOLS:
            raise ValueError(f"pool_scope 里有不认识的池：{item}（可选：{' / '.join(gw.KNOWN_POOLS)}）")
        if item not in out:
            out.append(item)
    return out


def clean_expires_at(value) -> str | None:
    """到期时间：ISO 时间（只写日期按当天 23:59:59 算）；带时区的换算成配置时区的本地时间。"""
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ValueError("expires_at 要是 ISO 时间字符串，如 2026-12-31T23:59:00")
    text = value.strip().replace("Z", "+00:00")
    if len(text) == 10:
        text += "T23:59:59"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError("expires_at 要是 ISO 时间字符串，如 2026-12-31T23:59:00") from None
    if dt.tzinfo is not None:
        dt = dt.astimezone(ZoneInfo(config.TIMEZONE)).replace(tzinfo=None)
    return dt.isoformat(timespec="seconds")


def clean_total_limit(value) -> int:
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("total_limit 要是不小于 0 的整数（0 表示不限）")
    return value


def _is_expired(row) -> bool:
    raw = _column(row, "expires_at", "")
    if not raw:
        return False
    try:
        return datetime.fromisoformat(str(raw)) <= config.now()
    except ValueError:
        return False


def generate(label: str, kind: str = "sub", daily_limit: int = 0, allow_accounts=None, *,
             models=None, pool_scope=None, expires_at=None, total_limit=0) -> tuple[int, str]:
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
           "allow_accounts": json.dumps(ids),
           "models": json.dumps(clean_models(models), ensure_ascii=False),
           "pool_scope": json.dumps(clean_pool_scope(pool_scope), ensure_ascii=False),
           "expires_at": clean_expires_at(expires_at), "total_limit": clean_total_limit(total_limit),
           "created_at": db.now(), "last_used": None}
    return db.insert("gateway_keys", row), key


def _owner_names() -> dict[int, str]:
    """owner_id → 用户名。一次取全表给列表用，避免每行一次查询。

    用户表不是 OWNED_TABLES 成员，作用域内查询不会被改写成只查自己；取不到（极老库 / 手工建的库
    没有 users 表）就返回空映射——归属解析不出来按「归属缺失」处理，不让整张 Key 列表跟着 500。
    """
    try:
        rows = db.all("SELECT id, username FROM users")
    except sqlite3.Error:
        return {}
    return {int(r["id"]): str(r["username"] or "") for r in rows}


def _owner_of(row, owners: dict[int, str] | None = None) -> tuple[int, str | None]:
    """行上的 owner_id 与解析到的用户名；解析不到名字即为归属缺失（owner_id = 0 或指向已删用户）。"""
    try:
        owner_id = int(_column(row, "owner_id", 0) or 0)
    except (TypeError, ValueError):
        owner_id = 0
    names = owners if owners is not None else _owner_names()
    return owner_id, (names.get(owner_id) or None)


def public(row, owners: dict[int, str] | None = None) -> dict:
    """面板 / 接口输出的 Key 视图。

    多用户下追加归属三字段（owner_id / owner_name / owner_missing）：管理员要能看出每条 Key 属于谁、
    哪条 Key 归属缺失（这类 Key 走网关一律 403 missing_owner，面板不能让它看起来像正常的）。
    单用户下 owner_id = 0 是唯一合法归属，不加任何字段——既有前端读到的键集合保持不变。
    """
    out = {"id": row["id"], "label": row["label"], "kind": row["kind"], "hint": row["key_hint"],
           "enabled": bool(row["enabled"]), "daily_limit": int(row["daily_limit"] or 0),
           "allow_accounts": db.loads(row["allow_accounts"], []),
           "models": db.loads(_column(row, "models", "[]"), []),
           "pool_scope": db.loads(_column(row, "pool_scope", "[]"), []),
           "expires_at": _column(row, "expires_at", None),
           "expired": _is_expired(row),
           "total_limit": int(_column(row, "total_limit", 0) or 0),
           "created_at": db.iso(row["created_at"]), "last_used": db.iso(row["last_used"]),
           "master": row["kind"] == MASTER}
    if config.AUTH_MODE == "multi":
        owner_id, owner_name = _owner_of(row, owners)
        out["owner_id"] = owner_id
        out["owner_name"] = owner_name
        out["owner_missing"] = owner_name is None
    return out


def list_keys() -> list[dict]:
    rows = db.all("SELECT * FROM gateway_keys ORDER BY id")
    owners = _owner_names() if config.AUTH_MODE == "multi" else None
    return [public(r, owners) for r in rows]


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
    if "models" in changes:
        fields["models"] = json.dumps(clean_models(changes["models"]), ensure_ascii=False)
    if "pool_scope" in changes or "pools" in changes:
        fields["pool_scope"] = json.dumps(clean_pool_scope(changes.get("pool_scope", changes.get("pools"))),
                                          ensure_ascii=False)
    if "expires_at" in changes:
        fields["expires_at"] = clean_expires_at(changes["expires_at"])
    if "total_limit" in changes:
        value = changes["total_limit"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("total_limit 要是不小于 0 的整数（0 表示不限）")
        fields["total_limit"] = value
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
    """校验 Bearer Key；不存在 / 已禁用 / 已过期 / 超配额时抛 KeyAuthError（401 / 403 / 429）。"""
    key = bearer(token)
    if not key.startswith(PREFIX) or len(key) < 20:
        raise KeyAuthError(401, "缺少或无效的网关 Key：在 Authorization: Bearer 里带上面板生成的 Key")
    row = db.one("SELECT * FROM gateway_keys WHERE key_hash = ?", (_hash(key),))
    if not row or not hmac.compare_digest(row["key_hash"], _hash(key)):
        raise KeyAuthError(401, "网关 Key 不存在")
    if not row["enabled"]:
        raise KeyAuthError(403, "这个网关 Key 已被禁用")
    if _is_expired(row):
        raise KeyAuthError(403, f"这个网关 Key 已于 {_column(row, 'expires_at', '')} 到期")
    limit = int(row["daily_limit"] or 0)
    if limit > 0:
        used = int(db.scalar("SELECT COUNT(*) FROM gateway_usage WHERE key_id = ? AND substr(ts, 1, 10) = ?",
                             (row["id"], db.now()[:10])) or 0)
        if used >= limit:
            raise KeyAuthError(429, f"API Key 已达今日配额上限（{limit} 次/日），明天自动恢复")
    total_limit = int(_column(row, "total_limit", 0) or 0)
    if total_limit > 0:
        used_total = int(db.scalar("SELECT COUNT(*) FROM gateway_usage WHERE key_id = ?", (row["id"],)) or 0)
        if used_total >= total_limit:
            raise KeyAuthError(429, f"API Key 已达总请求上限（{total_limit} 次）")
    db.update("gateway_keys", row["id"], {"last_used": db.now()})
    return dict(row)


def allows_account(key_row, account_id: int) -> bool:
    """子 Key 的账号白名单：空表示不限；主 Key 始终不限。"""
    if not key_row or key_row["kind"] == MASTER:
        return True
    try:
        allowed = set(json.loads(key_row["allow_accounts"] or "[]"))
    except ValueError:
        allowed = set()
    return not allowed or int(account_id) in allowed


def model_patterns(key_row) -> list[str]:
    if not key_row:
        return []
    raw = _column(key_row, "models", "[]")
    try:
        patterns = json.loads(raw) if isinstance(raw, str) else list(raw or [])
    except ValueError:
        patterns = []
    return [str(p).strip() for p in patterns if str(p).strip()]


def pool_scope_of(key_row) -> list[str]:
    if not key_row:
        return []
    raw = _column(key_row, "pool_scope", "[]")
    try:
        items = json.loads(raw) if isinstance(raw, str) else list(raw or [])
    except ValueError:
        items = []
    return [str(p).strip().lower() for p in items if str(p).strip()]


def allows_model(key_row, model: str, pool: str = "") -> bool:
    """子 Key 的模型白名单：空表示不限；支持 * 通配，接受裸模型名或 池/模型 写法。"""
    patterns = model_patterns(key_row)
    if not patterns:
        return True
    name = str(model or "").strip().lower()
    if not name:
        return False
    candidates = {name}
    if "/" in name:
        candidates.add(name.split("/", 1)[1])
    if pool:
        candidates.add(f"{str(pool).strip().lower()}/{name}")
    for pattern in patterns:
        low = pattern.lower()
        if any(fnmatch.fnmatchcase(candidate, low) for candidate in candidates):
            return True
    return False


def allows_pool(key_row, pool_name: str) -> bool:
    scope = pool_scope_of(key_row)
    if not scope:
        return True
    return str(pool_name or "").strip().lower() in scope


def has_any() -> bool:
    return bool(db.scalar("SELECT COUNT(*) FROM gateway_keys WHERE enabled = 1"))


# ---------------------------------------------------------------- F55 备份迁移
# 按库里的存法原样搬运用的列；allow_accounts 单独转成数组，导入时要按账号 id 映射改写（models / pool_scope 也是数组）
BACKUP_FIELDS = ("label", "kind", "key_hash", "key_hint", "enabled", "daily_limit", "models", "pool_scope",
                 "expires_at", "total_limit", "created_at", "last_used")


def backup_rows() -> list[dict]:
    """F55 备份用：原样列出 Key（哈希、提示、配额、各项限制、到期、范围）。库里没有明文，也就无从导出。

    多用户下 db 层按当前 owner 过滤，与账号的导出范围一致。
    """
    out = []
    for r in db.all("SELECT * FROM gateway_keys ORDER BY id"):
        row = {name: r[name] for name in BACKUP_FIELDS}
        row["allow_accounts"] = [int(x) for x in db.loads(r["allow_accounts"], []) if str(x).isdigit()]
        # 这两列库里是 JSON 字符串，备份里存成数组（备份文件是给人 / 给别的版本看的）
        row["models"], row["pool_scope"] = db.loads(r["models"], []), db.loads(r["pool_scope"], [])
        out.append(row)
    return out


def restore_row(row: dict) -> int:
    """F55 备份还原：把导出时那一行按原样写回（哈希不重新生成），返回新 id。

    备份文件是外部输入：形状不对就抛 ValueError，由调用方计入跳过，不让一条坏数据打断整次还原。
    池范围里本机不认识的池（更新版本导出的）直接丢掉——收窄总比放宽安全，也不至于整把 Key 导不进来。
    """
    from . import config as gw
    digest = str(row.get("key_hash") or "")
    label = str(row.get("label") or "").strip()[:40]
    if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest) or not label:
        raise ValueError("网关 Key 行不完整")
    kind = row.get("kind") if row.get("kind") in KINDS else "sub"
    try:
        daily, total = clean_total_limit(row.get("daily_limit")), clean_total_limit(row.get("total_limit"))
        expires, models = clean_expires_at(row.get("expires_at")), clean_models(row.get("models"))
    except ValueError as e:
        raise ValueError(f"网关 Key「{label}」的限制不合法：{e}") from None
    pools = [str(p).strip().lower() for p in (row.get("pool_scope") or [])
             if isinstance(p, str) and p.strip().lower() in gw.KNOWN_POOLS]
    allowed = [int(x) for x in (row.get("allow_accounts") or []) if isinstance(x, int) and not isinstance(x, bool)]
    return db.insert("gateway_keys", {
        "label": label, "kind": kind, "key_hash": digest, "key_hint": str(row.get("key_hint") or "")[:40],
        "enabled": 1 if row.get("enabled") else 0, "daily_limit": daily, "allow_accounts": json.dumps(allowed),
        "models": json.dumps(models, ensure_ascii=False), "pool_scope": json.dumps(pools, ensure_ascii=False),
        "expires_at": expires, "total_limit": total, "created_at": row.get("created_at") or db.now(),
        "last_used": row.get("last_used")})
