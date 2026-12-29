"""中英双语逐页验收拓出的前端残留（2026-12-29，ui-residue 批）。

逐页验收在英文界面看到五处残留，本文件用**真页面渲染**（node + vm 真跑 settings.js / health.js 的页面函数）
把它们钉死，口径如下：

1. 模板字符串里的 JS 行注释会被当正文渲染（settings.js 三处：定时自动备份 / 云端同步 / 诊断包）。
   这里既扫全量前端 JS 源（模板正文里出现 `// TODO 式` 注释即失败），也真渲染设置页断言页面上没有这种行；
2. 备份占用把同一个数值写了两遍（`20.2 MB（20.2 MB）`）：人类可读体积后面跟的必须是**另一个口径**（精确字节数）；
3. 凭据到期提前量已在后端合入（全局 + 平台覆盖），设置页要显示生效值：全局几小时 + 被覆盖的平台，
   没有覆盖时写「未单独设置」——取数只用 services/cred_lead_hours.describe()，前端不重算；
4. 英文界面残留中文：备份占用的分组名（手工文件 / 安全快照）、常驻作业名 cred_weekly、
   日报预览里被正则翻坏的「午间补跑 + expires检查」与原始 key「newcomer_tasks」；
5. 周报历史下拉没有存档时不能什么都不显示，要说明「还没有存档，周一 09:00 自动生成」。

数据目录一律 .testdata（绝对路径），只读本工作树，不碰用户真实 backend/data。
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ["AICTRL_DATA_DIR"] = str(_HERE / ".testdata")          # 绝对路径：任务纪律要求
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from app.services import daily_report_text as dtext  # noqa: E402
from app.services import doctor_text  # noqa: E402
from app.services.report_text import render  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
JS = DIST / "js"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")
CJK = re.compile(r"[\u4e00-\u9fff]")


# ==================================================================== ① 模板正文里的 JS 行注释

def template_comment_hits(src: str):
    """模板字符串**正文**里出现的 `// …`：[(行号, 片段)]。

    JS 里写在反引号中间的行内注释不是注释，是页面文字——引擎不管，浏览器原样渲染。
    这里逐字符走一遍（代码 / 单引号 / 双引号 / 正则与除号不管 / 模板正文 / 模板里的 ${} 表达式），
    只报「模板正文里 // 后面还有内容」的位置；`https://` 这种协议前缀不算。
    """
    hits = []
    i, n, line = 0, len(src), 1
    frames = [{"kind": "code", "brace": 0}]
    while i < n:
        ch = src[i]
        frame = frames[-1]
        if frame["kind"] == "tpl":
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                frames.pop()
                i += 1
                continue
            if ch == "$" and i + 1 < n and src[i + 1] == "{":
                frames.append({"kind": "code", "brace": 0})
                i += 2
                continue
            if ch == "\n":
                line += 1
                i += 1
                continue
            if ch == "/" and i + 1 < n and src[i + 1] == "/":
                j = src.find("\n", i)
                j = n if j < 0 else j
                snippet = src[i:j].strip()
                before = src[max(0, i - 1):i]
                if before != ":":                       # 跳过 https:// 这类
                    hits.append((line, snippet))
                i = j
                continue
            i += 1
            continue
        # ---- 代码区
        if ch == "`":
            frames.append({"kind": "tpl"})
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            i += 1
            while i < n:
                if src[i] == "\\":
                    i += 2
                    continue
                if src[i] == quote:
                    i += 1
                    break
                if src[i] == "\n":
                    line += 1
                i += 1
            continue
        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if ch == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            end = n if j < 0 else j + 2
            line += src.count("\n", i, end)
            i = end
            continue
        if ch == "{":
            frame["brace"] += 1
        elif ch == "}":
            if frame["brace"] == 0 and len(frames) > 1:
                frames.pop()
            else:
                frame["brace"] = max(0, frame["brace"] - 1)
        elif ch == "\n":
            line += 1
        i += 1
    return hits


def test_no_js_comment_text_inside_template_literals():
    """全量扫：模板字符串正文里不许有 `// …`（会被渲染成正文）。"""
    bad = []
    for path in sorted(JS.rglob("*.js")):
        for line, snippet in template_comment_hits(path.read_text(encoding="utf-8")):
            bad.append(f"frontend/dist/{path.relative_to(DIST).as_posix()}:{line}: {snippet}")
    assert not bad, "模板字符串正文里写了 JS 行注释，会原样渲染到页面上：\n" + "\n".join(bad)


def test_scanner_catches_the_old_bug_and_ignores_real_comments():
    """扫描器自身的正反例：老代码那种模板正文注释必被抓到；真正的 JS 注释与 https:// 不算。"""
    old = "function f(x) {\n  return `<div>\n    ${x ? 'a' : ''}   // 定时自动备份仅管理员可用\n  </div>`;\n}\n"
    hits = template_comment_hits(old)
    assert [h[1] for h in hits] == ["// 定时自动备份仅管理员可用"], hits

    clean = ("// 真注释：不报\n"
             "const url = 'https://example.com/a';   // 尾注释也不报\n"
             "const t = `正文里的 https://example.com 不算注释 ${a /* 表达式里的注释 */}\n`;\n")
    assert template_comment_hits(clean) == []


