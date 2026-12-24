"""P8 网关测试：请求归一、三种出口、WorkBuddy 上游改写、Key 与配额、选号与冷却熔断、转发链路。

转发链路用假的 httpx 客户端（不联网、不消耗任何账号额度）：把上游返回的 SSE 行原样喂进来，
验证换号、冷却、熔断、整池冷却、空内容、首字后断流这些行为。
"""
import asyncio
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.gateway import internal, keys, pool, usage
from app.gateway import config as gw
from app.gateway import server as gw_server
import base64
import hashlib

from app.gateway.upstreams import base as upstreams
from app.gateway.upstreams import base as upstreams_base
from app.gateway.upstreams import workbuddy as wb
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


def account(platform="workbuddy", cred=None, status="active", alias="号", channel=""):
    """建一个账号；cred 传 None 用默认凭据，传 {} 表示"没有凭据"。"""
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": status,
                                  "credential_ref": security.encrypt(json.dumps(WB_CRED if cred is None else cred)),
                                  "channel": channel, "created_at": db.now()})


WB_CRED = {"accessToken": "at-1", "refreshToken": "rt-1", "uid": "u-10002000", "domain": "www.codebuddy.cn",
           "expiresAt": time.time() + 3600}


def enable(**over):
    gw.update({"gateway_enabled": True, **over})


# ---------------------------------------------------------------- 入口归一
def test_openai_entry_normalizes_roles_and_tools():
    req = internal.normalize({"model": "workbuddy/wb-pro", "messages": [
        {"role": "developer", "content": "保持简洁"},
        {"role": "user", "content": [{"type": "text", "text": "你好"}]},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "lookup", "arguments": '{"q":1}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "结果"}],
        "tools": [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}],
        "stream": True, "temperature": 0.3, "max_tokens": 128}, "openai")
    assert (req.model, req.pool) == ("wb-pro", "workbuddy")
    assert req.messages[0].role == "system" and req.messages[0].content == "保持简洁"
    assert req.messages[1].content == "你好"
    assert req.messages[2].tool_calls[0]["name"] == "lookup"
    assert req.messages[3].role == "tool" and req.messages[3].tool_call_id == "c1"
    assert req.tools[0].name == "lookup" and req.stream and req.temperature == 0.3 and req.max_tokens == 128


