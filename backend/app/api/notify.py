"""通知记录、通知配置与测试发送 API。"""
from __future__ import annotations

from .. import db
from ..serialize import notification as notification_json
from ..services import notifier
from ..services import settings as settings
from ..web import ApiError, endpoint


@endpoint("/api/notify")
def list_notifications(request, body: dict):
    rows = db.all("SELECT * FROM notifications ORDER BY id DESC LIMIT 100")
    return [notification_json(r) for r in rows]


@endpoint("/api/notify/test-email", methods=("POST",))
def test_email(request, body: dict):
    r = notifier.send_email(
        "aiControl 测试邮件",
        "<h3>aiControl 通知测试</h3><p>如果你看到这封邮件，QQ 邮箱通道已连通。</p>")
    return {"ok": r["ok"], "message": r["message"], "data": r}


@endpoint("/api/notify/test-feishu", methods=("POST",))
def test_feishu(request, body: dict):
    card = {"msg_type": "interactive", "card": {
        "header": {"title": {"tag": "plain_text", "content": "aiControl 测试通知"}, "color": "blue"},
        "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": "飞书通道已连通"}}]}}
    r = notifier.send_feishu(card)
    return {"ok": r["ok"], "message": r["message"], "data": r}


@endpoint("/api/notify/config", methods=("GET", "PUT"))
def notify_config(request, body: dict):
    """GET 读取当前生效配置（密钥只返回是否已设置）；PUT 保存，返回保存后的配置。"""
    if request.method == "PUT":
        try:
            return settings.update(body)
        except ValueError as e:
            raise ApiError(422, str(e)) from None
    return settings.public()
