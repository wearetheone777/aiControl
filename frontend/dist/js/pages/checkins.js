// 每日签到状态面板（F132）：按天摊开每个账号的签到状态、积分变化、通道、失败原因、尝试次数与连签。
// 数据来自 /api/checkins/daily?date=YYYY-MM-DD（后端统一算概览口径）；筛选 / 分组 / 排序在前端做。
// 交互全部走 data-ck-* 委托，不往 app.js 的动作表里加东西。
let _ckDate = '';             // '' = 今天（以服务端日期为准）
let _ckState = 'all';         // all / success / already / failed / no_activity / not_run
let _ckPlatform = '';         // 平台 key
let _ckChannel = '';          // http / browser / ... / __none 未记录
let _ckQuery = '';
let _ckSort = 'problem';      // problem 问题优先 / account 按账号 / points 按得分 / time 按完成时间
let _ckGroup = 'list';        // list 列表 / platform 按平台 / state 按状态
let _ckLastDate = '';         // 最近一次渲染的日期与今天（日期前后切换用）
let _ckLastToday = '';
const _ckCache = new Map();   // 日期 -> {at, data}
const CK_CACHE_MS = 10000;
const CK_CHANNEL = { http: 'HTTP 接口', rpc: '客户端代发', cdp: '客户端接管', gui: '界面点击',
  browser: '浏览器', mock: '演示', platform_client: '平台客户端', none: '通道不可用' };
const CK_STATE_KEYS = ['failed', 'success', 'already', 'no_activity', 'not_run'];
// 五态文案与账号详情共用 ui.js 的同一份（2026-12-28 统一：already 两页不再一个写「已签」一个写「已签到」，
// 得分一处写 0 一处写 ±0）。这里直接引用 ui.js 的 CHECKIN_STATE_*，不再另存一份别名——
// 顶层不立即求值，单文件加载（本文件自己的用例）也不会因为拿不到 ui.js 而报错。
const CK_ACCT_STATUS = { disabled: '账号停用', expired: '登录失效', restricted: '受限', deleted: '已删除' };

