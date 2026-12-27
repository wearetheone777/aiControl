"""切号与后台作业互斥。

切号（切换 / 建档 / 回滚）期间，会改同一批客户端凭据 / 配置的后台作业不启动新的一轮；切号结束——成功、
失败、抛异常都算——后恢复；两个切号并发只放一个进去；进程在切号途中没了（崩溃 / 被杀 / 重启）不会卡在永久暂挂。

暂挂信号是数据目录下的一把 OS 文件锁 `.switch-jobs.lock`：切号流程拿着它，作业每轮开跑前探一下。
所以 ①–③ 直接用现有的文件锁助手按路径拿这把锁来模拟「切号进行中」，不依赖新模块——它们在实现之前
就该因为行为而红（作业照跑 / 切号没拿锁 / 两个切号都进了），而不是因为缺模块。

不碰真实客户端：客户端目录用临时目录伪造，关客户端 / 拉客户端 / 探测 / 校验全部注入假钩子，
USERPROFILE / HOME 指到临时目录。数据目录用独立的 backend/tests/.testdata-mutex（互斥锁、快照库、
密钥、调度器锁都按 DATA_DIR 走）；账号库沿用会话的 DB_PATH。本模块不在导入期改 AICTRL_DATA_DIR
（它是进程常驻的，会传给后面用例起的子进程）；要让整个进程都独立，启动 pytest 前设
AICTRL_DATA_DIR=backend/tests/.testdata-mutex。
"""
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import config, db, security
from app.db import init_db, reset_data
from app.services import runlog
from app.services import task_service as ts
from app.switcher import flow, profiles

KEY = "trae_cn"
#: 互斥锁的落盘文件名（数据目录下）。切号流程拿的就是这把锁，测试按路径直接拿它来模拟切号进行中。
LOCK_NAME = ".switch-jobs.lock"

_HERE = Path(__file__).resolve().parent
MUTEX_DIR = _HERE / ".testdata-mutex"


# ---------------------------------------------------------------- 现场与助手

class FakeProbe:
    def __init__(self, uid="", logged_in=True, message=""):
        self.uid, self.logged_in, self.message = uid, logged_in, message


def spec_of(live: Path) -> dict:
    """和 test_switcher.py 同一份假客户端定位配置：探测 / 校验方法都是假的，进程列表为空。"""
    return {"data_dir": str(live), "process": [], "residue": ["code.lock", "state.vscdb-wal"],
            "probe": {"method": "trae_storage", "timeout": 1},
            "verify": {"method": "trae_uid_log", "timeout": 1}}


def _stop_scheduler():
    try:
        ts.scheduler.shutdown()
    except Exception:
        pass


def _wait_until(pred, timeout: float = 8.0, what: str = "条件"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(0.05)
    assert pred(), f"{timeout:g} 秒内没有等到：{what}"


@pytest.fixture()
def world(tmp_path, monkeypatch):
    """独立的 .testdata-mutex + 临时 HOME + 假客户端目录；每个用例前后停调度器、清库、清快照。"""
    MUTEX_DIR.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "DATA_DIR", MUTEX_DIR)
    monkeypatch.setattr(config, "SECRET_KEY_PATH", MUTEX_DIR / ".secret.key")
    security._fernet.cache_clear()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))
    live = tmp_path / "live"
    (live / "User" / "globalStorage").mkdir(parents=True)
    (live / "User" / "globalStorage" / "storage.json").write_text('{"v": 1}', encoding="utf-8")
    (live / "machineid").write_text("dev-a", encoding="utf-8")
    init_db()
    reset_data()
    _stop_scheduler()
    stale = Path(config.DATA_DIR) / LOCK_NAME
    if stale.exists():
        stale.unlink()
    shutil.rmtree(profiles.root_for(KEY), ignore_errors=True)
    box = SimpleNamespace(home=home, live=live, tids=[])
    yield box
    _stop_scheduler()
    for tid in box.tids:                   # 等这一轮真正收尾（锁放掉）再清库，别把线程漏给下一个用例
        _wait_until(lambda t=tid: not ts.task_running(t), 5, f"任务 {tid} 的运行锁释放")
    reset_data()
    security._fernet.cache_clear()
    shutil.rmtree(profiles.root_for(KEY), ignore_errors=True)


