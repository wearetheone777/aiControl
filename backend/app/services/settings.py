"""面板内可改的运行配置：数据库里保存的值优先，其次环境变量。

安卓 App 没有环境变量可设，QQ 邮箱 / 飞书 / 预警阈值只能在这里配；桌面端两种方式等价。
密码、Webhook、加签密钥用 data/.secret.key 加密后落库，对外只返回"是否已设置"。
"""
from __future__ import annotations

import json
import re

from .. import config, db, security

TEXT_KEYS = ("smtp_host", "smtp_user", "mail_to")
SECRET_KEYS = ("smtp_password", "feishu_webhook", "feishu_secret")
# 整数键 → 允许的最小值
INT_KEYS = {"smtp_port": 1, "expire_warn_days": 0, "expire_critical_days": 0}

_DEFAULTS = {
    "smtp_host": lambda: config.SMTP_HOST,
    "smtp_port": lambda: config.SMTP_PORT,
    "smtp_user": lambda: config.SMTP_USER,
    "smtp_password": lambda: config.SMTP_PASSWORD,
    "mail_to": lambda: config.MAIL_TO,
    "feishu_webhook": lambda: config.FEISHU_WEBHOOK,
    "feishu_secret": lambda: config.FEISHU_SECRET,
    "expire_warn_days": lambda: config.EXPIRE_WARN_DAYS,
    "expire_critical_days": lambda: config.EXPIRE_CRITICAL_DAYS,
}


def get(key: str):
    """未在面板保存过的键回落到环境变量默认值。"""
    row = db.one("SELECT value FROM settings WHERE key = ?", (key,))
    if row is None:
        return _DEFAULTS[key]()
    value = json.loads(row["value"])
    if key in SECRET_KEYS:
        return security.decrypt(value) or ""
    return value


def smtp() -> dict:
    return {"host": get("smtp_host") or "smtp.qq.com", "port": int(get("smtp_port")),
            "user": get("smtp_user") or "", "password": get("smtp_password") or "",
            "mail_to": get("mail_to") or ""}


def feishu() -> tuple[str, str]:
    return get("feishu_webhook") or "", get("feishu_secret") or ""


def expire_days() -> tuple[int, int]:
    """（预警阈值，紧急阈值），单位天。"""
    return int(get("expire_warn_days")), int(get("expire_critical_days"))


def public() -> dict:
    s, (webhook, feishu_secret), (warn, critical) = smtp(), feishu(), expire_days()
    return {
        "smtp_host": s["host"], "smtp_port": s["port"], "smtp_user": s["user"], "mail_to": s["mail_to"],
        "smtp_password_set": bool(s["password"]),
        "feishu_webhook_set": bool(webhook), "feishu_secret_set": bool(feishu_secret),
        "smtp_configured": bool(s["user"] and s["password"]),
        "feishu_configured": bool(webhook),
        "expire_warn_days": warn, "expire_critical_days": critical,
    }


def update(patch: dict) -> dict:
    """保存面板提交的配置。只处理出现的键：密钥类传 None 表示不修改，传空串表示清除。"""
    data, plain = {}, {}
    for key in TEXT_KEYS + SECRET_KEYS:
        if key not in patch or patch[key] is None:
            continue
        value = patch[key]
        if not isinstance(value, str):
            raise ValueError(f"{key} 必须是字符串")
        value = value.strip()
        plain[key] = value  # 格式校验要用明文，落库才是密文
        data[key] = security.encrypt(value) if (key in SECRET_KEYS and value) else value
    for key, low in INT_KEYS.items():
        if key not in patch:
            continue
        value = patch[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
            raise ValueError(f"{key} 必须是整数")
        value = int(value)
        if value < low or (key == "smtp_port" and value > 65535) or (key != "smtp_port" and value > 3650):
            raise ValueError(f"{key} 超出取值范围")
        data[key] = value

    warn = data.get("expire_warn_days", get("expire_warn_days"))
    critical = data.get("expire_critical_days", get("expire_critical_days"))
    if critical > warn:
        raise ValueError("紧急阈值不能大于预警阈值")
    if plain.get("feishu_webhook") and not re.match(r"^https://", plain["feishu_webhook"]):
        raise ValueError("飞书 Webhook 必须是 https:// 地址")
    if plain.get("mail_to") and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", plain["mail_to"]):
        raise ValueError("收件邮箱格式不正确")

    if data:
        with db.tx() as c:
            for key, value in data.items():
                c.execute(
                    "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                    (key, json.dumps(value), db.now()))
    return public()
