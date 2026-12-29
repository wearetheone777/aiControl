"""凭据重登与重新导入的引导闭环（严格先红后绿）。

- 诊断到动作：已吊销（终态）/ 疑似被吊销的账号，凭据台账项带 relogin_guide——按凭据来源（local / external /
  import）给出去哪台客户端重登、回面板点哪个按钮。步骤是码，面板按码取 i18n 文案（客户端名、按钮名写在文案里），
  不再是笼统的「需人工」。
- 重新导入：复用 POST /api/accounts/import（带 account_id）；导入前做身份校验，不是同一个账号就拒绝、不写库。
- 恢复验证：导入后主动做一次只读鉴权探针，结果写回 credential_renew 台账——通过 → 状态回 active 并记下
  最后成功鉴权；仍失败 → 状态保持 expired、终态保留、平台原文落库，绝不把失败静默当成成功。
- 终态禁止自动 refresh：巡视不挑它、手动续期直接拒绝、适配器内部的自动换新也关掉。
- 安全边界：全程不代输密码 / 验证码、不开登录页；测试一律临时 HOME + 临时数据目录（AICTRL_DATA_DIR=
  .testdata-relogin），不碰真实 ~/.zcode 与 WorkBuddy 凭据；平台响应用回放器，不打真实接口。
- i18n：新增文案在 i18n.js 的词条表里中英都有；未知 code 走统一兜底，不把原始 code 丢给用户。
"""
import base64
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata-relogin"))
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import config, db, security  # noqa: E402
from app.adapters import local  # noqa: E402
from app.adapters.base import AdapterResult  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402
from app.services import channel_service, credential_probe, credential_service, credential_watch  # noqa: E402
from app.services import qwen_browser_import as qbi  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")

NOW = datetime(2026, 12, 27, 7, 30)
DAY = timedelta(days=1)
CLIENT = "WorkBuddy 客户端"
REVOKED_TEXT = "Session has been revoked, please login again"
#: 身份指纹只认 ≥ 8 位的 uid / JWT sub（太短的值容易撞，见 adapters.credentials._claim_ok）
U1 = "wb-user-aaaa1111"
U2 = "wb-user-bbbb2222"
U3 = "wb-user-cccc3333"
U9 = "wb-user-dddd4444"
OTHER = "wb-user-zzzz9999"
IMPORT_URL = "/api/accounts/import"


def _jwt(exp: datetime, **claims) -> str:
    def seg(part):
        return base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()
    return f"{seg({'alg': 'none'})}.{seg({'exp': int(exp.timestamp()), **claims})}.sig"


def _no_local_files(*_args, **_kwargs):
    raise AssertionError("不该读本机客户端文件")


@pytest.fixture(autouse=True)
def world(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SECRET_KEY_PATH", data / ".secret.key")
    clock = {"t": NOW}
    monkeypatch.setattr(config, "now", lambda: clock["t"])
    monkeypatch.setattr(config, "today", lambda: clock["t"].date())
    security._fernet.cache_clear()
    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [])
    monkeypatch.setattr(local, "read_workbuddy", _no_local_files)
    init_db()
    reset_data()
    yield clock
    reset_data()
    security._fernet.cache_clear()


@pytest.fixture
def client():
    return TestClient(app)


# ------------------------------------------------------------------ 造数：账号 / 终态 / 回放器

def _cred(uid=U1, sid="sess-old", kind="local"):
    """令牌远未到期的一份 WorkBuddy 登录态；session_source 显式写死，来源不被平台策略改写。"""
    return {"accessToken": _jwt(NOW + 25 * DAY, sub=uid, sid=sid),
            "refreshToken": _jwt(NOW + 27 * DAY, sub=uid, sid=sid),
            "uid": uid, "domain": "www.codebuddy.cn", "expiresAt": int((NOW + 25 * DAY).timestamp() * 1000),
            "session_owner": "aiControl" if kind == "local" else "external", "session_source": kind}


def _acct(kind="local", uid=U1, alias="如约而至", issued=NOW - 5 * DAY):
    return db.insert("accounts", {
        "platform": "workbuddy", "alias": alias, "status": "active", "channel": "http",
        "credential_ref": security.encrypt(json.dumps(_cred(uid, kind=kind))),
        "credential_issued_at": issued.isoformat(timespec="seconds"),
        "created_at": issued.isoformat(timespec="seconds")})


