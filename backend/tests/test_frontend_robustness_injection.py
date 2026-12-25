"""前端健壮性 · 条目一：平台文本插入 DOM 的注入面（2026-12-25）。

盘点：账号别名 / 平台名 / 签到结果 / 运行日志 / 结果说明等平台可控文本绝大多数经 esc() 转义后进 innerHTML；
少数走 openModal（esc(title)）/ toast（esc(msg)）/ confirm（纯文本）也各自转义。
真实缺口：到期时间 expire_at 在两处未转义拼进 innerHTML（pages/credits.js 到期表格行、pages/dashboard.js 即将过期行）。

前端断言用 node + vm 加载真实页面 JS 调纯函数（没装 node 就跳过，同 test_fe_docs_display_alignment.py）。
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
const ctx = {
  console,
  setTimeout: () => 0, clearTimeout: () => 0, setInterval: () => 0, clearInterval: () => 0,
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {} },
};
if (!process.env.FE_NODOC) {
  ctx.document = {
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {},
    createElement: () => ({ style: {}, setAttribute() {}, appendChild() {}, querySelector: () => ({ addEventListener() {} }) }),
  };
}
ctx.window = ctx;
ctx.globalThis = ctx;
ctx.Icon = () => '';
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || 'ui.js').split(',')) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
ctx.fixture = fixture;
const result = vm.runInContext(fs.readFileSync(process.env.FE_BODY, 'utf8'), ctx, { filename: 'body.js' });
process.stdout.write(JSON.stringify(result));'''


def run_node(tmp_path, load, body, fixture=None, *, no_doc=False):
    if NODE is None:
        pytest.skip("没装 node：前端函数是 JS，跑不了")
    fx = tmp_path / "fixture.json"
    fx.write_text(json.dumps(fixture or {}, ensure_ascii=False), encoding="utf-8")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx),
           "FE_BODY": str(bodyf), "FE_LOAD": load, "FE_NODOC": "1" if no_doc else ""}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_platform_text_is_escaped_in_renderers(tmp_path):
    """compositionBody / runlogLine 这类真实渲染函数，遇到含 <script> 和双引号的平台文本必须转义。"""
    out = run_node(tmp_path, "ui.js,pages/credits.js,pages/runlog.js", r"""
      (() => {
        const hostile = '<script>alert(1)</script>" onmouseover="alert(2)';
        const comp = compositionBody({note: '', accounts: [
          {alias: hostile, platform: 'codearts', supported: false, error: hostile},
          {alias: 'ok', platform: 'codearts', supported: true, ok: true, plan: 'standard',
           active_count: 1, packages_total: 1, remain: 1, size: 2, groups: [{name: hostile, remain: 1}],
           sources: [{label: hostile, remain: 1}]},
        ]});
        const rl = runlogLine({level: 'ERROR', source: hostile, message: hostile, time: hostile});
        return {comp, rl, esc: esc(hostile)};
      })()
    """, {})
    for key in ("comp", "rl", "esc"):
        html = out[key]
        assert "<script>" not in html, f"{key} 里出现了可执行 <script>：{html[:200]}"
        assert 'onmouseover="' not in html, f"{key} 里出现了未转义的属性注入：{html[:200]}"
        assert "&lt;script&gt;" in html, f"{key} 里平台文本没有被转义：{html[:200]}"


def test_expire_at_is_escaped_where_rendered():
    """静态锁定：到期时间（平台回读的 expire_at）在渲染处必须走 esc，不能再裸插 ${x.expire_at}。"""
    cred = (DIST / "js" / "pages" / "credits.js").read_text("utf-8")
    dash = (DIST / "js" / "pages" / "dashboard.js").read_text("utf-8")
    assert "${x.expire_at}" not in cred, "pages/credits.js 里还有未转义的 ${x.expire_at} 进 innerHTML"
    assert "${p.expire_at}" not in cred, "pages/credits.js 里还有未转义的 ${p.expire_at} 进 innerHTML"
    assert "${x.expire_at}" not in dash, "pages/dashboard.js 里还有未转义的 ${x.expire_at} 进 innerHTML"
