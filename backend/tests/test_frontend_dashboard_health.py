"""总览页「今日健康摘要」卡片（2026-12-28）：把四个已合入的只读接口收成总览页顶部四格。

页面在 frontend/dist/js/pages/dashboard.js（零构建原生 JS）。这里用 node + vm 真跑页面文件
（i18n 字典 / 词条表 / ui.js 的 fmtRel / fmtPct / fmtGroup / tag、图标与统计卡按真实加载顺序进去），
不连后端、不碰真实数据目录。六条用例对应任务书：

  ① 四格数据映射正确：凭据 / 签到 / 到期 / 作业各取对应接口的结论，接口参数也对（health sort=severity days=7、
     quality days=1、expiry-forecast days=1、jobs overview）；
  ② 需关注时整卡有醒目态（dh-alert）且原因写清是哪一件（后端 attention_reason，带天数 / 次数）；
  ③ 全部正常时给「今天没有需要处理的事」，且四格都不标红；
  ④ 未知值 / 无样本显示「未知」而不是 0：签到无样本不写 0%，到期没有数据不写「0 积分」，作业没有下次运行就写未知；
  ⑤ 四格点击分别跳到 health / checkins / expiry / jobs；
  ⑥ 未知 i18n code 走兜底（空串 + 模板），中英词条齐全（新词条与正则都在字典里）。

反向验证（⑦）：把「无样本 → 未知」改回「无样本 → 0%」，④ 必须随之变红。

数据目录 AICTRL_DATA_DIR=.testdata（本文件独占；本文件不起后端，只用 node 跑 JS）。
"""
import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")

# 加载顺序与 index.html 一致（api.js / app.js / charts.js 不加载：API、卡片显隐与图表在用例里自己桩掉）
PAGE_LOAD = "i18n-en.js,i18n.js,icons.js,ui.js,labels.js,pages/dashboard.js"

