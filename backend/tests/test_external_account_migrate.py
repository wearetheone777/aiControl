"""外部会话账号的「迁移到本项目登录」引导（Bunny 任务）：后端判定 + 真页面渲染 + 点击走既有登录接口。

背景（2026-12-27 21:59 事故）：#38 的凭据里带 authFile，指向 MiniMax 客户端的 auth.json。客户端切到
157 号之后，那份快照不再代表 150 号 → reauth_required，签到与到期同步全挂。修法不是去客户端重登
（照样会被带走），而是让这个账号换成本项目自己的登录。本批做的是「引导」，不代用户动手：

  1. 后端只对 session_source=external 的账号给 migrate_guide（local / import 一律 None）；
     平台没有本项目自己的登录方式（registry.login 空）时不给按钮，如实给 reason_code；
  2. 面板：external 账号的凭据区域渲染「迁移到本项目登录」（三步说明 + 入口 + 不代填凭据的说明），
     凭据单元格与操作列也各有一个「可迁移 / 迁移」入口；local 账号一处都不渲染；
  3. 点「迁移」走的是既有的 /api/login/start（设备码 / 浏览器登录由后端按平台定）：测试里把 API 全部
     打桩并记下调用，断言只调用这一个接口、参数带 account_id —— 不真实发出任何请求；
  4. 迁移成功后 session_source 变 local：自动从「通道 → 外部会话」筛选里消失（筛选读的就是它）；
  5. 英文界面下这段文案零 CJK；
  6. 反向验证：去掉迁移入口，第 2 / 3 条必红（实测过，见文件末尾说明）。

跑法：python -m pytest tests/test_external_account_migrate.py -q（前端部分要 node，没有则 skip）
"""
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest  # noqa: E402

from app import db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")
CJK = re.compile("[" + chr(0x4E00) + "-" + chr(0x9FFF) + "]")
NOW = datetime(2026, 12, 30, 9, 0, 0)
ALIASES = ("AlphaLocal", "BetaExternal", "GammaNoLogin")


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def add(alias, platform, cred, status="active", issued_hours_ago=1):
    fields = {"platform": platform, "alias": alias, "status": status, "created_at": db.now()}
    fields["credential_ref"] = security.encrypt(json.dumps(cred, ensure_ascii=False))
    if issued_hours_ago is not None:
        fields["credential_issued_at"] = (NOW - timedelta(hours=issued_hours_ago)).isoformat()
    return db.insert("accounts", fields)


# ---------------------------------------------------------------- 后端：只给 external
def test_migrate_guide_only_for_external():
    from app.services import credential_probe as probe
    ext = probe.migrate_guide("workbuddy", "external", has_login=True, auth_file=True)
    assert ext["kind"] == "external" and ext["available"] is True
    assert ext["entry"] == probe.ENTRY_PANEL_LOGIN and ext["auth_file"] is True
    assert ext["steps"] == ["migrate_step_snapshot", "migrate_step_login", "migrate_step_done"]
    assert ext["current"] == 0 and ext["reason_code"] == ""
    # 平台没有本项目自己的登录方式：不给按钮，但要把原因说清楚（不假装能一键迁移）
    off = probe.migrate_guide("kimi", "external", has_login=False)
    assert off["available"] is False and off["entry"] == ""
    assert off["reason_code"] == probe.MIGRATE_NO_LOGIN
    # 本项目自己的会话 / 手动导入的快照都不需要迁移
    assert probe.migrate_guide("minimax", "local", has_login=True) is None
    assert probe.migrate_guide("minimax", "import", has_login=True) is None


