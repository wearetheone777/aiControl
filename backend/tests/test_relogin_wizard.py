"""凭据重登引导升级成可操作向导（严格先红后绿）。

上一批（dc09b49）做到了「诊断到动作」：已吊销 / 疑似被吊销的账号能拿到按凭据来源给的步骤码。
这一批把那段文字变成用户能跟着点的向导，锁四件事：

1. 步骤条：三步（去哪台客户端重登 → 回面板重新导入 → 自动验证）画成带序号、当前步高亮的步骤条，
   每步一句「现在你要做什么」；三种状态（已吊销 / 疑似被吊销 / 临时失败）各走不同步骤序列，
   终态不许出现「重试即可恢复」这种误导文案——重试只会更糟。
2. 一键复制：客户端名与凭据文件路径旁给「复制」，复制出来的就是那段可直接粘的文本；
   页面上、以及复制走的 payload 里都不得出现任何令牌 / 密钥明文。
3. 导入后就地显示探针结果：鉴权成功 / 失败、时间、失败时的平台原文；失败原因默认收起、点开才看；
   失败绝不许显示成成功。
4. i18n：新增文案中英都有，未知 code 走统一兜底。

安全边界：全程不代输密码 / 验证码、不开登录页；测试用临时 HOME + 临时数据目录（AICTRL_DATA_DIR=
.testdata-wizard，DB 也指到 tmp_path），不碰真实 ~/.zcode 与真实凭据；平台响应用回放器，不打真实接口。
"""
import base64
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata-wizard"))
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import config, db, security  # noqa: E402
from app.adapters import local  # noqa: E402
from app.adapters.base import AdapterResult  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402
from app.services import channel_service, credential_probe, credential_service, credential_watch  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")

NOW = datetime(2026, 12, 27, 7, 30)
DAY = timedelta(days=1)
CLIENT = "WorkBuddy 客户端"
REVOKED_TEXT = "Session has been revoked, please login again"
U1 = "wb-user-aaaa1111"
U2 = "wb-user-bbbb2222"
OTHER = "wb-user-zzzz9999"
IMPORT_URL = "/api/accounts/import"
#: 本机客户端凭据文件路径（测试里由 monkeypatch 提供，不读真实目录）
CRED_PATH = "/home/tester/.workbuddy/auth/auth.json"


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
    # 数据目录与密钥指到临时目录，绝不碰真实 data/。库文件跟着 AICTRL_DATA_DIR 走（.testdata-wizard），
    # 不在这里改 config.DB_PATH：db.conn() 的连接是线程内缓存，主线程与 TestClient 的工作线程各建一条，
    # 只在 fixture 里改路径会让两条连接指向不同的库（工作线程那条没有表）
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SECRET_KEY_PATH", data / ".secret.key")
    clock = {"t": NOW}
    monkeypatch.setattr(config, "now", lambda: clock["t"])
    monkeypatch.setattr(config, "today", lambda: clock["t"].date())
    security._fernet.cache_clear()
    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [])
    monkeypatch.setattr(local, "read_workbuddy", _no_local_files)
    monkeypatch.setattr(local, "credential_locations", lambda platform: [CRED_PATH])
    init_db()
    reset_data()
    yield clock
    reset_data()
    security._fernet.cache_clear()


@pytest.fixture
def client():
    return TestClient(app)


# ------------------------------------------------------------------ 造数

def _cred(uid=U1, sid="sess-old", kind="local"):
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
    credential_service.record_renew_attempt(
        aid, False, "failed", "auth_revoked", REVOKED_TEXT,
        detail={"auth_failure": "revoked", "platform_error": "invalid_token",
                "platform_error_description": REVOKED_TEXT}, now_dt=at)
    db.update("accounts", aid, {"status": "expired"})


def _item(aid):
    return credential_watch.inspect_credentials(account_id=aid, now=NOW)["items"][0]


