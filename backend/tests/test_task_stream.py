"""F12 后续：任务「立即执行」的实时进度——/api/tasks/{id}/run-stream 每出一条结果推一条（SSE）。

执行逻辑和同步接口是同一个 run_task（多了一个进度回调），所以这里除了事件顺序与字段，还对照同步接口的
结果、多用户下的 owner 作用域，以及客户端断开后的收尾（生成器被关、按 ASGI 协议报 http.disconnect 两种）。
平台一律走不出网的 Mock 适配器，不联网。
"""
import asyncio
import gc
import json
import os
import threading
from datetime import datetime

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.api import tasks as tasks_api
from app.db import init_db, reset_data
from app.main import app, build_app
from app.services import checkin_service as cs
from app.services import settings
from app.services import task_service as ts

DEMO = {"points": 100, "signin_points": 10}
BUSY = "任务正在运行，等上一次跑完再试"


@pytest.fixture(autouse=True)
def settle_leaked_streams():
    """ASGI 断开路径不关生成器、等垃圾回收（见 api/tasks.py 的 _TaskStreamResponse）。这里每个用例结束前主动回收一次，
    让 leaked 的流式生成器在自己用例的末尾（主线程、没有开着的事务）收尾——否则它会在后面某个用例里被循环 GC 回收，
    落在哪个线程全看分配计数：落在执行线程的事务窗口里，finally 里的 mark_interrupted 就在人家的事务里再开事务，
    报「cannot start a transaction within a transaction」（PytestUnraisableExceptionWarning）。"""
    yield
    gc.collect()


@pytest.fixture(autouse=True)
def no_real_retry_jobs(monkeypatch):
    """测试里调度器是跑着的：补跑作业只记下来，不真的挂（挂上去的作业会在别的用例的数据上触发）。"""
    calls = []
    monkeypatch.setattr(ts.scheduler, "schedule_retry",
                        lambda task_id, when: calls.append(("schedule" if when else "cancel", task_id, when)))
    monkeypatch.setattr(ts.scheduler, "_add_retry_job", lambda task_id, when: calls.append(("add", task_id, when)))
    return calls


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


@pytest.fixture()
def clock(monkeypatch):
    """固定"现在"：补跑时间算的都是相对这个时刻，done 里的 retry_at 才能逐字比对。"""
    now = {"t": datetime(2026, 12, 19, 8, 0, 0)}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    return now


def add(alias, cred=None, platform="doubao", status="active"):
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": status,
        "credential_ref": security.encrypt(json.dumps({**DEMO, "mock": True, **(cred or {})})),
        "created_at": db.now()})


def make_task(actions, name="测试任务", client=None):
    """走接口建任务（和面板一样）；动作不合法的（未知动作）直接落库。"""
    if client is not None:
        r = client.post("/api/tasks", json={"name": name, "cron": "0 8 * * *", "adapter_actions": actions})
        assert r.status_code == 200, r.text
        return r.json()
    return {"id": db.insert("tasks", {"name": name, "cron": "0 8 * * *", "enabled": 1,
                                      "adapter_actions": json.dumps(actions), "created_at": db.now()})}


def checkin_all(**extra):
    return {"platform": "all", "action": "checkin", **extra}


def stream(client, task_id, headers=None):
    r = client.post(f"/api/tasks/{task_id}/run-stream", headers=headers)
    assert r.status_code == 200, r.text
    return r, [json.loads(line[5:]) for line in r.text.split("\n\n") if line.startswith("data:")]


def brief(event):
    """一条结果里要和同步接口对照的部分。"""
    return (event["alias"], event["action"], event["target"], event["result"], event["gained_points"], event["message"])


