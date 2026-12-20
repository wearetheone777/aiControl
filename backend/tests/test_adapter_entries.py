"""F43 适配器入口主备与按入口熔断：httpx.MockTransport 回放，不联网。"""
import json
import os
import time

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import httpx
import pytest
from starlette.testclient import TestClient

from helpers import jwt  # noqa: E402

from app import db, security  # noqa: E402
from app.adapters import entries  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402
from app.adapters.http import _NO_BODY, HttpAdapter, NetworkError  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.gateway import config as gw  # noqa: E402
from app.gateway import pool  # noqa: E402
from app.gateway import server as gw_server  # noqa: E402
from app.main import app  # noqa: E402

WB_STATUS = "/v2/billing/meter/checkin-activity-status"
WB_OPEN = {"code": 0, "data": {"active": True, "today_checked_in": False, "daily_credit": 100, "streak_days": 3}}
WB_CRED = {"accessToken": jwt(exp=int(time.time()) + 10 * 86400), "refreshToken": "r1", "uid": "u1",
           "domain": "codebuddy.cn"}
TRAE_STATUS = "/trae/api/v2/ug/checkin_credits/status"
TRAE_CRED = {"token": "t1", "device_id": "1234567890123456"}
PRIMARY = "copilot.tencent.com"
BACKUP = "www.codebuddy.cn"
PRIMARY_BASE = "https://copilot.tencent.com"


class HostFake:
    """按 (方法, 主机, 路径) 回放；body 是 Exception 时直接抛出（模拟断网）。"""

    def __init__(self, routes):
        self.routes = {key: list(value) for key, value in routes.items()}
        self.requests = []

    def __call__(self, request):
        key = (request.method, request.url.host, request.url.path)
        self.requests.append(key)
        queue = self.routes.get(key)
        assert queue, f"未预设的请求：{request.method} {request.url.host}{request.url.path}"
        status, body = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(body, Exception):
            raise body
        return httpx.Response(status, json=body) if isinstance(body, dict) else httpx.Response(status, text=body)

    def hosts(self):
        return [row[1] for row in self.requests]


def wb(fake, **cred):
    return get_adapter("workbuddy", credential=json.dumps({**WB_CRED, **cred}), transport=fake)


def test_workbuddy_probe_fails_over_to_verified_backup_entry():
    fake = HostFake({
        ("POST", PRIMARY, WB_STATUS): [(0, httpx.ConnectError("primary refused"))],
        ("POST", BACKUP, WB_STATUS): [(200, WB_OPEN)],
    })
    assert [wb(fake).probe().result for _ in range(3)] == ["ok", "ok", "ok"]
    # 第 1 次：主入口连接失败，本次就换备用；第 2 次：主入口第二次失败后熔断，换备用；
    # 第 3 次：主入口在熔断期，直接从备用开始，不再撞主入口
    assert fake.hosts() == [PRIMARY, BACKUP, PRIMARY, BACKUP, BACKUP]
    state = entries.snapshot()["workbuddy:cn:" + PRIMARY_BASE]
    assert state["open"] is True and state["fails"] == 2
    assert "ConnectError" in state["last_error"]


def test_single_primary_failure_does_not_trip_the_circuit():
    fake = HostFake({
        ("POST", PRIMARY, WB_STATUS): [(0, httpx.ConnectError("blip")), (200, WB_OPEN)],
        ("POST", BACKUP, WB_STATUS): [(200, WB_OPEN)],
    })
    assert wb(fake).probe().result == "ok"           # 本次换备用成功
    assert entries.is_open("workbuddy", "cn", PRIMARY_BASE) is False
    assert wb(fake).probe().result == "ok"
    assert fake.hosts() == [PRIMARY, BACKUP, PRIMARY]   # 主入口恢复了，不再碰备用
    assert entries.snapshot() == {}                     # 成功一次就把故障计数清零


