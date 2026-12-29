// 账号健康总览（2026-12-28）：GET /api/health/accounts —— 每个账号一行，一屏看清「还能不能用」。
//
// 六列：账号 / 平台、凭据状态、最后成功鉴权、近 7 天签到成功率、最近余额与来源、一句话原因；
// needs_attention 的行整行标红，原因列写清为什么（后端给的结构化字段，落成可翻译的整句词条）。
//
// 口径（和账号详情页对齐，同一件事不说两套话）：
//   · 凭据状态用 I18N.codeText（账号表「凭据活性」同一套词：活性正常 / 疑似已被吊销 / 已被吊销（终态）/
//     临时失败（可重试）/ 活性未知），不直接用后端 credential_state_label——那套写的是「正常 / 已吊销（终态）」，
//     同一件事两个说法会让人以为是两回事；
//   · 余额来源用 labels.js 的 balanceSourceText（积分中心「每日账目自检」同一张表：平台上报 / 余额接口 /
//     签到后余额 / 余额采样），后端 SOURCE_LABELS 的「签到读数 / 当天余额读数」不直接显示；
//   · 时间一律 fmtRel（相对时间），没有记录的成功率一律「未知」，绝不写 0%；
//   · 排序只由后端算一份（?sort=severity|name|last_auth|platform），前端切排序就带参数重新取，不在本地重排。
const HLTH_DAYS = 7;
// 排序项：[后端 sort 值, 中文兜底]。文案走词条，兜底只在 i18n.js 没加载时用
const HLTH_SORTS = [
  ['severity', '严重度优先'],
  ['name', '名称'],
  ['last_auth', '最近鉴权'],
  ['platform', '平台'],
];
const HLTH_CACHE_MS = 10000;
let _hlthSort = 'severity';
let _hlthCache = { at: 0, key: '', data: null };

// 后端只认这四个 sort；别的值（手改过的链接、旧缓存）一律回到默认严重度，不把 422 甩给用户
function hlthSortKey(sort) {
  const key = String(sort || '').trim().toLowerCase();
  return HLTH_SORTS.some(pair => pair[0] === key) ? key : 'severity';
}

function hlthSortText(key) {
  const hit = HLTH_SORTS.filter(pair => pair[0] === key)[0];
  return aicText('hlth_sort_' + key) || (hit ? hit[1] : key);
}

// 凭据状态 → 色标：吊销是终态（红），疑似吊销 / 临时失败（橙），活性正常（绿），未知（灰）
const HLTH_STATE_TONE = { alive: 'ok', stale: 'orange', revoked: 'failed', transient: 'orange', unknown: 'gray' };

function hlthStateTag(state) {
  const key = String(state || '').trim();
  const tone = key === 'revoked' ? 'failed' : (HLTH_STATE_TONE[key] || 'gray');
  // aicCodeText 对没登记的 code 给「未知状态」，不把原始 code 丢给用户
  return tag(tone, aicCodeText(key) || unknownText());
}

// 最后成功鉴权：相对时间（fmtRel），悬停看完整时刻；从没成功过就明写「从未成功鉴权」，不写「—」也不写天数
function hlthLastAuthHtml(row, nowMs) {
  const at = (row || {}).last_auth_ok_at;
  if (!at) {
    return '<span class="hlth-never" data-role="hlth-last-auth">'
      + esc(aicText('hlth_never_auth') || '从未成功鉴权') + '</span>';
  }
  const rel = fmtRel(at, { now: nowMs, placeholder: unknownText() });
  return '<span title="' + esc(fmtDT(at)) + '" data-role="hlth-last-auth">' + esc(rel) + '</span>';
}

// 近 N 天成功率：只有「窗口内有活动（total > 0）且后端给了数值」才算已知。
// 没有任何签到记录（total = 0 / success_rate = null）就是未知——绝不能用 0% 冒充「一次都没成功」。
function hlthRateKnown(checkin) {
  const c = checkin || {};
  const total = Number(c.total);
  if (!Number.isFinite(total) || total <= 0) return null;
  const rate = c.success_rate;
  if (rate === null || rate === undefined || rate === '') return null;
  const n = Number(rate);
  if (!Number.isFinite(n)) return null;
  // 百分比格式走 ui.js 的 fmtPct（1 位小数），与账号页 / 签到页同一个实现
  return { text: fmtPct(n * 100, 1, unknownText()), ok: Number(c.success) || 0, total };
}

function hlthRateCell(checkin) {
  const known = hlthRateKnown(checkin);
  if (!known) {
    return '<span class="hlth-unknown" data-role="hlth-rate" data-known="0">' + esc(unknownText()) + '</span>'
      + ' <small class="muted">' + esc(aicText('hlth_rate_unknown') || '无签到记录') + '</small>';
  }
  const detail = aicText('hlth_rate_detail', { ok: known.ok, total: known.total })
    || fillTpl('{ok}/{total} 次成功', { ok: known.ok, total: known.total });
  return '<span data-role="hlth-rate" data-known="1"><b>' + esc(known.text) + '</b>'
    + ' <small class="ck-sample">' + esc(detail) + '</small></span>';
}

