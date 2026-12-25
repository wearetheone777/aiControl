"""条目 2：`db.migrate()` 把四张表的存量 `owner_id = 0` 行按 `account_id` 归给账号属主。

覆盖：转移 / 同键合并（空 ref 到期行）/ 老库唯一键含 owner 的形态不报错且较新者胜 /
跳过（账号不存在、账号仍无主）/ owner 作用域内跳过 / 幂等 / 审计。
设计：`docs/superpowers/specs/2026-12-25-legacy-backfill-design.md`。
"""
import json
import os
from datetime import timedelta
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db
from app.db import init_db, reset_data

OWNER = 7
MARK = "legacy_owner_backfill:"


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    yield
    reset_data()


def _insert(table: str, row: dict) -> int:
    cols = ", ".join(row)
    marks = ", ".join("?" * len(row))
    return int(db.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values())).lastrowid)


def _account(owner: int, alias: str = "甲账号") -> int:
    account_id = db.insert("accounts", {"platform": "demo", "alias": alias, "status": "active",
                                       "created_at": db.now(), "credential_ref": ""})
    db.update("accounts", account_id, {"owner_id": owner})
    return account_id


def _day(offset: int) -> str:
    return (config.today() + timedelta(days=offset)).isoformat()


def _expiry(account_id: int, owner: int, points: int, expire_at: str, ref: str = "",
            status: str = "pending", flags: str = "{}", label: str = "") -> int:
    return _insert("point_expiries", {"account_id": account_id, "points": points, "expire_at": expire_at,
                                      "notified_flags": flags, "status": status, "source": "reported",
                                      "ref_id": ref, "label": label, "owner_id": owner})


def _owners(table: str) -> dict[int, int]:
    return {int(r["id"]): int(r["owner_id"]) for r in db.all(f"SELECT id, owner_id FROM {table} ORDER BY id")}


def _audits(action: str = "legacy_orphan_backfill") -> list:
    return db.all("SELECT * FROM audit_logs WHERE action = ? ORDER BY id", (action,))


def _applied_backfill(applied: list[str]) -> list[str]:
    return [a for a in applied if a.startswith(MARK)]


def _legacy_shape(table: str, ddl: str) -> None:
    """把一个空表换成「唯一键含 owner_id」的老库形态（本测专用于证明合并不报错）。"""
    db.execute(f"ALTER TABLE {table} RENAME TO {table}__old")
    db.execute(ddl)
    db.execute(f"DROP TABLE {table}__old")


def _restore_canonical(*tables: str) -> None:
    """还原标准表结构：本文件临时换过老库形态，不改回来会污染共享测试库后面的用例
    （test_switcher 的 bind_account 用 ON CONFLICT(account_id, client_key)，老库唯一键对不上）。"""
    for table in tables:
        db.execute(f"DROP TABLE IF EXISTS {table}")
    db.conn().executescript(db.SCHEMA)            # SCHEMA 全是 IF NOT EXISTS，只补回被删掉的表


def test_backfill_moves_orphans_to_account_owner():
    """四张表的 0 号行全部转给账号属主，行 id 不变，属主行不动。"""
    account_id = _account(OWNER)
    ids = {
        "point_expiries": _expiry(account_id, 0, 100, _day(1), ref=f"pkg:{_day(1)}"),
        "balance_snapshots": _insert("balance_snapshots", {"account_id": account_id, "day": _day(-1),
                                                          "balance": 500, "source": "checkin",
                                                          "ts": f"{_day(-1)}T08:00:00", "owner_id": 0}),
        "balance_samples": _insert("balance_samples", {"account_id": account_id,
                                                        "ts": f"{_day(0)}T10:00:00",
                                                        "bucket": f"{_day(0)}T10:00:00",
                                                        "balance": 520, "source": "checkin", "owner_id": 0}),
        "account_profiles": _insert("account_profiles", {"account_id": account_id, "client_key": "wb",
                                                         "uid": "u-wb", "snapshot_dir": "/snap/wb",
                                                         "files": 3, "created_at": db.now(),
                                                         "updated_at": db.now(), "owner_id": 0}),
    }

    applied = db.migrate()

    for table, row_id in ids.items():
        assert _owners(table) == {row_id: OWNER}, table
    assert len(_applied_backfill(applied)) == 4


