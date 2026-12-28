"""通知历史页 + 定时作业区（2026-12-28）：先红后绿。

本批把两个已合入的接口接成面板页面：

- 通知历史（07b00d2 的 GET /api/notify 筛选 + POST /api/notify/resend 原子幂等重投）
- 定时作业（df7c112 的 GET /api/jobs/overview：周期 / 下次运行 / 上次结果与耗时 / 连续失败）

页面在 frontend/dist/js/pages/{notify-history,jobs}.js，零构建原生 JS。这里用 node + vm 真跑这两个页面
文件（ui.js 的 fmtRel / fmtDT / tag / emptyRow + i18n.js 的词条表都按真实加载顺序进去），断言：

1. 通知页按状态筛选：查询串带对参数，筛出来的行只显示对应状态；
2. 未送达行显示原因（不是只给一个「失败」）；
3. 重投后状态就地变化，并给出结果提示（成功 / 再次失败及原因）；
4. 作业区显示下次运行与上次耗时；
5. needs_attention 的行有标记与原因；
6. 从未运行的作业显示「从未运行」，不编时间；
7. 未知 code 走兜底（通知状态 / 作业状态 / 作业名），且中英词条齐全。

数据目录 AICTRL_DATA_DIR=.testdata-njobs（本文件独占，不碰用户真实 backend/data）。
"""
import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-njobs")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import config, db  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")

# 加载顺序与 index.html 一致：i18n 字典 / 核心 → 工具函数 → 这两个页面
PAGE_LOAD = "i18n-en.js,i18n.js,icons.js,ui.js,labels.js,pages/notify-history.js,pages/jobs.js"

_LOADER = r'''const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
const ctx = {
  console, URL, URLSearchParams, Date, JSON, Math, Number, String, Object, Array, Promise, Error, RegExp,
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {}, href: 'http://127.0.0.1/', search: '', hash: '' },
  history: { replaceState() {} },
  Icon: () => '',
  document: {
    activeElement: null,
    querySelector: () => null, querySelectorAll: () => [],
    addEventListener() {}, removeEventListener() {},
    getElementById: () => null,
    createElement: () => ({ style: {}, setAttribute() {}, appendChild() {}, remove() {} }),
    body: { appendChild() {} },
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
  e => { console.error(e && e.stack || e); process.exit(1); });'''


def run_node(tmp_path, body, fixture=None):
    fx = tmp_path / "fixture.json"
    fx.write_text(json.dumps(fixture or {}, ensure_ascii=False), encoding="utf-8")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx), "FE_BODY": str(bodyf),
           "FE_LOAD": PAGE_LOAD}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8",
                         timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


# 固定的「现在」：就是 fixture 里 overview.generated_at 的那一刻（2026-12-28 10:00 +08:00）。
# 从带时区的字符串推 epoch，断言再按本机时区算窗口，换台机器跑也成立
NOW = datetime.fromisoformat("2026-12-28T10:00:00+08:00")
NOW_MS = int(NOW.timestamp() * 1000)

NOTIFY_ROWS = [
    {"id": 7, "channel": "wecom", "level": "warn", "title": "签到没成功 · 主号",
     "summary": "主号 签到没成功：登录失效", "status": "failed", "error": "HTTP 400 invalid token",
     "delivered": False, "reason": "渠道回了 400：invalid token", "sent_at": "2026-12-28T09:30:00",
     "event": "checkin_failed", "retry_at": None, "retry_count": 0},
    {"id": 6, "channel": "email", "level": "info", "title": "日报", "summary": "今日 3 个账号签到成功",
     "status": "sent", "error": "", "delivered": True, "reason": "", "sent_at": "2026-12-28T08:00:00",
     "event": "daily_report", "retry_at": None, "retry_count": 0},
    {"id": 5, "channel": "none", "level": "warn", "title": "没有渠道的告警", "summary": "当时没配渠道",
     "status": "skipped", "error": "", "delivered": False, "reason": "当时一个渠道都没配",
     "sent_at": None, "event": "checkin_failed", "retry_at": None, "retry_count": 0},
    {"id": 4, "channel": "wecom", "level": "info", "title": "新版本才有的状态", "summary": "上游加了状态码",
     "status": "queued_by_future_version", "error": "", "delivered": False, "reason": "未知状态下的原因",
     "sent_at": None, "event": "brand_new_event", "retry_at": None, "retry_count": 0},
]

