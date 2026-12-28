// 体检报告（2026-12-28）：把已合入的只读接口 GET /api/health/report 接成面板入口。
//
// 一份报告两种看法：
//   · 渲染视图 —— 抬头（窗口 + 需关注几项）+ 六节（每节可折叠：状态、一句结论、关键数字、最需处理前 3 条）
//     + 末尾「建议动作」。六节的标签与状态走词条（rpt_sec_* / rpt_status_*），后端给的中文长句原样显示；
//   · 原始 Markdown —— 与命令行 `python -m app.tools.health_report` 逐字相同的文本，只读文本框 + 一键复制。
//
// 口径（与 docs/UNKNOWN-ZERO-AUDIT.md 一致）：
//   · 「未知 / 无样本」是后端算出来的真值，页面只负责如实显示；本次要显示的数值里，来源是 null 就写「未知」，
//     绝不用 0 或 0% 冒充——成功率 0% 只有后端真的给了 0 才显示；
//   · 六节顺序、节名认不出来时回落到后端给的 label，不认识的状态码回落到「未知状态」，不把 code 丢给用户；
//   · 时间一律 fmtRel（相对时间），悬停看完整时刻。
//
// 安全：后端输出已过 runlog.redact 与凭据路径抹除；这里再兜一层 rptMask（像令牌的长串、Bearer 头、
// 凭据文件名一律抹成 ***），并且全程 esc()，不把任何一段文本当 HTML 插入。Markdown 文本框保持原样
// （要求与 API 逐字一致），它来自同一个已脱敏的函数，不会额外多出什么。

const RPT_DAYS = [7, 14, 30];
const RPT_DEFAULT_DAYS = 7;
const RPT_CACHE_MS = 15000;              // 同一窗口 15 秒内复用上一份：切渲染 / 原始 Markdown 不重复体检
const RPT_SECTION_ORDER = ['credential', 'checkin', 'ledger', 'expiry', 'jobs', 'notify'];
const RPT_VIEWS = [['render', 'rpt_view_render', '渲染视图'], ['markdown', 'rpt_view_markdown', '原始 Markdown']];

let _rptDays = RPT_DEFAULT_DAYS;
let _rptView = 'render';
let _rptLast = null;                     // {days, data, at}：最近一次体检结果（复制 / 切视图都用它）

// 后端只认 1..30 里的整数，面板只给 7 / 14 / 30；别的值（手改过的链接、旧缓存）回默认，不把 422 甩给用户
function rptDaysKey(value) {
  const n = Number(value);
  return RPT_DAYS.indexOf(n) >= 0 ? String(n) : String(RPT_DEFAULT_DAYS);
}

function rptSetDays(value) {
  _rptDays = Number(rptDaysKey(value));
  return String(_rptDays);
}

function rptSetView(value) {
  const key = String(value || '').trim();
  _rptView = RPT_VIEWS.some(pair => pair[0] === key) ? key : 'render';
  return _rptView;
}

// 「重新体检」：丢掉上次结果，下一次渲染必定重新聚合
function rptRefresh() {
  _rptLast = null;
  return true;
}

// 脱敏兜底：像令牌的长串 / Bearer 头 / 凭据文件名一律抹掉。只认真正像凭据的东西，
// 账号别名、平台名、中文结论这些正常内容不会被误伤
const RPT_MASK_BEARER = /\b(Bearer|Basic)\s+[^\s，。；,;]+/gi;
const RPT_MASK_PATH = /[\w./\\~:-]*(?:credential_store|credentials?\.json|auth\.json|cookies?\.(?:json|sqlite3?|db)|\.secret\.key)[\w./\\~:-]*/gi;
const RPT_MASK_LONG = /[A-Za-z0-9_\-+/=.]{32,}/g;

function rptMask(value) {
  let out = String(value === null || value === undefined ? '' : value);
  out = out.replace(RPT_MASK_BEARER, (all, head) => head + ' ***');
  out = out.replace(RPT_MASK_PATH, '***');
  out = out.replace(RPT_MASK_LONG, run => (/[A-Za-z]/.test(run) && /\d/.test(run) ? '***' : run));
  return out;
}

