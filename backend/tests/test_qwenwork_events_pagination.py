"""千问办公会话事件分页回归：完成/错误信号落在第 200 条之后也必须读到，且翻页有上限。

对应真实事故（2026-12-26）：qwenwork 会话事件接口返回 {items, limit, offset, total}，
第 1 页 200 条里 199 条是 session/update，result/prompt_response 在第 203 / 246 条；
旧 task_center_events 写死 offset=0、limit=200，导致 300 秒超时误判 session_failed。
"""
import json
import os
from urllib.parse import parse_qs, urlparse

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest

from app.adapters.factory import get_adapter
from app.services import qwen_tasks

CRED = json.dumps({"token": "test-token", "edition": "cn"})
SID = "sess-page-test"


def _updates(n, start=0):
    return [{"type": "method", "method": "session/update", "seq": start + i} for i in range(n)]


def make_events_transport(pages_or_items, *, total=None, ignore_offset=False, fail_page=None):
    """构造支持 offset/limit 的本地回放 transport，并把每次请求 (offset, limit) 记到 calls 里。"""
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = urlparse(str(request.url)).path
        if path == f"/api/chat-sessions/{SID}":
            return httpx.Response(200, json={
                "id": SID, "first_turn_id": "turn-page-1",
                "extra_data": {"prompts": [{"meta": {"turnId": "turn-page-1"}}]}})
        if path == f"/api/chat-sessions/{SID}/events":
            q = parse_qs(urlparse(str(request.url)).query)
            offset = int(q.get("offset", ["0"])[0])
            limit = int(q.get("limit", ["200"])[0])
            calls.append((offset, limit))
            eff_offset = 0 if ignore_offset else offset
            if callable(fail_page) and fail_page(offset):
                return httpx.Response(500, json={"error": "boom"})
            items = (pages_or_items(eff_offset, limit) if callable(pages_or_items)
                     else pages_or_items[eff_offset:eff_offset + limit])
            body_total = len(pages_or_items) if total is None else total
            return httpx.Response(200, json={"items": items, "limit": limit, "offset": offset, "total": body_total})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    return handler, calls


def make_adapter(handler):
    adapter = get_adapter("qwenwork", credential=CRED, transport=httpx.MockTransport(handler))
    adapter.prepare()
    return adapter


def test_completed_signal_beyond_first_200_marks_session_finished():
    # 实测形状复刻：245 条 session/update 后跟 1 条 result/prompt_response（第 246 条，共 247 条）
    items = _updates(245) + [{"type": "result", "method": "prompt_response"}] + _updates(1, 246)
    handler, calls = make_events_transport(items)
    adapter = make_adapter(handler)
    done, turn_id, err = qwen_tasks._session_finished(adapter, SID)
    assert done is True and turn_id == "turn-page-1" and err == ""
    assert len(calls) >= 2 and calls[0] == (0, 200)


def test_pagination_boundary_total_exactly_200():
    # total 恰好 200：完成信号在第 200 条（本页内），只发 1 次请求
    items200 = _updates(199) + [{"type": "result", "method": "prompt_response"}]
    handler, calls = make_events_transport(items200, total=200)
    adapter = make_adapter(handler)
    done, _tid, _err = qwen_tasks._session_finished(adapter, SID)
    assert done is True and len(calls) == 1 and calls[0] == (0, 200)

    # total 恰好 200 且全是 session/update：也只发 1 次请求，不多翻空页、不误判完成
    handler2, calls2 = make_events_transport(_updates(200), total=200)
    adapter2 = make_adapter(handler2)
    done2, _tid2, _err2 = qwen_tasks._session_finished(adapter2, SID)
    assert done2 is False and len(calls2) == 1


def test_pagination_boundary_total_201():
    # total=201：第 201 条才是完成信号，必须翻到第 2 页（offset=200）才读到
    items201 = _updates(200) + [{"type": "result", "method": "prompt_response"}]
    handler, calls = make_events_transport(items201, total=201)
    adapter = make_adapter(handler)
    events = adapter.task_center_events(SID)
    assert events.ok and len(events.dict["items"]) == 201
    assert events.dict["total"] == 201 and len(calls) == 2 and calls[1][0] == 200

    handler2, calls2 = make_events_transport(items201, total=201)
    adapter2 = make_adapter(handler2)
    done, _tid, err = qwen_tasks._session_finished(adapter2, SID)
    assert done is True and err == "" and len(calls2) == 2


