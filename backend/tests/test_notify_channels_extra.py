"""F21 更多通知渠道：Discord / Slack / 企业微信应用 / ntfy 的请求与应答判定、Bark 分组、新设置项的校验与脱敏。

口径同 test_notify.py：渠道的 HTTP 一律用本地回放（helpers.Fake 挂在 httpx.MockTransport 上），不联网。
"""
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import Fake
from starlette.testclient import TestClient

from app import db
from app.db import init_db, reset_data
from app.main import app
from app.services import notifier
from app.services import settings as st

MSG = notifier.message("标题", ["第一行", "第二行"], "warn")
WECOM = {"wecom_corp_id": "ww1234567890", "wecom_agent_id": "1000002", "wecom_secret": "s3cret-app"}
TOKEN = {"access_token": "tok_1", "expires_in": 7200}
NEW_KEYS = ("discord", "slack", "wecom_app", "ntfy")


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    init_db()
    reset_data()
    monkeypatch.setattr(notifier, "RETRY_DELAY", 0)      # 同步重试不真睡一秒
    notifier._WECOM_TOKENS.clear()                       # access_token 缓存是模块级的，别让上一个用例的漏过来
    yield
    notifier._WECOM_TOKENS.clear()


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


def last():
    return db.one("SELECT * FROM notifications ORDER BY id DESC LIMIT 1")


def body(fake, index=0):
    return json.loads(fake.requests[index][4])


def field(key):
    """某个设置项在 channel_settings() 里的那一项。"""
    return next(f for ch in notifier.channel_settings() for f in ch["fields"] if f["key"] == key)


# ---------------------------------------------------------------- Discord
def test_discord_channel(wire):
    fake = wire({("POST", "/api/webhooks/123/abc"): [(200, {"id": "1"}), (204, ""), (200, {"id": "3"}), (200, {"id": "4"})]})
    st.update({"discord_webhook": "https://discord.com/api/webhooks/123/abc"})
    out = notifier.channel("discord").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("sent", "Discord 消息已发送")
    assert (fake.requests[0][0], fake.requests[0][1], fake.requests[0][2]) == ("POST", "discord.com", "/api/webhooks/123/abc")
    assert fake.headers()["content-type"] == "application/json"
    assert body(fake) == {"content": "标题\n第一行\n第二行",
                          "embeds": [{"title": "标题", "description": "- 第一行\n- 第二行", "color": 0xC96A00}]}
    # Discord 执行成功常回 204：响应体是空的，不能当成解析失败
    assert notifier.channel("discord").deliver(MSG)["status"] == "sent"
    # 级别颜色：info 偏蓝、warn 橙、critical 红；正文里的 * ` ~ 转义掉
    notifier.channel("discord").deliver(notifier.message("日报", ["一行*重*点"], "info"))
    assert body(fake, 2)["embeds"][0] == {"title": "日报", "description": r"- 一行\*重\*点", "color": 0x3498DB}
    notifier.channel("discord").deliver(notifier.message("登录失效：一号", ["一行"], "critical"))
    assert body(fake, 3)["embeds"][0]["color"] == 0xDD0000
    # 限长截断：content 2000、description 4096
    notifier.channel("discord").deliver(notifier.message("标题", ["很长的内容" * 1000], "warn"))
    assert len(body(fake, 4)["content"]) == 2000 and len(body(fake, 4)["embeds"][0]["description"]) == 4096


