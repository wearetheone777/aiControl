"""后端健壮性加固批次三（2026-12-25）：设置写路径 / 导出与报表口径 / 积分窗口 / 积分读路径健壮性。

覆盖四个独立条目（每个先用临时库探针复现，再锁回归）：
1) settings.update 面对库里被写坏的数字设置不再 500/误报（与读取同口径回落默认）；
2) accounts.csv 的「今日结果」沿用 stale_failure 口径（换凭据后旧失败不算今日失败，与面板/日报/看板一致）；
3) by_platform 的「近 N 天」进出加上界（未来日期流水不计入）；
4) 积分读路径（trend / by_platform / latest_balance）遇到非数字余额快照不 500，按未知处理。
全部使用临时数据目录，不碰真实 data/。
"""
import csv
import io
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.main import app
from app.services import credit_service as cr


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


def _acct(platform="trae", alias="号", status="active", cred=""):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": status,
                                  "credential_ref": cred, "created_at": db.now()})


# ---------------------------------------------------------------- F146：设置写路径数值健壮性
def test_settings_update_survives_corrupt_stored_numbers(client):
    # 把库里的阈值写坏（模拟老库 / 手工改库 / 迁移遗留的脏值）
    with db.tx() as c:
        c.execute("INSERT INTO settings (owner_id,key,value,updated_at) VALUES (0,'expire_warn_days',?,?) "
                  "ON CONFLICT(owner_id,key) DO UPDATE SET value=excluded.value", (json.dumps("abc"), db.now()))
        c.execute("INSERT INTO settings (owner_id,key,value,updated_at) VALUES (0,'expire_critical_days',?,?) "
                  "ON CONFLICT(owner_id,key) DO UPDATE SET value=excluded.value", (json.dumps(None), db.now()))
    # 保存一份与阈值无关的设置：不应因脏阈值 500
    r = client.put("/api/notify/config", json={"auto_backup_keep": 5})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["auto_backup_keep"] == 5
    # 读取的阈值回落到默认
    assert body["expire_warn_days"] == 7
    assert body["expire_critical_days"] == 3


def test_settings_update_still_rejects_real_inversion(client):
    r = client.put("/api/notify/config", json={"expire_warn_days": 3, "expire_critical_days": 10})
    assert r.status_code == 422, r.text


# ---------------------------------------------------------------- F147：账号清单 CSV 今日口径
def test_accounts_csv_hides_stale_failure_after_new_credential(client):
    aid = _acct(alias="换登号")
    today = config.today().isoformat()
    with db.tx() as c:
        c.execute("INSERT INTO checkin_records (account_id,checkin_date,result,gained_points,points_before,"
                  "points_after,streak_days,attempts,code,started_at,finished_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (aid, today, "failed", 0, 0, 0, 0, 1, "e1",
                   "2026-12-25T08:00:00.000000", "2026-12-25T08:00:00.000000"))
    # 之后重新登录：凭据写入时刻晚于失败记录 → 旧失败不算今日失败
    db.update("accounts", aid, {"credential_issued_at": "2026-12-25T09:00:00.000000"})
    text = client.get("/api/accounts.csv").content.decode("utf-8")
    rows = list(csv.reader(io.StringIO(text[1:])))
    row = next(r for r in rows[1:] if r[0] == str(aid))
    # 列：0 ID 1 别名 2 平台 3 状态 4 分组 5 标签 6 通道 7 创建 8 最近签到 9 今日结果 10 今日获得积分
    assert row[9] == "", row
    assert row[10] == "", row


def test_accounts_csv_keeps_real_today_result(client):
    aid = _acct(alias="正常号")
    today = config.today().isoformat()
    db.insert("checkin_records", {"account_id": aid, "checkin_date": today, "result": "ok", "gained_points": 10,
                                  "points_before": 100, "points_after": 110, "streak_days": 2, "attempts": 1,
                                  "code": "", "started_at": db.now(), "finished_at": db.now()})
    text = client.get("/api/accounts.csv").content.decode("utf-8")
    rows = list(csv.reader(io.StringIO(text[1:])))
    row = next(r for r in rows[1:] if r[0] == str(aid))
    assert row[9] == "ok", row
    assert row[10] == "10", row


# ---------------------------------------------------------------- F148：分平台窗口上界
def test_by_platform_ignores_future_dated_ledgers(client):
    aid = _acct(platform="trae", alias="未来号")
    today = config.today().isoformat()
    db.insert("point_ledgers", {"account_id": aid, "ts": today + "T08:00:00", "change": 10,
                                "balance_after": 10, "reason": "signin", "ref_id": "today"})
    db.insert("point_ledgers", {"account_id": aid, "ts": "2099-06-01T00:00:00", "change": 500,
                                "balance_after": 510, "reason": "signin", "ref_id": "future"})
    out = client.get("/api/credits/by-platform?days=30").json()
    trae = next(p for p in out["platforms"] if p["key"] == "trae")
    assert trae["gained"] == 10, out


# ---------------------------------------------------------------- F149：积分读路径脏值容错
def test_credit_read_tolerates_non_numeric_balance_snapshot(client):
    aid = _acct(platform="trae", alias="脏值号")
    today = config.today().isoformat()
    db.insert("balance_snapshots", {"account_id": aid, "day": today, "balance": 120,
                                    "source": "reported", "ts": db.now()})
    # 一条被写坏的非数字余额（旧日期，保证仍落在读窗口内、会被读到）
    with db.tx() as c:
        c.execute("INSERT INTO balance_snapshots (account_id,day,balance,source,ts) VALUES (?,?,?,?,?)",
                  (aid, "2026-12-19", "notnum", "reported", db.now()))
    t = client.get("/api/credits/trend?days=7")
    assert t.status_code == 200, t.text
    bp = client.get("/api/credits/by-platform?days=30")
    assert bp.status_code == 200, bp.text
    trae = next(p for p in bp.json()["platforms"] if p["key"] == "trae")
    assert trae["balance"] == 120, bp.json()
    assert cr.latest_balance(aid) == 120
