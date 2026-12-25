"""千问链路无主行收口（条目 5）+ 本批综合守门。

条目 5 定性（探针 E/E2）：qwen_tasks.py:40 的 _LEDGER_SQL 只在 _write_ledger 里使用，那里已经用
cs.account_write_scope 逐账号绑定作用域；save_record 走 db.insert，同样在作用域内。实测调度线程调用
（无 owner 作用域）也不产生 owner_id=0 的行。因此本批**不改这两处实现**，只把现状锁死，并在最后一条
做综合守门：multi 下跑一遍「签到 + 抽奖 + 到期登记 + 千问任务」，OWNED_TABLES 里一条无主行都不许有。

守门口径与 test_legacy_ownership_no_new_orphans.py 完全一致（owner_id=0 计数，豁免 settings /
custom_platforms），不削弱既有断言，只是把本批修过的写路径纳入覆盖。
"""
import json
import os
import threading
from datetime import date, timedelta
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest
from helpers import Fake, demo

from app import config, db, security
from app.adapters.factory import get_adapter
from app.db import OWNED_TABLES, init_db, reset_data
from app.services import channel_service
from app.services import checkin_service as cs
from app.services import qwen_tasks as qt

ADMIN = 1
USER = 2
DAY = "2026-12-25"
EXEMPT = {"settings", "custom_platforms"}          # owner 0 是合法全局归属（与既有守门测试同口径）

STATUS = ("POST", "/trae/api/v2/ug/checkin_credits/status")
CLAIM = ("POST", "/trae/api/v2/ug/checkin_credits/claim")
ENTITLE = ("POST", "/trae/api/v2/pay/user_current_entitlement_list")
TRA = {"token": "t1", "device_id": "1234567890123456"}
UNCHECKED = {"code": 0, "checked_in": False, "credits": 200, "enable": True}
CHECKED = {"code": 0, "checked_in": True, "enable": True}


def balance(points):
    return {"code": 0, "data": {"usage_summary": {"total_amount": points, "consumed_amount": 0}}}


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    yield
    reset_data()


def _user(username: str, role: str = "admin") -> int:
    db.execute("INSERT INTO users (username, password_hash, salt, role, owner_id, disabled, created_at) "
               "VALUES (?, ?, ?, ?, 0, 0, ?)", (username, "x", "y", role, db.now()))
    user_id = int(db.scalar("SELECT id FROM users WHERE username = ?", (username,)))
    db.execute("UPDATE users SET owner_id = ? WHERE id = ?", (user_id, user_id))
    return user_id


def _account(platform="qwenwork", owner=USER, cred=None):
    with db.owner_scope(owner, write_owner=owner):
        return db.insert("accounts", {
            "platform": platform, "alias": f"{platform}-{owner}", "status": "active",
            "credential_ref": security.encrypt(json.dumps(demo(cred or {"token": "t"}))), "created_at": db.now()})


def _owners(table, where="1 = 1", params=()):
    with db.owner_scope(None):
        return [int(r["owner_id"]) for r in db.all(f"SELECT owner_id FROM {table} WHERE {where} ORDER BY id", params)]


def _in_thread(fn):
    """在「没有 owner 作用域的新线程」里执行：等同调度器 / 线程池工作线程的上下文。"""
    box = {}

    def run():
        try:
            box["result"] = fn()
        except BaseException as exc:                    # noqa: BLE001
            box["error"] = f"{type(exc).__name__}: {exc}"

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    assert "error" not in box, box["error"]
    return box["result"]


def _orphan_total() -> int:
    return sum(int(db.scalar(f"SELECT COUNT(*) FROM {table} WHERE owner_id = 0"))
               for table in OWNED_TABLES if table not in EXEMPT)


def _orphans_by_table() -> dict:
    return {table: int(db.scalar(f"SELECT COUNT(*) FROM {table} WHERE owner_id = 0"))
            for table in sorted(OWNED_TABLES) if table not in EXEMPT}


# ---------------------------------------------------------------- 条目 5：千问任务的两条写路径
def test_qwen_write_ledger_in_scheduler_thread_keeps_account_owner():
    """qwen_tasks.py:40 的流水：_write_ledger 自绑作用域，调度线程调用也归账号属主。"""
    _user("admin")
    _user("bob", "user")
    account_id = _account(owner=USER, cred={"token": "t"})

    _in_thread(lambda: qt._write_ledger(account_id, DAY, "task-1", 30, 130))

    assert _owners("point_ledgers") == [USER]


