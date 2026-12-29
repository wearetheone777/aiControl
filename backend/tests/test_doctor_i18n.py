"""一键诊断的双语文案与「作业调度」取数口径（2026-12-29 第二批，先红后绿）。

三处真实界面拓出的问题（验收原文）：
  ① 英文界面下「一键诊断」正文整段是中文（卡片标题 / 徽标 / Next step 是英文，结论却是中文；
     页头计数还写成 Normal3 / Needs attention2 / Unknown0，数字和词粘在一起）；
  ② 告警类型 checkin_failure_streak 的英文标签与原因不对（没登记 → 退成「Credential alert」+
     「This credential needs attention」，对着一条签到告警说凭据）；
  ③ 诊断页「作业调度」块与 python -m app.tools.doctor 对同一时刻给出不同结论：页面在服务进程里
     看得到调度器快照（常驻作业），命令行进程没有快照、只能退回任务执行记录，两边谁也说不清自己是哪一半。

本文件的五组用例锁住修法：
  ① 英文输出的每一句（五块的 summary / lines / next_step / 标签 / 三态 / 总览 / Markdown）不含中日韩字符
     ——允许白名单：账号别名、任务名、平台显示名（用户自己的数据）；
  ② 中文输出逐字等于改动前的原文（基线快照；作业块唯一的变化是新增「数据来源 + 取数时间」那一行）；
  ③ 告警 kind 的中英映射一一对应、checkin_failure_streak 的英文标签与原因是签到那套、未知 kind 走英文兵底；
  ④ 同一输入下诊断页与 CLI 的第 4 块结论一致：任务那一半逐字相同，差异只能是「本进程可见的常驻作业」，
     且两边都写明数据来源与取数时间（不是静默不一致）；
  ⑤ 数字与单位之间都有空格（英文 11 jobs / 0 items，中文 11 个作业），页头计数同理。

反向验证：把 doctor_text 里某一块的英文模板改回中文（比如 doctor.jobs.summary 的 en），①会立即变红。
数据目录用本工作树的 backend/tests/.testdata（不碰用户真实 backend/data）。
"""
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(HERE / ".testdata"))
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from app import config, db  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.services import (checkin_failure_reason, cred_alert_center, doctor_report,  # noqa: E402
                          doctor_text, job_overview)

DIST = HERE.parents[1] / "frontend" / "dist"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")

#: 中日韩字符：英文输出的自检就是「一个字都不许有」（用户自己的名字另算）
CJK = re.compile("[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")

NOW = datetime(2026, 12, 29, 9, 30)
TODAY = NOW.date()
STAMP = NOW.isoformat(timespec="seconds")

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


# ---------------------------------------------------------------- 固定数据（两个进程看到的库完全一样）
def quiet_credentials(monkeypatch, items=None, unread=0):
    items = list(items or [])
    monkeypatch.setattr(cred_alert_center, "collect", lambda now=None: list(items))
    monkeypatch.setattr(cred_alert_center, "summary",
                        lambda now=None, sync=True: {"unread": unread, "items": []})


def add_account(alias, platform="qwenwork"):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": "active",
                                  "created_at": db.now(), "credential_ref": ""})


def add_record(account_id, result, *, days_ago=0, code="", message=""):
    day = (TODAY - timedelta(days=days_ago)).isoformat()
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": day, "result": result, "gained_points": 0,
        "points_before": 0, "points_after": 0, "streak_days": 0,
        "detail_json": json.dumps({"message": message} if message else {}, ensure_ascii=False),
        "started_at": day + "T08:00:00", "finished_at": day + "T08:01:00",
        "attempts": 1, "code": code, "channel": "http"})


def add_drill(*, state="ok", hours_ago=2, degraded=0, differences=0, reason=""):
    stamp = (NOW - timedelta(hours=hours_ago)).isoformat(timespec="seconds")
    return db.insert("backup_drill_runs", {
        "trigger": "scheduled", "run_date": stamp[:10], "started_at": stamp, "finished_at": stamp,
        "elapsed_ms": 900, "file_name": "aicontrol-backup-20261229.json", "file_size": 4096,
        "file_kind": "envelope", "encryption": "fernet", "conclusion": state, "state": state,
        "degraded": degraded, "degrade_reason": reason, "message": "演练完成", "tables_total": 12,
        "tables_ok": 12, "differences": differences, "detail_json": "{}"})


