"""前端接线批（2026-12-28）：把已就绪但界面还看不见的后端能力接进面板，并为接线本身写断言。

覆盖面（六条，全部用 node + vm 真跑 frontend/dist 里的页面函数，不连后端）：

  ① 到期预测区：按日期分组、未知不显示 0（整日只有未知时写「未知」而不是「0 积分」）
  ② 账目自检：异常条目展开后必须能读到类型 / 差额 / 平台原文摘要 / 建议动作
  ③ 重算按钮的状态机：成功（已平）/ 仍异常 / 失败（带原因）三种结果都有断言，中途有 loading
  ④ 导出入口：数据集 / 格式 / 时间范围传参正确，且导出前就展示行数、导出后写文件名与行数
  ⑤ 签到重试：有重试的记录写「重试 N 次」，展开能看每次尝试的时间与原因
  ⑥ 未知 i18n code / 未知数据集 / 未知问题类型一律走兜底，不把 code 丢给用户

反向验证：把到期预测里「只有未知条目时合计写未知」改回写 0，① 的对应用例必须变红。
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata-uiwire"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")

# 页面脚本在加载时会挂 document 级委托，这里给一套最小 DOM 桩：只够让它们加载完、函数能跑，
# 不做真实渲染（断言都落在函数返回的 HTML 字符串上）。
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
  document: {
    getElementById() { return stubEl(); }, querySelector() { return null; }, querySelectorAll() { return []; },
    addEventListener() {}, removeEventListener() {}, createElement() { return stubEl(); },
    body: stubEl(), documentElement: stubEl(), activeElement: null, contains() { return true; },
    createTextNode() { return {}; }, createTreeWalker() { return { nextNode: () => null }; },
  },
  Icon: () => '',
  Blob: function Blob() {},
};
ctx.window = ctx;
ctx.globalThis = ctx;
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || 'ui.js').split(',')) {
  const file = path.join(dist, 'js', rel);
  vm.runInContext(fs.readFileSync(file, 'utf8'), ctx, { filename: rel });
}
(async () => {
  const body = fs.readFileSync(process.env.FE_BODY, 'utf8');
  const out = await vm.runInContext(body, ctx, { filename: 'body.js' });
  process.stdout.write(JSON.stringify(out));
})();'''


def run_node(tmp_path, load, body, fixture=None, dist=None):
    if NODE is None:
        pytest.skip("没装 node：前端函数是 JS，跑不了")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    fixturef = tmp_path / "fixture.json"
    fixturef.write_text(json.dumps(fixture or {}, ensure_ascii=False), encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(dist or DIST), "FE_BODY": str(bodyf),
           "FE_LOAD": load, "FE_FIXTURE": str(fixturef)}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True,
                         encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def item(expiry_id, account_id, alias, platform, points, *, estimated=False, label="", days_left=1,
         day="2026-12-29"):
    """预测条目（与 services/expiry_forecast.forecast 的字段同名）。points=None 就是「金额未知」。"""
    return {"expiry_id": expiry_id, "account_id": account_id, "alias": alias,
            "platform": platform, "platform_key": platform.lower(), "account_status": "active",
            "points": points, "known": points is not None,
            "source": "rule" if estimated else "reported", "estimated": estimated,
            "ref_id": "" if points is None else "pkg-%d" % expiry_id, "label": label,
            "expire_at": day, "days_left": days_left}


FORECAST = {
    "generated_at": "2026-12-28T09:00:00", "today": "2026-12-28", "window_days": 7,
    "from": "2026-12-28", "to": "2027-01-04",
    "days": [
        {"date": "2026-12-29", "days_left": 1,
         "items": [item(1, 1, "主号", "WorkBuddy", 500, label="Buddy 加油站签到"),
                   item(2, 2, "副号", "Qoder", None, estimated=True)],
         "points": 500, "count": 2, "accounts": 2, "unknown_count": 1, "partial": True,
         "estimated_points": 0},
        # 这一天只有金额未知的条目：合计必须是「未知」，绝不能是「0 积分」
        {"date": "2026-12-31", "days_left": 3,
         "items": [item(3, 2, "副号", "Qoder", None, estimated=True, days_left=3, day="2026-12-31")],
         "points": 0, "count": 1, "accounts": 1, "unknown_count": 1, "partial": True,
         "estimated_points": 0},
    ],
    "accounts": [],
    "unknown": [{"account_id": 3, "alias": "空号", "reason": "no_expiry_records"}],
    "total": {"points": 500, "count": 3, "accounts": 2, "unknown_count": 2,
              "unknown_accounts": 1, "estimated_points": 0, "partial": True},
}

AUDIT_ITEM = {
    "id": "missing_ledger@41@2026-12-26", "kind": "missing_ledger", "title": "缺流水",
    "advice": "先点重算：能凭当天签到记录/余额采样补记就补记；仍补不上再手工核对平台账单",
    "account_id": 41, "alias": "主号", "platform": "WorkBuddy", "date": "2026-12-26",
    "diff": 120, "local_net": 0, "platform_delta": 120, "expected": 120, "actual": 0,
    "severity": "info",
    "evidence": {"today_balance": 620, "today_source": "reported", "prev_day": "2026-12-25",
                 "prev_balance": 500, "prev_source": "balance_api", "platform_delta": 120,
                 "local_net": 0, "local_net_ex_adjust": 0, "adjust_net": 0,
                 "balance_samples": [600, 620], "duplicates": [], "record": None},
    "recalc": {"count": 1, "changed": 0,
               "last": {"ts": "2026-12-28T08:00:00", "result": "unresolved",
                        "reason": "差额仍为 120", "username": "admin", "duration_ms": 12}},
}


def split_day(html, day):
    """把某一天的区块单独切出来（按到期日断言，避免别的天的文字串进来）。"""
    marker = 'data-fc-date="%s"' % day
    assert marker in html, "预测区里没有 %s 这一天" % day
    return html.split(marker)[1].split('data-fc-date="')[0]


# ---- ① 到期预测按日聚合，未知不显示 0
def test_forecast_groups_by_day_and_unknown_is_not_zero(tmp_path):
    out = run_node(tmp_path, "i18n.js,labels.js,ui.js,pages/expiry.js",
                   "(() => ({ html: expForecastCard(fixture.forecast, '') }))()",
                   {"forecast": FORECAST})
    html = out["html"]
    assert html.count('class="exp-fc-day"') == 2, html[:400]          # 按日期分成两天
    day29, day31 = split_day(html, "2026-12-29"), split_day(html, "2026-12-31")
    # 已知的写分数 + 账号 + 来源；未知的写「未知」
    assert "主号" in day29 and "500 积分" in day29
    assert "平台上报" in day29 and "规则估算" in day29
    assert "未知" in day29 and "1 条未知" in day29
    # 关键口径：这一天只有未知条目时，合计是「未知」而不是「0 积分」
    # （注意不能用子串判断：已知的「500 积分」里也含「0 积分」，所以按整格的写法与数字边界判）
    assert '<span class="exp-day-sum">未知</span>' in day31, day31
    assert '<span class="exp-day-sum">0 积分</span>' not in day31, day31
    assert not re.search(r"(?<![\d,])0 积分", html), "整块预测区都不应出现「0 积分」"
    # 合计 / 未知账号 / 生成时间都摊在尾部
    assert "合计 500 积分" in html
    assert "另有 2 条金额未知（不按 0 计）" in html
    assert "1 个账号没有任何到期数据（未知，不当作 0）" in html
    assert "数据生成于" in html
    # 窗口切换按钮在（7 / 14 / 30 天）
    for n in (7, 14, 30):
        assert 'data-arg="%d"' % n in html


# ---- ② 异常清单展开：类型 / 差额 / 平台原文摘要 / 建议动作
def test_audit_item_expands_with_four_fields(tmp_path):
    out = run_node(tmp_path, "i18n.js,labels.js,ui.js,pages/credits.js",
                   "(() => ({ html: auditItemHtml(fixture.item, 5) }))()", {"item": AUDIT_ITEM})
    html = out["html"]
    assert '<details class="cr-audit-item"' in html and 'data-audit-id="missing_ledger@41@2026-12-26"' in html
    body = html.split('<div class="cr-audit-body">')[1]
    for label in ("类型", "差额", "平台原文摘要", "建议动作"):
        assert '<dt>%s</dt>' % label in body, "展开里缺少「%s」" % label
    assert "缺流水" in body                                   # 类型（后端 title / 前端枚举）
    assert "平台变化 <b>120</b>" in body and "本地净额 <b>0</b>" in body and "阈值 5" in body
    assert "今日余额 <b>620</b>" in body and "平台上报" in body  # 平台原文摘要
    assert "上一快照" in body and "余额采样 <b>2</b>" in body
    assert "先点重算" in body                                  # 建议动作（后端给的建议）
    assert "上次重算" in body                                   # 上次重算摘要（相对时间）
    assert "data-audit-act=\"recalc\"" in html                  # 每条都带重算按钮


# ---- ③ 重算按钮：loading → 成功 / 仍异常 / 失败 三种结果
def test_audit_recalc_shows_loading_and_three_outcomes(tmp_path):
    body = r"""
    (async () => {
      const mk = () => ({ node: { innerHTML: '' }, btn: { dataset: {}, innerHTML: '重算', disabled: false } });
      const cases = {};
      let c = mk();
      let loading = '';
      API.auditRecalc = async () => {
        loading = c.node.innerHTML;                       // 重算进行中的界面状态
        return { result: 'resolved', changed: true, resolved: true,
                 before: { diff: 120 }, after: { diff: 0 }, threshold: 5 };
      };
      await auditRecalcItem(c.btn, 'missing_ledger@41@2026-12-26', c.node);
      cases.loading = loading;
      cases.ok = c.node.innerHTML;

      c = mk();
      API.auditRecalc = async () => ({ result: 'unresolved', changed: false, resolved: false,
        before: { diff: 120 }, after: { diff: 120 }, threshold: 5, message: '本地证据不足' });
      await auditRecalcItem(c.btn, 'missing_ledger@41@2026-12-26', c.node);
      cases.open = c.node.innerHTML;

      c = mk();
      API.auditRecalc = async () => { const e = new Error('HTTP 502'); e.status = 502; throw e; };
      const failed = await auditRecalcItem(c.btn, 'missing_ledger@41@2026-12-26', c.node);
      cases.failed = c.node.innerHTML;
      cases.failedReturn = failed;
      // 幂等但连点只认一次：busy 标记在，第二次不再打接口
      return cases;
    })()
    """
    out = run_node(tmp_path, "i18n.js,api.js,ui.js", body, {})
    assert "正在重算" in out["loading"], out["loading"]           # 点了就有 loading 反馈
    assert 'tag ok' in out["ok"] and "已重算" in out["ok"], out["ok"]
    assert "账已平（差额 120 → 0）" in out["ok"], out["ok"]
    assert 'tag orange' in out["open"] and "仍异常" in out["open"], out["open"]
    assert "差额仍为 120（阈值 5）" in out["open"], out["open"]
    assert 'tag failed' in out["failed"] and "重算失败：HTTP 502" in out["failed"], out["failed"]
    assert out["failedReturn"] is None


# ---- ④ 导出入口：数据集 / 格式 / 时间范围传参 + 行数与文件名
NOW_JS = "const NOW = new Date(2026, 11, 28, 9, 0, 0).getTime();"


def test_export_params_and_row_counts(tmp_path):
    out = run_node(tmp_path, "i18n.js,ui.js", "(() => {" + NOW_JS + r"""
      return {
        ledgers: exportParams({ dataset: 'ledgers', format: 'json', range: '30' }, NOW),
        all: exportParams({ dataset: 'accounts', format: 'csv', range: 'all' }, NOW),
        one: exportParams({ dataset: 'checkins', format: 'csv', range: '7', account_id: 41 }, NOW),
        ninety: exportParams({ dataset: 'expiries', format: 'csv', range: '90' }, NOW),
        preview: exportPreviewText({ rows: 1234, limit: 50000, truncated: false }, { range: '30' }),
        truncated: exportPreviewText({ rows: 50000, limit: 50000, truncated: true }, { range: 'all' }),
        loading: exportPreviewText(null, { range: 'all' }),
        failedPreview: exportPreviewText({ error: 'HTTP 422' }, { range: 'all' }),
        done: exportOutcome({ rows: 1234, limit: 50000, truncated: false,
                              filename: 'aicontrol-ledgers-20261228.csv' }, null, { range: '30' }),
        doneTruncated: exportOutcome({ rows: 50000, limit: 50000, truncated: true,
                                       filename: 'aicontrol-checkins-20261228.csv' }, null, { range: 'all' }),
        failed: exportOutcome(null, new Error('HTTP 422'), { range: 'all' }),
        datasetText: exportDatasetText('ledgers'),
      };
    })()""", {})
    # 数据集 / 格式 / 范围 → 查询参数（近 30 天含今天，往前数 29 天）
    assert out["ledgers"] == {"dataset": "ledgers", "format": "json",
                              "start": "2026-11-29", "end": "2026-12-28"}, out["ledgers"]
    assert out["all"] == {"dataset": "accounts", "format": "csv"}, out["all"]          # 全部时间不带 start/end
    assert out["one"] == {"dataset": "checkins", "format": "csv",
                          "start": "2026-12-22", "end": "2026-12-28", "account_id": 41}, out["one"]
    assert out["ninety"]["start"] == "2026-09-30", out["ninety"]
    # 导出前就展示行数范围
    assert "将导出 1,234 行" in out["preview"] and "近 30 天" in out["preview"], out["preview"]
    assert "上限 50,000 行" in out["preview"], out["preview"]
    assert "将导出 50,000 行" in out["truncated"] and "只保留最新的 50,000 行" in out["truncated"], out["truncated"]
    assert "正在统计" in out["loading"], out["loading"]
    assert "行数统计失败：HTTP 422" in out["failedPreview"], out["failedPreview"]
    # 导出后提示文件名与行数
    assert out["done"]["tone"] == "ok"
    assert out["done"]["text"] == "已导出 1,234 行 → aicontrol-ledgers-20261228.csv", out["done"]
    assert "只保留最新的 50,000 行" in out["doneTruncated"]["text"], out["doneTruncated"]
    assert out["failed"]["tone"] == "failed" and "导出失败：HTTP 422" in out["failed"]["text"], out["failed"]
    assert out["datasetText"] == "积分流水"


def test_every_page_has_an_export_entry():
    """签到页 / 积分页 / 到期页 / 账号页各有一个导出入口，且默认指向本页数据集。"""
    wanted = {"pages/checkins.js": "checkins", "pages/credits.js": "ledgers",
              "pages/expiry.js": "expiries", "pages/accounts.js": "accounts"}
    missing = []
    for rel, dataset in wanted.items():
        text = (DIST / "js" / rel).read_text("utf-8")
        if 'data-export-open="%s"' % dataset not in text:
            missing.append("%s 没有 data-export-open=\"%s\"" % (rel, dataset))
    assert not missing, "；".join(missing)
    api = (DIST / "js" / "api.js").read_text("utf-8")
    for needle in ("exportPreview", "exportData", "expiryForecast", "auditItems", "auditRecalc"):
        assert needle in api, "api.js 缺少 %s" % needle


# ---- ⑤ 重试次数与逐次尝试明细
HIST_RETRIED = {
    "date": "2026-12-26", "state": "failed", "result": "failed", "code": "network_busy",
    "gained_points": 0, "gained_known": True, "attempts": 3, "retried": True,
    "has_record": True, "channel": "http", "message": "请求超时",
    "failure": {"kind": "temporary", "retryable": True},
    "attempts_log": [
        {"n": 1, "at": "2026-12-26T09:00:00", "result": "failed", "code": "network_busy",
         "message": "平台返回 503，隔一会儿再试"},
        {"n": 2, "at": "2026-12-26T09:01:00", "result": "failed", "code": "timeout",
         "message": "请求超时"},
        {"n": 3, "at": "2026-12-26T09:06:00", "result": "ok", "code": "",
         "message": "已签到"},
    ],
}
HIST_PLAIN = {"date": "2026-12-25", "state": "success", "result": "ok", "code": "",
              "gained_points": 5, "gained_known": True, "attempts": 1, "retried": False,
              "has_record": True, "channel": "http", "message": "ok", "failure": None,
              "attempts_log": []}


def test_checkin_retry_count_and_attempt_details(tmp_path):
    out = run_node(tmp_path, "i18n.js,labels.js,ui.js,pages/accounts.js",
                   "(() => ({ retried: checkinHistoryRow(fixture.retried), plain: checkinHistoryRow(fixture.plain) }))()",
                   {"retried": HIST_RETRIED, "plain": HIST_PLAIN})
    html = out["retried"]
    assert "重试 2 次" in html, html                       # 3 次尝试 = 重试 2 次
    assert "看每次尝试" in html
    assert "第 1 次" in html and "第 3 次" in html
    assert "2026-12-26 09:06" in html                      # 每次尝试的确切时刻（title）
    assert "network_busy" in html and "timeout" in html    # 结果码
    assert "平台返回 503" in html and "已签到" in html       # 每次的原因
    # 没重试过的不显示重试块，也不显示逐次尝试
    assert "ck-hist-retry" not in out["plain"], out["plain"]
    assert "第 1 次" not in out["plain"]


# ---- ⑥ 未知 code / 未知数据集 / 未知类型一律兜底
def test_unknown_codes_fall_back(tmp_path):
    out = run_node(tmp_path, "i18n.js,ui.js", r"""
      (() => ({
        kindKnown: auditKindText('missing_ledger', '缺流水'),
        kindBackend: auditKindText('brand_new_kind', '新类型'),
        kindUnknown: auditKindText('brand_new_kind'),
        datasetUnknown: exportDatasetText('brand_new_dataset'),
        datasetKnown: exportDatasetText('accounts'),
        rangeUnknown: exportRangeText('999'),
        toneUnknown: auditResultTone('brand_new_result'),
        resultUnknown: auditResultText({ result: 'brand_new_result' }),
        textUnknownCode: I18N.text('no_such_code'),
      }))()
    """, {})
    assert out["kindKnown"] == "缺流水"
    assert out["kindBackend"] == "新类型"              # 后端新增类型：用后端文案
    assert out["kindUnknown"] == "未知类型"             # 认不出且后端没给文案：兜底，不把 code 丢给用户
    assert out["datasetUnknown"] == "未知数据集"
    assert out["datasetKnown"] == "账号清单"
    assert out["rangeUnknown"] == "全部时间"
    assert out["toneUnknown"] == "failed"
    assert out["resultUnknown"]["text"].startswith("重算失败")
    assert out["textUnknownCode"] == ""                # i18n 对未知 code 返回空串（既有约定）


# ---- 反向验证：把「未知不显示 0」改坏 → ① 必红
MUTATE_FROM = "const dayPoints = knownTotal > 0 ? `${esc(expNum(knownTotal))} 积分` : esc(unknownText());"
MUTATE_TO = "const dayPoints = `${esc(expNum(knownTotal))} 积分`;"


def test_mutation_unknown_as_zero_turns_red(tmp_path):
    """把「只有未知条目时合计写未知」改回写 0，① 的同一条断言必须失败。

    这里真的复制一份 dist、改坏 expiry.js 再跑同一段断言，证明那几条断言不是摆设。
    """
    mutated = tmp_path / "dist"
    shutil.copytree(DIST, mutated)
    src_path = mutated / "js" / "pages" / "expiry.js"
    src = src_path.read_text("utf-8")
    assert MUTATE_FROM in src, "找不到到期预测的合计分支，改坏的位置变了——请同步更新这条反向用例"
    src_path.write_text(src.replace(MUTATE_FROM, MUTATE_TO), encoding="utf-8")

    out = run_node(tmp_path, "i18n.js,labels.js,ui.js,pages/expiry.js",
                   "(() => ({ html: expForecastCard(fixture.forecast, '') }))()",
                   {"forecast": FORECAST}, dist=mutated)
    day31 = split_day(out["html"], "2026-12-31")
    assert '<span class="exp-day-sum">0 积分</span>' in day31, "改坏了「未知」分支却还是没出现 0——说明用例没咬住实现"


def test_workbuddy_credit_legs_and_package_details_render(tmp_path):
    """F31：积分详情先显示今日 / 长期 / 赠送包三腿，下面仍保留逐包明细；老数据没三腿时不显示该块。"""
    detail = {
        "supported": True, "ok": True, "days": 7, "limit": 30, "fetched_at": "2026-12-30T10:00:00",
        "balance": {"points": 900, "points_exact": 900, "total": 2500, "used": 700, "is_subscribed": True},
        "credit_legs": [
            {"key": "today", "name": "今日", "kinds": ["benefit"], "total": 800.0, "left": 600.0, "used": 200.0},
            {"key": "longterm", "name": "长期", "kinds": ["plan_base"], "total": 4000.0, "left": 3000.0, "used": 1000.0},
            {"key": "gift", "name": "赠送包", "kinds": ["plan_bonus", "addon"],
             "total": 2500.0, "left": 1800.0, "used": 700.0},
        ],
        "packages": [{"total": 100.0, "left": 80.0, "used": 20.0, "frozen": 0.0, "expire_at": "",
                      "start_at": "", "package_type": "", "source": "", "product": "TCACA_code_007_x",
                      "unit": "credits", "status": "active"}],
        "packages_supported": True, "active_package_count": 1, "expiries": [], "records_supported": False,
        "usage": {"ok": False, "error": "x", "items": [], "total_count": 0, "consumed_points": None},
        "charge": {"ok": False, "error": "x", "items": [], "total_count": 0},
    }
    old = {**detail, "credit_legs": []}
    out = run_node(tmp_path, "i18n.js,labels.js,ui.js,pages/credits.js",
                   "(() => ({ html: realPointsBody({id: 1}, fixture.detail), old: realPointsBody({id: 1}, fixture.old) }))()",
                   {"detail": detail, "old": old})
    html = out["html"]
    assert "积分来源分组" in html and "今日 / 长期 / 赠送包" in html
    for name in ("今日", "长期", "赠送包"):
        assert name in html, name
    assert "600" in html and "3000" in html and "1800" in html
    # 原有逐包明细仍然渲染
    assert "积分包" in html and "TCACA_code_007_x" in html and "80" in html
    assert "积分来源分组" not in out["old"]
    assert "TCACA_code_007_x" in out["old"]


def test_backend_additive_bits_exist():
    """本批只「加」不「改」：导出加了 preview，签到历史加了 attempts_log。"""
    api_export = (ROOT / "backend" / "app" / "api" / "export.py").read_text("utf-8")
    assert "preview" in api_export, "导出接口缺 preview（导出前的行数预览）"
    assert "X-Export-Rows" in api_export, "导出接口的响应头丢了行数"
    history = (ROOT / "backend" / "app" / "services" / "checkin_history.py").read_text("utf-8")
    assert '"attempts_log"' in history and "ATTEMPTS_LOG_LIMIT" in history


# ---- ⑦ F06 补：Qoder 活动档期月历（月历网格 + 图例 + 原表格并存）
CAL_CAMPS = {
    "ok": True, "supported": True, "edition": "cn", "today": "2026-12-31",
    "note": "每日 Credits 活动 10:00（UTC+8）刷新",
    "campaigns": [
        {"key": "act-20261201", "action": "VIEW_DETAILS", "status": "CLAIMED",
         "start_at": "2026-12-01", "end_at": "2026-12-31", "amount": 0, "active": True},
        {"key": "act-20261203", "action": "CLAIM_BENEFIT", "status": "CLAIMABLE",
         "start_at": "2026-12-03", "end_at": "2026-12-22", "amount": 100, "active": False},
        {"key": "daily", "action": "CLAIM_BENEFIT", "status": "CLAIMABLE",
         "start_at": "2026-12-31", "end_at": "2027-01-02", "amount": 50, "active": True},
    ],
}


def _cal_cell(html, day):
    """取出 data-date="YYYY-MM-DD" 的那个 <td> 的 (class, title, 内部 HTML)。"""
    m = re.search(r'<td class="([^"]*)" data-date="%s"(?: title="([^"]*)")?>(.*?)</td>' % re.escape(day), html)
    return (m.group(1), m.group(2) or "", m.group(3)) if m else None


def test_qoder_campaign_calendar_renders_month_grid_with_marks(tmp_path):
    other = {**CAL_CAMPS, "today": "2027-02-10"}
    no_today = {"ok": True, "campaigns": [
        {"key": "only", "action": "CLAIM_BENEFIT", "status": "CLAIMED",
         "start_at": "2026-12-05", "end_at": "2026-12-06", "amount": 0, "active": False}]}
    evil = {"ok": True, "today": "2026-12-31", "note": "<b>x</b>", "campaigns": [
        {"key": '"><img src=x onerror=alert(1)>', "action": "CLAIM_BENEFIT", "status": "CLAIMED",
         "start_at": "2026-12-31", "end_at": "2026-12-31", "amount": 1, "active": True}]}
    out = run_node(tmp_path, "i18n.js,labels.js,ui.js,pages/accounts.js", r"""
      (() => ({
        page: campaignScheduleHtml(fixture.page),
        other: campaignScheduleHtml(fixture.other),
        noToday: campaignCalendar(fixture.noToday),
        blank: [campaignCalendar({ok: true, campaigns: []}), campaignCalendar(null),
                campaignScheduleHtml(null), campaignScheduleHtml(fixture.empty)],
        evil: campaignScheduleHtml(fixture.evil),
      }))()
    """, {"page": CAL_CAMPS, "other": other, "noToday": no_today, "empty":
          {"ok": True, "note": "每日 Credits 活动 10:00（UTC+8）刷新", "campaigns": []},
          "evil": evil})
    html = out["page"]

    # 月历与原有活动列表并存，标题 / 刷新备注不丢
    assert 'data-role="campaign-calendar"' in html and 'data-month="2026-12"' in html, html[:400]
    assert "活动档期" in html and "每日 Credits 活动 10:00（UTC+8）刷新" in html
    assert "档期月历" in html and "今日" in html and "2026-12-31" in html
    assert "<th>活动</th>" in html and "act-20261203" in html          # 原表还在

    # 周一为一周第一天；2026-12-01 是周二 → 前面 1 个空格，31 + 1 = 32 补到 35（5 周）
    thead = html.split("<thead>")[1].split("</thead>")[0]
    assert [w for w in ("周一", "周二", "周三", "周四", "周五", "周六", "周日") if w in thead] == \
        ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    tbody = html.split("<tbody>")[1].split("</tbody>")[0]
    assert tbody.count("<tr>") == 5 and html.count("cal-blank") == 4
    days = re.findall(r'data-date="(\d{4}-\d{2}-\d{2})"', html)
    assert len(days) == 31 and days[0] == "2026-12-01" and days[-1] == "2026-12-31"

    # 12-01：只命中 12-01~12-31 的 CLAIMED 活动 → 1 个点；不是今天、不在 CALMABLE 态
    c1 = _cal_cell(html, "2026-12-01")
    assert c1 and c1[2].count('<i class="cal-mark ') == 1 and "cal-has-camp" in c1[0]
    assert "cal-today" not in c1[0] and "cal-claimable" not in c1[0] and "cal-mark-done" in c1[2]
    # 12-02：只命中第一个活动
    assert _cal_cell(html, "2026-12-02")[2].count('<i class="cal-mark ') == 1
    # 12-03：两个活动重叠 → 2 个点；已结束的活动（active=False）标 off 并在 title 里写「不在档期」
    c3 = _cal_cell(html, "2026-12-03")
    assert c3[2].count('<i class="cal-mark ') == 2 and "cal-mark-off" in c3[2] and "cal-mark-done" in c3[2]
    assert "act-20261203" in c3[1] and "不在档期" in c3[1] and "2026-12-22" in c3[1]
    # 12-22 仍覆盖第二个活动；12-23 起只剩第一个活动
    assert _cal_cell(html, "2026-12-22")[2].count('<i class="cal-mark ') == 2
    c23 = _cal_cell(html, "2026-12-23")
    assert c23[2].count('<i class="cal-mark ') == 1 and "act-20261203" not in c23[1]
    # 12-31：今天 + 两个活动（daily 是可领且在档期）→ 标可领
    c31 = _cal_cell(html, "2026-12-31")
    assert "cal-today" in c31[0] and "cal-claimable" in c31[0] and c31[2].count('<i class="cal-mark ') == 2
    assert "cal-mark-claim" in c31[2] and "daily" in c31[1]

    # 图例：当月有交集的 3 个活动（跨月的 daily 也算），带日期与奖励
    legend = html.split('class="cal-legend"')[1].split("</div>")[0]
    for key in ("act-20261201", "act-20261203", "daily"):
        assert key in legend, key
    assert "2026-12-01 ~ 2026-12-31" in legend and "2027-01-02" in legend and "100" in legend and "50" in legend

    # 2027-02：今天所在月没有任何活动 → 28 天网格、无涂色格、图例为空、给提示；仍按月历渲染
    feb = out["other"]
    assert 'data-month="2027-02"' in feb and len(re.findall(r'data-date="', feb)) == 28
    assert "cal-has-camp" not in feb and "cal-today" in feb and "本月没有档期活动" in feb
    assert 'class="cal-legend"' not in feb and "act-20261201" in feb        # 原表仍列全部活动

    # 后端没给 today（老响应）：退回第一份带日期活动所在月，不瞎标今天
    assert 'data-month="2026-12"' in out["noToday"] and "cal-today" not in out["noToday"]
    assert _cal_cell(out["noToday"], "2026-12-05")[2].count('<i class="cal-mark ') == 1
    assert "cal-has-camp" not in _cal_cell(out["noToday"], "2026-12-07")[0]

    # 空 / 缺数据：没有活动行时只给「现在没有活动档期」，不画空月历；无任何日期时月历函数返回空串
    blank = out["blank"]
    assert blank[0] == "" and blank[1] == "" and blank[2] == ""
    assert "现在没有活动档期" in blank[3] and "campaign-calendar" not in blank[3]

    # 注入：key / note 里的 HTML 都被转义，不出现在属性里逃逸
    evil_html = out["evil"]
    assert "<img src=x" not in evil_html and "&lt;img src=x" in evil_html
    assert "<b>x</b>" not in evil_html and "&lt;b&gt;x&lt;/b&gt;" in evil_html


# ---- F33 补（第一百零七轮）：网关用量面板积分倍率角标与保存载荷 ----

def test_gateway_usage_panel_multiplier_badge_and_save_payload(tmp_path):
    out = run_node(tmp_path, "i18n.js,icons.js,ui.js,pages/gateway.js", r'''
      (async () => {
        const mk = (over) => Object.assign({ name: 'claude-sonnet-4-5', calls: 1, input_tokens: 1000000,
          output_tokens: 100000, cached_tokens: 0, reasoning_tokens: 0, reasoning_share: 0,
          reasoning_estimated_calls: 0, credits: 0, avg_ms: 10, p50_ms: 10, p95_ms: 20, failed: 0,
          cost: 6, base_cost: 3, unpriced_calls: 0, multiplier: 2 }, over);
        const mkState = (active) => ({
          days: 7, currency: 'USD',
          totals: { calls: 2, failed: 0, input_tokens: 100, cached_tokens: 0, output_tokens: 10,
            credits: 0, reasoning_tokens: 0, reasoning_share: 0, reasoning_estimated_calls: 0,
            cost: active ? 6 : 3, base_cost: 3, unpriced_calls: 0, p50_ms: 10, p95_ms: 20,
            p50_ttft_ms: 0, p95_ttft_ms: 0 },
          by_pool: active ? [mk({ name: 'workbuddy', cost: 6, base_cost: 9, multiplier: undefined })] : [],
          by_model: active ? [mk({}), mk({ name: 'gpt-5', cost: 3, base_cost: 3, multiplier: 1 })] : [],
          by_account: [], by_key: [], daily: [],
          pricing: { builtin_count: 14, override_count: 0, overrides: {},
            multipliers: active ? { 'claude-sonnet-4-5': 2 } : {} },
        });
        const withMult = gatewayUsage(mkState(true));
        const plain = gatewayUsage(mkState(false));
        const plainModelOnly = gatewayUsage(Object.assign(mkState(false), {
          by_model: [mk({ cost: 3, base_cost: 3, multiplier: 1 })],
        }));
        const count = (s, sub) => s.split(sub).length - 1;

        const saved = [], toasts = [];
        globalThis.API = { saveGatewayPricing: async (body) => { saved.push(body); } };
        globalThis.withLoading = async (_btn, fn) => { await fn(); };
        globalThis.toast = (msg) => { toasts.push(msg); };
        globalThis.render = async () => {};
        globalThis.current = 'gateway';
        let fields = {};
        document.getElementById = id => (id in fields ? { value: fields[id] } : null);

        fields = { 'gw-price-json': '{"local": {"input": 2}}', 'gw-mult-json': '{"local": 0}' };
        await savePriceOverrides(null);
        fields = { 'gw-price-json': '{"local": {"input": 2}}', 'gw-mult-json': '{bad json' };
        await savePriceOverrides(null);
        fields = { 'gw-price-json': '{"local": {"input": 2}}', 'gw-mult-json': '[0.5]' };
        await savePriceOverrides(null);
        fields = { 'gw-price-json': '{"local": {"input": 2}}' };
        await savePriceOverrides(null);

        return { withMult, plain, plainModelOnly, saved, toasts,
          multCount: count(withMult, 'title="积分倍率">×2</small>'),
          appliedCount: count(withMult, '>倍率已计</small>') };
      })()
    ''')
    assert out["multCount"] == 1, out["multCount"]
    assert out["appliedCount"] == 1, out["appliedCount"]
    assert "含积分倍率" in out["withMult"] and 'id="gw-mult-json"' in out["withMult"]
    assert '&quot;claude-sonnet-4-5&quot;: 2' in out["withMult"]
    assert 'title="积分倍率">' not in out["plainModelOnly"]
    assert "倍率已计" not in out["plainModelOnly"] and "含积分倍率" not in out["plain"]
    assert len(out["saved"]) == 2, out["saved"]
    assert out["saved"][0] == {"prices": {"local": {"input": 2}}, "multipliers": {"local": 0}}
    assert out["saved"][1] == {"prices": {"local": {"input": 2}}}
    assert sum("积分倍率不是合法 JSON" in m for m in out["toasts"]) == 1
    assert sum("积分倍率要是一个 JSON 对象" in m for m in out["toasts"]) == 1
