"""多用户模式下普通用户的面板与接口（第八、九轮排查）。

- /api/credits/by-platform 对普通用户曾直接 500：服务里的「每账号最近一天余额」是 balance_snapshots 自连接，
  而多用户模式的 owner 作用域改写不允许同一张受管辖的表出现两次。
- 面板上仅管理员的接口（能力探测、存储占用、定时自动备份、云端同步、诊断包、网关设置、客户端账号切换）：
  普通用户不去请求、入口不显示。
- 跨用户隔离：alice 的令牌读不到、改不了、删不掉 bob 的账号 / 任务 / 网关 Key / 代理 / 自定义平台，
  导出与汇总里也没有 bob。
全部用临时数据目录。
"""
import os
from datetime import timedelta
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = str(Path(__file__).resolve().parent / ".testdata-panel")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import build_app
from app.services import credit_service

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "data" / ".secret.key")
    security._fernet.cache_clear()
    init_db()
    reset_data()
    yield
    reset_data()
    security._fernet.cache_clear()


@pytest.fixture()
def admin():
    with TestClient(build_app()) as c:
        c.post("/api/auth/init", json={"username": "admin", "password": "Admin@123"})
        token = c.post("/api/auth/login", json={"username": "admin", "password": "Admin@123"}).json()["token"]
        c.headers["Authorization"] = "Bearer " + token
        yield c


def _user(c, name="alice"):
    r = c.post("/api/admin/users", json={"username": name, "password": "Alice@123", "role": "user"})
    assert r.status_code == 200, r.text
    token = c.post("/api/auth/login", json={"username": name, "password": "Alice@123"}).json()["token"]
    user_id = next(u["id"] for u in c.get("/api/admin/users").json() if u["username"] == name)
    return {"Authorization": "Bearer " + token}, user_id


def test_by_platform_works_for_a_normal_user(admin):
    headers, alice_id = _user(admin)
    # 演示账号（mock 凭据）不计入分平台汇总，所以建一个非 mock 的账号
    r = admin.post("/api/accounts", headers=headers,
                   json={"platform": "trae", "alias": "普通号的 Trae", "credential_ref": '{"access_token": "t"}'})
    assert r.status_code == 200, r.text
    account_id = r.json()["id"]
    today = config.today().isoformat()
    yesterday = (config.today() - timedelta(days=1)).isoformat()
    with db.owner_scope(alice_id, write_owner=alice_id):
        db.insert("balance_snapshots", {"account_id": account_id, "day": yesterday, "balance": 100})
        db.insert("balance_snapshots", {"account_id": account_id, "day": today, "balance": 130})
        for change, ts in ((30, today), (-10, today), (999, "2020-01-01T09:00:00")):
            db.insert("point_ledgers", {"account_id": account_id, "ts": f"{ts}T09:00:00", "change": change,
                                        "balance_after": 130, "reason": "signin", "note": "测试流水",
                                        "ref_id": f"t:{change}"})
    r = admin.get("/api/credits/by-platform", headers=headers)
    assert r.status_code == 200, r.text
    rows = {row["key"]: row for row in r.json()["platforms"]}
    assert rows["trae"]["accounts"] == 1 and rows["trae"]["active"] == 1
    assert rows["trae"]["balance"] == 130 and rows["trae"]["unknown"] == 0     # 取最近一天的快照
    assert rows["trae"]["gained"] == 30 and rows["trae"]["spent"] == 10        # 只算近 30 天
    with db.owner_scope(alice_id, write_owner=alice_id):
        assert credit_service.trend(None, 30)                                  # 同一页的其它汇总也要能跑
        assert credit_service.by_platform(7)["platforms"]


def test_owner_scope_rejects_the_same_owned_table_twice(admin):
    """记下这条规则：受管辖的表在一次查询里出现两次，普通用户的请求就会被改写拒绝——写 SQL 时别自连接。"""
    _, alice_id = _user(admin)
    with db.owner_scope(alice_id, write_owner=alice_id), pytest.raises(ValueError):
        db.all("SELECT s.account_id FROM balance_snapshots s JOIN "
               "(SELECT account_id FROM balance_snapshots GROUP BY account_id) m ON m.account_id = s.account_id")
    with db.owner_scope(alice_id, write_owner=alice_id):
        assert db.all("SELECT account_id, day, balance FROM balance_snapshots ORDER BY account_id, day") == []