def add_task(name, *, fails=0, enabled=1):
    task_id = db.insert("tasks", {"name": name, "cron": "0 8 * * *", "enabled": enabled,
                                  "created_at": str(db.now())})
    for index in range(fails):
        stamp = (NOW - timedelta(hours=3 + index)).isoformat(timespec="seconds")
        db.insert("task_runs", {"task_id": task_id, "status": "failed", "started_at": stamp,
                                 "finished_at": stamp, "log": "[FAIL] platform 500"})
    return task_id


def jobs_hidden(monkeypatch):
    """命令行 / 刚起来的进程：没有调度器快照（常驻作业看不到）。"""
    monkeypatch.setattr(job_overview, "overview", lambda now=None: {
        "generated_at": STAMP, "timezone": "Asia/Shanghai", "attention_failures": 3,
        "summary": {"total": 0, "never_run": 0, "needs_attention": 0, "system": 0, "task": 0,
                    "failure_count": 0, "partial_count": 0},
        "jobs": []})


def jobs_visible(monkeypatch, *, task_ids=(), system=(('cred_patrol', True, False),
                                                      ('report', False, False))):
    """服务进程：调度器快照里既有常驻作业，也有任务作业（任务作业按库算，不按快照）。"""
    jobs = [{"id": job_id, "kind": "system", "label": job_id, "never_run": never,
             "needs_attention": attention, "attention_reason": None, "next_run": None,
             "last_run": None, "consecutive_failures": 3 if attention else 0}
            for job_id, never, attention in system]
    jobs += [{"id": "task_%d" % task_id, "kind": "task", "task_id": int(task_id),
              "label": "任务：%d" % task_id, "never_run": False, "needs_attention": False,
              "attention_reason": None, "next_run": None, "last_run": None,
              "consecutive_failures": 0} for task_id in task_ids]
    payload = {"generated_at": STAMP, "timezone": "Asia/Shanghai", "attention_failures": 3,
               "summary": {"total": len(jobs), "never_run": 0, "needs_attention": 0,
                           "system": len(system), "task": len(task_ids),
                           "failure_count": 0, "partial_count": 0},
               "jobs": jobs}
    monkeypatch.setattr(job_overview, "overview", lambda now=None: payload)


def fixture_report(monkeypatch, *, scheduler_visible=False):
    """一套确定的数据：凭据 1 项需处理 / 签到 3 条（1 凭据失效 + 1 超时 + 1 未识别）/
    演练一致 / 任务 2 个（1 个连续失败 3 次、1 个从未运行）/ 性能在预算内。"""
    quiet_credentials(monkeypatch, unread=2, items=[{
        "kind": cred_alert_center.EXPIRED, "account_id": 41, "alias": "Qwen 39",
        "platform": "qwenwork", "reason_text": "访问令牌已过期（expired）",
        "action_label": "打开官方客户端重新登录这个账号", "expires_in_hours": -3.0}])
    first = add_account("Qwen 39", "qwenwork")
    second = add_account("Loomy 150", "loomy")
    add_record(first, "success")
    add_record(second, "failed", days_ago=1, code="401", message="token expired")
    add_record(second, "failed", days_ago=2, code="timeout", message="read timeout")
    add_drill(state="ok", hours_ago=2)
    task_failed = add_task("daily-checkin", fails=3)
    task_never = add_task("points-snapshot", fails=0)
    if scheduler_visible:
        jobs_visible(monkeypatch, task_ids=(task_failed, task_never))
    else:
        jobs_hidden(monkeypatch)
    report = doctor_report.collect(days=7, now=NOW, sampler=lambda count: FAST)
    return report, {block["key"]: block for block in report["blocks"]}


# ============================================================ ① 英文输出不含中文