def _replay(monkeypatch, probe):
    seen = {"probe": 0, "refresh": 0}

    class Fake:
        platform_name = "WorkBuddy"
        allow_refresh = True

        def probe(self):
            seen["probe"] += 1
            return probe()

        def balance(self):
            return AdapterResult(result="ok", points_after=100)

        def refresh(self):
            seen["refresh"] += 1
            return AdapterResult(result="ok")

    monkeypatch.setattr(channel_service, "get_adapter", lambda *_a, **_k: Fake())
    return seen


def _client_login(monkeypatch, uid, sid="sess-new"):
    cred = _cred(uid=uid, sid=sid)
    monkeypatch.setattr(local, "credential_for",
                        lambda platform, source: (json.dumps(cred), "", f"客户端登录 {uid}"))


def _snapshot(aid):
    return {"account": dict(db.one("SELECT * FROM accounts WHERE id = ?", (aid,))),
            "ledger": [dict(r) for r in db.all(
                "SELECT * FROM action_records WHERE account_id = ? ORDER BY id", (aid,))],
            "checkins": [dict(r) for r in db.all(
                "SELECT * FROM checkin_records WHERE account_id = ? ORDER BY id", (aid,))]}


def _token_of(aid):
    """账号里那枚 accessToken 的明文（只用来断言它没有出现在页面上）。"""
    row = db.one("SELECT credential_ref FROM accounts WHERE id = ?", (aid,))
    return json.loads(security.decrypt(row["credential_ref"]))["accessToken"]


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

#: 页面 = 字典 + ui + labels + i18n + 账号页（字典要在 i18n.js 之前载入，否则初始化时取不到英文）
PAGE = "i18n-en.js,ui.js,labels.js,i18n.js,pages/accounts.js"


def run_node(tmp_path, body, fixture=None, load=PAGE):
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


def _guide_html(tmp_path, guide):
    body = "(() => ({ html: reloginGuideHtml({ account_id: 1, relogin_guide: fixture.guide }) }))()"
    return run_node(tmp_path, body, {"guide": guide})["html"]


#: 走真实的 importLocal 点击路径：导入 → 记住验证结论 → 重开账号详情就地显示
_IMPORT_BODY = r'''
(async () => {
  const toasts = [], modals = [];
  globalThis.toast = (m, t) => toasts.push([String(m), t || '']);
  globalThis.confirm = () => true;
  globalThis.withLoading = (btn, fn) => fn();
  globalThis.closeModal = () => {};
  globalThis.render = async () => {};
  globalThis.current = 'accounts';        // accounts.js 里的当前页名（真实运行时由 app.js 给）
  globalThis.openModal = (title, html) => modals.push({ title: String(title), html: String(html) });
  globalThis.canUseHost = () => false;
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
    refreshAccount: () => Promise.resolve({ ok: false }),
    importLocal: () => Promise.resolve(fixture.importResponse),
  };
  const btn = { dataset: { target: '1', source: 'x' }, closest: () => ({ dataset: { platform: 'workbuddy' } }) };
  await importLocal(btn);
  return { modals: modals.map(m => m.html), toasts };
})()
'''


def _import_and_render(tmp_path, item, import_response):
    return run_node(tmp_path, _IMPORT_BODY, {"item": item, "importResponse": import_response})


# ------------------------------------------------------------------ ① 终态步骤条：无「重试」、含客户端名与按钮名

