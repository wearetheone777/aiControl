"""API 接口契约与响应安全审计 · 条目 4：重复提交与幂等。

真实探针复现（隔离工作树内）：
1) POST /api/accounts/{id}/actions/run 连点两次（growth/tasks/auto）：
   - 两次都 200 且都真的执行了动作（runner.run_action force=True 绕过当天终态）；
   - 账本出现两条流水（ref_id 尾号 :1 与 :2），action_records attempts=2、gained_points 翻倍
     （探针：ledger [(growth,15,...:1),(growth,15,...:2)] / action_records ok 30 attempts 2）。
   - 同一请求体短时间重复提交 → 重复执行 + 重复记账。
2) 并发两个相同请求同样各执行一遍（探针：calls=2）。
3) POST /api/lottery/{id}/draw 并发重复提交 → run_lottery 被调用 2 次（无账号锁/请求级互斥）。
4) 已成立的：
   - POST /api/tasks/{id}/run 并发第二次 → 409（task_lock，既有 test_second_run_while_busy_is_rejected）；
   - POST /api/checkins/run：run_checkin 有 account_lock + 当天终态幂等，不重复记账；
   - POST /api/accounts/import：credential/identity 判重，不新建第二行。

修复（最小改动、只在 api 层）：
- actions.run_account_action：支持可选 body.request_id（1–80 字符字符串）；
  同一 request_id 在 TTL 内重复提交直接返回首次结果（不再执行）；
- 不带 request_id 时对同一 (account_id, action, opts) 做短 TTL（默认 3 秒）的重复提交去重：
  第一次执行期间/结束后 TTL 内再提交相同请求 → 直接复用首次结果，不二次执行；
- lottery.draw：加进程内 per-(lottery, account) 锁，正在执行时第二次请求 409（不重复抽）；
- 任务运行、签到、导入：只写回归测试固化既有结论（查证成立 / 不成立清单）。

只走 TestClient + 临时库，不联网。
"""
import json
import os
import threading
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import db, security
from app.db import init_db, reset_data
from app.main import app
from app.api import actions as actions_api
from app.api import lottery as lottery_api
from app.services import runner


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def _mock_account(platform="doubao", alias="幂等号"):
    cred = json.dumps({"mock": True, "points": 100, "signin_points": 10})
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(cred), "created_at": db.now()})


# ---------------------------------------------------------------- 复现：连点两次重复记账
def test_same_request_id_returns_first_result_without_reexecuting(client, monkeypatch):
    aid = _mock_account()
    calls = []

    def fake_run(account_id, action, opts=None, **kw):
        calls.append((account_id, action, dict(opts or {}), kw))
        return [{"account_id": account_id, "action": action, "target": "tasks", "result": "ok",
                 "gained_points": 5, "writes": 1, "message": "ok", "skipped": False, "detail": {}}]

    monkeypatch.setattr(actions_api, "_execute", fake_run)
    body = {"action": "growth", "items": ["tasks"], "mode": "auto", "request_id": "req-abc-1"}
    first = client.post(f"/api/accounts/{aid}/actions/run", json=body)
    second = client.post(f"/api/accounts/{aid}/actions/run", json=body)
    assert first.status_code == 200 and second.status_code == 200
    assert len(calls) == 1, "同 request_id 的重复提交不应二次执行"
    assert second.json()["data"] == first.json()["data"]
    assert second.json().get("idempotent") is True
    # 不同 request_id 才重新执行
    third = client.post(f"/api/accounts/{aid}/actions/run", json={**body, "request_id": "req-abc-2"})
    assert third.status_code == 200 and len(calls) == 2


