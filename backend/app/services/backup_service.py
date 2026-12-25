"""加密备份：把账号凭据、通知设置、自定义平台打成一个口令加密的文件，可在另一台机器 / 另一个库还原。

口令只用来派生密钥（PBKDF2-HMAC-SHA256 + 随机盐），文件里不落口令本身；
换成本机的 Fernet 密钥再存回库，所以备份文件与本机 .secret.key 无关，可以跨机搬运。

两种还原模式：
  replace 先清空账号 / 设置 / 自定义平台再全部写入（迁移、恢复出厂前的备份用这个）
  merge   只补本机没有的（账号按 平台+别名，自定义平台按 key，设置按 key），已有的保持本机版本

F55：网关也一并带走——网关 Key（库里只有哈希，原样搬，换机器后原来的明文 Key 照常能用）、网关设置与模型路由、
Key 的账号白名单（账号就是池的成员，按 平台+别名 对到本机的新 id）。
"""
from __future__ import annotations

import base64
import json
import os
import re
from datetime import date
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from .. import db, security
from ..services import credential_service
from ..services import settings as st

FORMAT = "aictrl-backup"
VERSION = 1
ITERATIONS = 200_000
# 备份里带的设置：文本项 + 密钥项 + 数值项 + 事件开关。密钥解密后备份里是明文，靠口令加密保护。
# F104 的云端同步设置不带走：它是这台设备的部署配置（新设备本来就要先填同步配置才拉得到备份），
# 同步口令更不该出现在用它加密的备份里。
SETTING_KEYS = tuple(key for key in (*st.TEXT_KEYS, *st.SECRET_KEYS, *st.RANGES, "notify_events",
                                     # F43 补 HTTPDNS（DoH）的开关；地址与地址族在 TEXT_KEYS 里已经带上
                                     "httpdns_enabled")
                    if key not in st.SYNC_KEYS)


class BackupError(ValueError):
    """备份文件不对、版本不认识或口令错误。"""


def _derive(passphrase: str, salt: bytes, iterations: int) -> bytes:
    if not passphrase:
        raise BackupError("备份口令不能为空")
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iterations)
    return base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8")))


def _account_rows(include_credentials: bool = True) -> list[dict]:
    out = []
    for a in db.all("SELECT * FROM accounts ORDER BY id"):
        credential, unreadable = "", False
        if include_credentials and a["credential_ref"]:
            credential = security.decrypt(a["credential_ref"]) or ""
            # 是密文却解不开：本机的 .secret.key 和加密时不是同一把。废密文不进备份，给账号打个标记
            if credential == a["credential_ref"] and security.is_ciphertext(credential):
                credential, unreadable = "", True
        proxy_label = ""
        if a["proxy_id"]:
            proxy = db.one("SELECT label FROM proxies WHERE id = ?", (a["proxy_id"],))
            proxy_label = proxy["label"] if proxy else ""
        out.append({"id": a["id"],      # F55：导出机器上的 id，导入时拿来改写网关 Key 的账号白名单
                    "platform": a["platform"], "alias": a["alias"], "status": a["status"],
                    "credential": credential, "unreadable": unreadable,
                    "has_credential": bool(a["credential_ref"]),
                    "created_at": db.iso(a["created_at"]), "last_checkin_at": db.iso(a["last_checkin_at"]),
                    # F16：凭据写入时刻跟着走，还原到新机器后令牌年龄不至于从 0 重算
                    "credential_issued_at": db.iso(a["credential_issued_at"]) if "credential_issued_at" in a.keys() else None,
                    "proxy_label": proxy_label if include_credentials else "",
                    "proxy_source_id": a["proxy_id"] if include_credentials else None})
    return out


def _proxy_rows(include_credentials: bool) -> list[dict]:
    """F42 代理池随完整备份迁移；不含凭据的包没有代理 URL，也不导出这些条目。"""
    if not include_credentials:
        return []
    out = []
    for row in db.all("SELECT * FROM proxies ORDER BY id"):
        try:
            url = security.decrypt(row["url_ref"]) or ""
        except Exception:
            url = ""
        if not url:
            continue
        out.append({"id": row["id"], "label": row["label"], "url": url, "enabled": bool(row["enabled"]),
                    "expires_at": row["expires_at"], "created_at": db.iso(row["created_at"])})
    return out


