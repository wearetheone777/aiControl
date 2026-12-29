"""日报汇总追加的三块昨日结论：凭据未读告警 / 备份演练 / 昨日签到与积分（先红后绿 + 反向验证）。

验收口径（本批）：
  ① 三块都出现在日报里，各有可读结论句（不是原始 JSON）；
  ② 演练降级（没有 manifest 只能比行数）写成「降级通过」，并带「无法校 sha256」的限定；
  ③ 演练不一致被突出成「需关注」；
  ④ 无数据 / 没跑过写「未运行」并说清为什么，不写 0；
  ⑤ 现有段落与字段一个字都不变（只追加）——快照对比 + /api/notify/report 老字段仍在；
  ⑥ 反向验证：把 degraded 当失败渲染 → ② 必红。

只读：本模块不碰 cred_alert_center / backup_drill_job / health_report 的实现，数据一律直接造在测试库里。
数据目录用 conftest 的兜底（本工作树的 backend/tests/.testdata）；撞到 pytest 单进程锁就等，不绕锁。
"""
import json
import os
import re
from datetime import datetime

os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import jwt
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import daily_rollup, job_overview, notifier

NOW = datetime(2026, 12, 29, 21, 30)          # 日报时间（默认 21:30）之后
YDAY = "2026-12-28"                            # 「昨日」
DIGITS = re.compile(r"\d")


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    job_overview.reset()
    yield
    reset_data()
    job_overview.reset()


@pytest.fixture()
def clock(monkeypatch):
    """把「现在」固定在 2026-12-29 21:30（昨日 = 2026-12-28）。"""
    monkeypatch.setattr(config, "now", lambda: NOW)
    monkeypatch.setattr(config, "today", lambda: NOW.date())
    return NOW


def add_account(alias="一号", platform="doubao", *, access_in_hours=720):
    """一个启用中的账号：凭据里只有一个 accessToken（JWT），到期时间按 access_in_hours 造。"""
    exp = int(NOW.timestamp()) + int(access_in_hours * 3600)
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": "active",
        "credential_ref": security.encrypt(json.dumps({"accessToken": jwt(exp=exp)})),
        "created_at": db.now(), "credential_issued_at": db.now()})


def add_alert(account_id, kind, *, alias="一号", platform="doubao", hours=None, expire_at=None,
              day=YDAY, read=False, reason="登录态已失效"):
    """一条未读告警台账行（凭据类的四种 kind 之一）。"""
    return db.insert("cred_alerts", {
        "account_id": int(account_id), "kind": kind, "event_date": day,
        "alias": alias, "platform": platform, "reason": reason,
        "expire_at": expire_at, "expires_in_hours": hours,
        "action": "relogin", "action_label": "重新登录",
        "seen_at": db.now(), "read_at": db.now() if read else None, "updated_at": db.now()})


def add_drill(state="ok", *, day=YDAY, elapsed_ms=412, tables_total=3, tables_ok=3, differences=0,
              message="", file_name=None):
    """一条演练结论台账行；state 是界面四态（ok / degraded / inconsistent / failed）。"""
    conclusion = {"ok": "ok", "degraded": "ok", "inconsistent": "inconsistent"}.get(state, "error")
    return db.insert("backup_drill_runs", {
        "trigger": "scheduled", "run_date": day, "started_at": f"{day}T03:45:00",
        "finished_at": f"{day}T03:45:01", "elapsed_ms": elapsed_ms,
        "file_name": file_name or f"auto-{day.replace('-', '')}-033000.json",
        "file_size": 4096, "file_kind": "sqlite" if state == "degraded" else "envelope",
        "encryption": "", "conclusion": conclusion, "state": state,
        "degraded": 1 if state == "degraded" else 0,
        "degrade_reason": ("这份备份没有 manifest（直接拷贝的 sqlite 库），只能做 integrity_check + "
                           "逐表行数对账，无法校验 sha256") if state == "degraded" else "",
        "message": message, "tables_total": tables_total, "tables_ok": tables_ok,
        "differences": differences, "detail_json": "{}"})


def add_checkin(account_id, result="ok", *, day=YDAY, message=""):
    return db.insert("checkin_records", {
        "account_id": int(account_id), "checkin_date": day, "result": result,
        "detail_json": json.dumps({"message": message, "code": ""}, ensure_ascii=False),
        "started_at": db.now(), "finished_at": db.now()})


def add_points(account_id, change, *, day=YDAY, reason="signin"):
    return db.insert("point_ledgers", {"account_id": int(account_id), "ts": f"{day}T08:05:00",
                                        "change": int(change), "balance_after": 100, "reason": reason})


def block(key):
    return daily_rollup.collect(NOW)["blocks"][key]


def report_lines():
    return notifier.report_message(NOW)["lines"]


