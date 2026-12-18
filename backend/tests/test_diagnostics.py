"""F88 诊断包：zip 结构、脱敏（凭据 / 密钥 / Webhook / Key 前缀不进包）、统计与下载接口。"""
import io
import json
import os
import zipfile

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import db, security
from app.db import init_db, reset_data
from app.gateway import keys, pool
from app.main import app
from app.services import diagnostics
from app.services import settings as settings_service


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


def _seed():
    settings_service.update({
        "smtp_user": "alice@qq.com", "smtp_password": "smtp-secret-pw", "mail_to": "bob@qq.com",
        "feishu_webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/SECRET-HOOK-123",
        "daily_report_time": "21:30", "expire_warn_days": 7, "expire_critical_days": 3,
    })
    key_id, secret = keys.generate("诊断 Key", "sub", 10)
    hint = keys.get(key_id)["hint"]
    db.insert("accounts", {"platform": "workbuddy", "alias": "敏感别名",
                           "credential_ref": security.encrypt(json.dumps({"accessToken": "cred-super-secret-123"})),
                           "created_at": db.now()})
    return secret, hint


def test_build_bundle_contains_files_and_masks_secrets():
    secret, hint = _seed()
    data, filename = diagnostics.build_bundle(include_host=False)
    assert filename.startswith("aicontrol-diagnostics-") and filename.endswith(".zip")
    zf = zipfile.ZipFile(io.BytesIO(data))
    assert zf.namelist() == ["README.txt", "doctor.json", "config.json", "stats.json", "health.json"]
    raw = "\n".join(zf.read(name).decode("utf-8") for name in zf.namelist())
    for leaked in ("cred-super-secret-123", "smtp-secret-pw", "SECRET-HOOK-123", secret, hint, "敏感别名"):
        assert leaked not in raw, f"诊断包里泄漏了：{leaked}"
    assert "doctor.json" in zf.read("README.txt").decode("utf-8")

    report = json.loads(zf.read("doctor.json"))
    assert isinstance(report["checks"], list) and report["summary"] and "host" in report

    config_json = json.loads(zf.read("config.json"))
    notify = config_json["notify"]
    assert notify["smtp_user"] == "a***@qq.com" and notify["mail_to"] == "b***@qq.com"
    assert notify["smtp_password_set"] is True and notify["feishu_webhook_set"] is True
    assert notify["feishu_configured"] is True and notify["daily_report_time"] == "21:30"
    assert "smtp_password" not in notify and "feishu_webhook" not in notify
    assert notify["events"]["daily_report"] is True

    gkey = config_json["gateway_keys"][0]
    assert gkey["label"] == "诊断 Key" and gkey["daily_limit"] == 10
    assert "hint" not in gkey and "key_hash" not in gkey
    assert config_json["gateway"]["gateway_enabled"] is False
    assert config_json["auth_mode"] == "single" and config_json["data_dir"]

    stats_json = json.loads(zf.read("stats.json"))
    assert stats_json["tables"]["accounts"] == 1 and stats_json["tables"]["gateway_keys"] == 1
    assert {"platform": "workbuddy", "status": "active", "count": 1} in stats_json["accounts"]

    health_json = json.loads(zf.read("health.json"))
    assert health_json["ok"] is True and health_json["service"] == "aiControl"


def test_stats_break_down_by_platform_and_status_without_aliases():
    for alias, platform, status in (("甲", "workbuddy", "active"), ("乙", "workbuddy", "active"),
                                    ("丙", "trae", "expired"), ("丁", "trae", "deleted")):
        db.insert("accounts", {"platform": platform, "alias": alias, "status": status,
                               "credential_ref": "", "created_at": db.now()})
    stats = diagnostics.stats()
    assert {"platform": "workbuddy", "status": "active", "count": 2} in stats["accounts"]
    assert {"platform": "trae", "status": "expired", "count": 1} in stats["accounts"]
    assert {"platform": "trae", "status": "deleted", "count": 1} in stats["accounts"]
    assert stats["tables"]["accounts"] == 4
    assert "甲" not in json.dumps(stats, ensure_ascii=False)
    # 表缺失时计数回落 -1，不让整个诊断包失败
    assert isinstance(diagnostics.table_counts(), dict)


def test_export_endpoint_returns_zip_attachment(client):
    secret, hint = _seed()
    r = client.get("/api/diagnostics/export")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/zip")
    cd = r.headers["content-disposition"]
    assert cd.startswith('attachment; filename="aicontrol-diagnostics-') and cd.endswith('.zip"')
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    assert {"README.txt", "doctor.json", "config.json", "stats.json", "health.json"} <= set(zf.namelist())
    raw = "\n".join(zf.read(name).decode("utf-8") for name in zf.namelist())
    for leaked in ("cred-super-secret-123", "smtp-secret-pw", "SECRET-HOOK-123", secret, hint):
        assert leaked not in raw
    cfg = json.loads(zf.read("config.json"))
    assert cfg["notify"]["smtp_user"] == "a***@qq.com"
