"""账号健康页的「凭据健康周报」卡片（2026-12-29）。

周报接进面板后要能被真用起来：点开才取数、四块 + Top3 一起显示、能切本周 / 上周、
能一键复制与命令行逐字相同的 Markdown。这里用 node + vm 真跑 frontend/dist/js/pages/health.js
（i18n 字典 / 词条表 / ui.js 按 index.html 的加载顺序进去），不连后端、不碰真实数据目录。

  ② 面板渲染含四块与 Top3（折起来不取数，点开才取一次）；
  ④ 英文界面下这一块没有中文（中文原文 / 平台中文名都不许漏出来）。

反向验证：把「无事件」那一行改成印 0（compare 的 known 分支拆掉）→ ②（含「无相关事件」断言）必红。
数据目录 AICTRL_DATA_DIR=backend/tests/.testdata（本文件不起后端，只用 node 跑 JS）。
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")

import pytest  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")
CJK = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")

#: 加载顺序与 index.html 一致（api.js 不加载：页面只在调用时才用 API，用例里自己桩掉）
PAGE_LOAD = "i18n-en.js,i18n.js,icons.js,ui.js,labels.js,pages/health.js"

_LOADER = r"""const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
const ctx = {
  console, URL, URLSearchParams, Date, JSON, Math, Number, String, Object, Array, Promise, Error, RegExp,
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  localStorage: { getItem: (k) => (k === 'aic_lang' ? (process.env.FE_LANG || null) : null), setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: process.env.FE_LANG === 'en' ? 'en-US' : 'zh-CN' },
  location: { reload() {}, href: 'http://127.0.0.1/', search: '', hash: '' },
  history: { replaceState() {} },
  Icon: () => '',
  // 英文界面下 i18n.js 会挂 DOM 观察器给后插进来的节点补翻：这里只给个空壳（页面是拼字符串，不靠 observer）
  MutationObserver: function () { this.observe = () => {}; this.disconnect = () => {}; this.takeRecords = () => []; },
  document: {
    activeElement: null,
    querySelector: () => null, querySelectorAll: () => [],
    addEventListener() {}, removeEventListener() {},
    getElementById: () => null,
    createElement: () => ({ style: {}, value: '', setAttribute() {}, appendChild() {}, remove() {}, focus() {}, select() {} }),
    execCommand: () => false,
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
  e => { console.error(e && e.stack || e); process.exit(1); });"""


def run_node(tmp_path, body, fixture, lang="zh"):
    if NODE is None:
        pytest.skip("没装 node：页面函数是 JS，跑不了")
    fx = tmp_path / "fixture.json"
    fx.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx),
           "FE_BODY": str(bodyf), "FE_LOAD": PAGE_LOAD, "FE_LANG": lang}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8",
                         timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


# ---------------------------------------------------------------- fixture
# 一份 GET /api/credentials/weekly 的真实响应形状（与 services/credential_weekly_view.view 同字段）：
# 四块（compare / fixed / upcoming / top）+ 未知段 + Markdown（中英各一份）。
MARKDOWN = """# 凭据健康周报 · 12-28 至 12-31（周一至今天）

本周新增到期/失效 1 个（上周 0，升 1）；已修复 1 个；未来 7 天内到期 1 个。

## 本周 vs 上周
- 新增到期/失效：本周 1 个 · 上周 0 个（升 1）"""

MARKDOWN_EN = """# Credential health weekly · 12-28 to 12-31 (Monday to today)

New expiries/lapses this week: 1 (last week 0, up 1); recovered: 1; expiring within 7 days: 1.

## This week vs last week
- New expiries/lapses: 1 this week · 0 last week (up 1)"""

HEADLINE = "本周新增到期/失效 1 个（上周 0，升 1）；已修复 1 个；未来 7 天内到期 1 个。"
HEADLINE_EN = "New expiries/lapses this week: 1 (last week 0, up 1); recovered: 1; expiring within 7 days: 1."


def brief(account_id, alias, kind_labels, kind_labels_en, first="2026-12-29", last="2026-12-29"):
    return {"account_id": account_id, "alias": alias, "platform": "qwenwork",
            "platform_name": "千问办公 QwenWork", "platform_name_en": "QwenWork",
            "kinds": ["expired"], "kind_labels": kind_labels, "kind_labels_en": kind_labels_en,
            "first_date": first, "last_date": last}


def metric(this, last, accounts=None, last_accounts=None):
    return {"this": this, "last": last, "delta": this - last,
            "known": not (this == 0 and last == 0),
            "accounts": accounts or [], "last_accounts": last_accounts or []}


FIXED = [{"account_id": 39, "alias": "qwen39", "platform": "qwenwork",
          "platform_name": "千问办公 QwenWork", "platform_name_en": "QwenWork",
          "kinds": ["expired"], "kind_labels": ["已失效"], "kind_labels_en": ["credential expired"],
          "last_alert_date": "2026-12-29", "recovered_from": "2026-12-30", "recovered_to": "2026-12-31"}]

UPCOMING = [{"account_id": 46, "alias": "qwen46", "platform": "qwenwork",
             "platform_name": "千问办公 QwenWork", "platform_name_en": "QwenWork",
             "expire_at": "2026-12-30T12:00:00", "expires_in_hours": 18.5,
             "state": "expiring_soon", "state_label": "即将到期", "state_label_en": "expiring soon",
             "reason_code": "access_expiring_soon", "next_action": "relogin",
             "action_label": "重新登录", "action_label_en": "re-login or re-import the credential"}]


def top_entry(account_id, alias, kind, kind_label, kind_label_en, reason, reason_en, action, action_en):
    return {"account_id": account_id, "alias": alias, "platform": "qwenwork",
            "platform_name": "千问办公 QwenWork", "platform_name_en": "QwenWork",
            "kind": kind, "kind_label": kind_label, "kind_label_en": kind_label_en,
            "reason_code": "revoked_terminal", "reason": reason, "reason_en": reason_en,
            "expire_at": "", "expires_in_hours": None, "next_action": "relogin",
            "action_label": action, "action_label_en": action_en, "renew_fail_count": 0,
            "needs_human": True}


TOP = [
    top_entry(39, "qwen39", "expired", "已失效", "credential expired",
              "凭据已被服务端吊销", "login revoked by the platform (terminal)",
              "重新登录", "re-login or re-import the credential"),
    top_entry(46, "qwen46", "expired", "已失效", "credential expired",
              "续期令牌已过期", "refresh token itself has expired",
              "重新登录", "re-login or re-import the credential"),
    top_entry(43, "xhx43", "expiring_soon", "即将到期", "expiring soon",
              "访问令牌还剩 20 小时", "access token expires within the threshold (no auto-renew)",
              "重新登录", "re-login or re-import the credential"),
]

UNKNOWN = {"expiry_unknown": [], "expired_unknown": [], "liveness_unknown": [], "count": 0,
           "note": "未知 = 判不了，不等于失败"}

WEEKLY = {
    "ok": True, "week": "this", "as_of": "2026-12-31T10:00:00",
    "window": {"start": "2026-12-28", "end": "2026-12-31", "open": True},
    "generated_at": "2026-12-31T10:00:00", "upcoming_days": 7,
    "markdown": MARKDOWN, "markdown_en": MARKDOWN_EN,
    "chars": {"zh": len(MARKDOWN), "en": len(MARKDOWN_EN)},
    "headline": HEADLINE, "headline_en": HEADLINE_EN,
    "blocks": {
        "compare": {
            "dead": metric(1, 0, [brief(39, "qwen39", ["已失效"], ["credential expired"])]),
            "expiring": metric(0, 0),
            "renew_failed": metric(0, 0),
        },
        "fixed": FIXED, "upcoming": UPCOMING, "top": TOP, "unknown": UNKNOWN,
        "snapshot": {"total": 3, "ok": 1, "expiring_soon": 1, "expired": 1, "unread_alerts": 2},
        "counts": {"new_dead": 1, "last_dead": 0, "fixed": 1, "upcoming": 1, "top": 3, "unknown": 0},
        "no_events": False,
    },
    "entry": {"service": "app.services.credential_weekly.collect/render/headline",
              "cli": "python -m app.tools.weekly_credential"},
}

#: 上周视图（供切换用例）：窗口是完整的周一到周日
WEEKLY_LAST = json.loads(json.dumps(WEEKLY, ensure_ascii=False))
WEEKLY_LAST["week"] = "last"
WEEKLY_LAST["window"] = {"start": "2026-12-21", "end": "2026-12-27", "open": False}

HEALTH = {"generated_at": "2026-12-31T10:00:00", "window_days": 7,
          "summary": {"total": 3, "needs_attention": 1, "unknown_checkin_rate": 0, "unknown_balance": 0},
          "items": []}

FIXTURE = {"weekly": WEEKLY, "last": WEEKLY_LAST, "health": HEALTH,
           "markdown": MARKDOWN, "markdown_en": MARKDOWN_EN,
           "headline": HEADLINE, "headline_en": HEADLINE_EN}

STUB = """
  globalThis.__calls = [];
  globalThis.__toasts = [];
  globalThis.toast = (msg, type) => { __toasts.push([msg, type || 'ok']); };
  globalThis.render = async () => null;
  globalThis.API = {
    healthAccounts: async () => fixture.health,
    credentialWeekly: async (params) => {
      __calls.push(params);
      return params && params.week === 'last' ? fixture.last : fixture.weekly;
    },
  };
"""


# ================================================================ ② 四块 + Top3
def test_panel_shows_four_blocks_and_top3(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const folded = await pageHealth();
      const foldedCalls = __calls.slice();
      const opened0 = (folded.html.match(/data-act="weekly-open"/g) || []).length;
      weeklyOpen(true);
      const page = await pageHealth();
      const html = page.html;
      const keys = [...html.matchAll(/data-role="weekly-block" data-key="([a-z_]+)"/g)].map(m => m[1]);
      const topIds = [...html.matchAll(/data-role="weekly-top-item" data-id="(\d+)"/g)].map(m => m[1]);
      const headline = (/data-role="weekly-headline"[^>]*>([\s\S]*?)<\/b>/.exec(html) || [null, ''])[1].trim();
      const raw = (/data-role="weekly-markdown"[^>]*>([\s\S]*?)<\/textarea>/.exec(html) || [null, null])[1];
      const unescape = s => s === null ? null : s.replace(/&lt;/g, '<').replace(/&gt;/g, '>')
        .replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, '&');
      const chips = [...html.matchAll(/data-act="weekly-week" data-arg="(this|last)" aria-pressed="(true|false)"/g)]
        .map(m => [m[1], m[2]]);
      const fixedRows = (html.match(/data-role="weekly-fixed-item"/g) || []).length;
      const upcomingRows = (html.match(/data-role="weekly-upcoming-item"/g) || []).length;
      return { foldedCalls, opened0, keys, topIds, headline, raw: unescape(raw), chips, fixedRows, upcomingRows,
               hasCard: /data-role="weekly-card"/.test(html), calls: __calls.slice(),
               readonly: /data-role="weekly-markdown"[^>]*readonly/.test(html) };
    """, FIXTURE)
    assert out["hasCard"] is True
    assert out["opened0"] == 1 and out["foldedCalls"] == [], "折叠时不取数（不给服务多打一次）"
    assert out["keys"] == ["compare", "fixed", "upcoming", "top"], out["keys"]
    assert out["topIds"] == ["39", "46", "43"], out["topIds"]          # Top3，顺序照后端
    assert out["fixedRows"] == 1 and out["upcomingRows"] == 1
    assert out["headline"] == HEADLINE
    assert out["raw"] == MARKDOWN and out["readonly"] is True            # 与 CLI 同一份文本，原样可粘
    assert out["chips"] == [["this", "true"], ["last", "false"]]
    assert out["calls"][-1] == {"week": "this"}


