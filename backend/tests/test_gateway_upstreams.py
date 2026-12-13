"""P8 上游适配测试：Trae / Qoder / CodeArts 三个非标准上游的请求构造、签名与事件解析。

不发真实请求：签名用固定时间戳与固定凭据，再和独立手算的期望值比对；
事件解析直接喂参考实现里出现过的帧形状。
"""
import base64
import hashlib
import hmac
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

NL2 = chr(10) * 2      # SSE 帧结尾，避免源码里写转义

from app import db, security
from app.db import init_db, reset_data
from app.gateway import internal, pool
from app.gateway.upstreams import base as upstreams
from app.gateway.upstreams import codearts as ca
from app.gateway.upstreams import qoder as qd
from app.gateway.upstreams import trae as tr
from app.gateway.upstreams import workbuddy as wb


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    pool._reset()
    yield


def ctx(platform, **over):
    extra = {"device_id": "1234567890123456", "machine_id": "m1"}
    extra.update(over.pop("extra", {}))
    return upstreams.AccountCtx(id=1, alias=platform, platform=platform, extra=extra, **over)


def req(model="doubao-seed-code", **body_over):
    body = {"model": model, "messages": [{"role": "user", "content": "你好"}], **body_over}
    return internal.normalize(body, "openai")


def account(platform, cred):
    return db.insert("accounts", {"platform": platform, "alias": "号", "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(cred)), "channel": "",
                                  "created_at": db.now()})


# ---------------------------------------------------------------- Trae
def test_trae_headers_carry_the_client_fingerprint():
    prepared = tr.TraeUpstream.prepare(ctx("trae", token="jwt-token"), req())
    assert prepared.url == "https://trae-api-cn.mchost.guru/api/agent/v3/llm_utils_chat"
    headers = prepared.headers
    assert headers["x-ide-token"] == "jwt-token"
    assert "authorization" not in {k.lower() for k in headers}          # Trae 用 x-ide-token 承载 JWT
    for name in ("x-app-id", "x-device-id", "x-machine-id", "x-tt-trace-id", "x-request-id", "package-type",
                 "x-ide-version", "request-traffic-type"):
        assert headers.get(name), name
    assert headers["x-app-id"] == tr.APP_ID and headers["package-type"] == tr.PACKAGE_TYPE
    assert headers["referer"].endswith(tr.CHAT_PATH)


