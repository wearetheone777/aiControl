"""前端第三轮 · 条目四：破坏性操作的确认、影响条数与进行中禁用态（2026-12-25）。

覆盖：
- 凭据覆盖（保存新凭据 / 从本机客户端导入带 target / 从浏览器导入带 target）必须二次确认，取消则不发请求。
- 删除自定义平台 / 删除网关 Key / 删除模型规则：请求包进 withLoading（按钮禁用 + 进行中）。
- 批量启用 / 停用：先 confirm 且写清影响条数；批量分组 / 标签：说明含条数；runBatch 运行中互斥并禁用批量按钮。
- 批量签到流 / 任务立即执行流：进行中守卫防重复触发。
- 还原备份类 confirm 写明会自动生成安全快照；清空回收站带账号条数。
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
const confirms = [];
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
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {}, href: 'http://127.0.0.1/' },
  Icon: () => '', prompt: () => '',
  confirm: msg => { confirms.push(String(msg)); return fixture.confirm !== false; },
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
ctx._confirms = confirms;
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


_SAVE_CRED_BODY = r'''
(async () => {
  _platforms = [{ key: 'demo', fields: [{ key: 'token', label: 'token', required: true }] }];
  document.getElementById('cred-token').value = 'new-token';
  const calls = [];
  globalThis.API = {
    updateAccount: async (id, body) => { calls.push([id, body]); return {}; },
    probeAccount: async () => ({ ok: true }),
    accounts: async () => [],
  };
  document.getElementById('modal-root').innerHTML = '';
  const btn = { dataset: { id: '5', platform: 'demo', alias: '演示号' } };
  try { await saveCredential(btn); } catch (e) {}
  return { calls, confirms: globalThis._confirms };
})()
'''


def test_save_credential_requires_confirmation_and_cancel_aborts(tmp_path):
    out = run_node(tmp_path, "ui.js,pages/accounts.js", _SAVE_CRED_BODY, {"confirm": True})
    assert out["calls"] and out["calls"][0][0] == 5, out
    assert json.loads(out["calls"][0][1]["credential_ref"]) == {"token": "new-token"}, out
    assert out["confirms"] and "覆盖" in out["confirms"][0] and "演示号" in out["confirms"][0] and "无法找回" in out["confirms"][0], out["confirms"]

    out = run_node(tmp_path, "ui.js,pages/accounts.js", _SAVE_CRED_BODY, {"confirm": False})
    assert out["calls"] == [], "取消二次确认后不能覆盖凭据"
    assert out["confirms"] and "覆盖" in out["confirms"][0], out["confirms"]


def test_import_local_and_browser_overwrite_need_confirmation(tmp_path):
    body = r'''
(async () => {
  const calls = [];
  globalThis.API = {
    importLocal: async b => { calls.push(['local', b]); return {}; },
    qwenBrowserImport: async b => { calls.push(['browser', b]); return { message: '已导入' }; },
  };
  globalThis.render = async () => {};
  globalThis.current = 'accounts';
  globalThis.closeModal = () => {};
  const box = { dataset: { platform: 'demo' }, closest: () => box };
  const btn1 = { dataset: { source: 'client', target: '9' }, closest: () => box };
  const btn2 = { dataset: { id: 'p1', edition: '', target: '9', account: '9' }, closest: () => box };
  try { await importLocal(btn1); } catch (e) {}
  try { await importBrowserAccount(btn2); } catch (e) {}
  return { calls, confirms: globalThis._confirms };
})()
'''
    out = run_node(tmp_path, "ui.js,pages/accounts.js", body, {"confirm": False})
    assert out["calls"] == [], "覆盖已有账号凭据时取消确认不能导入"
    assert len([c for c in out["confirms"] if "覆盖" in c]) == 2, out["confirms"]
    out = run_node(tmp_path, "ui.js,pages/accounts.js", body, {"confirm": True})
    assert [c[0] for c in out["calls"]] == ["local", "browser"], out["calls"]
    assert "覆盖" in out["confirms"][0] and "覆盖" in out["confirms"][1], out["confirms"]


def test_destructive_deletes_are_wrapped_in_with_loading():
    app = (JS / "app.js").read_text("utf-8")
    for act in ("del-platform", "gw-del-key", "gw-rule-del"):
        start = app.index(f"'{act}':")
        seg = app[start:start + 420]
        assert "withLoading(el" in seg, f"{act} 请求要包 withLoading（按钮禁用 + 进行中，防连点重复 DELETE）"
        assert "toast(err.message, 'err')" in seg, f"{act} 失败提示不能丢原因"
        assert "confirm(" in seg, f"{act} 删除前要二次确认"


def test_batch_actions_show_impact_count_and_lock_while_running():
    app = (JS / "app.js").read_text("utf-8")
    for act in ("batch-enable", "batch-disable"):
        start = app.index(f"'{act}':")
        seg = app[start:start + 420]
        assert "confirm(" in seg and "_acctSel.size" in seg, f"{act} 执行前要确认并写明选中的账号条数"
        assert "runBatch(" in seg, f"{act} 应走 runBatch"
    for act in ("batch-group", "batch-tags"):
        start = app.index(f"'{act}':")
        seg = app[start:start + 420]
        assert "openBatchPrompt(" in seg and "_acctSel.size" in seg, f"{act} 弹窗要写明选中的账号条数"
    start = app.index("async function runBatch(btn, action, extra = {}) {")
    seg = app[start:start + 1600]
    assert "_batchBusy" in seg, "runBatch 要有执行中互斥，避免重复触发批量请求"
    assert "disabled = true" in seg and "disabled = false" in seg, "批量执行中要禁用批量按钮组，结束恢复"
    assert ".batch-actions button" in seg, "要禁用批量栏里的按钮"


def test_long_running_streams_guard_against_double_trigger():
    acc = (JS / "pages" / "accounts.js").read_text("utf-8")
    start = acc.index("async function batchCheckinStream(")
    seg = acc[start:start + 1700]
    assert "_batchStreamActive" in seg, "批量签到流进行中要拦截再次触发（否则会关掉上一条流重开）"
    assert "finally" in seg and "_batchStreamActive = false" in seg, "批量签到流结束后要复位守卫"
    tasks = (JS / "pages" / "tasks.js").read_text("utf-8")
    start = tasks.index("async function runTaskStream(")
    end = tasks.index("// ---------------------------------------------------------------- 执行日志", start)
    seg = tasks[start:end]
    assert "_taskStreamActive" in seg, "任务立即执行流进行中要拦截再次触发"
    assert "finally" in seg and "_taskStreamActive = false" in seg, "任务执行流结束后要复位守卫"
    app = (JS / "app.js").read_text("utf-8")
    start = app.index("'preview-confirm':")
    seg = app[start:start + 400]
    assert "_confirmBusy" in seg, "预览确认按钮要防重复提交（连点两次不能执行两遍）"


def test_restore_and_purge_confirm_mentions_safety_snapshot_and_count():
    app = (JS / "app.js").read_text("utf-8")
    start = app.index("'import-backup':")
    seg = app[start:start + 600]
    assert "安全快照" in seg, "覆盖还原的确认要说明还原前会自动生成安全快照"
    start = app.index("'restore-auto-backup':")
    seg = app[start:start + 500]
    assert "安全快照" in seg, "从自动备份还原的确认要说明安全快照"
    start = app.index("'restore-sync':")
    seg = app[start:start + 600]
    assert "安全快照" in seg, "云端还原的确认要说明安全快照"
    start = app.index("'trash-purge-all':")
    seg = app[start:start + 600]
    assert "el.dataset.trashCount" in seg and "共 ${count} 个账号" in seg, "清空回收站要显示影响条数"
    acc = (JS / "pages" / "accounts.js").read_text("utf-8")
    assert "data-trash-count" in acc, "回收站卡片要把条数传给按钮"
    assert "trash-purge-all\" data-trash-count" in acc or "trash-purge-all' data-trash-count" in acc or "trash-purge-all" in acc and "data-trash-count" in acc