// ---- 语言与取值（2026-12-29）：正文那句话后端给两份——中文成品与英文成品（conclusion/conclusion_en、
// what/what_en、advice/advice_en、advice_items[].text/text_en）。英文界面下优先用英文那一份，
// 后端没给英文时才在字典里找，字典也没有就给一句 ASCII 兜底，绝不把中文丢进英文界面（这是之前的缺陷）。
const RPT_HAS_CJK = /[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]/;
const RPT_EN_FALLBACK = '(text unavailable)';

function rptLangIsEn() {
  const lang = window.I18N && I18N.lang;
  if (lang === 'en' || lang === 'zh') return lang === 'en';
  const html = document.documentElement && document.documentElement.lang;
  return String(html || '').toLowerCase().indexOf('en') === 0;
}

// 字典兜底：后端没给英文成品时，把中文那一份交给 i18n-en.js 的正则词条翻一遍；翻不干净就算没有
function rptEnglishOf(text) {
  const raw = String(text === null || text === undefined ? '' : text).trim();
  if (!raw) return '';
  const core = window.AIC_I18N_CORE;
  const out = core && core.translate ? String(core.translate(raw, 0)) : raw;
  return RPT_HAS_CJK.test(out) ? '' : out;
}

// 一句正文按语言取：中文界面用中文成品（与改动前逐字一致），英文界面用英文成品
function rptText(zh, en) {
  if (!rptLangIsEn()) return String(zh === null || zh === undefined ? '' : zh);
  const english = String(en === null || en === undefined ? '' : en).trim();
  return english || rptEnglishOf(zh) || RPT_EN_FALLBACK;
}

// ---- 词条：页面只传 code 与参数，中文原文集中在 i18n.js 的 TEXT 表里；英文由 i18n-en.js 给

// 六节的中文兜底名：和 i18n.js 的 rpt_sec_* 同一套（词条没加载 / 漏登记时不让节名变成 code）
const RPT_SECTION_ZH = { credential: '凭据', checkin: '签到', ledger: '账目',
  expiry: '到期', jobs: '作业', notify: '通知' };

// 节名：认不出 key 就用后端给的 label（也是人话），连 label 都没有才落到「未知分类」
function rptSectionLabel(key, backendLabel) {
  const name = String(key || '');
  return aicText('rpt_sec_' + name) || RPT_SECTION_ZH[name] || String(backendLabel || '')
    || (aicText('rpt_sec_unrecognized') || '未知分类');
}

// 一节的状态：ok / attention / unknown 三种；没登记的状态码一律「未知状态」，不显示原始 code
const RPT_STATUS_TONE = { ok: 'ok', attention: 'orange', unknown: 'gray' };
const RPT_STATUS_ZH = { ok: '正常', attention: '需关注', unknown: '未知' };

function rptStatusText(status) {
  const key = String(status || '').trim();
  return aicText('rpt_status_' + key) || RPT_STATUS_ZH[key]
    || (aicText('rpt_status_unrecognized') || '未知状态');
}

function rptStatusTag(status) {
  const key = String(status || '').trim();
  return '<span class="rpt-status" data-role="rpt-status" data-status="' + esc(key) + '">'
    + tag(RPT_STATUS_TONE[key] || 'gray', rptStatusText(key)) + '</span>';
}

