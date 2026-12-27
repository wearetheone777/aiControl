"""F104 云端同步（WebDAV）：配置校验、上传 / 清理 / 列目录 / 取回 / 还原、失败分类、定时作业挂钩、鉴权。

WebDAV 一律用内存里的假服务（回放器挂在 httpx.MockTransport 上）：一个目录、Basic 认证，支持
PROPFIND / MKCOL / PUT / GET / DELETE。不联网，不碰真实数据目录。
"""
import base64
import json
import os
from urllib.parse import quote

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app, build_app
from app.services import backup_service, runlog, sync_service
from app.services import task_service as ts

URL = "https://dav.example.com/dav/aic"
USER, PASSWORD, PASSPHRASE = "davuser", "davpass123", "sync-passphrase-1"
LAST = "Sat, 20 Dec 2026 01:30:00 GMT"
NOW = "2026-12-20 01:30:00"
NAME = "aicontrol-sync-20261220-013000.json"


def listing(files, other=("note.txt", "photo.jpg")):
    """一次 PROPFIND 的 Multi-Status：目录自己 + 别人的文件 + 我们的同步备份。"""
    rows = ['<d:response><d:href>/dav/aic/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/>'
            '</d:resourcetype></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>']
    rows += [f'<d:response><d:href>/dav/aic/{name}</d:href><d:propstat><d:prop><d:getcontentlength>3</d:getcontentlength>'
             f'<d:resourcetype/></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>' for name in other]
    rows += [f'<d:response><d:href>/dav/aic/{quote(name)}</d:href><d:propstat><d:prop>'
             f'<d:getcontentlength>{len(content)}</d:getcontentlength><d:getlastmodified>{stamp}</d:getlastmodified>'
             f'<d:resourcetype/></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>'
             for name, (content, stamp) in files.items()]
    return '<?xml version="1.0" encoding="utf-8"?><d:multistatus xmlns:d="DAV:">' + "".join(rows) + "</d:multistatus>"


def _basic(user, password):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


class FakeDav:
    """内存里的假 WebDAV：一个目录（可以一开始不存在）、Basic 认证，只认本功能的五个动作。"""

    def __init__(self, user=USER, password=PASSWORD, exists=True):
        self.user, self.password, self.exists = user, password, exists
        self.files: dict = {}                 # 文件名 -> (内容, Last-Modified)
        self.calls: list = []                 # (方法, 路径, 是否带了 Authorization)
        self.status = {}                      # 方法 -> 强制回的状态码（模拟服务端拒绝）
        self.listing_override = None          # 直接指定 PROPFIND 的回包
        self.digest = False                   # 401 时要求 Digest 认证

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method.upper(), request.url.path
        self.calls.append((method, path, "authorization" in request.headers))
        if self.status.get(method) == 401 or not self._authed(request):
            challenge = 'Digest realm="dav", nonce="abc"' if self.digest else 'Basic realm="dav"'
            return httpx.Response(401, headers={"www-authenticate": challenge})
        if method in self.status:
            return httpx.Response(self.status[method])
        if method == "PROPFIND":
            if not self.exists:
                return httpx.Response(404)
            body = self.listing_override if self.listing_override is not None else listing(self.files)
            return httpx.Response(207, content=body, headers={"content-type": "application/xml"})
        if method == "MKCOL":
            if self.exists:
                return httpx.Response(405)                  # 已经在了
            self.exists = True
            return httpx.Response(201)
        name = path.rsplit("/", 1)[-1]
        if method == "PUT":
            self.files[name] = (request.content, LAST)
            return httpx.Response(201)
        if method == "GET":
            if name not in self.files:
                return httpx.Response(404)
            return httpx.Response(200, content=self.files[name][0])
        if method == "DELETE":
            return httpx.Response(204) if self.files.pop(name, None) is not None else httpx.Response(404)
        return httpx.Response(405)

    def _authed(self, request) -> bool:
        return not self.user or request.headers.get("authorization") == _basic(self.user, self.password)

    def names(self):
        return sorted(self.files, reverse=True)


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