@pytest.fixture()
def logrec(monkeypatch):
    """把运行日志的 info / warn 收进列表：(来源, 消息)。"""
    lines = []
    monkeypatch.setattr(runlog, "info", lambda source, message: lines.append((source, str(message))))
    monkeypatch.setattr(runlog, "warn", lambda source, message: lines.append((source, str(message))))
    return lines


def _task(world, name="互斥测试任务") -> int:
    tid = db.insert("tasks", {"name": name, "cron": "0 8 * * *", "enabled": 1,
                              "adapter_actions": "[]", "created_at": db.now()})
    world.tids.append(tid)
    return tid


def _fake_run(monkeypatch, executed: list):
    """任务的一轮只记一笔，不碰任何账号。"""
    def run(task, kind, step, progress=None):
        executed.append((task["id"], kind))
        return {"status": "success"}
    monkeypatch.setattr(ts, "_run", run)


def _hold_switch_lock():
    """模拟「切号进行中」：直接拿互斥锁（和切号流程拿的是同一把文件锁）。"""
    handle = ts._try_acquire_file_lock(Path(config.DATA_DIR) / LOCK_NAME)
    assert handle is not None, "用例开始前互斥锁不该被人拿着（上一个用例漏了锁？）"
    return handle


def _lock_held_by_someone() -> bool:
    handle = ts._try_acquire_file_lock(Path(config.DATA_DIR) / LOCK_NAME)
    if handle is None:
        return True
    ts._release_file_lock(handle)
    return False


def _switch(target="uidB", *, stop_fn, start_fn, live, probe_uid="uidA"):
    return flow.switch(KEY, target, spec_of(live), confirm=True, stop_fn=stop_fn, start_fn=start_fn,
                       probe_fn=lambda s: FakeProbe(probe_uid), verify_fn=lambda s, u: FakeProbe(u))


def _save_target(live, uid="uidB"):
    profiles.save(KEY, uid, live, meta={"probed_uid": uid})


# ================================================================ ① 暂挂期间不跑，恢复后下一轮能跑

def test_suspended_jobs_skip_the_round_and_resume_after_the_switch(world, logrec, monkeypatch):
    tid = _task(world)
    executed: list = []
    _fake_run(monkeypatch, executed)
    from app.gateway import config as gw, pool
    from app.services import credential_service, credential_watch
    watch, patrol, sweeps = [], [], []
    monkeypatch.setattr(credential_watch, "run", lambda **kw: watch.append(kw) or {"summary": {}})
    monkeypatch.setattr(credential_service, "patrol", lambda days: patrol.append(days)
                        or {"checked": 0, "renewed": 0, "failed": 0})
    monkeypatch.setattr(credential_service, "audit", lambda: {"reauth": 0, "renew_soon": 0})
    monkeypatch.setattr(gw, "enabled", lambda: True)
    monkeypatch.setattr(pool, "probe_enabled", lambda: True)
    monkeypatch.setattr(pool, "sweep_probe", lambda: sweeps.append(1))
    # raising=False：实现之前还没有这两个常量，让用例先走到下面的行为断言再红
    monkeypatch.setattr(ts, "SWITCH_RESUME_DELAY", 0.3, raising=False)
    ts.scheduler.start()                   # 真调度器：顺延的那一轮要由它在切号结束后补跑

    handle = _hold_switch_lock()
    try:
        ts.scheduler._job(tid)                                   # 定时触发（补跑触发见下面的用例）
        ts.Scheduler._credential_watch_job()                     # 每日到期前瞻
        ts.Scheduler._credential_patrol_job()                    # 凭据巡视
        ts.Scheduler._gateway_probe_job()                        # 网关冷却测活
        assert executed == [], "切号进行中，任务还是跑了一轮"
        assert watch == [] and patrol == [] and sweeps == [], "切号进行中，维护作业还是跑了"
        skipped = [m for _, m in logrec if "因切号而跳过本轮" in m]
        for label in ("互斥测试任务", "凭据到期前瞻", "凭据巡视", "网关冷却测活"):
            assert any(label in m for m in skipped), f"日志里看不出「{label} 因切号而跳过本轮」：{logrec}"
        time.sleep(0.9)                                          # 顺延的那几次到期时还在切号：仍不能启动
        assert executed == [] and watch == [], "还在切号，被顺延的那一轮却启动了"
    finally:
        ts._release_file_lock(handle)

    _wait_until(lambda: executed == [(tid, "schedule")], what="切号结束后补跑被跳过的那一轮")
    _wait_until(lambda: watch, what="切号结束后补跑被跳过的到期前瞻")
    assert [m for _, m in logrec if "因切号而跳过本轮" in m], "跳过的记录还在"
    ts.Scheduler._credential_patrol_job()                        # 不顺延的作业：下一轮照常
    assert patrol == [15]