function ckN(n) { return fmtGroup(n, unknownText()); }
// 余额可能是 null（平台没在签到响应里给、实时余额接口也没取到）：显示占位符，不能当 0
function ckPts(n) { return (n === null || n === undefined || n === '') ? '—' : ckN(n); }
function ckSigned(n) {
  n = Number(n || 0);
  return n > 0 ? '+' + ckN(n) : n < 0 ? ckN(n) : '±0';
}
// 账号显示名：优先平台昵称 / 用户名（同平台多个账号靠它区分），取不到才回落到别名
function ckDisplay(x) {
  const alias = x.alias || ('#' + x.account_id);
  const username = x.username || '';
  return { alias, username, name: username || alias, aliasDiffers: !!(username && alias !== username) };
}
function ckAddDays(iso, delta) {
  const d = new Date(String(iso) + 'T00:00:00');
  d.setDate(d.getDate() + delta);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

async function ckLoad(force) {
  const key = _ckDate || '__today__';
  const hit = _ckCache.get(key);
  if (!force && hit && Date.now() - hit.at < CK_CACHE_MS) return hit.data;
  const data = await API.checkinsDaily(_ckDate || '');
  _ckCache.set(key, { at: Date.now(), data });
  return data;
}
async function ckRefresh() {
  _ckCache.clear();
  await render('checkins');
}
// 未知余额的手动出口：走现成的「刷新余额」动作（只读回读平台余额 + 校准本地流水），
// 不改写这条签到记录的「签到后余额」——历史上没拿到就是没拿到，如实留着未知。
async function ckRefreshBalance(accountId) {
  if (!accountId) return;
  let unit = null;
  try {
    const out = await API.runAction(accountId, { action: 'balance_sync' });
    unit = Array.isArray(out) ? out[0] : out;
  } catch (err) {
    return toast(err.message || '刷新余额失败', 'err');
  }
  _ckCache.clear();
  await render('checkins');
  if (unit) toast(unit.message || '余额已刷新', unit.result === 'ok' ? 'ok' : 'err');
}
function ckResetFilters() {
  _ckState = 'all';
  _ckPlatform = '';
  _ckChannel = '';
  _ckQuery = '';
  _ckSort = 'problem';
  _ckGroup = 'list';
}

// ---- 筛选 / 排序
function ckChannelKey(x) { return x.has_record ? (x.channel || '__none') : '__norun'; }
function ckFilter(rows) {
  const q = String(_ckQuery || '').trim().toLowerCase();
  return rows.filter(x => {
    if (_ckState !== 'all' && x.state !== _ckState) return false;
    if (_ckPlatform && x.platform !== _ckPlatform) return false;
    if (_ckChannel && ckChannelKey(x) !== _ckChannel) return false;
    if (!q) return true;
    const hay = [x.username, x.username ? '@' + x.username : '', x.alias, x.platform, x.platform_name,
      '#' + x.account_id, x.result, x.code,
      x.message, (x.failed || []).join(' '), x.group_name, (x.tags || []).join(' '),
      CK_CHANNEL[x.channel] || '', signinSourceLabel(x.detail)].join(' ').toLowerCase();
    return hay.includes(q);
  });
}
function ckSortRows(rows) {
  const arr = rows.slice();
  const byName = (a, b) => String(a.username || a.alias || '').localeCompare(String(b.username || b.alias || ''), 'zh-Hans-CN')
    || a.account_id - b.account_id;
  if (_ckSort === 'account') arr.sort(byName);
  else if (_ckSort === 'points') arr.sort((a, b) => (b.gained_points || 0) - (a.gained_points || 0) || byName(a, b));
  else if (_ckSort === 'time') arr.sort((a, b) =>
    String(b.finished_at || '').localeCompare(String(a.finished_at || '')) || byName(a, b));
  else arr.sort((a, b) => (CHECKIN_STATE_PRIORITY[a.state] - CHECKIN_STATE_PRIORITY[b.state])
    || String(a.platform || '').localeCompare(String(b.platform || '')) || byName(a, b));
  return arr;
}

// ---- 小部件
function ckStateTag(x) {
  const tone = CHECKIN_STATE_TONE[x.state] || 'gray';
  return `<span class="tag ${tone}">${esc(CHECKIN_STATE_NAME[x.state] || x.state)}</span>`;
}
function ckRawChips(x) {
  if (!x.has_record) return '';
  const result = x.result && x.result !== 'ok' && x.result !== 'already'
    ? `<span class="chip mono ck-raw">${esc(x.result)}</span>` : '';
  const code = x.code && x.code !== x.result ? `<span class="chip mono ck-code">${esc(x.code)}</span>` : '';
  return result + code;
}
function ckChannelChip(x) {
  if (!x.has_record) return '<span class="chip ck-muted-chip">—</span>';
  if (!x.channel) {
    return `<span class="chip ck-muted-chip" title="这条记录写入时还没有采集通道">未记录</span>` + signinSourceChip(x.detail);
  }
  return `<span class="chip">${esc(CK_CHANNEL[x.channel] || x.channel)}</span>` + signinSourceChip(x.detail);
}
function ckFacts(x) {
  if (!x.has_record) {
    return `<div class="ck-facts ck-facts-empty"><span class="muted">当天没有签到记录</span></div>`;
  }
  const gain = Number(x.gained_points) || 0;
  const afterKnown = x.points_after !== null && x.points_after !== undefined;
  const deltaKnown = x.delta !== null && x.delta !== undefined;
  const delta = deltaKnown ? (Number(x.delta) || 0) : null;
  const streak = Number(x.streak_days) || 0;
  const streakSource = x.streak_source === 'platform_checkin'
    ? `<span class="chip ck-muted-chip" title="平台侧累计打卡天数">平台累计</span>`
    : (x.streak_source === 'local' || x.streak_source === 'local_daily_points'
      ? `<span class="chip ck-muted-chip" title="按本机签到记录推算">本机统计</span>`
      : (x.streak_source === 'reported'
        ? `<span class="chip ck-muted-chip" title="平台上报的连签天数">平台上报</span>` : ''));
  const deltaCls = delta === null ? 'muted' : (delta > 0 ? 'pos' : delta < 0 ? 'neg' : 'muted');
  // 未知余额：占位 + 一句原因 + 现成的「刷新余额」入口（只读回读余额、校准流水，不改这条签到记录）
  const unknown = afterKnown ? '' : `<span class="chip ck-muted-chip ck-unknown" title="${esc(x.points_note || '平台未在签到响应里返回余额')}">未知</span>`
    + `<button type="button" class="btn sm ghost ck-balance" data-ck-act="balance" data-arg="${x.account_id}">${Icon('refresh', 12)}<span>刷新余额</span></button>`;
  const attempts = Number(x.attempts) || 0;
  return `<div class="ck-facts">
    <div class="ck-fact"><span class="ck-fact-label">本次得分</span>
      <div class="ck-fact-value ck-gain ${gain > 0 ? 'pos' : 'muted'}">${gain > 0 ? '+' + ckN(gain) : '0'}<small>积分</small></div></div>
    <div class="ck-fact"><span class="ck-fact-label">积分变化</span>
      <div class="ck-fact-value ck-pts-move">${ckPts(x.points_before)} ${Icon('arrow', 11)} <b>${ckPts(x.points_after)}</b>
        <span class="ck-delta ${deltaCls}">${delta === null ? '—' : ckSigned(delta)}</span>${unknown}</div></div>
    <div class="ck-fact"><span class="ck-fact-label">通道</span>
      <div class="ck-fact-value">${ckChannelChip(x)}</div></div>
    <div class="ck-fact"><span class="ck-fact-label">${streakLabel(x.streak_source, '连签天数')}</span>
      <div class="ck-fact-value">${ckN(streak)} 天 ${streakSource}</div></div>
    <div class="ck-fact"><span class="ck-fact-label">尝试次数</span>
      <div class="ck-fact-value${attempts > 1 ? ' ck-attempts-multi' : ''}">× ${ckN(attempts || 1)}</div></div>
    <div class="ck-fact"><span class="ck-fact-label">完成时间</span>
      <div class="ck-fact-value">${esc(fmtDT(x.finished_at || x.started_at))}</div></div>
  </div>`;
}
function ckReason(x) {
  if (!x.has_record) return '';
  const messages = [];
  if (x.message) messages.push(x.message);
  for (const item of (x.failed || [])) if (item && !messages.includes(item)) messages.push(item);
  // 签到之后顺手抽的每日免费抽奖：单独一行，和签到状态消息分开看
  const lot = x.detail && x.detail.lottery;
  const lotLine = lot && lot.result
    ? `<div class="ck-reason-line ck-lottery-line"><span class="ck-reason-label">抽奖</span>
      <span class="ck-reason-text">${esc(lot.message || '')}${lot.won_points > 0 ? `（+${ckN(lot.won_points)} 积分）` : ''}</span></div>`
    : '';
  if (!messages.length && !x.retry_at && !lotLine) return '';
  const bad = x.state === 'failed';
  const retry = x.retry_at
    ? `<div class="ck-retry-line">${Icon('refresh', 12)}<span>下次重试</span><b>${esc(fmtDT(x.retry_at))}</b></div>` : '';
  return `<div class="ck-reason${bad ? ' ck-reason-bad' : ''}">
    <div class="ck-reason-line">
      <span class="ck-reason-label">${bad ? '失败原因' : '状态消息'}</span>
      ${messages.length ? `<span class="ck-reason-text">${esc(messages[0])}</span>` : ''}
    </div>
    ${messages.slice(1).map(m => `<div class="ck-reason-extra">${esc(m)}</div>`).join('')}
    ${lotLine}
    ${retry}
  </div>`;
}
function ckDetails(x) {
  if (!x.has_record) return '';
  const fields = [
    ['username', x.username || '—'], ['alias', x.alias || '—'],
    ['record_id', x.record_id], ['result', x.result], ['code', x.code || '—'],
    ['channel', x.channel || '—'], ['source', (x.detail && x.detail.source) || '—'],
    ['source_label', (x.detail && x.detail.source_label) || '—'], ['attempts', x.attempts],
    ['started_at', x.started_at || '—'], ['finished_at', x.finished_at || '—'],
    ['streak_days', x.streak_days], ['streak_source', x.streak_source || '—'],
    ['retry_after', x.retry_after], ['checkin_after', x.checkin_after || '—'],
    ['lottery', (x.detail && x.detail.lottery)
      ? `${x.detail.lottery.result || '—'}${x.detail.lottery.won_points ? ' +' + x.detail.lottery.won_points : ''}${x.detail.lottery.message ? '：' + x.detail.lottery.message : ''}`
      : '—'],
  ];
  let raw = '';
  try { raw = JSON.stringify(x.detail || {}, null, 2); } catch (_) { raw = String(x.detail || ''); }
  return `<details class="ck-detail">
    <summary>查看尝试与诊断细节</summary>
    <div class="ck-detail-body">
      <dl class="ck-dl">${fields.map(([k, v]) => {
        const userData = k === 'alias' || k === 'username';   // 别名 / 用户名是用户数据，英文界面不翻译
        return `<div><dt>${esc(k)}</dt><dd${userData ? ' data-i18n-skip' : ''}>${esc(String(v ?? '—'))}</dd></div>`;
      }).join('')}</dl>
      <pre class="ck-json" data-i18n-skip>${esc(raw)}</pre>
    </div>
  </details>`;
}
function ckRow(x) {
  const { alias, username, name, aliasDiffers } = ckDisplay(x);
  const acctStatus = x.account_status && x.account_status !== 'active'
    ? `<span class="tag ${x.account_status === 'deleted' ? 'gray' : 'failed'}">${esc(CK_ACCT_STATUS[x.account_status] || x.account_status)}</span>`
    : '';
  const tags = (x.tags || []).filter(Boolean);
  const group = x.group_name ? `<span class="ck-group-name" data-i18n-skip>${esc(x.group_name)}</span>` : '';
  const tagsHtml = tags.map(t => `<span class="chip ck-tag" data-i18n-skip>${esc(t)}</span>`).join('');
  const sub = group || tagsHtml ? `<div class="ck-who-sub">${group}${tagsHtml}</div>` : '';
  const unameMissing = username ? '' : '<span class="ck-uname-missing">用户名未获取</span>';
  const aliasAlt = aliasDiffers
    ? `<span class="ck-alias-alt"><span>别名：</span><span data-i18n-skip>${esc(alias)}</span></span>` : '';
  return `<article class="ck-row ck-row-${esc(x.state)}" data-account="${x.account_id}">
    <div class="ck-row-head">
      <span class="ck-av" data-i18n-skip>${avatar(name, x.platform)}</span>
      <div class="ck-who">
        <div class="ck-who-line">
          <b class="ck-alias"><span data-i18n-skip>${esc(name)}</span></b>
          ${unameMissing}${aliasAlt}
          <span class="chip ck-pf" data-i18n-skip>${esc(x.platform_name || x.platform || '—')}</span>
          <span class="muted ck-id">#${x.account_id}</span>
          ${acctStatus}
        </div>
        ${sub}
      </div>
      <div class="ck-state-col">${ckStateTag(x)}${ckRawChips(x)}</div>
    </div>
    ${ckFacts(x)}
    ${ckReason(x)}
    ${ckDetails(x)}
  </article>`;
}

// ---- 日期条 / 概览卡 / 未成功高亮
function ckDateBar(board) {
  const date = board.date, today = board.today;
  const recent = board.recent_dates || [];
  const hasCurrent = recent.some(d => d.date === date);
  const chips = recent.map(d => {
    const active = d.date === date;
    const label = d.date === today ? '今天' : d.date.slice(5);
    return `<button type="button" class="chip chip-btn ck-date-chip${active ? ' active' : ''}" data-ck-act="date" data-arg="${d.date}" aria-pressed="${active}">
      <span>${esc(label)}</span><span class="ck-date-n${d.total ? '' : ' zero'}">${d.total}</span></button>`;
  });
  if (!hasCurrent) {
    chips.push(`<button type="button" class="chip chip-btn ck-date-chip active" data-ck-act="date" data-arg="${esc(date)}" aria-pressed="true"><span>${esc(date.slice(5))}</span></button>`);
  }
  const isToday = date === today;
  return `<div class="card ck-datebar">
    <div class="ck-date-row">
      <button type="button" class="btn sm ck-prev" data-ck-act="prev" title="前一天" aria-label="前一天">${Icon('arrow', 13)}</button>
      <input type="date" id="ck-date" class="ck-date-input" value="${esc(date)}" max="${esc(today)}" aria-label="签到日期">
      <button type="button" class="btn sm" data-ck-act="next" title="后一天" aria-label="后一天"${isToday ? ' disabled' : ''}>${Icon('arrow', 13)}</button>
      <button type="button" class="btn sm" data-ck-act="today"${isToday ? ' disabled' : ''}>今天</button>
      <span class="ck-date-sep"></span>
      <span class="ck-generated"><span>数据时间</span> <b>${esc(fmtDT(board.generated_at))}</b></span>
      <button type="button" class="btn sm ghost ck-refresh" data-ck-act="refresh">${Icon('refresh', 13)}<span>刷新</span></button>
    </div>
    <div class="ck-date-chips"><span class="ck-date-chips-label">最近 7 天签到记录数</span>${chips.join('')}</div>
  </div>`;
}

function ckStatCard(label, ico, tone, value, sub, danger) {
  return `<div class="card stat ck-stat${danger ? ' ck-stat-danger' : ''}">
    <div class="stat-top"><span class="stat-label">${label}</span><span class="stat-ico ${tone || ''}">${Icon(ico, 16)}</span></div>
    <div class="stat-value${danger ? ' danger' : ''}">${value}</div>
    <div class="stat-sub">${sub}</div>
  </div>`;
}
function ckStats(s) {
  return `<div class="ck-stats">
    ${ckStatCard('覆盖账号', 'users', '', ckN(s.accounts_total), `参与 ${ckN(s.participated)} 个账号`)}
    ${ckStatCard('签到成功', 'check', 'ok', ckN(s.success), '成功账号数')}
    ${ckStatCard('已签', 'tasks', '', ckN(s.already), '此前已签到')}
    ${ckStatCard('未成功', 'alert', s.failed ? 'warn' : '', ckN(s.failed), '失败 / 限流 / 失效', s.failed > 0)}
    ${ckStatCard('无活动', 'inbox', '', ckN(s.no_activity), '平台无签到活动')}
    ${ckStatCard('未签到', 'clock', '', ckN(s.not_run), '当天无签到记录')}
    ${ckStatCard('签到得分', 'coins', 'accent', ckSigned(s.gained_points), '签到记录合计')}
    ${ckStatCard('账本净增', 'coins', '', ckSigned(s.ledger_points), '积分流水净变化')}
  </div>`;
}

function ckFailedBlock(board) {
  const bad = (board.items || []).filter(x => x.state === 'failed');
  if (!bad.length) {
    return `<div class="card ck-alert ck-alert-ok">
      <span class="ck-alert-ico">${Icon('check', 16)}</span>
      <div class="ck-alert-main"><b>当天没有未成功账号</b><small>没有失败 / 限流 / 登录失效的账号</small></div>
    </div>`;
  }
  const items = bad.map(x => {
    const { alias, name, aliasDiffers } = ckDisplay(x);
    const aliasAlt = aliasDiffers
      ? `<span class="ck-alias-alt" data-i18n-skip>（${esc(alias)}）</span>` : '';
    return `<div class="ck-alert-item">
      <div class="ck-alert-top">
        <span class="ck-av" data-i18n-skip>${avatar(name, x.platform)}</span>
        <b data-i18n-skip>${esc(name)}</b>${aliasAlt}
        <span class="chip ck-pf" data-i18n-skip>${esc(x.platform_name || x.platform)}</span>
        <span class="muted">#${x.account_id}</span>
        ${x.result ? `<span class="chip mono">${esc(x.result)}</span>` : ''}
        ${x.code && x.code !== x.result ? `<span class="chip mono ck-code">${esc(x.code)}</span>` : ''}
        <span class="muted ck-alert-attempts"><span>尝试次数</span> × ${ckN(x.attempts || 1)}</span>
        ${x.retry_at ? `<span class="ck-retry-line">${Icon('refresh', 12)}<span>下次重试</span><b>${esc(fmtDT(x.retry_at))}</b></span>` : ''}
      </div>
      ${x.message ? `<div class="ck-alert-msg">${esc(x.message)}</div>` : ''}
    </div>`;
  }).join('');
  return `<div class="card ck-alert ck-alert-bad">
    <div class="ck-alert-head">
      <span class="ck-alert-ico">${Icon('alert', 16)}</span>
      <div class="ck-alert-main"><b>未成功账号</b><span class="ck-alert-count">${bad.length}</span>
        <small>以下账号当天签到未成功，点开下方明细可看失败原因与诊断细节</small></div>
      ${_ckState === 'failed' ? '' : `<button type="button" class="btn sm" data-ck-act="state" data-arg="failed">只看未成功</button>`}
    </div>
    <div class="ck-alert-list">${items}</div>
  </div>`;
}

// ---- 筛选栏
function ckToolbar(board, shown) {
  const s = board.summary;
  const chips = [
    ['all', '全部', s.accounts_total],
    ['failed', '未成功', s.failed],
    ['success', CHECKIN_STATE_NAME.success, s.success],
    ['already', CHECKIN_STATE_NAME.already, s.already],
    ['no_activity', CHECKIN_STATE_NAME.no_activity, s.no_activity],
    ['not_run', CHECKIN_STATE_NAME.not_run, s.not_run],
  ].map(([key, label, count]) => `<button type="button" class="chip chip-btn ck-chip ck-chip-${key}${_ckState === key ? ' active' : ''}" data-ck-act="state" data-arg="${key}" aria-pressed="${_ckState === key}">
      <span>${esc(label)}</span><span class="ck-chip-n">${count}</span></button>`).join('');
  const platforms = [...new Set((board.items || []).map(x => x.platform))].filter(Boolean);
  const pname = Object.fromEntries((board.items || []).map(x => [x.platform, x.platform_name || x.platform]));
  const channels = [...new Set((board.items || []).filter(x => x.has_record).map(x => x.channel || '__none'))];
  const platformOptions = platforms.map(k =>
    `<option value="${esc(k)}"${_ckPlatform === k ? ' selected' : ''} data-i18n-skip>${esc(pname[k] || k)}</option>`).join('');
  const channelOptions = channels.map(k =>
    `<option value="${esc(k)}"${_ckChannel === k ? ' selected' : ''}>${esc(k === '__none' ? '未记录' : (CK_CHANNEL[k] || k))}</option>`).join('');
  const dirty = _ckState !== 'all' || _ckPlatform || _ckChannel || String(_ckQuery || '').trim()
    || _ckSort !== 'problem' || _ckGroup !== 'list';
  const succ = shown.filter(x => x.state === 'success').length;
  const fail = shown.filter(x => x.state === 'failed').length;
  const gained = shown.reduce((sum, x) => sum + (Number(x.gained_points) || 0), 0);
  return `<div class="card ck-toolbar">
    <div class="ck-filter-row ck-state-chips">${chips}
      ${dirty ? `<button type="button" class="btn sm ghost ck-reset" data-ck-act="reset">重置筛选</button>` : ''}</div>
    <div class="ck-filter-row">
      <input type="search" id="ck-search" class="ck-search" placeholder="搜索账号 / 昵称 / 平台 / 原因 / 错误码…" value="${esc(_ckQuery)}" aria-label="搜索签到明细">
      <label class="ck-field"><span>平台</span>
        <select data-ck-change="platform" class="ck-select"><option value="">全部平台</option>${platformOptions}</select></label>
      <label class="ck-field"><span>通道</span>
        <select data-ck-change="channel" class="ck-select"><option value="">全部通道</option>${channelOptions}</select></label>
      <label class="ck-field"><span>排序</span>
        <select data-ck-change="sort" class="ck-select">
          <option value="problem"${_ckSort === 'problem' ? ' selected' : ''}>问题优先（未成功在前）</option>
          <option value="account"${_ckSort === 'account' ? ' selected' : ''}>按账号名</option>
          <option value="points"${_ckSort === 'points' ? ' selected' : ''}>按签到得分</option>
          <option value="time"${_ckSort === 'time' ? ' selected' : ''}>按完成时间</option>
        </select></label>
      <span class="ck-seg" role="group" aria-label="视图">
        <button type="button" class="btn sm${_ckGroup === 'list' ? ' active' : ''}" data-ck-act="group" data-arg="list">列表</button>
        <button type="button" class="btn sm${_ckGroup === 'platform' ? ' active' : ''}" data-ck-act="group" data-arg="platform">按平台</button>
        <button type="button" class="btn sm${_ckGroup === 'state' ? ' active' : ''}" data-ck-act="group" data-arg="state">按状态</button>
      </span>
    </div>
    <div class="ck-filter-summary">筛选结果：${shown.length} 个账号 · 成功 ${succ} · 未成功 ${fail} · 得分 ${ckSigned(gained)}
      <span class="ck-export"><button type="button" class="btn sm ghost" data-export-open="checkins" title="按数据集 / 格式 / 时间范围导出（默认脱敏）">${Icon('send', 13)}导出</button></span></div>
  </div>`;
}

// ---- 分组
function ckGroupBlock(title, rows, skipTitle) {
  const gains = rows.reduce((sum, x) => sum + (Number(x.gained_points) || 0), 0);
  const counts = CK_STATE_KEYS.map(k => [k, rows.filter(x => x.state === k).length]).filter(([, n]) => n);
  return `<section class="card ck-group">
    <div class="ck-group-head">
      <div class="ck-group-title"><b${skipTitle ? ' data-i18n-skip' : ''}>${esc(title)}</b><span class="ck-group-count">${rows.length}</span></div>
      <div class="ck-group-stats">
        ${counts.map(([k, n]) => `<span class="ck-gstat ck-gstat-${k}"><span>${esc(CHECKIN_STATE_NAME[k])}</span><b>${n}</b></span>`).join('')}
        ${gains > 0 ? `<span class="ck-gstat pos">+${ckN(gains)}<span>积分</span></span>` : ''}
      </div>
    </div>
    <div class="ck-list">${rows.map(ckRow).join('')}</div>
  </section>`;
}
function ckPlatformGroups(rows) {
  const map = new Map();
  for (const x of rows) {
    const key = x.platform || '__unknown';
    if (!map.has(key)) map.set(key, []);
    map.get(key).push(x);
  }
  return [...map.entries()]
    .sort((a, b) => b[1].length - a[1].length || String(a[0]).localeCompare(String(b[0])))
    .map(([key, group]) => ckGroupBlock(group[0].platform_name || key, group, true)).join('');
}
function ckStateGroups(rows) {
  return CK_STATE_KEYS.map(key => {
    const group = rows.filter(x => x.state === key);
    return group.length ? ckGroupBlock(CHECKIN_STATE_NAME[key], group) : '';
  }).join('');
}

// ---- 页面
async function pageCheckins() {
  const board = await ckLoad(false);
  const s = board.summary || {};
  const all = board.items || [];
  _ckLastDate = board.date;
  _ckLastToday = board.today;
  const filtered = ckSortRows(ckFilter(all));
  const hasAccounts = (s.accounts_total || 0) > 0;
  const hasRecords = (s.participated || 0) > 0;

  let main;
  if (!hasAccounts) {
    main = `<div class="card"><div class="card-b">${emptyBlock('还没有账号', 'inbox')}
      <p class="hint" style="text-align:center">先在账号页添加账号并运行签到，这里会显示每天的签到结果</p>
      <div class="ck-empty-act"><button type="button" class="btn sm primary" data-act="go" data-arg="accounts">去账号详情</button></div></div></div>`;
  } else if (!hasRecords) {
    main = `<div class="card"><div class="card-b">${emptyBlock('这一天没有签到记录', 'inbox')}
      <p class="hint" style="text-align:center">当天没有运行签到；切换日期查看其它天，或到总览页点「立即签到」。</p>
      <div class="ck-empty-act">
        ${board.date !== board.today ? `<button type="button" class="btn sm" data-ck-act="today">回到今天</button>` : ''}
        <button type="button" class="btn sm" data-act="go" data-arg="dashboard">去总览</button></div></div></div>`;
  } else if (!filtered.length) {
    main = `<div class="card"><div class="card-b">${emptyBlock('没有符合筛选条件的账号', 'search')}
      <div class="ck-empty-act"><button type="button" class="btn sm" data-ck-act="reset">重置筛选</button></div></div></div>`;
  } else if (_ckGroup === 'platform') {
    main = ckPlatformGroups(filtered);
  } else if (_ckGroup === 'state') {
    main = ckStateGroups(filtered);
  } else {
    main = `<div class="ck-list">${filtered.map(ckRow).join('')}</div>`;
  }

  const html = `
    ${ckDateBar(board)}
    ${ckStats(s)}
    ${hasRecords ? ckFailedBlock(board) : ''}
    ${hasAccounts && hasRecords ? ckToolbar(board, filtered) : ''}
    ${main}
    <p class="hint ck-foot-hint"><span>口径：未成功 = 失败 / 限流 / 登录失效 / 渠道拦截等；无活动 = 平台本期没有签到活动或未实装签到；未参与 = 当天没有签到记录。通道为空的老记录显示「未记录」，不按账号当前设置倒推。</span></p>`;
  return { html };
}

// ---- 页面自己的事件委托（只认 data-ck-*，不影响别的页面）
document.addEventListener('click', e => {
  const el = e.target.closest ? e.target.closest('[data-ck-act]') : null;
  if (!el || !el.closest('#content')) return;
  const act = el.dataset.ckAct, arg = el.dataset.arg || '';
  if (act === 'state') _ckState = arg || 'all';
  else if (act === 'group') _ckGroup = arg || 'list';
  else if (act === 'reset') ckResetFilters();
  else if (act === 'refresh') { ckRefresh(); return; }
  else if (act === 'balance') { ckRefreshBalance(Number(arg)); return; }
  else if (act === 'today') _ckDate = '';
  else if (act === 'date') _ckDate = arg || '';
  else if (act === 'prev') _ckDate = ckAddDays(_ckLastDate, -1);
  else if (act === 'next') {
    if (!_ckLastDate || _ckLastDate >= _ckLastToday) return;
    const next = ckAddDays(_ckLastDate, 1);
    _ckDate = next >= _ckLastToday ? '' : next;
  } else return;
  render('checkins');
});
document.addEventListener('change', e => {
  const el = e.target.closest ? e.target.closest('[data-ck-change]') : null;
  if (el && el.closest('#content')) {
    const kind = el.dataset.ckChange;
    if (kind === 'platform') _ckPlatform = el.value || '';
    else if (kind === 'channel') _ckChannel = el.value || '';
    else if (kind === 'sort') _ckSort = el.value || 'problem';
    else return;
    render('checkins');
    return;
  }
  if (e.target && e.target.id === 'ck-date') {
    _ckDate = e.target.value || '';
    render('checkins');
  }
});
let _ckSearchTimer = null;
document.addEventListener('input', e => {
  if (!e.target || e.target.id !== 'ck-search') return;
  _ckQuery = e.target.value || '';
  clearTimeout(_ckSearchTimer);
  _ckSearchTimer = setTimeout(async () => {
    const pos = e.target.selectionStart;
    await render('checkins');
    const input = document.getElementById('ck-search');
    if (input) { input.focus(); try { input.setSelectionRange(pos, pos); } catch (_) {} }
  }, 220);
});