def _revoke(aid, at=NOW - DAY):
    """让账号进入「已吊销（终态）」：台账里有一条带平台原文的 revoked 失败，账号标 expired。"""
    credential_service.record_renew_attempt(
        aid, False, "failed", "auth_revoked", REVOKED_TEXT,
        detail={"auth_failure": "revoked", "platform_error": "invalid_token",
                "platform_error_description": REVOKED_TEXT}, now_dt=at)
    db.update("accounts", aid, {"status": "expired"})


def _item(aid):
    return credential_watch.inspect_credentials(account_id=aid, now=NOW)["items"][0]


def _replay(monkeypatch, probe):
    """把 http 适配器换成回放器：probe() 吐给定结果；记下每次探针时适配器拿到的 allow_refresh 与续期次数。"""
    seen = {"allow_refresh": [], "refresh": 0, "probe": 0}

    class Fake:
        platform_name = "WorkBuddy"
        allow_refresh = True

        def probe(self):
            seen["probe"] += 1
            seen["allow_refresh"].append(self.allow_refresh)
            return probe()

        def balance(self):
            return AdapterResult(result="ok", points_after=100)

        def refresh(self):
            seen["refresh"] += 1
            return AdapterResult(result="ok")

    monkeypatch.setattr(channel_service, "get_adapter", lambda *_a, **_k: Fake())
    return seen


def _client_login(monkeypatch, uid, sid="sess-new"):
    """本机客户端此刻登录的账号（回放）：import 接口从这里拿凭据，不读真实客户端文件。"""
    cred = _cred(uid=uid, sid=sid)
    monkeypatch.setattr(local, "credential_for", lambda platform, source: (json.dumps(cred), "", f"客户端登录 {uid}"))


def _snapshot(aid):
    """账号行 + 台账（续期记录、签到记录）的完整快照：用来断言「什么都没写」。"""
    return {"account": dict(db.one("SELECT * FROM accounts WHERE id = ?", (aid,))),
            "ledger": [dict(r) for r in db.all(
                "SELECT * FROM action_records WHERE account_id = ? ORDER BY id", (aid,))],
            "checkins": [dict(r) for r in db.all(
                "SELECT * FROM checkin_records WHERE account_id = ? ORDER BY id", (aid,))]}


def _latest_ledger(aid):
    row = db.one("SELECT result, code, detail_json FROM action_records WHERE account_id = ? AND action = ? "
                 "ORDER BY id DESC LIMIT 1", (aid, credential_service.RENEW_ACTION))
    return (dict(row), json.loads(row["detail_json"] or "{}")) if row else (None, {})


# ------------------------------------------------------------------ 页面函数：node + vm 真跑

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
  console, URL, URLSearchParams, Date, JSON, Math, Number, String, Object, Array, Promise, Error, RegExp,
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
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    script = tmp_path / "body.js"
    script.write_text(body, encoding="utf-8")
    env = dict(os.environ, FE_DIST=str(DIST), FE_FIXTURE=str(fx), FE_LOAD=load, FE_BODY=str(script))
    proc = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8",
                          env=env, timeout=60, cwd=str(tmp_path))
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


#: 账号详情弹窗要的接口（与 test_frontend_pass2_feedback 同一套桩）+ 凭据台账项
_DETAIL_BODY = r'''
(async () => {
  globalThis.canUseHost = () => true;
  const modals = [];
  const refreshed = [];
  globalThis.openModal = (title, html) => { modals.push({ title: String(title), html: String(html) }); };
  globalThis.closeModal = () => {};
  globalThis.API = {
    accountPoints: () => Promise.resolve(null),
    accounts: () => Promise.resolve([{ id: 1, alias: '如约而至', platform: 'workbuddy', status: 'expired' }]),
    checkins: () => Promise.resolve([]),
    accountActions: () => Promise.resolve({}),
    proxies: () => Promise.resolve([]),
    accountCampaigns: () => Promise.resolve(null),
    accountInvites: () => Promise.resolve(null),
    accountCommunity: () => Promise.resolve(null),
    actions: () => Promise.resolve({ actions: [] }),
    capabilities: () => Promise.resolve(null),
    credentialExpiry: () => Promise.resolve({ items: [fixture.item] }),
    refreshAccount: () => { refreshed.push(1); return Promise.resolve({ ok: false }); },
  };
  await openAccountDetail(1);
  const last = modals[modals.length - 1] || { html: '' };
  return { html: last.html, refreshed };
})()
'''