def test_backfill_merges_empty_ref_duplicate_expiry():
    """空 ref 的同 (account_id, expire_at, points) 两条 → 合并成属主那一条，提醒状态不丢。"""
    account_id = _account(OWNER)
    expire_at = _day(1)
    orphan = _expiry(account_id, 0, 100, expire_at, flags=json.dumps({"d7": True}), status="notified")
    keep = _expiry(account_id, OWNER, 100, expire_at, flags=json.dumps({"d3": True}), status="pending",
                   label="平台上报")

    applied = db.migrate()

    rows = db.all("SELECT * FROM point_expiries ORDER BY id")
    assert [int(r["id"]) for r in rows] == [keep]                 # 0 号行被合并掉，不是留着重复计
    merged = rows[0]
    assert int(merged["owner_id"]) == OWNER
    assert int(merged["points"]) == 100
    assert merged["status"] == "notified"                         # 已经提醒过的状态不被退回 pending
    assert merged["label"] == "平台上报"
    assert json.loads(merged["notified_flags"]) == {"d7": True, "d3": True}
    detail = json.loads(_audits()[0]["detail"])
    assert detail["tables"]["point_expiries"]["merged"] == 1
    assert detail["tables"]["point_expiries"]["merged_ids"] == [orphan]
    assert len(_applied_backfill(applied)) == 1


def test_backfill_merges_legacy_unique_shape_without_crash():
    """老库唯一键含 owner 的形态：同天然键可并存，回填必须合并（不抛 IntegrityError）且保留较新者。"""
    account_id = _account(OWNER)
    _legacy_shape("balance_snapshots",
                  "CREATE TABLE balance_snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                  "account_id INTEGER NOT NULL REFERENCES accounts(id), day DATE NOT NULL, "
                  "balance INTEGER NOT NULL, source TEXT NOT NULL DEFAULT 'checkin', ts DATETIME, "
                  "owner_id INTEGER NOT NULL DEFAULT 0, UNIQUE (account_id, day, owner_id))")
    _legacy_shape("balance_samples",
                  "CREATE TABLE balance_samples (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                  "account_id INTEGER NOT NULL REFERENCES accounts(id), ts DATETIME NOT NULL, "
                  "bucket TEXT NOT NULL, balance INTEGER NOT NULL, source TEXT NOT NULL DEFAULT 'checkin', "
                  "owner_id INTEGER NOT NULL DEFAULT 0, UNIQUE (account_id, bucket, owner_id))")
    _legacy_shape("account_profiles",
                  "CREATE TABLE account_profiles (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                  "account_id INTEGER NOT NULL REFERENCES accounts(id), client_key TEXT NOT NULL, "
                  "uid TEXT NOT NULL DEFAULT '', snapshot_dir TEXT NOT NULL DEFAULT '', "
                  "files INTEGER NOT NULL DEFAULT 0, created_at DATETIME, updated_at DATETIME, "
                  "owner_id INTEGER NOT NULL DEFAULT 0, UNIQUE (account_id, client_key, owner_id))")
    old = (config.now() - timedelta(days=2)).isoformat(timespec="microseconds")
    fresh = (config.now() - timedelta(hours=1)).isoformat(timespec="microseconds")

    # 余额快照：属主行更新 → 保留属主行的值
    _insert("balance_snapshots", {"account_id": account_id, "day": _day(-1), "balance": 500,
                                  "source": "checkin", "ts": old, "owner_id": 0})
    _insert("balance_snapshots", {"account_id": account_id, "day": _day(-1), "balance": 540,
                                  "source": "refresh", "ts": fresh, "owner_id": OWNER})
    # 余额采样：0 号行更新 → 取 0 号行的值（较新者胜）
    _insert("balance_samples", {"account_id": account_id, "ts": old, "bucket": f"{_day(0)}T10:00:00",
                                "balance": 480, "source": "checkin", "owner_id": OWNER})
    _insert("balance_samples", {"account_id": account_id, "ts": fresh, "bucket": f"{_day(0)}T10:00:00",
                                "balance": 520, "source": "refresh", "owner_id": 0})
    # 客户端绑定：0 号行更新 → 取 0 号行的 uid，created_at 取更早的
    _insert("account_profiles", {"account_id": account_id, "client_key": "wb", "uid": "u-old",
                                 "snapshot_dir": "/snap/old", "files": 1, "created_at": old,
                                 "updated_at": old, "owner_id": OWNER})
    _insert("account_profiles", {"account_id": account_id, "client_key": "wb", "uid": "u-new",
                                 "snapshot_dir": "/snap/new", "files": 4, "created_at": fresh,
                                 "updated_at": fresh, "owner_id": 0})

    # 本用例临时换掉了三张表的老库形态：必须还原，否则共享测试库的结构会污染后面的用例
    # （test_switcher 的 bind_account 用 ON CONFLICT(account_id, client_key)，老库唯一键对不上）。
    try:
        db.migrate()                                              # 不得抛 IntegrityError
        _assert_legacy_merge_result(old)
    finally:
        _restore_canonical("balance_snapshots", "balance_samples", "account_profiles")