// 最近余额与来源：known=false 一律「未知」；来源只给类型（与积分中心同一张表）；
// 旧版占位 0（source=placeholder_zero）单独写一句「不按 0 计」，别让人把占位值当成真实余额
function hlthBalanceCell(balance, nowMs) {
  const b = balance || {};
  const source = String(b.source || 'unknown');
  const known = b.known === true && b.points !== null && b.points !== undefined
    && Number.isFinite(Number(b.points));
  const chip = '<span class="chip" data-role="hlth-bal-source" data-source="' + esc(source) + '">'
    + esc(AIC_LABELS.balanceSourceText(source)) + '</span>';
  if (!known) {
    const note = source === 'placeholder_zero'
      ? (aicText('hlth_placeholder_zero') || '旧版占位值，不按 0 计')
      : (aicText('hlth_balance_unknown') || '余额未知');
    return '<span class="hlth-unknown" data-role="hlth-balance" data-known="0">' + esc(unknownText()) + '</span> '
      + chip + ' <small class="muted">' + esc(note) + '</small>';
  }
  const n = fmtGroup(b.points, unknownText());
  const points = aicText('hlth_balance_points', { n }) || fillTpl('{n} 积分', { n });
  // 余额快照的 day 是「日历日」不是时刻：交给 fmtDate 原样显示。
  // 用 fmtRel 会把 'YYYY-MM-DD' 按 UTC 零点解析，在 +08 时区显示成「2 小时前」——那是假时效
  const when = b.day ? ' <small class="muted">' + esc(fmtDate(b.day)) + '</small>' : '';
  return '<span data-role="hlth-balance" data-known="1"><b>' + esc(points) + '</b> ' + chip + when + '</span>';
}

// 一句话原因：用结构化字段拼可翻译的整句（后端 attention_reason 是中文长句，英文界面翻不了）。
// 判定与后端 services/account_health._attention 同一套条件，只是换成词条说。
function hlthReasonText(row) {
  const r = row || {};
  const state = String(r.credential_state || '');
  const rawDays = r.days_since_auth_ok;
  const days = (rawDays === null || rawDays === undefined || rawDays === '' || !Number.isFinite(Number(rawDays)))
    ? null : Number(rawDays);
  const c = r.checkin || {};
  const win = Number(c.window_days) || HLTH_DAYS;
  const failed = Number(c.failed) || 0;
  const total = Number(c.total) || 0;
  if (state === 'revoked') {
    return days === null
      ? (aicText('hlth_reason_revoked_never') || '凭据已被服务端吊销（终态，不会自动重试），从未成功鉴权过')
      : (aicText('hlth_reason_revoked_days', { n: days })
        || fillTpl('凭据已被服务端吊销（终态，不会自动重试），已 {n} 天没有成功鉴权', { n: days }));
  }
  if (state === 'stale') {
    return days === null
      ? (aicText('hlth_reason_stale_never') || '凭据疑似被吊销，从未成功鉴权过')
      : (aicText('hlth_reason_stale_days', { n: days })
        || fillTpl('凭据疑似被吊销，已 {n} 天没有成功鉴权', { n: days }));
  }
  if (state === 'transient') {
    return aicText('hlth_reason_transient', { n: win, f: failed })
      || fillTpl('最近一次鉴权失败是临时故障（可自动重试），近 {n} 天 {f} 次签到失败', { n: win, f: failed });
  }
  if (failed > 0) {
    return aicText('hlth_reason_failed', { n: win, t: total, f: failed })
      || fillTpl('近 {n} 天 {t} 次签到里 {f} 次失败', { n: win, t: total, f: failed });
  }
  return '';
}

function hlthReasonCell(row) {
  const r = row || {};
  if (!r.needs_attention) return '<span class="muted" data-role="hlth-reason">—</span>';
  const text = hlthReasonText(r) || (aicText('hlth_reason_unknown') || '原因未知');
  return tag('failed', aicText('hlth_attention') || '需要关注')
    + ' <span class="danger-text" data-role="hlth-reason">' + esc(text) + '</span>';
}

// 账号 / 平台：账号名与平台名是用户数据 / 品牌名，标 data-i18n-skip 免得被界面词条撞名翻掉
function hlthAccountCell(row) {
  const r = row || {};
  const name = String(r.alias || '') || ('#' + r.account_id);
  const platform = String(r.platform_name || r.platform || '');
  const sub = [r.username ? '@' + r.username : '', platform, '#' + r.account_id].filter(Boolean).join(' · ');
  return '<div class="hlth-acct"><b data-i18n-skip>' + esc(name) + '</b>'
    + '<small class="muted" data-i18n-skip>' + esc(sub) + '</small></div>';
}

