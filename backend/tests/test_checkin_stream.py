"""F12 批量签到实时进度：/api/checkins/run-stream 每完成一个账号推一条（SSE），不用等全部跑完。"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import db, security
from app.api import checkins
from app.db import init_db, reset_data
from app.main import app
from app.services import checkin_service as cs
from app.services import settings


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def add(alias, status="active"):
    return db.insert("accounts", {"platform": "doubao", "alias": alias, "status": status, "created_at": db.now(),
                                  "credential_ref": security.encrypt(json.dumps({"points": 100, "mock": True}))})


def stream(client, body=None):
    r = client.post("/api/checkins/run-stream", json=body or {})
    assert r.status_code == 200, r.text
    return r, [json.loads(line[5:]) for line in r.text.split("\n\n") if line.startswith("data:")]


def test_stream_reports_accounts_one_by_one(client):
    a, b = add("小A"), add("小B")
    r, events = stream(client, {"ids": [a, b]})
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache"
    assert [e["type"] for e in events] == ["start", "running", "result", "running", "result", "done"]
    assert events[0] == {"type": "start", "total": 2, "queue": [
        {"id": a, "alias": "小A", "platform": "doubao"}, {"id": b, "alias": "小B", "platform": "doubao"}]}
    assert events[1] == {"type": "running", "index": 0, "id": a}
    assert events[2] == {"type": "result", "index": 0, "total": 2, "id": a, "ok": True, "result": "ok",
                         "gained_points": 10, "message": events[2]["message"],
                         "state": "ok", "state_kind": "ok", "state_text": "已签", "retry_at": None}
    assert (events[3]["id"], events[4]["id"], events[4]["ok"]) == (b, b, True)
    assert events[-1] == {"type": "done", "total": 2, "ok": 2}
    assert sorted(x["account_id"] for x in client.get("/api/checkins").json()) == [a, b]    # 记录照常落库


def test_stream_without_ids_runs_all_active_accounts(client):
    a, b, off = add("小A"), add("小B"), add("停用的", status="disabled")
    _, events = stream(client)
    assert [q["id"] for q in events[0]["queue"]] == [a, b]
    assert off not in [e["id"] for e in events if e["type"] in ("running", "result")]
    assert events[-1] == {"type": "done", "total": 2, "ok": 2}


def test_stream_reports_unknown_and_deleted_ids_without_running_them(client):
    a, gone = add("小A"), add("已删除")
    db.update("accounts", gone, {"status": "deleted"})
    _, events = stream(client, {"ids": [a, gone, 999999]})
    assert events[0]["total"] == 3                          # 总数和勾选数对得上
    assert [e["id"] for e in events if e["type"] == "running"] == [a]
    results = {e["id"]: e for e in events if e["type"] == "result"}
    assert results[a]["ok"] is True
    assert (results[gone]["ok"], results[gone]["message"]) == (False, "账号不存在")
    assert (results[999999]["ok"], results[999999]["message"]) == (False, "账号不存在")
    assert events[-1] == {"type": "done", "total": 3, "ok": 1}
    assert [x["account_id"] for x in client.get("/api/checkins").json()] == [a]


def test_stream_runs_a_duplicated_id_once(client):
    a = add("小A")
    _, events = stream(client, {"ids": [a, a]})
    assert events[0]["total"] == 1
    assert [e["type"] for e in events] == ["start", "running", "result", "done"]


@pytest.mark.parametrize("body", [{"ids": "x"}, {"ids": []}, {"ids": [1, "a"]}, {"ids": [None]}])
def test_stream_rejects_bad_ids(client, body):
    r = client.post("/api/checkins/run-stream", json=body)
    assert r.status_code == 422, r.text


def test_stream_keeps_going_when_one_account_raises(client, monkeypatch):
    a, b = add("小A"), add("小B")
    real = cs.run_checkin

    def flaky(account_id, **kw):
        if account_id == a:
            raise RuntimeError("boom")
        return real(account_id, **kw)

    monkeypatch.setattr(cs, "run_checkin", flaky)
    _, events = stream(client, {"ids": [a, b]})
    results = {e["id"]: e for e in events if e["type"] == "result"}
    assert (results[a]["ok"], results[a]["message"]) == (False, "RuntimeError: boom")
    assert results[b]["ok"] is True
    assert events[-1] == {"type": "done", "total": 2, "ok": 1}


def test_stream_waits_between_accounts_like_the_plain_run(client, monkeypatch):
    a, b, c = add("小A"), add("小B"), add("小C")
    settings.update({"checkin_jitter_seconds": 3})
    waits = []
    monkeypatch.setattr(cs, "_sleep", waits.append)       # 不真的等，只记下等了几秒
    _, events = stream(client, {"ids": [a, b, c]})
    assert events[-1] == {"type": "done", "total": 3, "ok": 3}
    assert len(waits) == 2 and all(1 <= s <= 3 for s in waits)    # 只在账号之间等，最后一个之后不等


def test_closing_the_stream_stops_before_the_next_account(client, monkeypatch):
    """浏览器中途断开 = 生成器被关掉：手上的账号跑完就不往下走，没轮到的不执行。"""
    a, b, c = add("小A"), add("小B"), add("小C")
    ran = []
    real = cs.run_checkin
    monkeypatch.setattr(cs, "run_checkin", lambda account_id, **kw: (ran.append(account_id), real(account_id, **kw))[1])
    events = checkins._stream_events([{"id": i, "alias": "", "platform": "", "missing": False} for i in (a, b, c)], None, None)
    assert json.loads(next(events)[5:])["type"] == "start"
    assert json.loads(next(events)[5:])["type"] == "running"     # 第一个账号正要跑
    events.close()
    assert ran == []
    events = checkins._stream_events([{"id": i, "alias": "", "platform": "", "missing": False} for i in (a, b, c)], None, None)
    for _ in range(3):
        next(events)                                             # start / running / result：第一个跑完
    events.close()
    assert ran == [a]


def test_stream_rejects_too_many_ids(client):
    """ids 数组有长度上限（200），防止一次批量把服务拖住。"""
    r = client.post("/api/checkins/run-stream", json={"ids": list(range(1, 202))})
    assert r.status_code == 422 and "200" in r.json()["detail"]
    assert client.post("/api/checkins/run-stream", json={"ids": list(range(1, 201))}).status_code == 200
