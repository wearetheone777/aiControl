"""签到失败根因归类（GET /api/checkins/failures）：八类判据、聚合占比、未知不并类、脱敏。

锁的五件事（任务书 ①–⑤）：
  ① 六类真实样本各自归到正确根因（用适配器真正写进 message 的原文做 fixture）；
  ② 认不出的记录进 unknown，**不并入任何已知类**（反向验证：把 unknown 改成默认归 credential_expired → ② 必红）；
  ③ partial（以及 ok / already / cooldown / inactive / no_entry / dry_run）**不进失败统计**；
  ④ 占比合计恒为 100.0%（含 unknown），没有失败时全部 0.0 并在 notes 里说明；
  ⑤ 接口返回不含账号完整名 / 令牌（别名打码、平台原文过 runlog.redact）。

另锁两件周边：days 参数（非法 422 / 超过 30 天截断），以及导出数据集 failures（每类一行）能真生成 CSV。
"""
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
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import checkin_failure_reason as cfr

NOW = datetime(2026, 12, 29, 9, 0)
TODAY = NOW.date()
SECRET = "sk-live-9f2c8a71b4d6"
ALIAS = "超长测试账号-真实名"
MASKED_ALIAS = "超********名"

# ---- 真实平台原文（都取自适配器 / 守卫实际写进 message 的句子）----
QWEN_401 = "千问办公签到失败：401 token 过期，请在客户端重新登录后更新凭据"
LOOMY_502 = "讯飞 Loomy 签到请求失败：502 Bad Gateway（讯飞网关）"
CODEARTS_429 = "上游限流（claim HTTP 429），稍后自动重试"
RACCOON_CAPTCHA = ("需人工（滑块）：今日每日积分仍待领取（桌面端发放接口返回 granted=false 且今日状态仍是可领取），"
                   "网页端领取要过阿里云滑块，请在「资源用量 › 积分明细」点「每日积分领取」，完成验证后到账："
                   "https://www.xiaohuanxiong.com/work")
UNSUPPORTED_MSG = "该平台本期没有签到接口（unsupported）"
TIMEOUT_MSG = "签到请求超时：ReadTimeout（15 秒无响应）"


@pytest.fixture()
def clock(monkeypatch):
    monkeypatch.setattr(config, "now", lambda: NOW)
    monkeypatch.setattr(config, "today", lambda: TODAY)


@pytest.fixture()
def client(clock):
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def day(back=0):
    return (TODAY - timedelta(days=back)).isoformat()


def add(alias=ALIAS, platform="qwenwork"):
    """建账号：凭据里放一枚埋雷串，用来核对接口不回传凭据内容。"""
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": "active",
                                  "created_at": db.now(),
                                  "credential_ref": security.encrypt(json.dumps({"token": SECRET}))})


def record(account_id, result, *, back=0, code="", message="", detail=None, at=None):
    """加一条签到记录；message 写进 detail['message']（与 checkin_service 落库的位置一致）。"""
    date = day(back)
    stamp = at or (date + "T08:00:00")
    body = {"message": message} if message else {}
    body.update(detail or {})
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": date, "result": result,
        "gained_points": 0, "points_before": 0, "points_after": 0, "streak_days": 0,
        "detail_json": json.dumps(body, ensure_ascii=False),
        "started_at": stamp, "finished_at": stamp, "attempts": 1,
        "code": code, "channel": "http"})