# ---------------------------------------------------------------- 事件的顺序与字段
def test_stream_reports_each_account_as_it_finishes(client, clock, no_real_retry_jobs):
    a, b, c = add("小A"), add("失败号", {"fail": True}), add("失效号", {"no_session": True})
    task = make_task([checkin_all()], client=client)
    r, events = stream(client, task["id"])
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache" and r.headers["x-accel-buffering"] == "no"
    assert [e["type"] for e in events] == ["start", "running", "result", "running", "result", "running", "result", "done"]

    start = events[0]
    assert (start["task_id"], start["name"], start["kind"], start["step"], start["total"]) == (
        task["id"], "测试任务", "schedule", 0, 3)
    assert start["queue"] == [{"key": f"0:{a}", "index": 0, "id": a, "alias": "小A", "platform": "doubao", "action": "checkin",
                               "action_name": "签到"},
                              {"key": f"0:{b}", "index": 0, "id": b, "alias": "失败号", "platform": "doubao", "action": "checkin",
                               "action_name": "签到"},
                              {"key": f"0:{c}", "index": 0, "id": c, "alias": "失效号", "platform": "doubao", "action": "checkin",
                               "action_name": "签到"}]
    assert events[1] == {"type": "running", "key": f"0:{a}", "index": 0, "id": a, "alias": "小A", "platform": "doubao",
                         "action": "checkin", "action_name": "签到"}
    # state 是 F13 的七态（和账号页徽标同一套文字），outcome 是任务这一层的结论；不带 detail，只抽出 actionable
    assert events[2] == {"type": "result", "key": f"0:{a}", "unit": 0, "units": 1, "index": 0, "id": a, "alias": "小A",
                         "platform": "doubao", "action": "checkin", "action_name": "签到", "target": "",
                         "target_name": "签到", "state": "ok", "state_kind": "ok", "state_text": "已签", "retry_at": None,
                         "outcome": "done", "result": "ok", "code": "", "ok": True,
                         "gained_points": 10, "message": "签到成功", "skipped": False, "attempts": 1, "actionable": False}
    # 失败原因如实带出来：模拟失败（会进补跑阶梯，所以是待补跑）/ 登录失效（要人处理；失效号跑完就被标成 expired）
    assert (events[4]["state"], events[4]["outcome"], events[4]["result"], events[4]["ok"], events[4]["message"]) == (
        "failed", "pending", "failed", False, "模拟签到失败")
    assert (events[6]["state"], events[6]["state_text"], events[6]["outcome"], events[6]["result"],
            events[6]["message"]) == ("no_session", "令牌失效", "fail", "no_session", "登录态失效")
    assert events[6]["gained_points"] == 0
    # 汇总和同步接口一个口径：模拟失败的那项进补跑阶梯（5 分钟后），登录失效的不补
    assert events[-1] == {"type": "done", "task_id": task["id"], "run_id": start["run_id"], "status": "partial",
                          "ok": 1, "failed": 2, "total": 3, "pending": 1, "skipped": 0,
                          "retry_at": "2026-12-19T08:05:00"}
    assert db.one("SELECT retry_at, retry_step FROM tasks WHERE id = ?", (task["id"],))[:] == (
        "2026-12-19T08:05:00", 1)
    assert no_real_retry_jobs[-1] == ("schedule", task["id"], datetime(2026, 12, 19, 8, 5))   # 补跑照常排上
    run = client.get(f"/api/tasks/{task['id']}/runs").json()[0]
    assert (run["status"], run["retry_at"], run["finished_at"]) == (
        "partial", "2026-12-19T08:05:00", "2026-12-19T08:00:00.000000")
    # 日志和同步执行同一口径；Mock 失败没有平台冷却时间（retry_after=0），所以 WAIT 行不带「N 分钟后可再试」，
    # 几点补跑由阶梯决定，写在最后一行
    # 2026-12-28 起失败行尾部带「属于哪一层 + 结果码」（耗时只进 unit，不进日志，两次运行才可比）
    assert [line.split("] ", 1)[1] for line in run["log"].splitlines()] == [
        "开始任务: 测试任务", "[OK] 小A/doubao 签到: 签到成功（+10）",
        "[WAIT] 失败号/doubao 签到: 模拟签到失败，临时失败（按补跑阶梯再试）",
        "[FAIL] 失效号/doubao 签到: 登录态失效，需重新登录（补跑不会变）",
        # 2026-12-28 三态口径：需人工的项（登录失效）单列一句，不并进「失败」里
        "完成: 成功1 失败2 共3，需你处理 1 项（不补跑）", "待补跑 1 项：08:05 做第 1/4 次补跑"]


def test_stream_follows_the_actions_and_skips_accounts_that_dropped_out(client, clock_before_deadline):
    """多个动作按顺序各推各的；签到时登录失效的账号，后面的动作不再轮到它（和同步执行一致）。"""
    # 整轮结论按三态口径落：有失败项、但今天还有补跑机会 → partial。过了 22:00 补跑截止
    # plan_retry 必然返回 None、retry_at 为空，整轮就如实落 failed。这条用例锁的是
    # 「动作顺序 / 掉线账号不再轮到」与汇总口径，与几点跑无关，所以把时刻固定在当天 09:00
    # （截止之前）；否则每天 22:00 之后跑必红（2026-12-29 23:5x 实测）。
    a, b, c = add("小A"), add("失败号", {"fail": True}), add("失效号", {"no_session": True})
    task = make_task([checkin_all(), {"platform": "all", "action": "balance_sync"}], client=client)
    _, events = stream(client, task["id"])
    assert [e["key"] for e in events if e["type"] == "running"] == [f"0:{a}", f"0:{b}", f"0:{c}", f"1:{a}", f"1:{b}"]
    assert events[0]["total"] == 6                                  # 预估队列里还有失效号的那一行
    syncs = [e for e in events if e["type"] == "result" and e["action"] == "balance_sync"]
    assert [(e["id"], e["outcome"], e["state_text"], e["gained_points"], e["message"]) for e in syncs] == [
        (a, "done", "已完成", 0, "余额查询成功"), (b, "done", "已完成", 0, "余额查询成功")]
    done = events[-1]
    assert (done["ok"], done["failed"], done["total"], done["status"]) == (3, 2, 5, "partial")


