"""凭据导入判重与账号去重回归（条目 1–4）。

隔离临时库；只新增，不改既有测试。覆盖：
  1. 导入判重统一走 identity_claims：扁平与嵌套（auth/account）同账号不再重复建号
  2. 同账号不同 token：命中已有账号时替换凭据而非新增
  3. uid 边界/空值/缺失/JWT 解析失败：不同账号不被误合并
  4. owner 语义：外部导入不得覆盖 aiControl 自有账号
"""
import base64
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import db, security
from app.adapters import local as local_mod
from app.api import accounts as accounts_api
from app.db import init_db, reset_data
from app.main import app


def _seg(obj) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode("utf-8")).decode("ascii").rstrip("=")


def _jwt(payload: dict, sig: str = "sig") -> str:
    return f"{_seg({'alg': 'none'})}.{_seg(payload)}.{sig}"


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        yield c


def _set_creds(monkeypatch, *creds):
    payload = iter([json.dumps(c, ensure_ascii=False) for c in creds])
    monkeypatch.setattr(local_mod, "credential_for", lambda platform, source: (next(payload), "cn", "测试来源"))


def _count(platform="trae") -> int:
    return db.scalar("SELECT COUNT(*) FROM accounts WHERE platform = ?", (platform,))


def _stored(account_id):
    row = db.one("SELECT credential_ref FROM accounts WHERE id = ?", (account_id,))
    return json.loads(security.decrypt(row["credential_ref"]))


def _import(client, source="C:/fake/a.json"):
    return client.post("/api/accounts/import", json={"platform": "trae", "source": source})


# ---------------------------------------------------------------- 条目 1
def test_credential_identities_delegates_to_identity_claims():
    flat = {"uid": "user-10002000", "accessToken": "opaque-flat"}
    nested = {"auth": {"accessToken": "opaque-nested"}, "account": {"uid": "user-10002000"}}
    assert accounts_api._credential_identities(flat) == accounts_api._credential_identities(nested) == {"user-10002000"}


def test_import_flat_then_nested_same_uid_is_one_account(client, monkeypatch):
    _set_creds(monkeypatch,
               {"uid": "user-10002000", "accessToken": "opaque-flat-token"},
               {"auth": {"accessToken": "opaque-nested-token"}, "account": {"uid": "user-10002000"}})
    r1 = _import(client)
    r2 = _import(client)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r2.json()["id"] == r1.json()["id"]
    assert r2.json().get("replaced") is True
    assert _count() == 1


# ---------------------------------------------------------------- 条目 2
def test_import_flat_same_account_new_token_replaces(client, monkeypatch):
    ja = _jwt({"sub": "user-20000000", "iat": 1}, "sigA")
    jb = _jwt({"sub": "user-20000000", "iat": 9}, "sigB")
    _set_creds(monkeypatch, {"accessToken": ja}, {"accessToken": jb})
    r1 = _import(client)
    r2 = _import(client)
    assert r1.json()["id"] == r2.json()["id"] and r2.json().get("replaced") is True
    assert _count() == 1
    assert _stored(r1.json()["id"])["accessToken"] == jb


def test_import_nested_same_account_new_token_replaces(client, monkeypatch):
    ja = _jwt({"sub": "user-21000000", "iat": 1}, "sA")
    jb = _jwt({"sub": "user-21000000", "iat": 2}, "sB")
    _set_creds(monkeypatch, {"auth": {"accessToken": ja}}, {"auth": {"accessToken": jb}})
    r1 = _import(client)
    r2 = _import(client)
    assert r1.json()["id"] == r2.json()["id"] and r2.json().get("replaced") is True
    assert _count() == 1
    assert _stored(r1.json()["id"])["auth"]["accessToken"] == jb


# ---------------------------------------------------------------- 条目 3
def test_import_uid_one_char_apart_are_two_accounts(client, monkeypatch):
    _set_creds(monkeypatch, {"uid": "user-30000000"}, {"uid": "user-30000001"})
    _import(client)
    _import(client)
    assert _count() == 2


def test_import_empty_uid_does_not_merge_distinct_accounts(client, monkeypatch):
    _set_creds(monkeypatch, {"uid": "", "accessToken": "opaque-A-1234"}, {"uid": "", "accessToken": "opaque-B-1234"})
    _import(client)
    _import(client)
    assert _count() == 2


def test_import_missing_uid_does_not_merge_distinct_accounts(client, monkeypatch):
    _set_creds(monkeypatch, {"accessToken": "opaque-miss-A"}, {"accessToken": "opaque-miss-B"})
    _import(client)
    _import(client)
    assert _count() == 2


def test_import_malformed_jwt_does_not_merge_distinct_accounts(client, monkeypatch):
    _set_creds(monkeypatch, {"uid": "", "accessToken": "a.b.c"}, {"uid": "", "accessToken": "d.e.f"})
    _import(client)
    _import(client)
    assert _count() == 2


# ---------------------------------------------------------------- 条目 4
def _insert_aicontrol_account(uid="user-40000000", token="opaque-aiControl-own"):
    cred = {"uid": uid, "accessToken": token, "session_owner": "aiControl"}
    return db.insert("accounts", {"platform": "trae", "alias": "own", "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(cred)), "created_at": db.now()})


def test_import_external_credential_must_not_overwrite_aicontrol_account(client, monkeypatch):
    aid = _insert_aicontrol_account()
    _set_creds(monkeypatch, {"uid": "user-40000000", "accessToken": "opaque-client-external"})
    r = _import(client)
    assert r.status_code == 409
    assert _count() == 1
    stored = _stored(aid)
    assert stored["session_owner"] == "aiControl" and stored["accessToken"] == "opaque-aiControl-own"


def test_import_batch_external_credential_does_not_overwrite_aicontrol_account(client, monkeypatch):
    aid = _insert_aicontrol_account(uid="user-41000000", token="opaque-own-2")
    _set_creds(monkeypatch, {"uid": "user-41000000", "accessToken": "opaque-client-ext-2"})
    body = client.post("/api/accounts/import-batch",
                       json={"items": [{"platform": "trae", "source": "C:/fake/client"}]}).json()
    assert body["data"][0]["skipped"] is True
    assert body["created"] == 0
    assert _count() == 1
    stored = _stored(aid)
    assert stored["session_owner"] == "aiControl" and stored["accessToken"] == "opaque-own-2"
