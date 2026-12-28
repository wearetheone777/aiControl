"""30 天趋势区（2026-12-28）：三条线（余额 / 签到成功率 / 到期积分）在积分中心怎么画。

页面在 frontend/dist/js/trends.js（卡片 / 图例 / 明细表）与 frontend/dist/js/charts.js（Charts.trend）。
这里用 node + vm 真跑这些文件（i18n 字典 / 词条表 / ui.js 的 fmtGroup / emptyBlock 按真实加载顺序进去），
不连后端、不碰真实数据目录（AICTRL_DATA_DIR=.testdata，只用 node 跑 JS）。

用例对应任务书：
  ② 未知日不画成 0：未知日期没有点、也不在折线上；真 0%（有样本但全失败）照实画 0；
  ⑤ 三指标切换渲染正确：余额 / 成功率 / 到期各自的单位、分组选项（按账号 / 按平台）、窗口按钮；
  ⑥ SVG 里未知段断开：路径按连续已知段拆成多条子路径（data-runs 与 d 里的 M 数一致），
     未知列只有悬停热区、没有折线与圆点；
  ⑦ 顺手修的 bug：总览「近 7 日签到趋势」「近 14 日余额」两卡片把没数据的日子画成 0 —— 现在按
     records / known 断开（renderChart 支持 null 点）。

反向验证：把「未知 → null」改回 0（charts.js 的 known 判断或 renderChart 的 isKnown），② / ⑥ 必须变红。
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")

# 加载顺序与 index.html 一致（api.js / app.js 不加载：用例里不点按钮）
PAGE_LOAD = "i18n-en.js,i18n.js,icons.js,ui.js,labels.js,charts.js,trends.js"

_LOADER = r"""const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
function stubEl() {
  return { innerHTML: '', textContent: '', value: '', dataset: {}, hidden: false, disabled: false,
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } }, style: {},
    appendChild() {}, remove() {}, addEventListener() {}, focus() {}, blur() {}, click() {},
    setAttribute() {}, getAttribute() { return null; }, hasAttribute() { return false; },
    querySelector() { return stubEl(); }, querySelectorAll() { return []; }, closest() { return null; } };
}
const ctx = {
  console, URL, URLSearchParams, Date, JSON, Math, Number, String, Object, Array, Promise, Error, RegExp,
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {}, href: 'http://127.0.0.1/', search: '', hash: '' },
  history: { replaceState() {} },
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


DATES = ["2026-12-26", "2026-12-27", "2026-12-28"]


def point(date, value, known=True, **extra):
    return {"date": date, "value": value, "known": known, "observed": known, "partial": False, **extra}


def payload(metric, points, series=None, unit=None, **extra):
    unit = unit or ({"kind": "ratio", "suffix": "%", "decimals": 1} if metric == "checkin_rate"
                    else {"kind": "points", "suffix": "", "decimals": 0})
    series = series or [{"key": "", "label": "全部账号", "platform": "", "points": points,
                         "known_days": sum(1 for p in points if p["known"]),
                         "unknown_days": sum(1 for p in points if not p["known"]), "no_data": False,
                         "current": next((p["value"] for p in reversed(points) if p["known"]), None),
                         "first": next((p["value"] for p in points if p["known"]), None), "change": None}]
    body = {"generated_at": "2026-12-28T10:00:00", "today": DATES[-1], "days": 3, "days_requested": 3,
            "days_clamped": False, "max_days": 90, "windows": [7, 14, 30], "metric": metric,
            "group_by": extra.pop("group_by", ""),
            "window": {"from": DATES[0], "to": DATES[-1], "days": 3}, "unit": unit,
            "coverage": {"days": 3, "known_days": sum(1 for p in points if p["known"]),
                         "unknown_days": sum(1 for p in points if not p["known"])},
            "series": series, "empty": all(not p["known"] for p in points), "excluded": {}, "notes": []}
    body.update(extra)
    return body


