"""条目 2：多进程 / 多实例调度防重（先红）。

复现：task_service.Scheduler 只有进程内锁，两个实例各自 start()+reload() 后，同一任务的定时触发
会在两边各跑一遍（重复签到 / 重复扣积分）。修复后由 OS 文件锁选出主实例，只有主实例执行触发与启动补跑，
同一任务再加一层跨进程执行锁，另一实例触发时按 TaskBusy 跳过。
"""
import os
import subprocess
import sys
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import config, db
from app.db import init_db, reset_data
from app.services import task_service as ts


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    try:
        ts.scheduler.shutdown()
    except Exception:
        pass
    yield
    try:
        ts.scheduler.shutdown()
    except Exception:
        pass
    reset_data()


def _task(name="跨实例任务", cron="0 8 * * *"):
    return db.insert("tasks", {"name": name, "cron": cron, "enabled": 1,
                               "adapter_actions": "[]", "created_at": db.now()})


def test_second_scheduler_instance_does_not_run_same_due_task(monkeypatch):
    tid = _task()
    first, second = ts.Scheduler(), ts.Scheduler()
    executed = []
    real_run = ts._run

    def slow_run(task, kind, step, progress=None):
        executed.append((task["id"], kind))
        time.sleep(0.2)
        return real_run(task, kind, step, progress)

    monkeypatch.setattr(ts, "_run", slow_run)
    first.start()
    first.reload()
    second.start()
    second.reload()
    try:
        first._job(tid)
        second._job(tid)                 # 非主实例：本次触发跳过
        assert executed == [(tid, "schedule")], f"同一任务被多个实例重复执行: {executed}"
        assert db.scalar("SELECT COUNT(*) FROM task_runs WHERE task_id = ?", (tid,)) == 1
    finally:
        first.shutdown()
        second.shutdown()


_SCHED_SUBPROCESS = r"""
import os, time
os.environ["AICTRL_DATA_DIR"] = os.environ["AICTRL_TEST_DATA_DIR"]
os.environ["AICTRL_SEED"] = "0"
from app.db import init_db
from app.services import task_service as ts

init_db()
marker = os.environ["AICTRL_TEST_MARKER"]

def fake_run(task, kind, step, progress=None):
    with open(marker, "a", encoding="utf-8") as f:
        f.write(str(os.getpid()) + "\n")
    time.sleep(0.3)
    return {"status": "success"}

ts._run = fake_run
sched = ts.Scheduler()
sched.start()
try:
    sched._job(int(os.environ["AICTRL_TEST_TID"]))
finally:
    sched.shutdown()
print("DONE")
"""


def test_two_processes_triggering_same_task_run_once(tmp_path):
    tid = _task()
    marker = str(tmp_path / "sched_calls.txt")
    env = {**os.environ, "AICTRL_TEST_DATA_DIR": str(config.DATA_DIR),
           "AICTRL_TEST_MARKER": marker, "AICTRL_TEST_TID": str(tid)}
    env.pop("AICTRL_ALLOW_DATA_RESET", None)
    procs = [subprocess.Popen([sys.executable, "-c", _SCHED_SUBPROCESS], cwd=str(config.BASE_DIR),
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for _ in range(2)]
    for p in procs:
        stdout, stderr = p.communicate(timeout=60)
        assert p.returncode == 0, stderr
        assert "DONE" in stdout
    with open(marker, encoding="utf-8") as f:
        ran = [x for x in f.read().splitlines() if x.strip()]
    assert len(ran) == 1, f"两个进程都把同一任务跑了一遍: {ran}"


def test_task_run_keeps_other_process_out():
    tid = _task()
    handle = ts._try_acquire_file_lock(ts._task_file_lock_path(tid))
    assert handle is not None
    try:
        with pytest.raises(ts.TaskBusy):
            ts.run_task(tid)
        assert db.scalar("SELECT COUNT(*) FROM task_runs WHERE task_id = ?", (tid,)) == 0
    finally:
        ts._release_file_lock(handle)
    out = ts.run_task(tid)
    assert out["status"] == "success"
    assert db.scalar("SELECT COUNT(*) FROM task_runs WHERE task_id = ?", (tid,)) == 1


def test_catch_up_only_in_leader_instance(monkeypatch):
    tid = _task(cron="0 0 * * *")
    first, second = ts.Scheduler(), ts.Scheduler()
    monkeypatch.setattr(ts, "missed_tasks", lambda now=None: [tid])
    first_added, second_added = [], []
    first_handle = None
    try:
        first_handle = first._try_become_leader()
        assert first_handle is True
        second_handle = second._try_become_leader()
        assert second_handle is False
        monkeypatch.setattr(first.sched, "add_job", lambda *a, **k: first_added.append(k.get("id")) or object())
        monkeypatch.setattr(second.sched, "add_job", lambda *a, **k: second_added.append(k.get("id")) or object())
        monkeypatch.setattr(first, "_running", True)
        monkeypatch.setattr(second, "_running", True)
        assert first.catch_up() == [tid]
        assert second.catch_up() == []
        assert f"catchup_{tid}" in first_added and second_added == []
    finally:
        first._release_leader_lock()
        second._release_leader_lock()


# ── 共享库的跨进程用例：子进程返回后作废全部缓存连接 ────────────────────────────────
from conftest import drop_all_connections  # noqa: E402


@pytest.fixture(autouse=True)
def _drop_connections_after_child_processes():
    """本文件每条用例都会起子进程跑**同一份** .testdata（跨进程幂等/选举必须共享）。

    子进程退出时 SQLite 会把 -wal/-shm checkpoint 后删除；父进程里调度器等后台线程各自缓存的
    连接仍指着已 unlink 的 wal-index，一写就把 WAL 写花，此后任何连接（含新线程新开的）都报
    database disk image is malformed / disk I/O error（只在 Linux 发生：Windows 上被映射的
    -shm 删不掉，子进程拿不到那把独占锁）。用例结束立刻作废全部连接，下次访问重开一条干净的。
    """
    yield
    drop_all_connections()

