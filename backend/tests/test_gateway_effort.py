"""F48 补：推理档位（effort）在三种入口协议间的归一与出站。

不发真实请求：归一规则直接调 internal.normalize；完整链路用 MockTransport 替换网关的 httpx 客户端，
把真正发往上游的请求体解出来断言（Qoder 的请求体是编码过的，这里用 encode_body 的逆运算还原）。
"""
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import base64
import copy
import json
import time

import httpx
import pytest
from starlette.testclient import TestClient

from app import db, security
from app.db import init_db, reset_data
from app.gateway import internal, pool
from app.gateway import config as gw
from app.gateway import server as gw_server
from app.gateway.upstreams import badazi as bad
from app.gateway.upstreams import base as upstreams
from app.gateway.upstreams import codearts as ca
from app.gateway.upstreams import qoder as qd
from app.gateway.upstreams import trae as tr
from app.gateway.upstreams import workbuddy as wb
from app.main import app

NL2 = chr(10) * 2
MODEL = "qoder/qwen3.8-flash"
BADAZI_MODEL = "badazi/model-text"
USER = {"role": "user", "content": "hi"}


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    pool._reset()
    bad._reset_tokens()
    yield
    bad._reset_tokens()


def account(platform, cred):
    return db.insert("accounts", {"platform": platform, "alias": "号", "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(cred)), "channel": "",
                                  "created_at": db.now()})


def openai_body(**over):
    return {"model": MODEL, "messages": [{"role": "user", "content": "你好"}], **over}


def anthropic_body(**over):
    return {"model": MODEL, "messages": [{"role": "user", "content": "你好"}], **over}


def codex_body(**over):
    return {"model": MODEL, "input": [{"role": "user", "content": "你好"}], **over}


# ---------------------------------------------------------------- 归一：openai / codex 的字面量
LITERALS = [("none", "none"), ("minimal", "low"), ("low", "low"), ("medium", "medium"), ("high", "high"),
            ("xhigh", "high"), ("max", "high"),
            ("HIGH", "high"), ("Medium", "medium"), (" Minimal ", "low"),
            # 认不出的值：一律按没指定处理（空串），不让请求失败
            ("banana", ""), ("", ""), ("   ", ""), (None, ""), (0, ""), (1, ""), (True, ""), (3.5, ""),
            (["high"], ""), ({"effort": "high"}, "")]


@pytest.mark.parametrize("value, expected", LITERALS, ids=repr)
def test_openai_reasoning_effort_is_normalized(value, expected):
    req = internal.normalize(openai_body(reasoning_effort=value), "openai")
    # 归一后的取值只可能是"没指定"或四个档位之一
    assert req.effort == expected and req.effort in ("",) + internal.EFFORT_LEVELS
    # 原始值原样留在 raw 里：百度搭子的透传靠它，不因为归一而改写或删除
    assert req.raw["reasoning_effort"] == value


@pytest.mark.parametrize("value, expected", LITERALS, ids=repr)
def test_codex_reasoning_effort_is_normalized(value, expected):
    req = internal.normalize(codex_body(reasoning={"effort": value, "summary": "auto"}), "codex")
    assert req.effort == expected


@pytest.mark.parametrize("reasoning", ["high", ["high"], None, 1, {}, {"max_tokens": 8000}, {"summary": "auto"}],
                         ids=repr)
def test_codex_ignores_reasoning_that_is_not_an_effort_object(reasoning):
    assert internal.normalize(codex_body(reasoning=reasoning), "codex").effort == ""


def test_each_entry_reads_only_its_own_effort_field():
    assert internal.normalize({"model": "m", "messages": [USER], "reasoning": {"effort": "high"},
                               "thinking": {"type": "enabled", "budget_tokens": 64_000},
                               "output_config": {"effort": "high"}}, "openai").effort == ""
    assert internal.normalize({"model": "m", "input": [USER], "reasoning_effort": "high"}, "codex").effort == ""
    assert internal.normalize({"model": "m", "messages": [USER], "reasoning_effort": "high",
                               "reasoning": {"effort": "high"}}, "anthropic").effort == ""


