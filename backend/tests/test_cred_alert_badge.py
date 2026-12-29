"""凭据告警顶到面板首页（2026-12-29）。

为什么要有这批用例：12-28 用户定了「通知渠道先不配」，千问 #39 的两条凭据到期预警（提前 42.6h /
18.6h 生成）全部按 ``status=skipped`` 落库，面板上没有任何出口，账号在 12-29 02:05 静默过期。
没有通知渠道时，面板首页就是唯一出口——这批用例锁五件事：

  ① 有 ``expiring_soon`` / ``expired`` 时，首页汇总里必须包含它们与原因（含相对 + 绝对到期时间）；
  ② 未读按 ``(账号, 事件类型, 日期)`` 去重：同日重复同步只算一条，换了日期才是一条新的未读；
  ③ 标记已读后计数下降，且「重启」（新进程 / 新 app 实例）后仍为已读（落库，不用 localStorage）；
  ④ 没有任何需处理项时首页不出告警条；接口读不到也不出条、不抛错；
  ⑤ 接口不返回任何令牌 / Cookie / 凭据路径字段。

反向验证（②的反面）：把 ``KEY_COLUMNS`` 里的 ``event_date`` 去掉 → ② 必红（第二条未读进不来，
“去重键缺日期导致告警永不发”就是历史上的真 bug）。

数据目录 AICTRL_DATA_DIR=backend/tests/.testdata（本文件独占，不碰用户真实 backend/data）。
"""
import json
import os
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
from app.services import cred_alert_center  # noqa: E402

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")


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
    """一个账号（凭据加密存在 credential_ref 里，与生产一致）。"""
    fields = {"platform": platform, "alias": alias, "status": status, "created_at": db.now()}
    if cred is not None:
        fields["credential_ref"] = security.encrypt(json.dumps(cred, ensure_ascii=False))
    if issued_hours_ago is not None:
        fields["credential_issued_at"] = (_now() - timedelta(hours=issued_hours_ago)).isoformat()
    return db.insert("accounts", fields)


# ⑤ 用的假凭据原文（只为验证「响应里一个字都不能出现」），不是真实密钥
FAKE_ACCESS = "fake-access-token-abc123"
FAKE_REFRESH = "fake-refresh-token-def456"
FAKE_COOKIE = "ck-" + FAKE_ACCESS + "-tail"


# ================================================================ ① 需处理项出现在首页汇总里
@pytest.mark.parametrize("case", ["expiring_soon", "expired"])
def test_summary_contains_expiring_and_expired_with_reason(client, case):
    if case == "expiring_soon":
        # 还剩 5 小时（默认阈值 72h）→ 即将到期
        aid = add("千问 39", platform="loomy",
                  cred={"token": "opaque-token", "expiresAt": int((_now() + timedelta(hours=5)).timestamp())})
        want_kind, want_words = "expiring_soon", ["即将到期"]
    else:
        # 令牌已经过期 → 已失效
        aid = add("小浣熊 41", platform="loomy",
                  cred={"token": "opaque-token", "expiresAt": int((_now() - timedelta(hours=5)).timestamp())})
        want_kind, want_words = "expired", ["已失效"]

    out = client.get("/api/credential-alerts").json()
    assert out["ok"] is True and out["unread"] == 1
    item = out["items"][0]
    assert item["account_id"] == aid and item["kind"] == want_kind
    assert any(word in item["kind_label"] for word in want_words)
    # 原因不能是空话；相对与绝对到期时间都要给（只有「还剩 N 小时」用户没法安排）
    # 2026-12-29：原因 / 剩余时间改成 {code, params} 结构化（英文侧按 code 渲染），中文原文另给一份
    assert item["reason_text"].strip()
    assert item["reason"]["code"] and isinstance(item["reason"]["params"], dict)
    assert item["relative_text"].strip()
    assert item["relative"]["code"].startswith("relative.")
    assert item["expire_at"]
    assert item["alias"] and item["platform"] == "loomy"
    assert out["accounts"] == 1


