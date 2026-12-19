"""F21 QQ 官方机器人渠道：令牌缓存 / 续取、三类目标、失败判定、设置校验与脱敏。"""
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import Fake

from app import db
from app.db import init_db, reset_data
from app.services import notifier
from app.services import settings as st

MSG = notifier.message("标题", ["第一行", "第二行"], "warn")
CONFIG = {"qq_app_id": "102001234", "qq_client_secret": "qq-secret-value",
          "qq_target_type": "group", "qq_target_id": "GROUP_OPENID"}
TOKEN = {"access_token": "tok_1", "expires_in": "7200"}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    init_db()
    reset_data()
    monkeypatch.setattr(notifier, "RETRY_DELAY", 0)
    notifier._QQ_TOKENS.clear()
    yield
    notifier._QQ_TOKENS.clear()


@pytest.fixture()
def wire(monkeypatch):
    def setup(routes):
        fake = Fake(routes)
        monkeypatch.setattr(notifier, "TRANSPORT", httpx.MockTransport(fake))
        return fake
    return setup


def last():
    return db.one("SELECT * FROM notifications ORDER BY id DESC LIMIT 1")


def body(fake, index=0):
    return json.loads(fake.requests[index][4])


def test_group_message_fetches_and_caches_app_token(wire):
    fake = wire({("POST", "/app/getAppAccessToken"): [(200, TOKEN)],
                 ("POST", "/v2/groups/GROUP_OPENID/messages"): [(200, {"id": "msg-1"})]})
    st.update(CONFIG)
    out = notifier.channel("qq_bot").deliver(MSG, event="test")
    assert (out["status"], out["message"]) == ("sent", "QQ 机器人消息已发送")
    token, send = fake.requests
    assert (token[0], token[1], token[2]) == ("POST", "bots.qq.com", "/app/getAppAccessToken")
    assert body(fake, 0) == {"appId": "102001234", "clientSecret": "qq-secret-value"}
    assert (send[0], send[1], send[2]) == ("POST", "api.sgroup.qq.com", "/v2/groups/GROUP_OPENID/messages")
    assert fake.headers(1)["authorization"] == "QQBot tok_1"
    assert body(fake, 1) == {"content": "标题\n第一行\n第二行", "msg_type": 0}
    assert 7100 < notifier._QQ_TOKENS["102001234"][1] - time.time() <= 7140

    assert notifier.channel("qq_bot").deliver(MSG)["status"] == "sent"
    assert [r[2] for r in fake.requests].count("/app/getAppAccessToken") == 1


@pytest.mark.parametrize("kind,target,path,has_msg_type", [
    ("user", "USER_OPENID", "/v2/users/USER_OPENID/messages", True),
    ("channel", "CHANNEL123", "/channels/CHANNEL123/messages", False),
])
def test_user_and_channel_targets(wire, kind, target, path, has_msg_type):
    fake = wire({("POST", "/app/getAppAccessToken"): [(200, TOKEN)], ("POST", path): [(200, {"id": "ok"})]})
    st.update({**CONFIG, "qq_target_type": kind, "qq_target_id": target})
    assert notifier.channel("qq_bot").deliver(MSG)["status"] == "sent"
    assert ("msg_type" in body(fake, 1)) is has_msg_type
    assert body(fake, 1)["content"] == "标题\n第一行\n第二行"


@pytest.mark.parametrize("status,reply", [(401, {"code": 11244, "message": "token invalid"}),
                                          (400, {"code": 11245, "message": "token expired"})])
def test_invalid_token_is_refreshed_once(wire, status, reply):
    fake = wire({
        ("POST", "/app/getAppAccessToken"): [(200, TOKEN), (200, {"access_token": "tok_2", "expires_in": 7200})],
        ("POST", "/v2/groups/GROUP_OPENID/messages"): [(status, reply), (200, {"id": "ok"})],
    })
    st.update(CONFIG)
    assert notifier.channel("qq_bot").deliver(MSG)["status"] == "sent"
    assert [(r[0], r[2]) for r in fake.requests] == [
        ("POST", "/app/getAppAccessToken"), ("POST", "/v2/groups/GROUP_OPENID/messages"),
        ("POST", "/app/getAppAccessToken"), ("POST", "/v2/groups/GROUP_OPENID/messages")]
    assert [fake.headers(i)["authorization"] for i in (1, 3)] == ["QQBot tok_1", "QQBot tok_2"]
    assert notifier._QQ_TOKENS["102001234"][0] == "tok_2"