// 一行：data-act="health-open" 让整行可点（app.js 的 #content 点击委托按 closest 找 data-act）
function hlthRowHtml(row, nowMs) {
  const r = row || {};
  const alert = !!r.needs_attention;
  return '<tr class="hlth-row' + (alert ? ' hlth-alert' : '') + '" data-role="hlth-row"'
    + ' data-id="' + esc(r.account_id) + '" data-act="health-open" data-arg="' + esc(r.account_id) + '">'
    + '<td>' + hlthAccountCell(r) + '</td>'
    + '<td>' + hlthStateTag(r.credential_state) + '</td>'
    + '<td>' + hlthLastAuthHtml(r, nowMs) + '</td>'
    + '<td>' + hlthRateCell(r.checkin) + '</td>'
    + '<td>' + hlthBalanceCell(r.balance, nowMs) + '</td>'
    + '<td class="hlth-reason-cell">' + hlthReasonCell(r) + '</td></tr>';
}

function hlthTableHtml(data, nowMs) {
  const rows = ((data || {}).accounts) || [];
  if (!rows.length) return emptyRow(6, aicText('hlth_empty') || '还没有账号', 'user');
  return rows.map(row => hlthRowHtml(row, nowMs)).join('');
}

// 排序切换：键值写进 _hlthSort，重画时由 hlthLoad 带 sort 重新取（排序实现只在后端一处）
function hlthSortBarHtml() {
  const active = hlthSortKey(_hlthSort);
  const buttons = HLTH_SORTS.map(pair => {
    const key = pair[0];
    const on = key === active;
    return '<button type="button" class="chip chip-btn' + (on ? ' active' : '') + '"'
      + ' data-act="health-sort" data-arg="' + esc(key) + '" aria-pressed="' + (on ? 'true' : 'false') + '">'
      + esc(aicText('hlth_sort_' + key) || pair[1]) + '</button>';
  }).join('');
  const label = aicText('hlth_sort_label') || '排序';
  return '<span class="hlth-sort" role="group" aria-label="' + esc(label) + '">'
    + '<span class="hint">' + esc(label) + '</span>' + buttons + '</span>';
}

function hlthChipsHtml(data) {
  const s = (data || {}).counts || {};
  const chip = (code, zh, value) => '<span class="chip">' + esc(aicText(code) || zh) + ' <b>'
    + esc(fmtInt(value, unknownText())) + '</b></span>';
  return chip('hlth_sum_total', '账号总数', s.total)
    + chip('hlth_attention', '需要关注', s.needs_attention)
    + chip('hlth_sum_unknown_rate', '成功率未知', s.unknown_checkin_rate)
    + chip('hlth_balance_unknown', '余额未知', s.unknown_balance);
}

// ---------------------------------------------------------------- 凭据健康周报（2026-12-29）
// GET /api/credentials/weekly?week=this|last —— 与 python -m app.tools.weekly_credential 同一份结论：
// 四块（本周 vs 上周 / 已修复 / 仍在使用中的即将到期 / 最需处理前 3 条）+ 未知单列 + Markdown（中英各一份）。
// 口径：
//   · 折起来不取数（不给服务白打一次），点开「查看周报」才取；切本周 / 上周带参数重新取，不在本地重算；
//   · 无事件写「本周无相关事件」，不印 0（后端 blocks.compare.<项>.known=false 就是这个意思）；
//     真为 0（上周 2 个、本周 0 个）照实写 0；
//   · 未知 / 判不了单列，既不并入失效也不算修复；
//   · 英文界面用后端那一份英文 Markdown 与英文标签（账号别名 / 平台名是数据，走 platform_name_en）。
const WK_WEEKS = ['this', 'last'];
const WK_CACHE_MS = 60000;
let _wkWeek = 'this';
let _wkOpen = false;
// 选中的历史周（该周周一的 ISO 日期，空串 = 实时预览）。历史周**读存档**，不按当前库重算：
// 今天库里又坏了两张凭据，不该把上周的周报改写成今天的样子。
let _wkArchive = '';
let _wkCache = { at: 0, key: '', data: null };
let _wkHistory = { at: 0, items: null };

// 周报这一块的文案：中文在 i18n.js 的 TEXT 表里，英文由 I18N.t 的字典在**拼 HTML 时**就翻好
// （不靠 DOM observer 事后翻：英文界面下这一块的第一帧就不该出现中文）
function weeklyLang() {
  return (typeof window !== 'undefined' && window.I18N && I18N.lang === 'en') ? 'en' : 'zh';
}

function wkText(code, fallback) {
  const zh = aicText(code) || fallback;
  if (weeklyLang() !== 'en') return zh;
  const t = window.I18N && I18N.t;
  return t ? t(zh) : zh;
}

function weeklyWeekKey(week) {
  const key = String(week || '').trim().toLowerCase();
  return WK_WEEKS.indexOf(key) >= 0 ? key : 'this';
}

