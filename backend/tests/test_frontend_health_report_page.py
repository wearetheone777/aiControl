"""体检报告面板页（2026-12-28）：把已合入的 GET /api/health/report 接成面板入口，先红后绿。

页面在 frontend/dist/js/pages/report.js（零构建原生 JS），入口登记在 index.html 的导航与 app.js 的 PAGES / ACT。
这里用 node + vm 真跑页面文件（i18n 字典 / 词条表 / ui.js 的 fmtRel / fmtPct / tag 按真实加载顺序进去），
不连后端、不碰真实数据目录。七条用例对应任务书：

  ① 入口可打开且生成报告（导航 + PAGES 登记 + 页面函数真取一次 /api/health/report）；
  ② 渲染视图含六节标题（可折叠）与末尾「建议动作」；
  ③ 原始 Markdown 与 API 返回完全一致（文本框原文逐字相同）；
  ④ 复制按钮写进 clipboard 并给成功提示，浏览器拒绝时给失败提示（mock）；
  ⑤ 7 / 14 / 30 天窗口切换把 days 传给后端，非法值回到 7；
  ⑥ 未知与无样本如实显示（「未知」/「无样本」），整页不出现 0%；
  ⑦ 未知 i18n code / 未知状态码一律走兜底，新增文案中英齐全。

另加两条：⑧ 渲染里不出现像令牌的长串与凭据文件路径；⑨ 同一个 key 在不同节含义不同（total 在凭据里是账号数、
在作业里是作业数、在通知里是通知条数），数字格不能张冠李戴。

反向验证：把 ⑥ 的「拿不到就当未知」改成「拿不到按 0 算」，⑥ 必须随之变红。

数据目录 AICTRL_DATA_DIR=backend/tests/.testdata（本文件不起后端，只用 node 跑 JS）。
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")

import pytest  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")
CJK = re.compile(r"[\u4e00-\u9fff]")          # 英文界面下不该出现的汉字（账号别名除外）

# 加载顺序与 index.html 一致（api.js 不加载：页面只在调用时才用 API，用例里自己桩掉）
PAGE_LOAD = "i18n-en.js,i18n.js,icons.js,ui.js,labels.js,pages/report.js"

_LOADER = r"""const fs = require('fs');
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
    createElement: () => ({ style: {}, value: '', setAttribute() {}, appendChild() {}, remove() {}, focus() {}, select() {} }),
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


def run_node(tmp_path, body, fixture):
    if NODE is None:
        pytest.skip("没装 node：页面函数是 JS，跑不了")
    fx = tmp_path / "fixture.json"
    fx.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx),
           "FE_BODY": str(bodyf), "FE_LOAD": PAGE_LOAD}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8",
                         timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


# ---------------------------------------------------------------- fixture
# 一份 GET /api/health/report 的真实响应形状（services/health_report.collect 的字段同名）：
# 六节各一句结论 + 最需处理前 3 条 + 末尾建议动作；checkin / ledger / notify 三类是「未知 / 无样本」。
MARKDOWN = """# aiControl 体检报告 · 2026-12-28 10:00（69cf517）
近 7 天窗口 · 需关注 2 项，3 类未知
## 1. 凭据
结论：在册账号 2 个：正常 1、已吊销 1、疑似吊销 0、临时失败 0；需处理 1 个
- 主号（WorkBuddy）：凭据已被服务端吊销（终态，不会自动重试），3 天无成功鉴权｜建议：到「账号详情」重新登录或重新导入凭据
## 2. 签到
结论：近 7 天没有可判定的签到记录：成功率未知（0 条无活动记录不进分母）
## 3. 账目
结论：近 7 天没有可自检的账目（无样本）：先跑一轮签到与余额读数
## 4. 到期
结论：未来 7 天 1 笔到期，金额全部未知
- 副号（Qoder）：金额未知，2026-12-31 到期（3 天后）｜建议：金额未知：先到平台页面确认具体数额，再决定怎么用
## 5. 作业
结论：3 个作业：需关注 0，上次失败 0，部分成功 0
## 6. 通知
结论：没有配置任何通知渠道：告警发不出去，送达情况未知
## 建议动作
1. 凭据：到「账号详情」重新登录或重新导入凭据
2. 签到：先跑一轮签到，成功率才有样本
3. 通知：到「通知」页配置一个渠道（Webhook / 邮件 / 飞书任选）"""

