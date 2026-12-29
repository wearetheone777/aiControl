"""告警条目一键处理（2026-12-29）：每条未读告警给「最合适的下一步动作」，动作后自动核验。

改动前：告警条把「哪条没处理」摆到了首页，但每一行只有「去处理」一个出口，类型各不相同
（登录失效 / 快到期 / 续期失败 / 演练失败 / 签到连续失败），用户得自己找入口。
本文件的五组用例锁住改法（先红后绿）：
  ① 每种 kind 映射到预期动作（表驱动：主按钮 + 次按钮 + 落点）；
  ② 未知 kind 走「查看详情」兜底，不是一个没有出口的空行；
  ③ 动作之后自动核验：已解决 → 归档（标已读 + 写下解决方式）；未解决 → 保留未读并把本次尝试写进去；
  ④ 导航动作不触发任何写操作（监视：续期 / 签到 / 演练入口一次未被调，且只写了告警台账）；
  ⑤ 中英文案正确（英文界面一个字的中文都不许有）。

反向验证（②的反面）：把 ``alert_actions.FALLBACK_PLAN`` 换成空计划 → ② 必红。

数据目录 AICTRL_DATA_DIR=backend/tests/.testdata（与其他用例共用这一个目录，不碰用户真实 backend/data）。
"""
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import config, db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402
from app.services import alert_actions, cred_alert_center  # noqa: E402

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")
CJK = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")


def _now() -> datetime:
    return config.now().replace(tzinfo=None)


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def add(alias="甲", platform="loomy", cred=None, status="active", issued_hours_ago=2):
    fields = {"platform": platform, "alias": alias, "status": status, "created_at": db.now()}
    if cred is not None:
        fields["credential_ref"] = security.encrypt(json.dumps(cred, ensure_ascii=False))
    if issued_hours_ago is not None:
        fields["credential_issued_at"] = (_now() - timedelta(hours=issued_hours_ago)).isoformat()
    return db.insert("accounts", fields)


def add_expiring(alias="甲", hours=5.0):
    """一个「访问令牌还剩 N 小时」的账号 → 一条 expiring_soon 告警。"""
    return add(alias, cred={"token": "opaque-token",
                            "expiresAt": int((_now() + timedelta(hours=hours)).timestamp())})


def add_expired(alias="甲"):
    """一个已经被判失效的账号 → 一条 no_session 告警。"""
    return add(alias, status="expired", cred={"token": "opaque-token"})


def first_alert(client, kind=None):
    out = client.get("/api/credential-alerts").json()
    for item in out["items"]:
        if kind is None or item["kind"] == kind:
            return out, item
    raise AssertionError(f"没有 {kind} 告警：{[(i['kind'], i['id']) for i in out['items']]}")


# ============================================================ ① 每种 kind 映射到预期动作（表驱动）
#: (kind, 主按钮动作, 主落点, 次按钮动作, 次落点)；落点里 (page, act)，账号类页面另带 account_id
PLAN_CASES = [
    ("no_session", "relogin", ("accounts", "detail"), "browser_reimport", ("accounts", "credential")),
    ("expired", "relogin", ("accounts", "detail"), "browser_reimport", ("accounts", "credential")),
    ("expiring_soon", "renew_now", ("accounts", "detail"), "renew_log", ("runlog", None)),
    ("renew_failed", "renew_now", ("accounts", "detail"), "renew_log", ("runlog", None)),
    ("backup_drill_inconsistent", "drill_rerun", ("jobs", None), "drill_detail", ("jobs", "drill_detail")),
    ("backup_drill_failed", "drill_rerun", ("jobs", None), "drill_detail", ("jobs", "drill_detail")),
    ("checkin_failure_streak", "fail_samples", ("checkins", None), "rerun_checkin", ("checkins", None)),
]


@pytest.mark.parametrize("kind,primary,primary_route,secondary,secondary_route", PLAN_CASES)
def test_each_kind_maps_to_its_matching_action(kind, primary, primary_route, secondary, secondary_route):
    """① 映射表就这一处：主按钮是该类型最该做的那一步，次按钮是备选，落点对得上。"""
    plan = alert_actions.plan_for(kind, account_id=41)
    assert plan["primary"]["action"] == primary
    assert plan["secondary"]["action"] == secondary
    assert plan["primary"]["label"] == "cred_alert_act_" + primary
    for slot, (page, act) in (("primary", primary_route), ("secondary", secondary_route)):
        route = plan[slot]["route"]
        assert route["page"] == page
        assert route.get("act") == act
        # 账号类落点带上账号：不然「去处理」落在一个没有上下文的页面上
        if page == "accounts":
            assert route["account_id"] == 41
        else:
            assert "account_id" not in route


