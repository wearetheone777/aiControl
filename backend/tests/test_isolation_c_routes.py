"""把 MULTIUSER-ISOLATION-DRILL.md §9.4 的 C1–C13 隔离检查固化成 pytest 回归。

原来的取证是一次性探针（跑完即删），改坏只能靠人工重放才发现。这里全部用进程内 TestClient
起 multi 模式实例、每个用例临时数据目录：演示账号 / 假凭据不会触达真实平台，所有「别人的账号」
在请求作用域里查不到，原件按不带作用域的查询核对。

另加一组宿主级凭据入口（本机导入 / 扫描 / 千问浏览器扫描）对普通用户的 403 守卫检查，
对应演练文档 §9.6 待续第 2 条里「没有核实哪些普通用户路由能走到这里」的那部分。
"""
import json
import os
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = str(Path(__file__).resolve().parent / ".testdata")
os.environ.setdefault("AICTRL_SEED", "0")

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import build_app

ADMIN_PW = "Admin@123"
USER_PW = "User@1234"
NEW_PW = "User@5678"


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    from app.services import auth
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    monkeypatch.setattr(config, "LOGIN_FAIL_THRESHOLD", 3)
    monkeypatch.setattr(config, "LOGIN_LOCKOUT_SECONDS", 60)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "data" / ".secret.key")
    security._fernet.cache_clear()
    auth._failed.clear()
    auth._locked.clear()
    init_db()
    reset_data()
    yield
    reset_data()
    security._fernet.cache_clear()
    auth._failed.clear()
    auth._locked.clear()


@pytest.fixture()
def client():
    with TestClient(build_app()) as c:
        reset_data()
        yield c


def _hdr(token):
    return {"Authorization": "Bearer " + token}


def _login(c, username, password):
    return c.post("/api/auth/login", json={"username": username, "password": password})


def _setup_users(c):
    r = c.post("/api/auth/init", json={"username": "admin", "password": ADMIN_PW})
    assert r.status_code == 200, r.text
    admin = _login(c, "admin", ADMIN_PW).json()["token"]
    out = {"admin": _hdr(admin)}
    for name in ("alice", "bob"):
        r = c.post("/api/admin/users", headers=out["admin"],
                   json={"username": name, "password": USER_PW, "role": "user"})
        assert r.status_code == 200, r.text
        token = _login(c, name, USER_PW).json()["token"]
        out[name] = _hdr(token)
    users = {u["username"]: u["id"] for u in c.get("/api/admin/users", headers=out["admin"]).json()}
    out["alice_id"] = users["alice"]
    out["bob_id"] = users["bob"]
    return out


def _make_account(c, headers, platform, alias, cred):
    r = c.post("/api/accounts", headers=headers,
               json={"platform": platform, "alias": alias, "credential_ref": json.dumps(cred)})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _count(table, account_id):
    with db.owner_scope(None):
        row = db.one(f"SELECT COUNT(*) AS n FROM {table} WHERE account_id = ?", (account_id,))
    return int(row["n"])


def test_c1_purge_all_only_purges_caller_trash(client):
    h = _setup_users(client)
    alice_acc = _make_account(client, h["alice"], "doubao", "alice-trash", {"mock": True})
    bob_acc = _make_account(client, h["bob"], "doubao", "bob-trash", {"mock": True})
    assert client.delete(f"/api/accounts/{alice_acc}", headers=h["alice"]).status_code == 200
    assert client.delete(f"/api/accounts/{bob_acc}", headers=h["bob"]).status_code == 200

    r = client.post("/api/accounts/trash/purge-all", headers=h["alice"])
    assert r.status_code == 200, r.text
    assert r.json()["purged"] == 1
    with db.owner_scope(None):
        assert db.one("SELECT id FROM accounts WHERE id = ?", (alice_acc,)) is None
        assert db.one("SELECT id FROM accounts WHERE id = ?", (bob_acc,)) is not None
    bob_trash = client.get("/api/accounts/trash", headers=h["bob"]).json()
    assert [item["id"] for item in bob_trash] == [bob_acc]