TOKEN = "tk_live_9f3adc71b2e64c8fa1d0e5b7c94a26de"
PATH_IN_ITEM = "/home/zhou/.aiControl/credentials.json"


def section(key, label, status, conclusion, stats, items=None):
    rows = items or []
    return {"key": key, "label": label, "status": status, "conclusion": conclusion,
            "stats": stats, "items": rows, "count": len(rows)}


def item(rank, who, what, advice):
    return {"rank": rank, "who": who, "what": what, "advice": advice}


SECTIONS = {
    "credential": section("credential", "凭据", "attention",
                          "在册账号 2 个：正常 1、已吊销 1、疑似吊销 0、临时失败 0；需处理 1 个",
                          {"total": 2, "revoked": 1, "stale": 0, "transient": 0, "unknown_state": 0,
                           "needs_attention": 1, "unknown_balance": 1, "unknown_checkin_rate": 1},
                          [item(100.0, "主号（WorkBuddy）",
                                "凭据已被服务端吊销（终态，不会自动重试），3 天无成功鉴权",
                                "到「账号详情」重新登录或重新导入凭据")]),
    "checkin": section("checkin", "签到", "unknown",
                       "近 7 天没有可判定的签到记录：成功率未知（0 条无活动记录不进分母）",
                       {"success_rate": None, "attempt_records": 0, "failed": 0, "no_activity": 0,
                        "no_data": True, "previous_success_rate": None, "delta": None, "platforms": 1}),
    "ledger": section("ledger", "账目", "unknown",
                      "近 7 天没有可自检的账目（无样本）：先跑一轮签到与余额读数",
                      {"checked": 0, "items": 0, "days": 7, "by_kind": {}}),
    "expiry": section("expiry", "到期", "attention",
                      "未来 7 天 1 笔到期，金额全部未知",
                      {"points": None, "count": 1, "unknown_count": 1, "estimated_points": 0,
                       "unknown_accounts": 0, "days": 7},
                      [item(98.0, "副号（Qoder）",
                            "金额未知，2026-12-31 到期（3 天后）",
                            "金额未知：先到平台页面确认具体数额，再决定怎么用")]),
    "jobs": section("jobs", "作业", "ok",
                    "3 个作业：需关注 0，上次失败 0，部分成功 0",
                    {"total": 3, "needs_attention": 0, "failure_count": 0,
                     "partial_count": 0, "never_run": 0}),
    "notify": section("notify", "通知", "unknown",
                      "没有配置任何通知渠道：告警发不出去，送达情况未知",
                      {"channels": 0, "window": 7, "total": 0, "undelivered": 0},
                      [item(200.0, "通知渠道", "一个渠道都没配，告警无法发出",
                            "到「通知」页配置一个渠道（Webhook / 邮件 / 飞书任选）")]),
}

ADVICE = ["凭据：到「账号详情」重新登录或重新导入凭据",
          "签到：先跑一轮签到，成功率才有样本",
          "通知：到「通知」页配置一个渠道（Webhook / 邮件 / 飞书任选）"]

COUNTS = {"credential": 1, "checkin": 0, "ledger": 0, "expiry": 1, "jobs": 0, "notify": 1}

REPORT = {
    "markdown": MARKDOWN, "chars": len(MARKDOWN),
    "generated_at": "2026-12-28T10:00:00", "days": 7, "version": {"git": "69cf517"},
    "counts": COUNTS, "total_attention": 2, "unknown_sections": 3,
    "report": {"generated_at": "2026-12-28T10:00:00", "today": "2026-12-28", "days": 7,
               "version": {"git": "69cf517"}, "sections": SECTIONS, "counts": COUNTS,
               "total_attention": 2, "unknown_sections": 3, "advice": ADVICE},
}

# 安全用例专用：条目里混进像令牌的长串与凭据文件路径（真实后端已脱敏，这里验证前端不会额外暴露）
UNSAFE = json.loads(json.dumps(REPORT, ensure_ascii=False))
UNSAFE["report"]["sections"]["credential"]["items"][0]["what"] = (
    "鉴权失败：Authorization: Bearer " + TOKEN + "，凭据文件 " + PATH_IN_ITEM)
UNSAFE["report"]["sections"]["credential"]["items"][0]["advice"] = (
    "重新导入 " + PATH_IN_ITEM)

FIXTURE = {"report": REPORT, "unsafe": UNSAFE, "token": TOKEN}

