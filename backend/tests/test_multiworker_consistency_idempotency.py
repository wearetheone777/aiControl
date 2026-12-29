"""条目 1：动作幂等键跨实例持久化（先红）。

复现：request_id 的幂等结果原先只在进程内字典，新进程 / 第二个实例用同一 request_id 会再次执行；
现在断言落库后第二个进程直接复用首次结果、不重复执行，过期后允许再次执行，且按 owner 与账号隔离。
"""
import json
import os
import subprocess
import sys
import threading
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.api import actions as actions_api

_SUBPROCESS_SCRIPT = r"""
import json, os, time
os.environ["AICTRL_DATA_DIR"] = os.environ["AICTRL_TEST_DATA_DIR"]
os.environ["AICTRL_SEED"] = "0"
from starlette.testclient import TestClient
from app.main import app
from app.api import actions

marker = os.environ["AICTRL_TEST_MARKER"]
calls = []

def fake_run(account_id, action, opts=None, **kw):
    calls.append(1)
    time.sleep(0.4)
    with open(marker, "a", encoding="utf-8") as f:
        f.write("x")
    return [{"account_id": account_id, "action": action, "target": "tasks", "result": "ok",
             "gained_points": 5, "writes": 1, "message": "ok", "skipped": False, "detail": {}}]

actions._execute = fake_run
with TestClient(app) as c:
    r = c.post(os.environ["AICTRL_TEST_URL"], json=json.loads(os.environ["AICTRL_TEST_BODY"]))
    print("RESULT:" + json.dumps({"status": r.status_code, "body": r.json(), "calls": len(calls)}))
"""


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


def _fake_result(account_id, action):
    return [{"account_id": account_id, "action": action, "target": "tasks", "result": "ok",
             "gained_points": 5, "writes": 1, "message": "ok", "skipped": False, "detail": {}}]


def _subprocess_env(aid, body, marker):
    env = {**os.environ,
           "AICTRL_TEST_DATA_DIR": str(config.DATA_DIR),
           "AICTRL_TEST_MARKER": marker,
           "AICTRL_TEST_URL": f"/api/accounts/{aid}/actions/run",
           "AICTRL_TEST_BODY": json.dumps(body)}
    env.pop("AICTRL_ALLOW_DATA_RESET", None)
    return env


