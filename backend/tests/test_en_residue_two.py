"""英文侧残留第二轮（2026-12-29，en-residue-2 批）：四处英文残留 + 一条中英作业名不一致。

用户逐页验收在英文界面看到四处残留，本文件用**真页面渲染**（node + vm 真跑 dashboard.js /
settings.js / jobs.js 的页面函数）把它们钉死：

1. 首页待办三条半翻：「Total 14264 分，最早 …」「未成功 5（等补跑 1…）；已停自动补跑的会另外告警」
   「next 2026-…; 午间补跑 + expires检查」。根因是后端拼中文整句、英文靠 js/i18n-en.js 的正则
   二次加工，于是出现只翻了前半句的成品。口径改成后端给 code + 参数的中英两份成品
   （services/report_text.MESSAGES 的 todo.*），页面按界面语言挑一份；
2. 设置页提前量那一行：来源标签「内置默认」没登记英文，且冒号 / 括号在英文界面仍是全角；
3. 设置页一条备份通知说明整段没翻；
4. 作业页演练结论里的「逐表对账 15/15 张相符」没翻（三截拼句，正则认不出整句）；
5. 同一个作业两种英文：作业页 Midday catch-up run… vs 日报预览 Midday makeup run…。

数据目录一律 .testdata（绝对路径），只读本工作树，不碰用户真实 backend/data。
"""
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ["AICTRL_DATA_DIR"] = str(_HERE / ".testdata")          # 绝对路径：任务纪律要求
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from app import config, db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.services import cred_lead_hours  # noqa: E402
from app.services import credit_service as credits  # noqa: E402
from app.services import daily_report_text as dtext  # noqa: E402
from app.services import settings as st  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
JS = DIST / "js"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")
CJK = re.compile(r"[\u4e00-\u9fff]")
#: 英文界面不许出现的全角标点（冒号 / 括号 / 分号 / 顿号 / 引号 / 句末标点）
FULLWIDTH = re.compile(r"[：（）；、，「」。！？]")

NOW = datetime(2026, 12, 29, 9, 0)
TODAY = NOW.date().isoformat()


# ==================================================================== 印章渲染基座
_LOADER = r'''const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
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
    documentElement: { lang: '', dataset: {} },
    activeElement: null,
    querySelector: () => null, querySelectorAll: () => [],
    addEventListener() {}, removeEventListener() {},
    getElementById: () => null,
    createElement: () => ({ style: {}, value: '', setAttribute() {}, appendChild() {}, remove() {}, focus() {} }),
    body: { appendChild() {}, removeChild() {} },
  },
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || 'ui.js').split(',')) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
ctx.fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));
const body = '(async () => {' + fs.readFileSync(process.env.FE_BODY, 'utf8') + '\n})()';
const out = vm.runInContext(body, ctx, { filename: 'body.js' });
Promise.resolve(out).then(v => process.stdout.write(JSON.stringify(v)),
  e => { console.error(e && e.stack || e); process.exit(1); });'''


#: 真页面里英文界面就是「每个文字节点过一次 I18N.t」：这里照同一口径渲染，不加别的处理
def _en_nodes(expr: str, prelude: str = "") -> str:
    #: 「英文界面」先立起来再渲染：页面里挑语言的判断（例如 dashboard 的 dashTodoEn）读的是 I18N.lang，
    #: 之后再按真页面的口径把每个文字节点过一次 I18N.t。
    return ((prelude + "\n") if prelude else "") + ("  const realT = I18N.t;\n"
            "  window.I18N = { lang: 'en', t: realT, text: I18N.text, stored: () => 'en', "
            "alertText: I18N.alertText, failText: I18N.failText, hasAlertText: I18N.hasAlertText };\n"
            "  const html = " + expr + ";\n"
            "  const nodes = html.replace(/<[^>]+>/g, '\\u0000').split('\\u0000')"
            ".map(s => s.trim()).filter(Boolean);\n"
            "  const en = nodes.map(s => realT(s));\n"
            "  return { html, nodes, en: en.join(' | ') };\n")


def run_node(tmp_path, load, body, fixture=None):
    if NODE is None:
        pytest.skip("没装 node：页面函数是 JS，跑不了")
    fx = tmp_path / "fixture.json"
    fx.write_text(json.dumps(fixture or {}, ensure_ascii=False), encoding="utf-8")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx), "FE_BODY": str(bodyf), "FE_LOAD": load}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8", timeout=90, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


