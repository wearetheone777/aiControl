"""通知体系的测试：各渠道的请求与应答判定、事件与当日去重、静默策略、日报、设置校验、接口。

验收口径（docs/PLAN-github-fusion.md 的 P3）：每个渠道有 payload 构造单测；登录失效触发一条告警且同账号当日不重复；
全部成功时只产生日报（或按设置不产生）。渠道的 HTTP 一律用本地回放（helpers.Fake 挂在 httpx.MockTransport 上），
邮箱用假 SMTP，不联网。
"""
import email.header
import json
import os
import time
import urllib.parse
from datetime import datetime

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import Fake, demo, jwt
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import checkin_service as cs, notifier
from app.services import credential_service as creds, settings as st
from app.services import task_service as ts

DEMO = {"points": 100, "signin_points": 10}
MSG = notifier.message("标题", ["第一行", "第二行"], "warn")
ACCOUNT = {"id": 7, "alias": "一号", "platform": "doubao"}


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


@pytest.fixture()
def wire(monkeypatch):
    """把通知渠道的 HTTP 请求接到回放器上。"""
    def setup(routes):
        fake = Fake(routes)
        monkeypatch.setattr(notifier, "TRANSPORT", httpx.MockTransport(fake))
        return fake
    return setup


@pytest.fixture()
def hook(wire):
    """配好一个自定义 Webhook 渠道，返回它的回放器。"""
    st.update({"webhook_url": "https://hooks.example.com/aic"})
    return wire({("POST", "/aic"): [(200, {"ok": True})]})


@pytest.fixture()
def clock(monkeypatch):
    """固定"现在"：补跑阶梯、日报时间都按这个时刻算。"""
    now = {"t": datetime(2026, 12, 13, 8, 0)}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(config, "today", lambda: now["t"].date())
    return now


def add(platform, cred, alias="测试号"):
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": "active",
        "credential_ref": security.encrypt(json.dumps(demo(cred))), "created_at": db.now()})


def task(actions, options=None):
    return db.insert("tasks", {"name": "测试任务", "cron": "0 8 * * *", "enabled": 1,
                               "adapter_actions": json.dumps(actions), "created_at": db.now(),
                               "options_json": json.dumps(options or {})})


def notes():
    return [(r["event"], r["channel"], r["status"]) for r in db.all("SELECT * FROM notifications ORDER BY id")]


def titles():
    return [r["title"] for r in db.all("SELECT * FROM notifications ORDER BY id")]


def body(fake, index=0):
    return json.loads(fake.requests[index][4])


# ---------------------------------------------------------------- 各渠道的请求与应答
def test_feishu_channel(wire):
    fake = wire({("POST", "/open-apis/bot/v2/hook/abc"): [(200, {"code": 0, "msg": "success"})]})
    st.update({"feishu_webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/abc", "feishu_secret": "s3cret"})
    out = notifier.channel("feishu").deliver(notifier.message("标题", ["第一行", "第二行"], "critical"), event="test")
    assert (out["ok"], out["status"]) == (True, "sent")
    assert (fake.requests[0][1], fake.requests[0][2]) == ("open.feishu.cn", "/open-apis/bot/v2/hook/abc")
    sent = body(fake)
    assert sent["msg_type"] == "interactive"
    assert sent["card"]["header"] == {"title": {"tag": "plain_text", "content": "标题"}, "color": "red"}
    assert [el["text"]["content"] for el in sent["card"]["elements"][:2]] == ["第一行", "第二行"]
    assert sent["sign"] == notifier._sign("s3cret", int(sent["timestamp"]))


def test_feishu_rejects_failed_reply(wire):
    wire({("POST", "/open-apis/bot/v2/hook/abc"): [(200, {"code": 19021, "msg": "sign match fail"})]})
    st.update({"feishu_webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/abc"})
    out = notifier.channel("feishu").deliver(MSG, event="test")
    assert (out["ok"], out["status"]) == (False, "failed") and "19021" in out["message"] and "sign match fail" in out["message"]
    assert notes() == [("test", "feishu", "failed")]


