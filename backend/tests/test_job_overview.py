"""定时作业总览（本批：job-overview）：作业清单 + 周期 + 下次运行 + 上次结果与耗时 + 连续失败标记。

锁定的口径：
1) 作业清单只有一个来源——调度器里真正挂着的作业（去掉内部一次性触发，按用户作用域过滤），
   面板 /api/tasks/jobs/now 与总览 /api/jobs/overview 必须完全一致；历史上两处各写一套过滤，
   catchup_<id> / retry_<id> / credential_watch_resume 会漏进清单，普通用户能看到别人的任务编号。
2) 从未运行过的作业 last_run 必须是 null（不是 0、不是空串、不是占位时间），next_run 照实算。
3) 常驻作业（日报 / 凭据巡视 / 凭据到期前瞻 / 自动备份 / 网关测活 / 通知重发）不写 task_runs，
   它们的一次执行由 job_overview 的账本记；用户任务作业的上一次执行读 task_runs。
4) 连续失败达到阈值（默认 3）→ needs_attention=true + 原因。
5) 时间字段一律 ISO 8601 且带时区偏移。

全部用临时数据目录（.testdata-jobov），不碰真实 data/。
"""
import os
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-jobov")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.main import app
from app.services import job_overview
from app.services import task_service as ts


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.delenv("AICTRL_JOB_ATTENTION_FAILURES", raising=False)
    init_db()
    reset_data()
    job_overview.reset()
    yield
    reset_data()
    job_overview.reset()


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        job_overview.reset()
        yield c


def make_task(client, name="签到主作业", cron="0 8 * * *"):
    return client.post("/api/tasks", json={"name": name, "cron": cron, "enabled": True,
                                           "adapter_actions": []}).json()


def overview(client) -> dict:
    r = client.get("/api/jobs/overview")
    assert r.status_code == 200, r.text
    return r.json()


# ① 七个作业都在，且每个都带下次运行时间、名字、周期
def test_every_job_has_name_schedule_and_next_run(client):
    task = make_task(client)
    out = overview(client)
    jobs = {job["id"]: job for job in out["jobs"]}
    # backup_drill（每日备份还原演练，03:45）与 cred_weekly（周报存档，每周一 09:00）也是常驻系统作业，计入 system
    assert set(jobs) == {"auto_backup", "backup_drill", "cred_patrol", "cred_weekly", "credential_watch",
                         "daily_digest", "report", f"task_{task['id']}"}
    # 系统作业 7 个（原 6 个 + 周报存档）、任务 1 个
    assert out["summary"]["total"] == 8 and out["summary"]["task"] == 1 and out["summary"]["system"] == 7
    for job_id, job in jobs.items():
        assert job["next_run"], f"{job_id} 没有下次运行时间：{job}"
        assert job["label"], job_id
        assert job["schedule"]["description"], job_id
        assert job["schedule"]["type"] in ("cron", "interval"), job_id
    # 日报 08:00 之后的下一次：时间由设置决定，不是写死的
    assert jobs["report"]["schedule"]["description"].startswith("每天")
    assert jobs["auto_backup"]["schedule"]["description"] == "每天 03:30"
    assert jobs["daily_digest"]["schedule"]["description"] == "每天 21:00"
    assert jobs["credential_watch"]["schedule"]["cron"] == "30 7 * * *"
    # 演练紧随自动备份（默认 03:45）：这条断言盯住新作业的周期，别再漏登记
    assert jobs["backup_drill"]["schedule"]["description"] == "每天 03:45"
    assert jobs["backup_drill"]["label"] == "备份还原演练"
    assert "小时" in jobs["cred_patrol"]["schedule"]["description"]
    assert jobs[f"task_{task['id']}"]["schedule"]["cron"] == "0 8 * * *"


# ② 跑过一次后：开始 / 结束 / 耗时 / 结果四项齐全（用户任务读 task_runs，常驻作业读账本）
def test_last_run_is_complete_after_one_round(client, monkeypatch):
    monkeypatch.setattr(ts.notifier, "report_if_due", lambda: {"status": "ok"})
    task = make_task(client)
    assert client.post(f"/api/tasks/{task['id']}/run").status_code == 200
    ts.scheduler._report_job()

    jobs = {job["id"]: job for job in overview(client)["jobs"]}
    for job_id in (f"task_{task['id']}", "report"):
        job = jobs[job_id]
        assert job["never_run"] is False, job_id
        last = job["last_run"]
        assert last["status"] == "success" and last["status_text"] == "成功", job_id
        assert last["started_at"] and last["finished_at"], job_id
        assert isinstance(last["duration_ms"], int) and last["duration_ms"] >= 0, job_id
        datetime.fromisoformat(last["started_at"])
        datetime.fromisoformat(last["finished_at"])
        assert job["consecutive_failures"] == 0 and job["needs_attention"] is False


# ③ 从未运行过的作业：last_run=null、不报错、next_run 照实算（不伪造时间）
def test_never_run_job_reports_null_last_run(client):
    make_task(client)
    out = overview(client)
    never = [job for job in out["jobs"] if job["never_run"]]
    assert {job["id"] for job in never} == {job["id"] for job in out["jobs"]}   # 干净库：一个都没跑过
    for job in never:
        assert job["last_run"] is None, job["id"]
        assert job["last_error"] is None and job["last_error_at"] is None, job["id"]
        assert job["consecutive_failures"] == 0 and job["needs_attention"] is False
        assert job["next_run"] is not None, f"{job['id']} 从未运行过，但下次运行时间也没算出来"
        assert out["summary"]["never_run"] == out["summary"]["total"]