def _assert_legacy_merge_result(old: str) -> None:
    """老库形态合并后的断言（抽出成函数，让 try/finally 只包住「跑迁移 + 断言」）。"""
    snaps = db.all("SELECT * FROM balance_snapshots")
    assert len(snaps) == 1 and int(snaps[0]["owner_id"]) == OWNER
    assert int(snaps[0]["balance"]) == 540 and snaps[0]["source"] == "refresh"
    samples = db.all("SELECT * FROM balance_samples")
    assert len(samples) == 1 and int(samples[0]["owner_id"]) == OWNER
    assert int(samples[0]["balance"]) == 520 and samples[0]["source"] == "refresh"
    profiles = db.all("SELECT * FROM account_profiles")
    assert len(profiles) == 1 and int(profiles[0]["owner_id"]) == OWNER
    assert profiles[0]["uid"] == "u-new" and int(profiles[0]["files"]) == 4
    assert str(profiles[0]["created_at"]).replace(" ", "T") == old


def test_backfill_keeps_values_when_newer_row_is_dirty():
    """老库脏值（余额被写成文本）：不抛异常、不整批回滚，数值回落到对方那份，时间/来源仍取较新者。"""
    account_id = _account(OWNER)
    _legacy_shape("balance_snapshots",
                  "CREATE TABLE balance_snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                  "account_id INTEGER NOT NULL REFERENCES accounts(id), day DATE NOT NULL, "
                  "balance INTEGER NOT NULL, source TEXT NOT NULL DEFAULT 'checkin', ts DATETIME, "
                  "owner_id INTEGER NOT NULL DEFAULT 0, UNIQUE (account_id, day, owner_id))")
    old = (config.now() - timedelta(days=2)).isoformat(timespec="microseconds")
    fresh = (config.now() - timedelta(hours=1)).isoformat(timespec="microseconds")
    try:
        _insert("balance_snapshots", {"account_id": account_id, "day": _day(-1), "balance": 540,
                                      "source": "checkin", "ts": old, "owner_id": OWNER})
        _insert("balance_snapshots", {"account_id": account_id, "day": _day(-1), "balance": "oops",
                                      "source": "refresh", "ts": fresh, "owner_id": 0})

        db.migrate()

        rows = db.all("SELECT * FROM balance_snapshots")
        assert len(rows) == 1 and int(rows[0]["owner_id"]) == OWNER
        assert int(rows[0]["balance"]) == 540                     # 脏值不覆盖有效值
        assert rows[0]["source"] == "refresh" and rows[0]["ts"] == fresh
    finally:
        _restore_canonical("balance_snapshots")


