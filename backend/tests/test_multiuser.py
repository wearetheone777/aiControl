"""P11 多用户端到端验收：初始化 / 登录 / owner 隔离 / 会话过期 / 登录锁定 / 管理员接口。

AUTH_MODE 由 _force_multi 在每个用例里 monkeypatch，避免污染同进程的其他测试文件。
"""
import json
import os
from datetime import datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata-multi"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.adapters import registry
from app.db import init_db, reset_data
from app.gateway import pool as gw_pool
from app.main import build_app
from app.services import custom_service, notifier
from app.services.task_service import run_task, scheduler


@pytest.fixture(autouse=True)
def _force_multi(monkeypatch):
    # 其他测试文件可能已把 config.AUTH_MODE 固定为 single；本文件每个用例强制 multi
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    monkeypatch.setattr(config, "LOGIN_FAIL_THRESHOLD", 3)
    monkeypatch.setattr(config, "LOGIN_LOCKOUT_SECONDS", 60)


@pytest.fixture()
def client():
    from app.services import auth
    auth._failed.clear()
    auth._locked.clear()
    init_db()
    # 先清库再启动应用。lifespan 一进来就会 init_db / custom_service.refresh / scheduler.reload +
    # catch_up：对着上一个用例留下的任务、自定义平台、会话跑这些，等于把别人的定时任务补跑进本用例的
    # 执行窗口（多用户用例里就是「请求打到一半，后台线程改库」）。先清库，启动阶段只看得到空库。
    reset_data()
    with TestClient(build_app()) as c:
        # 启动时 ensure_daily_lottery / ensure_xhx_daily_task 会补默认任务，清掉，保持用例从空库开始
        reset_data()
        yield c


