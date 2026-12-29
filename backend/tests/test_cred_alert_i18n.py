"""凭据告警条的英文界面（2026-12-29 真是验收拓出的缺陷）。

现象：切英文后首页告警条显示 ``13 items凭据告警未读``，后面跟着中文的标签与原因。两个根因：
  ① 标题是后端 / 前端拼的「数字 + 中文量词」整句，字典里只有一条兜底正则 ``^(\\d+) 条(.*)$``，
     它把数字那半句翻成了 ``13 items``、剩下的中文原样留着；
  ② 原因与类型标签是后端拼好的中文长句，英文界面没有可用的 code 去渲染。

本文件的五组用例锁住修法（先红后绿）：
  ① 英文环境下告警条（标题 / 角标 / 展开列表 / 原因 / 剩余时间）渲染出来的文字不含中日韩字符；
  ② 数量文案中英各自正确，且英文按 1 alert / 13 alerts 选单复数（数字与文字之间有空格）；
  ③ 未知 code 走英文兜底，不报错也不漏中文；
  ④ 中文表现与改动前一致：原因逐字等于后端原文，相对时间 / 续期失败补充句与老文案逐字相同；
  ⑤ 回归：未读计数与「标记已读」的行为没被结构化改造动过。

反向验证（①的反面）：把 dashboard.js 的英文分支改回直接显示后端中文（``row.reason_text``）→ ① 必红，
中文重新漏进英文界面。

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
from app.services import cred_alert_center, credential_watch, runlog  # noqa: E402

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")

#: 中日韩字符：英文界面的自检就是「一个字都不许有」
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


# ============================================================ ④ 后端：中文原文与改动前逐字一致
@pytest.mark.parametrize("case", ["expiring_soon", "expired"])
def test_reason_text_still_matches_the_watch_wording(client, case):
    """结构化改造只加 code + 参数，不许改中文原文（中文界面的表现与改动前一致）。"""
    if case == "expiring_soon":
        add("千问 39", platform="loomy",
            cred={"token": "opaque-token", "expiresAt": int((_now() + timedelta(hours=5)).timestamp())})
    else:
        add("小浣熊 41", platform="loomy",
            cred={"token": "opaque-token", "expiresAt": int((_now() - timedelta(hours=5)).timestamp())})
    out = client.get("/api/credential-alerts").json()
    item = out["items"][0]
    # 主句来自 credential_watch.inspect_credentials 的原文，cred_alert_center 只做 redact + 截断
    report = credential_watch.inspect_credentials(now=_now())
    want = runlog.redact(str(report["items"][0]["reason"]))[:500]
    assert item["reason_text"] == want, "中文原文被改动了"
    assert CJK.search(item["reason_text"]), "中文原文该是中文"
    # 结构化那份：code 可追溯（就是 credential_watch 的 reason_code），params 只放纯数据
    assert item["reason"]["code"] == report["items"][0]["reason_code"]
    assert all(not isinstance(v, (dict, list)) for v in item["reason"]["params"].values())
    # 相对时间：与老文案逐字相同（还剩 / 已过期 + 一位小数）
    assert item["relative_text"] == ("还剩 5.0 小时" if case == "expiring_soon" else "已过期 5.0 小时")
    assert item["relative"] == {"code": "relative.hours_left" if case == "expiring_soon" else "relative.expired",
                                "params": {"hours": "5.0"}}


def test_relative_unknown_keeps_the_old_wording():
    """没有可读到的小时数时，中文仍是「到期时间未知」，结构化给 relative.unknown。"""
    node, text = cred_alert_center._relative_parts(None)
    assert node == {"code": "relative.unknown", "params": {}}
    assert text == "到期时间未知"


def test_renew_failed_detail_is_structured_and_keeps_the_old_wording(client):
    """续期失败的补充句：老文案是「；续期已连续失败 N 次（，下次自动重试 T）」，这里逐字保留。"""
    aid = add("甲", platform="loomy", status="expired", cred={"token": "opaque-token"})
    retry_at = (_now() + timedelta(hours=2)).isoformat(timespec="seconds")
    db.update("accounts", aid, {"renew_fail_count": 3, "renew_retry_at": retry_at})
    item = client.get("/api/credential-alerts").json()["items"][0]
    assert item["reason"]["code"] == "account_status_expired"
    assert item["reason_detail"] == {"code": "renew_failed_retry", "params": {"fails": 3, "retry_at": retry_at}}
    assert item["reason_text"].endswith(f"；续期已连续失败 3 次，下次自动重试 {retry_at}")


# ============================================== ⑤ 回归：未读计数与标记已读的行为没变
@pytest.mark.parametrize("how", ["ids", "all"])
def test_unread_count_and_mark_read_unchanged(client, how):
    first = add("甲", platform="loomy", status="expired")
    second = add("乙", platform="loomy", status="expired")
    out = client.get("/api/credential-alerts").json()
    assert out["unread"] == 2 and out["accounts"] == 2
    assert {item["account_id"] for item in out["items"]} == {first, second}
    if how == "ids":
        one = out["items"][0]
        after = client.post("/api/credential-alerts/read", json={"ids": [one["id"]]}).json()
        assert after["unread"] == 1
        left = client.get("/api/credential-alerts").json()
        assert [item["account_id"] for item in left["items"]] == [
            aid for aid in (first, second) if aid != one["account_id"]]
        # 点掉一条不影响另一条的到期时间与原因结构
        assert left["items"][0]["reason"]["code"] and left["items"][0]["relative"]["code"]
    cleared = client.post("/api/credential-alerts/read", json={"all": True}).json()
    assert cleared["unread"] == 0 and cleared["items"] == []


# ==================================================== ① ② ③ 前端：node 跑真页面函数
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
// 英文界面在 i18n.js 里会启动 MutationObserver 与 DOM 翻译：桩掉它们，lang 仍按 navigator.language 解析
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


#: 一条「要人处理」的告警（形状与 /api/credential-alerts 返回的一致）。
#: 账号名特意用英文：英文界面的断言只看界面文案，用户自己起的名字（含中文）不在检查范围内。
def alert_row(row_id=11, kind="expiring_soon", code="access_expiring_soon_renewable",
              params=None, reason_text="访问令牌将在 72 小时阈值内到期（剩约 42.6 小时），可自动续期换新",
              hours="42.6", detail=None):
    labels = {"expiring_soon": "凭据即将到期", "renew_failed": "续期失败", "no_session": "登录失效",
              "expired": "凭据已失效"}
    return {"id": row_id, "account_id": 38 + row_id, "alias": f"Qwen {row_id}", "platform": "qwenwork",
            "kind": kind, "kind_label": labels.get(kind, "凭据告警"),
            "reason": {"code": code, "params": {"hours": hours} if params is None else params},
            "reason_text": reason_text, "reason_detail": detail,
            "relative": {"code": "relative.hours_left", "params": {"hours": hours}},
            "relative_text": f"还剩 {hours} 小时",
            "expire_at": "2026-12-31T07:36:00+08:00", "expires_in_hours": 42.6,
            "event_date": "2026-12-29", "action": "sync_client", "action_label": "打开官方客户端续期后回面板同步",
            "seen_at": "2026-12-29T08:00:00", "read_at": None}


_RENDER = r"""
  return {
    lang: (window.I18N && I18N.lang) || '',
    html: credAlertBarHtml(fixture.alerts),
    plural: {
      en1: I18N.alertText('cred_alerts_title', { n: 1 }, 'en'),
      en13: I18N.alertText('cred_alerts_title', { n: 13 }, 'en'),
      zh1: I18N.alertText('cred_alerts_title', { n: 1 }, 'zh'),
      zh13: I18N.alertText('cred_alerts_title', { n: 13 }, 'zh'),
    },
    unknown: {
      en: I18N.alertText('some_new_code_nobody_registered', {}, 'en'),
      zh: I18N.alertText('some_new_code_nobody_registered', {}, 'zh'),
    },
  };
