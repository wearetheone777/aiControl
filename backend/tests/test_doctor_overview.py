"""一键诊断命令行（python -m app.tools.doctor）：五块三态 + 退出码 + 结构化输出。

验收（本批）：
  ① 五块都出现，每块各有且只有一个三态结论（正常 / 需关注 / 未知）；
  ② 未知不渲染成正常也不渲染成失败（专门一段断言：演练没跑过、签到没样本、接口没取到耗时）；
  ③ 演练 degraded 显示「降级通过」并带「无法校 sha256」的限定语；
  ④ 退出码 0 / 1 / 2 三种情形各一次；
  ⑤ --json 结构稳定，且不含任何凭据 / 令牌字段与埋雷串。

数据目录沿用 tests/.testdata（conftest 兜底）；「现在」用 clock 夹具钉死，排名与窗口才可复算。
性能一块注入 sampler（进程内 ASGI 采样在 CI 上会抖），采样失败 / 超预算两种取值都在用例里显式给出。
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata"))
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import config, db, security

from conftest import subprocess_data_dir  # noqa: E402
from app.db import init_db, reset_data
from app.services import cred_alert_center, doctor_report, job_overview

NOW = datetime(2026, 12, 29, 9, 30)
TODAY = NOW.date()
BACKEND = Path(__file__).resolve().parents[1]

#: 埋雷串：结构化输出里出现任何一个都算泄漏
SECRETS = ("{{SECRET_9weylwcq}}", "refreshToken-value", "credential_ref", "accessToken",
           "Bearer ", ".secret.key", "cookies.db")

FAST = {"accounts": {"median_ms": 18.0, "samples": 5, "codes": [200] * 5, "error": ""},
        "checkins_daily": {"median_ms": 26.4, "samples": 5, "codes": [200] * 5, "error": ""}}


@pytest.fixture()
def clock(monkeypatch):
    now = {"t": NOW}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(config, "today", lambda: now["t"].date())
    init_db()
    reset_data()
    yield now
    reset_data()


def quiet_credentials(monkeypatch, items=None, unread=0):
    """凭据一块用确定数据：告警中心要真去解密凭据、看客户端进程，和别的断言无关。"""
    monkeypatch.setattr(cred_alert_center, "collect", lambda now=None: list(items or []))
    monkeypatch.setattr(cred_alert_center, "summary",
                        lambda now=None, sync=True: {"unread": unread, "items": []})


def jobs_ok(monkeypatch, total=3, never=0, attention=0, jobs=None):
    payload = {"generated_at": NOW.isoformat(timespec="seconds"), "timezone": "Asia/Shanghai",
               "attention_failures": 3,
               "summary": {"total": total, "never_run": never, "needs_attention": attention,
                           "system": total, "task": 0, "failure_count": 0, "partial_count": 0},
               "jobs": jobs if jobs is not None else [
                   {"id": "cred_watch", "kind": "system", "label": "凭据巡检", "never_run": False,
                    "needs_attention": False, "attention_reason": None, "next_run": None,
                    "last_run": {"status": "success", "status_text": "成功"}}]}
    monkeypatch.setattr(job_overview, "overview", lambda now=None: payload)


def add_account(alias="一号", platform="workbuddy", status="active"):
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": status, "created_at": db.now(),
        "credential_ref": security.encrypt(json.dumps({"accessToken": "{{SECRET_9weylwcq}}",
                                                       "refreshToken": "refreshToken-value"}))})


def add_record(account_id, result, *, days_ago=0, code="", detail=None):
    day = (TODAY - timedelta(days=days_ago)).isoformat()
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": day, "result": result, "gained_points": 0,
        "points_before": 0, "points_after": 0, "streak_days": 0,
        "detail_json": json.dumps(detail or {}, ensure_ascii=False),
        "started_at": day + "T08:00:00", "finished_at": day + "T08:01:00",
        "attempts": 1, "code": code, "channel": "http"})


def add_drill(*, state="ok", conclusion="ok", degraded=0, differences=0, hours_ago=2,
              reason="", name="aicontrol-backup-20261229.json"):
    stamp = (NOW - timedelta(hours=hours_ago)).isoformat(timespec="seconds")
    return db.insert("backup_drill_runs", {
        "trigger": "scheduled", "run_date": stamp[:10], "started_at": stamp, "finished_at": stamp,
        "elapsed_ms": 900, "file_name": name, "file_size": 4096, "file_kind": "envelope",
        "encryption": "fernet", "conclusion": conclusion, "state": state, "degraded": degraded,
        "degrade_reason": reason, "message": "演练完成", "tables_total": 12, "tables_ok": 12,
        "differences": differences, "detail_json": "{}"})


def sections(markdown):
    """把渲染出来的 Markdown 按「## n. 标题」切成 {块序号: 该块正文}。"""
    out, index = {}, 0
    for line in markdown.splitlines():
        if line.startswith("## "):
            index += 1
            out[index] = []
        elif index:
            out[index].append(line)
    return {key: "\n".join(value) for key, value in out.items()}


