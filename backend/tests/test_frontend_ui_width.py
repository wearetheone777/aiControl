"""真实界面验收（artifacts/ui-check-796d126）四处显示问题：先红后绿。

四处问题与钩子：

  ① 总览「积分到期」格只报「12 笔」，接口明明给了 unknown_accounts=7 / partial=true——
     部分账号没有到期数据时格子里要多一句「另有 N 个账号没有到期数据」；
  ② 通知历史「时间」列副标题写「旧记录未保存时间」，但那批 59 条是 status=skipped（一个渠道都没配、
     从未发送过），准确表述是「已跳过，无发送时间」/「未发送，无发送时间」，中英都要改；
  ③ 定时作业表在 1440 宽下溢出（.table-wrap client 1088 / scroll 1405），「上次结果」「连续失败」
     被推出可视区，横滚后作业名又滚走——需首列 sticky 冻结 + 列宽按百分比自适应；
  ④ 账号健康页「原因」列同宽下被裁出可视区（全域 td 是 nowrap）——这一列允许换行。

页面在 frontend/dist（零构建原生 JS）：总览 dashboard.js、通知历史 notify-history.js、作业 jobs.js、
账号健康 health.js。本文件一半用 node + vm 真跑页面函数（i18n 字典 / 词条表 / ui.js 的工具函数按真实
加载顺序进去），一半直接读 CSS / 页面源码断言布局规则。

反向验证：把 dashboard.js 里「另有 N 个账号没有到期数据」那句去掉，① 立刻变红（见任务汇报）。

数据目录 AICTRL_DATA_DIR=.testdata（本文件独占；不起后端，只用 node 跑 JS）。
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
CSS = DIST / "css" / "app.css"
PAGES = DIST / "js" / "pages"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")

DASH_LOAD = "i18n-en.js,i18n.js,icons.js,ui.js,labels.js,pages/dashboard.js"
NB_LOAD = "i18n-en.js,i18n.js,icons.js,ui.js,labels.js,pages/settings.js,pages/notify-history.js"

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


def run_node(tmp_path, body, fixture, load):
    if NODE is None:
        pytest.skip("没装 node：页面函数是 JS，跑不了")
    fx = tmp_path / "fixture.json"
    fx.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx), "FE_BODY": str(bodyf),
           "FE_LOAD": load}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8",
                         timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


# 四格里的另外三格给「正常」，只让到期格带上要验证的数字
HEALTH_CALM = {"counts": {"total": 4, "needs_attention": 0}, "accounts": []}
QUALITY_OK = {"summary": {"success_rate": 1.0, "failed": 0, "no_data": False}}
JOBS_CALM = {"summary": {"total": 2, "needs_attention": 0, "partial_count": 0},
             "jobs": [{"id": "report", "next_run": None}]}
# 接口真实形状：12 笔已知、7 个账号没有任何到期数据，total.partial = true
EXPIRY_PARTIAL = {"total": {"count": 12, "points": 3500, "unknown_count": 4,
                            "unknown_accounts": 7, "partial": True}}
EXPIRY_COMPLETE = {"total": {"count": 12, "points": 3500, "unknown_count": 0,
                             "unknown_accounts": 0, "partial": False}}
EXPIRY_NO_DATA = {"total": {"count": 0, "points": 0, "unknown_count": 0,
                            "unknown_accounts": 2, "partial": True}}

_CELL_SPLIT = '<button type="button" class="dh-cell'


def _cell_seg(html, key):
    for seg in html.split(_CELL_SPLIT)[1:]:
        if 'data-key="' + key + '"' in seg:
            return seg.split("</button>")[0]
    return ""


# ================================================================ ① 到期格补「另有 N 个账号没有到期数据」
@needs_node
def test_expiry_cell_admits_accounts_without_expiry_data(tmp_path):
    out = run_node(tmp_path, r"""
      const model = dashHealthModel({ health: fixture.health, quality: fixture.quality,
        expiry: fixture.expiry, jobs: fixture.jobs, errors: {} }, fixture.now);
      const html = dashHealthCardHtml(model);
      return { html, cell: model.cells[2], seg: (() => {
        for (const seg of html.split('<button type="button" class="dh-cell').slice(1)) {
          if (!seg.includes('data-key="expiry"')) continue;
          return seg.split('</button>')[0];
        }
        return '';
      })() };
    """, {"now": 1798000000000, "health": HEALTH_CALM, "quality": QUALITY_OK,
          "jobs": JOBS_CALM, "expiry": EXPIRY_PARTIAL}, DASH_LOAD)
    seg = out["seg"]
    assert "12 笔" in seg, seg                       # 已知的 12 笔照旧说
    assert "另有 7 个账号没有到期数据" in seg, seg      # 但不能再把 7 个无数据账号咽下去
    assert out["cell"]["extra"] == "另有 7 个账号没有到期数据", out["cell"]


# ================================================================ ② 时间列副标题说清「没发过就没时间」
@needs_node
def test_notify_time_note_says_never_sent_instead_of_lost(tmp_path):
    out = run_node(tmp_path, r"""
      const rows = {
        skipped: { id: 1, status: 'skipped', channel: 'none', sent_at: null, reason: '没有配置通知渠道' },
        pending: { id: 2, status: 'pending', channel: 'wecom', sent_at: null, reason: '等渠道' },
        failed: { id: 3, status: 'failed', channel: 'wecom', sent_at: null, reason: '渠道回了 400' },
        sent: { id: 4, status: 'sent', channel: 'wecom', sent_at: '2026-12-28T09:30:00' },
      };
      const cells = {};
      for (const k of Object.keys(rows)) cells[k] = nbTimeHtml(rows[k]);
      return { cells, en: {
        skipped: window.AIC_I18N_CORE.t('已跳过，无发送时间'),
        unsent: window.AIC_I18N_CORE.t('未发送，无发送时间'),
        old: window.AIC_I18N_CORE.t('旧记录未保存时间'),
      } };
    """, {}, NB_LOAD)
    cells = out["cells"]
    assert "旧记录未保存时间" not in cells["skipped"], cells["skipped"]
    assert "已跳过，无发送时间" in cells["skipped"], cells["skipped"]
    assert "未发送，无发送时间" in cells["pending"], cells["pending"]
    assert "未发送，无发送时间" in cells["failed"], cells["failed"]
    # 送达的行走 fmtRel，没有副标题
    assert "nb-time-note" not in cells["sent"], cells["sent"]
    # 没时间仍然是「未知」，绝不编一个时刻顶上
    for key in ("skipped", "pending", "failed"):
        assert "未知" in cells[key], cells[key]
        assert not re.search(r"\d{1,2}:\d{2}", cells[key]), cells[key]
    en = out["en"]
    assert en["skipped"] == "Skipped: never sent, no send time", en
    assert en["unsent"] == "Never sent, no send time", en
    assert en["old"] == "旧记录未保存时间", en          # 旧文案已从字典里撤掉，不再有英文


# ================================================================ ③ 作业表 1440 宽下四列可见 + 首列冻结
def test_jobs_table_freezes_first_column_and_fits_four_columns():
    src = (PAGES / "jobs.js").read_text(encoding="utf-8")
    assert 'class="jobs-table"' in src, "作业表要能单独定位；全域 table 不能跟着改"
    cols = re.findall(r'<col class="(jobs-c-\w+)">', src)
    assert cols == ["jobs-c-job", "jobs-c-schedule", "jobs-c-next", "jobs-c-last", "jobs-c-streak"], cols

    css = CSS.read_text(encoding="utf-8")
    rule = re.search(r"\.jobs-table\{([^}]*)\}", css)
    assert rule, "缺少作业表的表格规则"
    body = rule.group(1).replace(" ", "")
    assert "table-layout:fixed" in body, body          # 固定布局：列宽按百分比分，表宽恒等于容器
    # 宽屏恒等于容器；窄屏（< 720）才让首列 sticky 真的起作用——所以下限要远小于 1440 的 1098
    assert "min-width:720px" in body, body

    widths = dict(re.findall(r"\.jobs-table col\.(jobs-c-[\w-]+)\{width:\s*(\d+)%\}", css))
    assert set(widths) == set(cols), widths
    assert sum(int(v) for v in widths.values()) == 100, widths
    for key in ("jobs-c-schedule", "jobs-c-next", "jobs-c-last", "jobs-c-streak"):
        assert int(widths[key]) >= 14, (key, widths)

    # 单元格允许换行（否则固定布局下文字只会被裁掉），首列 sticky 冻结且有不透明底色
    wrap = re.search(r"\.jobs-table th,\.jobs-table td\{([^}]*)\}", css)
    assert wrap and "white-space:normal" in wrap.group(1).replace(" ", ""), wrap and wrap.group(1)
    sticky = re.search(r"\.jobs-table th:first-child,\.jobs-table td:first-child\{([^}]*)\}", css)
    assert sticky, "首列没有冻结规则：横滚后作业名会跟着滚走"
    sbody = sticky.group(1).replace(" ", "")
    assert "position:sticky" in sbody and "left:0" in sbody, sbody
    assert "background:var(--surface)" in sbody, sbody   # 不透明底色，横滚时内容不会透出来


# ================================================================ ④ 账号健康「原因」列有独立类名且可换行
def test_health_reason_column_is_named_and_wraps():
    src = (PAGES / "health.js").read_text(encoding="utf-8")
    assert src.count('class="hlth-reason-cell"') == 2, "表头与单元格都要带这个类名"
    assert '<th class="hlth-reason-cell">' in src
    assert '<td class="hlth-reason-cell">' in src

    css = CSS.read_text(encoding="utf-8")
    wrap = re.search(r"\.hlth-table th,\.hlth-table td\{([^}]*)\}", css)
    assert wrap and "white-space:normal" in wrap.group(1).replace(" ", ""), wrap and wrap.group(1)
    cell = re.search(r"\.hlth-table td\.hlth-reason-cell\{([^}]*)\}", css)
    assert cell, "原因列没有单独规则"
    cbody = cell.group(1)
    assert "white-space:normal" in cbody.replace(" ", ""), cbody
    assert re.search(r"min-width:\s*\d+px", cbody), cbody      # 给个下限，别被挤成一字一行
    assert "overflow-wrap:anywhere" in cbody.replace(" ", ""), cbody
    head = re.search(r"\.hlth-table th\.hlth-reason-cell\{([^}]*)\}", css)
    assert head and re.search(r"min-width:\s*\d+px", head.group(1)), head and head.group(1)


# ================================================================ ⑤ 没有数据仍然是「未知」，不是 0
@needs_node
def test_expiry_cell_stays_unknown_when_no_data(tmp_path):
    out = run_node(tmp_path, r"""
      const one = (expiry) => {
        const model = dashHealthModel({ health: fixture.health, quality: fixture.quality,
          expiry, jobs: fixture.jobs, errors: {} }, fixture.now);
        return { cell: model.cells[2], html: dashHealthCardHtml(model) };
      };
      return { noData: one(fixture.noData), complete: one(fixture.complete) };
    """, {"now": 1798000000000, "health": HEALTH_CALM, "quality": QUALITY_OK,
          "jobs": JOBS_CALM, "noData": EXPIRY_NO_DATA, "complete": EXPIRY_COMPLETE}, DASH_LOAD)
    no_data = out["noData"]
    assert no_data["cell"]["value"] == "未知", no_data          # 一个账号都没有到期数据：未知，不是 0 笔
    assert "2 个账号没有到期数据" in no_data["html"]
    assert "0 笔" not in no_data["html"] and "0 积分" not in no_data["html"]
    assert "另有" not in no_data["html"], "没有额外账号时不该多出一句提示"
    # 全部账号都有到期数据：不出现「另有」
    complete = out["complete"]
    assert "另有" not in complete["html"], complete["html"]
    assert complete["cell"]["extra"] == "", complete["cell"]
