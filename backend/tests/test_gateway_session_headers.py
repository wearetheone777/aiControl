"""F45 派生会话 id 与 F51 自定义出站请求头。

沿用 test_gateway 的假上游（不联网、不消耗额度）：验证派生 id 的形状与稳定性、它确实喂进了会话粘连、
出站头按"上游已设置的不覆盖"的规则发出、面板保存时的校验，以及粘住的账号正忙时不再卡死。
"""
import json
import os
import time
import uuid
from datetime import datetime

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.gateway import internal, keys, pool
from app.gateway import config as gw
from app.gateway import server as gw_server
from app.main import app

WB_CRED = {"accessToken": "at-1", "refreshToken": "rt-1", "uid": "u-10002000", "domain": "www.codebuddy.cn",
           "expiresAt": time.time() + 3600}


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    pool._reset()
    yield


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        pool._reset()
        yield c


def account(alias="号", token="at-1"):
    return db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(json.dumps({**WB_CRED, "accessToken": token})),
                                  "created_at": db.now()})


def sse(text_chunks, finish="stop"):
    lines = ['data: ' + json.dumps({"choices": [{"delta": {"content": text}, "finish_reason": None}]},
                                   ensure_ascii=False) for text in text_chunks]
    lines.append('data: ' + json.dumps({"choices": [{"delta": {}, "finish_reason": finish}]}))
    lines.append("data: [DONE]")
    return lines


def body(text="你好", **over):
    return {"model": "wb", "messages": [{"role": "user", "content": text}], **over}


class FakeStream:
    def __init__(self, lines, status=200, headers=None):
        self.lines, self.status_code, self.headers = lines, status, headers or {}

    async def aiter_lines(self):
        for line in self.lines:
            yield line

    async def aread(self):
        return b'{"error":"boom"}'


class FakeClient:
    """替身 httpx.AsyncClient：按队列回放预设响应，并记下真正发出去的头。"""

    calls = []
    responses = []

    def __init__(self, *args, **kwargs):
        pass

    def stream(self, method, url, headers=None, json=None):
        self.request = {"url": url, "headers": headers or {}, "body": json}
        return self

    async def __aenter__(self):
        FakeClient.calls.append(dict(self.request))
        item = FakeClient.responses.pop(0) if len(FakeClient.responses) > 1 else FakeClient.responses[0]
        if isinstance(item, Exception):
            raise item
        return item

    async def __aexit__(self, *exc):
        return False

    async def aclose(self):
        return None


@pytest.fixture()
def gateway_on(monkeypatch, client):
    gw.update({"gateway_enabled": True})
    FakeClient.calls, FakeClient.responses = [], [FakeStream(sse(["好"]))]
    monkeypatch.setattr(gw_server.httpx, "AsyncClient", FakeClient)
    return client


def used_accounts():
    return [row["account_id"] for row in db.all("SELECT account_id FROM gateway_usage ORDER BY id")]


# ---------------------------------------------------------------- F45：派生会话 id
def test_derived_session_id_is_stable_per_key_and_user_and_valid_v7(monkeypatch):
    monkeypatch.setattr(config, "now", lambda: datetime(2026, 12, 18, 10, 30))
    first = pool.derive_session_id(7, "uid:alice")
    assert first == pool.derive_session_id(7, "uid:alice")                 # 同 Key + 同线索 → 完全相同
    assert pool.derive_session_id(7, "uid:alice") == first == pool.derive_session_id("7", "uid:alice")
    assert first != pool.derive_session_id(8, "uid:alice")                 # 换一个 Key 就不同
    assert first != pool.derive_session_id(7, "uid:bob")                  # 换一个终端用户也不同
    assert first != pool.derive_session_id(0, "uid:alice")                # 没带 Key 的匿名请求自成一类

    parsed = uuid.UUID(first)                                              # 标准 v7 布局
    assert parsed.version == 7 and parsed.variant == uuid.RFC_4122
    assert (parsed.int >> 62) & 0b11 == 0b10
    assert parsed.int >> 80 == int(datetime(2026, 12, 18).timestamp() * 1000)   # 时间戳位是当天零点

    monkeypatch.setattr(config, "now", lambda: datetime(2026, 12, 18, 23, 59))
    assert pool.derive_session_id(7, "uid:alice") == first                 # 同一天里不随时刻变
    monkeypatch.setattr(config, "now", lambda: datetime(2026, 12, 19, 0, 1))
    rolled = pool.derive_session_id(7, "uid:alice")
    assert rolled != first and rolled != pool.derive_session_id(7, "uid:bob")  # 跨天换号，但用户之间仍然分开


