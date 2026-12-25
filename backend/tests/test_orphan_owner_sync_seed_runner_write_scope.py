"""条目 2：客户端同步（bind_account）、种子（seed）、runner 流水三条路径的归属绑定。

实测（同上设计稿）：这三处在 c23fdc5 上、multi + 无作用域线程里分别落 1 / 2 / 4 条
owner_id=0 的行；本批改成逐账号（或出厂管理员）归属。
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
from app.services import runner
from app.switcher import sync as swsync


def test_bind_account_profile_row_belongs_to_account_owner():
    owner = _user()
    account_id = _account(owner, "切号账号")
    assert db.current_owner() is None                  # 自动切号线程：没有请求作用域
    swsync.bind_account(account_id, "trae_cn", "uid-1")
    row = db.one("SELECT owner_id, uid FROM account_profiles WHERE account_id = ?", (account_id,))
    assert row is not None and row["uid"] == "uid-1"
    assert int(row["owner_id"]) == owner
    assert _orphans() == {}


def test_seed_default_tasks_belong_to_first_admin():
    admin = _user("admin")
    _user("bob", "user")
    seed.seed()
    rows = db.all("SELECT owner_id, name FROM tasks ORDER BY id")
    assert len(rows) == 2, [row["name"] for row in rows]
    assert {int(row["owner_id"]) for row in rows} == {admin}
    assert _orphans() == {}


def test_seed_skips_owned_rows_when_no_admin_exists():
    """multi 下还没有管理员：出厂账号 / 任务谁都归不了，宁可不写，也不落 0。"""
    seed.seed()
    assert int(db.scalar("SELECT COUNT(*) FROM tasks")) == 0
    assert int(db.scalar("SELECT COUNT(*) FROM accounts")) == 0
    assert _orphans() == {}
    # 全局配置（lotteries 不在 OWNED_TABLES）照写，所有人一致
    assert int(db.scalar("SELECT COUNT(*) FROM lotteries")) == 1


def test_runner_save_ledger_and_action_record_belong_to_account_owner():
    owner = _user()
    account_id = _account(owner, "任务账号")
    platform = _platform_with_expiry_rule()
    db.execute("UPDATE accounts SET platform = ? WHERE id = ?", (platform, account_id))
    account = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    assert db.current_owner() is None                  # 调度线程
    runner._save(account, None, config.today().isoformat(), "checkin", "", "签到",
                 AdapterResult(result="ok", gained_points=10, points_after=110), 1)
    ledgers = db.all("SELECT owner_id FROM point_ledgers WHERE account_id = ?", (account_id,))
    assert ledgers and {int(row["owner_id"]) for row in ledgers} == {owner}
    record = db.one("SELECT owner_id FROM action_records WHERE account_id = ?", (account_id,))
    assert int(record["owner_id"]) == owner
    assert _orphans() == {}