def test_revoked_step_bar_has_no_retry_wording_and_names_client_and_buttons(client, tmp_path):
    aid = _acct("local")
    _revoke(aid)
    item = _item(aid)
    guide = item["relogin_guide"]

    # 三步 + 当前步（后端给序号，面板据此高亮）
    assert guide["state"] == "revoked"
    assert guide["steps"] == ["client_relogin", "panel_reimport_local", "verify_after_import"]
    assert guide["current"] == 0
    assert item["terminal"] is True

    html = _guide_html(tmp_path, dict(guide, account_id=1))
    assert 'data-role="relogin-bar"' in html
    assert html.count("data-step=") == 3                      # 三步都画出来了
    assert 'class="relogin-step current"' in html              # 当前步高亮
    assert html.count('class="relogin-step"') == 2             # 其余两步不高亮
    # 每步一句「现在你要做什么」，客户端名与面板按钮名都写在句子里
    for needle in (CLIENT, "「凭据」", "「从本机客户端导入」", "「导入」", "自动做一次只读验证"):
        assert needle in html, (needle, html)
    # 终态不许出现「重试即可恢复」这类误导文案
    assert "重试" not in html
    assert "稍后再试" not in html and "再试一次" not in html

    # 疑似被吊销走另一套序列（先去客户端确认，不是直接重登）
    stale = credential_probe.relogin_guide("workbuddy", credential_probe.STALE, "local", local_import=True)
    assert stale["steps"] == ["client_check", "panel_reimport_local", "verify_after_import"]
    # 临时失败走第三套序列：不给人工步骤，等自动重试（且明确不是终态）
    transient = credential_probe.relogin_guide("workbuddy", credential_probe.TRANSIENT, "local")
    assert transient["steps"] == ["auto_retry"] and transient["current"] == 0
    assert transient["entry"] == "" and transient["copy"] == []
    assert len({tuple(item["relogin_guide"]["steps"]), tuple(stale["steps"]), tuple(transient["steps"])}) == 3


# ------------------------------------------------------------------ ② external：没有 refresh / 续期 / 重新导入入口

def test_external_source_shows_no_refresh_or_reimport_entry(client, tmp_path):
    aid = _acct("external", uid=U2)
    _revoke(aid)
    item = _item(aid)
    guide = item["relogin_guide"]
    assert guide["kind"] == "external" and guide["entry"] == ""

    html = _guide_html(tmp_path, dict(guide, account_id=1))
    assert 'data-kind="external"' in html
    assert 'data-act="reimport-credential"' not in html          # 不给重新导入入口
    assert "refresh" not in html.lower() and "renew" not in html.lower()
    assert CLIENT in html and "只读" in html                      # 仍然说清去哪台客户端、本处只读
    # 只读来源还是要能复制凭据文件路径（只读信息，不含令牌），方便去客户端找
    assert 'data-act="copy-relogin"' in html


# ------------------------------------------------------------------ ③ 一键复制：内容等于预期路径，且不含密钥

def test_copy_button_copies_the_expected_path_and_no_secret(client, tmp_path):
    aid = _acct("local")
    _revoke(aid)
    item = _item(aid)
    guide = item["relogin_guide"]
    copies = {c["code"]: c["value"] for c in guide["copy"]}
    assert copies["relogin_copy_path"] == CRED_PATH
    assert copies["relogin_copy_client"] == CLIENT

    token = _token_of(aid)
    assert token not in json.dumps(item, ensure_ascii=False)      # 台账项本身不带令牌

    body = r"""
(async () => {
  const toasts = [];
  globalThis.toast = (m, t) => toasts.push([String(m), t || '']);
  const html = reloginGuideHtml({ account_id: 1, relogin_guide: fixture.guide });
  // 页面上每个「复制」按钮都点一次：各自写进剪贴板的就是按钮旁显示的那段文本
  const copies = [...html.matchAll(/data-copy="([^"]*)"/g)].map(m => m[1]);
  const wrote = [];
  navigator.clipboard = { writeText: t => { wrote.push(String(t)); return Promise.resolve(); } };
  for (const text of copies) await copyReloginText({ dataset: { copy: text } });
  return { html, copies, wrote, toasts };
})()
"""
    out = run_node(tmp_path, body, {"guide": dict(guide, account_id=1)})
    assert out["copies"] == [CLIENT, CRED_PATH]                # 客户端名 + 凭据文件路径，都摆在按钮旁
    assert out["wrote"] == [CLIENT, CRED_PATH]                  # 点一下真的各自写进剪贴板
    assert CRED_PATH in out["wrote"]
    assert out["toasts"] and "复制" in out["toasts"][0][0]
    token = _token_of(aid)
    for text in out["wrote"]:
        assert token not in text and token[:24] not in text
    assert token not in out["html"]
    assert token[:24] not in out["html"]
    assert "refreshToken" not in out["html"] and "accessToken" not in out["html"]


