"""到账额度与平台读数一致的端到端护栏（批次六条目 3）。

以 sync_claim_record 为入口，锁死四处余额口径互不漂移（F149/F167 验收口径固化）：
  1. checkin_records.points_after
  2. point_ledgers 当日 signin 流水链末尾 balance_after
  3. 当日 balance_snapshots.balance
  4. 最新 balance_samples.balance
四者必须相等，且等于传入的平台读数 points_after。
任何一处口径被改坏，本测试即红。全部本地落临时库，不打真实接口。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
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
        "platform": platform, "alias": "口径号", "status": "active",
        "credential_ref": security.encrypt(json.dumps({"cookie": "x"})), "created_at": db.now()})
    return db.one("SELECT * FROM accounts WHERE id = ?", (aid,))


def test_sync_claim_record_four_balance_readings_equal_platform_points():
    """平台读数 95：签到记录 / 流水末尾 / 当日快照 / 最新采样四处必须同为 95。"""
    a = _account()
    day = config.today().isoformat()
    platform_reading = 95
    out = cs.sync_claim_record(a, day, result="ok", gained=15,
                               points_before=80, points_after=platform_reading)
    assert out["result"] == "ok" and out["points_after"] == platform_reading

    record = db.one("SELECT points_after FROM checkin_records "
                    "WHERE account_id = ? AND checkin_date = ?", (a["id"], day))
    assert record is not None, "应写入当日签到记录"
    record_after = int(record["points_after"])

    ledger = db.one("SELECT balance_after FROM point_ledgers WHERE account_id = ? "
                    "ORDER BY id DESC LIMIT 1", (a["id"],))
    assert ledger is not None, "应写入 signin 流水"
    ledger_after = int(ledger["balance_after"])

    snap = db.one("SELECT balance FROM balance_snapshots "
                  "WHERE account_id = ? AND day = ? ORDER BY id DESC LIMIT 1", (a["id"], day))
    assert snap is not None, "应写入当日余额快照"
    snap_after = int(snap["balance"])

    sample = db.one("SELECT balance FROM balance_samples WHERE account_id = ? "
                    "ORDER BY id DESC LIMIT 1", (a["id"],))
    assert sample is not None, "应写入余额采样"
    sample_after = int(sample["balance"])

    assert record_after == ledger_after == snap_after == sample_after == platform_reading, (
        f"四处余额口径漂移：record={record_after} ledger={ledger_after} "
        f"snapshot={snap_after} sample={sample_after}，平台读数={platform_reading}")


def test_sync_claim_record_already_path_keeps_four_readings_consistent():
    """already 幂等路径（gained=0）同样锁死四处口径：与既有记录读数一致，不产生漂移。"""
    a = _account()
    day = config.today().isoformat()
    first = cs.sync_claim_record(a, day, result="ok", gained=20,
                                 points_before=50, points_after=70)
    assert first["points_after"] == 70
    second = cs.sync_claim_record(a, day, result="already", gained=0,
                                  points_before=70, points_after=70)
    assert second["skipped"] == "already_recorded" and second["ledger_written"] is False

    record_after = int(db.one("SELECT points_after FROM checkin_records "
                              "WHERE account_id = ? AND checkin_date = ?", (a["id"], day))["points_after"])
    ledger_after = int(db.one("SELECT balance_after FROM point_ledgers WHERE account_id = ? "
                              "ORDER BY id DESC LIMIT 1", (a["id"],))["balance_after"])
    snap_after = int(db.one("SELECT balance FROM balance_snapshots "
                            "WHERE account_id = ? AND day = ? ORDER BY id DESC LIMIT 1",
                            (a["id"], day))["balance"])
    sample_after = int(db.one("SELECT balance FROM balance_samples WHERE account_id = ? "
                              "ORDER BY id DESC LIMIT 1", (a["id"],))["balance"])
    assert record_after == ledger_after == snap_after == sample_after == 70
