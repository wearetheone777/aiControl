"""加密备份：把账号凭据、通知设置、自定义平台打成一个口令加密的文件，可在另一台机器 / 另一个库还原。

口令只用来派生密钥（PBKDF2-HMAC-SHA256 + 随机盐），文件里不落口令本身；
换成本机的 Fernet 密钥再存回库，所以备份文件与本机 .secret.key 无关，可以跨机搬运。

两种还原模式：
  replace 先清空账号 / 设置 / 自定义平台再全部写入（迁移、恢复出厂前的备份用这个）
  merge   只补本机没有的（账号按 平台+别名，自定义平台按 key，设置按 key），已有的保持本机版本

F55：网关也一并带走——网关 Key（库里只有哈希，原样搬，换机器后原来的明文 Key 照常能用）、网关设置与模型路由、
Key 的账号白名单（账号就是池的成员，按 平台+别名 对到本机的新 id）。

还原的归属口径（只有一条）：**还原出来的行归属执行还原的人**——multi 下取 db.write_owner()（管理员会话
就是管理员自己），single / 无作用域下为 0。账号 / 设置 / 自定义平台 / 代理 / 历史表都走这一条，不再各写各的
（修复前 custom_platforms 用原生 INSERT 且不带 owner_id，落 0 = multi 下谁都读不到的孤儿行）。
备份里会记下导出时每行的 owner_id（账户 / 自定义平台 / 代理 / 历史表），但它**只做记录不改写归属**：
跨人搬运时把行写回原 owner 名下，会让还原者看不到自己刚还原的数据，还会和 merge 去重（per-owner key）打架。
summary 里的 source_owners / owner_note 用来把「这份备份原属谁」说清楚。
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import logging
import os
import re
import zlib
from datetime import date, datetime
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from .. import config, db, security
from ..services import credential_service
from ..services import settings as st

FORMAT = "aictrl-backup"
VERSION = 2
# v1：只带账号 / 设置 / 自定义平台（后期加网关），不含历史表；v2：携带历史表（签到 / 积分流水 / 任务等）
SUPPORTED_VERSIONS = (1, 2)
COMPRESSION = "zlib"
ITERATIONS = 200_000
log = logging.getLogger(__name__)

# 旧格式备份（不含任何历史表键）还原时给用户的提示
HISTORY_NOTE = "这是旧格式备份，不含历史表（签到 / 积分流水 / 任务等）；replace 还原会保留本机历史数据"
# 备份里带的设置：文本项 + 密钥项 + 数值项 + 事件开关。密钥解密后备份里是明文，靠口令加密保护。
# F104 的云端同步设置不带走：它是这台设备的部署配置（新设备本来就要先填同步配置才拉得到备份），
# 同步口令更不该出现在用它加密的备份里。
SETTING_KEYS = tuple(key for key in (*st.TEXT_KEYS, *st.SECRET_KEYS, *st.RANGES, "notify_events",
                                     # F43 补 HTTPDNS（DoH）的开关；地址与地址族在 TEXT_KEYS 里已经带上
                                     "httpdns_enabled")
                    if key not in st.SYNC_KEYS)

# 随备份搬运的历史表（按还原插入顺序：父表在前）。
# columns 与 schema 对齐（不含 id / owner_id，避免新机器 id 冲突与跨 owner 串数据）；
# account_fk：account_id 按账号 id 映射改写；parent：父表外键（task_runs.task_id → tasks.id）；
# tasks 导出时带源 id，供 task_runs 映射到本机新 id。
HISTORY_TABLES = (
    {"name": "tasks",
     "columns": ("name", "cron", "enabled", "adapter_actions", "options_json", "last_run", "next_run",
                 "retry_at", "retry_step", "created_at"),
     "account_fk": False, "parent": None},
    {"name": "checkin_records",
     "columns": ("account_id", "checkin_date", "result", "gained_points", "points_before", "points_after",
                 "streak_days", "detail_json", "started_at", "finished_at", "attempts", "code", "channel"),
     "account_fk": True, "parent": None},
    {"name": "point_ledgers",
     "columns": ("account_id", "ts", "change", "balance_after", "reason", "ref_id", "note"),
     "account_fk": True, "parent": None},
    {"name": "point_expiries",
     "columns": ("account_id", "points", "expire_at", "notified_flags", "status", "source", "ref_id",
                 "label"),
     "account_fk": True, "parent": None},
    {"name": "balance_snapshots",
     "columns": ("account_id", "day", "balance", "source", "ts"),
     "account_fk": True, "parent": None},
    {"name": "balance_samples",
     "columns": ("account_id", "ts", "bucket", "balance", "source"),
     "account_fk": True, "parent": None},
    {"name": "action_records",
     "columns": ("account_id", "checkin_date", "action", "target", "result", "gained_points", "writes",
                 "attempts", "code", "detail_json", "started_at", "finished_at"),
     "account_fk": True, "parent": None},
    {"name": "task_runs",
     "columns": ("task_id", "status", "kind", "step", "log", "results_json", "started_at", "finished_at",
                 "retry_at"),
     "account_fk": False, "parent": "tasks"},
    {"name": "qoder_rotations",
     "columns": ("run_date", "device_key", "account_id", "status", "result", "code", "message",
                 "attempts", "created_at", "updated_at"),
     "account_fk": True, "parent": None},
)
HISTORY_TABLE_NAMES = tuple(spec["name"] for spec in HISTORY_TABLES)
HISTORY_TABLE_BY_NAME = {spec["name"]: spec for spec in HISTORY_TABLES}

# 既定口径：v2 必须完整迁移的 8 张历史/任务表（HISTORY_TABLES 额外兼容既有 qoder_rotations）。
REQUIRED_V2_TABLES = (
    "checkin_records", "point_ledgers", "point_expiries", "balance_snapshots",
    "balance_samples", "action_records", "tasks", "task_runs",
)
# v2 正式导出的表清单：5 张配置/凭据/网关 Key 表 + 9 张历史表
EXPORT_TABLES = ("accounts", "proxies", "settings", "custom_platforms", "gateway_keys") + HISTORY_TABLE_NAMES
# manifest 覆盖 EXPORT_TABLES 全部表，外加字典形态的 gateway_settings（按 JSON 规范化字节做 sha256）
_MANIFEST_ORDER = ["accounts", "proxies", "settings", "custom_platforms", "gateway_keys",
                   *HISTORY_TABLE_NAMES, "gateway_settings"]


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
                    # 导出时的源 owner：只做记录（summary 里提示），还原时不拿它决定归属
                    "owner_id": a["owner_id"],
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
        out.append({"id": row["id"], "owner_id": row["owner_id"], "label": row["label"], "url": url,
                    "enabled": bool(row["enabled"]),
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
            "proxies": len(proxies), "history": _history_counts()}


def _custom_rows() -> list[dict]:
    return [{"key": r["key"], "owner_id": r["owner_id"], "name": r["name"], "note": r["note"],
             "fields": db.loads(r["fields"], []), "template": db.loads(r["template"], {})}
            for r in db.all("SELECT * FROM custom_platforms ORDER BY key")]


def _history_rows() -> dict:
    """按表声明导出历史表原样行（带源 id 供父表映射；不含 owner_id，由本机写入作用域决定）。"""
    out = {}
    for spec in HISTORY_TABLES:
        rows = []
        for row in db.all(f"SELECT * FROM {spec['name']} ORDER BY id"):
            # owner_id 只随行带走做记录（历史表原本完全不留原 owner），还原时由本机作用域决定归属
            item = {"id": row["id"], "owner_id": row["owner_id"]}
            for col in spec["columns"]:
                item[col] = row[col]
            rows.append(item)
        out[spec["name"]] = rows
    return out


def _history_counts() -> dict:
    return {spec["name"]: int(db.scalar(f"SELECT COUNT(*) FROM {spec['name']}") or 0) for spec in HISTORY_TABLES}


def _source_owners(payload: dict) -> list[int]:
    """备份里各行记录的源 owner（导出时的归属）。旧格式备份没有这个字段 → 空列表，不当成错误。"""
    seen: set[int] = set()
    for key in ("accounts", "custom_platforms", "proxies"):
        for row in payload.get(key) or []:
            if not isinstance(row, dict):
                continue
            value = row.get("owner_id")
            if isinstance(value, int) and not isinstance(value, bool):
                seen.add(value)
    for name in _carried_history(payload):
        for row in payload.get(name) or []:
            if not isinstance(row, dict):
                continue
            value = row.get("owner_id")
            if isinstance(value, int) and not isinstance(value, bool):
                seen.add(value)
    return sorted(seen)


def _carried_history(payload: dict) -> tuple[str, ...]:
    """payload 实际携带了哪些历史表（旧格式一个都没有）。"""
    return tuple(name for name in HISTORY_TABLE_NAMES if name in payload)


def _canonical_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _sha256_of(value) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _entry_count(value) -> int:
    return len(value) if isinstance(value, (list, dict)) else 0


def _build_manifest(payload: dict) -> dict:
    sections = {k: payload.get(k) if payload.get(k) is not None else ({} if k == "gateway_settings" else [])
                for k in _MANIFEST_ORDER}
    return {
        "algorithm": "sha256",
        "counts": {k: _entry_count(v) for k, v in sections.items()},
        "sha256": {k: _sha256_of(v) for k, v in sections.items()},
    }


def _validate_manifest(payload: dict, manifest: dict, envelope_tables=None) -> list[str]:
    """严格校验 v2 manifest：算法、键集合、行数与每段 sha256 全部匹配，返回已核对段名。"""
    if not isinstance(manifest, dict) or manifest.get("algorithm") != "sha256":
        raise BackupError("备份清单不完整或校验算法不认识（manifest.algorithm 必须是 sha256）")
    counts, digests = manifest.get("counts"), manifest.get("sha256")
    if not isinstance(counts, dict) or not isinstance(digests, dict):
        raise BackupError("备份清单不完整：缺少 counts 或 sha256")
    expected_keys = set(_MANIFEST_ORDER)
    if set(counts) != expected_keys or set(digests) != expected_keys:
        missing = sorted(expected_keys - set(counts) | expected_keys - set(digests))
        raise BackupError("备份清单不完整：清单表项不齐（" + "、".join(missing[:6]) + "）")
    for table in REQUIRED_V2_TABLES:
        if table not in payload or not isinstance(payload[table], list):
            raise BackupError(f"备份缺少 v2 必需表 {table}")
    for key in _MANIFEST_ORDER:
        value = payload.get(key)
        if key in ("settings", "gateway_settings"):
            value = {} if value is None else value
            if not isinstance(value, dict):
                raise BackupError(f"备份清单校验失败：{key} 类型不正确")
        else:
            if value is None and key not in payload:
                raise BackupError(f"备份缺少清单声明的表 {key}")
            value = value or []
            if not isinstance(value, list):
                raise BackupError(f"备份清单校验失败：{key} 类型不正确")
        if (isinstance(counts[key], bool) or not isinstance(counts[key], int)
                or counts[key] != len(value)):
            raise BackupError(f"备份校验失败：{key} 行数与清单不符（清单 {counts[key]} / 实际 {len(value)}）")
        digest = digests[key]
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest) or _sha256_of(value) != digest:
            raise BackupError(f"备份校验失败：{key} 的 sha256 不匹配（内容已损坏或被篡改）")
    if envelope_tables is not None:
        if not isinstance(envelope_tables, list) or any(not isinstance(t, str) for t in envelope_tables):
            raise BackupError("备份表清单 tables 格式不正确")
        for t in REQUIRED_V2_TABLES:
            if t not in envelope_tables:
                raise BackupError(f"备份表清单 tables 缺少 {t}")
    return list(_MANIFEST_ORDER)


def _validate_envelope_manifest(envelope: dict, payload: dict) -> bool:
    """信封顶层带 manifest 的正式备份在解密后强校验；返回是否执行了 manifest 校验。

    顶层 manifest / tables 是权威清单（正式导出与自动备份必写）；若有人解出 payload 改行后
    重新封成不带顶层 manifest 的裸信封，则按无 manifest 路径做结构校验并标 manifest_verified=False。
    """
    manifest = envelope.get("manifest")
    if manifest is None:
        return False
    if "manifest" in payload and payload["manifest"] != manifest:
        raise BackupError("备份清单校验失败：负载内嵌 manifest 与信封 manifest 不一致")
    if "tables" in payload and isinstance(payload["tables"], list) and envelope.get("tables") is not None:
        if payload["tables"] != envelope.get("tables"):
            raise BackupError("备份表清单校验失败：负载内嵌 tables 与信封 tables 不一致")
    _validate_manifest(payload, manifest, envelope.get("tables"))
    return True


def _pack(payload: dict) -> bytes:
    """把 payload 压成 bytes。

    大库下这一步是内存峰值所在：以前 json.dumps 先出一个整串、.encode 再复制一份 bytes。
    改成流式写进 BytesIO（字节完全相同，只是少一份整串拷贝）。
    """
    buffer = io.BytesIO()
    with io.TextIOWrapper(buffer, encoding="utf-8") as fp:
        json.dump(payload, fp, ensure_ascii=False)
        fp.flush()
        data = buffer.getvalue()          # 在 wrapper 关掉之前取：关 wrapper 会连 BytesIO 一起关
    return zlib.compress(data, 6)


def _unpack(raw: bytes, compression) -> dict:
    """按信封声明的压缩方式解包；缺省按明文 JSON（旧格式 / 手工重封的信封）。"""
    if compression in (None, "", "none"):
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            raise BackupError("备份内容已损坏") from e
    if compression != COMPRESSION:
        raise BackupError(f"备份压缩格式不认识：{compression}")
    try:
        return json.loads(zlib.decompress(raw).decode("utf-8"))
    except (zlib.error, ValueError, UnicodeDecodeError) as e:
        raise BackupError("备份内容已损坏") from e


# 历史表中声明为 INTEGER、但语义上必须是整数（外键 id / 计数 / 次数 / 状态标志 / 步号）的列白名单。
# 这些列不接受浮点（尤其 account_id / task_id 若变成 1.5 无法映射到目标 id）；
# 不在此白名单内的其余 INTEGER 列均为积分/余额数值列，按 SQLite INTEGER 亲和性的真实口径接受 int 或 finite float
#（例如 point_ledgers.change = -1.04、balance_after = 55.96 等历史真实小数值，原样迁移不做四舍五入）。
STRICT_INT_COLUMNS = frozenset({
    ("tasks", "enabled"), ("tasks", "retry_step"),
    ("checkin_records", "account_id"), ("checkin_records", "streak_days"), ("checkin_records", "attempts"),
    ("point_ledgers", "account_id"),
    ("point_expiries", "account_id"),
    ("balance_snapshots", "account_id"),
    ("balance_samples", "account_id"),
    ("action_records", "account_id"), ("action_records", "writes"), ("action_records", "attempts"),
    ("task_runs", "task_id"), ("task_runs", "step"),
    ("qoder_rotations", "account_id"), ("qoder_rotations", "attempts"),
})


def _is_valid_int_value(value, strict: bool) -> bool:
    if isinstance(value, bool):
        return False
    if strict:
        return isinstance(value, int)
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _table_schema(table: str) -> dict:
    """PRAGMA table_info 得到历史表列的类型 / 必填约束（id / owner_id 不参与备份校验）。"""
    rows = db.conn().execute(f"PRAGMA table_info({table})").fetchall()
    out = {}
    for row in rows:
        name = row["name"]
        if name in ("id", "owner_id"):
            continue
        kind = (row["type"] or "").upper()
        required = bool(row["notnull"]) and row["dflt_value"] is None and not row["pk"]
        out[name] = {"int": kind.startswith("INT"), "required": required}
    return out


def _validate_history_payload(payload: dict) -> None:
    """扩展后的历史表结构与类型校验：缺表 / 非数组 / 缺必填 / 类型错都在清表之前拒绝。"""
    carried = _carried_history(payload)
    if not carried:
        return
    missing = [name for name in HISTORY_TABLE_NAMES if name not in payload]
    if missing:
        raise BackupError("备份内容不完整：历史表缺失（" + "、".join(missing) + "）")
    for name in HISTORY_TABLE_NAMES:
        rows = payload[name]
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise BackupError(f"备份内容不完整：{name} 不是对象数组")
        schema = _table_schema(name)
        for i, row in enumerate(rows):
            label = f"{name} 第 {i + 1} 行"
            for col, meta in schema.items():
                if col not in row:
                    if meta["required"]:
                        raise BackupError(f"备份内容不完整：{label}缺少字段 {col}")
                    continue
                value = row[col]
                if value is None:
                    if meta["required"] or meta["int"]:
                        raise BackupError(f"备份内容不完整：{label}的 {col} 为空")
                    continue
                if meta["int"]:
                    strict = (name, col) in STRICT_INT_COLUMNS
                    if not _is_valid_int_value(value, strict):
                        kind_msg = "不是整数" if strict else "不是数值（需为整数或有限小数）"
                        raise BackupError(f"备份内容不完整：{label}的 {col} {kind_msg}")
                elif not isinstance(value, str):
                    raise BackupError(f"备份内容不完整：{label}的 {col} 不是文本")
            if name == "tasks" and (isinstance(row.get("id"), bool) or not isinstance(row.get("id"), int)):
                raise BackupError(f"备份内容不完整：{label}缺少整数 id")


def export(passphrase: str, include_credentials: bool = True) -> dict:
    """导出备份信封（可直接 JSON 落盘）。凭据解密后放进明文负载，再由口令加密。

    include_credentials=False（F81）：账号只导平台 / 别名 / 状态等元数据（凭据留空），通知密钥类
    设置也不导，用来在不带 token 的前提下搬运账号清单、阈值设置与自定义平台；还原后这些账号要重填凭据。
    v2 起负载同时携带历史表（签到 / 积分流水 / 到期 / 余额快照 / 动作记录 / 任务 / 运行记录 / Qoder 轮换），
    并用 zlib 压缩后再加密以控制体积；旧格式（v1）备份仍可被识别与还原。
    """
    salt = os.urandom(16)
    accounts = _account_rows(include_credentials)
    proxies = _proxy_rows(include_credentials)
    gateway_keys, gateway_settings = _gateway_key_rows(include_credentials), _gateway_settings_rows(include_credentials)
    history = _history_rows()
    payload = {"accounts": accounts, "proxies": proxies, "settings": _settings_rows(include_credentials),
               "custom_platforms": _custom_rows(), "includes_credentials": bool(include_credentials),
               # F55：老备份没有这两项，导入时按空处理
               "gateway_keys": gateway_keys, "gateway_settings": gateway_settings,
               "version": VERSION, "tables": list(EXPORT_TABLES), "history_included": True,
               "counts": {"accounts": len(accounts), "proxies": len(proxies),
                          **{name: len(rows) for name, rows in history.items()}},
               **history}
    payload["manifest"] = _build_manifest(payload)
    token = Fernet(_derive(passphrase, salt, ITERATIONS)).encrypt(_pack(payload))
    return {"format": FORMAT, "version": VERSION, "created_at": db.now(),
            "kdf": {"name": "pbkdf2-sha256", "iterations": ITERATIONS, "salt": base64.b64encode(salt).decode()},
            "cipher": "fernet", "compression": COMPRESSION, "token": token.decode(),
            "tables": list(EXPORT_TABLES), "manifest": payload["manifest"],
            "summary": {"accounts": len(accounts), "credentials": bool(include_credentials),
                        "proxies": len(proxies),
                        "settings": len(payload["settings"]),
                        "custom_platforms": len(payload["custom_platforms"]),
                        "gateway_keys": len(gateway_keys), "gateway_routes": _routes_count(gateway_settings),
                        "gateway_settings": len(gateway_settings),
                        "pool_members": sum(len(k["allow_accounts"]) for k in gateway_keys),
                        "unreadable": sum(1 for a in accounts if a["unreadable"]),
                        "history": {name: len(rows) for name, rows in history.items()},
                        "history_total": sum(len(rows) for rows in history.values())}}


def _envelope_version(envelope: dict) -> int:
    raw = envelope.get("version")
    if isinstance(raw, bool) or raw is None:
        raise BackupError(f"备份版本不认识：{raw}")
    try:
        version = int(raw)
    except (TypeError, ValueError):
        raise BackupError(f"备份版本不认识：{raw}") from None
    if isinstance(raw, str) and raw.strip() != str(version):
        raise BackupError(f"备份版本不认识：{raw}")
    return version


def _decrypt(envelope: dict, passphrase: str) -> dict:
    if not isinstance(envelope, dict) or envelope.get("format") != FORMAT:
        raise BackupError("这不是 aiControl 的备份文件")
    if _envelope_version(envelope) not in SUPPORTED_VERSIONS:
        raise BackupError(f"备份版本不认识：{envelope.get('version')}")
    kdf = envelope.get("kdf") or {}
    try:
        salt = base64.b64decode(kdf.get("salt") or "")
        raw = Fernet(_derive(passphrase, salt, int(kdf.get("iterations") or ITERATIONS))).decrypt(
            (envelope.get("token") or "").encode())
    except (InvalidToken, ValueError, TypeError) as e:
        raise BackupError("备份口令不对，或文件已损坏") from e
    payload = _unpack(raw, envelope.get("compression"))
    if not isinstance(payload, dict) or not isinstance(payload.get("accounts"), list):
        raise BackupError("备份内容不完整")
    return payload


_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _check_payload_shape(payload: dict) -> None:
    """还原前整份校验负载结构：accounts / custom_platforms 的条目必须是对象，settings 必须是对象；
    扩展后的历史表逐表逐行校验（缺表 / 非数组 / 缺必填 / 类型错都要挡下）。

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
    # 代理 / 网关 Key：顶层类型错直接拒绝；条目里的非对象行沿用导入循环的逐行跳过（宽松兼容旧备份）
    if payload.get("proxies") is not None and not isinstance(payload.get("proxies"), list):
        raise BackupError("备份内容不完整：proxies 不是数组")
    if payload.get("gateway_keys") is not None and not isinstance(payload.get("gateway_keys"), list):
        raise BackupError("备份内容不完整：gateway_keys 不是数组")
    gateway_settings = payload.get("gateway_settings")
    if gateway_settings is not None and not isinstance(gateway_settings, dict):
        raise BackupError("备份内容不完整：gateway_settings 不是对象")
    _validate_history_payload(payload)
    if "version" in payload and payload["version"] not in (1, 2):
        raise BackupError(f"备份内容版本不认识：{payload.get('version')}")