# ==================================================================== 造数
@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


@pytest.fixture()
def clock(monkeypatch):
    now = {"t": NOW}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(config, "today", lambda: now["t"].date())
    return now


def add(alias, *, platform="doubao", status="active", cred=None):
    ref = security.encrypt(json.dumps(cred, ensure_ascii=False)) if cred else ""
    return int(db.insert("accounts", {"platform": platform, "alias": alias, "status": status,
                                       "created_at": db.now(), "credential_ref": ref}))


def record(account_id, result, *, code=""):
    return db.insert("checkin_records", {
        "account_id": int(account_id), "checkin_date": TODAY, "result": result,
        "gained_points": 0, "points_before": 0, "points_after": 0, "streak_days": 0,
        "detail_json": "{}", "started_at": TODAY + " 00:05:00", "finished_at": TODAY + " 12:00:00",
        "attempts": 1, "code": code, "channel": "http"})


def seed_home_todos():
    """把用户截图上那三条摆出来：积分将过期 / 今天没签成（含等补跑与平台无活动）/ 等补跑。"""
    ids = {"failed": add("真失败"), "cooldown": add("等补跑"), "no_activity": add("平台没活动"),
           "deleted": add("回收站的", status="deleted")}
    record(ids["failed"], "failed")
    record(ids["cooldown"], "cooldown")
    record(ids["no_activity"], "inactive")
    record(ids["deleted"], "failed")
    # 「积分将过期」：3 天后到期 14264 分（与验收截图同一数量级）
    db.insert("point_expiries", {"account_id": ids["failed"], "points": 14264,
                                 "expire_at": (NOW.date() + timedelta(days=3)).isoformat(),
                                 "notified_flags": "{}", "status": "pending",
                                 "source": "platform", "ref_id": "probe:1"})
    # 「等补跑」：一条启用任务带着 retry_at
    db.insert("tasks", {"name": "午间补跑 + 过期检查", "cron": "30 12 * * *", "enabled": 1,
                        "adapter_actions": json.dumps([{"platform": "all", "action": "checkin"}]),
                        "created_at": db.now(), "last_run": db.now(),
                        "retry_at": TODAY + " 14:30:26", "next_run": TODAY + " 12:30:00",
                        "options_json": "{}"})
    return ids


def home_todos() -> dict:
    return {item["key"]: item for item in credits.todos()["items"]}


# ==================================================================== ① 首页待办三条

def test_every_todo_item_ships_english_without_chinese(clock):
    """后端每条待办都带 title_en / detail_en：英文干净，中文那一份逐字还是中文。"""
    seed_home_todos()
    items = credits.todos()["items"]
    keys = {item["key"] for item in items}
    assert {"expire", "checkin_failed", "retry_pending"} <= keys, keys
    for item in items:
        assert item["title_en"] and item["detail_en"], item["key"]
        for field in ("title", "detail"):                     # 中文那一份不能退化成英文
            assert CJK.search(item[field]), (item["key"], field, item[field])
        for field in ("title_en", "detail_en"):               # 英文那一份不许漏中文 / 全角标点
            assert not CJK.search(item[field]), (item["key"], field, item[field])
            assert not FULLWIDTH.search(item[field]), (item["key"], field, item[field])


@needs_node
def test_english_home_todos_render_without_chinese_or_fullwidth(tmp_path, clock):
    """真渲染首页「待办」卡：英文界面点开就是英文，且不是半句半句拼出来的。"""
    seed_home_todos()
    items = credits.todos()["items"]
    out = run_node(tmp_path, "i18n-en.js,i18n.js,icons.js,ui.js,pages/dashboard.js",
                   _en_nodes("dashTodoRowsHtml({ items: fixture.items, count: 3 }, '')"), {"items": items})
    en = out["en"]
    assert not CJK.search(en), f"英文首页待办还残留中文：{en}"
    assert not FULLWIDTH.search(en), f"英文首页待办还用了全角标点：{en}"
    # 三条用户截图上的原文，一个片段都不许再出现
    for residue in ("分，最早", "已停自动补跑", "最近一次", "next ", "expires检查"):
        assert residue not in en, f"英文首页待办仍是半翻（{residue}）：{en}"
    # 页面挑的必须是后端英文成品（不是别的路径拼出来的）
    by_key = {item["key"]: item for item in items}
    for key in ("expire", "checkin_failed", "retry_pending"):
        assert by_key[key]["detail_en"] in en, (key, by_key[key]["detail_en"], en)
    assert "Midday catch-up run + expiry check" in en, en