@pytest.mark.parametrize("scheduler_visible", [False, True])
def test_english_report_has_no_chinese(clock, monkeypatch, scheduler_visible):
    """英文那一份（五块的标签 / 三态 / 结论 / 明细 / 下一步 + 总览 + Markdown）一个字的中文都不许有。

    白名单只有用户自己的数据（账号别名、任务名、平台显示名）：这里全部用 ASCII，它们就不该出现。
    """
    report, blocks = fixture_report(monkeypatch, scheduler_visible=scheduler_visible)
    texts = [report["overall_en"], doctor_report.render(report, "en")]
    for block in report["blocks"]:
        texts += [block["label_en"], block["status_text_en"], block["summary_en"],
                  block["next_step_en"], *block["lines_en"]]
    leftover = [text for text in texts if CJK.search(text or "")]
    assert not leftover, f"英文输出里还有中文：{leftover}"
    # 英文确实不是「中文原样」：关键句子在（作业块第一行固定写数据来源）
    assert "attention" in blocks["jobs"]["summary_en"], blocks["jobs"]["summary_en"]
    assert blocks["jobs"]["lines_en"][0].startswith("Data source: ")
    assert blocks["credential"]["summary_en"].startswith("2 unread alerts")
    assert blocks["checkin"]["summary_en"].startswith("3 records in the last 7 days")
    assert doctor_report.render(report, "en").startswith("# One-click diagnosis")


# ============================================================ ② 中文逐字不变（基线快照）

#: 改动前的原文（2026-12-29 第一批实现的输出，抓自 feat/doctor-i18n 分支之前的 dev HEAD）。
#: 作业块里唯一的变化是新增「数据来源 + 取数时间」那一行（第 3 处问题的修法），其余逐字相同。
#: 凭据块 2026-12-29 第二批（提前量可配）末尾新增一行「按 X 小时阈值判定」——这是该批的可观测要求，
#: 结论 / 明细 / 下一步的文字本身仍逐字不变。
BASELINE_ZH = {
    "credential": {
        "summary": "未读告警 2 条；当前需处理 1 项（登录失效 0、凭据已失效 1、续期失败 0、即将到期 0）",
        "lines": ["Qwen 39（qwenwork）：凭据已失效，访问令牌已过期（expired） → 下一步：打开官方客户端重新登录这个账号",
                  # 2026-12-29 新增：提前量可配后，凭据块必须说清按多少小时判「即将到期」（未配覆盖时就是 72）
                  "按 72 小时阈值判定「即将到期」"],
        "next_step": "打开官方客户端重新登录这个账号",
    },
    "checkin": {
        "summary": "近 7 天 3 条记录：成功 0、失败 3（其中需人工 0、未识别 1）；成功率 0.0%",
        "lines": ["失败根因 Top3：凭据失效 1 条（33.4%）、超时 1 条（33.3%）、未识别 1 条（33.3%）"],
        "next_step": "打开官方客户端重登该平台账号",
    },
    "drill": {
        "summary": "最近一次结论：一致，距今 0 天",
        "lines": ["最近一次演练：2026-12-29T07:30:00（距今 0 天）",
                  "文件：aicontrol-backup-20261229.json；差异 0 条"],
        "next_step": "无需处理",
    },
    "jobs": {
        "summary": "共 2 个作业：从未运行 1 个、需关注 1 个",
        "lines": ["· 任务：daily-checkin：连续失败 3 次，达到阈值 3 次",
                  "从未运行：任务：points-snapshot"],
        "next_step": "到面板「作业」页看那次失败的原因再重试",
    },
    "perf": {
        "summary": "两个关键接口中位数都在 150 ms 基线内（最慢 26.4 ms）",
        "lines": ["/api/accounts：中位数 18.0 ms（5 次采样，预算 150 ms，在预算内）",
                  "/api/checkins/daily：中位数 26.4 ms（5 次采样，预算 150 ms，在预算内）"],
        "next_step": "无需处理",
    },
}


