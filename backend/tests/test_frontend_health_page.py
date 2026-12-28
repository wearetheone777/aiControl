"""账号健康页（2026-12-28）：把已合入的 GET /api/health/accounts 接成面板页面，先红后绿。

页面在 frontend/dist/js/pages/health.js（零构建原生 JS）。这里用 node + vm 真跑页面文件
（i18n 字典 / 词条表 / ui.js 的 fmtRel / fmtDT / fmtPct / tag，以及 labels.js 的余额来源表按真实加载顺序进去），
不连后端、不碰真实数据目录。六条用例对应任务书：

  ① 列表渲染六列（账号 / 平台、凭据状态、最后成功鉴权、近 7 天成功率、最近余额与来源、原因），默认按严重度排序；
  ② 近 7 天没有签到记录时写「未知」，绝不能出现 0%；
  ③ needs_attention 的行整行标红，原因列写清「为什么」（带天数 / 次数，不是笼统一句「需人工」）；
  ④ 排序切换生效：默认 severity，切 name / last_auth 时把 sort 带去后端并按新顺序渲染；
  ⑤ 点行跳到账号详情（先 render('accounts') 再 openAccountDetail(id)），非法 id 不跳；
  ⑥ 未知 i18n code / 未知凭据状态 / 未知余额来源一律走兜底，中英词条齐全。

反向验证（⑧）：把「无记录 → 未知」改成「无记录 → 0%」，② 必须随之变红。

数据目录 AICTRL_DATA_DIR=.testdata-hpage（本文件独占；本文件不起后端，只用 node 跑 JS）。
"""
import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-hpage")

import pytest  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")

# 加载顺序与 index.html 一致（api.js 不加载：页面只在调用时才用 API，用例里自己桩掉）
PAGE_LOAD = "i18n-en.js,i18n.js,icons.js,ui.js,labels.js,pages/health.js"