# ---------------------------------------------------------------- ① 三块都在

def test_three_blocks_appear_with_conclusions(clock):
    one = add_account("一号")
    two = add_account("二号")
    three = add_account("三号")
    add_alert(one, "expired", hours=-2.5, expire_at="2026-12-28T19:00:00", alias="一号")
    add_alert(two, "expiring_soon", hours=18.5, expire_at="2026-12-30T12:00:00", alias="二号")
    add_drill("ok")
    add_checkin(one, "ok")
    add_checkin(two, "failed", message="平台 503：服务暂时不可用")
    add_checkin(three, "no_session", message="登录态失效")
    add_points(one, 60)
    add_points(two, 60)

    text = "\n".join(report_lines())
    assert daily_rollup.ROLLUP_HEADING in text
    for key in daily_rollup.BLOCK_ORDER:
        line = block(key)["line"]
        assert line.startswith(daily_rollup.BLOCK_LABELS[key] + "："), line
        assert "{" not in line and "}" not in line, f"结论句不许是原始 JSON：{line}"
        assert line in text, f"{key} 这一块没进日报：{line}"
    assert "未读告警 2 条" in text
    assert "已失效 1" in text and "即将到期 1" in text
    assert "一号" in text                                   # 最紧迫那条的账号
    assert "昨日一致" in text
    assert "成功 1" in text and "失败 1" in text and "需人工 1" in text
    assert "积分入账 +120" in text

    md = notifier.report_markdown(NOW)                        # 日报能单独出 Markdown
    assert md.startswith("## aiControl 日报")
    assert "### 昨日结论" in md
    for key in daily_rollup.BLOCK_ORDER:
        assert daily_rollup.BLOCK_LABELS[key] + "：" in md


# ---------------------------------------------------------------- ② 降级通过

def assert_degraded_block(line, blk):
    """② 的断言：抽成函数是为了反向验证能拿它证明「改坏就变红」。"""
    assert blk["state"] == "degraded", blk
    assert blk["status"] == "ok", blk                        # 降级通过不是失败，不进「需关注」
    assert "降级通过" in line, line
    assert "只能比行数" in line, line
    assert "无法校 sha256" in line, line
    assert "失败" not in line, line


def test_degraded_is_pass_with_sha256_caveat(clock):
    add_account("一号")
    add_drill("degraded", elapsed_ms=417)
    blk = block("backup_drill")
    assert_degraded_block(blk["line"], blk)
    assert "417 ms" in blk["line"]
    assert "3/3 张表相符" in blk["line"]
    assert blk["line"] in "\n".join(report_lines())


# ---------------------------------------------------------------- ③ 不一致要突出

def test_inconsistent_is_flagged_for_attention(clock):
    add_account("一号")
    add_drill("inconsistent", tables_total=5, tables_ok=3, differences=2)
    blk = block("backup_drill")
    assert blk["status"] == "attention"
    assert "不一致" in blk["line"]
    assert "需关注" in blk["line"]
    assert "未读告警" in blk["line"]                         # 已进未读告警，不是静默
    assert "失败" not in blk["line"]


# ---------------------------------------------------------------- ④ 无数据写「未运行」

def test_missing_data_says_not_run_not_zero(clock):
    text = "\n".join(report_lines())                         # 一个账号、一条记录都没有
    for key in daily_rollup.BLOCK_ORDER:
        blk = block(key)
        assert blk["status"] == "not_run", blk
        assert daily_rollup.NOT_RUN in blk["line"], blk["line"]
        assert DIGITS.search(blk["line"]) is None, f"无数据时不许写数字（尤其 0）：{blk['line']}"
        assert blk["line"] in text
    assert "未读台账里还没有任何记录" in block("credential_alerts")["line"]
    assert "还没有任何演练记录" in block("backup_drill")["line"]
    assert "昨天没有签到记录" in block("checkin_points")["line"]


def test_drill_disabled_is_reported_as_not_run_with_reason(clock, monkeypatch):
    """作业被关掉（时间留空）也要说清为什么没跑，而不是写 0。"""
    from app.services import settings

    monkeypatch.setattr(settings, "get", lambda key, default=None: "" if key == "backup_drill_time" else default)
    blk = block("backup_drill")
    assert blk["status"] == "not_run"
    assert "未运行" in blk["line"] and "作业未启用" in blk["line"]


# ---------------------------------------------------------------- ⑤ 只追加、不改老段落

