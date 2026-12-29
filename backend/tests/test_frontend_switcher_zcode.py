"""ZCode 冷切换：面板真正消费 spec 的字段 + 只算不切的预检弹窗。

用 node + vm 真跑 frontend/dist/js/pages/switcher.js（和其它前端测试同一套夹具），不连后端、不碰任何客户端文件：
API 全部是桩，弹窗函数换成会记录的桩。四件事：
- ZCode 卡片按 requires_stopped / auto_accounts 说正确的话（不说「登录过的账号会自动出现」，不替用户关客户端）；
- 每个可切换的账号旁有「预检」：弹窗展示将要改写的 5 个文件、目标账号、当前登录、不会被碰的会话库；
  预检只调 /api/switcher/preflight，绝不调切换接口；
- 预检弹窗里点「确认切换」才真的切，而且只切一次；
- 新增的界面文案在英文字典里都有条目（i18n 守门：不能有死条目、不能漏翻）。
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

pytestmark = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")

UID_A = "11111111-2222-4333-8444-555555555555"
UID_B = "66666666-7777-4888-8999-aaaaaaaaaaaa"
NAME = "ZCode 智谱（GLM / Z.ai 桌面端）"
SWITCH_FILES = ["credentials.json", "config.json", "provider_config.json", "telemetry-state.json"]
MERGE_KEYS = ["providerFamilyDomain", "providerFamilyDomainUpdatedAt", "modelProviderFamilyModes",
              "modelProviderFamilySelectedKeys"]

_LOADER = r'''const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
const fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));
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
  MutationObserver: function () { this.observe = function () {}; this.disconnect = function () {}; },
  requestAnimationFrame: () => 0,
  location: { reload() {}, href: 'http://127.0.0.1/', search: '', hash: '' },
  history: { replaceState() {} },
  Icon: () => '',
  document: {
    documentElement: { lang: '', dataset: {} }, readyState: 'complete',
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
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx), "FE_BODY": str(bodyf), "FE_LOAD": load}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


# ---------------------------------------------------------------- 夹具数据（和 /api/switcher/clients、/preflight 的返回同形）

def _row(uid, **patch):
    row = {"uid": uid, "name": uid, "active": False, "marked": False, "in_client": False, "has_cookies": True,
           "has_snapshot": True, "has_credential": False, "source": "已建档快照", "files": 4,
           "saved_at": "2026-12-27T12:00:00", "probed_uid": uid, "account": None,
           "can_switch": True, "can_bind": True}
    row.update(patch)
    return row


ZCODE = {"key": "zcode", "name": NAME, "edition": "cn", "layout": "multifile", "platforms": ["zcode"],
         "installed": True, "exe": "C:/fake/ZCode.exe", "version": "", "running": False,
         "live_dir": "C:/fake/home/.zcode/v2", "note": "切号只碰四个文件", "reference": "",
         "requires_stopped": True, "switch_files": SWITCH_FILES, "merge_files": ["setting.json"],
         "never_touch": ["cli/db/db.sqlite", "v2/tasks-index.sqlite"], "auto_accounts": False,
         "current": {"uid": UID_A, "logged_in": True, "message": "已读取 credentials.json"},
         "marker": UID_A, "slots": [], "profiles": [], "accounts": [_row(UID_B)]}

WARM = {"key": "trae_cn", "name": "Trae 国内版 IDE", "edition": "cn", "layout": "icube", "platforms": ["trae"],
        "installed": True, "exe": "C:/fake/Trae.exe", "version": "", "running": True,
        "live_dir": "C:/fake/trae", "note": "", "reference": "",
        "requires_stopped": False, "switch_files": ["User/globalStorage/storage.json"], "merge_files": [],
        "never_touch": [], "auto_accounts": True,
        "current": {"uid": UID_A, "logged_in": True, "message": "已读取 storage.json"},
        "marker": UID_A, "slots": [], "profiles": [], "accounts": [_row(UID_B, in_client=True)]}

PLAN_READY = {
    "ok": True, "ready": True, "code": "", "message": f"可以切换到账号 {UID_B}：改写 5 个文件，会话库不动",
    "client": {"key": "zcode", "name": NAME, "installed": True, "running": False, "requires_stopped": True,
               "live_dir": "C:/fake/home/.zcode/v2"},
    "target": {"uid": UID_B, "name": UID_B, "snapshot": {"exists": True, "generations": ["current", ".bak"], "files": 4,
                                                           "saved_at": "2026-12-27T12:00:00", "probed_uid": UID_B},
               "in_client": False, "restore": "snapshot", "bound_account": None},
    "current": {"uid": UID_A, "logged_in": True, "message": "已读取 credentials.json", "marker": UID_A,
                "matches_marker": True},
    "files": [{"path": name, "mode": "replace", "in_snapshot": True, "in_live": True} for name in SWITCH_FILES]
             + [{"path": "setting.json", "mode": "merge", "in_snapshot": False, "in_live": True, "keys": MERGE_KEYS}],
    "untouched": [{"path": "cli/db/db.sqlite", "abs": "C:/fake/home/.zcode/cli/db/db.sqlite", "exists": True,
                   "size": 20480, "mtime_ns": 1798700000000000000},
                  {"path": "v2/tasks-index.sqlite", "abs": "C:/fake/home/.zcode/v2/tasks-index.sqlite", "exists": True,
                   "size": 4096, "mtime_ns": 1798700000000000000}],
    "steps": [{"stage": "precheck", "status": "ok", "message": "账号 已有快照，可以直接切换"}],
    "warnings": [],
}

PLAN_BLOCKED = {**PLAN_READY, "ready": False, "code": "client_running",
                "message": "客户端正在运行，请先退出客户端后再切换"}

# 本批新增 / 改动的界面文案 → 英文。字典里必须一一对应（i18n 守门：既不能漏翻，也不能留下死条目）
NEW_ENTRIES = {
    "冷切换": "Cold switch",
    "这类客户端不替你关闭：切换或建档前请先完全退出它，否则会被拒绝。":
        "This client is never closed for you: fully quit it before switching or saving a snapshot, or the request is refused.",
    "切换会改写：": "Rewritten by a switch: ",
    "只动指定键的文件：": "Files where only specific keys change: ",
    "不会碰的文件：": "Files never touched: ",
    "先在客户端登录并完全退出，再点「为当前账号建档」":
        "Sign in to the account in the client, fully quit it, then click “Snapshot current account”",
    "还没有可切换的账号：这个客户端的登录态不能自动识别。先在客户端里登录账号并完全退出，再点「为当前账号建档」，每个账号建一次档":
        "No switchable accounts yet: this client’s saved sessions can’t be detected automatically. Sign in to an "
        "account in the client, fully quit it, then click “Snapshot current account” — once per account",
    "冷切换客户端怎么用": "How cold-switch clients work",
    "ZCode 这类客户端切换时必须先完全退出：它启动后会把内存里的登录写回文件。先在客户端里登录账号并完全退出，点「为当前账号建档」；每个账号建一次档，之后在这里切换。点账号旁的「预检」可以先看清会改写哪些文件。":
        "Clients like ZCode must be fully quit before switching: once started, they write the in-memory session back "
        "to disk. Sign in to an account in the client, fully quit it and click “Snapshot current account”; do this once "
        "per account, then switch here. Click “Pre-check” next to an account to see which files would be rewritten.",
    "切换预检（只算不切）": "Switch preview (nothing is changed)",
    "可以切换。点「确认切换」才会真的改写文件。":
        "Ready to switch. Nothing is rewritten until you click “Switch now”.",
    "现在不能切换": "Cannot switch right now",
    "目标账号": "Target account",
    "与面板标记不一致，切换时不会回写账号槽":
        "Differs from the panel marker; the account snapshot will not be rewritten when switching",
    "将要改写的文件": "Files that will be rewritten",
    "整份替换 = 用快照覆盖这个文件；键级合并 = 只改列出的键，其它偏好保留":
        "Replace = the snapshot overwrites the file; merge = only the listed keys change, other preferences stay",
    "文件": "File",
    "方式": "Method",
    "快照里": "In snapshot",
    "整份替换": "Replace whole file",
    "键级合并": "Merge keys",
    "不在快照里": "Not in snapshot",
    "不会被碰的文件": "Files that are never touched",
    "会话库与任务索引不在任何改写清单里：切换前后的字节数与修改时间应保持一致":
        "The session store and task index are not in any rewrite list: their size and modification time should be "
        "identical before and after",
    "确认切换": "Switch now",
    "没有检出可切换的客户端（Trae / WorkBuddy / CodeBuddy / Qoder / 豆包 / 百度搭子 / ZCode）":
        "No switchable clients found (Trae / WorkBuddy / CodeBuddy / Qoder / Doubao / Baidu DuMate / ZCode)",
}


# ---------------------------------------------------------------- 1 卡片：按客户端能力说正确的话

_CARD = r"""
(async () => ({ html: swClientCard(fixture) }))()
"""


def _card(tmp_path, client):
    return run_node(tmp_path, "i18n-en.js,i18n.js,ui.js,pages/switcher.js", _CARD, client)["html"]


def test_zcode_card_explains_cold_switch_and_offers_precheck(tmp_path):
    html = _card(tmp_path, ZCODE)
    assert "冷切换" in html and "不替你关闭" in html
    # 不能对 ZCode 说「登录过的账号会自动出现」——它的登录态识别不出来，每个账号都得先建档
    assert "会自动出现" not in html and "可直接切换" not in html
    assert "再点「为当前账号建档」" in html
    # 会改写哪些 / 不会碰哪些：直接来自 spec（switch_files / merge_files / never_touch）
    assert "切换会改写：<span data-i18n-skip>credentials.json、config.json、provider_config.json、telemetry-state.json</span>" in html
    assert "只动指定键的文件：<span data-i18n-skip>setting.json</span>" in html
    assert "不会碰的文件：<span data-i18n-skip>cli/db/db.sqlite、v2/tasks-index.sqlite</span>" in html
    # 账号 / 身份字段照常渲染
    assert UID_A in html and UID_B in html and "已有快照" in html and "4 个文件" in html
    # 每个可切换的账号旁有「预检」：带 client key 与目标 uid，和「切换到此账号」并排
    assert f'data-act="sw-precheck" data-key="zcode" data-uid="{UID_B}"' in html
    assert 'data-act="sw-switch"' in html


def test_zcode_card_without_accounts_tells_user_to_snapshot_first(tmp_path):
    html = _card(tmp_path, {**ZCODE, "accounts": []})
    assert "不能自动识别" in html and "每个账号建一次档" in html
    assert "会自动出现" not in html


def test_warm_client_card_keeps_its_old_guidance(tmp_path):
    """Trae / WorkBuddy 这类能自动发现账号的客户端：原来的引导一字不改，只是多了「预检」。"""
    html = _card(tmp_path, WARM)
    assert "在客户端里登录过的账号会自动出现在这里，可直接切换" in html
    assert "不替你关闭" not in html and "冷切换" not in html
    assert 'data-act="sw-precheck"' in html and 'data-act="sw-switch"' in html


def test_page_shows_cold_switch_howto_only_when_such_client_is_installed(tmp_path):
    body = r"""
