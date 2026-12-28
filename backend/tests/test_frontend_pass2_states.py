"""前端第二轮 · 条目一：空态 / 加载态 / 错误态三态完整性（2026-12-25）。

用 node + vm 加载真实 ui.js / pages/*.js，stub 网络层 API 与最小 DOM：
- dashboard：待办 / 余额趋势接口失败必须显示「加载失败」错误态，不能伪装成「一切正常 / 还没有余额快照」；
  真实空数据仍显示原空态。
- 账号详情（openAccountDetail）：请求挂起时先显示加载态；失败时弹窗显示错误态并 toast 可读原因。
- 执行日志（openTaskLogs）：同上（加载态 / 错误态 / 空态）。
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")

_LOADER = r'''const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
const fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));
const nodes = {};
function makeNode(id) {
  return { id, innerHTML: '', textContent: '', className: '', disabled: false, dataset: {}, offsetWidth: 0,
    classList: { add() {}, remove() {}, toggle() {} },
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, appendChild() {}, remove() {},
    click() {}, focus() {}, select() {}, setAttribute() {}, getAttribute: () => null, firstElementChild: null };
}
const nodeFor = id => {
  if (!nodes[id]) {
    const n = makeNode(id);
    n.firstElementChild = { addEventListener() {}, querySelector: () => ({ addEventListener() {} }) };
    nodes[id] = n;
  }
  return nodes[id];
};
const ctx = {
  console,
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {}, href: 'http://127.0.0.1/' },
  Icon: () => '',
  document: {
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {},
    getElementById: id => nodeFor(id), createElement: () => makeNode('el'), body: { appendChild() {} },
  },
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || 'ui.js').split(',')) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
ctx._toastCalls = [];
const origToast = ctx.toast;
ctx.toast = (msg, type) => { ctx._toastCalls.push({ msg: String(msg), type: type || 'ok' }); return origToast(msg, type); };
ctx._nodes = nodes;
ctx.fixture = fixture;
ctx._fixture = fixture;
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


_DASHBOARD_FIXTURE = {
    "accounts": {"total": 3, "active": 2},
    "today": {"success": 1, "already": 0, "failed": 0, "gained_points": 10, "ledger_points": 20},
    "tasks": {"total": 2, "enabled": 1, "last_run": None},
    "expiring": {"items": [], "count": 0, "points_7d": 0},
    "trend": [],
}


def _dash_body(mode):
    return r'''
(async () => {
  const dash = fixture.dashboard;
  globalThis.API = {
    dashboard: async () => dash,
    todos: async () => {
      if (fixture.mode === 'error') throw new Error('todos 502');
      return { items: [], count: 0, issues: 0 };
    },
    creditTrend: async () => {
      if (fixture.mode === 'error') throw new Error('trend timeout');
      return null;
    },
    // 2026-12-28 总览页加了「今日健康摘要」，这四个只读接口在页面里是独立取数的：
    // 这组用例只看待办 / 余额趋势的失败态，所以给一份正常的空数据，别让新卡片影响断言
    healthAccounts: async () => ({ counts: { total: 3, needs_attention: 0 }, accounts: [] }),
    checkinsQuality: async () => ({ summary: { success_rate: 1, failed: 0, no_data: false } }),
    expiryForecast: async () => ({ total: { count: 0, points: 0, unknown_count: 0, unknown_accounts: 0 } }),
    jobsOverview: async () => ({ summary: { total: 0, needs_attention: 0, partial_count: 0 }, jobs: [] }),
  };
  globalThis.dashCardVisible = () => true;
  globalThis.dashCardOrder = () => ['stats', 'trend', 'balance', 'todo', 'expiring', 'tasks'];
  const out = await pageDashboard();
  return { html: out.html };
})()
''' % ()


def test_dashboard_failure_never_masquerades_as_empty_or_healthy(tmp_path):
    out = run_node(tmp_path, "ui.js,pages/dashboard.js", _dash_body("error"),
                   {"mode": "error", "dashboard": _DASHBOARD_FIXTURE})
    html = out["html"]
    assert "待办加载失败" in html and "todos 502" in html, "待办接口失败要显示错误态与原因"
    assert "一切正常" not in html, "待办接口失败不能显示「一切正常」"
    assert "余额趋势加载失败" in html and "trend timeout" in html, "余额趋势接口失败要显示错误态与原因"
    assert "还没有余额快照" not in html, "余额趋势失败不能显示成「还没有余额快照」的空态"


def test_dashboard_empty_states_still_render_when_api_succeeds(tmp_path):
    out = run_node(tmp_path, "ui.js,pages/dashboard.js", _dash_body("empty"),
                   {"mode": "empty", "dashboard": _DASHBOARD_FIXTURE})
    html = out["html"]
    assert "一切正常，没有要处理的事" in html, "接口成功且无待办时保留原空态文案"
    assert "还没有余额快照" in html, "接口成功且无快照时保留原空态文案"
    assert "加载失败" not in html


def test_dashboard_long_alias_has_title_for_truncated_text(tmp_path):
    dash = dict(_DASHBOARD_FIXTURE)
    long_alias = '很长的账号别名😀"<b>' + 'x' * 60
    dash["expiring"] = {"items": [{"alias": long_alias, "account_id": 9, "platform": "demo",
                                 "expire_at": "2026-12-30", "days_left": 5, "points": 100,
                                 "level": "ok", "estimated": False}], "count": 1, "points_7d": 100}
    out = run_node(tmp_path, "ui.js,pages/dashboard.js", _dash_body("empty"),
                   {"mode": "empty", "dashboard": dash})
    html = out["html"]
    assert 'title="很长的账号别名😀&quot;&lt;b&gt;' in html, "被省略号截断的别名要带 title 才能看到全称（并转义）"
    assert "<b>很长的账号别名😀\"<b>" not in html, "title 里不能原样注入未转义内容"


def test_account_detail_loading_and_error_states(tmp_path):
    # 1) 请求挂起时先出现加载态
    loading_body = r'''
(() => {
  globalThis.canUseHost = () => true;
  globalThis.API = {
    accountPoints: () => new Promise(() => {}),
    accounts: () => new Promise(() => {}),
    checkins: () => new Promise(() => {}),
    accountActions: () => new Promise(() => {}),
    proxies: () => Promise.resolve([]),
    accountCampaigns: () => new Promise(() => {}),
    accountInvites: () => Promise.resolve(null),
    accountCommunity: () => Promise.resolve(null),
    actions: () => Promise.resolve({ actions: [] }),
    capabilities: () => Promise.resolve(null),
  };
  openAccountDetail(1);
  return { modal: document.getElementById('modal-root').innerHTML };
})()
'''
    out = run_node(tmp_path, "ui.js,pages/accounts.js", loading_body, {})
    assert "正在读取账号详情" in out["modal"], "点开账号详情时要先给加载态，别让用户以为没反应"

    # 2) 失败时有错误态 + 可读 toast
    error_body = r'''
(async () => {
  globalThis.canUseHost = () => true;
  globalThis.API = {
    accountPoints: () => Promise.resolve(null),
    accounts: () => Promise.reject(new Error('后端 500')),
    checkins: () => Promise.resolve([]),
    accountActions: () => Promise.resolve({}),
    proxies: () => Promise.resolve([]),
    accountCampaigns: () => Promise.resolve(null),
    accountInvites: () => Promise.resolve(null),
    accountCommunity: () => Promise.resolve(null),
    actions: () => Promise.resolve({ actions: [] }),
    capabilities: () => Promise.resolve(null),
  };
  await openAccountDetail(1);
  return { modal: document.getElementById('modal-root').innerHTML, toasts: globalThis._toastCalls };
})()
'''
    out = run_node(tmp_path, "ui.js,pages/accounts.js", error_body, {})
    assert "加载失败" in out["modal"] and "后端 500" in out["modal"], "账号详情失败要显示错误态与可读原因"
    errs = [t for t in out["toasts"] if t["type"] == "err"]
    assert any(t["msg"].startswith("打开账号详情失败") and "后端 500" in t["msg"] for t in errs), errs


def test_task_logs_loading_error_and_empty_states(tmp_path):
    loading_body = r'''
(() => {
  globalThis.API = { taskRuns: () => new Promise(() => {}), tasks: () => new Promise(() => {}) };
  openTaskLogs(1);
  return { modal: document.getElementById('modal-root').innerHTML };
})()
'''
    out = run_node(tmp_path, "ui.js,pages/tasks.js", loading_body, {})
    assert "正在读取执行日志" in out["modal"], "点开执行日志时要先给加载态"

    error_body = r'''
(async () => {
  globalThis.API = { taskRuns: () => Promise.reject(new Error('日志接口 503')), tasks: () => Promise.resolve([]) };
  await openTaskLogs(1);
  return { modal: document.getElementById('modal-root').innerHTML, toasts: globalThis._toastCalls };
})()
'''
    out = run_node(tmp_path, "ui.js,pages/tasks.js", error_body, {})
    assert "加载失败" in out["modal"] and "日志接口 503" in out["modal"]
    errs = [t for t in out["toasts"] if t["type"] == "err"]
    assert any(t["msg"].startswith("打开执行日志失败") and "日志接口 503" in t["msg"] for t in errs), errs

    empty_body = r'''
(async () => {
  globalThis.API = { taskRuns: () => Promise.resolve([]), tasks: () => Promise.resolve([]) };
  await openTaskLogs(1);
  return { modal: document.getElementById('modal-root').innerHTML };
})()
'''
    out = run_node(tmp_path, "ui.js,pages/tasks.js", empty_body, {})
    assert "暂无执行日志" in out["modal"], "接口成功但没有日志时显示空态"
    assert "加载失败" not in out["modal"]