def _settings_rows(include_secrets: bool = True) -> dict:
    """按 settings 表的存法取值：列里是 JSON，密钥项的 JSON 字符串本身又是密文。

    include_secrets=False（F81 不含凭据的导出）时不读密钥项，通知密码 / Webhook 地址不进备份。
    """
    out = {}
    for row in db.all("SELECT key, value FROM settings WHERE key IN (" + ",".join("?" * len(SETTING_KEYS)) + ")",
                      SETTING_KEYS):
        if row["key"] in st.SECRET_KEYS and not include_secrets:
            continue
        try:
            value = json.loads(row["value"])
        except ValueError:
            continue
        if row["key"] in st.SECRET_KEYS:
            value = security.decrypt(value) if isinstance(value, str) else ""
        if value not in (None, "", []):
            out[row["key"]] = value
    return out


# ---------------------------------------------------------------- F55 网关
def _gateway_key_rows(include_credentials: bool) -> list[dict]:
    """网关 Key 按库里的存法原样导出：哈希、提示、配额、各项限制、到期、范围。库里没有明文，也就不导明文。

    include_credentials=False 的规则：Key 哈希不是能用的凭据（拿哈希当 Bearer 过不了 verify），但它是访问控制数据——
    本机同名的账号如果已经有凭据，还原一把启用着的 Key 就等于凭空放开访问。不含凭据的包对通知密钥项是整项不导
    （文件里的东西不能替持有者办事）；这里照账号凭据的先例处理：行保留、能用的那一半去掉，等本机主人重新弄好——
    Key 一律按「禁用」导出，标签 / 配额 / 模型与账号白名单 / 到期照常带走，还原后要在面板里逐个重新启用。
    """
    from ..gateway import keys as gw_keys
    rows = gw_keys.backup_rows()
    if not include_credentials:
        for row in rows:
            row["enabled"] = 0
    return rows


def _gateway_settings_rows(include_credentials: bool = True) -> dict:
    """网关设置（含模型路由表）。没有一项是加密落库的，原样导出，不需要像凭据那样解了再加密。

    多用户下网关设置是全局的、只有管理员能改（见 api/gateway）。非管理员的作用域里 owner 一定有值：
    这时不导出也不还原，免得拿别人的备份改到全局网关。Key 本身是按 owner 存的行，由 db 层照账号那样过滤。

    include_credentials=False 时去掉自定义出站请求头：值是用户手填的自由文本，可能夹着密钥，
    和通知密钥项一样整个不带。
    """
    if db.current_owner() is not None:
        return {}
    from ..gateway import config as gw
    rows = gw.backup_rows()
    if not include_credentials:
        rows.pop("gateway_extra_headers", None)
    return rows


def _routes_count(settings_rows: dict) -> int:
    routes = (settings_rows or {}).get("gateway_model_routes")
    return len(routes) if isinstance(routes, dict) else 0


def plan(include_credentials: bool = True) -> dict:
    """F81 导出预览：不加密、不落盘，只数一下这次会导出多少东西，给面板在导出前核对。"""
    accounts = db.all("SELECT credential_ref FROM accounts ORDER BY id")
    with_cred = sum(1 for a in accounts if a["credential_ref"])
    settings_rows = _settings_rows(include_credentials)
    gateway_keys, gateway_settings = _gateway_key_rows(include_credentials), _gateway_settings_rows(include_credentials)
    proxies = _proxy_rows(include_credentials)
    return {"include_credentials": bool(include_credentials), "accounts": len(accounts),
            "accounts_with_credentials": with_cred if include_credentials else 0,
            "accounts_without_credentials": len(accounts) - with_cred,
            "settings": len(settings_rows), "custom_platforms": len(_custom_rows()),
            # F55：池成员 = 各 Key 账号白名单的条数
            "gateway_keys": len(gateway_keys), "gateway_routes": _routes_count(gateway_settings),
            "gateway_settings": len(gateway_settings),
            "pool_members": sum(len(k["allow_accounts"]) for k in gateway_keys),
            "proxies": len(proxies)}


def _custom_rows() -> list[dict]:
    return [{"key": r["key"], "name": r["name"], "note": r["note"],
             "fields": db.loads(r["fields"], []), "template": db.loads(r["template"], {})}
            for r in db.all("SELECT * FROM custom_platforms ORDER BY key")]