@pytest.mark.parametrize("kind", [case[0] for case in PLAN_CASES])
def test_api_rows_carry_the_action(kind):
    """① 接口层同样给动作：凭据类告警来自账号状态，系统类告警来自 record()。"""
    def add_renew_failed():
        aid = add_expiring("计")
        db.update("accounts", aid, {"renew_fail_count": 2})
        return aid

    plant = {"no_session": lambda: add_expired(), "expired": lambda: add(
        "乙", cred={"token": "opaque-token", "expiresAt": int((_now() - timedelta(hours=5)).timestamp())}),
        "expiring_soon": lambda: add_expiring(), "renew_failed": add_renew_failed}
    if kind in plant:
        plant[kind]()
    elif kind in ("backup_drill_inconsistent", "backup_drill_failed"):
        cred_alert_center.record(kind, reason="演练对账发现 3 张表行数不一致", account_id=0)
    else:
        cred_alert_center.record(kind, reason="同根因连续失败 3 次", account_id=add("丙"), alias="丙")
    with TestClient(app) as c:
        out, item = first_alert(c, kind)
    plan = alert_actions.plan_for(kind, item["account_id"])
    assert item["actions"]["primary"]["action"] == plan["primary"]["action"]
    assert item["actions"]["secondary"]["action"] == plan["secondary"]["action"]
    assert item["actions"]["primary"]["route"] == plan["primary"]["route"]


# ==================================================== ② 未知 kind 兜底「查看详情」，不是空行

def test_unknown_kind_falls_back_to_detail_instead_of_nothing():
    plan = alert_actions.plan_for("some_new_kind_from_the_future", account_id=7)
    assert plan["primary"]["action"] == "detail"
    assert plan["primary"]["label"] == "cred_alert_act_detail"
    assert plan["primary"]["route"] == {"page": "accounts", "act": "detail", "account_id": 7}
    # 兜底也要有出口：主按钮存在（次按钮可以为空，但不能两个都空）
    assert plan["secondary"] is None or plan["secondary"]["action"]


def test_unknown_kind_alert_still_gets_a_button(client):
    """② 台账里真有一条没登记过的 kind 时，接口照样给「查看详情」，不给空白。"""
    aid = add_expired("丁")
    cred_alert_center.record("brand_new_system_kind", reason="某种还没人登记过的结论", account_id=aid, alias="丁")
    out, item = first_alert(client, "brand_new_system_kind")
    assert item["actions"]["primary"]["action"] == "detail"
    assert item["actions"]["primary"]["route"]["page"] == "accounts"
    assert item["attempt"] is None


# ============================================ ③ 动作后自动核验：解决归档 / 未解决保留

def test_unresolved_attempt_keeps_the_alert_and_writes_the_result(client):
    """③ 未解决：告警保留未读，并把本次尝试的动作、时间、结论、原因写进同一条。"""
    aid = add_expiring("甲", hours=5.0)
    out, item = first_alert(client, "expiring_soon")
    res = client.post("/api/credential-alerts/act", json={"id": item["id"], "action": "renew_now"}).json()
    assert res["ok"] is True and res["resolved"] is False
    assert res["attempt"]["action"] == "renew_now"
    assert res["attempt"]["result"] == "unresolved"
    assert res["attempt"]["at"] and res["attempt"]["count"] == 1
    # 没解决就写下「此刻的状态」：与 credential_watch 给这条告警的原文一致
    current_reason = [x for x in cred_alert_center.collect(_now())
                      if (x["account_id"], x["kind"]) == (aid, "expiring_soon")][0]["reason_text"]
    assert res["attempt"]["note"] == current_reason, res["attempt"]["note"]
    assert "5" in current_reason and "过期" in current_reason
    # 仍算未读，且行上带着上一次尝试（下一次点开的人知道试过什么）
    after = client.get("/api/credential-alerts").json()
    row = [x for x in after["items"] if x["id"] == item["id"]]
    assert row, "未解决的告警被当成已解决归档了"
    assert row[0]["attempt"]["action"] == "renew_now"
    assert row[0]["attempt"]["result"] == "unresolved"
    stored = db.one("SELECT * FROM cred_alerts WHERE id = ?", (item["id"],))
    assert stored["read_at"] is None and stored["attempt_count"] == 1
    assert stored["last_attempt_result"] == "unresolved"
    # 第二次尝试：次数累加，不覆盖成 1
    res2 = client.post("/api/credential-alerts/act", json={"id": item["id"], "action": "renew_log"}).json()
    assert res2["attempt"]["count"] == 2 and res2["attempt"]["action"] == "renew_log"