_LOADER = r"""const fs = require('fs');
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
  navigator: { language: 'zh-CN' },
  location: { reload() {}, href: 'http://127.0.0.1/', search: '', hash: '' },
  history: { replaceState() {} },
  Icon: () => '',
  document: {
    activeElement: null,
    querySelector: () => null, querySelectorAll: () => [],
    addEventListener() {}, removeEventListener() {},
    getElementById: () => null,
    createElement: () => stubEl(),
    body: stubEl(), documentElement: stubEl(),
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
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx), "FE_BODY": str(bodyf),
           "FE_LOAD": PAGE_LOAD}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8",
                         timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


# 固定的「现在」：fixture 里的 2026-12-28 10:00 +08:00。下次运行取 10:05，所以「今天 10:05」换台机器跑也成立
NOW = datetime.fromisoformat("2026-12-28T10:00:00+08:00")
NOW_MS = int(NOW.timestamp() * 1000)

# /api/health/accounts：4 个账号，2 个要人管（吊销 / 签到失败），原因句与后端 account_health 一致
HEALTH_ALERT = {
    "counts": {"total": 4, "needs_attention": 2},
    "accounts": [
        {"account_id": 41, "needs_attention": True,
         "attention_reason": "凭据已被服务端吊销（终态，不会自动重试），3 天无成功鉴权"},
        {"account_id": 43, "needs_attention": True,
         "attention_reason": "近 7 天 5 次签到里 2 次失败（成功率 60.0%）"},
    ],
}
HEALTH_CALM = {"counts": {"total": 4, "needs_attention": 0}, "accounts": []}
# /api/checkins/quality?days=1：今天 4 次可判定，3 次成功 → 75%
QUALITY_ALERT = {"summary": {"success_rate": 0.75, "failed": 2, "no_data": False}}
QUALITY_CALM = {"summary": {"success_rate": 1.0, "failed": 0, "no_data": False}}
QUALITY_NO_DATA = {"summary": {"success_rate": None, "failed": 0, "no_data": True}}
# /api/credits/expiry-forecast?days=1：2 笔到期，1,200 分，其中 1 笔金额未知，另有 1 个账号没有到期数据
EXPIRY_ALERT = {"total": {"count": 2, "points": 1200, "unknown_count": 1, "unknown_accounts": 1,
                          "partial": True}}
EXPIRY_CALM = {"total": {"count": 0, "points": 0, "unknown_count": 0, "unknown_accounts": 0,
                         "partial": False}}
EXPIRY_UNKNOWN = {"total": {"count": 0, "points": 0, "unknown_count": 0, "unknown_accounts": 2,
                            "partial": True}}
# /api/jobs/overview：5 个作业，1 个连续失败到阈值，1 个上次部分成功，最早的下次运行 10:05
JOBS_ALERT = {"summary": {"total": 5, "needs_attention": 1, "partial_count": 1},
              "jobs": [{"id": "cred_patrol", "next_run": "2026-12-28T10:30:00+08:00"},
                       {"id": "report", "next_run": "2026-12-28T10:05:00+08:00"},
                       {"id": "gw_probe", "next_run": None}]}
JOBS_CALM = {"summary": {"total": 5, "needs_attention": 0, "partial_count": 0},
             "jobs": [{"id": "report", "next_run": "2026-12-28T10:05:00+08:00"}]}
JOBS_NONE = {"summary": {"total": 2, "needs_attention": 0, "partial_count": 0}, "jobs": []}

# /api/dashboard：现有卡片要的字段照旧给；即将过期里第二条是占位 0 分（金额未知），不能显示成「0 积分」
DASH = {
    "accounts": {"total": 4, "active": 3, "trashed": 1},
    "today": {"success": 3, "already": 1, "failed": 1, "gained_points": 520, "ledger_points": 700},
    "expiring": {"count": 2, "points_7d": 100, "items": [
        {"account_id": 41, "alias": "主号", "points": 100, "expire_at": "2026-12-30", "days_left": 2,
         "level": "red", "estimated": False},
        {"account_id": 42, "alias": "副号", "points": 0, "expire_at": "2026-12-31", "days_left": 3,
         "level": "red", "estimated": False},
    ]},
    "trend": [{"date": "2026-12-2%d" % i, "success": i, "points": i * 10} for i in range(2, 9)],
    "tasks": {"total": 2, "enabled": 2, "last_run": "2026-12-28T09:30:00+08:00"},
}
TODOS = {"items": [], "count": 0, "issues": 0}

FIXTURE = {
    "dash": DASH, "todos": TODOS, "now": NOW_MS,
    "alert": {"health": HEALTH_ALERT, "quality": QUALITY_ALERT, "expiry": EXPIRY_ALERT, "jobs": JOBS_ALERT},
    "calm": {"health": HEALTH_CALM, "quality": QUALITY_CALM, "expiry": EXPIRY_CALM, "jobs": JOBS_CALM},
    "unknown": {"health": HEALTH_CALM, "quality": QUALITY_NO_DATA, "expiry": EXPIRY_UNKNOWN, "jobs": JOBS_NONE},
    "expiryItemsUnknown": {"total": {"count": 3, "points": 0, "unknown_count": 3, "unknown_accounts": 0,
                                     "partial": True}},
}

# 每个 body 共用的桩：四个接口按 __data 指针取数并记下参数；卡片显隐 / 排序 / 图表走默认
STUB = """
  globalThis.__calls = [];
  globalThis.__data = fixture.alert;
  Date.now = () => fixture.now;
  globalThis.API = {
    dashboard: async () => fixture.dash,
    todos: async () => fixture.todos,
    creditTrend: async () => null,
    healthAccounts: async (params) => { __calls.push(['health', params]); return __data.health; },
    checkinsQuality: async (params) => { __calls.push(['quality', params]); return __data.quality; },
    expiryForecast: async (days) => { __calls.push(['expiry', days]); return __data.expiry; },
    jobsOverview: async () => { __calls.push(['jobs']); return __data.jobs; },
  };
  globalThis.dashCardVisible = () => true;
  globalThis.dashCardOrder = () => ['stats', 'trend', 'balance', 'todo', 'expiring', 'tasks'];
  globalThis.renderChart = () => {};
  function collect(html) {
    const cells = html.split('<button type="button" class="dh-cell').slice(1).map(seg => {
      const part = seg.split('</button>')[0];
      const b = (/<b class="dh-v([^"]*)">([^<]*)<\\/b>/.exec(part) || []);
      return {
        key: (/data-key="([^"]+)"/.exec(part) || [])[1] || '',
        arg: (/data-arg="([^"]+)"/.exec(part) || [])[1] || '',
        cls: b[1] || '', value: b[2] || '',
        sub: (/<small class="dh-s">([^<]*)<\\/small>/.exec(part) || [])[1] || '',
        alert: /dh-alert-cell/.test(part),
      };
    });
    return {
      cells,
      hint: (/data-role="dh-hint">([^<]*)</.exec(html) || [])[1] || '',
      alertClass: /class="card dh wide dh-alert"/.test(html),
      alerts: (/data-role="dash-health" data-alerts="(\\d+)"/.exec(html) || [])[1] || '',
      calls: __calls,
      plain: html.replace(/<[^>]+>/g, ' '),
    };
  }