# ============================================== ② 未读按 (账号, 类型, 日期) 去重，同日不重复计
@pytest.mark.parametrize("day_offset, expected", [(0, 1), (1, 2)])
def test_unread_is_deduped_by_account_kind_and_date(client, day_offset, expected):
    """同一天里反复同步只算一条；第二天仍未处理（事件日期变了）就是新的一条未读。

    「换了日期要新增」这一半是关键：去重键里少了日期，第二天的告警就永远进不来。
    这里用 status='expired' 的账号，让事件类型在两天里保持 no_session 不变，
    这样计数变化只可能来自「日期进没进去重键」。
    """
    add("已失效账号", platform="loomy", status="expired")
    now = _now()
    cred_alert_center.summary(now=now)                                # 第一次：记一条未读
    out = cred_alert_center.summary(now=now + timedelta(minutes=5))   # 同日再同步：不重复计
    assert out["unread"] == 1
    for item in out["items"]:
        assert item["event_date"] == now.date().isoformat()
    # 跨天：同一个账号、同一个事件类型，但事件日期变了 → 新的未读
    later = cred_alert_center.summary(now=now + timedelta(days=day_offset, minutes=5))
    assert later["unread"] == expected
    if day_offset:
        assert {item["event_date"] for item in later["items"]} == {
            now.date().isoformat(), (now + timedelta(days=1)).date().isoformat()}
    # 库里真的只有这么多条（去重不是靠前端数出来的）
    rows = db.all("SELECT account_id, kind, event_date FROM cred_alerts")
    assert len(rows) == expected


# ================================================== ③ 标记已读后计数下降，且重启后仍为已读
@pytest.mark.parametrize("how", ["ids", "all"])
def test_mark_read_lowers_count_and_survives_restart(client, how):
    first = add("甲", platform="loomy", status="expired")
    second = add("乙", platform="loomy", status="expired")
    out = client.get("/api/credential-alerts").json()
    assert out["unread"] == 2
    assert {item["account_id"] for item in out["items"]} == {first, second}
    if how == "ids":
        # 只点掉一条：剩 1
        one = out["items"][0]
        after = client.post("/api/credential-alerts/read", json={"ids": [one["id"]]}).json()
        assert after["unread"] == 1
        left = client.get("/api/credential-alerts").json()
        assert left["unread"] == 1
        assert [item["account_id"] for item in left["items"]] == [
            aid for aid in (first, second) if aid != one["account_id"]]
    # 再全部标为已读 → 0
    cleared = client.post("/api/credential-alerts/read", json={"all": True}).json()
    assert cleared["unread"] == 0 and cleared["items"] == []
    assert db.scalar("SELECT COUNT(*) FROM cred_alerts WHERE read_at IS NULL") == 0

    # 「重启」：新起一个 app 实例（新 lifespan、新连接），未读状态从库里读回来
    init_db()
    with TestClient(app) as fresh:
        again = fresh.get("/api/credential-alerts").json()
        assert again["unread"] == 0
        assert again["items"] == []
    # 已读不等于删掉：记录还在（历史可查），只是 read_at 有值
    assert db.scalar("SELECT COUNT(*) FROM cred_alerts") == 2
    assert db.scalar("SELECT COUNT(*) FROM cred_alerts WHERE read_at IS NOT NULL") == 2


def test_mark_read_requires_ids_or_all(client):
    add("甲", platform="loomy", status="expired")
    client.get("/api/credential-alerts")
    r = client.post("/api/credential-alerts/read", json={})
    assert r.status_code == 422, "空的标记已读不该被当成『清全部』"


# ============================================================ ⑤ 接口不返回任何令牌 / Cookie 字段
def test_response_carries_no_credentials(client):
    add("带密钥的账号", platform="loomy", status="expired",
        cred={"accessToken": FAKE_ACCESS, "refresh_token": FAKE_REFRESH,
              "cookies": FAKE_COOKIE, "authFile": "C:/Users/someone/auth.json"})
    raw = client.get("/api/credential-alerts").text
    for secret in (FAKE_ACCESS, FAKE_REFRESH, FAKE_COOKIE):
        assert secret not in raw, f"响应里出现了凭据原文：{secret}"
    assert "auth.json" not in raw, "响应里出现了凭据文件路径"
    body = json.loads(raw)
    keys = {key.lower() for item in body["items"] for key in item}
    for banned in ("token", "access_token", "accesstoken", "refresh_token", "cookie", "cookies",
                   "secret", "authorization", "credential_ref", "credentialref", "authfile", "path"):
        assert banned not in keys, f"响应里出现了凭据字段：{banned}"
    # 展示字段该有的一个不少
    # 2026-12-29 起原因与剩余时间是多带两份字段：结构化 {code, params} 给英文侧渲染，
    # 中文原文（reason_text / relative_text）与补充说明（reason_detail）各一份
    # 2026-12-29 起又多了两份（告警条目一键处理）：actions（这个类型该给的主 / 次动作与落点，映射在
    # services/alert_actions.ACTION_PLANS）与 attempt（上次尝试的动作 / 时间 / 结论 / 原因）。
    # 两者都只放动作码与结论句，不含任何凭据；上面的禁用字段清单与下面的「字段一个不少」口径不变。
    assert set(body["items"][0]) == {"id", "account_id", "alias", "platform", "kind", "kind_label",
                                     "reason", "reason_text", "reason_detail", "expire_at", "expires_in_hours",
                                     "relative", "relative_text", "event_date",
                                     "action", "action_label", "seen_at", "read_at", "actions", "attempt"}
    assert set(body["items"][0]["actions"]) == {"primary", "secondary"}


