"""体检报告的两种语言（2026-12-29）：英文界面不再出现中文的结论句 / 建议句。

真实验收拓出的缺陷：英文报告页外壳已是英文（Credentials / Needs attention / 5 items），但「Top 3 to handle first」
里的建议句仍是中文，例如「千问办公 QwenWork 失败 3 条，成功率 0.0%（需重新登录 3）」。
根因不是词条漏登记，而是这些句子在 services/health_report 里用 f-string 直接拼中文，绕过了语言层。

本批把面向用户的整句收敛成 services/report_text 的「code + 参数」，由那一张表渲染中文与英文两份成品：
接口里同时给出 conclusion / conclusion_en / conclusion_msg（what、advice、建议动作同理），页面按语言取。

五条验收：
  ① 英文成品里没有中日韩字符（结论句、建议句、建议动作、抬头）；
  ② 中文成品与改动前逐字相同（基线快照，来自改动前代码实跑的结果）；
  ③ 未知 code 走兜底、不抛异常（后端给 ASCII 兜底句，前端 rptText 也不漏中文）；
  ④ 接口里 code + 参数可见，且结论 / 建议的参数里没有中文长句；
  ⑤ Markdown 导出两种语言各自正确（中文那份仍是老口径，英文那份整篇英文）。

反向验证：把某条建议改回「后端拼中文」（report_text 里那条 en 删掉）→ ① 必红。

数据目录 AICTRL_DATA_DIR=backend/tests/.testdata；④⑤的接口用例用临时库播种，不碰真实数据。
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata"))
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import jwt
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import (account_health, audit_items, checkin_quality, checkin_tally,
                          expiry_forecast, health_report, job_overview, notifier, report_text)

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")

#: 中文里不该出现在英文成品里的字符（平假名 / 片假名 / 汉字 / 谚文）
CJK = re.compile("[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")

NOW = datetime(2026, 12, 28, 9, 0)


# ================================================================ 场景：假服务数据（不碰库）

def _cred(monkeypatch, total=0, by_state=None, needs=0, entries=None):
    monkeypatch.setattr(account_health, "overview", lambda days=7, now=None: {
        "counts": {"total": total, "by_state": by_state or {}, "needs_attention": needs,
                   "unknown_balance": 0, "unknown_checkin_rate": 0},
        "accounts": entries or []})


def _entry(alias, platform_name, state, severity, since, reason, needs=True):
    return {"alias": alias, "platform_name": platform_name, "credential_state": state,
            "severity": severity, "days_since_auth_ok": since, "needs_attention": needs,
            "attention_reason": reason, "credential_reason": ""}


def _checkin(monkeypatch, summary=None, platforms=None):
    base = {"success_rate": None, "no_data": True, "failed": 0, "no_activity": 0, "signed": 0,
            "attempt_records": 0, "success_rate_delta": None, "previous_success_rate": None,
            "duration": {}}
    base.update(summary or {})
    monkeypatch.setattr(checkin_quality, "report",
                        lambda days=7, today=None: {"summary": base, "platforms": platforms or []})


def _tally(monkeypatch, active=None, deleted=0):
    payload = {"accounts": 0, "signed": 0, "failed": 0, "retrying": 0, "not_run": 0,
               "no_activity": 0, "concluded_not_signed": 0, "not_succeeded": 0, "stale_ignored": 0}
    payload.update(active or {})
    monkeypatch.setattr(checkin_tally, "day", lambda day: {
        "active": payload, "deleted": {"records": deleted}, "inactive": {"accounts": 0}})


def _ledger(monkeypatch, checked=0, items=None, by_kind=None):
    monkeypatch.setattr(audit_items, "collect", lambda day_from=None, day_to=None: {
        "summary": {"checked": checked, "by_kind": by_kind or {}}, "items": items or []})


def _expiry(monkeypatch, count=0, unknown=0, points=None, unknown_accounts=0, days=None):
    rows = days or []
    monkeypatch.setattr(expiry_forecast, "forecast", lambda days=7, today=None: {
        "total": {"count": count, "unknown_count": unknown, "points": points,
                  "unknown_accounts": unknown_accounts, "estimated_points": 0}, "days": rows})


def _jobs(monkeypatch, total=0, needs=0, failures=0, partial=0, never=0, rows=None):
    monkeypatch.setattr(job_overview, "overview", lambda now=None: {
        "summary": {"total": total, "needs_attention": needs, "failure_count": failures,
                    "partial_count": partial, "never_run": never},
        "jobs": rows or []})


def _notify(monkeypatch, channels=(), rows=()):
    monkeypatch.setattr(notifier, "configured_channels", lambda: list(channels))
    monkeypatch.setattr(notifier, "history", lambda since=None, limit=500: list(rows))


def _note(channel, status, error="", event="credential_watch"):
    return {"channel": channel, "status": status, "error": error, "event": event}


def _empty_everything(monkeypatch):
    _cred(monkeypatch)
    _checkin(monkeypatch)
    _tally(monkeypatch)
    _ledger(monkeypatch)
    _expiry(monkeypatch)
    _jobs(monkeypatch)
    _notify(monkeypatch)


def _busy(monkeypatch):
    """六类都有东西：和改动前基线快照用同一个场景，逐字比对。"""
    _cred(monkeypatch, total=4, by_state={"alive": 1, "revoked": 1, "stale": 1, "transient": 0,
                                          "unknown": 1}, needs=2,
          entries=[_entry("千问办公主号", "千问办公 QwenWork", "revoked", 0, 3,
                          "凭据已被服务端吊销（终态，不会自动重试）"),
                   _entry("讯飞号", "讯飞 Loomy", "stale", 1, None, "连续 5 天没有成功鉴权"),
                   _entry("正常号", "WorkBuddy", "alive", 4, 0, "", needs=False)])
    _checkin(monkeypatch,
             summary={"success_rate": 0.0, "no_data": False, "failed": 4, "signed": 0, "attempt_records": 4},
             platforms=[{"platform": "qwenwork", "platform_name": "千问办公 QwenWork", "failed": 3,
                         "success_rate": 0.0, "failure_kinds": {"relogin": 3}},
                        {"platform": "loomy", "platform_name": "讯飞 Loomy", "failed": 1,
                         "success_rate": 0.5, "failure_kinds": {"temporary": 1, "unknown": 1}}])
    _tally(monkeypatch, {"accounts": 6, "signed": 1, "failed": 3, "retrying": 1, "not_run": 2,
                         "no_activity": 1, "concluded_not_signed": 5, "not_succeeded": 5}, deleted=1)
    _ledger(monkeypatch, checked=6, by_kind={"missing_ledger": 1, "duplicate_ledger": 1}, items=[
        {"kind": "duplicate_ledger", "title": "重复入账",
         "advice": audit_items.KINDS["duplicate_ledger"]["advice"], "account_id": 2, "alias": "重复号",
         "platform": "workbuddy", "date": "2026-12-27", "diff": None},
        {"kind": "missing_ledger", "title": "缺流水",
         "advice": audit_items.KINDS["missing_ledger"]["advice"], "account_id": 3, "alias": "缺流水号",
         "platform": "doubao", "date": "2026-12-26", "diff": 12}])
    _expiry(monkeypatch, count=2, unknown=1, points=300, unknown_accounts=1, days=[
        {"items": [{"alias": "副号", "platform": "Qoder", "platform_key": "qoder", "points": 300,
                    "expire_at": "2026-12-31", "days_left": 3}]}])
    _jobs(monkeypatch, total=4, needs=1, failures=1, partial=0, never=2, rows=[
        {"label": "凭据巡视", "needs_attention": True, "consecutive_failures": 5,
         "attention_reason": "连续失败 5 次，达到阈值 3 次（最近一次：作业抛异常）"},
        {"label": "日报", "needs_attention": True, "consecutive_failures": 3, "attention_reason": None}])
    _notify(monkeypatch, channels=("webhook",), rows=[
        _note("webhook", "failed", "通道超时", "checkin_failed"),
        _note("webhook", "failed", "通道超时", "checkin_failed"),
        _note("webhook", "failed", "", "checkin_failed")])


# ================================================================ ① 英文成品不含中文

def test_english_texts_have_no_chinese(monkeypatch):
    _busy(monkeypatch)
    body = health_report.collect(days=7)
    report = body["report"]

    assert not CJK.search(report["headline_en"]), report["headline_en"]
    checked = 0
    for key in health_report.SECTION_ORDER:
        section = report["sections"][key]
        assert section["conclusion_en"], key
        assert not CJK.search(section["conclusion_en"]), f"{key} 的英文结论里还有中文：{section['conclusion_en']}"
        checked += 1
        for item in section["items"]:
            # who / who_en 里是账号别名（用户数据，不翻译）；这里只看结论句与建议句
            assert not CJK.search(item["what_en"]), f"{key} 的英文 what 里还有中文：{item['what_en']}"
            assert not CJK.search(item["advice_en"]), f"{key} 的英文 advice 里还有中文：{item['advice_en']}"
            checked += 2
    assert checked > 12                     # 六节 + 若干条目：用例真的覆盖到了

    assert report["advice_items"], "末尾建议动作不能是空的"
    for entry in report["advice_items"]:
        assert not CJK.search(entry["text_en"]), f"英文建议动作里还有中文：{entry['text_en']}"

    # 英文成品不是把中文抄过来的空壳：抽查几句关键内容
    assert "failed" in report["sections"]["checkin"]["items"][0]["what_en"]
    assert report["sections"]["checkin"]["items"][0]["what_en"].startswith("3 failed")
    assert report["headline_en"] == "10 items need attention"
    # 英文动词跟着数量走：改回「1 item need attention」这类半机翻就红
    one = {"total_attention": 1, "unknown_sections": 0}
    assert health_report._headline(one, "en") == "1 item needs attention"
    assert health_report._headline({"total_attention": 1, "unknown_sections": 2}, "en") == \
        "1 item needs attention, 2 areas unknown"
    assert report["advice_items"][0]["text_en"].startswith("Credentials: ")


# ================================================================ ② 中文成品与改动前一致
#: 基线快照：改动前（8bfbc68）跑同一份场景得到的原文，逐字抄下来。改一句话就会红。
BASELINE_CONCLUSIONS = {
    "credential": "在册账号 4 个：正常 1、已吊销 1、疑似吊销 1、临时失败 0、活性未知 1；需处理 2 个",
    "checkin": ("今天：在册且启用 6 个，已签 1、没签成 5（失败 3、等补跑 1、平台无签到活动 1），未开始 2；"
                "回收站 1 个账号今天有记录不计入；近 7 天（在册，含停用 / 失效）成功率 0.0%（0/4 条），"
                "失败 4 条；上期无样本"),
    "ledger": "近 7 天自检 6 个账号日，异常 2 条（缺流水 1、重复入账 1）",
    "expiry": "未来 7 天 2 笔到期共 300 积分（另有 1 笔金额未知）",
    "jobs": "4 个作业：需关注 1，上次失败 1，部分成功 0；2 个还没跑过（上次结果未知）",
    "notify": "近 7 天 3 条通知没送达（共 3 条）",
}
BASELINE_ITEMS = {
    "credential": [("千问办公主号（千问办公 QwenWork）", "凭据已被服务端吊销（终态，不会自动重试）",
                    "到「账号详情」重新登录或重新导入凭据（终态，不会自动重试）"),
                   ("讯飞号（讯飞 Loomy）", "连续 5 天没有成功鉴权",
                    "先在官方客户端确认已登录，再回面板点「测试连接」同步")],
    "checkin": [("千问办公 QwenWork", "失败 3 条，成功率 0.0%（需重新登录 3）",
                 "到「签到」页看失败明细；同一账号反复失败按凭据提示重新登录"),
                ("讯飞 Loomy", "失败 1 条，成功率 50.0%（临时故障 1、说不清 1）",
                 "到「签到」页看失败明细；同一账号反复失败按凭据提示重新登录")],
    "ledger": [("重复号（WorkBuddy）", "重复入账（12-27）",
                "核对这些流水 id：重复行不会被自动删除，确认后由人决定回滚方式"),
               ("缺流水号（豆包）", "缺流水（12-26）：差额 12",
                "先点重算：能凭当天签到记录/余额采样补记就补记；仍补不上再手工核对平台账单")],
    "expiry": [("副号（Qoder）", "300 积分，2026-12-31 到期（3 天后）", "到期前用掉或转成长期额度")],
    "jobs": [("凭据巡视", "连续失败 5 次，达到阈值 3 次（最近一次：作业抛异常）",
              "到「作业」页看运行日志，先修最近一次的错误"),
             ("日报", "连续失败 3 次", "到「作业」页看运行日志，先修最近一次的错误")],
    "notify": [("webhook 渠道「checkin_failed」", "3 条：通道超时",
                "检查渠道配置与网络；到「通知」页对失败的记录点重发")],
}
BASELINE_ADVICE = [
    "凭据：到「账号详情」重新登录或重新导入凭据（终态，不会自动重试）",
    "签到：到「签到」页看失败明细；同一账号反复失败按凭据提示重新登录",
    "账目：核对这些流水 id：重复行不会被自动删除，确认后由人决定回滚方式",
    "到期：到期前用掉或转成长期额度",
    "作业：到「作业」页看运行日志，先修最近一次的错误",
]
BASELINE_EMPTY_CONCLUSIONS = {
    "credential": "在册账号 0 个（无样本）：先导入一个账号，才有凭据现状可看",
    "checkin": "今天没有在册且启用的账号（无样本）；近 7 天没有可判定的签到记录：成功率未知（0 条无活动记录不进分母）",
    "ledger": "近 7 天没有可自检的账目（无样本）：先跑一轮签到与余额读数",
    "expiry": "未来 7 天没有已知到期（无样本）",
    "jobs": "调度器里没有作业（无样本）：服务可能没在跑，或这一进程没有排期",
    "notify": "没有配置任何通知渠道：告警发不出去，送达情况未知",
}
BASELINE_EMPTY_ADVICE = [
    "凭据：先在「账号」页导入或重新登录一个账号，才有凭据现状可看",
    "签到：先跑一轮签到，成功率才有样本",
    "账目：签到与余额读数各跑一天，账目才有可自检的样本",
    "到期：到期数据要平台上报或规则估算一次才有",
    "作业：确认服务在跑、作业已排期，作业总览才有上次结果",
]


def test_chinese_texts_match_the_baseline(monkeypatch):
    _busy(monkeypatch)
    report = health_report.collect(days=7)["report"]

    for key, expected in BASELINE_CONCLUSIONS.items():
        assert report["sections"][key]["conclusion"] == expected, key
    for key, rows in BASELINE_ITEMS.items():
        got = [(item["who"], item["what"], item["advice"]) for item in report["sections"][key]["items"]]
        assert got == rows, key
    assert report["advice"] == BASELINE_ADVICE
    assert report["headline"] == "需关注 10 项"


@pytest.fixture()
def fresh(monkeypatch):
    """把六类都换成空数据：无样本的写法也要逐字对上，不能因为改语言层变了口吻。"""
    _empty_everything(monkeypatch)
    return monkeypatch


def test_chinese_no_sample_texts_match_the_baseline(fresh):
    report = health_report.collect(days=7)["report"]
    for key, expected in BASELINE_EMPTY_CONCLUSIONS.items():
        assert report["sections"][key]["conclusion"] == expected, key
    assert report["advice"] == BASELINE_EMPTY_ADVICE
    assert report["headline"] == "需关注 1 项，6 类未知"


# ================================================================ ③ 未知 code 走兜底

def test_unknown_code_falls_back_instead_of_leaking_chinese():
    unknown = {"code": "report.no_such_code", "params": {}}
    assert report_text.render(unknown, "en") == report_text.FALLBACK_EN
    assert report_text.FALLBACK_EN.isascii()
    assert not CJK.search(report_text.render(unknown, "en"))
    assert "report.no_such_code" in report_text.render(unknown, "zh")      # 中文侧要能一眼看出缺哪条
    # 空值、空列表、嵌套缺参都不抛异常
    assert report_text.render(None) == "" and report_text.render(None, "en") == ""
    assert report_text.render(report_text.mlist([]), "en") == ""
    nested = report_text.msg("advice.item", label=unknown, text=unknown)
    assert CJK.search(report_text.render(nested, "zh"))
    assert report_text.render(nested, "en").count(report_text.FALLBACK_EN) == 2
    # 参数缺了按空串处理，不抛 KeyError（降级成不完整的一句，但仍然是英文、不抛异常）
    degraded = report_text.render(report_text.msg("headline.attention", n=3), "en")
    assert degraded.startswith("3 ") and "attention" in degraded and not CJK.search(degraded)


@needs_node
def test_frontend_unknown_english_falls_back_to_ascii(tmp_path):
    """后端没给英文、字典也翻不出来时，英文页面给 ASCII 兜底句——绝不把中文丢给英文界面。"""
    out = _run_node(tmp_path, STUB + r"""
      const page = await pageHealthReport();
      return { text: page.html.replace(/<[^>]+>/g, ' '), hasEn: rptLangIsEn(),
               picked: rptText('后端没说英文的句子', ''),
               pickedZhField: rptText('中文照旧', ''),
               advice: rptAdviceHtml(fixture.pay.report.advice, fixture.pay.report.advice_items) };
    """, {"pay": _zh_only_payload()})
    assert out["hasEn"] is True
    assert out["picked"] == "(text unavailable)"                      # 不漏中文
    assert out["pickedZhField"] == "(text unavailable)"               # 英文模式下连中文字段也不直接显示
    assert "(text unavailable)" in out["text"]                        # 整页渲染同样走兜底
    assert "(text unavailable)" in out["advice"]                      # 建议动作也是兜底，不是中文


# ================================================================ ④ 接口里的结构化字段
@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def _add_account(alias, platform="workbuddy", *, status="active"):
    exp = int(NOW.timestamp()) + 720 * 3600
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": status, "created_at": db.now(),
        "credential_ref": security.encrypt(json.dumps({"accessToken": jwt(exp=exp)}, ensure_ascii=False)),
        "credential_issued_at": (NOW - timedelta(hours=1)).isoformat(timespec="seconds")})


def _revoked(account_id):
    day = NOW.date().isoformat()
    return db.insert("action_records", {
        "account_id": account_id, "checkin_date": day, "action": "renew", "target": "",
        "result": "failed", "gained_points": 0, "writes": 0, "attempts": 1, "code": "",
        "detail_json": json.dumps({"auth_failure": "revoked", "message": "平台原文"}, ensure_ascii=False),
        "started_at": day + "T08:00:00", "finished_at": day + "T08:02:00"})


def _failed_checkin(account_id, code="server_error"):
    day = NOW.date().isoformat()
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": day, "result": "failed", "gained_points": 0,
        "points_before": 0, "points_after": 0, "streak_days": 0, "detail_json": "{}",
        "started_at": day + "T08:00:00", "finished_at": day + "T08:01:00", "attempts": 1,
        "code": code, "channel": "http"})


def test_api_exposes_structured_texts_without_chinese_in_english(client):
    aid = _add_account("主号")
    _revoked(aid)
    _failed_checkin(aid)
    resp = client.get("/api/health/report", params={"days": 7})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    report = body["report"]

    # 抬头与六节：code + 参数 + 两份成品都在
    assert report["headline_msg"]["code"].startswith("headline.")
    assert not CJK.search(report["headline_en"])
    for key in health_report.SECTION_ORDER:
        section = report["sections"][key]
        msg = section["conclusion_msg"]
        assert isinstance(msg["code"], str) and msg["code"], key
        assert isinstance(msg["params"], dict), key
        for name, value in msg["params"].items():
            if isinstance(value, str):
                assert not CJK.search(value), f"{key} 的结论参数 {name} 里塞了中文长句：{value}"
        assert not CJK.search(section["conclusion_en"]), key
        for item in section["items"]:
            assert item["what_msg"]["code"] and isinstance(item["what_msg"]["params"], dict)
            assert item["advice_msg"]["code"] and isinstance(item["advice_msg"]["params"], dict)

    # 建议动作：code + 参数 + 中文成品 + 英文成品；参数里只有别名 / 平台原文这类数据
    assert report["advice_items"]
    assert [entry["text"] for entry in report["advice_items"]] == report["advice"]
    for entry in report["advice_items"]:
        assert entry["code"] in ("advice.item", "advice.hint", "advice.none")
        for name, value in entry["params"].items():
            if isinstance(value, str):
                assert not CJK.search(value), f"建议参数 {name} 里塞了中文：{value}"
        assert not CJK.search(entry["text_en"]), entry["text_en"]

    # 英文成品是整句，不是把中文抄过来
    assert body["markdown"].count("结论：") == 6
    assert "结论：" not in body["markdown_en"]
    assert body["markdown_en"].count("Conclusion: ") == 6


# ================================================================ ⑤ Markdown 两种语言

def test_markdown_export_in_both_languages(monkeypatch):
    _busy(monkeypatch)
    body = health_report.collect(days=7)
    zh, en = body["markdown"], body["markdown_en"]

    # 中文那一份：与改动前同一套标题 / 结论 / 建议
    assert zh.startswith("# aiControl 体检报告 · ")
    assert "近 7 天窗口 · 需关注 10 项" in zh
    assert "## 1. 凭据" in zh and "## 6. 通知" in zh
    assert "结论：" + BASELINE_CONCLUSIONS["checkin"] in zh
    assert "- 千问办公 QwenWork：失败 3 条，成功率 0.0%（需重新登录 3）｜建议：" in zh
    assert "## 建议动作" in zh
    assert "1. " + BASELINE_ADVICE[0] in zh
    assert body["chars"] == len(zh)

    # 英文那一份：同样的六节与条数，整篇英文（账号别名是用户数据，不在此列）
    assert en.startswith("# aiControl health report · ")
    assert "Last 7 days · 10 items need attention" in en
    for index, label in enumerate(["Credentials", "Check-ins", "Ledger", "Expiry", "Jobs", "Notifications"], 1):
        assert f"## {index}. {label}" in en
    assert en.count("Conclusion: ") == 6
    assert "## Suggested actions" in en
    assert "| Advice: " in en
    for word in ("结论：", "建议动作", "建议：", "凭据", "签到", "账目", "到期", "作业", "通知"):
        assert word not in en, f"英文 Markdown 里还有中文：{word}"
    assert body["chars_en"] == len(en)


# ================================================================ 前端：英文页面的建议句 / 结论句
_LOADER = r"""const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
const ctx = {
  console, URL, URLSearchParams, Date, JSON, Math, Number, String, Object, Array, Promise, Error, RegExp,
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  localStorage: { getItem: () => process.env.FE_LANG || null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: process.env.FE_NAV_LANG || 'zh-CN' },
  location: { reload() {}, href: 'http://127.0.0.1/', search: '', hash: '' },
  history: { replaceState() {} },
  Icon: () => '',
  MutationObserver: class { observe() {} disconnect() {} takeRecords() { return []; } },
  document: {
    documentElement: { lang: '' }, activeElement: null,
    querySelector: () => null, querySelectorAll: () => [],
    addEventListener() {}, removeEventListener() {},
    getElementById: () => null,
    createElement: () => ({ style: {}, value: '', setAttribute() {}, appendChild() {}, remove() {},
                            focus() {}, select() {} }),
    execCommand: () => false,
    body: { appendChild() {}, removeChild() {} },
  },
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || 'ui.js').split(',')) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
ctx.fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));
const body = '(async () => {' + fs.readFileSync(process.env.FE_BODY, 'utf8') + '\n})()';
const out = vm.runInContext(body, ctx, { filename: 'body.js' });
Promise.resolve(out).then(v => process.stdout.write(JSON.stringify(v)),
  e => { console.error(e && e.stack || e); process.exit(1); });"""

PAGE_LOAD = "i18n-en.js,i18n.js,icons.js,ui.js,labels.js,pages/report.js"


def _run_node(tmp_path, body, fixture, *, lang="en"):
    if NODE is None:
        pytest.skip("没装 node：页面函数是 JS，跑不了")
    fx = tmp_path / "fixture.json"
    fx.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx), "FE_BODY": str(bodyf),
           "FE_LOAD": PAGE_LOAD, "FE_LANG": lang if lang in ("en", "zh") else "",
           "FE_NAV_LANG": "en-US" if lang == "en" else "zh-CN"}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8",
                         timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _payload(with_english=True):
    """一份 GET /api/health/report 的响应形状：中文成品 + 英文成品 + 结构化 code/params。"""
    def section(key, label, label_en, status, conclusion, conclusion_en, code, params, stats, items):
        return {"key": key, "label": label, "label_en": label_en, "status": status,
                "conclusion": conclusion, "conclusion_en": conclusion_en,
                "conclusion_msg": {"code": code, "params": params},
                "stats": stats, "items": items, "count": len(items)}

    def item(who, who_en, what, what_en, advice, advice_en, code):
        return {"rank": 1, "who": who, "who_en": who_en, "what": what, "what_en": what_en,
                "advice": advice, "advice_en": advice_en,
                "what_msg": {"code": code, "params": {"count": 3}},
                "advice_msg": {"code": "checkin.advice", "params": {}}}

    def clean(value):
        return value if with_english else ""

    sections = {
        "credential": section("credential", "凭据", "Credentials", "ok",
                              "在册账号 1 个：正常 1", clean("1 account on file: 1 healthy"),
                              "credential.summary", {"total": 1}, {"total": 1}, []),
        "checkin": section("checkin", "签到", "Check-ins", "attention",
                           "今天：在册且启用 1 个，已签 0、没签成 1（失败 1）",
                           clean("Today: 1 enabled account on file, 0 checked in, 1 not checked in (1 failed)"),
                           "checkin.today", {"accounts": 1}, {"failed": 1},
                           [item("QwenWork", "QwenWork", "失败 3 条，成功率 0.0%（需重新登录 3）",
                                 clean("3 failed, success rate 0.0% (3 need re-login)"),
                                 "到「签到」页看失败明细",
                                 clean("Check the failure details on the Daily check-in page"),
                                 "checkin.item.what")]),
        "ledger": section("ledger", "账目", "Ledger", "unknown", "近 7 天没有可自检的账目（无样本）",
                          clean("No auditable ledger entry over the last 7 days (no sample)"),
                          "ledger.none", {"days": 7}, {"checked": 0}, []),
        "expiry": section("expiry", "到期", "Expiry", "unknown", "未来 7 天没有已知到期（无样本）",
                          clean("Nothing known expires in the next 7 days (no sample)"),
                          "expiry.none", {"days": 7}, {"count": 0}, []),
        "jobs": section("jobs", "作业", "Jobs", "ok", "1 个作业：需关注 0",
                        clean("1 job: 0 need attention"), "jobs.summary", {"total": 1},
                        {"total": 1}, []),
        "notify": section("notify", "通知", "Notifications", "unknown",
                          "没有配置任何通知渠道：告警发不出去，送达情况未知",
                          clean("No notification channel is configured: alerts cannot go out"),
                          "notify.no_channel", {}, {"channels": 0}, []),
    }
    advice = ["签到：到「签到」页看失败明细"]
    advice_items = [{"code": "advice.item", "params": {"label": {"code": "section.checkin", "params": {}}},
                     "text": advice[0],
                     "text_en": clean("Check-ins: Check the failure details on the Daily check-in page")}]
    counts = {"credential": 0, "checkin": 1, "ledger": 0, "expiry": 0, "jobs": 0, "notify": 0}
    markdown = "# aiControl 体检报告 · 2026-12-28 10:00\n近 7 天窗口 · 需关注 1 项，3 类未知\n"
    markdown_en = clean("# aiControl health report · 2026-12-28 10:00\nLast 7 days · 1 item needs attention")
    report = {"generated_at": "2026-12-28T10:00:00", "days": 7, "version": {"git": "8bfbc68"},
              "sections": sections, "counts": counts, "total_attention": 1, "unknown_sections": 3,
              "advice": advice if with_english else advice, "advice_items": advice_items,
              "headline": "需关注 1 项，3 类未知",
              "headline_en": clean("1 item needs attention, 3 areas unknown")}
    return {"markdown": markdown, "markdown_en": markdown_en, "chars": len(markdown),
            "generated_at": "2026-12-28T10:00:00", "days": 7, "version": {"git": "8bfbc68"},
            "counts": counts, "total_attention": 1, "unknown_sections": 3, "report": report}


def _zh_only_payload():
    """只有中文字段的旧响应（后端没升级 / 缓存里的老数据）：英文页面也不能把中文丢出来。"""
    return _payload(with_english=False)


STUB = """
  globalThis.API = { healthReport: async () => fixture.pay };