"""


def _text(html: str) -> str:
    return re.sub(r"<[^>]+>", " ", html or "")


@needs_node
def test_english_alert_bar_has_no_cjk(tmp_path):
    """① 英文环境下告警条（标题 / 角标 / 列名 / 类型 / 原因 / 剩余时间）一个字的中文都不许有。"""
    items = [alert_row(1),
             alert_row(2, kind="renew_failed", code="refresh_expired",
                       reason_text="续期令牌本身已过期，无法自动换新，必须人工重新登录", hours="0"),
             alert_row(3, kind="no_session", code="revoked_terminal",
                       reason_text="登录态已被服务端吊销（终态，不会自动重试）", hours="0")]
    fx = {"alerts": {"ok": True, "unread": 13, "accounts": 3, "items": items,
                       "kinds": {"expiring_soon": 1, "renew_failed": 1, "no_session": 1}}}
    out = run_node(tmp_path, _RENDER, fx, "en-US")
    assert out["lang"] == "en", "没进英文分支：后面的断言就没意义了"
    text = _text(out["html"])
    leftover = CJK.findall(text)
    assert not leftover, f"英文界面的告警条里还有中文：{leftover} —— {text}"
    # 关键文案的英文（标题含数量单位、列名、按钮、原因）
    for want in ("13 unread credential alerts", "Account", "Type and reason", "Actions",
                 "Resolve", "Read", "Mark all as read",
                 "The access token expires soon (about 42.6 h left)",
                 "The refresh token itself has expired",
                 "The platform revoked this session"):
        assert want in text, f"英文界面缺少这句：{want}\n{text}"
    # 角标只是数字（不带单位、不粘文字）
    badge = re.search(r'data-role="cred-alerts-badge">([^<]*)<', out["html"])
    assert badge and badge.group(1).strip() == "13"


@needs_node
def test_chinese_alert_bar_keeps_the_old_wording(tmp_path):
    """④ 中文界面：标题与原因逐字等于改动前的原文（原因直接取后端 reason_text）。"""
    items = [alert_row(1), alert_row(2, kind="renew_failed", code="refresh_expired",
                                     reason_text="续期令牌本身已过期，无法自动换新，必须人工重新登录", hours="0")]
    fx = {"alerts": {"ok": True, "unread": 2, "accounts": 2, "items": items,
                       "kinds": {"expiring_soon": 1, "renew_failed": 1}}}
    out = run_node(tmp_path, _RENDER, fx, "zh-CN")
    assert out["lang"] == "zh"
    text = _text(out["html"])
    assert "2 条凭据告警未读" in text
    assert "凭据即将到期" in text and "续期失败" in text
    assert "访问令牌将在 72 小时阈值内到期（剩约 42.6 小时），可自动续期换新" in text
    assert "还剩 42.6 小时" in text
    assert "去处理" in text and "已读" in text and "全部标为已读" in text


@needs_node
def test_quantity_text_is_grammatical_in_both_languages(tmp_path):
    """② 数量文案：中文「N 条」、英文 1 alert / N alerts，数字与文字之间都有空格。"""
    out = run_node(tmp_path, _RENDER, {"alerts": {"ok": True, "unread": 1, "accounts": 1,
                                                   "items": [alert_row(1)], "kinds": {}}}, "en-US")
    plural = out["plural"]
    assert plural["en1"] == "1 unread credential alert"
    assert plural["en13"] == "13 unread credential alerts"
    assert plural["zh1"] == "1 条凭据告警未读"
    assert plural["zh13"] == "13 条凭据告警未读"
    # 单条时渲染出来的也是单数（不是 1 alerts）
    assert "1 unread credential alert" in _text(out["html"])
    assert "1 unread credential alerts" not in _text(out["html"])
    # 数字与文字之间不许粘在一起（英文曾出现 13items / 13 items凭据）
    assert re.search(r"\d (unread|条)", plural["en13"] + plural["zh13"])


@needs_node
def test_unknown_reason_code_falls_back_to_english(tmp_path):
    """③ 未知 code：英文界面拿英文兜底（不把中文丢过去），中文界面仍用后端原文，不报错。"""
    items = [alert_row(1, code="brand_new_code_from_the_future", params={},
                       reason_text="后端新加的某种原因，词条还没登记")]
    fx = {"alerts": {"ok": True, "unread": 1, "accounts": 1, "items": items, "kinds": {}}}
    en = run_node(tmp_path, _RENDER, fx, "en-US")
    text = _text(en["html"])
    assert not CJK.search(text), f"未知 code 把中文漏进了英文界面：{text}"
    assert "This credential needs attention" in text
    assert en["unknown"]["en"] == "This credential needs attention"
    zh = run_node(tmp_path, _RENDER, fx, "zh-CN")
    assert "后端新加的某种原因，词条还没登记" in _text(zh["html"])


@needs_node
def test_renew_failed_detail_is_english_in_english_ui(tmp_path):
    """续期失败的补充句在英文界面也是英文（它以前是后端拼的中文）。

    """
    detail = {"code": "renew_failed_retry", "params": {"fails": 3, "retry_at": "2026-12-29T10:00:00"}}
    items = [alert_row(1, kind="renew_failed", code="account_status_expired", params={},
                       reason_text="账号当前已被标记为登录失效（expired）；续期已连续失败 3 次", detail=detail)]
    fx = {"alerts": {"ok": True, "unread": 1, "accounts": 1, "items": items, "kinds": {}}}
    out = run_node(tmp_path, _RENDER, fx, "en-US")
    text = _text(out["html"])
    assert not CJK.search(text), f"补充句把中文漏进了英文界面：{text}"
    assert "Renewal has failed 3 times in a row" in text