def test_backfill_skips_missing_account_and_unowned_account():
    """账号不存在 / 账号自己仍无主：行原地保留、审计里带 id，绝不瞎猜归属。"""
    good = _account(OWNER, "有属主账号")
    unowned = _account(0, "无主账号")
    good_row = _expiry(good, 0, 10, _day(1), ref=f"pkg:{_day(1)}")
    unowned_row = _expiry(unowned, 0, 20, _day(1), ref=f"pkg:{_day(1)}")
    conn = db.conn()
    conn.execute("PRAGMA foreign_keys = OFF")                     # 模拟老库 / 账号已删后留下的行
    gone_row = _expiry(999_999, 0, 30, _day(1), ref=f"pkg:{_day(1)}")
    conn.execute("PRAGMA foreign_keys = ON")

    db.migrate()

    owners = _owners("point_expiries")
    assert owners[good_row] == OWNER
    assert owners[unowned_row] == 0 and owners[gone_row] == 0
    detail = json.loads(_audits()[0]["detail"])["tables"]["point_expiries"]
    assert detail["backfilled"] == 1
    assert detail["no_owner"] == 1 and detail["no_owner_ids"] == [unowned_row]
    assert detail["no_account"] == 1 and detail["no_account_ids"] == [gone_row]


def _owners_raw(table: str) -> dict[int, int]:
    """绕过 owner 重写读全量（作用域内 db.all 会被过滤，看不到 0 号行）。"""
    rows = db.conn().execute(f"SELECT id, owner_id FROM {table} ORDER BY id").fetchall()
    return {int(r["id"]): int(r["owner_id"]) for r in rows}


def test_backfill_skipped_inside_owner_scope():
    """作用域内 migrate() 整批跳过：db_scope 会给 UPDATE 补 owner 条件，可能静默改 0 行。"""
    account_id = _account(OWNER)
    row = _expiry(account_id, 0, 100, _day(1), ref=f"pkg:{_day(1)}")

    with db.owner_scope(OWNER, write_owner=OWNER):
        assert _applied_backfill(db.migrate()) == []
        assert _owners_raw("point_expiries") == {row: 0}

    assert len(_applied_backfill(db.migrate())) == 1               # 离开作用域后才做
    assert _owners("point_expiries") == {row: OWNER}


def test_backfill_is_idempotent():
    """第二次 migrate() 不再改动：无回填标记、审计不增、行 id 与总量不变。"""
    account_id = _account(OWNER)
    _expiry(account_id, 0, 100, _day(1), ref=f"pkg:{_day(1)}")
    _insert("balance_snapshots", {"account_id": account_id, "day": _day(-1), "balance": 500,
                                  "source": "checkin", "ts": f"{_day(-1)}T08:00:00", "owner_id": 0})

    assert len(_applied_backfill(db.migrate())) == 2
    before = {t: _owners(t) for t in ("point_expiries", "balance_snapshots",
                                      "balance_samples", "account_profiles")}
    audits_before = len(_audits())

    applied = db.migrate()

    assert _applied_backfill(applied) == []
    assert {t: _owners(t) for t in before} == before
    assert len(_audits()) == audits_before == 1


def test_backfill_writes_single_audit_row():
    """一次迁移只写一条审计，字段可追溯：system / 无自然人 / 逐表计数。"""
    account_id = _account(OWNER)
    _expiry(account_id, 0, 100, _day(1), ref=f"pkg:{_day(1)}")
    _insert("balance_samples", {"account_id": account_id, "ts": f"{_day(0)}T10:00:00",
                                "bucket": f"{_day(0)}T10:00:00", "balance": 520,
                                "source": "checkin", "owner_id": 0})

    db.migrate()

    audits = _audits()
    assert len(audits) == 1
    row = audits[0]
    assert row["username"] == "system" and row["user_id"] is None
    detail = json.loads(row["detail"])
    assert detail["tables"]["point_expiries"]["backfilled"] == 1
    assert detail["tables"]["balance_samples"]["backfilled"] == 1
    assert "balance_snapshots" not in detail["tables"]        # 没有候选的表不出现
    assert detail["auth_mode"] == "multi"