def test_discord_rejects_failed_reply(wire):
    fake = wire({("POST", "/api/webhooks/123/abc"): [
        (404, {"message": "The Webhook ID is invalid.", "code": 10015}),
        (400, {"code": 50035, "message": "Invalid Form Body",
               "errors": {"content": {"_errors": [{"code": "BASE_TYPE_MAX_LENGTH", "message": "Must be 2000 or fewer in length."}]}}}),
        (500, "<html>busy</html>")]})
    st.update({"discord_webhook": "https://discordapp.com/api/webhooks/123/abc"})
    out = notifier.channel("discord").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("failed", "HTTP 404：The Webhook ID is invalid.（code 10015）")
    assert not out.get("retry_scheduled") and len(fake.requests) == 1      # 4xx 配置错：不同步重试，也不排 5 分钟重发
    assert last()["retry_at"] is None
    # 表单校验错：把嵌套 errors 里的字段和说明拍平
    out = notifier.channel("discord").deliver(MSG, event="test")
    assert out["message"] == "HTTP 400：Invalid Form Body（code 50035）；content：Must be 2000 or fewer in length."
    assert len(fake.requests) == 2
    # 5xx：同步再试一次，仍失败就排 5 分钟后的自动重发
    out = notifier.channel("discord").deliver(MSG, event="test")
    assert (out["status"], out["message"], out["retry_scheduled"]) == ("failed", "HTTP 500：<html>busy</html>", True)
    assert len(fake.requests) == 4


# ---------------------------------------------------------------- Slack
def test_slack_channel(wire):
    fake = wire({("POST", "/services/T000/B000/xyz"): [(200, "ok")]})
    st.update({"slack_webhook": "https://hooks.slack.com/services/T000/B000/xyz"})
    out = notifier.channel("slack").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("sent", "Slack 消息已发送")
    assert (fake.requests[0][0], fake.requests[0][1], fake.requests[0][2]) == ("POST", "hooks.slack.com", "/services/T000/B000/xyz")
    assert fake.headers()["content-type"] == "application/json"
    assert body(fake) == {"text": "标题\n第一行\n第二行"}
    # 200 但回的不是 ok：不算发出去（说不清原因，当瞬时错误同步再试一次）
    fake = wire({("POST", "/services/T000/B000/xyz"): [(200, "no_service")]})
    out = notifier.channel("slack").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("failed", "Slack 返回了：no_service") and len(fake.requests) == 2
    # 4xx：一句话错误码，不重试
    fake = wire({("POST", "/services/T000/B000/xyz"): [(403, "invalid_token")]})
    out = notifier.channel("slack").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("failed", "HTTP 403：invalid_token")
    assert not out.get("retry_scheduled") and len(fake.requests) == 1 and last()["retry_at"] is None


# ---------------------------------------------------------------- 企业微信应用
def test_wecom_app_channel_caches_token(wire):
    fake = wire({("GET", "/cgi-bin/gettoken"): [(200, TOKEN)],
                 ("POST", "/cgi-bin/message/send"): [(200, {"errcode": 0, "errmsg": "ok"})]})
    st.update(WECOM)
    out = notifier.channel("wecom_app").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("sent", "企业微信应用消息已发送")
    gettoken, send = fake.requests
    assert (gettoken[0], gettoken[1], gettoken[2]) == ("GET", "qyapi.weixin.qq.com", "/cgi-bin/gettoken")
    assert fake.query() == {"corpid": "ww1234567890", "corpsecret": "s3cret-app"}
    assert (send[0], send[2]) == ("POST", "/cgi-bin/message/send") and fake.query(1) == {"access_token": "tok_1"}
    assert fake.headers(1)["content-type"] == "application/json"
    assert body(fake, 1) == {"touser": "@all", "msgtype": "text", "agentid": 1000002,
                             "text": {"content": "标题\n第一行\n第二行"}}
    # 再发两次：access_token 还在有效期内，不再取
    for _ in range(2):
        assert notifier.channel("wecom_app").deliver(MSG)["status"] == "sent"
    assert [r[0] for r in fake.requests] == ["GET", "POST", "POST", "POST"]
    # 指定接收人（多个用 | 分隔）
    st.update({"wecom_to_user": "zhangsan|lisi"})
    notifier.channel("wecom_app").deliver(MSG)
    assert body(fake, 4)["touser"] == "zhangsan|lisi" and [r[0] for r in fake.requests].count("GET") == 1


