"""F61 账号回收站：软删除 / 列表隐藏 / 恢复 / 到期彻底删除 / 执行链路隔离。"""
import json
import os
from datetime import timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.main import app
from app.services import checkin_service as cs
from app.services import maintenance


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def add(client, alias="测试号", cred=None, **extra):
    cred = cred or json.dumps({"mock": True, "points": 100, "signin_points": 10})
    r = client.post("/api/accounts", json={"platform": "doubao", "alias": alias,
                                           "credential_ref": cred, **extra})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_delete_is_soft_and_hidden(client):
    aid = add(client, alias="要删的号")
    r = client.delete(f"/api/accounts/{aid}")
    assert r.status_code == 200 and r.json()["ok"]
    assert "回收站" in r.json()["message"]
    # 列表 / 详情 / 批量 都看不到
    assert aid not in [a["id"] for a in client.get("/api/accounts").json()]
    assert client.get(f"/api/accounts/{aid}").status_code == 404
    # 库里行还在，状态与删除时间落在列上
    row = db.one("SELECT * FROM accounts WHERE id = ?", (aid,))
    assert row["status"] == "deleted" and row["deleted_at"] and row["deleted_prev_status"] == "active"
    # 再删同一个 → 常规入口已是 404
    assert client.delete(f"/api/accounts/{aid}").status_code == 404
    # 幂等：直接调 service 也不覆盖删除时间
    first = row["deleted_at"]
    r2 = maintenance.soft_delete(aid)
    assert r2["already"] is True
    assert db.one("SELECT deleted_at FROM accounts WHERE id = ?", (aid,))["deleted_at"] == first


def test_trash_list_restore_flow(client):
    a = add(client, alias="甲")
    b = add(client, alias="乙")
    client.delete(f"/api/accounts/{a}")
    out = client.get("/api/accounts/trash").json()
    assert [x["id"] for x in out] == [a]
    entry = out[0]
    assert entry["alias"] == "甲" and entry["days_left"] == maintenance.TRASH_RETENTION_DAYS
    assert entry["expired"] is False and entry["platform_name"]

    r = client.post(f"/api/accounts/trash/{a}/restore", json={})
    assert r.status_code == 200 and r.json()["ok"]
    assert client.get(f"/api/accounts/{a}").json()["status"] == "active"
    # 不在回收站的恢复 → 422；不存在的 → 404
    assert client.post(f"/api/accounts/trash/{b}/restore", json={}).status_code == 422
    assert client.post("/api/accounts/trash/99999/restore", json={}).status_code == 404


def test_restore_backfills_previous_status(client):
    aid = add(client, alias="失效号")
    db.update("accounts", aid, {"status": "expired"})
    maintenance.soft_delete(aid)
    assert db.one("SELECT deleted_prev_status FROM accounts WHERE id = ?", (aid,))["deleted_prev_status"] == "expired"
    r = client.post(f"/api/accounts/trash/{aid}/restore", json={})
    assert r.json()["status"] == "expired"          # 恢复回删除前的状态，不悄悄复活成 active


def test_expired_trash_purged_on_list(client):
    aid = add(client, alias="陈年旧号")
    maintenance.soft_delete(aid)
    old = (config.now() - timedelta(days=maintenance.TRASH_RETENTION_DAYS + 1)).isoformat(timespec="microseconds")
    db.update("accounts", aid, {"deleted_at": old})
    out = client.get("/api/accounts/trash").json()
    assert out == []                                 # 打开列表时已到期项被彻底删除
    assert db.one("SELECT id FROM accounts WHERE id = ?", (aid,)) is None


