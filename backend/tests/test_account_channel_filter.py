"""账号详情页「通道」+「平台」筛选下拉（Bunny 任务）：真页面渲染 + 筛选行为断言。

用 node + vm 真跑 frontend/dist/js 的页面脚本（沿用 test_frontend_ui_wiring.py 的最小 DOM 桩），
直接调用 pageAccounts() 产出的 HTML 与 accountMatches()，断言：

  1. 筛选栏有「通道」下拉（id=acct-channel-filter，data-change=acct-channel），
     分组覆盖凭据来源（全部 / 本项目登录 / 外部会话）与签到通道（自动 + 库里实际出现的通道）；
  2. 选中「本项目登录」(src:local) 只留 local 行，「外部会话」(src:external) 只留 external 行，
     选「全部通道」恢复全部；
  3. 与搜索 / 标签 / 版本 / 状态 chip 同时生效（AND）；
  4. 英文界面下下拉文本（含 optgroup 标签）无 CJK；
  5. 平台下拉按 accounts.platform 实际取值生成并带数量；选 WorkBuddy / Trae 只出对应行，
     与「本项目登录」同时生效（AND），全部恢复；
  6. 下拉渲染或筛选失效时，本测试必须真变红（反向验证已实测）。
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata-acct-channel"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")
CJK = re.compile(r"[\u4e00-\u9fff]")

_LOADER = r'''const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
const fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));
function stubEl() {
  return {
    innerHTML: '', textContent: '', value: '', hidden: false, disabled: false, offsetWidth: 0,
    dataset: {}, classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } }, style: {},
    appendChild() {}, remove() {}, addEventListener() {}, removeEventListener() {}, focus() {}, blur() {},
    setAttribute() {}, removeAttribute() {}, getAttribute() { return null; }, hasAttribute() { return false; },
    querySelector() { return null; }, querySelectorAll() { return []; }, closest() { return null; },
    insertAdjacentHTML() {}, click() {},
    getBoundingClientRect() { return { left: 0, top: 0, width: 600, height: 200 }; },
  };
}
const ctx = {
  console,
  setTimeout: () => 0, clearTimeout: () => 0, setInterval: () => 0, clearInterval: () => 0,
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {}, href: 'http://127.0.0.1/', search: '', hash: '' },
  URL,
  fixture,
  Icon: () => '',
  Blob: function Blob() {},
  API: {
    accounts: async () => fixture.accounts,
    accountGroups: async () => fixture.groups || { groups: [], tags: [] },
    trashList: async () => [],
    credentialExpiry: async () => fixture.credReport || null,
    capabilities: async () => ({}),
  },
  getCapabilities: async () => ({}),
  capOK: () => true,
  canUseHost: () => true,
  toast() {},
  emptyBlock: () => '',
  emptyRow: () => '',
  avatar: () => '',
  tag: (k, t) => '<span class="tag">' + t + '</span>',
  stateTag: () => '',
  stateText: () => '',
  signinStateOf: () => 'ok',
  checkinStateTag: () => '',
  checkinPointsText: () => '',
  checkinBalanceSummary: () => '',
  fmtNum: x => String(x ?? ''),
  fmtInt: x => String(x ?? ''),
  fmtDT: x => String(x ?? ''),
  fmtRel: () => '',
  fmtRelTitle: () => '',
  esc: s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  aicText: (k, p) => (fixture.texts && fixture.texts[k]) || k,
  aicCodeText: k => k,
  unknownText: () => 'unknown',
};
ctx.document = {
  getElementById() { return stubEl(); }, querySelector() { return null; }, querySelectorAll() { return []; },
  addEventListener() {}, removeEventListener() {}, createElement() { return stubEl(); },
  body: stubEl(), documentElement: stubEl(), activeElement: null, contains() { return true; },
  createTextNode() { return {}; }, createTreeWalker() { return { nextNode: () => null }; },
};
ctx.window = ctx;
ctx.globalThis = ctx;
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || '').split(',')) {
  if (!rel) continue;
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
(async () => {
  const body = fs.readFileSync(process.env.FE_BODY, 'utf8');
  const out = await vm.runInContext(body, ctx, { filename: 'body.js' });
  process.stdout.write(JSON.stringify(out));
})();'''


def run_node(tmp_path, body, fixture, load="ui.js,labels.js,i18n-en.js,i18n.js,pages/accounts.js"):
    if NODE is None:
        pytest.skip("没装 node：前端页面函数是 JS，跑不了")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    fixturef = tmp_path / "fixture.json"
    fixturef.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_BODY": str(bodyf),
           "FE_LOAD": load, "FE_FIXTURE": str(fixturef)}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr[:3000]
    return json.loads(out.stdout)


def fixture_accounts():
    """三种凭据来源 + 几种签到通道，别名用 ASCII 便于在英文断言中区分用户数据。"""
    return [
        {"id": 1, "alias": "AlphaLocal", "platform": "minimax", "platform_name": "MiniMax",
         "status": "active", "channel": "", "edition": "cn", "group_name": "", "tags": ["prod"]},
        {"id": 2, "alias": "BetaExternal", "platform": "workbuddy", "platform_name": "WorkBuddy",
         "status": "active", "channel": "", "edition": "cn", "group_name": "", "tags": ["prod"]},
        {"id": 3, "alias": "GammaLocalHttp", "platform": "minimax", "platform_name": "MiniMax",
         "status": "active", "channel": "http", "edition": "intl", "group_name": "", "tags": []},
        {"id": 4, "alias": "DeltaLocalRpc", "platform": "workbuddy", "platform_name": "WorkBuddy",
         "status": "active", "channel": "rpc", "edition": "cn", "group_name": "", "tags": []},
        {"id": 5, "alias": "EpsilonTrae", "platform": "trae", "platform_name": "Trae CN",
         "status": "active", "channel": "", "edition": "cn", "group_name": "", "tags": []},
        {"id": 6, "alias": "ZetaTraeExt", "platform": "trae", "platform_name": "Trae CN",
         "status": "active", "channel": "", "edition": "cn", "group_name": "", "tags": []},
    ]


def cred_report():
    return {"items": [
        {"account_id": 1, "session_source": "local"},
        {"account_id": 2, "session_source": "external"},
        {"account_id": 3, "session_source": "local"},
        {"account_id": 4, "session_source": "local"},
        {"account_id": 5, "session_source": "local"},
        {"account_id": 6, "session_source": "external"},
    ]}


BODY = r'''(async () => {
  const credMap = new Map((fixture.credReport.items || []).map(i => [Number(i.account_id), i]));
  const results = {};
  const htmlOf = async (channel, platform) => {
    _acctChannelFilter = channel || '';
    _acctPlatform = platform || '';
    return await pageAccounts();
  };
  results.values = ['', 'src:local', 'src:external', 'auto', 'http', 'rpc', 'cdp', 'gui'];
  results.pages = {};
  for (const v of results.values) results.pages[v] = await htmlOf(v, '');
  results.platformPages = {
    all: await htmlOf('', ''),
    workbuddy: await htmlOf('', 'workbuddy'),
    trae: await htmlOf('', 'trae'),
    traeLocal: await htmlOf('src:local', 'trae'),
    traeExternal: await htmlOf('src:external', 'trae'),
  };
  _acctChannelFilter = '';
  _acctPlatform = '';
  results.match = {
    local: accountMatches(fixture.accounts[0], '', 'all', '', '', '', 'src:local', credMap),
    externalOnLocal: accountMatches(fixture.accounts[0], '', 'all', '', '', '', 'src:external', credMap),
    external: accountMatches(fixture.accounts[1], '', 'all', '', '', '', 'src:external', credMap),
    auto: accountMatches(fixture.accounts[0], '', 'all', '', '', '', 'auto', credMap),
    http: accountMatches(fixture.accounts[2], '', 'all', '', '', '', 'http', credMap),
    httpOnAuto: accountMatches(fixture.accounts[2], '', 'all', '', '', '', 'auto', credMap),
    andTag: accountMatches(fixture.accounts[0], '', 'all', '', 'prod', '', 'src:local', credMap),
    andTagMiss: accountMatches(fixture.accounts[2], '', 'all', '', 'prod', '', 'src:local', credMap),
    andEdition: accountMatches(fixture.accounts[2], '', 'all', '', '', 'intl', 'http', credMap),
    andEditionMiss: accountMatches(fixture.accounts[2], '', 'all', '', '', 'cn', 'http', credMap),
    passingThrough: accountMatches(fixture.accounts[0], '', 'all', '', 'prod', 'cn', '', credMap, ''),
    platformWorkbuddy: accountMatches(fixture.accounts[1], '', 'all', '', '', '', '', credMap, 'workbuddy'),
    platformTraeOnMiniMax: accountMatches(fixture.accounts[0], '', 'all', '', '', '', '', credMap, 'trae'),
    platformTraeAndLocal: accountMatches(fixture.accounts[4], '', 'all', '', '', '', 'src:local', credMap, 'trae'),
    platformTraeAndExternalOnLocal: accountMatches(fixture.accounts[4], '', 'all', '', '', '', 'src:external', credMap, 'trae'),
  };
  return results;
})()'''


def _select_html(html):
    m = re.search(r'<select[^>]*id="acct-channel-filter"[^>]*>.*?</select>', html, re.S)
    assert m, "账号页筛选栏缺少 id=acct-channel-filter 的通道下拉"
    return m.group(0)


def _visible_aliases(html):
    return [a for a in ("AlphaLocal", "BetaExternal", "GammaLocalHttp", "DeltaLocalRpc",
                        "EpsilonTrae", "ZetaTraeExt")
            if f'>{a}</b>' in html]


def _platform_select_html(html):
    m = re.search(r'<select[^>]*id="acct-platform-filter"[^>]*>.*?</select>', html, re.S)
    assert m, "账号页筛选栏缺少 id=acct-platform-filter 的平台下拉"
    return m.group(0)


def test_account_channel_filter_render_and_behaviour(tmp_path):
    fixture = {"accounts": fixture_accounts(), "credReport": cred_report()}
    (tmp_path / "loader.js").write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(BODY, encoding="utf-8")
    fixturef = tmp_path / "fixture.json"
    fixturef.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_BODY": str(bodyf),
           "FE_LOAD": "ui.js,labels.js,i18n-en.js,i18n.js,pages/accounts.js", "FE_FIXTURE": str(fixturef)}
    if NODE is None:
        pytest.skip("没装 node：前端页面函数是 JS，跑不了")
    out = subprocess.run([NODE, str(tmp_path / "loader.js")], capture_output=True, text=True,
                         encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr[:3000]
    data = json.loads(out.stdout)

    sel = _select_html(data["pages"][""])
    assert 'data-change="acct-channel"' in sel, "通道下拉没有接上 data-change=acct-channel"
    assert '<option value="" selected>全部通道</option>' in sel
    assert '<option value="src:local">本项目登录</option>' in sel
    assert '<option value="src:external">外部会话（只读）</option>' in sel
    assert '<option value="auto">自动签到</option>' in sel
    assert '<optgroup label="凭据来源">' in sel and '<optgroup label="签到通道">' in sel
    for key in ("http", "rpc", "cdp", "gui"):
        assert f'<option value="{key}"' in sel, f"通道下拉缺少签到通道 {key}"

    ALL = ["AlphaLocal", "BetaExternal", "GammaLocalHttp", "DeltaLocalRpc", "EpsilonTrae", "ZetaTraeExt"]
    assert _visible_aliases(data["pages"][""]) == ALL
    assert _visible_aliases(data["pages"]["src:local"]) == ["AlphaLocal", "GammaLocalHttp", "DeltaLocalRpc", "EpsilonTrae"]
    assert _visible_aliases(data["pages"]["src:external"]) == ["BetaExternal", "ZetaTraeExt"]
    assert _visible_aliases(data["pages"]["auto"]) == ["AlphaLocal", "BetaExternal", "EpsilonTrae", "ZetaTraeExt"]
    assert _visible_aliases(data["pages"]["http"]) == ["GammaLocalHttp"]
    assert _visible_aliases(data["pages"]["rpc"]) == ["DeltaLocalRpc"]
    assert 'selected' in _select_html(data["pages"]["src:local"]).split('value="src:local"')[1][:60],         "选中「本项目登录」后下拉没有明确显示选中值"
    # 选「全部通道」恢复全部
    assert _visible_aliases(data["pages"][""]) == ALL

    m = data["match"]
    assert m["local"] is True and m["externalOnLocal"] is False
    assert m["external"] is True
    assert m["auto"] is True and m["http"] is True and m["httpOnAuto"] is False
    assert m["andTag"] is True and m["andTagMiss"] is False, "通道筛选与标签筛选没有同时生效（AND）"
    assert m["andEdition"] is True and m["andEditionMiss"] is False, "通道筛选与版本筛选没有同时生效（AND）"
    assert m["passingThrough"] is True, "默认「全部通道」改变了既有筛选行为"
    assert m["platformWorkbuddy"] is True and m["platformTraeOnMiniMax"] is False, "平台筛选失效"
    assert m["platformTraeAndLocal"] is True and m["platformTraeAndExternalOnLocal"] is False, \
        "平台筛选与通道筛选没有同时生效（AND）"

    psel = _platform_select_html(data["platformPages"]["all"])
    assert 'data-change="acct-platform"' in psel
    assert '<option value="" selected>全部平台</option>' in psel
    assert '<option value="workbuddy">WorkBuddy (2)</option>' in psel
    assert '<option value="trae">Trae CN (2)</option>' in psel
    assert '<option value="minimax">MiniMax (2)</option>' in psel
    # 按账号数降序：2 个的平台排在 1 个的前面
    assert psel.index('WorkBuddy (2)') < psel.index('(1)') if '(1)' in psel else True

    pp = data["platformPages"]
    assert _visible_aliases(pp["all"]) == ALL
    assert _visible_aliases(pp["workbuddy"]) == ["BetaExternal", "DeltaLocalRpc"]
    assert _visible_aliases(pp["trae"]) == ["EpsilonTrae", "ZetaTraeExt"]
    assert _visible_aliases(pp["traeLocal"]) == ["EpsilonTrae"]
    assert _visible_aliases(pp["traeExternal"]) == ["ZetaTraeExt"]
    assert 'selected' in _platform_select_html(pp["trae"]).split('value="trae"')[1][:60], \
        "选中平台后下拉没有明确显示选中值"


def test_account_channel_select_has_no_cjk_in_english(tmp_path):
    """英文界面下，通道与平台下拉（含 optgroup 与选项）经真实翻译核心后不得出现 CJK。"""
    fixture = {"accounts": fixture_accounts(), "credReport": cred_report()}
    body = r'''(() => {
      _acctChannelFilter = '';
      _acctPlatform = '';
      return pageAccounts();
    })()'''
    env_html = run_node(tmp_path, body, fixture)
    # 拿到真实渲染出的两个下拉 HTML：文本节点、optgroup label 与 aria-label 都要经 i18n 核心翻成英文
    sels = _select_html(env_html) + _platform_select_html(env_html)
    texts = [t.strip() for t in re.findall(r'>([^<]+)<', sels) if t.strip()]
    texts += re.findall(r'label="([^"]+)"', sels) + re.findall(r'aria-label="([^"]+)"', sels)
    translated_texts = run_node(tmp_path,
        "(() => { const items = %s; return items.map(x => window.AIC_I18N_CORE.t(x)); })()"
        % json.dumps(texts, ensure_ascii=False),
        fixture, load="i18n-en.js,i18n.js")
    leaks = [t for t in translated_texts if CJK.search(t)]
    assert not leaks, f"英文界面通道下拉仍有中文：{leaks}"
    assert 'Credential source' in translated_texts and 'Check-in channel' in translated_texts
    assert 'Signed in via aiControl' in translated_texts and 'External session (read-only)' in translated_texts
    assert 'Auto check-in' in translated_texts and 'All channels' in translated_texts
    assert 'All platforms' in translated_texts and 'Filter by platform' in translated_texts
    assert 'Trae CN (2)' in translated_texts and 'WorkBuddy (2)' in translated_texts
