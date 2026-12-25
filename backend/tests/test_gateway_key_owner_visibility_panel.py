"""网关 Key 归属可见性 · 条目 2/3：面板展示归属与审计动作文案。

先复现（改前）：
- `gatewayKeys()` 只渲染 label / hint / 配额，即使数据里有 owner 也一个字都不显示，
  无主 Key 与正常 Key 外观完全一致（node + vm 真实执行页面函数，断言输出的 DOM 串）；
- 审计页 `adminAuditCard()` 直接渲染 `l.action`，`gateway_keys_owner_adopt_admin` /
  `legacy_orphan_backfill` / `legacy_orphan_backfill_failed` 只有动作码，中英文都没有可读名。

改后：属主显示用户名，「归属缺失」有徽标，三个审计动作有中文名 + 英文文案。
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
const ctx = {
  console,
  setTimeout: () => 0, clearTimeout: () => 0, setInterval: () => 0, clearInterval: () => 0,
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {} },
  // 面板的公共工具（真实实现散在 ui.js / app.js，这里给最小等价物）
  esc: s => String(s == null ? '' : s).replace(/[&<>"]/g,
    c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])),
  tag: (tone, text) => '<span class="tag ' + tone + '">' + text + '</span>',
  fmtDT: v => String(v || ''),
  Icon: () => '',
  emptyBlock: t => '<p class="empty">' + t + '</p>',
  emptyRow: () => '',
  retryBlock: () => '',
  avatar: () => '',
  toast: () => {},
  withLoading: (btn, fn) => fn(),
  openModal: () => {},
  renderChart: () => {},
  API: {},
  AUTH: { user: { role: 'admin', id: 1 } },
  canUseAdminApi: () => true,
  document: { querySelector: () => null, querySelectorAll: () => [], getElementById: () => null },
};
ctx.window = ctx;
ctx.globalThis = ctx;
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || '').split(',').filter(Boolean)) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
const body = fs.readFileSync(process.env.FE_BODY, 'utf8');
const result = vm.runInContext('(function(){' + body + '\n})()', ctx, { filename: 'body.js' });
process.stdout.write(JSON.stringify(result));'''


def run_node(tmp_path, load, body):
    if NODE is None:
        pytest.skip("没装 node：前端函数是 JS，跑不了")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_LOAD": load, "FE_BODY": str(bodyf)}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _key(**over):
    """一条网关 Key 的面板渲染数据（默认是「已归属给 alice」的普通子 Key）。"""
    row = {"id": 1, "label": "本机 Claude Code", "kind": "sub", "hint": "aic-gw-abcd…wxyz",
           "enabled": True, "daily_limit": 0, "allow_accounts": [], "models": [], "pool_scope": [],
           "expires_at": None, "expired": False, "total_limit": 0, "created_at": "2026-12-25 10:00:00",
           "last_used": None, "master": False,
           "owner_id": 3, "owner_name": "alice", "owner_missing": False}
    row.update(over)
    return row


def _render_keys(tmp_path, keys):
    body = "const keys = " + json.dumps(keys, ensure_ascii=False) + ";\nreturn gatewayKeys(keys);"
    return run_node(tmp_path, "pages/gateway.js", body)


def test_key_list_shows_owner_name(tmp_path):
    """管理员要在 Key 列表里看到用户名，才谈得上「知道这条 Key 是谁的」。"""
    html = _render_keys(tmp_path, [_key()])

    assert "alice" in html
    assert "归属" in html
    assert "归属缺失" not in html


def test_key_list_flags_missing_owner(tmp_path):
    """无主 Key 与正常 Key 必须能区分：缺失徽标 + 一条说明为什么不能用。"""
    html = _render_keys(tmp_path, [_key(owner_id=0, owner_name=None, owner_missing=True)])

    assert "归属缺失" in html
    assert "missing_owner" in html          # 说明里点出网关侧的实际后果
    assert "alice" not in html


def test_key_list_single_mode_has_no_owner_markup(tmp_path):
    """single 模式后端不下发 owner 字段：面板外观必须与改动前一致（不出现任何归属标记）。"""
    plain = {k: v for k, v in _key().items() if k not in ("owner_id", "owner_name", "owner_missing")}
    html = _render_keys(tmp_path, [plain])

    assert "归属" not in html
    assert "归属缺失" not in html


AUDIT_ACTIONS = [
    ("gateway_keys_owner_adopt_admin", "网关 Key 归属回填（归给管理员）"),
    ("legacy_orphan_backfill", "存量无主行回填"),
    ("legacy_orphan_backfill_failed", "存量无主行回填失败"),
]


@pytest.mark.parametrize("action,label", AUDIT_ACTIONS)
def test_audit_row_shows_readable_action_label(tmp_path, action, label):
    """审计页不能只给动作码：三个归属相关动作都要有中文可读名，动作码留着便于按码筛选。"""
    body = ("const html = adminAuditCard([{ts: '2026-12-25 10:00:00', username: 'system', action: "
            + json.dumps(action) + ", detail: '{\"count\": 1}', ip: ''}], 1);\nreturn html;")
    html = run_node(tmp_path, "pages/admin.js", body)

    assert label in html
    assert action in html                     # 动作码保留，仍可按码搜


def test_audit_action_labels_have_english(tmp_path):
    """中英都要有：字典里三个可读名都能翻成英文（不出现中文兜底）。"""
    body = ("const d = (window.AIC_I18N_EN || {}).exact || {};\n"
            "const labels = " + json.dumps([label for _a, label in AUDIT_ACTIONS], ensure_ascii=False) + ";\n"
            "return labels.map(l => ({ zh: l, en: d[l] || null }));")
    pairs = run_node(tmp_path, "i18n-en.js", body)

    for item in pairs:
        assert item["en"], item["zh"] + " 没有英文文案"
        assert not any("\u4e00" <= ch <= "\u9fff" for ch in item["en"]), item["en"]