def test_wecom_app_token_fetch_is_single_flight(wire, monkeypatch):
    """几个任务同时发消息也只取一次 access_token（企业微信那边取太勤，旧 token 会提前作废）。"""
    fake = wire({("GET", "/cgi-bin/gettoken"): [(200, TOKEN)]})
    monkeypatch.setattr(st, "get", lambda key: WECOM.get(key, ""))       # 线程里不走 sqlite
    with ThreadPoolExecutor(8) as pool:
        tokens = list(pool.map(lambda _: notifier._wecom_token(), range(8)))
    assert tokens == ["tok_1"] * 8 and len(fake.requests) == 1


@pytest.mark.parametrize("errcode", [42001, 40014])
def test_wecom_app_expired_token_is_refreshed_once(wire, errcode):
    fake = wire({("GET", "/cgi-bin/gettoken"): [(200, TOKEN), (200, {"access_token": "tok_2", "expires_in": 7200})],
                 ("POST", "/cgi-bin/message/send"): [(200, {"errcode": errcode, "errmsg": "access_token expired"}),
                                                     (200, {"errcode": 0, "errmsg": "ok"})]})
    st.update(WECOM)
    out = notifier.channel("wecom_app").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("sent", "企业微信应用消息已发送")
    # 取 token → 发（过期）→ 重新取一次 → 用新 token 重发一次
    assert [(r[0], r[2]) for r in fake.requests] == [
        ("GET", "/cgi-bin/gettoken"), ("POST", "/cgi-bin/message/send"), ("GET", "/cgi-bin/gettoken"), ("POST", "/cgi-bin/message/send")]
    assert [fake.query(i)["access_token"] for i in (1, 3)] == ["tok_1", "tok_2"]
    assert notifier._WECOM_TOKENS["ww1234567890"][0] == "tok_2"


def test_wecom_app_rejects_failed_reply(wire):
    fake = wire({("GET", "/cgi-bin/gettoken"): [
        (200, {"errcode": 40001, "errmsg": "invalid credential, access_token is invalid or not latest"}),
        (200, TOKEN), (200, TOKEN)],
        ("POST", "/cgi-bin/message/send"): [
            (200, {"errcode": 60020, "errmsg": "not allow to access from your ip, hint: 60020"}),
            (200, {"errcode": -1, "errmsg": "system busy"})]})
    st.update(WECOM)
    # Secret 填错：取 token 就失败，错误说明里不能带 secret，也不排自动重发
    out = notifier.channel("wecom_app").deliver(MSG, event="test")
    assert out["status"] == "failed"
    assert out["message"] == ("企业微信应用取 access_token 失败（errcode 40001）："
                              "invalid credential, access_token is invalid or not latest")
    assert "s3cret-app" not in out["message"] and "s3cret-app" not in last()["error"]
    assert not out.get("retry_scheduled") and last()["retry_at"] is None and len(fake.requests) == 1
    # token 取到了但发消息被拒（IP 不在白名单）：配置错，光看文本分不出来，也不该排自动重发
    out = notifier.channel("wecom_app").deliver(MSG, event="test")
    assert out["message"] == "企业微信应用消息发送失败（errcode 60020）：not allow to access from your ip, hint: 60020"
    assert not out.get("retry_scheduled") and last()["retry_at"] is None and len(fake.requests) == 3
    # 系统繁忙：同步再试一次（token 走缓存），仍失败排 5 分钟后的自动重发
    out = notifier.channel("wecom_app").deliver(MSG, event="test")
    assert (out["status"], out["message"], out["retry_scheduled"]) == ("failed", "企业微信应用消息发送失败（errcode -1）：system busy", True)
    assert [r[0] for r in fake.requests] == ["GET", "GET", "POST", "POST", "POST"]


def test_wecom_app_network_error_on_gettoken_never_leaks_secret(wire):
    wire({("GET", "/cgi-bin/gettoken"): [(0, httpx.ConnectError("dial tcp: i/o timeout"))]})
    st.update(WECOM)
    out = notifier.channel("wecom_app").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("failed", "ConnectError: dial tcp: i/o timeout")
    assert "s3cret-app" not in out["message"] and out["retry_scheduled"] is True      # 网络问题：瞬时
    assert db.scalar("SELECT COUNT(*) FROM notifications") == 1