def _subprocess_post(aid, body, marker):
    p = subprocess.run([sys.executable, "-c", _SUBPROCESS_SCRIPT], cwd=str(config.BASE_DIR),
                       env=_subprocess_env(aid, body, marker), capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    line = [x for x in p.stdout.splitlines() if x.startswith("RESULT:")][-1]
    return json.loads(line[len("RESULT:"):])


def test_request_id_is_reused_by_second_process(client, tmp_path, monkeypatch):
    aid = _mock_account()
    calls = []

    def fake_run(account_id, action, opts=None, **kw):
        calls.append((account_id, action))
        return _fake_result(account_id, action)

    monkeypatch.setattr(actions_api, "_execute", fake_run)
    body = {"action": "growth", "items": ["tasks"], "mode": "auto", "request_id": "req-cross-proc-1"}
    first = client.post(f"/api/accounts/{aid}/actions/run", json=body)
    assert first.status_code == 200 and len(calls) == 1

    marker = str(tmp_path / "second_process_calls.txt")
    out = _subprocess_post(aid, body, marker)
    assert out["status"] == 200, out
    assert out["calls"] == 0, "第二个进程不应再次执行同一个 request_id"
    assert not os.path.exists(marker)
    assert out["body"]["data"] == first.json()["data"]
    assert out["body"].get("idempotent") is True


def test_two_processes_racing_same_request_id_execute_once(client, tmp_path):
    aid = _mock_account()
    body = {"action": "growth", "items": ["tasks"], "mode": "auto", "request_id": "req-cross-race-1"}
    marker = str(tmp_path / "race_calls.txt")
    procs = [subprocess.Popen([sys.executable, "-c", _SUBPROCESS_SCRIPT], cwd=str(config.BASE_DIR),
                              env=_subprocess_env(aid, body, marker),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for _ in range(2)]
    outs = []
    for p in procs:
        stdout, stderr = p.communicate(timeout=60)
        assert p.returncode == 0, stderr
        line = [x for x in stdout.splitlines() if x.startswith("RESULT:")][-1]
        outs.append(json.loads(line[len("RESULT:"):]))
    assert [o["status"] for o in outs] == [200, 200]
    assert sum(o["calls"] for o in outs) == 1, f"两个进程各执行了一次: {outs}"
    assert sum(1 for o in outs if o["body"].get("idempotent") is True) == 1
    with open(marker, encoding="utf-8") as f:
        assert f.read().count("x") == 1


def test_same_request_id_expires_after_ttl(client, monkeypatch):
    aid = _mock_account()
    calls = []
    now = [1000.0]

    def fake_run(account_id, action, opts=None, **kw):
        calls.append(1)
        return _fake_result(account_id, action)

    monkeypatch.setattr(actions_api, "_execute", fake_run)
    monkeypatch.setattr(actions_api, "_now", lambda: now[0])
    body = {"action": "growth", "items": ["tasks"], "mode": "auto", "request_id": "req-ttl-1"}
    assert client.post(f"/api/accounts/{aid}/actions/run", json=body).status_code == 200
    again = client.post(f"/api/accounts/{aid}/actions/run", json=body)
    assert len(calls) == 1 and again.json().get("idempotent") is True

    now[0] += 301.0                      # 超过 300 秒 TTL
    fresh = client.post(f"/api/accounts/{aid}/actions/run", json=body)
    assert fresh.status_code == 200
    assert len(calls) == 2, "过了 300 秒 TTL 后同 key 应允许再次执行"
    assert fresh.json().get("idempotent") is not True


def test_same_request_id_scopes_to_owner(client):
    aid = _mock_account()
    calls = []
    key = ("request_id", "req-owner-same", aid, "growth")

    def fake_run():
        calls.append(1)
        return {"ok": True, "message": "done", "data": []}

    with db.owner_scope(1, write_owner=1):
        r1, reused1 = actions_api._run_deduped(key, 300, fake_run, cache=True)
        r1b, reused1b = actions_api._run_deduped(key, 300, fake_run, cache=True)
    with db.owner_scope(2, write_owner=2):
        r2, reused2 = actions_api._run_deduped(key, 300, fake_run, cache=True)
    assert reused1 is False and reused1b is True and r1b == r1
    assert reused2 is False and r2 == r1
    assert len(calls) == 2, "不同 owner 不能互相命中对方的幂等记录"


def test_same_request_id_scopes_to_account(client, monkeypatch):
    aid1 = _mock_account(alias="甲")
    aid2 = _mock_account(alias="乙")
    calls = []

    def fake_run(account_id, action, opts=None, **kw):
        calls.append(account_id)
        return _fake_result(account_id, action)

    monkeypatch.setattr(actions_api, "_execute", fake_run)
    body = {"action": "growth", "items": ["tasks"], "mode": "auto", "request_id": "req-two-accounts-1"}
    r1 = client.post(f"/api/accounts/{aid1}/actions/run", json=body)
    r2 = client.post(f"/api/accounts/{aid2}/actions/run", json=body)
    assert r1.status_code == r2.status_code == 200
    assert len(calls) == 2 and sorted(calls) == sorted([aid1, aid2])
    assert r2.json().get("idempotent") is not True


# ── 共享库的跨进程用例：子进程返回后作废全部缓存连接 ────────────────────────────────
from conftest import drop_all_connections  # noqa: E402


@pytest.fixture(autouse=True)
def _drop_connections_after_child_processes():
    """本文件每条用例都会起子进程跑**同一份** .testdata（跨进程幂等/选举必须共享）。

    子进程退出时 SQLite 会把 -wal/-shm checkpoint 后删除；父进程里调度器等后台线程各自缓存的
    连接仍指着已 unlink 的 wal-index，一写就把 WAL 写花，此后任何连接（含新线程新开的）都报
    database disk image is malformed / disk I/O error（只在 Linux 发生：Windows 上被映射的
    -shm 删不掉，子进程拿不到那把独占锁）。用例结束立刻作废全部连接，下次访问重开一条干净的。
    """
    yield
    drop_all_connections()

