"""P1-5 网关推理 token 成本护栏：先观测后拦截、护栏默认全关。

不发真实请求：上游全部用本地回放（FakeClient / MockTransport），
断言用量落库/聚合、流式与非流式在推理预算与总超时下的表现、默认档位注入范围与默认关闭行为。
"""
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import asyncio
import base64
import json
import time

import httpx
import pytest
from starlette.testclient import TestClient

from app import db, security
from app.db import init_db, reset_data
from app.gateway import internal, pool, usage
from app.gateway import config as gw
from app.gateway import server as gw_server
from app.gateway.upstreams import qoder as qd
from app.main import app

WB_CRED = {"accessToken": "at-1", "refreshToken": "rt-1", "uid": "u-10002000", "domain": "www.codebuddy.cn",
           "expiresAt": time.time() + 3600}
NL2 = chr(10) * 2


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    pool._reset()
    yield
    reset_data()
    pool._reset()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        pool._reset()
        yield c


def account(platform="workbuddy", cred=None, alias="号"):
    payload = WB_CRED if cred is None else cred
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(payload)),
                                  "channel": "", "created_at": db.now()})


def frame(payload) -> str:
    return "data: " + json.dumps(payload, ensure_ascii=False)


def reasoning_sse(reasoning_chunks, text="", usage_payload=None, finish="stop"):
    """标准 OpenAI 兼容 SSE：先出思考链，再出正文，最后带 usage 与 finish_reason。"""
    lines = []
    for part in reasoning_chunks:
        lines.append(frame({"choices": [{"delta": {"reasoning_content": part}, "finish_reason": None}]}))
    if text:
        lines.append(frame({"choices": [{"delta": {"content": text}, "finish_reason": None}]}))
    if usage_payload:
        lines.append(frame({"choices": [], "usage": usage_payload}))
    lines.append(frame({"choices": [{"delta": {}, "finish_reason": finish}]}))
    lines.append("data: [DONE]")
    return lines


class FakeStream:
    def __init__(self, lines, status=200, headers=None, delay=0.0, delay_after=None):
        self.lines, self.status_code, self.headers = lines, status, headers or {}
        self.delay, self.delay_after = delay, delay_after

    async def aiter_lines(self):
        for index, line in enumerate(self.lines):
            if self.delay and (self.delay_after is None or index == self.delay_after):
                await asyncio.sleep(self.delay)
            yield line

    async def aread(self):
        return b'{"error":"boom"}'


class FakeClient:
    calls = []
    responses = []

    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs

    def stream(self, method, url, headers=None, json=None, **extra):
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
    FakeClient.calls, FakeClient.responses = [], []
    monkeypatch.setattr(gw_server.httpx, "AsyncClient", FakeClient)
    return client


ENTRIES = {
    "openai": ("/gateway/v1/chat/completions",
               lambda stream=False, **over: {"model": "wb", "messages": [{"role": "user", "content": "hi"}],
                                             **({"stream": True} if stream else {}), **over}),
    "anthropic": ("/gateway/v1/messages",
                  lambda stream=False, **over: {"model": "wb", "max_tokens": 32,
                                                "messages": [{"role": "user", "content": "hi"}],
                                                **({"stream": True} if stream else {}), **over}),
    "codex": ("/gateway/v1/responses",
              lambda stream=False, **over: {"model": "wb", "input": [{"role": "user", "content": "hi"}],
                                            **({"stream": True} if stream else {}), **over}),
}