def test_chinese_output_matches_the_pre_change_baseline(clock, monkeypatch):
    """中文逐字不变：五块的结论 / 明细 / 下一步与改动前完全一致（作业块只多一行取数口径）。"""
    report, blocks = fixture_report(monkeypatch)
    for key, want in BASELINE_ZH.items():
        block = blocks[key]
        assert block["summary"] == want["summary"], (key, block["summary"])
        assert block["next_step"] == want["next_step"], (key, block["next_step"])
        if key == "jobs":
            # 第三处问题（页面与 CLI 口径不一）的修法：第一行固定写清数据来源与取数时间
            assert block["lines"][1:] == want["lines"], block["lines"]
            assert block["lines"][0] == "数据来源：库里任务（本进程没有调度器快照，常驻作业的状态看不到）；取数时间 " + STAMP
        else:
            assert block["lines"] == want["lines"], (key, block["lines"])
    assert report["overall"] == "5 块里正常 2、需关注 3、未知 0"
    assert [block["label"] for block in report["blocks"]] == ["凭据", "签到", "备份演练", "作业调度", "性能"]
    assert [block["status_text"] for block in report["blocks"]] == ["需关注", "需关注", "正常", "需关注", "正常"]
    markdown = doctor_report.render(report)
    assert markdown.startswith("# 一键诊断（近 7 天｜" + STAMP + "）")
    assert "总览：5 块里正常 2、需关注 3、未知 0；退出码 1" in markdown
    for index, label in enumerate(["凭据", "签到", "备份演练", "作业调度", "性能"], start=1):
        assert "## %d. %s · " % (index, label) in markdown


# ============================================================ ③ 告警 kind 的中英映射

def test_alert_kind_labels_have_an_english_twin():
    """中英两张表一一对应；签到连续失败有英文标签与英文原因，未知 kind 走英文兵底。"""
    assert set(cred_alert_center.KIND_LABELS) == set(cred_alert_center.KIND_LABELS_EN)
    for kind, label in cred_alert_center.KIND_LABELS_EN.items():
        assert label and not CJK.search(label), (kind, label)
    # 每一类（包括新加的签到连续失败）在 doctor_text 里都能取到英文，且不含中文
    for kind in cred_alert_center.KIND_LABELS:
        english = doctor_text.alert_kind(kind, "en")
        assert english and not CJK.search(english), (kind, english)
    assert doctor_text.alert_kind("checkin_failure_streak", "en") == \
        "Repeated check-in failures (same root cause)"
    assert doctor_text.alert_kind("checkin_failure_streak") == "签到同根因连续失败"
    # 未知 kind：英文给兵底句，绝不把 kind 码或中文丢给英文界面
    unknown = doctor_text.alert_kind("some_future_kind", "en")
    assert unknown == cred_alert_center.KIND_LABEL_UNKNOWN_EN and not CJK.search(unknown)


_NODE_LOADER = r"""const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
function stubEl() {
  return { innerHTML: '', textContent: '', value: '', dataset: {}, hidden: false, disabled: false,
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } }, style: {},
    appendChild() {}, remove() {}, addEventListener() {}, focus() {}, blur() {}, click() {},
    setAttribute() {}, getAttribute() { return null; }, hasAttribute() { return false; },
    querySelector() { return null; }, querySelectorAll() { return []; }, closest() { return null; } };
}
const ctx = {
  console, URL, URLSearchParams, Date, JSON, Math, Number, String, Object, Array, Promise, Error, RegExp,
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: process.env.FE_LANG || 'en-US' },
  location: { reload() {}, href: 'http://127.0.0.1/', search: '', hash: '' },
  history: { replaceState() {} },
  Icon: () => '',
};
ctx.MutationObserver = class { observe() {} disconnect() {} };
ctx.NodeFilter = { SHOW_ELEMENT: 1, SHOW_TEXT: 4, FILTER_ACCEPT: 1 };
ctx.document = {
  activeElement: null,
  querySelector: () => null, querySelectorAll: () => [],
  addEventListener() {}, removeEventListener() {},
  getElementById: () => null,
  createElement: () => stubEl(),
  createTreeWalker: () => ({ nextNode: () => null }),
  body: stubEl(), documentElement: stubEl(),
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
for (const rel of ['i18n-en.js', 'i18n.js', 'icons.js', 'ui.js', 'labels.js', 'pages/dashboard.js',
                  'pages/diagnostics.js']) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
ctx.fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));
const body = '(async () => {' + fs.readFileSync(process.env.FE_BODY, 'utf8') + '\n})()';
const out = vm.runInContext(body, ctx, { filename: 'body.js' });
Promise.resolve(out).then(v => process.stdout.write(JSON.stringify(v)),
  e => { console.error(e && e.stack || e); process.exit(1); });"""