def test_stream_covers_global_actions_sub_items_and_whole_action_failures(client):
    account = add("演示号")
    task = make_task([
        {"platform": "all", "action": "expire_check"},                 # 不针对单个账号：占一行
        {"platform": "all", "action": "balance_sync"},
        {"platform": "doubao", "action": "growth"},                    # 一个账号出 10 条子项
        {"platform": "all", "action": "teleport"},                     # 未知动作（老库里的任务才会有）
        {"platform": "trae", "action": "checkin"},                     # 没有匹配的账号
    ])
    _, events = stream(client, task["id"])
    assert [q["key"] for q in events[0]["queue"]] == ["0:global", f"1:{account}", f"2:{account}"]
    assert [q["index"] for q in events[0]["queue"]] == [0, 1, 2]        # 第几个动作：执行时才冒出来的行靠它插回原位
    assert events[0]["queue"][0] == {"key": "0:global", "index": 0, "id": None, "alias": "全部账号", "platform": "",
                                     "action": "expire_check", "action_name": "过期检查"}
    running = [e for e in events if e["type"] == "running"]
    assert [(e["key"], e["action_name"]) for e in running] == [
        ("0:global", "过期检查"), (f"1:{account}", "刷新余额"), (f"2:{account}", "成长中心")]
    results = [e for e in events if e["type"] == "result"]
    assert results[0]["key"] == "0:global"
    assert (results[0]["state"], results[0]["state_text"], results[0]["outcome"], results[0]["message"]) == (
        "ok", "已完成", "done", "紧急0 预警0")
    growth = [e for e in results if e["action"] == "growth"]
    assert [e["unit"] for e in growth] == list(range(10))               # 一个账号 × 动作一个 key，子项按 unit 编号
    assert {e["units"] for e in growth} == {10}                        # 一共几条：面板据此知道这一组收齐了没有
    assert {e["key"] for e in growth} == {f"2:{account}"}
    assert (growth[0]["target"], growth[0]["target_name"], growth[0]["gained_points"], growth[0]["state_text"]) == (
        "tasks", "任务领奖", 15, "已完成")
    # 「只查不做」查到了可做的事：结果是 already，带 actionable 让面板标成「只查未做」
    dry = next(e for e in growth if e["target"] == "makeup_card")
    assert (dry["result"], dry["state"], dry["outcome"], dry["ok"], dry["actionable"]) == (
        "already", "ok", "done", True, True)
    # 未知动作 / 无匹配账号：不是某个账号的结果，也各占一行（带 index），和汇总里的计数对得上
    assert results[-2:] == [
        {"type": "result", "key": "3:-", "unit": 0, "units": 1, "index": 3, "id": None, "alias": "", "platform": "",
         "action": "teleport", "action_name": "teleport", "target": "", "target_name": "teleport",
         "state": "failed", "state_kind": "failed", "state_text": "失败", "retry_at": None,
         "outcome": "fail", "result": "failed", "code": "", "ok": False,
         "gained_points": 0, "message": "未知动作：teleport", "skipped": False, "attempts": 1, "actionable": False},
        {"type": "result", "key": "4:-", "unit": 0, "units": 1, "index": 4, "id": None, "alias": "", "platform": "trae",
         "action": "checkin", "action_name": "签到", "target": "", "target_name": "签到",
         "state": "failed", "state_kind": "failed", "state_text": "失败", "retry_at": None,
         "outcome": "fail", "result": "failed", "code": "", "ok": False,
         "gained_points": 0, "message": "无匹配账号: platform=trae account_id=None", "skipped": False,
         "attempts": 1, "actionable": False}]
    done = events[-1]
    assert (done["status"], done["ok"], done["failed"], done["total"]) == ("partial", 12, 2, 14)
    assert len(results) == done["total"] and sum(1 for e in results if e["ok"]) == done["ok"]
    assert "aborted" not in done


def test_stream_reports_a_broken_expiry_check_as_a_failed_row(client, monkeypatch):
    """过期检查的通知没发出去：这一行如实是失败（不是某个账号的结果，但计入汇总）。"""
    add("演示号")
    monkeypatch.setattr(cs, "check_expiries", lambda **kw: {
        "critical": [], "warn": [], "cred_expiring": [],
        "channels": {"email": {"status": "failed", "message": "SMTP 连不上"}}})
    _, events = stream(client, make_task([{"platform": "all", "action": "expire_check"}], client=client)["id"])
    result = events[2]
    assert (result["key"], result["alias"], result["state"], result["state_text"], result["outcome"], result["ok"],
            result["message"]) == ("0:global", "全部账号", "failed", "失败", "fail", False, "通知没发出去 email：SMTP 连不上")
    assert (events[-1]["status"], events[-1]["failed"], events[-1]["total"]) == ("failed", 1, 1)


def test_stream_events_match_what_the_sync_run_returns(client, clock):
    """同一条执行路径：流式推出来的结果 = 同步接口返回的结果，done = 同步接口的汇总。"""
    def seed():
        reset_data()
        return [add("小A"), add("失败号", {"fail": True}), add("失效号", {"no_session": True})]

    actions = [checkin_all(), {"platform": "all", "action": "balance_sync"}, {"platform": "doubao", "action": "growth"}]
    seed()
    sync = client.post(f"/api/tasks/{make_task(actions, client=client)['id']}/run").json()["data"]
    seed()
    task = make_task(actions, client=client)
    _, events = stream(client, task["id"])
    done = events[-1]
    keys = ("status", "ok", "failed", "total", "pending", "skipped")
    assert {k: done[k] for k in keys} == {k: sync[k] for k in keys}
    assert (done["retry_at"] is None) == (sync["retry_at"] is None) and done["retry_at"]   # 失败的那项排了补跑
    assert [brief(e) for e in events if e["type"] == "result"] == [brief(u) for u in sync["results"]]
    # 落库的运行记录和同步那次一样：状态已结束、明细齐全、日志同一口径
    run = client.get(f"/api/tasks/{task['id']}/runs").json()[0]
    assert (run["status"], run["kind"], run["finished_at"] is not None) == (sync["status"], "schedule", True)
    assert [brief(u) for u in run["results"]] == [brief(u) for u in sync["results"]]
    assert [line.split("] ", 1)[1] for line in run["log"].splitlines()] == [
        line.split("] ", 1)[1] for line in sync["log"].splitlines()]


def test_stream_waits_between_accounts_like_the_plain_run(client, monkeypatch):
    for alias in ("小A", "小B", "小C"):
        add(alias)
    settings.update({"checkin_jitter_seconds": 3})
    waits = []
    monkeypatch.setattr(cs, "_sleep", waits.append)           # 不真的等，只记下等了几秒
    _, events = stream(client, make_task([checkin_all()], client=client)["id"])
    assert events[-1]["ok"] == 3
    assert len(waits) == 2 and all(1 <= s <= 3 for s in waits)    # 只在账号之间等，最后一个之后不等


def test_stream_text_carries_no_credentials(client):
    account = add("演示号", {"signin_points": 10, "access_token": "SECRET-MARK-DO-NOT-LEAK"})
    r, events = stream(client, make_task([checkin_all(), {"platform": "all", "action": "balance_sync"}],
                                         client=client)["id"])
    assert events[-1]["ok"] == 2 and "SECRET-MARK" not in r.text