# ---------------------------------------------------------------- 配置项与默认值
def test_guardrail_settings_default_off_and_validate():
    assert gw.get("gateway_reasoning_effort_default") == ""
    assert gw.get("gateway_reasoning_token_budget") == 0
    assert gw.get("gateway_request_timeout_s") == 0
    for key in ("gateway_reasoning_effort_default", "gateway_reasoning_token_budget", "gateway_request_timeout_s"):
        assert key in gw.KEYS and key in gw.DEFAULTS
    for bad in (-1, True, False, 1.5, "10", None):
        with pytest.raises(ValueError):
            gw.update({"gateway_reasoning_token_budget": bad})
        with pytest.raises(ValueError):
            gw.update({"gateway_request_timeout_s": bad})
    with pytest.raises(ValueError):
        gw.update({"gateway_reasoning_token_budget": 1_000_001})
    with pytest.raises(ValueError):
        gw.update({"gateway_request_timeout_s": 3601})
    for bad in ("banana", True, 1, None, ["low"]):
        with pytest.raises(ValueError):
            gw.update({"gateway_reasoning_effort_default": bad})
    saved = gw.update({"gateway_reasoning_effort_default": " Low ", "gateway_reasoning_token_budget": 2000,
                       "gateway_request_timeout_s": 90})
    assert saved["gateway_reasoning_effort_default"] == "low"
    assert saved["gateway_reasoning_token_budget"] == 2000
    assert saved["gateway_request_timeout_s"] == 90
    assert gw.update({"gateway_reasoning_effort_default": "", "gateway_reasoning_token_budget": 0,
                      "gateway_request_timeout_s": 0})["gateway_request_timeout_s"] == 0


def test_reasoning_columns_are_migrated_and_exposed_by_api(client):
    columns = {row["name"] for row in db.all("PRAGMA table_info(gateway_usage)")}
    assert {"reasoning_tokens", "reasoning_estimated"} <= columns
    assert "gateway_usage.reasoning_tokens" not in db.pending_columns()
    saved = client.put("/api/gateway", json={"gateway_reasoning_token_budget": 1000,
                                             "gateway_request_timeout_s": 60,
                                             "gateway_reasoning_effort_default": "low"}).json()
    settings = saved["settings"]
    assert settings["gateway_reasoning_token_budget"] == 1000
    assert settings["gateway_request_timeout_s"] == 60
    assert settings["gateway_reasoning_effort_default"] == "low"
    usage.record("workbuddy", "wb", None, None, "openai", True, "ok",
                 usage={"input": 10, "output": 100, "reasoning": 80})
    stats = client.get("/api/gateway/usage?days=7").json()
    assert stats["totals"]["reasoning_tokens"] == 80 and stats["totals"]["reasoning_share"] == 0.8
    assert stats["recent"][0]["reasoning_tokens"] == 80 and stats["recent"][0]["reasoning_estimated"] is False
    reqs = client.get("/api/gateway/requests").json()
    assert reqs["items"][0]["reasoning_tokens"] == 80 and reqs["items"][0]["reasoning_share"] == 0.8


# ---------------------------------------------------------------- 观测层
def test_usage_numbers_reads_reasoning_from_supported_shapes():
    chat = internal.usage_numbers({"prompt_tokens": 10, "completion_tokens": 100,
                                   "completion_tokens_details": {"reasoning_tokens": 70}})
    assert (chat["input"], chat["output"], chat["reasoning"], chat.get("reasoning_reported")) == (10, 100, 70, True)
    responses = internal.usage_numbers({"input_tokens": 4, "output_tokens": 9,
                                        "output_tokens_details": {"reasoning_tokens": 5}})
    assert responses["reasoning"] == 5 and responses.get("reasoning_reported") is True
    top = internal.usage_numbers({"completion_tokens": 8, "reasoning_tokens": 6})
    assert top["reasoning"] == 6 and top.get("reasoning_reported") is True
    zero = internal.usage_numbers({"completion_tokens": 3, "completion_tokens_details": {"reasoning_tokens": 0}})
    assert zero["reasoning"] == 0 and zero.get("reasoning_reported") is True
    absent = internal.usage_numbers({"prompt_tokens": 1, "completion_tokens": 2})
    assert absent["reasoning"] == 0 and "reasoning_reported" not in absent
    assert internal.estimate_reasoning_tokens("思考") == 2
    assert internal.estimate_reasoning_tokens("abcdefgh") == 2
    assert internal.estimate_reasoning_tokens("") == 0