def test_week_switch_asks_backend_for_last_week(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      weeklyOpen(true);
      const first = await pageHealth();
      const key = weeklySetWeek('last');
      const second = await pageHealth();
      const bogus = weeklySetWeek('next');
      return { key, bogus, calls: __calls.slice(),
               chips1: [...first.html.matchAll(/data-act="weekly-week" data-arg="(this|last)" aria-pressed="(true|false)"/g)]
                 .map(m => [m[1], m[2]]),
               chips2: [...second.html.matchAll(/data-act="weekly-week" data-arg="(this|last)" aria-pressed="(true|false)"/g)]
                 .map(m => [m[1], m[2]]),
               note: /data-role="weekly-last-note"/.test(second.html) };
    """, FIXTURE)
    assert out["key"] == "last" and out["bogus"] == "this"      # 非法值回本周，不给后端 422
    assert out["calls"] == [{"week": "this"}, {"week": "last"}]
    assert out["chips1"] == [["this", "true"], ["last", "false"]]
    assert out["chips2"] == [["this", "false"], ["last", "true"]]
    assert out["note"] is True, "上周视图要说明「以上周日为现在」的口径"


def test_copy_pastes_the_same_markdown(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const clip = [];
      navigator.clipboard = { writeText: async (t) => { clip.push(t); } };
      weeklyOpen(true);
      await pageHealth();
      const ok = await weeklyCopyMarkdown();
      const good = __toasts.slice();
      navigator.clipboard = { writeText: async () => { throw new Error('denied'); } };
      const bad = await weeklyCopyMarkdown();
      return { ok, bad, clip, good, failed: __toasts.slice() };
    """, FIXTURE)
    assert out["ok"] is True and out["clip"] == [MARKDOWN]
    assert out["good"] == [["已复制 Markdown，可以直接粘贴", "ok"]]
    assert out["bad"] is False
    assert out["failed"][-1] == ["浏览器不允许复制，请在文本框里手动全选复制", "err"]


