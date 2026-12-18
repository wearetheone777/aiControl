"""F81 导出预览（plan）与不含凭据的备份：凭据 / 通知密钥不进包，还原后账号要重填凭据。"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import backup_service
from app.services import settings as settings_service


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


def _seed():
    settings_service.update({"smtp_user": "alice@qq.com", "smtp_password": "smtp-secret-pw",
                             "mail_to": "bob@qq.com", "expire_warn_days": 9, "expire_critical_days": 3,
                             "feishu_webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/API-SECRET-42"})
    db.insert("accounts", {"platform": "workbuddy", "alias": "带凭据号", "status": "active",
                           "credential_ref": security.encrypt(json.dumps({"accessToken": "acct-token-999"})),
                           "created_at": db.now()})
    db.insert("accounts", {"platform": "trae", "alias": "没凭据号", "status": "disabled",
                           "credential_ref": "", "created_at": db.now()})
    db.execute("INSERT INTO custom_platforms (key, name, note, fields, template, created_at, updated_at) "
               "VALUES (?,?,?,?,?,?,?)",
               ("mysite", "自建站", "", "[]", "{}", db.now(), db.now()))


def test_plan_counts_and_metadata_only_export_strips_credentials_and_secrets():
    _seed()
    full = backup_service.plan(True)
    assert full["include_credentials"] is True and full["accounts"] == 2
    assert full["accounts_with_credentials"] == 1 and full["accounts_without_credentials"] == 1
    assert full["settings"] == 6 and full["custom_platforms"] == 1

    bare = backup_service.plan(False)
    assert bare["include_credentials"] is False and bare["accounts_with_credentials"] == 0
    assert bare["accounts"] == 2 and bare["accounts_without_credentials"] == 1
    assert bare["settings"] == 4 and bare["custom_platforms"] == 1    # 少了 smtp_password / feishu_webhook

    envelope = backup_service.export("pw-bare", include_credentials=False)
    assert envelope["summary"]["credentials"] is False
    raw = json.dumps(envelope, ensure_ascii=False)
    for leaked in ("acct-token-999", "smtp-secret-pw", "API-SECRET-42"):
        assert leaked not in raw
    payload = backup_service._decrypt(envelope, "pw-bare")
    assert payload["includes_credentials"] is False
    acct = next(a for a in payload["accounts"] if a["alias"] == "带凭据号")
    assert acct["credential"] == "" and acct["unreadable"] is False and acct["has_credential"] is True
    assert "smtp_password" not in payload["settings"] and "feishu_webhook" not in payload["settings"]
    assert payload["settings"]["expire_warn_days"] == 9
    assert [row["key"] for row in payload["custom_platforms"]] == ["mysite"]


def test_full_export_and_preview_report_credentials():
    _seed()
    envelope = backup_service.export("pw-full")
    assert envelope["summary"]["credentials"] is True
    info = backup_service.preview(envelope, "pw-full")
    assert info["includes_credentials"] is True and info["accounts_with_credentials"] == 1
    assert info["accounts"] == 2

    bare = backup_service.export("pw-bare", include_credentials=False)
    info2 = backup_service.preview(bare, "pw-bare")
    assert info2["includes_credentials"] is False and info2["accounts_with_credentials"] == 0
    assert info2["accounts"] == 2 and info2["settings"] == 4


def test_import_metadata_only_backup_restores_accounts_without_credentials():
    _seed()
    bare = backup_service.export("pw", include_credentials=False)
    reset_data()
    out = backup_service.import_backup(bare, "pw", "merge")
    assert out["ok"] is True and out["accounts"] == 2 and out["unreadable"] == 0
    row = db.one("SELECT * FROM accounts WHERE alias = ?", ("带凭据号",))
    assert row["credential_ref"] == "" and row["status"] == "active"
    assert db.one("SELECT credential_ref FROM accounts WHERE alias = '没凭据号'")["credential_ref"] == ""
    assert db.scalar("SELECT COUNT(*) FROM custom_platforms WHERE key = 'mysite'") == 1
    # 非密钥设置还原、通知密钥没被带回来
    assert settings_service.get("expire_warn_days") == 9
    assert settings_service.get("feishu_webhook") == ""
    assert settings_service.get("smtp_password") == ""


def test_backup_plan_and_export_api(client):
    _seed()
    plan = client.post("/api/backup/plan", json={"include_credentials": False}).json()
    assert plan["ok"] is True and plan["data"]["include_credentials"] is False and plan["data"]["accounts"] == 2
    assert client.post("/api/backup/plan", json={"include_credentials": "yes"}).status_code == 422
    assert client.get("/api/backup/plan?include_credentials=false").json()["data"]["settings"] == 4

    r = client.post("/api/backup/export", json={"passphrase": "pw123", "include_credentials": False})
    data = r.json()
    assert r.status_code == 200 and "不含凭据" in data["message"]
    envelope = data["data"]["file"]
    assert envelope["summary"]["credentials"] is False
    preview = client.post("/api/backup/preview", json={"file": envelope, "passphrase": "pw123"}).json()
    assert preview["data"]["includes_credentials"] is False and "不含凭据" in preview["message"]

    full = client.post("/api/backup/export", json={"passphrase": "pw123"}).json()
    assert full["data"]["file"]["summary"]["credentials"] is True
    assert client.post("/api/backup/export", json={"passphrase": ""}).status_code == 422
    assert client.post("/api/backup/export", json={"passphrase": "pw", "include_credentials": 1}).status_code == 422