"""


# ================================================================ ① 四格数据映射 + 接口参数
@needs_node
def test_four_cells_map_to_their_apis(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const page = await pageDashboard();
      const seen = collect(page.html);
      return { ...seen, cards: typeof dashHealthCardHtml };
    """, FIXTURE)
    cells = out["cells"]
    assert [c["key"] for c in cells] == ["cred", "checkin", "expiry", "jobs"]
    assert cells[0]["value"] == "需关注 2"
    assert "凭据已被服务端吊销（终态，不会自动重试），3 天无成功鉴权" in cells[0]["sub"]
    assert cells[1]["value"] == "75%"
    assert cells[1]["sub"] == "失败 2 次"
    assert cells[2]["value"] == "1,200 积分"
    assert cells[2]["sub"] == "2 笔（1 笔金额未知）"
    assert cells[3]["value"] == "需关注 1"
    assert "下次运行 今天 10:05" in cells[3]["sub"]           # 时间走 fmtRel，不写 ISO 串
    assert "部分成功 1 个（不算失败）" in cells[3]["sub"]        # partial 单独说，不并进失败
    assert out["calls"] == [["health", {"sort": "severity", "days": 7}],
                            ["quality", {"days": 1}],
                            ["expiry", 1],
                            ["jobs"]]
    assert out["cards"] == "function"


# ================================================================ ② 需关注 → 整卡醒目 + 原因
@needs_node
def test_attention_state_is_obvious_with_reason(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const page = await pageDashboard();
      const seen = collect(page.html);
      return { ...seen, cred: seen.cells[0], html: page.html };
    """, FIXTURE)
    assert out["alertClass"] is True                       # 整卡有醒目态
    assert out["alerts"] == "4"
    assert all(c["alert"] for c in out["cells"])           # 四格都要人管：凭据 / 签到失败 / 到期 / 作业
    assert "danger" in out["cred"]["cls"]                  # 主值是红的
    assert "凭据已被服务端吊销" in out["cred"]["sub"] and "3 天无成功鉴权" in out["cred"]["sub"]
    assert out["hint"] == "发现 4 处需要关注"


# ================================================================ ③ 全部正常 → 无需处理
@needs_node
def test_calm_state_says_nothing_to_do(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      __data = fixture.calm;
      const page = await pageDashboard();
      const seen = collect(page.html);
      return { ...seen, html: page.html };
    """, FIXTURE)
    assert out["hint"] == "今天没有需要处理的事"
    assert out["alertClass"] is False
    assert out["alerts"] == "0"
    assert [c["value"] for c in out["cells"]] == ["正常", "100%", "没有到期", "正常"]
    assert not any(c["alert"] for c in out["cells"])
    assert "danger" not in "".join(c["cls"] for c in out["cells"])