# ------------------------------------------------------------------ ① 诊断到动作

def test_revoked_account_gets_steps_that_name_the_client_and_the_buttons(client, tmp_path):
    local_id, ext_id, imp_id = _acct("local"), _acct("external", uid=U2), _acct("import", uid=U3)
    for aid in (local_id, ext_id, imp_id):
        _revoke(aid)
    ok_id = _acct("local", uid=U9, issued=NOW - DAY)      # 昨天刚写入：活性正常
    items = {i["account_id"]: i for i in credential_watch.inspect_credentials(now=NOW)["items"]}

    for aid in (local_id, ext_id, imp_id):
        item = items[aid]
        assert item["liveness_state"] == "revoked" and item["terminal"] is True
        guide = item["relogin_guide"]                     # 终态必须给到针对该来源的引导
        assert guide["kind"] == item["session_source"]
        assert guide["client"] == CLIENT                  # 客户端名：不是笼统的「需人工」
        assert guide["steps"]
    # local：客户端重登 → 回面板「凭据 → 从本机客户端导入」；external：客户端重登 + 本处只读 + 回面板「测试」同步；
    # import：重新导出 → 回面板粘贴
    assert items[local_id]["relogin_guide"]["steps"] == [
        "client_relogin", "panel_reimport_local", "verify_after_import"]
    assert items[local_id]["relogin_guide"]["entry"] == "reimport"
    assert items[ext_id]["relogin_guide"]["steps"] == [
        "client_relogin", "external_readonly", "panel_sync"]       # 只读来源没有「导入后验证」这一步
    assert items[ext_id]["relogin_guide"]["entry"] == ""
    assert items[imp_id]["relogin_guide"]["steps"] == ["reexport", "panel_paste", "verify_after_import"]
    # 活性正常的账号不需要人处理：没有引导
    assert items[ok_id]["relogin_guide"] is None

    # 面板：账号详情把步骤画成整句，客户端名与按钮名都在
    out = run_node(tmp_path, "ui.js,labels.js,i18n.js,pages/accounts.js", _DETAIL_BODY,
                   {"item": dict(items[local_id], account_id=1)})
    html = out["html"]
    for needle in (CLIENT, "「凭据」", "「从本机客户端导入」", "「导入」", 'data-role="relogin-guide"', 'data-kind="local"'):
        assert needle in html, (needle, html[:600])
    assert 'data-act="reimport-credential"' in html and "data-id=\"1\"" in html
    # 旧的那句笼统提示（点并不存在的「测试连接」）不再和具体步骤并排出现
    assert "测试连接" not in html


# ------------------------------------------------------------------ ② external：没有 refresh 入口

def test_external_source_offers_no_refresh_entry(client, monkeypatch, tmp_path):
    aid = _acct("external", uid=U2)
    _revoke(aid)
    seen = _replay(monkeypatch, lambda: AdapterResult(result="ok"))
    item = _item(aid)
    guide = item["relogin_guide"]
    assert guide["kind"] == "external"
    assert "external_readonly" in guide["steps"]
    assert not [s for s in guide["steps"] if "refresh" in s or "renew" in s]
    assert item["can_refresh"] is False and item["read_only"] is True

    # 手动续期入口：类型层面就没有 refresh——不发请求、不碰适配器；巡视也不会挑中它
    out = credential_service.refresh_account(aid)
    assert out["ok"] is False and out["result"] == "no_entry" and out["code"] == "renewal_not_ours"
    res = client.post(f"/api/accounts/{aid}/refresh")
    assert res.status_code == 200 and res.json()["ok"] is False
    assert seen == {"allow_refresh": [], "refresh": 0, "probe": 0}
    assert [c["id"] for c in credential_service.renew_candidates()] == []

    # 面板：来源是外部会话时，详情里只有「去客户端重登 + 本处只读 + 回面板测试同步」，没有续期 / 重新导入入口
    out = run_node(tmp_path, "ui.js,labels.js,i18n.js,pages/accounts.js", _DETAIL_BODY,
                   {"item": dict(item, account_id=1)})
    html = out["html"]
    assert 'data-role="relogin-guide"' in html and 'data-kind="external"' in html
    assert CLIENT in html and "只读" in html and "「测试」" in html
    assert "reimport-credential" not in html and "refresh" not in html.lower()
    assert out["refreshed"] == []