def test_requests_without_any_effort_field_normalize_to_empty():
    assert internal.normalize(openai_body(), "openai").effort == ""
    assert internal.normalize(anthropic_body(), "anthropic").effort == ""
    assert internal.normalize(codex_body(), "codex").effort == ""
    assert internal.effort_of({"reasoning_effort": "high"}, "gemini") == ""      # 不认识的协议也不抛错


# ---------------------------------------------------------------- 归一：anthropic 的 thinking 预算
@pytest.mark.parametrize("budget, expected", [
    (1, "low"), (1024, "low"), (8191, "low"),            # Anthropic 的预算下限是 1024；8192 之前都算 low
    (8192, "medium"), (10_000, "medium"), (31_999, "medium"), (32_767, "medium"),
    (32_768, "high"), (64_000, "high"), (1_000_000, "high"),
])
def test_anthropic_thinking_budget_is_bucketed(budget, expected):
    req = internal.normalize(anthropic_body(thinking={"type": "enabled", "budget_tokens": budget}), "anthropic")
    assert req.effort == expected
    assert req.raw["thinking"] == {"type": "enabled", "budget_tokens": budget}    # raw 不被改写


@pytest.mark.parametrize("thinking", [
    {"type": "enabled"},                                    # 开了思考但没给预算
    {"type": "disabled", "budget_tokens": 64_000},          # 明确关闭：带了预算也不算
    {"type": "adaptive"},                                   # 自适应思考没有预算，档位只在 output_config.effort 里
    {"type": "enabled", "budget_tokens": 0},
    {"type": "enabled", "budget_tokens": -1},
    {"type": "enabled", "budget_tokens": 8192.0},           # 浮点不是整数
    {"type": "enabled", "budget_tokens": "8192"},           # 字符串
    {"type": "enabled", "budget_tokens": True},             # bool 是 int 的子类，不算整数预算
    {"type": "enabled", "budget_tokens": None},
    "enabled", [], None,
], ids=repr)
def test_anthropic_thinking_without_a_usable_budget_means_unspecified(thinking):
    assert internal.normalize(anthropic_body(thinking=thinking), "anthropic").effort == ""


def test_anthropic_thinking_type_is_matched_case_insensitively():
    req = internal.normalize(anthropic_body(thinking={"type": "Enabled", "budget_tokens": 1000}), "anthropic")
    assert req.effort == "low"


def test_anthropic_output_config_effort_wins_over_the_thinking_budget():
    budget = {"thinking": {"type": "enabled", "budget_tokens": 64_000}}
    low = internal.normalize(anthropic_body(**budget, output_config={"effort": "low"}), "anthropic")
    assert low.effort == "low"                              # 明确的档位名优先，不被预算档覆盖
    off = internal.normalize(anthropic_body(**budget, output_config={"effort": "none"}), "anthropic")
    assert off.effort == "none"                             # 明确关闭也算"给出了档位"，同样优先
    # 较新模型的写法：adaptive 思考 + output_config.effort（xhigh 并入 high）
    new = internal.normalize(anthropic_body(thinking={"type": "adaptive"}, output_config={"effort": "xhigh"}),
                             "anthropic")
    assert new.effort == "high"


@pytest.mark.parametrize("output_config", [
    {"effort": "banana"}, {"effort": ""}, {"effort": "   "}, {"effort": 3}, {"effort": None}, {},
    {"format": {"type": "json_schema"}}, "high", None, ["high"],
], ids=repr)
def test_anthropic_falls_back_to_the_thinking_budget_when_output_config_gives_no_level(output_config):
    """output_config.effort 读不出档位（没有 / 不是字符串 / 认不出）时，按没指定处理，接着看 thinking 的预算。"""
    body = anthropic_body(thinking={"type": "enabled", "budget_tokens": 1000}, output_config=output_config)
    assert internal.normalize(body, "anthropic").effort == "low"


def test_anthropic_unrecognized_effort_without_a_budget_is_unspecified_not_an_error():
    assert internal.normalize(anthropic_body(output_config={"effort": "ultra"}), "anthropic").effort == ""