def test_no_events_in_blocks_are_labelled_not_zeroed(tmp_path):
    """没有事件的那一项写「本周无相关事件」，不是 0 —— 面板与周报同一口径。"""
    quiet = json.loads(json.dumps(WEEKLY, ensure_ascii=False))
    quiet["blocks"]["compare"] = {name: metric(0, 0) for name in ("dead", "expiring", "renew_failed")}
    quiet["blocks"]["fixed"] = []
    quiet["blocks"]["upcoming"] = []
    quiet["blocks"]["top"] = []
    quiet["blocks"]["no_events"] = True
    quiet["headline"] = "本周无相关事件：没有新增到期/失效（上周也没有），没有修复，未来 7 天内也没有即将到期的凭据。"
    out = run_node(tmp_path, STUB + r"""
      fixture.weekly = fixture.quiet;
      weeklyOpen(true);
      const page = await pageHealth();
      const html = page.html;
      const cut = html.slice(html.indexOf('data-key="compare"'), html.indexOf('data-key="fixed"'));
      return { cut: cut.replace(/<[^>]+>/g, ' '), html: html.replace(/<[^>]+>/g, ' '),
               zero: /(?<![\d.])0 个/.test(cut) };
    """, {**FIXTURE, "quiet": quiet})
    assert "本周无相关事件" in out["cut"], out["cut"]
    assert not out["zero"], "无数据不许印成 0 个：" + out["cut"]