// 关键数字：只显示认得出来的那几项；词条没登记的 key 整项不显示（不把 snake_case 丢给用户）
const RPT_STAT_LABELS = {
  total: 'rpt_stat_total', revoked: 'rpt_stat_revoked', stale: 'rpt_stat_stale',
  transient: 'rpt_stat_transient', unknown_state: 'rpt_stat_unknown_state',
  needs_attention: 'rpt_stat_needs', unknown_balance: 'rpt_stat_unknown_balance',
  unknown_checkin_rate: 'rpt_stat_unknown_rate',
  success_rate: 'rpt_stat_rate', attempt_records: 'rpt_stat_attempts', failed: 'rpt_stat_failed',
  no_activity: 'rpt_stat_no_activity',
  checked: 'rpt_stat_checked', items: 'rpt_stat_issues',
  points: 'rpt_stat_points', count: 'rpt_stat_expiry_count', unknown_count: 'rpt_stat_unknown_count',
  estimated_points: 'rpt_stat_estimated', unknown_accounts: 'rpt_stat_unknown_accounts',
  failure_count: 'rpt_stat_failures', partial_count: 'rpt_stat_partial', never_run: 'rpt_stat_never_run',
  channels: 'rpt_stat_channels', undelivered: 'rpt_stat_undelivered',
};
// 数字格的中文兜底名（与 i18n.js 的 rpt_stat_* 同一套）
const RPT_STAT_ZH = {
  total: '账号总数', revoked: '已吊销', stale: '疑似吊销', transient: '临时失败',
  unknown_state: '活性未知', needs_attention: '需处理', unknown_balance: '余额未知',
  unknown_checkin_rate: '成功率未知',
  success_rate: '成功率', attempt_records: '可判定记录', failed: '失败条数', no_activity: '无活动记录',
  checked: '自检账号日', items: '异常条数',
  points: '合计积分', count: '到期笔数', unknown_count: '金额未知',
  estimated_points: '估算积分', unknown_accounts: '无到期数据账号',
  failure_count: '上次失败', partial_count: '部分成功', never_run: '还没跑过',
  channels: '通知渠道', undelivered: '未送达',
};
// 同一个 key 在不同节里含义不同：total 在凭据里是账号数、在作业里是作业数、在通知里是通知条数。
// 节内覆盖优先，认不出的节仍用通用名（不把 key 直接显示给用户）
const RPT_STAT_SCOPE = {
  jobs: { total: ['rpt_stat_jobs_total', '作业总数'] },
  notify: { total: ['rpt_stat_notify_total', '通知条数'] },
};
// 比率（后端给 0..1 的小数）与积分：nil 一律「未知」——这是本次最要紧的一条口径
const RPT_STAT_PCT = { success_rate: true };
const RPT_STAT_POINTS = { points: true, estimated_points: true };

function rptStatValue(key, value) {
  const unknown = { text: unknownText(), known: false };
  // 拿不到就是未知：不写 0、不写 0%、不写空串。成功率的 0.0% 只有后端真的给了 0 才出现
  if (value === null || value === undefined || value === '' || typeof value === 'boolean') return unknown;
  const n = Number(value);
  if (!Number.isFinite(n)) return unknown;
  if (RPT_STAT_PCT[key]) return { text: fmtPct(n * 100, 1, unknownText()), known: true };
  if (RPT_STAT_POINTS[key]) {
    const grouped = fmtGroup(n, unknownText());
    return { text: aicText('rpt_points', { n: grouped }) || fillTpl('{n} 积分', { n: grouped }), known: true };
  }
  return { text: fmtGroup(n, unknownText()), known: true };
}

function rptStatsHtml(sectionKey, stats) {
  const src = stats || {};
  const scoped = RPT_STAT_SCOPE[String(sectionKey || '')] || {};
  const chips = Object.keys(src).filter(key => scoped[key] || RPT_STAT_LABELS[key]).map(key => {
    const own = scoped[key];
    const label = own ? (aicText(own[0]) || own[1]) : (aicText(RPT_STAT_LABELS[key]) || RPT_STAT_ZH[key]);
    if (!label) return '';                       // 词条没登记：这项不显示，也不退化成原始 key
    const value = rptStatValue(key, src[key]);
    return '<span class="rpt-stat" data-stat="' + esc(key) + '" data-known="' + (value.known ? '1' : '0') + '">'
      + '<span class="rpt-stat-l">' + esc(label) + '</span>'
      + '<b>' + esc(value.text) + '</b></span>';
  }).filter(Boolean);
  return chips.length ? '<div class="rpt-stats">' + chips.join('') + '</div>' : '';
}