# ====================================================== ④ 无未读时首页不出告警条（node 跑真页面）
_LOADER = r"""const fs = require('fs');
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
  navigator: { language: 'zh-CN' },
  location: { reload() {}, href: 'http://127.0.0.1/', search: '', hash: '' },
  history: { replaceState() {} },
  Icon: () => '',
  document: {
    activeElement: null,
    querySelector: () => null, querySelectorAll: () => [],
    addEventListener() {}, removeEventListener() {},
    getElementById: () => null,
    createElement: () => stubEl(),
    body: stubEl(), documentElement: stubEl(),
  },
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || '').split(',')) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
ctx.fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));
const body = '(async () => {' + fs.readFileSync(process.env.FE_BODY, 'utf8') + '\n})()';
const out = vm.runInContext(body, ctx, { filename: 'body.js' });
Promise.resolve(out).then(v => process.stdout.write(JSON.stringify(v)),
  e => { console.error(e && e.stack || e); process.exit(1); });"""

# 与 index.html 相同的加载顺序（api.js / app.js / charts.js 不加载：API 与图表在这里桩掉）
PAGE_LOAD = "i18n-en.js,i18n.js,icons.js,ui.js,labels.js,pages/dashboard.js"

DASH = {
    "accounts": {"total": 2, "active": 1, "trashed": 0},
    "today": {"success": 1, "already": 0, "failed": 0, "gained_points": 10, "ledger_points": 10},
    "expiring": {"count": 0, "points_7d": 0, "items": []},
    "trend": [{"date": "2026-12-29", "success": 1, "points": 10, "records": 1}],
    "tasks": {"total": 1, "enabled": 1, "last_run": None},
}
ALERT_ITEM = {
    "id": 11, "account_id": 39, "alias": "千问办公 39", "platform": "qwenwork",
    "kind": "expiring_soon", "kind_label": "凭据即将到期",
    # 接口的真实形状（2026-12-29）：原因 / 剩余时间给 {code, params}，中文原文另给一份
    "reason": {"code": "access_expiring_soon_renewable", "params": {"hours": "42.6"}},
    "reason_text": "访问令牌 42.6 小时后过期", "reason_detail": None,
    "relative": {"code": "relative.hours_left", "params": {"hours": "42.6"}},
    "relative_text": "还剩 42.6 小时",
    "expire_at": "2026-12-31T07:36:00+08:00", "expires_in_hours": 42.6, "event_date": "2026-12-29",
    "action": "sync_client", "action_label": "打开官方客户端续期后回面板同步", "seen_at": "2026-12-29T08:00:00",
    "read_at": None,
}

STUB = r"""
  globalThis.__data = fixture.alerts;
  globalThis.__fail = fixture.failAlerts;
  Date.now = () => 0;
  globalThis.toast = () => {};
  globalThis.API = {
    dashboard: async () => fixture.dash,
    todos: async () => ({ items: [], count: 0, issues: 0 }),
    creditTrend: async () => null,
    healthAccounts: async () => fixture.health,
    checkinsQuality: async () => fixture.quality,
    expiryForecast: async () => fixture.expiry,
    jobsOverview: async () => fixture.jobs,
    credAlerts: async () => { if (__fail) throw new Error('boom'); return __data; },
    credAlertsRead: async () => ({ ok: true, unread: 0, items: [] }),
  };
  globalThis.dashCardVisible = () => true;
  globalThis.dashCardOrder = () => ['stats', 'trend', 'balance', 'todo', 'expiring', 'tasks'];
  globalThis.renderChart = () => {};
"""