def _check_envelope_and_payload(envelope: dict, payload: dict) -> tuple[int, bool]:
    """解密后的整份校验：信封版本 vs payload.version、manifest（若有）与历史表结构。

    返回 (信封版本, 是否已核对 manifest)。在写安全快照与清表之前调用。
    """
    if not isinstance(envelope, dict) or envelope.get("format") != FORMAT:
        raise BackupError("这不是 aiControl 的备份文件")
    version = _envelope_version(envelope)
    if version not in SUPPORTED_VERSIONS:
        raise BackupError(f"备份版本不认识：{envelope.get('version')}")
    if "version" in payload and payload["version"] != version:
        raise BackupError(f"备份版本与内容版本不一致（信封 {version} / 内容 {payload.get('version')}）")
    manifest_ok = _validate_envelope_manifest(envelope, payload)
    _check_payload_shape(payload)
    return version, manifest_ok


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


def _carried_config_tables(payload: dict) -> list[str]:
    return [k for k in ("accounts", "proxies", "settings", "custom_platforms", "gateway_keys") if k in payload]


def preview(envelope: dict, passphrase: str) -> dict:
    """导入前看清备份里有什么、与本机差多少。只解密比对，不写任何表。"""
    from ..adapters import registry

    payload = _auto_payload(envelope) if isinstance(envelope, dict) and envelope.get("mode") == "local_key" \
        else _decrypt(envelope, passphrase)
    version, manifest_ok = _check_envelope_and_payload(envelope, payload)
    carried_history = _carried_history(payload)
    legacy = version == 1 or not carried_history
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
        "created_at": envelope.get("created_at"), "version": version, "backup_version": version,
        "tables": (list(envelope.get("tables")) if isinstance(envelope.get("tables"), list)
                   else list(carried_history) if carried_history else _carried_config_tables(payload)),
        "manifest_verified": manifest_ok,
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
        "legacy_format": legacy, "history_included": bool(carried_history),
        "history_tables": {name: len(payload[name]) for name in carried_history},
        "history_note": HISTORY_NOTE if legacy else "",
        "current_history": _history_counts(),
        "current": {"accounts": db.scalar("SELECT COUNT(*) FROM accounts"),
                    "settings": len(settings_keys), "custom_platforms": len(local_platforms - set(registry.PLATFORMS)),
                    "gateway_keys": db.scalar("SELECT COUNT(*) FROM gateway_keys")},
    }