# ------------------------------------------------------------------ ③ 身份校验：不是同一个账号就拒绝

def test_reimport_of_a_different_identity_is_rejected_and_nothing_is_written(client, monkeypatch):
    aid = _acct("local", uid=U1)
    _revoke(aid)
    seen = _replay(monkeypatch, lambda: AdapterResult(result="ok"))
    _client_login(monkeypatch, uid=OTHER)       # 客户端此刻登录的是另一个账号
    before = _snapshot(aid)

    res = client.post(IMPORT_URL, json={"platform": "workbuddy", "source": "local", "account_id": str(aid)})

    assert res.status_code == 409, res.text
    assert "不是同一个账号" in res.text and U1 in res.text and OTHER in res.text
    assert _snapshot(aid) == before                       # 凭据、状态、台账：一个字都没动
    assert seen["probe"] == 0 and seen["refresh"] == 0    # 没有拿错号的凭据去探针 / 续期


# ------------------------------------------------------------------ ④ 导入 + 探针通过 → 恢复

def test_reimport_then_a_passing_probe_restores_the_account_and_records_the_auth(client, monkeypatch):
    aid = _acct("local", uid=U1)
    _revoke(aid)
    seen = _replay(monkeypatch, lambda: AdapterResult(result="ok"))
    _client_login(monkeypatch, uid=U1, sid="sess-new")

    res = client.post(IMPORT_URL, json={"platform": "workbuddy", "source": "local", "account_id": str(aid)})

    assert res.status_code == 200, res.text
    verify = res.json()["reimport_verify"]
    assert verify["ok"] is True and seen["probe"] == 1          # 导入后真的探了一次
    assert db.one("SELECT status FROM accounts WHERE id = ?", (aid,))["status"] == "active"
    assert credential_probe.last_auth_ok_at(aid).startswith("2026-12-27T07:30")    # 最后成功鉴权 = 这次验证
    item = _item(aid)
    assert item["liveness_state"] == "alive" and item["terminal"] is False
    assert item["state"] == "ok" and item["relogin_guide"] is None   # 终态解除，不再让用户去重登
    row, detail = _latest_ledger(aid)
    assert row["result"] == "ok" and detail["trigger"] == "reimport_verify"


# ------------------------------------------------------------------ ⑤ 探针仍失败 → 保持终态，平台原文落库

def test_reimport_with_a_still_revoked_session_keeps_terminal_state_and_platform_text(client, monkeypatch):
    aid = _acct("local", uid=U1)
    _revoke(aid)
    seen = _replay(monkeypatch, lambda: AdapterResult(
        result="no_session", session_valid=False, code="401", message=REVOKED_TEXT,
        detail={"auth_failure": "revoked", "platform_error": "invalid_token",
                "platform_error_description": REVOKED_TEXT, "http_status": 401}))
    _client_login(monkeypatch, uid=U1, sid="sess-new")

    res = client.post(IMPORT_URL, json={"platform": "workbuddy", "source": "local", "account_id": str(aid)})

    assert res.status_code == 200, res.text
    verify = res.json()["reimport_verify"]
    assert verify["ok"] is False                              # 失败就是失败，不静默当成功
    assert REVOKED_TEXT in json.dumps(verify, ensure_ascii=False)
    assert db.one("SELECT status FROM accounts WHERE id = ?", (aid,))["status"] == "expired"
    item = _item(aid)
    assert item["liveness_state"] == "revoked" and item["terminal"] is True
    assert REVOKED_TEXT in item["reason"]                     # 平台原文
    row, detail = _latest_ledger(aid)
    assert row["result"] == "no_session" and detail["auth_failure"] == "revoked"
    assert detail["platform_error"] == "invalid_token"
    assert detail["platform_error_description"] == REVOKED_TEXT
    assert credential_probe.last_auth_ok_at(aid) == ""        # 没有被记成一次成功鉴权

    # 终态凭据禁止自动 refresh（代码层面再确认一遍）：巡视不挑、巡检不排、手动续期直接拒绝且不碰适配器、
    # 之后再探针时适配器内部的自动换新也是关着的
    assert [c["id"] for c in credential_service.renew_candidates()] == []
    assert credential_watch._should_attempt(item) is False
    out = credential_service.refresh_account(aid)
    assert out["ok"] is False and out["result"] == "no_entry" and out["code"] == "revoked_terminal"
    assert REVOKED_TEXT in out["message"]
    credential_service.probe_account(aid)
    assert seen["allow_refresh"][-1] is False
    assert seen["refresh"] == 0


