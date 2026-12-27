"""reset_data() 归零自增计数：只归零 users，别的表保留。

reset_data() 清空全部业务表给测试用。以前只 DELETE 各表：AUTOINCREMENT 的计数（sqlite_sequence）不清，
users.id 在反复跑测试的库上一路累积。test_multiuser.py 里写死的「删 9999 → 404」在管理员 id 恰好涨到 9999 的那一轮
变成「不能删除自己」的 422（owner 作用域接线审计 §9.7）。users 没有任何按 id 建立的进程内状态，清库后从 1 重新编号是安全的。

别的表不能归零：任务 / 账号的 id 被进程内按 id 记的锁（task_service._task_locks、runner.account_lock）和文件锁
（DATA_DIR/.task-<id>.lock）记着，而上一个用例收尾时后台线程可能还在跑——调度器的补跑 / 定时作业
（shutdown(wait=False) 不等它）、流式执行线程。id 一旦被新用例复用，新任务一启动就撞上旧线程握着的锁，
散成一片 TaskBusy（实测 test_task_templates + test_task_stream 连跑 6 次，每次挂 3–7 条；不归零则 6 次全过）。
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


def test_reset_data_clears_only_the_users_counter(data):
    """只归零 users；清库覆盖到的其它表，自增计数原样保留（它们的 id 不能被新用例复用）。"""
    marks = ",".join("?" * len(db.TABLES))
    tables = tuple(db.TABLES)
    with db.tx() as c:
        # sqlite_sequence 是普通表（name 上没有唯一约束）：先清掉已有的计数行，再给每张业务表伪造一个很大的计数
        c.execute(f"DELETE FROM sqlite_sequence WHERE name IN ({marks})", tables)
        c.executemany("INSERT INTO sqlite_sequence(name, seq) VALUES (?, 9998)", [(name,) for name in db.TABLES])
    try:
        assert db.scalar(f"SELECT COUNT(*) FROM sqlite_sequence WHERE name IN ({marks})", tables) == len(tables)

        reset_data()

        left = sorted(row["name"] for row in db.all(f"SELECT name FROM sqlite_sequence WHERE name IN ({marks})", tables))
        assert left == sorted(name for name in db.TABLES if name != "users"), "清库后只应剩 users 以外的计数行"
    finally:
        # 别把 9998 留在共用的测试库里（下一个用例的 users.id 会从 9999 起）
        with db.tx() as c:
            c.execute(f"DELETE FROM sqlite_sequence WHERE name IN ({marks})", tables)


def test_reset_data_never_hands_a_new_task_the_id_of_one_still_being_run(data):
    """清库后新建的任务不能拿到「还在被执行的旧任务」的 id；新任务的锁必须是自由的。

    不靠时序：直接握住旧任务的进程内锁，模拟上一个用例遗留的执行线程。
    """
    from app.services import task_service
    old_id = db.insert("tasks", {"name": "旧任务", "cron": "0 8 * * *"})
    old_lock = task_service._task_lock(old_id)
    assert old_lock.acquire(False)                       # 遗留的执行线程还握着它
    try:
        reset_data()
        new_id = db.insert("tasks", {"name": "新任务", "cron": "0 9 * * *"})
        assert new_id != old_id, "清库后新建的任务拿到了还在被执行的旧任务的 id"
        new_lock = task_service._task_lock(new_id)
        assert new_lock.acquire(False) is True           # 新任务一启动就能拿到自己的锁，不会 TaskBusy
        new_lock.release()
        # users 照旧从 1 开始：原先 9999 的假失败就是这么修掉的
        assert db.insert("users", {"username": "seq-after", "password_hash": "x", "salt": "y"}) == 1
    finally:
        old_lock.release()