def test_wecom_channel(wire):
    fake = wire({("POST", "/cgi-bin/webhook/send"): [(200, {"errcode": 0, "errmsg": "ok"})]})
    st.update({"wecom_webhook": "0123456789abcdef-0123456789"})
    out = notifier.channel("wecom").deliver(notifier.message("签到没成功：主号", ["签到：模拟失败"], "warn"), event="test")
    assert out["status"] == "sent" and fake.requests[0][1] == "qyapi.weixin.qq.com"
    assert fake.query() == {"key": "0123456789abcdef-0123456789"}
    assert body(fake) == {"msgtype": "markdown",
                          "markdown": {"content": '# <font color="warning">签到没成功：主号</font>\n- 签到：模拟失败'}}
    # 直接填完整地址也行；info 级别（日报）不标黄
    fake = wire({("POST", "/cgi-bin/webhook/send"): [(200, {"errcode": 0})]})
    st.update({"wecom_webhook": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xyz123456"})
    assert notifier.channel("wecom").deliver(notifier.message("日报", ["一行"], "info"))["status"] == "sent"
    assert fake.query() == {"key": "xyz123456"}
    assert body(fake)["markdown"]["content"] == '# <font color="info">日报</font>\n- 一行'


def test_wecom_rejects_failed_reply(wire):
    wire({("POST", "/cgi-bin/webhook/send"): [(200, {"errcode": 93000, "errmsg": "invalid webhook url"})]})
    st.update({"wecom_webhook": "0123456789abcdef-0123456789"})
    out = notifier.channel("wecom").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("failed", "invalid webhook url")


def test_dingtalk_channel(wire):
    fake = wire({("POST", "/robot/send"): [(200, {"errcode": 0, "errmsg": "ok"})]})
    st.update({"dingtalk_access_token": "abc123", "dingtalk_secret": "SECxyz"})
    out = notifier.channel("dingtalk").deliver(MSG, event="test")
    assert out["status"] == "sent" and fake.requests[0][1] == "oapi.dingtalk.com"
    assert body(fake) == {"msgtype": "markdown", "markdown": {"title": "标题", "text": "### 标题\n\n- 第一行\n- 第二行"}}
    assert fake.headers()["charset"] == "UTF-8"
    query = fake.query()
    assert query["access_token"] == "abc123"
    # 加签：毫秒时间戳 + HMAC-SHA256 的 Base64，再做 URL 编码放进查询串
    assert f"sign={urllib.parse.quote_plus(notifier._sign('SECxyz', query['timestamp']))}" in fake.requests[0][5]
    assert abs(int(query["timestamp"]) - time.time() * 1000) < 60_000
    # 没填加签密钥就不带 timestamp / sign
    st.update({"dingtalk_secret": ""})
    notifier.channel("dingtalk").deliver(MSG)
    assert fake.query(1) == {"access_token": "abc123"}


def test_dingtalk_rejects_failed_reply(wire):
    wire({("POST", "/robot/send"): [(200, {"errcode": 300001, "errmsg": "token is not exist"})]})
    st.update({"dingtalk_access_token": "abc123"})
    out = notifier.channel("dingtalk").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("failed", "token is not exist")


def test_pushplus_channel(wire):
    fake = wire({("POST", "/send"): [(200, {"code": 200, "msg": "ok"})]})
    st.update({"pushplus_token": "t0ken"})
    out = notifier.channel("pushplus").deliver(MSG, event="test")
    assert out["status"] == "sent" and fake.requests[0][1] == "www.pushplus.plus"
    assert body(fake) == {"token": "t0ken", "title": "标题", "content": "## 标题\n\n- 第一行\n- 第二行", "template": "markdown"}


def test_pushplus_rejects_failed_reply(wire):
    wire({("POST", "/send"): [(200, {"code": 903, "msg": "无效的用户token"})]})
    st.update({"pushplus_token": "t0ken"})
    out = notifier.channel("pushplus").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("failed", "无效的用户token")


def test_serverchan_channel_turbo_and_v3(wire):
    fake = wire({("POST", "/SCT1234Tabcdefgh.send"): [(200, {"code": 0, "message": ""})],
                 ("POST", "/send/sctp1234tabcdefgh.send"): [(200, {"code": 0, "message": "success"})]})
    st.update({"serverchan_sendkey": "SCT1234Tabcdefgh"})
    assert notifier.channel("serverchan").deliver(MSG, event="test")["status"] == "sent"
    assert (fake.requests[0][1], fake.requests[0][2]) == ("sctapi.ftqq.com", "/SCT1234Tabcdefgh.send")
    form = {k: v[0] for k, v in urllib.parse.parse_qs(fake.requests[0][4].decode()).items()}
    assert form == {"title": "标题", "desp": "### 标题\n\n- 第一行\n- 第二行"}
    # SendKey 以 sctp<数字>t 开头的是 Server 酱³：走用户自己的子域名
    st.update({"serverchan_sendkey": "sctp1234tabcdefgh"})
    assert notifier.channel("serverchan").deliver(MSG)["status"] == "sent"
    assert (fake.requests[1][1], fake.requests[1][2]) == ("1234.push.ft07.com", "/send/sctp1234tabcdefgh.send")


def test_serverchan_rejects_failed_reply(wire):
    wire({("POST", "/SCT1234Tabcdefgh.send"): [(400, {"code": 40001, "message": "用户不存在"})]})
    st.update({"serverchan_sendkey": "SCT1234Tabcdefgh"})
    out = notifier.channel("serverchan").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("failed", "用户不存在")


def test_bark_channel(wire):
    fake = wire({("POST", "/devkey9"): [(200, {"code": 200, "message": "success"})]})
    st.update({"bark_url": "https://api.day.app/devkey9/"})
    assert notifier.channel("bark").deliver(MSG, event="test")["status"] == "sent"
    assert (fake.requests[0][1], fake.requests[0][2]) == ("api.day.app", "/devkey9")
    assert body(fake) == {"title": "标题", "body": "第一行\n第二行", "group": "aiControl", "level": "active"}
    # 只填 device_key 用官方服务器；紧急级别按时效性通知
    st.update({"bark_url": "devkey9"})
    notifier.channel("bark").deliver(notifier.message("标题", ["一行"], "critical"))
    assert (fake.requests[1][1], fake.requests[1][2]) == ("api.day.app", "/devkey9")
    assert body(fake, 1)["level"] == "timeSensitive"
    # 自建服务器
    st.update({"bark_url": "http://192.168.1.8:4000/devkey9"})
    notifier.channel("bark").deliver(MSG)
    assert (fake.requests[2][1], fake.requests[2][2]) == ("192.168.1.8", "/devkey9")


def test_bark_rejects_failed_reply(wire):
    wire({("POST", "/devkey9"): [(400, {"code": 400, "message": "device token is empty"})]})
    st.update({"bark_url": "devkey9"})
    out = notifier.channel("bark").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("failed", "device token is empty")


def test_telegram_channel(wire):
    fake = wire({("POST", "/bot123456:AA-xyz_/sendMessage"): [(200, {"ok": True, "result": {}})]})
    st.update({"telegram_token": "123456:AA-xyz_", "telegram_chat_id": "-100987"})
    sent = notifier.channel("telegram").deliver(notifier.message("标题", ["第一行 & <内容>"], "warn"), event="test")
    assert sent["status"] == "sent" and fake.requests[0][1] == "api.telegram.org"
    assert body(fake) == {"chat_id": "-100987", "text": "<b>标题</b>\n第一行 &amp; &lt;内容&gt;",
                          "parse_mode": "HTML", "disable_web_page_preview": True}
    st.update({"telegram_api_host": "tg.example.com"})
    notifier.channel("telegram").deliver(MSG)
    assert fake.requests[1][1] == "tg.example.com"


def test_telegram_rejects_failed_reply(wire):
    wire({("POST", "/bot123456:AA-xyz_/sendMessage"): [(400, {"ok": False, "description": "Bad Request: chat not found"})]})
    st.update({"telegram_token": "123456:AA-xyz_", "telegram_chat_id": "-100987"})
    out = notifier.channel("telegram").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("failed", "Bad Request: chat not found")
    # 光有 token、没填收件人不算配置好
    st.update({"telegram_chat_id": ""})
    assert notifier.channel("telegram").configured() is False
    assert notifier.channel("telegram").deliver(MSG)["status"] == "skipped"


def test_webhook_channel(wire):
    fake = wire({("POST", "/hook"): [(204, ""), (500, {"error": "boom"})]})
    st.update({"webhook_url": "http://192.168.1.20:8080/hook", "webhook_token": "t0k"})
    out = notifier.channel("webhook").deliver(MSG, event="no_session", dedup_key="k")
    assert out["status"] == "sent" and fake.headers()["authorization"] == "Bearer t0k"
    sent = body(fake)
    assert (sent["source"], sent["event"], sent["level"], sent["title"], sent["lines"]) == (
        "aiControl", "no_session", "warn", "标题", ["第一行", "第二行"])
    assert sent["text"] == "标题\n第一行\n第二行" and sent["time"].startswith(config.today().isoformat())
    # 没填 token 就不带 Authorization；对方回 5xx 算没发出去
    st.update({"webhook_token": ""})
    out = notifier.channel("webhook").deliver(MSG)
    assert out["status"] == "failed" and out["message"].startswith("HTTP 500")
    assert "authorization" not in fake.headers(1)


def test_email_channel(monkeypatch):
    calls = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            calls["endpoint"] = (host, port)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def login(self, user, password):
            calls["login"] = (user, password)

        def sendmail(self, from_addr, to, raw):
            calls["mail"] = (from_addr, to, email.message_from_string(raw))

    monkeypatch.setattr(notifier.smtplib, "SMTP_SSL", FakeSMTP)
    st.update({"smtp_user": "12345@qq.com", "smtp_password": "auth-code", "mail_to": "me@qq.com"})
    out = notifier.channel("email").deliver(notifier.message("日报 · 12-13", ["签到：成功 3", "一切正常。"], "info"), event="test")
    assert out["status"] == "sent" and calls["endpoint"] == ("smtp.qq.com", 465)
    assert calls["login"] == ("12345@qq.com", "auth-code")
    sent = calls["mail"]
    assert sent[:2] == ("12345@qq.com", ["me@qq.com"])
    subject = email.header.make_header(email.header.decode_header(sent[2]["Subject"]))
    assert str(subject) == "日报 · 12-13" and sent[2]["To"] == "me@qq.com"
    html = sent[2].get_payload(0).get_payload(decode=True).decode()      # multipart/alternative 的第一段是 HTML 正文
    assert "<h2 style='color:#333'>日报 · 12-13</h2>" in html
    assert "<li style='margin:4px 0'>签到：成功 3</li><li style='margin:4px 0'>一切正常。</li>" in html
    # SMTP 报错：记 failed，错误原样留着
    def boom(*args, **kwargs):
        raise OSError("connection refused")
    monkeypatch.setattr(notifier.smtplib, "SMTP_SSL", boom)
    out = notifier.channel("email").deliver(MSG)
    assert (out["status"], out["message"]) == ("failed", "OSError: connection refused")


def test_unconfigured_channel_is_skipped_but_recorded():
    for channel in notifier.CHANNELS:
        out = channel.deliver(MSG, event="test")
        assert (out["ok"], out["status"], out["message"]) == (False, "skipped", f"{channel.name}未配置"), channel.key
    assert notes() == [("test", ch.key, "skipped") for ch in notifier.CHANNELS]
    # 兼容旧接口的两个函数也走同一套
    assert notifier.send_email("主题", "<p>x</p>")["status"] == "skipped"
    assert notifier.send_feishu({"card": {}})["status"] == "skipped"


def test_network_error_is_recorded_as_failed(wire):
    wire({("POST", "/aic"): [(0, httpx.ConnectError("dial tcp: i/o timeout"))]})
    st.update({"webhook_url": "https://hooks.example.com/aic"})
    out = notifier.channel("webhook").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("failed", "ConnectError: dial tcp: i/o timeout")
    # 发失败的和「没配置而跳过」的都记下尝试时间（2026-12-28 改口径：skipped 以前是 NULL，
    # 面板通知历史的时间列因此整列「未知」；时间 = 这一行被处理的时刻，不是结果）
    assert db.one("SELECT sent_at FROM notifications WHERE status = 'failed'")["sent_at"]
    notifier.channel("wecom").deliver(MSG, event="test")
    assert db.one("SELECT sent_at FROM notifications WHERE status = 'skipped'")["sent_at"]


# ---------------------------------------------------------------- 事件与当日去重
def test_no_session_alerts_once_per_account_per_day(hook):
    gone = add("doubao", {"points": 50, "no_session": True}, alias="失效号")
    add("doubao", DEMO, alias="正常号")
    task_id = task([{"platform": "all", "action": "checkin"}])
    for _ in range(2):
        ts.run_task(task_id)
        cs.run_checkin(gone)      # 面板上手动点、别的任务再碰到：都不该再报
    today = config.today().isoformat()
    assert notes() == [("no_session", "webhook", "sent")]
    row = db.one("SELECT * FROM notifications")
    assert (row["title"], row["dedup_key"], row["level"]) == ("登录失效：失效号", f"no_session|{gone}|{today}", "critical")
    sent = body(hook)
    assert sent["event"] == "no_session" and sent["title"] == "登录失效：失效号"
    assert "失效号（豆包）的登录态已经失效" in sent["text"] and "平台返回：登录态失效" in sent["text"]
    assert "正常号" not in sent["text"]
    assert db.one("SELECT status FROM accounts WHERE id = ?", (gone,))["status"] == "expired"


def test_two_accounts_and_two_events_are_not_merged(hook):
    first, second = add("doubao", DEMO, alias="一号"), add("doubao", DEMO, alias="二号")
    for account_id in (first, second, first):
        notifier.account_event("no_session", cs.get_account(account_id))
    notifier.account_event("restricted", cs.get_account(first), "11140")
    assert titles() == ["登录失效：一号", "登录失效：二号", "账号受限：一号"]
    assert "被平台限制了" in body(hook, 2)["text"] and "平台返回：11140" in body(hook, 2)["text"]


def test_failed_sends_are_retried_and_disabled_events_are_dropped(wire):
    # 用不可重试的 401：首次失败记 failed，下一次事件（换个渠道结果）接着发
    fake = wire({("POST", "/aic"): [(401, "unauthorized"), (200, {"ok": True})]})
    st.update({"webhook_url": "https://hooks.example.com/aic"})
    assert notifier.account_event("no_session", ACCOUNT)["status"] == "failed"
    assert notifier.account_event("no_session", ACCOUNT)["status"] == "sent"      # 上次没发出去，这次接着发
    assert notes() == [("no_session", "webhook", "failed"), ("no_session", "webhook", "sent")] and len(fake.requests) == 2
    # 这个告警类型关着：什么都不发、什么都不记
    st.update({"notify_events": ["daily_report"]})
    assert notifier.account_event("restricted", ACCOUNT)["status"] == "disabled"
    assert notifier.emit("expire_critical", notifier.expire_message([], "critical"), dedup_key="")["status"] == "disabled"
    assert len(notes()) == 2


def test_no_channel_configured_leaves_one_skipped_row():
    out = notifier.account_event("no_session", ACCOUNT)
    assert (out["status"], out["sent"]) == ("skipped", False)
    row = db.one("SELECT * FROM notifications")
    assert (row["channel"], row["status"], row["error"], row["title"]) == ("none", "skipped", "没有配置通知渠道", "登录失效：一号")
    assert notifier.account_event("no_session", ACCOUNT)["status"] == "deduped" and len(notes()) == 1


def test_retryable_failure_only_alerts_when_retries_are_exhausted(hook, clock):
    add("doubao", {"points": 100, "fail": True}, alias="限流号")
    task_id = task([{"platform": "all", "action": "checkin"}])
    first = ts.run_task(task_id)
    assert first["pending"] == 1 and first["retry_at"] == "2026-12-13T08:05:00"
    assert notes() == []                                      # 还会自动补跑：先不打扰
    clock["t"] = datetime(2026, 12, 13, 8, 5)
    ts.scheduler._retry_job(task_id)
    assert notes() == [] and db.one("SELECT retry_at FROM tasks")["retry_at"] == "2026-12-13T08:20:00"
    # 把阶梯改成只剩已经用过的那一轮：下一次补跑再不成，今天就不再补了
    db.update("tasks", task_id, {"options_json": json.dumps({"stagger": [5], "deadline": "22:00"})})
    ts.scheduler._retry_job(task_id)
    assert db.one("SELECT retry_at FROM tasks")["retry_at"] is None
    assert notes() == [("checkin_failed", "webhook", "sent")]
    sent = body(hook)
    assert sent["title"] == "签到没成功：限流号" and sent["event"] == "checkin_failed"
    assert sent["lines"] == ["签到：模拟签到失败", "今天的自动补跑已经结束，需要手动处理。"]
    ts.run_task(task_id, kind="retry", step=5)
    assert len(notes()) == 1                                  # 同一账号当天只报一次


def test_failure_after_deadline_alerts_right_away(hook, clock):
    add("doubao", {"points": 100, "fail": True}, alias="一号")
    task_id = task([{"platform": "all", "action": "checkin"}], {"stagger": [5], "deadline": "07:00"})
    r = ts.run_task(task_id)                                  # 截止时间已经过了：这一轮没成就不会再补
    assert r["pending"] == 1 and r["retry_at"] is None
    assert notes() == [("checkin_failed", "webhook", "sent")]
    assert "今天的自动补跑已经结束" in body(hook)["text"]


def test_alert_failures_groups_by_account_and_skips_pending(clock):
    clock["t"] = datetime(2026, 12, 13, 8, 0)      # 固定日期：dedup_key 里的日期跟着时钟走
    def unit(account_id, alias, result, action="checkin", target="", **extra):
        return {"account_id": account_id, "alias": alias, "platform": "doubao", "action": action, "target": target,
                "target_name": "盲盒" if target else "签到", "result": result, "code": "", "message": f"{result} 原因",
                "retry_after": 0, "detail": {}, **extra}

    units = [unit(1, "拦截号", "channel_blocked"), unit(2, "等待号", "cooldown"), unit(3, "失效号", "no_session"),
             unit(4, "正常号", "ok"),
             unit(1, "拦截号", "failed", "growth", "blind_box", code="no_credential")]
    # 今天不再补了：要人处理的和等补跑没补上的都报，每个账号一条；登录失效和成功的不管
    ts._alert_failures(units, retry_at=None)
    rows = db.all("SELECT * FROM notifications ORDER BY id")
    assert [(r["event"], r["title"], r["dedup_key"]) for r in rows] == [
        ("checkin_failed", "请求被平台拦截：拦截号", "checkin_failed|1|2026-12-13"),
        ("checkin_failed", "签到没成功：等待号", "checkin_failed|2|2026-12-13")]
    assert "签到：channel_blocked 原因" in rows[0]["payload"] and "成长中心·盲盒：failed 原因" in rows[0]["payload"]
    assert "今天的自动补跑已经结束" in rows[1]["payload"] and "今天的自动补跑已经结束" not in rows[0]["payload"]
    assert notes() == [("checkin_failed", "none", "skipped")] * 2      # 没配渠道：每个账号记一条 skipped
    # 后面还会补跑：cooldown 不报，只报要人处理的
    reset_data()
    ts._alert_failures(units, retry_at=datetime(2026, 12, 13, 8, 5))
    rows = db.all("SELECT title, payload FROM notifications")
    assert [r["title"] for r in rows] == ["请求被平台拦截：拦截号"] and "今天的自动补跑已经结束" not in rows[0]["payload"]


# ---------------------------------------------------------------- 静默策略与日报
def test_all_good_stays_quiet_except_daily_report(hook):
    add("doubao", DEMO, alias="一号")
    add("zhipu", DEMO, alias="二号")
    ts.run_task(task([{"platform": "all", "action": "checkin"}, {"platform": "all", "action": "expire_check"}]))
    assert notes() == []                                      # 全部成功：一条告警都没有
    assert notifier.daily_report()["status"] == "sent"
    assert notes() == [("daily_report", "webhook", "sent")]
    text = body(hook)["text"]
    assert "一切正常，没有需要处理的事项。" in text and "签到：成功 2（共 2 个启用账号）" in text
    # 日报关着：按设置不产生
    st.update({"notify_events": []})
    assert notifier.daily_report()["status"] == "disabled" and len(notes()) == 1
    assert notifier.daily_report(force=True)["status"] == "sent"      # 面板上手动发不受开关限制
    assert len(notes()) == 2


def test_daily_report_is_sent_once_a_day_after_its_time(hook, clock):
    add("doubao", {"points": 100, "signin_points": 10, "expire_in_days": 3, "expire_points": 40}, alias="正常号")
    add("doubao", {"points": 50, "no_session": True}, alias="失效号")
    clock["t"] = datetime(2026, 12, 13, 9, 0)
    ts.run_task(task([{"platform": "all", "action": "checkin"}]))
    db.conn().execute("DELETE FROM notifications")           # 清掉登录失效那条告警，只看日报
    assert notifier.report_if_due(datetime(2026, 12, 13, 21, 29))["status"] == "not_due"
    msg = notifier.report_message(datetime(2026, 12, 13, 21, 40))
    assert msg["title"] == "aiControl 日报 · 12-13 周日" and msg["level"] == "critical"
    text = notifier.plain(msg)
    assert "签到：成功 1（共 1 个启用账号）" in text
    assert "今日积分：+10（签到 +10），当前余额合计 110" in text
    assert "登录失效：失效号" in text and "即将过期的积分：1 项共 40 分（7 天内）——正常号 40 分 3 天后" in text
    assert notifier.report_if_due(datetime(2026, 12, 13, 21, 31))["status"] == "sent"
    assert notifier.report_if_due(datetime(2026, 12, 13, 23, 50))["status"] == "deduped"     # 开机晚了补发一次就够
    assert notes() == [("daily_report", "webhook", "sent")] and body(hook, 1)["event"] == "daily_report"   # 第 0 个是登录失效告警


def test_daily_report_lists_what_went_wrong(clock):
    clock["t"] = datetime(2026, 12, 13, 8, 0)      # 签到记录与日报都按这个时刻的"今天"算
    add("doubao", {"points": 100, "fail": True}, alias="没签成")
    add("doubao", {"points": 80, "expire_in_days": 2, "expire_points": 20}, alias="已签")
    ts.run_task(task([{"platform": "all", "action": "checkin"}]))
    text = notifier.plain(notifier.report_message(datetime(2026, 12, 13, 21, 40)))
    assert "签到：成功 1 · 没签成 1（共 2 个启用账号）" in text
    assert "没签成：没签成（豆包）——模拟签到失败" in text
    assert "即将过期的积分：1 项共 20 分（7 天内）——已签 20 分 2 天后" in text


# ---------------------------------------------------------------- 登录凭证将过期
def test_credential_expiring_alerts_once_per_bucket(hook):
    soon = add("trae", {"token": jwt(exp=time.time() + 2 * 86400), "device_id": "1234567890123456"}, alias="快过期")
    dying = add("trae", {"token": jwt(exp=time.time() + 12 * 3600), "device_id": "1234567890123456"}, alias="明天过期")
    add("trae", {"token": jwt(exp=time.time() + 40 * 86400), "device_id": "1234567890123456"}, alias="还早")
    add("trae", {"token": jwt(exp=time.time() + 3600), "device_id": "1234567890123456", "refresh_token": "r1"}, alias="能续期")
    device = add("qoder", {"token": "dt-not-a-jwt", "edition": "cn", "expires_at": int(time.time()) + 86400}, alias="设备令牌")
    found = [{"account_id": soon, "alias": "快过期", "days_left": 2, "kind": "access"},
             {"account_id": dying, "alias": "明天过期", "days_left": 1, "kind": "access"},
             {"account_id": device, "alias": "设备令牌", "days_left": 1, "kind": "access"}]

    assert notifier.check_credentials() == found           # 还早的不报；能自动续期的不报；设备令牌看过期时间字段
    assert [(r["title"], r["level"]) for r in db.all("SELECT * FROM notifications ORDER BY id")] == [
        ("登录凭证还有 2 天过期：快过期", "warn"), ("登录凭证还有 1 天过期：明天过期", "critical"),
        ("登录凭证还有 1 天过期：设备令牌", "critical")]
    assert "凭据里没有可用的续期凭据" in body(hook)["text"]
    assert notifier.check_credentials() == found and len(notes()) == 3      # 再扫一遍：同一档不重复报
    # 剩余天数掉到更紧的一档才再报一次
    db.update("accounts", soon, {"credential_ref": security.encrypt(json.dumps({"token": jwt(exp=time.time() + 86400)}))})
    notifier.check_credentials()
    assert titles()[-1] == "登录凭证还有 1 天过期：快过期" and len(notes()) == 4


def test_credential_check_without_notify_only_reports(hook):
    three = add("trae", {"token": jwt(exp=time.time() + 3 * 86400)}, alias="三天")
    found = [{"account_id": three, "alias": "三天", "days_left": 3, "kind": "access"}]
    assert cs.check_expiries(do_notify=False)["cred_expiring"] == found
    assert notes() == []
    # 到期检查顺带做这件事
    assert cs.check_expiries(do_notify=True)["cred_expiring"] == found
    assert notes() == [("cred_expiring", "webhook", "sent")]
    # 提前提醒的天数调小后不再报
    st.update({"cred_warn_days": 2})
    db.conn().execute("DELETE FROM notifications")
    assert notifier.check_credentials() == []


def test_expiry_risk_ignores_refreshable_and_unknown_credentials():
    account = {"credential_ref": security.encrypt(json.dumps({"token": jwt(exp=time.time() + 100), "refresh_token": "r"}))}
    assert creds.expiry_risk(account) is None                # 能续期的不提醒
    account["credential_ref"] = security.encrypt(json.dumps(
        {"auth": {"accessToken": jwt(exp=time.time() + 100), "refreshToken": "r"}}))
    assert creds.expiry_risk(account) is None
    account["credential_ref"] = security.encrypt(json.dumps({"token": "opaque-not-jwt"}))
    assert creds.expiry_risk(account) is None                # 不知道什么时候过期的不提醒
    account["credential_ref"] = security.encrypt("not json")
    assert creds.expiry_risk(account) is None
    account["credential_ref"] = ""
    assert creds.expiry_risk(account) is None
    account["credential_ref"] = security.encrypt(json.dumps({"token": jwt(exp=time.time() + 5 * 86400)}))
    assert creds.expiry_risk(account) == 5
    account["credential_ref"] = security.encrypt(json.dumps({"token": jwt(exp=time.time() - 10)}))
    assert creds.expiry_risk(account) == 0                   # 已经过期


def test_refresh_token_age_is_also_a_risk(hook):
    """能自动续期不等于高枕无忧：续期令牌自己也有寿命，它一过期同样要重新登录。"""
    account = {"credential_ref": security.encrypt(json.dumps(
        {"token": jwt(exp=time.time() + 100), "refresh_token": jwt(exp=time.time() + 4 * 86400)}))}
    assert creds.expiry_risk_detail(account) == {"days_left": 4, "kind": "refresh"}
    assert creds.credential_status(account)["renewable"] is True
    assert creds.credential_status(account)["refresh_expires_in_days"] == 4
    # 续期令牌不是 JWT / 读不到 exp 时不瞎猜
    account["credential_ref"] = security.encrypt(json.dumps(
        {"token": jwt(exp=time.time() + 100), "refresh_token": "opaque-thing"}))
    assert creds.expiry_risk_detail(account) is None

    add("trae", {"token": jwt(exp=time.time() + 30 * 86400), "device_id": "1234567890123456",
                 "refresh_token": jwt(exp=time.time() + 2 * 86400)}, alias="续期令牌快到期")
    found = notifier.check_credentials()
    assert found[0]["kind"] == "refresh"
    assert titles()[-1] == "续期令牌还有 2 天过期：续期令牌快到期"
    assert "续期令牌自己也要到期" in body(hook)["text"]


# ---------------------------------------------------------------- 设置
@pytest.mark.parametrize("key,value", [
    ("wecom_webhook", "http://insecure"), ("wecom_webhook", "has space"), ("dingtalk_access_token", "tok en"),
    ("pushplus_token", "a b"), ("serverchan_sendkey", "short"), ("bark_url", "ftp://x/y"),
    ("telegram_token", "abc"), ("telegram_chat_id", "abc"), ("telegram_api_host", "https://api.telegram.org"),
    ("telegram_proxy", "127.0.0.1:7890"), ("webhook_url", "ftp://x"), ("daily_report_time", "25:00"),
    ("daily_report_time", "abc"), ("cred_warn_days", 0), ("cred_warn_days", 91), ("cred_warn_days", "7"),
    ("notify_events", "daily_report"), ("notify_events", ["nope"]), ("notify_events", [1]),
])
def test_invalid_notify_settings_are_rejected(key, value):
    with pytest.raises(ValueError):
        st.update({key: value})


def test_notify_settings_roundtrip():
    out = st.update({
        "wecom_webhook": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc", "dingtalk_access_token": "abc123",
        "pushplus_token": "t0ken", "serverchan_sendkey": "sctp1234tabcdefgh", "bark_url": "devkey9",
        "telegram_token": "123456:AA-xyz_", "telegram_chat_id": "@mychannel", "telegram_proxy": "socks5://127.0.0.1:1080",
        "webhook_url": "http://nas.local:8080/hook", "daily_report_time": "9:5", "cred_warn_days": 14,
        "notify_events": ["daily_report", "no_session", "no_session"]})
    assert out["daily_report_time"] == "09:05" and out["cred_warn_days"] == 14
    assert out["events"] == {"expire": False, "checkin_failed": False, "no_session": True, "restricted": False,
                             "cred_expiring": False, "cred_patrol_failed": False, "gateway": False,
                             "daily_report": True, "backup": False}
    channels = {c["key"]: c for c in notifier.channel_settings()}
    assert all(channels[k]["configured"] for k in
               ("wecom", "dingtalk", "pushplus", "serverchan", "bark", "telegram", "webhook"))
    assert not any(channels[k]["configured"] for k in ("email", "feishu"))
    dumped = json.dumps(channels, ensure_ascii=False)
    assert "t0ken" not in dumped and "sctp1234tabcdefgh" not in dumped and "AA-xyz_" not in dumped
    email = channels["email"]["fields"]
    assert [f["key"] for f in email] == ["smtp_user", "smtp_password", "mail_to", "smtp_host", "smtp_port"]
    assert email[1]["secret"] is True and "value" not in email[1]
    assert email[4]["type"] == "number" and email[4]["value"] == 465 and email[3]["value"] == "smtp.qq.com"
    assert channels["webhook"]["fields"][0]["set"] is True and channels["feishu"]["fields"][1]["set"] is False
    # 清空密钥；None 表示不修改
    st.update({"pushplus_token": ""})
    assert next(c for c in notifier.channel_settings() if c["key"] == "pushplus")["configured"] is False
    assert st.update({"pushplus_token": None})["events"]["daily_report"] is True
    # 全部告警都关掉也是允许的
    assert not any(st.update({"notify_events": []})["events"].values())


# ---------------------------------------------------------------- 老库升级
def test_old_notification_table_is_upgraded():
    """升级前的通知表没有 event / dedup_key 两列：启动时自动补上，去重索引建在补列之后。"""
    with db.tx() as c:
        c.execute("DROP TABLE notifications")
        c.execute("""CREATE TABLE notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL, level TEXT NOT NULL DEFAULT 'info',
            title TEXT NOT NULL DEFAULT '', payload TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending',
            error TEXT NOT NULL DEFAULT '', sent_at DATETIME)""")
        c.execute("INSERT INTO notifications (channel, title, status) VALUES ('email', '升级前发的邮件', 'sent')")
    init_db()
    assert db.migrate() == []            # 幂等；重复执行不报错
    columns = {r["name"] for r in db.conn().execute("PRAGMA table_info(notifications)")}
    assert {"event", "dedup_key"} <= columns
    assert "ix_notifications_dedup" in {r["name"] for r in db.conn().execute("PRAGMA index_list(notifications)")}
    assert db.scalar("SELECT event || '|' || dedup_key FROM notifications") == "|"      # 老记录两列是空串，不参与去重


# ---------------------------------------------------------------- 接口与调度
def test_notify_config_and_test_api(client, wire):
    fake = wire({("POST", "/aic"): [(200, {"ok": True})]})
    cfg = client.get("/api/notify/config").json()
    assert [c["key"] for c in cfg["channels"]] == ["email", "feishu", "wecom", "dingtalk", "pushplus", "serverchan",
                                                     "bark", "telegram", "webhook", "discord", "slack", "wecom_app", "ntfy",
                                                     "qq_bot"]
    assert cfg["events"]["daily_report"] is True and cfg["daily_report_time"] == "21:30"
    assert [g["key"] for g in cfg["event_groups"]] == ["expire", "checkin_failed", "no_session", "restricted",
                                                       "cred_expiring", "cred_patrol_failed", "gateway",
                                                       "daily_report", "backup"]
    saved = client.put("/api/notify/config", json={"webhook_url": "https://hooks.example.com/aic", "webhook_token": "s3cret"})
    assert saved.status_code == 200 and "s3cret" not in saved.text
    assert next(c for c in saved.json()["channels"] if c["key"] == "webhook")["configured"] is True
    assert client.put("/api/notify/config", json={"telegram_token": "bad"}).status_code == 422

    r = client.post("/api/notify/test", json={"channel": "webhook"}).json()
    assert r["ok"] is True and r["message"] == "Webhook 已调用"
    assert "「自定义 Webhook」通道已连通" in body(fake)["text"]
    assert client.post("/api/notify/test", json={"channel": "nope"}).status_code == 422
    # 兼容旧接口；没配置的渠道回 skipped
    assert client.post("/api/notify/test-email").json()["data"]["status"] == "skipped"
    assert client.post("/api/notify/test-feishu").json()["data"]["status"] == "skipped"

    listed = client.get("/api/notify").json()
    assert [(n["channel"], n["event"], n["status"]) for n in listed] == [("feishu", "test", "skipped"),
                                                                        ("email", "test", "skipped"),
                                                                        ("webhook", "test", "sent")]
    assert all({"event", "dedup_key"} <= set(n) for n in listed)
    assert client.get("/api/notify", params={"event": "test"}).json() == listed
    assert client.get("/api/notify", params={"event": "no_session"}).json() == []


def test_notify_list_filters(client, hook):
    add("doubao", {"points": 50, "no_session": True}, alias="失效号")
    client.post("/api/checkins/run")
    client.post("/api/notify/report")
    client.post("/api/notify/test", json={"channel": "webhook"})

    def events(event=""):
        return [n["event"] for n in client.get("/api/notify", params={"event": event}).json()]
    assert events() == ["test", "daily_report", "no_session"]            # 新的在前
    assert events("alerts") == ["no_session"]                            # 只看告警：不含日报和测试
    assert events("daily_report") == ["daily_report"] and events("test") == ["test"]


def test_report_api(client, hook):
    add("doubao", DEMO, alias="一号")
    preview = client.get("/api/notify/report").json()
    assert preview["data"]["title"].startswith("aiControl 日报")
    assert preview["data"]["lines"][0] == "签到：成功 0 · 今天没跑 1（共 1 个启用账号）"
    sent = client.post("/api/notify/report").json()
    assert (sent["ok"], sent["message"]) == (True, "日报已发送")
    assert sent["data"]["channels"]["webhook"]["status"] == "sent"
    assert client.post("/api/notify/report").json()["ok"] is True          # 手动发送不受"今天已发过"限制
    assert [n["event"] for n in client.get("/api/notify").json()] == ["daily_report", "daily_report"]


def test_report_api_without_channels(client):
    r = client.post("/api/notify/report").json()
    assert (r["ok"], r["message"]) == (False, "没有配置通知渠道")


def test_report_job_follows_settings(client):
    def jobs():
        return {j["id"]: j["next_run"] for j in client.get("/api/tasks/jobs/now").json()["jobs"]}
    # F16 起还有常驻的凭据巡视作业，另有每日凭据到期前瞻作业；P15 起默认还有每日自动备份作业；
    # 后来还有每日异常汇总作业（它只受 daily_digest_time 管，见 test_daily_digest），
    # 以及每日备份还原演练作业（03:45，紧随自动备份；由 backup_drill_time 单独开关，见 test_backup_drill_daily），
    # 还有凭据健康周报存档作业（每周一 09:00；由 cred_weekly_time 单独开关，见 test_cred_weekly_job）。
    # 这里只关心日报作业跟着设置走（新增常驻作业时这份清单要跟着加，那是作业区对外的口径）
    assert list(jobs()) == ["auto_backup", "backup_drill", "cred_patrol", "cred_weekly", "credential_watch",
                            "daily_digest", "report"] \
        and "T21:30:00" in jobs()["report"]
    assert client.put("/api/notify/config", json={"daily_report_time": "9:5"}).json()["daily_report_time"] == "09:05"
    assert "T09:05:00" in jobs()["report"]
    client.put("/api/notify/config", json={"notify_events": ["expire"]})
    # 日报作业撤了；巡视、到期前瞻、自动备份、每日异常汇总、备份演练与周报存档都还在（后三者不受 notify_events 管）
    assert list(jobs()) == ["auto_backup", "backup_drill", "cred_patrol", "cred_weekly", "credential_watch",
                            "daily_digest"]


def test_old_expire_fields_are_kept_in_expire_check_response(client, hook):
    add("doubao", {"points": 100, "expire_in_days": 2, "expire_points": 30}, alias="紧急号")
    client.post("/api/checkins/run")
    r = client.post("/api/credits/expire-check").json()
    assert r["message"] == "扫描完成：紧急1 预警0"
    assert r["data"]["sent"] is True and list(r["data"]["channels"]) == ["webhook"]
    assert r["data"]["email"]["status"] == "skipped" and r["data"]["feishu"]["status"] == "skipped"
    assert [(x["alias"], x["points"]) for x in r["data"]["critical"]] == [("紧急号", 30)]
    sent = client.post("/api/notify/report").json()
    assert "紧急号 30 分 2 天后" in sent["data"]["text"]


# ---------------------------------------------------------------- 发送失败重试与手动重发（P0）
def test_transient_failure_is_retried_once_before_marking_failed(hook, wire, monkeypatch):
    monkeypatch.setattr(notifier, "RETRY_DELAY", 0)
    fake = wire({("POST", "/aic"): [(500, "busy"), (200, {"ok": True})]})
    r = notifier.channel("webhook").deliver(notifier.test_message("Webhook"), event="test")
    assert r["ok"] is True and len(fake.requests) == 2
    row = db.one("SELECT status, error FROM notifications ORDER BY id DESC LIMIT 1")
    assert row["status"] == "sent" and row["error"] == ""


def test_permanent_failure_is_not_retried(hook, wire, monkeypatch):
    monkeypatch.setattr(notifier, "RETRY_DELAY", 0)
    fake = wire({("POST", "/aic"): [(401, "unauthorized")]})
    r = notifier.channel("webhook").deliver(notifier.test_message("Webhook"), event="test")
    assert r["ok"] is False and len(fake.requests) == 1
    row = db.one("SELECT status, error FROM notifications ORDER BY id DESC LIMIT 1")
    assert row["status"] == "failed" and "401" in row["error"]


def test_resend_failed_notification_marks_it_sent(hook, wire, monkeypatch):
    monkeypatch.setattr(notifier, "RETRY_DELAY", 0)
    wire({("POST", "/aic"): [(500, "down"), (500, "down")]})
    r = notifier.channel("webhook").deliver(notifier.test_message("Webhook"), event="test")
    assert r["ok"] is False
    row_id = db.scalar("SELECT id FROM notifications ORDER BY id DESC LIMIT 1")
    assert db.one("SELECT status FROM notifications WHERE id = ?", (row_id,))["status"] == "failed"
    fake = wire({("POST", "/aic"): [(200, {"ok": True})]})
    out = notifier.resend_failed(row_id)
    assert out["ok"] is True and len(fake.requests) == 1
    row = db.one("SELECT status, error FROM notifications WHERE id = ?", (row_id,))
    assert row["status"] == "sent" and row["error"] == ""
    again = notifier.resend_failed(row_id)
    assert again["ok"] is False and "无需重发" in again["message"]


def test_resend_api_validates_and_resends(client, hook, wire, monkeypatch):
    monkeypatch.setattr(notifier, "RETRY_DELAY", 0)
    wire({("POST", "/aic"): [(500, "down"), (500, "down")]})
    notifier.channel("webhook").deliver(notifier.test_message("Webhook"), event="test")
    row_id = db.scalar("SELECT id FROM notifications ORDER BY id DESC LIMIT 1")
    assert client.post("/api/notify/resend", json={"id": "x"}).status_code == 422
    assert client.post("/api/notify/resend", json={"id": 999999}).status_code == 404
    wire({("POST", "/aic"): [(200, {"ok": True})]})
    r = client.post("/api/notify/resend", json={"id": row_id}).json()
    assert r["ok"] is True and db.one("SELECT status FROM notifications WHERE id = ?", (row_id,))["status"] == "sent"
