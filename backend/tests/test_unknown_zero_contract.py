"""契约测试：未知值不得被当成 0（四个入口各一条）。

本文件锁**长期口径**，不是某个 bug 的回归：只要以后有人把「没取到 / 没返回 / 占位」重新写成 0，
这里立刻变红。四个入口：

1. 签到结果：看板 / 账号详情里的签到后余额；
2. 余额快照：balance_snapshots 与平台余额详情；
3. 账目流水：point_ledgers 累计口径与每日账目自检；
4. 导出：/api/export（data_export）与旧 CSV（export_service）。

每条都同时验证反向：**真 0 仍然是 0**——未知不许当 0，0 也不许被当成未知。
"""
import csv
import io
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import config, db, security
from app.adapters.base import AdapterResult
from app.db import init_db, reset_data
from app.services import checkin_board, checkin_service as cs
from app.services import credit_service as credits
from app.services import data_export, export_service

UNKNOWN_DETAIL = {"channel": "http", "points_after_known": False, "points_after_basis": "unknown"}
KNOWN_DETAIL = {"channel": "http", "points_after_known": True, "points_after_basis": "reported"}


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


def add_record(account_id, *, result="ok", gained=400, before=15470, after=0, detail=None):
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": config.today().isoformat(), "result": result,
        "gained_points": gained, "points_before": before, "points_after": after, "streak_days": 3,
        "detail_json": json.dumps(detail or UNKNOWN_DETAIL, ensure_ascii=False),
        "started_at": "2026-12-28T00:30:00", "finished_at": "2026-12-28T00:31:00",
        "attempts": 1, "code": "", "channel": "http"})


def board_item(account_id):
    return next(x for x in checkin_board.board(None)["items"] if x["account_id"] == account_id)


def csv_rows(text):
    return list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))


# ---------------------------------------------------------------- ① 签到结果
@pytest.mark.parametrize("surface", ["board", "overview"])
def test_entry_checkin_result_unknown_is_not_zero(surface):
    aid = add_account()
    add_record(aid)
    if surface == "board":
        item = board_item(aid)
        assert item["points_after"] is None and item["delta"] is None
        assert item["points_known"] is False
    else:
        out = cs.account_overview(aid)
        assert out["points_after"] is None
        assert out["balance_source"] != "snapshot"        # 没快照就不许声称是平台真值


def test_entry_checkin_result_real_zero_still_zero():
    aid = add_account()
    add_record(aid, gained=0, before=0, after=0, detail=KNOWN_DETAIL)   # 平台确实报了 0
    item = board_item(aid)
    assert item["points_after"] == 0 and item["points_known"] is True and item["delta"] == 0


# ---------------------------------------------------------------- ② 余额快照
class _NoPointsAdapter:
    platform_name = "CodeArts"

    def balance(self):
        return AdapterResult(result="ok", detail={})


def test_entry_balance_snapshot_unknown_is_not_zero(monkeypatch):
    from app.services import channel_service
    aid = add_account("codearts")
    assert credits.latest_balance(aid) is None                     # 从没取到过 = 未知，不是 0
    assert credits.snapshot(aid, None, "reported") is False        # 未知不落库
    assert db.scalar("SELECT COUNT(*) FROM balance_snapshots WHERE account_id = ?", (aid,)) == 0
    monkeypatch.setattr(channel_service, "http_adapter", lambda row: _NoPointsAdapter())
    detail = credits.codearts_points_detail(aid)
    assert detail["balance"]["points"] is None
    assert detail["balance"]["points_known"] is False


def test_entry_balance_snapshot_real_zero_survives():
    aid = add_account()
    assert credits.snapshot(aid, 0, "reported") is True
    assert credits.latest_balance(aid) == 0


# ---------------------------------------------------------------- ③ 账目流水
def _snap(account_id, day, balance, source="reported"):
    db.insert("balance_snapshots", {"account_id": account_id, "day": day, "balance": balance,
                                    "source": source, "ts": day + "T06:30:00"})


def test_entry_ledger_placeholder_zero_is_not_a_platform_balance():
    from datetime import timedelta
    aid = add_account()
    yesterday = (config.today() - timedelta(days=1)).isoformat()
    today = config.today().isoformat()
    _snap(aid, yesterday, 15470)
    _snap(aid, today, 0)                       # 老版本「没取到」的占位快照
    row = credits.daily_audit(today, account_id=aid, threshold=1)["accounts"][0]
    assert row["today_balance"] is None
    assert row["platform_delta"] is None
    assert row["issue_kind"] == "unknown_balance"
    # 流水累计（本地口径）也不能被当成平台余额
    db.insert("point_ledgers", {"account_id": aid, "ts": today + "T05:00:00", "change": 0,
                                "balance_after": 0, "reason": "adjust", "ref_id": "", "note": ""})
    assert cs.last_known_points(aid)[0] is True          # 有流水
    assert board_item(aid)["points_after"] is None       # 但仍不表示平台余额已知


def test_entry_ledger_real_zero_with_movement_keeps_zero():
    from datetime import timedelta
    aid = add_account()
    yesterday = (config.today() - timedelta(days=1)).isoformat()
    today = config.today().isoformat()
    _snap(aid, yesterday, 200)
    _snap(aid, today, 0)
    db.insert("point_ledgers", {"account_id": aid, "ts": today + "T07:00:00", "change": -200,
                                "balance_after": 0, "reason": "task", "ref_id": "consume:1", "note": "消耗"})
    row = credits.daily_audit(today, account_id=aid, threshold=1)["accounts"][0]
    assert row["today_balance"] == 0 and row["platform_delta"] == -200


# ---------------------------------------------------------------- ④ 导出
def test_entry_export_unknown_is_blank_or_null():
    aid = add_account()
    add_record(aid)
    js = json.loads(data_export.build("checkins", "json")["text"])
    assert js["rows"][0]["points_after"] is None
    new_csv = csv_rows(data_export.build("checkins", "csv")["text"])
    assert new_csv[1][new_csv[0].index("签到后")] == ""
    old_csv = csv_rows(export_service.checkins_csv())
    assert old_csv[1][old_csv[0].index("签到后")] == ""


def test_entry_export_known_value_is_kept():
    aid = add_account()
    add_record(aid, gained=400, before=15470, after=15870, detail=KNOWN_DETAIL)
    js = json.loads(data_export.build("checkins", "json")["text"])
    assert js["rows"][0]["points_after"] == 15870
    old_csv = csv_rows(export_service.checkins_csv())
    assert old_csv[1][old_csv[0].index("签到后")] == "15870"