def failures(client, **params):
    resp = client.get("/api/checkins/failures", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def by_reason(body):
    return {item["reason"]: item for item in body["reasons"]}


# ---------------------------------------------------------------- ① 六类真实样本
SAMPLE_CASES = [
    ("credential_expired", dict(result="failed", code="401", message=QWEN_401)),
    ("gateway_5xx", dict(result="failed", code="502", message=LOOMY_502)),
    ("rate_limited", dict(result="failed", code="429", message=CODEARTS_429)),
    ("captcha_required", dict(result="manual", code="captcha_required", message=RACCOON_CAPTCHA)),
    ("unsupported", dict(result="unsupported", code="", message=UNSUPPORTED_MSG)),
    ("timeout", dict(result="failed", code="timeout", message=TIMEOUT_MSG)),
]


@pytest.mark.parametrize("expected,case", SAMPLE_CASES)
def test_real_samples_classify_into_their_reason(expected, case):
    verdict = cfr.classify(case["result"], case["code"], case["message"])
    assert verdict["reason"] == expected, verdict
    assert verdict["evidence"] and verdict["evidence"] != "no_rule_matched"


def test_gateway_and_auth_variants_keep_the_right_bucket():
    """同一类根因的其它真实写法：503 / Bad Gateway 只说状态文本 / 令牌失效 / 风控业务码 / 504。"""
    assert cfr.reason_of("failed", "503", "服务暂时不可用：503 Service Unavailable") == "gateway_5xx"
    assert cfr.reason_of("failed", "", "上游返回 Bad Gateway（讯飞网关）") == "gateway_5xx"
    assert cfr.reason_of("failed", "504", "504 Gateway Timeout") == "gateway_5xx"      # 504 归网关，不归 timeout
    assert cfr.reason_of("no_session", "401", "妙手登录凭据已过期（HTTP 401）") == "credential_expired"
    assert cfr.reason_of("failed", "", "Session has been revoked, please login again") == "credential_expired"
    assert cfr.reason_of("restricted", "200109", "账号被平台风控临时限制（非官方客户端访问）") == "rate_limited"
    assert cfr.reason_of("failed", "429", "") == "rate_limited"
    assert cfr.reason_of("failed", "500", "500 Internal Server Error") == "upstream_error"
    assert cfr.reason_of("failed", "connection_reset", "连接重置") == "upstream_error"


def test_record_without_cause_falls_back_to_attempts_log():
    """最后一次尝试的 message 只有一句「签到失败」时，真原因留在 detail.attempts_log 里。"""
    detail = {"attempts_log": [
        {"n": 1, "result": "failed", "code": "502", "message": "502 Bad Gateway"},
        {"n": 2, "result": "failed", "code": "", "message": "签到失败"},
    ]}
    verdict = cfr.classify("failed", "", "签到失败", detail)
    assert verdict["reason"] == "gateway_5xx"
    assert verdict["source"] == "attempts_log"


# ---------------------------------------------------------------- ② 认不出的进 unknown
UNKNOWN_CASES = [
    dict(result="failed", code="", message=""),
    dict(result="failed", code="E_WEIRD", message="平台回了一段谁也看不懂的话（编号 8F2A）"),
    dict(result="failed", code="", message="签到次数已用完，明天再来"),
]


@pytest.mark.parametrize("case", UNKNOWN_CASES)
def test_unrecognized_message_lands_in_unknown(case):
    verdict = cfr.classify(case["result"], case["code"], case["message"])
    assert verdict["reason"] == "unknown", verdict
    assert verdict["evidence"] == "no_rule_matched"


def test_unknown_is_never_merged_into_a_known_reason(client):
    """六类各 1 条 + 2 条认不出的：认不出的只能算在 unknown 里，已知类不能多出条数。"""
    for index, (_expected, case) in enumerate(SAMPLE_CASES):
        account = add(f"样本{index}")
        record(account, case["result"], code=case["code"], message=case["message"])
    for index, case in enumerate(UNKNOWN_CASES[:2]):
        account = add(f"怪{index}")
        record(account, case["result"], code=case["code"], message=case["message"])

    body = failures(client, days=7)
    got = by_reason(body)
    assert body["total"] == 8
    assert body["unknown_count"] == 2
    assert got["unknown"]["count"] == 2
    for reason in ("credential_expired", "gateway_5xx", "rate_limited", "captcha_required",
                   "unsupported", "timeout"):
        assert got[reason]["count"] == 1, (reason, got[reason])
    assert got["upstream_error"]["count"] == 0
    # 认不出的样本也要给出来（好让人去补规则），且标明判据是「没规则命中」
    assert got["unknown"]["samples"]
    assert got["unknown"]["evidence"].get("no_rule_matched") == 2


# ---------------------------------------------------------------- ③ partial 等不进失败统计
NOT_FAILURES = ("ok", "already", "cooldown", "partial", "inactive", "no_entry", "dry_run")


@pytest.mark.parametrize("result", NOT_FAILURES)
def test_non_failure_results_are_not_counted(client, result):
    account = add(f"不算失败的-{result}")
    record(account, result, code="", message="这些都不是失败")
    body = failures(client, days=7)
    assert body["records_total"] == 1
    assert body["total"] == 0
    assert body["unknown_count"] == 0
    assert all(item["count"] == 0 for item in body["reasons"])


def test_partial_mixed_with_real_failures_does_not_move_the_numbers(client):
    account = add("混合")
    record(account, "partial", back=0, message="部分完成")
    record(account, "failed", back=1, code="502", message=LOOMY_502)
    body = failures(client, days=7)
    assert body["records_total"] == 2
    assert body["total"] == 1
    assert by_reason(body)["gateway_5xx"]["count"] == 1


# ---------------------------------------------------------------- ④ 占比合计 100%

def test_shares_sum_to_exactly_one_hundred_percent(client):
    """三类各 1 条：各自四舍五入会得到 99.9%，这里必须合计 100.0%。"""
    for index, (_expected, case) in enumerate(SAMPLE_CASES[:3]):
        account = add(f"三等分{index}")
        record(account, case["result"], code=case["code"], message=case["message"])
    body = failures(client, days=7)
    shares = [item["share_pct"] for item in body["reasons"]]
    # 一位小数（面板就按一位显示）且合计**精确**等于 100.0：不许靠「再四舍五入一次」把 99.9% 掩盖过去
    assert all(value == round(value, 1) for value in shares), shares
    assert abs(sum(shares) - 100.0) < 1e-9, shares
    assert all(item["share_pct"] > 0 for item in body["reasons"] if item["count"])


def test_single_reason_takes_the_whole_share(client):
    account = add("只有一个根因")
    record(account, "failed", code="401", message=QWEN_401)
    body = failures(client, days=7)
    assert by_reason(body)["credential_expired"]["share_pct"] == 100.0
    assert body["total"] == 1 and body["accounts"] == 1


def test_no_failure_means_zero_share_with_a_note(client):
    account = add("全成功")
    record(account, "ok", code="", message="签到成功")
    record(account, "already", back=1, code="", message="今日已签到")
    body = failures(client, days=7)
    assert body["total"] == 0
    assert all(item["share_pct"] == 0.0 for item in body["reasons"])
    assert any("没有失败" in note for note in body["notes"])


# ---------------------------------------------------------------- ⑤ 不泄露账号名 / 令牌

def test_api_never_leaks_account_name_or_token(client):
    account = add(ALIAS)
    record(account, "failed", code="401",
           message=f"请求被拒：Authorization: Bearer {SECRET}（token 过期）")
    resp = client.get("/api/checkins/failures", params={"days": 7})
    assert resp.status_code == 200
    text = resp.text
    assert SECRET not in text
    assert ALIAS not in text                      # 完整账号名不能出现
    assert MASKED_ALIAS in text                   # 打码后的别名要能看到（能认出是哪个号）
    assert "credential_ref" not in text
    sample = resp.json()["reasons"][0]["samples"][0]
    assert sample["alias"] == MASKED_ALIAS
    assert "***" in sample["message"]


# ---------------------------------------------------------------- 窗口与参数
def test_days_is_clamped_and_bad_values_rejected(client):
    clamped = failures(client, days=45)
    assert clamped["days"] == 30 and clamped["days_clamped"] is True
    assert clamped["window"]["from"] == day(29)
    default = failures(client)
    assert default["days"] == 7 and default["window"]["from"] == day(6)
    for bad in ("abc", "0", "-3"):
        assert client.get("/api/checkins/failures", params={"days": bad}).status_code == 422


def test_window_only_counts_records_inside_it(client):
    account = add("窗口")
    record(account, "failed", back=0, code="401", message=QWEN_401)
    record(account, "failed", back=8, code="502", message=LOOMY_502)
    week = failures(client, days=7)
    assert week["total"] == 1 and by_reason(week)["credential_expired"]["count"] == 1
    fortnight = failures(client, days=14)
    assert fortnight["total"] == 2
    assert by_reason(fortnight)["gateway_5xx"]["count"] == 1


def test_payload_shape_is_stable_for_the_panel(client):
    """八类恒在、顺序固定、标签齐全：面板不用猜哪一类这次没出现。"""
    body = failures(client, days=7)
    assert [item["reason"] for item in body["reasons"]] == list(cfr.REASONS)
    assert body["reasons_order"] == list(cfr.REASONS)
    assert set(body["labels"]) == set(cfr.REASONS)
    for item in body["reasons"]:
        assert {"reason", "label", "count", "share_pct", "accounts", "first_at", "last_at",
                "samples", "evidence"} <= set(item)


# ---------------------------------------------------------------- 导出数据集
def test_export_dataset_lists_each_reason_once(client):
    from app.services import data_export

    assert "failures" in data_export.ALL_DATASETS
    account = add("导出")
    record(account, "failed", code="502", message=LOOMY_502)
    record(account, "failed", back=1, code="", message="看不懂的原文")
    out = data_export.build("failures", "csv")
    assert out["meta"]["rows"] == len(cfr.REASONS)
    assert "根因" in out["text"] and "占比(%)" in out["text"]
    assert "网关 5xx" in out["text"]
    assert ALIAS not in out["text"]
    preview = data_export.build("failures", "json", limit=3)
    payload = json.loads(preview["text"])
    assert payload["dataset"] == "failures" and payload["count"] == 3
    assert payload["truncated"] is True


# ---------------------------------------------------------------- 前端契约（英文词条 / 面板接线）
DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


def test_every_reason_has_chinese_and_english_text():
    """八类根因在 js/i18n.js 的 FAIL_TEXT 里中英各一份：英文界面不会冒出中文，中文界面也不会是空格。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("没装 node：前端词条表是 JS，跑不了")
    script = (
        "const fs=require('fs'),path=require('path'),vm=require('vm');"
        "const ctx={console,setTimeout:()=>0,clearTimeout:()=>0,setInterval:()=>0,clearInterval:()=>0,"
        "localStorage:{getItem:()=>null,setItem(){},removeItem(){}},navigator:{language:'zh-CN'},location:{reload(){}}};"
        "ctx.window=ctx;ctx.globalThis=ctx;vm.createContext(ctx);"
        "for(const rel of ['i18n-en.js','i18n.js'])vm.runInContext(fs.readFileSync(path.join(process.argv[1],'js',rel),'utf8'),ctx,{filename:rel});"
        "const out={};const keys=process.argv.slice(2);"
        "for(const k of keys){out[k]={zh:ctx.AIC_I18N_CORE.failText(k,{n:2},'zh'),en:ctx.AIC_I18N_CORE.failText(k,{n:2},'en'),"
        "en1:ctx.AIC_I18N_CORE.failText(k,{n:1},'en')};}"
        "process.stdout.write(JSON.stringify(out));"
    )
    keys = ["cfr_title", "cfr_hint", "cfr_total"] + [f"cfr_reason_{reason}" for reason in cfr.REASONS]
    ctx = {}
    out = subprocess.run([node, "-e", script, str(DIST)] + keys, capture_output=True, text=True,
                         encoding="utf-8", timeout=60, env={**ctx, **os.environ})
    assert out.returncode == 0, out.stderr
    texts = json.loads(out.stdout)
    cjk = re.compile(r"[\u4e00-\u9fff]")
    for key in keys:
        entry = texts[key]
        assert cjk.search(entry["zh"]), f"{key} 的中文是空的"
        assert entry["en"].strip(), f"{key} 没有英文"
        assert not cjk.search(entry["en"]), f"{key} 的英文里还有中文：{entry['en']}"
    # 数量词的复数：2 条用复数、1 条用单数（英文界面上「1 failures」是明显的手误）
    assert "failures" in texts["cfr_total"]["en"]
    assert "failure" in texts["cfr_total"]["en1"] and "failures" not in texts["cfr_total"]["en1"]


def test_panel_section_is_wired_into_the_checkins_page():
    """面板真的接上了：签到页引用新区块、走 /api/checkins/failures，并把窗口按钮接到自己的委托上。"""
    page = (DIST / "js" / "pages" / "checkins.js").read_text("utf-8")
    api = (DIST / "js" / "api.js").read_text("utf-8")
    ui = (DIST / "js" / "ui.js").read_text("utf-8")
    assert "checkinsFailures" in api and "/api/checkins/failures" in api
    for needle in ("cfrSectionHtml", "cfrMount", "cfrSetDays", "data-cfr-act", 'id="cfr-body"', "cfr_reason_"):
        assert needle in page, needle
    assert "cfrSectionHtml()" in page                       # 真的插进页面模板，不只是定义
    assert "['failures'" in ui                              # 导出中心能选到这一类