(async () => {
  globalThis.API = { switcherClients: async () => ({ supported: true, clients: fixture.clients }) };
  return { html: await pageSwitcher() };
})()
"""
    cold = run_node(tmp_path, "i18n-en.js,i18n.js,ui.js,pages/switcher.js", body, {"clients": [ZCODE]})["html"]
    assert "冷切换客户端怎么用" in cold and "必须先完全退出" in cold and NAME in cold
    warm = run_node(tmp_path, "i18n-en.js,i18n.js,ui.js,pages/switcher.js", body, {"clients": [WARM]})["html"]
    assert "冷切换客户端怎么用" not in warm and "必须先完全退出" not in warm


def test_page_lists_zcode_among_known_clients_when_none_installed(tmp_path):
    body = r"""
(async () => {
  globalThis.API = { switcherClients: async () => ({ supported: true, clients: [] }) };
  return { html: await pageSwitcher() };
})()
"""
    html = run_node(tmp_path, "i18n-en.js,i18n.js,ui.js,pages/switcher.js", body, None)["html"]
    assert "没有检出可切换的客户端" in html and "ZCode" in html


# ---------------------------------------------------------------- 2 预检弹窗：只算不切

_PRECHECK = r"""
async (fixture) => {
  const calls = { preflight: [], switch: [], modals: [] };
  globalThis.API = {
    switcherPreflight: async (client, uid) => { calls.preflight.push([client, uid]); return fixture.plan; },
    switcherSwitch: async body => { calls.switch.push(body); return { ok: true, steps: [], message: '切了' }; },
  };
  globalThis.openModal = (title, body, wide) => { calls.modals.push({ title, body, wide }); };
  globalThis.render = async () => {};
  globalThis.current = 'switcher';
  const btn = { innerHTML: '预检', disabled: false };
  await swPrecheck(btn, 'zcode', fixture.uid, fixture.name);
  return { calls, btn };
}
"""


def _precheck(tmp_path, plan, uid=UID_B):
    return run_node(tmp_path, "i18n-en.js,i18n.js,ui.js,pages/switcher.js", f"(async () => await ({_PRECHECK})(fixture))()",
                    {"plan": plan, "uid": uid, "name": NAME})


def test_precheck_shows_the_full_plan_and_never_switches(tmp_path):
    out = _precheck(tmp_path, PLAN_READY)
    calls = out["calls"]
    assert calls["preflight"] == [["zcode", UID_B]]           # 只调预检接口，参数就是 client 与目标 uid
    assert calls["switch"] == []                              # 预检绝不调切换接口
    assert len(calls["modals"]) == 1
    title, body, wide = calls["modals"][0]["title"], calls["modals"][0]["body"], calls["modals"][0]["wide"]
    assert title == "切换预检（只算不切）" and wide is True
    assert "可以切换。点「确认切换」才会真的改写文件。" in body and PLAN_READY["message"] in body
    # 目标账号 / 当前账号
    assert "目标账号" in body and UID_B in body and "current / .bak" in body
    assert "当前登录" in body and UID_A in body
    # 将要改写的 5 个文件：4 个整份替换 + setting.json 键级合并（带键名）
    for name in SWITCH_FILES:
        assert f"data-i18n-skip>{name}</span>" in body, name
    assert "data-i18n-skip>setting.json</span>" in body
    assert body.count("整份替换") == 4 + 1 and body.count("键级合并") == 1 + 1   # 4 行 + 说明句
    for key in MERGE_KEYS:
        assert key in body, key
    assert "不在快照里" not in body
    # 会话库不会被碰：路径、大小都列出来
    assert "不会被碰的文件" in body and "会话库与任务索引不在任何改写清单里" in body
    assert "cli/db/db.sqlite" in body and "v2/tasks-index.sqlite" in body and "20.0 KB" in body
    # 确认后才真的切：按钮带着 client key 与目标 uid；另有取消
    assert f'data-act="sw-do-switch" data-key="zcode" data-uid="{UID_B}"' in body
    assert 'data-act="close-modal"' in body and "确认切换" in body
    # 步骤进度照常展示
    assert "预检" in body and PLAN_READY["steps"][0]["message"] in body
    assert out["btn"]["disabled"] is False and out["btn"]["innerHTML"] == "预检"     # 按钮状态复原


def test_precheck_when_blocked_explains_why_and_offers_no_switch(tmp_path):
    out = _precheck(tmp_path, PLAN_BLOCKED)
    calls = out["calls"]
    assert calls["switch"] == [] and len(calls["modals"]) == 1
    body = calls["modals"][0]["body"]
    assert "现在不能切换" in body and PLAN_BLOCKED["message"] in body
    assert 'data-act="sw-do-switch"' not in body and "确认切换" not in body
    assert 'data-act="close-modal"' in body


def test_precheck_marks_files_missing_from_snapshot(tmp_path):
    plan = json.loads(json.dumps(PLAN_READY))
    plan["files"][0]["in_snapshot"] = False
    body = _precheck(tmp_path, plan)["calls"]["modals"][0]["body"]
    assert "不在快照里" in body


def test_confirm_in_plan_modal_runs_the_real_switch_once(tmp_path):
    body = r"""