// 一条「最需处理」：谁 + 什么事 + 建议怎么办（后端已把 who/what/advice 各压成一行并脱敏）
function rptItemHtml(item, index) {
  const row = item || {};
  const who = String(rptText(row.who, row.who_en) || '').trim();
  const what = String(rptText(row.what, row.what_en) || '').trim();
  const advice = String(rptText(row.advice, row.advice_en) || '').trim();
  const body = who
    ? '<b data-i18n-skip>' + esc(rptMask(who)) + '</b> ' + esc(rptMask(what))
    : esc(rptMask(what));
  // 建议标签与建议内容分开：「建议：」走词条，内容原样显示后端那一句（不硬拼半句英文）
  const tip = advice
    ? '<small><b>' + esc(aicText('rpt_item_advice_label') || '建议：') + '</b> '
      + esc(rptMask(advice)) + '</small>'
    : '';
  return '<div class="rpt-item" data-role="rpt-item" data-rank="' + esc(index) + '">'
    + '<div>' + body + '</div>' + tip + '</div>';
}

function rptSectionHtml(section, index) {
  const sec = section || {};
  const key = String(sec.key || RPT_SECTION_ORDER[index] || '');
  const label = rptSectionLabel(key, sec.label);
  const items = (sec.items || []).map(rptItemHtml).join('');
  const count = Number.isFinite(Number(sec.count)) ? Number(sec.count) : (sec.items || []).length;
  const countChip = count > 0
    ? '<span class="chip">' + esc(aicText('rpt_section_count', { n: count }) || fillTpl('{n} 项', { n: count })) + '</span>'
    : '';
  const top = items
    ? '<p class="hint">' + esc(aicText('rpt_section_top', { n: (sec.items || []).length })
      || fillTpl('最需处理的前 {n} 条', { n: (sec.items || []).length })) + '</p>'
    : '<p class="hint">' + esc(aicText('rpt_section_clear') || '本节没有需要处理的条目') + '</p>';
  return '<details class="rpt-sec" data-role="rpt-section" data-key="' + esc(key) + '" open>'
    + '<summary><span class="rpt-sec-no">' + (index + 1) + '.</span>'
    + '<b class="rpt-sec-label">' + esc(label) + '</b>'
    + rptStatusTag(sec.status) + countChip
    + '<span class="rpt-sec-conclusion">' + esc(rptMask(String(rptText(sec.conclusion, sec.conclusion_en) || '')))
    + '</span></summary>'
    + '<div class="rpt-sec-b">' + rptStatsHtml(key, sec.stats) + top + items + '</div></details>';
}

function rptHeadline(report) {
  // 后端按语言给了一份成品（headline / headline_en）：有就直接用，词条还没加载也不会闪成 code
  const given = (report && (rptLangIsEn() ? report.headline_en : report.headline)) || '';
  if (String(given).trim()) return String(given).trim();
  const total = Number(report.total_attention) || 0;
  const unknown = Number(report.unknown_sections) || 0;
  if (!total && !unknown) return aicText('rpt_headline_ok') || '六类均正常';
  if (!total) return aicText('rpt_headline_unknown_only', { u: unknown }) || fillTpl('没有需关注项，{u} 类未知', { u: unknown });
  if (!unknown) return aicText('rpt_headline_attention', { n: total }) || fillTpl('需关注 {n} 项', { n: total });
  return aicText('rpt_headline_attention_unknown', { n: total, u: unknown })
    || fillTpl('需关注 {n} 项，{u} 类未知', { n: total, u: unknown });
}

function rptAdviceHtml(advice, items) {
  const pairs = (items && items.length ? items : (advice || []).map(text => ({ text })));
  const rows = pairs.map(pair => String(rptText(pair.text, pair.text_en) || '').trim()).filter(Boolean);
  if (!rows.length) return '<p class="hint">' + esc(aicText('rpt_advice_empty') || '暂无建议动作') + '</p>';
  return '<ol class="report-lines">' + rows.map(text =>
    '<li data-role="rpt-advice-item">' + esc(rptMask(text)) + '</li>').join('') + '</ol>';
}

function rptDaysText(n) {
  return aicText('rpt_days', { n }) || fillTpl('{n} 天', { n });
}