def run_node(tmp_path, body, fixture, lang="en-US"):
    if NODE is None:
        pytest.skip("没装 node：页面函数是 JS，跑不了")
    fx = tmp_path / "fixture.json"
    fx.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    loader = tmp_path / "loader.js"
    loader.write_text(_NODE_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx), "FE_BODY": str(bodyf),
           "FE_LANG": lang}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8",
                         timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


#: 一条签到连续失败的系统告警（shape 与 /api/credential-alerts 返回的一致）
def streak_alert(kind="checkin_failure_streak", label="签到同根因连续失败"):
    return {"id": 11, "account_id": 41, "alias": "Qwen 39", "platform": "qwenwork",
            "kind": kind, "kind_label": label,
            "reason": {"code": "unknown", "params": {}},
            "reason_text": "签到连续 3 天同一根因失败：凭据失效（credential_expired）；"
                           "qwenwork；最近一次 2026-12-29 401「token expired」；判据 record",
            "reason_detail": None,
            "relative": {"code": "relative.unknown", "params": {}},
            "relative_text": "到期时间未知",
            "expire_at": None, "expires_in_hours": None, "event_date": "2026-12-27",
            "action": "checkin-failure-streak", "action_label": "看失败根因",
            "seen_at": "2026-12-29T08:00:00", "read_at": None}


_RENDER_ALERT = r"""
  return {
    lang: (window.I18N && I18N.lang) || '',
    html: credAlertBarHtml(fixture.alerts),
    kindEn: I18N.alertText('cred_alert_kind_checkin_failure_streak', {}, 'en'),
    kindZh: I18N.alertText('cred_alert_kind_checkin_failure_streak', {}, 'zh'),
    reasonEn: I18N.alertText('cred_alert_reason_checkin_failure_streak', {}, 'en'),
    unknownEn: credAlertKindText({ kind: 'some_future_kind' }),
    unknownReasonEn: I18N.alertText('some_future_reason_code', {}, 'en'),
  };
"""


@needs_node
def test_streak_alert_renders_english_label_and_reason(tmp_path):
    """②：checkin_failure_streak 在英文界面下是「签到那套」的标签与原因，不是凭据、也不提演练。"""
    out = run_node(tmp_path, _RENDER_ALERT,
                   {"alerts": {"ok": True, "unread": 1, "accounts": 1,
                               "items": [streak_alert()], "kinds": {"checkin_failure_streak": 1}}})
    assert out["lang"] == "en", "没进英文分支：后面的断言就没意义了"
    text = re.sub(r"<[^>]+>", " ", out["html"])
    leftover = CJK.findall(text)
    assert not leftover, f"英文界面的告警条里还有中文：{leftover} —— {text}"
    assert "Repeated check-in failures (same root cause)" in text, text
    assert "Credential alert" not in text, "签到告警被当成了凭据告警"
    assert "Expiry time unknown" not in text, "签到告警没有到期时间这一说"
    assert "failed check-ins with the same root cause" in text, text
    assert "drill" not in text.lower(), "不能拿备份演练的兜底句当签到告警的原因"
    # 词的来源：中英两条都在词条表里，未知 kind 走英文兵底
    assert out["kindZh"] == "签到同根因连续失败"
    assert out["kindEn"] == "Repeated check-in failures (same root cause)"
    assert not CJK.search(out["reasonEn"])
    # 未知 kind：标签退回「Credential alert」这句短标签（不是 alertText 的兜底长句）
    assert out["unknownEn"] == "Credential alert"
    assert not CJK.search(out["unknownReasonEn"]), "未知原因 code 也要有英文兵底"


# ============================================================ ④ 页面与 CLI 的第 4 块口径

