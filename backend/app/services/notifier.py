"""通知器：QQ 邮箱 SMTP(HTML) + 飞书自定义机器人卡片。

发送时写 notifications 表记录；未配置凭据时标 skipped（不报错，面板可见）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import smtplib
import time
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from .. import config, db
from . import settings as settings


def _record(channel: str, title: str, payload: str, status: str, error: str = "", level: str = "warn") -> None:
    db.insert("notifications", {
        "channel": channel, "level": level, "title": title, "payload": payload[:500],
        "status": status, "error": error[:500],
        "sent_at": db.now() if status == "sent" else None})


def build_expire_html(rows: list[dict]) -> str:
    """过期预警 HTML 邮件正文"""
    trs = "".join(
        f"<tr><td>{r.get('alias','')}</td><td>{r.get('platform','')}</td>"
        f"<td style='color:#d00;font-weight:bold'>{r.get('points',0)}</td>"
        f"<td>{r.get('expire_at','')}</td><td style='color:#d00'>{r.get('days_left','')} 天</td></tr>"
        for r in rows
    )
    return (
        "<div style='font-family:Arial,sans-serif'><h2 style='color:#d00'>积分即将过期提醒</h2>"
        "<p>以下 AI 账号积分即将过期，请尽快使用：</p>"
        "<table border='1' cellpadding='6' cellspacing='0' style='border-collapse:collapse'>"
        "<tr style='background:#fdd'><th>账号</th><th>平台</th><th>积分</th><th>过期日</th><th>剩余</th></tr>"
        f"{trs}</table><p style='color:#888'>由 aiControl 自动发送 · {config.now():%Y-%m-%d %H:%M}</p></div>"
    )


def build_expire_card(rows: list[dict], level: str = "warn") -> dict:
    """飞书 interactive 卡片（红色 header + 明细字段）"""
    color = "red" if level == "critical" else "orange"
    elements = [{"tag": "div", "text": {"tag": "lark_md",
                 "content": f"**{r.get('alias','')}**（{r.get('platform','')}）："
                            f"<font color='red'>{r.get('points',0)} 积分</font> 将于 {r.get('expire_at','')} 过期，剩余 {r.get('days_left','')} 天"}}
                for r in rows]
    elements.append({"tag": "note", "elements": [{"tag": "plain_text",
                     "content": f"aiControl · {config.now():%Y-%m-%d %H:%M}"}]})
    return {
        "msg_type": "interactive",
        "card": {
            "header": {"title": {"tag": "plain_text", "content": "积分过期预警"}, "color": color},
            "elements": elements,
        },
    }


def _card_title(card: dict) -> str:
    return card.get("card", {}).get("header", {}).get("title", {}).get("content", "飞书通知")


def send_email(subject: str, html: str, to: str | None = None) -> dict:
    s = settings.smtp()
    if not s["user"] or not s["password"]:
        _record("email", subject, html, "skipped", "SMTP 未配置")
        return {"ok": False, "status": "skipped", "message": "SMTP 未配置"}
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = config.MAIL_FROM or s["user"]
        msg["To"] = to or s["mail_to"] or s["user"]
        msg.attach(MIMEText(html, "html", "utf-8"))
        with smtplib.SMTP_SSL(s["host"], s["port"], timeout=10) as srv:
            srv.login(s["user"], s["password"])
            srv.sendmail(msg["From"], [msg["To"]], msg.as_string())
        _record("email", subject, html, "sent")
        return {"ok": True, "status": "sent", "message": "邮件已发送"}
    except Exception as e:
        _record("email", subject, html, "failed", str(e))
        return {"ok": False, "status": "failed", "message": str(e)}


def _feishu_sign(secret: str, timestamp: int) -> str:
    string_to_sign = f"{timestamp}\n{secret}"
    hmac_code = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(hmac_code).decode("utf-8")


def send_feishu(card: dict) -> dict:
    payload = json.dumps(card, ensure_ascii=False)
    webhook, feishu_secret = settings.feishu()
    if not webhook:
        _record("feishu", _card_title(card), payload, "skipped", "飞书 webhook 未配置")
        return {"ok": False, "status": "skipped", "message": "飞书 webhook 未配置"}
    try:
        import httpx
        body = dict(card)
        if feishu_secret:
            ts = int(time.time())
            body["timestamp"] = str(ts)
            body["sign"] = _feishu_sign(feishu_secret, ts)
        with httpx.Client(timeout=10) as cli:
            r = cli.post(webhook, json=body)
            ok = r.status_code == 200 and r.json().get("code", 0) == 0
        _record("feishu", _card_title(card), payload, "sent" if ok else "failed",
                "" if ok else r.text)
        return {"ok": ok, "status": "sent" if ok else "failed", "message": r.text[:200]}
    except Exception as e:
        _record("feishu", _card_title(card), payload, "failed", str(e))
        return {"ok": False, "status": "failed", "message": str(e)}