# ---------------------------------------------------------------- Qoder：build_body
def qoder_context():
    return upstreams.AccountCtx(id=1, alias="qoder", platform="qoder", token="at", uid="u9")


def qoder_parameters(req) -> dict:
    return qd.build_body(req, qoder_context(), "你好")["parameters"]


def test_qoder_prefers_the_normalized_effort_and_falls_back_to_the_raw_value():
    # 归一档位优先：哪怕 raw 里另有一个不同的 reasoning_effort
    req = internal.normalize(anthropic_body(thinking={"type": "enabled", "budget_tokens": 64_000}), "anthropic")
    req.raw["reasoning_effort"] = "low"
    assert qoder_parameters(req)["reasoning_effort"] == "high"
    # 没有归一档位（带了认不出的值）时退回原样值：和引入归一之前的透传行为一致
    assert qoder_parameters(internal.normalize(openai_body(reasoning_effort="banana"), "openai")) \
        ["reasoning_effort"] == "banana"
    # 值就是字符串
    assert isinstance(qoder_parameters(internal.normalize(codex_body(reasoning={"effort": "medium"}), "codex"))
                      ["reasoning_effort"], str)


@pytest.mark.parametrize("value", ["none", "low", "medium", "high"])
def test_qoder_sends_the_same_string_for_levels_that_need_no_renaming(value):
    assert qoder_parameters(internal.normalize(openai_body(reasoning_effort=value), "openai")) \
        ["reasoning_effort"] == value


@pytest.mark.parametrize("raw", [None, "", 0, False, [], {}], ids=repr)
def test_qoder_sends_no_reasoning_effort_when_there_is_none(raw):
    req = internal.normalize(openai_body(), "openai")
    req.raw["reasoning_effort"] = raw
    assert "reasoning_effort" not in qoder_parameters(req)
    # 完全没带的普通请求：parameters 里只有 max_tokens
    assert qoder_parameters(internal.normalize(openai_body(), "openai")) == {"max_tokens": qd.MAX_OUTPUT_TOKENS}


# ---------------------------------------------------------------- 完整链路：Qoder 池
# 引入归一之前，用 qoder.build_body 对「一条用户消息、不带档位」的请求生成的请求体（三个入口解出来完全一样）。
# 四个每次都变的字段在比对前掩成占位串；其余字段必须逐字段相同——防止归一改动顺手改坏别的字段。
GOLDEN = {
    "request_id": "<request_id>",
    "request_set_id": "af97fad154bd2298",
    "chat_record_id": "af97fad154bd2298",
    "session_id": "<session_id>",
    "stream": True,
    "chat_task": "FREE_INPUT",
    "is_reply": True,
    "is_retry": False,
    "source": 1,
    "version": "3",
    "session_type": "qodercli",
    "agent_id": "agent_common",
    "task_id": "common",
    "code_language": "",
    "chat_prompt": "",
    "image_urls": None,
    "aliyun_user_type": "",
    "system": "",
    "messages": [{"role": "user", "content": "你好"}],
    "tools": [],
    "parameters": {"max_tokens": 32768},
    "chat_context": {
        "chatPrompt": "",
        "imageUrls": None,
        "extra": {"context": [], "modelConfig": {"key": "qwen3.8-flash", "is_reasoning": False},
                  "originalContent": "你好"},
        "features": [],
        "text": "你好",
    },
    "model_config": {"key": "qwen3.8-flash", "is_reasoning": False, "is_vl": False, "source": "system",
                     "format": "openai"},
    "business": {"product": "cli", "version": "1.0.0", "type": "agent", "stage": "start",
                 "id": "<business.id>", "name": "你好", "begin_at": "<business.begin_at>"},
}
VOLATILE = (("request_id",), ("session_id",), ("business", "id"), ("business", "begin_at"))
ENTRIES = {"openai": ("/gateway/v1/chat/completions", openai_body),
           "anthropic": ("/gateway/v1/messages", anthropic_body),
           "codex": ("/gateway/v1/responses", codex_body)}


def masked(body: dict) -> dict:
    """把每次请求都会变的四个字段掩成占位串，其余原样。"""
    out = copy.deepcopy(body)
    for path in VOLATILE:
        target = out
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = "<" + ".".join(path) + ">"
    return out