def test_skip_does_not_need_a_running_scheduler(world, logrec, monkeypatch):
    """调度器没启动（命令行 / 测试）时被切号挡住：只记日志、不抛，也不去排补跑。"""
    tid = _task(world)
    executed: list = []
    _fake_run(monkeypatch, executed)
    handle = _hold_switch_lock()
    try:
        ts.scheduler._job(tid)
        ts.scheduler._retry_job(tid)
        assert executed == []
    finally:
        ts._release_file_lock(handle)
    assert len([m for _, m in logrec if "因切号而跳过本轮" in m]) == 2
    ts.scheduler._job(tid)
    assert executed == [(tid, "schedule")]


def test_deferral_gives_up_after_the_cap(world, logrec, monkeypatch):
    """顺延有上限：切号迟迟不结束，不再无限排补跑，留一条告警。"""
    tid = _task(world)
    executed: list = []
    _fake_run(monkeypatch, executed)
    monkeypatch.setattr(ts, "SWITCH_RESUME_DELAY", 0.2, raising=False)
    monkeypatch.setattr(ts, "MAX_SWITCH_DEFERRALS", 2, raising=False)
    ts.scheduler.start()
    handle = _hold_switch_lock()
    try:
        ts.scheduler._job(tid)
        _wait_until(lambda: any("不再自动补跑" in m for _, m in logrec), what="顺延到上限后的告警")
        time.sleep(0.5)
        assert executed == []
        assert ts.scheduler.sched.get_job(f"task_resume_{tid}") is None, "到上限后还留着补跑作业"
    finally:
        ts._release_file_lock(handle)
    assert len([m for _, m in logrec if "因切号而跳过本轮" in m]) == 3, "顺延 2 次 + 放弃那一次"


# ================================================================ ② 切号失败也会恢复

def test_failed_switch_still_resumes_jobs(world, logrec, monkeypatch):
    live, tid = world.live, _task(world)
    executed: list = []
    _fake_run(monkeypatch, executed)
    _save_target(live)
    seen = {}

    def stop_fail(spec):
        seen["held_during_switch"] = _lock_held_by_someone()      # 切号进行中：锁应该被切号流程拿着
        return False, "客户端关不掉"
    result = _switch(stop_fn=stop_fail, start_fn=lambda s: (True, "假启动"), live=live)
    assert result["ok"] is False
    assert seen["held_during_switch"] is True, "切号进行中没有持有互斥锁"
    assert not _lock_held_by_someone(), "切号失败了，互斥锁却没放掉"
    ts.scheduler._job(tid)
    assert executed == [(tid, "schedule")]
    resumed = [m for _, m in logrec if "切号互斥：恢复后台作业" in m]
    assert len(resumed) == 1, f"日志里没有「恢复」标志：{logrec}"
    assert any("切号互斥：已暂挂后台作业" in m for _, m in logrec)
    # 失败过一次之后，同一线程里的下一次切号要重新把锁拿住（不能因为上次失败就以为还持有）
    again_held = []

    def stop_probe(spec):
        again_held.append(_lock_held_by_someone())
        return True, "假关闭"
    assert _switch(stop_fn=stop_probe, start_fn=lambda s: (True, "假启动"), live=live)["ok"] is True
    assert again_held == [True], "上一次切号失败后，这一次没有重新持有互斥锁"
    assert not _lock_held_by_someone()