def test_half_open_primary_success_resets_and_failure_reopens_longer():
    fake = HostFake({
        ("POST", PRIMARY, WB_STATUS): [(200, WB_OPEN), (0, httpx.ConnectError("still down"))],
        ("POST", BACKUP, WB_STATUS): [(200, WB_OPEN)],
    })
    entries.note_failure("workbuddy", "cn", PRIMARY_BASE, "boom")
    entries.note_failure("workbuddy", "cn", PRIMARY_BASE, "boom")
    assert entries.is_open("workbuddy", "cn", PRIMARY_BASE) is True
    # 冷却到期：半开，放主入口再试一次，成功就整个清零
    _expire(PRIMARY_BASE)
    assert wb(fake).probe().result == "ok"
    assert fake.hosts() == [PRIMARY] and entries.snapshot() == {}
    # 再熔断一次，然后半开时又失败：冷却翻倍
    entries.note_failure("workbuddy", "cn", PRIMARY_BASE, "boom")
    entries.note_failure("workbuddy", "cn", PRIMARY_BASE, "boom")
    _expire(PRIMARY_BASE)
    assert wb(fake).probe().result == "ok"
    assert fake.hosts()[-2:] == [PRIMARY, BACKUP]
    state = entries.snapshot()["workbuddy:cn:" + PRIMARY_BASE]
    assert state["open"] is True and state["cooldown"] == 2 * entries.COOLDOWN_SECONDS


def _expire(base):
    key = ("workbuddy", "cn", base)
    entries._state[key]["open_until"] = time.time() - 1


def test_business_401_is_not_an_entry_failure():
    fake = HostFake({("POST", PRIMARY, WB_STATUS): [(401, {"code": 401, "msg": "invalid token"})]})
    res = wb(fake, refreshToken="").probe()
    assert res.result == "no_session"
    assert fake.hosts() == [PRIMARY]
    assert entries.snapshot() == {}


def test_workbuddy_entry_bases_and_credential_endpoint_override():
    adapter = wb(HostFake({}))
    adapter.prepare()
    assert adapter.entry_bases == ("https://copilot.tencent.com", "https://www.codebuddy.cn")
    assert (adapter.entry_platform, adapter.entry_edition) == ("workbuddy", "cn")
    adapter = wb(HostFake({}), endpoint="https://relay.example/")
    adapter.prepare()
    assert adapter.endpoint == "https://relay.example"
    assert adapter.entry_bases == ("https://relay.example", "https://copilot.tencent.com",
                                   "https://www.codebuddy.cn")
    adapter = wb(HostFake({}), domain="workbuddy.ai")
    adapter.prepare()
    assert adapter.entry_edition == "intl"
    assert adapter.entry_bases == ("https://www.workbuddy.ai", "https://www.codebuddy.ai")


def test_workbuddy_intl_probe_fails_over_to_its_own_backup():
    fake = HostFake({
        ("POST", "www.workbuddy.ai", WB_STATUS): [(0, httpx.ConnectError("refused"))],
        ("POST", "www.codebuddy.ai", WB_STATUS): [(200, WB_OPEN)],
    })
    res = wb(fake, domain="workbuddy.ai").probe()
    assert res.result == "ok"
    assert fake.hosts() == ["www.workbuddy.ai", "www.codebuddy.ai"]


def test_trae_uses_registered_entry_and_host_override():
    adapter = get_adapter("trae", credential=json.dumps(TRAE_CRED), transport=HostFake({}))
    adapter.prepare()
    assert (adapter.entry_platform, adapter.entry_edition) == ("trae", "cn")
    assert adapter.entry_bases == ("https://api.trae.cn",)
    assert adapter.host == "https://api.trae.cn"
    adapter = get_adapter("trae", credential=json.dumps({**TRAE_CRED, "host": "https://api.trae.cn/"}),
                          transport=HostFake({}))
    adapter.prepare()
    assert adapter.host == "https://api.trae.cn" and adapter.entry_bases == ("https://api.trae.cn",)
    adapter = get_adapter("trae", credential=json.dumps({**TRAE_CRED, "edition": "intl"}), transport=HostFake({}))
    adapter.prepare()
    assert (adapter.entry_edition, adapter.entry_bases) == ("intl", ("https://api.trae.cn",))


class _Demo(HttpAdapter):
    platform_key = "demo"
    entry_platform = "demo"
    entry_edition = "cn"
    entry_bases = ("https://a.example", "https://b.example")


