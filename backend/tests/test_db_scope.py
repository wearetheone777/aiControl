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


# ---------------------------------------------------------------- WHERE 里的顶层 OR
# 注入的 owner 条件和原 WHERE 条件必须各自括起来：`WHERE (owner) AND (a OR b)`。
# 不括的话 AND 比 OR 优先，`WHERE owner AND a OR b` 的 b 分支根本不看 owner ——
# /api/search 的任务、通知两组查询（多处 LIKE ... OR ...）就这样把别人的行搜了出来。

_SEARCH_TASKS_SQL = r"SELECT * FROM tasks WHERE name LIKE ? ESCAPE '\' OR cron LIKE ? ESCAPE '\' ORDER BY id DESC LIMIT ?"


def test_where_with_top_level_or_is_parenthesized_select():
    with db.owner_scope(7):
        sql, p = db_scope.rewrite(_SEARCH_TASKS_SQL, ("%a%", "%b%", 5))
    assert sql == (r"SELECT * FROM tasks WHERE (tasks.owner_id = ?) AND (name LIKE ? ESCAPE '\' OR cron LIKE ? ESCAPE '\')"
                   r" ORDER BY id DESC LIMIT ?")
    assert p == (7, "%a%", "%b%", 5)


def test_or_branch_cannot_bypass_owner_filter():
    """内存库里真跑一遍：owner 7 查 `name LIKE ? OR cron LIKE ?`，任一分支命中别人的行都不能把它带出来。"""
    import sqlite3
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, owner_id INTEGER, name TEXT, cron TEXT)")
    con.executemany("INSERT INTO tasks (owner_id, name, cron) VALUES (?, ?, ?)",
                    [(7, "mine-name", "0 8 * * *"), (8, "theirs-name", "0 9 * * *"), (8, "x", "30 6 * * *")])
    with db.owner_scope(7):
        sql, p = db_scope.rewrite("SELECT id FROM tasks WHERE name LIKE ? OR cron LIKE ?", ("%name%", "30 6%"))
        got = sorted(r["id"] for r in con.execute(sql, p))
    assert got == [1]                      # 2 命中 name、3 命中 cron，都是 owner 8 的行


def test_where_with_top_level_or_is_parenthesized_update_delete():
    with db.owner_scope(7):
        sql, p = db_scope.rewrite("UPDATE notifications SET status = 'skipped' WHERE event = ? OR channel = ?",
                                  ("a", "b"))
        assert sql == ("UPDATE notifications SET status = 'skipped' "
                       "WHERE (notifications.owner_id = ?) AND (event = ? OR channel = ?)")
        assert p == (7, "a", "b")
        sql, p = db_scope.rewrite("DELETE FROM tasks WHERE name = ? OR id = ? LIMIT 1", ("x", 3))
        assert sql == "DELETE FROM tasks WHERE (tasks.owner_id = ?) AND (name = ? OR id = ?) LIMIT 1"
        assert p == (7, "x", 3)


def test_clauses_after_where_stay_outside_the_parens():
    """GROUP BY / HAVING / ORDER BY / LIMIT 不进括号；多表的 owner 条件合成一对括号，参数顺序不变。"""
    with db.owner_scope(5):
        sql, p = db_scope.rewrite(
            "SELECT r.checkin_date, COUNT(*) AS n FROM checkin_records r JOIN accounts a ON a.id = r.account_id "
            "WHERE r.result = ? OR a.alias LIKE ? GROUP BY r.checkin_date HAVING COUNT(*) > ? ORDER BY n DESC LIMIT ?",
            ("ok", "%x%", 2, 10))
    assert ("WHERE (r.owner_id = ? AND a.owner_id = ?) AND (r.result = ? OR a.alias LIKE ?) "
            "GROUP BY r.checkin_date HAVING COUNT(*) > ? ORDER BY n DESC LIMIT ?") in sql
    assert p == (5, 5, "ok", "%x%", 2, 10)


def test_trailing_line_comment_is_not_swallowed_into_parens():
    """条件后面跟着 `-- 备注`：括号要闭合在注释之前，否则右括号被注释掉、整条 SQL 报错。
    （rewrite 会先 strip，所以原 SQL 末尾的换行不保留。）"""
    with db.owner_scope(1):
        sql, p = db_scope.rewrite("SELECT id FROM accounts WHERE alias LIKE ? OR id = ? -- 备注", ("%a%", 3))
    assert sql == "SELECT id FROM accounts WHERE (accounts.owner_id = ?) AND (alias LIKE ? OR id = ?) -- 备注"
    assert p == (1, "%a%", 3)


def test_clause_after_line_comment_stays_a_clause():
    """`-- 备注` 换行之后才是 ORDER BY：备注留在括号外、紧跟着原样换行，ORDER BY 仍是子句。"""
    with db.owner_scope(1):
        sql, p = db_scope.rewrite("SELECT id FROM accounts WHERE alias LIKE ? OR id = ? -- 备注\nORDER BY id LIMIT ?",
                                  ("%a%", 3, 2))
    assert sql == ("SELECT id FROM accounts WHERE (accounts.owner_id = ?) AND (alias LIKE ? OR id = ?) "
                   "-- 备注\nORDER BY id LIMIT ?")
    assert p == (1, "%a%", 3, 2)


def test_condition_ending_with_string_literal_keeps_the_literal():
    """条件以字面量结尾：`'active'` 是条件的一部分，不能被当成空白切到括号外面。"""
    with db.owner_scope(2):
        sql, p = db_scope.rewrite("SELECT id FROM accounts WHERE status = 'active' OR id = ?", (3,))
        assert sql == "SELECT id FROM accounts WHERE (accounts.owner_id = ?) AND (status = 'active' OR id = ?)"
        assert p == (2, 3)
        sql, p = db_scope.rewrite("SELECT id FROM accounts WHERE status = 'it''s' ORDER BY id")
        assert sql == "SELECT id FROM accounts WHERE (accounts.owner_id = ?) AND (status = 'it''s') ORDER BY id"
        assert p == (2,)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