# replace 模式的清表顺序：子表在前（先删引用方再删 accounts / tasks）
CLEAR_ORDER = ("task_runs", "checkin_records", "point_ledgers", "point_expiries", "balance_snapshots",
               "balance_samples", "action_records", "qoder_rotations", "tasks", "accounts", "proxies",
               "settings", "custom_platforms", "gateway_keys")


def _protected_account_ids(carried: set[str]) -> set[int]:
    """未随本次 payload 携带、却通过外键引用 accounts(id) 的表里被引用的账号 id。

    旧格式备份（不含历史表）做 replace 时，这些账号不能删：否则要么触发 FOREIGN KEY 失败，
    要么让被要求「原样保留」的历史行悬空。用 sqlite 自己的外键元数据发现引用表，不写死清单。
    """
    c = db.conn()
    tables = [row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    protected: set[int] = set()
    for table in tables:
        if table in carried or table in ("accounts", "lottery_records", "sqlite_sequence"):
            continue
        for fk in c.execute(f"PRAGMA foreign_key_list({table})").fetchall():
            if fk["table"] != "accounts":
                continue
            col = fk["from"]
            for row in c.execute(f"SELECT DISTINCT {col} FROM {table} WHERE {col} IS NOT NULL"):
                try:
                    protected.add(int(row[0]))
                except (TypeError, ValueError):
                    continue
    return protected


def _scope_delete(table: str, target_owner: int, keep_ids: tuple[int, ...] = ()) -> tuple[str, tuple]:
    """清库语句：multi 下必须显式限定 owner_id = 还原者，single / 无作用域照旧整表。

    为什么不能只靠 db.execute 的 owner 重写：db_scope 只在 _owner_var 非 None 时激活，
    而管理员作用域正是 owner=None（读全部）+ write_owner=管理员——整条重写链不激活，
    DELETE 于是没有 owner 条件，一次管理员 replace 就把所有用户的数据清空（本条目修的就是这个）。
    """
    parts: list[str] = []
    params: tuple = ()
    if keep_ids:
        parts.append(f"id NOT IN ({','.join('?' * len(keep_ids))})")
        params += tuple(keep_ids)
    if config.AUTH_MODE == "multi":
        parts.append("owner_id = ?")
        params += (int(target_owner),)
    sql = f"DELETE FROM {table}"
    return (sql + " WHERE " + " AND ".join(parts) if parts else sql), params


def _scope_null_column(table: str, column: str, target_owner: int) -> tuple[str, tuple]:
    """把残留引用置空（抽奖记录 / 网关用量）：同样只能动还原者自己的行。"""
    where = f"{column} IS NOT NULL"
    params: tuple = ()
    if config.AUTH_MODE == "multi":
        where += " AND owner_id = ?"
        params = (int(target_owner),)
    return f"UPDATE {table} SET {column} = NULL WHERE {where}", params


def _owner_rows(table: str, columns: str, target_owner: int) -> list:
    """按还原者 owner 取本机已有行（merge 去重的判据）；single / 无作用域取全表，行为不变。

    multi 下管理员是「读全部」：不显式限定就会把别的 owner 的同名行当成「本机已有」，
    merge 时跳过而让还原结果缺项（别人的 key 挡住自己的还原）。
    """
    if config.AUTH_MODE == "multi":
        return db.all(f"SELECT {columns} FROM {table} WHERE owner_id = ?", (int(target_owner),))
    return db.all(f"SELECT {columns} FROM {table}")


def _preserved_owners(cleared: dict[str, int], target_owner: int) -> list[int]:
    """清库之后仍留在库里的其它 owner：还原记录里的审计信息，说明这一操作没有动到他们。"""
    if config.AUTH_MODE != "multi" or not cleared:
        return []
    owners: set[int] = set()
    for table, count in cleared.items():
        if not count:
            continue
        for row in db.all(f"SELECT DISTINCT owner_id FROM {table} WHERE owner_id <> ?", (int(target_owner),)):
            owners.add(int(row["owner_id"]))
    return sorted(owners)


def _clear(payload: dict, target_owner: int, in_tx: bool = False) -> tuple[set[int], dict[str, int]]:
    """replace 模式：只清空本次 payload 实际携带的表 + 只清还原者自己的 owner 范围。

    - 未携带的表一条不删（旧格式备份保留本机历史）；
    - multi 下清库范围收敛到 owner_id = 还原者：还原出来的行本来就归还原者，别人的数据不陪葬
      （设计稿 §3 方案 a；整机重装场景里全库都属于还原者，行为等价于清全库）；
    - single 模式 / 无作用域仍是整表清空，行为不变。
    返回 (被未携带表引用而保留的账号 id, 各表清掉的行数)；前者供导入时就地更新同 (platform, alias) 的账号。
    """
    carried = {key for key in ("accounts", "proxies", "settings", "custom_platforms", "gateway_keys",
                              *HISTORY_TABLE_NAMES) if key in payload}
    protected = _protected_account_ids(carried)
    cleared: dict[str, int] = {}
    from contextlib import nullcontext
    with (nullcontext() if in_tx else db.tx()):
        for table in CLEAR_ORDER:
            if table not in carried:
                continue
            keep = tuple(sorted(protected)) if table == "accounts" and protected else ()
            sql, params = _scope_delete(table, target_owner, keep)
            cleared[table] = max(int(db.execute(sql, params).rowcount or 0), 0)
        # 抽奖记录 / 用量记录保留，只把引用置空
        for table, column in (("lottery_records", "account_id"), ("gateway_usage", "key_id")):
            sql, params = _scope_null_column(table, column, target_owner)
            db.execute(sql, params)
    return protected, cleared


def _pre_restore_snapshot(summary: dict) -> None:
    """replace 模式清表之前先写 auto-safety- 本机密钥快照；写失败抛 BackupError 中止还原，不动原库。

    快照不占普通自动备份的 keep / 总大小额度（见 prune_backups），但为避免无限覆盖还原撑满磁盘，
    安全快照自身按 SAFETY_KEEP_MAX 份保留最近 N 份（默认 20）。
    """
    try:
        info = _write_safety_snapshot()
    except Exception as e:  # noqa: BLE001 - 任何写盘/加密失败都不得继续破坏性还原
        summary["pre_restore_snapshot"] = None
        summary["snapshot_error"] = str(e)
        raise BackupError(f"还原前安全快照写入失败，已取消本次还原（原库未改动）：{e}") from None
    summary["pre_restore_snapshot"] = info["filename"]
    try:
        prune_safety_snapshots(SAFETY_KEEP_MAX)
    except Exception:  # noqa: BLE001 - 清理超量旧快照失败不影响本次已落盘的回退点
        log.warning("清理超量安全快照失败", exc_info=True)


from contextlib import contextmanager


@contextmanager
def _restore_tx():
    """还原专用单事务：直接在当前线程 SQLite 连接上 BEGIN IMMEDIATE。

    不用 db.tx() 是因为 db.tx() 不可嵌套，而 _clear 内部还有事务块（in_tx=True 时跳过）；
    其余 db.execute / db.insert / db.update 在 isolation_level=None 的连接上会直接加入当前事务，
    任一未预期异常都会 rollback 整次还原，不留「清了一半」的库。
    """
    c = db.conn()
    c.execute("BEGIN IMMEDIATE")
    try:
        yield c
    except BaseException:
        c.rollback()
        raise
    c.commit()


def import_backup(envelope: dict, passphrase: str, mode: str = "merge") -> dict:
    """还原备份：先解密与整份校验 →（replace 时）写安全快照 → 单事务覆盖/合并。

    mode=replace 只覆盖备份携带的表，mode=merge 只补本机没有的；v1 备份绝不触碰未携带的历史表。
    """
    if mode not in ("merge", "replace"):
        raise BackupError("mode 只能是 merge 或 replace")
    if isinstance(envelope, dict) and envelope.get("mode") == "local_key":
        payload = _auto_payload(envelope)
        version, manifest_ok = _envelope_version(envelope), _validate_envelope_manifest(envelope, payload)
        _check_payload_shape(payload)
    else:
        payload = _decrypt(envelope, passphrase)
        version, manifest_ok = _check_envelope_and_payload(envelope, payload)
    snapshot_name = None
    if mode == "replace":
        # 安全快照必须在开启写事务前落盘：既避开写锁，又确保快照拍到的是提交态的原库
        snap_summary = {}
        _pre_restore_snapshot(snap_summary)
        snapshot_name = snap_summary["pre_restore_snapshot"]
    try:
        with _restore_tx():
            summary = _import_payload(payload, mode, version=version, manifest_verified=manifest_ok,
                                      in_tx=True)
            summary["pre_restore_snapshot"] = snapshot_name
            return summary
    except BackupError:
        try:
            custom_service.refresh()
        except Exception:  # noqa: BLE001
            pass
        raise
    except Exception as e:  # noqa: BLE001 - 事务已回滚，转成可识别的 BackupError（API 422）
        log.warning("备份还原失败已整体回滚：%s", e, exc_info=True)
        try:
            custom_service.refresh()
        except Exception:  # noqa: BLE001
            pass
        raise BackupError(f"备份还原失败，已回滚且原库未改动：{e}") from None


def _import_payload(payload: dict, mode: str, version: int = 2, manifest_verified: bool = False,
                    in_tx: bool = False) -> dict:
    _check_payload_shape(payload)
    summary = {"mode": mode, "accounts": 0, "accounts_skipped": 0, "proxies": 0, "proxies_skipped": 0,
               "settings": 0, "settings_skipped": 0,
               "custom_platforms": 0, "custom_platforms_skipped": 0, "unreadable": 0,
               # F55：Key 按哈希去重；池成员 = Key 的账号白名单条数，对不上账号的不猜、计为跳过
               "gateway_keys": 0, "gateway_keys_skipped": 0, "gateway_settings": 0, "gateway_settings_skipped": 0,
               "gateway_routes": 0, "pool_members": 0, "pool_members_skipped": 0,
               # 还原前安全快照：replace 模式清空前写一份自动备份，作为回退点
               "pre_restore_snapshot": None,
               # 历史表还原计数；legacy_format = 旧格式备份（不带历史表，本机历史原样保留）
               "history": {name: 0 for name in HISTORY_TABLE_NAMES}, "history_skipped": 0,
               "legacy_format": False, "backup_version": version, "manifest_verified": manifest_verified,
               # 备份里记录的源 owner（导出时的归属）与「原属别人」的提示；不参与归属改写
               "source_owners": [], "owner_note": "",
               # 还原后逐表行数核对结果
               "verify": None, "verify_mismatches": []}
    # 归属口径只有一条：还原出来的行归执行还原的人（multi = write_owner；single / 无作用域 = 0）。
    target_owner = db.write_owner()
    target_owner = 0 if target_owner is None else int(target_owner)
    summary["source_owners"] = _source_owners(payload)
    if summary["source_owners"] and set(summary["source_owners"]) - {target_owner}:
        summary["owner_note"] = (f"备份原属 owner {'/'.join(str(o) for o in summary['source_owners'])}，"
                                 f"本次按还原者 {target_owner} 归属")
        log.info("备份还原归属改写：%s", summary["owner_note"])
    has_gateway = "gateway_keys" in payload or "gateway_settings" in payload
    carried_history = _carried_history(payload)
    legacy = version == 1 or not carried_history
    summary["legacy_format"] = legacy
    preserved_account_ids: set[int] = set()
    cleared: dict[str, int] = {}
    if mode == "replace":
        # 安全快照已在进入写事务前写好（见 import_backup），这里只执行同事务清表
        preserved_account_ids, cleared = _clear(payload, target_owner, in_tx=in_tx)
    # 还原记录里的审计块：这次清了谁的、清了哪些表多少行、库里还留着哪些别的 owner。
    # 管理员 replace 曾经是「静默整机清库」，现在默认只清还原者自己那部分，且写清楚做了什么。
    summary["scope"] = {"mode": "owner" if config.AUTH_MODE == "multi" else "all", "owner": target_owner,
                        "cleared": cleared, "preserved_owners": _preserved_owners(cleared, target_owner)}
    if cleared:
        log.info("备份 replace 还原清库范围（owner %s / %s）：%s；库内其它 owner：%s", target_owner,
                 summary["scope"]["mode"],
                 "、".join(f"{table} {count}" for table, count in cleared.items() if count) or "无",
                 summary["scope"]["preserved_owners"] or "无")
    from ..services import custom_service, proxy_service

    proxy_ids = {row["label"]: row["id"] for row in _owner_rows("proxies", "id, label", target_owner)}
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
    known = {(r["platform"], r["alias"]): r["id"]
             for r in _owner_rows("accounts", "id, platform, alias", target_owner)}
    id_map: dict = {}
    for item in payload["accounts"]:
        platform = str(item.get("platform") or "")
        alias = str(item.get("alias") or "").strip()
        if not platform or not alias:
            continue
        source_id = item.get("id")
        source_id = source_id if isinstance(source_id, int) and not isinstance(source_id, bool) else None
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
        if (platform, alias) in known:
            existing_id = known[(platform, alias)]
            if mode == "replace" and existing_id in preserved_account_ids:
                # 账号被未携带表（旧格式时的历史表等）引用而保留下来：就地覆盖为备份内容，id 不变，外键不悬空
                db.update("accounts", existing_id, row)
                summary["accounts"] += 1
                summary["unreadable"] += int(unreadable)
            else:
                summary["accounts_skipped"] += 1
            if source_id is not None:
                id_map[source_id] = existing_id
            continue
        new_id = db.insert("accounts", row)
        known[(platform, alias)] = new_id
        if source_id is not None:
            id_map[source_id] = new_id
        summary["accounts"] += 1
        summary["unreadable"] += int(unreadable)

    existing_platform_keys = {r["key"] for r in _owner_rows("custom_platforms", "key", target_owner)}
    for row in payload.get("custom_platforms") or []:
        key = str(row.get("key") or "")
        if not key:
            continue
        if key in existing_platform_keys:
            if mode == "merge":
                summary["custom_platforms_skipped"] += 1
                continue
        # 归属与设置同一口径（target_owner）。不用 INSERT OR REPLACE：db_scope 只认 "INSERT INTO" 开头的语句，
        # INSERT OR REPLACE 在普通用户作用域里会被判成「无法识别的业务表引用」直接 500；
        # ON CONFLICT(owner_id, key) 走同一套复合主键，覆盖语义不变。
        db.execute("INSERT INTO custom_platforms (owner_id, key, name, note, fields, template, created_at, updated_at) "
                   "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(owner_id, key) DO UPDATE SET "
                   "name = excluded.name, note = excluded.note, fields = excluded.fields, "
                   "template = excluded.template, updated_at = excluded.updated_at",
                   (target_owner, key, row.get("name") or key, row.get("note") or "",
                    json.dumps(row.get("fields") or [], ensure_ascii=False),
                    json.dumps(row.get("template") or {}, ensure_ascii=False), db.now(), db.now()))
        summary["custom_platforms"] += 1

    existing_settings = {r["key"] for r in _owner_rows("settings", "key", target_owner)}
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
        db.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (?,?,?,?) "
                   "ON CONFLICT(owner_id, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                   (target_owner, key, json.dumps(value, ensure_ascii=False), db.now()))
        summary["settings"] += 1

    _import_gateway(payload.get("gateway_keys"), payload.get("gateway_settings"), mode, id_map, summary)
    _import_history(payload, mode, id_map, summary, target_owner)

    custom_service.refresh()
    summary["ok"] = True
    _verify_restore(payload, mode, summary)
    history_part = ""
    if carried_history:
        detail = "、".join(f"{name} {summary['history'][name]}" for name in carried_history
                             if summary["history"][name])
        history_part = f"，历史数据 +{sum(summary['history'].values())} 条" + (f"（{detail}）" if detail else "")
        if summary["history_skipped"]:
            history_part += f"（跳过 {summary['history_skipped']} 条）"
    elif legacy:
        history_part = "；" + HISTORY_NOTE
    mismatch_part = ""
    if summary["verify_mismatches"]:
        mismatch_part = "；行数核对不一致：" + "、".join(
            f"{m['table']} 备份 {m['expected']} 行 / 库内 {m['actual']} 行" for m in summary["verify_mismatches"])
    summary["message"] = (f"还原完成：账号 +{summary['accounts']}"
                          + (f"（跳过 {summary['accounts_skipped']}）" if summary["accounts_skipped"] else "")
                          + f"，设置 {summary['settings']} 项，自定义平台 {summary['custom_platforms']} 个"
                          + history_part
                          + (f"，出站代理 {summary['proxies']} 个" if summary["proxies"] else "")
                          + (f"，网关 Key {summary['gateway_keys']} 个"
                             + (f"（跳过 {summary['gateway_keys_skipped']}）" if summary["gateway_keys_skipped"] else "")
                             + f"，模型路由 {summary['gateway_routes']} 条，网关设置 {summary['gateway_settings']} 项"
                             # 老备份（F55 之前导出的）没有网关数据，不提免得让人以为丢了
                             if has_gateway else "")
                          + (f"；{summary['pool_members_skipped']} 条 Key 的账号白名单在备份里对不上账号，没有带过来"
                             if summary["pool_members_skipped"] else "")
                          + (f"；其中 {summary['unreadable']} 个账号的凭据在导出的机器上就解不开，要重新填写"
                             if summary["unreadable"] else "")
                          + mismatch_part)
    return summary


def _import_history(payload: dict, mode: str, id_map: dict, summary: dict, target_owner: int) -> None:
    """还原历史表：tasks 先建并记 task_map；账号外键表经 id_map 改写 account_id；task_runs 经 task_map 改写 task_id。

    replace 模式表已被 _clear 清空，直接插入；merge 模式先载入现有行签名去重，同一份备份导入多次不重复。
    去重签名只取还原者 owner 自己的行：管理员 merge 时别人的同名记录不该算作「已有」。
    找不到父行（账号 / 任务未还原）的行跳过并计入 history_skipped，不猜。
    """
    carried = _carried_history(payload)
    if not carried:
        return
    task_map: dict[int, int] = {}
    seen: dict[str, set] = {}
    task_by_sig: dict[tuple, int] = {}

    def signature(name: str, data: dict) -> tuple:
        return tuple(data.get(col) for col in HISTORY_TABLE_BY_NAME[name]["columns"])

    for name in HISTORY_TABLE_NAMES:
        if name not in payload:
            continue
        spec = HISTORY_TABLE_BY_NAME[name]
        if mode == "merge":
            seen[name] = set()
            for row in _owner_rows(name, "*", target_owner):
                sig = tuple(row[col] for col in spec["columns"])
                seen[name].add(sig)
                if name == "tasks":
                    task_by_sig[sig] = row["id"]
        else:
            seen[name] = set()
        inserted = 0
        active_tasks: dict[tuple, int] = dict(task_by_sig) if name == "tasks" else {}
        for raw in payload[name]:
            data = {col: raw[col] for col in spec["columns"] if col in raw}
            if spec["account_fk"]:
                source_account = raw.get("account_id")
                local_account = id_map.get(source_account) if isinstance(source_account, int) else None
                if local_account is None:
                    summary["history_skipped"] += 1
                    continue
                data["account_id"] = local_account
            if spec["parent"] == "tasks":
                source_task = raw.get("task_id")
                local_task = task_map.get(source_task) if isinstance(source_task, int) else None
                if local_task is None:
                    summary["history_skipped"] += 1
                    continue
                data["task_id"] = local_task
            sig = signature(name, data)
            if name == "tasks":
                source_id = raw.get("id")
                source_id = source_id if isinstance(source_id, int) and not isinstance(source_id, bool) else None
                if sig in seen[name]:
                    if source_id is not None and sig in active_tasks:
                        task_map[source_id] = active_tasks[sig]
                    summary["history_skipped"] += 1
                    continue
            elif sig in seen[name]:
                summary["history_skipped"] += 1
                continue
            try:
                new_id = db.insert(name, data)
            except db.sqlite3.IntegrityError:
                summary["history_skipped"] += 1
                continue
            seen[name].add(sig)
            inserted += 1
            if name == "tasks":
                active_tasks[sig] = new_id
                source_id = raw.get("id")
                if isinstance(source_id, int) and not isinstance(source_id, bool):
                    task_map[source_id] = new_id
        summary["history"][name] = inserted
        if name == "tasks":
            task_by_sig = active_tasks


def _verify_restore(payload: dict, mode: str, summary: dict) -> None:
    """还原后逐表核对行数：accounts 不丢备份里的账号（>=）；携带的历史表 replace 必须相等、merge 只需 >=。

    不一致写 warning 日志与 summary.verify / verify_mismatches，并在 message 里带出来，不静默放过。
    """
    carried = _carried_history(payload)
    checks = [("accounts", len(payload.get("accounts") or []), False)]
    checks += [(name, len(payload[name]), True) for name in carried]
    tables: dict[str, dict] = {}
    mismatches: list[dict] = []
    target_owner = int((summary.get("scope") or {}).get("owner") or 0)
    multi = config.AUTH_MODE == "multi"
    for table, expected, strict in checks:
        # multi 下按还原者 owner 计数：管理员作用域「读全部」，数全表会把别人的行算进核对结果
        actual = int(db.scalar(f"SELECT COUNT(*) FROM {table} WHERE owner_id = ?" if multi
                               else f"SELECT COUNT(*) FROM {table}",
                               (target_owner,) if multi else ()) or 0)
        ok = (actual == expected) if (strict and mode == "replace") else (actual >= expected)
        tables[table] = {"expected": expected, "actual": actual, "ok": ok}
        if not ok:
            mismatches.append({"table": table, "expected": expected, "actual": actual})
    summary["verify"] = {"ok": not mismatches, "mode": mode, "tables": tables}
    summary["verify_mismatches"] = mismatches
    if mismatches:
        detail = "、".join(f"{m['table']} 备份 {m['expected']} 行 / 库内 {m['actual']} 行" for m in mismatches)
        log.warning("备份还原行数核对不一致（%s）：%s", mode, detail)
    else:
        log.info("备份还原行数核对通过（%s）：%s", mode,
                 "、".join(f"{table}={info['actual']}" for table, info in tables.items()))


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


def _clean_gw_setting(key: str, value):
    """网关设置单项纯校验（与 gateway.config.update 的规则一致），不自行开事务。"""
    import ipaddress
    from ..gateway import config as gw
    if key not in gw.KEYS:
        raise ValueError(f"不认识网关设置：{key}")
    if key == "gateway_enabled":
        if not isinstance(value, bool):
            raise ValueError("gateway_enabled 必须是布尔值")
        return value
    if key == "gateway_strategy":
        if value not in gw.STRATEGIES:
            raise ValueError(f"gateway_strategy 不认识：{value}")
        return value
    if key == "gateway_pool_order":
        if not isinstance(value, list):
            raise ValueError("gateway_pool_order 要是数组")
        pools = [str(p).strip().lower() for p in value if str(p).strip()]
        if not pools:
            raise ValueError("gateway_pool_order 不能为空")
        return pools
    if key == "gateway_model_routes":
        if not isinstance(value, dict):
            raise ValueError("gateway_model_routes 要是对象")
        routes = {}
        for model, target in value.items():
            name = str(model).strip()
            if not name or target is None:
                continue
            if isinstance(target, dict):
                pool = str(target.get("pool") or "").strip().lower()
                upstream = str(target.get("model") or "").strip()
                caps = gw.clean_route_caps(target["caps"] if "caps" in target else target)
                if not pool and not upstream and not caps:
                    continue
                if pool and pool not in gw.KNOWN_POOLS:
                    raise ValueError(f"模型路由「{name}」的池不认识：{pool}")
                routes[name] = ({"pool": pool} if pool else {}) | ({"model": upstream} if upstream else {}) | caps
            else:
                pool = str(target).strip().lower()
                if not pool:
                    continue
                if pool not in gw.KNOWN_POOLS:
                    raise ValueError(f"模型路由「{name}」的池不认识：{pool}")
                routes[name] = pool
        return routes
    if key == "gateway_extra_headers":
        return gw.clean_extra_headers(value)
    if key == "gateway_cross_domain":
        if value not in gw.CROSS_DOMAIN:
            raise ValueError(f"gateway_cross_domain 不认识：{value}")
        return value
    if key == "gateway_reasoning_effort_default":
        if not isinstance(value, str) or value.strip().lower() not in gw.REASONING_EFFORT_CHOICES:
            raise ValueError("gateway_reasoning_effort_default 不合法")
        return value.strip().lower()
    if key in ("gateway_ip_allowlist", "gateway_ip_blacklist"):
        if not isinstance(value, list):
            raise ValueError(f"{key} 要是 IP / CIDR 字符串数组")
        networks = []
        for item in value:
            text = str(item).strip()
            if not text:
                continue
            try:
                net = (str(ipaddress.ip_network(text, strict=False)) if "/" in text
                       else str(ipaddress.ip_address(text)))
            except ValueError:
                raise ValueError(f"IP 不合法：{text}") from None
            if net not in networks:
                networks.append(net)
        return networks
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
        raise ValueError(f"{key} 要是整数")
    low, high = gw.RANGES[key]
    if not low <= int(value) <= high:
        raise ValueError(f"{key} 超出范围")
    return int(value)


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
            cleaned = _clean_gw_setting(key, value)   # 与 gw.update 同一套校验，但不自开事务（外层统一事务）
        except ValueError:
            summary["gateway_settings_skipped"] += 1
            continue
        db.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (0, ?, ?, ?) "
                   "ON CONFLICT(owner_id, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                   (key, json.dumps(cleaned, ensure_ascii=False), db.now()))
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
# 还原前安全快照独立前缀（仍以 auto- 开头：restore_auto / list_backups 都能识别），不参与自动备份清理
SAFETY_PREFIX = "auto-safety-"
# 普通自动备份总大小上限（字节）：按份数保留后仍超过它就从最旧的普通自动备份开始删
AUTO_TOTAL_BYTES_MAX = 512 * 1024 * 1024
# 安全快照保留上限（份）：不占普通自动备份的 keep / 512MB 额度，同时防止无限覆盖还原把磁盘撑满
SAFETY_KEEP_MAX = 20


def backups_dir() -> Path:
    """自动备份目录：设置里填了就用它（支持 ~ 与相对路径），留空 = 数据目录下的 backups/。"""
    from .. import config
    raw = str(st.get("auto_backup_dir") or "").strip()
    if raw:
        return Path(os.path.expanduser(raw)).expanduser()
    return Path(config.DATA_DIR) / BACKUP_DIRNAME


def _auto_envelope() -> dict:
    """用本机密钥加密的一份完整备份（同格式，token = security.encrypt(base64(zlib(json)))）。

    所有读都在一个只读快照里完成（db.read_tx）：签到 / 积分线程同时在写时，
    不会拼出「父表有、子表缺」或行数与 manifest 对不上的半撕裂备份。
    """
    with db.read_tx():
        return _auto_envelope_in_snapshot()


def _auto_envelope_in_snapshot() -> dict:
    accounts = _account_rows()
    proxies = _proxy_rows(True)
    gateway_keys, gateway_settings = _gateway_key_rows(True), _gateway_settings_rows()
    history = _history_rows()
    payload = {"accounts": accounts, "proxies": proxies, "settings": _settings_rows(), "custom_platforms": _custom_rows(),
               "gateway_keys": gateway_keys, "gateway_settings": gateway_settings,
               "version": VERSION, "tables": list(EXPORT_TABLES), "history_included": True,
               "counts": {"accounts": len(accounts), "proxies": len(proxies),
                          **{name: len(rows) for name, rows in history.items()}},
               **history}
    payload["manifest"] = _build_manifest(payload)
    token = security.encrypt(base64.b64encode(_pack(payload)).decode("ascii"))
    return {"format": FORMAT, "version": VERSION, "created_at": db.now(), "mode": "local_key",
            "tables": list(EXPORT_TABLES), "manifest": payload["manifest"],
            "kdf": {"name": "local-secret-key"}, "cipher": "fernet", "compression": COMPRESSION,
            "token": token,
            "summary": {"accounts": len(accounts), "settings": len(payload["settings"]),
                        "proxies": len(proxies),
                        "custom_platforms": len(payload["custom_platforms"]),
                        "gateway_keys": len(gateway_keys), "gateway_routes": _routes_count(gateway_settings),
                        "gateway_settings": len(gateway_settings),
                        "pool_members": sum(len(k["allow_accounts"]) for k in gateway_keys),
                        "unreadable": sum(1 for a in accounts if a["unreadable"]),
                        "history": {name: len(rows) for name, rows in history.items()},
                        "history_total": sum(len(rows) for rows in history.values())}}


def _backup_stamp(now: str | None) -> str:
    digits = "".join(ch for ch in str(now or db.now()) if ch.isdigit())[:14]
    return f"{digits[:8]}-{digits[8:14]}" if len(digits) >= 14 else digits


def _is_safety_name(name: str) -> bool:
    return name.startswith(SAFETY_PREFIX)


# 本工具普通自动备份的文件名：auto-YYYYMMDD-HHMMSS(-n).json（安全快照是 auto-safety-…，不被这个正则命中）
_OWN_BACKUP_NAME = re.compile(r"^auto-(\d{8})-(\d{6})(?:-(\d+))?\.json$")


def is_safety_name(name: str) -> bool:
    """还原前安全快照（auto-safety-…）：只由 prune_safety_snapshots 按份数清理，保留策略不碰。"""
    return _is_safety_name(str(name or ""))


def is_own_backup_name(name: str) -> bool:
    """文件名是不是本工具生成的普通自动备份（历史 .db.bak-* / 手工放的 json 一律不是）。"""
    name = str(name or "")
    return bool(_OWN_BACKUP_NAME.match(name)) and not _is_safety_name(name)


# 备份目录里只有三类东西，判定的唯一出处（占用统计与清理白名单共用，不各写一套）：
GROUP_AUTO, GROUP_MANUAL, GROUP_SAFETY = "auto", "manual", "safety"
GROUP_LABELS = {GROUP_AUTO: "自动备份", GROUP_MANUAL: "手工文件", GROUP_SAFETY: "安全快照"}
# 清理时允许删的只有第一类；后两类（手工放进目录的文件、还原前的 auto-safety-* 快照）永远不删。
GROUP_DELETABLE = {GROUP_AUTO: True, GROUP_MANUAL: False, GROUP_SAFETY: False}


def classify_backup_name(name: str) -> str:
    """备份目录里的文件名归到哪一类：auto（本工具普通自动备份）/ safety（还原前安全快照）/ manual（其余）。

    manual 就是「不是本工具写的」：用户自己拷进来的备份、历史 aicontrol.db.bak-*、别的工具的同名文件。
    """
    base = os.path.basename(str(name or ""))
    if is_safety_name(base):
        return GROUP_SAFETY
    if is_own_backup_name(base):
        return GROUP_AUTO
    return GROUP_MANUAL


def is_deletable_by_keep(name: str) -> bool:
    """保留份数策略允许删的文件名白名单：只有本工具生成的普通自动备份（auto-YYYYMMDD-HHMMSS.json）。

    显式白名单而不是黑名单：手工放进目录的文件、auto-safety-* 安全快照、历史 .db.bak-* 全部返回 False，
    不存在「名字没命中某个排除规则就被删」的路径。删除前还要再过 verify_auto_backup（信封 / 版本 / manifest）。
    """
    return bool(GROUP_DELETABLE[classify_backup_name(name)])


def verify_auto_backup(name: str) -> tuple[bool, str]:
    """清理前确认这份文件确实是本工具写的 v2 自动备份：名字 + 信封格式 + 版本 + manifest 全段 sha256。

    返回 (可信, 不可信的原因)。删文件不可逆，任何一项对不上都不删。
    """
    name = os.path.basename(str(name or ""))
    if not is_own_backup_name(name):
        return False, "文件名不是本工具的自动备份（auto-YYYYMMDD-HHMMSS.json）"
    path = backups_dir() / name
    if not path.is_file():
        return False, "文件已不存在"
    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return False, f"读取失败：{e}"
    if not isinstance(envelope, dict):
        return False, "内容不是一个备份信封"
    if envelope.get("format") != FORMAT:
        return False, "不是 aiControl 的备份文件"
    try:
        version = _envelope_version(envelope)
    except BackupError as e:
        return False, str(e)
    if version != VERSION:
        return False, f"备份版本是 v{version}，只清理 v{VERSION} 格式的自动备份"
    if envelope.get("mode") != "local_key":
        return False, "不是本机密钥加密的自动备份"
    if not isinstance(envelope.get("manifest"), dict):
        return False, "缺少 manifest 清单"
    try:
        payload = _auto_payload(envelope)
        _validate_envelope_manifest(envelope, payload)
    except BackupError as e:
        return False, f"manifest 校验失败：{e}"
    except (OSError, ValueError, TypeError) as e:
        return False, f"解不开：{e}"
    return True, ""


def _write_stream(fp, envelope: dict) -> None:
    """把信封序列化进已打开的文件（流式写，不再先拼一个整串 —— 大库下那一步要多占一份内存）。"""
    json.dump(envelope, fp, ensure_ascii=False)


def _atomic_write(target: Path, envelope: dict) -> int:
    """先写同目录临时文件再 os.replace：磁盘满 / 权限不足 / 进程被杀都不会留下半成品备份。

    半成品的危害不只是占地方：它长得像一份正常备份（auto- 开头、可能 manifest 还是对的），
    清理策略和「还原」都会把它当真。失败时把临时文件一并删掉，目录里不会多出东西。
    """
    tmp = target.with_name(f".{target.name}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fp:
            _write_stream(fp, envelope)
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return target.stat().st_size


def write_auto_backup(now: str | None = None, safety: bool = False) -> dict:
    """写一份自动备份（原子落盘），不负责清理；保留策略见 backup_policy.prune。"""
    folder = backups_dir()
    folder.mkdir(parents=True, exist_ok=True)
    stamp = _backup_stamp(now)
    prefix = SAFETY_PREFIX if safety else "auto-"
    name = f"{prefix}{stamp}.json"
    if safety:
        n = 2
        while (folder / name).exists():          # 同一秒多次 replace 还原不让快照互相覆盖
            name = f"{prefix}{stamp}-{n}.json"
            n += 1
    target = folder / name
    envelope = _auto_envelope()
    size = _atomic_write(target, envelope)
    return {"filename": name, "path": str(target), "size": size, "envelope": envelope}


def auto_backup(now: str | None = None) -> dict:
    """写一份自动备份到 backups/，并按保留份数 / 总大小清理普通自动备份（安全快照不清理）。"""
    info = write_auto_backup(now, safety=False)
    removed = prune_backups(auto_keep(), AUTO_TOTAL_BYTES_MAX)
    return {"filename": info["filename"], "path": info["path"], "size": info["size"],
            "accounts": info["envelope"]["summary"]["accounts"], "removed": removed}


def _write_safety_snapshot(now: str | None = None) -> dict:
    """replace 还原清表前写一份 auto-safety- 前缀的本机密钥快照；不参与自动备份清理，可当回退点。"""
    info = write_auto_backup(now, safety=True)
    removed = prune_backups(auto_keep(), AUTO_TOTAL_BYTES_MAX)
    return {"filename": info["filename"], "path": info["path"], "size": info["size"], "removed": removed}


def prune_safety_snapshots(keep: int = SAFETY_KEEP_MAX) -> list[str]:
    """只清理超出 keep 份的最旧安全快照（按文件名时间戳排序），不动最近 keep 份与普通自动备份。"""
    folder = backups_dir()
    if not folder.is_dir():
        return []
    files = sorted((p for p in folder.glob(f"{SAFETY_PREFIX}*.json") if p.is_file()),
                   key=lambda p: p.name, reverse=True)
    removed = []
    for old in files[max(keep, 0):]:
        try:
            old.unlink()
            removed.append(old.name)
        except OSError:
            pass
    return removed


def auto_keep() -> int:
    """生效的保留份数（设置项 backup_keep，默认 14；旧键 auto_backup_keep 仍认）。

    读取与校验统一走 settings.backup_keep()，这里不再自己 int() 一把——以前两处各读一次，
    写坏的旧值在两边会落到不同的数。
    """
    return st.backup_keep()


def prune_backups(keep: int, max_bytes: int | None = None) -> list[str]:
    """（保留旧签名）按份数 / 总体积清理普通自动备份，实际清理统一走 backup_policy.prune。

    统一入口的意义：每条清理路径都过「是不是本工具生成的 v2 备份」校验，并留下清理失败 /
    校验失败的记录；max_bytes 缺省取模块常量 AUTO_TOTAL_BYTES_MAX，传 0 表示不限大小。
    """
    from . import backup_policy
    limits = {"keep": max(1, int(keep)), "days": None,
              "max_bytes": AUTO_TOTAL_BYTES_MAX if max_bytes is None else int(max_bytes)}
    return backup_policy.prune(limits=limits)["removed"]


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
        m = _AUTO_NAME_RE.match(p.name)
        created_at = f"{m.group(1)}-{m.group(2)}" if m else p.name[5:20]
        out.append({"filename": p.name, "size": size, "created_at": created_at,
                    "safety": _is_safety_name(p.name)})
    return out


_AUTO_NAME_RE = re.compile(r"^auto-(?:safety-)?(\d{8})-(\d{6})")


# ====================================================================== 占用可见
def _iso_local(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%dT%H:%M:%S")


def _group_skeleton(key: str) -> dict:
    return {"key": key, "name": GROUP_LABELS[key], "count": 0, "bytes": 0, "mb": 0.0,
            "oldest_at": None, "newest_at": None, "deletable": GROUP_DELETABLE[key],
            "_oldest": None, "_newest": None}


def _note_time(group: dict, ts: float) -> None:
    if group["_oldest"] is None or ts < group["_oldest"]:
        group["_oldest"] = ts
    if group["_newest"] is None or ts > group["_newest"]:
        group["_newest"] = ts


def legacy_history_files() -> list[Path]:
    """数据目录下的数据库历史备份（aicontrol.db.bak-*、*.bak 这类）：不在备份目录里，不归保留策略管。

    只读统计用：面板要让人看见「备份目录之外还占了多少」，但它们**从不**参与清理（红线：不动 .db.bak-*）。
    """
    data_dir = Path(config.DATA_DIR)
    out = []
    if not data_dir.is_dir():
        return out
    for path in data_dir.iterdir():
        try:
            if path.is_file() and ".bak" in path.name:
                out.append(path)
        except OSError:
            continue
    return sorted(out, key=lambda p: p.name)


def occupancy() -> dict:
    """备份占用：总数 / 总占用（MB）/ 最老最新时间，并按「自动备份 / 手工文件 / 安全快照」分组给数量与体积。

    统计口径（与清理白名单同一套判定，见 classify_backup_name）：
      · 总计 = 备份目录里的全部普通文件（三类之和）；
      · 时间一律按文件 mtime 算——手工文件没有文件名时间戳，只有 mtime 能一起比；
      · keep_estimate = 「按现在自动备份的平均大小 × 保留份数」，给面板显示「保留 N 份 ≈ X MB」；
      · legacy = 数据目录下的 *.bak-* 历史备份，**单独列**、不并进总计，避免让人以为它们会被清理。
    全部只读：不建目录、不改文件。
    """
    folder = Path(backups_dir())
    groups = {key: _group_skeleton(key) for key in (GROUP_AUTO, GROUP_MANUAL, GROUP_SAFETY)}
    oldest = newest = None
    if folder.is_dir():
        for path in folder.iterdir():
            try:
                if not path.is_file():
                    continue
                stat = path.stat()
            except OSError:
                continue
            group = groups[classify_backup_name(path.name)]
            group["count"] += 1
            group["bytes"] += stat.st_size
            _note_time(group, stat.st_mtime)
            if oldest is None or stat.st_mtime < oldest:
                oldest = stat.st_mtime
            if newest is None or stat.st_mtime > newest:
                newest = stat.st_mtime
    for group in groups.values():
        group["mb"] = round(group["bytes"] / 1024 / 1024, 2)
        # 内部暂存的时间戳一律弹掉：接口返回里不该出现以下划线开头的键
        oldest_ts, newest_ts = group.pop("_oldest"), group.pop("_newest")
        group["oldest_at"] = _iso_local(oldest_ts) if oldest_ts is not None else None
        group["newest_at"] = _iso_local(newest_ts) if newest_ts is not None else None
    total_bytes = sum(group["bytes"] for group in groups.values())
    keep = st.backup_keep()
    auto = groups[GROUP_AUTO]
    avg = (auto["bytes"] / auto["count"]) if auto["count"] else 0.0
    estimate = int(avg * keep)
    legacy = legacy_history_files()
    legacy_bytes = 0
    for path in legacy:
        try:
            legacy_bytes += path.stat().st_size
        except OSError:
            continue
    return {"dir": str(folder), "count": sum(group["count"] for group in groups.values()),
            "bytes": total_bytes, "mb": round(total_bytes / 1024 / 1024, 2),
            "oldest_at": _iso_local(oldest) if oldest is not None else None,
            "newest_at": _iso_local(newest) if newest is not None else None,
            "groups": groups,
            "keep": keep, "keep_min": st.BACKUP_KEEP_LOW, "keep_max": st.BACKUP_KEEP_HIGH,
            "keep_default": st.BACKUP_KEEP_DEFAULT,
            "keep_estimate": {"keep": keep, "count": auto["count"],
                              "avg_mb": round(avg / 1024 / 1024, 2),
                              "bytes": estimate, "mb": round(estimate / 1024 / 1024, 2)},
            "legacy": {"dir": str(config.DATA_DIR), "count": len(legacy), "bytes": legacy_bytes,
                       "mb": round(legacy_bytes / 1024 / 1024, 2),
                       "note": "数据目录下的数据库历史备份（*.bak-*），不在备份目录里，保留策略不动它们"},
            "combined_bytes": total_bytes + legacy_bytes,
            "combined_mb": round((total_bytes + legacy_bytes) / 1024 / 1024, 2)}


def _auto_payload(envelope: dict) -> dict:
    """解开一份自动备份（本机密钥或口令二选一）；兼容旧的无压缩信封与新的 zlib 压缩信封。"""
    if not isinstance(envelope, dict) or envelope.get("format") != FORMAT:
        raise BackupError("这不是 aiControl 的备份文件")
    if _envelope_version(envelope) not in SUPPORTED_VERSIONS:
        raise BackupError(f"备份版本不认识：{envelope.get('version')}")
    if envelope.get("mode") == "local_key":
        try:
            plain = security.decrypt(str(envelope.get("token") or "")) or ""
            compression = envelope.get("compression")
            if compression in (None, "", "none"):
                payload = json.loads(plain)
            else:
                if compression != COMPRESSION:
                    raise BackupError(f"备份压缩格式不认识：{compression}")
                payload = _unpack(base64.b64decode(plain), COMPRESSION)
        except BackupError:
            raise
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
        return import_backup(envelope, "", mode)
    raise BackupError("这份自动备份不是本机密钥加密的，请用口令导入")