# ------------------------------------------------------------------ ④ 导入 + 探针通过：就地显示成功 + 台账记最后成功鉴权

def test_import_then_passing_probe_is_shown_in_place_and_records_the_auth(client, monkeypatch, tmp_path):
    aid = _acct("local")
    _revoke(aid)
    seen = _replay(monkeypatch, lambda: AdapterResult(result="ok"))
    _client_login(monkeypatch, uid=U1, sid="sess-new")

    res = client.post(IMPORT_URL, json={"platform": "workbuddy", "source": "local", "account_id": str(aid)})
    assert res.status_code == 200, res.text
    verify = res.json()["reimport_verify"]
    assert verify["ok"] is True and seen["probe"] == 1
    # 台账：这次只读探针就是「最后成功鉴权」
    assert credential_probe.last_auth_ok_at(aid).startswith("2026-12-27T07:30")
    item = _item(aid)
    assert item["liveness_state"] == "alive" and item["relogin_guide"] is None

    out = _import_and_render(tmp_path, dict(item, account_id=1), {"reimport_verify": verify})
    html = out["modals"][-1]
    assert 'data-role="relogin-result"' in html and 'data-ok="1"' in html
    assert "已导入，验证通过" in html
    assert "鉴权成功" in html and "2026-12-27" in html          # 时间就地显示
    assert "最后成功鉴权" in html
    assert '<details' not in html                              # 成功不需要展开失败原因


# ------------------------------------------------------------------ ⑤ 探针仍失败：就地显示失败 + 可展开平台原文

def test_failed_probe_is_shown_as_failure_with_collapsible_platform_text(client, monkeypatch, tmp_path):
    aid = _acct("local")
    _revoke(aid)
    _replay(monkeypatch, lambda: AdapterResult(
        result="no_session", session_valid=False, code="401", message=REVOKED_TEXT,
        detail={"auth_failure": "revoked", "platform_error": "invalid_token",
                "platform_error_description": REVOKED_TEXT, "http_status": 401}))
    _client_login(monkeypatch, uid=U1, sid="sess-new")

    res = client.post(IMPORT_URL, json={"platform": "workbuddy", "source": "local", "account_id": str(aid)})
    assert res.status_code == 200, res.text
    verify = res.json()["reimport_verify"]
    assert verify["ok"] is False and REVOKED_TEXT in json.dumps(verify, ensure_ascii=False)
    assert db.one("SELECT status FROM accounts WHERE id = ?", (aid,))["status"] == "expired"
    assert credential_probe.last_auth_ok_at(aid) == ""          # 失败不许被记成一次成功鉴权
    item = _item(aid)
    assert item["liveness_state"] == "revoked" and item["terminal"] is True

    out = _import_and_render(tmp_path, dict(item, account_id=1), {"reimport_verify": verify})
    html = out["modals"][-1]
    assert 'data-role="relogin-result"' in html and 'data-ok="0"' in html
    assert "验证没有通过" in html and "鉴权失败" in html
    assert "已导入，验证通过" not in html                        # 失败绝不显示成成功
    # 失败原因：默认收起（<details> 不带 open），展开就是平台原文
    assert '<details data-role="relogin-failure-detail"' in html
    assert '<details open' not in html
    assert REVOKED_TEXT in html                                 # 平台原文进页面
    assert "invalid_token" in html                              # 平台错误码也留着
    # 重登引导还在（仍是终态），且这次导入失败后会提示先回第一步
    assert 'data-role="relogin-guide"' in html
    assert "上次重新导入" in html


# ------------------------------------------------------------------ ⑥ 导入身份不一致：拒绝且不写库