def test_existing_sections_and_fields_unchanged(clock, monkeypatch):
    expired = add_account("过期号", access_in_hours=-2)      # 让老段落（需要处理）非空
    add_account("正常号")
    add_drill("degraded")                                    # 新块必然有内容
    add_checkin(expired, "ok")

    full = notifier.report_message(NOW)
    with monkeypatch.context() as patch:                      # 把新块摘掉 = 改动前的日报
        patch.setattr(daily_rollup, "collect", lambda now=None: {"blocks": {}})
        legacy = notifier.report_message(NOW)

    assert full["title"] == legacy["title"]                   # 标题、等级不变
    assert full["level"] == legacy["level"]
    assert {"title", "lines", "level"} <= set(full)          # 老字段一个不少
    # 三块之前的老段落必须一字不变。三块之后（含 2026-12-29 新加的「凭据周报：…」那一行）本批不算老段落，
    # 所以两边都先切到「昨日结论」小标题之前再比。
    def _old_prefix(lines):
        cut = lines.index(daily_rollup.ROLLUP_HEADING) if daily_rollup.ROLLUP_HEADING in lines else len(lines)
        return [line for line in lines[:cut] if not line.startswith("凭据周报：")]

    assert _old_prefix(full["lines"]) == _old_prefix(legacy["lines"]), "老段落被改动了"
    assert len(full["lines"]) > len(legacy["lines"]), "新块没追加进去"

    with TestClient(app) as client:                           # 接口老字段不变、Markdown 可单独取
        resp = client.get("/api/notify/report")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert {"title", "lines", "text", "level"} <= set(data)
    assert data["title"].startswith("aiControl 日报")
    assert data["level"] in ("info", "warn", "critical")
    assert data["markdown"].startswith("## aiControl 日报")
    assert "### 昨日结论" in data["markdown"]
    assert data["markdown"].split("### 昨日结论")[0].count("\n- ") > 0   # 老段落还在 Markdown 里


# ---------------------------------------------------------------- ⑥ 反向验证

def test_reverse_degraded_rendered_as_failure_turns_case2_red(clock, monkeypatch):
    """反向验证：把 degraded 当失败渲染（_drill_state 一律回 failed）→ ② 必须变红。

    这条用例证明 ② 真的钉在「降级通过 ≠ 失败」这条分界上，而不是恰好通过。
    """
    add_account("一号")
    add_drill("degraded")
    monkeypatch.setattr(daily_rollup, "_drill_state", lambda row: "failed")
    broken = block("backup_drill")
    with pytest.raises(AssertionError):
        assert_degraded_block(broken["line"], broken)

# ---------------------------------------------------------------- ⑦ 外部会话账号：一行迁移建议（Bunny 任务）

def add_external_account(alias="WorkBuddy-32", platform="workbuddy"):
    """一个外部会话账号：凭据带客户端 auth 文件指针（session_source 推断为 external，只读）。"""
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": "active",
        "credential_ref": security.encrypt(json.dumps({"accessToken": "t", "authFile": "C:/client/auth.json"})),
        "created_at": db.now(), "credential_issued_at": db.now()})


def test_credential_block_carries_external_session_advice(clock):
    """外部会话账号在日报凭据块里占一句：数量 + 迁移入口；英文侧同一句且零 CJK。

    这句是**独立**于四类未读告警的另一件事：账号可能一切正常，只是客户端切号就会失效。
    """
    from app.services import daily_report_text, report_text

    add_external_account()
    add_account("本地号")                       # 台账还没有任何记录：走「未运行」那一支也要带上这句
    report = daily_rollup.collect(now=NOW)
    line = report["blocks"]["credential_alerts"]["line"]
    assert "外部会话 1 个" in line
    assert "迁移到本项目登录" in line
    assert "\n" not in line                    # 一行
    assert report["blocks"]["credential_alerts"]["external"]["count"] == 1

    en = "\n".join(report_text.render(node, "en") for node in daily_report_text.rollup_nodes(report))
    assert "read-only sessions imported from a client" in en
    assert "Migrate to a sign-in of this project" in en
    assert not report_text.has_cjk(en), en


def test_no_external_accounts_leaves_no_placeholder(clock):
    """没有 external 账号时这句不占位：不写「外部会话 0 个」，英文侧也不留半句。"""
    from app.services import daily_report_text, report_text

    add_account("本地号")
    report = daily_rollup.collect(now=NOW)
    blk = report["blocks"]["credential_alerts"]
    assert "外部会话" not in blk["line"]
    assert blk["external"]["count"] == 0
    en = "\n".join(report_text.render(node, "en") for node in daily_report_text.rollup_nodes(report))
    assert "read-only sessions" not in en


def test_reverse_external_line_always_on_turns_placeholder_case_red(clock, monkeypatch):
    """反向验证：把这句改成「不管有没有都写」（count 恒为 1）→ 不占位那条必须变红。"""
    add_account("本地号")
    monkeypatch.setattr(daily_rollup, "_external_sessions", lambda: {"count": 1, "accounts": []})
    broken = block("credential_alerts")
    with pytest.raises(AssertionError):
        assert "外部会话" not in broken["line"]