# ---------------------------------------------------------------- 同步接口不受影响
def test_sync_run_does_not_plan_or_stream(client, monkeypatch):
    """同步接口不传回调：不预估队列、返回里没有 aborted，和原来一样。"""
    add("小A"), add("小B")
    task = make_task([checkin_all()], client=client)

    def unplanned(*args, **kwargs):
        raise AssertionError("同步执行不该去预估进度队列")

    monkeypatch.setattr(ts, "_plan", unplanned)
    r = client.post(f"/api/tasks/{task['id']}/run").json()
    assert r["ok"] is True and r["message"] == "执行完成：success"
    assert set(r["data"]) == {"task_id", "status", "ok", "failed", "total", "pending", "skipped", "kind", "step",
                              "retry_at", "results", "log", "run_id"}
    assert ts.run_task(task["id"], wait=True)["status"] == "success"      # 定时 / 补跑那条路径照常可用


# ---------------------------------------------------------------- 出错与冲突
def test_stream_refuses_with_409_while_the_task_is_already_running(client):
    """和 POST /run 一样：同一个任务正在跑就回 409 的 JSON，不开流、不建运行记录。"""
    task = make_task([checkin_all()], client=client)
    lock = ts._task_lock(task["id"])
    lock.acquire()
    try:
        r = client.post(f"/api/tasks/{task['id']}/run-stream")
    finally:
        lock.release()
    assert r.status_code == 409 and r.json() == {"detail": BUSY}
    assert r.headers["content-type"].startswith("application/json")
    assert db.scalar("SELECT COUNT(*) FROM task_runs") == 0


def test_stream_reports_busy_when_another_run_slips_in_after_the_check(client, monkeypatch):
    """开流前查的时候没在跑、真正开跑时撞上的（另一个请求刚好先进去）：流里回一条 busy 就结束。"""
    def late(*args, **kwargs):
        raise ts.TaskBusy(0)

    monkeypatch.setattr(tasks_api, "run_task", late)
    _, events = stream(client, make_task([checkin_all()], client=client)["id"])
    assert events == [{"type": "busy", "message": BUSY}]
    assert db.scalar("SELECT COUNT(*) FROM task_runs") == 0


def test_stream_reports_an_unexpected_error_as_an_event(client, monkeypatch):
    add("小A")
    task = make_task([checkin_all()], client=client)

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(ts, "_run", boom)
    _, events = stream(client, task["id"])
    assert events == [{"type": "error", "message": "RuntimeError: boom"}]


def test_stream_404_for_a_missing_task(client):
    assert client.post("/api/tasks/999999/run-stream").status_code == 404
    assert client.post("/api/tasks/abc/run-stream").status_code == 404


# ---------------------------------------------------------------- 客户端断开后的收尾
def _stream_thread(task_id):
    """等工作线程结束（它可能已经结束——断开得早的时候收尾比断言还快）。"""
    thread = next((t for t in threading.enumerate() if t.name == f"aic-task-stream-{task_id}"), None)
    if thread is not None:
        thread.join(timeout=15)
        assert not thread.is_alive(), "流式执行的工作线程没有结束"


def _gate_on(monkeypatch, account_id):
    """让某个账号的签到卡在闸门上，直到测试放行；记下真正跑过的账号，并在它跑完时置 finished。"""
    gate, entered, finished, ran = threading.Event(), threading.Event(), threading.Event(), []
    real = cs.run_checkin

    def gated(aid):
        ran.append(aid)
        if aid == account_id:
            entered.set()
            assert gate.wait(timeout=15), "测试没有放行"
        out = real(aid)
        if aid == account_id:
            finished.set()
        return out

    monkeypatch.setattr(cs, "run_checkin", gated)
    return gate, entered, ran, finished


def _assert_run_wrapped_up(task_id, status, aliases):
    """断开之后的收尾：运行记录已结束（不是「运行中」）、明细是跑过的那些、任务锁已放、补跑 / 告警照常走完。"""
    run = db.one("SELECT * FROM task_runs WHERE task_id = ?", (task_id,))
    assert run["status"] == status and run["finished_at"] is not None
    assert [u["alias"] for u in json.loads(run["results_json"])] == aliases
    assert db.scalar("SELECT COUNT(*) FROM task_runs WHERE status = 'running'") == 0
    assert db.one("SELECT last_run FROM tasks WHERE id = ?", (task_id,))["last_run"] is not None
    assert not ts.task_running(task_id)
    return run


def test_closing_the_generator_finishes_the_current_item_then_stops(client, monkeypatch):
    """生成器被关掉（finally 里置取消标记）：手上的那一项跑完就停，没轮到的不执行；
    运行记录落成已结束（不是一直「运行中」），任务锁释放，同一个任务马上能再跑。"""
    a, b, c = add("小A"), add("小B"), add("小C")
    gate, entered, ran, _ = _gate_on(monkeypatch, b)
    task = make_task([checkin_all()], client=client)

    events = tasks_api._stream_events(task["id"], threading.Event())
    for text in events:
        event = json.loads(text[5:])
        if event["type"] == "running" and event["id"] == b:
            break
    assert entered.wait(timeout=15)                                  # 小B 正在跑（卡在闸门上）
    events.close()
    gate.set()
    _stream_thread(task["id"])

    assert ran == [a, b]                                              # 小C 没有执行
    run = _assert_run_wrapped_up(task["id"], "partial", ["小A", "小B"])   # 跑了的都成功，但没跑完：不算全部完成
    assert [line.split("] ", 1)[1] for line in run["log"].splitlines()][-2:] == [
        "[ABORT] 客户端断开连接，任务中止：已执行 2 项，后面的没有执行", "完成: 成功2 失败0 共2（已中止）"]
    assert db.scalar("SELECT COUNT(*) FROM checkin_records") == 2
    assert ts.run_task(task["id"])["status"] == "success"             # 锁已经放掉
    assert db.scalar("SELECT COUNT(*) FROM task_runs WHERE status = 'running'") == 0


