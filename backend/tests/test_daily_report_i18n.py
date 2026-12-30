"""日报正文的两种语言（2026-12-29）：英文界面不再中英混排。

真实验收拓出的缺陷：英文界面里日报正文是半中半英——
  "Check in: 21 succeeded · 本来已签 3 · 等自动补跑 1 · 没签成 3（共 29 个启用账号）"
  "Credentials: 未读告警 13 条（…）"、"签到与积分：成功 24 · 0 failed · Manual 1"
根因不是词条漏登记：notifier.report_message 只用 f-string 拼中文长句，绕过了语言层（体检报告有 markdown_en）。

本批把日报正文（签到 / 今日积分 / 近 7 天 / 最长连登 / 下次任务 / 需要处理逐条 / 即将过期 / 成长中心 /
昨日结论三块）收敛成 services/daily_report_text 的「code + 参数」，由 services/report_text 那一套渲染两份成品：

  ① 英文成品里没有中日韩字符（账号别名 / 任务名这类数据除外）；
  ② 中文成品与改动前逐字相同（基线快照，来自改动前代码实跑的结果）；
  ③ 未知 code 走英文兜底、不抛异常；
  ④ 既有调用方行为不变（report_message / plain / report_markdown / /api/notify/report 的老字段）；
  ⑤ 双语渲染里数值与单复数正确（1 account / 2 accounts、1 entry / 2 entries、1 day / 2 days）。

反向验证：把某一行的英文模板删掉（退回拼中文）→ ① 必红。
数据目录 AICTRL_DATA_DIR=backend/tests/.testdata（本工作树）；撞 pytest 单进程锁就等，不绕锁。
"""
import json
import os
import re
import shutil
import subprocess
import time
import types
from datetime import datetime, timedelta
from pathlib import Path

os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import jwt
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters import credentials
from app.db import init_db, reset_data
from app.main import app
from app.services import daily_report_text, job_overview, notifier, report_text

NOW = datetime(2026, 12, 29, 21, 30)          # 日报时间（默认 21:30）之后
YDAY = "2026-12-28"                            # 「昨日」
TODAY = "2026-12-29"
#: 英文页面上不该出现的字符（平假名 / 片假名 / 汉字 / 谚文）
CJK = re.compile("[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")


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


# ================================================================ 造数据（只写库，不碰实现）
def _account(alias, platform, *, status="active", access_hours=720):
    """一个账号：凭据里只有一个 accessToken（JWT），到期时间按 access_hours 造。"""
    old = (NOW - timedelta(days=30)).isoformat(timespec="seconds")
    exp = int(NOW.timestamp()) + int(access_hours * 3600)
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": status,
        "credential_ref": security.encrypt(json.dumps({"accessToken": jwt(exp=exp)})),
        "created_at": old, "credential_issued_at": old})


def _checkin(account_id, result, *, day=TODAY, message="", streak=0, source=""):
    return db.insert("checkin_records", {
        "account_id": int(account_id), "checkin_date": day, "result": result,
        "detail_json": json.dumps({"message": message, "code": "", "streak_source": source},
                                   ensure_ascii=False),
        "streak_days": int(streak), "started_at": day + "T08:00:00", "finished_at": day + "T08:01:00"})


def _action(account_id, action, target, result, *, gained=0, name="", message="", day=TODAY):
    return db.insert("action_records", {
        "account_id": int(account_id), "checkin_date": day, "action": action, "target": target,
        "result": result, "gained_points": int(gained), "writes": 1, "attempts": 1, "code": "",
        "detail_json": json.dumps({"name": name, "message": message}, ensure_ascii=False),
        "started_at": day + "T08:05:00", "finished_at": day + "T08:06:00"})


def _ledger(account_id, change, *, day=TODAY, reason="signin"):
    return db.insert("point_ledgers", {"account_id": int(account_id), "ts": day + "T08:05:00",
                                        "change": int(change), "balance_after": 100, "reason": reason})


def _expiry(account_id, points, day, source="reported"):
    return db.insert("point_expiries", {"account_id": int(account_id), "points": int(points),
                                        "expire_at": day, "source": source, "status": "pending"})


def _alert(account_id, kind, *, alias, platform, hours, expire_at):
    return db.insert("cred_alerts", {
        "account_id": int(account_id), "kind": kind, "event_date": YDAY, "alias": alias,
        "platform": platform, "reason": "登录态已失效", "expire_at": expire_at,
        "expires_in_hours": hours, "action": "relogin", "action_label": "重新登录",
        "seen_at": NOW.isoformat(timespec="seconds"), "read_at": None,
        "updated_at": NOW.isoformat(timespec="seconds")})


