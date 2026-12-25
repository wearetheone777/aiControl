"""前端第四轮 · 条目一：空态 / 加载态 / 错误态补齐（2026-12-25）。

用 node + vm 加载真实 ui.js / pages/*.js，stub 网络层 API 与最小 DOM：
- 设置页：proxies / customPlatforms / autoBackups / syncConfig 失败要显示「…加载失败：原因」+ 重试入口，
  不能伪装成「还没有代理 / 还没有自定义平台 / 还没有自动备份」；成功且为空时仍保留原空态。
- 账号页：accountGroups / trashList 失败要明确提示，不能静默吞成「没有分组 / 回收站 0」。
- 运行日志刷新：失败把 #rl-body 换成错误态 + 重试按钮（不保留旧内容），请求挂起时先给加载态；成功仍走原列表（含空态）。
- 积分页今日余额采样失败显示「今日余额采样加载失败」，不显示「还没有余额采样」。
- 网关页模型规则失败显示「模型规则加载失败」，不显示「还没有模型规则」。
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
    hidden: false, scrollHeight: 0, scrollTop: 0, clientHeight: 0,
    classList: { add() {}, remove() {}, toggle() {} },
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, appendChild() {}, remove() {},
    click() {}, focus() {}, select() {}, setAttribute() {}, getAttribute: () => null, firstElementChild: null,
    insertAdjacentHTML() {}, closest: () => null, getBoundingClientRect: () => ({ width: 0, height: 0, left: 0, top: 0 }),
    contains: () => false, isConnected: true };
}
const nodeFor = id => { if (!nodes[id]) nodes[id] = makeNode(id); return nodes[id]; };
const ctx = {
  console,
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {}, href: 'http://127.0.0.1/' },
  Icon: (n, s) => `<svg data-icon="${n}" width="${s || 16}"></svg>`, prompt: () => '', confirm: () => true,
  URLSearchParams,
  document: {
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, removeEventListener() {},
    getElementById: id => nodeFor(id), createElement: () => makeNode('el'), body: { appendChild() {} },
    documentElement: { setAttribute() {}, getAttribute: () => null, removeAttribute() {} },
  },
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || 'ui.js').split(',')) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
ctx._nodes = nodes;
ctx._toastCalls = [];
ctx.toast = (msg, type) => { ctx._toastCalls.push({ msg: String(msg), type: type || 'ok' }); };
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


_SETTINGS_PRELUDE = r'''
  AUTH.mode = 'single';
  globalThis.canUseAdminApi = () => true;
  globalThis.isAdmin = () => false;
  globalThis.canUseHost = () => false;
  globalThis.currentAppearance = () => ({ accent: 'indigo', density: 'comfortable', font: 'normal' });
  globalThis.dashCardsListHtml = () => ({ pills: '', order: '' });
  globalThis.DASH_CARDS = [];
  globalThis.dashCardVisible = () => true;
  globalThis.current = 'settings';
'''

_SETTINGS_BODY = "(() => {\n" + _SETTINGS_PRELUDE + r'''
  const bad = fixture.fail || [];
  globalThis.API = {
    notifyConfig: async () => ({ channels: [], event_groups: [], events: {}, expire_warn_days: 7, expire_critical_days: 3, cred_warn_days: 3, daily_report_time: '09:00', checkin_jitter_seconds: 0, proxy_group_cooldown_minutes: 30, inbound_secret_set: false, httpdns_enabled: false, httpdns_family: 'auto', httpdns_endpoint: '' }),
    notifications: async () => [],
    actions: async () => ({ growth: { items: [], max_write_cap: 10, daily_write_cap: 3 } }),
    platforms: async () => [],
    customPlatforms: () => bad.includes('custom') ? Promise.reject(new Error('custom 502')) : Promise.resolve([]),
    capabilities: async () => null,
    storage: async () => null,
    proxies: () => bad.includes('proxies') ? Promise.reject(new Error('proxies 502')) : Promise.resolve([]),
    autoBackups: () => bad.includes('auto') ? Promise.reject(new Error('auto 502')) : Promise.resolve({ data: { files: [], keep: 7, time: '' } }),
    syncConfig: () => bad.includes('sync') ? Promise.reject(new Error('sync 502')) : Promise.resolve({ data: { backend: 'webdav', keep: 10 } }),
  };
  return (async () => ({ html: await pageSettings() }))();
''' + "\n})()"


def test_settings_failed_loads_show_error_not_empty(tmp_path):
    out = run_node(tmp_path, "i18n.js,icons.js,ui.js,pages/auth.js,pages/settings.js", _SETTINGS_BODY,
                   {"fail": ["proxies", "custom", "auto", "sync"]})
    html = out["html"]
    assert "代理池加载失败" in html and "proxies 502" in html, "代理池接口失败要显示错误态与原因"
    assert "还没有代理" not in html, "代理池失败不能伪装成「还没有代理」空态"
    assert "自定义平台加载失败" in html and "custom 502" in html, "自定义平台失败要显示错误态与原因"
    assert "还没有自定义平台" not in html, "自定义平台失败不能伪装成空态"
    assert "自动备份列表加载失败" in html and "auto 502" in html, "自动备份失败要显示错误态与原因"
    assert "还没有自动备份" not in html, "自动备份失败不能伪装成「还没有自动备份」"
    assert "云端同步配置加载失败" in html and "sync 502" in html, "云端同步配置失败要显示错误态与原因"
    assert html.count('data-act="go" data-arg="settings"') >= 4, "四处失败都要给出可重试入口"


def test_settings_success_and_empty_still_show_empty_state(tmp_path):
    out = run_node(tmp_path, "i18n.js,icons.js,ui.js,pages/auth.js,pages/settings.js", _SETTINGS_BODY, {"fail": []})
    html = out["html"]
    assert "还没有代理" in html, "接口成功且确实为空时保留原空态"
    assert "还没有自定义平台" in html, "接口成功且确实为空时保留原空态"
    assert "还没有自动备份" in html, "接口成功且确实为空时保留原空态"
    assert "加载失败" not in html, "成功时不得出现错误态"


_ACCOUNTS_BODY = r'''
(async () => {
  AUTH.mode = 'single';
  globalThis.canUseHost = () => true;
  globalThis.canUseAdminApi = () => true;
  globalThis.current = 'accounts';
  const acct = { id: 7, alias: '演示号', platform: 'demo', platform_name: '演示平台', status: 'active',
    today_state: 'todo', today_state_text: '今日未签', success_list: [], fail_list: [],
    total_days: 3, streak_days: 1, streak_source: '', points_before: 1, points_after: 2,
    today_gained: 0, tier: 'none', real: false, tags: [], group_name: '', username: 'u' };
  const bad = fixture.fail || [];
  globalThis.API = {
    accounts: async () => [acct],
    accountGroups: () => bad.includes('groups') ? Promise.reject(new Error('groups 502')) : Promise.resolve({ groups: [{ name: '工作号', count: 1 }], tags: [] }),
    trashList: () => bad.includes('trash') ? Promise.reject(new Error('trash 502')) : Promise.resolve(bad.includes('empty') ? [] : [{ id: 9 }]),
    capabilities: async () => null,
  };
  const out = await pageAccounts();
  return { html: typeof out === 'string' ? out : out.html };
})()
'''


def test_accounts_group_and_trash_failures_are_surfaced(tmp_path):
    out = run_node(tmp_path, "i18n.js,icons.js,ui.js,pages/auth.js,pages/accounts.js", _ACCOUNTS_BODY,
                   {"fail": ["groups", "trash"]})
    html = out["html"]
    assert "分组 / 标签读取失败" in html and "groups 502" in html, "分组标签接口失败要在筛选区提示原因"
    assert "回收站数量读取失败" in html and "trash 502" in html, "回收站数量失败要提示原因"
    assert "回收站 (?)" in html, "回收站数量未知时不能显示成 0"
    out = run_node(tmp_path, "i18n.js,icons.js,ui.js,pages/auth.js,pages/accounts.js", _ACCOUNTS_BODY, {"fail": []})
    html = out["html"]
    assert "读取失败" not in html, "接口成功时不得出现失败提示"
    assert "回收站 (1)" in html, "回收站数量正常时仍显示条数"
    assert "工作号" in html, "分组读取成功时筛选下拉仍出现"


def test_runlog_refresh_failure_replaces_stale_content_and_offers_retry(tmp_path):
    body = r'''
(async () => {
  current = 'runlog';
  const el = document.getElementById('rl-body');
  el.innerHTML = '<div class="rl-list">旧日志内容</div>';
  globalThis.API = { get: async () => { throw new Error('日志接口 500'); } };
  await refreshRunlogList();
  return { html: el.innerHTML, toasts: globalThis._toastCalls };
})()
'''
    out = run_node(tmp_path, "i18n.js,icons.js,ui.js,pages/runlog.js", body)
    html = out["html"]
    assert "运行日志加载失败" in html and "日志接口 500" in html, html
    assert 'data-act="rl-refresh"' in html, "失败态要提供重试按钮"
    assert "旧日志内容" not in html, "刷新失败不能继续保留陈旧列表冒充最新内容"
    errs = [t for t in out["toasts"] if t["type"] == "err"]
    assert any(t["msg"].startswith("刷新运行日志失败") and "日志接口 500" in t["msg"] for t in errs), errs


def test_runlog_refresh_shows_loading_state_before_response(tmp_path):
    body = r'''
(() => {
  current = 'runlog';
  const el = document.getElementById('rl-body');
  el.innerHTML = '';
  globalThis.API = { get: () => new Promise(() => {}) };
  refreshRunlogList();
  return { html: el.innerHTML };
})()
'''
    out = run_node(tmp_path, "i18n.js,icons.js,ui.js,pages/runlog.js", body)
    assert "正在读取运行日志" in out["html"], "没有列表时就先给加载态，别一片空白"


def test_runlog_refresh_success_and_empty_still_work(tmp_path):
    body = r'''
(async () => {
  current = 'runlog';
  const el = document.getElementById('rl-body');
  el.innerHTML = '<div class="empty">运行日志加载失败：旧错误</div>';
  globalThis.API = { get: async () => ({ lines: [], files: [], returned: 0, scanned: 0, origin: 'memory', file_bytes: 0, folder: '/tmp', can_open: false, truncated: false }) };
  await refreshRunlogList();
  return { html: el.innerHTML };
})()
'''
    out = run_node(tmp_path, "i18n.js,icons.js,ui.js,pages/runlog.js", body)
    assert 'class="rl-list"' in out["html"] and "还没有日志" in out["html"], out["html"]
    assert "加载失败" not in out["html"], out["html"]


def test_credits_intraday_failure_shows_error_not_empty(tmp_path):
    out = run_node(tmp_path, "i18n.js,icons.js,ui.js,pages/credits.js", r'''
      (() => ({
        fail: creditsIntraday({ empty: true, total: [] }, '全站', '采样接口 502'),
        empty: creditsIntraday({ empty: true, total: [] }, '全站'),
      }))()
    ''')
    assert "今日余额采样加载失败" in out["fail"] and "采样接口 502" in out["fail"], out["fail"]
    assert "还没有余额采样" not in out["fail"], "失败不能伪装成「还没有余额采样」"
    assert "还没有余额采样" in out["empty"], "成功且无采样时保留空态"
    src = (JS / "pages" / "credits.js").read_text("utf-8")
    assert "intradayErr" in src, "pageCredits 要把采样失败的 err 传给 creditsIntraday"
    assert "creditsIntraday(intraday, trendScope === 'one' && selected ? selected.a.alias : '全站', intradayErr)" in src, \
        "页面渲染要把 intradayErr 传进去"


def test_gateway_model_rules_failure_shows_error_not_empty(tmp_path):
    out = run_node(tmp_path, "i18n.js,icons.js,ui.js,pages/gateway.js", r'''
      (() => ({
        fail: gatewayModelRules({ modelRulesErr: '模型规则 502' }),
        empty: gatewayModelRules({ modelRules: { rules: [], accounts: [] } }),
      }))()
    ''')
    assert "模型规则加载失败" in out["fail"] and "模型规则 502" in out["fail"], out["fail"]
    assert "还没有模型规则" not in out["fail"], "失败不能伪装成「还没有模型规则」"
    assert "还没有模型规则" in out["empty"], "成功且无规则时保留空态"
    src = (JS / "pages" / "gateway.js").read_text("utf-8")
    assert "let modelRulesErr = ''" in src and "modelRulesErr }" in src, "pageGateway 要把模型规则失败并入 state"
    assert "API.gatewayModelRules().catch(err => { modelRulesErr =" in src, "模型规则请求要区分成功与失败（失败原因记进 modelRulesErr）"
    assert "modelRules, modelRulesErr }" in src, "失败原因要并入 merged 传给渲染"
