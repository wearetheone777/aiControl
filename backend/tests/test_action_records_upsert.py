"""action_records 幂等写入 + 千问任务中心 run-all 不因单账号失败而中断。

老缺陷（2026-12-29 现场）：POST /api/qwenwork/task-center/run-all 在「账号任务全部跑完后的收尾写库」处
抛 sqlite3.IntegrityError:

    UNIQUE constraint failed: action_records.account_id, action_records.checkin_date,
    action_records.action, action_records.target

整个请求 500，排在后面的账号一个都没轮到执行（当天 #39 三项跑完收尾炸掉，#46 完全没跑；
日志里 12-25 / 12-27 / 12-28 同样炸过，不是当天引入）。

成因：千问任务中心自己（app/services/qwen_tasks.py::_sync_action_record）在任务跑完时已经写过一条
action_records，而 runner 收尾（app/services/runner.py::_save）拿的是「本次运行开始前」的快照，
快照里没有这行 → 直接 INSERT → 撞唯一键。

口径：同一天同一 (账号, 动作, 目标) 只留一行；重复执行更新结果 / 耗时 / 时间戳，不插新行；
积分与写入次数取「已有值与本次值的较大者」——既不重复累加（同一次奖励不记两遍），
也不抹掉别的路径先写下的收益。其它异常照抛，不静默吞。

全部用夹具 / monkeypatch，不对真实平台发任何请求。
"""
import json
import os
import sqlite3

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters.base import AdapterResult
from app.db import init_db, reset_data
from app.main import app
from app.services import checkin_service as cs
from app.services import qwen_tasks, runner

CRED = {"token": "test-token", "edition": "cn"}


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


def add_account(alias="千问办公测试号"):
    return db.insert("accounts", {
        "platform": "qwenwork", "alias": alias, "status": "active",
        "credential_ref": security.encrypt(json.dumps(CRED)), "created_at": db.now()})


def qwen_rows(account_id, todays=None):
    todays = todays or config.today().isoformat()
    return db.all("SELECT * FROM action_records WHERE account_id = ? AND checkin_date = ? "
                  "AND action = 'qwen_tasks' ORDER BY id", (account_id, todays))


def fake_run_account(account_id, opts=None):
    """模拟千问任务中心：它自己先把结果同步进 action_records，再把任务结果交回 runner 收尾。

    真实链路就是这样：run_account 内部 _sync_action_record 先落一行 action_records，
    runner._qwen_tasks 随后对同一个 (账号, 日期, 动作, 目标) 再落一次。
    """
    todays = config.today().isoformat()
    qwen_tasks._sync_action_record(account_id, todays, "rw_1", status="done", name="任务一",
                                   reward=30, consumed=0.42, net=29.58, model="flash",
                                   session_id="sess-1", message="完成，+30 积分")
    return [{"account_id": account_id, "alias": "", "platform": "qwenwork", "action": "qwen_tasks",
             "target": "rw_1", "target_name": "任务一", "result": "ok", "gained_points": 30,
             "writes": 2, "attempts": 1, "code": "", "retry_after": 0, "checkin_after": "",
             "message": "完成，+30 积分", "skipped": False,
             "detail": {"model": "flash", "consumed_points": 0.42, "reward_points": 30,
                        "net_points": 29.58, "session_id": "sess-1", "task_id": "rw_1"}}]


# ------------------------------------------------------------------ 幂等写入
def test_duplicate_action_record_write_updates_in_place():
    """同账号 / 同日期 / 同动作 / 同目标重复写：不报错、行数不变、结果被更新。"""
    account_id = add_account()
    account = cs.get_account(account_id)
    todays = config.today().isoformat()
    ok = AdapterResult(result="ok", gained_points=30, writes=2, message="完成，+30 积分",
                        detail={"model": "flash", "reward_points": 30})
    runner._save(account, None, todays, "qwen_tasks", "rw_1", "任务一", ok, 1, ledger=False)
    again = AdapterResult(result="failed", gained_points=0, writes=0, message="重跑失败")
    runner._save(account, None, todays, "qwen_tasks", "rw_1", "任务一", again, 1, ledger=False)

    rows = qwen_rows(account_id)
    assert len(rows) == 1                      # 没插出第二行
    assert rows[0]["result"] == "failed"        # 结果按最近一次执行更新
    assert rows[0]["gained_points"] == 30       # 积分不重复累加，也不被后一次抹掉
    assert rows[0]["finished_at"]