// app.js 的动作表用这几个入口（不放中文、不做判断）
function weeklyOpen(open) { _wkOpen = !!open; return _wkOpen; }
function weeklyRefresh() {
  _wkCache = { at: 0, key: '', data: null };
  _wkHistory = { at: 0, items: null };
}
function weeklySetWeek(week) {
  _wkWeek = weeklyWeekKey(week);
  _wkArchive = '';                       // 切回本周 / 上周 = 实时预览
  weeklyRefresh();
  _wkOpen = true;
  return _wkWeek;
}

// 历史周（下拉）：值是该周周一；空串 = 回到实时预览
function weeklySetArchive(start) {
  const key = String(start || '').trim();
  _wkArchive = /^\d{4}-\d{2}-\d{2}$/.test(key) ? key : '';
  weeklyRefresh();
  _wkOpen = true;
  return _wkArchive;
}

async function weeklyLoad(force) {
  const cacheKey = _wkArchive ? 'archive:' + _wkArchive : _wkWeek;
  if (!force && _wkCache.data && _wkCache.key === cacheKey && Date.now() - _wkCache.at < WK_CACHE_MS) {
    return _wkCache.data;
  }
  // 已存档走 archived 参数（读存档），本周 / 上周走 week（现算）——同一个接口，source 字段区分
  const data = await API.credentialWeekly(_wkArchive ? { archived: _wkArchive } : { week: _wkWeek });
  _wkCache = { at: Date.now(), key: cacheKey, data };
  return data;
}

// 存档清单（历史周下拉的选项）：取不到就当没有历史周，不让整张卡片跟着失败
async function weeklyHistoryLoad() {
  if (typeof API.credentialWeeklyHistory !== 'function') return [];
  if (_wkHistory.items && Date.now() - _wkHistory.at < WK_CACHE_MS * 5) return _wkHistory.items;
  try {
    const data = await API.credentialWeeklyHistory();
    const items = (data && data.items) || [];
    _wkHistory = { at: Date.now(), items };
    return items;
  } catch (err) {
    _wkHistory = { at: Date.now(), items: [] };
    return [];
  }
}

function weeklyCurrentMarkdown() {
  const data = _wkCache.data;
  if (!data) return '';
  return weeklyLang() === 'en' ? (data.markdown_en || data.markdown || '') : (data.markdown || '');
}

async function weeklyCopyMarkdown() {
  const box = typeof document !== 'undefined' ? document.querySelector('[data-role="weekly-markdown"]') : null;
  const text = (box && typeof box.value === 'string' && box.value) || weeklyCurrentMarkdown();
  if (!text) return false;
  if (box && typeof box.focus === 'function') box.focus();
  let ok = false;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      ok = true;
    }
  } catch (err) {
    ok = false;
  }
  toast(ok ? (aicText('rpt_copy_ok') || '已复制 Markdown，可以直接粘贴')
    : (aicText('rpt_copy_failed') || '浏览器不允许复制，请在文本框里手动全选复制'), ok ? 'ok' : 'err');
  return ok;
}

function weeklyStamp(value) {
  const raw = String(value || '');
  return raw ? raw.slice(0, 16).replace('T', ' ') : '';
}

function weeklyDay(value) {
  const raw = String(value || '');
  return raw.length >= 10 ? raw.slice(5, 10) : raw;
}

function weeklyDelta(value) {
  const n = Number(value) || 0;
  return n > 0 ? '+' + n : String(n);
}

function weeklyHours(value) {
  const n = Number(value);
  return Number.isFinite(n) ? String(Math.round(n * 10) / 10) : unknownText();
}

// 「别名（平台）」：括号两种语言不同；账号别名与平台名是数据，原样显示（不翻译）
function weeklyWho(item) {
  const alias = esc(String((item && item.alias) || ''));
  const name = esc(String((item && (weeklyLang() === 'en' ? item.platform_name_en : item.platform_name)) || ''));
  if (!name) return alias;
  return weeklyLang() === 'en' ? alias + ' (' + name + ')' : alias + '\uff08' + name + '\uff09';
}

function weeklyCell(list, en) {
  const picked = (en ? list.v : list.e) || [];
  return esc(picked.join(weeklyLang() === 'en' ? ', ' : '、'));
}

function weeklyFoldedHtml() {
  return '<div class="card wk-card" data-role="weekly-card">'
    + '<div class="card-h"><span class="card-title">' + Icon('alert', 15)
    + esc(wkText('wk_title', '凭据健康周报')) + '</span>'
    + '<span class="card-hint">' + esc(wkText('wk_sub',
      '这一周凭据在变好还是变差：本周与上周对比、已修复、仍在使用中的即将到期、最需处理前 3 条')) + '</span>'
    + '<span class="card-h-actions"><button class="btn sm" type="button" data-act="weekly-open">'
    + Icon('file', 13) + esc(wkText('wk_open', '查看周报')) + '</button></span></div></div>';
}

function weeklyFailedHtml(err) {
  const reason = String((err && err.message) || err || '');
  return '<div class="card wk-card" data-role="weekly-card"><div class="card-h"><span class="card-title">'
    + Icon('alert', 15) + esc(wkText('wk_title', '凭据健康周报')) + '</span></div><div class="card-b">'
    + emptyBlock((aicText('wk_load_failed') || '周报生成失败') + '：' + reason, 'alert')
    + retryBlock('weekly-refresh') + '</div></div>';
}