JOB_OVERVIEW = {
    "generated_at": "2026-12-28T10:00:00+08:00",
    "timezone": "Asia/Shanghai",
    "attention_failures": 3,
    "summary": {"total": 3, "never_run": 1, "needs_attention": 1, "system": 2, "task": 1},
    "jobs": [
        {"id": "report", "kind": "system", "label": "日报", "task_id": None,
         "schedule": {"type": "cron", "cron": "0 8 * * *", "seconds": None, "description": "每天 08:00"},
         "next_run": "2026-12-29T08:00:00+08:00", "never_run": False,
         "last_run": {"started_at": "2026-12-28T08:00:00+08:00", "finished_at": "2026-12-28T08:00:04+08:00",
                      "duration_ms": 4321, "status": "success", "status_text": "成功"},
         "last_error": None, "last_error_at": None, "consecutive_failures": 0,
         "needs_attention": False, "attention_reason": None},
        {"id": "cred_patrol", "kind": "system", "label": "凭据巡视", "task_id": None,
         "schedule": {"type": "interval", "cron": None, "seconds": 1800, "description": "每 30 分钟"},
         "next_run": "2026-12-28T10:25:00+08:00", "never_run": False,
         "last_run": {"started_at": "2026-12-28T09:55:00+08:00", "finished_at": "2026-12-28T09:55:02+08:00",
                      "duration_ms": 2100, "status": "failed", "status_text": "失败"},
         "last_error": "TimeoutError: 平台 10 秒没响应", "last_error_at": "2026-12-28T09:55:02+08:00",
         "consecutive_failures": 3, "needs_attention": True,
         "attention_reason": "连续失败 3 次，达到阈值 3 次（最近一次：TimeoutError: 平台 10 秒没响应）"},
        {"id": "task_9", "kind": "task", "label": "任务：早间签到", "task_id": 9,
         "schedule": {"type": "cron", "cron": "5 8 * * 1-5", "seconds": None, "description": "按 cron 排期"},
         "next_run": "2026-12-29T08:05:00+08:00", "never_run": True, "last_run": None,
         "last_error": None, "last_error_at": None, "consecutive_failures": 0,
         "needs_attention": False, "attention_reason": None},
    ],
}