def test_disconnect_reported_over_asgi_stops_before_the_next_item(client, monkeypatch):
    """浏览器断开时服务端实际走到的路径：按 ASGI 协议驱动整个应用（和 uvicorn 一样报 spec 2.3），
    小B 正在跑的时候 receive 报 http.disconnect。Starlette 这时只是取消流任务、随即返回，并不去关
    生成器，所以取消标记要由响应层自己盯着 receive 来置——小B 跑完就停，小C 不执行，运行记录照常收尾。

    断开的时机落在「小B 已经在跑」上，靠的是两条真实信号，不靠等待时长也不靠谁先抢到：
      1) 小B 那条 running 分片要等 entered（run_checkin 里置的）才写出去。运行侧的顺序是「报 running →
         错峰等待 → emit.check() 看断开」，所以「running 已经写出去」推不出「这一项会执行」；反过来，
         进了 run_checkin 就是实打实在跑，断开只能落在它执行中间。
      2) 这条分片写出去的同一刻报 http.disconnect：Starlette 的流任务平时堵在取下一条事件上（anyio 的
         线程调用带 shield，这时取消要等线程回来），只有在一条分片刚写完、正要取下一条的那个检查点上
         才收得到取消——所以断开就钉在写这一条的时刻，收场是确定的。
    小B 之后卡在闸门上，测试放行之前没有任何东西能推进流程，于是「断开之后不再处理下一条」可复现。
    """
    a, b, c = add("小A"), add("小B"), add("小C")
    gate, entered, ran, _ = _gate_on(monkeypatch, b)
    task = make_task([checkin_all()], client=client)
    sent = []

    async def scenario():
        gone = asyncio.Event()
        calls = {"n": 0}

        async def receive():
            calls["n"] += 1
            if calls["n"] == 1:                                       # 请求体
                return {"type": "http.request", "body": b"", "more_body": False}
            await gone.wait()                                         # 之后 Starlette 一直在等断开通知
            return {"type": "http.disconnect"}                        # 浏览器关掉了连接

        async def send(message):
            body = (message.get("body") or b"").decode()
            # 小B 的「开始」：等它真的进了 run_checkin（entered 是闸门里的真实信号）再写出去，
            # 于是「这一条到了连接上」= 「小B 正在执行」，而不是「可能还没开始」
            starting_b = (message["type"] == "http.response.body" and f'"id": {b},' in body
                          and '"running"' in body)
            if starting_b:
                assert await asyncio.to_thread(entered.wait, 15), "小B 没有进 run_checkin"
            sent.append(message)
            if starting_b:
                gone.set()                                            # 写出去的同一刻断开：小B 已经在跑，还没跑完

        path = f"/api/tasks/{task['id']}/run-stream"
        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
                 "method": "POST", "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
                 "root_path": "", "headers": [(b"host", b"testserver"), (b"content-type", b"application/json")],
                 "client": ("127.0.0.1", 50000), "server": ("testserver", 80)}
        await app(scope, receive, send)
        worker = next((t for t in threading.enumerate() if t.name == f"aic-task-stream-{task['id']}"), None)
        assert worker is not None and worker.is_alive(), "响应收场时小B 应该还在跑（断开落在它执行中）"
        gate.set()                                                    # 现在放小B：它跑完就停，小C 不执行

    asyncio.run(scenario())
    assert sent[0]["status"] == 200
    types = [json.loads(m["body"][5:])["type"] for m in sent if m["type"] == "http.response.body"]
    assert types == ["start", "running", "result", "running"]          # 流在小B 执行中断掉，后面的没有再写
    _stream_thread(task["id"])
    assert ran == [a, b]                                              # 小B 是在断开之后才跑完的，小C 没有执行
    run = _assert_run_wrapped_up(task["id"], "partial", ["小A", "小B"])
    assert "任务中止：已执行 2 项" in run["log"] and db.scalar("SELECT COUNT(*) FROM checkin_records") == 2


def test_closing_the_stream_before_the_first_item_leaves_a_finished_failed_run(client, monkeypatch):
    """断开发生在第一项正要开始时：一项都不执行，运行记录落成「未完成」并写明是中止，不是「运行中」也不是成功。"""
    add("小A"), add("小B")
    gate, entered = threading.Event(), threading.Event()
    real = ts._running_event

    def held(*args):                        # 第一项正要开始：卡在这里，等测试把流关掉
        entered.set()
        assert gate.wait(timeout=15), "测试没有放行"
        return real(*args)

    monkeypatch.setattr(ts, "_running_event", held)
    task = make_task([checkin_all()], client=client)
    events = tasks_api._stream_events(task["id"], threading.Event())
    assert json.loads(next(events)[5:])["type"] == "start"
    assert entered.wait(timeout=15)
    events.close()
    gate.set()
    _stream_thread(task["id"])
    assert db.scalar("SELECT COUNT(*) FROM checkin_records") == 0     # 一项都没执行
    run = _assert_run_wrapped_up(task["id"], "failed", [])
    assert [line.split("] ", 1)[1] for line in run["log"].splitlines()][-2:] == [
        "[ABORT] 客户端断开连接，任务中止：已执行 0 项，后面的没有执行", "完成: 成功0 失败0 共0（已中止）"]