# ------------------------------------------ MiniMax 专属：根因 + 设备授权（不是「去客户端重登」）
def _minimax_account(alias="MiniMax Code（国内版）", status="expired"):
    """一个从客户端导入过登录态的 MiniMax 账号（authFile 在库里 → 外部来源）。"""
    return db.insert("accounts", {
        "platform": "minimax", "alias": alias, "status": status,
        "credential_ref": security.encrypt(json.dumps({
            "accessToken": "mm-access", "refreshToken": "mm-refresh", "edition": "cn",
            "authFile": "C:/Users/someone/.minimax/auth/prod/cn/mcode-public/auth.json"})),
        "credential_issued_at": (NOW - 5 * DAY).isoformat(timespec="seconds"),
        "created_at": (NOW - 5 * DAY).isoformat(timespec="seconds")})


def test_minimax_account_gets_device_authorization_steps_not_client_relogin(client, tmp_path):
    aid = _minimax_account()
    _revoke(aid)
    item = _item(aid)
    guide = item["relogin_guide"]
    # 去客户端重新登录修不好（根因是客户端切了号）：只给根因 + 设备授权 + 自动验证
    assert guide["steps"] == ["minimax_root_cause", "minimax_device_auth", "verify_after_import"]
    assert guide["entry"] == "device_auth"
    assert guide["client"] == ""            # 不再把用户往客户端引
    assert guide["copy"] == []              # 也不给客户端名 / 凭据文件路径
    # 面板：画成「设备授权」按钮，一键发起本程序自己的设备授权
    out = run_node(tmp_path, "ui.js,labels.js,i18n.js,pages/accounts.js", _DETAIL_BODY,
                   {"item": dict(item, account_id=1)})
    html = out["html"]
    assert 'data-act="device-auth"' in html and 'data-platform="minimax"' in html
    assert "2026-12-27" in html and "157" in html and "150" in html


# ------------------------------------------------------------------ ⑥ i18n：未知 code 走兜底

_NEW_TEXT_CODES = {
    "relogin_title": {},
    "relogin_client_relogin": {"client": "WorkBuddy"},
    "relogin_client_check": {"client": "WorkBuddy"},
    "relogin_panel_reimport_local": {},
    "relogin_panel_browser_login": {},
    "relogin_panel_paste": {},
    "relogin_external_readonly": {},
    "relogin_panel_sync": {},
    "relogin_reexport": {},
    "relogin_verify": {},
    "relogin_step_unknown": {},
    "relogin_entry": {},
    "relogin_identity_hint": {},
    "relogin_imported_verified": {},
    "relogin_import_unverified": {"reason": "Session has been revoked"},
    "relogin_minimax_root_cause": {},
    "relogin_minimax_device_auth": {},
    "relogin_step_title_minimax_root_cause": {},
    "relogin_step_title_minimax_device_auth": {},
    "relogin_entry_device_auth": {},
    "relogin_device_auth_hint": {},
}


