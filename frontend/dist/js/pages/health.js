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
      + '</div></div>',
    after() {},
  };
}