# ---------------------------------------------------------------- ① 五块 + 三态

def test_five_blocks_each_with_one_three_state(clock, monkeypatch):
    quiet_credentials(monkeypatch, unread=2)
    jobs_ok(monkeypatch)
    report = doctor_report.collect(days=7, now=NOW, sampler=lambda count: FAST)

    assert [block["key"] for block in report["blocks"]] == list(doctor_report.BLOCKS)
    assert [block["label"] for block in report["blocks"]] == ["凭据", "签到", "备份演练", "作业调度", "性能"]
    for block in report["blocks"]:
        assert block["status"] in doctor_report.STATUSES, block
        assert block["status_text"] == doctor_report.STATUS_TEXT[block["status"]]
        assert block["status_text"] in ("正常", "需关注", "未知")
        assert block["summary"], block                   # 每块都有一句结论
        assert isinstance(block["stats"], dict)
        if block["status"] != doctor_report.OK:
            assert block["next_step"], f"{block['key']} 不是正常，却没给可执行下一步"

    markdown = doctor_report.render(report)
    for index, block in enumerate(report["blocks"], start=1):
        assert f"## {index}. {block['label']} · {block['status_text']}" in markdown
    assert len(sections(markdown)) == 5
    assert report["counts"][doctor_report.UNKNOWN] >= 1   # 演练没跑过 / 签到没样本，未知不是 0


# ---------------------------------------------------------------- ② 未知 ≠ 正常 ≠ 失败

def test_unknown_never_renders_as_ok_or_failure(clock, monkeypatch):
    """演练没跑过、签到没样本、接口没取到耗时：三处都必须写「未知」，且不许出现正常 / 失败的说法。"""
    quiet_credentials(monkeypatch)
    jobs_ok(monkeypatch)
    broken = {"accounts": {"median_ms": None, "samples": 0, "codes": [], "error": "HTTP 401"},
              "checkins_daily": {"median_ms": None, "samples": 0, "codes": [], "error": "HTTP 401"}}
    report = doctor_report.collect(days=7, now=NOW, sampler=lambda count: broken)
    blocks = {block["key"]: block for block in report["blocks"]}

    assert blocks["drill"]["status"] == doctor_report.UNKNOWN
    assert blocks["checkin"]["status"] == doctor_report.UNKNOWN
    assert blocks["perf"]["status"] == doctor_report.UNKNOWN
    assert report["exit_code"] == 1, "未知被当成了全正常（0）"

    body = sections(doctor_report.render(report))
    drill, checkin, perf = body[3], body[2], body[5]
    assert "未知" in drill and "一致" not in drill and "降级通过" not in drill and "不一致" not in drill
    assert "未知" in checkin and "成功 0" not in checkin and "失败 0" not in checkin
    assert "未知" in perf and "未取到耗时" in perf and "在预算内" not in perf and "超出预算" not in perf
    # 未知块不能只有一句话，必须给下一步
    for key in ("drill", "checkin", "perf"):
        assert blocks[key]["next_step"], key


