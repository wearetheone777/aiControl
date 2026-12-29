"""一键诊断面板页（2026-12-29）：把只读接口 GET /api/diagnostics/overview 接成面板入口，先红后绿。

页面在 frontend/dist/js/pages/diagnostics.js（零构建原生 JS），入口登记在 index.html 的侧栏导航
与 app.js 的 PAGES / ACT，取数口子在 api.js 的 diagnosticsOverview。这里用 node + vm 真跑页面文件
（i18n 字典 / 词条表 / ui.js 的 fmtRel / esc / tag 按真实加载顺序进去），不连后端、不碰真实数据目录。

五条用例对应任务书：
  ① 入口可打开且生成一次（导航 + PAGES + ACT + 脚本 ?v=，页面函数真取一次接口，默认 7 天）；
  ② 五块三态渲染正确，**未知不当作正常**（data-status 属性、徽标文案、未知块不给「正常」）；
  ③ 「复制 Markdown」写进 clipboard 并给成功提示，浏览器拒绝时给失败提示；
  ④ 未知 i18n code / 未知状态码 / 未知块 key 一律走兜底，不把 code 丢给用户，新增文案中英齐全；
  ⑤ 无数据（后端没给任何一块）时页面写「未运行」，不是空白。

另加两条：⑥ 演练「降级通过 · 无法校 sha256」的限定语原样显示；⑦ 结构化文本里像令牌的长串被抹掉。

反向验证：把 ② 里「认不出来的状态按未知」改成「按正常」，② 必红（本轮实跑过，见汇报）。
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

# 加载顺序与 index.html 一致（api.js 不加载：页面只在调用时才用 API，用例里自己桩掉）
PAGE_LOAD = "i18n-en.js,i18n.js,icons.js,ui.js,labels.js,pages/diagnostics.js"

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


def run_node(tmp_path, body, fixture):
    if NODE is None:
        pytest.skip("没装 node：页面函数是 JS，跑不了")
    fx = tmp_path / "fixture.json"
    fx.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx),
           "FE_BODY": str(bodyf), "FE_LOAD": PAGE_LOAD}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8",
                         timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


# ---------------------------------------------------------------- fixture
# 一份 GET /api/diagnostics/overview 的真实响应形状（doctor_report.collect 的字段同名）：
# 五块各一句结论 + 若干明细 + 一句下一步；签到 ok，凭据 / 作业 attention，演练 / 性能 unknown。
MARKDOWN = """# 一键诊断（近 7 天｜2026-12-29T09:30:00）

总览：5 块里正常 1、需关注 2、未知 2；退出码 1

## 1. 凭据 · 需关注
未读告警 2 条；当前需处理 1 项（登录失效 1、凭据已失效 0、续期失败 0、即将到期 0）
- 主号（WorkBuddy）：登录失效，访问令牌已过期 → 下一步：打开官方客户端重新登录这个账号
下一步：打开官方客户端重新登录这个账号

## 2. 签到 · 正常
近 7 天 1 条记录：成功 1、失败 0（其中需人工 0、未识别 0）；成功率 100.0%
下一步：无需处理

## 3. 备份演练 · 未知
演练状态未知：台账里还没有任何结论（没演练过 ≠ 备份可用）
- backup_drill_runs 里没有记录：手动演练与每日演练都没跑过
下一步：先跑一次演练：python -m app.tools.backup_drill <备份文件>

## 4. 作业调度 · 需关注
共 3 个作业：从未运行 0 个、需关注 1 个
- · 凭据巡检：连续失败 3 次
下一步：到面板「作业」页看那次失败的原因再重试