_LOADER = r"""const fs = require('fs');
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
    activeElement: null,
    querySelector: () => null, querySelectorAll: () => [],
    addEventListener() {}, removeEventListener() {},
    getElementById: () => null,
    createElement: () => ({ style: {}, setAttribute() {}, appendChild() {}, remove() {} }),
    body: { appendChild() {} },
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


# 固定的「现在」：fixture 里 generated_at 的那一刻（2026-12-28 10:00 +08:00），
# 从带时区的字符串推 epoch，断言里的「3 天前」之类的相对时间换台机器跑也成立
NOW = datetime.fromisoformat("2026-12-28T10:00:00+08:00")
NOW_MS = int(NOW.timestamp() * 1000)


def account(account_id, alias, platform, platform_name, state, last_auth, days, checkin, balance,
            needs, reason, severity):
    """一条 /api/health/accounts 的账号行（字段名与 services/account_health.overview 一致）。"""
    return {
        "account_id": account_id, "alias": alias, "username": "u%d" % account_id,
        "platform": platform, "platform_name": platform_name, "account_status": "active",
        "credential_state": state, "credential_state_label": "后端自己的说法（页面不该直接用）",
        "credential_reason": "",
        "last_auth_ok_at": last_auth, "days_since_auth_ok": days,
        "days_since_auth_ok_anchor": "last_auth" if last_auth else "created",
        "checkin": checkin, "balance": balance,
        "expiring": {"window_days": 7, "points": None, "state": "unknown", "count": 0, "unknown_count": 0},
        "needs_attention": needs, "attention_reason": reason, "severity": severity,
    }


HEALTH = {
    "generated_at": "2026-12-28T10:00:00+08:00",
    "today": "2026-12-28", "window_days": 7, "from": "2026-12-22", "to": "2026-12-28",
    "sort": "severity", "sorts": ["severity", "last_auth", "name", "platform"],
    "counts": {"total": 4, "needs_attention": 2,
               "by_state": {"alive": 1, "stale": 0, "revoked": 1, "transient": 1, "unknown": 0},
               "unknown_balance": 2, "unknown_checkin_rate": 2, "unknown_expiry": 4},
    "accounts": [
        # 严重度 0：凭据已被吊销（终态），近 7 天 5 次全成功
        account(41, "主号", "workbuddy", "WorkBuddy", "revoked", "2026-12-25T09:00:00", 3,
                {"window_days": 7, "success": 5, "total": 5, "failed": 0, "success_rate": 1.0},
                {"points": 1200, "known": True, "source": "balance_api", "day": "2026-12-28"},
                True, "凭据已被服务端吊销（终态，不会自动重试），3 天无成功鉴权", 0),
        # 严重度 2：临时失败，成功率 75%，余额是旧版占位 0（不当真）
        account(42, "副号", "qoder", "Qoder", "transient", "2026-12-28T08:00:00", 0,
                {"window_days": 7, "success": 3, "total": 4, "failed": 1, "success_rate": 0.75},
                {"points": None, "known": False, "source": "placeholder_zero", "day": "2026-12-28"},
                True, "最近一次鉴权失败是临时故障（可自动重试），近 7 天 1 次签到失败", 2),
        # 严重度 3：活性正常，但近 7 天一次签到都没有（success_rate=null）→ 成功率必须写「未知」
        account(43, "空号", "loomy", "Loomy", "alive", "2026-12-28T09:00:00", 0,
                {"window_days": 7, "success": 0, "total": 0, "failed": 0, "success_rate": None},
                {"points": None, "known": False, "source": "unknown", "day": None},
                False, "", 3),
        # 严重度 3：后端以后新增的状态码 / 来源（前端没登记）→ 走兜底，不把 code 丢给用户
        account(44, "新号", "brand_new", "BrandNew", "future_state", None, None,
                {"window_days": 7, "success": 0, "total": 0, "failed": 0, "success_rate": None},
                {"points": None, "known": False, "source": "future_source", "day": None},
                False, "", 3),
    ],
}

# 桩：后端按 ?sort= 换行序（真实后端就是这么排的，页面只负责照着渲染）
SORTED = {
    "severity": [41, 42, 43, 44],
    "name": [43, 41, 42, 44],
    "last_auth": [42, 43, 41, 44],
}

FIXTURE = {"health": HEALTH, "sorted": SORTED, "now": NOW_MS}

# 每个 body 前面先桩掉接口：记下调用参数，按 sort 换行序
STUB = """
  globalThis.__calls = [];
  globalThis.API = { healthAccounts: async (params) => {
    __calls.push(params);
    const order = fixture.sorted[params.sort] || fixture.sorted.severity;
    const byId = {}; fixture.health.accounts.forEach(r => { byId[r.account_id] = r; });
    return Object.assign({}, fixture.health, { sort: params.sort, accounts: order.map(id => byId[id]) });
  }};
"""

ORDER_RE = re.compile(r'data-role="hlth-row" data-id="(\d+)"')


def order_of(html):
    return ORDER_RE.findall(html)


# ================================================================ ① 六列 + 默认严重度排序
@needs_node
def test_six_columns_and_severity_order(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const page = await pageHealth();
      const html = page.html;
      const heads = [...html.matchAll(/<th[^>]*>([^<]*)<\/th>/g)].map(m => m[1]);
      const rows = html.split('data-role="hlth-row"').slice(1);
      return {
        heads,
        rowCount: rows.length,
        tds: rows.map(seg => (seg.split('</tr>')[0].match(/<td/g) || []).length),
        order: [...html.matchAll(/data-role="hlth-row" data-id="(\d+)"/g)].map(m => m[1]),
        sorts: [...html.matchAll(/data-act="health-sort" data-arg="([^"]+)"/g)].map(m => m[1]),
        pageFn: typeof pageHealth,
        call: __calls[__calls.length - 1],
      };
    """, FIXTURE)
    assert out["heads"] == ["账号 / 平台", "凭据状态", "最后成功鉴权", "近 7 天成功率",
                            "最近余额与来源", "原因"]
    assert out["pageFn"] == "function"
    assert out["rowCount"] == 4 and out["tds"] == [6, 6, 6, 6]
    assert out["order"] == ["41", "42", "43", "44"]
    assert out["sorts"] == ["severity", "name", "last_auth", "platform"]
    assert out["call"] == {"sort": "severity", "days": 7}       # 默认严重度优先