def expected(**parameters) -> dict:
    """GOLDEN 的副本，parameters 换成这一档应有的样子。"""
    body = copy.deepcopy(GOLDEN)
    body["parameters"] = parameters
    return body


def decode_qoder_body(encoded: bytes) -> dict:
    """qd.encode_body 的逆运算：自定义字母表 → 标准 base64 → 三段轮转回去 → 解 JSON。"""
    text = encoded.decode("ascii").translate(str.maketrans(qd.CUSTOM_ALPHABET + "$", qd.STD_ALPHABET + "="))
    third = len(text) // 3
    if third:
        # 编码把等长的首尾两段对调（尾 + 中 + 首），所以按同样的方式再轮转一次就还原了
        text = text[-third:] + text[third:len(text) - third] + text[:third]
    return json.loads(base64.b64decode(text))


def test_qoder_body_decoder_round_trips_the_encoder():
    """测试工具自检：解码器确实是 encode_body 的逆运算，不然下面几条断言不可信。"""
    payload = {"parameters": {"max_tokens": 32768, "reasoning_effort": "high"}, "text": "你好"}
    plain = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    assert decode_qoder_body(qd.encode_body(plain)) == payload
    assert decode_qoder_body(qd.encode_body(b"{}")) == {}
    assert decode_qoder_body(qd.encode_body(b"[1]")) == [1]        # 不足三个字符一段的短体也还原得出


def answer_text(protocol: str, data: dict) -> str:
    if protocol == "anthropic":
        return data["content"][0]["text"]
    if protocol == "codex":
        return data["output"][0]["content"][0]["text"]
    return data["choices"][0]["message"]["content"]


def post(client, protocol: str, **over) -> str:
    """从某个入口发一条请求，断言它成功，返回答复正文。"""
    path, make = ENTRIES[protocol]
    out = client.post(path, json=make(**over))
    assert out.status_code == 200, out.text
    return answer_text(protocol, out.json())


class Stream(httpx.AsyncByteStream):
    def __init__(self, *chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


@pytest.fixture()
def qoder_link(monkeypatch):
    """Qoder 池跑完整链路：网关 → 真 httpx（MockTransport）→ 假上游。产出 (TestClient, 发往上游的请求体列表)。"""
    account("qoder", {"token": "at", "uid": "u9", "machine_id": "m"})
    seen: list = []
    inner = json.dumps({"choices": [{"delta": {"content": "Qoder 答"}, "finish_reason": "stop"}],
                        "usage": {"credits": 2, "completion_tokens": 3}})

    async def handler(request):
        seen.append(decode_qoder_body(request.content))
        frame = "data: " + json.dumps({"statusCodeValue": 200, "body": inner}) + NL2
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              stream=Stream(frame.encode(), ("data: [DONE]" + NL2).encode()))

    monkeypatch.setattr(gw_server, "make_client",
                        lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw))
    gw.update({"gateway_enabled": True})
    with TestClient(app) as client:
        yield client, seen


@pytest.mark.parametrize("protocol", list(ENTRIES))
def test_plain_requests_reach_qoder_field_for_field_as_before(qoder_link, protocol):
    """没带档位的普通请求：三个入口发往 Qoder 的请求体与引入归一之前逐字段一致，没有 reasoning_effort。"""
    client, seen = qoder_link
    assert post(client, protocol) == "Qoder 答"
    assert len(seen) == 1
    assert masked(seen[0]) == expected(max_tokens=qd.MAX_OUTPUT_TOKENS)
    assert "reasoning_effort" not in seen[0]["parameters"]
    assert tuple(db.one("SELECT pool, status FROM gateway_usage")) == ("qoder", "ok")


@pytest.mark.parametrize("value", ["none", "low", "medium", "high"])
def test_openai_reasoning_effort_reaches_qoder_exactly_as_before(qoder_link, value):
    """openai 入口带 reasoning_effort：和不带相比，请求体只多 parameters.reasoning_effort 一个键，值原样。"""
    client, seen = qoder_link
    assert post(client, "openai", reasoning_effort=value) == "Qoder 答"
    assert masked(seen[0]) == expected(max_tokens=qd.MAX_OUTPUT_TOKENS, reasoning_effort=value)