def test_switch_that_raises_releases_the_suspension(world, monkeypatch):
    live, tid = world.live, _task(world)
    executed: list = []
    _fake_run(monkeypatch, executed)
    _save_target(live)

    held = []

    def stop_probe(spec):
        held.append(_lock_held_by_someone())
        return True, "假关闭"
    def start_boom(spec):
        raise RuntimeError("拉起客户端时炸了")
    with pytest.raises(RuntimeError):
        _switch(stop_fn=stop_probe, start_fn=start_boom, live=live)
    assert held == [True], "切号进行中没有持有互斥锁"
    assert not _lock_held_by_someone(), "切号抛了异常，互斥锁却没放掉（会永久暂挂）"
    ts.scheduler._job(tid)
    assert executed == [(tid, "schedule")]


def test_snapshot_and_rollback_run_inside_the_mutex_too(world, monkeypatch):
    """建档 / 回滚同样改客户端现场：运行期间也持有互斥锁，结束就放。"""
    live, tid = world.live, _task(world)
    executed: list = []
    _fake_run(monkeypatch, executed)
    held = []

    def stop_probe(spec):
        held.append(_lock_held_by_someone())
        return True, "假关闭"
    def start_probe(spec):
        held.append(_lock_held_by_someone())
        return True, "假启动"
    _save_target(live)
    assert flow.save_current(KEY, "uidB", spec_of(live), stop_fn=stop_probe, start_fn=start_probe,
                             probe_fn=lambda s: FakeProbe("uidB"))["ok"] is True
    assert not _lock_held_by_someone()
    assert _switch(stop_fn=stop_probe, start_fn=start_probe, live=live)["ok"] is True     # 留下一份 last
    assert not _lock_held_by_someone()
    # 一键回滚：进程列表为空所以不关客户端，只在最后拉起一次
    assert flow.rollback(KEY, spec_of(live), stop_fn=stop_probe, start_fn=start_probe)["ok"] is True
    assert held == [True] * 5, f"建档 / 切换 / 回滚运行期间没持有互斥锁：{held}"
    ts.scheduler._job(tid)
    assert executed == [(tid, "schedule")]


# ================================================================ ③ 两个切号并发只允许一个

def test_two_concurrent_switches_let_only_one_through(world, monkeypatch):
    live = world.live
    _save_target(live)
    entered, release = threading.Event(), threading.Event()
    calls = {"first": [], "second": []}
    out = {}

    def first_stop(spec):
        calls["first"].append("stop")
        entered.set()
        release.wait(5)
        return True, "假关闭"
    def first_start(spec):
        calls["first"].append("start")
        return True, "假启动"
    worker = threading.Thread(target=lambda: out.setdefault("first", _switch(
        stop_fn=first_stop, start_fn=first_start, live=live)))
    worker.start()
    try:
        assert entered.wait(5), "第一个切号没走到关客户端这一步"
        second = _switch("uidB", stop_fn=lambda s: (calls["second"].append("stop") or (True, "假关闭")),
                         start_fn=lambda s: (calls["second"].append("start") or (True, "假启动")), live=live)
        assert second["ok"] is False, "第二个切号也切成了"
        assert second.get("code") == "switch_in_progress", second
        assert "正在进行" in second["message"]
        assert calls["second"] == [], f"被拒绝的切号不该碰客户端：{calls['second']}"
        assert _lock_held_by_someone(), "锁应该仍由第一个切号持有"
    finally:
        release.set()
        worker.join(10)
    assert worker.is_alive() is False
    assert out["first"]["ok"] is True and calls["first"] == ["stop", "start"]
    assert not _lock_held_by_someone(), "第一个切号结束后锁没放掉"
    # 第一个切完了：后面的切号照常放行，而且同样在互斥锁里跑
    again_held = []
    again = _switch(stop_fn=lambda s: (again_held.append(_lock_held_by_someone()) or (True, "假关闭")),
                    start_fn=lambda s: (True, "假启动"), live=live)
    assert again["ok"] is True and again_held == [True]


# ================================================================ ④ 进程重启后不会卡在永久暂挂