# ④ 连续失败 3 次 → needs_attention=true 且带原因（原因里要有次数与失败摘要）
def test_three_consecutive_failures_raise_attention(client, monkeypatch):
    def boom():
        raise RuntimeError("模拟巡视崩了")

    monkeypatch.setattr(ts.Scheduler, "_credential_patrol_round", boom)   # 作业入口的下一层炸掉 → 异常冒到封装层
    for _ in range(3):
        with pytest.raises(RuntimeError):
            ts.scheduler._credential_patrol_job()

    jobs = {job["id"]: job for job in overview(client)["jobs"]}
    job = jobs["cred_patrol"]
    assert job["consecutive_failures"] == 3
    assert job["needs_attention"] is True
    assert job["attention_reason"] and "连续失败 3 次" in job["attention_reason"]
    assert job["last_run"]["status"] == "failed" and job["last_run"]["status_text"] == "失败"
    assert "模拟巡视崩了" in (job["last_error"] or "")
    # 其它作业没跟着被标红
    assert [other for other in jobs.values() if other["needs_attention"]] == [job]


def test_failure_text_also_reports_wait_lines():
    """补跑次数用完的失败只剩 WAIT 行：不给原因的话面板只有「连续失败 N 次」，还得人工翻日志。"""
    log = """[08:25:00] 开始任务: 小浣熊每日任务
[08:25:47] [OK] 账号/平台 任务·每日积分: 已领取
[08:28:11] [WAIT] 账号/平台 任务·新人任务: 新人任务已完成 4/5；未完成：30 日内首次付费，需平台业务条件（补跑不会变）（码 unfinished）
"""
    text = job_overview._failure_text(log)
    assert text and "[WAIT]" in text, text          # 摘要带行首时间戳，按包含判
    assert "新人任务已完成 4/5" in text and "需平台业务条件" in text
    # 全成功的运行没有失败原因（不编一个出来）
    assert job_overview._failure_text("[08:00:00] [OK] 账号/平台 任务: 完成\n") is None


# ⑤ 作业清单与调度注册集合一致：面板 / 总览 / 调度器三者同集合，内部一次性触发不外漏
def test_job_list_matches_scheduler_registry(client):
    task = make_task(client)
    panel = {job["id"]: job for job in client.get("/api/tasks/jobs/now").json()["jobs"]}
    registered = {job.id for job in ts.scheduler.sched.get_jobs()}
    internal = {job_id for job_id in registered if ts.is_internal_job(job_id)}
    assert registered - internal == set(panel), (sorted(registered), sorted(panel))
    assert {job["id"] for job in overview(client)["jobs"]} == set(panel)
    assert panel[f"task_{task['id']}"] is not None

    # 内部一次性触发：补跑 / 切号顺延 / 备份补跑……不进清单（否则会露出别人的任务编号）
    soon = config.now() + timedelta(hours=1)
    for job_id in ("catchup_999999", "retry_999999", "credential_watch_resume", "backup_check"):
        ts.scheduler.sched.add_job(lambda: None, "date", run_date=soon, id=job_id, replace_existing=True)
    # 还没排期的作业（暂停）：next_run 是 null，不是字符串 "None"
    paused = ts.scheduler.sched.add_job(lambda: None, "interval", minutes=5, id="paused_probe")
    paused.pause()
    try:
        listed = {job["id"]: job for job in client.get("/api/tasks/jobs/now").json()["jobs"]}
        assert not ({"catchup_999999", "retry_999999", "credential_watch_resume", "backup_check"} & set(listed))
        assert "paused_probe" in listed and listed["paused_probe"]["next_run"] is None
        report = {job["id"]: job for job in overview(client)["jobs"]}
        assert "catchup_999999" not in report and "retry_999999" not in report
        # 暂停的作业照样列出（它确实是调度器里的一个作业），但下次运行时间是真没有：null，不是编一个
        assert "paused_probe" in report and report["paused_probe"]["next_run"] is None
        assert report["cred_patrol"]["next_run"] and datetime.fromisoformat(report["cred_patrol"]["next_run"])
    finally:
        for job_id in ("catchup_999999", "retry_999999", "credential_watch_resume", "backup_check", "paused_probe"):
            try:
                ts.scheduler.sched.remove_job(job_id)
            except Exception:
                pass


# ⑥ 时间字段都是 ISO 8601 且带时区（含生成的时刻、下次运行、上次开始 / 结束、失败时刻）
def test_all_time_fields_are_iso_with_timezone(client, monkeypatch):
    monkeypatch.setattr(ts.notifier, "report_if_due", lambda: {"status": "ok"})
    task = make_task(client)
    client.post(f"/api/tasks/{task['id']}/run")
    ts.scheduler._report_job()

    def boom():
        raise RuntimeError("模拟巡视崩了")

    monkeypatch.setattr(ts.Scheduler, "_credential_patrol_round", boom)
    with pytest.raises(RuntimeError):
        ts.scheduler._credential_patrol_job()

    out = overview(client)
    assert out["timezone"] == config.TIMEZONE
    seen = 0
    values = [out["generated_at"]]
    for job in out["jobs"]:
        values.append(job["next_run"])
        values.append(job["last_error_at"])
        if job["last_run"]:
            values.extend([job["last_run"]["started_at"], job["last_run"]["finished_at"]])
    for value in values:
        if value is None:                 # 从未运行 / 没失败过：null 是合法值
            continue
        assert isinstance(value, str) and "T" in value, value
        moment = datetime.fromisoformat(value)
        assert moment.tzinfo is not None and moment.utcoffset() is not None, value
        seen += 1
    assert seen >= 6
