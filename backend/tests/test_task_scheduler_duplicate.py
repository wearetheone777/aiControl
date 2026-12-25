"""条目 3：手动触发与定时触发同时到达——不得重复执行、不得产生重复运行记录（回归，先红）。

探针复现：手动 run_task 持锁期间调度线程 _job 走 run_task(wait=True) 等锁，手动结束后立刻再跑一遍，
出现 ran=['schedule','schedule'] 与两条 task_runs。
"""
import os
import threading
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import db
from app.db import init_db, reset_data
from app.services import task_service as ts


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    try:
        ts.scheduler.shutdown()
    except Exception:
        pass
    reset_data()


def _task(name="并发任务", cron="0 8 * * *"):
    return db.insert("tasks", {"name": name, "cron": cron, "enabled": 1,
                               "adapter_actions": "[]", "created_at": db.now()})


def test_scheduled_job_skips_while_manual_run_holds_lock(monkeypatch):
    tid = _task()
    executed = []
    real_run = ts._run

    def slow_run(task, kind, step, progress=None):
        executed.append(kind)
        time.sleep(0.5)
        return real_run(task, kind, step, progress)

    monkeypatch.setattr(ts, "_run", slow_run)

    manual_out = {}
    worker = threading.Thread(target=lambda: manual_out.update(ts.run_task(tid)))
    worker.start()
    # 等手动运行进入 _run（已持锁）
    deadline = time.time() + 5
    while not executed and time.time() < deadline:
        time.sleep(0.01)
    assert executed == ["schedule"]

    # 定时触发同时到达：应立刻跳过（TaskBusy），不得阻塞等锁后再跑第二遍
    done = {}

    def sched():
        ts.scheduler._job(tid)
        done["ok"] = True

    t = threading.Thread(target=sched)
    t.start()
    t.join(timeout=0.2)
    assert done.get("ok") is True, "调度触发被阻塞等锁，会在手动结束后重复执行"
    worker.join(timeout=10)

    assert executed == ["schedule"], f"任务被重复执行: {executed}"
    rows = db.all("SELECT kind, status FROM task_runs WHERE task_id = ? ORDER BY id", (tid,))
    assert len(rows) == 1 and rows[0]["status"] == "success"
    assert manual_out["status"] == "success"


def test_retry_job_skips_while_task_is_running(monkeypatch):
    tid = _task()
    executed = []
    real_run = ts._run

    def slow_run(task, kind, step, progress=None):
        executed.append(kind)
        time.sleep(0.3)
        return real_run(task, kind, step, progress)

    monkeypatch.setattr(ts, "_run", slow_run)
    worker = threading.Thread(target=lambda: ts.run_task(tid, kind="retry", step=1))
    worker.start()
    deadline = time.time() + 5
    while not executed and time.time() < deadline:
        time.sleep(0.01)
    assert executed == ["retry"]

    done = {}
    t = threading.Thread(target=lambda: (ts.scheduler._retry_job(tid), done.setdefault("ok", True)))
    t.start()
    t.join(timeout=0.2)
    assert done.get("ok") is True
    worker.join(timeout=10)
    assert executed == ["retry"]
    assert db.scalar("SELECT COUNT(*) FROM task_runs WHERE task_id = ?", (tid,)) == 1
