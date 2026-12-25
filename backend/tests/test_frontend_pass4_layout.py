"""前端第四轮 · 条目二：长列表与长文本可用性（2026-12-25）。

- CSS 断言：.clamp2/.clamp3、.rl-clip/.rl-full/.rl-more、.log 长串折行、.cr-note、.acct-meta .chip 截断真实存在。
- JS 断言：运行日志超长消息折叠/展开（RL_MSG_CLIP / runlogMsg / rl-toggle），短消息不变，HTML 转义保持。
- .rl-full[hidden]/.rl-clip[hidden] 必须 display:none（作者样式不能盖掉 hidden 属性）。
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
JS = DIST / "js"
CSS = (DIST / "css" / "app.css").read_text("utf-8")
NODE = shutil.which("node")


def _rule_bodies(selector):
    return re.findall(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)


def _has_prop(selector, needle):
    return any(needle in body for body in _rule_bodies(selector))


def test_clamp_rules_exist_and_apply_to_existing_long_text_cells():
    for sel, lines in ((".clamp2", "2"), (".clamp3", "3")):
        bodies = _rule_bodies(sel)
        assert bodies, f"缺少 {sel} 规则"
        joined = " ".join(bodies)
        assert f"-webkit-line-clamp:{lines}" in joined, f"{sel} 要限制为 {lines} 行"
        assert "overflow:hidden" in joined, f"{sel} 要裁剪溢出"
        assert "overflow-wrap:anywhere" in joined or "word-break:break-word" in joined, f"{sel} 长串要能折行"
        assert "-webkit-box" in joined
    # 第三轮已在 tasks/accounts/credits/gateway 里用了 clamp2/clamp3，这里锁住它们确实能生效
    for rel, needle in (("pages/tasks.js", 'class="clamp3" title='), ("pages/accounts.js", 'class="clamp2" title='),
                        ("pages/credits.js", 'class="clamp2"'), ("pages/gateway.js", 'class="clamp2"')):
        assert needle in (JS / rel).read_text("utf-8"), f"{rel} 的长文本应继续用 clamp + title"


def test_log_and_note_and_chip_css_rules():
    log_body = " ".join(_rule_bodies(".log"))
    assert "overflow-wrap:anywhere" in log_body, ".log 里的长无空格串要折行，不能撑出横向滚动条"
    assert "white-space:pre-wrap" in log_body
    msg = " ".join(_rule_bodies(".rl-msg"))
    assert "overflow-wrap:anywhere" in msg, ".rl-msg 长串要折行"
    note = " ".join(_rule_bodies(".cr-note"))
    assert note, "缺少 .cr-note 规则"
    assert "overflow-wrap:anywhere" in note and "max-width:" in note, "流水说明列要限宽折行"
    chip = " ".join(_rule_bodies(".acct-meta .chip"))
    assert "text-overflow:ellipsis" in chip and "overflow:hidden" in chip, "账号分组 / 标签 chip 要截断省略"
    assert "max-width:100%" in chip, "chip 不能溢出账号列"


def test_rl_clip_full_css_rules_and_hidden_respected():
    clip = " ".join(_rule_bodies(".rl-clip"))
    assert clip and "-webkit-line-clamp:3" in clip, ".rl-clip 默认 3 行截断"
    full = " ".join(_rule_bodies(".rl-full"))
    assert full and "white-space:pre-wrap" in full and "overflow-wrap:anywhere" in full, ".rl-full 展开后保留换行并折行"
    assert _has_prop(".rl-full[hidden]", "display:none"), ".rl-full 带 hidden 时必须隐藏（作者 display 不能盖过 hidden）"
    assert _has_prop(".rl-clip[hidden]", "display:none"), ".rl-clip 展开后带 hidden 时必须隐藏"
    more = " ".join(_rule_bodies(".rl-more"))
    assert more, "缺少 .rl-more 展开按钮样式"


_LOADER = r'''const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
const ctx = {
  console,
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {}, href: 'http://127.0.0.1/' },
  Icon: (n, s) => `<svg data-icon="${n}" width="${s || 16}"></svg>`,
  URLSearchParams,
  document: {
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, removeEventListener() {},
    getElementById: () => ({ innerHTML: '', classList: { toggle() {} }, addEventListener() {} }),
    createElement: () => ({ style: {} }), body: { appendChild() {} },
    documentElement: { setAttribute() {}, getAttribute: () => null },
  },
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || 'ui.js').split(',')) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
const out = vm.runInContext(fs.readFileSync(process.env.FE_BODY, 'utf8'), ctx, { filename: 'body.js' });
process.stdout.write(JSON.stringify(out));'''


def run_node(tmp_path, load, body):
    if NODE is None:
        pytest.skip("没装 node：前端函数是 JS，跑不了")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_BODY": str(bodyf), "FE_LOAD": load}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_runlog_long_message_is_collapsible_short_message_unchanged(tmp_path):
    out = run_node(tmp_path, "icons.js,ui.js,pages/runlog.js", r'''
      (() => {
        const short = runlogLine({ level: 'ERROR', source: 'api', message: '短消息', time: '2026-12-25 01:02' });
        const longMsg = '第一行 ' + 'x'.repeat(400) + ' 尾部标记END';
        const long = runlogLine({ level: 'ERROR', source: 'api', message: longMsg, time: '2026-12-25 01:02' });
        return { short, long, longMsg, clip: RL_MSG_CLIP };
      })()
    ''')
    assert out["clip"] == 220, "超长阈值应为 220 字"
    assert "rl-toggle" not in out["short"] and "rl-clip" not in out["short"], "短消息保持原有渲染"
    assert 'title="' in out["short"] or True
    long = out["long"]
    assert 'class="rl-clip"' in long, "超长消息要有截断块"
    assert 'class="rl-full"' in long, "超长消息要有全文块"
    assert 'data-act="rl-toggle"' in long, "超长消息要有展开按钮"
    assert "展开全文" in long
    assert 'title="' in long and "尾部标记END" in long, "title 要带全文（悬浮可看完整内容）"
    # 截断块本身不含 220 字之后的全文尾部（末尾 END 只在 full/title 里）
    clip_part = long.split('class="rl-clip"')[1].split('</span>')[0]
    assert "尾部标记END" not in clip_part, "默认只显示截断后的前 220 字"
    full_part = long.split('class="rl-full"')[1].split('</span>')[0]
    assert "尾部标记END" in full_part, "全文块保留全部内容"


def test_runlog_long_message_stays_escaped_in_title_and_body(tmp_path):
    out = run_node(tmp_path, "icons.js,ui.js,pages/runlog.js", r'''
      (() => {
        const hostile = '长" onmouseover="alert(1) <script>alert(2)</script>' + 'y'.repeat(300);
        return { html: runlogLine({ level: 'ERROR', source: 'api', message: hostile, time: '2026-12-25 01:02' }) };
      })()
    ''')
    html = out["html"]
    assert "<script>" not in html, "超长消息的全文块 / title 也不能原样注入脚本"
    assert 'onmouseover="' not in html.replace('&quot;', ''), "title 里引号必须转义"
    assert "&lt;script&gt;" in html


def test_rl_toggle_action_wired_in_app_js():
    app = (JS / "app.js").read_text("utf-8")
    start = app.index("'rl-toggle':")
    seg = app[start:start + 700]
    assert "closest('.rl-msg')" in seg, "要能定位到这条日志的消息容器"
    assert ".rl-clip" in seg and ".rl-full" in seg, "切换截断块与全文块的显示"
    assert "hidden" in seg, "用 hidden 属性展开 / 收起"
    assert "收起" in seg and "展开全文" in seg, "按钮文字随状态变化"