function weeklyWeeksHtml(history) {
  const chips = WK_WEEKS.map(function (week) {
    const on = week === _wkWeek && !_wkArchive;
    const label = week === 'this' ? wkText('wk_this', '本周') : wkText('wk_last', '上周');
    return '<button class="btn sm' + (on ? ' active' : '') + '" type="button" data-act="weekly-week" data-arg="'
      + week + '" aria-pressed="' + (on ? 'true' : 'false') + '">' + esc(label) + '</button>';
  }).join('');
  const items = history || [];
  // 还没有任何存档时不能什么都不显示（2026-12-29）：说清「现在没有」以及什么时候会有，
  // 不让人以为下拉坏了。存档由每周一 09:00 的作业生成，读的是那一刻的库。
  if (!items.length) {
    return '<span class="wk-weeks">' + chips + '</span>'
      + '<span class="hint" data-role="weekly-archive-empty">'
      + esc(wkText('wk_archive_empty', '还没有存档，周一 09:00 自动生成')) + '</span>';
  }
  // 历史周只列**已存档**的那些（每周一生成一条）；选中的那一周用 selected 标住
  const options = items.map(function (item) {
    const start = String((item && item.week_start) || '');
    const label = weeklyDay(start) + ' ~ ' + weeklyDay((item && item.week_end) || '')
      + (String((item && item.state) || '') === 'failed' ? '（' + wkText('wk_state_failed', '生成失败') + '）' : '');
    return '<option value="' + esc(start) + '"' + (start === _wkArchive ? ' selected' : '') + '>'
      + esc(label) + '</option>';
  }).join('');
  return '<span class="wk-weeks">' + chips
    + '<select class="wk-archive" data-change="weekly-archive" data-role="weekly-archive-select" aria-label="'
    + esc(wkText('wk_archive_pick', '历史周存档')) + '">'
    + '<option value=""' + (_wkArchive ? '' : ' selected') + '>' + esc(wkText('wk_archive_placeholder', '历史周…')) + '</option>'
    + options + '</select></span>';
}

//: 三项对比：[后端 key, 词条 code, 中文兜底]
const WK_METRICS = [
  ['dead', 'wk_metric_dead', '新增到期 / 失效'],
  ['expiring', 'wk_metric_expiring', '新增即将到期'],
  ['renew_failed', 'wk_metric_renew', '新增续期失败'],
];

function weeklyCompareHtml(blocks) {
  const compare = (blocks && blocks.compare) || {};
  const rows = WK_METRICS.map(function (pair) {
    const item = compare[pair[0]] || {};
    // known=false = 本周和上周都没有数据：写「本周无相关事件」，不写 0
    const cells = item.known
      ? '<td class="num">' + esc(String(Number(item.this) || 0)) + '</td>'
        + '<td class="num">' + esc(String(Number(item.last) || 0)) + '</td>'
        + '<td class="num">' + esc(weeklyDelta(item.delta)) + '</td>'
      : '<td class="hint" colspan="3">' + esc(wkText('wk_no_events', '本周无相关事件')) + '</td>';
    return '<tr data-role="weekly-compare-row" data-key="' + pair[0] + '"><th>'
      + esc(wkText(pair[1], pair[2])) + '</th>' + cells + '</tr>';
  }).join('');
  return '<div class="table-wrap"><table class="wk-table"><thead><tr><th>'
    + esc(wkText('wk_col_metric', '指标')) + '</th><th>' + esc(wkText('wk_this', '本周')) + '</th><th>'
    + esc(wkText('wk_last', '上周')) + '</th><th>' + esc(wkText('wk_col_delta', '变化')) + '</th>'
    + '</tr></thead><tbody>' + rows + '</tbody></table></div>';
}

function weeklyEmptyHtml(code, fallback) {
  return '<p class="hint">' + esc(wkText(code, fallback)) + '</p>';
}

function weeklyFixedHtml(blocks) {
  const rows = (blocks && blocks.fixed) || [];
  if (!rows.length) return weeklyEmptyHtml('wk_empty_fixed', '本周没有从告警状态恢复的账号');
  const body = rows.map(function (item) {
    return '<tr data-role="weekly-fixed-item" data-id="' + esc(String(item.account_id)) + '">'
      + '<td>' + weeklyWho(item) + '</td>'
      + '<td>' + esc(weeklyDay(item.last_alert_date)) + '</td>'
      + '<td>' + esc(weeklyDay(item.recovered_from)) + ' ~ ' + esc(weeklyDay(item.recovered_to)) + '</td>'
      + '<td>' + weeklyCell({ v: item.kind_labels, e: item.kind_labels_en }) + '</td></tr>';
  }).join('');
  return '<div class="table-wrap"><table class="wk-table"><thead><tr><th>'
    + esc(wkText('wk_col_account', '账号 / 平台')) + '</th><th>' + esc(wkText('wk_col_last_alert', '上次异常'))
    + '</th><th>' + esc(wkText('wk_col_recovered', '恢复于')) + '</th><th>'
    + esc(wkText('wk_col_kind', '类型')) + '</th></tr></thead><tbody>' + body + '</tbody></table></div>';
}