STUB = """
  globalThis.__calls = [];
  globalThis.API = { healthReport: async (params) => {
    __calls.push(params);
    return globalThis.__useUnsafe ? fixture.unsafe : fixture.report;
  }};
"""


# ================================================================ ① 入口 + 生成一次
@needs_node
def test_entry_registered_and_generates_report(tmp_path):
    app = (DIST / "js" / "app.js").read_text("utf-8")
    html = (DIST / "index.html").read_text("utf-8")
    assert re.search(r"report:\s*\['[^']+',\s*'[^']*',\s*pageHealthReport", app), \
        "app.js 的 PAGES 里要有 report 页，并且指向 pageHealthReport"
    assert "'rpt-refresh'" in app and "'rpt-copy'" in app and "'rpt-days'" in app and "'rpt-view'" in app, \
        "app.js 的动作表要接上重新体检 / 复制 / 窗口切换 / 视图切换"
    assert 'data-page="report"' in html, "侧栏导航里要有「体检报告」入口"
    assert 'src="/js/pages/report.js' in html, "index.html 要加载页面脚本"

    out = run_node(tmp_path, STUB + r"""
      const page = await pageHealthReport();
      return { html: page.html, calls: __calls, hasAfter: typeof page.after };
    """, FIXTURE)
    assert out["calls"] == [{"days": 7}]                 # 点开就生成一次，默认 7 天
    assert out["hasAfter"] == "function"
    assert "data-page=\"report\"" in out["html"] or "rpt-card" in out["html"]
    assert "体检报告" in out["html"]


# ================================================================ ② 六节 + 建议动作
@needs_node
def test_render_view_has_six_sections_and_advice(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const page = await pageHealthReport();
      return {
        html: page.html,
        keys: [...page.html.matchAll(/data-role="rpt-section" data-key="([a-z]+)"/g)].map(m => m[1]),
        labels: [...page.html.matchAll(/<summary[^>]*>([\s\S]*?)<\/summary>/g)].map(m => m[1].replace(/<[^>]+>/g, ' ')),
        details: (page.html.match(/<details/g) || []).length,
        advice: [...page.html.matchAll(/data-role="rpt-advice-item"[^>]*>([\s\S]*?)<\/li>/g)]
          .map(m => m[1].replace(/<[^>]+>/g, '').trim()),
        headline: (/data-role="rpt-headline"[^>]*>([\s\S]*?)<\/b>/.exec(page.html) || [null, ''])[1].trim(),
      };
    """, FIXTURE)
    assert out["keys"] == ["credential", "checkin", "ledger", "expiry", "jobs", "notify"]
    assert out["details"] >= 6                              # 每节可折叠
    for text, label in zip(out["labels"], ["凭据", "签到", "账目", "到期", "作业", "通知"]):
        assert label in text, (label, text)
    assert out["headline"] == "需关注 2 项，3 类未知"
    assert "建议动作" in out["html"]
    assert out["advice"] == ADVICE                           # 末尾建议动作逐条列出


# ================================================================ ③ 原始 Markdown 与 API 一致
@needs_node
def test_raw_markdown_matches_api_verbatim(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const page = await pageHealthReport();
      const m = /data-role="rpt-markdown"[^>]*>([\s\S]*?)<\/textarea>/.exec(page.html);
      const raw = m ? m[1] : null;
      const unesc = s => s.replace(/&lt;/g, '<').replace(/&gt;/g, '>')
        .replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, '&');
      return { raw, decoded: raw === null ? null : unesc(raw), api: fixture.report.markdown,
               readonly: /data-role="rpt-markdown"[^>]*readonly/.test(page.html) };
    """, FIXTURE)
    assert out["raw"] is not None, "要有原始 Markdown 文本框"
    assert out["readonly"] is True
    assert out["decoded"] == out["api"]                      # 逐字一致，不做二次排版
    assert out["api"].startswith("# aiControl 体检报告")


