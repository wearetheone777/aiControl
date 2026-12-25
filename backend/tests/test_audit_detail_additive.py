"""条目 1（2026-12-26 批）：审计 detail 纯加法——补 same_batch_dup / exit_code，旧键一个不改。

反向锁定：不只断言新键存在，还把「旧键仍存在且值不变」逐键比对——旧读取方（按旧键取数）不受影响。
失败审计同样带这三个键（计数恒 0，exit_code 恒 3），这样「审计里写 3」直接等于「这批回滚了」。

设计：docs/superpowers/specs/2026-12-26-audit-fields-and-doctor-next-steps-design.md
"""
import json
import os
import sqlite3
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import cli, config, db
from app.db import init_db, reset_data

OWNER = 7
LEDGER_AUDIT = "legacy_ledger_backfill"
CHECKIN_AUDIT = "legacy_checkin_backfill"
ASSIGN_AUDIT = "account_owner_assign"

# 本批之前就存在的键：一个都不能消失，取值口径也不能变（旧读取方按这些键取数）
OPTIONAL_OLD_KEYS = {"table", "applied", "auth_mode", "backfilled", "merged", "merged_ids",
                     "no_account", "no_account_ids", "no_owner", "no_owner_ids", "skipped_no_ref"}
ASSIGN_OLD_KEYS = {"account_id", "alias", "from_owner", "to_owner", "auth_mode", "include_deleted",
                   "tables", "total", "already", "conflicts"}
NEW_KEYS = {"same_batch_dup", "same_batch_dup_ids", "exit_code"}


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
    return _insert("accounts", {"platform": "demo", "alias": alias, "status": "active",
                                "created_at": db.now(), "credential_ref": "", "owner_id": owner})


def _user(username: str = "alice") -> int:
    return _insert("users", {"username": username, "salt": "s", "password_hash": "x", "role": "admin",
                             "owner_id": 0, "created_at": db.now()})


def _ledger(account_id: int, owner: int, *, ref: str, ts: str = "2026-12-26T08:00:00") -> int:
    return _insert("point_ledgers", {"account_id": account_id, "ts": ts, "change": 10,
                                     "balance_after": 100, "reason": "signin", "ref_id": ref,
                                     "note": "", "owner_id": owner})


def _checkin(account_id: int, owner: int, *, day: str) -> int:
    return _insert("checkin_records", {"account_id": account_id, "checkin_date": day, "result": "ok",
                                       "gained_points": 5, "points_before": 0, "points_after": 5,
                                       "streak_days": 1, "detail_json": "{}", "started_at": db.now(),
                                       "finished_at": db.now(), "attempts": 1, "code": "",
                                       "channel": "", "owner_id": owner})


def _legacy_checkin_shape() -> None:
    """老库形态：checkin_records 没有 UNIQUE(account_id, checkin_date)，同键两份才能并存。"""
    db.execute("ALTER TABLE checkin_records RENAME TO checkin_records__old")
    db.execute("CREATE TABLE checkin_records (id INTEGER PRIMARY KEY AUTOINCREMENT, "
               "account_id INTEGER NOT NULL REFERENCES accounts(id), checkin_date DATE NOT NULL, "
               "result TEXT NOT NULL, gained_points INTEGER NOT NULL DEFAULT 0, "
               "points_before INTEGER NOT NULL DEFAULT 0, points_after INTEGER NOT NULL DEFAULT 0, "
               "streak_days INTEGER NOT NULL DEFAULT 0, detail_json TEXT, started_at DATETIME, "
               "finished_at DATETIME, attempts INTEGER NOT NULL DEFAULT 1, code TEXT NOT NULL DEFAULT '', "
               "channel TEXT NOT NULL DEFAULT '', owner_id INTEGER NOT NULL DEFAULT 0)")
    db.execute("DROP TABLE checkin_records__old")


def _audits(action: str) -> list:
    return db.all("SELECT * FROM audit_logs WHERE action = ? ORDER BY id", (action,))


def _detail(action: str) -> dict:
    rows = _audits(action)
    assert len(rows) == 1, f"{action} 应只写一条审计，实际 {len(rows)} 条"
    return json.loads(rows[0]["detail"])


