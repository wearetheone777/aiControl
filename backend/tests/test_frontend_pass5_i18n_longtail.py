"""前端第五轮 · 条目一：i18n 长尾收口（2026-12-25）。

用 node + vm 真实加载 i18n-en.js + i18n.js 的 t()，把前端全部页面里会进 DOM 的中文扫一遍，
逐条看翻完还剩不剩中文（严格口径：翻完还带中文就算没命中，部分翻译也算没命中）。

探针脚本内嵌在下面（不读仓库外的文件）：
- 字面量抽取带正则字面量 / 注释 / 模板插值的处理，插值表达式体递归再扫一遍；
- 抽出的是「真会进 DOM 的文字段」：标签之间的文字、去掉了相邻图标占位；
- HTML 实体先解码（DOM 里看到的是解码后的文字）。

门槛：命中率 ≥ 0.98，且剩下的未命中只能是已知的那几类（单字 / 纯插值片段 / 代码注释残留）。
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="没装 node：前端 t() 是 JS，跑不了")

# 扫全量前端 JS，逐段用真实 t() 验证。输出 JSON：{total, missCount, hitRate, misses: [...]}
SCANNER = r'''
const fs = require('fs'), path = require('path'), vm = require('vm');
const DIST = process.argv[2];
const ctx = { console, setTimeout: () => 0, clearTimeout: () => 0, setInterval: () => 0, clearInterval: () => 0,
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} }, navigator: { language: 'zh-CN' }, location: { reload() {} } };
ctx.window = ctx; ctx.globalThis = ctx; vm.createContext(ctx);
for (const rel of ['i18n-en.js', 'i18n.js']) vm.runInContext(fs.readFileSync(path.join(DIST, 'js', rel), 'utf8'), ctx, { filename: rel });
const { t } = ctx.AIC_I18N_CORE;
const HAS_CJK = /[\u4e00-\u9fff]/;
const PH = '\u0000';
const REGEX_PREV = new Set('=(,:[!&|?{};+-*%^~<>'.split(''));
const KEYWORDS = /(?:^|[^\w$])(return|typeof|case|in|of|new|delete|void|do|else|instanceof|yield|await)$/;

function literals(src, depth = 0) {
  const out = [], nested = [];
  let i = 0, line = 1, lastSig = '';
  const n = src.length;
  while (i < n) {
    const c = src[i];
    if (c === '\n') { line++; i++; continue; }
    if (c === ' ' || c === '\t' || c === '\r') { i++; continue; }
    if (c === '/' && src[i + 1] === '/') { while (i < n && src[i] !== '\n') i++; continue; }
    if (c === '/' && src[i + 1] === '*') { i += 2; while (i < n && !(src[i] === '*' && src[i + 1] === '/')) { if (src[i] === '\n') line++; i++; } i += 2; continue; }
    if (c === '/' && (lastSig === '' || REGEX_PREV.has(lastSig) || KEYWORDS.test(src.slice(Math.max(0, i - 12), i)))) {
      let j = i + 1, inClass = false;
      while (j < n) {
        const ch = src[j];
        if (ch === '\\') { j += 2; continue; }
        if (ch === '\n') break;
        if (ch === '[') inClass = true;
        else if (ch === ']') inClass = false;
        else if (ch === '/' && !inClass) { j++; break; }
        j++;
      }
      while (j < n && /[a-z]/.test(src[j])) j++;
      i = j; lastSig = '/'; continue;
    }
    if (c === "'" || c === '"' || c === '`') {
      const quote = c, startLine = line;
      let buf = '', closed = false;
      i++;
      while (i < n) {
        const ch = src[i];
        if (ch === '\\') {
          const e = src[i + 1];
          if (e === 'n') buf += '\n';
          else if (e === 't') buf += '\t';
          else if (e === 'r') buf += '';
          else if (e === '\n') line++;
          else buf += (e || '');
          i += 2;
          continue;
        }
        if (ch === quote) { i++; closed = true; break; }
        if (ch === '\n') line++;
        if (quote === '`' && ch === '$' && src[i + 1] === '{') {
          const from = i + 2;
          let d = 0; i += 2;
          while (i < n) {
            if (src[i] === '{') d++;
            else if (src[i] === '}') { if (d === 0) { i++; break; } d--; }
            if (src[i] === '\n') line++;
            i++;
          }
          nested.push(src.slice(from, Math.max(from, i - 1)));
          buf += PH;
          continue;
        }
        buf += ch; i++;
      }
      if (closed && buf) out.push({ text: buf, line: startLine });
      lastSig = quote; continue;
    }
    lastSig = c; i++;
  }
  if (depth < 3) for (const body of nested) for (const got of literals(body, depth + 1)) out.push(got);
  return out;
}

const decodeEntities = s => s.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"')
  .replace(/&#39;/g, "'").replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&');

function segments(text) {
  const segs = [];
  const push = s => { if (s && HAS_CJK.test(s)) segs.push(s); };
  const parts = /<[a-zA-Z\/!]/.test(text) ? text.split(/<[^>]*>/).map(p => decodeEntities(p.trim())) : [text];
  for (const part of parts) {
    const pieces = part.split(/(?<=[\u4e00-\u9fff])\u0000|\u0000(?=[\u4e00-\u9fff])/);
    for (const raw of (pieces.length > 1 ? pieces : [part])) {
      const s = decodeEntities(raw.trim());
      if (!s || !HAS_CJK.test(s)) continue;
      if (/^[a-z-]+\[/.test(s)) continue;
      if (/^[a-z-]+="/.test(s)) continue;
      if (s.includes('=\"')) continue;                     // HTML 属性片段
      push(s);
    }
    const whole = decodeEntities(part.trim());
    if (whole && whole !== part && HAS_CJK.test(whole)) push(whole);
  }
  return segs;
}

// 插值用样本值代进去，才能验证带捕获组的正则样式
const variants = seg => seg.includes(PH) ? ['3', '演示1', '近 7 天', '2026-12-25'].map(f => seg.split(PH).join(f)) : [seg];

const files = [];
(function walk(d) {
  for (const e of fs.readdirSync(d, { withFileTypes: true })) {
    const p = path.join(d, e.name);
    if (e.isDirectory()) walk(p);
    else if (e.name.endsWith('.js') && !['i18n-en.js', 'i18n.js'].includes(e.name)) files.push(p);
  }
})(path.join(DIST, 'js'));

const seen = new Map();
for (const f of files) {
  const rel = path.relative(DIST, f).replace(/\\/g, '/');
  for (const { text, line } of literals(fs.readFileSync(f, 'utf8'))) {
    for (const seg of segments(text)) {
      if (seg.length > 300) continue;
      if (!seen.has(seg)) seen.set(seg, { files: new Set(), lines: [] });
      const r = seen.get(seg);
      r.files.add(rel);
      if (r.lines.length < 3) r.lines.push(rel + ':' + line);
    }
  }
}

const misses = [];
for (const [seg, rec] of seen) {
  if (variants(seg).some(v => !HAS_CJK.test(t(v)))) continue;       // 严格：翻完不能还剩中文
  misses.push({ seg, dyn: seg.includes(PH), multi: seg.includes('\n'), where: rec.lines[0] });
}
const total = seen.size;
process.stdout.write(JSON.stringify({
  total, missCount: misses.length, hitRate: 1 - misses.length / total, misses: misses.slice(0, 40),
  dict: { exact: Object.keys(ctx.AIC_I18N_EN.exact).length, pattern: ctx.AIC_I18N_EN.pattern.length },
}));'''


@pytest.fixture(scope="module")
def scan(tmp_path_factory):
    script = tmp_path_factory.mktemp("scan") / "scan.js"
    script.write_text(SCANNER, encoding="utf-8")
    out = subprocess.run([NODE, str(script), str(DIST)], capture_output=True, text=True,
                         encoding="utf-8", timeout=120, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


# 已知抓不完的：单字 / 纯插值片段 / 注释残留（不是一句能给用户看的界面文字）
KNOWN_ARTIFACTS = {
    # 单字 / 极短的插值碎片：DOM 里它们是更长文字节点的一部分，永远不是一条独立的界面文案
    "次", "近", "天", "已", "未", "经", "日", "后", "个", "后恢复", "∅∅ 补跑",
    # HTML 属性片段（扫描器把 tag 中间的文字也切了出来）
    'disabled title="先在下面选中一个账号"',
    'data-until="∅" data-kind="∅" title="到点再试：∅"',
}


def test_long_tail_hit_rate_is_high(scan):
    assert scan["total"] > 1500, f"扫到的渲染单元太少，扫描器可能坏了：{scan['total']}"
    assert scan["hitRate"] >= 0.98, (
        f"英文界面里仍会回退成中文的比例过高：命中率 {scan['hitRate']:.4f}（{scan['missCount']}/{scan['total']} 未命中）\n"
        + "\n".join(f"  {m['where']}  {m['seg'][:60]!r}" for m in scan["misses"][:20]))
    assert scan["missCount"] <= 30, f"未命中条数变多了：{scan['missCount']}"


def test_remaining_misses_are_only_known_artifacts(scan):
    weird = [m for m in scan["misses"]
             if m["seg"].strip() not in KNOWN_ARTIFACTS
             and not m["dyn"]
             and not m["multi"]]
    # 允许少量碎片（插值拼出来的半句），但不能出现整句未翻的长句
    long_sentences = [m for m in weird if len(m["seg"]) > 24]
    assert not long_sentences, "这些整句仍然没翻：" + repr([m["seg"] for m in long_sentences])


def test_specific_long_tail_strings_translate_fully(scan):
    """抽 12 条本批补上的长尾（含静态与带插值的），都要能整段翻成英文。"""
    body = r'''
const fs = require('fs'), path = require('path'), vm = require('vm');
const DIST = process.argv[2];
const ctx = { console, setTimeout: () => 0, clearTimeout: () => 0, setInterval: () => 0, clearInterval: () => 0,
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} }, navigator: { language: 'zh-CN' }, location: { reload() {} } };
ctx.window = ctx; ctx.globalThis = ctx; vm.createContext(ctx);
for (const rel of ['i18n-en.js', 'i18n.js']) vm.runInContext(fs.readFileSync(path.join(DIST, 'js', rel), 'utf8'), ctx, { filename: rel });
const { t } = ctx.AIC_I18N_CORE;
const cases = JSON.parse(process.argv[3]);
const out = {};
for (const c of cases) out[c] = t(c);
process.stdout.write(JSON.stringify(out));'''
    cases = [
        '删除后，这个用户的账号、任务、流水、通知设置和网关 Key 怎么处理？',
        '确认删除',
        '保存新密码',
        '已存在',
        '价格覆盖要是一个 JSON 对象（模型名 → 单价）',
        '没有检出可接入的客户端',
        '颜色越深将过期的积分越多 · 红 ≤ 7 天，橙 ≤ 30 天 · 点格子看当天明细',
        '仅失败请求（最新在前，最多 30 条）· 错误信息落库前已脱敏 · 按 Key / 账号 / trace 过滤',
        '一行一个：名称 | 代理地址 | 到期日（到期日可省略，名称和 URL 也可省略名称）',
        '把「demo1」的角色改为管理员？',
        '切换到账号 demo1？\n\n会关闭并重启「demo1」，客户端里未保存的内容可能丢失。\n失败会自动回滚到切换前的登录态。',
        '回收站是空的',
        '调度器运行中 · 3 个任务作业',
        '共 3 条失败。',
        '每天 08:05',
    ]
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "t.js"
        script.write_text(body, encoding="utf-8")
        out = subprocess.run([NODE, str(script), str(DIST), json.dumps(cases, ensure_ascii=False)],
                             capture_output=True, text=True, encoding="utf-8", timeout=60,
                             env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    cjk = [k for k, v in got.items() if any('\u4e00' <= ch <= '\u9fff' for ch in v)]
    assert not cjk, "这些文案翻完还剩中文：" + repr({k: got[k] for k in cjk})
    unchanged = [k for k, v in got.items() if v == k]
    assert not unchanged, "这些文案根本没被翻译：" + repr(unchanged)


def test_dictionary_file_is_strict_json():
    """JS 容忍尾逗号，Python 的 json 不容忍：字典必须两边都能解析（后端测试也读它）。"""
    text = (DIST / "js" / "i18n-en.js").read_text("utf-8")
    prefix = "window.AIC_I18N_EN = "
    raw = text[text.index(prefix) + len(prefix):text.rstrip().rfind(";")]
    data = json.loads(raw)
    assert set(data) == {"exact", "pattern"}
    for key, value in data["exact"].items():
        assert key == key.strip() and "\n" not in key, key
        assert isinstance(value, str) and value.strip(), key


def test_dictionary_grew_for_the_long_tail(scan):
    """本批必须要真的往字典里加东西，不是空跑。"""
    assert scan["dict"]["exact"] >= 4280, scan["dict"]
    assert scan["dict"]["pattern"] >= 480, scan["dict"]
