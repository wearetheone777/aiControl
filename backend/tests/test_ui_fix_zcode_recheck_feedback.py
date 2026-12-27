"""界面六处问题之三：ZCode「重新检查」无任何反馈，时间只精确到分钟。

上一批：点「重新检查」→ 接口 200、界面时间 04:20（分钟级），同一分钟内连点看起来完全没反应。
这里钉住：成功给一条明确的 toast（带秒级时刻），失败也有失败提示；卡片上的「检查于」精确到秒。
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")

LOADER = r'''const fs = require('fs'), path = require('path'), vm = require('vm');
const dist = process.env.FE_DIST, fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));
function makeNode(id) {
  return { id, innerHTML: '', textContent: '', className: '', disabled: false, dataset: {}, offsetWidth: 0,
    classList: { add() {}, remove() {}, toggle() {} },
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, appendChild() {}, remove() {},
    click() {}, focus() {}, select() {}, setAttribute() {}, getAttribute: () => null, firstElementChild: null };
}
const nodes = {};
const nodeFor = id => nodes[id] || (nodes[id] = makeNode(id));
const ctx = {
  console, URL, URLSearchParams, Date, JSON, Math, Number, String, Object, Array, Promise, Error,
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {}, href: 'http://127.0.0.1/', search: '', hash: '' },
  history: { replaceState() {} },
  Icon: () => '',
  document: {
    activeElement: null,
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, removeEventListener() {},
    getElementById: id => nodeFor(id), createElement: () => makeNode('el'), body: { appendChild() {} },
  },
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || 'ui.js').split(',')) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
ctx.fixture = fixture;
const out = vm.runInContext(fs.readFileSync(process.env.FE_BODY, 'utf8'), ctx, { filename: 'body.js' });
Promise.resolve(out).then(v => process.stdout.write(JSON.stringify(v)), e => { console.error(e && e.stack || e); process.exit(1); });'''

ALIGN = {"state": "misaligned", "family": "zai", "plan": "start-plan", "provider_id": "account:zai-start-plan",
         "expected": "start-plan", "actual": "individual-coding-plan", "checked_at": "2026-12-28T04:21:33",
         "note": "", "expected_available": True, "expected_available_state": "enabled"}
CLIENT = {"key": "zcode", "name": "ZCode", "provider_alignment": ALIGN}
# 对齐块要读标签表与词条表（对齐状态名、下一步文案），和真实页面同一套脚本顺序
LOAD = "ui.js,labels.js,i18n.js,pages/switcher.js"


def run_node(tmp_path, load, body, fixture=None):
    fx = tmp_path / "fixture.json"
    fx.write_text(json.dumps(fixture or {}, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "loader.js").write_text(LOADER, encoding="utf-8")
    (tmp_path / "body.js").write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx),
           "FE_BODY": str(tmp_path / "body.js"), "FE_LOAD": load}
    out = subprocess.run([NODE, str(tmp_path / "loader.js")], capture_output=True, text=True,
                         encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


BODY = """
(async () => {
  const fixture = globalThis.fixture;
  const toasts = [];
  let rendered = 0;
  globalThis.toast = (m, t) => toasts.push({ m, t: t || 'ok' });
  globalThis.render = async () => { rendered += 1; };
  globalThis.current = 'switcher';
  globalThis.API = { switcherZcodeAlignment: async () => {
    if (fixture.fail) throw new Error('接口 500');
    return fixture.align;
  } };
  const btn = { innerHTML: '重新检查', disabled: false };
  await swZcodeRecheck(btn);
  return { toasts, rendered, html: swAlignBlock(fixture.client) };
})()
"""


def test_recheck_gives_success_feedback_with_second_precision(tmp_path):
    out = run_node(tmp_path, LOAD, BODY, {"align": ALIGN, "client": CLIENT})
    assert out["toasts"], "重新检查成功后必须有反馈，不能什么都不提示"
    toast = out["toasts"][0]
    assert toast["t"] == "ok" and "已重新检查" in toast["m"]
    assert "04:21:33" in toast["m"], "提示里要带秒级时刻，同一分钟内连点才看得出变化"
    assert out["rendered"] == 1, "拿到新结果后要重画页面"
    # 卡片上的「检查于」同样要到秒
    stamp = re.search(r"data-i18n-skip>([^<]*)</span>", out["html"])
    assert stamp and stamp.group(1) == "2026-12-28 04:21:33", "「检查于」要精确到秒，不能只到分钟"


def test_recheck_failure_is_reported_as_failure(tmp_path):
    out = run_node(tmp_path, LOAD, BODY, {"fail": True, "client": CLIENT})
    assert out["toasts"] and out["toasts"][0]["t"] == "err"
    assert "重新检查失败" in out["toasts"][0]["m"] and "接口 500" in out["toasts"][0]["m"]
    assert out["rendered"] == 0, "失败时不要假装刷新过"