"""


@needs_node
def test_english_page_has_no_chinese_conclusions_or_advice(tmp_path):
    out = _run_node(tmp_path, STUB + r"""
      const page = await pageHealthReport();
      const html = page.html;
      const cut = (start, end) => {
        const i = html.indexOf(start);
        if (i < 0) return '';
        const rest = html.slice(i);
        return rest.slice(0, rest.indexOf(end)).replace(/<[^>]+>/g, ' ');
      };
      const { t } = window.AIC_I18N_CORE;
      return {
        headline: cut('data-role="rpt-headline"', '</b>'),
        // 浏览器里 i18n.js 按文本节点逐段翻译（「建议：」这类静态标签也在词条里），这里照样逐段翻一遍
        conclusions: [...html.matchAll(/class="rpt-sec-conclusion">([^<]*)</g)]
          .map(m => m[1].split(/<[^>]+>/).map(s => t(s.trim())).filter(Boolean).join(' ')),
        items: [...html.matchAll(/data-role="rpt-item"[^>]*>([^]*?)<\/div><\/div>/g)].map(m => m[1].split(/<[^>]+>/).map(s => t(s.trim())).filter(Boolean).join(' ')),
        advice: [...html.matchAll(/data-role="rpt-advice-item">([^<]*)</g)]
          .map(m => m[1].split(/<[^>]+>/).map(s => t(s.trim())).filter(Boolean).join(' ')),
        markdown: page.html.slice(page.html.indexOf('data-role="rpt-markdown"')),
        zhHeadline: t('需关注 1 项，3 类未知'),
      };
    """, {"pay": _payload()})
    headline = out["headline"].replace('data-role="rpt-headline">', '').strip()
    assert headline == "1 item needs attention, 3 areas unknown", headline
    assert len(out["conclusions"]) == 6, out["conclusions"]
    for line in out["conclusions"]:
        assert not CJK.search(line), f"英文页面的结论句还是中文：{line}"
    assert out["conclusions"][1].startswith("Today: 1 enabled account on file"), out["conclusions"][1]
    assert out["items"], "条目要渲染出来"
    for line in out["items"]:
        assert not CJK.search(line), f"英文页面的建议句还是中文：{line}"
    assert out["advice"], "建议动作要渲染出来"
    for line in out["advice"]:
        assert not CJK.search(line), f"英文页面的建议动作还是中文：{line}"
    assert out["advice"][0].startswith("Check-ins: ")
    assert "Advice:" in " ".join(out["items"]), out["items"]        # 静态标签也翻成英文了
    assert "Advice:" in " ".join(out["items"]), out["items"]        # 静态标签也翻成英文了
    # 原始 Markdown 也切到英文那一份
    assert "health report" in out["markdown"] and "体检报告" not in out["markdown"]


@needs_node
def test_chinese_page_keeps_the_chinese_texts(tmp_path):
    """中文界面不受影响：同一份响应，页面仍显示中文成品（逐字等于后端字段）。"""
    out = _run_node(tmp_path, STUB + r"""
      const page = await pageHealthReport();
      const html = page.html;
      const { t } = window.AIC_I18N_CORE;
      return { en: rptLangIsEn(),
               headline: html.indexOf('需关注 1 项，3 类未知') >= 0,
               conclusion: html.indexOf('今天：在册且启用 1 个，已签 0、没签成 1（失败 1）') >= 0,
               advice: html.indexOf('签到：到「签到」页看失败明细') >= 0,
               translation: t('需关注 1 项，3 类未知') };
    """, {"pay": _payload()}, lang="")
    assert out["en"] is False
    assert out["headline"] and out["conclusion"] and out["advice"]
    assert not CJK.search(out["translation"]), out["translation"]     # DOM 词典那一层照旧能翻