@needs_node
def test_reverse_english_render_shows_chinese_when_english_is_missing(tmp_path, clock):
    """反向验证：把 detail_en 抽掉，上面那条断言必须真的红（否则它只是碰巧成立）。"""
    seed_home_todos()
    items = [dict(item) for item in credits.todos()["items"]]
    for item in items:
        item.pop("detail_en", None)
    out = run_node(tmp_path, "i18n-en.js,i18n.js,icons.js,ui.js,pages/dashboard.js",
                   _en_nodes("dashTodoRowsHtml({ items: fixture.items, count: 3 }, '')"), {"items": items})
    assert CJK.search(out["en"]), f"去掉 detail_en 之后英文界面必须重新露出中文，实际：{out['en']}"


# ==================================================================== ② 设置页提前量行
SETTINGS_LOAD = "i18n-en.js,i18n.js,icons.js,ui.js,pages/auth.js,pages/settings.js"

_SETTINGS_BODY = r'''
  AUTH.mode = 'single';
  globalThis.canUseAdminApi = () => true;
  globalThis.isAdmin = () => true;
  globalThis.canUseHost = () => false;
  globalThis.currentAppearance = () => ({ accent: 'indigo', density: 'comfortable', font: 'normal' });
  globalThis.dashCardsListHtml = () => ({ pills: '', order: '' });
  globalThis.DASH_CARDS = [];
  globalThis.dashCardVisible = () => true;
  globalThis.current = 'settings';
  const fx = fixture;
  globalThis.API = {
    notifyConfig: async () => ({
      channels: [], event_groups: fx.event_groups,
      events: { backup: true }, expire_warn_days: 7, expire_critical_days: 3, cred_warn_days: 3,
      daily_report_time: '09:00', checkin_jitter_seconds: 0, proxy_group_cooldown_minutes: 30,
      inbound_secret_set: false, httpdns_enabled: false, httpdns_family: 'auto', httpdns_endpoint: '',
      cred_expiry_lead_hours: fx.lead_effective.default_hours,
      cred_expiry_lead_effective: fx.lead_effective,
    }),
    notifications: async () => [],
    actions: async () => ({ growth: { items: [], max_write_cap: 10, daily_write_cap: 3 } }),
    platforms: async () => [],
    customPlatforms: async () => [],
    capabilities: async () => null,
    storage: async () => null,
    proxies: async () => [],
    autoBackups: async () => ({ data: { files: [], keep: 14, days: 14, max_mb: 2048, dir: '',
      time: '', drill_time: '', occupancy: null } }),
    syncConfig: async () => ({ data: { backend: 'webdav', keep: 10 } }),
  };
  const html = await pageSettings();
  const realT = I18N.t;
  const nodes = html.replace(/<[^>]+>/g, '\u0000').split('\u0000').map(s => s.trim()).filter(Boolean);
  window.I18N = { lang: 'en', t: realT, text: I18N.text, stored: () => 'en',
                  alertText: I18N.alertText, failText: I18N.failText, hasAlertText: I18N.hasAlertText };
  const en = nodes.map(s => realT(s));
  return { html, nodes, en: en.join(' | '), pair: nodes.map((s, i) => [s, en[i]]) };
'''


def _settings(tmp_path):
    """事件分组与提前量生效值都取**后端真货**：文案从后端来，不能拿测试自己写的句子凑。"""
    groups = []
    for group in st.EVENT_GROUPS:
        if group["key"] != "backup":
            continue
        groups.append({"key": group["key"], "name": group["name"], "hint": group["hint"]})
    assert groups, "后端没登记 backup 事件分组？"
    return run_node(tmp_path, SETTINGS_LOAD, _SETTINGS_BODY, {
        "event_groups": groups,
        "lead_effective": cred_lead_hours.describe(),
    })