def test_inspect_reports_migrate_guide_by_session_source():
    from app.services import credential_watch as cw
    ext = add("外部会话", "workbuddy", {"accessToken": "t", "authFile": "C:/x/auth.json"})
    loc = add("本项目", "workbuddy", {"accessToken": "t", "session_owner": "aiControl", "session_source": "local"})
    no_login = add("无登录", "kimi", {"accessToken": "t", "authFile": "C:/x/auth.json"})
    items = {i["account_id"]: i for i in cw.inspect_credentials(now=NOW, threshold_hours=72)["items"]}

    assert items[ext]["session_source"] == "external"
    guide = items[ext]["migrate_guide"]
    assert guide["available"] is True and guide["entry"] == "panel_login"
    assert guide["auth_file"] is True            # 凭据里确实带 authFile 指针
    assert items[loc]["session_source"] == "local"
    assert items[loc]["migrate_guide"] is None   # 本项目登录的账号不该被催迁移
    assert items[no_login]["session_source"] == "external"
    assert items[no_login]["migrate_guide"]["available"] is False
    assert items[no_login]["migrate_guide"]["reason_code"] == "migrate_no_login"


# ---------------------------------------------------------------- 前端（node + vm 真跑页面脚本）
_LOADER = r'''const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
const fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));

function stubEl() {
  const el = {
    innerHTML: '', textContent: '', value: '', checked: false, hidden: false, disabled: false, offsetWidth: 0,
    dataset: {}, classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } }, style: {},
    children: [],
    appendChild(n) { el.children.push(n); return n; }, remove() {}, addEventListener() {}, removeEventListener() {},
    focus() {}, blur() {}, select() {}, setAttribute() {}, removeAttribute() {},
    getAttribute() { return null; }, hasAttribute() { return false; },
    querySelector() { return stubEl(); }, querySelectorAll() { return []; }, closest() { return el; },
    insertAdjacentHTML() {}, click() {}, contains() { return false; },
    getBoundingClientRect() { return { left: 0, top: 0, width: 600, height: 200 }; },
  };
  Object.defineProperty(el, 'firstElementChild', { get() { return stubEl(); } });
  return el;
}

const calls = [];
const toasts = [];
const fetchCalls = [];
const api = {
  calls, toasts, fetchCalls,
  accounts: async () => fixture.accounts,
  accountGroups: async () => ({ groups: [], tags: [] }),
  trashList: async () => [],
  // 带 id 时和真接口一样只回这一个账号（账号详情读的是 items[0]），不带 id 回整份（列表筛选读它）
  credentialExpiry: async id => (id == null ? fixture.credReport
    : { items: (fixture.credReport.items || []).filter(i => Number(i.account_id) === Number(id)) }),
  capabilities: async () => ({}),
  platforms: async () => fixture.platforms || [],
  startLogin: async body => {
    calls.push({ api: 'startLogin', body });
    return fixture.loginSession || { session_id: 's1', kind: 'browser', message: 'waiting' };
  },
  loginStatus: async id => { calls.push({ api: 'loginStatus', id }); return { status: 'pending', message: 'waiting' }; },
  addAccount: async body => { calls.push({ api: 'addAccount', body }); return {}; },
  updateAccount: async (id, body) => { calls.push({ api: 'updateAccount', id, body }); return {}; },
  actions: async () => [],
  checkins: async () => [],
  accountActions: async () => ({ actions: [], growth: {} }),
  proxies: async () => [],
  accountCampaigns: async () => null,
  accountInvites: async () => null,
  accountCommunity: async () => null,
  accountPoints: async () => null,
  checkinHistory: async () => [],
  creditTrend: async () => [],
};

const ctx = {
  console,
  setTimeout: () => 0, clearTimeout: () => 0, setInterval: () => 0, clearInterval: () => 0,
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN', clipboard: { writeText: async () => {} } },
  location: { reload() {}, href: 'http://127.0.0.1/', search: '', hash: '' },
  URL, fixture, api,
  fetch: (...a) => { fetchCalls.push(a); throw new Error('测试里不许发真实请求'); },
  Icon: () => '',
  Blob: function Blob() {},
  API: api,
  getCapabilities: async () => ({}),
  capOK: () => true,
  canUseHost: () => true,
  toast: (msg, type) => { toasts.push({ msg, type }); },
  render: async () => {},
  current: 'accounts',
  emptyBlock: () => '', emptyRow: () => '', avatar: () => '',
  tag: (k, t) => '<span class="tag">' + t + '</span>',
  stateTag: () => '', stateText: () => '', signinStateOf: () => 'ok',
  checkinStateTag: () => '', checkinPointsText: () => '', checkinBalanceSummary: () => '',
};
ctx.window = ctx;
ctx.globalThis = ctx;
ctx.document = {
  getElementById() { return stubEl(); },
  querySelector() { return stubEl(); },
  querySelectorAll() { return []; },
  addEventListener() {}, removeEventListener() {}, createElement() { return stubEl(); },
  body: stubEl(), documentElement: stubEl(), activeElement: null, contains() { return true; },
  createTextNode() { return {}; }, createTreeWalker() { return { nextNode: () => null }; },
};
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || '').split(',')) {
  if (!rel) continue;
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
(async () => {
  const body = fs.readFileSync(process.env.FE_BODY, 'utf8');
  const out = await vm.runInContext(body, ctx, { filename: 'body.js' });
  process.stdout.write(JSON.stringify(out === undefined ? null : out));
})().catch(e => { console.error((e && e.stack) || String(e)); process.exit(3); });'''