def test_resolved_attempt_archives_the_alert_and_records_how(client):
    """③ 已解决：标已读归档，并把「用哪个动作解决的」写在条上。"""
    aid = add_expired("甲")
    out, item = first_alert(client, "no_session")
    # 用户按向导重登 / 重导之后，账号恢复正常（这里直接改库模拟「登录态回来了」）
    db.update("accounts", aid, {"status": "active"})
    db.update("accounts", aid, {"credential_ref": security.encrypt(json.dumps(
        {"token": "opaque-token", "expiresAt": int((_now() + timedelta(hours=80)).timestamp())}))})
    res = client.post("/api/credential-alerts/act", json={"id": item["id"], "action": "relogin"}).json()
    assert res["resolved"] is True
    assert res["attempt"]["result"] == "resolved"
    assert res["summary"]["unread"] == 0
    stored = db.one("SELECT * FROM cred_alerts WHERE id = ?", (item["id"],))
    assert stored["read_at"], "已解决的告警没有归档"
    assert stored["last_attempt_action"] == "relogin" and stored["last_attempt_result"] == "resolved"
    assert client.get("/api/credential-alerts").json()["items"] == []


def test_act_rejects_unknown_action_and_missing_alert(client):
    """③的边界：动作不属于这个类型 → 422（不静默执行）；告警不在 → 404。"""
    add_expiring("甲")
    _, item = first_alert(client, "expiring_soon")
    bad = client.post("/api/credential-alerts/act", json={"id": item["id"], "action": "relogin"})
    assert bad.status_code == 422, bad.text
    gone = client.post("/api/credential-alerts/act", json={"id": 999999, "action": "renew_now"})
    assert gone.status_code == 404, gone.text
    empty = client.post("/api/credential-alerts/act", json={"id": item["id"]})
    assert empty.status_code == 422, empty.text
    # 拒掉的请求不留痕迹（不能把别人的尝试记录改掉）
    assert db.one("SELECT * FROM cred_alerts WHERE id = ?", (item["id"],))["attempt_count"] == 0


# ================================== ④ 导航动作不触发任何写操作（监视断言）
def test_action_never_triggers_any_write_outside_the_alert_ledger(client, monkeypatch):
    """④ 动作只「送人过去」：续期 / 签到 / 演练的入口一次都没被调，写的表只有告警台账。"""
    from app.services import backup_drill_job, checkin_service, credential_watch

    touched = []
    monkeypatch.setattr(credential_watch, "run", lambda *a, **k: touched.append("renew"))
    monkeypatch.setattr(checkin_service, "run_checkin", lambda *a, **k: touched.append("checkin"))
    monkeypatch.setattr(backup_drill_job, "run", lambda *a, **k: touched.append("drill"))
    written = []
    orig_update, orig_insert, orig_execute = db.update, db.insert, db.execute

    def spy_update(table, *a, **k):
        written.append(table)
        return orig_update(table, *a, **k)

    def spy_insert(table, *a, **k):
        written.append(table)
        return orig_insert(table, *a, **k)

    def spy_execute(sql, *a, **k):
        word = str(sql or "").strip().split()[0].upper()
        if word in ("INSERT", "UPDATE", "DELETE"):
            written.append(str(sql).split()[2] if word == "UPDATE" else word)
        return orig_execute(sql, *a, **k)

    add_expired("甲")
    _, item = first_alert(client, "no_session")
    before = db.one("SELECT status, credential_ref, renew_fail_count FROM accounts WHERE id = ?",
                    (item["account_id"],))
    monkeypatch.setattr(db, "update", spy_update)
    monkeypatch.setattr(db, "insert", spy_insert)
    monkeypatch.setattr(db, "execute", spy_execute)
    res = client.post("/api/credential-alerts/act", json={"id": item["id"], "action": "relogin"}).json()
    monkeypatch.undo()
    assert res["ok"] is True
    assert touched == [], f"动作触发了写操作：{touched}"
    assert set(written) <= {"cred_alerts"}, f"动作写了告警台账之外的表：{sorted(set(written))}"
    after = db.one("SELECT status, credential_ref, renew_fail_count FROM accounts WHERE id = ?",
                   (item["account_id"],))
    assert tuple(after) == tuple(before), "动作改了账号 / 凭据"


