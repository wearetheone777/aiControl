"""签到质量区（2026-12-28）：「每日签到」页把已合入的 GET /api/checkins/quality 接成界面区块。

页面在 frontend/dist/js/pages/checkins.js（零构建原生 JS）。这里用 node + vm 真跑页面文件
（i18n 字典 / 词条表 / ui.js 的 fmtRel / fmtDT / fmtPct / fmtGroup / fmtDate / tag，以及 labels.js
按真实加载顺序进去），不连后端、不碰真实数据目录（AICTRL_DATA_DIR=.testdata，只用 node 跑 JS）。

七条用例对应任务书：
  ① 各平台行渲染完整（六列：平台 / 成功率（样本）/ 失败分布 / 平均耗时 / P95 / 重试 / 与上期）+ 合计行；
  ② 样本为 0 的平台写「未知」并注明无数据，绝不出现 0%（真 0% 仍然照实显示 0%）；
  ③ 窗口切换 7 / 14 / 30 三档：参数正确、按钮状态跟着切、只重画 #ckq-body 不整页 render；
  ④ 上周期没有样本 → 「未知（无上期数据）」，不写成「持平 0」；
  ⑤ 悬停有失败分布明细（title），点开有明细行（每类次数与占比 + 未知结果码 / 无活动口径）；
  ⑥ 未知 i18n code / 未来新增的失败分类 / 缺平台名一律走兜底，不把 code 丢给用户，中英词条齐全；
  ⑦ 顺手修的 bug：签到页新加的「今日成功率」与质量区同一套分母（成功 + 已签 + 未成功），
     无活动与未签到不进分母，分母为 0 写「未知」——修前页面只有「成功 / 覆盖账号」，读者心算会低一截。

反向验证：把「样本 0 → 未知」改回「样本 0 → 0%」，② 必须随之变红。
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

# 加载顺序与 index.html 一致（api.js 不加载：页面只在调用时才用 API，用例里自己桩掉）
PAGE_LOAD = "i18n-en.js,i18n.js,icons.js,ui.js,labels.js,pages/checkins.js"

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


# 固定的「现在」：fixture 里 generated_at 的那一刻（2026-12-28 10:00 +08:00）。
# 相对时间断言（「3 分钟前」）换台机器跑也成立，不吃当天日期。
NOW = datetime.fromisoformat("2026-12-28T10:00:00+08:00")
NOW_MS = int(NOW.timestamp() * 1000)


def platform(key, name, *, accounts=2, records=0, signed=0, already=0, failed=0, kinds=None,
             average=None, p95=None, samples=0, missing=0, retried=0, retry_ratio=None,
             max_attempts=1, prev_rate=None, prev_records=0, unknown_result=0, no_activity=0):
    """一条 /api/checkins/quality 的平台行（字段名与 services/checkin_quality._Bucket.payload 一致）。"""
    kinds = kinds or {}
    attempt_records = signed + failed
    rate = round(signed / attempt_records, 4) if attempt_records else None
    return {
        "platform": key, "platform_name": name, "accounts": accounts,
        "records": records, "attempts": records, "attempt_records": attempt_records,
        "success": signed - already, "already": already, "signed": signed, "failed": failed,
        "failure_kinds": {k: kinds.get(k, 0) for k in ("temporary", "terminal", "relogin", "unknown")},
        "failure_total": sum(kinds.values()), "no_activity": no_activity, "unknown_result": unknown_result,
        "success_rate": rate, "no_data": attempt_records == 0, "duration": {
            "avg_ms": average, "p95_ms": p95, "samples": samples, "missing": missing,
            "available": average is not None, "note": ""},
        "retried": {"records": retried, "ratio": retry_ratio, "no_data": records == 0,
                    "max_attempts": max_attempts},
        "previous_success_rate": prev_rate,
        "previous": {"success_rate": prev_rate, "attempt_records": prev_records},
        "success_rate_delta": (round(rate - prev_rate, 4) if rate is not None and prev_rate is not None else None),
    }


WORKBUDDY = platform(
    "workbuddy", "WorkBuddy", accounts=3, records=26, signed=24, already=6, failed=2,
    kinds={"temporary": 1, "terminal": 1}, average=1500.0, p95=3000.0, samples=26,
    retried=3, retry_ratio=0.1154, max_attempts=3, prev_rate=0.8718, prev_records=26)
TRAE = platform(
    "trae", "Trae CN", accounts=4, records=14, signed=7, already=2, failed=3,
    kinds={"relogin": 2, "unknown": 1}, average=820.0, p95=900.0, samples=12, missing=2,
    retried=4, retry_ratio=0.2857, max_attempts=2, prev_rate=0.8, prev_records=10,
    unknown_result=1, no_activity=4)
LOOMY = platform("loomy", "Loomy", accounts=2)          # 一条记录都没有 → no_data
QODER = platform("qoder", "Qoder", accounts=1, records=4, signed=4, average=450.0, p95=600.0,
                 samples=4, retried=0, retry_ratio=0)    # 本期全成功，上期没有样本

SUMMARY = {
    "records": 46, "attempts": 46, "attempt_records": 42, "success": 27, "already": 8, "signed": 35,
    "failed": 7, "failure_kinds": {"temporary": 1, "terminal": 1, "relogin": 2, "unknown": 3},
    "failure_total": 7, "no_activity": 4, "unknown_result": 1, "success_rate": 0.8333, "no_data": False,
    "duration": {"avg_ms": 1200.0, "p95_ms": 3000.0, "samples": 44, "missing": 2, "available": True,
                 "note": ""},
    "retried": {"records": 7, "ratio": 0.1522, "no_data": False, "max_attempts": 3},
    "previous_success_rate": 0.8, "previous": {"success_rate": 0.8, "attempt_records": 40},
    "success_rate_delta": 0.0333,
}

QUALITY = {
    "generated_at": "2026-12-28T10:00:00+08:00",
    "today": "2026-12-28", "days": 7, "days_requested": 7, "days_clamped": False, "max_days": 30,
    "group_by": "platform", "platform_filter": "",
    "window": {"days": 7, "from": "2026-12-22", "to": "2026-12-28"},
    "comparison": {"window": {"days": 7, "from": "2026-12-15", "to": "2026-12-21"},
                   "current_success_rate": 0.8333, "previous_success_rate": 0.8, "delta": 0.0333},
    "summary": SUMMARY,
    "platforms": [WORKBUDDY, TRAE, LOOMY, QODER],
    "no_data_platforms": ["loomy"],
    "excluded": {"orphan_records": 0, "stale_today": 0, "platform_filter": 0},
    "notes": [],
}

FIXTURE = {"quality": QUALITY, "now": NOW_MS}

# 所有 body 共用的入口：把报表塞进页面模块的状态里，再渲染（等价于 ckqMount 取完数那一刻）
PRIME = """
  globalThis.__calls = [];
  globalThis.__renders = [];
  globalThis.render = (page) => { __renders.push(page); return null; };
  globalThis.API = { checkinsQuality: async (params) => {
    __calls.push(params);
    return Object.assign({}, fixture.quality, { days: params.days, days_requested: params.days });
  }};
  function prime(quality, days) {
    _ckqData = quality === undefined ? fixture.quality : quality;
    _ckqError = '';
    _ckqDays = days || 7;
    _ckqOpen = '';
    return ckqBodyHtml(fixture.now);
  }
  const strip = html => html.replace(/<[^>]*>/g, ' ').replace(/\\s+/g, ' ').trim();