@pytest.fixture()
def logs(tmp_path, monkeypatch):
    """运行日志写到临时目录，用来看「同步失败」那一行里有没有带出密码。"""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    runlog.uninstall()
    assert runlog.install() is True
    return tmp_path / "logs"


@pytest.fixture()
def dav(monkeypatch):
    """假 WebDAV，并挂成同步服务的默认回放器：接口和调度作业里的调用也都不会出网。"""
    fake = FakeDav()
    monkeypatch.setattr(sync_service, "TRANSPORT", httpx.MockTransport(fake))
    return fake


def configured(**over):
    """存好一份可用的同步配置（默认开启）。"""
    body = {"sync_enabled": True, "sync_url": URL, "sync_username": USER, "sync_password": PASSWORD,
            "sync_passphrase": PASSPHRASE, **over}
    return sync_service.save_config(body)


def add(alias="一号", platform="trae"):
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": "active",
        "credential_ref": security.encrypt(json.dumps({"token": "t1", "device_id": "1234567890123456"})),
        "created_at": db.now()})


def aliases():
    return sorted(r["alias"] for r in db.all("SELECT alias FROM accounts"))


def old_files(count, start=1):
    return {f"aicontrol-sync-202612{day:02d}-010000.json": (b"{}", LAST)
            for day in range(start, start + count)}


# ---------------------------------------------------------------- 地址与配置
@pytest.mark.parametrize("value, expected", [
    ("https://dav.example.com/dav/aic", "https://dav.example.com/dav/aic/"),
    ("  HTTPS://Dav.Example.com:5005/dav/aic/  ", "https://dav.example.com:5005/dav/aic/"),   # 主机名不分大小写
    ("http://192.168.1.2:5244/dav/%E5%A4%87%E4%BB%BD", "http://192.168.1.2:5244/dav/%E5%A4%87%E4%BB%BD/"),
])
def test_clean_url_normalizes(value, expected):
    assert sync_service.clean_url(value) == expected


@pytest.mark.parametrize("value, word", [
    ("ftp://dav.example.com/x", "http"), ("https://user:pw@dav.example.com/x", "不要写进地址"),
    ("https://dav.example.com/x?token=abc", "查询串"), ("https://dav.example.com/x#frag", "查询串"),
    ("https://", "主机名"), ("https://a\nb/x", "换行"), ("dav.example.com/x", "http"),
])
def test_clean_url_rejects(value, word):
    with pytest.raises(sync_service.SyncError, match=word):
        sync_service.clean_url(value)


def test_save_config_keeps_secrets_private_and_validates(client):
    out = client.put("/api/sync/config", json={"sync_enabled": "false"})           # 只认真布尔
    assert out.status_code == 422 and "布尔" in out.json()["detail"]
    out = client.put("/api/sync/config", json={"sync_url": URL, "sync_enabled": True})   # 没有同步口令不能开
    assert out.status_code == 422 and "同步口令" in out.json()["detail"]
    out = client.put("/api/sync/config", json={"sync_url": "ftp://x/y"})
    assert out.status_code == 422 and "http" in out.json()["detail"]

    data = client.put("/api/sync/config", json={"sync_enabled": True, "sync_url": URL, "sync_username": USER,
                                                "sync_password": PASSWORD, "sync_passphrase": PASSPHRASE,
                                                "sync_keep": 4}).json()["data"]
    assert data["enabled"] is True and data["configured"] is True and data["problem"] == ""
    assert data["password_set"] is True and data["passphrase_set"] is True and data["keep"] == 4
    assert not {"sync_password", "sync_passphrase", "password", "passphrase"} & set(data)
    assert PASSWORD not in json.dumps(data) and PASSPHRASE not in json.dumps(data)
    # 密钥不传 = 沿用已保存的；传空串 = 清除
    data = client.put("/api/sync/config", json={"sync_username": "someone"}).json()["data"]
    assert data["username"] == "someone" and data["password_set"] is True
    data = client.put("/api/sync/config", json={"sync_password": ""}).json()["data"]
    assert data["password_set"] is False
    # 三次没通过校验的保存不进审计，通过的三次各记一条
    assert [item["action"] for item in db.all("SELECT action FROM audit_logs ORDER BY id")] == ["sync.config"] * 3