BALANCE = payload("balance", [
    point(DATES[0], None, False),
    point(DATES[1], 1200, True, accounts_known=1, accounts_total=1),
    point(DATES[2], 1360, True, accounts_known=1, accounts_total=1),
])
RATE = payload("checkin_rate", [
    point(DATES[0], None, False, samples=0, signed=0, failed=0),
    point(DATES[1], 96.2, True, samples=26, signed=25, failed=1),
    point(DATES[2], 0.0, True, samples=3, signed=0, failed=3),        # 真 0%：照实画 0
])
EXPIRY = payload("expiry", [
    point(DATES[0], None, False, count=0, unknown_count=0),
    point(DATES[1], 0, True, count=0, unknown_count=0),
    point(DATES[2], 100, True, count=3, unknown_count=1, partial=True),
])


# ---------------------------------------------------------------- ⑥ 未知段断开
def test_unknown_segment_breaks_the_path(tmp_path):
    out = run_node(tmp_path, r"""
const data = fixture.balance;
const html = Charts.trend([{ key: 'all', label: '全部账号', points: data.series[0].points }],
  { tips: i => TrendsUI.seriesTip(data, i) });
const d = (html.match(/class="tr-line"[^>]*d="([^"]*)"/) || [])[1] || '';
const runsInPath = (d.match(/M[\d.]/g) || []).length;
const runsAttr = Number((html.match(/data-runs="(\d+)"/) || [])[1] || 0);
const dots = [...html.matchAll(/class="tr-dot"[^>]*data-date="([^"]*)"/g)].map(m => m[1]);
const hits = [...html.matchAll(/class="tr-hit"[^>]*data-date="([^"]*)"[^>]*data-tip="([^"]*)"/g)]
  .map(m => ({ date: m[1], tip: m[2] }));
return { d, runsInPath, runsAttr, dots, hits, html };
""", {"balance": BALANCE})
    # 只有 12-27、12-28 两天有数据：一条子路径（两天相连），而不是从 0 拉上来的线
    assert out["runsAttr"] == 1
    assert out["runsInPath"] == 1
    # 两天的点连成一段（两个点，一条子路径），不是从 0 拉上来的三段
    assert out["d"].count("M") == 1 and out["d"].count("L") == 1
    assert out["dots"] == [DATES[1], DATES[2]]                 # 未知日没有圆点
    assert DATES[0] not in out["dots"]
    tips = {h["date"]: h["tip"] for h in out["hits"]}
    assert len(tips) == 3                                       # 未知日仍可悬停（看提示，不是看点）
    assert "未知" in tips[DATES[0]]
    assert "1,360" in tips[DATES[2]] or "1360" in tips[DATES[2]]


def test_two_gaps_produce_two_separate_subpaths(tmp_path):
    """中间断一天：路径必须拆成两段（各段自己的 M），不能跨过未知日连成一条。"""
    out = run_node(tmp_path, r"""
const pts = [
  { date: '2026-12-24', value: 10, known: true },
  { date: '2026-12-25', value: null, known: false },
  { date: '2026-12-26', value: 30, known: true },
];
const data = fixture.balance;
const html = Charts.trend([{ key: 'all', label: '全部账号', points: pts }], {});
const d = (html.match(/class="tr-line"[^>]*d="([^"]*)"/) || [])[1] || '';
return { d, runs: (d.match(/M[\d.]/g) || []).length, dots: [...html.matchAll(/class="tr-dot"/g)].length };
""", {"balance": BALANCE})
    assert out["runs"] == 2
    assert out["dots"] == 2


def test_all_unknown_draws_nothing(tmp_path):
    out = run_node(tmp_path, r"""
const pts = [{ date: '2026-12-27', value: null, known: false }, { date: '2026-12-28', value: null, known: false }];
return { html: Charts.trend([{ key: 'all', label: '全部账号', points: pts }], {}) };
""", {})
    assert out["html"] == ""                                      # 全是未知：不画 0 线，交给页面写「未知」


# ---------------------------------------------------------------- ② 未知不是 0
def test_unknown_is_not_drawn_as_zero_but_a_real_zero_is(tmp_path):
    out = run_node(tmp_path, r"""
const data = fixture.rate;
const html = Charts.trend([{ key: '', label: '全部账号', points: data.series[0].points }],
  { tips: i => TrendsUI.seriesTip(data, i), floorZero: true });
const dots = [...html.matchAll(/class="tr-dot"[^>]*data-date="([^"]*)"[^>]*data-value="([^"]*)"/g)]
  .map(m => ({ date: m[1], value: m[2] }));
const tips = [...html.matchAll(/class="tr-hit"[^>]*data-date="([^"]*)"[^>]*data-tip="([^"]*)"/g)]
  .map(m => ({ date: m[1], tip: m[2] }));
return { dots, tips };
""", {"rate": RATE})
    values = {d["date"]: d["value"] for d in out["dots"]}
    assert DATES[0] not in values                                 # 分母 0 的那天没有点（不是 0%）
    assert values[DATES[2]] == "0"                                # 真 0% 照实画在 0 上
    tips = {t["date"]: t["tip"] for t in out["tips"]}
    assert "未知" in tips[DATES[0]] and "成功率" in tips[DATES[0]]
    assert "96.2%" in tips[DATES[1]]


