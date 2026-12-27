import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import login_service
from app.services import credential_service as creds
from app.services import channel_service


class FakeFlow:
    """合成登录流程：只产出凭据结论，不碰浏览器、不碰网络。"""

    kind = "device"
    url = "https://example.test/login"
    hint = "合成登录"
    deadline = time.time() + 600

    def __init__(self, platform, credential, label="如约而至"):
        self.platform = platform
        self.account_id = None
        self.alias = ""
        self._result = {"status": "ok", "message": "登录成功", "label": label, "credential": dict(credential)}

    def start(self):
        pass

    def poll(self):
        result = self._result
        self._result = {"status": "ok", "message": "已领取", "credential": {}}
        return result

    def close(self):
        pass


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


@pytest.fixture(autouse=True)
def no_probe(monkeypatch):
    monkeypatch.setattr(creds, "probe_account",
                        lambda account_id: {"ok": True, "result": "ok", "message": "", "data": {}})


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        yield c


def _fake_builder(flows, credential):
    def build(platform, options=None, account_id=None, alias="", in_app=False):
        flow = FakeFlow(platform, credential)
        flow.account_id = account_id
        flow.alias = alias
        flows.append(flow)
        return flow
    return build


def _stored(account_id):
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    return json.loads(security.decrypt(row["credential_ref"]) or "{}")


def test_duplicate_login_replaces_existing_uid_account_credential(client, monkeypatch):
    """同 uid 的重登应替换旧账号的凭据与 session_owner，不新建重复账号。"""
    old = {"accessToken": "old-access", "refreshToken": "old-refresh", "uid": "b1439e8b-6940-426f-8c55-2a43dd0f9461",
           "domain": "www.codebuddy.cn", "edition": "cn"}
    db.insert("accounts", {"platform": "workbuddy", "alias": "150 如约而至", "status": "disabled",
                           "credential_ref": security.encrypt(json.dumps(old)),
                           "credential_issued_at": "2026-01-01T00:00:00", "created_at": db.now()})
    old_row = db.one("SELECT * FROM accounts")
    old_id = old_row["id"]
    # 旧凭据缺 session_owner → external 只读；新凭据由 aiControl 登录拿到 → 白名单可续期
    assert channel_service.refresh_allowed_for(old_row) is False

    new = {**old, "accessToken": "new-access", "refreshToken": "new-refresh"}
    flows = []
    monkeypatch.setattr(login_service, "build_flow", _fake_builder(flows, new))
    session = client.post("/api/login/start", json={"platform": "workbuddy"}).json()["session_id"]
    done = client.get("/api/login/status", params={"session_id": session}).json()
    assert done["status"] == "ok" and done["replaced"] is True
    assert done["account"]["id"] == old_id
    assert done["account"]["status"] == "active"
    assert done["account"]["alias"] == "150 如约而至"
    assert flows[0].account_id == old_id               # 落库时已锁定到原账号
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 1
    assert _stored(old_id) == {**new, "session_owner": "aiControl", "session_source": "local"}
    assert channel_service.refresh_allowed_for(db.one("SELECT * FROM accounts WHERE id = ?", (old_id,))) is True
    assert db.one("SELECT credential_issued_at FROM accounts WHERE id = ?", (old_id,))["credential_issued_at"] != "2026-01-01T00:00:00"


def test_explicit_new_account_allows_same_uid_coexistence(client, monkeypatch):
    """显式选择「新建账号」时，同 uid 允许并存，不覆盖原账号。"""
    cred = {"accessToken": "access-1", "refreshToken": "refresh-1", "uid": "b1439e8b-6940-426f-8c55-2a43dd0f9461",
            "edition": "cn"}
    first = db.insert("accounts", {"platform": "workbuddy", "alias": "原账号", "status": "active",
                                   "credential_ref": security.encrypt(json.dumps(cred)),
                                   "created_at": db.now()})
    flows = []
    monkeypatch.setattr(login_service, "build_flow", _fake_builder(flows, cred))
    session = client.post("/api/login/start", json={"platform": "workbuddy", "create_new": True}).json()["session_id"]
    done = client.get("/api/login/status", params={"session_id": session}).json()
    assert done["status"] == "ok" and done["account"]["id"] != first
    assert "replaced" not in done
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 2
    assert _stored(first) == cred
    # 本项目登录拿到的会话来源类型是 local（可续期 / 可回写），见 services/session_source.py
    assert _stored(done["account"]["id"]) == {**cred, "session_owner": "aiControl", "session_source": "local"}


def test_duplicate_login_replaces_credential_without_leaving_stale_snapshot_binding(client, monkeypatch):
    """替换凭据后旧快照绑定不指向新会话：绑定关系清掉，避免误判客户端共享/托管。"""
    old = {"accessToken": "old-access", "refreshToken": "old-refresh", "uid": "snapshot-uid-12345678",
           "authFile": "C:/tmp/workbuddy-desktop.info", "edition": "cn"}
    old_id = db.insert("accounts", {"platform": "workbuddy", "alias": "旧桌面号", "status": "active",
                                    "credential_ref": security.encrypt(json.dumps(old)), "created_at": db.now()})
    db.insert("account_profiles", {"account_id": old_id, "client_key": "workbuddy_cn",
                                   "uid": "snapshot-uid-12345678", "snapshot_dir": "snap", "files": 1,
                                   "created_at": db.now(), "updated_at": db.now()})
    new = {"accessToken": "new-access", "refreshToken": "new-refresh", "uid": "snapshot-uid-12345678",
           "edition": "cn"}
    flows = []
    monkeypatch.setattr(login_service, "build_flow", _fake_builder(flows, new))
    session = client.post("/api/login/start", json={"platform": "workbuddy"}).json()["session_id"]
    done = client.get("/api/login/status", params={"session_id": session}).json()
    assert done["account"]["id"] == old_id
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 1
    assert db.scalar("SELECT COUNT(*) FROM account_profiles WHERE account_id = ?", (old_id,)) == 0
    assert _stored(old_id) == {**new, "session_owner": "aiControl", "session_source": "local"}
    assert channel_service.refresh_allowed_for(db.one("SELECT * FROM accounts WHERE id = ?", (old_id,))) is True
