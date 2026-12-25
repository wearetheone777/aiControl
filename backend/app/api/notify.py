"""通知记录、通知配置、测试发送、日报 API。"""
from __future__ import annotations

from .. import db
from ..serialize import notification as notification_json
from ..services import notifier, quota_card as quota_card_service
from ..services import settings as settings
from ..services.task_service import scheduler
from ..web import ApiError, endpoint, query_limit, query_offset


@endpoint("/api/notify")
def list_notifications(request, body: dict):
    """通知记录，新的在前。event 留空是全部，alerts 是除日报、测试外的告警，其余按事件名精确筛。

    ?limit=（默认 200，最大 500）&offset=（默认 0）。
    """
    event = request.query_params.get("event", "")
    limit = query_limit(request, 200, 500)
    offset = query_offset(request)
    where, params = {"": ("", ()), "alerts": ("WHERE event NOT IN ('daily_report', 'test', 'quota_card')", ())}.get(
        event, ("WHERE event = ?", (event,)))
    rows = db.all(f"SELECT * FROM notifications {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                  (*params, limit, offset))
    return [notification_json(r) for r in rows]


def _config() -> dict:
    """配置 + 渠道的设置项清单（面板按它渲染每个渠道的表单）+ 告警开关。"""
    return {**settings.public(), "channels": notifier.channel_settings(),
            "event_groups": [dict(group) for group in settings.EVENT_GROUPS]}


def _test(key: str) -> dict:
    channel = notifier.channel(key)
    r = channel.deliver(notifier.test_message(channel.name), event="test")
    return {"ok": r["ok"], "message": r["message"], "data": r}


@endpoint("/api/notify/config", methods=("GET", "PUT"))
def notify_config(request, body: dict):
    """GET 读取当前生效配置（密钥只返回是否已设置）；PUT 保存，返回保存后的配置。"""
    if request.method == "PUT":
        try:
            settings.update(body)
        except ValueError as e:
            raise ApiError(422, str(e)) from None
        scheduler.reload()      # 日报的时间、开关可能变了
    return _config()


@endpoint("/api/notify/test", methods=("POST",))
def test_channel(request, body: dict):
    """给一个渠道发测试消息：{"channel": "wecom"}。"""
    key = body.get("channel") or "email"
    if not isinstance(key, str):
        raise ApiError(422, "channel 必须是字符串")
    if key not in {channel.key for channel in notifier.CHANNELS}:
        raise ApiError(422, f"未知渠道：{key}")
    return _test(key)


@endpoint("/api/notify/test-email", methods=("POST",))
def test_email(request, body: dict):
    return _test("email")


@endpoint("/api/notify/test-feishu", methods=("POST",))
def test_feishu(request, body: dict):
    return _test("feishu")


@endpoint("/api/notify/report", methods=("GET", "POST"))
def report(request, body: dict):
    """GET 只看今天的日报内容；POST 立即发一份（不等日报时间，也不管今天发没发过）。"""
    msg = notifier.report_message()
    data = {"title": msg["title"], "lines": msg["lines"], "text": notifier.plain(msg), "level": msg["level"]}
    if request.method == "GET":
        return {"ok": True, "message": "日报预览", "data": data}
    r = notifier.daily_report(force=True)
    broken = [f"{notifier.channel(key).name}：{res['message']}" for key, res in r["channels"].items() if not res["ok"]]
    message = ("日报已发送" if r["sent"] else "没有配置通知渠道" if not r["channels"]
               else "日报没发出去：" + "；".join(broken))
    return {"ok": r["sent"], "message": message, "data": {**data, "channels": r["channels"]}}


@endpoint("/api/notify/resend", methods=("POST",))
def resend_notification(request, body: dict):
    """把一条 failed 的通知按原渠道重发一次：{"id": 12}。"""
    try:
        row_id = int(body.get("id"))
    except (TypeError, ValueError):
        raise ApiError(422, "id 必须是整数") from None
    try:
        r = notifier.resend_failed(row_id)
    except LookupError:
        raise ApiError(404, "通知记录不存在") from None
    ok = r.get("ok")
    return {"ok": bool(ok), "message": "已重发" if ok else (r.get("message") or "重发失败"), "data": r}


@endpoint("/api/notify/quota-card", methods=("GET", "POST"))
def quota_card(request, body: dict):
    """GET 预览配额卡（不发送）；POST 立即推一份到已配置的通知渠道（Webhook 的 JSON 里带 card 字段）。"""
    msg = quota_card_service.message()
    card = msg["quota_card"]
    data = {"title": msg["title"], "lines": msg["lines"], "text": notifier.plain(msg),
            "level": msg["level"], "card": card}
    if request.method == "GET":
        return {"ok": True, "message": "配额卡预览", "data": data}
    r = quota_card_service.push()
    broken = [f"{notifier.channel(key).name}：{res['message']}" for key, res in r["channels"].items() if not res["ok"]]
    message = ("配额卡已推送" if r["sent"] else "没有配置通知渠道" if not r["channels"]
               else "配额卡没推出去：" + "；".join(broken))
    return {"ok": r["sent"], "message": message, "data": {**data, "channels": r["channels"]}}
