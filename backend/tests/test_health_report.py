"""一键体检报告：六类现状一次取齐，输出能直接粘给人的 Markdown。

验收（本批）：
  ① 六节齐全，每节都有一句结论；
  ② 需关注项按严重度排序，最严重的在前（凭据 / 签到 / 账目 / 到期 / 作业 / 通知六节各一条）；
  ③ 未知与无样本写「未知」，不写 0；
  ④ 报告不含令牌 / 密钥 / Cookie / 完整凭据路径（埋雷串扫一遍）；
  ⑤ 超长被压缩，六节结论一条不丢；
  ⑥ CLI（python -m app.tools.health_report）与只读 API 输出同一份 Markdown。

数据目录沿用 tests/.testdata（conftest 兜底）。作业一类的「上次结果 / 连续失败」是进程级账本，
排序用例里替换 job_overview.overview 给出确定数据；其余五类都用真实表数据播种。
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
from helpers import jwt
from starlette.testclient import TestClient

from app import config, db, security

from conftest import subprocess_data_dir  # noqa: E402
from app.adapters import registry
from app.db import init_db, reset_data
from app.main import app
from app.services import credential_service, health_report, job_overview, settings

NOW = datetime(2026, 12, 28, 9, 0)
DAY = NOW.date()
TODAY = DAY.isoformat()
BACKEND = Path(__file__).resolve().parents[1]

#: 埋雷串：真出现任何一个都算报告泄漏（④ 反向验证就是把脱敏拆掉让这些字串漏出来）
SECRETS = ("Bearer", "sk-testonly-9f3ac1", "SECRET-2c1d", "eyJhbGciOiJIUzI1NiJ9.a.b",
           "credentials.json", ".config/aicontrol/tokens", "refresh_token=rt-probe")


@pytest.fixture()
def clock(monkeypatch):
    """固定「现在」：签到窗口、到期窗口、通知窗口都按这一刻算。"""
    now = {"t": NOW}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(config, "today", lambda: now["t"].date())
    return now


@pytest.fixture()
def client(clock):
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


# ---------------------------------------------------------------- 播种

def add(alias, platform="workbuddy", *, access_in_hours=720, issued_hours_ago=1, status="active"):
    exp = int(NOW.timestamp()) + int(access_in_hours * 3600)
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": status, "created_at": db.now(),
        "credential_ref": security.encrypt(json.dumps({"accessToken": jwt(exp=exp)}, ensure_ascii=False)),
        "credential_issued_at": (NOW - timedelta(hours=issued_hours_ago)).isoformat(timespec="seconds")})


def record(account_id, result, *, days_ago=0, code="", detail=None, gained=0):
    day = (DAY - timedelta(days=days_ago)).isoformat()
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": day, "result": result,
        "gained_points": gained, "points_before": 0, "points_after": 0, "streak_days": 0,
        "detail_json": json.dumps(detail or {}, ensure_ascii=False),
        "started_at": day + "T08:00:00", "finished_at": day + "T08:01:00",
        "attempts": 1, "code": code, "channel": "http"})


def renew_failure(account_id, kind, *, days_ago=0):
    """一条带分类的续期失败：凭据探针靠它判「已吊销 / 临时失败」。"""
    day = (DAY - timedelta(days=days_ago)).isoformat()
    return db.insert("action_records", {
        "account_id": account_id, "checkin_date": day, "action": credential_service.RENEW_ACTION,
        "target": "", "result": "failed", "gained_points": 0, "writes": 0, "attempts": 1,
        "code": "", "detail_json": json.dumps({"auth_failure": kind, "message": "平台原文"},
                                                ensure_ascii=False),
        "started_at": day + "T08:00:00", "finished_at": day + "T08:02:00"})


def balance(account_id, points, *, days_ago=0, source="balance_api"):
    day = (DAY - timedelta(days=days_ago)).isoformat()
    return db.insert("balance_snapshots", {"account_id": account_id, "day": day,
                                           "balance": points, "source": source,
                                           "ts": day + "T07:30:00"})


def ledger(account_id, change, balance_after, *, days_ago=0, ref_id=""):
    day = (DAY - timedelta(days=days_ago)).isoformat()
    return db.insert("point_ledgers", {"account_id": account_id, "ts": day + " 09:30:00",
                                       "change": change, "balance_after": balance_after,
                                       "reason": "signin", "ref_id": ref_id, "note": ""})


def expiry(account_id, points, *, days_ahead=2, label=""):
    return db.insert("point_expiries", {
        "account_id": account_id, "points": points,
        "expire_at": (DAY + timedelta(days=days_ahead)).isoformat(),
        "notified_flags": "{}", "status": "pending", "source": "reported", "ref_id": "",
        "label": label})


def notice(channel, status, error="", *, event="credential_watch", hours_ago=2, title="告警"):
    stamp = (NOW - timedelta(hours=hours_ago)).isoformat(timespec="seconds")
    return db.insert("notifications", {
        "channel": channel, "level": "warn", "title": title, "payload": "正文",
        "status": status, "error": error, "event": event, "dedup_key": "", "sent_at": stamp})


def fake_jobs(monkeypatch, jobs):
    """作业一类：给一份确定的作业总览（进程级账本在测试里不好造，口径由 job_overview 自己保证）。"""
    def overview(now=None):
        needs = len([job for job in jobs if job.get("needs_attention")])
        return {"generated_at": NOW.isoformat(timespec="seconds"),
                "timezone": config.TIMEZONE, "attention_failures": 3,
                "summary": {"total": len(jobs), "never_run": len([j for j in jobs if j.get("never_run")]),
                            "needs_attention": needs, "system": len(jobs), "task": 0,
                            "failure_count": len([j for j in jobs
                                                  if (j.get("last_run") or {}).get("status") == "failed"]),
                            "partial_count": 0},
                "jobs": jobs}
    monkeypatch.setattr(job_overview, "overview", overview)


def job(label, failures=0, *, never_run=False, status="failed"):
    return {"id": label, "kind": "system", "label": label, "task_id": None,
            "schedule": {"type": "cron", "description": "每天 08:00"},
            "next_run": None, "never_run": never_run,
            "last_run": None if never_run else {"started_at": None, "finished_at": None, "status": status},
            "last_error": None if never_run else "作业抛异常", "last_error_at": None,
            "consecutive_failures": failures, "needs_attention": failures >= 3,
            "attention_reason": f"连续失败 {failures} 次" if failures >= 3 else None}


def sample_report(client, **params):
    resp = client.get("/api/health/report", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------- ① 六节齐全 + 每节有结论

def test_all_six_sections_present_with_conclusion(client):
    aid = add("一号", access_in_hours=2)                  # 凭据临期
    record(aid, "ok", days_ago=1, gained=20)
    record(aid, "failed", days_ago=2, code="server_error")
    balance(aid, 100, days_ago=1)
    balance(aid, 150)                                    # 平台余额动了、本地没流水 → 缺流水
    expiry(aid, 300, days_ahead=2)
    notice("webhook", "failed", "通道超时")

    body = sample_report(client)
    report = body["report"]

    assert list(report["sections"]) == list(health_report.SECTION_ORDER)
    for key in health_report.SECTION_ORDER:
        section = report["sections"][key]
        assert section["label"] == health_report.SECTION_LABELS[key]
        assert isinstance(section["conclusion"], str) and len(section["conclusion"]) >= 6, key
        assert section["status"] in ("ok", "attention", "unknown"), key

    # 六节标题都在同一份 Markdown 里，顺序与常量一致
    md = body["markdown"]
    positions = [md.index(f"## {index}. {health_report.SECTION_LABELS[key]}")
                 for index, key in enumerate(health_report.SECTION_ORDER, start=1)]
    assert positions == sorted(positions)
    assert "建议动作" in md
    # 真实的异常都落到了条目里
    assert report["sections"]["ledger"]["count"] >= 1
    assert report["sections"]["notify"]["count"] >= 1


# ---------------------------------------------------------------- ② 排序：最严重的在前

def test_items_sorted_most_severe_first(client, monkeypatch):
    # 凭据：已吊销（终态）比临时失败严重
    revoked = add("吊销号", access_in_hours=720)
    transient = add("临时号", access_in_hours=720)
    renew_failure(revoked, "revoked")
    renew_failure(transient, "transient")
    # 签到：豆包 3 条失败 > WorkBuddy 1 条失败
    doubao = add("豆包号", platform="doubao")
    wb = add("WB 号", platform="workbuddy")
    for days_ago in (1, 2, 3):
        record(doubao, "failed", days_ago=days_ago, code="server_error")
    record(wb, "failed", days_ago=1, code="server_error")
    # 账目：重复入账比缺流水严重
    dup = add("重复号")
    missing = add("缺流水号")
    ledger(dup, 50, 150, ref_id="signin:dup:1")
    ledger(dup, 50, 150, ref_id="signin:dup:1")
    balance(missing, 100, days_ago=1)
    balance(missing, 160)
    # 到期：2 天后 > 5 天后
    expiry(dup, 200, days_ahead=2)
    expiry(missing, 600, days_ahead=5)
    # 通知：配好一个渠道（否则最该先处理的是「一个渠道都没配」），同一渠道 3 条 > 1 条
    settings.update({"webhook_url": "https://hooks.example.com/health"})
    for _ in range(3):
        notice("webhook", "failed", "通道超时")
    notice("email", "failed", "SMTP 拒绝")
    # 作业：连续失败 5 次 > 3 次 > 从没跑过
    fake_jobs(monkeypatch, [job("凭据巡视", 3), job("日报", 5), job("自动备份", 0, never_run=True)])

    sections = sample_report(client)["report"]["sections"]

    cred = sections["credential"]["items"]
    assert [item["who"].split("（")[0] for item in cred][:2] == ["吊销号", "临时号"]

    checkin = sections["checkin"]["items"]
    assert registry.platform_name("doubao") in checkin[0]["who"]
    assert checkin[0]["rank"] >= checkin[1]["rank"]

    assert sections["ledger"]["items"][0]["what"].find("重复入账") >= 0
    assert sections["expiry"]["items"][0]["what"].find("2 天后") >= 0
    assert sections["notify"]["items"][0]["what"].find("3 条") >= 0
    jobs = sections["jobs"]["items"]
    assert [item["who"] for item in jobs] == ["日报", "凭据巡视"]
    ranks = [item["rank"] for item in sections["credential"]["items"]]
    assert ranks == sorted(ranks, reverse=True)


# ---------------------------------------------------------------- ③ 未知 / 无样本不写 0

def test_unknown_and_no_sample_never_rendered_as_zero(client):
    # 一个账号都没有：凭据 / 签到 / 账目 / 到期 / 通知五类都是「无样本」，不许写成 0
    body = sample_report(client)
    sections = body["report"]["sections"]
    md = body["markdown"]

    assert sections["credential"]["stats"]["total"] == 0
    assert "无样本" in sections["credential"]["conclusion"]
    assert sections["checkin"]["stats"]["success_rate"] is None
    assert "未知" in sections["checkin"]["conclusion"]
    assert sections["expiry"]["stats"]["points"] is None
    assert sections["ledger"]["stats"]["checked"] == 0
    assert "无样本" in sections["ledger"]["conclusion"]
    assert "无样本" in sections["notify"]["conclusion"] or "没有配置" in sections["notify"]["conclusion"]
    # 未知不许写成 0 / 0%
    assert "0%" not in md
    assert "成功率 0" not in md and "到期 0 分" not in md
    assert sections["checkin"]["status"] == "unknown"
    assert sections["expiry"]["status"] == "unknown"


# ---------------------------------------------------------------- ④ 不含令牌 / 密钥 / 凭据路径

def test_report_contains_no_secret_material(client):
    aid = add("哨兵号")
    renew_failure(aid, "revoked")                 # 让它进「凭据」条目，别名才会出现在正文里
    record(aid, "failed", days_ago=1, code="auth_failed",
           detail={"message": "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.a.b 被拒绝"})
    # 通知的错误原文里塞满令牌与凭据路径（这些是真实场景里最容易泄的字段）
    notice("webhook", "failed",
           "token=SECRET-2c1d 失效；refresh_token=rt-probe；"
           "读取 /home/u/.config/aicontrol/tokens/credentials.json 失败；"
           "上游回 sk-testonly-9f3ac1 无效")
    db.insert("accounts", {"platform": "workbuddy", "alias": "密钥号", "status": "active",
                           "created_at": db.now(),
                           "credential_ref": security.encrypt(json.dumps(
                               {"refreshToken": "SECRET-2c1d"}, ensure_ascii=False))})

    md = sample_report(client)["markdown"]
    for secret in SECRETS:
        assert secret not in md, f"报告里出现了敏感字样：{secret}"
    assert "凭据路径" not in md
    # 该留的还在：账号只给名称与平台
    assert "哨兵号" in md


# ---------------------------------------------------------------- ⑤ 超长被压缩且不丢结论

def test_long_report_is_compressed_without_losing_conclusions(client, monkeypatch):
    for index in range(6):                       # 多账号多平台 → 条目多、正文长
        aid = add(f"批量号{index}", platform="doubao" if index % 2 else "workbuddy")
        for days_ago in (1, 2, 3):
            record(aid, "failed", days_ago=days_ago, code="server_error")
        balance(aid, 100, days_ago=1)
        balance(aid, 180)
        expiry(aid, 500, days_ahead=index + 1)
    for _ in range(12):
        notice("webhook", "failed", "通道超时")
    fake_jobs(monkeypatch, [job(f"作业{index}", 5) for index in range(5)])

    report = sample_report(client)["report"]
    full = health_report.render(report)
    assert len(full) <= health_report.MAX_CHARS

    squeezed = health_report.render(report, limit=1000)
    assert len(squeezed) <= 1000
    assert len(squeezed) < len(full)
    for index, key in enumerate(health_report.SECTION_ORDER, start=1):
        assert f"## {index}. {health_report.SECTION_LABELS[key]}" in squeezed
        assert report["sections"][key]["conclusion"] in squeezed
    assert "压缩" in squeezed


# ---------------------------------------------------------------- ⑥ CLI 与 API 同一份 Markdown

def test_cli_and_api_return_the_same_markdown(client, capsys):
    aid = add("一号", access_in_hours=2)
    record(aid, "ok", days_ago=1)
    expiry(aid, 300, days_ahead=2)

    from app.tools import health_report as cli

    assert cli.main(["--at", NOW.isoformat(timespec="seconds")]) == 0
    cli_md = capsys.readouterr().out
    api_md = sample_report(client, at=NOW.isoformat(timespec="seconds"))["markdown"]
    assert cli_md.strip() == api_md.strip()


def test_cli_runs_as_a_module(client, tmp_path):
    """真正跑一次 python -m：入口在大盘上能用（子进程没有活的调度器，只核对六节都在）。

    子进程跑在自己那份库副本上（subprocess_data_dir）：共用同一个库时它退出会把 -wal/-shm
    删掉，父进程里后台线程缓存的连接还指着旧 wal-index，会把 WAL 写花。
    """
    add("一号")
    env = {**os.environ, "AICTRL_DATA_DIR": str(subprocess_data_dir(tmp_path)), "AICTRL_SEED": "0",
           "PYTHONIOENCODING": "utf-8"}
    done = subprocess.run([sys.executable, "-m", "app.tools.health_report",
                           "--at", NOW.isoformat(timespec="seconds")],
                          cwd=str(BACKEND), env=env, capture_output=True, timeout=180)
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    text = done.stdout.decode("utf-8")
    assert "# aiControl 体检报告" in text
    for index, key in enumerate(health_report.SECTION_ORDER, start=1):
        assert f"## {index}. {health_report.SECTION_LABELS[key]}" in text