def test_qwen_save_record_in_scheduler_thread_keeps_account_owner():
    """任务中心记录（db.insert）同样归账号属主；二次保存走 UPDATE，不新增行。"""
    _user("admin")
    _user("bob", "user")
    account_id = _account(owner=USER, cred={"token": "t"})

    _in_thread(lambda: qt.save_record(account_id, DAY, "task-1", status="running", reward_points=30))
    _in_thread(lambda: qt.save_record(account_id, DAY, "task-1", status="done", reward_points=30))

    assert _owners("qwen_task_records") == [USER]
    assert int(db.scalar("SELECT COUNT(*) FROM qwen_task_records")) == 1


def test_qwen_write_under_admin_scope_writes_to_account_owner():
    """管理员代操作千问任务：记录与流水跟账号属主，不记到管理员名下。"""
    _user("admin")
    _user("bob", "user")
    account_id = _account(owner=USER, cred={"token": "t"})

    with db.owner_scope(None, write_owner=ADMIN):
        qt.save_record(account_id, DAY, "task-2", status="done", reward_points=30)
        qt._write_ledger(account_id, DAY, "task-2", 30, 100)

    assert _owners("qwen_task_records") == [USER]
    assert _owners("point_ledgers") == [USER]


# ---------------------------------------------------------------- 条目 3：本批综合守门
def test_checkin_and_qwen_cycle_creates_no_orphan_rows(monkeypatch):
    """multi 下跑一遍「签到 + 抽奖 + 到期登记 + 千问任务」，在 OWNED_TABLES 里一条无主行都不许有。

    这条把本批修过的四条写路径（run_checkin / sync_claim_record / register_expiry / run_lottery）
    与千问两条（save_record / _write_ledger）一起跑到守门断言里，全部按调度线程口径（无作用域）触发。
    """
    admin = _user("admin")
    user = _user("bob", "user")
    fake = Fake({STATUS: [(200, UNCHECKED), (200, UNCHECKED), (200, CHECKED)],
                 CLAIM: [(200, {"code": 0, "data": {"points": 200}})],
                 ENTITLE: [(200, balance(1000)), (200, balance(1000)), (200, balance(1200))]})
    monkeypatch.setattr(channel_service, "get_adapter",
                        lambda platform, credential, dry_run: get_adapter(platform, credential, dry_run,
                                                                         transport=fake))

    trae_id = _account("trae", owner=user, cred=TRA)
    doubao_id = _account("doubao", owner=user, cred={"mock": True, "points": 100})
    qwen_id = _account("qwenwork", owner=admin, cred={"token": "t"})
    with db.owner_scope(user, write_owner=user):
        db.insert("point_ledgers", {"account_id": doubao_id, "ts": db.now(), "change": 100,
                                    "balance_after": 100, "reason": "signin", "ref_id": "seed", "note": ""})
    lottery_id = db.insert("lotteries", {
        "platform": "doubao", "name": "守门抽奖", "cost_points": 10, "enabled": 1,
        "prizes": json.dumps([{"name": "谢谢参与", "weight": 100}]), "created_at": db.now()})
    with db.owner_scope(None):
        lottery = db.one("SELECT * FROM lotteries WHERE id = ?", (lottery_id,))
    expire_at = (date.today() + timedelta(days=6)).isoformat()
    account = cs.get_account(trae_id)

    # 全部按「调度线程」口径触发：新线程里没有 owner 作用域
    out = _in_thread(lambda: cs.run_checkin(trae_id))
    assert out["result"] == "ok", out
    _in_thread(lambda: cs.sync_claim_record(cs.get_account(trae_id), DAY, result="ok", gained=20,
                                            points_before=1200, points_after=1220))
    _in_thread(lambda: _expiry_in_tx(qwen_id, expire_at, 25))
    _in_thread(lambda: cs.run_lottery(doubao_id, lottery))
    _in_thread(lambda: qt.save_record(qwen_id, DAY, "task-1", status="done", reward_points=30))
    _in_thread(lambda: qt._write_ledger(qwen_id, DAY, "task-1", 30, 130))
    assert account is not None

    orphans = _orphans_by_table()
    assert _orphan_total() == 0, {k: v for k, v in orphans.items() if v}
    # 归属逐表核对：签到记录 / 流水归各自账号属主，管理员那条千问也归管理员自己
    assert set(_owners("checkin_records")) == {user}
    assert set(_owners("qwen_task_records")) == {admin}
    assert set(_owners("point_expiries")) == {admin}
    assert set(_owners("point_ledgers")) <= {user, admin}
    assert int(db.scalar("SELECT COUNT(*) FROM lottery_records")) == 1


def _expiry_in_tx(account_id: int, expire_at: str, points: int) -> None:
    with db.tx() as c:
        cs.register_expiry(c, account_id, {"expire_at": expire_at, "expire_points": points})
