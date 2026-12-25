"""前端第三轮 · 条目三：前端时间范围与数字口径一致性（2026-12-25）。

覆盖：
- 积分中心本地流水 CSV 导出参数：页面选中「仅当前账号 / 近 N 天」时，导出要带 account_id / days（后端
  /api/credits/ledger.csv 已支持，@endpoint 公共校验 days 0..3650）；按钮 title 与表头写清「变动后余额(本地流水累计)」。
- 网关账号池健康「成功率」与用量表同一小数位（fmtPct 1 位小数，不再 Math.round 取整）。
- 网关估算成本按后端 pricing.currency() 选币种符号（CNY → ¥，其余 → $）。
- 时间控件选项都在后端校验区间内（runlog hours 1..8760；积分/网关/任务中心天数 0..3650 等）。
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
JS = DIST / "js"
NODE = shutil.which("node")

_LOADER = r'''const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
const fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));
const nodes = {};
function makeNode(id) {
  return { id, innerHTML: '', textContent: '', className: '', disabled: false, dataset: {}, offsetWidth: 0, value: '', checked: false,
    classList: { add() {}, remove() {}, toggle() {} },
    querySelector: () => makeNode('q'), querySelectorAll: () => [], addEventListener() {}, appendChild() {}, remove() {},
    click() {}, focus() {}, select() {}, setAttribute() {}, getAttribute: () => null, firstElementChild: null,
    insertAdjacentHTML() {}, closest: () => null, getBoundingClientRect: () => ({ width: 0, height: 0, left: 0, top: 0 }),
    contains: () => false, isConnected: true };
}
const nodeFor = id => {
  if (!nodes[id]) nodes[id] = makeNode(id);
  return nodes[id];
};
const ctx = {
  console,
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {}, href: 'http://127.0.0.1/' },
  Icon: () => '', confirm: () => true, prompt: () => '',
  document: {
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, removeEventListener() {},
    getElementById: id => nodeFor(id), createElement: () => makeNode('el'), body: { appendChild() {} },
    documentElement: { setAttribute() {}, getAttribute: () => null, removeAttribute() {} },
  },
};
ctx.window = ctx; ctx.globalThis = ctx;
ctx.URLSearchParams = URLSearchParams;
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || 'ui.js').split(',')) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
ctx._nodes = nodes;
ctx.fixture = fixture;
const out = vm.runInContext(fs.readFileSync(process.env.FE_BODY, 'utf8'), ctx, { filename: 'body.js' });
Promise.resolve(out).then(v => process.stdout.write(JSON.stringify(v)), e => { console.error(e && e.stack || e); process.exit(1); });'''


def run_node(tmp_path, load, body, fixture=None):
    if NODE is None:
        pytest.skip("没装 node：前端函数是 JS，跑不了")
    fx = tmp_path / "fixture.json"
    fx.write_text(json.dumps(fixture or {}, ensure_ascii=False), encoding="utf-8")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx), "FE_BODY": str(bodyf), "FE_LOAD": load}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_ledger_csv_params_follow_page_filters_and_export_call(tmp_path):
    out = run_node(tmp_path, "ui.js,pages/credits.js", r"""
      (() => {
        const snap = (all, sel, time) => {
          _creditsLedgerAll = all; _creditsSel = sel; _creditsLedgerTime = time;
          return { params: creditsLedgerCsvParams(), hint: creditsLedgerCsvHint() };
        };
        return {
          one7: snap(false, 7, '7'),
          allAll: snap(true, 7, 'all'),
          all30: snap(true, 7, '30'),
          noSel90: snap(false, null, '90'),
          oneAll: snap(false, 12, 'all'),
        };
      })()
    """, {})
    assert out["one7"]["params"] == {"account_id": 7, "days": 7}, out["one7"]
    assert out["allAll"]["params"] == {}, out["allAll"]
    assert out["all30"]["params"] == {"days": 30}, out["all30"]
    assert out["noSel90"]["params"] == {"days": 90}, out["noSel90"]
    assert out["oneAll"]["params"] == {"account_id": 12}, out["oneAll"]
    assert "账号 #7" in out["one7"]["hint"] and "近 7 天" in out["one7"]["hint"], out["one7"]
    assert "全部账号" in out["allAll"]["hint"] and "全部时间" in out["allAll"]["hint"], out["allAll"]
    for key in out:
        days = out[key]["params"].get("days")
        assert days is None or 0 <= int(days) <= 3650, out[key]

    app = (JS / "app.js").read_text("utf-8")
    assert "creditsLedgerCsvParams()" in app, "导出流水 CSV 要先按页面当前筛选取参数"
    assert "API.ledgerCsv(p.account_id, p.days)" in app, "导出流水 CSV 要把 account_id 与 days 传给后端"


def test_balance_ledger_column_name_matches_export_contract(tmp_path):
    credits = (JS / "pages" / "credits.js").read_text("utf-8")
    assert ">变动后余额(本地流水累计)</th>" in credits, "流水表头要对齐导出 CSV 的「变动后余额(本地流水累计)」列名"
    assert "本地流水累计的余额（不是平台实时余额）" in credits, "表头 title 要说明这不是平台实时余额"
    out = run_node(tmp_path, "ui.js,pages/credits.js", r"""
      (() => {
        _creditsLedgerAll = false; _creditsSel = 7; _creditsLedgerTime = '7';
        const one = creditsLedgerCsvHint();
        _creditsLedgerAll = true; _creditsLedgerTime = 'all';
        const all = creditsLedgerCsvHint();
        return { one, all };
      })()
    """, {})
    assert "变动后余额(本地流水累计)" in out["one"], out["one"]
    assert "全部账号" in out["all"] and "全部时间" in out["all"], out["all"]


def test_gateway_success_rate_uses_same_one_decimal_format(tmp_path):
    gw = (JS / "pages" / "gateway.js").read_text("utf-8")
    assert "Math.round(a.ok_rate * 100)" not in gw, "账号池健康成功率不能取整，要与用量表的 1 位小数口径一致"
    assert "fmtPct(a.ok_rate * 100, 1)" in gw, "成功率改用 fmtPct(…, 1) 并带 % 一起显示"
    out = run_node(tmp_path, "ui.js", "(() => ({ p: fmtPct(100 / 3, 1), half: fmtPct(50, 1), zero: fmtPct(0, 1) }))()", {})
    assert out == {"p": "33.3%", "half": "50%", "zero": "0%"}, out


def test_gateway_cost_symbol_follows_backend_currency(tmp_path):
    gw = (JS / "pages" / "gateway.js").read_text("utf-8")
    assert "fmtCost(r.cost, currency)" in gw and "fmtCost(t.cost, currency)" in gw, "用量表成本要传后端币种"
    assert "fmtCost(p.value, merged.currency || 'USD')" in gw, "趋势图提示成本要传后端币种"
    out = run_node(tmp_path, "ui.js,pages/gateway.js", r"""
      (() => ({ cny: fmtCost(1.234, 'CNY'), usd: fmtCost(1.234, 'USD'), small: fmtCost(0.01234, 'USD'), none: fmtCost(2, undefined) }))()
    """, {})
    assert out["cny"] == "¥1.23", out
    assert out["usd"] == "$1.23", out
    assert out["small"] == "$0.0123", out
    assert out["none"] == "$2.00", out


def test_time_range_options_stay_within_backend_validation(tmp_path):
    out = run_node(tmp_path, "ui.js,pages/runlog.js", r"""
      (() => {
        const qs = RL_HOURS.map(([h]) => { _rlFilter = { level: '', hours: h, q: '' }; return { hours: h, q: runlogQuery() }; });
        return { qs, hours: RL_HOURS.map(x => x[0]) };
      })()
    """, {})
    assert out["hours"] == [1, 24, 168, 0], out["hours"]
    for item in out["qs"]:
        if not item["hours"]:
            assert "hours=" not in item["q"], item["q"]
            continue
        assert 1 <= item["hours"] <= 8760, item
        assert f"hours={item['hours']}" in item["q"], item["q"]

    credits = (JS / "pages" / "credits.js").read_text("utf-8")
    assert "[7, 30, 90].map(d =>" in credits, "实时积分天数选项 7/30/90 都在后端 1..365 内"
    assert "[7, 14, 30].map(d =>" in credits, "余额趋势天数选项 7/14/30 都在后端 2..365 内"
    gw = (JS / "pages" / "gateway.js").read_text("utf-8")
    assert "[7, 14, 30].map(d =>" in gw, "网关用量天数选项 7/14/30 都在后端 1..90 内"
    assert "[[0, '全部时间'], [1, '今天'], [7, '7 天'], [30, '30 天']]" in gw, "请求日志天数筛选 0/1/7/30 都在后端 0..90 内"