# ---------------------------------------------------------------- ⑤ 三指标切换
def test_each_metric_renders_its_own_unit_and_grouping(tmp_path):
    out = run_node(tmp_path, r"""
const map = { balance: fixture.balance, checkin_rate: fixture.rate, expiry: fixture.expiry };
const result = {};
for (const [metric, data] of Object.entries(map)) {
  const html = TrendsUI.cardHtml(data, { metric, days: 14, group: '' }, '');
  const tips = data.series[0].points.map((_, i) => TrendsUI.seriesTip(data, i));
  result[metric] = { html, tips };
}
return result;
""", {"balance": BALANCE, "rate": RATE, "expiry": EXPIRY})

    balance = out["balance"]
    assert 'data-metric="balance"' in balance["html"]
    assert 'data-tr-chart' in balance["html"]                     # 有图
    assert '积分余额' in balance["html"]
    assert 'data-act="trends-group" data-arg="account"' in balance["html"]   # 余额可按账号
    assert '积分' in balance["tips"][2]

    rate = out["checkin_rate"]
    assert 'data-metric="checkin_rate"' in rate["html"]
    assert 'data-act="trends-group" data-arg="platform"' in rate["html"]   # 成功率可按平台
    assert '按平台' in rate["html"]
    assert '%' in rate["tips"][1]

    expiry = out["expiry"]
    assert 'data-metric="expiry"' in expiry["html"]
    assert 'data-act="trends-group" data-arg="account"' in expiry["html"]
    assert '到期' in expiry["tips"][2]
    assert '1 笔金额未知' in expiry["tips"][2] or '金额未知' in expiry["tips"][2]

    # 三张卡都带窗口按钮，当前窗口（14）高亮
    for metric in ("balance", "checkin_rate", "expiry"):
        html = out[metric]["html"]
        for d in (7, 14, 30):
            assert f'data-act="trends-days" data-arg="{d}"' in html
        assert 'data-act="trends-days" data-arg="14" aria-pressed="true"' in html


# ---------------------------------------------------------------- ⑦ 顺手修的 bug
def test_dashboard_cards_break_on_days_without_data(tmp_path):
    """总览两卡片（近 7 日签到趋势 / 近 14 日余额）不再把「那天没数据」画成 0。"""
    dash = (DIST / "js" / "pages" / "dashboard.js").read_text("utf-8")
    assert "value: x.records ? x.success : null" in dash             # 没记录 → null（未知），不是 0 次成功
    assert "p.known === false ? null : p.balance" in dash            # 没快照 → null，不是余额 0

    out = run_node(tmp_path, r"""
function stub() { return { addEventListener() {}, setAttribute() {}, innerHTML: '', style: {} }; }
const root = { clientWidth: 600, innerHTML: '', querySelector: () => stub(), querySelectorAll: () => [] };
const pts = [
  { label: '12-26', value: null, known: false },
  { label: '12-27', value: 5, known: true },
];
renderChart(root, pts, {});
const svg = root.innerHTML;
const d = (svg.match(/<path d="([^"]*)" data-runs/) || [])[1] || '';
return { html: svg, runs: Number((svg.match(/data-runs="(\d+)"/) || [])[1] || 0),
  zeros: (svg.match(/cy="[^0-9]*?0"/g) || []).length, d };
""", {})
    assert out["runs"] == 1                                       # 只有一天有数据：只画那一段
    assert "data-runs" in out["html"]