FIXTURE_BASE = {
    "dash": DASH, "failAlerts": False,
    "health": {"counts": {"total": 2, "needs_attention": 0}, "accounts": []},
    "quality": {"summary": {"success_rate": 1.0, "failed": 0, "no_data": False}},
    "expiry": {"total": {"count": 0, "points": 0, "unknown_count": 0, "unknown_accounts": 0, "partial": False}},
    "jobs": {"summary": {"total": 1, "needs_attention": 0, "partial_count": 0}, "jobs": []},
}


def run_node(tmp_path, body, fixture):
    if NODE is None:
        pytest.skip("没装 node：页面函数是 JS，跑不了")
    fx = tmp_path / "fixture.json"
    fx.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx), "FE_BODY": str(bodyf),
           "FE_LOAD": PAGE_LOAD}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8",
                         timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


_COLLECT = r"""
  const page = await pageDashboard();
  const html = page.html;
  const bar = /<details class="card wide cred-alerts"[^>]*data-unread="([0-9]+)"/.exec(html);
  const rows = [...html.matchAll(/<div class="row cred-alert-row"[^>]*data-id="([0-9]+)"/g)].map(m => m[1]);
  return {
    hasBar: !!bar,
    unread: bar ? bar[1] : null,
    badge: (/data-role="cred-alerts-badge">([^<]*)</.exec(html) || [])[1] || '',
    title: (/data-role="cred-alerts-title">([^<]*)</.exec(html) || [])[1] || '',
    rows,
    jump: (html.match(/data-act="detail" data-id="39"/g) || []).length,
    readBtn: (html.match(/data-act="cred-alert-read"/g) || []).length,
    readAll: /data-act="cred-alerts-read-all"/.test(html),
    reason: html.includes('访问令牌 42.6 小时后过期'),
    kindLabel: html.includes('凭据即将到期'),
    beforeHealth: html.indexOf('dash-cred-alerts') >= 0 && html.indexOf('dash-cred-alerts') < html.indexOf('dash-health'),
    plain: html.replace(/<[^>]+>/g, ' '),
  };
"""


@needs_node
def test_dashboard_shows_no_alert_bar_when_nothing_unread(tmp_path):
    """无任何需处理项：不出条、不报错、不占版面。"""
    fx = {**FIXTURE_BASE, "alerts": {"ok": True, "unread": 0, "accounts": 0, "items": [], "kinds": {}}}
    out = run_node(tmp_path, STUB + _COLLECT, fx)
    assert out["hasBar"] is False
    assert "凭据告警" not in out["plain"]
    # 首页其余卡片照旧渲染（没被这条告警条连累）
    assert "今日健康摘要" in out["plain"]


@needs_node
def test_dashboard_shows_badge_and_rows_when_unread(tmp_path):
    """有未读：数字角标 + 条目（别名 / 类型 / 原因 / 剩余时间）+ 去处理入口，且排在最上面。"""
    renewal = {**ALERT_ITEM, "id": 12, "kind": "renew_failed", "kind_label": "续期失败"}
    fx = {**FIXTURE_BASE, "alerts": {"ok": True, "unread": 2, "accounts": 1,
                                      "items": [ALERT_ITEM, renewal],
                                      "kinds": {"expiring_soon": 1, "renew_failed": 1}}}
    out = run_node(tmp_path, STUB + _COLLECT, fx)
    assert out["hasBar"] is True and out["unread"] == "2"
    assert out["badge"] == "2"
    assert out["title"] == "2 条凭据告警未读"
    assert out["rows"] == ["11", "12"]
    assert out["reason"] and out["kindLabel"]
    assert out["jump"] >= 1              # 「去处理」→ 打开该账号详情（续期 / 重导入都在里面）
    assert out["readBtn"] == 2            # 每行都能单独标已读
    assert out["readAll"] is True
    assert out["beforeHealth"] is True    # 必须顶在健康摘要上面


@needs_node
def test_dashboard_survives_alert_api_failure(tmp_path):
    """接口挂了也只是一条不显示，首页不许跟着报错 / 开天窗。"""
    fx = {**FIXTURE_BASE, "failAlerts": True, "alerts": None}
    out = run_node(tmp_path, STUB + _COLLECT, fx)
    assert out["hasBar"] is False
    assert "今日健康摘要" in out["plain"]
