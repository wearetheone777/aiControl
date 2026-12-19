"""F42：出站代理池 CRUD、凭据加密、账号绑定、HTTP / 网关接线和备份。"""
import json
import os
from datetime import timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters.http import JsonClient
from app.db import init_db, reset_data
from app.main import app
from app.services import backup_service, channel_service, credit_service, proxy_service


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def test_proxy_url_is_encrypted_and_never_returned_with_credentials():
    created = proxy_service.create({
        "label": "住宅 A", "url": "http://alice:top-secret@proxy.example:8080",
        "expires_at": "2030-01-02"})
    assert created["url"] == "http://***@proxy.example:8080"
    assert "alice" not in json.dumps(created) and "top-secret" not in json.dumps(created)
    row = db.one("SELECT * FROM proxies")
    assert row["url_ref"] != "http://alice:top-secret@proxy.example:8080"
    assert security.decrypt(row["url_ref"]) == "http://alice:top-secret@proxy.example:8080"
    changed = proxy_service.update(created["id"], {"enabled": False, "expires_at": None})
    assert changed["enabled"] is False and changed["expires_at"] is None


def test_proxy_validation_rejects_bad_urls_without_echoing_credentials():
    for raw in ("", "ftp://host:21", "http://user:do-not-echo@/missing-host",
                "http://host:8080/path?q=1", "http://host:99999"):
        with pytest.raises(ValueError) as exc:
            proxy_service.clean_url(raw)
        assert "do-not-echo" not in str(exc.value)
    assert proxy_service.clean_url("socks5h://[::1]:1080") == "socks5h://[::1]:1080"


def test_proxy_batch_import_reports_bad_lines_without_leaking_urls():
    out = proxy_service.import_many({"text": (
        "住宅 A | http://u:import-secret@127.0.0.1:8080 | 2030-01-01\n"
        "socks5://127.0.0.1:1080\n"
        "坏行 | ftp://u:bad-secret@127.0.0.1:21\n")})
    assert (out["created"], out["failed"]) == (2, 1)
    assert out["data"][0]["url"] == "http://***@127.0.0.1:8080"
    assert "import-secret" not in json.dumps(out) and "bad-secret" not in json.dumps(out)
    assert db.scalar("SELECT COUNT(*) FROM proxies") == 2


def test_proxy_crud_api_binding_and_delete_unbinds_accounts(monkeypatch):
    with TestClient(app) as client:
        made = client.post("/api/proxies", json={
            "label": "代理一", "url": "http://user:pw@127.0.0.1:8888"})
        assert made.status_code == 200 and made.json()["url"] == "http://***@127.0.0.1:8888"
        proxy_id = made.json()["id"]
        assert client.post("/api/proxies", json={"label": "坏", "url": "ftp://x:1"}).status_code == 422
        account = client.post("/api/accounts", json={
            "platform": "trae", "alias": "代理号", "credential_ref": "{}", "proxy_id": proxy_id})
        assert account.status_code == 200 and account.json()["proxy_id"] == proxy_id
        assert client.put(f"/api/accounts/{account.json()['id']}", json={"proxy_id": 99999}).status_code == 422
        monkeypatch.setattr(proxy_service, "probe", lambda pid: {
            "ok": True, "message": "出口 IP：203.0.113.5", "latency_ms": 12,
            "data": proxy_service.public(proxy_service._row(pid))})
        tested = client.post(f"/api/proxies/{proxy_id}/test", json={})
        assert tested.status_code == 200 and tested.json()["ok"] is True
        assert client.delete(f"/api/proxies/{proxy_id}").status_code == 200
        assert client.get("/api/accounts").json()[0]["proxy_id"] is None


def test_probe_records_exit_ip_and_redacts_failure_text():
    proxy_id = proxy_service.create({"label": "出口", "url": "http://127.0.0.1:8888"})["id"]
    ok_transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"ip": "203.0.113.9"}))
    result = proxy_service.probe(proxy_id, lambda: httpx.Client(transport=ok_transport))
    assert result["ok"] is True and result["data"]["last_ip"] == "203.0.113.9"

    def boom(request):
        raise RuntimeError("Authorization: Bearer probe-secret-value")

    failed = proxy_service.probe(proxy_id, lambda: httpx.Client(transport=httpx.MockTransport(boom)))
    assert failed["ok"] is False and failed["data"]["last_ok"] is False
    assert "probe-secret-value" not in failed["message"] and "***" in failed["message"]