def test_derived_id_depends_on_the_server_secret(monkeypatch):
    """线索是调用方可控的：没有服务端密钥，任何人都能算出别人的会话 id。"""
    with_secret = pool.derive_session_id(7, "uid:alice")
    monkeypatch.setattr(pool, "_server_secret", lambda: b"another-install")
    assert pool.derive_session_id(7, "uid:alice") != with_secret


def test_hint_is_picked_from_the_most_specific_signal():
    plain = {"model": "x", "messages": [{"role": "user", "content": "你好"}]}
    assert internal.session_hint_of(plain, internal.normalize(plain, "openai").messages, {}) == ""
    with_user = dict(plain, metadata={"user_id": "u-9"})
    assert internal.normalize(with_user, "openai").session_hint == "uid:u-9"
    assert internal.normalize(plain, "openai", {"X-Session-Id": "s-1"}).session_hint == "hdr:s-1"
    assert internal.normalize(plain, "openai", {"x-conversation-id": "c-1"}).session_hint == "hdr:c-1"
    with_system = dict(plain, messages=[{"role": "system", "content": "你是助手"}, plain["messages"][0]])
    hint = internal.normalize(with_system, "openai").session_hint
    assert hint.startswith("sys:") and hint == internal.normalize(dict(with_system, messages=[
        with_system["messages"][0], {"role": "user", "content": "换一句话"}]), "openai").session_hint
    # 调用方显式带了会话标识：原样使用，不派生（老行为不变）
    explicit = internal.normalize(dict(with_user, user="acct-7"), "openai")
    assert explicit.session_key == "acct-7" and explicit.session_hint == ""


def test_without_any_hint_the_old_behaviour_stays():
    """一条线索都没有（也没有系统提示词）：仍然按首条用户消息的哈希，不派生 v7。"""
    def key_of(text):
        return internal.normalize({"model": "x", "messages": [{"role": "user", "content": text}]}, "openai").session_key
    first, second = key_of("第一句"), key_of("第二句")
    assert first != second and key_of("第一句") == first                 # 内容不同 → 键不同；同样内容 → 同样键
    for value in (first, second):
        with pytest.raises(ValueError):
            uuid.UUID(value)                                              # 不是派生出来的 v7


def test_sticky_routing_follows_the_derived_id(gateway_on):
    """同一个 Key + 同一个终端用户：首条用户消息不同（老逻辑会换号）也粘在同一个账号上。"""
    first, second = account(alias="甲"), account(alias="乙", token="at-2")
    gw.update({"gateway_strategy": "round"})
    _id, secret = keys.generate("客户端", "master")
    headers = {"Authorization": f"Bearer {secret}"}
    for text in ("第一句", "换了一句话", "再换一句"):
        out = gateway_on.post("/gateway/v1/chat/completions", headers=headers,
                              json=body(text, metadata={"user_id": "alice"}, system="你是助手"))
        assert out.status_code == 200
    assert used_accounts()[0] in (first, second) and len(set(used_accounts())) == 1
    sticky = [entry for entry in pool._load()["sticky"].values() if entry["account_id"] == used_accounts()[0]]
    assert sticky and uuid.UUID([k for k, v in pool._load()["sticky"].items()
                                 if v["account_id"] == used_accounts()[0]][0]).version == 7


def test_other_users_and_other_keys_do_not_share_the_sticky_entry(gateway_on):
    account(alias="甲")
    account(alias="乙", token="at-2")
    gw.update({"gateway_strategy": "round"})
    alice_id, alice = keys.generate("甲的客户端", "master")
    bob_id, bob = keys.generate("乙的客户端", "master")
    for secret, user in ((alice, "alice"), (alice, "alice"), (bob, "bob")):
        out = gateway_on.post("/gateway/v1/chat/completions", headers={"Authorization": f"Bearer {secret}"},
                              json=body("问题", metadata={"user_id": user}, system="你是助手"))
        assert out.status_code == 200
    entries = {k: v["account_id"] for k, v in pool._load()["sticky"].items()}
    derived = {pool.derive_session_id(alice_id, "uid:alice"), pool.derive_session_id(bob_id, "uid:bob")}
    assert derived <= set(entries)                                        # 粘连表里就是这两个派生 id
    # 同一个线索、不同的 Key 派生出不同的 id：拿着别的 Key 的人钉不到别人的会话上
    assert pool.derive_session_id(alice_id, "uid:alice") != pool.derive_session_id(bob_id, "uid:alice")