function weeklyUpcomingHtml(blocks) {
  const rows = (blocks && blocks.upcoming) || [];
  if (!rows.length) return weeklyEmptyHtml('wk_empty_upcoming', '这个窗口内没有即将到期的凭据');
  const en = weeklyLang() === 'en';
  const body = rows.map(function (item) {
    return '<tr data-role="weekly-upcoming-item" data-id="' + esc(String(item.account_id)) + '">'
      + '<td>' + weeklyWho(item) + '</td>'
      + '<td>' + esc(weeklyStamp(item.expire_at)) + '</td>'
      + '<td class="num">' + esc(weeklyHours(item.expires_in_hours)) + '</td>'
      + '<td>' + esc(String((en ? item.action_label_en : item.action_label) || '')) + '</td></tr>';
  }).join('');
  return '<div class="table-wrap"><table class="wk-table"><thead><tr><th>'
    + esc(wkText('wk_col_account', '账号 / 平台')) + '</th><th>' + esc(wkText('wk_col_expire', '到期'))
    + '</th><th>' + esc(wkText('wk_col_hours', '剩余小时')) + '</th><th>'
    + esc(wkText('wk_col_action', '建议')) + '</th></tr></thead><tbody>' + body + '</tbody></table></div>';
}

function weeklyTopHtml(blocks) {
  const rows = (blocks && blocks.top) || [];
  if (!rows.length) return weeklyEmptyHtml('wk_empty_top', '现在没有需要人工处理的凭据事件');
  const en = weeklyLang() === 'en';
  const body = rows.map(function (item) {
    return '<tr data-role="weekly-top-item" data-id="' + esc(String(item.account_id)) + '">'
      + '<td>' + weeklyWho(item) + '</td>'
      + '<td>' + esc(String((en ? item.kind_label_en : item.kind_label) || item.kind || '')) + '</td>'
      + '<td>' + esc(String((en ? item.reason_en : item.reason) || '')) + '</td>'
      + '<td>' + esc(String((en ? item.action_label_en : item.action_label) || '')) + '</td></tr>';
  }).join('');
  return '<div class="table-wrap"><table class="wk-table"><thead><tr><th>'
    + esc(wkText('wk_col_account', '账号 / 平台')) + '</th><th>' + esc(wkText('wk_col_state', '状态'))
    + '</th><th>' + esc(wkText('wk_col_reason', '原因')) + '</th><th>'
    + esc(wkText('wk_col_action', '建议')) + '</th></tr></thead><tbody>' + body + '</tbody></table></div>';
}

function weeklyUnknownHtml(blocks) {
  const unknown = (blocks && blocks.unknown) || {};
  const groups = [
    ['expiry_unknown', 'wk_unknown_expiry', '到期时间判不出来（仍在使用中）'],
    ['expired_unknown', 'wk_unknown_expired', '已失效但到期时刻也不知道'],
    ['liveness_unknown', 'wk_unknown_liveness', '活性判不了'],
  ].filter(function (group) { return (unknown[group[0]] || []).length; });
  if (!groups.length) return weeklyEmptyHtml('wk_empty_unknown', '没有未知项');
  const en = weeklyLang() === 'en';
  const colon = en ? ': ' : '\uff1a';
  const sep = en ? ', ' : '\u3001';
  const items = groups.map(function (group) {
    const names = (unknown[group[0]] || []).map(function (item) {
      const alias = esc(String(item.alias || ''));
      const platform = esc(String((en ? item.platform_name_en : item.platform_name) || ''));
      return platform ? (en ? alias + ' (' + platform + ')' : alias + '\uff08' + platform + '\uff09') : alias;
    }).join(sep);
    return '<li>' + esc(wkText(group[1], group[2])) + colon + names + '</li>';
  }).join('');
  return '<ul class="wk-unknown">' + items + '</ul>';
}

function weeklyStatsHtml(snapshot) {
  const snap = snapshot || {};
  if (!Number(snap.total)) return weeklyEmptyHtml('wk_empty_snapshot', '库里还没有账号：先添加账号，周报才有可比的数');
  const items = [
    ['wk_stat_total', '在册账号', snap.total],
    ['wk_stat_ok', '正常', snap.ok],
    ['wk_stat_expiring', '即将到期', snap.expiring_soon],
    ['wk_stat_expired', '已失效', snap.expired],
    ['wk_stat_unread', '未读告警', snap.unread_alerts],
  ];
  return '<div class="wk-stats">' + items.map(function (item) {
    return '<span class="wk-stat"><b>' + esc(String(Number(item[2]) || 0)) + '</b><small>'
      + esc(wkText(item[0], item[1])) + '</small></span>';
  }).join('') + '</div>';
}