def test_normal_user_writes_to_global_settings_do_not_land(admin):
    """网关设置是全局的（owner 0），普通用户的保存被接口拒绝，不会落到他自己的名下。"""
    headers, _ = _user(admin)
    r = admin.put("/api/gateway", headers=headers, json={"gateway_enabled": True})
    assert r.status_code == 403
    with db.owner_scope(None):
        assert db.one("SELECT value FROM settings WHERE key = 'gateway_enabled' AND owner_id != 0") is None


def _src(name):
    return (DIST / "js" / name).read_text(encoding="utf-8")


def test_panel_does_not_call_admin_only_apis_for_normal_users():
    app = _src("app.js")
    assert "function canUseAdminApi() { return AUTH.mode !== 'multi' || isAdmin(); }" in app
    assert "if (page === 'switcher' && AUTH.mode === 'multi' && !isAdmin()) page = 'dashboard';" in app
    assert "if (typeof canUseHost === 'function' && !canUseHost()) return Promise.resolve(null);" in _src("ui.js")
    settings = _src("pages/settings.js")
    for guarded in ("canUseAdminApi() ? API.capabilities().catch(() => null) : null",
                    "canUseAdminApi() ? API.storage().catch(() => null) : null",
                    "_autoBackups = canUseAdminApi() ?", "_syncConfig = canUseAdminApi() ?",
                    "${canUseAdminApi() ? diagCard() : ''}"):
        assert guarded in settings, guarded
    gateway = _src("pages/gateway.js")
    assert "(canUseAdminApi() ? gatewaySettings(state) : '')" in gateway
    head = gateway[gateway.index("function gatewayHead("):gateway.index("function parseHeaderLines(")]
    assert head.index("${canUseAdminApi() ?") < head.index('id="gw-enabled"') < head.index("由管理员修改")   # 开关在条件里


def test_one_user_cannot_read_or_change_another_users_records(admin):
    """跨用户隔离（第九轮自查固化）：alice 的令牌对 bob 的各类对象全部 404 或看不到，事后 bob 的还在。"""
    ha, _ = _user(admin, "alice")
    hb, _ = _user(admin, "bob")
    cred = '{"mock": true, "points": 100, "signin_points": 10}'
    bob_acct = admin.post("/api/accounts", headers=hb,
                          json={"platform": "minimax", "alias": "bob-account", "credential_ref": cred}).json()["id"]
    assert admin.post("/api/checkins/run", headers=hb, json={"account_id": bob_acct}).status_code == 200
    bob_task = admin.post("/api/tasks", headers=hb, json={"name": "bob-task", "cron": "0 9 * * *",
                                                          "platforms": ["minimax"], "actions": ["checkin"]}).json()["id"]
    bob_key = admin.post("/api/gateway/keys", headers=hb, json={"label": "bob-key", "kind": "sub"}).json()["id"]
    bob_proxy = admin.post("/api/proxies", headers=hb, json={"label": "bob-proxy", "url": "http://127.0.0.1:9"}).json()["id"]
    template = {"base_url": "https://10.0.0.8", "headers": {"Authorization": "Bearer {token}"},
                "steps": {"probe": {"method": "GET", "path": "/api/user", "points": "data.quota"}}}
    r = admin.post("/api/platforms", headers=hb, json={
        "key": "bobplat", "name": "bob 平台", "fields": [{"key": "token", "label": "令牌", "required": True}],
        "template": template})
    assert r.status_code == 200, r.text
    # 读不到：详情类 403/404，列表与导出里没有 bob
    for path in (f"/api/accounts/{bob_acct}", f"/api/accounts/{bob_acct}/records", f"/api/accounts/{bob_acct}/ledger",
                 f"/api/tasks/{bob_task}", f"/api/tasks/{bob_task}/runs"):
        assert admin.get(path, headers=ha).status_code in (403, 404), path
    for path in ("/api/accounts", "/api/tasks", "/api/proxies", "/api/gateway/keys", "/api/platforms",
                 "/api/dashboard", "/api/dashboard/platforms", "/api/dashboard/todos", "/api/actions",
                 "/api/credits/by-platform", "/api/credits/trend", "/api/credits/expiries", "/api/credits/ledger",
                 "/api/credits/ledger.csv", "/api/checkins.csv", "/api/accounts.csv", "/api/tasks/runs.csv"):
        r = admin.get(path, headers=ha)
        assert r.status_code == 200 and "bob" not in r.text, path
    # 改不了、删不掉
    for method, path, body in (
            ("put", f"/api/accounts/{bob_acct}", {"alias": "hacked"}), ("delete", f"/api/accounts/{bob_acct}", None),
            ("post", f"/api/accounts/{bob_acct}/probe", {}),
            ("put", f"/api/tasks/{bob_task}", {"name": "hacked"}), ("delete", f"/api/tasks/{bob_task}", None),
            ("post", f"/api/tasks/{bob_task}/run", {}),
            ("put", f"/api/gateway/keys/{bob_key}", {"label": "hacked"}),
            ("delete", f"/api/gateway/keys/{bob_key}", None),
            ("put", f"/api/proxies/{bob_proxy}", {"label": "hacked"}), ("delete", f"/api/proxies/{bob_proxy}", None),
            ("delete", "/api/platforms/bobplat", None)):
        r = admin.request(method, path, headers=ha, json=body)
        assert r.status_code in (403, 404), (method, path, r.status_code)
    # 事后 bob 的都还在、没被改名
    assert admin.get(f"/api/accounts/{bob_acct}", headers=hb).json()["alias"] == "bob-account"
    assert any(t["name"] == "bob-task" for t in admin.get("/api/tasks", headers=hb).json())
    assert any(k["label"] == "bob-key" for k in admin.get("/api/gateway/keys", headers=hb).json())
    assert any(p["label"] == "bob-proxy" for p in admin.get("/api/proxies", headers=hb).json())
    assert any(p["key"] == "bobplat" for p in admin.get("/api/platforms", headers=hb).json())


