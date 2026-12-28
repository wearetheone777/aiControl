"""三态口径：部分成功 / 失败 / 待完成条件（2026-12-28 统一口径批）。

为什么有这批：作业区出现「部分成功」与「连续失败 0 次」并排，用户判不出算不算失败；小浣熊那批
（49d0e14）证明「需平台业务条件」曾被当成可重试失败，白跑 4 轮补跑。口径原文写在
app/services/result_state.py 的「三态口径」注释块里，这里逐条钉住：

  ① partial 不计入连续失败（连跑三次仍是 0）；
  ② partial 不触发补跑阶梯（只剩需平台条件 / 需人工的项时 retry_at 为空、不排作业）；
  ③ failed 照旧计数与补跑（终态失败计数；可重试的照样排阶梯）；
  ④ 每日异常汇总里「失败」与「需你处理」分开数，不混算；
  ⑤ 作业总览带 partial_count，与 failure_count 各算各的；
  ⑥ 既有「部分成功」作业（还有补跑机会 / 只剩需平台条件）仍记 partial，不被一刀切成 failed。

全部本地回放：runner.run_action 用 script() 替换，不打真实平台；数据目录是本主题自己的 .testdata-tristate。
"""
import json
import os

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata-tristate"))
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import config, db, security
from app.db import init_db, reset_data
from app.services import daily_digest, job_overview, result_state, runner
from app.services import task_service as ts

TODAY = config.today().isoformat()


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    job_overview.reset()
    yield
    reset_data()
    job_overview.reset()


def add_account(alias="一号", platform="trae"):
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": "active",
        "credential_ref": security.encrypt(json.dumps({"token": "t"})),
        "created_at": db.now(), "credential_issued_at": db.now()})


def task_row(name="每日签到", actions=None):
    return db.insert("tasks", {
        "name": name, "cron": "0 8 * * *", "enabled": 1,
        "adapter_actions": json.dumps(actions or [{"platform": "all", "action": "checkin"}]),
        "created_at": db.now()})


def unit(result, code="", *, message="", retry_after=0, alias="一号", platform="trae"):
    """一条执行结果，字段与 runner.run_action 回来的一致（只有这里断言用得到的那几个）。"""
    return {"account_id": 0, "alias": alias, "platform": platform, "action": "checkin", "target": "",
            "target_name": "签到", "result": result, "code": code, "gained_points": 0, "writes": 0,
            "attempts": 1, "retry_after": retry_after, "message": message or result,
            "skipped": False, "detail": {}}


def script(monkeypatch, *units):
    """把 runner.run_action 换成固定回放：每个账号都返回这一批结果。"""
    def fake(account_id, action, opts=None, only_pending=False):
        return [dict(item, account_id=account_id) for item in units]
    monkeypatch.setattr(runner, "run_action", fake)


@pytest.fixture()
def retries(monkeypatch):
    """记下调度器想排的补跑，不真的挂后台作业。"""
    calls = []
    monkeypatch.setattr(ts.scheduler, "schedule_retry",
                        lambda task_id, when: calls.append((task_id, when)))
    return calls


@pytest.fixture()
def alerts(monkeypatch):
    """记下失败告警（不给真实渠道发任何消息）。"""
    seen = []
    monkeypatch.setattr(ts.notifier, "failed_event", lambda *a, **kw: seen.append(a))
    return seen


# ---------------------------------------------------------------- ① partial 不计入连续失败
def test_partial_runs_never_count_as_consecutive_failures(monkeypatch, alerts):
    add_account("需平台条件号")
    script(monkeypatch, unit("manual", message="新人任务已完成 4/5；未完成：30 日内首次付费"))
    task_id = task_row()

    runs = [ts.run_task(task_id) for _ in range(3)]

    assert [r["status"] for r in runs] == ["partial", "partial", "partial"], runs
    assert all(r["retry_at"] is None for r in runs)
    assert alerts == []                                   # 需平台条件不报警
    record = job_overview._from_task_runs(task_id)
    assert record["status"] == "partial"
    assert record["consecutive_failures"] == 0, record     # 三次部分成功，连续失败还是 0


# ---------------------------------------------------------------- ② partial 不触发补跑阶梯
def test_partial_does_not_schedule_retry_ladder(monkeypatch, retries, alerts):
    add_account("登录失效号")
    script(monkeypatch, unit("no_session", message="登录态已失效，请重新登录"))
    task_id = task_row()

    out = ts.run_task(task_id)

    assert out["status"] == "partial" and out["retry_at"] is None, out
    assert out["pending"] == 0
    assert all(when is None for _tid, when in retries), retries   # 只撤作业，从不排时间
    row = db.one("SELECT retry_at, retry_step FROM tasks WHERE id = ?", (task_id,))
    assert row["retry_at"] is None and int(row["retry_step"] or 0) == 0
    assert "需你处理 1 项" in out["log"], out["log"]        # 日志里单列，不并进「失败」


