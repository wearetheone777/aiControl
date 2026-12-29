// 一键诊断（2026-12-29）：把已合入的只读接口 GET /api/diagnostics/overview 接成面板入口。
//
// 为什么放在侧栏「监控」组里、紧挨着「体检报告」：体检报告是「六类现状 + 建议动作」的长文，
// 一键诊断是「五块三态 + 下一步」的短结论，两者是同一族（都是一次看全现状、都能复制成 Markdown），
// 放在一起才是同一个入口区；而且它一屏就有五张卡 + 一份 Markdown，弹窗装不下（弹窗留给「确认动作」
// 这种一次性的短交互）。总览页的「今日健康摘要」卡头另有一个快捷入口，两处都指向这一页。
//
// 结论只有三种状态，且有且只有一种：
//   ok        正常    —— 取到了数，也没有要人处理的东西；
//   attention 需关注  —— 取到了数，有要人处理的东西，后面跟一句可执行的下一步；
//   unknown   未知    —— 没取到 / 没有样本 / 该看的对象不存在（例如还没跑过演练）。
// **未知既不当正常也不当失败**：认不出来的状态码、缺字段、空结论一律落到 unknown，
// 界面上写「未知 / 未知状态」，绝不冒充「正常」，也不编成「失败」。
//
// 数据来自后端 services/doctor_report.collect() 与 render()：与命令行
// `python -m app.tools.doctor` 同一份结论（同一份 Markdown 逐字相同）。页面不算任何一项数字。
//
// 安全：后端输出已过 runlog.redact；这里再兜一层 docMask（像令牌的长串、Bearer 头、凭据文件名
// 一律抹成 ***），并且全程 esc()，不把任何一段文本当 HTML 插入。

const DOC_DAYS = [7, 14, 30];
const DOC_DEFAULT_DAYS = 7;
const DOC_CACHE_MS = 15000;                  // 同一窗口 15 秒内复用上一份：点「重新诊断」才重算
const DOC_STATUSES = ['ok', 'attention', 'unknown'];
const DOC_STATUS_ZH = { ok: '正常', attention: '需关注', unknown: '未知' };
const DOC_STATUS_TONE = { ok: 'ok', attention: 'orange', unknown: 'gray' };
const DOC_BLOCK_ORDER = ['credential', 'checkin', 'drill', 'jobs', 'perf'];
const DOC_BLOCK_ZH = { credential: '凭据', checkin: '签到', drill: '备份演练', jobs: '作业', perf: '性能' };

let _docDays = DOC_DEFAULT_DAYS;
let _docLast = null;                         // {days, data, at}：最近一次诊断结果（复制 / 重绘都用它）

// 后端只认 1..30 里的整数，面板只给 7 / 14 / 30；别的值（手改链接、旧缓存）回默认，不把 422 甩给用户
function docDaysKey(value) {
  const n = Number(value);
  return DOC_DAYS.indexOf(n) >= 0 ? String(n) : String(DOC_DEFAULT_DAYS);
}

function docSetDays(value) {
  _docDays = Number(docDaysKey(value));
  return String(_docDays);
}

// 「重新诊断」：丢掉上次结果，下一次渲染必定重新跑一遍五块
function docRefresh() {
  _docLast = null;
  return true;
}

// 脱敏兜底：像令牌的长串 / Bearer 头 / 凭据文件名一律抹掉；账号别名、平台名、中文结论不受影响
const DOC_MASK_BEARER = /\b(Bearer|Basic)\s+[^\s，。；,;]+/gi;
const DOC_MASK_PATH = /[\w./\\~:-]*(?:credential_store|credentials?\.json|auth\.json|cookies?\.(?:json|sqlite3?|db)|\.secret\.key)[\w./\\~:-]*/gi;
const DOC_MASK_LONG = /[A-Za-z0-9_\-+/=.]{32,}/g;

function docMask(value) {
  let out = String(value === null || value === undefined ? '' : value);
  out = out.replace(DOC_MASK_BEARER, (all, head) => head + ' ***');
  out = out.replace(DOC_MASK_PATH, '***');
  out = out.replace(DOC_MASK_LONG, run => (/[A-Za-z]/.test(run) && /\d/.test(run) ? '***' : run));
  return out;
}