def test_anthropic_and_codex_entries_reach_the_same_internal_shape():
    anth = internal.normalize({"model": "claude-sonnet", "system": "你是助手",
                               "messages": [{"role": "user", "content": [{"type": "text", "text": "查一下"}]},
                                            {"role": "assistant", "content": [
                                                {"type": "tool_use", "id": "t1", "name": "search",
                                                 "input": {"q": "x"}}]},
                                            {"role": "user", "content": [
                                                {"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}],
                               "tools": [{"name": "search", "input_schema": {"type": "object"}}],
                               "max_tokens": 64}, "anthropic")
    assert anth.messages[0].role == "system" and anth.messages[0].content == "你是助手"
    assert anth.messages[2].tool_calls[0]["name"] == "search"
    assert json.loads(anth.messages[2].tool_calls[0]["arguments"]) == {"q": "x"}
    assert anth.messages[3].role == "tool" and anth.messages[3].content == "ok"
    assert anth.tools[0].name == "search" and anth.tools[0].parameters == {"type": "object"}
    assert anth.max_tokens == 64

    codex = internal.normalize({"model": "gpt-5", "instructions": "简洁",
                                "input": [{"role": "user", "content": [{"type": "input_text", "text": "hi"}]},
                                          {"type": "function_call", "call_id": "call_9", "name": "f",
                                           "arguments": "{}"},
                                          {"type": "function_call_output", "call_id": "call_9", "output": "done"}],
                                "max_output_tokens": 99}, "codex")
    assert [m.role for m in codex.messages] == ["system", "user", "assistant", "tool"]
    assert codex.messages[3].tool_call_id == "call_9" and codex.messages[3].content == "done"
    assert codex.max_tokens == 99


def test_bad_requests_are_rejected_before_any_upstream_call():
    for body in ({}, {"model": "x"}, {"model": "x", "messages": []},
                 {"model": "x", "messages": [{"role": "assistant", "content": "只有助手"}]}):
        with pytest.raises(internal.BadRequest):
            internal.normalize(body, "openai")
    with pytest.raises(internal.BadRequest):
        internal.normalize({"model": "x", "messages": [{"role": "user", "content": "hi"}]}, "gemini")


def test_session_key_prefers_caller_id_then_hashes_first_user_message():
    body = {"model": "x", "messages": [{"role": "user", "content": "同一句话"}]}
    first = internal.normalize(body, "openai").session_key
    second = internal.normalize(dict(body, user="acct-7"), "openai").session_key
    assert first and first != second and second == "acct-7"
    assert internal.normalize(body, "openai").session_key == first        # 同样内容 → 同样键


# ---------------------------------------------------------------- 聚合与出口
def test_reasoning_only_stream_is_not_an_empty_response():
    """只出思考、正文为空的模型（混元 hy4 那类）：要正常返回并把思考链交给调用方，不能记成空响应失败。"""
    import httpx
    from app.gateway import config as gw

    class Stream(httpx.AsyncByteStream):
        def __init__(self, *chunks):
            self.chunks = chunks

        async def __aiter__(self):
            for chunk in self.chunks:
                yield chunk

    def frame(payload):
        return ("data: " + json.dumps(payload, ensure_ascii=False) + chr(10) * 2).encode()

    account()
    frames = (
        frame({"choices": [{"delta": {"content": "", "reasoning_content": "思考"}}]}),
        frame({"choices": [{"delta": {"content": "答复"}, "finish_reason": "stop"}],
               "usage": {"prompt_tokens": 5, "completion_tokens": 7, "credit": 0.03}}),
        ("data: [DONE]" + chr(10) * 2).encode(),
    )

    async def handler(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Stream(*frames))

    patch = pytest.MonkeyPatch()
    patch.setattr(gw_server, "make_client",
                  lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw))
    enable()
    with TestClient(app) as api:
        out = api.post("/gateway/v1/chat/completions", json=body(stream=False))
        with api.stream("POST", "/gateway/v1/chat/completions", json=body(stream=True)) as resp:
            streamed = "".join(resp.iter_text())
    message = out.json()["choices"][0]["message"]
    assert message["content"] == "答复" and message["reasoning_content"] == "思考"
    assert out.json()["usage"]["total_tokens"] == 12
    assert "reasoning_content" in streamed and "data: [DONE]" in streamed
    rows = db.all("SELECT status, credits FROM gateway_usage ORDER BY id")
    assert [r["status"] for r in rows] == ["ok", "ok"]          # 两条都不该被判成空响应
    assert rows[1]["credits"] == 0.03                           # credit（单数）也要读到
    patch.undo()


def test_accumulator_merges_text_tool_and_usage():
    acc = internal.Accumulator()
    acc.add(internal.Chunk(text="你"))
    acc.add(internal.Chunk(text="好"))
    acc.add(internal.Chunk(tool={"index": 0, "id": "c1", "name": "search", "arguments_delta": '{"q":'}))
    acc.add(internal.Chunk(tool={"index": 0, "arguments_delta": '"x"}'}))
    acc.add(internal.Chunk(usage={"input": 10, "output": 4}))
    acc.add(internal.Chunk(finish="tool_calls"))
    assert acc.content == "你好"
    assert acc.tool_calls == [{"id": "c1", "name": "search", "arguments": '{"q":"x"}', "index": 0}]
    assert acc.finish_reason == "tool_calls" and acc.usage["input"] == 10


def test_openai_anthropic_codex_completions_have_their_own_shapes():
    req = internal.normalize({"model": "m", "messages": [{"role": "user", "content": "hi"}]}, "openai")
    acc = internal.Accumulator()
    acc.add(internal.Chunk(text="答案"))
    acc.add(internal.Chunk(tool={"index": 0, "id": "c1", "name": "f", "arguments_delta": "{}"}))
    acc.add(internal.Chunk(usage={"input": 3, "output": 5}))
    openai = internal.openai_completion(req, acc, "m")
    assert openai["object"] == "chat.completion" and openai["usage"]["total_tokens"] == 8
    assert openai["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "f"
    anth = internal.anthropic_message("m", acc, acc.usage)
    assert anth["type"] == "message" and anth["stop_reason"] == "tool_use"      # Anthropic 的口径
    assert [b["type"] for b in anth["content"]] == ["text", "tool_use"]
    assert anth["usage"] == {"input_tokens": 3, "output_tokens": 5}
    codex = internal.codex_response("m", acc, acc.usage, "resp_1")
    assert codex["status"] == "completed" and [i["type"] for i in codex["output"]] == ["message", "function_call"]
    assert codex["output"][1]["call_id"] == "c1"


def test_sse_frames_are_well_formed():
    frames = [internal.openai_chunk("m", {"content": "x"}), internal.openai_final("m", "stop", None, 1),
              internal.anthropic_text("m", "x"), internal.anthropic_stop(internal.Accumulator(), {}),
              internal.codex_text_delta("r", 0, "x"), internal.codex_completed("m", internal.Accumulator(), {}, "r")]
    for frame in frames:
        assert frame.endswith("\n\n") and frame.splitlines()[0].startswith(("data:", "event:"))
    assert "data: [DONE]" in frames[1]
    assert internal.sse_comment("keep-alive").startswith(":")
    assert internal.sse_data_of("data: [DONE]") == "[DONE]"
    assert internal.sse_data_of("event: message_start") is None
    assert internal.sse_data_of(": keep-alive") is None


# ---------------------------------------------------------------- WorkBuddy 上游
def test_workbuddy_body_forces_stream_and_leading_system():
    req = internal.normalize({"model": "wb", "stream": False, "messages": [{"role": "user", "content": "hi"}]},
                             "openai")
    body = wb.build_body(req, "u-10002000", "conv-1")
    assert body["stream"] is True and body["messages"][0]["role"] == "system"
    assert body["messages"][0]["content"] == "你是一个得力助手"
    assert body["conversation_id"] == "conv-1"
    assert body["prompt_cache_key"].startswith("wb-u-10002")          # 键按账号隔离
    assert body["prompt_cache_key"] != wb.build_body(req, "other-uid", "conv-1")["prompt_cache_key"]


def test_workbuddy_body_merges_roles_but_keeps_tool_messages():
    req = internal.normalize({"model": "wb", "messages": [
        {"role": "user", "content": "一"}, {"role": "user", "content": "二"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": "f", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "A"}, {"role": "tool", "tool_call_id": "c2", "content": "B"}]},
        "openai")
    body = wb.build_body(req, "u", "c")
    roles = [m["role"] for m in body["messages"][1:]]
    assert roles == ["user", "assistant", "tool", "tool"]
    assert body["messages"][1]["content"] == "一\n二"
    assert [m["tool_call_id"] for m in body["messages"][3:]] == ["c1", "c2"]      # 合并会丢 id，所以 tool 不参与


def test_workbuddy_tool_choice_object_becomes_a_string():
    assert wb.normalize_tool_choice({"type": "function", "function": {"name": "search"}}) == "search"
    assert wb.normalize_tool_choice({"type": "any"}) == "required"
    assert wb.normalize_tool_choice({"type": "none"}) == "none"
    assert wb.normalize_tool_choice("auto") == "auto"


def test_workbuddy_headers_carry_the_three_conversation_and_no_refresh_token():
    ctx = upstreams.AccountCtx(id=1, alias="a", platform="workbuddy", token="at", uid="u1", domain="", enterprise_id="")
    headers = wb.build_headers(ctx, "https://copilot.tencent.com", "conv-9")
    for name in ("origin", "referer", "X-Conversation-ID", "X-Conversation-Request-ID", "X-Conversation-Message-ID",
                 "X-Product", "Authorization", "user-agent", "X-Request-ID"):
        assert name in headers, name
    assert headers["X-Conversation-ID"] == "conv-9"
    assert headers["X-Conversation-Request-ID"] != headers["X-Conversation-Message-ID"]
    assert headers["referer"] == "https://copilot.tencent.com/v2/chat/completions"
    assert headers["Authorization"] == "Bearer at"
    # 缺省的三个身份头改成 X-No-* 占位，值给 "1"
    assert headers["X-No-Enterprise-Id"] == "1" and headers["X-No-Department-Info"] == "1" and headers["X-User-Id"] == "u1"
    assert not any(name.lower() == "x-refresh-token" for name in headers)


def test_workbuddy_international_host_is_used_for_intl_accounts():
    ctx = upstreams.AccountCtx(id=1, alias="a", platform="workbuddy", token="t", domain="workbuddy.ai", intl=True)
    req = internal.normalize({"model": "m", "messages": [{"role": "user", "content": "hi"}]}, "openai")
    prepared = wb.WorkBuddyUpstream.prepare(ctx, req)
    assert prepared.url == "https://www.workbuddy.ai/v2/chat/completions"
    assert prepared.headers["origin"] == "https://www.workbuddy.ai"


def test_workbuddy_load_requires_a_token():
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account(cred={"uid": "u"}),))
    with pytest.raises(upstreams.UpstreamError) as err:
        wb.WorkBuddyUpstream.load(row)
    assert err.value.code == "no_credential"


def test_workbuddy_error_mapping_covers_the_documented_codes():
    error = wb.WorkBuddyUpstream.error
    assert error(403, {"code": "11128", "msg": "request illegal"}, "").code == "11128"
    assert error(429, {}, "", retry_after=37).retry_after == 37
    assert error(401, {"code": 12153}, "").code == "12153"
    assert error(403, {"code": 11140}, "").code == "11140"
    assert error(400, {"code": 11101, "msg": "stream required"}, "").code == "11101"
    assert error(503, {}, "").status == 502 and error(503, {}, "").upstream_status == 503
    assert error(200, {"code": 0}, "") is None


def test_openai_delta_chunk_parses_text_tools_usage_and_errors():
    assert upstreams.openai_delta_chunk("data: [DONE]").done
    assert upstreams.openai_delta_chunk("event: ping") is None
    chunk = upstreams.openai_delta_chunk(
        'data: {"choices":[{"delta":{"content":"你"}}],"usage":{"prompt_tokens":2}}')
    assert chunk.text == "你" and chunk.usage["input"] == 2
    tool = upstreams.openai_delta_chunk(
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1","function":{"name":"f","arguments":"{}"}}]},'
        '"finish_reason":"tool_calls"}]}')
    assert tool.tool["name"] == "f" and tool.finish == "tool_calls"
    with pytest.raises(upstreams.UpstreamError):
        upstreams.openai_delta_chunk('data: {"code":11128,"msg":"request illegal"}')


# ---------------------------------------------------------------- Key 与配额
def test_key_lifecycle_and_quota():
    key_id, secret = keys.generate("开发机", "sub", daily_limit=2, allow_accounts=[7])
    assert secret.startswith(keys.PREFIX)
    listed = keys.get(key_id)
    assert listed["hint"].endswith(secret[-4:]) and secret not in json.dumps(listed)
    assert keys.verify(secret)["id"] == key_id
    assert keys.verify(f"Bearer {secret}")["id"] == key_id
    with pytest.raises(keys.KeyAuthError) as err:
        keys.verify("aic-gw-nope")
    assert err.value.status == 401
    assert keys.allows_account(keys.get(key_id) and db.one("SELECT * FROM gateway_keys WHERE id = ?", (key_id,)), 7)
    assert not keys.allows_account(db.one("SELECT * FROM gateway_keys WHERE id = ?", (key_id,)), 8)
    master_id, master = keys.generate("主", "master")
    assert keys.allows_account(db.one("SELECT * FROM gateway_keys WHERE id = ?", (master_id,)), 99)
    for _ in range(2):
        usage.record("workbuddy", "m", 1, key_id, "openai", False, "ok")
    with pytest.raises(keys.KeyAuthError) as err:
        keys.verify(secret)
    assert err.value.status == 429
    keys.update(key_id, {"enabled": False})
    with pytest.raises(keys.KeyAuthError) as err:
        keys.verify(secret)
    assert err.value.status == 403
    keys.delete(key_id)
    assert db.scalar("SELECT COUNT(*) FROM gateway_usage WHERE key_id IS NULL") == 2      # 用量保留


# ---------------------------------------------------------------- 选号与处置
CA_CRED = {"ak": "AK_CA_1", "sk": "SK_CA_1", "uid": "ca-u-1"}


def test_codearts_pool_accepts_ak_sk_credentials_as_candidates():
    """CodeArts 凭据是 ak/sk 不是 token：候选筛选不能把它当成没凭据（真实 6 个账号曾因此整池为空）。"""
    good = account(platform="codearts", alias="AK/SK 可用", cred=CA_CRED)
    no_sk = account(platform="codearts", alias="缺 sk", cred={"ak": "AK_ONLY"})
    enable()
    ids = [item["id"] for item in pool.candidates("codearts")]
    assert good in ids and no_sk not in ids
    assert pool.pick("codearts")["id"] == good


def test_candidates_filter_on_status_balance_cooldown_and_concurrency():
    good = account(alias="可用")
    disabled = account(alias="停用", status="disabled")
    poor = account(alias="快没了", cred={**WB_CRED, "accessToken": "at-2"})
    db.insert("point_ledgers", {"account_id": poor, "ts": db.now(), "change": 10, "balance_after": 10,
                                "reason": "signin", "ref_id": "x", "note": ""})
    gw.update({"gateway_keep_balance": 50})
    picked = [item["id"] for item in pool.candidates("workbuddy")]
    assert good in picked and disabled not in picked and poor not in picked
    db.insert("point_ledgers", {"account_id": good, "ts": db.now(), "change": 900, "balance_after": 900,
                                "reason": "signin", "ref_id": "y", "note": ""})
    assert good in [item["id"] for item in pool.candidates("workbuddy")]
    pool.on_upstream_error("workbuddy", good, 429, "429", retry_after=600)
    assert good not in [item["id"] for item in pool.candidates("workbuddy")]
    assert pool.pick("workbuddy") is None


def test_selection_strategies_order_accounts_differently():
    a = account(alias="A", cred={**WB_CRED, "accessToken": "at-a", "expiresAt": time.time() + 86400})
    b = account(alias="B", cred={**WB_CRED, "accessToken": "at-b", "expiresAt": time.time() + 3600})
    for account_id, balance in ((a, 900), (b, 100)):      # a 余额多但到期晚
        db.insert("point_ledgers", {"account_id": account_id, "ts": db.now(), "change": balance,
                                    "balance_after": balance, "reason": "signin", "ref_id": f"r{account_id}",
                                    "note": ""})
    gw.update({"gateway_keep_balance": 0, "gateway_strategy": "expire"})
    assert [item["id"] for item in pool.candidates("workbuddy")] == [b, a]          # 先用水位接近的
    gw.update({"gateway_strategy": "balance"})
    assert [item["id"] for item in pool.candidates("workbuddy")] == [a, b]          # 余额多的在前
    # 新策略也能设：候选上带质量画像（weight / ok_rate / avg_ms）
    gw.update({"gateway_strategy": "weighted"})
    items = pool.candidates("workbuddy")
    assert [item["id"] for item in items] == [b, a]
    assert all("weight" in item and item["ok_rate"] == 1.0 for item in items)      # 没历史数据：成功率按 1.0
    gw.update({"gateway_strategy": "p2c"})
    assert {item["id"] for item in pool.candidates("workbuddy")} == {a, b}


def test_weighted_and_p2c_selection_follow_quality_profile():
    """加权随机：余额 × 成功率；P2C：抽两个比成功率与延迟。用固定随机种子使结果可复现。"""
    a = account(alias="A", cred={**WB_CRED, "accessToken": "at-a"})
    b = account(alias="B", cred={**WB_CRED, "accessToken": "at-b"})
    for account_id, balance in ((a, 100), (b, 900)):
        db.insert("point_ledgers", {"account_id": account_id, "ts": db.now(), "change": balance,
                                    "balance_after": balance, "reason": "signin", "ref_id": f"q{account_id}",
                                    "note": ""})
    # a 历史很差（成功 1/3、慢），b 历史很好（成功 3/3、快）
    for ok, ms in ((True, 5000), (False, 100), (False, 100)):
        usage.record("workbuddy", "m", a, None, "openai", False, "ok" if ok else "failed", ms=ms)
    for ms in (300, 400, 350):
        usage.record("workbuddy", "m", b, None, "openai", False, "ok", ms=ms)
    gw.update({"gateway_keep_balance": 0, "gateway_strategy": "weighted"})
    items = {item["id"]: item for item in pool.candidates("workbuddy")}
    assert items[a]["ok_rate"] == round(1 / 3, 4) and items[b]["ok_rate"] == 1.0
    assert items[b]["weight"] > items[a]["weight"]
    pool._rand.seed(7)
    counts = {a: 0, b: 0}
    for _ in range(200):
        counts[pool.pick("workbuddy")["id"]] += 1
    assert counts[b] > counts[a] * 2                      # 余额多、成功率高的明显被抽中更多
    # P2C：只有两个候选时每次都是 a 与 b 比，成功率高的 b 恒定胜出
    gw.update({"gateway_strategy": "p2c"})
    assert {pool.pick("workbuddy")["id"] for _ in range(20)} == {b}
    # 三个候选时 P2C 不再总选同一个：新增的 c 质量与 a 相当
    c = account(alias="C", cred={**WB_CRED, "accessToken": "at-c"})
    for account_id, balance in ((c, 100),):
        db.insert("point_ledgers", {"account_id": account_id, "ts": db.now(), "change": balance,
                                    "balance_after": balance, "reason": "signin", "ref_id": f"q{account_id}",
                                    "note": ""})
    pool._rand.seed(3)
    winners = {pool.pick("workbuddy")["id"] for _ in range(60)}
    assert b in winners and len(winners) > 1


def test_usage_percentiles_and_account_quality():
    for ms in (100, 200, 300, 400, 5000):
        usage.record("workbuddy", "m", 7, None, "openai", False, "ok", ms=ms, ttft_ms=ms // 5)
    usage.record("workbuddy", "m", 7, None, "openai", False, "failed", "429", ms=9999)
    t = usage.totals(7)
    assert t["calls"] == 6 and t["p50_ms"] == 300 and t["p95_ms"] == 5000
    assert t["p50_ttft_ms"] == 60 and t["p95_ttft_ms"] == 1000
    by = usage.by(7, "pool")[0]
    assert by["p50_ms"] == 300 and by["p95_ms"] == 5000
    quality = usage.account_quality(7, "workbuddy")
    assert quality[7]["calls"] == 6 and quality[7]["ok"] == 5 and quality[7]["failed"] == 1
    assert 0.8 < quality[7]["ok_rate"] < 0.9


def test_sticky_session_pins_for_a_while_then_expires():
    account_id = account()
    first = pool.pick("workbuddy", model="m", session_key="s-1")
    assert first["id"] == account_id
    pool.on_upstream_error("workbuddy", account_id, 429, "429", retry_after=600)
    assert pool.pick("workbuddy", model="m", session_key="s-1") is None             # 冷却后粘连不再命中
    pool._load()["accounts"].clear()
    pool._save()
    state = pool._load()["sticky"]["s-1"]
    state["until"] = time.time() - 1
    pool._save()
    assert pool._usable(state, "workbuddy", None) is False


def test_concurrency_limit_blocks_the_second_request():
    account_id = account()
    assert pool.acquire(account_id) is True
    assert pool.acquire(account_id) is False          # 默认单账号并发 1
    pool.release(account_id)
    assert pool.acquire(account_id) is True
    pool.release(account_id)


def test_error_table_matches_the_plan():
    account_id = account()
    other = account(alias="另一个", cred={**WB_CRED, "accessToken": "at-9"})
    out = pool.on_upstream_error("workbuddy", account_id, 429, "429", retry_after=180)
    assert out["switch"] and out["cooldown"] == 180
    out = pool.on_upstream_error("workbuddy", account_id, 403, "11140")
    assert out["disable"] and out["alert"] == "restricted"
    out = pool.on_upstream_error("workbuddy", other, 401, "12153")
    assert out["switch"] and out["alert"] == "no_session"
    out = pool.on_upstream_error("workbuddy", other, 599, "empty")
    assert out["switch"] is True and out["alert"] == "gateway_empty"    # 空内容：冷却这个账号、换下一个
    out = pool.on_upstream_error("workbuddy", other, 500, "500")
    assert out["switch"] is True


def test_five_xx_breaker_doubles_and_caps():
    account_id = account()
    for _ in range(2):
        pool.on_upstream_error("workbuddy", account_id, 500, "500")
    ready, wait = pool.account_ready(account_id)
    assert ready is False and wait <= 60                                # 前两次只按 5xx 冷却 60 秒，还没熔断
    decision = pool.on_upstream_error("workbuddy", account_id, 500, "500")
    assert decision["cooldown"] == 30 * 60
    pool.on_upstream_error("workbuddy", account_id, 401, "12153")       # 清掉失败计数
    pool._load()["accounts"][str(account_id)] = {"until": 0, "errors": 2, "trips": 4}
    decision = pool.on_upstream_error("workbuddy", account_id, 500, "500")
    assert decision["cooldown"] == 6 * 3600                             # 翻倍封顶 6 小时
    pool.note_success(account_id, "workbuddy")
    assert pool.account_ready(account_id) == (True, 0.0)


def test_11128_blocks_the_whole_pool_for_ten_minutes():
    account_id = account()
    assert pool.pool_ready("workbuddy")[0] is True
    decision = pool.on_upstream_error("workbuddy", account_id, 403, "11128", 0, "request illegal")
    assert decision["switch"] is False and decision["alert"] == "gateway_blocked"
    ready, wait = pool.pool_ready("workbuddy")
    assert ready is False and 590 < wait <= 600
    assert pool.pick("workbuddy") is None                               # 整池冷却时不再选号


def test_balance_exhaustion_cooldown_until_next_morning():
    account_id = account()
    decision = pool.on_upstream_error("workbuddy", account_id, 402, "balance", balance_exhausted=True)
    assert decision["switch"] and 60 <= decision["cooldown"] <= 24 * 3600


def test_cooldowns_survive_a_restart():
    account_id = account()
    pool.on_upstream_error("workbuddy", account_id, 429, "429", retry_after=3600)
    pool._reset()
    assert pool.account_ready(account_id)[0] is False                   # 状态在库里，重启不丢


def test_gateway_settings_validation():
    with pytest.raises(ValueError, match="不认识"):
        gw.update({"nope": 1})
    with pytest.raises(ValueError, match="gateway_strategy"):
        gw.update({"gateway_strategy": "random"})
    with pytest.raises(ValueError, match="范围|之间"):
        gw.update({"gateway_keep_balance": -1})
    with pytest.raises(ValueError, match="不能为空"):
        gw.update({"gateway_pool_order": []})
    for bad in ("false", "0", 0, 1, None, [], {}):              # 只认布尔：字符串 / 数字不能静默当成「开」
        with pytest.raises(ValueError, match="布尔"):
            gw.update({"gateway_enabled": bad})
    assert gw.get("gateway_enabled") is False
    saved = gw.update({"gateway_enabled": True, "gateway_strategy": "balance", "gateway_keep_balance": 300})
    assert saved["gateway_enabled"] is True and saved["gateway_keep_balance"] == 300
    assert gw.update({"gateway_enabled": False})["gateway_enabled"] is False
    assert gw.update({"gateway_model_routes": {"gpt-5": "workbuddy"}})["gateway_model_routes"] == {"gpt-5": "workbuddy"}


# ---------------------------------------------------------------- 转发链路
class FakeStream:
    """假上游响应：按预设的行序列回放，可选在中途抛错模拟断流。"""

    def __init__(self, lines, status=200, headers=None, boom_after=None):
        self.lines, self.status_code, self.headers = lines, status, headers or {}
        self.boom_after = boom_after

    async def aiter_lines(self):
        for index, line in enumerate(self.lines):
            if self.boom_after is not None and index == self.boom_after:
                raise httpx_error()
            yield line
        if self.boom_after is not None and self.boom_after >= len(self.lines):
            raise httpx_error()

    async def aread(self):
        return b'{"code":11128,"msg":"request illegal"}' if self.status_code == 403 else b'{"error":"boom"}'


def httpx_error():
    import httpx
    return httpx.RemoteProtocolError("连接被对端关闭")


class FakeClient:
    """替身 httpx.AsyncClient：按队列返回预设响应，记录发出去的请求。"""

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


def prepare_spy(monkeypatch):
    """记录真正发出去的 URL / 头 / 请求体，供断言用。"""
    original = wb.WorkBuddyUpstream.prepare

    def spy(ctx, req):
        return original(ctx, req)

    monkeypatch.setattr(wb.WorkBuddyUpstream, "prepare", staticmethod(spy))
    return spy


def sse(text_chunks, finish="stop", usage_payload=None):
    lines = []
    for text in text_chunks:
        lines.append('data: ' + json.dumps({"choices": [{"delta": {"content": text}, "finish_reason": None}]},
                                           ensure_ascii=False))
    if usage_payload:
        lines.append("data: " + json.dumps({"choices": [], "usage": usage_payload}))
    lines.append('data: ' + json.dumps({"choices": [{"delta": {}, "finish_reason": finish}]}))
    lines.append("data: [DONE]")
    return lines


def body(text="你好", **over):
    return {"model": "wb", "messages": [{"role": "user", "content": text}], **over}


@pytest.fixture()
def gateway_on(monkeypatch, client):
    enable()
    FakeClient.calls, FakeClient.responses = [], []
    prepare_spy(monkeypatch)
    monkeypatch.setattr(gw_server.httpx, "AsyncClient", FakeClient)
    return client


def test_gateway_is_off_by_default_and_answers_404(client):
    FakeClient.responses = [FakeStream(sse(["x"]))]
    out = client.post("/gateway/v1/chat/completions", json=body())
    assert out.status_code == 404 and out.json()["error"]["code"] == "gateway_disabled"


def test_non_stream_round_trip_returns_an_openai_completion(gateway_on):
    account_id = account()
    FakeClient.responses = [FakeStream(sse(["你", "好"], usage_payload={"prompt_tokens": 7, "completion_tokens": 3}))]
    out = gateway_on.post("/gateway/v1/chat/completions", json=body())
    assert out.status_code == 200
    data = out.json()
    assert data["choices"][0]["message"] == {"role": "assistant", "content": "你好"}
    assert data["usage"] == {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}
    row = db.one("SELECT * FROM gateway_usage ORDER BY id DESC LIMIT 1")
    assert row["status"] == "ok" and row["account_id"] == account_id and row["input_tokens"] == 7
    assert row["stream"] == 0 and row["pool"] == "workbuddy"


def test_request_trace_is_returned_and_recorded(gateway_on):
    """P0-1：响应头 X-AIC-Trace 与用量行 trace_id 一致，失败诊断按它串起同一请求的多次尝试。"""
    account()
    FakeClient.responses = [FakeStream(sse(["你", "好"], usage_payload={"prompt_tokens": 3, "completion_tokens": 2}))]
    out = gateway_on.post("/gateway/v1/chat/completions", json=body())
    assert out.status_code == 200
    trace = out.headers.get("X-AIC-Trace")
    assert trace and len(trace) == 8
    row = db.one("SELECT trace_id FROM gateway_usage ORDER BY id DESC LIMIT 1")
    assert row["trace_id"] == trace


def test_gateway_uses_the_accounts_bound_proxy(gateway_on, monkeypatch):
    proxy_id = db.insert("proxies", {
        "label": "出口", "url_ref": security.encrypt("http://user:pw@127.0.0.1:8888"),
        "enabled": 1, "last_error": "", "created_at": db.now()})
    account_id = account()
    db.update("accounts", account_id, {"proxy_id": proxy_id})
    FakeClient.responses = [FakeStream(sse(["答"]))]
    seen = []
    original = gw_server.make_client
    monkeypatch.setattr(gw_server, "make_client",
                        lambda **kwargs: (seen.append(kwargs) or original(**kwargs)))
    out = gateway_on.post("/gateway/v1/chat/completions", json=body(stream=False))
    assert out.status_code == 200 and out.json()["choices"][0]["message"]["content"] == "答"
    assert seen and seen[0]["proxy"] == "http://user:pw@127.0.0.1:8888"


def test_stream_round_trip_emits_sse_and_records_usage(gateway_on):
    account()
    FakeClient.responses = [FakeStream(sse(["第一段", "第二段"], usage_payload={"completion_tokens": 5}))]
    with gateway_on.stream("POST", "/gateway/v1/chat/completions", json=body(stream=True)) as resp:
        assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/event-stream")
        text = "".join(chunk for chunk in resp.iter_text())
    assert "第一段" in text and "第二段" in text and "data: [DONE]" in text
    row = db.one("SELECT * FROM gateway_usage ORDER BY id DESC LIMIT 1")
    assert row["status"] == "ok" and row["stream"] == 1 and row["output_tokens"] == 5


def test_stream_success_keeps_cooldown_for_other_models(gateway_on):
    account_id = account()
    pool.on_upstream_error("workbuddy", account_id, 429, model="wb-other")
    FakeClient.responses = [FakeStream(sse(["ok"]))]
    with gateway_on.stream("POST", "/gateway/v1/chat/completions", json=body(stream=True)) as resp:
        assert resp.status_code == 200
        assert "ok" in "".join(resp.iter_text())
    assert pool.model_ready(account_id, "wb")[0] is True
    assert pool.model_ready(account_id, "wb-other")[0] is False


# ---------------------------------------------------------------- F48 工具调用还原
TOOLS = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]
TOOL_TEXT = '<tool_call>{"name": "lookup", "arguments": {"q": "天气"}}</tool_call>'


def test_tool_call_written_as_text_is_restored_in_non_stream(gateway_on):
    account()
    FakeClient.responses = [FakeStream(sse(["我查一下。", TOOL_TEXT]))]
    data = gateway_on.post("/gateway/v1/chat/completions", json=body(tools=TOOLS)).json()
    choice = data["choices"][0]
    assert choice["message"]["content"] == "我查一下。"
    assert choice["finish_reason"] == "tool_calls"
    call = choice["message"]["tool_calls"][0]
    assert call["type"] == "function" and call["function"]["name"] == "lookup"
    assert json.loads(call["function"]["arguments"]) == {"q": "天气"}
    assert call["id"].startswith("call_")


def test_tool_text_stays_plain_text_when_the_request_declared_no_tools(gateway_on):
    account()
    FakeClient.responses = [FakeStream(sse([TOOL_TEXT]))]
    choice = gateway_on.post("/gateway/v1/chat/completions", json=body()).json()["choices"][0]
    assert choice["message"]["content"] == TOOL_TEXT and "tool_calls" not in choice["message"]
    assert choice["finish_reason"] == "stop"


def test_stream_restores_a_tool_block_split_across_frames(gateway_on):
    account()
    FakeClient.responses = [FakeStream(sse(["我查一下。", "<tool_",
                                            'call>{"name": "lookup", "arguments": {"q": "天气"}}', "</tool_call>"]))]
    with gateway_on.stream("POST", "/gateway/v1/chat/completions", json=body(stream=True, tools=TOOLS)) as resp:
        text = "".join(chunk for chunk in resp.iter_text())
    assert "<tool_call>" not in text and "我查一下。" in text          # 标记没有漏给客户端
    frames = [json.loads(line[5:]) for line in text.splitlines()
              if line.startswith("data: ") and "[DONE]" not in line]
    tool_frames = [f["choices"][0]["delta"]["tool_calls"] for f in frames
                   if f["choices"][0]["delta"].get("tool_calls")]
    assert tool_frames[0][0]["function"]["name"] == "lookup" and tool_frames[0][0]["id"].startswith("call_")
    arguments = "".join(frame[0]["function"].get("arguments") or "" for frame in tool_frames)
    assert json.loads(arguments) == {"q": "天气"}
    assert frames[-1]["choices"][0]["finish_reason"] == "tool_calls"


def test_stream_keeps_an_unclosed_tool_block_as_text(gateway_on):
    """上游断在半截标记上：当成正文发出去，不能吞掉内容，也不能当成调用。"""
    account()
    FakeClient.responses = [FakeStream(sse(["看这里：<tool_call>{\"name\": \"lookup\""]))]
    with gateway_on.stream("POST", "/gateway/v1/chat/completions", json=body(stream=True, tools=TOOLS)) as resp:
        text = "".join(chunk for chunk in resp.iter_text())
    assert "看这里：" in text and "<tool_call>" in text.replace("\\u003c", "<")
    assert "tool_calls" not in text


def test_anthropic_entry_restores_tool_text_into_tool_use(gateway_on):
    """换出口协议也一样：Anthropic 调用方拿到的是 tool_use 块，不是正文里的一段尖括号。"""
    account()
    FakeClient.responses = [FakeStream(sse([TOOL_TEXT]))]
    data = gateway_on.post("/gateway/v1/messages", json={
        "model": "wb", "max_tokens": 32, "messages": [{"role": "user", "content": "hi"}],
        "tools": [{"name": "lookup", "input_schema": {"type": "object"}}]}).json()
    assert data["stop_reason"] == "tool_use"
    block = [b for b in data["content"] if b.get("type") == "tool_use"][0]
    assert block["name"] == "lookup" and block["input"] == {"q": "天气"}
    assert not [b for b in data["content"] if b.get("type") == "text" and "<tool_call>" in b.get("text", "")]


# ---------------------------------------------------------------- F05 / F54 跨域合池
def test_cross_domain_merge_is_the_default_and_keeps_both_domains(gateway_on):
    cn = account(alias="国内", cred={**WB_CRED, "edition": "cn"})
    intl = account(alias="国际", cred={**WB_CRED, "accessToken": "at-2", "edition": "intl"})
    assert gw.get("gateway_cross_domain") == "merge"
    picks = pool.candidates("workbuddy")
    assert {item["id"] for item in picks} == {cn, intl}
    assert {item["edition"] for item in picks} == {"cn", "intl"}
    assert pool.edition_of(db.one("SELECT * FROM accounts WHERE id = ?", (intl,))) == "intl"
    assert pool.edition_of(db.one("SELECT * FROM accounts WHERE id = ?", (cn,))) == "cn"


def test_international_domain_is_recognised_from_the_domain_field(gateway_on):
    intl = account(cred={**WB_CRED, "domain": "www.workbuddy.ai"})
    assert pool.edition_of(db.one("SELECT * FROM accounts WHERE id = ?", (intl,))) == "intl"
    broken = account(cred={**WB_CRED, "edition": "intl"})
    db.update("accounts", broken, {"credential_ref": security.encrypt("{坏掉的")})
    assert pool.edition_of(db.one("SELECT * FROM accounts WHERE id = ?", (broken,))) == "cn"   # 读不出来按国内


def test_cross_domain_cn_first_prefers_domestic_and_falls_back(gateway_on):
    gw.update({"gateway_cross_domain": "cn_first"})
    cn = account(alias="国内", cred={**WB_CRED, "edition": "cn"})
    intl = account(alias="国际", cred={**WB_CRED, "accessToken": "at-2", "edition": "intl"})
    assert [item["id"] for item in pool.candidates("workbuddy")] == [cn]
    pool.on_upstream_error("workbuddy", cn, 429, "429", retry_after=600)      # 国内在冷却
    assert [item["id"] for item in pool.candidates("workbuddy")] == [intl]    # 才轮到国际


def test_cross_domain_off_never_uses_international_accounts(gateway_on):
    gw.update({"gateway_cross_domain": "off"})
    account(alias="国际", cred={**WB_CRED, "edition": "intl"})
    assert pool.candidates("workbuddy") == []
    cn = account(alias="国内", cred={**WB_CRED, "edition": "cn"})
    assert [item["id"] for item in pool.candidates("workbuddy")] == [cn]


def test_cross_domain_setting_is_saved_and_validated(gateway_on):
    saved = gateway_on.put("/api/gateway", json={"gateway_cross_domain": "cn_first"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["settings"]["gateway_cross_domain"] == "cn_first"
    assert saved.json()["cross_domain"]["cn_first"]
    assert gateway_on.put("/api/gateway", json={"gateway_cross_domain": "随便"}).status_code == 422


def test_pool_health_labels_the_edition(gateway_on):
    account(alias="国际", cred={**WB_CRED, "edition": "intl"})
    account(alias="国内", cred={**WB_CRED, "accessToken": "at-2", "edition": "cn"})
    rows = {row["alias"]: row for row in pool.health()["accounts"]}
    assert (rows["国际"]["edition"], rows["国内"]["edition"]) == ("intl", "cn")


def test_request_sent_to_the_upstream_carries_the_documented_shape(gateway_on):
    account()
    FakeClient.responses = [FakeStream(sse(["ok"]))]
    gateway_on.post("/gateway/v1/chat/completions", json=body())
    sent = FakeClient.calls[-1]
    assert sent["url"] == "https://copilot.tencent.com/v2/chat/completions"
    assert sent["headers"]["X-Conversation-ID"] and sent["headers"]["origin"] == "https://copilot.tencent.com"
    assert "x-refresh-token" not in {k.lower() for k in sent["headers"]}
    assert sent["body"]["stream"] is True and sent["body"]["messages"][0]["role"] == "system"


def test_429_switches_to_the_next_account(gateway_on):
    first = account(alias="甲")
    second = account(alias="乙", cred={**WB_CRED, "accessToken": "at-2"})
    FakeClient.responses = [FakeStream([], status=429, headers={"retry-after": "60"}),
                            FakeStream(sse(["来自乙"]))]
    out = gateway_on.post("/gateway/v1/chat/completions", json=body())
    assert out.json()["choices"][0]["message"]["content"] == "来自乙"
    assert pool.account_ready(first)[0] is True and pool.model_ready(first, "wb")[0] is False
    assert pool.account_ready(second)[0] is True and pool.model_ready(second, "wb")[0] is True
    statuses = [row["status"] for row in db.all("SELECT status FROM gateway_usage ORDER BY id")]
    assert statuses == ["failed", "ok"]


def test_429_cools_the_route_target_model_not_the_public_alias(gateway_on):
    first = account()
    gw.update({"gateway_model_routes": {"fast": {"pool": "workbuddy", "model": "wb-real"}}})
    FakeClient.responses = [FakeStream([], status=429, headers={"retry-after": "60"})]
    out = gateway_on.post("/gateway/v1/chat/completions", json=body(model="fast"))
    assert out.status_code == 503
    assert pool.model_ready(first, "wb-real")[0] is False
    assert pool.model_ready(first, "fast")[0] is True


def test_404_model_problem_does_not_penalize_the_account():
    healthy = account()
    for code, status in (("model_unregistered", 404), ("model_unregistered", 400),
                         ("404", 404), ("no_credential", 404)):
        decision = pool.on_upstream_error("workbuddy", healthy, status, code)
        assert decision["switch"] is False and decision["retryable"] is False
        assert decision["cooldown"] == 0 and pool.account_ready(healthy)[0] is True
    decision = pool.on_upstream_error("workbuddy", healthy, 404, "not_found")
    assert decision["switch"] is True and decision["cooldown"] > 0
    assert pool.account_ready(healthy)[0] is False


def test_11128_stops_and_blocks_the_pool_without_retrying(gateway_on, monkeypatch):
    account()
    alerts = []
    monkeypatch.setattr(gw_server, "_alert", lambda pool_name, account_id, kind, message: alerts.append((kind, pool_name)))
    FakeClient.responses = [FakeStream(sse([]), status=403)]
    out = gateway_on.post("/gateway/v1/chat/completions", json=body())
    assert out.status_code in (403, 503) and out.status_code == 403      # 直接把这个错回给调用方，不换号
    assert pool.pool_ready("workbuddy")[0] is False
    assert alerts and alerts[0][0] == "gateway_blocked"
    assert len(FakeClient.calls) == 1                                   # 没有换号重发


def test_empty_completion_is_a_failure_not_a_silent_success(gateway_on):
    account()
    FakeClient.responses = [FakeStream(["data: [DONE]"])]
    out = gateway_on.post("/gateway/v1/chat/completions", json=body())
    assert out.status_code == 503 and "空内容" in json.dumps(out.json(), ensure_ascii=False)
    assert db.one("SELECT status, code FROM gateway_usage")["status"] == "failed"


def test_upstream_dying_after_the_first_token_yields_an_error_event(gateway_on):
    account()
    FakeClient.responses = [FakeStream(sse(["开头"], finish="")[:1], boom_after=1)]
    with gateway_on.stream("POST", "/gateway/v1/chat/completions", json=body(stream=True)) as resp:
        text = "".join(chunk for chunk in resp.iter_text())
    assert "开头" in text and "上游连接中断" in text
    assert db.one("SELECT status FROM gateway_usage")["status"] == "failed"


def test_no_credential_account_is_skipped_without_an_upstream_call(gateway_on):
    account(alias="没凭据", cred={})
    out = gateway_on.post("/gateway/v1/chat/completions", json=body())
    assert out.status_code == 503 and FakeClient.calls == []


def test_anthropic_and_codex_entries_render_their_own_streams(gateway_on):
    account()
    FakeClient.responses = [FakeStream(sse(["流式内容"]))]
    with gateway_on.stream("POST", "/gateway/v1/messages",
                           json={"model": "wb", "max_tokens": 32,
                                 "messages": [{"role": "user", "content": "hi"}], "stream": True}) as resp:
        text = "".join(chunk for chunk in resp.iter_text())
    assert "message_start" in text and "content_block_delta" in text and "message_stop" in text

    FakeClient.responses = [FakeStream(sse(["codex 内容"]))]
    with gateway_on.stream("POST", "/gateway/v1/responses",
                           json={"model": "wb", "input": [{"role": "user", "content": "hi"}], "stream": True}) as resp:
        text = "".join(chunk for chunk in resp.iter_text())
    assert "response.created" in text and "response.output_text.delta" in text and "response.completed" in text


def test_keepalive_comment_is_emitted_when_the_upstream_is_quiet(gateway_on, monkeypatch):
    account()
    original_get = gw.get
    monkeypatch.setattr(gw, "get",
                        lambda key: 0.05 if key == "gateway_keepalive_seconds" else original_get(key))

    async def slow_lines():
        yield "data: " + json.dumps({"choices": [{"delta": {"content": "慢"}, "finish_reason": None}]})
        await asyncio.sleep(0.3)
        yield "data: [DONE]"

    class SlowStream(FakeStream):
        async def aiter_lines(self):
            async for line in slow_lines():
                yield line

    FakeClient.responses = [SlowStream([])]
    with gateway_on.stream("POST", "/gateway/v1/chat/completions", json=body(stream=True)) as resp:
        text = "".join(chunk for chunk in resp.iter_text())
    assert ": keep-alive" in text and "慢" in text


def test_keys_are_required_on_a_non_loopback_listen(gateway_on, monkeypatch):
    account()
    monkeypatch.setattr(gw, "listen_is_loopback", lambda: False)
    out = gateway_on.post("/gateway/v1/chat/completions", json=body())
    assert out.status_code == 401 and "网关 Key" in out.json()["error"]["message"]
    _id, secret = keys.generate("外部", "master")
    out = gateway_on.post("/gateway/v1/chat/completions", json=body(), headers={"Authorization": f"Bearer {secret}"})
    assert out.status_code == 200 or out.status_code == 503            # 有 Key 就放行到选号
    bad = gateway_on.post("/gateway/v1/chat/completions", json=body(), headers={"Authorization": "Bearer wrong"})
    assert bad.status_code == 401


def test_sub_key_whitelist_limits_the_accounts(gateway_on):
    allowed = account(alias="在白名单")
    other = account(alias="不在", cred={**WB_CRED, "accessToken": "at-3"})
    _id, secret = keys.generate("受限", "sub", allow_accounts=[allowed])
    FakeClient.responses = [FakeStream(sse(["只走白名单"]))]
    out = gateway_on.post("/gateway/v1/chat/completions", json=body(), headers={"Authorization": f"Bearer {secret}"})
    assert out.status_code == 200
    assert db.one("SELECT account_id FROM gateway_usage")["account_id"] == allowed
    assert pool.account_ready(other)[0] is True                          # 没被选中，也没被冷却


def test_models_endpoint_lists_registered_pools(gateway_on):
    account()
    data = gateway_on.get("/gateway/v1/models").json()
    assert data["object"] == "list" and any(item["owned_by"] == "workbuddy" for item in data["data"])


def test_count_tokens_endpoint_answers_anthropic_probe(gateway_on):
    out = gateway_on.post("/gateway/v1/messages/count_tokens",
                          json={"model": "wb", "messages": [{"role": "user", "content": "x" * 30}]})
    assert out.status_code == 200 and out.json()["input_tokens"] > 0


def test_count_tokens_answers_400_for_invalid_json(gateway_on):
    """请求体不是合法 JSON：和另外三条路由一样回 400，不是 500。"""
    out = gateway_on.post("/gateway/v1/messages/count_tokens", content=b"{not json",
                          headers={"content-type": "application/json"})
    assert out.status_code == 400 and out.json()["error"]["type"] == "invalid_request"


# ---------------------------------------------------------------- 管理接口
def test_gateway_management_api(client):
    status = client.get("/api/gateway").json()
    assert status["enabled"] is False and "workbuddy" in status["registered"]
    assert status["settings"]["gateway_strategy"] == "expire" and status["base_url"].endswith("/gateway")
    assert client.put("/api/gateway", json={"gateway_enabled": True, "gateway_max_switches": 5}).json()["enabled"] is True
    assert client.put("/api/gateway", json={"gateway_max_switches": 99}).status_code == 422
    created = client.post("/api/gateway/keys", json={"label": "本机", "kind": "sub", "daily_limit": 10}).json()
    assert created["key"].startswith(keys.PREFIX) and created["data"]["hint"]
    listed = client.get("/api/gateway/keys").json()
    assert [item["id"] for item in listed] == [created["id"]] and created["key"] not in json.dumps(listed)
    assert client.put(f"/api/gateway/keys/{created['id']}", json={"enabled": False}).json()["enabled"] is False
    assert client.put("/api/gateway/keys/999", json={"enabled": True}).status_code == 404
    assert client.delete(f"/api/gateway/keys/{created['id']}").json()["ok"] is True
    account()
    usage.record("workbuddy", "wb", 1, None, "openai", False, "failed", "429", "限流")
    stats = client.get("/api/gateway/usage?days=7").json()
    assert stats["totals"]["calls"] == 1 and stats["totals"]["failed"] == 1
    assert stats["by_pool"][0]["name"] == "workbuddy" and stats["daily"][0]["calls"] == 1
    errors = client.get("/api/gateway/errors").json()
    assert errors[0]["code"] == "429" and errors[0]["status"] == "failed"
    pools = client.get("/api/gateway").json()["pools"]
    assert pools["workbuddy"]["available"] == 1 and pools["workbuddy"]["total"] == 1


def test_usage_prune_drops_old_rows():
    account()
    with db.tx() as c:
        c.execute("INSERT INTO gateway_usage (ts, pool, model, status) VALUES (?,?,?,?)",
                  ("2020-01-01T00:00:00", "workbuddy", "m", "ok"))
    usage.record("workbuddy", "m", None, None, "openai", False, "ok")
    assert usage.prune(90) == 1
    assert db.scalar("SELECT COUNT(*) FROM gateway_usage") == 1


def test_capabilities_matrix_now_reports_the_gateway(client, monkeypatch):
    monkeypatch.setattr("app.services.host.form", lambda: "desktop")
    data = client.get("/api/capabilities").json()
    assert data["capabilities"]["gateway"] is True and data["labels"]["gateway"]["later"] is False


# ---------------------------------------------------------------- 真 httpx 语义
class SSEStream(httpx.AsyncByteStream):
    """httpx 要求 MockTransport 的响应流是 AsyncByteStream 实例（裸异步生成器会触发断言）。"""

    def __init__(self, *chunks):
        self.chunks = list(chunks)

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

@pytest.fixture()
def live_client(monkeypatch):
    """只打开网关、不替换 httpx 客户端：这两条用例要跑真 httpx 的流式语义。"""
    with TestClient(app) as c:
        reset_data()
        pool._reset()
        enable()
        yield c


def test_real_httpx_streaming_through_the_gateway(live_client, monkeypatch):
    """把客户端换成带 MockTransport 的真 httpx：验证异步流式、换号与用量都按真实语义工作。"""
    account_id = account(alias="甲")
    other = account(alias="乙", cred={**WB_CRED, "accessToken": "at-2"})
    calls = []

    async def handler(request):
        calls.append((request.url.path, request.headers.get("x-conversation-id"),
                      json.loads(request.content.decode())))
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "30"}, json={"code": 429, "msg": "限流"})

        stream = SSEStream(
            ('data: {"choices":[{"delta":{"content":"第一段"},"finish_reason":null}]}\n\n').encode(),
            ('data: {"choices":[{"delta":{"content":"第二段"},"finish_reason":"stop"}],'
             '"usage":{"prompt_tokens":11,"completion_tokens":4}}\n\n').encode(),
            b"data: [DONE]\n\n")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)

    monkeypatch.setattr(gw_server, "make_client",
                        lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw))
    with live_client.stream("POST", "/gateway/v1/chat/completions", json=body(stream=True)) as resp:
        text = "".join(chunk for chunk in resp.iter_text())
    assert resp.status_code == 200
    assert "第一段" in text and "第二段" in text and "data: [DONE]" in text
    assert len(calls) == 2                                          # 第一次 429，换号后成功
    assert calls[0][0] == "/v2/chat/completions" and calls[0][1]    # 会话三头真的发出去了
    assert calls[0][2]["stream"] is True and calls[0][2]["messages"][0]["role"] == "system"
    rows = db.all("SELECT account_id, status, output_tokens FROM gateway_usage ORDER BY id")
    assert [r["status"] for r in rows] == ["failed", "ok"]
    assert rows[0]["account_id"] != rows[1]["account_id"]
    assert rows[1]["output_tokens"] == 4
    assert pool.account_ready(account_id)[0] is True and pool.model_ready(account_id, "wb")[0] is False
    assert pool.account_ready(other)[0] is True and pool.model_ready(other, "wb")[0] is True


def test_real_httpx_non_stream_aggregates(live_client, monkeypatch):
    account()

    async def handler(request):
        stream = SSEStream(
            b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1","function":{"name":"f","arguments":"{\\"a\\""}}]}}]}\n\n',
            b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":":1}"}}]},"finish_reason":"tool_calls"}]}\n\n',
            b"data: [DONE]\n\n")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)

    monkeypatch.setattr(gw_server, "make_client",
                        lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw))
    out = live_client.post("/gateway/v1/chat/completions", json=body(stream=False))
    message = out.json()["choices"][0]["message"]
    assert message["tool_calls"][0]["function"] == {"name": "f", "arguments": '{"a":1}'}
    assert out.json()["choices"][0]["finish_reason"] == "tool_calls"


# ---------------------------------------------------------------- P0：模型路由与别名
def test_model_route_alias_rewrites_upstream_model_and_keeps_public_name(gateway_on):
    account("workbuddy", alias="甲")
    gw.update({"gateway_model_routes": {"gpt-5-mini": {"pool": "workbuddy", "model": "wb-real"}}})
    FakeClient.responses = [FakeStream(sse(["好"]))]
    r = gateway_on.post("/gateway/v1/chat/completions", json=body(model="gpt-5-mini", stream=False))
    assert r.status_code == 200
    sent = FakeClient.calls[0]["body"]
    assert sent["model"] == "wb-real"                    # 上游收到真实模型名
    # 响应与用量仍用公开模型名，便于按 Key / 模型统计
    assert r.json()["model"] == "gpt-5-mini"
    row = db.one("SELECT model, pool FROM gateway_usage ORDER BY id DESC LIMIT 1")
    assert (row["model"], row["pool"]) == ("gpt-5-mini", "workbuddy")


def test_model_route_string_limits_pool_and_rejects_unknown_pool():
    with pytest.raises(ValueError, match="池不认识"):
        gw.update({"gateway_model_routes": {"x": "nope"}})
    saved = gw.update({"gateway_model_routes": {"a": "workbuddy", "b": {"pool": "trae", "model": "t-1"}}})
    assert saved["gateway_model_routes"]["a"] == "workbuddy"
    assert gw.route_for("a") == {"pool": "workbuddy", "model": ""}
    assert gw.route_for("b") == {"pool": "trae", "model": "t-1"}
    assert gw.route_for("unknown") == {"pool": "", "model": ""}
    # 去掉前缀后的名字也认
    assert gw.route_for("x/b") == {"pool": "trae", "model": "t-1"}


def test_gateway_models_lists_route_aliases(client):
    enable()
    account("workbuddy", alias="甲")
    gw.update({"gateway_model_routes": {"my-alias": {"pool": "workbuddy", "model": "wb-real"}}})
    ids = [m["id"] for m in client.get("/gateway/v1/models").json()["data"]]
    assert "my-alias" in ids