# ── 退出码单一事实源 ─────────────────────────────────────────────────────────
def test_exit_code_values_have_one_source():
    """码值只能有一份：cli 的常量与 db 的常量必须是同一组数字（审计写的是它们）。"""
    assert (db.EXIT_OK, db.EXIT_SKIPPED, db.EXIT_MISSING_DB, db.EXIT_FAILED) == (0, 1, 2, 3)
    assert (cli.EXIT_OK, cli.EXIT_SKIPPED, cli.EXIT_MISSING_DB, cli.EXIT_FAILED) == \
        (db.EXIT_OK, db.EXIT_SKIPPED, db.EXIT_MISSING_DB, db.EXIT_FAILED)


# ── point_ledgers 成功审计 ───────────────────────────────────────────────────
def test_ledger_audit_detail_adds_fields_and_keeps_old_ones():
    account_id = _account(OWNER)
    first = _ledger(account_id, 0, ref="signin:1:2026-12-26", ts="2026-12-26T07:00:00")
    second = _ledger(account_id, 0, ref="signin:1:2026-12-26", ts="2026-12-26T09:00:00")

    dry = db.run_optional_backfill("point_ledgers")
    applied = db.run_optional_backfill("point_ledgers", apply=True)
    detail = _detail(LEDGER_AUDIT)

    # 旧键仍在，且取值与这次调用的结果逐项一致（口径没变）
    assert OPTIONAL_OLD_KEYS <= set(detail)
    assert detail["table"] == "point_ledgers"
    assert detail["applied"] is True
    assert detail["auth_mode"] == config.AUTH_MODE
    for key in ("backfilled", "merged", "merged_ids", "no_account", "no_account_ids",
                "no_owner", "no_owner_ids", "skipped_no_ref"):
        assert detail[key] == dry[key], key
        assert applied[key] == dry[key], key
    assert detail["merged_ids"] == [second]

    # 新键：同批互并的条数与 id，以及本步自己的退出码
    assert NEW_KEYS <= set(detail)
    assert detail["same_batch_dup"] == dry["same_batch_dup"] == 1
    assert detail["same_batch_dup_ids"] == dry["same_batch_dup_ids"] == [second]
    assert detail["exit_code"] == db.EXIT_OK == 0
    assert _owners_raw("point_ledgers") == {first: OWNER}


def _owners_raw(table: str) -> dict:
    rows = db.conn().execute(f"SELECT id, owner_id FROM {table} ORDER BY id").fetchall()
    return {int(row["id"]): int(row["owner_id"]) for row in rows}


# ── checkin_records 成功审计 ─────────────────────────────────────────────────
def test_checkin_audit_detail_adds_fields_and_keeps_old_ones():
    account_id = _account(OWNER)
    _legacy_checkin_shape()
    first = _checkin(account_id, 0, day="2026-12-26")
    second = _checkin(account_id, 0, day="2026-12-26")

    dry = db.run_optional_backfill("checkin_records")
    db.run_optional_backfill("checkin_records", apply=True)
    detail = _detail(CHECKIN_AUDIT)

    assert OPTIONAL_OLD_KEYS <= set(detail)
    assert detail["table"] == "checkin_records"
    assert detail["backfilled"] == dry["backfilled"] == 1
    assert detail["merged"] == dry["merged"] == 1
    assert detail["merged_ids"] == [second]
    assert detail["same_batch_dup"] == 1 and detail["same_batch_dup_ids"] == [second]
    assert detail["exit_code"] == db.EXIT_OK
    assert _owners_raw("checkin_records") == {first: OWNER}


# ── 有收不掉的行时，审计里的 exit_code 是 1 ────────────────────────────────────
def test_audit_exit_code_is_one_when_some_rows_stay_unowned():
    owned = _account(OWNER, "已归属")
    unowned = _account(0, "无主号")
    _ledger(owned, 0, ref="signin:2:2026-12-26")
    _ledger(unowned, 0, ref="signin:3:2026-12-26")

    result = db.run_optional_backfill("point_ledgers", apply=True)
    detail = _detail(LEDGER_AUDIT)

    assert (result["backfilled"], result["no_owner"]) == (1, 1)
    assert detail["backfilled"] == 1 and detail["no_owner"] == 1      # 旧键口径不变
    assert detail["exit_code"] == db.EXIT_SKIPPED == 1
    assert db.backfill_exit_code(result) == 1