// ---- 三态：认不出来的一律 unknown（这是本页最要紧的一条口径）----
function docStatusOf(status) {
  const key = String(status === null || status === undefined ? '' : status).trim();
  return DOC_STATUSES.indexOf(key) >= 0 ? key : 'unknown';
}

// 语言与取值（2026-12-29）：正文那句话后端给两份——中文成品与英文成品（summary/summary_en、lines/
// lines_en、next_step/next_step_en、markdown/markdown_en）。英文界面下优先用英文那一份；后端没给
// （老接口 / 旧缓存）就退回中文，绝不把空串或 code 摆到界面上。与体检报告页（pages/report.js）同一套口径。
function docLangIsEn() {
  return !!(window.I18N && I18N.lang === 'en');
}

function docText(zh, en) {
  const english = en === null || en === undefined ? '' : String(en);
  if (docLangIsEn() && english) return english;
  return zh === null || zh === undefined ? '' : String(zh);
}

function docLines(src) {
  const zh = (src && src.lines) || [];
  const en = (src && src.lines_en) || [];
  return (docLangIsEn() && en.length ? en : zh).map(item => String(item === null || item === undefined ? '' : item));
}

function docIsKnownStatus(status) {
  const key = String(status === null || status === undefined ? '' : status).trim();
  return DOC_STATUSES.indexOf(key) >= 0;
}

function docStatusText(status) {
  if (!docIsKnownStatus(status)) return aicText('doc_status_unrecognized') || '未知状态';
  const key = docStatusOf(status);
  return aicText('doc_status_' + key) || DOC_STATUS_ZH[key];
}

function docStatusTag(status) {
  const key = docStatusOf(status);
  return '<span class="rpt-status" data-role="doc-status" data-status="' + esc(key) + '">'
    + tag(DOC_STATUS_TONE[key], docStatusText(status)) + '</span>';
}

// 块的名称：认不出的 key 用后端给的 label（也是人话），连 label 都没有才落到「未知块」
function docBlockLabel(key, backendLabel) {
  const name = String(key === null || key === undefined ? '' : key);
  return aicText('doc_block_' + name) || DOC_BLOCK_ZH[name] || String(backendLabel || '')
    || (aicText('doc_block_unrecognized') || '未知块');
}

// 顶部一行总览：三态计数直接从五块自己数出来（不信后端给的 counts，未知才不会漏进「正常」）
function docCounts(blocks) {
  const out = { ok: 0, attention: 0, unknown: 0 };
  (blocks || []).forEach(block => { out[docStatusOf(block && block.status)] += 1; });
  return out;
}

function docOverallHtml(blocks, data) {
  const counts = docCounts(blocks);
  const chips = DOC_STATUSES.map(key => {
    const label = aicText('doc_status_' + key) || DOC_STATUS_ZH[key];
    // 标签后面留一个空格：DOM 翻译只替换文字、不动首尾空白，英文界面因此是「Normal 3」而不是「Normal3」
    return '<span class="doc-count" data-role="doc-count" data-status="' + key + '">'
      + '<span class="doc-count-l">' + esc(label) + ' </span><b>' + counts[key] + '</b></span>';
  }).join('');
  return '<div class="doc-overall" data-role="doc-overall">' + chips + docGeneratedHtml(data) + '</div>';
}

// 生成时间：fmtRel（相对时间），悬停看完整时刻；解析不出来就写「未知」，不编一个时间
function docGeneratedHtml(data) {
  const at = parseDateMs((data || {}).generated_at);
  const unknown = aicText('value_unknown') || '未知';
  if (at === null) {
    return '<span class="hint" data-role="doc-generated">' + esc(unknown) + '</span>';
  }
  const rel = fmtRel(at, { now: Date.now(), placeholder: unknown });
  const text = aicText('rpt_generated', { at: rel }) || fillTpl('生成于 {at}', { at: rel });
  return '<span class="hint" data-role="doc-generated" title="' + esc(fmtDT(at)) + '">'
    + esc(text) + '</span>';
}

