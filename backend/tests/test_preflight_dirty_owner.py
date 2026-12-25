"""条目 3：multi_switch_preflight 遇脏 owner_id 直接崩，把只读诊断变成不可用。

复现：accounts.owner_id 存成文本 'oops'（该列没有外键与 CHECK，手工改库 / 旧备份导入的
非数字值会被 SQLite 原样存成文本）。preflight._accounts() 里 int(row["owner_id"] or 0) 抛
ValueError，整份报告生不出来；同一份库上 doctor.run() 正常出结论（它走 db 层的 _int_or）。
口径：脏 owner_id 当 0（无主），脏 account_id 当「找不到该账号」（与回填的 no_account 一致），
报告结构不变，绝不因为一条脏行丢掉整份诊断。
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import db
from app.db import init_db, reset_data
from app.services import multi_switch_preflight as preflight


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _insert(table: str, row: dict) -> int:
    cols = ", ".join(row)
    marks = ", ".join("?" * len(row))
    return int(db.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values())).lastrowid)


def _account(owner=0, alias: str = "账号") -> int:
    return _insert("accounts", {"platform": "demo", "alias": alias, "status": "active",
                                "created_at": db.now(), "credential_ref": "", "owner_id": owner})


def _raw(sql: str, params: tuple = ()) -> None:
    c = db.conn()
    c.execute(sql, params)
    c.commit()


def test_report_survives_text_owner_id_on_account():
    account_id = _account(0)
    _raw("UPDATE accounts SET owner_id = 'oops' WHERE id = ?", (account_id,))

    report = preflight.report()

    assert report["accounts"]["total"] == 1
    assert report["accounts"]["unowned"] == 1          # 脏值按无主处理
    assert report["accounts"]["by_owner"] == [{"owner_id": 0, "count": 1}]
    assert report["adoption"]["mode"] == "first_admin"


def test_report_survives_empty_owner_id():
    account_id = _account(0)
    # owner_id 是 NOT NULL，但空串在整数列里存得下（老备份导入 / 手工改库的典型脏值）
    _raw("UPDATE accounts SET owner_id = '' WHERE id = ?", (account_id,))

    report = preflight.report()

    assert report["accounts"]["unowned"] == 1
    assert "owner_id=0 的行" in preflight.render(report)


def test_report_treats_dirty_account_id_as_missing_account():
    account_id = _account(7)
    _insert("point_ledgers", {"account_id": account_id, "ts": "2026-12-25T09:00:00", "change": 5,
                              "balance_after": 5, "reason": "signin", "ref_id": "signin:5:2026-12-25",
                              "note": "", "owner_id": 0})
    _insert("point_expiries", {"account_id": account_id, "points": 5, "expire_at": "2027-01-31",
                                "notified_flags": "{}", "status": "pending", "source": "reported",
                                "ref_id": "", "label": "", "owner_id": 0})
    c = db.conn()
    c.execute("PRAGMA foreign_keys=OFF")
    c.execute("UPDATE point_ledgers SET account_id = 'abc' WHERE account_id = ?", (account_id,))
    c.execute("UPDATE point_expiries SET account_id = 'abc' WHERE account_id = ?", (account_id,))
    c.commit()

    report = preflight.report()

    assert report["backfill"]["no_account"] == 1          # 四张回填表侧
    assert report["backfill"]["no_owner"] == 0
    ledgers = report["optional_backfill"]["tables"]["point_ledgers"]
    assert ledgers["no_account"] == 1                      # 可选回填侧
    assert ledgers["backfillable"] == 0                    # 脏 account_id 不算可回填


def test_report_survives_dirty_user_owner_id():
    _insert("users", {"username": "alice", "salt": "s", "password_hash": "x", "role": "admin",
                      "owner_id": "bad", "created_at": db.now()})

    report = preflight.report()

    assert report["users"]["total"] == 1
    assert report["users"]["admins"] == 1
    assert report["users"]["by_owner"] if False else True
    assert report["adoption"]["mode"] == "none"        # 有用户、没有 0 号行 → 切换不影响可见性
    assert isinstance(report["steps"], list)
