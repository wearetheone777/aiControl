"""P12 运行环境自检：健康库、缺密钥、坏凭据、待补跑、非环回网关、接口。"""
import json
import os
from pathlib import Path

os.environ.setdefault("AICTRL_DATA_DIR", str(Path(__file__).resolve().parent / ".testdata-doctor"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest
from cryptography.fernet import Fernet
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.services import doctor


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _levels(report: dict, key: str) -> str:
    return next(item["level"] for item in report["checks"] if item["key"] == key)


def test_fresh_install_has_no_fail(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "missing.key")
    report = doctor.run(include_host=False)
    assert report["ok"] is True and report["summary"]["fail"] == 0
    assert _levels(report, "secret_key") == "warn"       # 首次启动会生成，不算失败


def test_doctor_does_not_create_secret_key(monkeypatch, tmp_path):
    """自检是只读的：缺密钥时只提示，不顺手生成一个新的（那会把老凭据变成"永远解不开"）。"""
    missing = tmp_path / "missing.key"
    monkeypatch.setattr(config, "SECRET_KEY_PATH", missing)
    doctor.run(include_host=False)
    assert not missing.exists()


def test_missing_key_with_credentials_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "missing.key")
    db.insert("accounts", {"platform": "trae", "alias": "有凭据", "status": "active",
                           "credential_ref": "x", "created_at": db.now()})
    report = doctor.run(include_host=False)
    assert _levels(report, "secret_key") == "fail"
    assert _levels(report, "credentials") == "warn"      # 密钥不可用时跳过解密检查


def test_undecryptable_credential_fails(monkeypatch, tmp_path):
    security.encrypt("warm-up")                          # 确保本机密钥存在
    foreign = Fernet(Fernet.generate_key()).encrypt(b'{"token": "other-machine"}').decode()
    db.insert("accounts", {"platform": "trae", "alias": "换机凭据", "status": "active",
                           "credential_ref": foreign, "created_at": db.now()})
    report = doctor.run(include_host=False)
    assert _levels(report, "credentials") == "fail"


def test_pending_retry_warns():
    db.insert("tasks", {"name": "补跑中的任务", "cron": "0 8 * * *", "enabled": 1,
                        "adapter_actions": json.dumps([{"action": "checkin"}]), "created_at": db.now(),
                        "retry_at": db.now(), "retry_step": 1})
    report = doctor.run(include_host=False)
    assert _levels(report, "task_retry") == "warn"


def test_gateway_non_loopback_without_key_fails(monkeypatch):
    monkeypatch.setattr(config, "LISTEN_HOST", "0.0.0.0")
    with db.tx() as c:
        c.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (0, 'gateway_enabled', ?, ?)",
                  (json.dumps(True), db.now()))
    report = doctor.run(include_host=False)
    assert _levels(report, "gateway") == "fail"


def test_api_returns_doctor_report(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "single")
    from app.main import build_app
    with TestClient(build_app()) as client:
        r = client.get("/api/doctor")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["checks"]


# ---------------------------------------------------------------- F68 权限诊断
def test_key_file_mode_warn_threshold():
    """POSIX 权限位：只有属主可读写才不算过宽。"""
    assert doctor._mode_warn(0o600) is False
    assert doctor._mode_warn(0o400) is False
    assert doctor._mode_warn(0o640) is True
    assert doctor._mode_warn(0o644) is True
    assert doctor._mode_warn(0o660) is True


def test_doctor_reports_permissions_check():
    checks: list[dict] = []
    doctor._permissions(checks)
    assert len(checks) == 1
    item = checks[0]
    assert item["key"] == "permissions" and item["level"] in ("ok", "warn") and item["title"] == "文件权限"
    # 完整自检里也包含这一项
    report = doctor.run(include_host=False)
    assert any(c["key"] == "permissions" for c in report["checks"])