def _drill(state="degraded", *, day=YDAY, elapsed_ms=417, tables_total=3, tables_ok=3, differences=0):
    return db.insert("backup_drill_runs", {
        "trigger": "scheduled", "run_date": day, "started_at": day + "T03:45:00",
        "finished_at": day + "T03:45:01", "elapsed_ms": int(elapsed_ms),
        "file_name": "auto-20261228.json", "file_size": 4096,
        "file_kind": "sqlite" if state == "degraded" else "envelope", "encryption": "",
        "conclusion": {"ok": "ok", "degraded": "ok"}.get(state, "error"), "state": state,
        "degraded": 1 if state == "degraded" else 0,
        "degrade_reason": "这份备份没有 manifest（直接拷贝的 sqlite 库），只能做 integrity_check + "
                          "逐表行数对账，无法校验 sha256" if state == "degraded" else "",
        "message": "", "tables_total": int(tables_total), "tables_ok": int(tables_ok),
        "differences": int(differences), "detail_json": "{}"})


def _seed_tasks():
    """两条任务：一条只有下次运行，一条带「等待补跑」（日报「等待补跑」那一行靠它）。

    单独拎出来是因为 app 启动时调度器会 reload：按真实 cron 重算 next_run、清掉已经过点的
    retry_at——那是生产上必须的行为，改不得。所以凡是起 TestClient 的用例（见
    test_existing_callers_unchanged）必须在启动之后再落一次，否则断言会随真实钟点漂移。
    """
    wanted = ({"name": "daily-checkin", "enabled": 1, "next_run": "2026-12-29T23:00:00", "retry_at": None},
              {"name": "balance-sweep", "enabled": 1, "next_run": "2026-12-30T03:00:00",
               "retry_at": "2026-12-29T22:10:00"})
    have = {row["name"]: row["id"] for row in db.all("SELECT id, name FROM tasks")}
    for row in wanted:                      # 有则改写（task_runs 有外键，不能删了重建）、无则新建
        values = {k: v for k, v in row.items() if k != "name"}
        if row["name"] in have:
            db.update("tasks", have[row["name"]], values)
        else:
            db.insert("tasks", row)


def seed_busy(*, action_name="盲盒", growth_name="每日成长"):
    """六类都非空：签到三态 + 积分三类 + 连登 + 下次任务 + 待办 6 条 + 即将过期 2 笔 + 昨日结论三块。

    账号别名与任务名一律用 ASCII（它们是要在英文正文里原样出现的用户数据），
    动作名 / 成长项名可传中文：那是适配器给的数据，英文侧退回机器码、不印中文。
    """
    one = _account("qwen-main", "qwenwork")
    two = _account("loomy-2", "loomy")
    three = _account("wb-3", "workbuddy", access_hours=48)      # 两天后到期：登录凭证将过期
    _account("idle-4", "doubao")                                # 今天没跑
    _account("old-5", "doubao", status="expired")               # 登录失效
    _account("rest-6", "workbuddy", status="restricted")        # 账号受限

    _checkin(one, "failed", message="平台 503：服务暂时不可用")
    _checkin(two, "cooldown", message="请求过于频繁")
    _checkin(three, "ok", streak=12, source="platform_checkin")
    _checkin(one, "ok", day=YDAY)
    _checkin(two, "failed", day=YDAY, message="平台 503：服务暂时不可用")
    _checkin(three, "no_session", day=YDAY, message="登录态失效")

    _action(three, "growth", "", "ok", gained=120, name=growth_name)
    _action(two, "claim", "blind_box", "failed", name=action_name, message="库存不足")

    _ledger(one, 60)
    _ledger(three, 120, reason="growth")
    _ledger(two, -5, reason="adjust")
    _ledger(one, 40, day="2026-12-26")
    _ledger(one, 60, day=YDAY)
    _ledger(two, 60, day=YDAY)

    _expiry(one, 300, "2026-12-31")
    _expiry(three, 50, "2026-12-30", source="rule")            # 按平台规则估算的那一笔

    _seed_tasks()

    _alert(one, "expired", alias="qwen-main", platform="qwenwork", hours=-2.5,
           expire_at="2026-12-28T19:00:00")
    _alert(two, "expiring_soon", alias="loomy-2", platform="loomy", hours=18.5,
           expire_at="2026-12-30T12:00:00")
    _drill("degraded")
    return {"one": one, "two": two, "three": three}