def test_jobs_block_is_consistent_between_page_and_cli(clock, monkeypatch):
    """同一份库、同一时刻：任务那一半两边逐字相同，差异只能是「本进程可见的常驻作业」，
    且两边都写明数据来源与取数时间（差异可预期，不再是静默不一致）。"""
    report_cli, blocks_cli = fixture_report(monkeypatch)
    cli = blocks_cli["jobs"]
    task_failed = int(db.scalar("SELECT id FROM tasks WHERE name = 'daily-checkin'"))
    task_never = int(db.scalar("SELECT id FROM tasks WHERE name = 'points-snapshot'"))
    jobs_visible(monkeypatch, task_ids=(task_failed, task_never))
    report_page = doctor_report.collect(days=7, now=NOW, sampler=lambda count: FAST)
    page = {block["key"]: block for block in report_page["blocks"]}["jobs"]

    # ① 库那一半（任务作业）两边必然相同：这是「同输入同输出」的锚点
    for key in ("db_tasks", "db_enabled", "db_never_run", "db_needs_attention"):
        assert cli["stats"][key] == page["stats"][key], (key, cli["stats"], page["stats"])
    assert cli["stats"]["db_tasks"] == 2 and cli["stats"]["db_needs_attention"] == 1
    # 任务作业的结论行逐字相同（快照里那条 task 作业不会盖掉库里的结论）
    attention_line = "· 任务：daily-checkin：连续失败 3 次，达到阈值 3 次"
    assert attention_line in cli["lines"] and attention_line in page["lines"]
    # 「从未运行」那一行：任务部分两边相同；页面的调度器快照里那份常驻作业会接在同一条后面
    assert cli["lines"][-1] == "从未运行：任务：points-snapshot", cli["lines"]
    assert page["lines"][-1].startswith("从未运行：任务：points-snapshot"), page["lines"]
    assert "凭据巡视" in page["lines"][-1], "页面能看到的常驻作业要写进同一条并具名"

    # ② 总数只差「本进程能看到的常驻作业」，差值就是快照里那几个
    assert cli["stats"]["scheduler_jobs"] == 0
    assert page["stats"]["scheduler_jobs"] == 2
    assert page["stats"]["total"] == cli["stats"]["total"] + 2
    assert cli["stats"]["total"] == 2 and page["stats"]["total"] == 4

    # ③ 两边都写清口径与时间戳（同一个时刻 → 同一条时间戳）
    for block in (cli, page):
        assert block["lines"][0].startswith("数据来源：")
        assert "取数时间 " + STAMP in block["lines"][0]
        assert block["lines_en"][0].startswith("Data source: ")
        assert "read at " + STAMP in block["lines_en"][0]
        assert block["stats"]["generated_at"] == STAMP
    assert "库里任务" in cli["lines"][0] and "没有调度器快照" in cli["lines"][0]
    assert "本进程调度器快照" in page["lines"][0] and "调度器可见 2 个常驻作业" in page["lines"][0]
    assert cli["stats"]["data_source"] == "db"
    assert page["stats"]["data_source"] == "scheduler+db"

    # ④ 同一输入（两边都没有常驻作业）时，第 4 块逐字相同
    jobs_hidden(monkeypatch)
    again = {block["key"]: block for block in
             doctor_report.collect(days=7, now=NOW, sampler=lambda count: FAST)["blocks"]}["jobs"]
    for field in ("status", "summary", "summary_en", "lines", "lines_en", "next_step", "next_step_en"):
        assert again[field] == cli[field], field


def test_jobs_block_source_line_names_the_clock(clock, monkeypatch):
    """取数时间就是这次诊断的时刻（不是「现在」另算一次）：复盘用 --at / ?at 时也一致。"""
    quiet_credentials(monkeypatch)
    jobs_hidden(monkeypatch)
    add_task("daily-checkin", fails=0)
    moment = datetime(2026, 12, 20, 7, 5)
    block = {item["key"]: item for item in
             doctor_report.collect(days=7, now=moment, sampler=lambda count: FAST)["blocks"]}["jobs"]
    assert block["lines"][0].endswith(moment.isoformat(timespec="seconds"))
    assert block["stats"]["generated_at"] == moment.isoformat(timespec="seconds")


# ============================================================ ⑤ 数字与单位之间要有空格

UNIT_GLUED_EN = re.compile(r"(?:^|[^A-Za-z0-9./:_-])(\d+(?:\.\d+)?)(jobs|job|items|item|records|record|days|day|"
                           r"alerts|alert|samples|sample|blocks|block|endpoints|endpoint)\b")