def test_wecom_app_refetches_when_cache_is_stale_or_secret_changed(wire):
    fake = wire({("GET", "/cgi-bin/gettoken"): [(200, TOKEN), (200, {"access_token": "tok_2", "expires_in": 7200}),
                                                (200, {"access_token": "tok_3", "expires_in": 7200})]})
    st.update(WECOM)
    assert notifier._wecom_token() == "tok_1"
    assert 7100 < notifier._WECOM_TOKENS["ww1234567890"][1] - time.time() <= 7140    # expires_in - 60
    notifier._WECOM_TOKENS["ww1234567890"][1] = 0                                     # 到期了
    assert notifier._wecom_token() == "tok_2" and len(fake.requests) == 2
    st.update({"wecom_secret": "another-secret"})                                      # 换了应用（secret）
    assert notifier._wecom_token() == "tok_3" and fake.query(2)["corpsecret"] == "another-secret"


# ---------------------------------------------------------------- ntfy
def test_ntfy_channel(wire):
    fake = wire({("POST", "/my-topic"): [(200, {"id": "abc", "code": 20042})], ("POST", "/aic-topic"): [(204, "")]})
    st.update({"ntfy_url": "https://ntfy.sh/my-topic", "ntfy_token": "tk_one"})
    out = notifier.channel("ntfy").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("sent", "ntfy 消息已发送")
    assert (fake.requests[0][0], fake.requests[0][1], fake.requests[0][2]) == ("POST", "ntfy.sh", "/my-topic")
    assert fake.headers()["authorization"] == "Bearer tk_one" and fake.headers()["content-type"] == "application/json"
    assert body(fake) == {"title": "标题", "message": "第一行\n第二行", "tags": ["warning"]}
    # info 级别（日报）打勾；自建服务器 http 也行、2xx 都算成功；没填 token 不带 Authorization
    st.update({"ntfy_token": "", "ntfy_url": "http://192.168.1.8:8090/aic-topic"})
    assert notifier.channel("ntfy").deliver(notifier.message("日报", ["一行"], "info"))["status"] == "sent"
    assert (fake.requests[1][0], fake.requests[1][1], fake.requests[1][2]) == ("POST", "192.168.1.8", "/aic-topic")
    assert body(fake, 1)["tags"] == ["white_check_mark"] and "authorization" not in fake.headers(1)


def test_ntfy_rejects_failed_reply(wire):
    fake = wire({("POST", "/my-topic"): [(403, {"code": 40903, "http": 403, "error": "forbidden"})]})
    st.update({"ntfy_url": "https://ntfy.sh/my-topic"})
    out = notifier.channel("ntfy").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("failed", "HTTP 403：forbidden")
    assert not out.get("retry_scheduled") and len(fake.requests) == 1 and last()["retry_at"] is None
    # 5xx：同步再试一次，仍失败排 5 分钟后的自动重发
    fake = wire({("POST", "/my-topic"): [(500, {"code": 83909, "http": 500, "error": "internal"})]})
    out = notifier.channel("ntfy").deliver(MSG, event="test")
    assert (out["status"], out["message"], out["retry_scheduled"]) == ("failed", "HTTP 500：internal", True)
    assert len(fake.requests) == 2
    # 不是 JSON 的错误体给原文
    fake = wire({("POST", "/my-topic"): [(502, "<html>bad gateway</html>")]})
    out = notifier.channel("ntfy").deliver(MSG, event="test")
    assert out["message"] == "HTTP 502：<html>bad gateway</html>" and len(fake.requests) == 2


# ---------------------------------------------------------------- Bark 分组
def test_bark_group_is_configurable(wire):
    fake = wire({("POST", "/devkey9"): [(200, {"code": 200, "message": "success"})]})
    st.update({"bark_url": "https://api.day.app/devkey9"})
    assert notifier.channel("bark").deliver(MSG)["status"] == "sent"
    assert body(fake)["group"] == "aiControl"                    # 留空沿用默认分组
    st.update({"bark_group": "AI 账号"})
    notifier.channel("bark").deliver(MSG)
    assert body(fake, 1)["group"] == "AI 账号"
    assert field("bark_group")["placeholder"] == "留空用 aiControl" and field("bark_group")["secret"] is False