function weeklyCardHtml(data, history) {
  const blocks = (data && data.blocks) || {};
  const en = weeklyLang() === 'en';
  const headline = String((en ? data.headline_en : data.headline) || data.headline || '');
  const markdown = en ? (data.markdown_en || data.markdown || '') : (data.markdown || '');
  const win = (data && data.window) || {};
  const windowText = [weeklyDay(win.start), weeklyDay(win.end)].filter(Boolean).join(' ~ ');
  // 这一份是现算的还是存档的：source 由后端给（live / archive），老响应用 _wkArchive 兜底
  const source = String((data && data.source) || (_wkArchive ? 'archive' : 'live'));
  const state = String((data && data.state) || '');
  const note = source === 'archive'
    ? '<span class="hint" data-role="weekly-archive-note">'
      + esc(wkText('wk_archive_note', '历史周：读的是每周一生成的存档，不按当前库重算'))
      + '</span>'
    : (_wkWeek === 'last'
      ? '<span class="hint" data-role="weekly-last-note">'
        + esc(wkText('wk_note_last', '上周视图：以上周日为「现在」重算，与命令行 --at 同一口径；标题里的「今天」就是上周日'))
        + '</span>'
      : '');
  // 存档态标记：empty = 「本周无相关事件」，是**正常态**（不是空白、也不是失败）
  const stateChip = source === 'archive'
    ? '<span class="chip" data-role="weekly-source" data-source="archive">'
      + esc(wkText('wk_from_archive', '存档')) + '</span>'
      + (state === 'empty'
        ? '<span class="chip ok" data-role="weekly-state" data-state="empty">'
          + esc(wkText('wk_no_events', '本周无相关事件')) + '</span>'
        : '')
      + (state === 'failed'
        ? '<span class="chip warn" data-role="weekly-state" data-state="failed">'
          + esc(wkText('wk_state_failed', '生成失败')) + '</span>'
        : '')
    : '<span class="chip" data-role="weekly-source" data-source="live">'
      + esc(wkText('wk_live', '实时预览')) + '</span>';
  return '<div class="card wk-card" data-role="weekly-card" data-source="' + esc(source)
    + '" data-week="' + esc(String((data && data.week) || _wkWeek)) + '">'
    + '<div class="card-h"><span class="card-title">' + Icon('alert', 15)
    + esc(wkText('wk_title', '凭据健康周报')) + '</span>'
    + '<span class="card-hint">' + esc(wkText('wk_sub',
      '这一周凭据在变好还是变差：本周与上周对比、已修复、仍在使用中的即将到期、最需处理前 3 条')) + '</span>'
    + '<span class="card-h-actions">' + stateChip + weeklyWeeksHtml(history)
    + '<button class="btn sm" type="button" data-act="weekly-refresh">' + Icon('refresh', 13)
    + esc(wkText('wk_refresh', '刷新')) + '</button>'
    + '<button class="btn sm" type="button" data-act="weekly-copy">' + Icon('copy', 13)
    + esc(wkText('wk_copy', '复制 Markdown')) + '</button>'
    + '<button class="btn sm" type="button" data-act="weekly-close">' + esc(wkText('wk_close', '收起'))
    + '</button></span></div>'
    + '<div class="card-b">'
    + '<div class="wk-head"><b class="wk-headline" data-role="weekly-headline">' + esc(headline) + '</b>'
    + (windowText ? '<span class="hint" data-role="weekly-window">' + esc(windowText) + '</span>' : '')
    + note + '</div>'
    + weeklyStatsHtml(blocks.snapshot)
    + '<div class="wk-block" data-role="weekly-block" data-key="compare"><h4>'
    + esc(wkText('wk_sec_compare', '本周 vs 上周')) + '</h4>' + weeklyCompareHtml(blocks) + '</div>'
    + '<div class="wk-block" data-role="weekly-block" data-key="fixed"><h4>'
    + esc(wkText('wk_sec_fixed', '已修复（本周内从告警恢复、此刻正常）')) + '</h4>' + weeklyFixedHtml(blocks) + '</div>'
    + '<div class="wk-block" data-role="weekly-block" data-key="upcoming"><h4>'
    + esc(wkText('wk_sec_upcoming', '仍在使用中的即将到期')) + '</h4>' + weeklyUpcomingHtml(blocks) + '</div>'
    + '<div class="wk-block" data-role="weekly-block" data-key="top"><h4>'
    + esc(wkText('wk_sec_top', '最需处理前 3 条')) + '</h4>' + weeklyTopHtml(blocks) + '</div>'
    + '<div class="wk-block" data-role="weekly-unknown"><h4>'
    + esc(wkText('wk_sec_unknown', '未知 / 判不了（不并入失效与修复）')) + '</h4>' + weeklyUnknownHtml(blocks) + '</div>'
    + '<details class="wk-raw"><summary>' + esc(wkText('wk_raw', '原始 Markdown')) + '</summary>'
    + '<textarea class="wk-md" data-role="weekly-markdown" readonly spellcheck="false" aria-label="'
    + esc(wkText('wk_raw', '原始 Markdown')) + '">' + esc(markdown) + '</textarea>'
    + '<div class="wk-raw-foot"><span class="hint">'
    + esc(wkText('wk_markdown_hint', '与命令行 python -m app.tools.weekly_credential 同一份文本，原样可粘贴'))
    + '</span><button class="btn sm" type="button" data-act="weekly-copy">' + Icon('copy', 13)
    + esc(wkText('wk_copy', '复制 Markdown')) + '</button></div></details>'
    + '</div></div>';
}

