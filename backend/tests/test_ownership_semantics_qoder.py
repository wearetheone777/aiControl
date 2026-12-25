"""条目 2：qoder_rotations 的唯一键与 owner 隔离口径对齐（唯一键要带上 owner_id）。

qoder_rotations 按 owner 隔离（在 db.OWNED_TABLES 内，initialize() 会回填归属），
但唯一键一直是 UNIQUE(run_date, device_key)——设备全局口径。multi 模式下两个用户
同一天、同一台设备各写一条轮换记录时，第二条直接 IntegrityError（写不进库里），
用户的 Qoder 轮换状态因此丢失。

本文件锁定两件事：
1) 唯一键改为 UNIQUE(run_date, device_key, owner_id)：每用户每设备每天一条；
2) 老库自动重建表（rename → recreate → copy），数据不丢，且幂等；
   约束仍然生效（同一 owner 同日同设备重复写依然被拒，不是简单去掉唯一键）。
"""
import os
import sqlite3
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db
from app.db import init_db, reset_data

DAY = "2026-12-25"

# 修复前的老表结构（唯一键不含 owner_id），用来模拟老库
OLD_DDL = (
    "CREATE TABLE qoder_rotations ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, run_date DATE NOT NULL, "
    "device_key TEXT NOT NULL DEFAULT 'default', "
    "account_id INTEGER NOT NULL REFERENCES accounts(id), "
    "status TEXT NOT NULL DEFAULT 'scheduled', result TEXT NOT NULL DEFAULT '', "
    "code TEXT NOT NULL DEFAULT '', message TEXT NOT NULL DEFAULT '', "
    "attempts INTEGER NOT NULL DEFAULT 1, created_at DATETIME, updated_at DATETIME, "
    "owner_id INTEGER NOT NULL DEFAULT 0, UNIQUE (run_date, device_key))")


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _account(alias: str) -> int:
    """建一个账号作 qoder_rotations.account_id 的外键参照（owner 由作用域决定）。"""
    return db.insert("accounts", {"platform": "qoder", "alias": alias, "status": "active",
                                  "credential_ref": "", "created_at": db.now()})


def _rotation(account_id: int, day: str = DAY, device: str = "default") -> int:
    return db.insert("qoder_rotations", {"run_date": day, "device_key": device, "account_id": account_id,
                                         "status": "scheduled", "result": "", "code": "", "message": "",
                                         "attempts": 1, "created_at": db.now(), "updated_at": db.now()})


def test_two_owners_can_each_record_the_same_day_and_device(monkeypatch):
    """两个用户同一天同一台设备各写一条：都不报 IntegrityError，且互相看不到。"""
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    accounts = {}
    for uid in (11, 22):
        with db.owner_scope(uid):
            accounts[uid] = _account(f"qoder-{uid}")
            _rotation(accounts[uid])          # 修复前：第二个 uid 在这里 IntegrityError
    for uid in (11, 22):
        with db.owner_scope(uid):
            row = db.one("SELECT account_id, owner_id FROM qoder_rotations WHERE run_date = ?", (DAY,))
            assert row is not None, f"owner {uid} 看不到自己的轮换行"
            assert int(row["account_id"]) == accounts[uid]
            assert int(row["owner_id"]) == uid
    with db.owner_scope(None):
        assert int(db.scalar("SELECT COUNT(*) FROM qoder_rotations WHERE run_date = ?", (DAY,))) == 2


def test_same_owner_is_still_limited_to_one_row_per_day_and_device():
    """加 owner_id 不是放水：同一用户同日同设备仍只能有一条（唯一键继续生效）。"""
    aid = _account("dup")
    _rotation(aid)
    with pytest.raises(sqlite3.IntegrityError):
        _rotation(aid)


def test_migrate_rebuilds_the_unique_key_and_keeps_existing_rows():
    """老库（唯一键不含 owner_id）跑 migrate 后：数据不丢、索引还在、约束换成新口径、幂等。"""
    aid = _account("legacy")
    c = db.conn()
    c.execute("DROP TABLE qoder_rotations")
    c.execute(OLD_DDL)
    c.execute("CREATE INDEX IF NOT EXISTS ix_qoder_rotations_date ON qoder_rotations(run_date)")
    c.execute("INSERT INTO qoder_rotations (id, run_date, device_key, account_id, status, result, owner_id) "
              "VALUES (7, ?, 'default', ?, 'claimed', 'ok', 0)", (DAY, aid))

    applied = db.migrate()
    assert "qoder_rotations.unique_with_owner" in applied, applied
    sql = c.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'qoder_rotations'").fetchone()["sql"]
    assert "UNIQUE (run_date, device_key, owner_id)" in sql, sql

    row = c.execute("SELECT * FROM qoder_rotations").fetchone()
    assert int(row["id"]) == 7 and row["status"] == "claimed" and int(row["account_id"]) == aid
    indexes = {r["name"] for r in c.execute("PRAGMA index_list(qoder_rotations)")}
    assert "ix_qoder_rotations_date" in indexes, indexes

    assert "qoder_rotations.unique_with_owner" not in db.migrate()      # 幂等：再跑什么都不做
    # 新口径生效：另外两个 owner 同日同设备都能写进去
    c.execute("INSERT INTO qoder_rotations (run_date, device_key, account_id, owner_id) "
              "VALUES (?, 'default', ?, 1)", (DAY, aid))
    c.execute("INSERT INTO qoder_rotations (run_date, device_key, account_id, owner_id) "
              "VALUES (?, 'default', ?, 2)", (DAY, aid))
    assert int(c.execute("SELECT COUNT(*) FROM qoder_rotations").fetchone()[0]) == 3