def test_perf_over_budget_is_attention_not_unknown(clock, monkeypatch):
    """耗时为「慢」时是需关注（取到了数），不是未知——两种情形不许混。"""
    quiet_credentials(monkeypatch)
    jobs_ok(monkeypatch)
    slow = {"accounts": {"median_ms": 320.0, "samples": 5, "codes": [200] * 5, "error": ""},
            "checkins_daily": {"median_ms": 40.0, "samples": 5, "codes": [200] * 5, "error": ""}}
    block = {item["key"]: item for item in
             doctor_report.collect(days=7, now=NOW, sampler=lambda count: slow)["blocks"]}["perf"]
    assert block["status"] == doctor_report.ATTENTION
    assert "超出预算" in "\n".join(block["lines"])
    assert block["next_step"]


# ---------------------------------------------------------------- ③ 演练四态

def test_degraded_drill_says_passed_with_sha256_caveat(clock, monkeypatch):
    quiet_credentials(monkeypatch)
    jobs_ok(monkeypatch)
    add_drill(state="degraded", degraded=1, hours_ago=5,
              reason="这份备份没有 manifest（直接拷贝的 sqlite 库），只能做 integrity_check + 逐表行数对账，无法校验 sha256")
    block = {item["key"]: item for item in
             doctor_report.collect(days=7, now=NOW, sampler=lambda count: FAST)["blocks"]}["drill"]

    text = "\n".join([block["summary"], *block["lines"]])
    assert "降级通过" in text
    assert "无法校 sha256" in text                       # 限定语必须在
    assert "一致" not in text.replace("降级通过", "").replace("不一致", "")
    assert block["stats"]["state"] == "degraded"
    assert block["status"] == doctor_report.ATTENTION      # 降级通过仍要人看一眼
    assert block["status_text"] == "需关注"


def test_fresh_ok_drill_is_normal(clock, monkeypatch):
    quiet_credentials(monkeypatch)
    jobs_ok(monkeypatch)
    add_drill(state="ok", hours_ago=3)
    block = {item["key"]: item for item in
             doctor_report.collect(days=7, now=NOW, sampler=lambda count: FAST)["blocks"]}["drill"]
    assert block["status"] == doctor_report.OK
    assert "一致" in "\n".join([block["summary"], *block["lines"]])


# ---------------------------------------------------------------- ④ 退出码三种

def test_exit_code_zero_when_all_five_normal(clock, monkeypatch):
    quiet_credentials(monkeypatch)
    jobs_ok(monkeypatch)
    account = add_account()
    add_record(account, "ok")
    add_drill(state="ok", hours_ago=1)
    report = doctor_report.collect(days=7, now=NOW, sampler=lambda count: FAST)
    assert [block["status"] for block in report["blocks"]] == [doctor_report.OK] * 5, report["blocks"]
    assert report["exit_code"] == 0
    assert doctor_report.exit_code(report) == 0


def test_exit_code_one_when_something_needs_attention(clock, monkeypatch):
    quiet_credentials(monkeypatch)
    jobs_ok(monkeypatch)
    account = add_account()
    add_record(account, "ok")
    add_drill(state="inconsistent", conclusion="inconsistent", differences=3, hours_ago=1)
    report = doctor_report.collect(days=7, now=NOW, sampler=lambda count: FAST)
    assert report["exit_code"] == 1
    assert report["counts"][doctor_report.ATTENTION] >= 1


def test_exit_code_two_when_collecting_itself_fails(clock, monkeypatch):
    quiet_credentials(monkeypatch)
    jobs_ok(monkeypatch)
    add_drill(state="ok", hours_ago=1)

    def boom(days=None, **kwargs):
        raise RuntimeError("checkin_quality 炸了")

    monkeypatch.setattr("app.services.checkin_quality.report", boom)
    report = doctor_report.collect(days=7, now=NOW, sampler=lambda count: FAST)
    blocks = {block["key"]: block for block in report["blocks"]}
    assert report["exit_code"] == 2
    assert report["failed_blocks"] == ["checkin"]
    assert blocks["checkin"]["status"] == doctor_report.UNKNOWN
    assert blocks["checkin"]["error"] == "RuntimeError"
    assert "签到" in report["overall"] and "取数出错" in report["overall"]
    assert "没取到" in blocks["checkin"]["summary"]