// 五块之一：三态色 + 一句话结论 + 明细 + 一句可执行下一步
function docBlockHtml(block, index) {
  const src = block || {};
  const key = String(src.key || DOC_BLOCK_ORDER[index] || '');
  const status = docStatusOf(src.status);
  const label = docBlockLabel(key, docText(src.label, src.label_en));
  const summary = String(docText(src.summary, src.summary_en)).trim()
    || (aicText('doc_block_missing') || '这块没有结论（未知）');
  const lines = docLines(src).map(item => '<li>' + esc(docMask(item)) + '</li>').join('');
  const next = String(docText(src.next_step, src.next_step_en)).trim();
  const nextHtml = next
    ? '<small class="doc-next" data-role="doc-next">'
      + esc(aicText('doc_next', { step: docMask(next) }) || fillTpl('下一步：{step}', { step: docMask(next) }))
      + '</small>'
    : '';
  return '<div class="doc-block" data-role="doc-block" data-key="' + esc(key)
    + '" data-status="' + esc(status) + '">'
    + '<div class="doc-block-h"><b class="doc-block-label">' + esc(label) + '</b>'
    + docStatusTag(src.status) + '</div>'
    + '<p class="doc-block-s" data-role="doc-summary">' + esc(docMask(summary)) + '</p>'
    + (lines ? '<ul class="doc-lines">' + lines + '</ul>' : '')
    + nextHtml
    + '</div>';
}

function docDaysBarHtml() {
  const active = docDaysKey(_docDays);
  const label = aicText('rpt_window') || '窗口';
  const buttons = DOC_DAYS.map(n => {
    const on = String(n) === active;
    return '<button type="button" class="chip chip-btn' + (on ? ' active' : '') + '"'
      + ' data-act="doc-days" data-arg="' + n + '" aria-pressed="' + (on ? 'true' : 'false') + '">'
      + esc(aicText('rpt_days', { n }) || fillTpl('{n} 天', { n })) + '</button>';
  }).join('');
  return '<span class="rpt-days" role="group" aria-label="' + esc(label) + '">'
    + '<span class="hint">' + esc(label) + '</span>' + buttons + '</span>';
}

// 原始 Markdown：与命令行输出逐字相同，只读文本框 + 一键复制
function docMarkdownText() {
  const data = (_docLast || {}).data || {};
  if (docLangIsEn() && typeof data.markdown_en === 'string' && data.markdown_en) return data.markdown_en;
  return typeof data.markdown === 'string' ? data.markdown : '';
}

function docLegacyCopy(text) {
  try {
    const box = document.createElement('textarea');
    box.value = text;
    box.setAttribute('readonly', '');
    box.style.position = 'fixed';
    box.style.opacity = '0';
    document.body.appendChild(box);
    if (box.focus) box.focus();
    if (box.select) box.select();
    const ok = !!(document.execCommand && document.execCommand('copy'));
    if (document.body.removeChild) document.body.removeChild(box);
    return ok;
  } catch (err) { return false; }
}

async function docCopy(text) {
  const body = String(text === undefined || text === null ? docMarkdownText() : text);
  if (!body) return false;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(body);
      return true;
    }
  } catch (err) { /* 落到下面的老办法 */ }
  return docLegacyCopy(body);
}

// 复制按钮的整套动作：拿最近一次诊断的 Markdown → 复制 → 用 toast 说清成功 / 失败
async function docCopyMarkdown() {
  const text = docMarkdownText();
  if (!text) {
    toast(aicText('doc_copy_empty') || '还没有诊断结果：先点「重新诊断」跑一次', 'err');
    return false;
  }
  const ok = await docCopy(text);
  toast(ok ? (aicText('rpt_copy_ok') || '已复制 Markdown，可以直接粘贴')
    : (aicText('rpt_copy_failed') || '浏览器不允许复制，请在文本框里手动全选复制'), ok ? 'ok' : 'err');
  return ok;
}