# ================================================================ ② 无记录成功率 = 未知（不是 0%）
@needs_node
def test_missing_checkin_rate_is_unknown_not_zero(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const byId = {}; fixture.health.accounts.forEach(r => { byId[r.account_id] = r; });
      return {
        empty: hlthRowHtml(byId[43], fixture.now),
        zeroTotal: hlthRateCell({ success: 0, total: 0, failed: 0, success_rate: 0 }),
        known: hlthRowHtml(byId[42], fixture.now),
        rate: hlthRateKnown({ success: 3, total: 4, success_rate: 0.75 }),
      };
    """, FIXTURE)
    row = out["empty"]
    assert 'data-known="0"' in row                     # 明确标成「未知」
    assert "未知" in row
    assert "无签到记录" in row
    assert not re.search(r"(?<![\d.])0%", row), row    # 没有记录绝不能写 0%
    # 后端万一同时给 total=0 和 success_rate=0，也不能当 0% 显示
    assert "未知" in out["zeroTotal"]
    assert not re.search(r"(?<![\d.])0%", out["zeroTotal"])
    # 真有记录的照常显示百分比（别为了「不写 0%」把真值也藏了）
    assert "75%" in out["known"]
    assert out["rate"]["text"] == "75%"


# ================================================================ ③ needs_attention 行标红 + 原因
@needs_node
def test_attention_row_is_marked_with_reason(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const byId = {}; fixture.health.accounts.forEach(r => { byId[r.account_id] = r; });
      return { revoked: hlthRowHtml(byId[41], fixture.now),
               transient: hlthRowHtml(byId[42], fixture.now),
               calm: hlthRowHtml(byId[43], fixture.now) };
    """, FIXTURE)
    revoked, transient, calm = out["revoked"], out["transient"], out["calm"]
    assert "hlth-alert" in revoked and "hlth-alert" in transient    # 需关注的行整行标红
    assert "需要关注" in revoked
    assert "凭据已被服务端吊销" in revoked and "已 3 天没有成功鉴权" in revoked
    assert "临时故障" in transient and "近 7 天 1 次签到失败" in transient
    assert "hlth-alert" not in calm                                  # 正常的行不标红
    assert 'data-role="hlth-reason">—<' in calm                      # 没有原因就写「—」，不编


# ================================================================ ④ 排序切换生效
@needs_node
def test_sort_switch_changes_order_and_query(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const first = await pageHealth();
      const firstCall = __calls[__calls.length - 1];
      const firstOrder = [...first.html.matchAll(/data-role="hlth-row" data-id="(\d+)"/g)].map(m => m[1]);
      const set = healthSetSort('name');
      const second = await pageHealth();
      const secondCall = __calls[__calls.length - 1];
      const secondOrder = [...second.html.matchAll(/data-role="hlth-row" data-id="(\d+)"/g)].map(m => m[1]);
      const active = [...second.html.matchAll(/data-act="health-sort" data-arg="([^"]+)" aria-pressed="true"/g)]
        .map(m => m[1]);
      healthSetSort('last_auth');
      const third = await pageHealth();
      const thirdCall = __calls[__calls.length - 1];
      const thirdOrder = [...third.html.matchAll(/data-role="hlth-row" data-id="(\d+)"/g)].map(m => m[1]);
      const bogus = healthSetSort('bogus_sort');
      return { firstCall, firstOrder, set, secondCall, secondOrder, active,
               thirdCall, thirdOrder, bogus };
    """, FIXTURE)
    assert out["firstCall"] == {"sort": "severity", "days": 7}
    assert out["firstOrder"] == ["41", "42", "43", "44"]
    assert out["set"] == "name"
    assert out["secondCall"]["sort"] == "name"                       # 切排序带上 sort 重新取
    assert out["secondOrder"] == ["43", "41", "42", "44"]            # 行序跟着后端的新顺序
    assert out["secondOrder"] != out["firstOrder"]
    assert out["active"] == ["name"]                                 # 按钮状态跟着切
    assert out["thirdCall"]["sort"] == "last_auth"
    assert out["thirdOrder"] == ["42", "43", "41", "44"]
    assert out["bogus"] == "severity"                                # 不认的值回默认，不抛 422


# ================================================================ ⑤ 点行跳账号详情
@needs_node
def test_row_click_opens_account_detail(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      globalThis.__nav = [];
      globalThis.render = (page) => { __nav.push('render:' + page); return null; };
      globalThis.openAccountDetail = (id) => { __nav.push('detail:' + id + ':' + typeof id); };
      const byId = {}; fixture.health.accounts.forEach(r => { byId[r.account_id] = r; });
      const row = hlthRowHtml(byId[41], fixture.now);
      await healthOpen('41');
      const good = __nav.slice();
      await healthOpen('oops');
      const afterBad = __nav.slice();
      await healthOpen(null);
      return { row, good, afterBad, afterNull: __nav.slice() };
    """, FIXTURE)
    assert 'data-act="health-open"' in out["row"]
    assert 'data-id="41"' in out["row"]
    assert out["good"] == ["render:accounts", "detail:41:number"]     # 先切页再开详情，id 是数字
    assert out["afterBad"] == out["good"]                             # 非法 id 不跳
    assert out["afterNull"] == out["good"]