def test_sync_settings_cannot_be_changed_through_the_generic_settings_api(client):
    client.put("/api/notify/config", json={"sync_url": "https://evil.example.com/x", "sync_enabled": True,
                                           "sync_keep": 60, "sync_passphrase": "x"})
    out = sync_service.public_config()
    assert out["url"] == "" and out["enabled"] is False and out["keep"] == 10 and out["passphrase_set"] is False


def test_sync_settings_are_not_carried_in_any_backup():
    configured()
    assert db.one("SELECT value FROM settings WHERE key = 'sync_passphrase'")      # 确实存下了（密文）
    payload = backup_service._decrypt(backup_service.export("another-pass"), "another-pass")
    assert not [key for key in payload["settings"] if key.startswith("sync")]
    auto = backup_service._auto_payload(backup_service._auto_envelope())
    assert not [key for key in auto["settings"] if key.startswith("sync")]


def test_bad_saved_url_is_reported_not_raised():
    """库里的地址被手工改坏了：不抛错，原因报给面板，同步被跳过。"""
    configured()
    with db.owner_scope(None, write_owner=0), db.tx() as c:
        c.execute("UPDATE settings SET value = ? WHERE owner_id = 0 AND key = 'sync_url'",
                  (json.dumps("https://user:pw@host/x"),))
    conf = sync_service._config()
    assert conf["url"] == "" and "不要写进地址" in conf["url_error"]
    data = sync_service.public_config()
    assert data["url"] == "https://user:pw@host/x" and "不要写进地址" in data["problem"] and data["configured"] is False
    out = sync_service.upload()
    assert out["ok"] is False and out["skipped"] is True and "不要写进地址" in out["message"]


# ---------------------------------------------------------------- 测试连接 / 列目录
def test_check_creates_missing_dir_and_uses_unsaved_values(dav):
    dav.exists = False
    configured(sync_enabled=False, sync_passphrase="")          # 只存了地址，口令还没填；测试连接不需要口令
    conf = sync_service.config_with({"sync_url": URL + "/", "sync_username": USER, "sync_password": PASSWORD})
    out = sync_service.check(conf=conf)
    assert out["ok"] and "已创建" in out["message"] and out["message"].endswith("云端有 0 份同步备份")
    assert [call[:2] for call in dav.calls] == [("PROPFIND", "/dav/aic/"), ("MKCOL", "/dav/aic/"), ("PROPFIND", "/dav/aic/")]
    assert all(call[2] for call in dav.calls)                   # 每个请求都带了认证头


def test_check_reports_bad_form_values_without_saving(dav):
    out = sync_service.check(conf=sync_service.config_with({"sync_url": "https://u:p@host/x"}))
    assert out["ok"] is False and "不要写进地址" in out["message"] and dav.calls == []
    assert sync_service.public_config()["url"] == ""            # 没有落库


def test_check_reports_auth_failure_in_plain_words(dav):
    configured()
    dav.password = "changed-on-server"
    out = sync_service.check()
    assert out["ok"] is False and "认证没通过" in out["message"] and "changed-on-server" not in out["message"]


def test_list_remote_returns_only_our_files_newest_first(dav):
    configured()
    dav.files.update(old_files(3))
    dav.files["aicontrol-sync-20261225-235959.json"] = (b"12345", LAST)
    dav.files["note.txt"] = (b"abc", LAST)
    out = sync_service.list_remote()
    assert [item["filename"] for item in out] == ["aicontrol-sync-20261225-235959.json",
                                                 "aicontrol-sync-20261203-010000.json",
                                                 "aicontrol-sync-20261202-010000.json",
                                                 "aicontrol-sync-20261201-010000.json"]
    assert out[0]["size"] == 5 and out[0]["last_modified"] == LAST