# ---------------------------------------------------------------- 设置校验与脱敏
@pytest.mark.parametrize("key,value", [
    ("discord_webhook", "http://discord.com/api/webhooks/1/2"), ("discord_webhook", "https://discord.com/api/webhooks"),
    ("discord_webhook", "https://evil.example.com/webhook/1/2"), ("discord_webhook", "https://discord.com/api/webhooks/1 2"),
    ("slack_webhook", "http://hooks.slack.com/services/x"), ("slack_webhook", "https://example.com/services/x"),
    ("slack_webhook", "https://hooks.slack.com/services/a b"),
    ("wecom_corp_id", "ww 1"), ("wecom_corp_id", "ww@1"), ("wecom_agent_id", "agent"), ("wecom_agent_id", "1000002;drop"),
    ("wecom_secret", "a b"), ("wecom_to_user", "张 三"), ("wecom_to_user", "a,b"),
    ("ntfy_url", "https://ntfy.sh"), ("ntfy_url", "ftp://ntfy.sh/topic"), ("ntfy_url", "https://ntfy.sh/top ic"),
    ("ntfy_token", "a b"),
])
def test_invalid_new_settings_are_rejected(key, value):
    with pytest.raises(ValueError):
        st.update({key: value})


@pytest.mark.parametrize("key,value", [
    ("discord_webhook", "https://discord.com/api/webhooks/123/abc"), ("discord_webhook", "https://discordapp.com/api/webhooks/123/abc"),
    ("discord_webhook", "https://mirror.example.com:8443/api/webhooks/123/abc"),
    ("slack_webhook", "https://hooks.slack.com/services/T000/B000/xyz"),
    ("wecom_corp_id", "ww1234567890"), ("wecom_corp_id", "1234567890"), ("wecom_agent_id", "1000002"),
    ("wecom_secret", "1L_A1-MtRhGgX5a3wcKQYn4Q4T7lLLVAXI-q7Z9pJMfc0EdTdBixxox0wwy6wWEJ7"),
    ("wecom_to_user", "zhangsan|lisi"), ("wecom_to_user", "@all"), ("wecom_to_user", ""),
    ("ntfy_url", "https://ntfy.sh/my-topic"), ("ntfy_url", "http://192.168.1.8:8090/aic-topic"),
    ("ntfy_url", "https://ntfy.example.com/ntfy/topic"), ("ntfy_token", "tk_one"),
])
def test_valid_new_settings_are_accepted(key, value):
    assert st.update({key: value})["events"]


def test_new_settings_roundtrip_and_secrets_are_masked():
    st.update({
        "discord_webhook": "https://discord.com/api/webhooks/123/abc", "slack_webhook": "https://hooks.slack.com/services/T000/B000/xyz",
        "ntfy_url": "https://ntfy.sh/my-topic", "ntfy_token": "tk_one", "bark_group": "AI 账号",
        **WECOM, "wecom_to_user": "zhangsan|lisi"})
    channels = {c["key"]: c for c in notifier.channel_settings()}
    assert all(channels[k]["configured"] for k in NEW_KEYS)
    # 密钥类只给"是否已设置"，值不回显（渠道清单和 settings.public() 里都没有）
    dumped = json.dumps(channels, ensure_ascii=False) + json.dumps(st.public(), ensure_ascii=False)
    assert not any(value in dumped for value in ("123/abc", "T000/B000/xyz", "s3cret-app", "tk_one", "my-topic"))
    for key, channel in (("discord_webhook", "discord"), ("slack_webhook", "slack"), ("wecom_secret", "wecom_app"),
                         ("ntfy_url", "ntfy"), ("ntfy_token", "ntfy")):
        assert (field(key)["secret"], field(key)["set"], "value" in field(key)) == (True, True, False), key
    assert [f["key"] for f in channels["wecom_app"]["fields"]] == ["wecom_corp_id", "wecom_agent_id", "wecom_secret", "wecom_to_user"]
    assert {f["key"]: f["value"] for f in channels["wecom_app"]["fields"] if not f["secret"]} == {
        "wecom_corp_id": "ww1234567890", "wecom_agent_id": "1000002", "wecom_to_user": "zhangsan|lisi"}
    assert field("bark_group")["value"] == "AI 账号"
    # 库里存的是密文；空串清除，None 不修改
    assert "s3cret-app" not in db.scalar("SELECT value FROM settings WHERE key = 'wecom_secret'")
    st.update({"ntfy_token": ""})
    assert field("ntfy_token")["set"] is False and channels["ntfy"]["configured"]
    st.update({"ntfy_token": None})
    assert field("ntfy_token")["set"] is False and field("ntfy_url")["set"] is True