## 5. 性能 · 未知
2/2 个接口没取到耗时：未知（不是慢，也不是快）
- /api/accounts：未取到耗时（TimeoutError，预算 150 ms）
下一步：确认服务能起来 / 鉴权配置正常，再跑一次 doctor
"""

TOKEN = "ghp_9f8e7d6c5b4a39281706f5e4d3c2b1a0987654"


def block(key, label, status, status_text, summary, lines, next_step):
    return {"key": key, "label": label, "status": status, "status_text": status_text,
            "summary": summary, "lines": lines, "next_step": next_step, "stats": {}, "error": ""}


BLOCKS = [
    block("credential", "凭据", "attention", "需关注",
          "未读告警 2 条；当前需处理 1 项（登录失效 1、凭据已失效 0、续期失败 0、即将到期 0）",
          ["主号（WorkBuddy）：登录失效，访问令牌已过期 → 下一步：打开官方客户端重新登录这个账号"],
          "打开官方客户端重新登录这个账号"),
    block("checkin", "签到", "ok", "正常",
          "近 7 天 1 条记录：成功 1、失败 0（其中需人工 0、未识别 0）；成功率 100.0%",
          ["失败根因：窗口内没有失败记录"], "无需处理"),
    block("drill", "备份演练", "unknown", "未知",
          "演练状态未知：台账里还没有任何结论（没演练过 ≠ 备份可用）",
          ["backup_drill_runs 里没有记录：手动演练与每日演练都没跑过"],
          "先跑一次演练：python -m app.tools.backup_drill <备份文件>"),
    block("jobs", "作业调度", "attention", "需关注",
          "共 3 个作业：从未运行 0 个、需关注 1 个", ["· 凭据巡检：连续失败 3 次"],
          "到面板「作业」页看那次失败的原因再重试"),
    block("perf", "性能", "unknown", "未知",
          "2/2 个接口没取到耗时：未知（不是慢，也不是快）",
          ["/api/accounts：未取到耗时（TimeoutError，预算 150 ms）"],
          "确认服务能起来 / 鉴权配置正常，再跑一次 doctor"),
]

PAYLOAD = {
    "markdown": MARKDOWN, "generated_at": "2026-12-29T09:30:00", "days": 7,
    "counts": {"ok": 1, "attention": 2, "unknown": 2},
    "overall": "5 块里正常 1、需关注 2、未知 2", "exit_code": 1,
    "report": {"generated_at": "2026-12-29T09:30:00", "days": 7,
               "window": {"from": "2026-12-23", "to": "2026-12-29"},
               "blocks": BLOCKS, "failed_blocks": [],
               "counts": {"ok": 1, "attention": 2, "unknown": 2},
               "overall": "5 块里正常 1、需关注 2、未知 2", "exit_code": 1},
}

# 演练降级：结论是「降级通过」，限定语必须一起显示
DEGRADED = json.loads(json.dumps(PAYLOAD, ensure_ascii=False))
DEGRADED["report"]["blocks"][2] = block(
    "drill", "备份演练", "attention", "需关注", "最近一次结论：降级通过，距今 4 天",
    ["最近一次演练：2026-12-29T05:30:00（距今 4 天）",
     "降级通过：无法校 sha256 —— 这份备份没有 manifest（直接拷贝的 sqlite 库），只能做 integrity_check + 逐表对账"],
    "改用带 manifest 的信封备份，才能校 sha256（这次只验了行数与完整性）")

# 安全用例：明细里混进像令牌的长串（真实后端已脱敏，这里验证前端不会额外暴露）
UNSAFE = json.loads(json.dumps(PAYLOAD, ensure_ascii=False))
UNSAFE["report"]["blocks"][0]["lines"] = [
    "主号（WorkBuddy）：鉴权失败 Authorization: Bearer " + TOKEN + "，凭据文件 /home/zhou/.aiControl/credentials.json"]

# 无数据：后端没给任何一块（还没跑过 / 服务刚起来）
EMPTY = {"markdown": "", "generated_at": "", "days": 7, "counts": {}, "overall": "", "exit_code": 2,
         "report": {"generated_at": "", "days": 7, "blocks": [], "failed_blocks": [],
                    "counts": {}, "overall": "", "exit_code": 2}}

# 后端以后多出第四种状态码（或老库里的脏值）：认不出来的一律未知，不能当正常
FUTURE = json.loads(json.dumps(PAYLOAD, ensure_ascii=False))
FUTURE["report"]["blocks"][4] = block("perf", "性能", "future_status", "未来状态",
                                      "这块后端给了没见过的状态码", ["2/2 个接口没取到耗时"], "再跑一次 doctor")

FIXTURE = {"payload": PAYLOAD, "degraded": DEGRADED, "unsafe": UNSAFE, "empty": EMPTY,
           "future": FUTURE}

STUB = """
  globalThis.__calls = [];
  globalThis.API = { diagnosticsOverview: async (params) => {
    __calls.push(params);
    if (globalThis.__pick === 'empty') return fixture.empty;
    if (globalThis.__pick === 'unsafe') return fixture.unsafe;
    if (globalThis.__pick === 'degraded') return fixture.degraded;
    if (globalThis.__pick === 'future') return fixture.future;
    return fixture.payload;
  }};