async (fixture) => {
  const calls = { switch: [], modals: [] };
  globalThis.API = { switcherSwitch: async body => { calls.switch.push(body); return fixture.result; } };
  globalThis.openModal = (title, html) => { calls.modals.push({ title, html }); };
  globalThis.render = async () => {};
  globalThis.current = 'switcher';
  await swRunSwitch('zcode', fixture.uid, fixture.name);
  return calls;
}
"""
    result = {"ok": True, "steps": [{"stage": "verify", "status": "ok", "message": "校验通过"}], "uid": UID_B,
              "rolled_back": False, "message": f"已切换至账号 {UID_B}"}
    calls = run_node(tmp_path, "i18n-en.js,i18n.js,ui.js,pages/switcher.js", f"(async () => await ({body})(fixture))()",
                     {"uid": UID_B, "name": NAME, "result": result})
    assert calls["switch"] == [{"client": "zcode", "uid": UID_B, "confirm": True}]
    assert [m["title"] for m in calls["modals"]] == ["正在切换…", "切换完成"]
    assert "校验通过" in calls["modals"][1]["html"] and result["message"] in calls["modals"][1]["html"]


# ---------------------------------------------------------------- 3 接口封装与动作分发

def test_api_wrapper_calls_the_preflight_endpoint(tmp_path):
    body = r"""
