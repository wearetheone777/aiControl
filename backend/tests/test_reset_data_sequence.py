"""reset_data() 要把自增计数一起归零。

reset_data() 清空全部业务表给测试用，以前只 DELETE 各表：AUTOINCREMENT 的计数（sqlite_sequence）不清，
users.id 在反复跑测试的库上一路累积。test_multiuser.py 里写死的「删 9999 → 404」在管理员 id 恰好涨到 9999 的那一轮
变成「不能删除自己」的 422（owner 作用域接线审计 §9.7）。清库之后新行理应从 1 开始编号，和全新库一致。
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import db
from app.db import init_db, reset_data


@pytest.fixture()
def data():
    init_db()
    reset_data()
    yield


def _seq(table):
    row = db.one("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,))
    return row[0] if row else None


def test_reset_data_restarts_users_ids_from_one(data):
    """反复「插两行 → 清库」：每次重建的 users.id 都从 1 开始，计数行随清库消失。"""
    for round_no in range(1, 4):
        ids = [db.insert("users", {"username": f"seq-u{i}", "password_hash": "x", "salt": "y"}) for i in range(2)]
        assert ids == [1, 2], f"第 {round_no} 轮：重建的 users.id 应从 1 开始，实际 {ids}"
        reset_data()
        assert _seq("users") is None, f"第 {round_no} 轮：清库后 users 的自增计数应消失，实际 {_seq('users')}"


def test_reset_data_clears_the_counter_of_every_business_table(data):
    """不只 users：清库覆盖到的每张表，自增计数都一起清。"""
    marks = ",".join("?" * len(db.TABLES))
    tables = tuple(db.TABLES)
    with db.tx() as c:
        # sqlite_sequence 是普通表（name 上没有唯一约束）：先清掉已有的计数行，再给每张业务表伪造一个很大的计数
        c.execute(f"DELETE FROM sqlite_sequence WHERE name IN ({marks})", tables)
        c.executemany("INSERT INTO sqlite_sequence(name, seq) VALUES (?, 9998)", [(name,) for name in db.TABLES])
    try:
        assert db.scalar(f"SELECT COUNT(*) FROM sqlite_sequence WHERE name IN ({marks})", tables) == len(tables)

        reset_data()

        left = db.all(f"SELECT name FROM sqlite_sequence WHERE name IN ({marks})", tables)
        assert [row["name"] for row in left] == [], "清库后这些表的自增计数还在"
    finally:
        # 修复前跑红时别把 9998 留在共用的测试库里（下一个用例的 users.id 会从 9999 起）
        with db.tx() as c:
            c.execute(f"DELETE FROM sqlite_sequence WHERE name IN ({marks})", tables)
