"""条目 1：db_scope 列名 / 表名歧义回归。

gateway_model_rules 的列 accounts 与受管辖表 accounts 同名，旧 _unrecognized 全文扫表名
导致 owner 作用域内 INSERT / UPDATE 该表 fail-closed 抛 ValueError。本文件锁定：
- rewrite 能正确处理带 accounts 列的 INSERT / UPDATE / SELECT；
- 引号表名、逗号连接、子查询、schema 限定仍 fail-closed；
- multi 下 owner 作用域写入 gateway_model_rules 成功，且行仍按 owner 隔离（别的 owner 读不到）。
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db, db_scope
from app.db import init_db, reset_data
from app.gateway import model_rules


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    yield
    reset_data()


def _account(alias):
    return db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                  "credential_ref": "{}", "created_at": db.now()})


def test_insert_gateway_model_rules_with_accounts_column_in_scope():
    with db.owner_scope(7, write_owner=7):
        sql, params = db_scope.rewrite(
            "INSERT INTO gateway_model_rules (name, mode, models, accounts) VALUES (?, ?, ?, ?)",
            ("r", "deny", "[]", "[]"))
    assert "owner_id" in sql and sql.count("?") == 5
    assert params == ("r", "deny", "[]", "[]", 7)


def test_update_gateway_model_rules_set_accounts_in_scope():
    with db.owner_scope(7, write_owner=7):
        sql, params = db_scope.rewrite(
            "UPDATE gateway_model_rules SET accounts = ?, updated_at = ? WHERE id = ?",
            ("[1]", "2026-12-25", 3))
    assert "gateway_model_rules.owner_id = ?" in sql
    assert params == ("[1]", "2026-12-25", 7, 3)


def test_select_accounts_column_qualified_and_unqualified():
    with db.owner_scope(7, write_owner=7):
        sql, params = db_scope.rewrite("SELECT accounts FROM gateway_model_rules WHERE id = ?", (1,))
        assert "gateway_model_rules.owner_id = ?" in sql and params == (7, 1)
        sql, params = db_scope.rewrite(
            "SELECT g.accounts FROM gateway_model_rules g WHERE g.accounts LIKE ?", ("%1%",))
        assert "g.owner_id = ?" in sql and params == (7, "%1%")


@pytest.mark.parametrize("sql", [
    'SELECT * FROM "accounts" WHERE id = 1',
    "SELECT * FROM accounts a, tasks t WHERE a.id = t.id",
    "SELECT * FROM accounts WHERE id IN (SELECT account_id FROM checkin_records)",
    "SELECT * FROM main.accounts WHERE id = 1",
])
def test_unrecognized_table_forms_still_fail_closed(sql):
    with db.owner_scope(2):
        with pytest.raises(ValueError):
            db_scope.rewrite(sql)


def test_literal_mentioning_table_name_does_not_break_scope():
    with db.owner_scope(2):
        sql, params = db_scope.rewrite("SELECT id FROM tasks WHERE note = 'FROM accounts'")
    assert "tasks.owner_id = ?" in sql and params == (2,)


def test_gateway_model_rules_write_in_owner_scope_and_isolated():
    """条目 1 验收：owner 作用域内 INSERT / UPDATE gateway_model_rules 成功且受 owner 隔离。"""
    with db.owner_scope(11, write_owner=11):
        acct_a = _account("a")
        rule = model_rules.create({"name": "规则A", "mode": "deny", "models": ["hy4"], "accounts": [acct_a]})
        assert rule["accounts"] == [acct_a]
        updated = model_rules.update(rule["id"], {"models": ["hy4", "hy4-pro"], "accounts": [acct_a]})
        assert updated["models"] == ["hy4", "hy4-pro"]
        assert model_rules.apply(rule["id"], [acct_a], "detach")["accounts"] == []
        assert model_rules.apply(rule["id"], [acct_a], "attach")["accounts"] == [acct_a]

    with db.owner_scope(None):
        row = db.one("SELECT owner_id FROM gateway_model_rules WHERE id = ?", (rule["id"],))
        assert int(row["owner_id"]) == 11

    with db.owner_scope(22, write_owner=22):
        assert model_rules.list_rules() == []
        assert db.all("SELECT id FROM gateway_model_rules") == []
        with pytest.raises(LookupError):
            model_rules.get(rule["id"])

    with db.owner_scope(11, write_owner=11):
        assert [r["id"] for r in model_rules.list_rules()] == [rule["id"]]
        assert model_rules.get(rule["id"])["name"] == "规则A"
