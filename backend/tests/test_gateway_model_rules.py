"""F122 / F123 / F124：账号级模型规则、请求来源（IP / UA）落库、入站 IP 黑名单。

接口语义参考 misakano7545/workbuddy2api-panel（MIT）的「模型规则」与 security.ip_blacklist，
按 aiControl 的网关结构重新实现；测试全部本地回放（假 httpx 客户端），不联网、不碰真实账号库。
"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import db, security
from app.db import init_db, reset_data
from app.gateway import config as gw
from app.gateway import model_rules, pool, usage
from app.gateway import server as gw_server
from app.main import app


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


WB_CRED = {"accessToken": "at-1", "refreshToken": "rt-1", "uid": "u-10002000", "domain": "www.codebuddy.cn",
           "expiresAt": time.time() + 3600}


def account(alias="号", balance=None):
    account_id = db.insert("accounts", {
        "platform": "workbuddy", "alias": alias, "status": "active",
        "credential_ref": security.encrypt(json.dumps(WB_CRED)), "channel": "", "created_at": db.now()})
    if balance is not None:
        db.insert("point_ledgers", {"account_id": account_id, "ts": db.now(), "change": 0,
                                    "balance_after": balance, "reason": "test", "ref_id": "", "note": ""})
    return account_id


def enable(**over):
    gw.update({"gateway_enabled": True, **over})


class FakeStream:
    def __init__(self, lines, status=200, headers=None):
        self.lines, self.status_code, self.headers = lines, status, headers or {}

    async def aiter_lines(self):
        for line in self.lines:
            yield line

    async def aread(self):
        return b"{}"


class FakeClient:
    calls = []
    responses = []

    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs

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


def sse(text_chunks, finish="stop"):
    lines = ["data: " + json.dumps({"choices": [{"delta": {"content": text}, "finish_reason": None}]},
                                   ensure_ascii=False) for text in text_chunks]
    lines.append("data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": finish}]}))
    lines.append("data: [DONE]")
    return lines


def body(text="你好", **over):
    return {"model": "wb", "messages": [{"role": "user", "content": text}], **over}


@pytest.fixture()
def gateway_on(monkeypatch, client):
    enable()
    FakeClient.calls, FakeClient.responses = [], []
    monkeypatch.setattr(gw_server.httpx, "AsyncClient", FakeClient)
    return client


def client_rule(account_id, mode, models, **extra):
    return model_rules.create({"name": "r", "mode": mode, "models": models, "accounts": [account_id], **extra})


# ---------------------------------------------------------------- 模型规则：模块与接口
def test_rule_crud_validation_and_view(client):
    acc1, acc2 = account("甲"), account("乙")
    out = client.post("/api/gateway/model-rules", json={
        "name": "贵模型只给少数号", "mode": "deny", "models": "hy4, workbuddy/*pro*",
        "accounts": [acc1], "min_credits": 500})
    assert out.status_code == 200 and out.json()["rule"]["id"]
    rule = out.json()["rule"]
    assert rule["models"] == ["hy4", "workbuddy/*pro*"] and rule["accounts"] == [acc1]
    assert rule["min_credits"] == 500 and rule["enabled"] is True

    view = client.get("/api/gateway/model-rules").json()
    assert [r["name"] for r in view["rules"]] == ["贵模型只给少数号"]
    by_id = {a["id"]: a for a in view["accounts"]}
    assert [r["name"] for r in by_id[acc1]["rules"]] == ["贵模型只给少数号"] and by_id[acc2]["rules"] == []

    # 改规则内容：挂在它上面的账号一起变
    out = client.put(f"/api/gateway/model-rules/{rule['id']}", json={"models": ["hy4"]})
    assert out.status_code == 200 and out.json()["rule"]["models"] == ["hy4"]

    # 白名单配积分线：语义不同，拒绝
    out = client.post("/api/gateway/model-rules", json={"name": "x", "mode": "allow", "models": ["hy4"],
                                                         "min_credits": 100})
    assert out.status_code == 422 and "白名单" in out.json()["detail"]
    # 没有模型 / 没名字 / 账号不存在 / 模式不对都 422
    for bad in ({"name": "x", "models": []}, {"models": ["hy4"]}, {"name": "x", "models": ["hy4"], "accounts": [9999]},
                {"name": "x", "models": ["hy4"], "mode": "black"}):
        assert client.post("/api/gateway/model-rules", json=bad).status_code == 422
    assert client.put("/api/gateway/model-rules/9999", json={"models": ["hy4"]}).status_code == 404

    assert client.delete(f"/api/gateway/model-rules/{rule['id']}").status_code == 200
    assert client.get("/api/gateway/model-rules").json()["rules"] == []
    assert client.delete(f"/api/gateway/model-rules/{rule['id']}").status_code == 404


def test_apply_attach_detach_is_idempotent(client):
    acc1, acc2 = account("甲"), account("乙")
    rule = client.post("/api/gateway/model-rules", json={"name": "r", "mode": "deny", "models": ["hy4"]}).json()["rule"]
    url = f"/api/gateway/model-rules/{rule['id']}/apply"
    assert client.post(url, json={"account_ids": [acc1, acc2], "action": "attach"}).json()["rule"]["accounts"] == [acc1, acc2]
    assert client.post(url, json={"account_ids": [acc1], "action": "attach"}).json()["rule"]["accounts"] == [acc1, acc2]
    assert client.post(url, json={"account_ids": [acc1], "action": "detach"}).json()["rule"]["accounts"] == [acc2]
    assert client.post(url, json={"account_ids": [], "action": "nope"}).status_code == 422


def test_patterns_match_bare_prefixed_and_wildcard():
    assert model_rules._matches(["hy4"], "workbuddy", "hy4")
    assert model_rules._matches(["workbuddy/hy4"], "workbuddy", "hy4")
    assert model_rules._matches(["workbuddy/*"], "workbuddy", "hy4")
    assert model_rules._matches(["*"], "workbuddy", "anything")
    assert not model_rules._matches(["hy4"], "workbuddy", "hy4-pro")
    assert not model_rules._matches(["qoder/*"], "workbuddy", "hy4")


# ---------------------------------------------------------------- 规则在选号 / 转发链路生效
def test_deny_rule_skips_account_and_400_when_all_blocked(gateway_on):
    acc1, acc2 = account("甲"), account("乙")
    rule = client_rule(acc1, "deny", ["wb"])
    FakeClient.responses = [FakeStream(sse(["好"]))]
    out = gateway_on.post("/gateway/v1/chat/completions", json=body())
    assert out.status_code == 200
    row = db.one("SELECT account_id FROM gateway_usage ORDER BY id DESC LIMIT 1")
    assert row["account_id"] == acc2                             # 被规则挡住的那个号不被选中

    # 把两个号都挂上：全池被规则挡住 → 400 model_not_allowed，不打上游
    model_rules.apply(rule["id"], [acc2], "attach")
    FakeClient.calls.clear()
    out = gateway_on.post("/gateway/v1/chat/completions", json=body())
    assert out.status_code == 400
    err = out.json()["error"]
    assert err["code"] == "model_not_allowed" and "model_rules: 2/2" in err["message"]
    assert FakeClient.calls == []


def test_allow_rule_only_permits_listed_models(gateway_on):
    acc = account("甲")
    client_rule(acc, "allow", ["wb"])
    FakeClient.responses = [FakeStream(sse(["好"]))]
    assert gateway_on.post("/gateway/v1/chat/completions", json=body(model="wb-other")).status_code == 400
    out = gateway_on.post("/gateway/v1/chat/completions", json=body(model="wb"))
    assert out.status_code == 200


def test_min_credits_rule_only_blocks_below_the_line(gateway_on):
    poor, rich = account("穷", balance=100), account("富", balance=900)
    rule = client_rule(poor, "deny", ["wb"], min_credits=500)
    model_rules.apply(rule["id"], [rich], "attach")
    FakeClient.responses = [FakeStream(sse(["好"]))]
    out = gateway_on.post("/gateway/v1/chat/completions", json=body())
    assert out.status_code == 200
    assert db.one("SELECT account_id FROM gateway_usage ORDER BY id DESC LIMIT 1")["account_id"] == rich
    # 富号余额 900 ≥ 500：这条黑名单对它的 wb 不生效；穷号余额 100 < 500 被挡
    assert pool.candidates("workbuddy", None, "wb")[0]["id"] == rich
    assert model_rules.blocked_rule(poor, "workbuddy", "wb", 100, True)["rule_id"] == rule["id"]
    assert model_rules.blocked_rule(rich, "workbuddy", "wb", 900, True) is None
    # 余额未知按 0 算：照拦
    assert model_rules.blocked_rule(poor, "workbuddy", "wb", 0, False)["rule_id"] == rule["id"]


def test_sticky_session_does_not_bypass_rules(gateway_on):
    acc = account("甲")
    FakeClient.responses = [FakeStream(sse(["好"]))]
    assert gateway_on.post("/gateway/v1/chat/completions", json=body(conversation_id="conv-1")).status_code == 200
    rule = client_rule(acc, "deny", ["wb"])
    out = gateway_on.post("/gateway/v1/chat/completions", json=body(conversation_id="conv-1"))
    assert out.status_code == 400 and out.json()["error"]["code"] == "model_not_allowed"
    # 摘掉规则后同会话又能用
    model_rules.apply(rule["id"], [acc], "detach")
    assert gateway_on.post("/gateway/v1/chat/completions", json=body(conversation_id="conv-1")).status_code == 200


def test_rule_blocks_are_not_mistaken_for_empty_pool():
    """池里本来就没人（没账号）不算规则挡的：pool.rule_block 回空，调用方还是 503。"""
    assert pool.rule_block("workbuddy", None, "wb") == {}
    acc = account("甲")
    client_rule(acc, "deny", ["wb"])
    info = pool.rule_block("workbuddy", None, "wb")
    assert info["blocked"] == 1 and info["hint"] == "model_rules: 1/1 account(s) blocked by model rules"
    assert pool.rule_block("workbuddy", None, "other-model") == {}


# ---------------------------------------------------------------- F123 请求来源（IP / UA）
def test_request_log_records_client_ip_and_user_agent(gateway_on):
    account("甲")
    FakeClient.responses = [FakeStream(sse(["好"]))]
    out = gateway_on.post("/gateway/v1/chat/completions", json=body(),
                          headers={"user-agent": "curl/8.5.0-test", "x-forwarded-for": "203.0.113.9"})
    assert out.status_code == 200
    row = db.one("SELECT client_ip, user_agent FROM gateway_usage ORDER BY id DESC LIMIT 1")
    assert row["user_agent"] == "curl/8.5.0-test"
    assert row["client_ip"] == "testclient"                     # 对端不是回环 / 私网 IP：不采信转发头

    listed = gateway_on.get("/api/gateway/requests").json()
    item = listed["items"][0]
    assert item["client_ip"] == "testclient" and item["user_agent"] == "curl/8.5.0-test"
    # 按 IP / UA 筛选（子串匹配，通配符按字面量）
    assert gateway_on.get("/api/gateway/requests?ip=testcl").json()["total"] == 1
    assert gateway_on.get("/api/gateway/requests?ip=198.51.100").json()["total"] == 0
    assert gateway_on.get("/api/gateway/requests?ua=curl%2F8").json()["total"] == 1
    assert gateway_on.get("/api/gateway/requests?ua=python").json()["total"] == 0


def test_client_ip_of_only_trusts_forwarded_for_from_local_peer():
    class FakeReq:
        def __init__(self, peer, xff):
            self.client = type("C", (), {"host": peer})()
            self.headers = {"x-forwarded-for": xff} if xff else {}

    assert gw_server.client_ip_of(FakeReq("127.0.0.1", "203.0.113.9, 10.0.0.1")) == "203.0.113.9"
    assert gw_server.client_ip_of(FakeReq("192.168.1.20", "203.0.113.9")) == "203.0.113.9"
    # 公网对端：不采信转发头（一行 X-Forwarded-For 不能伪造来源；203.0.113.0/24 在 Python 里算 private，改用公网地址）
    assert gw_server.client_ip_of(FakeReq("93.184.216.34", "198.51.100.1")) == "93.184.216.34"
    assert gw_server.client_ip_of(FakeReq("127.0.0.1", "")) == "127.0.0.1"


# ---------------------------------------------------------------- F124 入站 IP 黑名单
def test_ip_blacklist_blocks_without_logging_or_calling_upstream(monkeypatch):
    account("甲")
    enable()
    FakeClient.calls, FakeClient.responses = [], [FakeStream(sse(["好"]))]
    monkeypatch.setattr(gw_server.httpx, "AsyncClient", FakeClient)
    with TestClient(app, client=("203.0.113.50", 40000)) as api:
        assert api.post("/gateway/v1/chat/completions", json=body()).status_code == 200
        gw.update({"gateway_ip_blacklist": ["203.0.113.0/24"]})
        FakeClient.calls.clear()
        out = api.post("/gateway/v1/chat/completions", json=body())
        assert out.status_code == 403 and out.json()["error"]["code"] == "ip_blocked"
        assert FakeClient.calls == []
        assert db.scalar("SELECT COUNT(*) FROM gateway_usage") == 1       # 黑名单命中不写请求日志
        # 黑名单优先于白名单
        gw.update({"gateway_ip_allowlist": ["203.0.113.50"]})
        assert api.post("/gateway/v1/chat/completions", json=body()).status_code == 403
        gw.update({"gateway_ip_blacklist": []})
        assert api.post("/gateway/v1/chat/completions", json=body()).status_code == 200


def test_ip_blacklist_validation_and_settings_roundtrip(client):
    with pytest.raises(ValueError, match="黑名单项不合法"):
        gw.update({"gateway_ip_blacklist": ["not-an-ip"]})
    saved = gw.update({"gateway_ip_blacklist": ["10.0.0.5", "10.0.0.0/8", "10.0.0.5"]})
    assert saved["gateway_ip_blacklist"] == ["10.0.0.5", "10.0.0.0/8"]
    assert gw.ip_blocked("10.1.2.3") and gw.ip_blocked("10.0.0.5") and not gw.ip_blocked("127.0.0.1")
    assert gw.ip_allowed("127.0.0.1")
    gw.update({"gateway_ip_allowlist": ["10.0.0.0/8"]})
    assert not gw.ip_allowed("10.1.2.3")          # 黑名单优先
    assert not gw.ip_allowed("127.0.0.1")         # 不在白名单
    status = client.get("/api/gateway").json()
    assert status["settings"]["gateway_ip_blacklist"] == ["10.0.0.5", "10.0.0.0/8"]