def test_unknown_i18n_codes_fall_back_and_new_strings_exist_in_both_languages(tmp_path):
    body = r'''
(async () => {
  const I = window.AIC_I18N_CORE;
  const texts = {};
  for (const [code, params] of Object.entries(fixture.codes)) texts[code] = I.text(code, params);
  const unknownKind = reloginGuideHtml({ account_id: 7, relogin_guide: { kind: 'martian', client: 'X 客户端', steps: ['client_relogin'], entry: 'reimport' } });
  const unknownStep = reloginGuideHtml({ account_id: 7, relogin_guide: { kind: 'local', client: CLIENT, steps: ['no_such_step'], entry: '' } });
  const none = reloginGuideHtml({ account_id: 7 });
  return {
    texts,
    unknownText: I.text('no_such_code', { a: 1 }),
    sourceFallback: AIC_LABELS.sessionSourceText('martian'),
    unknownKind, unknownStep, none,
    english: Object.fromEntries(Object.entries(texts).map(([code, zh]) => [code, I.t(zh)])),
  };
})()
'''.replace("CLIENT", json.dumps(CLIENT))
    # 字典（i18n-en.js）要在 i18n.js 之前载入：i18n.js 初始化时才取得到英文词条
    out = run_node(tmp_path, "i18n-en.js,ui.js,labels.js,i18n.js,pages/accounts.js", body, {"codes": _NEW_TEXT_CODES})

    # 新文案：中文都在，且带参数的那几句把参数拼进去了（这里故意用 ASCII 的客户端名，好检查英文里不剩中文）
    assert all(out["texts"].values()), out["texts"]
    assert out["texts"]["relogin_client_relogin"].startswith("打开 WorkBuddy，")
    assert out["texts"]["relogin_client_check"].startswith("先打开 WorkBuddy，")
    assert "{client}" not in out["texts"]["relogin_client_relogin"]
    assert out["texts"]["relogin_import_unverified"].endswith("Session has been revoked")
    # 英文：每一句都能翻成英文（参数是 ASCII 时不剩中文）
    cjk = re.compile(r"[\u4e00-\u9fff]")
    left = {code: en for code, en in out["english"].items() if cjk.search(en) or en == out["texts"][code]}
    assert not left, left
    # 未知 code：空串，不把 code 丢给用户；来源枚举走统一兜底
    assert out["unknownText"] == ""
    assert out["sourceFallback"] == "其他来源"
    # 未知来源 → 按通用的重登流程画，不把 'martian' 画出来；未知步骤码 → 兜底句，不把 'no_such_step' 画出来
    assert 'data-kind="unknown"' in out["unknownKind"] and "martian" not in out["unknownKind"]
    assert "X 客户端" in out["unknownKind"] and "「保存并测试」" in out["unknownKind"]
    assert "no_such_step" not in out["unknownStep"] and out["texts"]["relogin_step_unknown"] in out["unknownStep"]
    assert out["none"] == ""


# ------------------------------------------------------------------ 附：另外两条导入通道的守护用例
# 「凭据 → 填入新凭据 → 保存并测试」走 PUT /api/accounts/{id}，千问办公「从浏览器登录态导入 → 更新凭据」
# 走 /api/qwenwork/browser-import：身份校验与恢复验证同口径，不能只有 /api/accounts/import 一条通道有

def test_pasted_credential_of_a_different_identity_is_rejected_too(client, monkeypatch):
    aid = _acct("local", uid=U1)
    _revoke(aid)
    seen = _replay(monkeypatch, lambda: AdapterResult(result="ok"))
    before = _snapshot(aid)

    res = client.put(f"/api/accounts/{aid}", json={"credential_ref": json.dumps(_cred(uid=OTHER, sid="sess-new"))})

    assert res.status_code == 409 and "不是同一个账号" in res.text
    assert _snapshot(aid) == before and seen["probe"] == 0

    # 同一个账号：保存后做恢复验证，通过才算恢复（响应里带结论）
    res = client.put(f"/api/accounts/{aid}", json={"credential_ref": json.dumps(_cred(uid=U1, sid="sess-new"))})
    assert res.status_code == 200 and res.json()["reimport_verify"]["ok"] is True
    assert db.one("SELECT status FROM accounts WHERE id = ?", (aid,))["status"] == "active"
    assert credential_probe.last_auth_ok_at(aid).startswith("2026-12-27T07:30")


def test_qwen_browser_reimport_of_a_different_identity_is_rejected(client, monkeypatch):
    aid = db.insert("accounts", {
        "platform": "qwenwork", "alias": "千问主号", "status": "expired",
        "credential_ref": security.encrypt(json.dumps({"cookie": "session=old-secret", "edition": "cn", "uid": "qwen-user-aaaa1111"})),
        "credential_issued_at": (NOW - 5 * DAY).isoformat(timespec="seconds")})
    before = _snapshot(aid)
    profile = SimpleNamespace(id="p1", browser_name="Chrome")
    # 浏览器 Cookie 与千问的账号识别全部回放：不读本机浏览器、不打千问接口
    monkeypatch.setattr(qbi.bc, "list_profiles", lambda: [profile])
    monkeypatch.setattr(qbi.bc, "read_site_cookies", lambda prof, hosts: {
        "cookies": [{"name": "session", "value": "new-secret", "domain": ".qwenwork.cn", "path": "/", "expires": 0}],
        "app_bound": False, "via": "v10"})
    monkeypatch.setattr(qbi, "_context", lambda edition, header: {"ok": True, "uid": "qwen-user-zzzz9999", "name": "别人"})

    res = client.post("/api/qwenwork/browser-import", json={"profile_id": "p1", "edition": "cn", "account_id": aid})

    assert res.status_code == 409 and "不是同一个账号" in res.text, res.text
    assert _snapshot(aid) == before