def test_permanent_error_classification_of_http_status_text():
    """新渠道的 HTTP 层失败一律写成「HTTP 状态码：说明」，_permanent_error 靠它分配置错和瞬时错。"""
    assert notifier._permanent_error("HTTP 404：The Webhook ID is invalid.") is True
    assert notifier._permanent_error("HTTP 403：no_hook_found") is True
    assert notifier._permanent_error("HTTP 429：You are being rate limited.") is False
    assert notifier._permanent_error("HTTP 502：<html>bad gateway</html>") is False


# ---------------------------------------------------------------- 未配置 / 接口
def test_unconfigured_new_channels_are_skipped():
    for key in NEW_KEYS:
        ch = notifier.channel(key)
        out = ch.deliver(MSG, event="test")
        assert (out["ok"], out["status"], out["message"]) == (False, "skipped", f"{ch.name}未配置"), key
    assert [(r["channel"], r["status"], r["retry_at"]) for r in db.all("SELECT * FROM notifications ORDER BY id")] == [
        (key, "skipped", None) for key in NEW_KEYS]
    # 企业微信应用三个必填缺一个都不算配置好；缺的可选项不影响
    st.update({**WECOM, "wecom_agent_id": ""})
    assert notifier.channel("wecom_app").configured() is False
    assert notifier.channel("wecom_app").deliver(MSG)["status"] == "skipped"


def test_notify_api_lists_new_channels(client, wire):
    fake = wire({("POST", "/my-topic"): [(200, {"id": "abc"})]})
    cfg = client.get("/api/notify/config").json()
    keys = [c["key"] for c in cfg["channels"]]
    assert keys == ["email", "feishu", "wecom", "dingtalk", "pushplus", "serverchan", "bark", "telegram", "webhook",
                    *NEW_KEYS, "qq_bot"]
    assert [(c["name"], c["icon"], c["configured"]) for c in cfg["channels"][-5:]] == [
        ("Discord", "message", False), ("Slack", "inbox", False), ("企业微信应用", "users", False),
        ("ntfy", "bell", False), ("QQ 官方机器人", "message", False)]
    # 没配置的渠道：测试发送记 skipped
    r = client.post("/api/notify/test", json={"channel": "discord"}).json()
    assert (r["ok"], r["data"]["status"]) == (False, "skipped")
    saved = client.put("/api/notify/config", json={"ntfy_url": "https://ntfy.sh/my-topic", "ntfy_token": "tk_one"})
    assert saved.status_code == 200 and "tk_one" not in saved.text and "my-topic" not in saved.text
    r = client.post("/api/notify/test", json={"channel": "ntfy"}).json()
    assert (r["ok"], r["message"]) == (True, "ntfy 消息已发送")
    assert body(fake)["tags"] == ["white_check_mark"] and fake.headers()["authorization"] == "Bearer tk_one"
    assert client.put("/api/notify/config", json={"discord_webhook": "https://example.com/x"}).status_code == 422
    assert client.post("/api/notify/test", json={"channel": "wecom_app"}).json()["data"]["status"] == "skipped"
