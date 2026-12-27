"""P14 三项：流水 / 签到 CSV 导出、定时自动备份、账号列表（前端筛选的接口侧数据）。

全部用测试数据目录（.testdata），不碰真实 data/；导出内容不含凭据。
"""
import csv
import io
import json
import os
from datetime import datetime

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import backup_service, export_service
from app.services import settings as st
from app.services import task_service as ts
from app.services import doctor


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


def add_account(c, platform="doubao", alias="测试号"):
    cred = json.dumps({"mock": True, "points": 100, "signin_points": 10})
    r = c.post("/api/accounts", json={"platform": platform, "alias": alias, "credential_ref": cred})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def add_ledger(account_id, ts, change, note="签到奖励", reason="signin"):
    return db.insert("point_ledgers", {"account_id": account_id, "ts": ts, "change": change,
                                       "balance_after": max(change, 0), "reason": reason,
                                       "ref_id": f"signin:{account_id}:{ts[:10]}", "note": note})


# ---------------------------------------------------------------- CSV 导出
def test_ledger_csv_has_bom_header_and_rows(client):
    a = add_account(client, alias="豆包,带逗号")
    add_ledger(a, "2026-12-15 10:00:00", 50, note='含"引号"的说明')
    add_ledger(a, "2026-12-16 10:00:00", 20, reason="growth")
    r = client.get("/api/credits/ledger.csv")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert 'filename="aicontrol-ledger-' in r.headers["content-disposition"]
    text = r.content.decode("utf-8")
    assert text.startswith("﻿")           # Excel 中文不乱码
    rows = list(csv.reader(io.StringIO(text[1:])))
    assert rows[0] == list(export_service.LEDGER_COLUMNS)
    assert len(rows) == 3
    # 逗号、引号按 RFC 4180 转义
    assert rows[1][1] == "豆包,带逗号" and rows[1][7] == '含"引号"的说明'
    assert rows[1][4] == "50" and rows[2][3] == "growth"
    # 不含凭据字段
    assert "cookie" not in text.lower() and "mock" not in text.lower()


def test_ledger_csv_filters_by_account_and_days(client, monkeypatch):
    a = add_account(client, alias="甲")
    b = add_account(client, platform="workbuddy", alias="乙")
    monkeypatch.setattr(config, "today", lambda: datetime(2026, 12, 17).date())
    add_ledger(a, "2026-12-01 10:00:00", 10)
    add_ledger(a, "2026-12-17 10:00:00", 20)
    add_ledger(b, "2026-12-16 10:00:00", 30)
    only_a = client.get(f"/api/credits/ledger.csv?account_id={a}").content.decode("utf-8")
    assert "甲" in only_a and "乙" not in only_a
    # days=2 含今天（17 日）与昨天（16 日），不含 1 日
    recent = client.get("/api/credits/ledger.csv?days=2").content.decode("utf-8")
    assert "2026-12-17" in recent and "2026-12-16" in recent and "2026-12-01" not in recent


def test_checkins_csv_columns_and_content(client):
    a = add_account(client, alias="甲")
    db.insert("checkin_records", {"account_id": a, "checkin_date": "2026-12-16", "result": "ok",
                                  "gained_points": 10, "points_before": 100, "points_after": 110,
                                  "streak_days": 3, "detail_json": "{}", "started_at": db.now(),
                                  "finished_at": db.now(), "attempts": 1, "code": ""})
    r = client.get("/api/checkins.csv")
    assert r.status_code == 200
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8")[1:])))
    assert rows[0] == list(export_service.CHECKIN_COLUMNS)
    assert rows[1][0] == "2026-12-16" and rows[1][3] == "ok" and rows[1][4] == "10" and rows[1][8] == "1"


def test_csv_requires_token_in_single_mode(tmp_path, monkeypatch):
    """single 模式设了 AICTRL_TOKEN 时，CSV 接口同样要带令牌。"""
    from app import main
    monkeypatch.setattr(config, "API_TOKEN", "secret-token")
    with TestClient(main.build_app()) as c:
        assert c.get("/api/credits/ledger.csv").status_code == 401
        ok = c.get("/api/credits/ledger.csv", headers={"X-AIC-Token": "secret-token"})
        assert ok.status_code == 200