# ============================================================ ⑤ 中英文正确（node 跑真页面函数）
_NODE_LOADER = r"""const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
function stubEl() {
  return { innerHTML: '', textContent: '', value: '', dataset: {}, hidden: false, disabled: false,
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } }, style: {},
    appendChild() {}, remove() {}, addEventListener() {}, focus() {}, blur() {}, click() {},
    setAttribute() {}, getAttribute() { return null; }, hasAttribute() { return false; },
    querySelector() { return null; }, querySelectorAll() { return []; }, closest() { return null; } };
}
const ctx = {
  console, URL, URLSearchParams, Date, JSON, Math, Number, String, Object, Array, Promise, Error, RegExp,
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: process.env.FE_LANG || 'zh-CN' },
  location: { reload() {}, href: 'http://127.0.0.1/', search: '', hash: '' },
  history: { replaceState() {} },
  Icon: () => '',
};
ctx.MutationObserver = class { observe() {} disconnect() {} };
ctx.NodeFilter = { SHOW_ELEMENT: 1, SHOW_TEXT: 4, FILTER_ACCEPT: 1 };
ctx.document = {
  activeElement: null,
  querySelector: () => null, querySelectorAll: () => [],
  addEventListener() {}, removeEventListener() {},
  getElementById: () => null,
  createElement: () => stubEl(),
  createTreeWalker: () => ({ nextNode: () => null }),
  body: stubEl(), documentElement: stubEl(),
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
for (const rel of ['i18n-en.js', 'i18n.js', 'icons.js', 'ui.js', 'labels.js', 'pages/dashboard.js']) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
ctx.fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));
const body = '(async () => {' + fs.readFileSync(process.env.FE_BODY, 'utf8') + '\n})()';
const out = vm.runInContext(body, ctx, { filename: 'body.js' });
Promise.resolve(out).then(v => process.stdout.write(JSON.stringify(v)),
  e => { console.error(e && e.stack || e); process.exit(1); });"""


#: 按真实接口形状造一条告警：actions 就是后端给的那份，attempt 为上次尝试。
ALERT_ACTION_ROWS = [
    (1, "no_session", "登录失效", "relogin", "browser_reimport"),
    (2, "expired", "凭据已失效", "relogin", "browser_reimport"),
    (3, "expiring_soon", "凭据即将到期", "renew_now", "renew_log"),
    (4, "renew_failed", "续期失败", "renew_now", "renew_log"),
    (5, "backup_drill_inconsistent", "备份演练不一致", "drill_rerun", "drill_detail"),
    (6, "backup_drill_failed", "备份演练失败", "drill_rerun", "drill_detail"),
    (7, "checkin_failure_streak", "签到同根因连续失败", "fail_samples", "rerun_checkin"),
    (8, "brand_new_kind", "凭据告警", "detail", ""),
]


def _alert_rows_payload():
    items = []
    for row_id, kind, label, primary, secondary in ALERT_ACTION_ROWS:
        plan = {"primary": {"action": primary, "label": "cred_alert_act_" + primary,
                            "route": {"page": "accounts", "act": "detail", "account_id": 40 + row_id}},
                "secondary": ({"action": secondary, "label": "cred_alert_act_" + secondary,
                               "route": {"page": "checkins"}} if secondary else None)}
        items.append({"id": row_id, "account_id": 40 + row_id, "alias": f"Qwen {row_id}",
                      "platform": "qwenwork", "kind": kind, "kind_label": label,
                      "reason": {"code": "revoked_terminal", "params": {}},
                      "reason_text": "登录态已被服务端吊销（终态，不会自动重试）",
                      "reason_detail": None, "relative": {"code": "relative.unknown", "params": {}},
                      "relative_text": "到期时间未知", "expire_at": None, "expires_in_hours": None,
                      "event_date": "2026-12-29", "action": "", "action_label": "",
                      "seen_at": "2026-12-29T08:00:00", "read_at": None,
                      "actions": plan,
                      "attempt": ({"action": primary, "label": "cred_alert_act_" + primary,
                                   "at": "2026-12-29T11:20:00", "result": "unresolved",
                                   "note": "登录态已被服务端吊销", "count": 1} if row_id == 1 else None)})
    return {"ok": True, "unread": len(items), "accounts": len(items), "items": items,
            "kinds": {item["kind"]: 1 for item in items}}