@pytest.mark.parametrize("value, sent", [("minimal", "low"), ("xhigh", "high"), ("High", "high")])
def test_openai_effort_aliases_are_normalized_on_the_way_to_qoder(qoder_link, value, sent):
    """openai 入口带别名或大小写变体：发的是归一后的档位（引入归一之前是原样透传，这是唯一的行为变化）。"""
    client, seen = qoder_link
    assert post(client, "openai", reasoning_effort=value) == "Qoder 答"
    assert seen[0]["parameters"] == {"max_tokens": qd.MAX_OUTPUT_TOKENS, "reasoning_effort": sent}


def test_openai_unrecognized_effort_is_still_passed_through_unchanged(qoder_link):
    client, seen = qoder_link
    assert post(client, "openai", reasoning_effort="banana") == "Qoder 答"       # 认不出不回 400
    assert seen[0]["parameters"]["reasoning_effort"] == "banana"                 # 和引入归一之前一样原样透传


@pytest.mark.parametrize("budget, sent", [(4000, "low"), (16_000, "medium"), (48_000, "high")])
def test_anthropic_thinking_budget_reaches_qoder_as_reasoning_effort(qoder_link, budget, sent):
    """Anthropic 入口的 thinking 预算：换成档位名带给了 Qoder；max_tokens 等其余字段照旧。"""
    client, seen = qoder_link
    assert post(client, "anthropic", max_tokens=64,
                thinking={"type": "enabled", "budget_tokens": budget}) == "Qoder 答"
    assert masked(seen[0]) == expected(max_tokens=64, reasoning_effort=sent)


def test_anthropic_output_config_effort_reaches_qoder(qoder_link):
    client, seen = qoder_link
    assert post(client, "anthropic", thinking={"type": "adaptive"}, output_config={"effort": "low"}) == "Qoder 答"
    assert masked(seen[0]) == expected(max_tokens=qd.MAX_OUTPUT_TOKENS, reasoning_effort="low")


@pytest.mark.parametrize("effort, sent", [("minimal", "low"), ("low", "low"), ("medium", "medium"),
                                          ("high", "high"), ("xhigh", "high")])
def test_codex_reasoning_effort_reaches_qoder(qoder_link, effort, sent):
    client, seen = qoder_link
    assert post(client, "codex", reasoning={"effort": effort, "summary": "auto"}) == "Qoder 答"
    assert masked(seen[0]) == expected(max_tokens=qd.MAX_OUTPUT_TOKENS, reasoning_effort=sent)


def test_anthropic_disabled_thinking_sends_no_effort_to_qoder(qoder_link):
    client, seen = qoder_link
    assert post(client, "anthropic", thinking={"type": "disabled", "budget_tokens": 64_000}) == "Qoder 答"
    assert masked(seen[0]) == expected(max_tokens=qd.MAX_OUTPUT_TOKENS)


def test_unrecognized_effort_from_codex_is_dropped_without_failing_the_request(qoder_link):
    """认不出的档位：当作没指定——请求照常成功，请求体和完全没带档位时一模一样。"""
    client, seen = qoder_link
    assert post(client, "codex", reasoning={"effort": "banana"}) == "Qoder 答"
    assert masked(seen[0]) == expected(max_tokens=qd.MAX_OUTPUT_TOKENS)


# ---------------------------------------------------------------- 完整链路：百度搭子池（保持透传 raw）
@pytest.fixture()
def badazi_link(monkeypatch):
    """百度搭子池跑完整链路。令牌直接预置进缓存，不走换票（换票有自己的用例）。"""
    account_id = account("badazi", {"cookie": "BDUSS=abc", "csrf": "c"})
    bad._tokens[account_id] = {"token": "tok", "expires": time.time() + 3600}
    seen: list = []
    frames = ({"choices": [{"index": 0, "delta": {"content": "搭子答"}}]},
              {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
    payload = "".join("data: " + json.dumps(frame, ensure_ascii=False) + NL2 for frame in frames)
    payload += "data: [DONE]" + NL2

    async def handler(request):
        seen.append(json.loads(request.content.decode()))
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              stream=Stream(payload.encode("utf-8")))

    monkeypatch.setattr(gw_server, "make_client",
                        lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw))
    gw.update({"gateway_enabled": True})
    with TestClient(app) as client:
        yield client, seen


