"""条目 3：multi 下「不再产生新的无主行」的综合回归。

断言口径：orphan_total() = OWNED_TABLES 里 owner_id = 0 的行数总和，扣除两类合法全局行：
  - settings：设备 / 网关共享配置（_GLOBAL_SETTING_KEYS、gateway/config.py、host / growth_policy 都写 0）；
  - custom_platforms：全局自定义平台（owner 0 = 所有人可见）。
lotteries 已不在 OWNED_TABLES（全局抽奖活动配置）。

只读扫出的「仍会产生无主行」的路径（原生 INSERT INTO <owned 表> 且列清单没有 owner_id，
归属全靠 db_scope.rewrite，调度线程无作用域写入就落 0）：
  1  seed.py:129 accounts                        2  seed.py:138 tasks
  3  switcher/sync.py:418 account_profiles       4  credit_service.py:67 balance_snapshots
  5  credit_service.py:88 balance_samples        6  credit_service.py:720 point_expiries
  7  checkin_service.py:40 point_ledgers         8  checkin_service.py:469 point_expiries
  9  checkin_service.py:633 checkin_records     10  checkin_service.py:789 lottery_records
 11  qwen_tasks.py:40 point_ledgers             12  runner.py:63 point_ledgers
 13  notifier.py:179 notifications（cb5e334 已改为按账号 / 用户派生 owner，实测不产生 0）
第 1–12 条属于本批禁改模块，留给后续批次；本文件只把「本批修过的路径」纳入硬断言：
迁移回填（db.migrate）→ 管理员作用域下新建 Key（gateway.keys.generate）→ 巡视全链路（patrol）。
"""
import json
import os
from datetime import timedelta
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db, security
from app.adapters.base import AdapterResult
from app.db import OWNED_TABLES, init_db, reset_data
from app.gateway import keys as gkeys
from app.services import credential_service as cds

EXEMPT = {"settings", "custom_platforms"}          # owner 0 是合法全局归属


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    yield
    reset_data()


def _user(username: str, role: str = "admin") -> int:
    """建用户并把 owner_id 设成自己的 id（与 auth.create_user 一致）；reset_data 不重置自增 id。"""
    db.execute("INSERT INTO users (username, password_hash, salt, role, owner_id, disabled, created_at) "
               "VALUES (?, ?, ?, ?, 0, 0, ?)", (username, "x", "y", role, db.now()))
    user_id = int(db.scalar("SELECT id FROM users WHERE username = ?", (username,)))
    db.execute("UPDATE users SET owner_id = ? WHERE id = ?", (user_id, user_id))
    return user_id


def orphan_total() -> int:
    return sum(int(db.scalar(f"SELECT COUNT(*) FROM {table} WHERE owner_id = 0"))
               for table in OWNED_TABLES if table not in EXEMPT)


def orphans_by_table() -> dict[str, int]:
    return {table: int(db.scalar(f"SELECT COUNT(*) FROM {table} WHERE owner_id = 0"))
            for table in sorted(OWNED_TABLES) if table not in EXEMPT}


def _patrol_account(owner: int, alias: str, fail_count: int = 2) -> int:
    issued = (config.now() - timedelta(days=20)).isoformat(timespec="seconds")
    cred = security.encrypt(json.dumps({"session_owner": "aiControl",
                                        "auth": {"accessToken": "a.b.c", "refreshToken": "r.e.f"}}))
    account_id = db.insert("accounts", {"platform": "demo", "alias": alias, "status": "active",
                                        "credential_ref": cred, "created_at": db.now(),
                                        "credential_issued_at": issued, "channel": "",
                                        "renew_fail_count": fail_count})
    db.update("accounts", account_id, {"owner_id": owner})
    return account_id


class _Stub:
    platform_name = "demo"

    def refresh(self):
        return AdapterResult(result="no_session", session_valid=False, message="回归：登录态失效")


def test_this_batch_paths_create_no_orphan_rows(monkeypatch):
    """本批三条路径跑完，无主行一条都不许新增（历史无主 Key 必须同时被迁移收掉）。"""
    admin = _user("admin")
    bob = _user("bob", "user")
    monkeypatch.setattr(cds, "_adapter", lambda a: _Stub())

    # 历史现场：一条 owner = 0 的 Key + 两个 owner 的待续期账号
    _key_id, _token = gkeys.generate("历史无主 Key")
    db.update("gateway_keys", _key_id, {"owner_id": 0})
    _patrol_account(admin, "管理员账号")
    _patrol_account(bob, "Bob 账号")
    baseline = orphans_by_table()
    assert baseline["gateway_keys"] == 1 and orphan_total() == 1

    db.migrate()                                    # 路径 1：迁移回填
    after_adoption = orphans_by_table()
    assert after_adoption["gateway_keys"] == 0      # 历史无主 Key 被收掉
    assert orphan_total() == 0

    with db.owner_scope(None, write_owner=admin):   # 路径 2：管理员会话下新建 Key
        gkeys.generate("管理员新建 Key")
    cds.patrol()                                    # 路径 3：调度线程口径的巡视

    final = orphans_by_table()
    assert final == after_adoption                  # 一条新的无主行都没产生
    assert orphan_total() == 0
    assert int(db.scalar("SELECT COUNT(*) FROM gateway_keys WHERE owner_id = 0")) == 0
    assert int(db.scalar("SELECT COUNT(*) FROM notifications WHERE owner_id = 0")) == 0
    assert int(db.scalar("SELECT COUNT(*) FROM accounts WHERE owner_id = 0")) == 0
    assert int(db.scalar("SELECT COUNT(*) FROM gateway_keys")) == 2   # 无主那条被收编，不是被删
    assert int(db.scalar("SELECT COUNT(*) FROM notifications")) == 2  # 两个账号各一条续期失败告警


def test_exempt_tables_are_documented_globals():
    """豁免表必须真的是「0 = 全局归属」的那两张，不是随手放过。"""
    assert EXEMPT == {"settings", "custom_platforms"}
    assert EXEMPT <= set(OWNED_TABLES)
    assert "lotteries" not in OWNED_TABLES        # 全局抽奖配置已移出隔离范围