def test_trae_body_transforms_content_tool_calls_and_parameters():
    request = internal.normalize({"model": "glm-5.3-flash", "messages": [
        {"role": "user", "content": "查"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "function": {"name": "lookup", "arguments": '{"q":1}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "结果"}],
        "tools": [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]},
        "openai")
    body = tr.TraeUpstream.prepare(ctx("trae", token="jwt", uid="u9"), request).body
    assert body["messages"][0]["content"] == [{"type": "text", "text": "查"}]          # 字符串转数组
    call = body["messages"][1]["tool_calls"][0]
    assert "function" not in call and call["function_call"]["name"] == "lookup"        # function → function_call
    assert isinstance(body["tools"][0]["function"]["parameters"], str)                 # parameters 转字符串
    assert (body["config_name"], body["model_name"]) == ("glm-5.3-flash", "glm-5.3-flash__dev")
    assert body["function"] == "solo_agent" and body["prompt_max_tokens"] == 168000
    assert body["mode"] == "FunctionCall" and body["workspace_id"] == "e04cdd"
    assert body["stream"] is True and body["user_id"] == "u9"


def test_trae_unknown_model_passes_through_with_dev_suffix():
    body = tr.TraeUpstream.prepare(ctx("trae", token="jwt"), req("brand-new-model")).body
    assert body["config_name"] == "brand-new-model" and body["model_name"] == "brand-new-model__dev"
    assert body["function"] == "solo_work_lite"


def test_trae_parser_reads_output_usage_and_error_events():
    parser = tr.TraeParser()
    parser.feed("event:output")
    assert parser.feed('data: {"response":"你好","tool_calls":null}')[0].text == "你好"
    parser.feed("event:token_usage")
    usage = parser.feed('data: {"prompt_tokens":9,"completion_tokens":2,"cache_read_token":1}')
    assert usage[0].usage["input"] == 9 and usage[0].usage["cached"] == 1
    parser.feed("event:done")
    assert parser.feed('data: {"finish_reason":"stop"}')[0].finish == "stop"
    with pytest.raises(upstreams.UpstreamError):
        parser.feed('data: {"code":4001,"message":"model config is empty"}')


def test_trae_error_mapping_separates_model_and_account_problems():
    error = tr.TraeUpstream.error
    assert error(200, {"code": 4001, "msg": "model config is empty"}, "").code == "4001"
    assert error(200, {"code": 4008, "msg": "quota exceeded"}, "").status == 429
    assert error(200, {"code": 1005, "msg": "plan limit"}, "").balance_exhausted is True
    assert error(403, {"code": "11128", "msg": "request illegal"}, "").code == "11128"
    assert error(403, {"code": "11140", "msg": "账号存在异常行为，已被限制使用"}, "").code == "11140"
    assert error(500, {}, "").status == 502


def test_trae_load_requires_device_id():
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account("trae", {"token": "jwt", "uid": "u"}),))
    with pytest.raises(upstreams.UpstreamError) as err:
        tr.TraeUpstream.load(row)
    assert "设备号" in err.value.message


# ---------------------------------------------------------------- Qoder
def test_qoder_alphabets_are_bijective_and_the_body_is_rotated():
    std = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    assert len(qd.CUSTOM_ALPHABET) == 64 and len(set(qd.CUSTOM_ALPHABET)) == 64
    plain = base64.b64encode(b'{"a":"1"}').decode()
    third = len(plain) // 3
    rotated = plain[-third:] + plain[third:len(plain) - third] + plain[:third]
    expected = rotated.translate(str.maketrans(std + "=", qd.CUSTOM_ALPHABET + "$"))
    assert qd.encode_body(b'{"a":"1"}').decode() == expected
    assert set(qd.encode_body(b"anything at all here")).isdisjoint(set(std) - set(qd.CUSTOM_ALPHABET))


def test_qoder_signature_shape_and_headers():
    prepared = qd.QoderUpstream.prepare(ctx("qoder", token="at", uid="u9", nickname="周", extra={"machine_id": "m"}),
                                       req("qwen3.8-flash"))
    auth = prepared.headers["Authorization"]
    assert auth.startswith("Bearer COSY.") and len(auth.split(".")) == 3
    payload, signature = auth[len("Bearer COSY."):].split(".", 1)
    assert len(signature) == 32 and all(c in "0123456789abcdef" for c in signature)
    assert len(base64.b64decode(prepared.headers["Cosy-Key"])) == 128          # 1024 位 RSA 定长输出
    assert prepared.headers["Cosy-Sigpath"] == qd.SIG_PATH
    assert prepared.headers["Cosy-Bodylength"] == str(len(prepared.body_bytes))
    assert prepared.headers["Cosy-Bodyhash"] == hashlib.md5(prepared.body_bytes).hexdigest()
    assert prepared.headers["Cosy-User"] == "u9" and prepared.headers["x-model-key"] == "qwen3.8-flash"
    envelope = json.loads(base64.b64decode(payload))
    assert list(envelope) == ["version", "requestId", "info", "cosyVersion", "ideVersion"]   # 键序参与签名
    assert envelope["cosyVersion"] == qd.COSY_VERSION


def test_qoder_signature_changes_when_the_body_changes():
    context = ctx("qoder", token="at", uid="u9")
    first = qd.QoderUpstream.prepare(context, req("m"))
    second = qd.QoderUpstream.prepare(context, req("other-model"))
    assert first.headers["Authorization"] != second.headers["Authorization"]
    assert first.headers["Cosy-Bodyhash"] != second.headers["Cosy-Bodyhash"]


def test_qoder_parser_unwraps_the_envelope():
    parser = qd.QoderParser()
    inner = json.dumps({"choices": [{"delta": {"content": "hi"}, "finish_reason": None}],
                        "usage": {"credits": 4, "completion_tokens": 2}})
    chunk = parser.feed("data: " + json.dumps({"statusCodeValue": 200, "body": inner}))[0]
    assert chunk.text == "hi" and chunk.usage["credits"] == 4.0 and chunk.usage["output"] == 2
    assert parser.feed('data: {"statusCodeValue":200,"body":"[DONE]"}')[0].done
    assert parser.feed("data: " + json.dumps({"statusCodeValue": 200, "body": None})) == []
    with pytest.raises(upstreams.UpstreamError) as err:
        parser.feed("data: " + json.dumps({"statusCodeValue": 401, "body": "token expired"}))
    assert err.value.status == 401


def test_qoder_load_needs_uid_for_the_signature():
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account("qoder", {"token": "t"}),))
    with pytest.raises(upstreams.UpstreamError) as err:
        qd.QoderUpstream.load(row)
    assert "uid" in err.value.message


