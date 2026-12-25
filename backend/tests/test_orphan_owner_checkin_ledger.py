"""签到链路无主行收口（条目 1–4）：写路径归属逐条锁死。

定性（探针实测，详见 docs/superpowers/specs/2026-12-25-orphan-owner-checkin-qwen-design.md §2）：

  · checkin_service.py:40 _LEDGER_SQL 的两个使用点 run_checkin(340/345/348) 与
    sync_claim_record(641/645) 都已由各自调用方的 account_write_scope 覆盖 → 本文件只把现状锁死，
    防止后来者摘掉调用方的作用域而无人发现；
  · checkin_service.py:469 register_expiry 的调用方中有 credit_service.py:873 —— 它在
    ThreadPoolExecutor 里 db.tx() 且没有 owner 作用域 → 修前落 owner_id=0。本批把作用域下沉进
    函数本体（那两个调用方属禁改模块，不能靠调用方补）；
  · checkin_service.py:786/789 run_lottery 由 runner.py:295（调度线程）与 api/lottery.py:122
    （管理员代操作，owner=None + write_owner=管理员）触发 → 修前分别落 0 / 落管理员，
    账号属主看不到自己的抽奖记录与流水。

口径：写出的行归属「账号属主」，即逐账号 db.owner_scope(account_owner, write_owner=account_owner)；
取不到归属时沿用当前作用域，不切 None。single 模式行为不变（owner_id 仍为 0）。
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
from app.db import init_db, reset_data
from app.services import channel_service
from app.services import checkin_service as cs

ADMIN = 1
USER = 2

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
    """建用户并把 owner_id 设成自己的 id（与 auth.create_user 一致）。"""
    db.execute("INSERT INTO users (username, password_hash, salt, role, owner_id, disabled, created_at) "
               "VALUES (?, ?, ?, ?, 0, 0, ?)", (username, "x", "y", role, db.now()))
    user_id = int(db.scalar("SELECT id FROM users WHERE username = ?", (username,)))
    db.execute("UPDATE users SET owner_id = ? WHERE id = ?", (user_id, user_id))
    return user_id


def _account(platform="trae", owner=USER, cred=None):
    with db.owner_scope(owner, write_owner=owner):
        return db.insert("accounts", {
            "platform": platform, "alias": f"{platform}-{owner}", "status": "active",
            "credential_ref": security.encrypt(json.dumps(demo(cred or TRA))), "created_at": db.now()})


def _owners(table, where="1 = 1", params=()):
    with db.owner_scope(None):
        return [int(r["owner_id"]) for r in db.all(f"SELECT owner_id FROM {table} WHERE {where} ORDER BY id", params)]


def _in_thread(fn):
    """在「没有 owner 作用域的新线程」里执行：等同调度器 / 线程池工作线程的上下文。"""
    box = {}

    def run():
        try:
            box["result"] = fn()
        except BaseException as exc:                    # noqa: BLE001 - 测试要如实看到异常
            box["error"] = f"{type(exc).__name__}: {exc}"

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    assert "error" not in box, box["error"]
    return box["result"]


def _seed_ledger(account_id: int, points: int, owner: int) -> None:
    """种一条余额流水（last_known_points 读它当抽奖前余额）。"""
    with db.owner_scope(owner, write_owner=owner):
        db.insert("point_ledgers", {"account_id": account_id, "ts": db.now(), "change": points,
                                    "balance_after": points, "reason": "signin", "ref_id": "seed", "note": ""})


def _lottery(cost_points: int = 10):
    lottery_id = db.insert("lotteries", {
        "platform": "doubao", "name": "回归抽奖", "cost_points": cost_points, "enabled": 1,
        "prizes": json.dumps([{"name": "谢谢参与", "weight": 100}]), "created_at": db.now()})
    with db.owner_scope(None):
        return db.one("SELECT * FROM lotteries WHERE id = ?", (lottery_id,))


def _trae_adapter(monkeypatch):
    fake = Fake({STATUS: [(200, UNCHECKED), (200, UNCHECKED), (200, CHECKED)],
                 CLAIM: [(200, {"code": 0, "data": {"points": 200}})],
                 ENTITLE: [(200, balance(1000)), (200, balance(1000)), (200, balance(1200))]})
    monkeypatch.setattr(channel_service, "get_adapter",
                        lambda platform, credential, dry_run: get_adapter(platform, credential, dry_run,
                                                                         transport=fake))
    return fake


# ---------------------------------------------------------------- 条目 1：run_checkin 的流水
def test_run_checkin_in_scheduler_thread_keeps_account_owner(monkeypatch):
    """签到记录与 signin 流水跟账号属主：run_checkin 自己的 account_write_scope 已覆盖。"""
    _user("admin")
    _user("bob", "user")
    _trae_adapter(monkeypatch)
    account_id = _account("trae", owner=USER)

    out = _in_thread(lambda: cs.run_checkin(account_id))

    assert out["result"] == "ok", out
    assert out["gained_points"] == 200
    assert _owners("checkin_records") == [USER]
    assert _owners("point_ledgers") == [USER]


# ---------------------------------------------------------------- 条目 2：sync_claim_record 的记录 + 流水
def test_sync_claim_record_in_scheduler_thread_keeps_account_owner():
    """checkin_service.py:633 原生 INSERT INTO checkin_records 与 641 的 signin 流水跟账号属主。"""
    _user("admin")
    _user("bob", "user")
    account_id = _account("qwenwork", owner=USER, cred={"token": "t"})
    account = cs.get_account(account_id)

    out = _in_thread(lambda: cs.sync_claim_record(account, "2026-12-25", result="ok", gained=50,
                                                 points_before=100, points_after=150))

    assert out["record_id"]
    assert _owners("checkin_records", "id = ?", (out["record_id"],)) == [USER]
    assert _owners("point_ledgers") == [USER]


# ---------------------------------------------------------------- 条目 3：register_expiry 的到期条目
def test_register_expiry_in_bare_thread_writes_to_account_owner():
    """修前：point_expiries 落 owner_id=0（credit_service 的线程池调用即此形状）。"""
    _user("admin")
    _user("bob", "user")
    account_id = _account("qwenwork", owner=USER, cred={"token": "t"})
    expire_at = (date.today() + timedelta(days=9)).isoformat()

    def go():
        with db.tx() as c:
            cs.register_expiry(c, account_id, {"expire_at": expire_at, "expire_points": 42})

    _in_thread(go)

    assert _owners("point_expiries") == [USER]


def test_register_expiry_under_admin_scope_writes_to_account_owner():
    """管理员代操作（owner=None + write_owner=管理员）也不能把到期条目记到自己名下。"""
    _user("admin")
    _user("bob", "user")
    account_id = _account("qwenwork", owner=USER, cred={"token": "t"})
    expire_at = (date.today() + timedelta(days=7)).isoformat()

    with db.owner_scope(None, write_owner=ADMIN):
        with db.tx() as c:
            cs.register_expiry(c, account_id, {"expire_at": expire_at, "expire_points": 30})

    assert _owners("point_expiries") == [USER]


# ---------------------------------------------------------------- 条目 4：run_lottery 的流水 + 中奖记录
def test_run_lottery_in_scheduler_thread_writes_to_account_owner():
    """修前：调度线程触发时 point_ledgers 与 lottery_records 都落 owner_id=0。"""
    _user("admin")
    _user("bob", "user")
    account_id = _account("doubao", owner=USER, cred={"mock": True, "points": 100})
    _seed_ledger(account_id, 100, USER)
    lottery = _lottery()

    out = _in_thread(lambda: cs.run_lottery(account_id, lottery))

    assert out["ok"] is True, out
    assert _owners("lottery_records") == [USER]
    assert _owners("point_ledgers") == [USER, USER]        # 种的余额流水 + 抽奖流水


def test_run_lottery_under_admin_scope_writes_to_account_owner():
    """修前：管理员代操作抽奖，记录与流水记在管理员名下（账号属主看不到）。"""
    _user("admin")
    _user("bob", "user")
    account_id = _account("doubao", owner=USER, cred={"mock": True, "points": 100})
    _seed_ledger(account_id, 100, USER)
    lottery = _lottery()

    with db.owner_scope(None, write_owner=ADMIN):
        out = cs.run_lottery(account_id, lottery)

    assert out["ok"] is True, out
    assert _owners("lottery_records") == [USER]
    assert _owners("point_ledgers") == [USER, USER]
    assert ADMIN not in _owners("lottery_records")


# ---------------------------------------------------------------- single 模式零回归
def test_single_mode_register_expiry_and_lottery_keep_owner_zero(monkeypatch):
    """single 模式没有隔离：两处写入的 owner_id 必须仍是 0，与改动前完全一致。"""
    monkeypatch.setattr(config, "AUTH_MODE", "single")
    account_id = _account("doubao", owner=0, cred={"mock": True, "points": 100})
    _seed_ledger(account_id, 100, 0)
    lottery = _lottery()
    expire_at = (date.today() + timedelta(days=4)).isoformat()

    with db.tx() as c:
        cs.register_expiry(c, account_id, {"expire_at": expire_at, "expire_points": 20})
    out = cs.run_lottery(account_id, lottery)

    assert out["ok"] is True, out
    assert _owners("point_expiries") == [0]
    assert _owners("lottery_records") == [0]
    assert _owners("point_ledgers") == [0, 0]
