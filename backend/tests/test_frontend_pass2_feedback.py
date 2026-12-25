"""前端第二轮 · 条目四：操作反馈一致性（2026-12-25）。

失败提示统一「动作名：可读原因」：不能静默、不能只写「扫描失败」丢原因。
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


def _rescan_body(mode):
    return r'''
(async () => {
  globalThis.render = async () => {};
  globalThis.API = {
    expirySync: async () => ({}),
    expireCheck: async () => {
      if (fixture.mode === 'throw') throw new Error('网络断开');
      if (fixture.mode === 'nomsg') return { ok: false };
      return { ok: false, message: '过期检查被限流', error: 'rate limited' };
    },
  };
  const btn = { innerHTML: '', disabled: false };
  await expRescan(btn);
  return { toasts: globalThis._toastCalls };
})()
'''


def test_expiry_rescan_failure_carries_readable_reason(tmp_path):
    out = run_node(tmp_path, "ui.js,pages/expiry.js", _rescan_body("msg"), {"mode": "msg"})
    errs = [t for t in out["toasts"] if t["type"] == "err"]
    assert errs, "扫描失败要有 toast 反馈"
    assert any(t["msg"].startswith("扫描失败：") and "过期检查被限流" in t["msg"] for t in errs), errs
    assert all(t["msg"] != "扫描失败" for t in errs), "不能只写「扫描失败」把原因丢掉"


def test_expiry_rescan_thrown_error_has_action_prefix_and_reason(tmp_path):
    out = run_node(tmp_path, "ui.js,pages/expiry.js", _rescan_body("throw"), {"mode": "throw"})
    errs = [t for t in out["toasts"] if t["type"] == "err"]
    assert any(t["msg"].startswith("扫描失败：") and "网络断开" in t["msg"] for t in errs), errs


def test_expiry_rescan_missing_reason_still_gives_readable_hint(tmp_path):
    out = run_node(tmp_path, "ui.js,pages/expiry.js", _rescan_body("nomsg"), {"mode": "nomsg"})
    errs = [t for t in out["toasts"] if t["type"] == "err"]
    assert errs, "后端没给原因也要有失败反馈"
    assert any(t["msg"].startswith("扫描失败：") and len(t["msg"]) > len("扫描失败：") for t in errs), errs


def test_expiry_source_no_bare_failure_toast():
    src = (DIST / "js" / "pages" / "expiry.js").read_text("utf-8")
    assert "toast('扫描失败', 'err')" not in src, "失败文案不能丢掉原因"
    assert 'toast("扫描失败", "err")' not in src


def test_account_detail_and_task_logs_failures_have_action_prefixed_toasts(tmp_path):
    acc_body = r'''
(async () => {
  globalThis.canUseHost = () => true;
  globalThis.API = {
    accountPoints: () => Promise.resolve(null),
    accounts: () => Promise.reject(new Error('账号接口挂了')),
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
  return { toasts: globalThis._toastCalls };
})()
'''
    out = run_node(tmp_path, "ui.js,pages/accounts.js", acc_body, {})
    errs = [t for t in out["toasts"] if t["type"] == "err"]
    assert any(t["msg"].startswith("打开账号详情失败：") and "账号接口挂了" in t["msg"] for t in errs), errs

    log_body = r'''
(async () => {
  globalThis.API = { taskRuns: () => Promise.reject(new Error('任务日志挂了')), tasks: () => Promise.resolve([]) };
  await openTaskLogs(1);
  return { toasts: globalThis._toastCalls };
})()
'''
    out = run_node(tmp_path, "ui.js,pages/tasks.js", log_body, {})
    errs = [t for t in out["toasts"] if t["type"] == "err"]
    assert any(t["msg"].startswith("打开执行日志失败：") and "任务日志挂了" in t["msg"] for t in errs), errs