# ================================================================ ④ 复制：写 clipboard + 提示
@needs_node
def test_copy_writes_clipboard_and_toasts(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const clip = [];
      const toasts = [];
      navigator.clipboard = { writeText: async (t) => { clip.push(t); } };
      globalThis.toast = (msg, type) => { toasts.push([msg, type || 'ok']); };
      await pageHealthReport();
      const ok = await rptCopyReport();
      const good = toasts.slice();
      navigator.clipboard = { writeText: async () => { throw new Error('denied'); } };
      const bad = await rptCopyReport();
      return { ok, bad, clip, good, failed: toasts.slice() };
    """, FIXTURE)
    assert out["ok"] is True
    assert out["clip"] == [MARKDOWN]                        # 复制的就是那份 Markdown
    assert out["good"] == [["已复制 Markdown，可以直接粘贴", "ok"]]
    assert out["bad"] is False                              # 浏览器拒绝时不算成功
    assert out["failed"][-1] == ["浏览器不允许复制，请在文本框里手动全选复制", "err"]


# ================================================================ ⑤ 窗口切换传参
@needs_node
def test_window_switch_passes_days(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const days = RPT_DAYS.slice();
      const first = await pageHealthReport();
      const c1 = __calls[__calls.length - 1];
      const active1 = [...first.html.matchAll(/data-act="rpt-days" data-arg="(\d+)" aria-pressed="true"/g)]
        .map(m => m[1]);
      const key = rptSetDays('14');
      const second = await pageHealthReport();
      const c2 = __calls[__calls.length - 1];
      const active2 = [...second.html.matchAll(/data-act="rpt-days" data-arg="(\d+)" aria-pressed="true"/g)]
        .map(m => m[1]);
      const key3 = rptSetDays('30');
      const third = await pageHealthReport();
      const c3 = __calls[__calls.length - 1];
      const bogus = rptSetDays('99');
      const fourth = await pageHealthReport();
      const c4 = __calls[__calls.length - 1];
      return { days, c1, active1, key, c2, active2, key3, c3, bogus, c4,
               chips: [...first.html.matchAll(/data-act="rpt-days" data-arg="(\d+)"/g)].map(m => m[1]) };
    """, FIXTURE)
    assert out["days"] == [7, 14, 30]
    assert out["chips"] == ["7", "14", "30"]
    assert out["c1"] == {"days": 7} and out["active1"] == ["7"]
    assert out["key"] == "14" and out["c2"] == {"days": 14} and out["active2"] == ["14"]
    assert out["key3"] == "30" and out["c3"] == {"days": 30}
    assert out["bogus"] == "7" and out["c4"] == {"days": 7}   # 非法值回默认，不给后端 422


# ================================================================ ⑥ 未知 / 无样本不写 0%
@needs_node
def test_unknown_and_no_sample_never_show_zero_percent(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const page = await pageHealthReport();
      const text = page.html.replace(/<[^>]+>/g, ' ');
      return { text, html: page.html,
               zeroPct: /(?<![\d.])0%/.test(page.html),
               rate: rptStatValue('success_rate', null),
               rateZero: rptStatValue('success_rate', 0),
               points: rptStatValue('points', null) };
    """, FIXTURE)
    text = out["text"]
    assert "未知" in text and "无样本" in text               # 如实说，不写成 0
    assert "成功率未知" in text
    assert "金额全部未知" in text
    assert not out["zeroPct"], "整页不能出现 0%"
    assert out["rate"]["known"] is False and out["rate"]["text"] == "未知"
    assert out["points"]["known"] is False and out["points"]["text"] == "未知"
    # 真值 0 的时候照常显示 0.0%，别为了「不写 0%」把已知的 0 也藏了
    assert out["rateZero"]["known"] is True and out["rateZero"]["text"] == "0%"


# ================================================================ ⑦ 未知 code 兜底 + 中英词条
@needs_node
def test_unknown_codes_fall_back_and_bilingual(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const { t } = window.AIC_I18N_CORE;
      return {
        missing: window.I18N.text('rpt_no_such_code_at_all'),
        status: rptStatusTag('future_status').replace(/<[^>]+>/g, ' '),
        secLabel: rptSectionLabel('future_section', '后端自己给的说法'),
        days: rptDaysKey('abc'),
        en: {
          title: t('体检报告'),
          refresh: t('重新体检'),
          render: t('渲染视图'),
          raw: t('原始 Markdown'),
          copy: t('复制 Markdown'),
          copied: t('已复制 Markdown，可以直接粘贴'),
          copyFail: t('浏览器不允许复制，请在文本框里手动全选复制'),
          ok: t('六类均正常'),
          clear: t('本节没有需要处理的条目'),
          advice: t('建议动作'),
          noAdvice: t('暂无建议动作'),
          empty: t('报告是空的：稍后重试或到运行日志看原因'),
          unknown: t('未知状态'),
          sub: t('一次看全凭据、签到、账目、到期、作业、通知六类现状，可复制成 Markdown'),
          statTotal: t('账号总数'),
          statRate: t('成功率'),
          statUnknown: t('金额未知'),
          sectionCount: t('3 项'),
          headline: t('需关注 2 项，3 类未知'),
          itemAdvice: t('建议：'),
          daysChip: t('14 天'),
          generated: t('生成于 刚刚'),
        },
      };
    """, FIXTURE)
    assert out["missing"] == ""                              # 没登记的 code 给空串
    assert "未知状态" in out["status"] and "future_status" not in out["status"]
    assert out["secLabel"] == "后端自己给的说法"              # 没登记的节名回落到后端说法，不把 code 丢给用户
    assert out["days"] == "7"
    en = out["en"]
    assert en["title"] == "Health report"
    assert en["refresh"] == "Run checkup again"
    assert en["render"] == "Rendered view"
    assert en["raw"] == "Raw Markdown"
    assert en["copy"] == "Copy Markdown"
    assert en["copied"] == "Markdown copied — paste it anywhere"
    assert en["copyFail"] == "The browser blocked copying; select the text in the box and copy it manually"
    assert en["ok"] == "All six areas are healthy"
    assert en["clear"] == "Nothing to handle in this section"
    assert en["advice"] == "Suggested action"
    assert en["noAdvice"] == "No suggested actions"
    assert en["empty"] == "The report is empty — try again, or check the run log for the reason"
    assert en["unknown"] == "Unknown status"
    assert en["sub"] == ("All six areas at once — credentials, check-ins, ledger, expiry, jobs and "
                         "notifications — with a Markdown copy")
    assert en["statTotal"] == "Accounts"
    assert en["statRate"] == "Success rate"
    assert en["statUnknown"] == "Amount unknown"
    assert en["sectionCount"] == "3 items"                                    # 复数按数量选（2026-12-29）
    assert en["headline"] == "2 need attention, 3 unknown"
    assert en["itemAdvice"] == "Advice:"
    assert en["daysChip"] == "14 days"
    # 「刚刚」在字典里已有条目（Just now），沿用同一份写法，不为这一处另存一份
    assert en["generated"] == "Generated Just now"