// 折叠时不取数；点开「查看周报」之后才取（失败给原因 + 重试，不把 500 甩给用户）
async function weeklySectionHtml() {
  if (!_wkOpen) return weeklyFoldedHtml();
  try {
    const data = await weeklyLoad();
    // 存档清单只用来填下拉；取不到也不影响这一份周报本身
    const history = await weeklyHistoryLoad();
    return weeklyCardHtml(data, history);
  } catch (err) {
    return weeklyFailedHtml(err);
  }
}

// 数据加载：10 秒缓存（切排序 / 刷新才会重取），缓存按 sort 分键，切回原排序不会拿错数据
async function hlthLoad(force) {
  const sort = hlthSortKey(_hlthSort);
  const key = sort + ':' + HLTH_DAYS;
  if (!force && _hlthCache.data && _hlthCache.key === key && Date.now() - _hlthCache.at < HLTH_CACHE_MS) {
    return _hlthCache.data;
  }
  const data = await API.healthAccounts({ sort, days: HLTH_DAYS });
  _hlthCache = { at: Date.now(), key, data };
  return data;
}

function hlthRefresh() { _hlthCache = { at: 0, key: '', data: null }; }

// app.js 的动作表用这几个入口（不放中文、不做判断，判定都在上面）
function healthSetSort(sort) {
  _hlthSort = hlthSortKey(sort);
  hlthRefresh();
  return _hlthSort;
}

// 点行：先切到「账号详情」页再开这个账号的详情（与全局搜索里点账号的行为一致）
function healthOpen(id) {
  const accountId = Number(id);
  if (!Number.isFinite(accountId) || accountId <= 0) return null;
  const step = (typeof render === 'function') ? render('accounts') : null;
  return Promise.resolve(step).then(() => openAccountDetail(accountId));
}

async function pageHealth() {
  const data = (await hlthLoad()) || {};
  const at = parseDateMs(data.generated_at);
  const now = at === null ? Date.now() : at;
  const win = Number(data.window_days) || HLTH_DAYS;
  const rel = at === null ? '' : fmtRel(at, { now, placeholder: unknownText() });
  const generated = at === null ? ''
    : ' <span class="hint">' + esc(aicText('hlth_generated', { at: rel }) || fillTpl('数据生成于 {at}', { at: rel })) + '</span>';
  const sub = aicText('hlth_sub', { n: win })
    || fillTpl('每个账号一行：凭据状态、最后成功鉴权、近 {n} 天签到成功率、最近余额与来源', { n: win });
  const colRate = aicText('hlth_col_rate', { n: win }) || fillTpl('近 {n} 天成功率', { n: win });
  return {
    html: '<div class="card">'
      + '<div class="card-h"><span class="card-title">' + Icon('alert', 15)
      + esc(aicText('hlth_title') || '账号健康') + '</span>'
      + '<span class="card-hint">' + esc(sub) + '</span>'
      + '<span class="card-h-actions">' + hlthChipsHtml(data) + generated
      + '<button class="btn sm" type="button" data-act="health-refresh">' + Icon('refresh', 13)
      + esc(aicText('hlth_refresh') || '刷新') + '</button></span></div>'
      + '<div class="card-b">'
      + '<div class="hlth-bar">' + hlthSortBarHtml() + '</div>'
      + '<div class="table-wrap"><table class="hlth-table">'
      + '<thead><tr>'
      + '<th>' + esc(aicText('hlth_col_account') || '账号 / 平台') + '</th>'
      + '<th>' + esc(aicText('hlth_col_cred') || '凭据状态') + '</th>'
      + '<th>' + esc(aicText('hlth_col_last_auth') || '最后成功鉴权') + '</th>'
      + '<th>' + esc(colRate) + '</th>'
      + '<th>' + esc(aicText('hlth_col_balance') || '最近余额与来源') + '</th>'
      + '<th class="hlth-reason-cell">' + esc(aicText('hlth_col_reason') || '原因') + '</th>'
      + '</tr></thead>'
      + '<tbody>' + hlthTableHtml(data, now) + '</tbody></table></div>'
      + '<p class="hint">' + esc(aicText('hlth_hint')
        || '凭据状态与账号详情页同一套词；成功率按签到记录算，没有记录就是未知，不按 0% 计；点一行去账号详情。') + '</p>'
      + '</div></div>'
      + await weeklySectionHtml(),
    after() {},
  };
}