function rptDaysBarHtml() {
  const active = rptDaysKey(_rptDays);
  const label = aicText('rpt_window') || '窗口';
  const buttons = RPT_DAYS.map(n => {
    const on = String(n) === active;
    return '<button type="button" class="chip chip-btn' + (on ? ' active' : '') + '"'
      + ' data-act="rpt-days" data-arg="' + n + '" aria-pressed="' + (on ? 'true' : 'false') + '">'
      + esc(rptDaysText(n)) + '</button>';
  }).join('');
  return '<span class="rpt-days" role="group" aria-label="' + esc(label) + '">'
    + '<span class="hint">' + esc(label) + '</span>' + buttons + '</span>';
}

function rptViewsHtml() {
  const active = RPT_VIEWS.some(pair => pair[0] === _rptView) ? _rptView : 'render';
  const buttons = RPT_VIEWS.map(pair => {
    const on = pair[0] === active;
    return '<button type="button" class="chip chip-btn' + (on ? ' active' : '') + '"'
      + ' data-act="rpt-view" data-arg="' + pair[0] + '" aria-pressed="' + (on ? 'true' : 'false') + '">'
      + esc(aicText(pair[1]) || pair[2]) + '</button>';
  }).join('');
  return '<span class="rpt-tabs" role="group">' + buttons + '</span>';
}

// 抬头：生成时间（fmtRel，悬停看完整时刻）+ 代码版本；后端没给版本就整段不显示
function rptGeneratedHtml(data) {
  const at = parseDateMs(data.generated_at);
  if (at === null) return '<span class="hint" data-role="rpt-generated">' + esc(unknownText()) + '</span>';
  const rel = fmtRel(at, { now: Date.now(), placeholder: unknownText() });
  const text = aicText('rpt_generated', { at: rel }) || fillTpl('生成于 {at}', { at: rel });
  const rev = String(((data.version || {}).git) || '').trim();
  const version = rev ? ' <span class="hint" data-role="rpt-version">'
    + esc(aicText('rpt_version', { rev }) || fillTpl('代码版本 {rev}', { rev })) + '</span>' : '';
  return '<span class="hint" data-role="rpt-generated" title="' + esc(fmtDT(at)) + '">'
    + esc(text) + '</span>' + version;
}

// 原始 Markdown：中文界面给中文那一份，英文界面给英文那一份（后端 markdown_en 与 markdown 同一套口径）
function rptMarkdownText() {
  const data = (_rptLast || {}).data || {};
  if (rptLangIsEn() && typeof data.markdown_en === 'string' && data.markdown_en) return data.markdown_en;
  return typeof data.markdown === 'string' ? data.markdown : '';
}

// 复制：先走 clipboard，浏览器不给（旧内核 / 非安全上下文）再退到隐藏 textarea + execCommand
function rptLegacyCopy(text) {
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

async function rptCopy(text) {
  const body = String(text === undefined || text === null ? rptMarkdownText() : text);
  if (!body) return false;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(body);
      return true;
    }
  } catch (err) { /* 落到下面的老办法 */ }
  return rptLegacyCopy(body);
}

// 复制按钮的整套动作：拿最近一次体检的 Markdown → 复制 → 用 toast 说清成功 / 失败
async function rptCopyReport() {
  const text = rptMarkdownText();
  if (!text) {
    toast(aicText('rpt_empty') || '报告是空的：稍后重试或到运行日志看原因', 'err');
    return false;
  }
  const ok = await rptCopy(text);
  toast(ok ? (aicText('rpt_copy_ok') || '已复制 Markdown，可以直接粘贴')
    : (aicText('rpt_copy_failed') || '浏览器不允许复制，请在文本框里手动全选复制'), ok ? 'ok' : 'err');
  return ok;
}

async function rptLoad(force) {
  const days = Number(rptDaysKey(_rptDays));
  if (!force && _rptLast && _rptLast.days === days && Date.now() - _rptLast.at < RPT_CACHE_MS) {
    return _rptLast.data;
  }
  const data = await API.healthReport({ days });
  _rptLast = { days, data, at: Date.now() };
  return data;
}