def test_disconnect_during_the_stagger_wait_skips_that_item(client, monkeypatch):
    """错峰等待期间断开：等完发现客户端没了，这一项不再执行（它还没开始，不算"手上的"），再往后也不跑。"""
    a, b, c = add("小A"), add("小B"), add("小C")
    settings.update({"checkin_jitter_seconds": 3})
    gate, entered, ran, calls = threading.Event(), threading.Event(), [], {"n": 0}
    real = cs.run_checkin

    def sleeping(seconds):                       # 第二次等待 = 小A 跑完之后、小B 开始之前：卡在这里
        calls["n"] += 1
        if calls["n"] == 2:
            entered.set()
            assert gate.wait(timeout=15), "测试没有放行"

    monkeypatch.setattr(cs, "_sleep", sleeping)
    monkeypatch.setattr(cs, "run_checkin", lambda aid: (ran.append(aid), real(aid))[1])
    task = make_task([checkin_all()], client=client)
    events = tasks_api._stream_events(task["id"], threading.Event())
    for text in events:
        event = json.loads(text[5:])
        if event["type"] == "running" and event["id"] == b:
            break
    assert entered.wait(timeout=15)              # 小B 的「开始」已经报出去了，正要等一个错峰周期
    events.close()                               # 这时客户端断开
    gate.set()
    _stream_thread(task["id"])
    assert ran == [a]                            # 等完发现断开了：小B、小C 都没有执行
    _assert_run_wrapped_up(task["id"], "partial", ["小A"])


def test_an_aborted_run_still_schedules_the_retry_of_what_is_pending(client, monkeypatch, clock):
    """中止不影响已经跑出来的结论：待补跑的照常排上、日志和汇总都对得上（被停掉的只是后面没执行的部分）。"""
    a, b, c = add("小A"), add("失败号", {"fail": True}), add("小C")
    gate, entered, ran, _ = _gate_on(monkeypatch, b)
    task = make_task([checkin_all()], client=client)
    events = tasks_api._stream_events(task["id"], threading.Event())
    for text in events:
        event = json.loads(text[5:])
        if event["type"] == "running" and event["id"] == b:
            break
    assert entered.wait(timeout=15)
    events.close()
    gate.set()
    _stream_thread(task["id"])
    assert ran == [a, b]
    run = _assert_run_wrapped_up(task["id"], "partial", ["小A", "失败号"])
    assert "完成: 成功1 失败1 共2（已中止）" in run["log"] and "待补跑 1 项" in run["log"]
    assert db.one("SELECT retry_step FROM tasks WHERE id = ?", (task["id"],))["retry_step"] == 1


def test_only_an_aborted_run_carries_the_aborted_key(client):
    """进度回调抛 TaskAborted = 客户端断开：那一次的汇总带 aborted；同步 / 定时那条路径永远不带这个键。"""
    first, second = add("小A"), add("小B")
    task = make_task([checkin_all()], client=client)

    def gone(event):
        if event["type"] == "running" and event["id"] == second:
            raise ts.TaskAborted()

    out = ts.run_task(task["id"], progress=gone)
    assert (out["aborted"], out["status"], out["ok"], out["total"]) == (True, "partial", 1, 1)
    assert [row["account_id"] for row in db.all("SELECT account_id FROM checkin_records")] == [first]

    reset_data()
    add("小A"), add("小B")
    out = ts.run_task(make_task([checkin_all()])["id"])
    assert "aborted" not in out and (out["status"], out["ok"], out["total"]) == ("success", 2, 2)


def test_second_run_of_the_day_reports_what_was_skipped(client):
    """当天再跑一遍：已有结论的项照常推一条（already + skipped，积分不再显示），不能因为签到记录的形状
    和动作记录不一样就出错（曾经在这里 KeyError，流在第一个账号后就断了）。"""
    a, b = add("小A"), add("小B")
    task = make_task([checkin_all(), {"platform": "all", "action": "growth"}], client=client)
    stream(client, task["id"])
    _, events = stream(client, task["id"])
    assert "error" not in [e["type"] for e in events]
    results = [e for e in events if e["type"] == "result"]
    assert [(e["id"], e["action"], e["result"], e["skipped"], e["outcome"]) for e in results[:2]] == [
        (a, "checkin", "already", True, "done"), (b, "checkin", "already", True, "done")]
    assert results[0]["message"] == "今日已签到（幂等跳过）" and results[0]["gained_points"] == 0
    assert (events[-1]["skipped"], events[-1]["ok"], events[-1]["total"], events[-1]["status"]) == (12, 22, 22, "success")


# ---------------------------------------------------------------- 结果徽标：F13 的七态
def _fake_checkin(monkeypatch, patched):
    """把指定账号的签到结果换成给定的（限流、待确认、没到开窗时间…），其余账号照常跑。
    形状和 cs.run_checkin 的返回一致：任务这边会把它并成动作结果（account_id / alias / platform 都要有）。"""
    real = cs.run_checkin

    def run(account_id):
        extra = patched.get(account_id)
        if not extra:
            return real(account_id)
        account = cs.get_account(account_id)
        return {"account_id": account_id, "alias": account["alias"] if account else "",
                "platform": account["platform"] if account else "",
                "gained_points": 0, "attempts": 1, **extra}

    monkeypatch.setattr(cs, "run_checkin", run)