async function docLoad(force) {
  const days = Number(docDaysKey(_docDays));
  if (!force && _docLast && _docLast.days === days && Date.now() - _docLast.at < DOC_CACHE_MS) {
    return _docLast.data;
  }
  const data = await API.diagnosticsOverview({ days });
  _docLast = { days, data, at: Date.now() };
  return data;
}

// 无数据（后端没给任何一块）不给空白页：明说「未运行」，并给一个立刻能点的入口
function docEmptyHtml() {
  return '<div class="card doc-card" data-page="diagnostics">'
    + '<div class="card-h"><span class="card-title">' + Icon('alert', 15)
    + esc(aicText('doc_title') || '一键诊断') + '</span>'
    + '<span class="card-h-actions"><button class="btn sm primary" type="button" data-act="doc-refresh">'
    + Icon('refresh', 13) + esc(aicText('doc_refresh') || '重新诊断') + '</button></span></div>'
    + '<div class="card-b"><div class="doc-empty" data-role="doc-empty">'
    + emptyBlock(aicText('doc_empty') || '未运行：还没有生成过诊断', 'alert')
    + '</div><p class="hint" data-role="doc-empty-hint">'
    + esc(aicText('doc_empty_hint') || '点「重新诊断」跑一次凭据 / 签到 / 备份演练 / 作业 / 性能五块检查。')
    + '</p></div></div>';
}

function docCardHtml(data) {
  const blocks = ((data || {}).report || {}).blocks || [];
  const markdown = docMarkdownText();
  return '<div class="card doc-card" data-page="diagnostics">'
    + '<div class="card-h"><span class="card-title">' + Icon('alert', 15)
    + esc(aicText('doc_title') || '一键诊断') + '</span>'
    + '<span class="card-hint">' + esc(aicText('doc_sub')
      || '凭据 / 签到 / 备份演练 / 作业 / 性能五块合成一条结论，可复制成 Markdown') + '</span>'
    + '<span class="card-h-actions">' + docDaysBarHtml()
    + '<button class="btn sm" type="button" data-act="doc-copy">' + Icon('copy', 13)
    + esc(aicText('rpt_copy') || '复制 Markdown') + '</button>'
    + '<button class="btn sm primary" type="button" data-act="doc-refresh">' + Icon('refresh', 13)
    + esc(aicText('doc_refresh') || '重新诊断') + '</button></span></div>'
    + '<div class="card-b">'
    + docOverallHtml(blocks, data)
    + '<div class="doc-grid">' + blocks.map(docBlockHtml).join('') + '</div>'
    + (markdown
      ? '<details class="doc-raw" data-role="doc-raw"><summary>'
        + esc(aicText('rpt_view_markdown') || '原始 Markdown') + '</summary>'
        + '<textarea class="rpt-md" data-role="doc-markdown" readonly spellcheck="false" aria-label="'
        + esc(aicText('rpt_view_markdown') || '原始 Markdown') + '">' + esc(markdown) + '</textarea>'
        + '<div class="rpt-raw-foot"><span class="hint">'
        + esc(aicText('doc_markdown_hint')
          || '与命令行 python -m app.tools.doctor 同一份文本，原样可粘贴') + '</span></div></details>'
      : '')
    + '</div></div>';
}

async function pageDiagnostics(opts) {
  const force = !!(opts && opts.force);
  let data = null;
  try {
    data = await docLoad(force);
  } catch (err) {
    const reason = docMask(String((err && err.message) || err || ''));
    const text = aicText('doc_load_failed', { reason }) || fillTpl('诊断生成失败：{reason}', { reason });
    return {
      html: '<div class="card doc-card" data-page="diagnostics"><div class="card-h">'
        + '<span class="card-title">' + Icon('alert', 15) + esc(aicText('doc_title') || '一键诊断') + '</span></div>'
        + '<div class="card-b">' + emptyBlock(text, 'alert') + retryBlock('doc-refresh') + '</div></div>',
      after() {},
    };
  }
  const blocks = ((data || {}).report || {}).blocks || [];
  // 没有一块结论就是「未运行」：留一张空卡片比写「一切正常」安全得多
  if (!blocks.length) return { html: docEmptyHtml(), after() {} };
  return { html: docCardHtml(data), after() {} };
}
