"""网关与凭据链路审计 · 条目 2：网关推理请求的输入护栏。

只走本地回放（FakeClient 替身 httpx）与 internal.normalize；不打真实上游、不碰真实账号。
边界覆盖：model 名、max_tokens、messages 条数与结构、tools 数组、错误体不含凭据。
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
from app.gateway import internal, pool
from app.gateway import server as gw_server
from app.gateway.upstreams import base as upstreams
from app.main import app


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    pool._reset()
    yield
    reset_data()
    pool._reset()


def _cred(token="at-1"):
    return json.dumps({"accessToken": token, "refreshToken": "rt-1", "uid": "u-1",
                       "domain": "www.codebuddy.cn", "expiresAt": time.time() + 3600})


def account(alias="探针号"):
    return db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(_cred()), "created_at": db.now()})


def sse(chunk="好"):
    return ['data: ' + json.dumps({"choices": [{"delta": {"content": chunk}, "finish_reason": None}]}),
            'data: ' + json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
            "data: [DONE]"]


class FakeStream:
    def __init__(self, lines, status=200):
        self.lines, self.status_code, self.headers = lines, status, {}

    async def aiter_lines(self):
        for line in self.lines:
            yield line

    async def aread(self):
        return b'{"error":"boom"}'


class FakeClient:
    calls, responses = [], []

    def __init__(self, *a, **k):
        pass

    def stream(self, method, url, headers=None, json=None):
        self.request = {"url": url, "headers": headers or {}, "body": json}
        return self

    async def __aenter__(self):
        FakeClient.calls.append(self.request)
        return FakeClient.responses.pop(0) if len(FakeClient.responses) > 1 else FakeClient.responses[0]

    async def __aexit__(self, *x):
        return False

    async def aclose(self):
        return None


@pytest.fixture()
def gateway_on(monkeypatch):
    FakeClient.calls, FakeClient.responses = [], [FakeStream(sse())]
    monkeypatch.setattr(gw_server.httpx, "AsyncClient", FakeClient)
    with TestClient(app) as c:
        reset_data()
        pool._reset()
        gw.update({"gateway_enabled": True})
        yield c


def _body(**over):
    return {"model": "wb-pro", "messages": [{"role": "user", "content": "hi"}], **over}


# ---------------------------------------------------------------- 入参边界（normalize）
@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan"), 1e309, -5, 0,
                                  10**12, "999", True, None])
def test_normalize_rejects_illegal_max_tokens(value):
    body = _body(max_tokens=value)
    if value is None:
        body.pop("max_tokens")
        assert internal.normalize(body, "openai").max_tokens is None
        return
    with pytest.raises(internal.BadRequest):
        internal.normalize(body, "openai")


@pytest.mark.parametrize("value", [1, 128, 1_000_000, 1024])
def test_normalize_keeps_valid_max_tokens(value):
    req = internal.normalize(_body(max_tokens=value), "openai")
    assert req.max_tokens == value


@pytest.mark.parametrize("model", ["bad\nmodel", "bad\x00model", "m" * 201, "a b", "\t", "", 123])
def test_normalize_rejects_illegal_model_names(model):
    with pytest.raises(internal.BadRequest):
        internal.normalize({"model": model, "messages": [{"role": "user", "content": "hi"}]}, "openai")


def test_normalize_keeps_legit_prefixed_model():
    req = internal.normalize({"model": "workbuddy/wb-pro", "messages": [{"role": "user", "content": "hi"}]}, "openai")
    assert (req.pool, req.model) == ("workbuddy", "wb-pro")


@pytest.mark.parametrize("tools", ["abc", {"a": 1}, 1, True])
def test_normalize_rejects_non_array_tools(tools):
    with pytest.raises(internal.BadRequest):
        internal.normalize(_body(tools=tools), "openai")


def test_normalize_allows_missing_or_null_or_empty_tools():
    assert internal.normalize(_body(), "openai").tools == []
    assert internal.normalize(_body(tools=None), "openai").tools == []
    assert internal.normalize(_body(tools=[]), "openai").tools == []


@pytest.mark.parametrize("bad", [
    {"role": "user", "content": "hi", "tool_calls": "xx"},
    {"role": "user", "content": "hi", "tool_calls": [1, 2]},
    {"role": "assistant", "content": "", "tool_calls": [{"function": "not-a-dict"}]},
])
def test_normalize_rejects_malformed_tool_calls_instead_of_500(bad):
    with pytest.raises(internal.BadRequest):
        internal.normalize({"model": "wb", "messages": [bad]}, "openai")


def test_normalize_keeps_wellformed_tool_calls():
    req = internal.normalize({"model": "wb", "messages": [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}}]}]}, "openai")
    assert req.messages[1].tool_calls[0]["name"] == "f"


@pytest.mark.parametrize("messages", ["hi", {"a": 1}, 1])
def test_normalize_rejects_non_array_messages(messages):
    with pytest.raises(internal.BadRequest):
        internal.normalize({"model": "wb", "messages": messages}, "openai")


def test_normalize_empty_messages_still_400():
    with pytest.raises(internal.BadRequest):
        internal.normalize({"model": "wb", "messages": []}, "openai")


# ---------------------------------------------------------------- HTTP 级：坏体 400 不 500
def _raw_post(client, path, raw):
    return client.post(path, content=raw, headers={"Content-Type": "application/json"})


@pytest.mark.parametrize("raw", [
    b'{"model":"wb-pro","messages":[{"role":"user","content":"hi"}],"max_tokens":Infinity}',
    b'{"model":"wb-pro","messages":[{"role":"user","content":"hi"}],"max_tokens":-3}',
    b'{"model":"wb-pro","messages":[{"role":"user","content":"hi"}],"max_tokens":1000000000000}',
    b'{"model":"wb-pro","messages":[{"role":"user","content":"hi","tool_calls":"xx"}]}',
    b'{"model":"bad\\nmodel","messages":[{"role":"user","content":"hi"}]}',
    b'{"model":"wb-pro","messages":[{"role":"user","content":"hi"}],"tools":"abc"}',
    b'{"model":"wb-pro","messages":[{"role":"user","content":"hi"}],"tools":{"a":1}}',
    b'{"model":"wb-pro","messages":"hi"}',
])
def test_http_bad_bodies_are_400_not_500(gateway_on, raw):
    out = _raw_post(gateway_on, "/gateway/v1/chat/completions", raw)
    assert out.status_code == 400, (raw, out.status_code, out.text)
    data = out.json()
    assert data["error"]["code"] == "invalid_request" and data["error"]["status"] == 400


def test_http_count_tokens_rejects_non_object_body_with_400(gateway_on):
    out = _raw_post(gateway_on, "/gateway/v1/messages/count_tokens", b"[1,2,3]")
    assert out.status_code == 400
    err = out.json()["error"]                       # anthropic 出口：type=invalid_request，无 code 字段
    assert err["type"] == "invalid_request"


def test_http_valid_request_still_works(gateway_on):
    account()
    FakeClient.responses = [FakeStream(sse("好"))]
    out = gateway_on.post("/gateway/v1/chat/completions", json=_body(max_tokens=128))
    assert out.status_code == 200 and out.json()["choices"][0]["message"]["content"] == "好"


# ---------------------------------------------------------------- 错误体与日志不含凭据
def test_error_body_and_usage_error_redact_credentials_from_upstream():
    """上游把 Authorization / Bearer 原文回进错误文字时，响应体和 usage.error 都不能带出来。"""
    secret = "sk-UPSTREAM-LEAK-abcdefghijklmnopqrstuvwxyz0123456789"
    err = upstreams.UpstreamError(f"bad request Authorization: Bearer {secret} right", status=400,
                                  code="11102", upstream_status=400)
    resp = gw_server._error("openai", f"上游拒绝：{err}", "upstream_error", 400)
    payload = json.loads(resp.body)
    assert secret not in json.dumps(payload, ensure_ascii=False)
    row = db.one("SELECT 1")
    # 通过 usage.record 落库的同一条文字同样脱敏
    from app.gateway import usage
    usage.record("workbuddy", "wb-pro", None, None, "openai", False, "failed",
                 code="11102", error=f"bad request Authorization: Bearer {secret} right")
    row = db.one("SELECT error FROM gateway_usage ORDER BY id DESC LIMIT 1")
    assert secret not in (row["error"] or "")


def test_model_field_in_usage_is_redacted_when_it_looks_like_a_secret():
    from app.gateway import usage
    secret_model = "sk-LEAKMODEL-abcdefghijklmnopqrstuvwxyz0123456789"
    usage.record("workbuddy", secret_model, None, None, "openai", False, "ok")
    row = db.one("SELECT model FROM gateway_usage ORDER BY id DESC LIMIT 1")
    assert secret_model not in (row["model"] or "")
    assert row["model"] == "***"