def test_busy_sticky_account_falls_back_instead_of_looping_forever():
    """粘住的账号正忙（并发满了）：选号要降级换一个，否则上层会反复选中同一个占不到名额的账号卡死。"""
    pinned, other = account(alias="甲"), account(alias="乙", token="at-2")
    assert pool.pick("workbuddy", session_key="s-1")["id"] == pinned
    assert pool.acquire(pinned)
    chosen = pool.pick("workbuddy", session_key="s-1")
    assert chosen["id"] != pinned and chosen["id"] == other                # 降级到另一个账号
    assert pool._load()["sticky"]["s-1"]["account_id"] == pinned          # 原来的粘连记录没被改写
    pool.release(pinned)
    assert pool.pick("workbuddy", session_key="s-1")["id"] == pinned      # 空出来之后还回到它


# ---------------------------------------------------------------- F51：自定义出站请求头
def test_extra_headers_are_sent_upstream_without_overriding_the_upstream_ones(gateway_on):
    account()
    saved = gateway_on.put("/api/gateway", json={"gateway_extra_headers": {
        "X-Private-Data": "true", "origin": "https://evil.example", "Host": "evil.example"}}).json()
    headers = saved["settings"]["gateway_extra_headers"]
    assert headers["X-Private-Data"] == "true" and headers["origin"] == "https://evil.example"
    assert gateway_on.get("/api/gateway").json()["settings"]["gateway_extra_headers"] == headers

    out = gateway_on.post("/gateway/v1/chat/completions", json=body())
    assert out.status_code == 200
    sent = FakeClient.calls[-1]["headers"]
    assert sent["X-Private-Data"] == "true"                                # 自定义头带上了
    assert sent["origin"] == "https://copilot.tencent.com"                  # 适配器设置的同名头没被覆盖（大小写不敏感）
    assert "Authorization" in sent and "host" not in {k.lower() for k in sent}   # 传输层 / 签名相关的头不从面板塞

    # 面板存的是 {小写 origin}：适配器用的是 origin，两边按大小写不敏感比较，仍是适配器的值
    gateway_on.put("/api/gateway", json={"gateway_extra_headers": {"X-Extra": "1"}})
    gateway_on.post("/gateway/v1/chat/completions", json=body())
    assert FakeClient.calls[-1]["headers"]["X-Extra"] == "1"
    assert "X-Private-Data" not in FakeClient.calls[-1]["headers"]          # 保存是整体覆盖，不是追加


def test_extra_headers_accept_a_json_string_and_reject_bad_values(gateway_on):
    saved = gateway_on.put("/api/gateway", json={"gateway_extra_headers": '{"X-A": " 1 "}'})
    assert saved.status_code == 200 and saved.json()["settings"]["gateway_extra_headers"] == {"X-A": "1"}
    for bad in ("不是 JSON", [1, 2], {"bad name": "x"}, {"X-A": "a\nb"}, {"X-A": "a\rb"}, {"X-A": 5},
                {"X-A": {"nested": 1}}, {"": "x"}, {"X-A": None}, {"X-A": "1", "x-a": "2"}):
        out = gateway_on.put("/api/gateway", json={"gateway_extra_headers": bad})
        assert out.status_code == 422, bad
    assert gateway_on.put("/api/gateway", json={"gateway_extra_headers": "{}"}).status_code == 200   # 清空


def test_privacy_preset_adds_the_no_training_header(gateway_on):
    gateway_on.put("/api/gateway", json={"gateway_extra_headers": {"X-Extra": "keep"}})
    out = gateway_on.post("/api/gateway/privacy-headers")
    assert out.status_code == 200
    headers = out.json()["settings"]["gateway_extra_headers"]
    assert headers["X-Private-Data"] and headers["X-Extra"] == "keep"       # 预设并入，已有的头保留
    assert gateway_on.get("/api/gateway").json()["settings"]["gateway_extra_headers"] == headers
    account()
    gateway_on.post("/gateway/v1/chat/completions", json=body())
    assert FakeClient.calls[-1]["headers"]["X-Private-Data"] == headers["X-Private-Data"]