# ---------------------------------------------------------------- CodeArts
def test_codearts_signature_matches_a_hand_computed_vector():
    body = b'{"model":"glm-5","stream":true}'
    fixed = "20261213T100000Z"
    out = ca.sign_request("AK", "SK", "POST", ca.CHAT_URL, body,
                          [("user-session-id", "s"), ("x-session-affinity", "a")], sdk_date=fixed)
    names = "content-type;host;user-session-id;x-sdk-date;x-session-affinity"
    canonical_headers = (f"content-type:application/json\nhost:{ca.HOST}\nuser-session-id:s\n"
                         f"x-sdk-date:{fixed}\nx-session-affinity:a\n")
    canonical = "\n".join(["POST", "/api/v2/chat/completions/", "", canonical_headers, names,
                           hashlib.sha256(body).hexdigest()])
    string_to_sign = f"SDK-HMAC-SHA256\n{fixed}\n{hashlib.sha256(canonical.encode()).hexdigest()}"
    expected = hmac.new(b"SK", string_to_sign.encode(), hashlib.sha256).hexdigest()
    assert out["Authorization"] == f"SDK-HMAC-SHA256 Access=AK, SignedHeaders={names}, Signature={expected}"


def test_codearts_oauth_credentials_join_the_signature():
    out = ca.sign_request("AK", "SK", "POST", ca.CHAT_URL, b"{}", [], sdk_date="20260101T000000Z",
                          security_token="ST")
    names = out["Authorization"].split("SignedHeaders=")[1].split(",")[0]
    assert "x-security-token" in names and "x-sdk-content-sha256" in names
    assert out["x-security-token"] == "ST"
    assert out["x-sdk-content-sha256"] == hashlib.sha256(b"{}").hexdigest()


def test_codearts_body_forces_stream_and_clamps_max_tokens(monkeypatch):
    monkeypatch.setitem(ca.MODEL_MAX_TOKENS, "glm-5", 65536)
    body, payload = ca.build_body(req("glm-5", max_tokens=128000))
    assert body["stream"] is True and body["max_tokens"] == 65536
    assert payload.startswith(b'{"model":"glm-5"')
    empty_role = internal.normalize({"model": "glm-5", "messages": [{"content": "hi"}]}, "openai")
    assert ca.build_body(empty_role)[0]["messages"][0]["role"] == "user"      # 空 role 上游直接报错


def test_codearts_prepare_signs_the_session_headers_it_sends():
    prepared = ca.CodeArtsUpstream.prepare(ctx("codearts", token="AK", extra={"ak": "AK", "sk": "SK"}),
                                          req("glm-5"))
    signed = prepared.headers["Authorization"].split("SignedHeaders=")[1].split(",")[0]
    assert "user-session-id" in signed and "x-session-affinity" in signed
    assert prepared.headers["user-session-id"] and prepared.headers["x-session-affinity"]
    assert prepared.body_bytes and prepared.url == "https://snap-access.cn-north-4.myhuaweicloud.com/api/v2/chat/completions"


def test_codearts_concurrency_full_is_a_capacity_signal():
    error = ca.CodeArtsUpstream.error(429, {}, "TM.00001041 并发会话数已达上限")
    assert error.code == "concurrency" and error.retry_after == 20 and error.status == 429
    decision = pool.on_upstream_error("codearts", 7, 429, "concurrency", retry_after=20)
    assert decision["switch"] is True and not decision["disable"]
    assert ca.CodeArtsUpstream.error(404, {}, "InferHub.002002009.404 model is not registered").code \
        == "model_unregistered"
    assert ca.CodeArtsUpstream.error(401, {}, "APIG.0301 wrong signature").code == "401"