"""

ROW_RE = re.compile(r'data-role="ckq-row" data-platform="([^"]*)"')


def row_html(html, key):
    """取某个平台那一行（含它自己展开的明细行，如果有）：按 data-platform 切段。"""
    parts = html.split('data-role="ckq-row" data-platform="%s"' % key)
    assert len(parts) == 2, (key, html[:400])
    return parts[1].split('data-role="ckq-row"')[0].split('data-role="ckq-total"')[0]


# ================================================================ ① 六列 + 合计行
@needs_node
def test_rows_render_all_columns(tmp_path):
    out = run_node(tmp_path, PRIME + r"""
      const html = prime();
      const rows = html.split('data-role="ckq-row"').slice(1);
      return {
        heads: [...html.matchAll(/<th>([^<]*)<\/th>/g)].map(m => m[1]),
        order: [...html.matchAll(/data-role="ckq-row" data-platform="([^"]*)"/g)].map(m => m[1]),
        tds: rows.map(seg => (seg.split('</tr>')[0].match(/<td/g) || []).length),
        wbRaw: html.split('data-platform="workbuddy"')[1].split('data-role="ckq-row"')[0],
        wb: strip(html.split('data-platform="workbuddy"')[1].split('data-role="ckq-row"')[0]),
        total: strip(html.split('data-role="ckq-total"')[1]),
        chips: [...html.matchAll(/data-ckq-act="days" data-arg="(\d+)" aria-pressed="true"/g)].map(m => m[1]),
        range: html.split('class="ckq-range">')[1].split('</span>')[0],
        pageFn: typeof pageCheckins,
        mountFn: typeof ckqMount,
      };
    """, FIXTURE)
    assert out["heads"] == ["平台", "成功率（样本）", "失败分布", "平均耗时 / P95", "重试占比", "与上周期"]
    assert out["pageFn"] == "function" and out["mountFn"] == "function"
    assert out["order"] == ["workbuddy", "trae", "loomy", "qoder"]
    assert out["tds"] == [6, 6, 6, 6], out["tds"]
    wb = out["wb"]
    assert "WorkBuddy" in wb and "3 个账号" in wb              # 平台名 + 账号数
    assert "92.3%" in wb and "24/26 次成功" in wb               # 成功率带样本数
    assert "临时 1" in wb and "终态 1" in wb                     # 失败分布文字
    assert "ckq-seg-temporary" in out["wbRaw"] and "ckq-seg-terminal" in out["wbRaw"]   # 失败分布小堆叠
    assert "1.5 秒" in wb and "P95 3 秒" in wb                  # 平均耗时与 P95
    assert "11.5%" in wb and "3/26 条重试过" in wb and "最多 3 次" in wb   # 重试占比
    assert "较上期 +5.1 个百分点" in wb                          # 与上周期差值
    assert "合计" in out["total"] and "共 46 条记录" in out["total"]
    assert "83.3%" in out["total"] and "35/42 次成功" in out["total"]
    assert "较上期 +3.3 个百分点" in out["total"]
    assert out["chips"] == ["7"]                              # 默认 7 天
    assert out["range"] == "2026-12-22 – 2026-12-28"            # 窗口按日历日给范围（不是相对时间）


# ================================================================ ② 样本 0 = 未知（不是 0%）
@needs_node
def test_no_data_platform_is_unknown_never_zero(tmp_path):
    out = run_node(tmp_path, PRIME + r"""
      const html = prime();
      const loomy = strip(html.split('data-platform="loomy"')[1].split('data-role="ckq-row"')[0]);
      // 后端万一同时给 attempt_records=0 与 success_rate=0，也不能当 0% 显示
      const bogus = strip(ckqBodyHtml(fixture.now).split('data-platform="loomy"')[1]);
      const forced = strip((() => {
        const data = JSON.parse(JSON.stringify(fixture.quality));
        data.platforms[2].success_rate = 0; data.platforms[2].no_data = true;
        return prime(data);
      })().split('data-platform="loomy"')[1].split('data-role="ckq-row"')[0]);
      // 真 0%（有样本、全都失败）必须照实写 0%，不能为了「不写 0%」把真值藏起来
      const realZero = strip((() => {
        const data = JSON.parse(JSON.stringify(fixture.quality));
        data.platforms[3] = Object.assign({}, data.platforms[3], { signed: 0, already: 0, success: 0,
          failed: 4, attempt_records: 4, success_rate: 0, no_data: false });
        return prime(data);
      })().split('data-platform="qoder"')[1].split('data-role="ckq-row"')[0]);
      return { loomy, bogus: bogus.slice(0, 0), forced, realZero,
               known: /data-role="ckq-rate" data-known="0"/.test(html.split('data-platform="loomy"')[1]) };
    """, FIXTURE)
    loomy = out["loomy"]
    assert out["known"] is True                      # 明确标成「未知」
    assert "未知" in loomy and "无数据" in loomy
    assert "无耗时样本" in loomy and "无签到记录" in loomy
    assert "未知（本期无样本）" in loomy
    assert not re.search(r"(?<![\d.])0%", loomy), loomy     # 没有样本绝不能写 0%
    assert "未知" in out["forced"]
    assert not re.search(r"(?<![\d.])0%", out["forced"])
    assert "0%" in out["realZero"], out["realZero"]        # 真 0% 照实显示


# ================================================================ ③ 窗口 7 / 14 / 30
@needs_node
def test_window_switch_three_values(tmp_path):
    out = run_node(tmp_path, PRIME + r"""
      globalThis.__host = { innerHTML: '' };
      document.getElementById = (id) => (id === 'ckq-body' ? __host : null);
      const first = await ckqMount();
      const pressed0 = [...first.matchAll(/data-arg="(\d+)" aria-pressed="true"/g)].map(m => m[1]);
      const d14 = await ckqSetDays(14);
      const hostAt14 = __host.innerHTML;
      const d30 = await ckqSetDays(30);
      const hostAt30 = __host.innerHTML;
      const again = await ckqSetDays(30);          // 同一个窗口再点一次：不重复请求
      const bogus = await ckqSetDays(45);          // 不认识的窗口回到 7 天（已缓存）
      const pressed = (html) => [...html.matchAll(/data-ckq-act="days" data-arg="(\d+)" aria-pressed="true"/g)]
        .map(m => m[1]);
      return {
        calls: __calls.map(c => c.days),
        pressed0, p14: pressed(d14), p30: pressed(d30), pAgain: pressed(again), pBogus: pressed(bogus),
        keys: [...d14.matchAll(/data-ckq-act="days" data-arg="(\d+)"/g)].map(m => m[1]),
        renders: __renders,
        host: __host.innerHTML.length > 0,
        hostHas14: /data-arg="14" aria-pressed="true"/.test(hostAt14),
        hostHas30: /data-arg="30" aria-pressed="true"/.test(hostAt30),
        days7: ckqDayKey(7), days14: ckqDayKey(14), days30: ckqDayKey(30), days45: ckqDayKey(45),
      };
    """, FIXTURE)
    assert out["calls"] == [7, 14, 30], out["calls"]         # 三档参数都对着后端
    assert out["keys"] == ["7", "14", "30"]
    assert out["pressed0"] == ["7"]
    assert out["p14"] == ["14"] and out["p30"] == ["30"]
    assert out["pAgain"] == ["30"] and out["pBogus"] == ["7"]
    assert out["renders"] == []                                # 切换窗口不整页 render
    assert out["host"] is True and out["hostHas14"] and out["hostHas30"]   # 只重画 #ckq-body
    assert (out["days7"], out["days14"], out["days30"], out["days45"]) == (7, 14, 30, 7)


# ================================================================ ④ 上周期没有样本 → 未知
@needs_node
def test_previous_period_missing_is_unknown(tmp_path):
    out = run_node(tmp_path, PRIME + r"""
      const html = prime();
      const qoder = strip(html.split('data-platform="qoder"')[1].split('data-role="ckq-row"')[0]);
      const delta = ckqDelta(fixture.quality.platforms[3]);
      const noSample = ckqDelta(fixture.quality.platforms[2]);
      const flat = ckqDelta(Object.assign({}, fixture.quality.platforms[3],
        { previous_success_rate: 1, previous: { success_rate: 1, attempt_records: 4 }, success_rate_delta: 0 }));
      return { qoder, delta, noSample, flat, known: /data-role="ckq-delta" data-known="0"/.test(
        html.split('data-platform="qoder"')[1]) };
    """, FIXTURE)
    assert out["known"] is True
    assert "未知（无上期数据）" in out["qoder"]
    assert "持平" not in out["qoder"] and "+0" not in out["qoder"]
    assert out["delta"]["known"] is False
    assert out["noSample"]["text"] == "未知（本期无样本）"
    assert out["flat"]["text"] == "持平"                       # 真的持平才写持平


# ================================================================ ⑤ 悬停 / 点开看失败明细
@needs_node
def test_failure_breakdown_on_hover_and_click(tmp_path):
    out = run_node(tmp_path, PRIME + r"""
      const html = prime();
      const wbRow = html.split('data-platform="workbuddy"')[1].split('data-role="ckq-row"')[0];
      const hover = (wbRow.match(/title="([^"]*)"/) || [])[1] || '';
      const opened = ckqToggle('workbuddy');
      const traeOpened = ckqToggle('trae');
      const closed = ckqToggle('trae');
      return {
        hover, opened: strip(opened), traeOpened: strip(traeOpened), closed,
        hasDetail: /data-role="ckq-fail-detail"/.test(opened),
        lines: [...opened.matchAll(/data-kind="([a-z]+)"/g)].map(m => m[1]),
        aria: [...opened.matchAll(/data-ckq-act="fail" data-arg="([a-z_]+)" aria-expanded="(true|false)"/g)]
          .map(m => m[1] + ':' + m[2]),
      };
    """, FIXTURE)
    assert "临时 1 50%" in out["hover"] and "终态 1 50%" in out["hover"], out["hover"]
    assert out["hasDetail"] is True
    assert out["lines"] == ["temporary", "terminal"]
    assert "失败共 2 条" in out["opened"] and "50%" in out["opened"]
    assert "workbuddy:true" in out["aria"]
    assert "失败共 3 条" in out["traeOpened"]
    assert "需重登 2" in out["traeOpened"] and "1 条结果码不认识，按未成功计入分母" in out["traeOpened"]
    assert "4 条无活动记录不进成功率分母" in out["traeOpened"]
    assert "data-role=\"ckq-fail-detail\"" not in out["closed"]      # 再点一次收起


# ================================================================ ⑥ 未知 code 兜底 + 中英词条
@needs_node
def test_unknown_codes_fall_back_and_bilingual(tmp_path):
    out = run_node(tmp_path, PRIME + r"""
      const { t } = window.AIC_I18N_CORE;
      const data = JSON.parse(JSON.stringify(fixture.quality));
      // 后端以后才会有的平台：没有 platform_name，失败分类也是没登记过的 key
      data.platforms.push({
        platform: 'brand_new', platform_name: '', accounts: 1, records: 2, attempts: 2,
        attempt_records: 2, success: 0, already: 0, signed: 0, failed: 2,
        failure_kinds: { temporary: 0, terminal: 0, relogin: 0, unknown: 0, future_kind: 2 },
        failure_total: 2, no_activity: 0, unknown_result: 0, success_rate: 0, no_data: false,
        duration: { avg_ms: 500, p95_ms: 500, samples: 2, missing: 0, available: true, note: '' },
        retried: { records: 0, ratio: 0, no_data: false, max_attempts: 1 },
        previous_success_rate: null, previous: { success_rate: null, attempt_records: 0 },
        success_rate_delta: null,
      });
      const html = prime(data);
      const row = strip(html.split('data-platform="brand_new"')[1].split('data-role="ckq-row"')[0]);
      const opened = strip(ckqToggle('brand_new'));
      return {
        row, opened,
        missing: window.I18N.text('ckq_no_such_code_at_all'),
        missingCkq: ckqText('ckq_no_such_code_at_all', ''),
        en: {
          title: t('签到质量'), sub: t('按平台看最近几天稳不稳：成功率、失败分类、耗时与重试、与上期对比'),
          window: t('统计窗口'), days: t('7 天'), colRate: t('成功率（样本）'), colFail: t('失败分布'),
          colDur: t('平均耗时 / P95'), colRetry: t('重试占比'), colDelta: t('与上周期'),
          rateDetail: t('24/26 次成功'), noData: t('无数据'), none: t('没有失败'),
          kinds: t('临时 1 · 终态 2'), kindsHover: t('临时 1 50% · 终态 1 50%'),
          total: t('合计'), totalRecords: t('共 46 条记录'), accounts: t('4 个账号'),
          failTotal: t('失败共 2 条'), retryDetail: t('3/26 条重试过'), retryMax: t('最多 3 次'),
          delta: t('较上期 +5.1 个百分点'), deltaUnknown: t('未知（无上期数据）'),
          sec: t('1.5 秒'), ms: t('820 毫秒'), p95: t('P95 3 秒'), missingTime: t('2 条缺时刻'),
          flat: t('持平'), platformUnknown: t('未知平台'),
        },
      };
    """, FIXTURE)
    assert out["missing"] == "" and out["missingCkq"] == ""          # 没登记的 code 给空串
    assert "未知平台" in out["row"] and "brand_new" not in out["row"]
    assert "未知 2" in out["row"] or "未知 2" in out["opened"]          # 未来分类并进「未知」，有账可查
    assert "future_kind" not in out["opened"]                        # 原始 key 只留在 data-* 上
    en = out["en"]
    assert en["title"] == "Check-in quality"
    assert en["sub"] == ("How stable each platform is lately: success rate, failure classes, "
                         "duration and retries, compared with the previous period")
    assert en["window"] == "Window" and en["days"] == "7 days"
    assert en["colRate"] == "Success rate (sample)" and en["colFail"] == "Failure distribution"
    assert en["colDur"] == "Avg duration / P95" and en["colRetry"] == "Retry share"
    assert en["colDelta"] == "vs previous period"
    assert en["rateDetail"] == "24/26 succeeded" and en["noData"] == "No data"
    assert en["none"] == "No failures"
    assert en["kinds"] == "Temporary 1 · Terminal 2"
    assert en["kindsHover"] == "Temporary 1 50% · Terminal 1 50%"
    assert en["total"] == "Total" and en["totalRecords"] == "46 records"
    assert en["accounts"] == "4 account(s)" and en["failTotal"] == "2 failures in total"   # 沿用全站既有写法
    assert en["retryDetail"] == "3/26 records retried" and en["retryMax"] == "up to 3 attempts"
    assert en["delta"] == "+5.1 pp vs the previous period"
    assert en["deltaUnknown"] == "Unknown (no previous period)"
    assert en["sec"] == "1.5 s" and en["ms"] == "820 ms" and en["p95"] == "P95 3 s"
    assert en["missingTime"] == "2 without timestamps"
    assert en["flat"] == "Unchanged" and en["platformUnknown"] == "Unknown platform"


# ================================================================ ⑦ 顺手修 bug：「今日成功率」与质量区同口径
@needs_node
def test_today_rate_uses_the_quality_denominator(tmp_path):
    out = run_node(tmp_path, PRIME + r"""
      const board = { success: 12, already: 3, failed: 2, no_activity: 4, not_run: 5, accounts_total: 26, participated: 21 };
      const rate = ckRateOf(board);
      const card = ckRateCard(board);
      const empty = ckRateCard({ success: 0, already: 0, failed: 0, no_activity: 3, not_run: 2, accounts_total: 5 });
      // 质量区里同一条数据（成功 12 + 已签 3、未成功 2）算出来的成功率必须一模一样
      const same = ckqRate({ attempt_records: 17, signed: 15, success_rate: 0.8824, no_data: false });
      return { rate, card, empty, same, pct: fmtPct(rate.rate * 100, 1, '未知') };
    """, FIXTURE)
    assert out["rate"] == {"signed": 15, "failed": 2, "denom": 17, "rate": 15 / 17}
    assert "88.2%" in out["card"] and "15/17 次成功" in out["card"]     # 无活动 / 未签到不进分母
    assert "今日成功率" in out["card"]
    assert out["pct"] == "88.2%"
    assert out["same"]["pct"] == 88.24                                # 与质量区同一口径
    assert "未知" in out["empty"] and "无数据：当天没有可判定的签到" in out["empty"]
    assert not re.search(r"(?<![\d.])0%", out["empty"])


# ================================================================ ⑧ 样本数可读（2026-12-29 真实界面验收）
_CSS_THEME = re.compile(r'^(?P<sel>:root|html\[data-theme="dark"\])\s*\{(?P<body>[^}]*)\}', re.MULTILINE)


def _theme_vars(selector):
    """从 app.css 里取某个主题块的变量（不在这里另存一份颜色值，免得和样式表走岔）。"""
    css = (DIST / "css" / "app.css").read_text("utf-8")
    for match in _CSS_THEME.finditer(css):
        if match.group("sel") == selector:
            return dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", match.group("body")))
    raise AssertionError(f"app.css 里没有 {selector} 的变量块")


def _luminance(hexcolor):
    value = hexcolor.strip()
    assert re.fullmatch(r"#[0-9a-fA-F]{6}", value), f"只支持 #rrggbb，收到 {value}"
    channels = []
    for i in (1, 3, 5):
        c = int(value[i:i + 2], 16) / 255
        channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast(fg, bg):
    a, b = _luminance(fg), _luminance(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


@needs_node
def test_sample_count_beside_the_rate_is_readable(tmp_path):
    """成功率旁边的样本数（130/138 次成功）原来挂在 .muted（--text-3）上，深色主题下几乎看不见。

    现在有独立的 ck-sample 类：颜色走 --text-2（比主数字 --text 浅一档，比 --text-3 明显亮），
    两种主题下与卡片底色 --surface 的对比度都要 ≥ 5。
    反向验证：把 ck-sample 改回 --text-3 → 本用例对比度那条会红。
    """
    out = run_node(tmp_path, r"""
      const ok = ckqRateCell({ attempt_records: 138, signed: 130, success_rate: 0.942 });
      const zero = ckqRateCell({ attempt_records: 2, signed: 0, success_rate: 0 });
      return { ok, zero };
    """, FIXTURE)
    assert 'class="ck-sample"' in out["ok"], out["ok"]
    assert "<b>94.2%</b>" in out["ok"] and "130/138 次成功" in out["ok"]
    assert "muted" not in out["ok"], out["ok"]                       # 不再挂在 .muted（--text-3）上
    assert 'class="ck-sample"' in out["zero"] and "0/2 次成功" in out["zero"]

    css = (DIST / "css" / "app.css").read_text("utf-8")
    rule = re.search(r"\.ck-sample\s*\{([^}]*)\}", css)
    assert rule, "app.css 里没有 .ck-sample 的样式"
    decl = rule.group(1).replace(" ", "")
    assert "color:var(--text-2)" in decl, decl                       # 不跟主数字同色（--text），也不算最暗的 --text-3

    for name, selector in (("浅色", ":root"), ("深色", 'html[data-theme="dark"]')):
        variables = _theme_vars(selector)
        ratio = _contrast(variables["--text-2"], variables["--surface"])
        assert ratio >= 5.0, f"{name}主题下样本数对比度只有 {ratio:.2f}:1（{variables['--text-2']} on {variables['--surface']}）"
        # 主数字用的 --text 与样本数必须能区分开，否则两者混成一片
        assert variables["--text-2"] != variables["--text"]
        assert _contrast(variables["--text-3"], variables["--surface"]) < ratio, f"{name}主题：--text-3 不该比样本数还清楚"
