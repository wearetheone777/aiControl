"""一键诊断接进面板（2026-12-29）：GET /api/diagnostics/overview 与 CLI 同一份结论。

本批只做「面板入口」，取数与排版一个字没改：接口只调 services/doctor_report 的
collect() / render()，所以这里锁的第一件事就是**同一份**——

  ① 同一时刻、同一个 sampler 下，接口返回的 report 与 `python -m app.tools.doctor --json`
     打印的结构逐字段相等，markdown 与默认模式打印的文本逐字相等（不是「差不多」）；
  ② 空库下「看不到」的三块（签到没样本 / 演练没跑过 / 作业清单不可见）一律未知，
     未知不会因为面板要看就被写成正常；
  ③ 演练 degraded 的限定语（降级通过 + 无法校 sha256）穿过接口后还在；
  ④ 结构化输出里没有任何令牌 / 凭据字段，账号别名照既有规则展示；
  ⑤ 参数口径：days 由 doctor_report 钳制在 1..30，at 不是 ISO 时间给 422。

数据目录沿用 tests/.testdata（见 conftest）；「现在」用 clock 夹具钉死，两次采数才可比。
性能一块注入 sampler（进程内 ASGI 采样在 CI 上会抖），接口与 CLI 用的是同一个桩。
"""
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata"))
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.services import cred_alert_center, doctor_report, job_overview
from app.tools import doctor as doctor_cli

NOW = datetime(2026, 12, 29, 9, 30)

#: 埋雷串：结构化输出里出现任何一个都算泄漏（与 test_doctor_overview.py 同一批）
SECRETS = ("{{SECRET_9weylwcq}}", "refreshToken-value", "credential_ref", "accessToken",
           "Bearer ", ".secret.key", "cookies.db")

FAST = {"accounts": {"median_ms": 18.0, "samples": 5, "codes": [200] * 5, "error": ""},
        "checkins_daily": {"median_ms": 26.4, "samples": 5, "codes": [200] * 5, "error": ""}}


@pytest.fixture()
def clock(monkeypatch):
    now = {"t": NOW}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(config, "today", lambda: now["t"].date())
    monkeypatch.setattr(doctor_report, "_default_sampler", lambda samples=5: FAST)
    init_db()
    reset_data()
    yield now
    reset_data()


def quiet_credentials(monkeypatch, items=None, unread=0):
    """凭据一块用确定数据：告警中心要真去解密凭据、看客户端进程，和别的断言无关。"""
    monkeypatch.setattr(cred_alert_center, "collect", lambda now=None: list(items or []))
    monkeypatch.setattr(cred_alert_center, "summary",
                        lambda now=None, sync=True: {"unread": unread, "items": []})


def jobs_hidden(monkeypatch):
    """命令行 / 刚起的进程看不到调度器快照：作业清单为空，doctor 要退回任务执行记录并判未知。"""
    monkeypatch.setattr(job_overview, "overview", lambda now=None: {
        "generated_at": NOW.isoformat(timespec="seconds"), "timezone": "Asia/Shanghai",
        "attention_failures": 3,
        "summary": {"total": 0, "never_run": 0, "needs_attention": 0, "system": 0, "task": 0,
                    "failure_count": 0, "partial_count": 0},
        "jobs": []})


def jobs_visible(monkeypatch, total=3, attention=0, jobs=None):
    payload = {"generated_at": NOW.isoformat(timespec="seconds"), "timezone": "Asia/Shanghai",
               "attention_failures": 3,
               "summary": {"total": total, "never_run": 0, "needs_attention": attention,
                           "system": total, "task": 0, "failure_count": 0, "partial_count": 0},
               "jobs": jobs if jobs is not None else [
                   {"id": "cred_watch", "kind": "system", "label": "凭据巡检", "never_run": False,
                    "needs_attention": False, "attention_reason": None, "next_run": None,
                    "last_run": {"status": "success", "status_text": "成功"}}]}
    monkeypatch.setattr(job_overview, "overview", lambda now=None: payload)


def add_account(alias="一号", platform="workbuddy"):
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": "active", "created_at": db.now(),
        "credential_ref": security.encrypt(json.dumps({"accessToken": "{{SECRET_9weylwcq}}",
                                                       "refreshToken": "refreshToken-value"}))})


def add_record(account_id, result, *, days_ago=0, code=""):
    day = (NOW.date() - timedelta(days=days_ago)).isoformat()
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": day, "result": result, "gained_points": 0,
        "points_before": 0, "points_after": 0, "streak_days": 0, "detail_json": "{}",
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


def api(query=""):
    """打一次接口（每个用例一个 app；路由在导入时已登记，这里是同一份 ASGI 应用）。"""
    from app.main import build_app
    with TestClient(build_app()) as client:
        response = client.get("/api/diagnostics/overview" + query)
    return response


def blocks_of(payload):
    return {block["key"]: block for block in payload["report"]["blocks"]}


# ---------------------------------------------------------------- ① 与 CLI 同一份结论

