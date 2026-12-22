"""F88 诊断包：把 doctor 自检报告、脱敏配置快照、数据统计与健康快照打成一个 zip，供排障。

只读、不改任何数据；导出前把可能敏感的内容剔除或打码：账号凭据、通知密码 / Webhook 地址、
网关 Key 明文与前缀提示一律不进诊断包。多用户下仅管理员可以导出（见 api/doctor.py）。
"""
from __future__ import annotations

import io
import json
import zipfile

from .. import config, db
from ..gateway import config as gw
from ..gateway import keys as gw_keys
from . import doctor, health
from . import settings as settings_service

APP_TABLES = (
    "accounts", "checkin_records", "point_ledgers", "point_expiries", "balance_snapshots", "balance_samples",
    "action_records", "account_profiles", "tasks", "task_runs", "notifications",
    "lotteries", "lottery_records", "gateway_usage", "gateway_keys", "custom_platforms",
)

# 网关 Key 进诊断包只保留这些元信息；key_hash / key_hint（前缀 + 末四位）不出包
_SAFE_KEY_FIELDS = ("id", "label", "kind", "enabled", "daily_limit", "total_limit", "allow_accounts",
                    "models", "pool_scope", "expires_at", "expired", "last_used")


def _mask_email(value: str) -> str:
    """邮箱打码：a***@domain；不是邮箱的只留首字符。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if "@" not in text:
        return text[:1] + "***"
    name, domain = text.split("@", 1)
    return (name[:1] or "*") + "***@" + domain


def table_counts() -> dict:
    """各业务表行数：排障时一眼看出数据是不是空的、有没有异常增长。"""
    out = {}
    for table in APP_TABLES:
        try:
            out[table] = int(db.scalar(f"SELECT COUNT(*) FROM {table}") or 0)
        except Exception:
            out[table] = -1
    return out


def account_stats() -> list[dict]:
    """按平台 × 状态聚合的账号数：只有计数，不含别名 / 用户名 / 凭据。"""
    rows = db.all("SELECT platform, status, COUNT(*) AS n FROM accounts GROUP BY platform, status "
                  "ORDER BY platform, status")
    return [{"platform": r["platform"], "status": r["status"], "count": int(r["n"])} for r in rows]


def config_snapshot() -> dict:
    """脱敏配置快照：通知只留「是否已设置」和阈值（邮箱打码），Key 只留元信息。"""
    notify = dict(settings_service.public())
    notify["smtp_user"] = _mask_email(notify.get("smtp_user"))
    notify["mail_to"] = _mask_email(notify.get("mail_to"))
    gset = gw.snapshot()
    keys = [{field: item.get(field) for field in _SAFE_KEY_FIELDS} for item in gw_keys.list_keys()]
    return {"service": "aiControl", "generated_at": db.now(), "timezone": config.TIMEZONE,
            "auth_mode": config.AUTH_MODE,
            "listen": {"host": config.LISTEN_HOST, "port": config.LISTEN_PORT},
            "data_dir": str(config.DATA_DIR),
            "notify": notify,
            "gateway": {key: gset.get(key) for key in gw.KEYS},
            "gateway_keys": keys}


def stats() -> dict:
    return {"generated_at": db.now(), "tables": table_counts(), "accounts": account_stats()}


def _json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def build_bundle(include_host: bool = True) -> tuple[bytes, str]:
    """返回 (zip 字节, 文件名)。include_host=False 给单测用（不探测本机客户端与进程）。"""
    stamp = config.now().strftime("%Y%m%d-%H%M%S")
    filename = f"aicontrol-diagnostics-{stamp}.zip"
    readme = (
        "aiControl 诊断包\n"
        f"生成时间：{db.now()}\n\n"
        "包含：\n"
        "  doctor.json  运行环境自检报告（数据目录 / 密钥 / 数据库 / 凭据数量 / 宿主 / 通知 / 备份 / 任务 / 网关 / 授权）\n"
        "  config.json  脱敏配置快照（通知密钥只留是否已设置，邮箱打码，网关 Key 只留元信息）\n"
        "  stats.json   数据表行数与按平台 × 状态的账号计数（不含别名 / 用户名）\n"
        "  health.json  与 /healthz 同源的聚合健康快照\n\n"
        "不含：账号凭据、通知密码 / Webhook 地址、网关 Key 明文或前缀、会话令牌。\n"
        "把整个 zip 交给排障人员前请自行确认内容可以外传。\n"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("README.txt", readme)
        zf.writestr("doctor.json", _json(doctor.run(include_host=include_host)))
        zf.writestr("config.json", _json(config_snapshot()))
        zf.writestr("stats.json", _json(stats()))
        zf.writestr("health.json", _json(health.snapshot()))
    return buf.getvalue(), filename