def test_usage_rows_aggregate_reasoning_tokens_and_share():
    a = account()
    usage.record("workbuddy", "wb", a, None, "openai", True, "ok",
                 usage={"input": 100, "output": 200, "reasoning": 150, "reasoning_estimated": True}, ms=1200)
    usage.record("workbuddy", "wb", a, None, "openai", False, "ok", usage={"input": 10, "output": 10})
    totals = usage.totals(7)
    assert totals["reasoning_tokens"] == 150
    assert totals["reasoning_share"] == round(150 / 210, 4)
    assert totals["reasoning_estimated_calls"] == 1
    by_model = usage.by(7, "model")[0]
    assert by_model["reasoning_tokens"] == 150 and by_model["reasoning_share"] == round(150 / 210, 4)
    assert by_model["reasoning_estimated_calls"] == 1
    day = usage.daily(14)[0]
    assert day["reasoning_tokens"] == 150 and day["reasoning_share"] == round(150 / 210, 4)
    recent = usage.recent(10)
    assert recent[0]["reasoning_tokens"] == 0 and recent[0]["reasoning_estimated"] is False
    older = usage.logs(limit=10)["items"][1]
    assert older["reasoning_tokens"] == 150 and older["reasoning_estimated"] is True
    assert older["reasoning_share"] == round(150 / 200, 4)


def test_reported_reasoning_tokens_are_recorded_without_estimation(gateway_on):
    account()
    FakeClient.responses = [FakeStream(reasoning_sse(
        ["先想"], text="答", usage_payload={"prompt_tokens": 10, "completion_tokens": 120,
                                             "completion_tokens_details": {"reasoning_tokens": 90}}))]
    out = gateway_on.post("/gateway/v1/chat/completions",
                          json={"model": "wb", "messages": [{"role": "user", "content": "hi"}]})
    assert out.status_code == 200 and out.json()["choices"][0]["message"]["content"] == "答"
    row = db.one("SELECT * FROM gateway_usage ORDER BY id DESC LIMIT 1")
    assert row["output_tokens"] == 120 and row["reasoning_tokens"] == 90
    assert row["reasoning_estimated"] == 0 and row["code"] == ""


def test_reasoning_estimate_marks_rows_when_upstream_omits_reasoning_tokens(gateway_on):
    account()
    FakeClient.responses = [FakeStream(reasoning_sse(
        ["思考", "ab"], text="答复", usage_payload={"prompt_tokens": 5, "completion_tokens": 9}))]
    with gateway_on.stream("POST", "/gateway/v1/chat/completions",
                           json={"model": "wb", "messages": [{"role": "user", "content": "hi"}],
                                 "stream": True}) as resp:
        assert resp.status_code == 200 and "思考" in "".join(resp.iter_text())
    row = db.one("SELECT * FROM gateway_usage ORDER BY id DESC LIMIT 1")
    assert row["reasoning_tokens"] == 3 and row["reasoning_estimated"] == 1
    assert row["output_tokens"] == 9


# ---------------------------------------------------------------- 推理预算护栏
@pytest.mark.parametrize("protocol", list(ENTRIES))
def test_reasoning_budget_truncates_non_stream_for_each_protocol(gateway_on, protocol):
    gw.update({"gateway_reasoning_token_budget": 4})
    account()
    FakeClient.responses = [FakeStream(reasoning_sse(["四五六", "七八九"], text="正文"))]
    path, make = ENTRIES[protocol]
    out = gateway_on.post(path, json=make())
    assert out.status_code == 200, out.text
    data = out.json()
    if protocol == "openai":
        choice = data["choices"][0]
        assert choice["finish_reason"] == "length"
        assert choice["message"]["content"] == ""
        reasoning = choice["message"].get("reasoning_content", "")
        assert "四五六" in reasoning and "七八九" not in reasoning
    elif protocol == "anthropic":
        assert data["stop_reason"] == "max_tokens"
        thinking = [b for b in data["content"] if b.get("type") == "thinking"][0]["thinking"]
        assert "四五六" in thinking and "七八九" not in thinking
        assert not [b for b in data["content"] if b.get("type") == "text" and b.get("text")]
    else:
        assert data["status"] == "completed"
        types = [item["type"] for item in data["output"]]
        assert "reasoning" in types and "message" not in types
        summary = data["output"][0]["summary"][0]["text"]
        assert "四五六" in summary and "七八九" not in summary
    row = db.one("SELECT * FROM gateway_usage ORDER BY id DESC LIMIT 1")
    assert row["status"] == "ok" and row["code"] == "reasoning_budget"
    assert row["reasoning_tokens"] == 3 and row["reasoning_estimated"] == 1


