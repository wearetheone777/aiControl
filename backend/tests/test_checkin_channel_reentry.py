"""签到/巡视频道并发与重入查证（批次六条目 4）。

查证对象：同一账号被两个入口同时触发（run_checkin / run_account / runner 动作）时，
是否可能重复领取、重复记账。

证据链（代码行号基于 dev HEAD f46dad4）：
  · checkin_service.py:191  run_checkin 全程持 account_lock(account_id)
  · xhx_tasks.py:185        run_account 全程持同一把 account_lock(account_id)
  · runner.py:190           动作执行（含 checkin/reconcile）持同一把 account_lock
  · locks.py:15             account_lock 返回按账号唯一的 threading.RLock（可重入）
即：同一账号被两个入口同时触发时，串行化由进程内按账号唯一的 RLock 兜住；
条目 1 修复后 sync_claim_record 自带同一把锁，生产路径 run_account 持锁内再调
sync_claim_record 属于重入，必须不死锁。本测试固化这两条结论：
  1. 跨模块取同一账号的锁是同一把 RLock（串行化共享）；
  2. 持锁内重入调 sync_claim_record 不死锁、不重复记账（重入安全）；
  3. 两个入口并发触发（各持锁调 sync_claim_record）不重复记账。
全部本地落临时库，不打真实接口、不拉客户端。
"""
import json
import os
import threading

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from app import db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.services import checkin_service as cs  # noqa: E402
from app.services.locks import account_lock  # noqa: E402


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _account(platform="xiaohuanxiong"):
    aid = db.insert("accounts", {
        "platform": platform, "alias": "重入号", "status": "active",
        "credential_ref": security.encrypt(json.dumps({"cookie": "x"})), "created_at": db.now()})
    return db.one("SELECT * FROM accounts WHERE id = ?", (aid,))


def test_account_lock_is_shared_rlock_across_entries():
    """checkin_service 与 xhx_tasks 取同一账号的锁是同一把 RLock：两入口串行化共享。"""
    a = _account()
    lock_a = account_lock(a["id"])
    lock_b = account_lock(a["id"])
    assert lock_a is lock_b, "同一账号的 account_lock 必须是同一把锁"
    assert isinstance(lock_a, type(threading.RLock())), "必须是可重入锁"


def test_sync_claim_record_reentrant_under_held_account_lock():
    """生产路径 run_account 持 account_lock 内调 sync_claim_record：
    sync_claim_record 自带同一把锁，属重入，必须不死锁且正常落库、不重复记账。"""
    a = _account()
    day = "2026-12-25"
    with account_lock(a["id"]):
        out = cs.sync_claim_record(a, day, result="ok", gained=10,
                                   points_before=100, points_after=110)
    assert out["result"] == "ok" and out["ledger_written"] is True
    assert len(db.all("SELECT id FROM checkin_records WHERE account_id = ?", (a["id"],))) == 1
    assert len(db.all("SELECT id FROM point_ledgers WHERE account_id = ?", (a["id"],))) == 1


def test_two_entry_concurrent_trigger_no_double_accounting():
    """两个入口并发触发（各持锁调 sync_claim_record）：不重复记账、记录与流水各一条。"""
    a = _account()
    day = "2026-12-25"
    barrier = threading.Barrier(4)
    errors: list[BaseException] = []
    lock = threading.Lock()

    def entry(tag):
        try:
            barrier.wait(timeout=10)
            with account_lock(a["id"]):        # 模拟入口持锁（run_checkin / run_account 同款）
                cs.sync_claim_record(a, day, result="ok", gained=10,
                                     points_before=100, points_after=110)
        except BaseException as e:  # noqa: BLE001
            with lock:
                errors.append((tag, e))

    threads = [threading.Thread(target=entry, args=(i,), daemon=True) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert errors == [], f"入口并发触发出现异常：{errors!r}"
    assert len(db.all("SELECT id FROM checkin_records WHERE account_id = ?", (a["id"],))) == 1
    ledger = db.all("SELECT * FROM point_ledgers WHERE account_id = ? ORDER BY id", (a["id"],))
    assert len(ledger) == 1 and ledger[0]["change"] == 10 and ledger[0]["balance_after"] == 110