def test_error_event_on_later_page_still_marks_failed():
    # 第 2 页出现 error 事件：仍判失败（绝不把超时/未完成放宽成成功）
    items = _updates(201) + [{"type": "error", "method": "", "message": "model crashed"}] + _updates(2)
    handler, _calls = make_events_transport(items, total=len(items))
    adapter = make_adapter(handler)
    monkey_sleep = qwen_tasks._sleep
    qwen_tasks._sleep = lambda s: None
    try:
        ok, _turn_id, err = qwen_tasks._wait_session(adapter, SID, timeout=10)
    finally:
        qwen_tasks._sleep = monkey_sleep
    assert ok is False and err != ""
    # 未完成且无 error 的会话轮询超时后仍判失败（不放宽口径）
    handler2, _c2 = make_events_transport(_updates(450), total=450)
    adapter2 = make_adapter(handler2)
    qwen_tasks._sleep = lambda s: None
    try:
        ok2, _t2, err2 = qwen_tasks._wait_session(adapter2, SID, timeout=3)
    finally:
        qwen_tasks._sleep = monkey_sleep
    assert ok2 is False and "超时" in err2


def test_pagination_respects_max_pages_max_events_and_no_infinite_loop():
    # 超大 total：max_pages=4 时最多请求 4 次、最多 800 条
    handler, calls = make_events_transport(lambda off, lim: _updates(lim, off), total=100000)
    adapter = make_adapter(handler)
    events = adapter.task_center_events(SID, max_pages=4)
    assert events.ok and len(events.dict["items"]) == 800 and len(calls) == 4

    # max_events 截断：250 条上限只取 250 条
    handler2, calls2 = make_events_transport(_updates(500), total=500)
    adapter2 = make_adapter(handler2)
    events2 = adapter2.task_center_events(SID, max_events=250)
    assert events2.ok and len(events2.dict["items"]) == 250 and len(calls2) == 2

    # 服务端异常：忽略 offset 每次返回同样 200 条且 total 巨大 —— 仍受 max_pages 限制不无限循环
    handler3, calls3 = make_events_transport(_updates(200), total=999999, ignore_offset=True)
    adapter3 = make_adapter(handler3)
    events3 = adapter3.task_center_events(SID, max_pages=3)
    assert events3.ok and len(calls3) == 3 and len(events3.dict["items"]) == 600

    # 服务端异常：返回空页立即终止
    handler4, calls4 = make_events_transport([], total=5000)
    adapter4 = make_adapter(handler4)
    events4 = adapter4.task_center_events(SID)
    assert events4.ok and len(events4.dict["items"]) == 0 and len(calls4) == 1


def test_pagination_deadline_and_http_error_stop_cleanly(monkeypatch):
    # 墙钟预算耗尽：下一页不再发请求
    from app.adapters import qwenwork as qw_mod
    ticks = iter([100.0, 200.0, 300.0, 400.0])
    monkeypatch.setattr(qw_mod.time, "monotonic", lambda: next(ticks, 400.0))
    handler, calls = make_events_transport(_updates(1000), total=1000)
    adapter = make_adapter(handler)
    events = adapter.task_center_events(SID, deadline_seconds=5.0)
    assert events.ok and len(calls) == 1 and len(events.dict["items"]) == 200

    # 首页非 2xx：原样返回非 ok Reply，_session_finished 不误判完成
    monkeypatch.undo()
    handler_fail1, _c = make_events_transport(_updates(500), fail_page=lambda off: off == 0)
    adapter_fail1 = make_adapter(handler_fail1)
    ev1 = adapter_fail1.task_center_events(SID)
    assert not ev1.ok and ev1.status == 500
    assert qwen_tasks._session_finished(adapter_fail1, SID)[0] is False

    # 后续页非 2xx：及时停止并保留已读到的首页条目，不无限重试
    handler_fail2, calls_fail2 = make_events_transport(
        _updates(500), total=10000, fail_page=lambda off: off > 0)
    adapter_fail2 = make_adapter(handler_fail2)
    ev2 = adapter_fail2.task_center_events(SID)
    assert ev2.ok and len(ev2.dict["items"]) == 200 and len(calls_fail2) == 2