@needs_node
@pytest.mark.parametrize("scheduler_visible", [False, True])
def test_numbers_are_separated_from_units(clock, monkeypatch, scheduler_visible, tmp_path):
    """数字与单位之间必须有空格：英文 11 jobs / 0 items，中文 11 个作业；页头计数同理。"""
    report, blocks = fixture_report(monkeypatch, scheduler_visible=scheduler_visible)
    english = [report["overall_en"], doctor_report.render(report, "en")]
    for block in report["blocks"]:
        english += [block["summary_en"], block["next_step_en"], *block["lines_en"]]
    glued = [text for text in english if UNIT_GLUED_EN.search(text)]
    assert not glued, f"英文里数字与单位粘在一起：{glued}"
    # 中文侧的「数字 + 量词」同理（改动前就是这个写法，这里锁住不回退）
    for block in report["blocks"]:
        for text in [block["summary"], block["next_step"], *block["lines"]]:
            assert not re.search(r"\d个|\d条|\d次|\d天|\d块|\d项", text), text
    assert re.search(r"共 \d+ 个作业：从未运行 \d+ 个、需关注 \d+ 个", blocks["jobs"]["summary"])
    assert re.search(r"\d+ jobs?: \d+ never ran, \d+ (?:needs|need) attention", blocks["jobs"]["summary_en"])

    # 页头计数：标签与数字之间留了空格（DOM 翻译只换文字、保留首尾空白，英文界面因此是「Normal 3」）
    out = run_node(tmp_path, r"""
      const html = docOverallHtml([{status:'ok'},{status:'ok'},{status:'attention'},{status:'unknown'}],
        {generated_at: '2026-12-29T09:30:00'});
      const parts = [];
      for (const chip of html.split('data-role="doc-count"').slice(1)) {
        const status = /data-status="([a-z]+)"/.exec(chip);
        const label = /class="doc-count-l">([^<]*)[<][/]span[>]/.exec(chip);
        const number = /<b>([0-9]+)[<][/]b>/.exec(chip);
        parts.push([status ? status[1] : null, label ? label[1] : '', number ? number[1] : '']);
      }
      return { html, parts };
    """, {}, lang="en-US")
    assert [part[0] for part in out["parts"]] == ["ok", "attention", "unknown"], out["parts"]
    assert [part[2] for part in out["parts"]] == ["2", "1", "1"], out["parts"]
    for status, label, number in out["parts"]:
        assert label.strip() and label.endswith(" "), (status, label, number)
    assert "</span><b>" in out["html"]


# ============================================================ 词条表自检

def test_every_doctor_code_has_both_languages():
    """doctor 的每条词条中英齐全，英文侧不引用后端的中文原句（否则就是漏中文）。

    唯一允许英文为空的是 doctor.cred.reason：凭据告警的原因（reason_text / action_label）只有中文原文，
    英文侧故意不引用它（空模板 = 这一段整句不进英文），宁可少一句也不漏中文。
    """
    empty_en_allowed = {"doctor.cred.reason"}
    missing = [code for code, entry in doctor_text.MESSAGES.items()
               if not entry.get("zh") or (not entry.get("en") and code not in empty_en_allowed)]
    assert not missing, missing
    assert doctor_text.MESSAGES["doctor.cred.reason"]["en"] == ""
    # 英文模板里不许出现中日韩字符
    bad = [code for code, entry in doctor_text.MESSAGES.items() if CJK.search(entry["en"])]
    assert not bad, bad
    # 并进了 report_text 那张表（同一套渲染与兜底），且没覆盖既有词条
    for code in doctor_text.MESSAGES:
        assert code in report_text_messages(), code


def test_every_code_used_by_the_report_exists_in_the_table():
    """report 里引用的每个 code 都在词条表里（拼错会变成「文案缺失 / (text unavailable)」，中英各自露馅）。"""
    source = Path(doctor_report.__file__).read_text("utf-8")
    used = set(re.findall(r'"(doctor\.[a-z0-9_.]+)"', source))
    unknown = sorted(code for code in used if code not in doctor_text.MESSAGES)
    assert not unknown, unknown
    assert len(used) >= 40, sorted(used)


def report_text_messages():
    from app.services import report_text

    return report_text.MESSAGES
