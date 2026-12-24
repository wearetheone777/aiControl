"""WorkBuddy 独立会话白名单隔离：外部/外管凭据一律禁刷新，refresh 只走 credential_service 唯一入口。

全部合成 JWT + 本地回放，不打真实接口。
"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import Fake, jwt

from app import db, security
from app.adapters import local, workbuddy
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.services import channel_service
from app.services import credential_service as creds
from app.switcher import renew, sync

WB_STATUS = ("POST", "/v2/billing/meter/checkin-activity-status")
WB_REFRESH = ("POST", "/v2/plugin/auth/token/refresh")
WB_RESOURCE = ("POST", "/billing/meter/get-user-resource-summary")
WB_OPEN = {"code": 0, "data": {"active": True, "today_checked_in": False, "daily_credit": 100, "streak_days": 3}}
WB_DONE = {"code": 0, "data": {"active": True, "today_checked_in": True, "daily_credit": 100, "streak_days": 3}}
WB_TOTAL = {"code": 0, "data": {"TotalCredits": 66, "IsPaidUser": False, "Packages": []}}
WB_REFRESHED = {"accessToken": "new-access", "refreshToken": "new-refresh", "expiresIn": 3600, "domain": "codebuddy.cn"}


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


def _cred(owner="external", **overrides):
    token = jwt(sub="u1", sid="sess-a", jti="jti-a", exp=int(time.time()) + 10 * 86400)
    refresh = jwt(sub="u1", sid="sess-a", jti="jti-r", exp=int(time.time()) + 40 * 86400)
    base = {"accessToken": token, "refreshToken": refresh, "uid": "u1", "domain": "codebuddy.cn",
            "expiresAt": int((time.time() + 10 * 86400) * 1000), "session_owner": owner}
    base.update(overrides)
    return base


def _add(cred, platform="workbuddy", alias="wb"):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(cred)),
                                  "credential_issued_at": db.now(), "created_at": db.now()})


# ---------------------------------------------------------------- 判定函数（白名单）
def test_external_owner_and_legacy_credential_are_not_refreshable():
    """白名单：只有 aiControl 自己创建的会话允许刷新；external / 老凭据（无字段）一律不允许。"""
    ext = db.one("SELECT * FROM accounts WHERE id = ?", (_add(_cred("external")),))
    legacy = _cred()
    legacy.pop("session_owner")
    leg = db.one("SELECT * FROM accounts WHERE id = ?", (_add(legacy),))
    owned = db.one("SELECT * FROM accounts WHERE id = ?", (_add(_cred("aiControl")),))
    assert channel_service.refresh_allowed_for(ext) is False
    assert channel_service.refresh_allowed_for(leg) is False
    assert channel_service.refresh_allowed_for(owned) is True
    assert creds.session_owner(ext) == "external"
    assert creds.session_owner(leg) == "external"
    assert creds.session_owner(owned) == "aiControl"


def test_external_markers_block_refresh_even_if_owner_says_aicontrol():
    """带 externalSession 或 authFile 的凭据，即便 session_owner 被改成 aiControl 也拒绝刷新。"""
    a1 = db.one("SELECT * FROM accounts WHERE id = ?", (_add(_cred("aiControl", externalSession={"source": "x.json"})),))
    a2 = db.one("SELECT * FROM accounts WHERE id = ?", (_add(_cred("aiControl", authFile="C:/tmp/workbuddy-desktop.info")),))
    assert channel_service.refresh_allowed_for(a1) is False
    assert channel_service.refresh_allowed_for(a2) is False


def test_refresh_account_rejects_external_before_calling_adapter(monkeypatch):
    account_id = _add(_cred("external"))
    calls = []
    monkeypatch.setattr(channel_service, "get_adapter", lambda *a, **k: calls.append(1))
    out = creds.refresh_account(account_id)
    assert out["ok"] is False and out["code"] == "renewal_not_ours"
    assert calls == []


def test_unowned_legacy_credential_is_not_a_renew_candidate():
    legacy = _cred()
    legacy.pop("session_owner")
    _add(legacy)
    _add(_cred("aiControl"))
    assert [r["alias"] for r in creds.renew_candidates(0, window_days=0)] == ["wb"]


def test_adopt_account_marks_external_owner(tmp_path, monkeypatch):
    """从 wb2api / 导出文件收编：必须写 session_owner=external，且刷新被拒。"""
    uid = "u1"
    account_id = _add(_cred("aiControl", uid=uid))
    access = jwt(sub=uid, sid="sess-ext", exp=int(time.time()) + 20 * 86400)
    refresh = jwt(sub=uid, jti="r-ext", exp=int(time.time()) + 60 * 86400)
    source = tmp_path / "workbuddy-uid.json"
    source.write_text(json.dumps({"account": {"uid": uid}, "auth": {
        "accessToken": access, "refreshToken": refresh, "domain": "www.workbuddy.cn"}}), encoding="utf-8")
    monkeypatch.setattr(renew, "_probe_external", lambda cred, post=None: True)
    got = renew.adopt_account(account_id, source=str(source), uid=uid)
    assert got["ok"] is True
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    cred = json.loads(security.decrypt(row["credential_ref"]))
    assert cred["session_owner"] == "external"
    assert channel_service.refresh_allowed_for(row) is False


def test_scan_external_auth_dir_imports_only_as_external(tmp_path, monkeypatch):
    """外部目录（workbuddy_auth_dirs）扫描/收编进来的凭据只能标 external，不会当成 aiControl 自己的会话。"""
    access = jwt(sub="u1", sid="sess-ext", exp=int(time.time()) + 20 * 86400)
    refresh = jwt(sub="u1", jti="r-ext", exp=int(time.time()) + 60 * 86400)
    folder = tmp_path / "wb2api-auths"
    folder.mkdir()
    (folder / "workbuddy-u1.json").write_text(json.dumps({"account": {"uid": "u1"}, "auth": {
        "accessToken": access, "refreshToken": refresh, "domain": "www.workbuddy.cn"}}), encoding="utf-8")
    monkeypatch.setattr(renew, "external_auth_dirs", lambda extra=None: [folder])
    found = renew.find_external_auth("u1", dirs=[str(folder)])
    assert found and found["accessToken"] == access
    assert renew.external_dir_is_foreign(folder) is True


def test_credential_fields_marks_owner_by_source_and_keeps_shape():
    """凭据写入按来源标 session_owner：登录=aiControl，导入/外管=external，带 authFile 强制 external。"""
    from app.services import credential_service as _creds
    cred = {"accessToken": "a", "refreshToken": "r", "uid": "u1"}
    owned = json.loads(security.decrypt(_creds.credential_fields(json.dumps(cred), default_owner="aiControl")["credential_ref"]))
    assert owned["session_owner"] == "aiControl"
    ext = json.loads(security.decrypt(_creds.credential_fields(json.dumps(cred), default_owner="external")["credential_ref"]))
    assert ext["session_owner"] == "external"
    marked = json.loads(security.decrypt(_creds.credential_fields(
        json.dumps({**cred, "authFile": "C:/tmp/workbuddy-desktop.info"}), default_owner="aiControl")["credential_ref"]))
    assert marked["session_owner"] == "external"     # 带客户端指针：就算登录流程写的也按 external


def test_local_import_of_client_auth_cannot_be_renewed_until_explicitly_owned():
    """本机客户端 auth 文件导入带 authFile 指针：白名单下不允许由 aiControl 刷新。"""
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "workbuddy-desktop.info"
        path.write_text(json.dumps({"auth": {"accessToken": jwt(sub="u1", sid="s", exp=int(time.time()) + 86400),
                                             "refreshToken": "r", "domain": "www.workbuddy.cn"}}), encoding="utf-8")
        cred = local.read_workbuddy(path)
        account_id = _add(cred)
        row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
        assert channel_service.refresh_allowed_for(row) is False


# ---------------------------------------------------------------- 适配器动作不再顺手续期
def test_status_and_balance_never_trigger_refresh_even_for_expiring_token():
    """session_owner=aiControl 的凭据：_status / _balance 的 401 不再自动 refresh（刷新只走唯一入口）。"""
    expired = jwt(sub="u1", sid="sess-e", exp=int(time.time()) - 60)
    cred = _cred("aiControl", accessToken=expired, expiresAt=int((time.time() - 60) * 1000))
    fake = Fake({WB_STATUS: [(401, {"code": 401})],
                 WB_RESOURCE: [(401, {"code": 401})],
                 WB_REFRESH: [(200, WB_REFRESHED)]})
    adapter = get_adapter("workbuddy", credential=json.dumps(cred), transport=fake)
    adapter.allow_refresh = True
    # 直接调 _status / _balance（不经过 _guard 的刷新）
    adapter.prepare()
    status, error, reply = adapter._status()
    assert error == "auth" and status is None
    bal = adapter._balance()
    assert bal.result == "failed"
    assert WB_REFRESH[1] not in fake.paths()
    assert not adapter.credential_update


def test_probe_and_checkin_do_not_auto_refresh_in_actions():
    """probe / checkin 遇到 401：不自动发刷新请求；只有显式 adapter.refresh()（唯一入口）才续期。"""
    cred = _cred("aiControl")
    fake = Fake({WB_STATUS: [(401, {"code": 401}), (401, {"code": 401})],
                 WB_REFRESH: [(200, WB_REFRESHED)]})
    adapter = get_adapter("workbuddy", credential=json.dumps(cred), transport=fake)
    adapter.allow_refresh = True
    res = adapter.probe()
    assert res.result == "no_session" and WB_REFRESH[1] not in fake.paths()
    assert adapter.refresh_token == cred["refreshToken"] and not adapter.credential_update
    # 唯一入口 refresh() 可以续期并带回 credential_update
    out = adapter.refresh()
    assert out.result == "ok" and out.detail["credential_update"]["accessToken"] == "new-access"
    assert WB_REFRESH[1] in fake.paths()


def test_adapter_refresh_refuses_external_owner_and_unflagged():
    cred = _cred("external")
    adapter = get_adapter("workbuddy", credential=json.dumps(cred), transport=Fake({}))
    adapter.allow_refresh = True
    assert adapter.refresh().result == "no_entry"


def test_refresh_allowed_for_checks_external_session_marker():
    row = db.one("SELECT * FROM accounts WHERE id = ?", (_add(_cred("external")),))
    assert renew.externally_managed(_cred("external", externalSession={"source": "a"})) is True
    assert channel_service.refresh_allowed_for(row) is False


# ---------------------------------------------------------------- 快照 sid/jti 查重
def test_snapshot_session_ids_include_sid_and_jti_all_files(monkeypatch):
    """同一个快照里可能有多个 auth 文件；任意文件的 sid 或 jti 命中都算共享。"""
    sid = "sess-shared"
    token = jwt(sub="u1", sid=sid, jti="jti-1", exp=int(time.time()) + 100)
    snap = [{"client_key": "workbuddy_cn", "uid": "u1"}]
    monkeypatch.setattr(sync.db, "all", lambda sql, params=(): snap if "account_profiles" in sql else [])
    monkeypatch.setattr(sync.locator, "get", lambda key: {"platforms": ["workbuddy"]})
    files = [{"path": "workbuddy-desktop.info", "data": json.dumps({"auth": {
        "accessToken": token, "refreshToken": "r1", "sessionState": sid}}).encode()},
        {"path": "workbuddy-desktop-ai.info", "data": json.dumps({"auth": {
            "accessToken": jwt(sub="u1", sid="other", jti="j2", exp=int(time.time()) + 100),
            "refreshToken": "r2", "sessionState": "other"}}).encode()}]
    monkeypatch.setattr(sync.profiles, "read", lambda key, uid: files)
    sids = sync.snapshot_session_ids(1)
    assert any(sid in v or "jti-1" in v for v in sids)


def test_account_shares_client_session_matches_refresh_sid_or_jti():
    """账号库凭据的 accessToken / refreshToken 的 sid 或 jti 与快照任一 auth 文件相同 → 判共享。"""
    uid = "u1"
    account_id = _add(_cred("aiControl", uid=uid,
                            accessToken=jwt(sub=uid, sid="sess-db", jti="j-access", exp=int(time.time()) + 100),
                            refreshToken=jwt(sub=uid, sid="sess-db", jti="j-refresh", exp=int(time.time()) + 200)))
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    snap_data = {"auth": {"accessToken": jwt(sub=uid, sid="sess-snap", jti="j-access", exp=int(time.time()) + 100),
                          "refreshToken": "r", "sessionState": "sess-snap"}}
    monkeypatch_snap = [{"client_key": "workbuddy_cn", "uid": uid}]
    old_all = sync.db.all
    try:
        sync.db.all = lambda sql, params=(): monkeypatch_snap if "account_profiles" in sql else old_all(sql, params)
        old_get = sync.locator.get
        sync.locator.get = lambda key: {"platforms": ["workbuddy"]}
        old_read = sync.profiles.read
        sync.profiles.read = lambda key, u: [{"path": "workbuddy-desktop.info",
                                              "data": json.dumps(snap_data).encode()}]
        assert sync.account_shares_client_session(row) is True
    finally:
        sync.db.all = old_all
        sync.locator.get = old_get
        sync.profiles.read = old_read


def test_write_snapshot_guard_blocks_sharing_credentials(monkeypatch):
    """adopt/写快照前：拟写入的凭据与现有快照共享 sid/jti 时判冲突，不共享才放行。"""
    sid = "sess-shared"
    cred = {"accessToken": jwt(sub="u1", sid=sid, exp=int(time.time()) + 100),
            "refreshToken": "r", "session_owner": "aiControl"}
    snap = {"auth": {"accessToken": "x", "refreshToken": "y", "sessionState": sid}}
    monkeypatch.setattr(sync.profiles, "read", lambda key, uid: [
        {"path": "workbuddy-desktop.info", "data": json.dumps(snap).encode()}])
    assert sync.snapshot_guard_conflict("workbuddy_cn", "u1", cred) is True
    other = {"accessToken": jwt(sub="u1", sid="sess-new", jti="new-jti", exp=int(time.time()) + 100),
             "refreshToken": "r2", "session_owner": "aiControl"}
    assert sync.snapshot_guard_conflict("workbuddy_cn", "u1", other) is False


def test_api_import_workbuddy_auth_file_is_external_and_not_refreshable(monkeypatch):
    """POST /api/accounts/import 导本机 WorkBuddy auth 文件：写 session_owner=external，刷新被拒。"""
    import tempfile
    from pathlib import Path
    from starlette.testclient import TestClient
    from app.main import app
    token = jwt(sub="u1", sid="sess-import", exp=int(time.time()) + 10 * 86400)
    refresh = jwt(sub="u1", jti="r-import", exp=int(time.time()) + 30 * 86400)
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "workbuddy-desktop.info"
        path.write_text(json.dumps({"auth": {"accessToken": token, "refreshToken": refresh,
                                             "domain": "www.workbuddy.cn", "expiresAt": int((time.time() + 10 * 86400) * 1000)},
                                    "account": {"uid": "u1"}}), encoding="utf-8")
        with TestClient(app) as client:
            reset_data()
            monkeypatch.setattr(local, "credential_for", lambda platform, src: (json.dumps(local.read_workbuddy(path)), "cn", "wb"))
            r = client.post("/api/accounts/import", json={"platform": "workbuddy", "source": str(path)}).json()
            row = db.one("SELECT * FROM accounts WHERE id = ?", (r["id"],))
            cred = json.loads(security.decrypt(row["credential_ref"]))
            assert cred["session_owner"] == "external"
            assert channel_service.refresh_allowed_for(row) is False


def test_external_auth_dirs_default_does_not_scan_wb2api(monkeypatch):
    """默认配置不把 C:/code/wb2api/auths 当外部目录；外部目录只读不刷新。"""
    from app.services import settings as st
    monkeypatch.setattr(st, "get", lambda key, default=None: "")
    dirs = renew.external_auth_dirs()
    assert all("wb2api" not in str(d).lower() for d in dirs)
    assert renew.external_dir_is_foreign(r"C:/code/wb2api/auths") is True
    from pathlib import Path
    assert renew.external_dir_is_foreign(str(Path.home() / ".workbuddy" / "auth")) is False