def export(passphrase: str, include_credentials: bool = True) -> dict:
    """导出备份信封（可直接 JSON 落盘）。凭据解密后放进明文负载，再由口令加密。

    include_credentials=False（F81）：账号只导平台 / 别名 / 状态等元数据（凭据留空），通知密钥类
    设置也不导，用来在不带 token 的前提下搬运账号清单、阈值设置与自定义平台；还原后这些账号要重填凭据。
    """
    salt = os.urandom(16)
    accounts = _account_rows(include_credentials)
    proxies = _proxy_rows(include_credentials)
    gateway_keys, gateway_settings = _gateway_key_rows(include_credentials), _gateway_settings_rows(include_credentials)
    payload = {"accounts": accounts, "proxies": proxies, "settings": _settings_rows(include_credentials),
               "custom_platforms": _custom_rows(), "includes_credentials": bool(include_credentials),
               # F55：老备份没有这两项，导入时按空处理
               "gateway_keys": gateway_keys, "gateway_settings": gateway_settings,
               "counts": {"accounts": len(accounts), "proxies": len(proxies)}}
    token = Fernet(_derive(passphrase, salt, ITERATIONS)).encrypt(
        json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    return {"format": FORMAT, "version": VERSION, "created_at": db.now(),
            "kdf": {"name": "pbkdf2-sha256", "iterations": ITERATIONS, "salt": base64.b64encode(salt).decode()},
            "cipher": "fernet", "token": token.decode(),
            "summary": {"accounts": len(accounts), "credentials": bool(include_credentials),
                        "proxies": len(proxies),
                        "settings": len(payload["settings"]),
                        "custom_platforms": len(payload["custom_platforms"]),
                        "gateway_keys": len(gateway_keys), "gateway_routes": _routes_count(gateway_settings),
                        "gateway_settings": len(gateway_settings),
                        "pool_members": sum(len(k["allow_accounts"]) for k in gateway_keys),
                        "unreadable": sum(1 for a in accounts if a["unreadable"])}}


def _decrypt(envelope: dict, passphrase: str) -> dict:
    if not isinstance(envelope, dict) or envelope.get("format") != FORMAT:
        raise BackupError("这不是 aiControl 的备份文件")
    if int(envelope.get("version") or 0) != VERSION:
        raise BackupError(f"备份版本不认识：{envelope.get('version')}")
    kdf = envelope.get("kdf") or {}
    try:
        salt = base64.b64decode(kdf.get("salt") or "")
        raw = Fernet(_derive(passphrase, salt, int(kdf.get("iterations") or ITERATIONS))).decrypt(
            (envelope.get("token") or "").encode())
        payload = json.loads(raw.decode("utf-8"))
    except (InvalidToken, ValueError, TypeError) as e:
        raise BackupError("备份口令不对，或文件已损坏") from e
    if not isinstance(payload, dict) or not isinstance(payload.get("accounts"), list):
        raise BackupError("备份内容不完整")
    return payload


_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _check_payload_shape(payload: dict) -> None:
    """还原前整份校验负载结构：accounts / custom_platforms 的条目必须是对象，settings 必须是对象。

    避免畸形 / 损坏的备份在 preview / import 时对非 dict 条目调 .get() 抛 AttributeError（500），
    也让 replace 模式在清空任何表之前就因结构不对被挡下（回 422），不会出现"清了一半才崩"。
    """
    accounts = payload.get("accounts")
    if not isinstance(accounts, list) or any(not isinstance(a, dict) for a in accounts):
        raise BackupError("备份内容不完整：accounts 缺失或含非对象条目")
    settings_value = payload.get("settings")
    if settings_value is not None and not isinstance(settings_value, dict):
        raise BackupError("备份内容不完整：settings 不是对象")
    custom = payload.get("custom_platforms")
    if custom is not None and (not isinstance(custom, list) or any(not isinstance(row, dict) for row in custom)):
        raise BackupError("备份内容不完整：custom_platforms 缺失或含非对象条目")


def _valid_setting_value(key: str, value):
    """按 settings 的口径校验一个来自备份的设置值，返回 (是否合法, 规范化后的值)。

    与 settings.update 同源（RANGES / BOOL_KEYS / TEXT_KEYS / SECRET_KEYS / notify_events），
    但不合法时只跳过这一项、不中止整份还原——旧版 / 手改 / 跨版本的备份里出现个别坏值不应该
    放进去污染库（例如 smtp_port="notaport" 会让 settings.public() 的 int() 直接 500）。
    """
    if key in st.RANGES:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
            return False, None
        low, high = st.RANGES[key]
        if not low <= int(value) <= high:
            return False, None
        return True, int(value)
    if key in st.BOOL_KEYS:
        return (True, value) if isinstance(value, bool) else (False, None)
    if key in st.TEXT_KEYS:
        if not isinstance(value, str):
            return False, None
        if key in ("daily_report_time", "auto_backup_time"):
            stripped = value.strip()
            if stripped and not _HHMM_RE.match(stripped):
                return False, None
            return True, stripped
        return True, value
    if key in st.SECRET_KEYS:
        return (True, value) if isinstance(value, str) else (False, None)
    if key == "notify_events":
        allowed = {group["key"] for group in st.EVENT_GROUPS}
        if not isinstance(value, list) or any(not isinstance(v, str) or v not in allowed for v in value):
            return False, None
        return True, sorted(set(value), key=[group["key"] for group in st.EVENT_GROUPS].index)
    return False, None


def preview(envelope: dict, passphrase: str) -> dict:
    """导入前看清备份里有什么、与本机差多少。只解密比对，不写任何表。"""
    from ..adapters import registry

    payload = _auto_payload(envelope) if isinstance(envelope, dict) and envelope.get("mode") == "local_key" \
        else _decrypt(envelope, passphrase)
    _check_payload_shape(payload)
    accounts = [a for a in payload["accounts"] if a.get("platform") and a.get("alias")]
    known = {(r["platform"], r["alias"]) for r in db.all("SELECT platform, alias FROM accounts")}
    local_platforms = {r["key"] for r in db.all("SELECT key FROM custom_platforms")} | set(registry.PLATFORMS)
    settings_keys = {r["key"] for r in db.all("SELECT key FROM settings")}
    wanted_settings = [key for key in payload.get("settings") or {} if key in SETTING_KEYS]
    platforms = [row for row in payload.get("custom_platforms") or [] if row.get("key")]
    # F55：网关 Key 按哈希比对（同一把 Key 本机已有就不重复导）；池成员 = Key 的账号白名单条数
    gw_keys = [row for row in payload.get("gateway_keys") or [] if isinstance(row, dict)]
    gw_settings = payload.get("gateway_settings")
    gw_settings = gw_settings if isinstance(gw_settings, dict) else {}
    members = [old for row in gw_keys for old in (row.get("allow_accounts") or []) if isinstance(old, int)]
    backup_ids = {a.get("id") for a in accounts}
    local_hashes = {r["key_hash"] for r in db.all("SELECT key_hash FROM gateway_keys")}
    return {
        "gateway_keys": len(gw_keys),
        "gateway_keys_new": sum(1 for row in gw_keys if row.get("key_hash") not in local_hashes),
        "gateway_routes": _routes_count(gw_settings), "gateway_settings": len(gw_settings),
        "pool_members": len(members),
        # 对不上备份里任何一个账号的白名单：还原时会跳过
        "pool_members_unmatched": sum(1 for old in members if old not in backup_ids),
        "created_at": envelope.get("created_at"), "version": envelope.get("version"),
        "accounts": len(accounts),
        "accounts_new": sum(1 for a in accounts if (a["platform"], str(a["alias"]).strip()) not in known),
        "accounts_same": sum(1 for a in accounts if (a["platform"], str(a["alias"]).strip()) in known),
        # 导出的机器上就解不开的凭据：还原后这些账号要重新填
        "unreadable_credentials": sum(1 for a in accounts if a.get("unreadable")),
        # F81：这份备份里有没有带凭据（老备份没有这个字段，按带凭据处理）
        "includes_credentials": bool(payload.get("includes_credentials", True)),
        "accounts_with_credentials": sum(1 for a in accounts if a.get("credential")),
        "settings": len(wanted_settings),
        "settings_new": sum(1 for key in wanted_settings if key not in settings_keys),
        "custom_platforms": len(platforms),
        "custom_platforms_new": sum(1 for row in platforms if row["key"] not in
                                    {r["key"] for r in db.all("SELECT key FROM custom_platforms")}),
        "proxies": len([row for row in payload.get("proxies") or [] if isinstance(row, dict)]),
        # 备份里的账号引用了本机没有、备份里也没有的平台：还原后这些账号签不了，先说清楚
        "missing_platforms": sorted({a["platform"] for a in accounts} - local_platforms
                                    - {row["key"] for row in platforms}),
        "current": {"accounts": db.scalar("SELECT COUNT(*) FROM accounts"),
                    "settings": len(settings_keys), "custom_platforms": len(local_platforms - set(registry.PLATFORMS)),
                    "gateway_keys": db.scalar("SELECT COUNT(*) FROM gateway_keys")},
    }


def _clear() -> None:
    """replace 模式：清空与凭据相关的表（抽奖记录保留，只把账号引用置空）。

    全部走 db.execute（带 owner 重写），不对连接直接 execute：多用户下只清当前用户自己的行，
    普通用户的覆盖导入不会把别人的账号、流水和设置一起清掉；single 模式和管理员不受影响。
    """
    with db.tx():
        for table in ("checkin_records", "action_records", "point_ledgers", "point_expiries",
                      "balance_snapshots", "balance_samples", "qoder_rotations", "accounts", "proxies",
                      "settings", "custom_platforms", "gateway_keys"):
            db.execute(f"DELETE FROM {table}")
        db.execute("UPDATE lottery_records SET account_id = NULL WHERE account_id IS NOT NULL")
        # 用量记录保留，key_id 置空（与 keys.delete 一致）
        db.execute("UPDATE gateway_usage SET key_id = NULL WHERE key_id IS NOT NULL")


def _pre_restore_snapshot(summary: dict) -> None:
    """replace 模式清空任何表之前，先写一份自动备份快照到 backups/，作为还原失败 / 清空后的回退点。

    备份负载只携带账号 / 设置 / 自定义平台 / 网关，不携带签到与积分流水历史，
    replace 清空后这些历史无法从本次备份恢复；快照让操作者能在清空后用「导入还原」回退到还原前状态。
    快照写失败不阻断还原（仅把错误记进 summary，还原本身照常进行）。
    """
    try:
        info = auto_backup()
        summary["pre_restore_snapshot"] = info["filename"]
    except Exception as e:  # noqa: BLE001 - 快照失败不能阻断还原
        summary["pre_restore_snapshot"] = None
        summary["snapshot_error"] = str(e)


def import_backup(envelope: dict, passphrase: str, mode: str = "merge") -> dict:
    """还原备份。mode=replace 先清空，mode=merge 只补本机没有的。"""
    if mode not in ("merge", "replace"):
        raise BackupError("mode 只能是 merge 或 replace")
    if isinstance(envelope, dict) and envelope.get("mode") == "local_key":
        return _import_payload(_auto_payload(envelope), mode)
    return _import_payload(_decrypt(envelope, passphrase), mode)


def _import_payload(payload: dict, mode: str) -> dict:
    _check_payload_shape(payload)
    summary = {"mode": mode, "accounts": 0, "accounts_skipped": 0, "proxies": 0, "proxies_skipped": 0,
               "settings": 0, "settings_skipped": 0,
               "custom_platforms": 0, "custom_platforms_skipped": 0, "unreadable": 0,
               # F55：Key 按哈希去重；池成员 = Key 的账号白名单条数，对不上账号的不猜、计为跳过
               "gateway_keys": 0, "gateway_keys_skipped": 0, "gateway_settings": 0, "gateway_settings_skipped": 0,
               "gateway_routes": 0, "pool_members": 0, "pool_members_skipped": 0,
               # 还原前安全快照：replace 模式清空前写一份自动备份，作为回退点
               "pre_restore_snapshot": None}
    has_gateway = "gateway_keys" in payload or "gateway_settings" in payload

    if mode == "replace":
        _pre_restore_snapshot(summary)
        _clear()
    from ..services import custom_service, proxy_service

    proxy_ids = {row["label"]: row["id"] for row in db.all("SELECT id, label FROM proxies")}
    proxy_source_ids: dict[int, int] = {}
    for item in payload.get("proxies") or []:
        if not isinstance(item, dict):
            summary["proxies_skipped"] += 1
            continue
        label = str(item.get("label") or "").strip()[:60]
        try:
            url = proxy_service.clean_url(item.get("url"))
        except ValueError:
            url = ""
        if not label or not url or (mode == "merge" and label in proxy_ids):
            summary["proxies_skipped"] += 1
            continue
        expires = item.get("expires_at")
        if expires not in (None, ""):
            try:
                expires = date.fromisoformat(str(expires)).isoformat()
            except ValueError:
                expires = None
        proxy_id = db.insert("proxies", {
            "label": label, "url_ref": security.encrypt(url),
            "enabled": 1 if item.get("enabled", True) else 0,
            "expires_at": expires, "last_error": "",
            "created_at": item.get("created_at") or db.now()})
        proxy_ids[label] = proxy_id
        if isinstance(item.get("id"), int) and not isinstance(item.get("id"), bool):
            proxy_source_ids[item["id"]] = proxy_id
        summary["proxies"] += 1

    # (平台, 别名) → 本机账号 id。备份里的账号 id → 本机 id 另记在 id_map，给网关 Key 的账号白名单改写用
    known = {(r["platform"], r["alias"]): r["id"] for r in db.all("SELECT id, platform, alias FROM accounts")}
    id_map: dict = {}
    for item in payload["accounts"]:
        platform = str(item.get("platform") or "")
        alias = str(item.get("alias") or "").strip()
        if not platform or not alias:
            continue
        source_id = item.get("id")
        source_id = source_id if isinstance(source_id, int) and not isinstance(source_id, bool) else None
        if (platform, alias) in known:
            summary["accounts_skipped"] += 1
            if source_id is not None:
                id_map[source_id] = known[(platform, alias)]
            continue
        # 导出时就解不开的凭据不写回：留空，面板上显示"未配置凭据"，而不是存一段注定签不了的密文
        unreadable = bool(item.get("unreadable"))
        credential = "" if unreadable else str(item.get("credential") or "")
        row = {"platform": platform, "alias": alias, "status": item.get("status") or "active",
               **credential_service.credential_fields(credential, default_owner=credential_service.OWNER_EXTERNAL),
               "created_at": item.get("created_at") or db.now(), "last_checkin_at": item.get("last_checkin_at")}
        proxy_label = str(item.get("proxy_label") or "").strip()
        source_proxy = item.get("proxy_source_id")
        by_source = (proxy_source_ids.get(source_proxy)
                     if isinstance(source_proxy, int) and not isinstance(source_proxy, bool) else None)
        row["proxy_id"] = by_source or (proxy_ids.get(proxy_label) if proxy_label else None)
        if credential and item.get("credential_issued_at"):
            # 备份里带了凭据写入时刻就沿用（老备份没有这个字段，用刚才的"现在"）
            row["credential_issued_at"] = item["credential_issued_at"]
        new_id = db.insert("accounts", row)
        known[(platform, alias)] = new_id
        if source_id is not None:
            id_map[source_id] = new_id
        summary["accounts"] += 1
        summary["unreadable"] += int(unreadable)

    for row in payload.get("custom_platforms") or []:
        key = str(row.get("key") or "")
        if not key:
            continue
        if db.one("SELECT key FROM custom_platforms WHERE key = ?", (key,)):
            if mode == "merge":
                summary["custom_platforms_skipped"] += 1
                continue
        db.execute("INSERT OR REPLACE INTO custom_platforms (key, name, note, fields, template, created_at, updated_at) "
                          "VALUES (?,?,?,?,?,?,?)",
                          (key, row.get("name") or key, row.get("note") or "",
                           json.dumps(row.get("fields") or [], ensure_ascii=False),
                           json.dumps(row.get("template") or {}, ensure_ascii=False), db.now(), db.now()))
        summary["custom_platforms"] += 1

    existing_settings = {r["key"] for r in db.all("SELECT key FROM settings")}
    for key, value in (payload.get("settings") or {}).items():
        if key not in SETTING_KEYS:
            continue
        if mode == "merge" and key in existing_settings:
            summary["settings_skipped"] += 1
            continue
        # 坏值（类型 / 范围 / 时间格式不对）只跳过这一项，不写进库污染配置（否则 settings.public() 会 500）
        ok, value = _valid_setting_value(key, value)
        if not ok:
            summary["settings_skipped"] += 1
            continue
        # 与 settings.update 同一套存法：列里是 JSON，密钥项先解密再重新用本机密钥加密
        if key in st.SECRET_KEYS:
            value = security.encrypt(str(value)) if value else ""
        owner = db.write_owner()
        if owner is None:
            owner = 0
        db.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (?,?,?,?) "
                   "ON CONFLICT(owner_id, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                   (owner, key, json.dumps(value, ensure_ascii=False), db.now()))
        summary["settings"] += 1

    _import_gateway(payload.get("gateway_keys"), payload.get("gateway_settings"), mode, id_map, summary)

    custom_service.refresh()
    summary["ok"] = True
    summary["message"] = (f"还原完成：账号 +{summary['accounts']}"
                          + (f"（跳过 {summary['accounts_skipped']}）" if summary["accounts_skipped"] else "")
                          + f"，设置 {summary['settings']} 项，自定义平台 {summary['custom_platforms']} 个"
                          + (f"，出站代理 {summary['proxies']} 个" if summary["proxies"] else "")
                          + (f"，网关 Key {summary['gateway_keys']} 个"
                             + (f"（跳过 {summary['gateway_keys_skipped']}）" if summary["gateway_keys_skipped"] else "")
                             + f"，模型路由 {summary['gateway_routes']} 条，网关设置 {summary['gateway_settings']} 项"
                             # 老备份（F55 之前导出的）没有网关数据，不提免得让人以为丢了
                             if has_gateway else "")
                          + (f"；{summary['pool_members_skipped']} 条 Key 的账号白名单在备份里对不上账号，没有带过来"
                             if summary["pool_members_skipped"] else "")
                          + (f"；其中 {summary['unreadable']} 个账号的凭据在导出的机器上就解不开，要重新填写"
                             if summary["unreadable"] else ""))
    return summary


def _import_gateway(key_rows, settings_values, mode: str, id_map: dict, summary: dict) -> None:
    """F55：还原网关 Key（账号白名单按 id_map 改写成本机 id）与网关设置 / 模型路由。老备份没有这两项，什么都不做。"""
    from ..gateway import keys as gw_keys
    local = {r["key_hash"] for r in db.all("SELECT key_hash FROM gateway_keys")}
    for row in key_rows if isinstance(key_rows, list) else []:
        if not isinstance(row, dict):
            continue
        digest = str(row.get("key_hash") or "")
        if digest in local:
            # 同一把 Key 本机已有：merge 保留本机版本（覆盖模式下表已清空，走不到这里）
            summary["gateway_keys_skipped"] += 1
            continue
        allowed, dropped = [], 0
        source = row.get("allow_accounts")
        for old in source if isinstance(source, list) else []:
            try:
                new = id_map.get(int(old))
            except (TypeError, ValueError):
                new = None
            # 对不上（账号不在备份里，或缺平台 / 别名被导入跳过）：这条不猜着填，计为跳过
            dropped += new is None
            if new is not None and new not in allowed:
                allowed.append(new)
        try:
            gw_keys.restore_row({**row, "allow_accounts": allowed})
        except (ValueError, db.sqlite3.IntegrityError):
            # 行不合法；或哈希撞了 UNIQUE——key_hash 是全库唯一，多用户下同一把 Key 已经在别的 owner 名下
            summary["gateway_keys_skipped"] += 1
            continue
        local.add(digest)
        summary["gateway_keys"] += 1
        summary["pool_members"] += len(allowed)
        summary["pool_members_skipped"] += dropped
    _import_gateway_settings(settings_values, mode, summary)


def _import_gateway_settings(settings_values, mode: str, summary: dict) -> None:
    from ..gateway import config as gw
    if not isinstance(settings_values, dict) or db.current_owner() is not None:
        return      # 非管理员不动全局网关设置，见 _gateway_settings_rows
    existing = gw.stored_keys()
    for key, value in settings_values.items():
        if key not in gw.KEYS:
            continue
        if mode == "merge" and key in existing:
            summary["gateway_settings_skipped"] += 1
            continue
        try:
            gw.update({key: value})      # 与面板保存同一套校验；备份里的值不合法就只跳过这一项
        except ValueError:
            summary["gateway_settings_skipped"] += 1
            continue
        summary["gateway_settings"] += 1
        if key == "gateway_model_routes":
            summary["gateway_routes"] = len(value) if isinstance(value, dict) else 0


def filename(now: str | None = None) -> str:
    return f"aicontrol-backup-{(now or db.now())[:10]}.json"


# ====================================================================== 定时自动备份（P14）
# 设置项：auto_backup_time（HH:MM，默认空=关闭）、auto_backup_keep（保留最近几份，默认 7）。
# 文件落在数据目录下的 backups/ 里，用本机密钥（.secret.key）直接加密整包，不需要用户记住口令：
#   同机恢复：把文件拷回去用「导入还原」；换机器：用同目录的 .secret.key 或备份口令解密副本。
# 和口令备份的区别：口令备份是为了跨机器搬运，自动备份是为了防误删 / 误清库。
BACKUP_DIRNAME = "backups"
AUTO_KEEP_DEFAULT = 7
AUTO_KEEP_MAX = 60


def backups_dir() -> Path:
    from .. import config
    return Path(config.DATA_DIR) / BACKUP_DIRNAME


def _auto_envelope() -> dict:
    """用本机密钥加密的一份完整备份（与口令备份同格式，token 用 Fernet(本机密钥) 加密）。"""
    from .. import config
    accounts = _account_rows()
    proxies = _proxy_rows(True)
    gateway_keys, gateway_settings = _gateway_key_rows(True), _gateway_settings_rows()
    payload = {"accounts": accounts, "proxies": proxies, "settings": _settings_rows(), "custom_platforms": _custom_rows(),
               "gateway_keys": gateway_keys, "gateway_settings": gateway_settings,
               "counts": {"accounts": len(accounts), "proxies": len(proxies)}}
    token = security.encrypt(json.dumps(payload, ensure_ascii=False))
    return {"format": FORMAT, "version": VERSION, "created_at": db.now(), "mode": "local_key",
            "kdf": {"name": "local-secret-key"}, "cipher": "fernet", "token": token,
            "summary": {"accounts": len(accounts), "settings": len(payload["settings"]),
                        "proxies": len(proxies),
                        "custom_platforms": len(payload["custom_platforms"]),
                        "gateway_keys": len(gateway_keys), "gateway_routes": _routes_count(gateway_settings),
                        "gateway_settings": len(gateway_settings),
                        "pool_members": sum(len(k["allow_accounts"]) for k in gateway_keys),
                        "unreadable": sum(1 for a in accounts if a["unreadable"])}}


def auto_backup(now: str | None = None) -> dict:
    """写一份自动备份到 backups/，并按保留份数清理旧文件。返回新文件名与清理结果。"""
    from .. import config
    digits = "".join(ch for ch in str(now or db.now()) if ch.isdigit())[:14]
    stamp = f"{digits[:8]}-{digits[8:14]}" if len(digits) >= 14 else digits
    folder = backups_dir()
    folder.mkdir(parents=True, exist_ok=True)
    name = f"auto-{stamp}.json"
    target = folder / name
    envelope = _auto_envelope()
    target.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
    removed = prune_backups(auto_keep())
    return {"filename": name, "path": str(target), "size": target.stat().st_size,
            "accounts": envelope["summary"]["accounts"], "removed": removed}


def auto_keep() -> int:
    from . import settings as st
    try:
        value = int(st.get("auto_backup_keep"))
    except (TypeError, ValueError):
        value = AUTO_KEEP_DEFAULT
    return max(1, min(value, AUTO_KEEP_MAX))


def prune_backups(keep: int) -> list[str]:
    """只保留最近 keep 份自动备份；手动放进来的文件不动。"""
    folder = backups_dir()
    if not folder.is_dir():
        return []
    files = sorted((p for p in folder.glob("auto-*.json") if p.is_file()),
                   key=lambda p: p.name, reverse=True)
    removed = []
    for old in files[keep:]:
        try:
            old.unlink()
            removed.append(old.name)
        except OSError:
            pass
    return removed


def list_backups() -> list[dict]:
    folder = backups_dir()
    if not folder.is_dir():
        return []
    out = []
    for p in sorted(folder.glob("auto-*.json"), key=lambda p: p.name, reverse=True):
        try:
            size = p.stat().st_size
        except OSError:
            size = 0
        out.append({"filename": p.name, "size": size, "created_at": p.name[5:20]})
    return out


def _auto_payload(envelope: dict) -> dict:
    """解开一份自动备份（本机密钥或口令二选一）。"""
    if not isinstance(envelope, dict) or envelope.get("format") != FORMAT:
        raise BackupError("这不是 aiControl 的备份文件")
    if int(envelope.get("version") or 0) != VERSION:
        raise BackupError(f"备份版本不认识：{envelope.get('version')}")
    if envelope.get("mode") == "local_key":
        try:
            plain = security.decrypt(str(envelope.get("token") or "")) or ""
            payload = json.loads(plain)
        except (ValueError, TypeError):
            raise BackupError("自动备份解不开：数据目录换了机器、没有带上 .secret.key？") from None
        if not isinstance(payload, dict) or not isinstance(payload.get("accounts"), list):
            raise BackupError("备份内容不完整")
        return payload
    # 其他情况按口令备份处理
    return _decrypt(envelope, str(envelope.get("passphrase") or ""))


def restore_auto(filename: str, mode: str = "replace") -> dict:
    """从 backups/ 下的自动备份还原。默认 replace（就是备份时的整库快照）。"""
    name = os.path.basename(filename or "")
    if not name.startswith("auto-") or not name.endswith(".json"):
        raise BackupError("只能还原 backups/ 下的自动备份文件")
    path = backups_dir() / name
    if not path.is_file():
        raise BackupError("自动备份不存在")
    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise BackupError(f"自动备份读取失败：{e}") from None
    if not isinstance(envelope, dict):
        raise BackupError("自动备份内容不是对象，文件可能已损坏")
    if envelope.get("mode") == "local_key":
        payload = _auto_payload(envelope)
        summary = _import_payload(payload, mode)
        return summary
    raise BackupError("这份自动备份不是本机密钥加密的，请用口令导入")
