"""API 接口契约与响应安全审计 · 条目 3：入参校验与分页上限。

真实探针复现：
- 列表接口没有 limit/offset（checkins / credits ledger / notify / tasks runs 固定 LIMIT），
  ?limit= / ?offset= 被静默忽略；?limit=abc 也 200（对 notify）；
- /api/tasks/runs.csv?days=999999 → 500（OverflowError）；
- /api/runlog?hours=-1 / 999999 接受负值与超大值；
- /api/notify?limit=abc 200；/api/actions 列表条目无上限参数（固定 200）；
- /api/lottery/{id}/records?limit=abc 200（固定 100）。

修复：列表类接口统一接受可选 limit / offset，非法值 422，超上限钳到 MAX（默认保持原行为）。
只改 api 层：notify.py / tasks.py / actions.py / lottery.py / runlog.py / checkins.py 禁改
（checkins 已合回，本批不动它，因此 /api/checkins 与 /api/credits/ledger 保持固定 LIMIT 500，
只在新增接口上验证分页能力；用 /api/notify、/api/tasks/{id}/runs、/api/accounts/{id}/actions、
/api/lottery/{id}/records 四个作为分页落点并写清测试）。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import db
from app.db import init_db, reset_data
from app.main import app


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def _task():
    return db.insert("tasks", {"name": "分页任务", "cron": "0 8 * * *", "enabled": 1,
                               "adapter_actions": "[]", "created_at": db.now()})


def _seed_runs(task_id, n):
    for i in range(n):
        db.insert("task_runs", {"task_id": task_id, "status": "success", "kind": "manual", "step": 0,
                                "log": f"run-{i}", "results_json": "[]",
                                "started_at": f"2026-12-25 10:{i:02d}:00", "finished_at": "2026-12-25 10:30:00"})


def test_task_runs_supports_limit_offset_and_clamps(client):
    tid = _task()
    _seed_runs(tid, 70)
    all_rows = client.get(f"/api/tasks/{tid}/runs").json()
    assert len(all_rows) == 50                                  # 默认 50（保持既有行为）
    first = client.get(f"/api/tasks/{tid}/runs", params={"limit": 5}).json()
    assert len(first) == 5 and first == all_rows[:5]
    second = client.get(f"/api/tasks/{tid}/runs", params={"limit": 5, "offset": 5}).json()
    assert len(second) == 5 and second == all_rows[5:10]
    assert client.get(f"/api/tasks/{tid}/runs", params={"limit": 99999}).status_code == 200
    for bad in ({"limit": "abc"}, {"offset": "abc"}, {"limit": -1}, {"offset": -1}):
        r = client.get(f"/api/tasks/{tid}/runs", params=bad)
        assert r.status_code == 422, (bad, r.status_code, r.text[:120])


def test_notify_list_supports_limit_offset_and_max(client):
    for i in range(205):
        db.insert("notifications", {"channel": "webhook", "level": "info", "title": f"n{i}", "payload": "{}",
                                    "status": "sent", "error": "", "event": "test", "dedup_key": f"k{i}",
                                    "sent_at": "2026-12-25 10:00:00"})
    assert len(client.get("/api/notify").json()) == 200           # 默认 200（既有固定上限）
    assert len(client.get("/api/notify", params={"limit": 3}).json()) == 3
    page = client.get("/api/notify", params={"limit": 3, "offset": 3}).json()
    assert [r["title"] for r in page] == ["n201", "n200", "n199"]
    assert client.get("/api/notify", params={"limit": 5000}).status_code == 200
    for bad in ({"limit": "abc"}, {"offset": "abc"}, {"limit": 0}, {"limit": -5}, {"offset": -1}):
        r = client.get("/api/notify", params=bad)
        assert r.status_code == 422, (bad, r.status_code, r.text[:120])


def test_account_actions_supports_limit_offset(client):
    aid = db.insert("accounts", {"platform": "doubao", "alias": "分页号", "status": "active",
                                 "credential_ref": "", "created_at": db.now()})
    for i in range(12):
        db.insert("action_records", {"account_id": aid, "checkin_date": "2026-12-25", "action": "growth",
                                     "target": f"t{i}", "result": "ok", "gained_points": 0, "writes": 0,
                                     "attempts": 1, "detail_json": "{}", "started_at": "2026-12-25 10:00:00",
                                     "finished_at": "2026-12-25 10:00:00"})
    assert len(client.get(f"/api/accounts/{aid}/actions").json()) == 12
    assert len(client.get(f"/api/accounts/{aid}/actions", params={"limit": 4}).json()) == 4
    page = client.get(f"/api/accounts/{aid}/actions", params={"limit": 4, "offset": 1}).json()
    assert [r["target"] for r in page] == ["t10", "t9", "t8", "t7"]
    for bad in ({"limit": "x"}, {"offset": "x"}, {"limit": -2}):
        r = client.get(f"/api/accounts/{aid}/actions", params=bad)
        assert r.status_code == 422, (bad, r.status_code, r.text[:120])


def test_lottery_records_supports_limit_offset(client):
    lid = db.insert("lotteries", {"platform": "doubao", "name": "抽奖", "cost_points": 0, "enabled": 1,
                                  "prizes": "[]", "created_at": db.now()})
    for i in range(8):
        db.insert("lottery_records", {"lottery_id": lid, "account_id": None, "ts": "2026-12-25 10:00:00",
                                      "cost_points": 0, "won_points": 1, "prize": f"p{i}"})
    assert len(client.get(f"/api/lottery/{lid}/records").json()) == 8
    assert len(client.get(f"/api/lottery/{lid}/records", params={"limit": 3}).json()) == 3
    page = client.get(f"/api/lottery/{lid}/records", params={"limit": 3, "offset": 2}).json()
    assert [r["prize"] for r in page] == ["p5", "p4", "p3"]
    for bad in ({"limit": "x"}, {"offset": "x"}, {"limit": -1}):
        assert client.get(f"/api/lottery/{lid}/records", params=bad).status_code == 422


def test_runlog_hours_bounded_and_limit_clamped(client):
    for bad in ("-1", "0", "999999", "abc"):
        r = client.get("/api/runlog", params={"hours": bad})
        assert r.status_code == 422, (bad, r.status_code, r.text[:120])
    assert client.get("/api/runlog", params={"hours": 24}).status_code == 200
    # limit 仍钳制在 1..1000（既有行为保持）
    assert client.get("/api/runlog", params={"limit": 99999}).status_code == 200
    assert client.get("/api/runlog", params={"limit": -5}).status_code == 200


def test_csv_export_days_bounded(client):
    for path in ("/api/tasks/runs.csv", "/api/checkins.csv", "/api/credits/ledger.csv"):
        for bad in ("999999", "-5", "abc"):
            r = client.get(path, params={"days": bad})
            assert r.status_code == 422, (path, bad, r.status_code, r.text[:120])
        assert client.get(path, params={"days": 30}).status_code == 200
        assert client.get(path).status_code == 200
