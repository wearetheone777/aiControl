"""条目 2/3：积分路径（credit_service）的归属绑定回归。

实测（见 docs/superpowers/specs/2026-12-25-orphan-owner-core-design.md）：snapshot 的两张表
（balance_snapshots / balance_samples）与 sync_package_expiries（point_expiries）在 c23fdc5 上
已经由 _account_scope 绑到账号属主，这里锁住不让它退化；apply_expiry_rules 里的 db.insert
原本在无作用域线程里落 0，本批修好；_account_scope 取不到归属时必须沿用当前作用域。
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db
from app.db import OWNED_TABLES, init_db, reset_data
from app.adapters import registry

EXEMPT = {"settings", "custom_platforms"}          # owner 0 是合法全局归属


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    yield
    reset_data()


def _user(username: str = "admin", role: str = "admin") -> int:
    db.execute("INSERT INTO users (username, password_hash, salt, role, owner_id, disabled, created_at) "
               "VALUES (?, ?, ?, ?, 0, 0, ?)", (username, "x", "y", role, db.now()))
    user_id = int(db.scalar("SELECT id FROM users WHERE username = ?", (username,)))
    db.execute("UPDATE users SET owner_id = ? WHERE id = ?", (user_id, user_id))
    return user_id


def _account(owner: int, alias: str = "账号") -> int:
    account_id = db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                       "credential_ref": "[]", "created_at": db.now()})
    db.update("accounts", account_id, {"owner_id": owner})
    return account_id


def _platform_with_expiry_rule() -> str:
    for platform, meta in registry.all_platforms().items():
        if isinstance(meta.get("validity"), dict):
            return platform
    raise AssertionError("registry 里没有登记积分时效规则的平台")


def _orphans() -> dict:
    """只列真的有无主行的表（0 行不进来，断言更直观）。"""
    out = {table: int(db.scalar(f"SELECT COUNT(*) FROM {table} WHERE owner_id = 0"))
           for table in sorted(OWNED_TABLES) if table not in EXEMPT}
    return {table: count for table, count in out.items() if count}


def _orphan_total() -> int:
    return sum(_orphans().values())


from app.services import credit_service as credits


def test_snapshot_rows_belong_to_account_owner():
    owner = _user()
    account_id = _account(owner, "快照账号")
    assert db.current_owner() is None                  # 模拟调度线程：没有请求作用域
    assert credits.snapshot(account_id, 321) is True
    for table in ("balance_snapshots", "balance_samples"):
        row = db.one(f"SELECT owner_id, balance FROM {table} WHERE account_id = ?", (account_id,))
        assert row is not None, table
        assert int(row["owner_id"]) == owner, table
        assert int(row["balance"]) == 321, table
    assert _orphans() == {}


def test_package_expiries_belong_to_account_owner():
    owner = _user()
    account_id = _account(owner, "逐包账号")
    res = credits.sync_package_expiries(account_id, [
        {"deal_name": "D1", "remain": 50, "end_time": "2027-01-02 03:04:05", "source": "活动奖励"}])
    assert res["inserted"] == 1
    row = db.one("SELECT owner_id, points, label FROM point_expiries WHERE account_id = ?", (account_id,))
    assert int(row["owner_id"]) == owner and int(row["points"]) == 50
    assert _orphans() == {}


def test_apply_expiry_rules_attributes_estimates_to_account_owner():
    """估算到期条目：无作用域线程（调度 / 待办前置）里也要归账号属主，不能落 0。"""
    owner = _user()
    account_id = _account(owner, "估算账号")
    # 用一条真实进账流水驱动规则估算；流水本身显式带 owner，避免测试自己制造无主行
    db.insert("point_ledgers", {"account_id": account_id, "owner_id": owner, "ts": config.today().isoformat(),
                                "change": 30, "balance_after": 30, "reason": "checkin",
                                "ref_id": f"test:{account_id}", "note": ""})
    assert db.current_owner() is None
    out = credits.apply_expiry_rules()
    assert out["estimated"], "这个平台应有 rule 估算条目"
    rows = db.all("SELECT owner_id FROM point_expiries WHERE account_id = ? AND source = 'rule'", (account_id,))
    assert rows and {int(row["owner_id"]) for row in rows} == {owner}
    assert _orphans() == {}


def test_account_scope_keeps_ambient_scope_when_account_is_missing():
    """取不到归属（账号行不存在）时沿用当前作用域，不切成 None / 0。"""
    _user()
    with db.owner_scope(7, write_owner=7):
        with credits._account_scope(999999):
            assert db.current_owner() == 7
            assert db.current_write_owner() == 7
