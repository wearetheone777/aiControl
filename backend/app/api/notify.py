"""通知记录、通知配置、测试发送、日报 API。"""
from __future__ import annotations

from datetime import datetime

from ..serialize import notification as notification_json
from ..services import notifier, quota_card as quota_card_service
from ..services import settings as settings
from ..services.task_service import scheduler
from ..web import ApiError, endpoint, query_limit, query_offset


# 通知记录的状态以服务层为准（sending 是手动重投认领中的中间态，见 notifier._claim_resend）
_NOTIFY_STATUSES = notifier.NOTIFY_STATUSES


def _history_time(request, name: str) -> str:
    """时间筛选参数：接受 YYYY-MM-DD / YYYY-MM-DDTHH:MM[:SS]（空格分隔也认）；认不出来就 422。"""
    raw = (request.query_params.get(name) or "").strip()
    if not raw:
        return ""
    try:
        moment = datetime.fromisoformat(raw.replace(" ", "T"))
    except ValueError:
        raise ApiError(422, f"{name} 要是 YYYY-MM-DD 或 YYYY-MM-DDTHH:MM") from None
    if len(raw) == 10:      # 只给日期时说整天：since 从 0 点起，until 到 23:59:59
        moment = (moment.replace(hour=23, minute=59, second=59) if name == "until"
                  else moment.replace(hour=0, minute=0, second=0))
    return moment.strftime("%Y-%m-%dT%H:%M:%S")


@endpoint("/api/notify")
def list_notifications(request, body: dict):
    """通知历史，新的在前。event 留空是全部，alerts 是除日报、测试外的告警，其余按事件名精确筛。

    ?channel=（渠道 key；none = 当时一个渠道都没配）&status=（pending / sending / sent / failed /
    skipped，undelivered = 全部没送达的）&since=&until=（按送达 / 尝试时间）&limit=（默认 200，最大 500）
    &offset=（默认 0）。筛选值不认识就 422，不静默当没筛。
    """
    channel_key = (request.query_params.get("channel") or "").strip()
    if channel_key and channel_key != "none" and notifier.channel(channel_key) is None:
        raise ApiError(422, f"未知渠道：{channel_key}")
    status = (request.query_params.get("status") or "").strip()
    if status and status not in (*_NOTIFY_STATUSES, "undelivered"):
        raise ApiError(422, "status 只能是 " + " / ".join((*_NOTIFY_STATUSES, "undelivered")))
    rows = notifier.history(event=request.query_params.get("event", ""), channel_key=channel_key,
                            status=status, since=_history_time(request, "since"),
                            until=_history_time(request, "until"),
                            limit=query_limit(request, 200, 500), offset=query_offset(request))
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
        scheduler.reload()      # 日报 / 每日异常汇总的时间、开关可能变了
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
    # markdown 是同一份内容的 Markdown 版（2026-12-29 追加）：老字段 title / lines / text / level 口径不变，
    # 只是多了这一份「能直接粘给人」的成品；追加的三块昨日结论也在里面。
    # 两种语言（2026-12-29 二轮）：老字段一律还是中文（发到渠道的也是中文），另给英文成品与结构化 blocks，
    # 界面按当前语言取——英文页面不再把中文长句当正文显示。
    data = {"title": msg["title"], "lines": msg["lines"], "text": notifier.plain(msg), "level": msg["level"],
            "markdown": notifier.report_markdown(msg=msg),
            "title_en": msg["title_en"], "lines_en": msg["lines_en"],
            "text_en": "\n".join([msg["title_en"], *msg["lines_en"]]),
            "markdown_en": notifier.report_markdown(msg=msg, lang="en"), "blocks": msg["blocks"]}
    if request.method == "GET":
        return {"ok": True, "message": "日报预览", "data": data}
    r = notifier.daily_report(force=True)
    broken = [f"{notifier.channel(key).name}：{res['message']}" for key, res in r["channels"].items() if not res["ok"]]
    message = ("日报已发送" if r["sent"] else "没有配置通知渠道" if not r["channels"]
               else "日报没发出去：" + "；".join(broken))
    return {"ok": r["sent"], "message": message, "data": {**data, "channels": r["channels"]}}


@endpoint("/api/notify/resend", methods=("POST",))
def resend_notification(request, body: dict):
    """把一条未送达的通知按原渠道重投一次：{"id": 12}。

    幂等：同一条重复点只发一次；已经发出去的直接回「已送达，无需重发」，
    渠道不可用/发送失败回明确原因（不会报成功）。
    """
    try:
        row_id = int(body.get("id"))
    except (TypeError, ValueError):
        raise ApiError(422, "id 必须是整数") from None
    try:
        r = notifier.resend_failed(row_id)
    except LookupError:
        raise ApiError(404, "通知记录不存在") from None
    ok = bool(r.get("ok"))
    if ok:
        message = "已重发"
    elif r.get("already"):
        message = "已送达，无需重发"
    else:
        message = r.get("message") or "重发失败"
    return {"ok": ok, "message": message, "data": r}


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