def test_main_returns_the_report_exit_code(clock, monkeypatch, capsys):
    quiet_credentials(monkeypatch)
    jobs_ok(monkeypatch)
    add_drill(state="inconsistent", conclusion="inconsistent", differences=1, hours_ago=1)
    monkeypatch.setattr(doctor_report, "_default_sampler", lambda samples=5: FAST)
    from app.tools import doctor as cli

    assert cli.main(["--days", "7"]) == 1
    printed = capsys.readouterr().out
    assert "# 一键诊断" in printed and "退出码 1" in printed


# ---------------------------------------------------------------- ⑤ --json 契约

def test_json_shape_is_stable_and_free_of_credentials(clock, monkeypatch, capsys):
    quiet_credentials(monkeypatch)
    jobs_ok(monkeypatch)
    account = add_account()
    add_record(account, "ok")
    add_drill(state="ok", hours_ago=1)
    monkeypatch.setattr(doctor_report, "_default_sampler", lambda samples=5: FAST)
    from app.tools import doctor as cli

    code = cli.main(["--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == payload["exit_code"] == 0
    # 2026-12-29 第二批（双语）：报告级多一个英文总览 overall_en；每块多五个英文/中文并列字段
    assert set(payload) == {"generated_at", "days", "window", "blocks", "failed_blocks",
                            "counts", "overall", "overall_en", "exit_code"}
    assert payload["window"]["to"] == TODAY.isoformat()
    assert set(payload["counts"]) == set(doctor_report.STATUSES)
    assert [block["key"] for block in payload["blocks"]] == list(doctor_report.BLOCKS)
    for block in payload["blocks"]:
        # 中文（改动前的字段名不变）+ 英文并列字段：面板按界面语言挑，CLI --lang 切 Markdown
        assert set(block) == {"key", "label", "label_en", "status", "status_text", "status_text_en",
                              "summary", "summary_en", "lines", "lines_en", "next_step",
                              "next_step_en", "stats", "error"}
        assert all(isinstance(line, str) for line in block["lines"])
    dumped = json.dumps(payload, ensure_ascii=False)
    for secret in SECRETS:
        assert secret not in dumped, f"结构化输出里出现了 {secret!r}"
    assert '"credential_ref"' not in dumped
    assert '"refresh_token"' not in dumped and '"access_token"' not in dumped


def test_cli_runs_as_a_module(clock, tmp_path):
    """真正跑一次 python -m：入口在大盘上能用（子进程没有活的调度器，作业一块因此是未知）。

    子进程跑在自己那份库副本上（subprocess_data_dir）：共用同一个库时它退出会把 -wal/-shm
    删掉，父进程里后台线程缓存的连接还指着旧 wal-index，会把 WAL 写花。
    """
    add_account()
    env = {**os.environ, "AICTRL_DATA_DIR": str(subprocess_data_dir(tmp_path)), "AICTRL_SEED": "0",
           "PYTHONIOENCODING": "utf-8"}
    done = subprocess.run([sys.executable, "-m", "app.tools.doctor", "--json"],
                          cwd=str(BACKEND), env=env, capture_output=True, timeout=180)
    text = done.stdout.decode("utf-8", "replace")
    assert done.returncode in (0, 1), (done.returncode, done.stderr.decode("utf-8", "replace")[:800])
    payload = json.loads(text)
    assert [block["key"] for block in payload["blocks"]] == list(doctor_report.BLOCKS)
    assert payload["exit_code"] == done.returncode
    assert payload["counts"][doctor_report.UNKNOWN] >= 1     # 子进程没有调度器：作业未知，不当正常
