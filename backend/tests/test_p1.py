"""P1 一批：安全响应头 / Host-Origin 校验 / /healthz、网关 IP 白名单与子 Key 增强、
账号导出与任务日志导出、一键扫描本机账号、批量签到错峰。
"""
import csv
import io
import json
import os
from datetime import timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters import local, registry
from app.db import init_db, reset_data
from app.gateway import config as gw, internal, keys, pool, server as gw_server, usage
from app.main import app
from app.services import checkin_service as cs
from app.services import export_service


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    pool._reset()
    yield
    reset_data()
    pool._reset()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        pool._reset()
        yield c


MOCK_CRED = lambda: json.dumps({"mock": True, "points": 100, "signin_points": 10})


def add_account(client, platform="doubao", alias="测试号", cred=None, **extra):
    body = {"platform": platform, "alias": alias, "credential_ref": cred or MOCK_CRED(), **extra}
    r = client.post("/api/accounts", json=body)
    assert r.status_code == 200, r.text
    return r.json()["id"]


# ---------------------------------------------------------------- 账号防重复

def test_adding_same_account_identity_twice_is_rejected(client):
    """同一平台下凭据身份字段（uid / account_id）相同的账号不重复建（续期后 token 变了也认得出）。"""
    cred = {"ak": "a1", "sk": "s1", "security_token": "t1",
            "uid": "01a283f0c02174f2baf3213c131c8765", "account_id": "01a283f0c02174f2baf3213c131c8765"}
    first = client.post("/api/accounts", json={"platform": "officeace", "alias": "OA 甲", "credential_ref": json.dumps(cred)})
    assert first.status_code == 200
    again = client.post("/api/accounts", json={"platform": "officeace", "alias": "OA 乙",
                                                 "credential_ref": json.dumps({**cred, "ak": "rotated"})})
    assert again.status_code == 409
    assert f"#{first.json()['id']}" in again.json()["detail"]
    assert db.scalar("SELECT COUNT(*) FROM accounts WHERE platform = 'officeace'") == 1
    # 同 uid 换平台不算重复；短 uid（如测试里的 u1）不做身份判重
    assert client.post("/api/accounts", json={"platform": "codearts", "alias": "CA 甲",
                                                "credential_ref": json.dumps(cred)}).status_code == 200
    assert cs.account_overview(first.json()["id"])["alias"] == "OA 甲"


# ---------------------------------------------------------------- 安全响应头 / Host / Origin
def test_security_headers_on_api_static_and_errors(client):
    for path in ("/api/health", "/", "/api/does-not-exist"):
        r = client.get(path)
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["x-frame-options"] == "DENY"
        assert r.headers["referrer-policy"] == "same-origin"
        assert "camera=()" in r.headers["permissions-policy"]
        csp = r.headers["content-security-policy"]
        assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "object-src 'none'" in csp
    # 静态资源必须每次校验（JS/CSS 文件名不带哈希），API 不强制 no-cache
    assert client.get("/").headers.get("cache-control") == "no-cache"
    assert client.get("/js/pages/lottery.js").headers.get("cache-control") == "no-cache"
    assert "cache-control" not in client.get("/api/health").headers


def test_allowed_hosts_validation(client, monkeypatch):
    monkeypatch.setattr(config, "ALLOWED_HOSTS", ("panel.example.com", "secure.example.com:8443"))
    assert client.get("/api/dashboard", headers={"Host": "panel.example.com"}).status_code == 200
    assert client.get("/api/dashboard", headers={"Host": "panel.example.com:8000"}).status_code == 200
    assert client.get("/api/dashboard", headers={"Host": "secure.example.com:8443"}).status_code == 200
    assert client.get("/api/dashboard", headers={"Host": "secure.example.com:9999"}).status_code == 400
    assert client.get("/api/dashboard", headers={"Host": "evil.example.com"}).status_code == 400
    # 环回地址与健康检查放行
    assert client.get("/api/dashboard", headers={"Host": "127.0.0.1:8000"}).status_code == 200
    assert client.get("/api/dashboard", headers={"Host": "[::1]:8000"}).status_code == 200
    assert client.get("/api/health", headers={"Host": "evil.example.com"}).status_code == 200
    assert client.get("/healthz", headers={"Host": "evil.example.com"}).status_code == 200


def test_host_origin_helpers():
    from app.web import host_allowed, origin_matches_host
    assert host_allowed("localhost", ()) and host_allowed("[::1]:5000", ())
    assert not host_allowed("", ()) and not host_allowed("evil.com", ("good.com",))
    assert host_allowed("good.com:8080", ("good.com",))
    assert host_allowed("good.com:8443", ("good.com:8443",))
    assert not host_allowed("good.com:8443", ("good.com:9000",))
    assert origin_matches_host("http://127.0.0.1:8000", "127.0.0.1:8000", ())
    assert origin_matches_host("https://panel.example.com", "panel.example.com", ("panel.example.com",))
    assert not origin_matches_host("https://evil.example", "127.0.0.1:8000", ())
    assert not origin_matches_host("null", "127.0.0.1:8000", ())