def test_codearts_load_needs_ak_and_sk():
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account("codearts", {"token": "AK"}),))
    with pytest.raises(upstreams.UpstreamError) as err:
        ca.CodeArtsUpstream.load(row)
    assert "ak" in err.value.message


def test_all_four_pools_are_registered():
    assert sorted(upstreams.available_pools()) == ["codearts", "qoder", "trae", "workbuddy"]
    assert wb.CHAT_PATH == "/v2/chat/completions" and tr.CHAT_PATH == "/api/agent/v3/llm_utils_chat"
    assert qd.CHAT_PATH.startswith("/algo") and ca.CHAT_URL.endswith("/api/v2/chat/completions")
    for name in upstreams.available_pools():
        upstream = upstreams.get(name)
        for attr in ("load", "prepare", "parser", "error"):
            assert callable(getattr(upstream, attr)), (name, attr)
        assert upstream.label


def test_trae_stream_flows_through_the_gateway(monkeypatch):
    """Trae 池跑一次完整转发：确认它的解析器接得上网关的出口渲染。"""
    import httpx

    account_id = account("trae", {"token": "jwt", "device_id": "1234567890123456", "uid": "u"})

    class Stream(httpx.AsyncByteStream):
        def __init__(self, *chunks):
            self.chunks = chunks

        async def __aiter__(self):
            for chunk in self.chunks:
                yield chunk

    async def handler(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Stream(
            b"event:output\n", b'data: {"response":"\xe4\xbd\xa0\xe5\xa5\xbd"}\n\n',
            b"event:done\n", b'data: {"finish_reason":"stop"}\n\n'))

    monkeypatch.setattr("app.gateway.server.make_client",
                        lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw))
    from starlette.testclient import TestClient
    from app.gateway import config as gw
    from app.main import app
    gw.update({"gateway_enabled": True})
    with TestClient(app) as client:
        out = client.post("/gateway/v1/chat/completions",
                          json={"model": "trae/doubao-seed-code", "messages": [{"role": "user", "content": "hi"}]})
    assert out.status_code == 200, out.text
    assert out.json()["choices"][0]["message"]["content"] == "你好"
    assert db.one("SELECT pool FROM gateway_usage")["pool"] == "trae"

def test_qoder_stream_flows_through_the_gateway(monkeypatch):
    """Qoder 池：外层 {statusCodeValue, body} 信封要能在网关里被解开，发出去的是编码体。"""
    import httpx
    from starlette.testclient import TestClient
    from app.gateway import config as gw
    from app.main import app
    account("qoder", {"token": "at", "uid": "u9", "machine_id": "m"})

    class Stream(httpx.AsyncByteStream):
        def __init__(self, *chunks):
            self.chunks = chunks

        async def __aiter__(self):
            for chunk in self.chunks:
                yield chunk

    seen = {}
    inner = json.dumps({"choices": [{"delta": {"content": "Qoder 答"}, "finish_reason": "stop"}],
                        "usage": {"credits": 2, "completion_tokens": 3}})

    async def handler(request):
        seen["auth"] = request.headers.get("authorization", "")
        seen["body"] = request.content
        frame = "data: " + json.dumps({"statusCodeValue": 200, "body": inner}) + NL2
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              stream=Stream(frame.encode(), ("data: [DONE]" + NL2).encode()))

    monkeypatch.setattr("app.gateway.server.make_client",
                        lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw))
    gw.update({"gateway_enabled": True})
    with TestClient(app) as client:
        out = client.post("/gateway/v1/chat/completions",
                          json={"model": "qoder/qwen3.8-flash", "messages": [{"role": "user", "content": "hi"}]})
    assert out.status_code == 200, out.text
    assert out.json()["choices"][0]["message"]["content"] == "Qoder 答"
    assert seen["auth"].startswith("Bearer COSY.")
    assert set(seen["body"].decode()) <= set(qd.CUSTOM_ALPHABET + "$")     # 发出去的是编码体
    row = db.one("SELECT pool, credits FROM gateway_usage")
    assert row["pool"] == "qoder" and row["credits"] == 2.0