# ==================================================================== 页面渲染基座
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
  const fx = fixture.autoBackups || {};
  globalThis.API = {
    notifyConfig: async () => ({
      channels: [], event_groups: [{ key: 'checkin', name: '签到失败', hint: '签到没成功时提醒' }],
      events: { checkin: true }, expire_warn_days: 7, expire_critical_days: 3, cred_warn_days: 3,
      daily_report_time: '09:00', checkin_jitter_seconds: 0, proxy_group_cooldown_minutes: 30,
      inbound_secret_set: false, httpdns_enabled: false, httpdns_family: 'auto', httpdns_endpoint: '',
      cred_expiry_lead_hours: fx.lead_hours, cred_expiry_lead_effective: {
        default_hours: fx.lead_hours, default_source: 'global_setting', default_source_label: '全局设置',
        overrides: fx.lead_overrides || [], min_hours: 1, max_hours: 720, text: '按 72 小时阈值判定',
      },
    }),
    notifications: async () => [],
    actions: async () => ({ growth: { items: [], max_write_cap: 10, daily_write_cap: 3 } }),
    platforms: async () => [],
    customPlatforms: async () => [],
    capabilities: async () => null,
    storage: async () => null,
    proxies: async () => [],
    autoBackups: async () => ({ data: { files: [], keep: 14, days: 14, max_mb: 2048, dir: '',
      time: '', drill_time: '', occupancy: fx.occupancy } }),
    syncConfig: async () => ({ data: { backend: 'webdav', keep: 10 } }),
  };
  const html = await pageSettings();
  const segs = html.replace(/<[^>]+>/g, '\u0000').split('\u0000').map(s => s.trim()).filter(Boolean);
  const en = segs.map(t => (typeof I18N !== 'undefined' && I18N.t ? I18N.t(t) : t));
  return { html, segs, en };