def test_purge_keeps_rows_clean(client):
    aid = add(client, alias="带流水的号")
    assert cs.run_checkin(aid)["result"] in ("ok", "already")   # 留下签到记录与积分流水
    assert db.scalar("SELECT COUNT(*) FROM checkin_records WHERE account_id = ?", (aid,)) > 0
    maintenance.soft_delete(aid)
    out = client.get("/api/accounts/trash").json()
    assert out[0]["expired"] is False                # 未到期还能恢复
    assert client.post(f"/api/accounts/trash/{aid}/restore", json={}).status_code == 200
    client.delete(f"/api/accounts/{aid}")
    r = client.post(f"/api/accounts/trash/{aid}/purge", json={})
    assert r.status_code == 200 and r.json()["ok"]
    for table in maintenance.ACCOUNT_ROW_TABLES:
        assert db.scalar(f"SELECT COUNT(*) FROM {table} WHERE account_id = ?", (aid,)) == 0
    assert db.one("SELECT id FROM accounts WHERE id = ?", (aid,)) is None
    # 不在回收站的不能走 purge
    assert client.post(f"/api/accounts/trash/{aid}/purge", json={}).status_code == 404


def test_purge_all(client):
    ids = [add(client, alias=f"号{i}") for i in range(3)]
    for i in ids:
        client.delete(f"/api/accounts/{i}")
    r = client.post("/api/accounts/trash/purge-all", json={})
    assert r.json()["purged"] == 3
    assert client.get("/api/accounts/trash").json() == []
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 0


def test_trashed_excluded_from_counts_groups_and_scheduler(client):
    a, b = add(client, alias="甲", group_name="工作", tags=["主力"]), add(client, alias="乙", group_name="工作")
    client.delete(f"/api/accounts/{b}")
    groups = client.get("/api/accounts/groups").json()
    assert groups["groups"] == [{"name": "工作", "count": 1}]
    dash = client.get("/api/dashboard").json()
    assert dash["accounts"]["total"] == 1 and dash["accounts"]["trashed"] == 1
    # 批量对回收站账号：视为不存在
    r = client.post("/api/accounts/batch", json={"ids": [b], "action": "checkin"}).json()
    assert r["data"][0]["ok"] is False and "不存在" in r["data"][0]["message"]
    # 任务不能绑回收站账号
    r = client.post("/api/tasks", json={"name": "绑回收站", "cron": "0 8 * * *",
                                        "adapter_actions": [{"platform": "doubao", "action": "checkin",
                                                             "account_id": b}]})
    assert r.status_code == 422


def test_run_checkin_refuses_trashed(client):
    aid = add(client, alias="号")
    maintenance.soft_delete(aid)
    assert cs.get_account(aid) is None
    r = cs.run_checkin(aid)
    assert r["result"] in ("failed", "no_account") or "不存在" in (r.get("message") or "")
    # 恢复后可以正常签
    maintenance.restore(aid)
    assert cs.run_checkin(aid)["result"] in ("ok", "already")


def test_purge_expired_service(client):
    a, b = add(client, alias="新删除"), add(client, alias="旧删除")
    maintenance.soft_delete(a)
    maintenance.soft_delete(b)
    old = (config.now() - timedelta(days=maintenance.TRASH_RETENTION_DAYS + 2)).isoformat(timespec="microseconds")
    db.update("accounts", b, {"deleted_at": old})
    r = maintenance.purge_expired_trash()
    assert r["purged"] == 1 and r["ids"] == [b]
    assert db.one("SELECT id FROM accounts WHERE id = ?", (a,)) is not None
    assert db.one("SELECT id FROM accounts WHERE id = ?", (b,)) is None


def test_trend_and_workbench_ignore_trash(client):
    # 合计口径同时排除演示账号：这里用真凭据，验的是「回收站账号不计入合计」这一条
    a = add(client, alias="甲", cred=json.dumps({"token": "t-甲"}))
    b = add(client, alias="乙", cred=json.dumps({"token": "t-乙"}))
    from app.services import credit_service as credits
    credits.snapshot(a, 500, "reported")
    credits.snapshot(b, 300, "reported")
    t = credits.trend(None, 7)
    assert t["current"] == 800
    maintenance.soft_delete(b)
    t = credits.trend(None, 7)
    assert t["current"] == 500                       # 回收站账号不再计入合计
