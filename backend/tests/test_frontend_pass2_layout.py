"""前端第二轮 · 条目二（长文本与极端内容）与条目三（窄屏 / 小窗口可用性）。

- CSS 断言：app.css 里截断 / 换行 / 媒体查询规则真实存在（不依赖截图）。
- JS 断言：账号列表长别名带 title（可读全称且已转义）。
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
CSS = (DIST / "css" / "app.css").read_text("utf-8")
NODE = shutil.which("node")


def _rule_bodies(selector):
    return re.findall(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)


def _has_prop(selector, needle):
    return any(needle in body for body in _rule_bodies(selector))


def _media_block(width):
    """取出 @media (max-width:Npx){...} 的完整块内容（支持嵌套花括号）。"""
    head = "@media (max-width:%s){" % width
    idx = CSS.find(head)
    assert idx >= 0, "缺少 @media (max-width:%s) 断点" % width
    start = idx + len(head)
    depth = 1
    i = start
    while i < len(CSS) and depth:
        if CSS[i] == "{":
            depth += 1
        elif CSS[i] == "}":
            depth -= 1
        i += 1
    return CSS[start:i - 1]


def _media_blocks(width):
    head = "@media (max-width:%s){" % width
    blocks, pos = [], 0
    while True:
        idx = CSS.find(head, pos)
        if idx < 0:
            return blocks
        start = idx + len(head)
        depth, i = 1, start
        while i < len(CSS) and depth:
            if CSS[i] == "{":
                depth += 1
            elif CSS[i] == "}":
                depth -= 1
            i += 1
        blocks.append(CSS[start:i - 1])
        pos = i


def test_long_text_rules_present_in_css():
    # 账号表格的别名 / 副标题：与 .cell-inline 一样截断省略，不能把列撑破
    body = " ".join(_rule_bodies(".cell-person b") + _rule_bodies(".cell-person b,.cell-person small"))
    assert "text-overflow:ellipsis" in body, "账号表格别名要截断省略"
    assert "max-width:" in body or ".cell-person b" in CSS and "max-width" in CSS, "账号列要有宽度上限"
    small = " ".join(_rule_bodies(".cell-person small") + _rule_bodies(".cell-person b,.cell-person small"))
    assert "text-overflow:ellipsis" in small, "账号表格副标题也要截断"
    # 弹窗标题：长别名要能换行，关闭按钮不能被挤出去
    assert _has_prop(".modal-h h3", "overflow-wrap:anywhere"), "弹窗标题长文本要折行"
    assert _has_prop(".modal-h h3", "min-width:0"), "弹窗标题要允许收缩"
    assert _has_prop(".modal-h .icon-btn", "flex:none"), "关闭按钮不能被长标题挤走"
    # 任务名：长任务名换行，不能撑破任务行
    assert _has_prop(".task-name", "flex-wrap:wrap"), "任务名要允许换行"
    first = _has_prop(".task-name>:first-child", "overflow-wrap:anywhere") or _has_prop(".task-name>span:first-child", "overflow-wrap:anywhere")
    assert first, "任务名首个子项要能断词"
    # 提示条 / 空态 / 列表行说明：长无空格串（URL、trace、路径）要折行
    assert _has_prop(".empty", "overflow-wrap:anywhere"), "空态提示里的长错误文本要折行"
    assert _has_prop(".toast", "overflow-wrap:anywhere"), "toast 里的长错误文本要折行"
    assert _has_prop(".toast .icon", "flex:none"), "toast 图标不应被文字挤压"
    assert _has_prop(".row-main small", "overflow-wrap:anywhere"), "列表行说明里的长串要折行"


def test_narrow_screen_css_rules():
    b1180 = _media_blocks("1180px")
    assert b1180, "缺少 1180 断点"
    joined = "\n".join(b1180)
    assert re.search(r"\.cr-hero\s*\{[^}]*grid-template-columns:repeat\(2,minmax\(0,1fr\)\)", joined), \
        "1024 窄窗下积分中心四张指标卡要提前降为两列"
    assert re.search(r"\.card-h\s*\{[^}]*flex-wrap:wrap", joined), "卡片头要在窄窗下换行，不把按钮挤出去"
    assert re.search(r"\.card-hint\s*\{[^}]*white-space:normal", joined), "卡片提示文案在窄窗下可折行"
    assert re.search(r"\.card-h-actions\s*\{[^}]*flex-wrap:wrap", joined), "卡片头操作区要能换行"
    # cr-hero 新断点必须写在基础规则之后，否则会被后面的基础规则盖掉
    base_idx = CSS.find(".cr-hero{")
    assert base_idx >= 0
    assert CSS.find("@media (max-width:1180px){.cr-hero") > base_idx or \
        any(".cr-hero" in b for b in b1180), "1180 断点里的 .cr-hero 规则必须位于基础规则之后"

    b860 = "\n".join(_media_blocks("860px"))
    assert re.search(r"\.topbar\s*\{[^}]*flex-wrap:wrap", b860), "768 宽度下顶栏要能换行"
    assert re.search(r"\.topbar h1\s*\{[^}]*text-overflow:ellipsis", b860), "顶栏标题要省略而不是撑破"
    assert re.search(r"\.actions\s*\{[^}]*flex-wrap:wrap", b860), "顶栏按钮组要能换行"


def test_existing_table_scroll_and_sidebar_collapse_kept():
    wrap = " ".join(_rule_bodies(".table-wrap"))
    assert "overflow-x:auto" in wrap, "表格横向滚动不能丢"
    b860 = "\n".join(_media_blocks("860px"))
    assert ".sidebar{width:64px" in b860.replace(" ", ""), "860 以下侧栏收成图标栏"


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


def test_accounts_row_long_alias_has_title_and_stays_escaped(tmp_path):
    alias = '超长别名😀"<img src=x onerror=1>' + '很长' * 30
    fixture = {"alias": alias}
    body = r'''
(async () => {
  globalThis.canUseHost = () => true;
  const acct = { id: 7, alias: fixture.alias, platform: 'demo', platform_name: '演示平台', status: 'active',
    today_state: 'todo', today_state_text: '今日未签', success_list: [], fail_list: [],
    total_days: 3, streak_days: 1, streak_source: '', points_before: 1, points_after: 2,
    today_gained: 0, tier: 'none', real: false, tags: [], group_name: '', username: 'u' };
  globalThis.API = {
    accounts: async () => [acct],
    accountGroups: async () => ({ groups: [], tags: [] }),
    trashList: async () => [],
    capabilities: async () => null,
  };
  const out = await pageAccounts();
  return { html: typeof out === 'string' ? out : out.html };
})()
'''
    out = run_node(tmp_path, "ui.js,pages/accounts.js", body, fixture)
    html = out["html"]
    assert 'title="超长别名😀&quot;&lt;img src=x onerror=1&gt;' in html, \
        "账号列表 / 卡片里的别名被截断时要带 title 显示全称，且安全转义"
    assert "<img src=x onerror=1>" not in html, "别名里的 HTML 不得原样注入"