def test_custom_platform_metadata_is_not_leaked_to_other_users(admin):
    """平台目录与动作目录里的自定义平台按当前用户过滤：普通用户看不到别人的（名字、说明、字段、能力）。"""
    ha, _ = _user(admin, "alice")
    hb, _ = _user(admin, "bob")
    template = {"base_url": "https://10.0.0.8", "headers": {"Authorization": "Bearer {token}"},
                "steps": {"probe": {"method": "GET", "path": "/api/user", "points": "data.quota"},
                          "checkin": {"method": "POST", "path": "/api/sign_in", "body": {"day": "{today}"},
                                      "success": [{"path": "code", "eq": 0}]}}}
    r = admin.post("/api/platforms", headers=hb, json={
        "key": "bobplat", "name": "bob 的平台", "note": "bob 的说明",
        "fields": [{"key": "token", "label": "bob 令牌", "required": True}], "template": template})
    assert r.status_code == 200, r.text

    def keys(token, path):
        return [p["key"] for p in admin.get(path, headers=token).json()]

    # 普通用户：alice 的平台目录 / 动作目录里没有 bobplat，bob 自己有
    assert "bobplat" not in keys(ha, "/api/dashboard/platforms")
    assert "bobplat" not in admin.get("/api/actions", headers=ha).text
    assert "bobplat" in keys(hb, "/api/dashboard/platforms")
    checkin = next(a for a in admin.get("/api/actions", headers=hb).json()["actions"] if a["key"] == "checkin")
    assert "bobplat" in checkin["platforms"]
    # 与 /api/platforms 同一口径：多用户下管理员也只看自己名下的自定义平台（bob 的不行）；内置平台谁都看得到
    assert "bobplat" not in keys(admin.headers, "/api/dashboard/platforms")
    assert "bobplat" not in admin.get("/api/actions", headers=admin.headers).text
    assert "doubao" in keys(ha, "/api/dashboard/platforms") and "minimax" in keys(ha, "/api/dashboard/platforms")
    # 整个响应里没有 bob 的自定义平台信息
    for path in ("/api/dashboard/platforms", "/api/actions"):
        assert "bob 的平台" not in admin.get(path, headers=ha).text and "bob 令牌" not in admin.get(path, headers=ha).text