def test_api_and_cli_return_identical_verdict(clock, monkeypatch, capsys):
    """同一时刻、同一个 sampler：接口与命令行给出同一份结论（结构相等 + Markdown 逐字相等）。

    这是本批最要紧的一条：面板不是另算一套，它只是把 CLI 那两个出口一起返回。
    """
    quiet_credentials(monkeypatch, unread=2)
    jobs_visible(monkeypatch, attention=1, jobs=[
        {"id": "cred_watch", "kind": "system", "label": "凭据巡检", "never_run": False,
         "needs_attention": True, "attention_reason": "连续失败 3 次", "next_run": None,
         "last_run": {"status": "failed", "status_text": "失败"}}])
    add_drill(state="degraded", degraded=1, hours_ago=5,
              reason="这份备份没有 manifest（直接拷贝的 sqlite 库），只能做 integrity_check + 逐表对账，无法校验 sha256")
    account = add_account()
    add_record(account, "ok")

    payload = api().json()

    code_json = doctor_cli.main(["--json"])
    printed = json.loads(capsys.readouterr().out)
    code_markdown = doctor_cli.main([])
    markdown = capsys.readouterr().out

    assert payload["report"] == printed, "接口的结构化结论必须与 CLI --json 逐字段相等"
    assert payload["markdown"] == markdown, "接口的 Markdown 必须与 CLI 默认输出逐字相等"
    assert payload["exit_code"] == code_json == code_markdown     # 退出码也是同一套
    assert payload["generated_at"] == printed["generated_at"] == NOW.isoformat(timespec="seconds")
    # 「同一份」不是靠 recompute：接口返回的 Markdown 就是它自己那份 report 渲染出来的
    assert payload["markdown"] == doctor_report.render(payload["report"])
    # 双语（2026-12-29 第二批）：英文那一份也一起给，且与 render(report, "en") 逐字相同、不含中文
    assert payload["markdown_en"] == doctor_report.render(printed, "en")
    assert payload["markdown_en"].startswith("# One-click diagnosis")
    assert payload["overall_en"] and not re.search("[\u4e00-\u9fff]", payload["overall_en"])
    for block in payload["report"]["blocks"]:
        assert block["summary_en"] and block["status_text_en"] and block["label_en"], block["key"]
        assert not re.search("[\u4e00-\u9fff]", block["summary_en"]), block["summary_en"]


# ---------------------------------------------------------------- ② 未知不当正常

def test_missing_data_is_unknown_never_ok(clock, monkeypatch):
    """空库：签到没样本、演练没跑过、作业清单不可见 —— 三块都必须是未知，且各带下一步。"""
    quiet_credentials(monkeypatch)
    jobs_hidden(monkeypatch)                 # 调度器快照不可见（CLI / 刚起来的进程就是这种）
    payload = api("?days=7").json()
    blocks = blocks_of(payload)

    assert [block["key"] for block in payload["report"]["blocks"]] == list(doctor_report.BLOCKS)
    for key in ("checkin", "drill", "jobs"):
        assert blocks[key]["status"] == doctor_report.UNKNOWN, blocks[key]
        assert blocks[key]["status_text"] == "未知"
        assert blocks[key]["next_step"], f"{key} 是未知，得给一句下一步"
    # 计数由块自己数出来，未知不会被算进「正常」
    counts = payload["counts"]
    assert counts["unknown"] == sum(1 for b in payload["report"]["blocks"] if b["status"] == "unknown")
    assert counts["unknown"] >= 3
    assert "未知" in payload["overall"] and "取数出错" not in payload["overall"]
    assert payload["report"]["failed_blocks"] == []
    assert payload["exit_code"] == 1                      # 有未知 → 不是 0


# ---------------------------------------------------------------- ③ 降级通过带着限定语

def test_degraded_drill_caveat_survives_the_api(clock, monkeypatch):
    quiet_credentials(monkeypatch)
    jobs_visible(monkeypatch)
    add_drill(state="degraded", degraded=1, hours_ago=4,
              reason="这份备份没有 manifest（直接拷贝的 sqlite 库），只能做 integrity_check + 逐表对账，无法校验 sha256")

    block = blocks_of(api().json())["drill"]
    text = "\n".join([block["summary"], *block["lines"]])
    assert "降级通过" in text
    assert "无法校 sha256" in text          # 限定语必须跟着结论一起出现
    assert block["status"] == "attention"   # 验得浅：仍需人看一眼，不是「正常」


# ---------------------------------------------------------------- ④ 安全

def test_payload_carries_no_tokens_and_keeps_alias(clock, monkeypatch):
    """别名照既有规则展示；令牌 / Cookie / 凭据路径一个都不出现（含后端原文里的埋雷串）。"""
    quiet_credentials(monkeypatch, unread=1, items=[{
        "account_id": 7, "alias": "主号", "platform": "workbuddy",
        "kind": cred_alert_center.NO_SESSION, "reason_text":
            "Authorization: Bearer {{SECRET_9weylwcq}} 已失效，凭据文件 /home/zhou/.aiControl/credentials.json",
        "action_label": "打开官方客户端重新登录", "expires_in_hours": None,
        "expire_at": None, "action": "relogin"}])
    jobs_visible(monkeypatch)
    add_drill(state="ok", hours_ago=1)

    payload = api().json()
    text = json.dumps(payload, ensure_ascii=False)
    for secret in SECRETS:
        assert secret not in text, f"结构化输出里出现了 {secret!r}"
    assert "主号" in payload["markdown"]            # 账号别名照常显示，脱敏不误伤
    assert payload["report"]["blocks"][0]["status"] == "attention"


# ---------------------------------------------------------------- ⑤ 参数口径

def test_days_and_at_parameters(clock, monkeypatch):
    quiet_credentials(monkeypatch)
    jobs_visible(monkeypatch)

    clamped = api("?days=999").json()
    assert clamped["days"] == doctor_report.MAX_DAYS          # 钳制在 doctor_report 里，不另写一套
    assert api("?days=3").json()["days"] == 3
    assert api("").json()["days"] == doctor_report.DEFAULT_DAYS

    assert api("?days=abc").status_code == 422
    bad_at = api("?at=not-a-time")
    assert bad_at.status_code == 422 and "at" in bad_at.json()["detail"]