def test_token_failure_never_leaks_secret_and_is_permanent_on_4xx(wire):
    fake = wire({("POST", "/app/getAppAccessToken"): [
        (400, {"code": 10001, "message": "invalid appId or clientSecret qq-secret-value"})]})
    st.update(CONFIG)
    out = notifier.channel("qq_bot").deliver(MSG, event="test")
    assert out["status"] == "failed"
    assert out["message"] == "QQ 机器人取 access_token 失败（code 10001）：invalid appId or clientSecret ***"
    assert "qq-secret-value" not in out["message"] and "qq-secret-value" not in last()["error"]
    assert not out.get("retry_scheduled") and len(fake.requests) == 1


def test_network_failure_and_server_error_follow_retry_policy(wire):
    wire({("POST", "/app/getAppAccessToken"): [(0, httpx.ConnectError("dial tcp: i/o timeout"))]})
    st.update(CONFIG)
    out = notifier.channel("qq_bot").deliver(MSG)
    assert (out["status"], out["message"], out["retry_scheduled"]) == (
        "failed", "ConnectError: dial tcp: i/o timeout", True)
    assert "qq-secret-value" not in out["message"]

    fake = wire({("POST", "/app/getAppAccessToken"): [(200, TOKEN)],
                 ("POST", "/v2/groups/GROUP_OPENID/messages"): [(502, {"message": "bad gateway"})]})
    notifier._QQ_TOKENS.clear()
    out = notifier.channel("qq_bot").deliver(MSG)
    assert (out["status"], out["message"], out["retry_scheduled"]) == (
        "failed", "QQ 机器人消息发送失败（HTTP 502）：bad gateway", True)
    assert sum(r[2].endswith("/messages") for r in fake.requests) == 2


def test_token_fetch_is_single_flight(wire, monkeypatch):
    fake = wire({("POST", "/app/getAppAccessToken"): [(200, TOKEN)]})
    monkeypatch.setattr(st, "get", lambda key: CONFIG.get(key, ""))
    with ThreadPoolExecutor(8) as pool:
        tokens = list(pool.map(lambda _: notifier._qq_token(), range(8)))
    assert tokens == ["tok_1"] * 8 and len(fake.requests) == 1


def test_qq_settings_validate_mask_and_mark_unconfigured():
    for key, value in [
        ("qq_app_id", "abc"), ("qq_client_secret", "a b"), ("qq_target_type", "guild"),
        ("qq_target_id", "id/with space"),
    ]:
        with pytest.raises(ValueError):
            st.update({key: value})
    for key, value in [
        ("qq_app_id", "102001234"), ("qq_client_secret", "qq-secret-value"),
        ("qq_target_type", "channel"), ("qq_target_id", "CH_123-x"),
    ]:
        assert st.update({key: value})["events"]
    st.update(CONFIG)
    channels = {c["key"]: c for c in notifier.channel_settings()}
    dumped = json.dumps(channels, ensure_ascii=False) + json.dumps(st.public(), ensure_ascii=False)
    assert "qq-secret-value" not in dumped and "GROUP_OPENID" not in dumped
    fields = {f["key"]: f for f in channels["qq_bot"]["fields"]}
    assert fields["qq_client_secret"]["secret"] and not fields["qq_client_secret"].get("value")
    assert fields["qq_target_id"]["secret"] and not fields["qq_target_id"].get("value")
    assert fields["qq_app_id"]["value"] == "102001234"
    assert channels["qq_bot"]["configured"] is True
    st.update({"qq_target_id": ""})
    assert notifier.channel("qq_bot").configured() is False
    out = notifier.channel("qq_bot").deliver(MSG)
    assert (out["status"], out["message"]) == ("skipped", "QQ 官方机器人未配置")
