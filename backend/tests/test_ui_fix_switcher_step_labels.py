"""界面六处问题之二：预检 / 切换步骤名未翻译（界面上直接显示「预检 info」「预检 ok」）。

根因：switcher.js 只给 stage 做了中文映射，status 直接把后端 code 塞进 tag 的文本里。
这里钉住：状态码也走中文标签表，没登记的 code 走统一兜底，不把英文代码丢给用户；
而且这些新词条在英文字典里都有对应条目（中英都得齐）。
"""
import json
import os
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


def test_step_status_codes_are_labelled_in_chinese_not_raw_codes(tmp_path):
    body = """
(() => {
  const steps = [
    { stage: 'precheck', status: 'info', message: '只读检查通过' },
    { stage: 'verify', status: 'ok', message: '身份一致' },
    { stage: 'mystery', status: 'bogus', message: '演示' },
  ];
  return { html: swStepList(steps) };
})()
"""
    html = run_node(tmp_path, "ui.js,pages/switcher.js", body)["html"]
    # info / ok 都要有中文词，不能再是英文代码
    assert "预检" in html and "提示" in html, html
    assert "校验身份" in html and "通过" in html, html
    assert ">info<" not in html and ">ok<" not in html and "bogus" not in html, html
    # 没登记的 stage / status 走统一兜底
    assert "未知步骤" in html and "未知状态" in html, html


def test_step_label_words_have_english_entries(tmp_path):
    words = ["通过", "提示", "未知步骤", "预检", "校验身份", "进行中", "警告", "失败", "未知状态"]
    body = """
(() => {
  const D = window.AIC_I18N_EN; const { t } = window.AIC_I18N_CORE;
  const keys = %s; const out = {};
  for (const k of keys) out[k] = { has: Object.prototype.hasOwnProperty.call(D.exact, k), tr: t(k) };
  return out;
})()
""" % json.dumps(words, ensure_ascii=False)
    out = run_node(tmp_path, "i18n-en.js,i18n.js", body)
    for word in words:
        assert out[word]["has"], f"英文字典里缺词条：{word}"
        assert out[word]["tr"] != word, f"词条没翻成英文：{word}"