# ================================================================ ④ 英文界面无中文
def test_english_panel_has_no_chinese(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      weeklyOpen(true);
      const page = await pageHealth();
      const raw = (/data-role="weekly-markdown"[^>]*>([\s\S]*?)<\/textarea>/.exec(page.html) || [null, ''])[1];
      const unescape = s => s.replace(/&lt;/g, '<').replace(/&gt;/g, '>')
        .replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, '&');
      const cut = page.html.indexOf('wk-card');
      const card = cut >= 0 ? page.html.slice(cut) : '';
      return { html: card, text: card.replace(/<[^>]+>/g, ' '), raw: unescape(raw),
               lang: (window.I18N && I18N.lang) || '' };
    """, FIXTURE, lang="en")
    assert out["lang"] == "en"
    leaked = CJK.findall(out["text"])
    assert not leaked, f"英文界面下这一块还有中文：{''.join(leaked)} / {out['text'][:400]}"
    assert out["raw"] == MARKDOWN_EN, "英文界面要拿英文那一份 Markdown（不是中文原文）"
    for word in ("Credential health weekly", "This week vs last week", "Copy Markdown"):
        assert word in out["text"], (word, out["text"][:400])

# ================================================================ ⑥ 历史周下拉：读存档，不是重算
#: 一份「已存档」的响应（GET /api/credentials/weekly?archived=2026-12-21）：
#: 形状与实时预览相同，靠 source=archive + state 区分；empty 是**正常态**（本周无相关事件）。
ARCHIVED = json.loads(json.dumps(WEEKLY, ensure_ascii=False))
ARCHIVED.update({"source": "archive", "state": "empty", "state_label": "本周无相关事件",
                 "week": "archive", "week_start": "2026-12-21", "week_end": "2026-12-27", "no_events": True,
                 "window": {"start": "2026-12-21", "end": "2026-12-27", "open": False},
                 "generated_at": "2026-12-28T09:00:00",
                 "headline": "本周无相关事件：没有新增到期/失效（上周也没有），没有修复，未来 7 天内也没有即将到期的凭据。"})
ARCHIVED["blocks"]["no_events"] = True

#: 存档清单（GET /api/credentials/weekly/history）
HISTORY = {"ok": True, "keep": 12, "total": 2, "weekday": "周一", "time": "09:00", "enabled": True,
           "items": [{"week_start": "2026-12-21", "week_end": "2026-12-27", "state": "empty",
                      "state_label": "本周无相关事件", "no_events": True,
                      "headline": "本周无相关事件", "generated_at": "2026-12-28T09:00:00"},
                     {"week_start": "2026-12-14", "week_end": "2026-12-20", "state": "ok",
                      "state_label": "已存档", "no_events": False,
                      "headline": "本周新增到期/失效 1 个", "generated_at": "2026-12-21T09:00:00"}]}

HISTORY_STUB = """
  globalThis.__calls = [];
  globalThis.toast = () => {};
  globalThis.render = async () => null;
  globalThis.API = {
    healthAccounts: async () => fixture.health,
    credentialWeekly: async (params) => {
      __calls.push(params);
      return (params && params.archived) ? fixture.archived : fixture.weekly;    // 存档 / 实时预览两条路
    },
    credentialWeeklyHistory: async () => fixture.history,
  };
