"""F87 存储占用与清理：目录占用拆分、过期清理（截图 / 网关用量 / 自动备份 / 回收站）、接口。"""
import os
import time
from datetime import timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.main import app
from app.services import maintenance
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


def test_storage_breakdown_counts_parts_and_total(monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "aicontrol.db").write_bytes(b"x" * 100)
    (data / "aicontrol.db-wal").write_bytes(b"x" * 50)
    (data / "backups").mkdir()
    (data / "backups" / "auto-1.json").write_bytes(b"x" * 40)
    (data / "screenshots" / "2026-12-18").mkdir(parents=True)
    (data / "screenshots" / "2026-12-18" / "a.png").write_bytes(b"x" * 30)
    (data / "browser").mkdir()
    (data / "browser" / "s.json").write_bytes(b"x" * 20)
    (data / "profiles_badazi_cn").mkdir()
    (data / "profiles_badazi_cn" / "p.json").write_bytes(b"x" * 10)
    (data / "wb-atrest-key.dpapi").write_bytes(b"x" * 5)
    monkeypatch.setattr(config, "DATA_DIR", data)

    out = maintenance.storage()
    parts = {p["key"]: p for p in out["parts"]}
    assert list(parts) == ["database", "backups", "screenshots", "browser", "other"]
    assert parts["database"]["bytes"] == 150 and parts["database"]["files"] == 2
    assert parts["backups"]["bytes"] == 40 and parts["screenshots"]["bytes"] == 30
    assert parts["browser"]["bytes"] == 30 and parts["browser"]["files"] == 2
    assert parts["other"]["bytes"] == 5
    assert out["total_bytes"] == 255 == sum(p["bytes"] for p in out["parts"])
    assert out["data_dir"] == str(data)
    assert all(p["name"] and p["hint"] for p in out["parts"])


def test_cleanup_prunes_expired_data_and_keeps_fresh(monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data)

    # 过期的截图目录（30 天前）与今天的截图目录
    shots = data / "screenshots"
    old_dir = shots / "2026-01-01"
    old_dir.mkdir(parents=True)
    (old_dir / "old.png").write_bytes(b"o" * 100)
    old_time = time.time() - 30 * 86400
    os.utime(old_dir, (old_time, old_time))
    today_dir = shots / config.today().isoformat()
    today_dir.mkdir(parents=True)
    (today_dir / "new.png").write_bytes(b"n" * 10)

    # 旧自动备份 / 新自动备份 / 手动文件（保留 1 份，只删本工具生成的 v2 备份）
    # P15：清理前要校验「名字 + v2 信封 + manifest」，所以这里写两份真的自动备份，不再塞任意文本
    backups = data / "backups"
    backups.mkdir()
    from app.services import backup_service
    backup_service.write_auto_backup("2020-01-01T03:00:00")
    backup_service.write_auto_backup("2026-12-18T03:00:00")
    (backups / "manual-keep.json").write_text("manual", encoding="utf-8")
    settings_service.update({"auto_backup_keep": 1})

    # 网关用量：200 天前的一条 + 今天的一条
    old_ts = (config.today() - timedelta(days=200)).isoformat() + "T10:00:00.000000"
    db.insert("gateway_usage", {"ts": old_ts, "pool": "workbuddy", "model": "old", "status": "ok"})
    db.insert("gateway_usage", {"ts": db.now(), "pool": "workbuddy", "model": "new", "status": "ok"})

    # 回收站里超期的账号
    aid = db.insert("accounts", {"platform": "workbuddy", "alias": "超期回收", "status": "deleted",
                                 "credential_ref": "", "created_at": db.now(),
                                 "deleted_at": "2020-01-01T00:00:00.000000", "deleted_prev_status": "active"})

    out = maintenance.cleanup()
    assert out["ok"] is True and "清理完成" in out["message"]
    removed = out["data"]["removed"]
    assert removed["screenshots"] == 1 and not old_dir.exists() and today_dir.exists()
    assert removed["auto_backups"] == 1 and not (backups / "auto-20200101-030000.json").exists()
    assert (backups / "auto-20261218-030000.json").exists() and (backups / "manual-keep.json").exists()
    assert removed["gateway_usage"] == 1
    assert db.scalar("SELECT COUNT(*) FROM gateway_usage WHERE model = 'old'") == 0
    assert db.scalar("SELECT COUNT(*) FROM gateway_usage WHERE model = 'new'") == 1
    assert removed["trash"] == 1 and db.one("SELECT id FROM accounts WHERE id = ?", (aid,)) is None
    assert out["data"]["freed_bytes"] > 0


def test_storage_and_cleanup_endpoints(client):
    r = client.get("/api/maintenance/storage")
    assert r.status_code == 200
    data = r.json()
    assert data["total_bytes"] >= 0
    assert [p["key"] for p in data["parts"]] == ["database", "backups", "screenshots", "browser", "other"]
    r2 = client.post("/api/maintenance/cleanup", json={})
    assert r2.status_code == 200
    body = r2.json()
    assert body["ok"] is True and "清理完成" in body["message"]
    # F128 补 balance_samples（余额采样原始点保留 30 天）
    assert set(body["data"]["removed"]) == {"trash", "screenshots", "gateway_usage", "balance_samples", "auto_backups"}