@pytest.mark.parametrize("protocol", list(ENTRIES))
def test_reasoning_budget_truncates_stream_for_each_protocol(gateway_on, protocol):
    gw.update({"gateway_reasoning_token_budget": 4})
    account()
    FakeClient.responses = [FakeStream(reasoning_sse(["四五六", "七八九"], text="正文"))]
    path, make = ENTRIES[protocol]
    with gateway_on.stream("POST", path, json=make(stream=True)) as resp:
        assert resp.status_code == 200
        text = "".join(resp.iter_text())
    assert "四五六" in text
    assert "七八九" not in text and "正文" not in text
    payloads = [json.loads(line[5:].strip()) for line in text.splitlines()
                if line.startswith("data: ") and "[DONE]" not in line]
    if protocol == "openai":
        assert payloads[-1]["choices"][0]["finish_reason"] == "length"
        assert "data: [DONE]" in text
    elif protocol == "anthropic":
        deltas = [p for p in payloads if p.get("type") == "message_delta"]
        assert deltas and deltas[0]["delta"]["stop_reason"] == "max_tokens"
        assert "message_stop" in text
        assert not [p for p in payloads if isinstance(p.get("delta"), dict)
                    and p["delta"].get("type") == "text_delta"]
    else:
        assert "response.completed" in text
    row = db.one("SELECT * FROM gateway_usage ORDER BY id DESC LIMIT 1")
    assert row["status"] == "ok" and row["code"] == "reasoning_budget"
    assert row["reasoning_tokens"] == 3 and row["reasoning_estimated"] == 1


def test_guardrails_are_off_by_default_and_do_not_truncate(gateway_on):
    account()
    FakeClient.responses = [FakeStream(reasoning_sse(
        ["一二三", "四五六"], text="完整答复",
        usage_payload={"prompt_tokens": 5, "completion_tokens": 20,
                       "completion_tokens_details": {"reasoning_tokens": 15}}))]
    with gateway_on.stream("POST", "/gateway/v1/chat/completions",
                           json={"model": "wb", "messages": [{"role": "user", "content": "hi"}],
                                 "stream": True}) as resp:
        text = "".join(resp.iter_text())
    assert "一二三" in text and "四五六" in text and "完整答复" in text and "data: [DONE]" in text
    row = db.one("SELECT * FROM gateway_usage ORDER BY id DESC LIMIT 1")
    assert row["status"] == "ok" and row["code"] == ""
    assert row["reasoning_tokens"] == 15 and row["reasoning_estimated"] == 0


# ---------------------------------------------------------------- 单请求总超时
def test_request_timeout_aborts_non_stream_and_records_failure(gateway_on, monkeypatch):
    original_get = gw.get
    monkeypatch.setattr(gw, "get", lambda key: 0.05 if key == "gateway_request_timeout_s" else original_get(key))
    first = account()
    FakeClient.responses = [FakeStream(reasoning_sse(["慢"], text="答"), delay=0.25, delay_after=0)]
    out = gateway_on.post("/gateway/v1/chat/completions",
                          json={"model": "wb", "messages": [{"role": "user", "content": "hi"}]})
    assert out.status_code == 504
    body = out.json()
    assert body["error"]["code"] == "timeout" and "请求超时" in body["error"]["message"]
    row = db.one("SELECT * FROM gateway_usage ORDER BY id DESC LIMIT 1")
    assert row["status"] == "failed" and row["code"] == "timeout" and row["account_id"] == first
    assert pool.account_ready(first)[0] is True          # 超时不冷却账号