"""


def plain(html):
    return re.sub(r"<[^>]+>", " ", html)


# ================================================================ ① 入口 + 生成一次
@needs_node
def test_entry_registered_and_generates_once(tmp_path):
    app = (DIST / "js" / "app.js").read_text("utf-8")
    html = (DIST / "index.html").read_text("utf-8")
    api = (DIST / "js" / "api.js").read_text("utf-8")
    assert re.search(r"diagnostics:\s*\['[^']+',\s*'[^']*',\s*pageDiagnostics", app), \
        "app.js 的 PAGES 里要有 diagnostics 页，并且指向 pageDiagnostics"
    for act in ("doc-days", "doc-refresh", "doc-copy"):
        assert "'%s'" % act in app, "app.js 的动作表要接上切窗口 / 重新诊断 / 复制（%s）" % act
    assert 'data-page="diagnostics"' in html, "侧栏导航里要有「一键诊断」入口"
    assert re.search(r'src="/js/pages/diagnostics\.js\?v=[0-9a-f]{8}"', html), \
        "index.html 要按内容指纹加载页面脚本"
    assert "/api/diagnostics/overview" in api, "api.js 要有只读取数口子"

    out = run_node(tmp_path, STUB + r"""
      const page = await pageDiagnostics();
      return { html: page.html, calls: __calls, hasAfter: typeof page.after,
               blocks: (page.html.match(/data-role="doc-block"/g) || []).length };
    """, FIXTURE)
    assert out["calls"] == [{"days": 7}]          # 点开就生成一次，默认 7 天窗口
    assert out["hasAfter"] == "function"
    assert out["blocks"] == 5, "五块都要有卡片"
    assert "一键诊断" in out["html"]


# ================================================================ ② 五块三态，未知不当正常
@needs_node
def test_five_blocks_three_states_and_unknown_is_not_ok(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const page = await pageDiagnostics();
      // 只保留卡片区（原始 Markdown 面板里也有「正常」这类字，不能拿来判块的状态）
      const html = page.html.split('<details class="doc-raw"')[0];
      const rows = [...html.matchAll(/data-role="doc-block" data-key="([a-z]+)" data-status="([a-z]+)"/g)]
        .map(m => [m[1], m[2]]);
      // 每块的徽标：data-status + 文案（这就是「这块是正常 / 需关注 / 未知」的唯一出处）
      const badges = {};
      for (const part of html.split('data-role="doc-block"').slice(1)) {
        const key = /data-key="([a-z]+)"/.exec(part)[1];
        const badge = /data-role="doc-status" data-status="([a-z]+)">([\s\S]*?)<\/span>/.exec(part);
        const summary = /data-role="doc-summary"[^>]*>([\s\S]*?)<\/p>/.exec(part);
        const next = /data-role="doc-next"[^>]*>([\s\S]*?)<\/small>/.exec(part);
        badges[key] = { status: badge ? badge[1] : null,
                        text: badge ? badge[2].replace(/<[^>]+>/g, ' ').trim() : '',
                        summary: summary ? summary[1].replace(/<[^>]+>/g, ' ').trim() : '',
                        next: next ? next[1].replace(/<[^>]+>/g, ' ').trim() : '' };
      }
      const counts = [...html.matchAll(/data-role="doc-count" data-status="([a-z]+)"[^>]*>([\s\S]*?)<\/span><b>(\d+)<\/b>/g)]
        .map(m => [m[1], m[2].replace(/<[^>]+>/g, ' ').trim(), m[3]]);
      return { rows, counts, badges, text: html.replace(/<[^>]+>/g, ' ') };
    """, FIXTURE)

    assert out["rows"] == [["credential", "attention"], ["checkin", "ok"], ["drill", "unknown"],
                           ["jobs", "attention"], ["perf", "unknown"]]
    assert out["counts"] == [["ok", "正常", "1"], ["attention", "需关注", "2"], ["unknown", "未知", "2"]]
    badges = out["badges"]
    # ok 块才是「正常」
    assert badges["checkin"]["status"] == "ok" and badges["checkin"]["text"] == "正常"
    assert badges["credential"]["status"] == "attention" and badges["credential"]["text"] == "需关注"
    assert badges["jobs"]["status"] == "attention" and badges["jobs"]["text"] == "需关注"
    # 未知块：data-status 与徽标文案都是未知，绝不写成「正常」
    for key in ("drill", "perf"):
        assert badges[key]["status"] == "unknown", badges[key]
        assert badges[key]["text"] == "未知", "%s 的徽标必须是「未知」：%r" % (key, badges[key]["text"])
        assert badges[key]["text"] != "正常"
    # 每块都给「下一步」，未知块也不例外
    for key in ("drill", "perf", "checkin"):
        assert badges[key]["next"].startswith("下一步："), (key, badges[key]["next"])

    # 认不出来的状态码：同样是未知（徽标「未知状态」），不是正常、也不是失败
    future = run_node(tmp_path, STUB + r"""
      globalThis.__pick = 'future';
      const page = await pageDiagnostics();
      const html = page.html.split('<details class="doc-raw"')[0];
      const part = html.split('data-role="doc-block"').slice(1).find(p => p.indexOf('data-key="perf"') >= 0);
      const badge = /data-role="doc-status" data-status="([a-z]+)">([\s\S]*?)<\/span>/.exec(part);
      const row = /data-role="doc-block" data-key="perf" data-status="([a-z]+)"/.exec(html);
      return { attr: row ? row[1] : null, status: badge ? badge[1] : null,
               text: badge ? badge[2].replace(/<[^>]+>/g, ' ').trim() : '' };
    """, FIXTURE)
    assert future["attr"] == "unknown" and future["status"] == "unknown", future
    assert future["text"] == "未知状态", future            # 不把原始 code 丢给用户，也不当正常


