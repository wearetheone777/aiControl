"""条目 3：初始化 + 积分同步 + 客户端同步 + runner 一条链路的守门断言。

口径与 tests/test_legacy_ownership_no_new_orphans.py 一致：orphan_total() 统计 OWNED_TABLES 里
owner_id = 0 的行，扣掉 settings / custom_platforms 两类合法全局行（lotteries 已不在范围里）。
本文件把上一批没覆盖的本批路径全部串起来跑一遍。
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


from app import seed
from app.adapters.base import AdapterResult
from app.services import credit_service as credits
from app.services import runner
from app.switcher import sync as swsync


def _packages(prefix: str) -> list:
    return [{"deal_name": f"{prefix}-D1", "remain": 40, "end_time": "2027-02-03 04:05:06", "source": "活动奖励"}]


def test_full_cycle_leaves_no_orphan_rows():
    admin = _user("admin")
    bob = _user("bob", "user")
    seed.seed()                                        # 初始化：出厂任务归管理员
    a1 = _account(admin, "管理员账号")
    a2 = _account(bob, "Bob 账号")
    platform = _platform_with_expiry_rule()
    db.execute("UPDATE accounts SET platform = ? WHERE id IN (?, ?)", (platform, a1, a2))

    # 积分同步：余额快照 + 逐包到期 + 规则估算
    assert credits.snapshot(a1, 100) and credits.snapshot(a2, 200)
    assert credits.sync_package_expiries(a1, _packages("A"))["inserted"] == 1
    assert credits.sync_package_expiries(a2, _packages("B"))["inserted"] == 1
    credits.apply_expiry_rules()

    # 客户端同步：切号建档
    swsync.bind_account(a1, "trae_cn", "uid-a1")
    swsync.bind_account(a2, "trae_cn", "uid-a2")

    # runner：任务调度口径的动作落库
    for account_id in (a1, a2):
        account = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
        runner._save(account, None, config.today().isoformat(), "checkin", "", "签到",
                     AdapterResult(result="ok", gained_points=5, points_after=105), 1)

    assert _orphans() == {}
    assert _orphan_total() == 0
    # 归属正确：每个账号的子表行都属于它自己的 owner
    assert {int(row["owner_id"]) for row in db.all("SELECT owner_id FROM account_profiles")} == {admin, bob}
    assert {int(row["owner_id"]) for row in db.all("SELECT owner_id FROM balance_snapshots")} == {admin, bob}
    assert {int(row["owner_id"]) for row in db.all("SELECT owner_id FROM tasks")} == {admin}
