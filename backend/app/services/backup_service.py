"""加密备份：把账号凭据、通知设置、自定义平台打成一个口令加密的文件，可在另一台机器 / 另一个库还原。

口令只用来派生密钥（PBKDF2-HMAC-SHA256 + 随机盐），文件里不落口令本身；
换成本机的 Fernet 密钥再存回库，所以备份文件与本机 .secret.key 无关，可以跨机搬运。

两种还原模式：
  replace 先清空账号 / 设置 / 自定义平台再全部写入（迁移、恢复出厂前的备份用这个）
  merge   只补本机没有的（账号按 平台+别名，自定义平台按 key，设置按 key），已有的保持本机版本
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from .. import db, security
from ..services import settings as st

FORMAT = "aictrl-backup"
VERSION = 1
ITERATIONS = 200_000
# 备份里带的设置：文本项 + 密钥项 + 数值项 + 事件开关。密钥解密后备份里是明文，靠口令加密保护
SETTING_KEYS = tuple(st.TEXT_KEYS) + tuple(st.SECRET_KEYS) + tuple(st.RANGES) + ("notify_events",)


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
        out.append({"platform": a["platform"], "alias": a["alias"], "status": a["status"],
                    "credential": credential, "unreadable": unreadable,
                    "has_credential": bool(a["credential_ref"]),
                    "created_at": db.iso(a["created_at"]), "last_checkin_at": db.iso(a["last_checkin_at"])})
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


def plan(include_credentials: bool = True) -> dict:
    """F81 导出预览：不加密、不落盘，只数一下这次会导出多少东西，给面板在导出前核对。"""
    accounts = db.all("SELECT credential_ref FROM accounts ORDER BY id")
    with_cred = sum(1 for a in accounts if a["credential_ref"])
    settings_rows = _settings_rows(include_credentials)
    return {"include_credentials": bool(include_credentials), "accounts": len(accounts),
            "accounts_with_credentials": with_cred if include_credentials else 0,
            "accounts_without_credentials": len(accounts) - with_cred,
            "settings": len(settings_rows), "custom_platforms": len(_custom_rows())}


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
    payload = {"accounts": accounts, "settings": _settings_rows(include_credentials),
               "custom_platforms": _custom_rows(), "includes_credentials": bool(include_credentials),
               "counts": {"accounts": len(accounts)}}
    token = Fernet(_derive(passphrase, salt, ITERATIONS)).encrypt(
        json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    return {"format": FORMAT, "version": VERSION, "created_at": db.now(),
            "kdf": {"name": "pbkdf2-sha256", "iterations": ITERATIONS, "salt": base64.b64encode(salt).decode()},
            "cipher": "fernet", "token": token.decode(),
            "summary": {"accounts": len(accounts), "credentials": bool(include_credentials),
                        "settings": len(payload["settings"]),
                        "custom_platforms": len(payload["custom_platforms"]),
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


def preview(envelope: dict, passphrase: str) -> dict:
    """导入前看清备份里有什么、与本机差多少。只解密比对，不写任何表。"""
    from ..adapters import registry

    payload = _auto_payload(envelope) if isinstance(envelope, dict) and envelope.get("mode") == "local_key" \
        else _decrypt(envelope, passphrase)
    accounts = [a for a in payload["accounts"] if a.get("platform") and a.get("alias")]
    known = {(r["platform"], r["alias"]) for r in db.all("SELECT platform, alias FROM accounts")}
    local_platforms = {r["key"] for r in db.all("SELECT key FROM custom_platforms")} | set(registry.PLATFORMS)
    settings_keys = {r["key"] for r in db.all("SELECT key FROM settings")}
    wanted_settings = [key for key in payload.get("settings") or {} if key in SETTING_KEYS]
    platforms = [row for row in payload.get("custom_platforms") or [] if row.get("key")]
    return {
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
        # 备份里的账号引用了本机没有、备份里也没有的平台：还原后这些账号签不了，先说清楚
        "missing_platforms": sorted({a["platform"] for a in accounts} - local_platforms
                                    - {row["key"] for row in platforms}),
        "current": {"accounts": db.scalar("SELECT COUNT(*) FROM accounts"),
                    "settings": len(settings_keys), "custom_platforms": len(local_platforms - set(registry.PLATFORMS))},
    }


def _clear() -> None:
    """replace 模式：清空与凭据相关的表（抽奖记录保留，只把账号引用置空）。"""
    with db.tx() as c:
        for table in ("checkin_records", "action_records", "point_ledgers", "point_expiries",
                      "balance_snapshots", "accounts", "settings", "custom_platforms"):
            c.execute(f"DELETE FROM {table}")
        c.execute("UPDATE lottery_records SET account_id = NULL WHERE account_id IS NOT NULL")


def import_backup(envelope: dict, passphrase: str, mode: str = "merge") -> dict:
    """还原备份。mode=replace 先清空，mode=merge 只补本机没有的。"""
    if mode not in ("merge", "replace"):
        raise BackupError("mode 只能是 merge 或 replace")
    if isinstance(envelope, dict) and envelope.get("mode") == "local_key":
        return _import_payload(_auto_payload(envelope), mode)
    return _import_payload(_decrypt(envelope, passphrase), mode)


def _import_payload(payload: dict, mode: str) -> dict:
    summary = {"mode": mode, "accounts": 0, "accounts_skipped": 0, "settings": 0, "settings_skipped": 0,
               "custom_platforms": 0, "custom_platforms_skipped": 0, "unreadable": 0}

    if mode == "replace":
        _clear()
    from ..services import custom_service

    known = {(r["platform"], r["alias"]) for r in db.all("SELECT platform, alias FROM accounts")}
    for item in payload["accounts"]:
        platform = str(item.get("platform") or "")
        alias = str(item.get("alias") or "").strip()
        if not platform or not alias:
            continue
        if (platform, alias) in known:
            summary["accounts_skipped"] += 1
            continue
        # 导出时就解不开的凭据不写回：留空，面板上显示"未配置凭据"，而不是存一段注定签不了的密文
        unreadable = bool(item.get("unreadable"))
        credential = "" if unreadable else str(item.get("credential") or "")
        db.insert("accounts", {"platform": platform, "alias": alias,
                               "status": item.get("status") or "active",
                               "credential_ref": security.encrypt(credential) if credential else "",
                               "created_at": item.get("created_at") or db.now(),
                               "last_checkin_at": item.get("last_checkin_at")})
        known.add((platform, alias))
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

    custom_service.refresh()
    summary["ok"] = True
    summary["message"] = (f"还原完成：账号 +{summary['accounts']}"
                          + (f"（跳过 {summary['accounts_skipped']}）" if summary["accounts_skipped"] else "")
                          + f"，设置 {summary['settings']} 项，自定义平台 {summary['custom_platforms']} 个"
                          + (f"；其中 {summary['unreadable']} 个账号的凭据在导出的机器上就解不开，要重新填写"
                             if summary["unreadable"] else ""))
    return summary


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
    payload = {"accounts": accounts, "settings": _settings_rows(), "custom_platforms": _custom_rows(),
               "counts": {"accounts": len(accounts)}}
    token = security.encrypt(json.dumps(payload, ensure_ascii=False))
    return {"format": FORMAT, "version": VERSION, "created_at": db.now(), "mode": "local_key",
            "kdf": {"name": "local-secret-key"}, "cipher": "fernet", "token": token,
            "summary": {"accounts": len(accounts), "settings": len(payload["settings"]),
                        "custom_platforms": len(payload["custom_platforms"]),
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
    if envelope.get("mode") == "local_key":
        payload = _auto_payload(envelope)
        summary = _import_payload(payload, mode)
        return summary
    raise BackupError("这份自动备份不是本机密钥加密的，请用口令导入")