# ================================================================ ③ 复制
@needs_node
def test_copy_writes_clipboard_and_toasts(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const clip = [];
      const toasts = [];
      navigator.clipboard = { writeText: async (t) => { clip.push(t); } };
      globalThis.toast = (msg, type) => { toasts.push([msg, type || 'ok']); };
      await pageDiagnostics();
      const ok = await docCopyMarkdown();
      const good = toasts.slice();
      navigator.clipboard = { writeText: async () => { throw new Error('denied'); } };
      const bad = await docCopyMarkdown();
      return { ok, bad, clip, good, failed: toasts.slice() };
    """, FIXTURE)
    assert out["ok"] is True
    assert out["clip"] == [MARKDOWN], "复制的就是与 CLI 同一份的 Markdown"
    assert out["good"] == [["已复制 Markdown，可以直接粘贴", "ok"]]
    assert out["bad"] is False
    assert out["failed"][-1] == ["浏览器不允许复制，请在文本框里手动全选复制", "err"]


# ================================================================ ④ 未知 code 兜底 + 中英词条
@needs_node
def test_unknown_codes_fall_back_and_bilingual(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      const { t } = window.AIC_I18N_CORE;
      return {
        missing: window.I18N.text('doc_no_such_code_at_all'),
        status: docStatusTag('future_status').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim(),
        statusAttr: /data-status="([a-z]+)"/.exec(docStatusTag('future_status'))[1],
        emptyStatus: docStatusTag(''.replace('', '')).replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim(),
        blockLabel: docBlockLabel('future_block', '后端自己给的说法'),
        days: docDaysKey('abc'),
        en: {
          title: t('一键诊断'),
          refresh: t('重新诊断'),
          sub: t('凭据 / 签到 / 备份演练 / 作业 / 性能五块合成一条结论，可复制成 Markdown'),
          drill: t('备份演练'),
          perf: t('性能'),
          missing: t('这块没有结论（未知）'),
          empty: t('未运行：还没有生成过诊断'),
          emptyHint: t('点「重新诊断」跑一次凭据 / 签到 / 备份演练 / 作业 / 性能五块检查。'),
          copyEmpty: t('还没有诊断结果：先点「重新诊断」跑一次'),
          hint: t('与命令行 python -m app.tools.doctor 同一份文本，原样可粘贴'),
          next: t('下一步：打开官方客户端重新登录这个账号'),
          failed: t('诊断生成失败：TimeoutError'),
        },
      };
    """, FIXTURE)
    assert out["missing"] == ""                    # 没登记的 code 给空串，不把 code 丢给用户
    assert "未知状态" in out["status"] and "future_status" not in out["status"]
    assert out["statusAttr"] == "unknown"          # 认不出来的状态归未知，不是正常
    assert "未知" in out["emptyStatus"]
    assert out["blockLabel"] == "后端自己给的说法"   # 没登记的块名回落到后端说法
    assert out["days"] == "7"

    en = out["en"]
    assert en["title"] == "One-click diagnosis"
    assert en["refresh"] == "Run diagnosis again"
    assert en["sub"].startswith("Credentials, check-ins")
    assert en["drill"] == "Backup drill"
    assert en["perf"] == "Performance"
    assert en["missing"] == "No verdict for this block (unknown)"
    assert en["empty"].startswith("Not run yet")
    assert en["emptyHint"].startswith("Click")
    assert en["copyEmpty"].startswith("No diagnosis result yet")
    assert en["hint"].startswith("Same text as python -m app.tools.doctor")
    assert en["next"].startswith("Next step: ")
    assert en["failed"].startswith("Failed to build the diagnosis: ")