# ================================================================ ① 英文正文不含中文
def test_english_lines_have_no_chinese(clock):
    seed_busy(action_name="Blind box", growth_name="Daily growth")   # 数据名也用英文：整篇都不该有中文
    msg = notifier.report_message(NOW, "en")
    lines = msg["lines"]

    assert lines == msg["lines_en"] and not CJK.search(msg["title"])
    assert lines, "日报不能是空的"
    for line in lines:
        assert not CJK.search(line), f"英文日报正文里还有中文：{line}"

    # 真被渲染成英文，不是把中文抄过去的空壳：抽查几行关键内容
    text = "\n".join(lines)
    assert "Check in: 1 succeeded · 1 waiting to retry · 1 failed · 1 not run today (4 accounts enabled)" in text
    assert "Points today: +175" in text and "total balance 300" in text
    assert "Longest streak: wb-3 — 12 days in total" in text
    assert "Waiting to retry: balance-sweep · 12-29 22:10" in text
    assert "Needs attention:" in text and "Signed out: old-5" in text
    assert "Not signed in: qwen-main (QwenWork) — no English detail from the platform" in text
    assert "Login credential expires in 2 days: wb-3 (WorkBuddy) (it will not renew automatically)" in text
    assert "Expiring points: 2 entries, 350 points in total" in text
    assert "Growth center: Daily growth +120" in text
    assert "── Yesterday's results ──" in text
    assert "2 unread alerts (expired 1 · expiring soon 1 · renewal failed 0 · no session 0)" in text
    assert "Yesterday the drill passed in degraded mode (3/3 tables matched, 417 ms)" in text
    assert "1 succeeded · 1 failed · 1 needed manual help; +120 points credited" in text

    # 结构化的 code / 参数也在：参数只放数据，不塞中文长句
    assert msg["blocks"]
    for block in msg["blocks"]:
        assert block["code"].startswith("daily."), block
        assert isinstance(block["params"], dict), block


def test_data_fields_stay_verbatim_in_english(clock):
    """账号别名、任务名属于数据：英文正文里原样出现，不翻译（与报告页 data-i18n-skip 同一口径）。"""
    seed_busy(action_name="Blind box", growth_name="Daily growth")
    db.update("accounts", db.scalar("SELECT id FROM accounts WHERE alias = 'qwen-main'"), {"alias": "千问主号"})
    text = "\n".join(notifier.report_message(NOW, "en")["lines"])
    assert "Not signed in: 千问主号 (QwenWork)" in text          # 别名照原样，平台名走英译名
    assert "千问主号（" not in text and "千问办公 QwenWork" not in text       # 中文括号 / 中文平台名不进英文正文


# ================================================================ ② 中文与改动前逐字一致
#: 基线快照：改动前（8e880de）跑 seed_busy() 得到的原文，逐字抄下来。改一个字就会红。
BASELINE = [
    "签到：成功 1 · 等自动补跑 1 · 没签成 1 · 今天没跑 1（共 4 个启用账号）",
    "今日积分：+175（成长中心 +120、签到 +60、余额校准 -5），当前余额合计 300",
    "近 7 天积分：获得 +340、消耗 -5，净 +335",
    "最长连登：wb-3 累计打卡 12 天",
    "等待补跑：balance-sweep · 12-29 22:10",
    "需要处理：",
    "登录失效：old-5",
    "账号受限：rest-6",
    "没签成：qwen-main（千问办公 QwenWork）——平台 503：服务暂时不可用",
    "等自动补跑：loomy-2（讯飞 Loomy）——请求过于频繁",
    "盲盒 没做成：loomy-2（讯飞 Loomy）——库存不足",
    "登录凭证还有 2 天过期：wb-3（WorkBuddy）（不会自动续期）",
    "即将过期的积分：2 项共 350 分（7 天内，其中 1 项按平台积分时效规则估算）——"
    "wb-3 50 分 1 天后；qwen-main 300 分 2 天后",
    "成长中心：每日成长 +120",
    "── 昨日结论 ──",
    "凭据：未读告警 2 条（已失效 1 · 即将到期 1 · 续期失败 0 · 无会话 0）；"
    "最紧迫：qwen-main（千问办公 QwenWork） · 凭据已失效 · 已过期 2.5 小时（到期 2026-12-28 19:00）",
    "备份演练：昨日降级通过（3/3 张表相符，耗时 417 ms）—— 这份备份没有 manifest，只能比行数、无法校 sha256",
    # 2026-12-30 签到积分对账批次：这一块有意多了「；对账：N 个账号有差异」一句（中文口径扩了，
    # 不是为了英文批次）。seed_busy 的昨日数据本身就对不上——qwen-main 昨天的签到记录写 0 分却有
    # 60 分 signin 流水，loomy-2 也是——所以这里是 2 个差异；一致时这一句不出现（见 test_ledger_recon）。
    "签到与积分：成功 1 · 失败 1 · 需人工 1；积分入账 +120；对账：2 个账号有差异",
    # 2026-12-29：日报最尾新增一行凭据周报摘要（在三块之后；与 services/credential_weekly 同一份取数）
    "凭据周报：本周新增到期 1、已修复 1、7 天内到期 1，最需处理：old-5（豆包）",
]


