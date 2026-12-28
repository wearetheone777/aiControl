"""未知值 / 缺失值被当成 0 的全库审计：真缺陷的回归用例（先红后绿）。

台账口径（2026-12-26 起定）：**未知不得当 0**。

- 「平台没返回」「接口没取到」「记录里只有占位 0」都是未知，读出来必须是 None（导出为空串 / null），
  不得写成 0 让上层当成都已经知道的值。
- 真 0（平台确实报了 0）仍然保留 0，不能被本批修复顺手改成未知。

本文件只放**修前会红**的具体缺陷点；四个入口的长期契约在 test_unknown_zero_contract.py。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import config, db, security
from app.adapters.base import AdapterResult
from app.db import init_db, reset_data
from app.services import checkin_service as cs
from app.services import credit_service as credits
from app.services import export_service


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def add_account(platform="minimax"):
    return db.insert("accounts", {
        "platform": platform, "alias": f"acc-{platform}", "status": "active", "created_at": db.now(),
        "credential_ref": security.encrypt(json.dumps({"accessToken": "t"}))})


def add_record(account_id, *, result="ok", gained=0, before=15470, after=0, detail=None):
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": config.today().isoformat(), "result": result,
        "gained_points": gained, "points_before": before, "points_after": after, "streak_days": 3,
        "detail_json": json.dumps(detail or {"channel": "http", "points_after_known": False,
                                            "points_after_basis": "unknown"}, ensure_ascii=False),
        "started_at": "2026-12-28T00:30:00", "finished_at": "2026-12-28T00:31:00",
        "attempts": 1, "code": "", "channel": "http"})


# ---------------------------------------------------------------- D1 账号详情
# 修前：账号详情把「签到后余额占位 0」当当前余额显示 → 15,470 变成 0。
def test_account_overview_unknown_points_is_none_not_zero():
    aid = add_account()
    add_record(aid, gained=400)                       # 签到成功、平台没给余额 → 占位 0 + known=false
    out = cs.account_overview(aid)
    assert out["points_after"] is None, "未知余额被当成 0 显示（应为 None）"
    assert out["points_before"] == 15470


def test_account_overview_prefers_snapshot_when_available():
    aid = add_account()
    add_record(aid, gained=400)
    credits.snapshot(aid, 15870, "reported")          # 平台真值已经采到了
    out = cs.account_overview(aid)
    assert out["points_after"] == 15870
    assert out["balance_source"] == "snapshot"


# ---------------------------------------------------------------- D2 平台余额详情
# 修前：balance() 返回 ok 但没给 points → 积分中心显示「0 分」，把未知当成了真 0。
class _NoPointsAdapter:
    platform_name = "CodeArts"

    def balance(self):
        return AdapterResult(result="ok", detail={})


def test_codearts_detail_unknown_points_is_none(monkeypatch):
    from app.services import channel_service
    aid = add_account("codearts")
    monkeypatch.setattr(channel_service, "http_adapter", lambda row: _NoPointsAdapter())
    out = credits.codearts_points_detail(aid)
    assert out["ok"] is True
    assert out["balance"]["points"] is None, "平台没给积分却被写成 0"
    assert out["balance"]["points_known"] is False


def test_codearts_detail_real_zero_stays_zero(monkeypatch):
    from app.services import channel_service

    class _ZeroAdapter:
        platform_name = "CodeArts"

        def balance(self):
            return AdapterResult(result="ok", points_after=0, detail={"points": 0, "total": 100, "used": 100})

    aid = add_account("codearts")
    monkeypatch.setattr(channel_service, "http_adapter", lambda row: _ZeroAdapter())
    out = credits.codearts_points_detail(aid)
    assert out["balance"]["points"] == 0
    assert out["balance"]["points_known"] is True


# ---------------------------------------------------------------- D3 旧 CSV 导出
# 修前：/api/checkins/export/csv 仍按原始列导出，未知余额占位 0 原样变成「0」。
def _csv_rows(text):
    import csv
    import io
    return list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))


def test_checkins_csv_unknown_points_is_blank_not_zero():
    aid = add_account()
    add_record(aid, gained=400)
    rows = _csv_rows(export_service.checkins_csv())
    header, body = rows[0], rows[1:]
    assert len(body) == 1
    after_cell = body[0][header.index("签到后")]
    assert after_cell == "", f"未知余额在 CSV 里被写成 {after_cell!r}（应为空）"


def test_checkins_csv_known_points_unchanged():
    aid = add_account()
    add_record(aid, gained=400, before=15470, after=15870,
               detail={"channel": "http", "points_after_known": True, "points_after_basis": "reported"})
    rows = _csv_rows(export_service.checkins_csv())
    header, body = rows[0], rows[1:]
    assert body[0][header.index("签到后")] == "15870"


# ---------------------------------------------------------------- D4 账目自检
# 修前：当天的 reported=0 占位快照被当成「今天余额真的是 0」，platform_delta 变成 -15,470 的假暴跌。
def _snap(account_id, day, balance, source="reported"):
    db.insert("balance_snapshots", {"account_id": account_id, "day": day, "balance": balance,
                                    "source": source, "ts": day + "T06:30:00"})


def test_daily_audit_today_reported_zero_placeholder_is_unknown():
    from datetime import timedelta
    aid = add_account()
    yesterday = (config.today() - timedelta(days=1)).isoformat()
    today = config.today().isoformat()
    _snap(aid, yesterday, 15470)
    _snap(aid, today, 0)                     # 旧版本「没取到余额」写的占位 0
    out = credits.daily_audit(today, account_id=aid, threshold=1)
    row = out["accounts"][0]
    assert row["today_balance"] is None, "占位 0 被当成今天真实余额"
    assert row["platform_delta"] is None, f"拿占位 0 算出了假差额 {row['platform_delta']}"
    assert row["issue_kind"] == "unknown_balance"


def test_daily_audit_real_zero_with_ledger_stays_zero():
    from datetime import timedelta
    aid = add_account()
    yesterday = (config.today() - timedelta(days=1)).isoformat()
    today = config.today().isoformat()
    _snap(aid, yesterday, 200)
    _snap(aid, today, 0)
    db.insert("point_ledgers", {"account_id": aid, "ts": today + "T07:00:00", "change": -200,
                                "balance_after": 0, "reason": "task", "ref_id": "consume:1", "note": "消耗"})
    out = credits.daily_audit(today, account_id=aid, threshold=1)
    row = out["accounts"][0]
    assert row["today_balance"] == 0 and row["platform_delta"] == -200
    assert row["diff"] == pytest.approx(0)
    assert row["anomaly"] is False
