"""条目 1：跨用户数据越权读取回归。

建两个用户各造一份数据（账号/凭据、签到记录、积分流水、任务、任务运行日志），
验证用户 B 无法通过接口或服务层读到用户 A 的任何数据。多用户系统里越权读取
比功能 bug 更严重，本文件锁定 db_scope owner 过滤在五类业务数据上都生效。
"""
import json
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.main import build_app
from app.services import auth


@pytest.fixture(autouse=True)
def _force_multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    monkeypatch.setattr(config, "LOGIN_FAIL_THRESHOLD", 3)
    monkeypatch.setattr(config, "LOGIN_LOCKOUT_SECONDS", 60)


@pytest.fixture()
def client():
    auth._failed.clear()
    auth._locked.clear()
    init_db()
    with TestClient(build_app()) as c:
        reset_data()
        yield c


def _init(c, username="admin", password="Admin@123"):
    r = c.post("/api/auth/init", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _login(c, username, password):
    return c.post("/api/auth/login", json={"username": username, "password": password})


def _hdr(token):
    return {"Authorization": "Bearer " + token}


def _make_user(c, admin, username, password):
    r = c.post("/api/admin/users", json={"username": username, "password": password, "role": "user"},
               headers=_hdr(admin))
    assert r.status_code == 200, r.text
    return r.json()


def _seed_alice_data(c, ta, alice_id):
    """alice 建账号（含凭据）+ 任务，并直接写签到/积分流水/任务运行日志。"""
    cred = json.dumps({"points": 100, "mock": True, "secret": "alice-cred"})
    r = c.post("/api/accounts", json={"platform": "doubao", "alias": "alice-acct", "credential_ref": cred},
               headers=_hdr(ta))
    assert r.status_code == 200, r.text
    acct_id = r.json()["id"]
    r = c.post("/api/tasks", json={"name": "alice-task", "cron": "0 8 * * *"},
               headers=_hdr(ta))
    assert r.status_code == 200, r.text
    task_id = r.json()["id"]
    # 直接在 alice 的 owner 作用域里写子表数据（签到/积分流水/任务运行日志）
    with db.owner_scope(alice_id, write_owner=alice_id):
        db.insert("checkin_records", {"account_id": acct_id, "checkin_date": "2026-12-25",
                                      "result": "ok", "gained_points": 10, "points_before": 0,
                                      "points_after": 10, "streak_days": 1})
        db.insert("point_ledgers", {"account_id": acct_id, "ts": db.now(), "change": 10,
                                    "balance_after": 10, "reason": "signin"})
        db.insert("task_runs", {"task_id": task_id, "status": "success", "kind": "schedule",
                                 "log": "alice ran", "results_json": "[]"})
    return acct_id, task_id


def test_cross_user_read_blocked_for_all_business_data(client):
    """B 读不到 A 的账号、凭据、签到、积分流水、任务、任务运行日志。"""
    admin = _init(client)
    alice = _make_user(client, admin, "alice", "Alice@123")
    bob = _make_user(client, admin, "bob", "Bob@123")
    ta = _login(client, "alice", "Alice@123").json()["token"]
    tb = _login(client, "bob", "Bob@123").json()["token"]
    acct_id, task_id = _seed_alice_data(client, ta, alice["id"])

    # --- 接口层：B 的各类读取都拿不到 A 的数据 ---
    # 账号列表
    assert client.get("/api/accounts", headers=_hdr(tb)).json() == []
    # 账号详情（含凭据字段）
    assert client.get(f"/api/accounts/{acct_id}", headers=_hdr(tb)).status_code == 404
    # 签到记录
    assert client.get("/api/checkins", headers=_hdr(tb)).json() in ([], {"items": []}) or \
        client.get("/api/checkins", headers=_hdr(tb)).json().get("items", []) == []
    # 积分流水
    ledger = client.get("/api/credits/ledger", headers=_hdr(tb))
    assert ledger.status_code == 200
    assert ledger.json() in ([], {"items": []}) or ledger.json().get("items", []) == []
    # 任务列表 / 任务详情 / 任务运行日志
    assert client.get("/api/tasks", headers=_hdr(tb)).json() in ([], {"items": []}) or \
        client.get("/api/tasks", headers=_hdr(tb)).json().get("items", []) == []
    assert client.get(f"/api/tasks/{task_id}", headers=_hdr(tb)).status_code == 404
    assert client.get(f"/api/tasks/{task_id}/runs", headers=_hdr(tb)).status_code == 404

    # --- 服务层：B 的 owner 作用域下直查五类表都查不到 A 的行 ---
    with db.owner_scope(bob["id"], write_owner=bob["id"]):
        assert db.all("SELECT id FROM accounts") == []
        assert db.all("SELECT id FROM checkin_records") == []
        assert db.all("SELECT id FROM point_ledgers") == []
        assert db.all("SELECT id FROM tasks") == []
        assert db.all("SELECT id FROM task_runs") == []

    # 对照：A 自己的 owner 作用域下能读到自己的全部数据
    with db.owner_scope(alice["id"], write_owner=alice["id"]):
        assert len(db.all("SELECT id FROM accounts")) == 1
        assert len(db.all("SELECT id FROM checkin_records")) == 1
        assert len(db.all("SELECT id FROM point_ledgers")) == 1
        assert len(db.all("SELECT id FROM tasks")) == 1
        assert len(db.all("SELECT id FROM task_runs")) == 1

    # 对照：管理员能看到全部
    assert len(client.get("/api/accounts", headers=_hdr(admin)).json()) == 1


# ---------------------------------------------------------------- 全局搜索 / 作业清单（端到端演练发现）
def _search(c, token, q):
    r = c.get("/api/search", params={"q": q, "limit": 20}, headers=_hdr(token))
    assert r.status_code == 200, r.text
    return r.json()


def test_global_search_never_returns_another_users_rows(client):
    """F71 全局搜索：任务、通知两组查询的 WHERE 是 `a LIKE ? OR b LIKE ?`，
    任一分支命中都不能把别人的行带出来；自己的行照常搜得到（对照）。"""
    admin = _init(client)
    alice = _make_user(client, admin, "alice", "Alice@123")
    bob = _make_user(client, admin, "bob", "Bob@123")
    ta = _login(client, "alice", "Alice@123").json()["token"]
    tb = _login(client, "bob", "Bob@123").json()["token"]
    ids = {}
    for name, token, owner, cron in (("alice", ta, alice["id"], "0 8 * * *"), ("bob", tb, bob["id"], "30 6 * * *")):
        r = client.post("/api/tasks", json={"name": f"{name}-private-task", "cron": cron}, headers=_hdr(token))
        assert r.status_code == 200, r.text
        with db.owner_scope(owner, write_owner=owner):
            db.insert("notifications", {"channel": "webhook", "level": "info", "title": f"{name}-private-title",
                                        "payload": f"{name}-private-body", "status": "sent", "event": "test",
                                        "dedup_key": f"search-{name}"})
            note_id = db.one("SELECT id FROM notifications WHERE dedup_key = ?", (f"search-{name}",))["id"]
        ids[name] = {"task": r.json()["id"], "note": note_id, "cron": cron}

    for me, other, token in (("alice", "bob", ta), ("bob", "alice", tb)):
        for q in (f"{other}-private", ids[other]["cron"], f"{other}-private-body"):
            data = _search(client, token, q)
            assert ids[other]["task"] not in {t["id"] for t in data["tasks"]}, (me, q, data["tasks"])
            assert ids[other]["note"] not in {n["id"] for n in data["notifications"]}, (me, q, data["notifications"])
            assert f"{other}-private" not in json.dumps({k: v for k, v in data.items() if k != "q"},
                                                       ensure_ascii=False), (me, q)      # q 是回显的查询词，不算
        # 对照：自己的搜得到，而且只有自己的
        mine = _search(client, token, f"{me}-private")
        assert ids[me]["task"] in {t["id"] for t in mine["tasks"]}
        assert ids[me]["note"] in {n["id"] for n in mine["notifications"]}
        assert ids[other]["task"] not in {t["id"] for t in mine["tasks"]}
    # 对照：管理员搜得到两个人的
    everything = _search(client, admin, "-private")
    assert {ids["alice"]["task"], ids["bob"]["task"]} <= {t["id"] for t in everything["tasks"]}


def test_job_list_only_shows_own_task_jobs(client):
    """/api/tasks/jobs/now：调度器是全局的，但普通用户只看得到自己的任务作业；管理员看全部（对照）。"""
    admin = _init(client)
    _make_user(client, admin, "alice", "Alice@123")
    _make_user(client, admin, "bob", "Bob@123")
    ta = _login(client, "alice", "Alice@123").json()["token"]
    tb = _login(client, "bob", "Bob@123").json()["token"]
    jobs_of = {}
    for name, token in (("alice", ta), ("bob", tb)):
        r = client.post("/api/tasks", json={"name": f"{name}-job-task", "cron": "0 8 * * *"}, headers=_hdr(token))
        assert r.status_code == 200, r.text
        jobs_of[name] = f"task_{r.json()['id']}"

    def jobs(token):
        r = client.get("/api/tasks/jobs/now", headers=_hdr(token))
        assert r.status_code == 200, r.text
        return {job["id"] for job in r.json()["jobs"]}

    assert jobs_of["alice"] in jobs(ta) and jobs_of["bob"] not in jobs(ta)
    assert jobs_of["bob"] in jobs(tb) and jobs_of["alice"] not in jobs(tb)
    assert {jobs_of["alice"], jobs_of["bob"]} <= jobs(admin)


# ---------------------------------------------------------------- 永久回归：WHERE 里的顶层 OR 不能绕过 owner 过滤
def test_top_level_or_never_bypasses_owner_filter_through_db_layer(client):
    """2026-12-27 演练漏洞的永久回归，防的是「有人把 owner 注入改回去」。

    db_scope 注入 owner 条件时写成 `WHERE owner AND a OR b` 的话，AND 比 OR 优先，b 分支完全不看 owner：
    /api/search 的任务、通知两组查询（多处 `LIKE ? OR ...`）就这样把别人的行搜了出来。
    这里不走接口，直接经真实 db 层执行带顶层 OR 的 SELECT / UPDATE / DELETE——每个分支都同时命中两个人的行——
    断言只能看到 / 改到 / 删到自己名下的。只认行为不认 SQL 文本，注入器以后怎么改写都拦得住。"""
    admin = _init(client)
    alice = _make_user(client, admin, "alice", "Alice@123")
    bob = _make_user(client, admin, "bob", "Bob@123")
    ids = {}
    for user, tag in ((alice, "alice"), (bob, "bob")):
        with db.owner_scope(user["id"], write_owner=user["id"]):
            for kind in ("alpha", "beta"):
                ids[f"{tag}-{kind}"] = db.insert(
                    "notifications", {"channel": "webhook", "level": "info", "title": f"{tag}-{kind}", "payload": "正文",
                                      "status": "sent", "event": "test", "dedup_key": f"or-{tag}-{kind}"})
            # 任务停用：只为搜到行，不让调度器给它们挂作业
            db.insert("tasks", {"name": f"{tag}-alpha", "cron": "0 8 * * *", "enabled": 0})
            db.insert("tasks", {"name": f"{tag}-other", "cron": "30 6 * * *", "enabled": 0})

    def as_alice():
        return db.owner_scope(alice["id"], write_owner=alice["id"])

    def notes_now() -> dict:
        """不带作用域（管理员读全部）看两个人的通知行现在什么样。"""
        with db.owner_scope(None):
            return {r["id"]: (r["status"], r["error"]) for r in db.all("SELECT id, status, error FROM notifications")}

    alice_rows, bob_rows = ("alice-alpha", "alice-beta"), ("bob-alpha", "bob-beta")
    with as_alice():
        # SELECT：和 search.py 同形的两组查询。%alpha%、「正文」、%30 6% 每一支都同时命中两个人的行
        tasks = db.all("SELECT id, name FROM tasks WHERE name LIKE ? ESCAPE '\\' OR cron LIKE ? ESCAPE '\\' "
                       "ORDER BY id DESC LIMIT ?", ("%alpha%", "%30 6%", 20))
        assert [t["name"] for t in tasks] == ["alice-other", "alice-alpha"]      # 命中 alice 的两行，bob 的两行不在
        notes = db.all("SELECT id FROM notifications WHERE title LIKE ? ESCAPE '\\' OR payload LIKE ? ESCAPE '\\' "
                       "ORDER BY id DESC LIMIT ?", ("%alpha%", "%正文%", 20))
        assert [r["id"] for r in notes] == [ids["alice-beta"], ids["alice-alpha"]]
        # UPDATE：OR 里再混一支不带占位符的常量条件
        db.execute("UPDATE notifications SET status = 'skipped', error = 'touched' "
                   "WHERE title LIKE ? ESCAPE '\\' OR title LIKE ? ESCAPE '\\' OR status = 'sent'", ("%alpha%", "%beta%"))
    after_update = notes_now()
    assert {after_update[ids[k]] for k in alice_rows} == {("skipped", "touched")}
    assert {after_update[ids[k]] for k in bob_rows} == {("sent", "")}, "带顶层 OR 的 UPDATE 动到了别人的行"
    with as_alice():
        db.execute("DELETE FROM notifications WHERE title LIKE ? ESCAPE '\\' OR payload LIKE ? ESCAPE '\\' -- 只删自己的",
                   ("%alpha%", "%正文%"))
    left = notes_now()
    assert sorted(left) == sorted(ids[k] for k in bob_rows), "带顶层 OR 的 DELETE 删掉了别人的行"
    assert set(left.values()) == {("sent", "")}