def run_node(tmp_path, body, fixture, lang):
    if NODE is None:
        pytest.skip("没装 node：页面函数是 JS，跑不了")
    fx = tmp_path / "fixture.json"
    fx.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    loader = tmp_path / "loader.js"
    loader.write_text(_NODE_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx), "FE_BODY": str(bodyf), "FE_LANG": lang}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8",
                         timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _plain(html: str) -> str:
    """HTML → 页面文字（去标签 + 还原几个常见实体），断言文案时用它，别跟转义过的源码比。"""
    text = re.sub(r"<[^>]+>", " ", html or "")
    return text.replace("&#39;", "'").replace("&quot;", '"').replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")


_RENDER = r"""
  const html = fixture.rows.map(credAlertRowHtml).join('');
  return { lang: (window.I18N && I18N.lang) || '', html,
           labels: Object.fromEntries(['relogin','browser_reimport','renew_now','renew_log','drill_rerun',
             'drill_detail','fail_samples','rerun_checkin','detail'].map(code =>
             [code, I18N.alertText('cred_alert_act_' + code)])) };
"""


@needs_node
def test_action_buttons_are_localised(tmp_path):
    """⑤ 中英文案：九个动作码两语言都有整句，英文界面一个字的中文都不许出现。"""
    fx = {"rows": _alert_rows_payload()["items"]}
    zh = run_node(tmp_path, _RENDER, fx, "zh-CN")
    assert zh["lang"] == "zh"
    assert zh["labels"] == {"relogin": "重新登录", "browser_reimport": "从浏览器重导",
                            "renew_now": "立即续期尝试", "renew_log": "查看续期记录",
                            "drill_rerun": "重跑演练", "drill_detail": "查看演练详情",
                            "fail_samples": "看失败样本", "rerun_checkin": "重跑该账号签到",
                            "detail": "查看详情"}
    for want in ("重新登录", "从浏览器重导", "立即续期尝试", "查看续期记录", "重跑演练",
                 "查看演练详情", "看失败样本", "重跑该账号签到", "查看详情", "上次尝试"):
        assert want in zh["html"], f"中文行里缺「{want}」"
    en = run_node(tmp_path, _RENDER, fx, "en-US")
    assert en["lang"] == "en"
    # 按钮文字进过 HTML 转义（撇号会变成 &#39;）：比对的是页面上的文字，不是原始标签
    text = _plain(en["html"])
    leftover = CJK.findall(text)
    assert not leftover, f"英文界面的告警动作里还有中文：{leftover} —— {text}"
    for want in ("Sign in again", "Import from browser", "Try renewing now", "See renewal history",
                 "Run the drill again", "See drill details", "See failure samples",
                 "Re-run this account's check-in", "See details"):
        assert want in text, f"英文行里缺「{want}」 —— {text}"


_NAV = r"""
  const nav = [];
  const calls = [];
  window.toast = () => {};   // node 环境没有 #toast 节点，桩掉
  window.render = async page => { nav.push('page:' + page); };
  window.current = 'dashboard';
  window.openAccountDetail = id => nav.push('detail:' + id);
  window.openCredentialEditor = id => nav.push('credential:' + id);
  window.showJobsDrillDetail = () => nav.push('drill-detail');
  const rowOf = item => ({ dataset: { id: String(item.id) }, closest() { return null; } });
  window.API = new Proxy({}, { get: (t, name) => (...args) => {
    calls.push(name);
    return Promise.resolve({ ok: true, resolved: false, attempt: { action: args[0].action,
      at: '2026-12-29T11:31:00', result: 'unresolved', note: '登录态已被服务端吊销', count: 1 } });
  } });
  const el = item => ({ dataset: { id: String(item.id), action: item.actions.primary.action,
    page: item.actions.primary.route.page, go: item.actions.primary.route.act || '',
    accountId: String(item.actions.primary.route.account_id || '') }, closest: () => null });
  const item = fixture.rows[0];
  await credAlertAct(el(item));
  return { nav, calls };
"""


@needs_node
def test_clicking_the_action_reaches_the_entry_and_calls_no_other_api(tmp_path):
    """①⑤ 点主按钮：落点走对（重登向导），且只调了登记/核验那一个接口——没有别的写请求。"""
    fx = {"rows": _alert_rows_payload()["items"]}
    out = run_node(tmp_path, _NAV, fx, "zh-CN")
    assert out["nav"][0] == "page:accounts"
    assert "detail:41" in out["nav"], out["nav"]
    assert out["calls"] == ["credAlertAct"], out["calls"]