@pytest.mark.parametrize("xml, word", [
    ('<?xml version="1.0"?><!DOCTYPE d [<!ENTITY x "y">]><d:multistatus xmlns:d="DAV:"/>', "DTD"),
    ("this is not xml", "XML"),
])
def test_listing_rejects_doctype_and_malformed_xml(dav, xml, word):
    configured()
    dav.listing_override = xml
    with pytest.raises(sync_service.SyncError, match=word) as caught:
        sync_service.list_remote()
    assert caught.value.remote is True


# ---------------------------------------------------------------- 上传
def test_upload_puts_a_passphrase_backup(dav):
    add()
    configured()
    out = sync_service.upload(now=NOW)
    assert out["ok"] and out["skipped"] is False and out["filename"] == NAME and out["accounts"] == 1
    assert out["message"] == f"已上传 {NAME}（账号 1 个）"
    envelope = json.loads(dav.files[NAME][0])
    assert envelope["format"] == backup_service.FORMAT and envelope.get("mode") != "local_key"   # 口令加密，不是本机密钥
    payload = backup_service._decrypt(envelope, PASSPHRASE)
    assert [a["alias"] for a in payload["accounts"]] == ["一号"] and payload["includes_credentials"] is True
    assert [call[:2] for call in dav.calls] == [("PROPFIND", "/dav/aic/"), ("PUT", "/dav/aic/" + NAME),
                                               ("PROPFIND", "/dav/aic/")]
    assert dav.calls[1][2] is True
    data = sync_service.public_config()
    assert data["last_at"] and data["last_result"] == out["message"]      # 面板上能看到「上次同步」
    assert PASSWORD not in json.dumps(data) and PASSPHRASE not in json.dumps(data)


def test_upload_can_leave_credentials_out(dav):
    add()
    configured(sync_include_credentials=False)
    out = sync_service.upload(now=NOW)
    assert "不含凭据" in out["message"]
    payload = backup_service._decrypt(json.loads(dav.files[NAME][0]), PASSPHRASE)
    assert payload["includes_credentials"] is False


def test_upload_prunes_our_old_files_but_never_touches_others(dav):
    configured(sync_keep=3)
    dav.files.update(old_files(6))                              # 20261201 … 20261206
    dav.files.update({"note.txt": (b"keep", LAST), "aicontrol-sync-bad.json": (b"x", LAST)})
    out = sync_service.upload(now=NOW)
    assert out["ok"] and len(out["removed"]) == 4 and "清理云端旧备份 4 份" in out["message"]
    assert [n for n in dav.names() if n not in ("note.txt", "aicontrol-sync-bad.json")] == [
        NAME, "aicontrol-sync-20261206-010000.json", "aicontrol-sync-20261205-010000.json"]
    assert len(dav.files) == 5                                    # 云端一共留 3 份（含这次的），别人的 2 个文件不动
    assert "note.txt" in dav.files and "aicontrol-sync-bad.json" in dav.files      # 别人的文件、名字不对的都不动
    assert [call[0] for call in dav.calls].count("DELETE") == 4


def test_upload_skips_when_disabled_or_incomplete(dav):
    assert sync_service.upload() == {"ok": False, "skipped": True, "message": "云端同步没有开启"}
    configured()                                                # 先开起来，再把同步口令清掉：开着但跑不了
    sync_service.save_config({"sync_passphrase": ""})
    out = sync_service.upload()
    assert out["ok"] is False and out["skipped"] is True and "同步口令" in out["message"]
    configured(sync_enabled=False)
    assert sync_service.upload()["skipped"] is True
    assert dav.calls == []                                      # 没有发出任何请求