# ================================================================ ⑧ 安全：不暴露令牌与凭据路径
@needs_node
def test_token_and_credential_path_are_masked(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      globalThis.__useUnsafe = true;
      const page = await pageHealthReport();
      const text = page.html.replace(/<[^>]+>/g, ' ');
      return { text, tail: rptMask('token=' + fixture.token),
               path: rptMask('/home/zhou/.aiControl/credentials.json'),
               plain: rptMask('主号（WorkBuddy）：鉴权失败') };
    """, FIXTURE)
    assert TOKEN not in out["text"]
    assert "credentials.json" not in out["text"]
    assert "主号（WorkBuddy）" in out["text"]                        # 正常内容照常显示
    assert TOKEN not in out["tail"] and "***" in out["tail"]
    assert "credentials.json" not in out["path"] and "***" in out["path"]
    assert out["plain"] == "主号（WorkBuddy）：鉴权失败"


# ================================================================ ⑨ 同一个 key 在不同节含义不同
@needs_node
def test_same_stat_key_means_different_things_per_section(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const page = await pageHealthReport();
      const html = page.html;
      const cut = key => {
        const i = html.indexOf('data-role="rpt-section" data-key="' + key + '"');
        if (i < 0) return '';
        const rest = html.slice(i);
        return rest.slice(0, rest.indexOf('</details>')).replace(/<[^>]+>/g, ' ');
      };
      const { t } = window.AIC_I18N_CORE;
      return { jobs: cut('jobs'), notify: cut('notify'), credential: cut('credential'),
               jobsEn: t('作业总数'), notifyEn: t('通知条数') };
    """, FIXTURE)
    # 作业节的 total 是作业数，不能写成「账号总数」
    assert "作业总数" in out["jobs"] and "账号总数" not in out["jobs"], out["jobs"]
    # 通知节的 total 是通知条数
    assert "通知条数" in out["notify"] and "账号总数" not in out["notify"], out["notify"]
    # 凭据节的 total 才是账号总数
    assert "账号总数" in out["credential"]
    assert out["jobsEn"] == "Jobs" and out["notifyEn"] == "Notifications"