# ---------------------------------------------------------------- ③ failed 照旧计数与补跑
def test_failed_runs_still_count_and_retry(monkeypatch, retries, alerts):
    add_account("混合号")
    # 有成功项、也有一个终态失败：这一轮就是失败——以前 ok>0 一律记「部分成功」，和「连续失败 0 次」并排
    script(monkeypatch, unit("ok", alias="混合号"),
           unit("device_rejected", "device_rejected", message="设备号已被其他账号占用"))
    task_id = task_row()

    settled = ts.run_task(task_id)

    assert (settled["ok"], settled["failed"], settled["status"]) == (1, 1, "failed"), settled
    assert settled["retry_at"] is None
    assert job_overview._from_task_runs(task_id)["consecutive_failures"] == 1
    assert alerts, "终态失败要报"

    # 可重试的照旧排补跑阶梯：结论记失败（这一轮确实没成），下一轮还排着队
    db.update("accounts", db.one("SELECT id FROM accounts WHERE alias = ?", ("混合号",))["id"],
              {"status": "expired"})          # 上一轮的号先退出调度，这一轮只跑新号
    add_account("限流号")
    script(monkeypatch, unit("cooldown", message="平台限流：503"))
    out = ts.run_task(task_id, kind="retry", step=1)

    assert out["status"] == "failed" and out["retry_at"], out
    assert out["pending"] == 1
    assert any(when is not None for _tid, when in retries), retries
    assert db.one("SELECT retry_at FROM tasks WHERE id = ?", (task_id,))["retry_at"] is not None


# ---------------------------------------------------------------- ④ 汇总：失败与需你处理分开
def add_record(account_id, result, *, message="", code=""):
    db.insert("checkin_records", {"account_id": account_id, "checkin_date": TODAY, "result": result,
                                  "detail_json": json.dumps({"message": message, "code": code},
                                                            ensure_ascii=False),
                                  "started_at": db.now(), "finished_at": db.now()})


def test_daily_digest_separates_failed_from_needs_you():
    broken = add_account("没签成号")
    expired = add_account("登录失效号")
    limited = add_account("限流号")
    add_record(broken, "failed", message="平台 503：服务暂时不可用")
    add_record(expired, "no_session", message="登录态已失效，请重新登录")
    add_record(limited, "cooldown", message="触发风控，10 分钟后再试")

    section = daily_digest.collect()["sections"]["checkin"]

    assert (section["failed"], section["needs_you"], section["waiting"]) == (1, 1, 1), section
    assert section["count"] == 2                       # 要人动手的 = 失败 1 + 需你处理 1，等补跑不算
    assert "失败 1" in section["detail"] and "需你处理 1" in section["detail"]
    reasons = " | ".join(entry["reason"] for entry in section["items"])
    assert "需你处理 · 登录态失效" in reasons and "没签成" in reasons
    # 两类条目都在，但计数分开：登录失效不会被算成「失败」
    assert [entry["reason"].startswith("需你处理") for entry in section["items"]] == [False, True]


# ---------------------------------------------------------------- ⑤ 总览带 partial_count
def snaps(monkeypatch, task_ids):
    monkeypatch.setattr(ts.scheduler, "job_snapshots",
                        lambda: [{"id": f"task_{tid}", "trigger": None, "next_run": None, "task_id": tid}
                                 for tid in task_ids])


def test_job_overview_reports_partial_count_separately(monkeypatch, alerts):
    add_account("需平台条件号")
    script(monkeypatch, unit("manual", message="新人任务已完成 4/5；未完成：30 日内首次付费"))
    partial_task = task_row("每日全平台签到")
    ts.run_task(partial_task)

    add_account("设备被占号")
    script(monkeypatch, unit("device_rejected", "device_rejected", message="设备号已被其他账号占用"))
    failed_task = task_row("午间补跑")
    ts.run_task(failed_task)
    snaps(monkeypatch, [partial_task, failed_task])

    out = job_overview.overview()

    assert (out["summary"]["partial_count"], out["summary"]["failure_count"]) == (1, 1), out["summary"]
    by_id = {job["id"]: job for job in out["jobs"]}
    assert by_id[f"task_{partial_task}"]["last_run"]["status"] == "partial"
    assert by_id[f"task_{partial_task}"]["consecutive_failures"] == 0
    assert by_id[f"task_{failed_task}"]["last_run"]["status"] == "failed"
    assert by_id[f"task_{failed_task}"]["consecutive_failures"] == 1

    # 同一份结论不会被两边都算：只留部分成功的那个作业时，partial_count 1、failure_count 0
    snaps(monkeypatch, [partial_task])
    out = job_overview.overview()
    assert (out["summary"]["partial_count"], out["summary"]["failure_count"]) == (1, 0), out["summary"]


# ---------------------------------------------------------------- ⑥ 既有「部分成功」不被一刀切
def test_existing_partial_jobs_stay_partial_not_failed(monkeypatch, retries):
    add_account("限流号")
    script(monkeypatch, unit("ok", alias="成功号"), unit("cooldown", message="平台限流：503", alias="限流号"))
    task_id = task_row()

    out = ts.run_task(task_id)

    # 有成功项 + 还有补跑机会 → 仍是 partial（旧口径就是这样，别被这批发成 failed）
    assert (out["ok"], out["failed"], out["status"]) == (1, 1, "partial"), out
    assert out["retry_at"] and out["pending"] == 1
    assert job_overview._from_task_runs(task_id)["consecutive_failures"] == 0
    # 三态函数本身也给同一口径：manual / no_session 是 partial，终态失败才是 failed
    assert result_state.outcome_of("manual") == result_state.OUTCOME_PARTIAL
    assert result_state.outcome_of("no_session") == result_state.OUTCOME_PARTIAL
    assert result_state.outcome_of("device_rejected") == result_state.OUTCOME_FAILED