@pytest.mark.parametrize("status, word", [(401, "认证没通过"), (403, "拒绝访问"), (404, "没有这个文件或目录"),
                                          (507, "空间不足"), (500, "HTTP 500")])
def test_upload_reports_webdav_failures_without_leaking_secrets(logs, dav, status, word):
    configured()
    dav.status["PUT"] = status
    out = sync_service.upload(now=NOW)
    assert out["ok"] is False and out["skipped"] is False and word in out["message"]
    lines = runlog.read()["lines"]
    text = json.dumps(out, ensure_ascii=False) + sync_service.public_config()["last_result"] \
        + "\n".join(line["message"] for line in lines)
    assert PASSWORD not in text and PASSPHRASE not in text
    assert any(line["level"] == "WARNING" and "云端同步" in line["message"] for line in lines)


def test_digest_auth_and_network_errors_get_plain_words(dav, monkeypatch):
    configured()
    dav.status["PUT"], dav.digest = 401, True
    assert "Digest" in sync_service.upload(now=NOW)["message"]

    def down(request):
        raise httpx.ConnectError("All connection attempts failed")
    monkeypatch.setattr(sync_service, "TRANSPORT", httpx.MockTransport(down))
    out = sync_service.upload(now=NOW)
    assert "连不上 WebDAV" in out["message"] and "ConnectError" in out["message"]


def test_prune_failure_does_not_turn_a_successful_upload_into_a_failure(monkeypatch):
    """新备份已经传上去了，之后的清理被拒：同步仍算成功，只是没有清理。"""
    configured(sync_keep=2)
    fake = FakeDav()
    fake.files.update(old_files(5))
    monkeypatch.setattr(sync_service, "TRANSPORT", httpx.MockTransport(fake))
    real = fake.__call__

    def flaky(request):
        if request.method.upper() == "PROPFIND" and request.headers.get("depth") == "1" and fake.files.get(NAME):
            return httpx.Response(403)                          # 上传成功之后的第二次列目录被拒
        return real(request)
    monkeypatch.setattr(sync_service, "TRANSPORT", httpx.MockTransport(flaky))
    out = sync_service.upload(now=NOW)
    assert out["ok"] is True and out["removed"] == [] and NAME in fake.files and len(fake.files) == 6


# ---------------------------------------------------------------- 取回与还原
def test_restore_round_trip_merge_and_replace(dav):
    add("留着", "trae")
    gone = add("会被删", "qoder")
    configured()
    sync_service.upload(now=NOW)
    db.execute("DELETE FROM accounts WHERE id = ?", (gone,))
    assert aliases() == ["留着"]

    sync_service.restore(NAME, "merge")
    assert aliases() == ["会被删", "留着"]                        # merge：只补本机没有的

    db.execute("DELETE FROM accounts WHERE id = ?", (gone,))
    add("新的", "doubao")
    sync_service.restore(NAME, "replace")
    assert aliases() == ["会被删", "留着"]                        # replace：以云端那份为准


def test_restore_rejects_foreign_names_and_wrong_passphrase(dav):
    configured()
    sync_service.upload(now=NOW)
    for bad in ("../etc/passwd", "note.txt", "aicontrol-sync-x.json", ""):
        with pytest.raises(sync_service.SyncError, match="只能取回"):
            sync_service.download(bad)
    with pytest.raises(sync_service.SyncError, match="下载失败") as caught:
        sync_service.download("aicontrol-sync-20260101-000000.json")
    assert caught.value.remote is True
    configured(sync_passphrase="another-pass")
    with pytest.raises(backup_service.BackupError):
        sync_service.restore(NAME, "merge")
    sync_service.save_config({"sync_passphrase": ""})             # 清掉口令（不重新开启）
    with pytest.raises(sync_service.SyncError, match="同步口令"):
        sync_service.restore(NAME)