def test_chinese_lines_match_the_baseline(clock):
    seed_busy()
    msg = notifier.report_message(NOW)
    assert msg["title"] == "aiControl 日报 · 12-29 周二"
    assert msg["level"] == "warn"
    assert msg["lines"] == BASELINE
    assert msg["lines_zh"] == BASELINE                       # 显式要中文那一份也一样


def test_chinese_all_good_snapshot(clock):
    """全部正常时那一行也不许变（「一切正常」这条最容易在改写时被顺手改掉）。"""
    only = _account("only-one", "doubao")
    _checkin(only, "ok")
    msg = notifier.report_message(NOW)
    assert "签到：成功 1（共 1 个启用账号）" in msg["lines"]
    assert "一切正常，没有需要处理的事项。" in msg["lines"]
    assert msg["level"] == "info"
    assert "All good — nothing needs attention." in msg["lines_en"]


# ================================================================ ③ 未知 code 走兜底
def test_unknown_code_falls_back_instead_of_leaking_chinese():
    unknown = daily_report_text.msg("daily.no_such_code", n=3)
    assert daily_report_text.render(unknown, "en") == report_text.FALLBACK_EN
    assert report_text.FALLBACK_EN.isascii() and not CJK.search(report_text.render(unknown, "en"))
    assert "daily.no_such_code" in daily_report_text.render(unknown, "zh")   # 中文侧一眼看出缺哪条

    # 空值 / 空列表 / 嵌了未知 code 的整句：都不抛异常，英文侧不漏中文
    assert daily_report_text.render(None, "en") == ""
    assert daily_report_text.render(report_text.mlist([]), "en") == ""
    nested = daily_report_text.msg("daily.todo.accounts", what=unknown, names=unknown, more="")
    assert not CJK.search(daily_report_text.render(nested, "en"))
    assert daily_report_text.render(nested, "en").count(report_text.FALLBACK_EN) == 2
    # 缺参数按空串处理，不抛 KeyError（降级成不完整的一句，但仍是英文）
    degraded = daily_report_text.render(daily_report_text.build("daily.checkin", done=2), "en")
    assert degraded.startswith("Check in: 2 succeeded") and not CJK.search(degraded)

    # 日报模型里的未知消息也能整份渲染出来，不炸
    built = {"title": daily_report_text.title(NOW), "level": "info",
             "blocks": [unknown, daily_report_text.build("daily.todo.heading")]}
    msg = {node["code"]: daily_report_text.render(node, "en") for node in built["blocks"]}
    assert msg["daily.no_such_code"] == report_text.FALLBACK_EN
    assert msg["daily.todo.heading"] == "Needs attention:"


# ================================================================ ④ 既有调用方行为不变
def test_existing_callers_unchanged(clock):
    seed_busy()

    one = notifier.report_message(NOW)                       # 老调用方式（不传 lang）
    two = notifier.report_message(NOW, "zh")
    assert one["lines"] == two["lines"] == BASELINE
    assert {"title", "lines", "level"} <= set(one)           # 老字段一个不少
    assert notifier.plain(one) == "\n".join([one["title"], *one["lines"]])
    assert "签到：成功 1" in notifier.plain(one)

    md = notifier.report_markdown(NOW)
    assert md.startswith("## aiControl 日报 · 12-29 周二")
    assert "**需要处理：**" in md and "- 登录失效：old-5" in md
    assert "### 昨日结论" in md and "凭据：未读告警 2 条" in md
    md_en = notifier.report_markdown(NOW, lang="en")
    assert md_en.startswith("## aiControl daily report")
    assert "### Yesterday's results" in md_en and not CJK.search(md_en)

    with TestClient(app) as client:                          # 接口老字段不变、英文成品可取
        _seed_tasks()              # 启动时调度器按真实 cron 重排了 next_run：这里重落一次，断言才稳定
        resp = client.get("/api/notify/report")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert {"title", "lines", "text", "level", "markdown"} <= set(data)
    assert data["lines"] == BASELINE and data["text"] == "\n".join([data["title"], *BASELINE])
    assert data["title"] == "aiControl 日报 · 12-29 周二"
    assert data["lines_en"] and not CJK.search("\n".join(data["lines_en"]))
    assert data["title_en"] == "aiControl daily report · 12-29 周二".replace("周二", "Tue")
    assert data["markdown"].startswith("## aiControl 日报") and not CJK.search(data["markdown_en"])
    assert data["blocks"]