# ---------------------------------------------------------------- 定时自动备份
def test_auto_backup_writes_local_key_file_and_restores(client, tmp_path):
    a = add_account(client, alias="要备份的号")
    add_ledger(a, "2026-12-17 10:00:00", 88)
    st.update({"webhook_url": "https://hooks.example.com/aic"})
    out = backup_service.auto_backup("2026-12-17T03:00:00")
    assert out["filename"] == "auto-20261217-030000.json" and out["accounts"] == 1
    path = backup_service.backups_dir() / out["filename"]
    assert path.is_file()
    envelope = json.loads(path.read_text(encoding="utf-8"))
    assert envelope["mode"] == "local_key" and envelope["format"] == "aictrl-backup"
    assert envelope["token"].startswith("gAAAA")      # 用本机 Fernet 密钥加密，不是明文
    assert "要备份的号" not in path.read_text(encoding="utf-8")      # 明文不进文件
    # 清掉后再还原：账号、设置都回来
    with db.tx() as c:
        c.execute("DELETE FROM point_ledgers")
        c.execute("DELETE FROM accounts")
        c.execute("DELETE FROM settings")
    summary = backup_service.restore_auto(out["filename"], "replace")
    assert summary["accounts"] == 1 and summary["settings"] >= 1
    assert db.one("SELECT alias FROM accounts WHERE platform='doubao'")["alias"] == "要备份的号"


def test_auto_backup_prunes_to_keep(tmp_path):
    st.update({"auto_backup_keep": 2})
    for stamp in ("2026-12-15T03:00:00", "2026-12-16T03:00:00", "2026-12-17T03:00:00"):
        backup_service.auto_backup(stamp)
    names = [f["filename"] for f in backup_service.list_backups()]
    assert names == ["auto-20261217-030000.json", "auto-20261216-030000.json"]


def test_auto_backup_api_and_settings_roundtrip(client):
    r = client.put("/api/notify/config", json={"auto_backup_time": "3:5", "auto_backup_keep": 5})
    cfg = r.json()
    assert cfg["auto_backup_time"] == "03:05" and cfg["auto_backup_keep"] == 5
    assert st.auto_backup_time() == (3, 5)
    # 清空时间 = 关闭
    cfg = client.put("/api/notify/config", json={"auto_backup_time": ""}).json()
    assert cfg["auto_backup_time"] == "" and st.auto_backup_time() is None
    # 非法值被拒
    assert client.put("/api/notify/config", json={"auto_backup_time": "25:00"}).status_code == 422
    assert client.put("/api/notify/config", json={"auto_backup_keep": 0}).status_code == 422
    assert client.put("/api/notify/config", json={"auto_backup_keep": 61}).status_code == 422


def test_auto_backup_api_run_and_list(client):
    add_account(client, alias="甲")
    run = client.post("/api/backup/auto", json={}).json()
    assert run["ok"] and run["data"]["filename"].startswith("auto-")
    listing = client.get("/api/backup/auto").json()
    assert listing["ok"] and len(listing["data"]["files"]) == 1
    assert listing["data"]["keep"] == 14          # P15：默认保留 14 份（原来 7 份）
    # 还原接口：把账号删掉再还原回来
    with db.tx() as c:
        c.execute("DELETE FROM point_ledgers")
        c.execute("DELETE FROM accounts")
    res = client.post("/api/backup/auto/restore", json={"filename": run["data"]["filename"], "mode": "replace"}).json()
    assert res["ok"] and res["accounts"] == 1


def test_auto_backup_restore_rejects_path_traversal(client):
    r = client.post("/api/backup/auto/restore", json={"filename": "../aicontrol.db", "mode": "replace"})
    assert r.status_code == 422


def test_auto_backup_job_is_scheduled_only_when_enabled(tmp_path, monkeypatch):
    sched = ts.Scheduler()
    st.update({"auto_backup_time": ""})
    sched.start()
    try:
        assert sched._restore_auto_backup() is None
        assert all(j.id != "auto_backup" for j in sched.sched.get_jobs())
        st.update({"auto_backup_time": "03:30"})
        nxt = sched._restore_auto_backup()
        assert nxt and any(j.id == "auto_backup" for j in sched.sched.get_jobs())
    finally:
        sched.shutdown()


def test_doctor_reports_backup_state(client):
    # P15：默认就是每天 03:30（不再是「默认关闭」），所以先显式关掉才能看到「未开启」
    st.update({"auto_backup_time": ""})
    report = doctor.run(include_host=False)
    item = next(c for c in report["checks"] if c["key"] == "backup")
    assert item["level"] == "warn" and "未开启" in item["message"]
    st.update({"auto_backup_time": "03:30"})
    backup_service.auto_backup("2026-12-17T03:30:00")
    item = next(c for c in doctor.run(include_host=False)["checks"] if c["key"] == "backup")
    assert item["level"] == "ok" and "03:30" in item["message"] and "1 份" in item["message"]