def test_download_rejects_files_that_are_not_backups(dav):
    configured()
    dav.files[NAME] = (b"<html>login page</html>", LAST)
    with pytest.raises(sync_service.SyncError, match="JSON"):
        sync_service.download(NAME)
    dav.files[NAME] = (b'{"hello": 1}', LAST)
    with pytest.raises(sync_service.SyncError, match="不是 aiControl 的备份"):
        sync_service.download(NAME)


# ---------------------------------------------------------------- 接口
def test_sync_api_end_to_end(client, dav):
    client.put("/api/sync/config", json={"sync_enabled": True, "sync_url": URL, "sync_username": USER,
                                         "sync_password": PASSWORD, "sync_passphrase": PASSPHRASE})
    assert client.post("/api/sync/test", json={}).json()["ok"] is True
    add()
    out = client.post("/api/sync/upload").json()                   # 面板「立即同步」用的是当前时间
    assert out["ok"] is True and out["data"]["filename"].startswith("aicontrol-sync-")
    name = out["data"]["filename"]
    listed = client.get("/api/sync/list").json()["data"]
    assert [f["filename"] for f in listed["files"]] == [name] and listed["keep"] == 10
    assert client.post("/api/sync/restore", json={"filename": name, "mode": "merge"}).status_code == 200
    assert client.post("/api/sync/restore", json={"filename": NAME, "mode": "wipe"}).status_code == 422
    assert client.post("/api/sync/restore", json={"filename": "x.txt"}).status_code == 422
    dav.status["PROPFIND"] = 403
    assert client.get("/api/sync/list").status_code == 502          # WebDAV 那一侧拒绝：502，不是 422
    dav.status.clear()
    assert client.put("/api/sync/config", json={"sync_url": "ftp://x"}).status_code == 422
    actions = [item["action"] for item in db.all("SELECT action FROM audit_logs ORDER BY id")]
    assert actions == ["sync.config", "sync.test", "sync.upload", "sync.restore"]   # 没通过校验的保存不进审计


# ---------------------------------------------------------------- 定时作业
def test_scheduler_job_uploads_right_after_the_local_backup(monkeypatch):
    calls = []
    # P15：定时作业走 backup_policy.run（备份 + 保留策略 + 通知/审计），这里只关心「备份完接着同步」
    from app.services import backup_policy
    monkeypatch.setattr(backup_policy, "scheduled_run", lambda: calls.append("backup") or {"ok": True, "delivered": True})
    monkeypatch.setattr(sync_service, "upload", lambda: calls.append("sync"))
    ts.Scheduler._auto_backup_job()
    assert calls == ["backup"]                                  # 没开启：只做本地备份
    configured()
    ts.Scheduler._auto_backup_job()
    assert calls == ["backup", "backup", "sync"]

    def boom():
        raise RuntimeError("WebDAV 挂了")
    monkeypatch.setattr(sync_service, "upload", boom)
    ts.Scheduler._auto_backup_job()                            # 同步出错不打断调度线程
    assert calls == ["backup", "backup", "sync", "backup"]


def test_sync_is_admin_only_in_multi_mode(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    with TestClient(build_app()) as c:
        reset_data()
        c.post("/api/auth/init", json={"username": "admin", "password": "Admin@123"})

        def login(username, password):
            return {"Authorization": "Bearer " + c.post("/api/auth/login", json={"username": username,
                                                                                 "password": password}).json()["token"]}
        admin = login("admin", "Admin@123")
        c.post("/api/admin/users", json={"username": "alice", "password": "Alice@123", "role": "user"}, headers=admin)
        alice = login("alice", "Alice@123")
        assert c.get("/api/sync/config").status_code == 401                    # 没登录
        assert c.get("/api/sync/config", headers=alice).status_code == 403     # 普通用户
        assert c.post("/api/sync/upload", headers=alice).status_code == 403
        assert c.put("/api/sync/config", json={"sync_url": "https://x.example.com/dav/"}, headers=alice).status_code == 403
        out = c.get("/api/sync/config", headers=admin)
        assert out.status_code == 200 and out.json()["data"]["url"] == ""      # 普通用户那几次都没改到配置