def _send(fake, method, path="/x"):
    adapter = _Demo(transport=fake)
    return adapter, adapter.send(method, "https://a.example" + path, {}, {} if method == "POST" else _NO_BODY)


def test_get_fails_over_on_gateway_5xx_but_post_is_not_replayed():
    fake = HostFake({
        ("GET", "a.example", "/x"): [(503, "busy")],
        ("GET", "b.example", "/x"): [(200, {"ok": True})],
        ("POST", "a.example", "/x"): [(503, "busy")],
        ("POST", "b.example", "/x"): [(200, {"ok": True})],
    })
    adapter, reply = _send(fake, "GET")
    assert reply.status == 200 and fake.hosts() == ["a.example", "b.example"]
    assert entries.snapshot()["demo:cn:https://a.example"]["fails"] == 1

    entries.reset()
    fake = HostFake({
        ("POST", "a.example", "/x"): [(503, "busy")],
        ("POST", "b.example", "/x"): [(200, {"ok": True})],
    })
    # 写请求遇 503 不换入口重发（可能已经处理），但入口记故障；再撞一次后熔断，第三次直接走备用
    assert _send(fake, "POST")[1].status == 503
    assert fake.hosts() == ["a.example"]
    assert _send(fake, "POST")[1].status == 503
    adapter, reply = _send(fake, "POST")
    assert reply.status == 200 and fake.hosts() == ["a.example", "a.example", "b.example"]
    assert entries.is_open("demo", "cn", "https://a.example") is True


def test_post_connect_error_fails_over_but_read_timeout_does_not():
    fake = HostFake({
        ("POST", "a.example", "/x"): [(0, httpx.ConnectError("refused"))],
        ("POST", "b.example", "/x"): [(200, {"ok": True})],
    })
    _, reply = _send(fake, "POST")         # 连接没建起来：请求肯定没送达，换入口重发安全
    assert reply.status == 200 and fake.hosts() == ["a.example", "b.example"]

    entries.reset()
    fake = HostFake({("POST", "a.example", "/x"): [(0, httpx.ReadTimeout("slow"))],
                     ("POST", "b.example", "/x"): [(200, {"ok": True})]})
    with pytest.raises(NetworkError) as caught:
        _send(fake, "POST")
    assert caught.value.connect is False
    assert fake.hosts() == ["a.example"]   # 读超时：可能已送达，不换入口重发
    assert entries.snapshot()["demo:cn:https://a.example"]["fails"] == 1
    with pytest.raises(NetworkError):
        _send(fake, "POST")
    _, reply = _send(fake, "POST")         # 连续两次读超时后主入口熔断，下一次走备用
    assert reply.status == 200 and fake.hosts()[-1] == "b.example"


def test_all_entries_open_picks_earliest_recovery():
    common = {"platform": "demo", "edition": "cn"}
    entries.note_failure(common["platform"], common["edition"], "https://a.example", "x", now=0)
    entries.note_failure(common["platform"], common["edition"], "https://a.example", "x", now=0)
    entries.note_failure(common["platform"], common["edition"], "https://b.example", "x", now=10)
    entries.note_failure(common["platform"], common["edition"], "https://b.example", "x", now=10)
    bases = ["https://a.example", "https://b.example"]
    assert entries.candidates("demo", "cn", bases, now=20) == ["https://a.example", "https://b.example"]
    assert entries.pick("demo", "cn", bases, now=20) == "https://a.example"
    # 冷却翻倍封顶
    for _ in range(8):
        entries.note_failure("demo", "cn", "https://a.example", "x", now=0)
    assert entries.snapshot(now=0)["demo:cn:https://a.example"]["cooldown"] == entries.MAX_COOLDOWN_SECONDS


def test_adapters_without_entries_are_untouched():
    class _Plain(HttpAdapter):
        platform_key = "plain"

    fake = HostFake({("GET", "a.example", "/x"): [(200, {"ok": True})]})
    reply = _Plain(transport=fake).send("GET", "https://a.example/x")
    assert reply.status == 200 and fake.requests == [("GET", "a.example", "/x")]