def test_runner_qwen_task_survives_double_write(monkeypatch):
    """老缺陷的复现入口：任务中心自己写过一条，runner 收尾再写一次不能炸。"""
    account_id = add_account()
    monkeypatch.setattr(qwen_tasks, "run_account", fake_run_account)
    units = runner.run_action(account_id, "qwen_tasks", {}, force=True)
    assert [u["result"] for u in units] == ["ok"]
    rows = qwen_rows(account_id)
    assert len(rows) == 1
    assert rows[0]["result"] == "ok" and rows[0]["gained_points"] == 30
    detail = db.loads(rows[0]["detail_json"], {})
    assert detail.get("net_points") == pytest.approx(29.58)   # 任务中心写下的净额没被收尾覆盖掉


def test_multi_mode_action_record_keeps_account_owner(monkeypatch):
    """multi 下代跑（管理员会话）时，动作记录仍归账号属主，不能落 owner_id=0。

    新写路径用的是原生 INSERT + ON CONFLICT（owner 重写会补 owner_id 列），这里守住归属。
    """
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    owner = 2
    with db.owner_scope(owner, write_owner=owner):
        account_id = db.insert("accounts", {
            "platform": "qwenwork", "alias": "千问办公测试号", "status": "active",
            "credential_ref": security.encrypt(json.dumps(CRED)), "created_at": db.now()})
    account = cs.get_account(account_id)
    res = AdapterResult(result="ok", gained_points=30, writes=1, message="完成")
    with db.owner_scope(None, write_owner=1):          # 管理员代跑
        runner._save(account, None, config.today().isoformat(), "qwen_tasks", "rw_1", "任务一",
                     res, 1, ledger=False)
    with db.owner_scope(None):
        row = db.one("SELECT owner_id FROM action_records WHERE account_id = ?", (account_id,))
    assert row is not None and int(row["owner_id"]) == owner


# ------------------------------------------------------------------ run-all 不中断
def test_run_all_runs_every_account(monkeypatch):
    """run-all 要把所有千问账号都轮到，每个账号都有动作记录。"""
    monkeypatch.setattr(qwen_tasks, "run_account", fake_run_account)
    first = add_account("号一")
    second = add_account("号二")
    with TestClient(app) as client:
        r = client.post("/api/qwenwork/task-center/run-all", json={})
    assert r.status_code == 200
    data = r.json()
    assert len(qwen_rows(first)) == 1 and len(qwen_rows(second)) == 1
    assert {u["account_id"] for u in data["data"]} == {first, second}
    assert data["errors"] == []          # 两个账号的收尾写库都没炸


def test_run_all_continues_after_one_account_write_failure(monkeypatch):
    """一个账号收尾写库抛异常（非唯一键），不能拖停后面的账号。"""
    first = add_account("号一")
    second = add_account("号二")

    def boom(account_id, opts=None):
        if account_id == first:
            raise sqlite3.OperationalError("disk I/O error")
        return fake_run_account(account_id, opts)

    monkeypatch.setattr(qwen_tasks, "run_account", boom)
    with TestClient(app) as client:
        r = client.post("/api/qwenwork/task-center/run-all", json={})
    assert r.status_code == 200                      # 不是 500
    data = r.json()
    assert len(qwen_rows(second)) == 1               # 后面的账号照跑照写
    assert data["errors"] and data["errors"][0]["account_id"] == first
    assert any(u["account_id"] == first and u["result"] == "failed" for u in data["data"])