(async () => {
  const seen = [];
  globalThis.fetch = async (path, opts) => {
    seen.push({ path, method: (opts || {}).method || 'GET' });
    return { ok: true, status: 200, headers: { get: () => 'application/json' }, json: async () => ({ ready: true }) };
  };
  return { seen, out: await API.switcherPreflight('zcode', 'ui d') };
})()
"""
    out = run_node(tmp_path, "api.js", body)
    assert out["seen"] == [{"path": "/api/switcher/preflight?client=zcode&uid=ui+d", "method": "GET"}]
    assert out["out"] == {"ready": True}


def test_app_dispatches_precheck_and_confirm_actions():
    src = (DIST / "js" / "app.js").read_text(encoding="utf-8")
    assert "'sw-precheck': el => swPrecheck(el, el.dataset.key, el.dataset.uid, el.dataset.name)" in src
    assert "'sw-do-switch': el => swRunSwitch(el.dataset.key, el.dataset.uid, el.dataset.name)" in src


# ---------------------------------------------------------------- 4 i18n：新增文案都有英文

def test_new_switcher_strings_have_english_entries(tmp_path):
    body = """
(() => {
  const D = window.AIC_I18N_EN;
  const { t } = window.AIC_I18N_CORE;
  const keys = %s;
  const tr = {}; for (const k of keys) tr[k] = t(k);
  return { hasAll: keys.every(k => Object.prototype.hasOwnProperty.call(D.exact, k)), tr,
           old: t('没有检出可切换的客户端（Trae / WorkBuddy / CodeBuddy / Qoder / 豆包 / 百度搭子）') };
})()
""" % json.dumps(list(NEW_ENTRIES), ensure_ascii=False)
    out = run_node(tmp_path, "i18n-en.js,i18n.js", body)
    assert out["hasAll"], [k for k in NEW_ENTRIES if k not in out["tr"]]
    assert out["tr"] == NEW_ENTRIES
    # 旧的那条（不含 ZCode）不该再留在字典里：页面文案已经换了
    assert out["old"].startswith("没有检出"), out["old"]
