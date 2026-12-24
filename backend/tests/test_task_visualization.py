"""任务可视化统一总览 + 成长任务执行历史 + 千问全部执行：服务与接口测试。

全部本地构造（成长任务扫描 / 执行用 monkeypatch），不联网、不碰真实账号库。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-tv")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import growth_center, qwen_tasks, runner, xhx_tasks


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    growth_center.clear_cache()
    yield
    growth_center.clear_cache()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        growth_center.clear_cache()
        yield c


def add_account(platform, alias, status="active"):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": status,
                                  "credential_ref": security.encrypt(json.dumps({"mock": True})),
                                  "created_at": db.now()})


def test_visualization_overview_normalizes_three_platforms(client, monkeypatch):
    wb = add_account("workbuddy", "WB 甲")
    qw = add_account("qwenwork", "千问甲")
    xh = add_account("xiaohuanxiong", "小浣熊甲")
    today = config.today().isoformat()

    def fake_tasks(refresh=False, days=7):
        return {"fetched_at": "2026-12-24T04:00:00", "days": days, "note": "只读扫描", "accounts": [{
            "account_id": wb, "alias": "WB 甲", "status": "active", "ok": True, "intl": True,
            "fetched_at": "2026-12-24T04:00:00",
            "summary": {"total": 2, "claimable": 1, "to_accept": 0, "in_progress": 1, "claimed": 0, "locked": 0},
            "tasks": [
                {"code": "first_buddy", "title": "领养第一只 Buddy", "state": "claimable", "claimable": True,
                 "to_accept": False, "current": 1, "target": 1, "progress_known": True, "reward_credit": 100,
                 "reward_energy": 0, "reward_buddy": False, "guidance": "已完成，可一键领奖", "description": "",
                 "source": "default"},
                {"code": "chat_5", "title": "对话 5 次", "state": "in_progress", "claimable": False,
                 "to_accept": False, "current": 2, "target": 5, "progress_known": True, "reward_credit": 0,
                 "reward_energy": 20, "reward_buddy": False, "guidance": "需要在客户端真实完成",
                 "description": "", "source": "default"}],
            "runs": [{"target": "tasks", "name": "任务领奖", "result": "ok", "status_label": "已完成",
                      "points": 100, "reward_label": "+100 积分", "time": "2026-12-24T04:05:00",
                      "message": "任务领奖完成", "attempts": 1, "code": ""}],
            "history": [{"date": today, "done": 1, "failed": 0, "points": 100, "items": []}],
        }]}

    monkeypatch.setattr(growth_center, "tasks_overview", fake_tasks)
    monkeypatch.setattr(growth_center, "travel_overview",
                        lambda refresh=False: {"accounts": [{"account_id": wb, "ok": True, "state": "idle",
                                                             "buddy_name": "咪咪"}]})

    qwen_tasks.save_record(qw, today, "rw_1", task_name="任务一", status="done", reward_points=30,
                           consumed_points=0.4, net_points=29.6, model="flash", session_id="s1",
                           finished_at=today + "T01:00:00", message="完成")
    qwen_tasks.save_record(qw, today, "rw_2", task_name="任务二", status="failed", reward_points=30,
                           consumed_points=0.0, net_points=0.0, model="flash", message="会话失败")
    xhx_tasks._save_record(xh, today, "daily_points", "done", points=300, message="今日每日积分已到账")
    xhx_tasks._save_record(xh, today, "community_daily", "manual", message="需在桌面端完成")

    r = client.get("/api/task-visualization?days=7")
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True and data["date"] == today and data["days"] == 7
    assert [p["key"] for p in data["platforms"]] == ["workbuddy", "qwenwork", "xiaohuanxiong"]
    by = {p["key"]: p for p in data["platforms"]}

    wbp = by["workbuddy"]
    assert wbp["account_count"] == 1 and wbp["summary"]["claimable"] == 1
    assert wbp["summary"]["tasks"] == 2 and wbp["summary"]["today_runs"] == 1
    assert wbp["summary"]["today_done"] == 1 and wbp["summary"]["today_points"] == 100
    acct = wbp["accounts"][0]
    assert acct["id"] == wb and acct["travel"]["buddy_name"] == "咪咪"
    t0, t1 = acct["tasks"]
    assert t0["status_label"] == "可领取" and t0["reward_label"] == "+100 积分"
    # 平台任务清单不带逐任务完成时间：没有执行记录可回填时时间给读取时刻，并标成 fetched（面板显示「本次读取」）
    assert t0["progress"] == "1/1" and t0["time"] == "2026-12-24T04:00:00"
    assert t0["time_source"] == "fetched" and t1["time_source"] == "fetched"
    assert t1["status_label"] == "进行中" and t1["reward_label"] == "+20 能量"
    assert acct["runs"][0]["status_label"] == "已完成" and acct["history"][0]["date"] == today

    qwp = by["qwenwork"]
    assert qwp["summary"]["tasks"] == 2 and qwp["summary"]["done"] == 1 and qwp["summary"]["failed"] == 1
    # 汇总口径与千问平台接口一致：获得积分只算已完成任务（失败任务的 30 只是名义值，没到账）
    assert qwp["summary"]["reward"] == 30 and qwp["summary"]["net"] == pytest.approx(29.6)
    qov = client.get("/api/qwenwork/task-center?days=7").json()
    assert qwp["summary"]["tasks"] == qov["summary"]["today"]["tasks"]
    assert qwp["summary"]["done"] == qov["summary"]["today"]["done"]
    assert qwp["summary"]["reward"] == qov["summary"]["today"]["reward"]
    assert qwp["summary"]["consumed"] == qov["summary"]["today"]["consumed"]
    assert qwp["summary"]["net"] == qov["summary"]["today"]["net"]
    assert qwp["accounts"][0]["summary"]["reward"] == qov["summary"]["today"]["reward"]
    qa = qwp["accounts"][0]
    assert qa["id"] == qw and len(qa["tasks"]) == 2
    qdone = next(t for t in qa["tasks"] if t["name"] == "任务一")
    assert qdone["status_label"] == "已完成" and qdone["reward_label"] == "+30 积分"
    assert qdone["model"] == "flash" and qdone["points"] == 30
    assert qwp["history"][0]["date"] == today

    xhp = by["xiaohuanxiong"]
    assert xhp["summary"]["tasks"] == 2 and xhp["summary"]["done"] == 1 and xhp["summary"]["manual"] == 1
    assert xhp["summary"]["points"] == 300
    xa = xhp["accounts"][0]
    assert xa["id"] == xh and len(xa["tasks"]) == 2
    labels = {t["name"]: t["status_label"] for t in xa["tasks"]}
    assert labels == {"每日积分": "已完成", "社区今日打卡": "需人工"}
    assert xa["history"][0]["date"] == today

    # 平台筛选只算一个平台；不存在的平台返回空数组
    only = client.get("/api/task-visualization?days=7&platform=qwenwork").json()
    assert [p["key"] for p in only["platforms"]] == ["qwenwork"]
    assert client.get("/api/task-visualization?platform=nope").json()["platforms"] == []


def test_growth_tasks_api_adds_runs_and_history(client, monkeypatch):
    acc = add_account("workbuddy", "WB 乙")
    today = config.today().isoformat()

    class FakeAdapter:
        def growth_tasks(self):
            return {"ok": True, "tasks": [{"code": "a", "title": "任务A", "state": "claimable",
                                           "claimable": True, "to_accept": False, "current": 1, "target": 1,
                                           "progress_known": True, "reward_credit": 50, "reward_energy": 0,
                                           "reward_buddy": False, "guidance": "", "description": "",
                                           "source": "default"}],
                    "summary": {"total": 1, "claimable": 1}, "errors": [], "intl": False, "fetched_at": "t"}

    monkeypatch.setattr(growth_center.channel_service, "http_adapter", lambda row, **kw: FakeAdapter())
    db.insert("action_records", {"account_id": acc, "checkin_date": today, "action": "growth",
                                 "target": "tasks", "result": "ok", "gained_points": 50, "writes": 1,
                                 "attempts": 1, "code": "",
                                 "detail_json": json.dumps({"name": "任务领奖", "message": "任务领奖完成"}),
                                 "started_at": db.now(), "finished_at": db.now()})
    data = client.get("/api/growth/tasks?days=7").json()
    assert data["days"] == 7
    item = data["accounts"][0]
    assert item["runs"][0]["name"] == "任务领奖" and item["runs"][0]["status_label"] == "已完成"
    assert item["runs"][0]["points"] == 50
    assert item["history"][0]["date"] == today and item["history"][0]["done"] == 1


def test_qwen_run_all_executes_every_active_account(client, monkeypatch):
    a1 = add_account("qwenwork", "千问一")
    a2 = add_account("qwenwork", "千问二")
    calls = []

    def fake_run(account_id, action, opts, force=False):
        calls.append((account_id, action, opts, force))
        return [{"action": "qwen_tasks", "target": "rw_1", "result": "ok", "gained_points": 30}]

    monkeypatch.setattr(runner, "run_action", fake_run)
    out = client.post("/api/qwenwork/task-center/run-all", json={}).json()
    assert out["ok"] is True and len(out["data"]) == 2
    assert [c[0] for c in calls] == [a1, a2]
    assert all(c[1] == "qwen_tasks" and c[3] is True for c in calls)
    # 参数校验与单账号接口的老约定不变
    assert client.post("/api/qwenwork/task-center/run-all", json={"max_tasks": 99}).status_code == 422
    assert client.post("/api/qwenwork/task-center/run", json={}).status_code == 422


def test_workbuddy_task_time_backfilled_from_growth_action_records(client, monkeypatch):
    """WorkBuddy 平台任务清单不带逐任务完成时间：能从成长中心 action_records 的 notes 回填的用记录时间，
    回填不到的任务给读取时刻并标 fetched，不伪装成完成时间。"""
    acc = add_account("workbuddy", "WB 丙")
    today = config.today().isoformat()

    class FakeAdapter:
        def growth_tasks(self):
            return {"ok": True, "tasks": [
                {"code": "first_buddy", "title": "领养第一只 Buddy", "state": "claimed", "claimable": False,
                 "to_accept": False, "current": 1, "target": 1, "progress_known": True, "reward_credit": 100,
                 "reward_energy": 0, "reward_buddy": False, "guidance": "", "description": "", "source": "default"},
                {"code": "chat_5", "title": "对话 5 次", "state": "in_progress", "claimable": False,
                 "to_accept": False, "current": 2, "target": 5, "progress_known": True, "reward_credit": 0,
                 "reward_energy": 20, "reward_buddy": False, "guidance": "", "description": "", "source": "default"}],
                "summary": {"total": 2, "claimable": 0, "to_accept": 0, "in_progress": 1, "claimed": 1, "locked": 0},
                "errors": [], "intl": False, "fetched_at": "2026-12-24T04:00:00"}

    monkeypatch.setattr(growth_center.channel_service, "http_adapter", lambda row, **kw: FakeAdapter())
    db.insert("action_records", {
        "account_id": acc, "checkin_date": today, "action": "growth", "target": "tasks", "result": "ok",
        "gained_points": 100, "writes": 1, "attempts": 1, "code": "",
        "detail_json": json.dumps({"name": "任务领奖", "notes": ["「领养第一只 Buddy」+100 积分"],
                                   "message": "任务领奖完成"}, ensure_ascii=False),
        "started_at": "2026-12-24T02:10:00", "finished_at": "2026-12-24T02:11:00"})

    data = client.get("/api/growth/tasks?days=7").json()
    by_code = {t["code"]: t for t in data["accounts"][0]["tasks"]}
    assert by_code["first_buddy"]["done_at"] == "2026-12-24T02:11:00"
    assert by_code["chat_5"]["done_at"] == ""
    assert data["accounts"][0]["history"][0]["total"] == 1

    tv = client.get("/api/task-visualization?days=7&platform=workbuddy&refresh=1").json()["platforms"][0]
    tt = {t["code"]: t for t in tv["accounts"][0]["tasks"]}
    assert tt["first_buddy"]["time"] == "2026-12-24T02:11:00" and tt["first_buddy"]["time_source"] == "record"
    assert tt["chat_5"]["time"] == "2026-12-24T04:00:00" and tt["chat_5"]["time_source"] == "fetched"


def test_qwen_intl_account_marked_unsupported(client):
    """千问办公国际版没核对过任务中心（不记录）：两侧接口都要带说明，前端据此标注而不是显示空记录。"""
    cn = add_account("qwenwork", "千问国内")
    intl = db.insert("accounts", {"platform": "qwenwork", "alias": "千问国际", "status": "active",
                                   "credential_ref": security.encrypt(json.dumps({"token": "t", "edition": "intl"})),
                                   "created_at": db.now()})
    ov = client.get("/api/qwenwork/task-center").json()
    by = {a["id"]: a for a in ov["accounts"]}
    assert by[cn]["edition"] == "cn" and by[cn]["task_center_supported"] is True and by[cn]["note"] == ""
    assert by[intl]["edition"] == "intl" and by[intl]["task_center_supported"] is False
    assert "国际版" in by[intl]["note"]
    tv = client.get("/api/task-visualization?platform=qwenwork").json()["platforms"][0]
    tva = {a["id"]: a for a in tv["accounts"]}
    assert tva[intl]["task_center_supported"] is False and tva[intl]["note"] == by[intl]["note"]
    assert tva[intl]["tasks"] == []