function rptCardHtml(data) {
  const report = (data && data.report) || {};
  const sections = report.sections || {};
  const view = RPT_VIEWS.some(pair => pair[0] === _rptView) ? _rptView : 'render';
  const oredered = RPT_SECTION_ORDER.map(key => sections[key]).filter(Boolean);
  const extra = Object.keys(sections).map(key => sections[key])
    .filter(sec => sec && RPT_SECTION_ORDER.indexOf(String(sec.key)) < 0);
  const all = oredered.concat(extra);            // 后端以后多出一类也照常显示，不悄悄吞掉
  const markdown = rptMarkdownText();
  const chars = aicText('rpt_chars', { n: markdown.length }) || fillTpl('{n} 字', { n: markdown.length });
  return '<div class="card rpt-card" data-page="report">'
    + '<div class="card-h"><span class="card-title">' + Icon('file', 15)
    + esc(aicText('rpt_title') || '体检报告') + '</span>'
    + '<span class="card-hint">' + esc(aicText('rpt_sub')
      || '一次看全凭据、签到、账目、到期、作业、通知六类现状，可复制成 Markdown') + '</span>'
    + '<span class="card-h-actions">' + rptDaysBarHtml() + rptGeneratedHtml(data)
    + '<button class="btn sm" type="button" data-act="rpt-copy">' + Icon('copy', 13)
    + esc(aicText('rpt_copy') || '复制 Markdown') + '</button>'
    + '<button class="btn sm primary" type="button" data-act="rpt-refresh">' + Icon('refresh', 13)
    + esc(aicText('rpt_refresh') || '重新体检') + '</button></span></div>'
    + '<div class="card-b">'
    + '<div class="rpt-head"><b class="rpt-headline" data-role="rpt-headline">'
    + esc(rptHeadline({ total_attention: data.total_attention, unknown_sections: data.unknown_sections,
      headline: report.headline, headline_en: report.headline_en }))
    + '</b>' + rptViewsHtml() + '</div>'
    + '<div class="rpt-pane" data-role="rpt-pane-render"' + (view === 'render' ? '' : ' hidden') + '>'
    + all.map((sec, index) => rptSectionHtml(sec, index)).join('')
    + '<div class="rpt-advice" data-role="rpt-advice"><b>'
    + esc(aicText('rpt_advice_title') || '建议动作') + '</b>'
    + rptAdviceHtml(report.advice, report.advice_items) + '</div>'
    + '</div>'
    + '<div class="rpt-pane rpt-raw" data-role="rpt-pane-markdown"' + (view === 'markdown' ? '' : ' hidden') + '>'
    + '<textarea class="rpt-md" data-role="rpt-markdown" readonly spellcheck="false" aria-label="'
    + esc(aicText('rpt_view_markdown') || '原始 Markdown') + '">' + esc(markdown) + '</textarea>'
    + '<div class="rpt-raw-foot"><span class="hint">' + esc(chars) + ' · '
    + esc(aicText('rpt_markdown_hint')
      || '与命令行 python -m app.tools.health_report 同一份文本，原样可粘贴') + '</span>'
    + '<button class="btn sm" type="button" data-act="rpt-copy">' + Icon('copy', 13)
    + esc(aicText('rpt_copy') || '复制 Markdown') + '</button></div>'
    + '</div></div></div>';
}

async function pageHealthReport(opts) {
  const force = !!(opts && opts.force);
  let data = null;
  try {
    data = await rptLoad(force);
  } catch (err) {
    const reason = String((err && err.message) || err || '');
    const text = aicText('rpt_load_failed', { reason }) || fillTpl('体检报告生成失败：{reason}', { reason });
    return {
      html: '<div class="card rpt-card" data-page="report"><div class="card-h">'
        + '<span class="card-title">' + Icon('alert', 15) + esc(aicText('rpt_title') || '体检报告') + '</span></div>'
        + '<div class="card-b">' + emptyBlock(text, 'alert') + retryBlock('rpt-refresh') + '</div></div>',
      after() {},
    };
  }
  if (!data || !(data.markdown || data.markdown_en)) {
    return {
      html: '<div class="card rpt-card" data-page="report"><div class="card-b">'
        + emptyBlock(aicText('rpt_empty') || '报告是空的：稍后重试或到运行日志看原因', 'inbox')
        + '</div></div>',
      after() {},
    };
  }
  return { html: rptCardHtml(data), after() {} };
}
