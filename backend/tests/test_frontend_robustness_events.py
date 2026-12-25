"""前端健壮性 · 条目四：重复渲染的事件重复绑定（2026-12-25）。

查证结论（查证但不成立）：
- pages/checkins.js 的 click / change / input 是模块顶层 document.addEventListener（脚本加载时一次），
  页面内重复 render 只换 innerHTML，不重新注册；
- pages/accounts.js 自身没有任何 addEventListener，动作走 app.js 模块顶层一次性委托；
- pages/lottery.js 的 window resize 已用 window._aicOfficialFit 标记位保证只绑一次（正面样例）。
本文件用静态断言 + 动态计数锁定以上事实，防止以后回退成每次渲染都 re-bind。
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


_SCRIPT = r'''const fs = require('fs'), vm = require('vm'), path = require('path');
const dist = process.env.FE_DIST;
const listeners = [];
const document = {
  addEventListener: (t) => { listeners.push(t); },
  querySelector: () => null, querySelectorAll: () => [],
  createElement: () => ({ style: {}, setAttribute() {}, appendChild() {}, querySelector: () => ({ addEventListener() {} }) }),
};
const ctx = { console, setTimeout: () => 0, clearTimeout: () => 0, setInterval: () => 0, clearInterval: () => 0,
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} }, navigator: { language: 'zh-CN' }, document };
ctx.window = ctx; ctx.globalThis = ctx; ctx.Icon = () => '';
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(dist, 'js', 'pages', 'checkins.js'), 'utf8'), ctx, { filename: 'checkins.js' });
process.stdout.write(JSON.stringify({ total: listeners.length, listeners }));'''


def test_accounts_has_no_inline_listeners():
    acc = (DIST / "js" / "pages" / "accounts.js").read_text("utf-8")
    assert "addEventListener" not in acc, "accounts.js 不应自己注册事件（走 app.js 顶层委托），否则重复渲染会重复绑定"


def test_checkins_listens_once_at_module_scope():
    chk = (DIST / "js" / "pages" / "checkins.js").read_text("utf-8")
    total = chk.count("addEventListener")
    delegated = chk.count("document.addEventListener")
    assert total == delegated, f"checkins.js 有 {total - delegated} 处非顶层 addEventListener，重复渲染可能重复绑定"


def test_lottery_resize_is_guarded():
    lot = (DIST / "js" / "pages" / "lottery.js").read_text("utf-8")
    assert "window._aicOfficialFit" in lot, "lottery 的 resize 监听要用标记位保证只绑一次"


def test_checkins_registers_exactly_three_delegates(tmp_path):
    if NODE is None:
        pytest.skip("没装 node：前端函数是 JS，跑不了")
    script = tmp_path / "run.js"
    script.write_text(_SCRIPT, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST)}
    out = subprocess.run([NODE, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout)
    assert data["total"] == 3, f"checkins.js 加载时应只在模块顶层注册 3 个 document 监听，实际 {data['total']}"
    assert set(data["listeners"]) == {"click", "change", "input"}, data["listeners"]