def test_import_of_a_different_identity_is_still_rejected_and_nothing_is_written(client, monkeypatch):
    aid = _acct("local", uid=U1)
    _revoke(aid)
    seen = _replay(monkeypatch, lambda: AdapterResult(result="ok"))
    _client_login(monkeypatch, uid=OTHER)
    before = _snapshot(aid)

    res = client.post(IMPORT_URL, json={"platform": "workbuddy", "source": "local", "account_id": str(aid)})

    assert res.status_code == 409, res.text
    assert "不是同一个账号" in res.text and U1 in res.text and OTHER in res.text
    assert _snapshot(aid) == before                              # 一个字都没写
    assert seen["probe"] == 0 and seen["refresh"] == 0


# ------------------------------------------------------------------ ⑦ i18n：中英齐全 + 未知 code 兜底

_NEW_CODES = {
    "relogin_step_no": {"n": 2},
    "relogin_now": {},
    "relogin_step_title_client_relogin": {},
    "relogin_step_title_client_check": {},
    "relogin_step_title_panel_reimport_local": {},
    "relogin_step_title_panel_browser_login": {},
    "relogin_step_title_panel_paste": {},
    "relogin_step_title_external_readonly": {},
    "relogin_step_title_panel_sync": {},
    "relogin_step_title_reexport": {},
    "relogin_step_title_verify_after_import": {},
    "relogin_step_title_auto_retry": {},
    "relogin_step_title_unknown": {},
    "relogin_auto_retry": {},
    "relogin_copy_btn": {},
    "relogin_copy_client": {},
    "relogin_copy_path": {},
    "relogin_copied": {},
    "relogin_copy_failed": {},
    "relogin_verify_ok": {"at": "2026-12-27T07:30:00"},
    "relogin_verify_fail": {"at": "2026-12-27T07:30:00"},
    "relogin_verify_detail": {},
    "relogin_verify_kind": {},
    "relogin_verify_platform": {},
    "relogin_verify_http": {},
    "relogin_retry_hint": {"at": "2026-12-27T07:30:00"},
}


def test_new_wizard_strings_exist_in_both_languages_and_unknown_codes_fall_back(tmp_path):
    body = r'''
(async () => {
  const I = window.AIC_I18N_CORE;
  const texts = {};
  for (const [code, params] of Object.entries(fixture.codes)) texts[code] = I.text(code, params);
  const unknownCopy = reloginGuideHtml({ account_id: 7, relogin_guide: {
    kind: 'local', state: 'revoked', client: CLIENT, steps: ['client_relogin'], current: 0, entry: '',
    copy: [{ code: 'no_such_copy', value: '/tmp/x' }] } });
  const unknownStep = reloginGuideHtml({ account_id: 7, relogin_guide: {
    kind: 'local', state: 'revoked', client: CLIENT, steps: ['no_such_step'], current: 0, entry: '', copy: [] } });
  return {
    texts,
    unknownText: I.text('no_such_code', { a: 1 }),
    unknownCopy, unknownStep,
    english: Object.fromEntries(Object.entries(texts).map(([code, zh]) => [code, I.t(zh)])),
  };
})()
'''.replace("CLIENT", json.dumps(CLIENT))
    out = run_node(tmp_path, body, {"codes": _NEW_CODES})

    assert all(out["texts"].values()), {k: v for k, v in out["texts"].items() if not v}
    assert "{n}" not in out["texts"]["relogin_step_no"]
    assert "{at}" not in out["texts"]["relogin_verify_ok"]
    assert out["texts"]["relogin_verify_ok"].startswith("鉴权成功")
    assert out["texts"]["relogin_verify_fail"].startswith("已导入，但验证没有通过")
    # 英文：每一句都翻成英文（参数是 ASCII 时不剩中文）
    cjk = re.compile(r"[\u4e00-\u9fff]")
    left = {c: en for c, en in out["english"].items() if cjk.search(en) or en == out["texts"][c]}
    assert not left, left
    # 未知 code：空串（不把 code 丢给用户）；未知步骤码 / 未知复制标签都不崩、不露 code
    assert out["unknownText"] == ""
    assert "no_such_step" not in out["unknownStep"]
    assert out["texts"]["relogin_step_title_unknown"] in out["unknownStep"]
    assert "no_such_copy" not in out["unknownCopy"] and '/tmp/x' in out["unknownCopy"]