# ── assign-owner 成功审计 ────────────────────────────────────────────────────
def test_assign_audit_detail_adds_fields_and_keeps_old_ones():
    owner_id = _user()
    account_id = _account(0, "待归属")
    _ledger(account_id, 0, ref="signin:4:2026-12-26")

    result = db.assign_account_owner(account_id, owner_id, apply=True)
    detail = _detail(ASSIGN_AUDIT)

    assert ASSIGN_OLD_KEYS <= set(detail)
    assert detail["account_id"] == account_id
    assert detail["alias"] == "待归属"
    assert detail["from_owner"] == 0 and detail["to_owner"] == owner_id
    assert detail["auth_mode"] == config.AUTH_MODE
    assert detail["include_deleted"] is False
    assert detail["total"] == result["total_changed"]
    assert detail["already"] == result["already"]
    assert detail["conflicts"] == result["conflicts"]
    assert detail["tables"] == {name: info["changed"] for name, info in result["tables"].items()}

    assert NEW_KEYS <= set(detail)
    assert detail["same_batch_dup"] == 0 and detail["same_batch_dup_ids"] == []
    assert detail["exit_code"] == db.EXIT_OK == 0


# ── 失败审计：恒 0 / [] / 3 ─────────────────────────────────────────────────
def test_failed_backfill_audit_carries_exit_code_three(monkeypatch):
    account_id = _account(OWNER)
    _ledger(account_id, 0, ref="signin:5:2026-12-26")

    def boom(*_args, **_kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(db, "_optional_backfill_rows", boom)
    result = db.run_optional_backfill("point_ledgers", apply=True)

    assert result["skipped"] == "failed"
    detail = _detail(LEDGER_AUDIT + "_failed")
    assert detail["table"] == "point_ledgers" and "disk I/O error" in detail["error"]
    assert detail["same_batch_dup"] == 0 and detail["same_batch_dup_ids"] == []
    assert detail["exit_code"] == db.EXIT_FAILED == 3
    assert db.backfill_exit_code(result) == 3


def test_failed_assign_audit_carries_exit_code_three(monkeypatch):
    owner_id = _user()
    account_id = _account(0, "待归属")

    def boom(*_args, **_kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(db, "_assign_plan", boom)
    result = db.assign_account_owner(account_id, owner_id, apply=True)

    assert result["skipped"] == "failed"
    detail = _detail(ASSIGN_AUDIT + "_failed")
    assert detail["account_id"] == account_id and detail["to_owner"] == owner_id
    assert "disk I/O error" in detail["error"]
    assert detail["same_batch_dup"] == 0 and detail["same_batch_dup_ids"] == []
    assert detail["exit_code"] == db.EXIT_FAILED == 3
    assert db.owner_assign_exit_code(result) == db.EXIT_FAILED


# ── 纯函数口径（命令级 = 各步最严重值）────────────────────────────────────────
def test_exit_code_helpers_rank_severity():
    assert db.backfill_exit_code({"no_owner": 0, "no_account": 0, "skipped": ""}) == 0
    assert db.backfill_exit_code({"no_owner": 2, "no_account": 0, "skipped": ""}) == 1
    assert db.backfill_exit_code({"no_owner": 0, "no_account": 3, "skipped": ""}) == 1
    assert db.backfill_exit_code({"skipped": "owner_scope"}) == 1
    assert db.backfill_exit_code({"skipped": "missing_db"}) == 2
    assert db.backfill_exit_code({"skipped": "failed"}) == 3
    assert db.backfill_exit_code({"skipped": "missing_table"}) == 0
    assert db.owner_assign_exit_code({"skipped": ""}) == 0
    assert db.owner_assign_exit_code({"skipped": "ambiguous_account"}) == 1
    assert db.owner_assign_exit_code({"skipped": "missing_db"}) == 2
    assert db.owner_assign_exit_code({"skipped": "failed"}) == 3