def test_stream_results_carry_the_same_seven_state_badges_as_the_account_page(client, clock, monkeypatch):
    """进度弹窗里的结果徽标和账号页、批量签到弹窗是同一套七态文字（services/result_state.py）：
    限流带还剩几分钟、待确认带几分钟后复核、登录失效是「令牌失效」，retry_at 是到点时间（面板据此倒数）。
    签到成了叫「已签」，签到以外的动作（刷新余额）成了叫「已完成」——同一个 ok 态，叫法跟着动作走。"""
    limited, unconfirmed, broken, fine = add("限流的"), add("待确认的"), add("失效号", {"no_session": True}), add("正常号")
    _fake_checkin(monkeypatch, {
        limited: {"result": "cooldown", "code": "429", "retry_after": 300, "message": "被限流"},
        unconfirmed: {"result": "cooldown", "code": "unconfirmed", "retry_after": 120, "message": "读不到结果"},
    })
    task = make_task([checkin_all(), {"platform": "all", "action": "balance_sync"}], client=client)
    _, events = stream(client, task["id"])
    got = {e["key"]: e for e in events if e["type"] == "result"}
    assert (got[f"0:{limited}"]["state"], got[f"0:{limited}"]["state_kind"], got[f"0:{limited}"]["state_text"],
            got[f"0:{limited}"]["retry_at"], got[f"0:{limited}"]["outcome"]) == (
        "limited", "limited", "限流 5 分钟", "2026-12-19T08:05:00", "pending")
    assert (got[f"0:{unconfirmed}"]["state"], got[f"0:{unconfirmed}"]["state_text"],
            got[f"0:{unconfirmed}"]["retry_at"]) == ("unconfirmed", "待确认（2 分钟后复核）", "2026-12-19T08:02:00")
    assert (got[f"0:{broken}"]["state"], got[f"0:{broken}"]["state_text"], got[f"0:{broken}"]["outcome"],
            got[f"0:{broken}"]["retry_at"]) == ("no_session", "令牌失效", "fail", None)
    assert (got[f"0:{fine}"]["state"], got[f"0:{fine}"]["state_text"], got[f"0:{fine}"]["outcome"]) == (
        "ok", "已签", "done")
    balance = got[f"1:{fine}"]                                     # 失效号签到后就被标成 expired，刷新余额不再轮到它
    assert (balance["action"], balance["state"], balance["state_text"], balance["outcome"], balance["retry_at"]) == (
        "balance_sync", "ok", "已完成", "done", None)
    assert got[f"1:{limited}"]["outcome"] == "done"               # 限流只影响签到，刷新余额照常
    assert "detail" not in got[f"0:{fine}"]                       # 明细不进事件，只抽出面板要用的 actionable


def test_stream_reports_the_platform_window_time_and_schedules_the_retry_after_it(client, clock, monkeypatch):
    """F14：平台说还没到开窗时间（checkin_after 是绝对时刻）。徽标是「未开窗 …」而不是「限流」，
    汇总里的补跑时间取阶梯、冷却、开窗三者里最晚的那个——流式执行和同步执行走的是同一段 plan_retry。"""
    account = add("早到号")
    _fake_checkin(monkeypatch, {account: {
        "result": "cooldown", "code": "window_closed", "retry_after": 7500, "message": "活动 10:05 才开始",
        "checkin_after": "2026-12-19T10:05:00"}})
    task = make_task([checkin_all()], client=client)
    _, events = stream(client, task["id"])
    result = events[2]
    assert (result["state"], result["state_kind"], result["state_text"], result["retry_at"], result["outcome"]) == (
        "limited", "window", "未开窗 2 小时 5 分钟", "2026-12-19T10:05:00", "pending")
    assert (events[-1]["pending"], events[-1]["retry_at"]) == (1, "2026-12-19T10:05:00")   # 阶梯第一档是 5 分钟，取更晚的开窗时刻
    assert db.one("SELECT retry_at FROM tasks WHERE id = ?", (task["id"],))["retry_at"] == "2026-12-19T10:05:00"
    assert "10:05 开窗后补跑" in client.get(f"/api/tasks/{task['id']}/runs").json()[0]["log"]


def test_done_text_only_renames_the_ok_badge():
    """result_state 多了一个只管 ok 态叫什么的参数：不传时和原来一样（账号页仍是「已签」），其余状态不受影响。"""
    from app.services import result_state as rs

    assert rs.describe("ok") == {"state": "ok", "kind": "ok", "text": "已签", "retry_after": 0, "retry_at": None}
    assert rs.label("ok") == "已签" and rs.label("ok", done_text="已完成") == "已完成"
    done = datetime(2026, 12, 19, 8, 0, 0)
    assert rs.describe("cooldown", "429", 300, done_text="已完成", now=done) == {
        "state": "limited", "kind": "limited", "text": "限流 5 分钟", "retry_after": 300, "retry_at": "2026-12-19T08:05:00"}
    assert rs.describe("no_session", done_text="已完成")["text"] == "令牌失效"


def test_a_broken_progress_event_does_not_take_the_run_down(client, monkeypatch):
    """进度是附带品：拼事件出了错只记一条运行日志，任务照常跑完、结果照常落库。"""
    add("小A"), add("小B")
    task = make_task([checkin_all()], client=client)
    real = ts._unit_event

    def flaky(unit, index, number, units=1):
        if unit["alias"] == "小A":
            raise KeyError("retry_after")
        return real(unit, index, number, units)

    monkeypatch.setattr(ts, "_unit_event", flaky)
    _, events = stream(client, task["id"])
    assert [e["type"] for e in events] == ["start", "running", "running", "result", "done"]
    assert (events[-1]["ok"], events[-1]["total"], events[-1]["status"]) == (2, 2, "success")
    assert db.one("SELECT status FROM task_runs WHERE task_id = ?", (task["id"],))["status"] == "success"
    assert db.scalar("SELECT COUNT(*) FROM checkin_records") == 2