def test_rapid_duplicate_without_request_id_is_deduped(client, monkeypatch):
    """不带 request_id 时短时间重复提交同一请求也不二次执行（进程内短 TTL 去重）。"""
    aid = _mock_account()
    calls = []

    def fake_run(account_id, action, opts=None, **kw):
        calls.append(action)
        return [{"account_id": account_id, "action": action, "target": "tasks", "result": "ok",
                 "gained_points": 5, "writes": 1, "message": "ok", "skipped": False, "detail": {}}]

    monkeypatch.setattr(actions_api, "_execute", fake_run)
    body = {"action": "growth", "items": ["tasks"], "mode": "auto"}
    a = client.post(f"/api/accounts/{aid}/actions/run", json=body)
    b = client.post(f"/api/accounts/{aid}/actions/run", json=body)
    assert a.status_code == b.status_code == 200
    assert len(calls) == 1
    time.sleep(0.01)
    # 不同参数（不同 action）不受影响
    client.post(f"/api/accounts/{aid}/actions/run", json={"action": "checkin"})
    assert calls == ["growth", "checkin"]


def test_concurrent_duplicate_actions_do_not_double_execute(client, monkeypatch):
    aid = _mock_account()
    calls = []
    lock = threading.Lock()

    def fake_run(account_id, action, opts=None, **kw):
        with lock:
            calls.append(action)
        time.sleep(0.35)
        return [{"account_id": account_id, "action": action, "target": "tasks", "result": "ok",
                 "gained_points": 5, "writes": 1, "message": "ok", "skipped": False, "detail": {}}]

    monkeypatch.setattr(actions_api, "_execute", fake_run)
    body = {"action": "growth", "items": ["tasks"], "mode": "auto"}
    statuses = []

    def fire():
        statuses.append(client.post(f"/api/accounts/{aid}/actions/run", json=body).status_code)

    threads = [threading.Thread(target=fire) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(statuses) == [200, 200]
    assert len(calls) == 1, f"并发重复提交执行了 {len(calls)} 次"


# ---------------------------------------------------------------- 复现：抽奖并发重复
def test_lottery_draw_concurrent_duplicate_runs_once(client, monkeypatch):
    aid = _mock_account()
    lid = db.insert("lotteries", {"platform": "doubao", "name": "抽奖", "cost_points": 0, "enabled": 1,
                                  "prizes": json.dumps([{"name": "谢谢参与", "weight": 100}]),
                                  "created_at": db.now()})
    calls = []
    lock = threading.Lock()

    def slow_draw(account_id, lottery):
        with lock:
            calls.append((account_id, lottery["id"]))
        time.sleep(0.35)
        return {"ok": True, "result": "ok", "message": "ok", "prize": "谢谢参与", "won_points": 0,
                "cost_points": 0, "points_before": 100, "points_after": 100}

    monkeypatch.setattr(lottery_api, "run_lottery", slow_draw)
    statuses = []

    def fire():
        statuses.append(client.post(f"/api/lottery/{lid}/draw", params={"account_id": aid}).status_code)

    threads = [threading.Thread(target=fire) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(statuses) == [200, 409], statuses
    assert len(calls) == 1, calls


# ---------------------------------------------------------------- 既有互斥：固化结论
def test_task_run_concurrent_second_is_409(client):
    from app.services import task_service as ts

    tid = db.insert("tasks", {"name": "互斥任务", "cron": "0 8 * * *", "enabled": 1,
                              "adapter_actions": "[]", "created_at": db.now()})
    lock = ts._task_lock(tid)
    assert lock.acquire(blocking=False)
    try:
        r = client.post(f"/api/tasks/{tid}/run")
        assert r.status_code == 409 and "任务正在运行" in r.json()["detail"]
    finally:
        lock.release()
    assert client.post(f"/api/tasks/{tid}/run").status_code == 200


def test_checkin_duplicate_submit_is_idempotent(client):
    aid = _mock_account()
    first = client.post("/api/checkins/run", params={"account_id": aid})
    second = client.post("/api/checkins/run", params={"account_id": aid})
    assert first.status_code == second.status_code == 200
    assert db.scalar("SELECT COUNT(*) FROM checkin_records WHERE account_id = ?", (aid,)) == 1
    ledger = db.all("SELECT reason, change, ref_id FROM point_ledgers WHERE account_id = ? ORDER BY id", (aid,))
    assert [row["reason"] for row in ledger] == ["signin"]
    assert db.scalar("SELECT SUM(gained_points) FROM checkin_records WHERE account_id = ?", (aid,)) == 10