# ================================================================ ④ 未知不写 0
@needs_node
def test_unknown_values_are_not_zero(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      __data = fixture.unknown;
      const page = await pageDashboard();
      const seen = collect(page.html);
      const model = dashHealthModel({ health: fixture.unknown.health, quality: fixture.unknown.quality,
        expiry: fixture.expiryItemsUnknown, jobs: fixture.unknown.jobs, errors: {} }, fixture.now);
      return { ...seen, html: page.html, allUnknown: model.cells[2],
               allUnknownHtml: dashHealthCardHtml(model) };
    """, FIXTURE)
    ck, exp = out["cells"][1], out["cells"][2]
    assert ck["value"] == "未知"                              # 无样本：未知，不是 0%
    assert ck["sub"] == "今日没有可判定的签到"
    assert "unknown" in ck["cls"].strip()
    assert exp["value"] == "未知"                             # 整账号没有到期数据，不写 0 笔 / 0 积分
    assert exp["sub"] == "2 个账号没有到期数据"
    # 到期全未知但有条目：说「金额未知」，绝不能拼出「0 积分」
    assert out["allUnknown"]["value"] == "金额未知"
    assert "3 笔（3 笔金额未知）" == out["allUnknown"]["sub"]
    assert "0 积分" not in out["allUnknownHtml"]
    # 整个总览页不出现 0% / 0 积分（即将过期里那条占位 0 分也改成「未知」）
    assert not re.search(r"(?<![\d.])0%", out["html"]), out["html"]
    assert "0 积分" not in out["html"]
    assert len(re.findall(r'<span class="pts(?: danger)?">未知</span>', out["html"])) == 1
    assert out["hint"] == "有 2 项读不到（未知），其余正常"
    assert out["cells"][3]["sub"] == "下次运行未知"            # 作业没有 next_run 就是未知


# ================================================================ ⑤ 四格可点，跳对页面
@needs_node
def test_cells_link_to_the_right_pages(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const page = await pageDashboard();
      const seen = collect(page.html);
      return { ...seen, acts: (page.html.match(/data-act="go" data-arg="[^"]+"/g) || []).slice(0, 4) };
    """, FIXTURE)
    assert [c["arg"] for c in out["cells"]] == ["health", "checkins", "expiry", "jobs"]
    assert out["acts"] == ['data-act="go" data-arg="health"', 'data-act="go" data-arg="checkins"',
                           'data-act="go" data-arg="expiry"', 'data-act="go" data-arg="jobs"']


# ================================================================ ⑥ 未知 code 兜底 + 中英词条
@needs_node
def test_unknown_codes_fall_back_and_bilingual(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const { t } = window.AIC_I18N_CORE;
      return {
        missing: window.I18N.text('dh_no_such_code_at_all'),
        fallback: dhText('dh_no_such_code_at_all', '兜底 {n}', { n: 3 }),
        en: {
          title: t('今日健康摘要'),
          calm: t('今天没有需要处理的事'),
          cred: t('需关注 2'),
          points: t('1,200 积分'),
          failed: t('失败 2 次'),
          alertHint: t('发现 4 处需要关注'),
          partial: t('2 笔（1 笔金额未知）'),
          noNext: t('下次运行未知'),
          nextRun: t('下次运行 今天 10:05'),
          expiredSub: t('3 天无成功鉴权'),
          revoked: t('凭据已被服务端吊销（终态，不会自动重试），3 天无成功鉴权'),
          noFail: t('今日没有失败'),
          noData: t('今日没有可判定的签到'),
          noExpiry: t('24 小时内没有到期'),
        },
      };
    """, FIXTURE)
    assert out["missing"] == ""                                # 没登记的 code 给空串
    assert out["fallback"] == "兜底 3"                          # 页面靠模板兜底，不会漏字
    en = out["en"]
    assert en["title"] == "Today's health summary"
    assert en["calm"] == "Nothing needs attention today"
    assert en["cred"] == "2 need attention"
    assert en["points"] == "1,200 points"
    assert en["failed"] == "2 failure(s)"
    assert en["alertHint"] == "4 thing(s) need attention"
    assert en["partial"] == "2 entries (1 with an unknown amount)"
    assert en["noNext"] == "Next run unknown"
    assert en["nextRun"] == "Next run Today 10:05"          # 时间短语本身也要翻，别留「今天 10:05」
    assert en["expiredSub"] == "No successful auth for 3 days"
    assert en["revoked"] == ("The credential was revoked by the server (terminal, no automatic retry); "
                             "No successful auth for 3 days")
    assert en["noFail"] == "No failures today"
    assert en["noData"] == "No decidable check-ins today"
    assert en["noExpiry"] == "Nothing expires within 24 hours"
