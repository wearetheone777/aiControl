"""qwenwork 余额快照假 0 回归：无签到接口的账号只写平台真值，不写 0。

缺陷形状（2026-12-26 线上库取证）：
  · #39/#46 当天 balance_snapshots 是 reported=0，ts 与当天 checkin_records 的 finished_at 同一毫秒；
  · 旧版 AdapterResult.points_after 默认 0，_run_checkin 把 qwenwork checkin=unsupported 的默认 0 当真值，
    且因为签到前 balance() 读到了 538/522，快照来源被标成 reported；
  · 当前代码在 balance() 也失败、本地又没有流水时，仍会把 points_before=0 当 unchanged 写 local=0。
本文件锁死两条：
  1. 签到前 balance() 读到真值 → 快照/采样用该值，source=balance_api（不是 local）；
  2. 余额完全读不到 → 不写任何快照，记录 detail 明确 points_after_known=false。
"""
import json
import os
from datetime import datetime

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import config, db, security
from app.adapters.base import AdapterResult
from app.db import init_db, reset_data
from app.services import channel_service
from app.services import checkin_service as cs


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def clock(monkeypatch):
    now = {"t": datetime(2026, 12, 26, 9, 0)}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(config, "today", lambda: now["t"].date())
    return now


def add_qwenwork():
    return db.insert("accounts", {
        "platform": "qwenwork", "alias": "千问办公测试", "status": "active", "created_at": db.now(),
        "credential_ref": security.encrypt(json.dumps({"token": "t", "edition": "cn"}))})


class FakeQwen:
    platform_name = "千问办公 QwenWork"
    channel_key = "http"
    capabilities = ("probe", "balance", "task_center")

    def __init__(self, balance):
        self._balance = balance

    def probe(self):
        return AdapterResult(result="ok", message="登录态正常")

    def balance(self):
        if isinstance(self._balance, Exception):
            raise self._balance
        return self._balance

    def checkin(self):
        return AdapterResult(result="unsupported", code="unsupported",
                             message="千问办公（QwenWork）的积分按套餐发放，没有每日签到接口")


def route(monkeypatch, fake):
    monkeypatch.setattr(channel_service, "build", lambda a, dry_run=False: fake)


def test_qwenwork_unsupported_checkin_uses_balance_api_value_not_local(monkeypatch, clock):
    aid = add_qwenwork()
    route(monkeypatch, FakeQwen(AdapterResult(result="ok", points_before=538, points_after=538,
                                              message="余额查询成功：538 积分", detail={"points": 538})))
    out = cs.run_checkin(aid)

    assert out["result"] == "unsupported"
    assert out["points_after"] == 538
    day = config.today().isoformat()
    snap = db.one("SELECT balance, source FROM balance_snapshots WHERE account_id = ? AND day = ?", (aid, day))
    assert snap is not None and int(snap["balance"]) == 538
    assert snap["source"] == "balance_api"          # 真值来自 balance()，不是本地推算
    sample = db.one("SELECT balance, source FROM balance_samples WHERE account_id = ? ORDER BY id DESC LIMIT 1", (aid,))
    assert sample is not None and int(sample["balance"]) == 538 and sample["source"] == "balance_api"


def test_qwenwork_without_any_balance_never_writes_zero_snapshot(monkeypatch, clock):
    aid = add_qwenwork()
    route(monkeypatch, FakeQwen(AdapterResult(result="failed", code="no_balance", message="余额接口暂时不可用")))
    out = cs.run_checkin(aid)

    assert out["result"] == "unsupported"
    day = config.today().isoformat()
    assert db.all("SELECT id FROM balance_snapshots WHERE account_id = ? AND day = ?", (aid, day)) == []
    assert db.all("SELECT id FROM balance_samples WHERE account_id = ?", (aid,)) == []
    rec = db.one("SELECT points_after, detail_json FROM checkin_records WHERE account_id = ? AND checkin_date = ?", (aid, day))
    detail = json.loads(rec["detail_json"])
    assert detail["points_after_known"] is False
    assert detail["points_after_basis"] == "unknown"
    assert detail.get("points_unknown_reason")


# ---------------------------------------------------------------- daily-audit 旧假 0 基线
def test_daily_audit_prev_day_reported_zero_falls_back_to_last_positive_sample(clock):
    """昨日（12-25）的 reported=0 是同一旧缺陷：不能当基线，取当天最后一个正向采样。"""
    from datetime import timedelta
    from app.services import credit_service

    aid = add_qwenwork()
    yesterday = (config.today() - timedelta(days=1)).isoformat()
    today = config.today().isoformat()
    db.insert("balance_snapshots", {"account_id": aid, "day": yesterday, "balance": 0,
                                    "source": "reported", "ts": yesterday + "T21:13:06"})
    for ts, value in ((yesterday + "T00:33:00", 0), (yesterday + "T12:30:00", 551),
                      (yesterday + "T21:13:06", 0)):
        db.insert("balance_samples", {"account_id": aid, "ts": ts, "bucket": ts[:14] + "00:00",
                                      "balance": value, "source": "reported"})
    db.insert("balance_snapshots", {"account_id": aid, "day": today, "balance": 588,
                                    "source": "balance_api", "ts": today + "T06:30:00"})
    db.insert("point_ledgers", {"account_id": aid, "ts": today + "T04:09:12", "change": 56.4358,
                                "balance_after": 588, "reason": "task", "ref_id": "test:qwen:frac",
                                "note": "测试"})

    out = credit_service.daily_audit(today, account_id=aid, threshold=1)
    row = next(x for x in out["accounts"] if x["account_id"] == aid)
    assert row["prev_day"] == yesterday
    assert row["prev_balance"] == 551 and row["prev_source"] == "balance_sample"
    assert row["platform_delta"] == 37
    assert row["diff"] == pytest.approx(19.4358)
    assert row["diff"] < 56.4358


def test_daily_audit_keeps_real_zero_when_no_positive_sample(clock):
    """真 0（当天所有采样都是 0）仍按 0 当基线，不能拿更早的日子冒充昨日余额。"""
    from datetime import timedelta
    from app.services import credit_service

    aid = add_qwenwork()
    yesterday = (config.today() - timedelta(days=1)).isoformat()
    today = config.today().isoformat()
    db.insert("balance_snapshots", {"account_id": aid, "day": yesterday, "balance": 0,
                                    "source": "reported", "ts": yesterday + "T21:13:06"})
    db.insert("balance_samples", {"account_id": aid, "ts": yesterday + "T21:13:06",
                                  "bucket": yesterday + "T21:00:00", "balance": 0, "source": "reported"})
    db.insert("balance_snapshots", {"account_id": aid, "day": today, "balance": 50,
                                    "source": "balance_api", "ts": today + "T06:30:00"})
    db.insert("point_ledgers", {"account_id": aid, "ts": today + "T06:00:00", "change": 50,
                                "balance_after": 50, "reason": "signin", "ref_id": "test:qwen:realzero",
                                "note": "测试"})

    out = credit_service.daily_audit(today, account_id=aid, threshold=1)
    row = next(x for x in out["accounts"] if x["account_id"] == aid)
    assert row["prev_balance"] == 0 and row["platform_delta"] == 50 and row["diff"] == pytest.approx(0)
    assert row["anomaly"] is False