LOAD = "ui.js,labels.js,i18n-en.js,i18n.js,pages/accounts.js"


def run_node(tmp_path, body, fixture, load=LOAD):
    if NODE is None:
        pytest.skip("没装 node：前端页面函数是 JS，跑不了")
    (tmp_path / "loader.js").write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    fixturef = tmp_path / "fixture.json"
    fixturef.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_BODY": str(bodyf), "FE_LOAD": load, "FE_FIXTURE": str(fixturef)}
    out = subprocess.run([NODE, str(tmp_path / "loader.js")], capture_output=True, text=True,
                         encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, (out.stderr or out.stdout)[:3000]
    return json.loads(out.stdout)


MIGRATE = {"kind": "external", "platform": "workbuddy", "entry": "panel_login", "available": True,
           "auth_file": True, "steps": ["migrate_step_snapshot", "migrate_step_login", "migrate_step_done"],
           "current": 0, "reason_code": ""}


def fixture_accounts():
    """一个本项目登录、一个外部会话（平台有本项目登录）、一个外部会话（平台还没有）。"""
    return [
        {"id": 1, "alias": "AlphaLocal", "platform": "minimax", "platform_name": "MiniMax",
         "status": "active", "channel": "", "edition": "cn", "group_name": "", "tags": []},
        {"id": 2, "alias": "BetaExternal", "platform": "workbuddy", "platform_name": "WorkBuddy",
         "status": "active", "channel": "", "edition": "cn", "group_name": "", "tags": []},
        {"id": 3, "alias": "GammaNoLogin", "platform": "kimi", "platform_name": "Kimi",
         "status": "active", "channel": "", "edition": "cn", "group_name": "", "tags": []},
    ]


def cred_report():
    return {"items": [
        {"account_id": 1, "session_source": "local", "platform": "minimax", "migrate_guide": None},
        {"account_id": 2, "session_source": "external", "platform": "workbuddy", "migrate_guide": MIGRATE},
        {"account_id": 3, "session_source": "external", "platform": "kimi",
         "migrate_guide": dict(MIGRATE, platform="kimi", entry="", available=False,
                               reason_code="migrate_no_login")},
    ]}


def platforms_fixture():
    return [
        {"key": "workbuddy", "login": {"kind": "browser", "needs": []}, "fields": []},
        {"key": "kimi", "login": None, "fields": []},
        {"key": "minimax", "login": {"kind": "device", "needs": []}, "fields": []},
    ]


def fixture():
    return {"accounts": fixture_accounts(), "credReport": cred_report(), "platforms": platforms_fixture()}


def row_of(html, alias):
    """取某个账号所在的 <tr>：断言必须落在这一行里，不能靠整页里有就算过。"""
    for block in re.split(r"<tr[^>]*>", html):
        if ">" + alias + "</b>" in block:
            return block
    return ""


def _visible(html):
    return [a for a in ALIASES if ">" + a + "</b>" in html]


def test_external_accounts_render_migrate_entry_and_local_does_not(tmp_path):
    body = r'''(async () => {
      _acctChannelFilter = ''; _acctPlatform = '';
      const all = await pageAccounts();
      _acctChannelFilter = 'src:external';
      const external = await pageAccounts();
      _acctChannelFilter = 'src:local';
      const local = await pageAccounts();
      _acctChannelFilter = '';
      const items = fixture.credReport.items;
      return { all, external, local,
               extGuide: migrateGuideHtml(items[1]),
               noLoginGuide: migrateGuideHtml(items[2]),
               localGuide: migrateGuideHtml(items[0]) };
    })()'''
    out = run_node(tmp_path, body, fixture())

    # ① 凭据区域：external 渲染「迁移到本项目登录」，local 一处都不渲染
    guide = out["extGuide"]
    assert 'data-role="migrate-guide"' in guide
    assert 'data-role="migrate-entry"' in guide and 'data-act="migrate-login"' in guide
    assert 'data-available="1"' in guide and 'data-auth-file="1"' in guide
    assert 'data-id="2"' in guide and 'data-platform="workbuddy"' in guide
    for step in ("migrate_step_snapshot", "migrate_step_login", "migrate_step_done"):
        assert ('data-step="' + step + '"') in guide, "迁移引导缺少步骤 " + step
    assert out["localGuide"] == "", "本项目登录的账号不该出现迁移引导"
    # 平台还没有本项目登录方式：说明照给，但不给按钮
    assert 'data-role="migrate-unavailable"' in out["noLoginGuide"]
    assert 'data-act="migrate-login"' not in out["noLoginGuide"]
    assert 'data-available="0"' in out["noLoginGuide"]

    # ② 列表：external 行有「可迁移」+「迁移」入口，local 行没有
    ext_row = row_of(out["all"], "BetaExternal")
    loc_row = row_of(out["all"], "AlphaLocal")
    assert 'data-act="migrate-login"' in ext_row, "外部会话账号的行上没有迁移入口"
    assert 'data-role="cred-migrate"' in ext_row, "外部会话账号的凭据单元格没有「可迁移」提示"
    assert 'data-act="migrate-login"' not in loc_row and 'data-role="cred-migrate"' not in loc_row

    # ③ 「通道 → 外部会话」筛选正好圈出这两个外部会话账号
    assert _visible(out["external"]) == ["BetaExternal", "GammaNoLogin"]
    assert _visible(out["local"]) == ["AlphaLocal"]


def test_account_detail_credential_area_shows_migrate_for_external_only(tmp_path):
    """账号详情的凭据区域：external 账号渲染迁移引导，local 账号整段不出现。"""
    body = r'''(async () => {
      const modals = [];
      window.openModal = (title, html) => { modals.push({ title, html }); };
      window.drawBalanceTrend = () => {};
      window.closeModal = () => {};
      modals.length = 0;
      await openAccountDetail(2);
      const ext = modals[modals.length - 1].html;
      modals.length = 0;
      await openAccountDetail(1);
      const loc = modals[modals.length - 1].html;
      return { ext, loc };
    })()'''
    out = run_node(tmp_path, body, fixture())
    assert 'data-role="migrate-guide"' in out["ext"], "外部会话账号的详情里没有迁移引导"
    assert 'data-act="migrate-login"' in out["ext"] and 'data-id="2"' in out["ext"]
    assert 'data-role="migrate-guide"' not in out["loc"], "本项目登录的账号详情里不该有迁移引导"


def test_migrate_click_uses_the_existing_login_api_once(tmp_path):
    """点「迁移」只调用既有的 /api/login/start，参数带 account_id；不发任何别的请求。"""
    # ui.js 里 toast 是函数声明（会盖掉 loader 里的桩）：在 body 里换回记录器，断言才落在真实调用上
    body = r'''(async () => {
      const toasts = [];
      window.toast = (msg, type) => { toasts.push({ msg, type }); };
      _platforms = fixture.platforms;
      await migrateAccount({ dataset: { id: '2', platform: 'workbuddy' } });
      await migrateAccount({ dataset: { id: '3', platform: 'kimi' } });
      return { calls: window.api.calls, toasts, fetched: window.api.fetchCalls.length,
               noLoginText: window.AIC_I18N_CORE.text('migrate_no_login') };
    })()'''
    out = run_node(tmp_path, body, fixture())
    starts = [c for c in out["calls"] if c["api"] == "startLogin"]
    assert len(starts) == 1, "迁移应该只发起一次登录，实际 " + repr(starts)
    assert starts[0]["body"] == {"platform": "workbuddy", "options": {"edition": "cn"}, "account_id": 2}
    # 只轮询这一次登录（会话 s1），没有额外请求
    assert [c for c in out["calls"] if c["api"] == "loginStatus"] == [{"api": "loginStatus", "id": "s1"}]
    assert out["fetched"] == 0, "迁移引导不该自己发任何网络请求"
    # 平台没有本项目登录方式：只提示一句「这个平台还没有本项目自己的登录方式」，不发起登录
    assert len(out["toasts"]) == 1 and out["toasts"][0]["type"] == "err"
    assert out["toasts"][0]["msg"] == out["noLoginText"] and out["noLoginText"]


def test_filter_drops_the_account_once_it_is_local(tmp_path):
    body = r'''(async () => {
      // 迁移成功 = 那次登录写入了 session_owner=aiControl 的会话，来源随之变 local（这里模拟后端结果）
      fixture.credReport.items[1].session_source = 'local';
      fixture.credReport.items[1].migrate_guide = null;
      _acctChannelFilter = 'src:external';
      const external = await pageAccounts();
      _acctChannelFilter = 'src:local';
      const local = await pageAccounts();
      return { external, local };
    })()'''
    out = run_node(tmp_path, body, fixture())
    assert "BetaExternal" not in _visible(out["external"]), "迁移后还留在「外部会话」筛选里"
    assert "GammaNoLogin" in _visible(out["external"])      # 没迁移的照旧留着
    assert "BetaExternal" in _visible(out["local"])
    assert row_of(out["local"], "BetaExternal").count('data-act="migrate-login"') == 0


def test_migrate_copy_has_no_chinese_in_english(tmp_path):
    body = r'''(async () => {
      const items = fixture.credReport.items;
      const html = migrateGuideHtml(items[1]) + migrateGuideHtml(items[2]);
      const texts = [...html.matchAll(/>([^<]+)</g)].map(m => m[1].trim()).filter(Boolean);
      const attrs = [...html.matchAll(/(?:title|aria-label)="([^"]*)"/g)].map(m => m[1]).filter(Boolean);
      return { translated: texts.concat(attrs).map(s => window.AIC_I18N_CORE.t(s)) };
    })()'''
    out = run_node(tmp_path, body, fixture())
    leaks = [t for t in out["translated"] if CJK.search(t)]
    assert not leaks, "英文界面下迁移引导仍有中文：" + repr(leaks)
    joined = " ".join(out["translated"])
    assert "Move to a sign-in this project owns" in joined
    assert "External session (read-only)" in joined
    assert "device code" in joined


# ---------------------------------------------------------------- 反向验证（手工执行，结果记在这里）
# 本批实测（2026-12-30）：
#   ① 去掉 accounts.js 里 credBox 的 ${credMigrate} → 渲染断言链断（本条测试与点击测试一起红）；
#   ② 去掉 acctBits 里的 migrateBtn → 列表断言必红；
#   ③ 把迁移按钮的 data-act 改成别的名字 → 点击测试拿不到 startLogin 调用，必红。
# 三种都跑过并还原（还原后复绿）。