'''

_SIMPLE = "<div><span>task</span></div>"


#: 6 份 / 21179514 字节 = 20.2 MB。老代码在后面又「（20.2 MB）」写了一遍同一个数值。
def _occupancy():
    return {
        "count": 6, "bytes": 21179514, "mb": 20.2, "dir": "C:/tmp/backups",
        "oldest_at": "2026-12-20T03:30:00", "newest_at": "2026-12-29T03:30:00",
        "keep_estimate": {"keep": 14, "bytes": 30000000, "count": 6, "avg_mb": 3.4},
        "legacy": {"count": 0, "bytes": 0},
        "groups": {
            "auto": {"key": "auto", "name": "自动备份", "count": 4, "bytes": 15000000,
                     "deletable": True, "oldest_at": "2026-12-20T03:30:00", "newest_at": "2026-12-29T03:30:00"},
            "manual": {"key": "manual", "name": "手工文件", "count": 1, "bytes": 5000000,
                       "deletable": False, "oldest_at": "2026-12-26T10:00:00", "newest_at": "2026-12-26T10:00:00"},
            "safety": {"key": "safety", "name": "安全快照", "count": 1, "bytes": 1179514,
                       "deletable": False, "oldest_at": "2026-12-28T09:00:00", "newest_at": "2026-12-28T09:00:00"},
        },
    }


def _settings(tmp_path, *, lead_hours=72, lead_overrides=None):
    return run_node(tmp_path, SETTINGS_LOAD, _SETTINGS_BODY, {
        "autoBackups": {"occupancy": _occupancy(), "lead_hours": lead_hours,
                        "lead_overrides": lead_overrides or []},
    })


@needs_node
def test_settings_page_never_shows_js_comments(tmp_path):
    """① 页面上不许出现 `// …` 这种被渲染成正文的注释（英文界面同一份模板，一并覆盖）。"""
    out = _settings(tmp_path, lead_overrides=[{"platform": "loomy", "platform_name": "Loomy", "hours": 168}])
    segs = out["segs"]
    leak = [s for s in segs if s.startswith("//")]
    assert not leak, f"页面正文里出现了 JS 行注释：{leak}"
    for text in ("定时自动备份仅管理员可用", "云端同步仅管理员可用", "诊断包的接口多用户下仅管理员"):
        assert text not in out["html"], f"模板里的注释「{text}」被渲染成了正文"


@needs_node
def test_backup_size_shows_two_different_measures(tmp_path):
    """② 备份占用：人类可读体积 + 精确字节数；不许把同一个数值写两遍。"""
    out = _settings(tmp_path)
    html = out["html"]
    assert "20.2 MB（20.2 MB）" not in html, "备份占用把同一个数值写了两遍"
    assert html.count("20.2 MB") == 1, f"20.2 MB 应该只出现一次（另一个口径是字节数）：{html.count('20.2 MB')}"
    assert "21179514 字节" in html, "括号里应该是精确字节数"


@needs_node
def test_settings_shows_cred_lead_hours_with_overrides(tmp_path):
    """③ 设置页显示提前量生效值：全局小时数 + 被覆盖的平台（取数用后端 describe()）。"""
    out = _settings(tmp_path, lead_hours=72,
                    lead_overrides=[{"platform": "loomy", "platform_name": "Loomy", "hours": 168},
                                    {"platform": "qwenwork", "platform_name": "ChatGPTQ", "hours": 24}])
    html = out["html"]
    assert "凭据到期预警提前量" in html, "设置页没有提前量这一行"
    assert "全局 72 小时" in html, "没有显示全局生效值"
    assert "Loomy 168 小时" in html and "ChatGPTQ 24 小时" in html, "没有列出被覆盖的平台"


@needs_node
def test_settings_says_not_set_when_no_override(tmp_path):
    """③ 无平台覆盖时写「未单独设置」，不是留空。"""
    out = _settings(tmp_path, lead_hours=48, lead_overrides=[])
    html = out["html"]
    assert "全局 48 小时" in html
    assert "未单独设置" in html, "没有平台覆盖时要明说「未单独设置」"


@needs_node
def test_english_settings_has_no_chinese_residue(tmp_path):
    """④ 英文界面：备份分组名与提前量那一行都翻成英文（按页面真实文本节点逐个翻）。"""
    out = _settings(tmp_path, lead_hours=72,
                    lead_overrides=[{"platform": "loomy", "platform_name": "Loomy", "hours": 168}])
    en = " | ".join(out["en"])
    assert "手工文件" not in en, f"英文界面还残留「手工文件」：{en}"
    assert "安全快照" not in en, f"英文界面还残留「安全快照」：{en}"
    assert "Files added by hand" in en and "Safety snapshots" in en, f"分组名的英文没补上：{en}"
    assert "Credential expiry alert lead time" in en, f"提前量那一行没翻：{en}"
    assert "Global 72 h" in en and "Loomy 168 h" in en, f"提前量数值没翻：{en}"


# ==================================================================== ④ 作业名 / 日报预览
@needs_node
def test_weekly_job_name_has_english(tmp_path):
    """作业名 cred_weekly：英文体检报告不能再直出作业 id。"""
    job = {"id": "cred_weekly"}
    zh = doctor_text.job_label(job, "zh")
    en = doctor_text.job_label(job, "en")
    assert zh == "凭据健康周报存档", zh
    assert en == "Credential health weekly archive", f"英文作业名漏了一条：{en}"
    assert not CJK.search(en), en
    # 面板侧（DOM 翻译）也要有同一句
    out = run_node(tmp_path, "i18n-en.js,i18n.js", "return { v: I18N.t('凭据健康周报存档') };")
    assert out["v"] == "Credential health weekly archive", out


def test_daily_upcoming_uses_english_name_for_seeded_task():
    """日报预览「等待补跑：{任务名}」：seed 的默认任务名给译名，英文正文不许带中文。"""
    name = "午间补跑 + 过期检查"
    node = dtext.build("daily.upcoming", what=dtext.msg("daily.upcoming.retry"),
                       name=name, name_en=dtext.task_en(name), stamp="12-29 22:10")
    zh = render(node, "zh")
    en = render(node, "en")
    assert zh == "等待补跑：午间补跑 + 过期检查 · 12-29 22:10", zh          # 中文一个字都不变
    assert en == "Waiting to retry: Midday catch-up run + expiry check · 12-29 22:10", en
    assert not CJK.search(en), en
    # 用户自己起的名字是数据：照原文，不机翻
    assert dtext.task_en("我的自定义任务") == "我的自定义任务"


def test_daily_todo_action_never_leaks_raw_key():
    """「newcomer_tasks not done:」：全 ASCII 的机器码被当成英文原文直出，要按码表给译名。"""
    assert dtext.name_en("新人任务", "newcomer_tasks", "") == "Newcomer tasks"
    node = dtext.build("daily.todo.action",
                       action="新人任务", action_en=dtext.name_en("新人任务", "newcomer_tasks", ""),
                       what=dtext.msg("daily.todo.action.failed"),
                       who=dtext.who("solo", "WorkBuddy"),
                       reason="库存不足", reason_en=dtext.data_en("库存不足"))
    en = render(node, "en")
    assert "newcomer_tasks" not in en, en
    assert not CJK.search(en), en
    assert en.startswith("Newcomer tasks not done:"), en


@needs_node
def test_report_preview_lines_are_not_half_translated(tmp_path):
    """日报预览是后端给的成品正文：英文界面只换正文来源，不能再被正则二次加工。

    老表现（验收截图上的原文）：后端给了英文成品，但行里还带着 seed 的中文任务名，DOM 层的正则
    「^(.*) 过期(.*)$」又把它改了一遍，于是出现「午间补跑 + expires检查」这种半翻。
    修法：预览行标 data-i18n-skip（成品正文是数据，不参与机器翻译）。
    """
    name = "午间补跑 + 过期检查"
    line_en = render(dtext.build("daily.upcoming", what=dtext.msg("daily.upcoming.retry"),
                                 name=name, name_en=dtext.task_en(name), stamp="12-29 22:10"), "en")
    line_zh = render(dtext.build("daily.upcoming", what=dtext.msg("daily.upcoming.retry"),
                                 name=name, name_en=dtext.task_en(name), stamp="12-29 22:10"), "zh")
    out = run_node(tmp_path, "i18n-en.js,i18n.js,pages/settings.js", r'''
      const realT = I18N.t;
      window.I18N = { lang: 'en', t: realT };
      const data = { title: fixture.zh_line, title_en: 'aiControl daily report · 12-29 Tue',
                     lines: [fixture.zh_line], lines_en: [fixture.line] };
      const lines = reportPreviewLines(data);
      const html = '<ul class="report-lines">'
        + lines.map(line => '<li data-i18n-skip>' + line + '</li>').join('') + '</ul>';
      // 按 DOM 翻译的真实口径：data-i18n-skip 里的文本节点不翻，其余照翻
      const skipped = [];
      const re = /<li data-i18n-skip>([\s\S]*?)<\/li>/g;
      let m;
      while ((m = re.exec(html))) skipped.push(m[1].trim());
      const segs = html.replace(/<[^>]+>/g, '\u0000').split('\u0000').map(s => s.trim()).filter(Boolean);
      const en = segs.map(s => (skipped.indexOf(s) >= 0 ? s : realT(s)));
      return { html, lines, en };
    ''', {"line": line_en, "zh_line": line_zh})
    assert out["lines"] == [line_en], out          # 英文界面取的是后端英文成品
    joined = " ".join(out["en"])
    assert "expires检查" not in joined, f"预览行又被正则翻坏了：{joined}"
    assert line_en in out["en"], out
    # 源码里那一行必须真的带 data-i18n-skip（否则上面这条 gag 就只是碰巧）
    src = (JS / "pages" / "settings.js").read_text(encoding="utf-8")
    assert "<li data-i18n-skip>${esc(line)}</li>" in src, "日报预览行没有标 data-i18n-skip"


# ==================================================================== ⑤ 周报历史下拉空存档
@needs_node
def test_weekly_history_empty_has_explanation(tmp_path):
    """没有存档时给一句说明，不留空白。"""
    out = run_node(tmp_path, "i18n-en.js,i18n.js,icons.js,ui.js,pages/health.js", r'''
      const zh = weeklyWeeksHtml([]);
      const realT = I18N.t;
      window.I18N = { lang: 'en', t: realT };
      const en = weeklyWeeksHtml([]);
      return { zh, en };
    ''')
    assert "还没有存档，周一 09:00 自动生成" in out["zh"], out["zh"]
    assert "No archive yet" in out["en"], out["en"]
    assert "还没有存档" not in out["en"], f"英文界面仍是中文：{out['en']}"


# ==================================================================== ⑥ 更新凭据弹窗第一段
ACCOUNTS_LOAD = "i18n-en.js,i18n.js,icons.js,ui.js,pages/accounts.js"

#: 中文原文逐字等于改动前 accounts.js 拼出来的三种整句（按 canUseHost / capOK('local_import') 组合）。
CRED_EDITOR_HINT = {
    "host": "已保存的凭据不会回显：在下面重新填写，或者用浏览器登录 / 本机客户端导入覆盖。保存会覆盖该账号已保存的凭据。",
    "browser": "已保存的凭据不会回显：在下面重新填写，或者用浏览器登录覆盖。保存会覆盖该账号已保存的凭据。",
    "plain": "已保存的凭据不会回显：在下面重新填写。保存会覆盖该账号已保存的凭据。",
}
CRED_EDITOR_EN = {
    "host": "Saved credentials are never shown: fill them in below, or overwrite them via browser login / import from the local client. Saving overwrites the credentials stored for this account.",
    "browser": "Saved credentials are never shown: fill them in below, or overwrite them via browser login. Saving overwrites the credentials stored for this account.",
    "plain": "Saved credentials are never shown: fill them in below. Saving overwrites the credentials stored for this account.",
}


def _credential_editor(tmp_path, *, host, local_import, lang):
    body = r'''
      globalThis.AUTH = { mode: fixture.host ? 'single' : 'multi' };
      globalThis.isAdmin = () => true;
      globalThis.canUseHost = () => Boolean(fixture.host);
      globalThis.capOK = () => Boolean(fixture.local_import);
      globalThis.API = { accounts: async () => [{ id: 38, alias: 'main', platform: 'minimax' }] };
      let captured = null;
      globalThis.openModal = (title, html) => { captured = { title, html }; };
      globalThis.loginOptionsBox = () => '';
      globalThis.credentialFields = () => '';
      globalThis.renderAddPlatform = () => {};
      globalThis.platformSummary = () => '';
      globalThis.proxySelect = () => '';
      globalThis.getPlatforms = async () => [];
      globalThis.getCapabilities = async () => null;
      const realT = I18N.t;
      await openCredentialEditor(38);
      const text = captured.html.replace(/<[^>]+>/g, '\u0000').split('\u0000')
        .map(s => s.trim()).filter(Boolean);
      // 按 DOM 翻译真实口径：en 下每个文字节点过一次 t()；zh 下保持原样
      const en = fixture.lang === 'en' ? text.map(s => realT(s)) : text;
      // 英文界面是 DOM 翻译后的 HTML（文字节点逐个替换），不是刚拼好的中文模板
      const node = { nodeValue: captured.html };
      const rendered = fixture.lang === 'en'
        ? captured.html.replace(/>[^<]+</g, m => '>' + realT(m.slice(1, -1)) + '<')
        : captured.html;
      return { html: rendered, text, en, first: en[0] };
    '''
    return run_node(tmp_path, ACCOUNTS_LOAD, body,
                    {"host": host, "local_import": local_import, "lang": lang})


@needs_node
@pytest.mark.parametrize("host,local_import,key", [
    (True, True, "host"),
    (True, False, "browser"),
    (False, True, "plain"),
])
def test_credential_editor_first_paragraph_bilingual(tmp_path, host, local_import, key):
    """⑥ 真跑 openCredentialEditor：中文逐字不变；英文整段无 CJK，且是完整英文而非半句拼接。"""
    zh = _credential_editor(tmp_path, host=host, local_import=local_import, lang="zh")
    en = _credential_editor(tmp_path, host=host, local_import=local_import, lang="en")
    assert zh["first"] == CRED_EDITOR_HINT[key], zh
    assert en["first"] == CRED_EDITOR_EN[key], en
    assert not CJK.search(en["first"]), f"英文凭据弹窗第一段还有中文：{en['first']}"
    assert "，或者用浏览器登录" not in en["html"], f"旧拼接片段漏进英文 HTML：{en['html']}"
    # 字典整句词条存在，且与页面实际渲染的中文原文一致
    src = (JS / "pages" / "accounts.js").read_text(encoding="utf-8")
    assert "aicText(hintCode)" in src, "页面仍在手工拼接中文半句"