def test_anthropic_entry_adds_no_reasoning_effort_to_the_badazi_body(badazi_link):
    """百度搭子保持透传 raw：Anthropic 入口归一出的档位不会变成请求体里的 reasoning_effort。"""
    client, seen = badazi_link
    out = client.post("/gateway/v1/messages", json=anthropic_body(
        model=BADAZI_MODEL, max_tokens=64, thinking={"type": "enabled", "budget_tokens": 64_000}))
    assert out.status_code == 200, out.text
    assert answer_text("anthropic", out.json()) == "搭子答"
    body = seen[0]
    assert "reasoning_effort" not in body
    # 顶层的 thinking 本来就在百度搭子的透传清单里（Anthropic 的 thinking 与搭子的 thinking 键名相同），
    # 这是引入归一之前就有的行为，本增量不改；除它之外没有多出别的键
    assert set(body) == {"model", "messages", "stream", "stream_options", "max_tokens", "thinking"}
    assert body["thinking"] == {"type": "enabled", "budget_tokens": 64_000}


@pytest.mark.parametrize("protocol, extra", [
    ("anthropic", {"output_config": {"effort": "high"}}),
    ("codex", {"reasoning": {"effort": "high"}}),
])
def test_badazi_body_gains_no_effort_field_from_anthropic_or_codex_entries(badazi_link, protocol, extra):
    client, seen = badazi_link
    path, make = ENTRIES[protocol]
    out = client.post(path, json=make(model=BADAZI_MODEL, **extra))
    assert out.status_code == 200, out.text
    assert not {"reasoning_effort", "reasoning", "output_config", "effort"} & set(seen[0])


def test_badazi_still_passes_the_raw_openai_reasoning_effort_through(badazi_link):
    client, seen = badazi_link
    out = client.post("/gateway/v1/chat/completions", json=openai_body(model=BADAZI_MODEL, reasoning_effort="high"))
    assert out.status_code == 200, out.text
    assert answer_text("openai", out.json()) == "搭子答"
    assert seen[0]["reasoning_effort"] == "high"
    assert set(seen[0]) == {"model", "messages", "stream", "stream_options", "reasoning_effort"}


# ---------------------------------------------------------------- 其它上游：不往请求体里加档位字段
def test_other_upstreams_gain_no_effort_field():
    """WorkBuddy / Trae / CodeArts 没有证据表明上游接受推理档位参数：带不带档位，请求体的键集合都一样。"""
    context = upstreams.AccountCtx(id=1, alias="a", platform="trae", token="jwt", uid="u",
                                   extra={"device_id": "1234567890123456", "machine_id": "m"})
    builders = (lambda req: wb.build_body(req, "u", "conv"), lambda req: tr.build_body(req, context),
                lambda req: ca.build_body(req)[0])
    pairs = [
        ("openai", {"model": "m", "messages": [USER]},
         {"model": "m", "messages": [USER], "reasoning_effort": "high"}),
        ("anthropic", {"model": "m", "messages": [USER]},
         {"model": "m", "messages": [USER], "thinking": {"type": "enabled", "budget_tokens": 64_000}}),
        ("codex", {"model": "m", "input": [USER]},
         {"model": "m", "input": [USER], "reasoning": {"effort": "high"}}),
    ]
    for protocol, plain, effortful in pairs:
        plain_req = internal.normalize(plain, protocol)
        effortful_req = internal.normalize(effortful, protocol)
        assert (plain_req.effort, effortful_req.effort) == ("", "high")
        for build in builders:
            assert set(build(effortful_req)) == set(build(plain_req)), (protocol, build)
            assert not {"reasoning_effort", "effort", "reasoning", "thinking"} & set(build(effortful_req))
