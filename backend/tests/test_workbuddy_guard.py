"""WorkBuddy 独立会话硬约束守护：外部/客户端会话只读快照、不写客户端 auth 目录、不代刷 refreshToken。"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import Fake, jwt

from app import db, security
from app.adapters import local
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.switcher import auto, renew
from app.switcher.profiles import ProfileError

WB_STATUS = ("POST", "/v2/billing/meter/checkin-activity-status")
WB_REFRESH = ("POST", "/v2/plugin/auth/token/refresh")
WB_OPEN = {"code": 0, "data": {"active": True, "today_checked_in": False, "daily_credit": 100, "streak_days": 3}}


def _cred(**overrides):
    token = jwt(sub="u1", exp=int(time.time()) + 10 * 86400)
    base = {"accessToken": token, "refreshToken": "db-refresh-1", "uid": "u1", "domain": "codebuddy.cn",
            "expiresAt": int((time.time() + 10 * 86400) * 1000)}
    base.update(overrides)
    return base


def _tree(root):
    """目录下全部文件（相对路径 + 字节），用来断言一个字节都没被改动。"""
    return sorted((p.relative_to(root).as_posix(), p.read_bytes()) for p in root.rglob("*") if p.is_file())


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


def test_external_session_401_reports_no_session_and_never_refreshes():
    fake = Fake({WB_STATUS: [(401, {"code": 401})],
                 WB_REFRESH: [(200, {"accessToken": "should-not-be-used", "refreshToken": "x"})]})
    cred = _cred(externalSession={"source": "workbuddy-u1.json", "adopted_at": "2026-12-24 01:00:00"})
    adapter = get_adapter("workbuddy", credential=json.dumps(cred), transport=fake)
    res = adapter.probe()
    assert (res.result, res.session_valid) == ("no_session", False)
    assert WB_REFRESH[1] not in fake.paths()
    assert adapter.access == cred["accessToken"] and adapter.refresh_token == "db-refresh-1"
    assert not adapter.credential_update and not res.detail.get("credential_update")


def test_client_pointer_401_only_reads_same_origin_snapshot_and_does_not_refresh(tmp_path, monkeypatch):
    auth_dir = tmp_path / "auth"
    auth_dir.mkdir()
    auth_file = auth_dir / "workbuddy-desktop.info"
    auth_file.write_bytes(b'{"auth":{"accessToken":"same-old","refreshToken":"client-r1"}}')
    other = auth_dir / "other.json"
    other.write_bytes(b'{"keep": true}')
    before = _tree(auth_dir)
    cred = _cred(accessToken="same-old", refreshToken="db-refresh-1", authFile=str(auth_file))
    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [auth_file])
    monkeypatch.setattr(local, "read_workbuddy", lambda p, secret=None: {
        "accessToken": "same-old", "refreshToken": "client-r1", "uid": "u1", "edition": "cn",
        "domain": "codebuddy.cn", "expiresAt": int((time.time() + 10 * 86400) * 1000)})
    fake = Fake({WB_STATUS: [(401, {"code": 401})],
                 WB_REFRESH: [(200, {"accessToken": "new", "refreshToken": "r2"})]})
    adapter = get_adapter("workbuddy", credential=json.dumps(cred), transport=fake)
    res = adapter.probe()
    assert (res.result, res.code) == ("no_session", "401")
    assert WB_REFRESH[1] not in fake.paths()                  # 不代刷共享 refreshToken
    assert adapter.refresh_token == "db-refresh-1"
    assert not adapter.credential_update and not res.detail.get("credential_update")
    assert _tree(auth_dir) == before                          # 客户端 auth 目录没被写


def test_client_pointer_401_borrows_newer_same_uid_token_read_only(tmp_path, monkeypatch):
    auth_dir = tmp_path / "auth"
    auth_dir.mkdir()
    auth_file = auth_dir / "workbuddy-desktop.info"
    auth_file.write_bytes(b'{"auth":{"accessToken":"client-new","refreshToken":"client-shared-r"}}')
    before = _tree(auth_dir)
    new_token = jwt(sub="u1", exp=int(time.time()) + 11 * 86400)
    cred = _cred(authFile=str(auth_file))
    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [auth_file])
    monkeypatch.setattr(local, "read_workbuddy", lambda p, secret=None: {
        "accessToken": new_token, "refreshToken": "client-shared-r", "uid": "u1", "edition": "cn",
        "domain": "codebuddy.cn", "expiresAt": int((time.time() + 11 * 86400) * 1000)})
    fake = Fake({WB_STATUS: [(401, {"code": 401}), (200, WB_OPEN)]})
    adapter = get_adapter("workbuddy", credential=json.dumps(cred), transport=fake)
    res = adapter.probe()
    assert res.result == "ok"
    assert WB_REFRESH[1] not in fake.paths()
    assert fake.headers(1)["authorization"] == "Bearer " + new_token
    assert adapter.refresh_token == "db-refresh-1"            # 不接管客户端 refreshToken
    assert not adapter.credential_update and not res.detail.get("credential_update")
    assert _tree(auth_dir) == before                          # 只读，不改客户端文件


def test_adopt_external_session_writes_only_db_and_leaves_client_auth_dir_alone(tmp_path, monkeypatch):
    uid = "b1439e8b-6940-426f-8c55-2a43dd0f9461"
    client_auth = tmp_path / "client-auth"
    client_auth.mkdir()
    (client_auth / "workbuddy-desktop.info").write_bytes(b'{"auth":{"accessToken":"client-old"}}')
    (client_auth / "session.json").write_bytes(b'{"client": 1}')
    before = _tree(client_auth)
    access = jwt(sub=uid, sid="sess-ext", session_state="sess-ext", exp=int(time.time()) + 20 * 86400)
    refresh = jwt(sub=uid, jti="r-ext", exp=int(time.time()) + 60 * 86400)
    internal_token = jwt(sub=uid, jti="internal", exp=int(time.time()) + 60 * 86400)
    source = tmp_path / "workbuddy-uid.json"
    source.write_text(json.dumps({"account": {"uid": uid, "nickname": "外部"},
                                  "auth": {"accessToken": access, "refreshToken": refresh,
                                           "domain": "www.workbuddy.cn"}}, ensure_ascii=False), encoding="utf-8")
    account_id = db.insert("accounts", {"platform": "workbuddy", "alias": "外部会话", "status": "active",
                                        "credential_ref": security.encrypt(json.dumps(
                                            {"accessToken": internal_token, "refreshToken": "internal-refresh",
                                             "uid": uid, "domain": "codebuddy.cn"}))})
    monkeypatch.setattr(renew, "_probe_external", lambda cred, post=None: True)
    got = renew.adopt_account(account_id, source=str(source), uid=uid)
    assert got["ok"] is True and got["snapshots"] == []
    assert access not in json.dumps(got) and refresh not in json.dumps(got)
    row = db.one("SELECT credential_ref FROM accounts WHERE id = ?", (account_id,))
    cred = json.loads(security.decrypt(row["credential_ref"]))
    assert cred["accessToken"] == access and cred["refreshToken"] == refresh
    assert cred["externalSession"]["source"] == source.name
    assert renew.externally_managed(cred) is True
    assert _tree(client_auth) == before
    for _name, data in _tree(client_auth):
        assert refresh.encode() not in data and access.encode() not in data


def test_snapshot_synthesis_refuses_external_shared_session(tmp_path, monkeypatch):
    uid = "b1439e8b-6940-426f-8c55-2a43dd0f9461"
    live = tmp_path / "live"
    auth_file = live / "auth" / "workbuddy-desktop.info"
    auth_file.parent.mkdir(parents=True)
    auth_file.write_text(json.dumps({"auth": {"accessToken": "old", "refreshToken": "old-r",
                                             "domain": "www.workbuddy.cn"}}), encoding="utf-8")
    before = _tree(live)
    cred = _cred(uid=uid, externalSession={"source": "workbuddy-uid.json", "adopted_at": "2026-12-24 01:00:00"})
    spec = {"platforms": ["workbuddy"], "auth_file": "auth/workbuddy-desktop.info"}
    written = []
    monkeypatch.setattr(auto, "credential_for",
                        lambda key, want: {"account_id": 1, "alias": "外部会话", "credential": cred, "uid": want})
    monkeypatch.setattr(auto.profiles, "probe", lambda key, want: {"exists": False})
    monkeypatch.setattr(auto.identity, "probe",
                        lambda spec: type("Live", (), {"logged_in": False, "uid": "someone-else"})())
    monkeypatch.setattr(auto.profiles, "write_files", lambda *a, **k: written.append(1))
    got = auto.ensure_slot("workbuddy_cn", uid, spec, live_dir=live)
    assert got["ok"] is False and "外部" in got["message"]
    assert written == []
    assert _tree(live) == before
    with pytest.raises(ProfileError):
        auto._synth_workbuddy("workbuddy_cn", uid, spec, cred, live)
    assert _tree(live) == before
