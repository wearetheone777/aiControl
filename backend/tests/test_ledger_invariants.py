"""账本不变量回归：checkin_service.sync_claim_record 的每日幂等、不降级与并发记账。

sync_claim_record 是小浣熊任务路径把每日积分结果落 checkin_records 与 point_ledgers 的
统一入口，docstring 写明的几条不变量此前没有直接测试覆盖：
  · 每账号每天一条签到记录（UNIQUE(account_id, checkin_date)）；
  · 真领到积分时按 ref=signin:{account_id}:{day} 幂等写 signin 流水，同日不重复记账；
  · 当天已有 ok 记录时，后来的 already / 失败重跑不把它降级、不把 gained 归零；
  · 写 signin 流水时流水链末尾的 balance_after 与平台上报的 points_after 一致。
全部本地回放 / 直接落临时库，不打真实接口。
"""
import json
import os
import threading

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-ledger")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from app import config, db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.services import checkin_service as cs  # noqa: E402


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _account(platform="xiaohuanxiong"):
    aid = db.insert("accounts", {
        "platform": platform, "alias": "账本号", "status": "active",
        "credential_ref": security.encrypt(json.dumps({"cookie": "x"})), "created_at": db.now()})
    return db.one("SELECT * FROM accounts WHERE id = ?", (aid,))


def _ledger(account_id):
    return [(r["change"], r["reason"], r["balance_after"], r["ref_id"])
            for r in db.all("SELECT * FROM point_ledgers WHERE account_id = ? ORDER BY id", (account_id,))]


def _records(account_id):
    return [(r["result"], r["gained_points"], r["points_before"], r["points_after"])
            for r in db.all("SELECT * FROM checkin_records WHERE account_id = ? ORDER BY id", (account_id,))]


# ---------------------------------------------------------------- 单次落库与幂等

def test_sync_claim_record_writes_one_row_and_one_ledger_for_a_day():
    a = _account()
    out = cs.sync_claim_record(a, "2026-12-25", result="ok", gained=10,
                               points_before=100, points_after=110)
    assert out["result"] == "ok" and out["gained"] == 10 and out["ledger_written"] is True
    assert len(_records(a["id"])) == 1
    assert _records(a["id"])[0] == ("ok", 10, 100, 110)
    ledger = _ledger(a["id"])
    assert len(ledger) == 1
    assert ledger[0][:3] == (10, "signin", 110)
    assert ledger[0][3] == f"signin:{a['id']}:2026-12-25"


def test_sync_claim_record_same_day_ok_does_not_double_count():
    """同日再跑一次 ok+gained：signin 流水按 ref 幂等，gained 不翻倍，记录仍一条。"""
    a = _account()
    day = "2026-12-25"
    first = cs.sync_claim_record(a, day, result="ok", gained=10, points_before=100, points_after=110)
    second = cs.sync_claim_record(a, day, result="ok", gained=10, points_before=100, points_after=110)
    assert first["ledger_written"] is True
    assert second["ledger_written"] is False          # ref 已存在，不再写流水
    assert second["gained"] == 10                     # 不因重跑翻倍
    assert len(_ledger(a["id"])) == 1
    assert len(_records(a["id"])) == 1
    assert _records(a["id"])[0] == ("ok", 10, 100, 110)


# ---------------------------------------------------------------- 不降级不变量

def test_sync_claim_record_failed_retry_does_not_downgrade_ok():
    """当天已有 ok 记录时，后来的失败重跑不把它降级、不把 gained 归零。"""
    a = _account()
    day = "2026-12-25"
    cs.sync_claim_record(a, day, result="ok", gained=10, points_before=100, points_after=110)
    out = cs.sync_claim_record(a, day, result="failed", message="网络抖动", code="network")
    assert out["skipped"] == "already_signed"
    assert out["result"] == "ok" and out["gained"] == 10
    rec = _records(a["id"])[0]
    assert rec == ("ok", 10, 100, 110)               # 记录没被失败覆盖
    assert len(_ledger(a["id"])) == 1                # 失败重跑不再写流水


def test_sync_claim_record_already_after_ok_keeps_original_gained():
    """ok 之后再来一条 already：结果保持 ok、gained 保持原值，不归零。"""
    a = _account()
    day = "2026-12-25"
    cs.sync_claim_record(a, day, result="ok", gained=20, points_before=50, points_after=70)
    out = cs.sync_claim_record(a, day, result="already", gained=0)
    assert out["skipped"] == "already_recorded"
    assert out["result"] == "ok" and out["gained"] == 20
    assert _records(a["id"])[0] == ("ok", 20, 50, 70)
    assert len(_ledger(a["id"])) == 1


# ---------------------------------------------------------------- 余额一致性

def test_sync_claim_record_signin_ledger_balance_after_matches_reported_points():
    """写 signin 流水时，流水链末尾的 balance_after 等于平台上报的 points_after。"""
    a = _account()
    day = "2026-12-25"
    cs.sync_claim_record(a, day, result="ok", gained=15, points_before=80, points_after=95)
    ledger = _ledger(a["id"])
    assert ledger[-1][2] == 95                        # balance_after == points_after
    assert ledger[-1][0] == 15                        # change == gained
    assert ledger[-1][1] == "signin"


def test_sync_claim_record_already_path_does_not_write_bogus_adjust():
    """already 路径（gained=0、当天已有 ok）不写调整流水，不破坏已有流水链。"""
    a = _account()
    day = "2026-12-25"
    cs.sync_claim_record(a, day, result="ok", gained=15, points_before=80, points_after=95)
    before = _ledger(a["id"])
    out = cs.sync_claim_record(a, day, result="already", gained=0, points_before=95, points_after=90)
    assert out["skipped"] == "already_recorded"
    assert _ledger(a["id"]) == before                 # 流水链没被改写


def test_sync_claim_record_never_writes_negative_balance_after():
    """任何路径下 balance_after 不为负：余额不足时不签到、不写负余额。"""
    a = _account()
    day = "2026-12-25"
    out = cs.sync_claim_record(a, day, result="ok", gained=0, points_before=0, points_after=0)
    assert out["result"] == "already"                 # gained<=0 的 ok 归为 already
    for _, _, balance_after, _ in _ledger(a["id"]):
        assert balance_after >= 0


# ---------------------------------------------------------------- 并发不重复记账

def test_run_checkin_concurrent_same_day_single_record_and_ledger():
    """经 run_checkin（持账号锁）并发签到：当天只一条记录、一条 signin 流水。"""
    cred = json.dumps({"mock": True, "points": 100, "signin_points": 20})
    aid = db.insert("accounts", {"platform": "mock", "alias": "并发号", "status": "active",
                                 "credential_ref": security.encrypt(cred), "created_at": db.now()})

    def worker():
        cs.run_checkin(aid)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(_records(aid)) == 1
    rec = _records(aid)[0]
    assert rec[0] in ("ok", "already")
    ledger = _ledger(aid)
    assert len(ledger) == 1
    assert ledger[0][1] == "signin"
    assert ledger[0][2] >= 0
