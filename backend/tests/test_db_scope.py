"""db_scope SQL 重写器单测：只测纯函数，不碰数据库。"""
import os
import sys
from pathlib import Path

BACKEND = str(Path(__file__).resolve().parents[1])
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)
os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(Path(__file__).parent, ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

from app import config, db, db_scope

import pytest


@pytest.fixture(autouse=True)
def _restore_auth_mode():
    old = config.AUTH_MODE
    config.AUTH_MODE = "multi"
    yield
    config.AUTH_MODE = old


def test_select_scoped():
    with db.owner_scope(7):
        sql, p = db_scope.rewrite("SELECT id FROM accounts WHERE status = ?", ("active",))
        assert "accounts.owner_id = ?" in sql
        assert p == (7, "active")


def test_select_no_where():
    with db.owner_scope(3):
        sql, p = db_scope.rewrite("SELECT id FROM accounts ORDER BY id")
        assert "WHERE accounts.owner_id = ?" in sql
        assert "ORDER BY" in sql
        assert p == (3,)


def test_select_join():
    with db.owner_scope(5):
        sql, p = db_scope.rewrite(
            "SELECT a.id FROM accounts a JOIN checkin_records r ON r.account_id = a.id WHERE r.checkin_date = ?",
            ("2026-01-01",))
        assert "a.owner_id = ?" in sql and "r.owner_id = ?" in sql
        assert p == (5, 5, "2026-01-01")


def test_insert_adds_owner():
    with db.owner_scope(9):
        sql, p = db_scope.rewrite("INSERT INTO tasks (name, cron) VALUES (?, ?)", ("t", "0 8 * * *"))
        assert "owner_id" in sql and sql.count("?") == 3
        assert p == ("t", "0 8 * * *", 9)


def test_insert_explicit_owner():
    with db.owner_scope(9):
        sql, p = db_scope.rewrite("INSERT INTO settings (key, value, owner_id) VALUES (?, ?, 0)", ("k", "v"))
        assert p == ("k", "v") and "VALUES (?, ?, 0)" in sql


def test_update_delete():
    with db.owner_scope(2):
        sql, p = db_scope.rewrite("UPDATE accounts SET alias = ? WHERE id = ?", ("x", 1))
        # owner 条件在 SET 之后：参数顺序必须是 SET 值、owner、WHERE 值
        assert "accounts.owner_id = ?" in sql and p == ("x", 2, 1)
        sql, p = db_scope.rewrite("DELETE FROM accounts WHERE id = ?", (1,))
        assert "accounts.owner_id = ?" in sql and p == (2, 1)


def test_update_with_join_on_placeholder_keeps_order():
    with db.owner_scope(5):
        sql, p = db_scope.rewrite(
            "SELECT a.id FROM accounts a LEFT JOIN checkin_records r "
            "ON r.account_id = a.id AND r.checkin_date = ? WHERE a.status = 'active'",
            ("2026-01-01",))
        assert "a.owner_id = ? OR a.owner_id IS NULL" in sql
        assert "r.owner_id = ? OR r.owner_id IS NULL" in sql
        assert p == ("2026-01-01", 5, 5)


def test_unrecognized_business_sql_fails_closed():
    import pytest
    with db.owner_scope(2):
        for sql in (
            'SELECT * FROM "accounts" WHERE id = 1',
            "SELECT * FROM accounts a, tasks t WHERE a.id = t.id",
            "SELECT * FROM accounts WHERE id IN (SELECT account_id FROM checkin_records)",
        ):
            with pytest.raises(ValueError):
                db_scope.rewrite(sql)


def test_non_owned_table_passthrough():
    with db.owner_scope(2):
        sql, p = db_scope.rewrite("SELECT * FROM users WHERE id = ?", (1,))
        assert sql == "SELECT * FROM users WHERE id = ?" and p == (1,)


def test_single_mode_passthrough():
    config.AUTH_MODE = "single"
    try:
        sql, p = db_scope.rewrite("SELECT id FROM accounts WHERE id = ?", (1,))
        assert sql == "SELECT id FROM accounts WHERE id = ?" and p == (1,)
    finally:
        config.AUTH_MODE = "multi"


def test_no_scope_passthrough():
    sql, p = db_scope.rewrite("SELECT id FROM accounts", ())
    assert "owner_id" not in sql


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