def test_render_chart_all_unknown_says_unknown_not_zero(tmp_path):
    out = run_node(tmp_path, r"""
function stub() { return { addEventListener() {}, setAttribute() {}, innerHTML: '', style: {} }; }
const root = { clientWidth: 600, innerHTML: '', querySelector: () => stub(), querySelectorAll: () => [] };
renderChart(root, [{ label: '12-27', value: null, known: false }, { label: '12-28', value: null, known: false }], {});
return { html: root.innerHTML };
""", {})
    assert "未知" in out["html"]
    assert "<svg" not in out["html"]                               # 不画 0 线


# ---------------------------------------------------------------- ⑧ 标题跟着窗口走、末值标签不越界（2026-12-29）
_PAYLOAD_JS = r"""
const mk = (values, metric) => {
  const pts = values.map((value, i) => ({
    date: '2026-12-' + String(23 + i).padStart(2, '0'), value, known: value !== null,
    observed: value !== null, partial: false, samples: 26, signed: 25, failed: 1,
  }));
  const known = (list) => list.filter(p => p.known);
  return {
    generated_at: '2026-12-29T10:00:00', today: '2026-12-29', days: values.length,
    metric, group_by: '', unit: metric === 'checkin_rate'
      ? { kind: 'ratio', suffix: '%', decimals: 1 } : { kind: 'points', suffix: '', decimals: 0 },
    window: { from: pts[0].date, to: pts[pts.length - 1].date, days: pts.length },
    coverage: { days: pts.length, known_days: known(pts).length, unknown_days: pts.length - known(pts).length },
    series: [{ key: '', label: '全部账号', platform: '', points: pts, known_days: known(pts).length,
      unknown_days: pts.length - known(pts).length, no_data: false,
      current: known(pts).length ? known(pts)[known(pts).length - 1].value : null,
      first: known(pts).length ? known(pts)[0].value : null, change: null }],
    empty: !known(pts).length, excluded: {}, notes: [],
  };
};
"""


def test_card_title_follows_the_selected_window(tmp_path):
    """卡片标题不能写死「30 天趋势」：选了 7 天窗口，标题就得说 7 天。"""
    out = run_node(tmp_path, _PAYLOAD_JS + r"""
      const data = mk([1000, 1200, 1360], 'balance');
      const title = days => {
        const html = TrendsUI.cardHtml(data, { metric: 'balance', days, group: '' }, null);
        const m = html.match(/<span class="card-title">([^<]*)<\/span>/);
        return m ? m[1] : '';
      };
      const { t } = window.AIC_I18N_CORE;
      return { d7: title(7), d14: title(14), d30: title(30),
               en7: t('7 天趋势'), en14: t('14 天趋势'), en30: t('30 天趋势') };
    """, {})
    assert out["d7"] == "7 天趋势", out["d7"]
    assert out["d14"] == "14 天趋势", out["d14"]
    assert out["d30"] == "30 天趋势", out["d30"]
    assert out["en7"] == "7-day trends" and out["en14"] == "14-day trends" and out["en30"] == "30-day trends"


def test_last_value_label_stays_inside_the_chart(tmp_path):
    """末值标签（右上「80,758 积分」）原来固定居中锚点，末点贴在右边界时被卡片裁掉。

    锚点贴边就改成 end（右边缘对齐末点，永远不会超出 viewBox 右边），数值本身不能丢。
    反向验证：把 text-anchor 改回 middle → 本用例必红。
    """
    out = run_node(tmp_path, _PAYLOAD_JS + r"""
      const data = mk([28750, 59180, 90300, 78100, 69300, 73600, 80758], 'balance');
      const html = TrendsUI.bodyHtml(data, { metric: 'balance', days: 7, group: '' }, null);
      const m = html.match(/<text class="tr-ax tr-val"[^>]*>[^<]*<\/text>/);
      const tag = m ? m[0] : '';
      return { tag, x: Number((tag.match(/x="([\d.]+)"/) || [])[1]),
               anchor: (tag.match(/text-anchor="([a-z]+)"/) || [])[1] || '',
               text: tag.replace(/<[^>]+>/g, '') };
    """, {})
    assert out["text"].replace(" ", "") == "80,758积分", out["text"]      # 数值不能被裁掉或省掉
    # tr-chart 的 viewBox 是 640 宽、右边距 16：锚点靠右时必须是 end，右边缘才等于 x（≤ 624 < 640）
    assert out["anchor"] == "end", f"末值标签锚点还是 {out['anchor']}：{out['tag']}"
    assert out["x"] <= 640 - 16, out["tag"]