# ================================================================ ⑤ 无数据 = 未运行
@needs_node
def test_empty_payload_says_not_run(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      globalThis.__pick = 'empty';
      const page = await pageDiagnostics();
      return { html: page.html, text: page.html.replace(/<[^>]+>/g, ' '),
               blocks: (page.html.match(/data-role="doc-block"/g) || []).length,
               empty: /data-role="doc-empty"/.test(page.html),
               refresh: /data-act="doc-refresh"/.test(page.html) };
    """, FIXTURE)
    assert out["blocks"] == 0
    assert out["empty"] is True and out["refresh"] is True
    assert "未运行" in out["text"], "没有数据要写「未运行」，不是空白页"
    assert out["text"].strip(), "页面不能是空的"


# ================================================================ ⑥ 降级通过的限定语
@needs_node
def test_degraded_drill_keeps_sha256_caveat(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      globalThis.__pick = 'degraded';
      const page = await pageDiagnostics();
      const html = page.html;
      const i = html.indexOf('data-key="drill"');
      return { block: html.slice(i, i + 1200).replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ') };
    """, FIXTURE)
    assert "降级通过" in out["block"]
    assert "无法校 sha256" in out["block"], "限定语必须跟着「降级通过」一起显示"


# ================================================================ ⑦ 令牌不外泄
@needs_node
def test_token_is_masked_in_blocks(tmp_path):
    out = run_node(tmp_path, STUB + r"""
      globalThis.__pick = 'unsafe';
      const page = await pageDiagnostics();
      return { text: page.html.replace(/<[^>]+>/g, ' '),
               masked: docMask('Authorization: Bearer ' + fixture_token),
               plain: docMask('主号（WorkBuddy）：鉴权失败') };
    """.replace("fixture_token", json.dumps(TOKEN)), FIXTURE)
    assert TOKEN not in out["text"]
    assert "credentials.json" not in out["text"]
    assert "主号（WorkBuddy）" in out["text"], "账号别名照常显示，脱敏不误伤"
    assert TOKEN not in out["masked"] and "***" in out["masked"]
    assert out["plain"] == "主号（WorkBuddy）：鉴权失败"