# ---------------------------------------------------------------- 多用户
def _init(c):
    r = c.post("/api/auth/init", json={"username": "admin", "password": "Admin@123"})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _login(c, name, password="y" * 10):
    r = c.post("/api/auth/login", json={"username": name, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _hdr(token):
    return {"Authorization": "Bearer " + token}


def _add_account(c, token, alias):
    r = c.post("/api/accounts", json={"platform": "doubao", "alias": alias,
                                      "credential_ref": json.dumps({**DEMO, "mock": True})}, headers=_hdr(token))
    assert r.status_code == 200, r.text
    return r.json()


def test_task_stream_stays_in_owner_scope(monkeypatch):
    """multi 模式：普通用户流式执行自己的任务，只跑他自己的账号，签到记录 / 运行记录都落在他名下
    （不是 owner_id=0）；看不到的任务 404；管理员替他点「立即执行」也按任务主人的作用域跑（和同步接口、
    调度线程一样），不会因为管理员能看全部账号就把别人的账号也跑了。"""
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    from app.services import auth as auth_service
    auth_service._failed.clear()
    auth_service._locked.clear()
    init_db()
    with TestClient(build_app()) as c:
        reset_data()
        admin = _init(c)
        admin_id = c.get("/api/auth/me", headers=_hdr(admin)).json()["id"]
        r = c.post("/api/admin/users", json={"username": "bob", "password": "y" * 10, "role": "user"},
                   headers=_hdr(admin))
        assert r.status_code == 200, r.text
        bob = _login(c, "bob")
        bob_id = c.get("/api/auth/me", headers=_hdr(bob)).json()["id"]
        mine = [_add_account(c, bob, "bob-1")["id"], _add_account(c, bob, "bob-2")["id"]]
        theirs = _add_account(c, admin, "admin-acct")["id"]
        task = c.post("/api/tasks", json={"name": "bob 的签到", "cron": "0 8 * * *",
                                          "adapter_actions": [checkin_all()]}, headers=_hdr(bob)).json()

        r, events = stream(c, task["id"], headers=_hdr(bob))
        assert [e["id"] for e in events if e["type"] == "running"] == mine
        assert [q["id"] for q in events[0]["queue"]] == mine               # 预估队列也只有他自己的账号
        assert events[-1] == {"type": "done", "task_id": task["id"], "run_id": events[0]["run_id"],
                              "status": "success", "ok": 2, "failed": 0, "total": 2, "pending": 0,
                              "skipped": 0, "retry_at": None}
        rows = db.all("SELECT account_id, owner_id FROM checkin_records")
        assert {row["account_id"] for row in rows} == set(mine)
        assert {row["owner_id"] for row in rows} == {bob_id}
        assert db.one("SELECT owner_id FROM task_runs WHERE task_id = ?", (task["id"],))["owner_id"] == bob_id

        # 别人的任务：流式接口和同步接口一样看不到
        admin_task = c.post("/api/tasks", json={"name": "admin 的签到", "cron": "0 8 * * *",
                                                "adapter_actions": [checkin_all()]}, headers=_hdr(admin)).json()
        assert c.post(f"/api/tasks/{admin_task['id']}/run-stream", headers=_hdr(bob)).status_code == 404
        assert c.post(f"/api/tasks/{admin_task['id']}/run", headers=_hdr(bob)).status_code == 404

        # 管理员替 bob 点「立即执行」：还是只跑 bob 的账号，记录仍归 bob
        _, events = stream(c, task["id"], headers=_hdr(admin))
        assert [e["id"] for e in events if e["type"] == "running"] == mine
        assert {row["account_id"] for row in db.all("SELECT account_id FROM checkin_records")} == set(mine)
        assert db.scalar("SELECT COUNT(*) FROM task_runs WHERE owner_id = ?", (admin_id,)) == 0
        assert theirs not in [row["account_id"] for row in db.all("SELECT account_id FROM checkin_records")]


# ---------------------------------------------------------------- 收尾归属（安全加固）
def test_stream_worker_is_not_a_daemon_thread(client, monkeypatch):
    """进程退出时要等运行收尾把库写完：SSE 的执行线程改为非 daemon。"""
    a = add("小A")
    gate, entered, ran, _ = _gate_on(monkeypatch, a)
    task = make_task([checkin_all()], client=client)
    events = tasks_api._stream_events(task["id"], threading.Event())
    assert json.loads(next(events)[5:])["type"] == "start"
    assert json.loads(next(events)[5:])["type"] == "running"
    assert entered.wait(timeout=15)
    thread = next((t for t in threading.enumerate() if t.name == f"aic-task-stream-{task['id']}"), None)
    assert thread is not None and thread.daemon is False
    gate.set()
    rest = [json.loads(text[5:]) for text in events]
    assert rest[-1]["type"] == "done"


def test_stream_request_finally_closes_an_orphaned_running_row(client, monkeypatch):
    """工作线程没能写收尾就结束了：SSE 生成器的 finally 在请求线程把仍挂 running 的运行记录补成 interrupted。"""
    task = make_task([checkin_all()], client=client)
    stale = db.insert("task_runs", {"task_id": task["id"], "status": "running", "kind": "schedule", "step": 0,
                                    "log": "", "results_json": "[]", "started_at": db.now()})

    def fake_run(task_id, progress=None):
        progress({"type": "start", "task_id": task_id, "name": "t", "kind": "schedule", "step": 0,
                  "run_id": stale, "total": 0, "queue": []})
        return {"task_id": task_id, "run_id": stale, "status": "success", "ok": 0, "failed": 0,
                "total": 0, "pending": 0, "skipped": 0, "retry_at": None}

    monkeypatch.setattr(tasks_api, "run_task", fake_run)
    events = [json.loads(text[5:]) for text in tasks_api._stream_events(task["id"], threading.Event())]
    assert [e["type"] for e in events] == ["start", "done"]
    row = db.one("SELECT * FROM task_runs WHERE id = ?", (stale,))
    assert row["status"] == "interrupted" and row["finished_at"] and "[INTERRUPTED]" in row["log"]