def test_sent_report_stays_chinese(clock, monkeypatch):
    """发到通知渠道的日报仍是中文（渠道不跟界面语言走）：这里是 emit 实际拿到的内容。"""
    seed_busy()
    captured = {}

    def fake_emit(event, msg, **kwargs):
        captured["event"], captured["msg"] = event, msg
        return {"status": "sent", "sent": True, "channels": {}}

    monkeypatch.setattr(notifier, "emit", fake_emit)
    notifier.daily_report(NOW)
    assert captured["event"] == "daily_report"
    assert captured["msg"]["lines"] == BASELINE
    assert captured["msg"]["title"] == "aiControl 日报 · 12-29 周二"


# ================================================================ ⑤ 数值与单复数
_SINGLE = [
    "Check in: 1 succeeded (1 account enabled)",
    "Points today: +10 (Check-in +10) · total balance 100",
    "Login credential expires in 1 day: solo (WorkBuddy) (it will not renew automatically)",
]


def test_numbers_and_plurals_in_english(clock):
    one = _account("solo", "workbuddy", access_hours=24)     # 1 天后到期：单数 day
    _checkin(one, "ok")
    _ledger(one, 10)
    _expiry(one, 50, "2026-12-30")
    lines = notifier.report_message(NOW, "en")["lines"]
    for expected in _SINGLE:
        assert expected in lines, f"单数渲染不对：{expected} / {lines}"
    # 单数：「1 entry」「in 1 day」；复数：「2 accounts」「in 2 days」
    assert any("1 entry, 50 points in total" in line and "in 1 day" in line for line in lines), lines

    # 再加一个账号：同一个模板要给出复数
    two = _account("duo", "doubao")
    _checkin(two, "failed", message="boom")
    _expiry(two, 60, "2026-12-31")                           # 第二笔到期：同一个模板要给复数
    lines = notifier.report_message(NOW, "en")["lines"]
    assert "Check in: 1 succeeded · 1 failed (2 accounts enabled)" in lines
    assert any("2 entries" in line and "in 2 days" in line for line in lines), lines


# ================================================================ ⑤ 护栏：天数只认传进来的 now
#: 起因（2026-12-29）：日报测试曾把「现在」冻结在 2026-12-29 21:30，但 days_left 内部读
#: time.time()，真实钟点一过那天晚上，「登录凭证还有 N 天过期」就整体少一天 → 5 项必红，
#: 而且不只当天红、此后的每天都红（定时炸弹）。下面两条把「时间只能从参数进来」钉住。


def test_days_left_rounds_up_against_the_given_now():
    """向上取整的每个边界都按传进来的 now 算（与墙钟无关）。"""
    base = NOW.timestamp()
    assert credentials.days_left(base + 3600, base) == 1                 # 还剩 1 小时也算 1 天
    assert credentials.days_left(base + 86400, base) == 1                # 正好 24 小时 → 1 天
    assert credentials.days_left(base + 86400 + 1, base) == 2            # 多 1 秒 → 2 天
    assert credentials.days_left(base + 2 * 86400, base) == 2            # 正好 48 小时 → 2 天
    assert credentials.days_left(base + 2 * 86400 + 1, base) == 3        # 多 1 秒 → 3 天
    assert credentials.days_left(base - 1, base) == 0                    # 已经过期 → 0
    assert credentials.days_left(0, base) is None                        # 不知道到期时间 → None