@needs_node
def test_english_cred_lead_line_uses_halfwidth_and_english_source(tmp_path):
    """提前量那一行：来源标签译成英文，冒号 / 括号在英文界面必须是半角。"""
    out = _settings(tmp_path)
    pair = dict(out["pair"])
    zh_html, en = out["html"], out["en"]
    # 中文界面一个字都不变
    assert "凭据到期预警提前量：" in zh_html, zh_html[:400]
    assert "（内置默认）" in zh_html, zh_html[:400]
    assert "平台覆盖：" in zh_html and "未单独设置" in zh_html, zh_html[-600:]
    # 英文界面：标签译出来了，且没有全角冒号 / 全角括号
    assert "Credential expiry alert lead time:" in en, en
    assert "(built-in default)" in en, en
    assert "Platform overrides:" in en, en
    assert "not set separately" in en, en
    lead_en = [text for zh, text in out["pair"] if "Global" in text or "Platform overrides" in text]
    assert lead_en, en
    for text in lead_en:
        assert not CJK.search(text), text
        assert not FULLWIDTH.search(text), text


@needs_node
def test_english_backup_hint_sentence_is_translated(tmp_path):
    """③ 备份通知说明那整段：英文界面要给英文，不能整段照抄中文。"""
    out = _settings(tmp_path)
    zh_hint = next(zh for zh, _en in out["pair"] if zh.startswith("备份成功 / 失败"))
    en_hint = next(en for zh, en in out["pair"] if zh.startswith("备份成功 / 失败"))
    assert zh_hint == next(g["hint"] for g in st.EVENT_GROUPS if g["key"] == "backup"), zh_hint
    assert "Backup completed / failed" in en_hint, en_hint
    assert not CJK.search(en_hint), en_hint
    assert not FULLWIDTH.search(en_hint), en_hint


# ==================================================================== ④ 作业页演练结论
@needs_node
def test_english_drill_line_translates_table_reconciliation(tmp_path):
    """演练结论里的「逐表对账 15/15 张相符」：英文界面要翻，不能整截留中文。"""
    drill = {"latest": {"state": "ok", "state_label": "一致", "tables_total": 15, "tables_ok": 15,
                        "started_at": NOW.isoformat(), "elapsed_ms": 969, "degraded": False,
                        "file_name": "auto-20261229-033000.json"}}
    out = run_node(tmp_path, "i18n-en.js,i18n.js,icons.js,ui.js,pages/jobs.js",
                   _en_nodes("jobsDrillLineHtml()", "  _jobsDrill = fixture.drill;"), {"drill": drill})
    assert "15/15 tables match" in out["en"], out["en"]
    assert not CJK.search(out["en"]), f"英文演练结论还残留中文：{out['en']}"
    assert not FULLWIDTH.search(out["en"]), f"英文演练结论还用了全角标点：{out['en']}"
    # 中文那一侧仍是原来的写法（14 passed 之类的中文基线不退化）
    assert "逐表对账 15/15 张相符" in out["html"], out["html"]


# ==================================================================== ⑤ 作业名一致
JOB_NAME = "午间补跑 + 过期检查"
JOB_NAME_EN = "Midday catch-up run + expiry check"


def test_daily_report_uses_the_same_english_job_name_as_the_panel():
    """同一个作业两种英文（catch-up / makeup）统一成一种：日报预览与作业页必须同字。"""
    assert dtext.task_en(JOB_NAME) == JOB_NAME_EN


@needs_node
def test_panel_dictionary_agrees_with_the_backend_job_name(tmp_path):
    """作业页那份英文（js/i18n-en.js）与日报那份（daily_report_text.TASK_EN）逐字相同。"""
    out = run_node(tmp_path, "i18n-en.js,i18n.js", "return { v: I18N.t('" + JOB_NAME + "') };")
    assert out["v"] == JOB_NAME_EN, out["v"]
    assert out["v"] == dtext.task_en(JOB_NAME), (out["v"], dtext.task_en(JOB_NAME))


# ==================================================================== ⑥ 文案层不再拼死中文

def test_todo_sentences_live_in_the_bilingual_table():
    """后端不再在 credit_service 里拼死中文：这三句搬进了 report_text 的双语词条表。"""
    service = (ROOT / "backend" / "app" / "services" / "credit_service.py").read_text(encoding="utf-8")
    for hardcoded in ("合计 ", "已停自动补跑的会另外告警", "最近一次 "):
        assert hardcoded not in service, f"credit_service 里还在拼中文：{hardcoded}"
    table = (ROOT / "backend" / "app" / "services" / "report_text.py").read_text(encoding="utf-8")
    for code in ("合计 {points} 分，最早 {date}", "；已停自动补跑的会另外告警", "最近一次 {at}；{name}"):
        assert code in table, f"report_text 的 todo 词条里缺这句：{code}"