# ================================================================ ⑥ 未知 code 兜底 + 中英词条
@needs_node
def test_unknown_codes_fall_back_and_bilingual(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const { t } = window.AIC_I18N_CORE;
      const byId = {}; fixture.health.accounts.forEach(r => { byId[r.account_id] = r; });
      return {
        stateTag: hlthStateTag('future_state'),
        source: AIC_LABELS.balanceSourceText('future_source'),
        placeholderZero: AIC_LABELS.balanceSourceText('placeholder_zero'),
        missing: window.I18N.text('hlth_no_such_code_at_all'),
        row44: hlthRowHtml(byId[44], fixture.now),
        en: {
          title: t('账号健康'),
          sev: t('严重度优先'),
          rate: t('近 7 天成功率'),
          col: t('账号 / 平台'),
          cred: t('凭据状态'),
          bal: t('最近余额与来源'),
          points: t('1,200 积分'),
          detail: t('5/5 次成功'),
          revoked: t('凭据已被服务端吊销（终态，不会自动重试），已 3 天没有成功鉴权'),
          revokedNever: t('凭据已被服务端吊销（终态，不会自动重试），从未成功鉴权过'),
          transient: t('最近一次鉴权失败是临时故障（可自动重试），近 7 天 1 次签到失败'),
          failed: t('近 7 天 4 次签到里 1 次失败'),
          never: t('从未成功鉴权'),
          noRecords: t('无签到记录'),
          placeholder: t('旧版占位值，不按 0 计'),
          sub: t('每个账号一行：凭据状态、最后成功鉴权、近 7 天签到成功率、最近余额与来源'),
        },
      };
    """, FIXTURE)
    assert "未知状态" in out["stateTag"] and "future_state" not in out["stateTag"]
    assert out["source"] == "其他来源"
    assert out["placeholderZero"] == "旧版占位值"
    assert out["missing"] == ""                                        # 没登记的 code 给空串
    # 原始 code 只留在 data-* 调试属性上，用户能看到的文字里不能出现（下面是去掉标签后的可见文本）
    seen = re.sub(r"<[^>]+>", "", out["row44"])
    assert "future_state" not in seen and "future_source" not in seen
    assert "未知状态" in seen and "其他来源" in seen
    en = out["en"]
    assert en["title"] == "Account health"
    assert en["sev"] == "Severity first"
    assert en["rate"] == "Check-in success rate (last 7 days)"
    assert en["col"] == "Account / platform"
    assert en["cred"] == "Credential state"
    assert en["bal"] == "Latest balance and source"
    assert en["points"] == "1,200 points"
    assert en["detail"] == "5/5 succeeded"
    assert en["revoked"] == ("The credential was revoked by the server (terminal, no automatic retry); "
                             "no successful auth for 3 days")
    assert en["revokedNever"] == ("The credential was revoked by the server (terminal, no automatic retry); "
                                  "it never authenticated successfully")
    assert en["transient"] == ("The last auth failure was a temporary fault (auto-retried); "
                               "1 check-in failures in the last 7 days")
    assert en["failed"] == "1 of 4 check-ins failed in the last 7 days"
    assert en["never"] == "Never authenticated successfully"
    assert en["noRecords"] == "No check-in records"
    assert en["placeholder"] == "Legacy placeholder — not counted as 0"
    assert en["sub"] == ("One row per account: credential state, last successful auth, "
                         "check-in success rate over the last 7 days, latest balance and its source")
