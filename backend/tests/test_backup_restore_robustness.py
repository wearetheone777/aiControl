"""备份还原与配置读写健壮性批次（2026-12-25，F145）。

覆盖四条独立条目：
1) 备份导入 / 预览的负载结构校验：非 dict 的 accounts / custom_platforms 条目、非对象的 settings → 422（原为 500）；
2) 自动备份还原对损坏文件（JSON 非对象）的容错 → 422（原为 500）；
3) 备份导入的设置值类型 / 范围校验：坏值被跳过、不落库污染，合法值保留，读取接口仍可用；
4) 设置读取对脏数据的容错：库里被写坏的非数字值回落默认，/api/notify/config 不 500。
全部使用临时数据目录，不碰真实 data/。
"""
import base64
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from cryptography.fernet import Fernet
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.main import app
from app.services import backup_service, settings


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "data" / ".secret.key")
    from app import security as sec
    sec._fernet.cache_clear()
    init_db()
    reset_data()
    yield
    reset_data()
    sec._fernet.cache_clear()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def _envelope(payload: dict, passphrase: str = "pw"):
    """造一份口令正确的真实备份信封（与 backup_service.export 同结构），用于把畸形负载喂进去。"""
    salt = os.urandom(16)
    token = Fernet(backup_service._derive(passphrase, salt, backup_service.ITERATIONS)).encrypt(
        json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    return {"format": backup_service.FORMAT, "version": backup_service.VERSION, "created_at": db.now(),
            "kdf": {"name": "pbkdf2-sha256", "iterations": backup_service.ITERATIONS,
                    "salt": base64.b64encode(salt).decode()},
            "cipher": "fernet", "token": token.decode(), "summary": {}}


# ---------------------------------------------------------------- 条目 1：负载结构校验
@pytest.mark.parametrize("payload", [
    {"accounts": [None], "settings": {}},
    {"accounts": ["x"], "settings": {}},
    {"accounts": [], "settings": []},
])
def test_preview_rejects_malformed_payload(client, payload):
    r = client.post("/api/backup/preview", json={"file": _envelope(payload), "passphrase": "pw"})
    assert r.status_code == 422, f"畸形负载应 422，实际 {r.status_code}: {r.text}"


def test_import_rejects_malformed_payload(client):
    for payload in ({"accounts": [None], "settings": {}},
                    {"accounts": [], "settings": {}, "custom_platforms": [None]}):
        r = client.post("/api/backup/import",
                        json={"file": _envelope(payload), "passphrase": "pw", "mode": "merge"})
        assert r.status_code == 422, f"畸形负载应 422，实际 {r.status_code}: {r.text}"


# ---------------------------------------------------------------- 条目 2：自动备份还原损坏文件
def test_restore_auto_rejects_corrupt_file(client):
    folder = backup_service.backups_dir()
    folder.mkdir(parents=True, exist_ok=True)
    name = "auto-20261225-010101.json"
    (folder / name).write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    r = client.post("/api/backup/auto/restore", json={"filename": name, "mode": "merge"})
    assert r.status_code == 422, f"损坏的自动备份应 422，实际 {r.status_code}: {r.text}"


# ---------------------------------------------------------------- 条目 3：导入设置值校验
def test_import_skips_invalid_settings(client):
    payload = {"accounts": [], "custom_platforms": [],
               "settings": {"smtp_port": "notaport", "expire_warn_days": 99999,
                            "cred_warn_days": 5, "auto_backup_keep": "abc"}}
    r = client.post("/api/backup/import",
                    json={"file": _envelope(payload), "passphrase": "pw", "mode": "merge"})
    assert r.status_code == 200, r.text
    summary = r.json()
    # 坏值都被跳过计数，至少两项
    assert summary.get("settings_skipped", 0) >= 2, summary
    # 坏值没有污染库 / 也没有把读取接口打挂
    assert settings.get("smtp_port") == config.SMTP_PORT
    assert settings.get("expire_warn_days") == config.EXPIRE_WARN_DAYS
    assert settings.get("auto_backup_keep") == 14         # P15：默认保留份数 7 → 14
    # 合法值保留
    assert settings.get("cred_warn_days") == 5
    assert client.get("/api/notify/config").status_code == 200


# ---------------------------------------------------------------- 条目 4：设置读取数值容错
def test_settings_public_tolerates_dirty_numeric(client):
    # 直接写坏 settings 行，模拟手工改库 / 老版本 / 未走校验的写入
    for key, bad in (("smtp_port", "notaport"), ("auto_backup_keep", "xx"),
                     ("expire_warn_days", "oops"), ("credential_patrol_hours", None)):
        db.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (0, ?, ?, ?) "
                   "ON CONFLICT(owner_id, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                   (key, json.dumps(bad), db.now()))
    # 读取接口不能 500，且数值回落默认
    r = client.get("/api/notify/config")
    assert r.status_code == 200, f"脏数据不该打挂配置读取，实际 {r.status_code}: {r.text}"
    pub = settings.public()
    assert pub["smtp_port"] == config.SMTP_PORT
    assert pub["auto_backup_keep"] == 14                  # P15：默认保留份数 7 → 14
    assert pub["credential_patrol_hours"] in (0, 6)
