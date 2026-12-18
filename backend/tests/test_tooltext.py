"""F48 推理模型工具调用还原：识别规则、id 稳定性、流式切片的边界。"""
import json

from app.gateway import tooltext


def test_call_id_is_stable_and_depends_on_name_and_arguments():
    a = tooltext.call_id("lookup", '{"q":"天气"}')
    assert a == tooltext.call_id("lookup", '{"q":"天气"}')
    assert a.startswith("call_") and len(a) == len("call_") + 12
    assert a != tooltext.call_id("lookup", '{"q":"别的"}')


def test_restore_tag_block_with_object_arguments():
    clean, calls = tooltext.restore(
        '好的，我查一下。\n<tool_call>{"name": "lookup", "arguments": {"q": "天气"}}</tool_call>')
    assert clean == "好的，我查一下。"
    assert calls == [{"name": "lookup", "arguments": '{"q":"天气"}',
                      "id": tooltext.call_id("lookup", '{"q":"天气"}')}]


def test_restore_accepts_the_documented_aliases():
    _, calls = tooltext.restore('<tool_calls>{"tool": "search", "parameters": {"q": 1}}</tool_calls>')
    assert [(c["name"], c["arguments"]) for c in calls] == [("search", '{"q":1}')]
    _, calls = tooltext.restore('<TOOL_CALL>{"function": {"name": "f", "arguments": "{\\"x\\": 2}"}}</TOOL_CALL>')
    assert [(c["name"], c["arguments"]) for c in calls] == [("f", '{"x":2}')]     # 字符串也认，要求能解析


def test_restore_fenced_block_and_multiple_calls():
    text = ('先用工具：\n```tool_call\n{"tool_calls": [{"name": "a", "arguments": {}},'
            ' {"name": "b", "arguments": {"k": [1, 2]}}]}\n```\n好了')
    clean, calls = tooltext.restore(text)
    assert clean == "先用工具：\n\n好了"
    assert [(c["name"], c["arguments"]) for c in calls] == [("a", "{}"), ("b", '{"k":[1,2]}')]


def test_whole_body_json_becomes_pure_tool_calls():
    clean, calls = tooltext.restore('{"tool_calls": [{"name": "x", "arguments": {"n": 1}}]}')
    assert clean == "" and [c["name"] for c in calls] == ["x"]


def test_valid_json_that_is_not_a_call_stays_as_text():
    text = '<tool_call>{"foo": 1}</tool_call>'
    assert tooltext.restore(text) == (text, [])
    assert tooltext.restore('{"tool_calls": "不是数组"}') == ('{"tool_calls": "不是数组"}', [])
    assert tooltext.restore("<tool_call>{不是 JSON}</tool_call>")[1] == []
    assert tooltext.restore("普通正文，没有调用")[1] == []


def test_bad_arguments_reject_the_whole_block():
    # arguments 是没法解析的字符串：宁可当正文，也不编一个空参数去调工具
    text = '<tool_call>{"name": "f", "arguments": "not json"}</tool_call>'
    assert tooltext.restore(text) == (text, [])
    # 同名同参的 id 一致（客户端拿它回 tool 结果）
    _, calls = tooltext.restore('<tool_call>{"name": "f", "arguments": {}}</tool_call>'
                                '<tool_call>{"name": "f", "arguments": {}}</tool_call>')
    assert len(calls) == 2 and calls[0]["id"] == calls[1]["id"]


# ---------------------------------------------------------------- 流式
def test_stream_filter_restores_a_block_split_across_chunks():
    filt = tooltext.StreamFilter()
    emitted, calls = filt.feed("先想一下，")
    assert emitted == "先想一下，" and calls == []
    out = []
    calls = []
    for piece in ("<tool_", 'call>{"name": "look', 'up", "arguments": {"q": "天气"}}</tool_', "call>"):
        text, found = filt.feed(piece)
        out.append(text)
        calls.extend(found)
    assert "".join(out) == ""                       # 标记本身没有漏出去
    assert [(c["name"], c["arguments"]) for c in calls] == [("lookup", '{"q":"天气"}')]
    assert filt.finish() == ("", [])


def test_stream_filter_emits_plain_text_immediately():
    filt = tooltext.StreamFilter()
    assert filt.feed("这是一段正常正文")[0] == "这是一段正常正文"     # 不含标记就不扣着
    assert filt.feed("，继续")[0] == "，继续"


def test_stream_filter_flushes_an_unclosed_block_as_text():
    filt = tooltext.StreamFilter()
    assert filt.feed("<tool_call>{\"name\": \"f\"")[0] == ""
    text, calls = filt.finish()
    assert text == '<tool_call>{"name": "f"' and calls == []        # 没闭合：原样吐出来，不丢内容


def test_stream_filter_passes_invalid_payload_through():
    filt = tooltext.StreamFilter()
    emitted, calls = filt.feed("<tool_call>{坏掉的}</tool_call>")
    assert emitted == "<tool_call>{坏掉的}</tool_call>" and calls == []


def test_stream_filter_keeps_text_around_blocks():
    filt = tooltext.StreamFilter()
    text, calls = filt.feed('前<tool_call>{"name":"f","arguments":{}}</tool_call>后')
    assert text == "前后" and [c["name"] for c in calls] == ["f"]


def test_stream_filter_holds_a_partial_marker_at_the_tail():
    filt = tooltext.StreamFilter()
    assert filt.feed("正文<tool_ca")[0] == "正文"          # 半个标记扣住
    assert filt.feed("ll>")[0] == ""                        # 标记补齐了但还没闭合
    assert filt.finish()[0] == "<tool_call>"               # 流结束当正文