def test_request_timeout_aborts_stream_and_records_failure(gateway_on, monkeypatch):
    original_get = gw.get
    monkeypatch.setattr(gw, "get", lambda key: 0.05 if key == "gateway_request_timeout_s" else original_get(key))
    account()
    FakeClient.responses = [FakeStream(reasoning_sse([], text="开头"), delay=0.25, delay_after=1)]
    with gateway_on.stream("POST", "/gateway/v1/chat/completions",
                           json={"model": "wb", "messages": [{"role": "user", "content": "hi"}],
                                 "stream": True}) as resp:
        assert resp.status_code == 200
        text = "".join(resp.iter_text())
    assert "开头" in text and "请求超时" in text
    row = db.one("SELECT * FROM gateway_usage ORDER BY id DESC LIMIT 1")
    assert row["status"] == "failed" and row["code"] == "timeout"


# ---------------------------------------------------------------- 默认推理档位（只对支持的上游）
class Stream(httpx.AsyncByteStream):
    def __init__(self, *chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


def decode_qoder_body(encoded: bytes) -> dict:
    text = encoded.decode("ascii").translate(str.maketrans(qd.CUSTOM_ALPHABET + "$", qd.STD_ALPHABET + "="))
    third = len(text) // 3
    if third:
        text = text[-third:] + text[third:len(text) - third] + text[:third]
    return json.loads(base64.b64decode(text))


@pytest.fixture()
def qoder_link(monkeypatch):
    account("qoder", {"token": "at", "uid": "u9", "machine_id": "m"})
    seen: list = []
    inner = json.dumps({"choices": [{"delta": {"content": "Qoder 答"}, "finish_reason": "stop"}],
                        "usage": {"credits": 2, "completion_tokens": 3}})

    async def handler(request):
        seen.append(decode_qoder_body(request.content))
        payload = "data: " + json.dumps({"statusCodeValue": 200, "body": inner}) + NL2
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              stream=Stream(payload.encode(), ("data: [DONE]" + NL2).encode()))

    monkeypatch.setattr(gw_server, "make_client",
                        lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw))
    gw.update({"gateway_enabled": True})
    with TestClient(app) as client:
        yield client, seen


def test_reasoning_effort_default_is_injected_for_qoder_when_caller_omits(qoder_link):
    client, seen = qoder_link
    body = {"model": "qoder/qwen3.8-flash", "messages": [{"role": "user", "content": "hi"}]}
    assert client.post("/gateway/v1/chat/completions", json=body).status_code == 200
    assert "reasoning_effort" not in seen[0]["parameters"]
    gw.update({"gateway_reasoning_effort_default": "low"})
    assert client.post("/gateway/v1/chat/completions", json=body).status_code == 200
    assert seen[1]["parameters"]["reasoning_effort"] == "low"
    assert client.post("/gateway/v1/chat/completions", json=dict(body, reasoning_effort="high")).status_code == 200
    assert seen[2]["parameters"]["reasoning_effort"] == "high"


def test_reasoning_effort_default_is_not_injected_for_unsupported_upstream(gateway_on):
    gw.update({"gateway_reasoning_effort_default": "low"})
    account()
    FakeClient.responses = [FakeStream(reasoning_sse([], text="答"))]
    out = gateway_on.post("/gateway/v1/chat/completions",
                          json={"model": "wb", "messages": [{"role": "user", "content": "hi"}]})
    assert out.status_code == 200
    assert "reasoning_effort" not in FakeClient.calls[-1]["body"]