def test_cross_origin_unsafe_requests_rejected(client):
    r = client.post("/api/accounts", json={}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403 and "Origin" in r.json()["detail"]
    r = client.post("/api/accounts", json={}, headers={"Origin": "http://testserver"})
    assert r.status_code == 422                     # 同源请求正常进入处理函数
    # 只读请求不受影响
    assert client.get("/api/accounts", headers={"Origin": "http://evil.example"}).status_code == 200


def test_extension_origin_allowed_on_loopback_only(client):
    """aiControl 扩展弹窗的「读取并导入」带的是 chrome-extension://<扩展 id> 来源：环回地址上放行，
    且只认合法的扩展 scheme + 扩展 id 形状；网页跨站来源照旧 403。"""
    from app.web import extension_origin, origin_matches_host
    ext = "chrome-extension://lgldpllbffedgdpjfpmjdnljlifojfob"
    assert extension_origin(ext) and extension_origin("moz-extension://0b9b1c2d-3e4f-4a5b-8c9d-0e1f2a3b4c5d")
    assert not extension_origin("chrome-extension://evil")                  # 不是 32 位 a–p 的扩展 id
    assert not extension_origin("chrome-extension://" + "a" * 31 + "z")
    assert not extension_origin("https://evil.example") and not extension_origin("null")
    assert origin_matches_host(ext, "127.0.0.1:8000", ()) and origin_matches_host(ext, "localhost:8123", ())
    # 面板对外监听（非环回 Host）时不放行扩展来源
    assert not origin_matches_host(ext, "panel.example.com", ("panel.example.com",))
    # 扩展弹窗的写请求进到处理函数（空 body → 422 而不是 403）
    r = client.post("/api/accounts", json={}, headers={"Origin": ext, "Host": "127.0.0.1:8000"})
    assert r.status_code == 422
    r = client.post("/api/accounts", json={}, headers={"Origin": "https://evil.example", "Host": "127.0.0.1:8000"})
    assert r.status_code == 403


# ---------------------------------------------------------------- /healthz
def test_healthz_reports_pool_health_without_secrets(client):
    d = client.get("/healthz").json()
    assert d["ok"] is True and d["service"] == "aiControl"
    assert set(d["accounts"]) == {"total", "active", "expired", "restricted"}
    assert d["gateway"]["enabled"] is False
    assert "scheduler" in d and "running" in d["scheduler"]

    add_account(client, platform="doubao", alias="秘密豆包")
    db.insert("accounts", {
        "platform": "workbuddy", "alias": "WB秘密", "status": "active",
        "credential_ref": security.encrypt(json.dumps({"accessToken": "at-1", "refreshToken": "rt-1"})),
        "created_at": db.now()})
    gw.update({"gateway_enabled": True})
    d = client.get("/healthz").json()
    assert d["gateway"]["enabled"] is True
    assert set(d["gateway"]["pools"]) >= set(gw.DEFAULT_POOL_ORDER)
    assert d["gateway"]["pools"]["workbuddy"]["total"] >= 1
    assert isinstance(d["gateway"]["cooling"], int) and isinstance(d["gateway"]["inflight"], int)
    assert d["accounts"]["total"] == 2
    text = json.dumps(d, ensure_ascii=False)
    assert "秘密" not in text and "at-1" not in text and "credential" not in text


# ---------------------------------------------------------------- 网关 IP 白名单
def test_gateway_ip_allowlist_validation_and_authorize(client):
    bad = client.put("/api/gateway", json={"gateway_ip_allowlist": ["10.0.0.0/8", "not-an-ip"]})
    assert bad.status_code == 422
    ok = client.put("/api/gateway", json={"gateway_enabled": True,
                                          "gateway_ip_allowlist": ["10.0.0.0/8", "192.168.1.5"]})
    assert ok.status_code == 200
    assert ok.json()["settings"]["gateway_ip_allowlist"] == ["10.0.0.0/8", "192.168.1.5"]
    assert gw.ip_allowed("10.9.8.7") and gw.ip_allowed("192.168.1.5")
    assert gw.ip_allowed("::ffff:10.1.1.1")
    assert not gw.ip_allowed("8.8.8.8") and not gw.ip_allowed("not-an-ip")

    class Req:
        headers = {}
        query_params = {}

    req = Req()
    req.client = type("Client", (), {"host": "8.8.8.8"})()
    with pytest.raises(gw_server.Refused) as err:
        gw_server.authorize(req)
    assert err.value.status == 403 and err.value.code == "ip_not_allowed"
    req.client = type("Client", (), {"host": "10.0.0.9"})()
    assert gw_server.authorize(req) is None         # 环回监听且还没有 Key：放行
    # 清空白名单恢复不限
    client.put("/api/gateway", json={"gateway_ip_allowlist": []})
    assert gw.ip_allowed("8.8.8.8")


# ---------------------------------------------------------------- 子 Key 增强
def test_sub_key_expiry_and_total_limit():
    past = (config.now() - timedelta(days=1)).isoformat(timespec="seconds")
    kid, secret = keys.generate("过期", "sub", expires_at=past)
    pub = keys.get(kid)
    assert pub["expired"] is True and pub["expires_at"] == past
    with pytest.raises(keys.KeyAuthError) as err:
        keys.verify(secret)
    assert err.value.status == 403 and "到期" in err.value.message

    future = (config.now() + timedelta(days=2)).isoformat(timespec="seconds")
    kid2, secret2 = keys.generate("有期限", "sub", expires_at=future, total_limit=2)
    assert keys.get(kid2)["expired"] is False
    assert keys.verify(secret2)["id"] == kid2
    usage.record("workbuddy", "m", 1, kid2, "openai", False, "ok")
    usage.record("workbuddy", "m", 1, kid2, "openai", False, "failed", code="429")
    with pytest.raises(keys.KeyAuthError) as err:
        keys.verify(secret2)
    assert err.value.status == 429 and "总请求上限" in err.value.message
    keys.update(kid2, {"total_limit": 3})
    assert keys.verify(secret2)["id"] == kid2


def test_sub_key_model_and_pool_scope():
    kid, _ = keys.generate("限定", "sub", models=["wb-*", "workbuddy/exact"], pool_scope=["workbuddy"])
    row = db.one("SELECT * FROM gateway_keys WHERE id = ?", (kid,))
    assert keys.allows_model(row, "wb-pro", "workbuddy")
    assert keys.allows_model(row, "wb-pro")
    assert keys.allows_model(row, "workbuddy/wb-1")
    assert keys.allows_model(row, "workbuddy/exact")
    assert not keys.allows_model(row, "trae-pro", "workbuddy")
    assert keys.allows_pool(row, "workbuddy") and not keys.allows_pool(row, "trae")

    master_id, _ = keys.generate("主", "master")
    master_row = db.one("SELECT * FROM gateway_keys WHERE id = ?", (master_id,))
    assert keys.allows_model(master_row, "anything") and keys.allows_pool(master_row, "qoder")
    assert keys.allows_account(master_row, 99)

    with pytest.raises(ValueError):
        keys.generate("坏", "sub", pool_scope=["nope"])
    with pytest.raises(ValueError):
        keys.generate("坏", "sub", expires_at="not-a-date")
    with pytest.raises(ValueError):
        keys.generate("坏", "sub", total_limit=-1)


def test_gateway_key_api_restrictions(client):
    r = client.post("/api/gateway/keys", json={
        "label": "限模型", "kind": "sub", "daily_limit": 5, "total_limit": 100,
        "models": ["wb-*"], "pool_scope": ["workbuddy"], "expires_at": "2099-01-01T00:00"})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["models"] == ["wb-*"] and data["pool_scope"] == ["workbuddy"]
    assert data["total_limit"] == 100 and data["expires_at"] == "2099-01-01T00:00:00"
    assert data["expired"] is False
    kid = r.json()["id"]
    r = client.put(f"/api/gateway/keys/{kid}", json={"models": "trae-*, wb-pro", "pool_scope": ["trae"],
                                                     "total_limit": 9})
    assert r.status_code == 200
    assert r.json()["models"] == ["trae-*", "wb-pro"] and r.json()["pool_scope"] == ["trae"]
    assert r.json()["total_limit"] == 9
    assert client.put(f"/api/gateway/keys/{kid}", json={"pool_scope": ["nope"]}).status_code == 422
    assert client.put(f"/api/gateway/keys/{kid}", json={"expires_at": "bad"}).status_code == 422
    assert client.put(f"/api/gateway/keys/{kid}", json={"total_limit": -1}).status_code == 422
    assert client.post("/api/gateway/keys", json={"label": "坏", "daily_limit": "x"}).status_code == 422
    # 到期时间清空
    assert client.put(f"/api/gateway/keys/{kid}", json={"expires_at": ""}).json()["expires_at"] is None


def test_pool_order_and_model_list_respect_key_scope():
    kid, _ = keys.generate("限池", "sub", pool_scope=["trae"], models=["trae-x"])
    row = db.one("SELECT * FROM gateway_keys WHERE id = ?", (kid,))
    req = internal.normalize({"model": "trae-x", "messages": [{"role": "user", "content": "hi"}]}, "openai")
    assert gw_server.pool_order(req, row) == ["trae"]
    models = gw_server._model_list(row)
    ids = [m["id"] for m in models]
    assert "trae-x" in ids
    assert all(m["owned_by"] in ("trae", "gateway") for m in models)
    # 路由表指向被禁止的池时也不能绕过池范围
    gw.update({"gateway_model_routes": {"trae-x": {"pool": "workbuddy"}}})
    assert gw_server.pool_order(req, row) == ["trae"]
    # 显式写了被禁止的池前缀：不得静默落到别的池
    blocked = internal.normalize({"model": "workbuddy/wb-pro",
                                  "messages": [{"role": "user", "content": "hi"}]}, "openai")
    assert gw_server.pool_order(blocked, row) == []


def test_gateway_dispatch_enforces_model_allowlist(client):
    gw.update({"gateway_enabled": True})
    _kid, secret = keys.generate("限模型", "sub", models=["allowed-*"])
    r = client.post("/gateway/v1/chat/completions", headers={"Authorization": f"Bearer {secret}"},
                    json={"model": "blocked-model", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "model_not_allowed"
    # /v1/models 也只列出允许的模型
    listed = client.get("/gateway/v1/models", headers={"Authorization": f"Bearer {secret}"}).json()["data"]
    assert all(item["id"] in ("allowed-*", "none") or item["id"].startswith("allowed-") for item in listed)


# ---------------------------------------------------------------- 一键扫描本机账号 / 批量导入
def test_scan_all_and_import_batch(client, monkeypatch):
    def fake_scan(platform):
        if platform == "trae":
            return [{"platform": "trae", "edition": "cn", "label": "Trae（测试）", "source": "/fake/trae",
                     "ready": True, "error": "", "note": "", "needs_key": False, "key_id": ""}]
        return []

    monkeypatch.setattr(local, "scan", fake_scan)
    r = client.get("/api/import/scan-all")
    assert r.status_code == 200
    data = r.json()
    assert data["ready"] == 1 and len(data["platforms"]) == len(local.PLATFORMS)
    trae = next(p for p in data["platforms"] if p["platform"] == "trae")
    assert trae["name"] == registry.platform_name("trae") and trae["ready"] == 1
    assert trae["items"][0]["label"] == "Trae（测试）"

    cred = json.dumps({"token": "tok-123", "edition": "cn"}, ensure_ascii=False)
    monkeypatch.setattr(local, "credential_for", lambda platform, source: (cred, "cn", "Trae（测试）"))
    r = client.post("/api/accounts/import-batch", json={"items": [
        {"platform": "trae", "source": "/fake/trae"},
        {"platform": "nope", "source": "/x"},
    ]})
    assert r.status_code == 200
    body = r.json()
    assert body["created"] == 1 and body["skipped"] == 0 and body["failed"] == 1 and body["ok"] is False
    accts = client.get("/api/accounts").json()
    assert len(accts) == 1 and accts[0]["alias"] == "Trae（测试）" and accts[0]["platform"] == "trae"
    # 同一份凭据再导入一次：跳过而不是重复建号
    again = client.post("/api/accounts/import-batch",
                        json={"items": [{"platform": "trae", "source": "/fake/trae"}]}).json()
    assert again["skipped"] == 1 and again["created"] == 0 and again["ok"] is True
    assert again["data"][0]["account_id"] == accts[0]["id"]
    assert client.post("/api/accounts/import-batch", json={"items": []}).status_code == 422


# ---------------------------------------------------------------- 导出
def test_accounts_csv_export_has_no_credentials(client):
    aid = add_account(client, platform="doubao", alias="主力,号", group_name="工作", tags=["付费", "常用"],
                      cred=json.dumps({"mock": True, "points": 100, "token": "secret-token-xyz"}))
    today = config.today().isoformat()
    db.insert("checkin_records", {
        "account_id": aid, "checkin_date": today, "result": "ok", "gained_points": 10,
        "points_before": 100, "points_after": 110, "streak_days": 2, "detail_json": "{}", "attempts": 1,
        "code": "", "started_at": db.now(), "finished_at": db.now()})
    r = client.get("/api/accounts.csv")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert 'filename="aicontrol-accounts-' in r.headers["content-disposition"]
    text = r.content.decode("utf-8")
    assert text.startswith("﻿")
    rows = list(csv.reader(io.StringIO(text[1:])))
    assert rows[0] == list(export_service.ACCOUNT_COLUMNS)
    assert len(rows) == 2
    assert rows[1][1] == "主力,号" and rows[1][2] == registry.platform_name("doubao")
    assert rows[1][4] == "工作" and rows[1][5] == "付费、常用"
    assert rows[1][9] == "ok" and rows[1][10] == "10"
    assert "secret-token-xyz" not in text and "credential" not in text.lower()


def test_task_runs_csv_export_filters_by_task_and_days(client):
    def add_task(name):
        return db.insert("tasks", {"name": name, "cron": "0 8 * * *", "enabled": 1, "adapter_actions": "[]",
                                   "options_json": "", "created_at": db.now()})

    task_a, task_b = add_task("早签到"), add_task("晚补签")
    now = config.now()
    today_iso = now.isoformat(timespec="seconds")
    old_iso = (now - timedelta(days=40)).isoformat(timespec="seconds")
    units = [{"result": "ok", "gained_points": 5, "skipped": False},
             {"result": "failed", "gained_points": 0, "skipped": False},
             {"result": "ok", "gained_points": 99, "skipped": True}]
    today_run = db.insert("task_runs", {
        "task_id": task_a, "status": "success", "kind": "schedule", "step": 0, "log": "[OK] 甲\n",
        "results_json": json.dumps(units, ensure_ascii=False), "started_at": today_iso,
        "finished_at": today_iso, "retry_at": None})
    db.insert("task_runs", {
        "task_id": task_a, "status": "failed", "kind": "retry", "step": 2, "log": "old\n",
        "results_json": "[]", "started_at": old_iso, "finished_at": old_iso, "retry_at": None})
    db.insert("task_runs", {
        "task_id": task_b, "status": "success", "kind": "schedule", "step": 0, "log": "other\n",
        "results_json": "[]", "started_at": today_iso, "finished_at": today_iso, "retry_at": None})

    r = client.get("/api/tasks/runs.csv")
    assert r.status_code == 200, r.text
    assert 'filename="aicontrol-task-runs-' in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8")[1:])))
    assert rows[0] == list(export_service.TASK_RUN_COLUMNS) and len(rows) == 4

    detail = next(row for row in rows[1:] if row[0] == str(today_run))
    assert detail[1] == str(task_a) and detail[2] == "早签到" and detail[4] == "success"
    assert detail[9] == "3" and detail[10] == "1" and detail[11] == "5"         # 结果数 / 未完成数 / 积分（跳过项不计）
    assert "[OK] 甲\n" in detail[12] or "[OK] 甲" in detail[12]

    by_task = list(csv.reader(io.StringIO(
        client.get(f"/api/tasks/runs.csv?task_id={task_a}").content.decode("utf-8")[1:])))
    assert len(by_task) == 3 and all(row[1] == str(task_a) for row in by_task[1:])

    recent = list(csv.reader(io.StringIO(
        client.get("/api/tasks/runs.csv?days=7").content.decode("utf-8")[1:])))
    assert len(recent) == 3 and all("old" not in row[12] for row in recent[1:])
    assert client.get("/api/tasks/runs.csv?days=abc").status_code == 422


# ---------------------------------------------------------------- 批量签到错峰
def test_jitter_setting_and_batch_checkin(client, monkeypatch):
    cfg = client.get("/api/notify/config").json()
    assert cfg["checkin_jitter_seconds"] == 0
    assert client.put("/api/notify/config", json={"checkin_jitter_seconds": 61}).status_code == 422
    assert client.put("/api/notify/config", json={"checkin_jitter_seconds": 3}).json()["checkin_jitter_seconds"] == 3

    ids = [add_account(client, alias=name) for name in ("甲", "乙", "丙")]
    sleeps = []
    monkeypatch.setattr(cs, "_sleep", lambda seconds: sleeps.append(seconds))
    r = client.post("/api/accounts/batch", json={"ids": ids, "action": "checkin"}).json()
    assert all(item["ok"] for item in r["data"])
    assert len(sleeps) == 2 and all(1 <= seconds <= 3 for seconds in sleeps)

    sleeps.clear()
    client.put("/api/notify/config", json={"checkin_jitter_seconds": 0})
    client.post("/api/checkins/run")
    assert sleeps == []


def test_task_runner_jitters_between_accounts(client, monkeypatch):
    for name in ("甲", "乙"):
        add_account(client, alias=name)
    task = client.post("/api/tasks", json={
        "name": "早签到", "cron": "0 8 * * *", "enabled": True,
        "adapter_actions": [{"platform": "doubao", "action": "checkin"}]}).json()
    client.put("/api/notify/config", json={"checkin_jitter_seconds": 2})
    sleeps = []
    monkeypatch.setattr(cs, "_sleep", lambda seconds: sleeps.append(seconds))
    r = client.post(f"/api/tasks/{task['id']}/run")
    assert r.status_code == 200 and r.json()["data"]["ok"] == 2
    assert len(sleeps) == 1 and 1 <= sleeps[0] <= 2

def test_register_expiry_syncs_package_list_without_duplicates(client):
    from app.services import checkin_service as cs
    aid = add_account(client, platform="badazi", alias="搭子")
    detail = {"expiries": [{"expire_at": "2027-01-10", "points": 369},
                           {"expire_at": "2027-01-11", "points": 500}]}
    with db.tx() as c:
        cs.register_expiry(c, aid, detail)
    rows = db.all("SELECT * FROM point_expiries WHERE account_id = ? ORDER BY expire_at", (aid,))
    assert [(r["expire_at"], r["points"], r["source"], r["ref_id"]) for r in rows] == [
        ("2027-01-10", 369, "reported", "pkg:2027-01-10"),
        ("2027-01-11", 500, "reported", "pkg:2027-01-11")]
    # 模拟已提醒过第一笔 → 下一次同步余额变化：原地更新、保留 notified_flags，并把不再存在的日期删掉
    db.update("point_expiries", rows[0]["id"], {"notified_flags": '{"warn": true}'})
    with db.tx() as c:
        cs.register_expiry(c, aid, {"expiries": [{"expire_at": "2027-01-10", "points": 380}]})
    rows = db.all("SELECT * FROM point_expiries WHERE account_id = ?", (aid,))
    assert len(rows) == 1 and rows[0]["points"] == 380 and "warn" in rows[0]["notified_flags"]
    # 积分包用完后列表为空：清掉积分包过期项
    with db.tx() as c:
        cs.register_expiry(c, aid, {"expiries": []})
    assert db.scalar("SELECT COUNT(*) FROM point_expiries WHERE account_id = ?", (aid,)) == 0

def test_account_points_api_delegates_and_reports_unsupported(client, monkeypatch):
    from app.services import channel_service
    aid = add_account(client, platform="doubao", alias="不支持真实明细")
    data = client.get(f"/api/accounts/{aid}/points").json()
    assert data["supported"] is False and "本地记账" in data["message"]

    class FakeAdapter:
        def points_detail(self, days=30, limit=30):
            return {"ok": True, "supported": True, "days": days, "limit": limit,
                    "balance": {"points": 7, "points_exact": 7.5}}

    monkeypatch.setattr(channel_service, "http_adapter", lambda row, **kw: FakeAdapter())
    data = client.get(f"/api/accounts/{aid}/points?days=7&limit=5").json()
    assert data["ok"] is True and data["days"] == 7 and data["limit"] == 5
    assert client.get("/api/accounts/99999/points").status_code == 404


def test_account_campaigns_api_delegates_and_reports_unsupported(client, monkeypatch):
    """F06：活动档期接口——没有 campaigns() 的平台报 supported=false；有就原样转出去；账号不存在 404。"""
    from app.services import channel_service
    aid = add_account(client, platform="doubao", alias="没有档期")
    data = client.get(f"/api/accounts/{aid}/campaigns").json()
    assert data["supported"] is False and "活动档期" in data["message"]

    class FakeAdapter:
        def campaigns(self):
            return {"ok": True, "supported": True, "campaigns": [{"key": "daily"}]}

    monkeypatch.setattr(channel_service, "http_adapter", lambda row, **kw: FakeAdapter())
    data = client.get(f"/api/accounts/{aid}/campaigns").json()
    assert data["ok"] is True and data["campaigns"][0]["key"] == "daily"
    assert client.get("/api/accounts/99999/campaigns").status_code == 404

def test_account_invites_api_delegates_and_reports_unsupported(client, monkeypatch):
    """F19：邀请码只读展示接口——没有 invites() 的平台报 supported=false；有就原样转出去；账号不存在 404。"""
    from app.services import channel_service
    aid = add_account(client, platform="doubao", alias="没有邀请码")
    data = client.get(f"/api/accounts/{aid}/invites").json()
    assert data["supported"] is False and "邀请码" in data["message"]

    class FakeAdapter:
        def invites(self):
            return {"ok": True, "supported": True, "invites": [{"code": "ABC"}]}

    monkeypatch.setattr(channel_service, "http_adapter", lambda row, **kw: FakeAdapter())
    data = client.get(f"/api/accounts/{aid}/invites").json()
    assert data["ok"] is True and data["invites"][0]["code"] == "ABC"
    assert client.get("/api/accounts/99999/invites").status_code == 404


def test_account_community_api_delegates_and_reports_unsupported(client, monkeypatch):
    """F119：小浣熊社区打卡只读状态接口——其它平台 supported=false；有就原样转出去；账号不存在 404。"""
    from app.services import channel_service
    aid = add_account(client, platform="doubao", alias="没有社区打卡")
    data = client.get(f"/api/accounts/{aid}/community").json()
    assert data["supported"] is False and "社区打卡" in data["message"]

    class FakeAdapter:
        def community_status(self):
            return {"ok": True, "supported": True, "today_checked_in": True, "total_checkin_days": 5,
                    "draw_count": 0, "nut_balance": 52,
                    "draws": [{"prize": "坚果 ×8", "at": "2026-12-23T02:42:38+08:00"}]}

    monkeypatch.setattr(channel_service, "http_adapter", lambda row, **kw: FakeAdapter())
    data = client.get(f"/api/accounts/{aid}/community").json()
    assert data["ok"] is True and data["total_checkin_days"] == 5 and data["draws"][0]["prize"] == "坚果 ×8"
    assert client.get("/api/accounts/99999/community").status_code == 404


def test_http_adapter_ignores_account_channel_and_demo_is_not_real(client):
    from app import security
    from app.adapters.trae import TraeAdapter
    from app.services import channel_service
    rid = db.insert("accounts", {
        "platform": "trae", "alias": "通道测试", "status": "active", "channel": "cdp",
        "credential_ref": security.encrypt(json.dumps({"token": "t", "device_id": "d"})),
        "created_at": db.now()})
    row = db.one("SELECT * FROM accounts WHERE id = ?", (rid,))
    assert isinstance(channel_service.http_adapter(row), TraeAdapter)
    demo = add_account(client, platform="doubao", alias="演示账号")
    data = client.get(f"/api/accounts/{demo}/points").json()
    assert data["supported"] is False and "演示" in data["message"]

def test_demo_flag_and_purge_demo_accounts(client):
    from app.services import maintenance
    demo = add_account(client, platform="doubao", alias="演示甲")
    real = add_account(client, platform="badazi", alias="真号", cred=json.dumps({"cookie": "c=1", "csrf": "x"}))
    accts = {a["id"]: a for a in client.get("/api/accounts").json()}
    assert accts[demo]["demo"] is True and accts[real]["demo"] is False
    db.insert("checkin_records", {"account_id": demo, "checkin_date": config.today().isoformat(), "result": "ok",
                                  "gained_points": 10, "points_before": 0, "points_after": 10, "streak_days": 1,
                                  "detail_json": "{}", "attempts": 1, "code": "", "started_at": db.now(),
                                  "finished_at": db.now()})
    db.insert("notifications", {"channel": "none", "title": "签到没成功：演示甲", "payload": "演示甲",
                                "status": "skipped", "event": "checkin_failed"})
    result = maintenance.purge_demo_accounts()
    assert demo in result["accounts"] and real not in result["accounts"]
    assert db.one("SELECT id FROM accounts WHERE id = ?", (demo,)) is None
    assert db.one("SELECT id FROM accounts WHERE id = ?", (real,)) is not None
    assert db.scalar("SELECT COUNT(*) FROM checkin_records WHERE account_id = ?", (demo,)) == 0
    assert db.scalar("SELECT COUNT(*) FROM notifications WHERE title LIKE ?", ("%演示甲%",)) == 0

def test_account_overview_exposes_platform_username(client, monkeypatch):
    aid = add_account(client, platform="badazi", alias="备注别名", cred=json.dumps({"username": "tester", "cookie": "c=1"}))
    acc = client.get(f"/api/accounts/{aid}").json()
    assert acc["alias"] == "备注别名" and acc["username"] == "tester"
    # 演示账号不提取用户名
    demo = add_account(client, platform="doubao", alias="演示乙")
    assert client.get(f"/api/accounts/{demo}").json()["username"] == ""
    # WorkBuddy 从 JWT 的 preferred_username 取用户名
    from helpers import jwt
    token = jwt(preferred_username="15700001111", email="")
    aid2 = add_account(client, platform="workbuddy", alias="WB", cred=json.dumps({"accessToken": token}))
    assert client.get(f"/api/accounts/{aid2}").json()["username"] == "15700001111"
    # 豆包按 cookie 里的 uid_tt 匹配本机配置的用户名
    from app.adapters import local as local_mod
    monkeypatch.setattr(local_mod, "doubao_work_profiles", lambda: ["/fake/profile"])
    monkeypatch.setattr(local_mod, "read_doubao_work", lambda p: {"cookie": "uid_tt=abc; sessionid=s", "username": "豆包小明"})
    aid3 = add_account(client, platform="doubao", alias="豆包", cred=json.dumps({"cookie": "uid_tt=abc; sessionid=x"}))
    assert client.get(f"/api/accounts/{aid3}").json()["username"] == "豆包小明"


def test_account_overview_reports_edition(client):
    """F05 补：账号的版本（国内 / 国际）从凭据读：edition=intl 或国际站域名算国际版，读不出来按国内版。"""
    add_account(client, platform="workbuddy", alias="国内号", cred=json.dumps({"accessToken": "at-1", "edition": "cn"}))
    add_account(client, platform="workbuddy", alias="国际号", cred=json.dumps({"accessToken": "at-2", "edition": "intl"}))
    add_account(client, platform="workbuddy", alias="国际域名",
                cred=json.dumps({"auth": {"token": "t", "domain": "codebuddy.workbuddy.ai"}}))
    add_account(client, platform="doubao", alias="演示", cred=MOCK_CRED())
    got = {a["alias"]: a["edition"] for a in client.get("/api/accounts").json()}
    assert got == {"国内号": "cn", "国际号": "intl", "国际域名": "intl", "演示": "cn"}
    # 列表与详情同一口径
    assert all("edition" in a for a in client.get("/api/accounts").json())
    intl_id = next(a["id"] for a in client.get("/api/accounts").json() if a["alias"] == "国际号")
    assert client.get(f"/api/accounts/{intl_id}").json()["edition"] == "intl"

def test_official_lottery_proxy_page_and_api(client, monkeypatch):
    from app.services import official_lottery as off
    monkeypatch.setattr(off, "_start_prefetch", lambda account: None)
    aid = add_account(client, platform="badazi", alias="官方页",
                      cred=json.dumps({"cookie": "BDUSS=b; bce-user-info=\"csrf1\"", "csrf": "csrf1"}))
    monkeypatch.setattr(off, "_fetch_page",
                        lambda url, account=None: (200, "<!doctype html><title>百度搭子</title><body>official</body>",
                                     "text/html; charset=utf-8"))
    calls = []

    class FakeResp:
        status_code = 200
        content = b'{"success":true,"result":{"remaining_draws":1}}'
        text = content.decode()
        headers = {"content-type": "application/json; charset=utf-8"}

    def fake_forward(method, path_query, headers, body, account=None):
        calls.append((method, path_query, headers, body, account))
        return FakeResp()

    monkeypatch.setattr(off, "_forward", fake_forward)
    r = client.get(f"/app/booster?account_id={aid}")
    assert r.status_code == 200 and "百度搭子" in r.text and "official" in r.text
    assert "https://*.bdstatic.com" in r.headers["content-security-policy"]
    assert "frame-ancestors 'self'" in r.headers["content-security-policy"]
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert f"aic_official_acct={aid}" in r.headers.get("set-cookie", "")
    assert r.headers.get("cache-control") == "no-store"

    r = client.get("/api/dumate/activity/growth-plan/draw/status?x=1")
    assert r.status_code == 200 and r.json()["result"]["remaining_draws"] == 1
    method, path_query, headers, body, account = calls[-1]
    assert (method, path_query) == ("GET", "/api/dumate/activity/growth-plan/draw/status?x=1")
    assert account and account["platform"] == "badazi"
    assert "BDUSS=b" in headers["Cookie"] and headers["csrftoken"] == "csrf1"
    assert headers["Origin"] == off.API_UPSTREAM

    r = client.post("/api/dumate/activity/growth-plan/draw", content=b'{"request_id":"r1"}',
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 200 and calls[-1][0] == "POST" and calls[-1][3] == b'{"request_id":"r1"}'
    assert client.get("/api/dumate-not-a-proxy").status_code in (404, 405)

    trae = add_account(client, platform="trae", alias="别的平台",
                       cred=json.dumps({"token": "t", "device_id": "d"}))
    assert client.get(f"/app/booster?account_id={trae}").status_code == 404
    client.cookies.clear()
    # 没有本地 cookie 时回落第一个百度搭子账号（直接打开 /app/booster 也能用）
    assert client.get("/api/dumate/user/info").status_code == 200
    assert "BDUSS=b" in calls[-1][2]["Cookie"]


def test_official_lottery_proxy_page_falls_back_on_upstream_error(client, monkeypatch):
    from app.services import official_lottery as off
    monkeypatch.setattr(off, "_start_prefetch", lambda account: None)
    add_account(client, platform="badazi", alias="官方页",
                cred=json.dumps({"cookie": "c=1", "csrf": "x"}))
    monkeypatch.setattr(off, "_fetch_page", lambda url, account=None: (_ for _ in ()).throw(RuntimeError("boom")))
    r = client.get("/app/booster")
    assert r.status_code == 502 and "官方页面暂时打不开" in r.text


def test_platform_lottery_auto_config_and_managed_draw(client, monkeypatch, tmp_path):
    import os
    from app import config as cfg
    from app.adapters.base import AdapterResult
    from app.services import channel_service, checkin_service as cs, maintenance
    # 用临时数据隔离（本用例会创建真实平台账号与抽奖配置）
    aid = add_account(client, platform="badazi", alias="抽奖号", cred=json.dumps({"cookie": "c=1", "csrf": "x"}))
    db.insert("point_ledgers", {"account_id": aid, "ts": db.now(), "change": 500, "balance_after": 500,
                                "reason": "signin", "ref_id": "seed-ledger", "note": "测试"})
    lots = client.get("/api/lottery").json()
    lot = next((l for l in lots if l["platform"] == "badazi"), None)
    assert lot and lot["real"] is True and lot["cost_points"] == 0 and lot["name"] == "百度搭子积分抽奖"

    class FakeLotteryAdapter:
        def lottery_status(self):
            return {"ok": True, "supported": True, "remaining_draws": 1}

        def lottery(self, lottery=None):
            return AdapterResult(result="ok", gained_points=10, points_after=510, writes=1,
                                 message="抽奖成功：10积分，剩余 0 次抽奖机会",
                                 detail={"prize": "10积分", "platform_managed": True, "remaining_draws": 0})

    monkeypatch.setattr(channel_service, "build", lambda a, dry_run=False: FakeLotteryAdapter())
    row = db.one("SELECT * FROM lotteries WHERE id = ?", (lot["id"],))
    r = cs.run_lottery(aid, row)
    assert r["ok"] is True and r["result"] == "ok" and r["prize"] == "10积分"
    assert r["cost_points"] == 0 and r["won_points"] == 10 and r["points_after"] == 510
    rec = db.one("SELECT * FROM lottery_records WHERE lottery_id = ?", (lot["id"],))
    assert rec["account_id"] == aid and rec["cost_points"] == 0 and rec["won_points"] == 10 and rec["prize"] == "10积分"