"""


def test_history_dropdown_reads_archive_and_back_to_live(tmp_path):
    """历史周下拉：选中就读那一周的存档（带 archived 参数），空值 / 切本周回到实时预览。

    存档态必须看得出来是「存档」而不是「现算」，而且 empty 要显示成「本周无相关事件」的正常态。
    """
    out = run_node(tmp_path, HISTORY_STUB + r"""
      weeklyOpen(true);
      const live = await pageHealth();
      const picked = weeklySetArchive('2026-12-21');
      const archived = await pageHealth();
      const bogus = weeklySetArchive('next-week');
      const back = weeklySetWeek('this');
      const liveAgain = await pageHealth();
      const grab = html => ({
        source: (/data-role="weekly-card" data-source="([a-z]+)"/.exec(html) || [null, ''])[1],
        chip: (/data-role="weekly-state" data-state="([a-z]+)"/.exec(html) || [null, ''])[1],
        options: [...html.matchAll(/<option value="([0-9]{4}-[0-9]{2}-[0-9]{2})"/g)].map(m => m[1]),
        selected: (/<option value="([0-9]{4}-[0-9]{2}-[0-9]{2})" selected/.exec(html) || [null, ''])[1],
        note: /data-role="weekly-archive-note"/.test(html),
        text: html.replace(/<[^>]+>/g, ' '),
      });
      return { picked, bogus, back, calls: __calls.slice(),
               live: grab(live.html), archived: grab(archived.html), liveAgain: grab(liveAgain.html),
               hasSelect: /data-role="weekly-archive-select"/.test(archived.html) };
    """, {**FIXTURE, "archived": ARCHIVED, "history": HISTORY})

    assert out["picked"] == "2026-12-21"
    assert out["bogus"] == "", "非法值回到实时预览，不给后端 404"
    assert out["back"] == "this"
    assert out["calls"] == [{"week": "this"}, {"archived": "2026-12-21"}, {"week": "this"}], out["calls"]
    assert out["hasSelect"] is True and out["archived"]["options"] == ["2026-12-21", "2026-12-14"]
    assert out["archived"]["selected"] == "2026-12-21"
    assert out["archived"]["source"] == "archive" and out["archived"]["note"] is True
    assert out["archived"]["chip"] == "empty", "无事件周显示为正常态「本周无相关事件」，不是空白"
    assert "本周无相关事件" in out["archived"]["text"]
    assert out["live"]["source"] == "live" and out["live"]["note"] is False
    assert out["liveAgain"]["source"] == "live", "切回本周就是实时预览"