# ------------------------------------------------------------------ R1 回归：重新导入的验证必须用刚写进库的凭据
def test_put_reimport_verifies_the_credential_it_just_wrote(client, monkeypatch, tmp_path):
    """#39 千问办公根因：PUT /api/accounts/{id} 的恢复验证跑在 db.update 之前，拿旧凭据去探。

    缺陷形状（2026-12-29 实测）：响应里 reimport_verify={ok:false, code:"401", message:"token 由官方客户端
    续期，本版本不自动续期…"}（旧 token 的文案），而紧接着 /points 已经 200；同时还往台账写了一条
    trigger=reimport_verify 的假失败，把账号打回 expired。

    这里用「客户端令牌快照 → 浏览器 Cookie」这种跨模式重新导入复现（本次人工实测能过，缺回归保护）：
    身份校验要放行（旧凭据认不出身份就不拦），验证要看见刚写进库的 cookie，台账不能留假失败。
    """
    auth_file = tmp_path / "auth-v2.dat"
    auth_file.write_bytes(b"v10" + b"\x00" * 48)          # 只做指针，不读内容
    aid = db.insert("accounts", {
        "platform": "qwenwork", "alias": "千问 150", "status": "expired",
        "credential_ref": security.encrypt(json.dumps({
            "token": "qwen-client-token-snapshot", "edition": "cn",
            "expiresAt": int((NOW - timedelta(hours=20)).timestamp()),
            "authFile": str(auth_file)})),
        "credential_issued_at": (NOW - 2 * DAY).isoformat(timespec="seconds"),
        "created_at": (NOW - 2 * DAY).isoformat(timespec="seconds")})
    seen = []

    class Fake:
        platform_name = "千问办公"
        allow_refresh = False

        def probe(self):
            # 探针看到的是库里的当前凭据：还是旧 token（没有 cookie）就说明验证跑在写库之前
            row = db.one("SELECT credential_ref FROM accounts WHERE id = ?", (aid,))
            cred = json.loads(security.decrypt(row["credential_ref"]))
            seen.append(cred)
            if cred.get("cookie"):
                return AdapterResult(result="ok", message="登录态正常")
            return AdapterResult(result="no_session", session_valid=False, code="401",
                                 message="千问办公登录凭据已过期或无效（token 由官方客户端续期，本版本不自动续期），"
                                         "请重新登录后更新 token")

        def balance(self):
            return AdapterResult(result="ok", points_after=553, message="余额查询成功：553 积分")

    monkeypatch.setattr(channel_service, "build", lambda *_a, **_k: Fake())
    cookie_cred = {"cookie": "{{SECRET_9xr5i1jd}}", "edition": "cn", "uid": "qwen-user-150"}
    res = client.put(f"/api/accounts/{aid}", json={"credential_ref": json.dumps(cookie_cred)})

    assert res.status_code == 200, res.text                 # 身份校验放行（不等同于放行串号，见上一条用例）
    assert seen and seen[0].get("cookie") == "{{SECRET_9xr5i1jd}}"   # 验证时库里已经是新凭据
    verify = res.json()["reimport_verify"]
    assert verify["ok"] is True, verify                     # 旧 token 的错误文案不能再出现
    assert verify["recorded"] is True
    assert db.one("SELECT status FROM accounts WHERE id = ?", (aid,))["status"] == "active"
    row, detail = _latest_ledger(aid)
    assert row["result"] == "ok" and detail["trigger"] == "reimport_verify"
    assert not [r for r in db.all("SELECT result FROM action_records WHERE account_id = ? AND action = ?",
                                  (aid, credential_service.RENEW_ACTION)) if r["result"] != "ok"]