# ---------------------------------------------------------------- 网关流式上游（F43 补）
class _SSE(httpx.AsyncByteStream):
    def __init__(self, *chunks):
        self.chunks = list(chunks)

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


@pytest.fixture()
def gateway_wb(monkeypatch):
    init_db()
    reset_data()
    pool._reset()
    account_id = db.insert("accounts", {"platform": "workbuddy", "alias": "号", "status": "active",
                                        "credential_ref": security.encrypt(json.dumps(WB_CRED)), "channel": "",
                                        "created_at": db.now()})
    seen = []

    async def handler(request):
        seen.append(request.url.host)
        if request.url.host == PRIMARY:
            raise httpx.ConnectError("refused", request=request)
        frame = "data: " + json.dumps({"choices": [{"delta": {"content": "备用入口答"}, "finish_reason": "stop"}],
                                       "usage": {"prompt_tokens": 3, "completion_tokens": 2}}) + "\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              stream=_SSE(frame.encode(), b"data: [DONE]\n\n"))

    monkeypatch.setattr(gw_server, "make_client",
                        lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw))
    gw.update({"gateway_enabled": True})
    with TestClient(app) as client:
        yield client, seen, account_id


CHAT_BODY = {"model": "workbuddy/hy4", "messages": [{"role": "user", "content": "你好"}]}


def test_gateway_workbuddy_chat_fails_over_to_backup_when_primary_unreachable(gateway_wb):
    client, seen, _account_id = gateway_wb
    out = client.post("/gateway/v1/chat/completions", json=CHAT_BODY)
    assert out.status_code == 200, out.text
    assert "备用入口答" in out.text
    assert seen == [PRIMARY, BACKUP]
    assert entries.snapshot()["workbuddy:cn:" + PRIMARY_BASE]["fails"] == 1
    assert [r["status"] for r in db.all("SELECT status FROM gateway_usage")] == ["ok"]


def test_gateway_workbuddy_all_entries_unreachable_keeps_account_network_cooldown(monkeypatch):
    init_db()
    reset_data()
    pool._reset()
    account_id = db.insert("accounts", {"platform": "workbuddy", "alias": "号", "status": "active",
                                        "credential_ref": security.encrypt(json.dumps(WB_CRED)), "channel": "",
                                        "created_at": db.now()})
    seen = []

    async def handler(request):
        seen.append(request.url.host)
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr(gw_server, "make_client",
                        lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw))
    gw.update({"gateway_enabled": True})
    with TestClient(app) as client:
        out = client.post("/gateway/v1/chat/completions", json=CHAT_BODY)
    assert out.status_code == 503
    assert seen == [PRIMARY, BACKUP]          # 两个入口都试过，仍连不上才按账号网络故障处置
    state = entries.snapshot()
    assert state["workbuddy:cn:" + PRIMARY_BASE]["fails"] == 1
    assert state["workbuddy:cn:https://www.codebuddy.cn"]["fails"] == 1
    assert pool.account_ready(account_id)[0] is False     # 账号照样进网络冷却（既有语义不变）
    assert [r["status"] for r in db.all("SELECT status FROM gateway_usage")] == ["failed"]


def test_gateway_workbuddy_5xx_is_recorded_but_not_replayed_within_the_call(monkeypatch):
    init_db()
    reset_data()
    pool._reset()
    db.insert("accounts", {"platform": "workbuddy", "alias": "号", "status": "active",
                           "credential_ref": security.encrypt(json.dumps(WB_CRED)), "channel": "",
                           "created_at": db.now()})
    seen = []

    async def handler(request):
        seen.append(request.url.host)
        return httpx.Response(503, json={"code": 503, "msg": "busy"})

    monkeypatch.setattr(gw_server, "make_client",
                        lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw))
    gw.update({"gateway_enabled": True})
    with TestClient(app) as client:
        out = client.post("/gateway/v1/chat/completions", json=CHAT_BODY)
    assert out.status_code >= 500
    assert seen == [PRIMARY]                  # 写完的对话请求遇 5xx 不换入口重发
    assert entries.snapshot()["workbuddy:cn:" + PRIMARY_BASE]["fails"] == 1