def _init(c, username="admin", password="Admin@123"):
    r = c.post("/api/auth/init", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def _login(c, username, password):
    return c.post("/api/auth/login", json={"username": username, "password": password})


def _hdr(token):
    return {"Authorization": "Bearer " + token}


def test_auth_config_and_init(client):
    cfg = client.get("/api/auth/config").json()
    assert cfg == {"auth": "multi", "registration_enabled": False, "initialized": False,
                   "setup_required": False}
    # 没初始化前，业务接口必须 401
    assert client.get("/api/accounts").status_code == 401
    out = _init(client)
    assert out["user"]["role"] == "admin" and out["token"]
    assert client.get("/api/auth/config").json()["initialized"] is True
    # 第二次初始化被拒
    assert client.post("/api/auth/init", json={"username": "x", "password": "y"}).status_code == 409


def test_login_logout_me(client):
    _init(client)
    bad = _login(client, "admin", "wrong")
    assert bad.status_code == 403
    ok = _login(client, "admin", "Admin@123")
    assert ok.status_code == 200, ok.text
    token = ok.json()["token"]
    assert client.get("/api/auth/me", headers=_hdr(token)).json()["username"] == "admin"
    assert client.get("/api/accounts", headers=_hdr(token)).status_code == 200
    assert client.post("/api/auth/logout", headers=_hdr(token)).status_code == 200
    # 登出后令牌失效
    assert client.get("/api/accounts", headers=_hdr(token)).status_code == 401


def test_owner_isolation(client):
    """用户 A 看不到用户 B 的账号与流水。"""
    admin = _init(client)["token"]
    # 管理员建两个用户
    ua = client.post("/api/admin/users", json={"username": "alice", "password": "Alice@123", "role": "user"},
                     headers=_hdr(admin)).json()
    ub = client.post("/api/admin/users", json={"username": "bob", "password": "Bob@123", "role": "user"},
                     headers=_hdr(admin)).json()
    ta = _login(client, "alice", "Alice@123").json()["token"]
    tb = _login(client, "bob", "Bob@123").json()["token"]
    # alice 建账号
    cred = json.dumps({"points": 100, "mock": True})
    r = client.post("/api/accounts", json={"platform": "doubao", "alias": "alice-account", "credential_ref": cred},
                    headers=_hdr(ta))
    assert r.status_code == 200, r.text
    acct_id = r.json()["id"]
    assert [a["alias"] for a in client.get("/api/accounts", headers=_hdr(ta)).json()] == ["alice-account"]
    # bob 看不到
    assert client.get("/api/accounts", headers=_hdr(tb)).json() == []
    assert client.get(f"/api/accounts/{acct_id}", headers=_hdr(tb)).status_code == 404
    # bob 也删不掉（UPDATE/DELETE 带 owner 条件）
    assert client.delete(f"/api/accounts/{acct_id}", headers=_hdr(tb)).status_code == 404
    # 管理员能看到全部
    assert len(client.get("/api/accounts", headers=_hdr(admin)).json()) == 1


def test_session_expiry(client):
    """会话过期后 401。"""
    _init(client)
    token = _login(client, "admin", "Admin@123").json()["token"]
    # 手动把会话过期时间改到过去
    with db.tx() as c:
        c.execute("UPDATE sessions SET expires_at = ? WHERE token_hash = ?",
                  ("2000-01-01T00:00:00", __import__("hashlib").sha256(token.encode()).hexdigest()))
    assert client.get("/api/accounts", headers=_hdr(token)).status_code == 401


def test_login_lockout(client):
    """连续登录失败触发锁定。"""
    _init(client)
    for _ in range(3):
        assert _login(client, "admin", "wrong").status_code == 403
    locked = _login(client, "admin", "wrong")
    assert locked.status_code == 429 and "后再试" in locked.json()["detail"]
    # 即使密码正确也被锁
    assert _login(client, "admin", "Admin@123").status_code == 429


def test_admin_audit_and_settings(client):
    admin = _init(client)["token"]
    # 非管理员访问管理员接口 403
    client.post("/api/admin/users", json={"username": "u", "password": "U@12345", "role": "user"},
                headers=_hdr(admin))
    ut = _login(client, "u", "U@12345").json()["token"]
    assert client.get("/api/admin/users", headers=_hdr(ut)).status_code == 403
    # 管理员接口
    assert len(client.get("/api/admin/users", headers=_hdr(admin)).json()) >= 2
    logs = client.get("/api/admin/audit", headers=_hdr(admin)).json()
    assert any(item["action"] == "login" for item in logs["items"])
    r = client.put("/api/admin/settings", json={"registration_enabled": True, "session_days": 3}, headers=_hdr(admin))
    assert r.status_code == 200 and r.json()["session_days"] == 3
    assert client.get("/api/auth/config").json()["registration_enabled"] is True
    # 开放注册后普通用户可注册
    reg = client.post("/api/auth/register", json={"username": "new", "password": "New@1234"})
    assert reg.status_code == 200


def test_settings_and_gateway_keys_isolated(client):
    """通知设置与网关 Key 按 owner 隔离：A 保存的 B 看不到。"""
    admin = _init(client)["token"]
    client.post("/api/admin/users", json={"username": "alice", "password": "Alice@123", "role": "user"},
                headers=_hdr(admin))
    client.post("/api/admin/users", json={"username": "bob", "password": "Bob@123", "role": "user"},
                headers=_hdr(admin))
    ta = _login(client, "alice", "Alice@123").json()["token"]
    tb = _login(client, "bob", "Bob@123").json()["token"]
    # alice 改通知配置
    r = client.put("/api/notify/config", json={"smtp_user": "alice@qq.com"}, headers=_hdr(ta))
    assert r.status_code == 200, r.text
    assert client.get("/api/notify/config", headers=_hdr(ta)).json()["smtp_user"] == "alice@qq.com"
    assert client.get("/api/notify/config", headers=_hdr(tb)).json()["smtp_user"] == ""
    # alice 建网关 Key
    r = client.post("/api/gateway/keys", json={"label": "alice-key", "kind": "sub"}, headers=_hdr(ta))
    assert r.status_code == 200, r.text
    assert any(k["label"] == "alice-key" for k in client.get("/api/gateway/keys", headers=_hdr(ta)).json())
    assert all(k["label"] != "alice-key" for k in client.get("/api/gateway/keys", headers=_hdr(tb)).json())


def _me_id(c, token):
    return c.get("/api/auth/me", headers=_hdr(token)).json()["id"]


def _add_user(c, admin, name, password="y" * 10):
    r = c.post("/api/admin/users", json={"username": name, "password": password, "role": "user"},
               headers=_hdr(admin))
    assert r.status_code == 200, r.text
    return r.json()


def _user_token(c, name, password="y" * 10):
    r = _login(c, name, password)
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _add_account(c, token, alias):
    r = c.post("/api/accounts", json={"platform": "doubao", "alias": alias,
                                      "credential_ref": json.dumps({"points": 100, "mock": True})},
               headers=_hdr(token))
    assert r.status_code == 200, r.text
    return r.json()


def test_owner_updates_persist(client):
    admin = _init(client)["token"]
    _add_user(client, admin, "alice")
    ta = _user_token(client, "alice")
    acct = _add_account(client, ta, "orig")
    r = client.put(f"/api/accounts/{acct['id']}", json={"alias": "renamed", "status": "disabled"}, headers=_hdr(ta))
    assert r.status_code == 200, r.text
    assert r.json()["alias"] == "renamed" and r.json()["status"] == "disabled"
    task = client.post("/api/tasks", json={"name": "t1", "cron": "0 8 * * *", "adapter_actions": []},
                       headers=_hdr(ta)).json()
    r = client.put(f"/api/tasks/{task['id']}", json={"name": "t2"}, headers=_hdr(ta))
    assert r.status_code == 200 and r.json()["name"] == "t2"


def test_admin_created_records_are_owned_by_admin(client):
    admin = _init(client)["token"]
    admin_id = _me_id(client, admin)
    acct = _add_account(client, admin, "admin-acct")
    assert db.one("SELECT owner_id FROM accounts WHERE id = ?", (acct["id"],))["owner_id"] == admin_id
    task = client.post("/api/tasks", json={"name": "admin-task", "cron": "0 8 * * *", "adapter_actions": []},
                       headers=_hdr(admin)).json()
    assert db.one("SELECT owner_id FROM tasks WHERE id = ?", (task["id"],))["owner_id"] == admin_id


def test_admin_user_errors_are_status_codes(client):
    admin = _init(client)["token"]
    _add_user(client, admin, "alice")
    r = client.post("/api/admin/users", json={"username": "alice", "password": "y" * 10, "role": "user"},
                    headers=_hdr(admin))
    assert r.status_code == 409
    assert client.delete("/api/admin/users/9999", headers=_hdr(admin)).status_code == 404


def test_password_reset_revokes_sessions_and_last_admin_is_protected(client):
    out = _init(client)
    admin, admin_id = out["token"], out["user"]["id"]
    user = _add_user(client, admin, "alice")
    ta = _user_token(client, "alice")
    assert client.get("/api/accounts", headers=_hdr(ta)).status_code == 200
    r = client.put(f"/api/admin/users/{user['id']}", json={"password": "z" * 10}, headers=_hdr(admin))
    assert r.status_code == 200
    assert client.get("/api/accounts", headers=_hdr(ta)).status_code == 401
    assert _login(client, "alice", "z" * 10).status_code == 200
    # 只剩一个管理员时不允许把他降级，也不能删除自己
    assert client.put(f"/api/admin/users/{admin_id}", json={"role": "user"}, headers=_hdr(admin)).status_code == 422
    assert client.delete(f"/api/admin/users/{admin_id}", headers=_hdr(admin)).status_code == 422


def test_task_cannot_target_another_users_account(client):
    admin = _init(client)["token"]
    _add_user(client, admin, "alice")
    _add_user(client, admin, "bob")
    ta, tb = _user_token(client, "alice"), _user_token(client, "bob")
    bob_acct = _add_account(client, tb, "bob-acct")
    r = client.post("/api/tasks", json={"name": "x", "cron": "0 8 * * *",
                                        "adapter_actions": [{"action": "checkin",
                                                             "account_id": bob_acct["id"]}]}, headers=_hdr(ta))
    assert r.status_code == 422


def test_scheduled_task_runs_only_its_owners_accounts(client):
    admin = _init(client)["token"]
    _add_user(client, admin, "alice")
    _add_user(client, admin, "bob")
    ta, tb = _user_token(client, "alice"), _user_token(client, "bob")
    alice_acct = _add_account(client, ta, "alice-acct")
    bob_acct = _add_account(client, tb, "bob-acct")
    task = client.post("/api/tasks", json={"name": "alice-all", "cron": "0 8 * * *",
                                           "adapter_actions": [{"action": "checkin", "platform": "all"}]},
                       headers=_hdr(ta)).json()
    out = run_task(task["id"])          # 等价于调度线程：请求作用域已结束
    assert out["status"] == "success", out
    rows = db.all("SELECT account_id, owner_id FROM checkin_records")
    assert {row["account_id"] for row in rows} == {alice_acct["id"]}
    assert all(row["owner_id"] == _me_id(client, ta) for row in rows)
    assert all(row["account_id"] != bob_acct["id"] for row in rows)
    # 任务运行记录也归属 alice，用户在自己的面板里能看到
    assert db.one("SELECT owner_id FROM task_runs WHERE task_id = ?", (task["id"],))["owner_id"] == _me_id(client, ta)


def test_task_crud_does_not_drop_other_users_jobs(client):
    admin = _init(client)["token"]
    _add_user(client, admin, "alice")
    _add_user(client, admin, "bob")
    ta, tb = _user_token(client, "alice"), _user_token(client, "bob")
    bob_task = client.post("/api/tasks", json={"name": "bob", "cron": "0 8 * * *", "adapter_actions": []},
                           headers=_hdr(tb)).json()
    alice_task = client.post("/api/tasks", json={"name": "alice", "cron": "0 9 * * *", "adapter_actions": []},
                             headers=_hdr(ta)).json()
    jobs = {job.id for job in scheduler.sched.get_jobs()}
    assert f"task_{bob_task['id']}" in jobs and f"task_{alice_task['id']}" in jobs


def test_custom_platform_keys_are_per_owner(client):
    admin = _init(client)["token"]
    alice = _add_user(client, admin, "alice")
    bob = _add_user(client, admin, "bob")
    now = db.now()
    try:
        with db.owner_scope(alice["id"]):
            db.insert("custom_platforms", {"key": "same", "name": "A", "fields": "[]", "template": "{}",
                                           "created_at": now})
        with db.owner_scope(bob["id"]):
            db.insert("custom_platforms", {"key": "same", "name": "B", "fields": "[]", "template": "{}",
                                           "created_at": now})
        assert len(db.all("SELECT * FROM custom_platforms WHERE key = 'same'")) == 2
        with db.owner_scope(alice["id"]):
            assert db.one("SELECT name FROM custom_platforms WHERE key = 'same'")["name"] == "A"
        custom_service.refresh()
        assert registry.get_platform("same") is not None
    finally:
        with db.owner_scope(None):
            db.execute("DELETE FROM custom_platforms")
        custom_service.refresh()


def test_setup_token_is_required_when_configured(client, monkeypatch):
    monkeypatch.setattr(config, "SETUP_TOKEN", "setup-secret")
    assert client.get("/api/auth/config").json()["setup_required"] is True
    r = client.post("/api/auth/init", json={"username": "admin", "password": "x" * 10})
    assert r.status_code == 403
    r = client.post("/api/auth/init", json={"username": "admin", "password": "x" * 10,
                                            "setup_token": "setup-secret"})
    assert r.status_code == 200, r.text


def test_single_mode_refuses_non_loopback_without_token(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "single")
    monkeypatch.setattr(config, "API_TOKEN", "")
    monkeypatch.setattr(config, "LISTEN_HOST", "0.0.0.0")
    with pytest.raises(RuntimeError):
        with TestClient(build_app()):
            pass
    monkeypatch.setattr(config, "LISTEN_HOST", "127.0.0.1")


def test_gateway_key_only_sees_its_owners_accounts(client):
    admin = _init(client)["token"]
    alice = _add_user(client, admin, "alice")
    _add_user(client, admin, "bob")
    ta, tb = _user_token(client, "alice"), _user_token(client, "bob")

    def add(token, alias):
        r = client.post("/api/accounts", json={"platform": "trae", "alias": alias,
                                               "credential_ref": json.dumps({"token": "tok-" + alias})},
                        headers=_hdr(token))
        assert r.status_code == 200, r.text
        return r.json()["id"]

    alice_id = add(ta, "alice-gw")
    bob_id = add(tb, "bob-gw")
    key = {"id": 1, "owner_id": alice["id"], "kind": "sub", "allow_accounts": "[]"}
    assert {item["id"] for item in gw_pool.candidates("trae", key)} == {alice_id}
    assert bob_id not in {item["id"] for item in gw_pool.candidates("trae", key)}


def test_multi_daily_report_is_per_owner(client, monkeypatch):
    admin = _init(client)["token"]
    alice = _add_user(client, admin, "alice")
    bob = _add_user(client, admin, "bob")
    ids = {alice["id"], bob["id"], _me_id(client, admin)}
    seen = []

    def fake_report(now=None, force=False):
        seen.append(db.current_owner())
        return {"status": "sent", "sent": True, "channels": {}}

    class FakeChannel:
        def configured(self):
            return True

    monkeypatch.setattr(notifier, "daily_report", fake_report)
    monkeypatch.setattr(notifier, "CHANNELS", [FakeChannel()])
    out = notifier.report_if_due(datetime(2026, 12, 14, 23, 0))
    assert set(seen) == ids
    assert set(out) == {str(owner) for owner in ids}


def test_gateway_config_is_admin_only_in_multi(client):
    admin = _init(client)["token"]
    _add_user(client, admin, "alice")
    ta = _user_token(client, "alice")
    assert client.put("/api/gateway", json={"gateway_enabled": True}, headers=_hdr(ta)).status_code == 403
    assert client.put("/api/gateway", json={"gateway_enabled": True}, headers=_hdr(admin)).status_code == 200


def test_admin_growth_and_notify_settings_persist(client):
    admin = _init(client)["token"]
    r = client.put("/api/actions/growth", json={"daily_write_cap": 9}, headers=_hdr(admin))
    assert r.status_code == 200, r.text
    assert client.get("/api/actions", headers=_hdr(admin)).json()["growth"]["daily_write_cap"] == 9
    r = client.put("/api/notify/config", json={"smtp_user": "admin@example.com"}, headers=_hdr(admin))
    assert r.status_code == 200, r.text
    assert client.get("/api/notify/config", headers=_hdr(admin)).json()["smtp_user"] == "admin@example.com"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


def test_host_level_endpoints_are_admin_only(client):
    admin = _init(client)["token"]
    _add_user(client, admin, "alice")
    ta = _user_token(client, "alice")
    probes = [
        ("get", "/api/capabilities", None),
        ("get", "/api/switcher/clients", None),
        ("get", "/api/browser/status?account_id=1", None),
        ("get", "/api/login/status?flow_id=x", None),
        ("get", "/api/host/gui/windows?title=x", None),
        ("get", "/api/import/scan?platform=doubao", None),
        ("post", "/api/host/rpc-test", {}),
        ("post", "/api/accounts/import", {}),
        # U11：备份四条端点都是整机数据，普通用户不能碰
        ("get", "/api/backup/plan", None),
        ("post", "/api/backup/plan", {}),
        ("post", "/api/backup/export", {"passphrase": "Passw0rd!1234"}),
        ("post", "/api/backup/preview", {"file": {}, "passphrase": "pw123"}),
        ("post", "/api/backup/import", {"file": {}, "passphrase": "pw123"}),
    ]
    for method, path, body in probes:
        r = client.request(method, path, headers=_hdr(ta), json=body)
        assert r.status_code == 403, (path, r.status_code, r.text)
    assert client.get("/api/backup/plan", headers=_hdr(admin)).status_code == 200
    assert client.get("/api/capabilities", headers=_hdr(admin)).status_code == 200
    assert client.get("/api/switcher/clients", headers=_hdr(admin)).status_code != 403
    assert client.put("/api/capabilities", json={"cdp": True}, headers=_hdr(admin)).status_code != 403
    assert client.put("/api/capabilities", json={"cdp": True}, headers=_hdr(ta)).status_code == 403


def test_delete_user_can_transfer_data(client):
    admin = _init(client)["token"]
    alice = _add_user(client, admin, "alice")
    bob = _add_user(client, admin, "bob")
    ta, tb = _user_token(client, "alice"), _user_token(client, "bob")
    acct = _add_account(client, ta, "alice-acct")
    task = client.post("/api/tasks", json={"name": "alice-task", "cron": "0 8 * * *", "adapter_actions": []},
                       headers=_hdr(ta)).json()
    client.post("/api/gateway/keys", json={"label": "alice-key", "kind": "sub"}, headers=_hdr(ta))
    client.put("/api/notify/config", json={"smtp_user": "alice@example.com"}, headers=_hdr(ta))
    client.put("/api/notify/config", json={"smtp_user": "bob@example.com"}, headers=_hdr(tb))

    r = client.delete(f"/api/admin/users/{alice['id']}?mode=transfer&to_user_id={bob['id']}", headers=_hdr(admin))
    assert r.status_code == 200, r.text
    assert any(a["alias"] == "alice-acct" for a in client.get("/api/accounts", headers=_hdr(tb)).json())
    assert any(t["name"] == "alice-task" for t in client.get("/api/tasks", headers=_hdr(tb)).json())
    assert any(k["label"] == "alice-key" for k in client.get("/api/gateway/keys", headers=_hdr(tb)).json())
    # 目标已有的通知设置优先，不会被被删用户的同名键覆盖
    assert client.get("/api/notify/config", headers=_hdr(tb)).json()["smtp_user"] == "bob@example.com"
    assert _login(client, "alice", "y" * 10).status_code == 403
    assert db.one("SELECT owner_id FROM accounts WHERE id = ?", (acct["id"],))["owner_id"] == bob["id"]
    assert db.one("SELECT owner_id FROM tasks WHERE id = ?", (task["id"],))["owner_id"] == bob["id"]


def test_delete_user_can_purge_data(client):
    admin = _init(client)["token"]
    alice = _add_user(client, admin, "alice")
    ta = _user_token(client, "alice")
    acct = _add_account(client, ta, "alice-acct")
    client.post("/api/tasks", json={"name": "alice-task", "cron": "0 8 * * *", "adapter_actions": []},
                headers=_hdr(ta))
    with db.owner_scope(alice["id"]):
        db.insert("checkin_records", {"account_id": acct["id"], "checkin_date": config.today().isoformat(),
                                      "result": "ok"})
    r = client.delete(f"/api/admin/users/{alice['id']}?mode=purge", headers=_hdr(admin))
    assert r.status_code == 200, r.text
    for table in ("accounts", "checkin_records", "tasks"):
        assert db.one(f"SELECT COUNT(*) AS n FROM {table} WHERE owner_id = ?", (alice["id"],))["n"] == 0
    assert _login(client, "alice", "y" * 10).status_code == 403


def test_delete_user_keep_and_mode_validation(client):
    admin = _init(client)["token"]
    alice = _add_user(client, admin, "alice")
    bob = _add_user(client, admin, "bob")
    ta = _user_token(client, "alice")
    acct = _add_account(client, ta, "alice-acct")
    assert client.delete(f"/api/admin/users/{alice['id']}?mode=nope", headers=_hdr(admin)).status_code == 422
    assert client.delete(f"/api/admin/users/{alice['id']}?mode=transfer&to_user_id=9999",
                         headers=_hdr(admin)).status_code == 404
    assert client.delete(f"/api/admin/users/{alice['id']}?mode=transfer&to_user_id={alice['id']}",
                         headers=_hdr(admin)).status_code == 422
    r = client.delete(f"/api/admin/users/{alice['id']}?mode=keep", headers=_hdr(admin))
    assert r.status_code == 200, r.text
    assert db.one("SELECT owner_id FROM accounts WHERE id = ?", (acct["id"],))["owner_id"] == alice["id"]
    assert any(a["alias"] == "alice-acct" for a in client.get("/api/accounts", headers=_hdr(admin)).json())
    assert _login(client, "alice", "y" * 10).status_code == 403


def test_user_can_change_own_password(client):
    admin = _init(client)["token"]
    _add_user(client, admin, "alice")
    first = _user_token(client, "alice")
    second = _user_token(client, "alice")
    r = client.put("/api/auth/password",
                   json={"current_password": "y" * 10, "new_password": "z" * 10},
                   headers=_hdr(first))
    assert r.status_code == 200, r.text
    fresh = r.json()["token"]
    # 改密码后所有旧会话失效
    assert client.get("/api/accounts", headers=_hdr(first)).status_code == 401
    assert client.get("/api/accounts", headers=_hdr(second)).status_code == 401
    assert client.get("/api/accounts", headers=_hdr(fresh)).status_code == 200
    assert _login(client, "alice", "z" * 10).status_code == 200
    # 当前密码错误 / 新密码太短
    assert client.put("/api/auth/password",
                      json={"current_password": "wrong", "new_password": "q" * 10},
                      headers=_hdr(fresh)).status_code == 403
    assert client.put("/api/auth/password",
                      json={"current_password": "z" * 10, "new_password": "short"},
                      headers=_hdr(fresh)).status_code == 422


def test_batch_checkin_stream_stays_in_owner_scope(client):
    """F12：流式批量签到在线程池里逐段执行，每段都要重新绑定 owner——普通用户的签到记录落在自己名下，
    别的用户的账号 id 当作不存在、不去执行。"""
    admin = _init(client)["token"]
    _add_user(client, admin, "bob")
    bob = _user_token(client, "bob")
    mine = _add_account(client, bob, "bob-acct")["id"]
    theirs = _add_account(client, admin, "admin-acct")["id"]
    r = client.post("/api/checkins/run-stream", json={"ids": [mine, theirs]}, headers=_hdr(bob))
    assert r.status_code == 200, r.text
    events = [json.loads(line[5:]) for line in r.text.split("\n\n") if line.startswith("data:")]
    assert events[0]["total"] == 2
    assert [e["id"] for e in events if e["type"] == "running"] == [mine]
    results = {e["id"]: e for e in events if e["type"] == "result"}
    assert results[mine]["ok"] is True
    assert (results[theirs]["ok"], results[theirs]["message"]) == (False, "账号不存在")
    assert events[-1] == {"type": "done", "total": 2, "ok": 1}
    assert db.one("SELECT owner_id FROM checkin_records WHERE account_id = ?", (mine,))["owner_id"] == _me_id(client, bob)
    assert db.one("SELECT 1 FROM checkin_records WHERE account_id = ?", (theirs,)) is None


def test_orphan_data_list_transfer_and_purge(client):
    admin = _init(client)["token"]
    admin_id = _me_id(client, admin)
    alice = _add_user(client, admin, "alice")
    bob = _add_user(client, admin, "bob")
    carol = _add_user(client, admin, "carol")
    ta, tb, tc = _user_token(client, "alice"), _user_token(client, "bob"), _user_token(client, "carol")
    _add_account(client, ta, "alice-acct")
    client.post("/api/tasks", json={"name": "alice-task", "cron": "0 8 * * *", "adapter_actions": []},
                headers=_hdr(ta))
    assert client.delete(f"/api/admin/users/{alice['id']}?mode=keep", headers=_hdr(admin)).status_code == 200
    orphans = client.get("/api/admin/orphans", headers=_hdr(admin)).json()
    node = next(o for o in orphans if o["owner_id"] == alice["id"])
    assert node["accounts"] == 1 and node["tasks"] == 1 and node["total"] >= 2
    # 转给 bob
    r = client.post(f"/api/admin/orphans/{alice['id']}/transfer", json={"to_user_id": bob["id"]},
                    headers=_hdr(admin))
    assert r.status_code == 200, r.text
    assert any(a["alias"] == "alice-acct" for a in client.get("/api/accounts", headers=_hdr(tb)).json())
    assert all(o["owner_id"] != alice["id"] for o in client.get("/api/admin/orphans", headers=_hdr(admin)).json())
    # 另造一个孤儿并清空
    carol_acct = _add_account(client, tc, "carol-acct")
    assert client.delete(f"/api/admin/users/{carol['id']}?mode=keep", headers=_hdr(admin)).status_code == 200
    assert any(o["owner_id"] == carol["id"] for o in client.get("/api/admin/orphans", headers=_hdr(admin)).json())
    r = client.post(f"/api/admin/orphans/{carol['id']}/purge", json={}, headers=_hdr(admin))
    assert r.status_code == 200, r.text
    assert db.one("SELECT COUNT(*) AS n FROM accounts WHERE owner_id = ?", (carol["id"],))["n"] == 0
    assert db.one("SELECT COUNT(*) AS n FROM accounts WHERE id = ?", (carol_acct["id"],))["n"] == 0
    # 非孤儿 owner、全局 owner 0、目标不存在
    assert client.post(f"/api/admin/orphans/{bob['id']}/transfer", json={"to_user_id": admin_id},
                       headers=_hdr(admin)).status_code == 409
    assert client.post("/api/admin/orphans/0/purge", json={}, headers=_hdr(admin)).status_code == 422
    assert client.post(f"/api/admin/orphans/{alice['id']}/transfer", json={"to_user_id": 9999},
                       headers=_hdr(admin)).status_code == 404


def test_audit_log_pagination_and_filters(client):
    admin = _init(client, "admin", "x" * 10)["token"]
    _login(client, "admin", "x" * 10)
    page = client.get("/api/admin/audit?limit=1&offset=0", headers=_hdr(admin)).json()
    assert page["total"] >= 2 and len(page["items"]) == 1 and page["limit"] == 1
    second = client.get("/api/admin/audit?limit=1&offset=1", headers=_hdr(admin)).json()
    assert second["items"][0]["id"] != page["items"][0]["id"]
    logins = client.get("/api/admin/audit?action=login&limit=50", headers=_hdr(admin)).json()
    assert logins["total"] >= 1 and all(item["action"] == "login" for item in logins["items"])
    filtered = client.get("/api/admin/audit?username=admin&limit=50", headers=_hdr(admin)).json()
    assert all("admin" in item["username"] for item in filtered["items"])


def test_runlog_is_admin_only_in_multi_mode(client, tmp_path, monkeypatch, request):
    """F76：运行日志是宿主级数据——multi 下没登录 401、普通用户 403，只有管理员能读和清。"""
    from app.services import runlog
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    runlog.uninstall()
    assert runlog.install() is True
    request.addfinalizer(runlog.uninstall)          # 关掉日志文件，Windows 上临时目录才删得掉
    admin = _init(client)["token"]
    _add_user(client, admin, "bob")
    bob = _user_token(client, "bob")
    runlog.info("app", "多用户模式下的一条")
    assert client.get("/api/runlog").status_code == 401
    assert client.get("/api/runlog", headers=_hdr(bob)).status_code == 403
    assert client.delete("/api/runlog", headers=_hdr(bob)).status_code == 403
    lines = client.get("/api/runlog", headers=_hdr(admin)).json()["lines"]
    assert [x["message"] for x in lines] == ["多用户模式下的一条"]
    assert client.delete("/api/runlog", headers=_hdr(admin)).json()["ok"] is True