# ================================================================ ⑩ 英文界面下的正文与建议（2026-12-29 验收）
@needs_node
def test_report_conclusions_and_advice_are_translated(tmp_path):
    """外壳早就是英文了，正文（后端给的中文结论句）与建议动作也必须一起是英文。

    账号别名 / 平台名是用户数据，页面已用 data-i18n-skip 跳过、保持原文，不在本用例范围内。
    反向验证：把 i18n-en.js 里体检报告那一段正则删掉 → 本用例必红。
    """
    out = run_node(tmp_path, r"""
      const { t } = window.AIC_I18N_CORE;
      const zh = {
        credential: '在册账号 29 个：正常 27、已吊销 0、疑似吊销 2、临时失败 0；需处理 3 个',
        credentialUnknown: '在册账号 29 个：正常 26、已吊销 0、疑似吊销 1、临时失败 0、活性未知 2；需处理 3 个',
        credentialEmpty: '在册账号 0 个（无样本）：先导入一个账号，才有凭据现状可看',
        checkin: '今天：在册且启用 29 个，已签 0、没签成 0，未开始 29；近 7 天（在册，含停用 / 失效）成功率 94.2%（130/138 条），失败 2 条；比上期+10.9pp',
        checkinBreakdown: '今天：在册且启用 29 个，已签 20、没签成 5（失败 2、等补跑 3）；近 7 天（在册，含停用 / 失效）成功率 94.2%（130/138 条），失败 2 条；上期无样本',
        checkinNoData: '今天：在册且启用 29 个，已签 0、没签成 0，未开始 29；近 7 天没有可判定的签到记录：成功率未知（22 条无活动记录不进分母）',
        ledger: '近 7 天自检 203 个账号日，异常 138 条（缺流水 8、差额超阈 56、未知余额 66）',
        ledgerClean: '近 7 天自检 12 个账号日，账目都对得上',
        expiry: '未来 7 天 3 笔到期共 188 积分（另有 1 笔金额未知）',
        jobs: '5 个作业：需关注 2，上次失败 2，部分成功 1；2 个还没跑过（上次结果未知）',
        notify: '没有配置任何通知渠道：告警发不出去，送达情况未知',
      };
      const advice = [
        '凭据：先在官方客户端确认已登录，再回面板点「测试连接」同步',
        '凭据：到「账号详情」重新登录或重新导入凭据（终态，不会自动重试）',
        '签到：到「签到」页看失败明细；同一账号反复失败按凭据提示重新登录',
        '账目：先点重算：能凭当天签到记录/余额采样补记就补记；仍补不上再手工核对平台账单',
        '到期：到期前用掉或转成长期额度',
        '作业：到「作业」页看运行日志，先修最近一次的错误',
        '通知：到「通知」页配置一个渠道（Webhook / 邮件 / 飞书任选）',
        '通知：到「通知」页配置一个渠道并发一条测试，送达情况才有样本',
        '六类均正常，暂时不用处理；过几天再看一次。',
      ];
      const en = {};
      for (const key of Object.keys(zh)) en[key] = t(zh[key]);
      return { en, advice: advice.map(line => t(line)), zh };
    """, FIXTURE)
    for key, value in out["en"].items():
        assert not CJK.search(value), f"{key} 在英文界面下仍是中文：{value}（原文：{out['zh'][key]}）"
    for line in out["advice"]:
        assert not CJK.search(line), f"建议动作在英文界面下仍是中文：{line}"
    assert out["en"]["credential"].startswith("29 accounts on file"), out["en"]["credential"]
    assert "needs handling 3" in out["en"]["credential"]
    assert "liveness unknown 2" in out["en"]["credentialUnknown"]
    assert out["en"]["checkin"].startswith("Today: 29 enabled accounts, checked in 0, not checked in 0"), \
        out["en"]["checkin"]
    assert "94.2%" in out["en"]["checkin"] and "2 failed" in out["en"]["checkin"]
    assert "pp vs the previous period" in out["en"]["checkin"]
    assert "(2 failed, 3 waiting to retry)" in out["en"]["checkinBreakdown"], out["en"]["checkinBreakdown"]
    assert out["en"]["ledger"].startswith("203 account-days audited over the last 7 days"), out["en"]["ledger"]
    assert "8 missing ledger" in out["en"]["ledger"]
    assert out["en"]["expiry"].startswith("3 entries expire in the next 7 days"), out["en"]["expiry"]
    assert out["en"]["jobs"].startswith("5 jobs"), out["en"]["jobs"]
    assert "no notification channel is configured" in out["en"]["notify"], out["en"]["notify"]
    assert out["advice"][0].startswith("Credentials: "), out["advice"][0]
    assert out["advice"][2].startswith("Check in: "), out["advice"][2]