def test_http_adapter_receives_bound_proxy_and_disabled_falls_back(monkeypatch):
    proxy_id = proxy_service.create({"label": "出口", "url": "http://127.0.0.1:8888"})["id"]
    account_id = db.insert("accounts", {
        "platform": "trae", "alias": "A", "status": "active", "channel": "http",
        "credential_ref": security.encrypt(json.dumps({"token": "x"})),
        "created_at": db.now(), "proxy_id": proxy_id})

    class DummyClient:
        def __init__(self):
            self.urls = []

        def set_proxy(self, url):
            self.urls.append(url)

    class DummyAdapter:
        def __init__(self):
            self.http = DummyClient()
            self.allow_refresh = True

    adapter = DummyAdapter()
    monkeypatch.setattr(channel_service, "get_adapter", lambda *a, **kw: adapter)
    built = channel_service.build(db.one("SELECT * FROM accounts WHERE id = ?", (account_id,)))
    assert built is adapter and adapter.http.urls == ["http://127.0.0.1:8888"]

    proxy_service.update(proxy_id, {"enabled": False})
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    assert proxy_service.for_account(row) is None
    direct = JsonClient()
    direct.set_proxy("socks5://127.0.0.1:1080")
    assert direct._proxy == "socks5://127.0.0.1:1080"
    direct._client.close()


def test_expiring_proxy_appears_in_dashboard_todos():
    proxy_service.create({
        "label": "快到期", "url": "http://127.0.0.1:8888",
        "expires_at": (config.today() + timedelta(days=3)).isoformat()})
    todo = [item for item in credit_service.todos()["items"] if item["key"] == "proxy_expiring"]
    assert todo and todo[0]["level"] == "warn" and "快到期（3 天）" in todo[0]["detail"]


def test_backup_round_trip_keeps_proxy_and_binding_but_no_credentials_omits_it():
    proxy_service.create({"label": "出口 A", "url": "http://first:p@127.0.0.1:8888"})
    proxy_id = proxy_service.create({"label": "出口 A", "url": "http://u:p@127.0.0.1:8889"})["id"]
    db.insert("accounts", {
        "platform": "trae", "alias": "绑定号", "status": "active",
        "credential_ref": security.encrypt(json.dumps({"token": "x"})),
        "created_at": db.now(), "proxy_id": proxy_id})
    envelope = backup_service.export("backup-pass", include_credentials=True)
    reset_data()
    result = backup_service.import_backup(envelope, "backup-pass", "replace")
    rows = db.all("SELECT * FROM proxies ORDER BY id")
    account = db.one("SELECT * FROM accounts")
    assert result["proxies"] == 2 and all(row["label"] == "出口 A" for row in rows)
    assert security.decrypt(rows[1]["url_ref"]) == "http://u:p@127.0.0.1:8889"
    assert account["proxy_id"] == rows[1]["id"]         # 同名代理也不能绑错

    reset_data()
    proxy_service.create({"label": "秘密出口", "url": "http://u:p@127.0.0.1:8888"})
    no_creds = backup_service.export("backup-pass", include_credentials=False)
    reset_data()
    backup_service.import_backup(no_creds, "backup-pass", "replace")
    assert db.scalar("SELECT COUNT(*) FROM proxies") == 0


def test_proxies_are_isolated_between_users(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    with db.owner_scope(1):
        made = proxy_service.create({"label": "用户一出口", "url": "http://127.0.0.1:8888"})
        assert [item["id"] for item in proxy_service.list_proxies()] == [made["id"]]
    with db.owner_scope(2):
        assert proxy_service.list_proxies() == []
        with pytest.raises(LookupError):
            proxy_service.update(made["id"], {"enabled": False})