def test_days_left_still_reads_the_wall_clock_by_default(monkeypatch):
    """不传 now 时行为不变（还是墙钟）：老调用方一个都不用改。"""
    frozen = 1_700_000_000.0
    monkeypatch.setattr(credentials, "time", types.SimpleNamespace(time=lambda: frozen))
    assert credentials.days_left(frozen + 86400) == 1
    assert credentials.days_left(frozen + 86400 + 1) == 2
    assert credentials.days_left(frozen + 2 * 86400 + 1) == 3


def test_report_days_follow_the_passed_now_instead_of_the_wall_clock(clock):
    """同一个账号（48 小时后到期），日报换一个 now，天数就跟着变。

    这是防复活护栏：谁要是把 now 注入去掉、让 days_left 又退回 time.time()，两次渲染会拿到
    同一个值（都按真实钟点），下面的断言立刻红。
    """
    wb = _account("wb-3", "workbuddy", access_hours=48)
    _checkin(wb, "ok")
    _expiry(wb, 50, "2026-12-31")

    def picked(now, prefix):
        return [line for line in notifier.report_message(now, "en")["lines"] if line.startswith(prefix)]

    assert picked(NOW, "Login credential expires") == [
        "Login credential expires in 2 days: wb-3 (WorkBuddy) (it will not renew automatically)"]
    assert picked(NOW + timedelta(hours=24), "Login credential expires") == [
        "Login credential expires in 1 day: wb-3 (WorkBuddy) (it will not renew automatically)"]

    # 中文文案跟着同一份 now 走（天数与「还有 N 天过期」这句话必须同源）
    assert "登录凭证还有 2 天过期：wb-3（WorkBuddy）（不会自动续期）" in notifier.report_message(NOW)["lines"]
    assert "登录凭证还有 1 天过期：wb-3（WorkBuddy）（不会自动续期）" in \
        notifier.report_message(NOW + timedelta(hours=24))["lines"]


# ================================================================ 前端：预览按语言取正文
_LOADER = r"""const fs = require('fs');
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
  Icon: () => '', esc: s => String(s == null ? '' : s),
  MutationObserver: class { observe() {} disconnect() {} takeRecords() { return []; } },
  document: { documentElement: { lang: '' }, querySelector: () => null, querySelectorAll: () => [],
              addEventListener() {}, removeEventListener() {}, getElementById: () => null,
              createElement: () => ({ style: {}, value: '', setAttribute() {}, appendChild() {}, remove() {},
                                      focus() {}, select() {} }),
              execCommand: () => false, body: { appendChild() {}, removeChild() {} } },
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
for (const rel of ['i18n-en.js', 'i18n.js', 'pages/settings.js']) {
  vm.runInContext(fs.readFileSync(`${dist}/js/${rel}`, 'utf8'), ctx, { filename: rel });
}
const data = JSON.parse(process.env.FE_DATA);
process.stdout.write(JSON.stringify({
  lang: ctx.I18N.lang,
  lines: ctx.reportPreviewLines(data),
  title: ctx.reportPreviewTitle(data),
}));"""


def _run_preview(tmp_path, data, *, lang="en"):
    if NODE is None:
        pytest.skip("没装 node：页面函数是 JS，跑不了")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_DATA": json.dumps(data, ensure_ascii=False),
           "FE_LANG": lang, "FE_NAV_LANG": "en-US" if lang == "en" else "zh-CN"}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8",
                         timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@needs_node
def test_frontend_preview_picks_the_page_language(tmp_path):
    data = {"title": "aiControl 日报 · 12-29 周二", "lines": ["签到：成功 1"],
            "title_en": "aiControl daily report · 12-29 Tue", "lines_en": ["Check in: 1 succeeded"]}
    en = _run_preview(tmp_path, data, lang="en")
    assert en["lang"] == "en"
    assert en["lines"] == ["Check in: 1 succeeded"] and en["title"].startswith("aiControl daily report")
    zh = _run_preview(tmp_path, data, lang="zh")
    assert zh["lines"] == ["签到：成功 1"] and zh["title"].startswith("aiControl 日报")


@needs_node
def test_frontend_english_never_falls_back_to_chinese(tmp_path):
    """后端没给英文（老版本 / 缓存）时，英文预览给 ASCII 兜底，而不是把中文长句当正文。"""
    data = {"title": "aiControl 日报 · 12-29 周二", "lines": ["签到：成功 1", "今日积分：+10"]}
    en = _run_preview(tmp_path, data, lang="en")
    assert en["lines"] == ["(text unavailable)", "(text unavailable)"]
    assert en["title"] == "(text unavailable)"
    for line in en["lines"] + [en["title"]]:
        assert not CJK.search(line)
