"""sync_claim_record 并发安全回归：多线程同时落库同一账号同一天，
不抛 IntegrityError、不重复记账（批次六条目 1）。

缺陷背景：sync_claim_record 原先在事务外读 existing，再进 db.tx() 写入；
两个线程同时对同一 (account_id, checkin_date) 调用时，都读到 existing=None，
先后 INSERT 撞 UNIQUE(account_id, checkin_date) 抛 IntegrityError。
生产路径 xhx_tasks.run_account 持 account_lock 串行化所以正常流程不可达，
但函数作为公共落库入口必须自带防护。修复后：读 existing → 判定 → 写 整段
在 per-account 锁内完成（RLock，与生产路径同一把锁，可重入）。

复现手法：测试给 db.tx() 入口注入短暂延迟，把「事务外读 existing → 事务内写」
的竞态窗口拉宽，使并发线程必然同时读到 None；修复后锁在读之前生效，
延迟不再产生交叉，测试稳定为绿。线程用守护线程，避免异常收尾拖住进程。
全部本地落临时库，不打真实接口。
"""
import json
import os
import threading
import time
from contextlib import contextmanager

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from app import db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.services import checkin_service as cs  # noqa: E402

_ORIG_TX = db.tx  # 先存原始事务，避免包装后递归调用自身


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _account(platform="xiaohuanxiong"):
    aid = db.insert("accounts", {
        "platform": platform, "alias": "并发号", "status": "active",
        "credential_ref": security.encrypt(json.dumps({"cookie": "x"})), "created_at": db.now()})
    return db.one("SELECT * FROM accounts WHERE id = ?", (aid,))


@contextmanager
def _delayed_tx(delay=0.3):
    """给 db.tx() 入口加延迟，放大 check-then-act 竞态窗口（仅测试用）。"""
    time.sleep(delay)
    with _ORIG_TX() as c:
        yield c


def test_sync_claim_record_concurrent_calls_no_integrity_error_and_single_accounting(monkeypatch):
    """8 线程经屏障同时对同一账号同一天调 sync_claim_record：不抛 IntegrityError，
    checkin_records 只一条、signin 流水只一条、gained 不翻倍。"""
    monkeypatch.setattr(cs.db, "tx", _delayed_tx)
    a = _account()
    day = "2026-12-25"
    barrier = threading.Barrier(8)
    errors: list[BaseException] = []
    results: list[dict] = []
    lock = threading.Lock()

    def worker():
        try:
            barrier.wait(timeout=10)
            out = cs.sync_claim_record(a, day, result="ok", gained=10,
                                       points_before=100, points_after=110)
            with lock:
                results.append(out)
        except BaseException as e:  # noqa: BLE001 - 收集线程内任何异常
            with lock:
                errors.append(e)

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    integrity = [e for e in errors if type(e).__name__ == "IntegrityError"]
    assert integrity == [], f"并发调用抛 IntegrityError：{integrity!r}"
    assert errors == [], f"并发调用出现其他异常：{errors!r}"

    records = db.all("SELECT * FROM checkin_records WHERE account_id = ? ORDER BY id", (a["id"],))
    assert len(records) == 1, f"应只一条签到记录，实际 {len(records)} 条"
    assert records[0]["result"] == "ok" and records[0]["gained_points"] == 10

    ledger = db.all("SELECT * FROM point_ledgers WHERE account_id = ? ORDER BY id", (a["id"],))
    signin = [r for r in ledger if r["reason"] == "signin"]
    assert len(signin) == 1, f"应只一条 signin 流水，实际 {len(signin)} 条"
    assert signin[0]["change"] == 10 and signin[0]["balance_after"] == 110
    assert len(ledger) == 1, "不应出现 adjust 校准流水（余额本来就一致）"

    ok = [r for r in results if r.get("result") == "ok"]
    assert len(ok) == 8, f"8 次调用都应正常返回 ok，实际 {len(ok)} 次"
    assert all(r["gained"] == 10 for r in ok), "gained 不得因并发翻倍"