def test_c2_delete_lottery_only_clears_caller_records(client):
    h = _setup_users(client)
    alice_acc = _make_account(client, h["alice"], "badazi", "alice-lottery", {"token": "a"})
    bob_acc = _make_account(client, h["bob"], "badazi", "bob-lottery", {"token": "b"})
    r = client.post("/api/lottery", headers=h["admin"],
                    json={"name": "共享抽奖", "platform": "badazi", "prizes": [{"name": "奖"}]})
    assert r.status_code == 200, r.text
    lottery_id = r.json()["id"]
    with db.owner_scope(h["alice_id"], write_owner=h["alice_id"]):
        db.insert("lottery_records", {"lottery_id": lottery_id, "account_id": alice_acc,
                                      "ts": db.now(), "prize": "alice"})
    with db.owner_scope(h["bob_id"], write_owner=h["bob_id"]):
        db.insert("lottery_records", {"lottery_id": lottery_id, "account_id": bob_acc,
                                      "ts": db.now(), "prize": "bob"})

    r = client.delete(f"/api/lottery/{lottery_id}", headers=h["alice"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["deleted_records"] == 1 and body["kept_shared"] is True
    with db.owner_scope(None):
        assert db.one("SELECT id FROM lotteries WHERE id = ?", (lottery_id,)) is not None
        rows = db.all("SELECT owner_id FROM lottery_records WHERE lottery_id = ?", (lottery_id,))
    assert len(rows) == 1 and int(rows[0]["owner_id"]) == h["bob_id"]


def test_c3_task_from_template_owned_by_caller(client):
    h = _setup_users(client)
    r = client.post("/api/tasks/templates/morning_checkin", headers=h["alice"], json={"name": "alice任务"})
    assert r.status_code == 200, r.text
    task_id = r.json()["id"]
    with db.owner_scope(None):
        row = db.one("SELECT owner_id FROM tasks WHERE id = ?", (task_id,))
    assert int(row["owner_id"]) == h["alice_id"]
    assert any(t["id"] == task_id for t in client.get("/api/tasks", headers=h["alice"]).json())
    assert client.get("/api/tasks", headers=h["bob"]).json() == []


def test_c4_checkin_stream_ignores_other_users_account(client):
    h = _setup_users(client)
    bob_acc = _make_account(client, h["bob"], "doubao", "bob-checkin", {"mock": True})
    r = client.post(f"/api/checkins/run-stream?account_id={bob_acc}", headers=h["alice"], json={})
    assert r.status_code == 200, r.text
    assert '"total": 0' in r.text and '"queue": []' in r.text
    assert _count("checkin_records", bob_acc) == 0


def test_c5_pool_health_other_users_account_not_found(client):
    h = _setup_users(client)
    bob_acc = _make_account(client, h["bob"], "workbuddy", "bob-pool", {"accessToken": "bob"})
    for path in (f"/api/gateway/pool-health/{bob_acc}/probe",
                 f"/api/gateway/pool-health/{bob_acc}/probe-models"):
        r = client.post(path, headers=h["alice"], json={})
        assert r.status_code == 404, (path, r.text)
        assert "账号不存在" in r.text


def test_c6_qwen_task_center_cannot_touch_other_users_account(client):
    h = _setup_users(client)
    bob_acc = _make_account(client, h["bob"], "qwenwork", "bob-qwen", {"token": "bob-token"})
    r = client.post("/api/qwenwork/task-center/run", headers=h["alice"], json={"account_id": bob_acc})
    assert r.status_code == 200, r.text
    units = r.json().get("data") or []
    assert units and units[0]["result"] == "failed" and units[0]["code"] == "no_account"

    r = client.post("/api/qwenwork/task-center/run", headers=h["alice"],
                    json={"account_id": bob_acc, "dry_run": True})
    assert r.status_code == 200, r.text
    assert "bob-qwen" not in r.text

    r = client.post("/api/qwenwork/task-center/reconcile", headers=h["alice"], json={"account_id": bob_acc})
    assert r.status_code == 200, r.text
    assert int(r.json().get("reconciled") or 0) == 0

    r = client.post("/api/qwenwork/task-center/run-all", headers=h["alice"], json={})
    assert r.status_code == 200, r.text
    assert (r.json().get("data") or []) == []
    assert _count("qwen_task_records", bob_acc) == 0


def test_c7_xhx_task_center_cannot_touch_other_users_account(client):
    h = _setup_users(client)
    bob_acc = _make_account(client, h["bob"], "xiaohuanxiong", "bob-xhx", {"raccoon_token": "bob"})
    r = client.post("/api/xiaohuanxiong/task-center/run", headers=h["alice"], json={"account_id": bob_acc})
    assert r.status_code == 404, r.text
    assert "小浣熊账号不存在" in r.text
    assert _count("xhx_task_records", bob_acc) == 0


def test_c8_growth_runs_ignore_other_users_account(client):
    h = _setup_users(client)
    bob_acc = _make_account(client, h["bob"], "workbuddy", "bob-growth", {"accessToken": "bob"})
    before = _count("action_records", bob_acc)
    cases = [
        ("/api/growth/tasks/run", {"account_ids": [bob_acc]}),
        ("/api/growth/tasks/run", {"account_ids": [bob_acc], "dry_run": True}),
        ("/api/growth/travel/run", {"account_ids": [bob_acc]}),
        ("/api/growth/travel/run", {"account_ids": [bob_acc], "dry_run": True}),
    ]
    for path, body in cases:
        r = client.post(path, headers=h["alice"], json=body)
        assert r.status_code == 200, (path, r.text)
        out = r.json()
        if isinstance(out, dict) and "accounts" in out:
            assert out["accounts"] == [], (path, out)
        assert "bob-growth" not in r.text
    assert _count("action_records", bob_acc) == before


def test_c9_expiry_sync_ignores_other_users_account(client):
    h = _setup_users(client)
    bob_acc = _make_account(client, h["bob"], "trae", "bob-expiry", {"token": "bob"})
    r = client.post(f"/api/credits/expiry-sync?account_id={bob_acc}", headers=h["alice"], json={})
    assert r.status_code == 200, r.text
    out = r.json()
    assert isinstance(out, dict)
    accounts = out.get("accounts")
    if accounts is not None:
        assert accounts == []
    assert "bob-expiry" not in r.text
    with db.owner_scope(None):
        n = db.one("SELECT COUNT(*) AS n FROM point_expiries WHERE account_id = ?", (bob_acc,))["n"]
    assert int(n) == 0


def test_c10_growth_settings_change_does_not_touch_other_user(client):
    h = _setup_users(client)
    before = client.get("/api/actions", headers=h["bob"]).json()
    r = client.put("/api/actions/growth", headers=h["alice"], json={"daily_write_cap": 7})
    assert r.status_code == 200, r.text
    after = client.get("/api/actions", headers=h["bob"]).json()
    assert after == before
    alice_catalog = client.get("/api/actions", headers=h["alice"]).json()
    assert alice_catalog["growth"]["daily_write_cap"] == 7


def test_c11_change_password_only_affects_caller(client):
    h = _setup_users(client)
    r = client.put("/api/auth/password", headers=h["alice"],
                   json={"current_password": USER_PW, "new_password": NEW_PW})
    assert r.status_code == 200, r.text
    assert _login(client, "bob", USER_PW).status_code == 200
    assert _login(client, "alice", USER_PW).status_code == 403
    assert _login(client, "alice", NEW_PW).status_code == 200


def test_c12_logout_only_invalidates_caller_session(client):
    h = _setup_users(client)
    assert client.post("/api/auth/logout", headers=h["alice"], json={}).status_code == 200
    assert client.get("/api/accounts", headers=h["alice"]).status_code == 401
    assert client.get("/api/accounts", headers=h["bob"]).status_code == 200


def test_c13_notify_test_send_does_not_touch_other_user(client):
    h = _setup_users(client)
    before = client.get("/api/notify", headers=h["bob"]).json()
    for path in ("/api/notify/test-email", "/api/notify/test-feishu"):
        r = client.post(path, headers=h["alice"], json={})
        assert r.status_code == 200, (path, r.text)
        assert r.json()["ok"] is False        # 默认未配置渠道，不应发出去
    after = client.get("/api/notify", headers=h["bob"]).json()
    assert after == before


def test_host_credential_import_routes_are_admin_only(client):
    """§9.6 待续第 2 条：普通用户走不到读本机浏览器 Cookie / 本地客户端文件的路由。"""
    h = _setup_users(client)
    calls = [
        ("POST", "/api/accounts/import", {"platform": "trae", "source": "x"}),
        ("GET", "/api/import/scan?platform=trae", None),
        ("GET", "/api/import/scan-all", None),
        ("POST", "/api/accounts/import-batch", {"items": [{"platform": "trae", "source": "x"}]}),
        ("GET", "/api/qwenwork/browser-scan", None),
    ]
    for method, path, body in calls:
        if body is None:
            r = client.request(method, path, headers=h["alice"])
        else:
            r = client.request(method, path, headers=h["alice"], json=body)
        assert r.status_code == 403, (method, path, r.status_code, r.text)
    assert client.get("/api/accounts", headers=h["alice"]).json() == []