_CRASH_MID_SWITCH = r"""
import os, sys, time
sys.path.insert(0, sys.argv[1])
from app.switcher import mutex
with mutex.suspend("切换 模拟"):
    print("HELD", flush=True)
    time.sleep(1.5)
    os._exit(0)            # 进程在切号途中直接没了（崩溃 / 被杀 / 重启）：没有走 finally
"""


def test_restart_never_leaves_a_permanent_suspension(world, logrec, monkeypatch):
    from app.switcher import mutex
    tid = _task(world)
    executed: list = []
    _fake_run(monkeypatch, executed)
    env = {**os.environ, "AICTRL_DATA_DIR": str(config.DATA_DIR), "AICTRL_SEED": "0"}
    env.pop("AICTRL_ALLOW_DATA_RESET", None)
    proc = subprocess.Popen([sys.executable, "-c", _CRASH_MID_SWITCH, str(config.BASE_DIR)],
                            cwd=str(config.BASE_DIR), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True)
    try:
        line = proc.stdout.readline()
        if line.strip() != "HELD":
            _, err = proc.communicate(timeout=30)
            pytest.fail(f"子进程没能在切号途中持有互斥锁：{(err or line).strip()[-600:]}")
        assert mutex.suspended() is True, "另一个进程正在切号，这里应该看得到"
        ts.scheduler._job(tid)
        assert executed == [], "别的进程在切号，这里还是启动了一轮"
    finally:
        proc.communicate(timeout=30)
    assert proc.returncode == 0
    assert (Path(config.DATA_DIR) / LOCK_NAME).exists(), "锁文件应该还躺在数据目录里"
    assert mutex.suspended() is False, "持锁的进程已经没了，却还显示切号进行中（永久暂挂）"
    ts.scheduler._job(tid)
    assert executed == [(tid, "schedule")]


# ================================================================ 正在跑的一轮：等它结束，不打断

def _round_thread(order: list, entered: threading.Event, finish: threading.Event):
    from app.switcher import mutex

    def body():
        with mutex.job_round():
            order.append("round-start")
            entered.set()
            finish.wait(10)
            order.append("round-end")
    thread = threading.Thread(target=body, daemon=True)
    thread.start()
    return thread


def test_switch_waits_for_a_running_round_to_finish(world, monkeypatch):
    from app.switcher import mutex
    live = world.live
    _save_target(live)
    entered, finish, order = threading.Event(), threading.Event(), []
    monkeypatch.setattr(mutex, "DRAIN_WAIT_SECONDS", 5.0)
    thread = _round_thread(order, entered, finish)
    assert entered.wait(5)
    threading.Timer(0.4, finish.set).start()                  # 0.4 秒后那一轮自己跑完

    result = _switch(stop_fn=lambda s: (order.append("stop") or (True, "假关闭")),
                     start_fn=lambda s: (True, "假启动"), live=live)
    thread.join(5)
    assert result["ok"] is True
    assert order == ["round-start", "round-end", "stop"], f"没等正在跑的那一轮结束就动了客户端：{order}"


def test_switch_gives_up_waiting_after_the_limit_and_never_kills_the_round(world, logrec, monkeypatch):
    from app.switcher import mutex
    live = world.live
    _save_target(live)
    entered, finish, order = threading.Event(), threading.Event(), []
    monkeypatch.setattr(mutex, "DRAIN_WAIT_SECONDS", 0.3)
    thread = _round_thread(order, entered, finish)
    assert entered.wait(5)

    started = time.monotonic()
    result = _switch(stop_fn=lambda s: (order.append("stop") or (True, "假关闭")),
                     start_fn=lambda s: (True, "假启动"), live=live)
    elapsed = time.monotonic() - started
    finish.set()
    try:
        assert result["ok"] is True
        assert 0.3 <= elapsed < 5, f"等待时限没生效：{elapsed:.2f} 秒"
        assert order == ["round-start", "stop"], "那一轮还没结束，切号就动了客户端"
        assert not _lock_held_by_someone(), "切号结束后锁没放掉"
        assert any("仍有 1 轮" in m and "继续" in m for _, m in logrec), f"等不到那一轮结束时要留告警：{logrec}"
    finally:
        thread.join(5)
    assert thread.is_alive() is False and order[-1] == "round-end", "正在跑的那一轮被打断了"