# ================================================================ 1 通知页：按状态筛选
@needs_node
def test_notify_history_filters_by_status(tmp_path):
    out = run_node(tmp_path, r"""
      const rows = fixture.failedOnly;
      _nbRows = rows;
      _nbChannels = [{ key: 'wecom', name: '企业微信' }, { key: 'email', name: 'QQ 邮箱' }];
      const q = new URLSearchParams(nbQuery({ channel: 'wecom', status: 'undelivered', hours: 24 }, fixture.now));
      const html = nbTableHtml(rows, _nbChannels);
      return {
        params: Object.fromEntries([...q.entries()]),
        html,
      };
    """, {"failedOnly": [NOTIFY_ROWS[0]], "now": NOW_MS})
    params = out["params"]
    assert params["channel"] == "wecom"
    assert params["status"] == "undelivered"
    assert params["limit"] == "200"
    # 24 小时窗口 = 现在减 24 小时，按本机时区写成后端认的 YYYY-MM-DDTHH:MM:SS
    assert params["since"] == (NOW - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")
    html = out["html"]
    assert "签到没成功 · 主号" in html
    assert "未送达" in html
    assert "已送达" not in html                            # 按状态筛过之后不该混进送达行


# ================================================================ 2 未送达行显示原因
@needs_node
def test_undelivered_row_shows_reason(tmp_path):
    out = run_node(tmp_path, r"""
      const rows = fixture.rows;
      _nbRows = rows;
      _nbChannels = [{ key: 'wecom', name: '企业微信' }];
      return { failed: nbRowHtml(rows[0], _nbChannels) + nbDetailHtml(rows[0]),
               skipped: nbRowHtml(rows[2], _nbChannels) + nbDetailHtml(rows[2]) };
    """, {"rows": NOTIFY_ROWS})
    failed = out["failed"]
    assert "未送达" in failed
    assert "渠道回了 400：invalid token" in failed          # 原因要显示出来，不是只给一个「失败」
    assert "已送达" not in failed
    # 跳过（当时没配渠道）同样是「没送到」，也要带原因，不能当成正常
    skipped = out["skipped"]
    assert "未送达" in skipped
    assert "当时一个渠道都没配" in skipped
    assert "已送达" not in skipped


# ================================================================ 3 重投：就地更新 + 结果提示
@needs_node
def test_resend_updates_row_in_place_with_outcome(tmp_path):
    out = run_node(tmp_path, r"""
      const rows = fixture.rows;
      _nbChannels = [{ key: 'wecom', name: '企业微信' }];
      _nbRows = [Object.assign({}, rows[0])];
      const ok = nbApplyResend(7, { ok: true, status: 'sent', delivered: true, message: '已重发' });
      const afterOk = nbTableHtml(_nbRows, _nbChannels);
      _nbRows = [Object.assign({}, rows[0])];
      const again = nbApplyResend(7, { ok: false, status: 'failed', delivered: false,
        message: '渠道回了 401：token 过期' });
      const afterFail = nbTableHtml(_nbRows, _nbChannels);
      _nbRows = [Object.assign({}, rows[0])];
      const already = nbApplyResend(7, { ok: false, status: 'sent', delivered: true, already: true,
        message: '已送达，无需重发' });
      const busy = nbResendOutcome({ ok: false, status: 'sending', message: '上一次重投还在进行中，请稍候' });
      return { ok, again, already, busy, afterOk, afterFail };
    """, {"rows": NOTIFY_ROWS})
    # 成功：状态就地变成已送达，并写结果提示
    assert "已送达" in out["afterOk"]
    assert "重投成功：已送达" in out["afterOk"]
    assert out["ok"]["tone"] == "ok"
    # 再次失败：仍是未送达，但要说清原因（不能静默）
    assert "未送达" in out["afterFail"]
    assert "重投失败：渠道回了 401：token 过期" in out["afterFail"]
    assert out["again"]["tone"] == "failed"
    # 已经送达过 / 正在重投：各有一句明确的话，不是笼统「失败」
    assert out["already"]["text"] == "已送达，无需重发"
    assert out["busy"]["tone"] == "orange"
    assert "进行中" in out["busy"]["text"]


# ================================================================ 4 作业区：下次运行 / 上次耗时
@needs_node
def test_jobs_show_next_run_and_last_duration(tmp_path):
    out = run_node(tmp_path, r"""
      const rows = fixture.overview.jobs;
      return {
        html: jobsTableHtml(fixture.overview),
        next: jobsNextText(rows[1], fixture.now),          // 10:25 相对 10:00
        nextClock: fmtDT(rows[1].next_run).slice(11),      // 本机时区下的钟点，和上面同一时刻
        nextFar: jobsNextHtml(rows[2], fixture.now),       // 跨天：日期 + 钟点
        nextFarDay: fmtDT(rows[2].next_run).slice(0, 10),
        nextFarClock: fmtDT(rows[2].next_run).slice(11),
        page: typeof pageJobs,                              // 页面函数存在（入口能被路由调用）
        duration: [jobsDurationText(4321), jobsDurationText(65000), jobsDurationText(null)],
        schedule: [jobsScheduleText({ type: 'interval', seconds: 1800 }),
                   jobsScheduleText({ type: 'cron', cron: '0 8 * * *' }),
                   jobsScheduleText({ type: 'unknown' })],
      };
    """, {"overview": JOB_OVERVIEW, "now": NOW_MS})
    html = out["html"]
    assert "耗时 4 秒" in html               # 4321ms → 4 秒，来自 last_run.duration_ms
    assert "今天" in out["next"] and out["nextClock"] in out["next"]   # next_run 走 fmtRel
    # 跨天的下次运行不能只剩一个日期：fmtRel 给日期，后面补 fmtDT 的钟点
    assert out["nextFarDay"] in out["nextFar"] and out["nextFarClock"] in out["nextFar"]
    assert out["page"] == "function"
    assert out["duration"] == ["4 秒", "1 分 5 秒", "未知"]
    assert out["schedule"] == ["每 30 分钟", "每天 08:00", "未排期"]


# ================================================================ 5 needs_attention 标记 + 原因
@needs_node
def test_jobs_attention_row_is_marked_with_reason(tmp_path):
    out = run_node(tmp_path, r"""
      const rows = fixture.overview.jobs;
      return { alert: jobsRowHtml(rows[1], 3, fixture.now),
               calm: jobsRowHtml(rows[0], 3, fixture.now) };
    """, {"overview": JOB_OVERVIEW, "now": NOW_MS})
    alert = out["alert"]
    assert "jobs-alert" in alert
    assert "需要关注" in alert
    assert "连续失败 3 次，达到阈值 3 次" in alert
    assert "TimeoutError" in alert            # 原因里带最近一次的错误摘要
    assert "jobs-alert" not in out["calm"]    # 正常的行不标红


# ================================================================ 6 从未运行：不编时间
@needs_node
def test_jobs_never_run_is_honest(tmp_path):
    out = run_node(tmp_path, r"""
      const rows = fixture.overview.jobs;
      return { html: jobsRowHtml(rows[2], 3, fixture.now), table: jobsTableHtml(fixture.overview) };
    """, {"overview": JOB_OVERVIEW, "now": NOW_MS})
    html = out["html"]
    assert "从未运行" in html
    assert "耗时" not in html                     # 没跑过就没有耗时，不写 0 也不写 0 秒
    assert "1970" not in html and "NaN" not in html
    assert "早间签到" in html                     # 任务名照常显示（用户起的名字）
    assert "从未运行" in out["table"]


# ================================================================ 7 未知 code 兜底 + 中英词条
@needs_node
def test_unknown_codes_fall_back_and_translations_exist(tmp_path):
    out = run_node(tmp_path, r"""
      const { t } = window.AIC_I18N_CORE;
      return {
        notifyStatus: nbStatusTag('queued_by_future_version'),
        notifyRow: nbRowHtml(fixture.rows[3], []),
        jobStatus: jobsStatusInfo('brand_new_state').text,
        jobLabel: [jobsLabel({ kind: 'system', id: 'brand_new_job', label: 'brand_new_job' }),
                   jobsLabel({ kind: 'task', label: '任务：早间签到', task_id: 9 })],
        textMissing: window.I18N.text('no_such_code_at_all'),
        en: {
          title: t('通知历史'), jobs: t('定时作业'), undelivered: t('已送达'),
          never: t('从未运行'), resend: t('重投'), attention: t('需要关注'),
          duration: t('耗时 12 秒'), every: t('每 30 分钟'), count: t('共 3 条'),
          reason: t('连续失败 3 次，达到阈值 3 次'),
          reasonDetail: t('连续失败 3 次，达到阈值 3 次（最近一次：TimeoutError: 平台 10 秒没响应）'),
          daily: t('每天 08:00'), cron: t('按 cron 排期：5 8 * * 1-5'), ms: t('320 毫秒'),
          unknown: t('未知状态'),
        },
      };
    """, {"rows": NOTIFY_ROWS})
    assert "未知状态" in out["notifyStatus"]
    assert "queued_by_future_version" not in out["notifyStatus"]
    assert "queued_by_future_version" not in out["notifyRow"]
    assert "未知状态下的原因" in out["notifyRow"]        # 未知状态仍是「未送达」，原因照常显示
    assert out["jobStatus"] == "未知状态"
    assert out["jobLabel"] == ["未知作业", "早间签到"]
    assert out["textMissing"] == ""                     # 没登记的 code 给空串，不把 code 丢给用户
    en = out["en"]
    assert en["title"] == "Notification history"
    assert en["jobs"] == "Scheduled jobs"
    assert en["undelivered"] == "Delivered"
    assert en["never"] == "Never run"
    assert en["resend"] == "Resend"
    assert en["attention"] == "Needs attention"
    assert en["duration"] == "Took 12 s"
    assert en["every"] == "Every 30 min"
    assert en["count"] == "3 in total"          # 「共 N 条」沿用既有词条，中文源在 i18n.js 的 nb_count
    assert en["reason"] == "3 failures in a row (threshold 3)"
    assert en["reasonDetail"] == "3 failures in a row (threshold 3) (last: TimeoutError: 平台 10 秒没响应)"
    assert en["daily"] == "Daily at 08:00"
    assert en["cron"] == "Per cron schedule: 5 8 * * 1-5"
    assert en["ms"] == "320 ms"
    assert en["unknown"] == "Unknown status"


# ================================================================ 接口契约：筛选参数真被后端认
@pytest.fixture()
def api(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SECRET_KEY_PATH", data / ".secret.key")
    init_db()
    reset_data()
    with TestClient(app) as client:
        yield client
    reset_data()


def test_notify_api_accepts_page_filters(api):
    rows = [
        ("wecom", "warn", "筛选-未送达", "failed", "渠道回了 400", "2026-12-28 09:30:00", "checkin_failed"),
        ("email", "info", "筛选-已送达", "sent", "", "2026-12-28 08:00:00", "daily_report"),
        ("wecom", "info", "筛选-跳过", "skipped", "", None, "checkin_failed"),
    ]
    for channel, level, title, status, error, sent_at, event in rows:
        db.execute("INSERT INTO notifications (channel, level, title, payload, status, error, sent_at, event, dedup_key)"
                   " VALUES (?,?,?,?,?,?,?,?,?)",
                   (channel, level, title, title + "\n正文", status, error, sent_at, event, ""))
    undelivered = api.get("/api/notify?status=undelivered").json()
    titles = [row["title"] for row in undelivered]
    assert "筛选-未送达" in titles and "筛选-跳过" in titles
    assert "筛选-已送达" not in titles
    # 页面把「未送达」再细分（pending / skipped / failed）时也要认
    failed = api.get("/api/notify?channel=wecom&status=failed").json()
    assert [row["title"] for row in failed] == ["筛选-未送达"]
    # 未送达行都带原因（页面直接显示它）
    assert all(row["reason"] for row in undelivered if not row["delivered"])
