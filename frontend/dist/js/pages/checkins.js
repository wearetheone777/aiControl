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
let _ckBoard = null;          // 最近一次取到的看板（手动补跑的确认弹窗要读「目标账号 + 上次失败原因」）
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
  if (x.result === 'skipped' || x.code === 'free_plan') {
    return '<span class="tag gray">已跳过</span>';
  }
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
      <div class="ck-state-col">${ckStateTag(x)}${ckRawChips(x)}${ckRerunChip(x)}</div>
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
    ${ckRateCard(s)}
    ${ckStatCard('签到成功', 'check', 'ok', ckN(s.success), '成功账号数')}
    ${ckStatCard('已签', 'tasks', '', ckN(s.already), '此前已签到')}
    ${ckStatCard('未成功', 'alert', s.failed ? 'warn' : '', ckN(s.failed), '失败 / 限流 / 失效', s.failed > 0)}
    ${ckStatCard('无活动', 'inbox', '', ckN(s.no_activity), '平台无签到活动')}
    ${ckStatCard('未签到', 'clock', '', ckN(s.not_run), '当天无签到记录')}
    ${ckStatCard('签到得分', 'coins', 'accent', ckSigned(s.gained_points), '签到记录合计')}
    ${ckStatCard('账本净增', 'coins', '', ckSigned(s.ledger_points), '积分流水净变化')}
  </div>`;
}

// ---- 签到质量区（2026-12-28）：GET /api/checkins/quality —— 近 7 / 14 / 30 天按平台聚合
//
// 这一块回答的是「这个平台最近稳不稳、比上期好了还是差了」，签到页原有的 8 张概览卡只回答「这一天」。
// 口径与后端 services/checkin_quality.py 同源，前端不另算一套：
//   · 成功 = ok + already（签上了 / 此前已签），分母 = 可判定记录的条数（成功 + 已签 + 未成功）；
//   · 无活动（inactive / unsupported / no_entry）与「未签到」都不进分母，所以不能用「覆盖账号」当分母；
//   · 样本为 0 → 后端给 success_rate = null + no_data，这里一律写「未知」并注明无数据，绝不写 0%；
//   · 未知值不参与合计：合计行取后端 summary（按记录数加权），没有样本的平台自然不进分母；
//   · generated_at 是时刻 → fmtRel（悬停看 fmtDT）；window.from / to 是日历日 → fmtDate，
//     拿 fmtRel 解析 'YYYY-MM-DD' 会按 UTC 零点算，显示成「1 天前」那种假时效；
//   · 切换窗口只重画 #ckq-body，不整页 render（页面其它部分不闪、筛选与日期都保留）。
const CKQ_DAYS = [7, 14, 30];
const CKQ_DEFAULT_DAYS = 7;
const CKQ_CACHE_MS = 10000;
// 失败分类顺序固定（后端 failure_kinds 的四个 key）；后端以后新增的分类并进「未知」一档，不静默丢掉
const CKQ_KINDS = ['temporary', 'terminal', 'relogin', 'unknown'];
// 分类的中文兜底：正式词条在 i18n.js（ckq_kind_*），这里只在 i18n 没加载时用
const CKQ_KIND_FALLBACK = { temporary: '临时', terminal: '终态', relogin: '需重登', unknown: '未知' };
let _ckqDays = CKQ_DEFAULT_DAYS;
let _ckqCache = new Map();     // days -> { at, data }
let _ckqData = null;           // 最近一次成功取到的报表
let _ckqError = '';            // 读取失败的原因（显示在区块里，不把整页打挂）
let _ckqOpen = '';             // 展开失败明细的平台 key（同一时间只展开一行）
let _ckqSeq = 0;               // 连点窗口按钮时只认最后一次请求

function ckqDayKey(days) {
  const n = Number(days);
  return CKQ_DAYS.indexOf(n) >= 0 ? n : CKQ_DEFAULT_DAYS;
}
// 词条：中文原文在 i18n.js，页面只传 code 与参数；没登记的 code 给空串 → 回落整句模板（英文界面照样能整段翻）
function ckqText(code, fallback, params) {
  const hit = aicText(code, params);
  return hit || (fallback ? fillTpl(fallback, params) : '');
}
function ckqKindLabel(kind) {
  const key = String(kind || '');
  return ckqText('ckq_kind_' + key, CKQ_KIND_FALLBACK[key] || unknownText());
}
function ckqDaysText(days) {
  return ckqText('ckq_days', '{n} 天', { n: days });
}

// 成功率：只有「分母 > 0 且后端给了数值」才算已知——no_data / null / 空串一律未知，绝不当 0%
function ckqRate(p) {
  const d = p || {};
  const total = Number(d.attempt_records);
  const rate = d.success_rate;
  if (d.no_data === true || !Number.isFinite(total) || total <= 0) return null;
  if (rate === null || rate === undefined || rate === '' || !Number.isFinite(Number(rate))) return null;
  return { pct: Number(rate) * 100, signed: Number(d.signed) || 0, total };
}

// 与上周期对比：本期没样本 / 上期没样本都是「未知」，不写「持平 0」
function ckqDelta(p) {
  const d = p || {};
  const cur = ckqRate(d);
  if (!cur) return { known: false, tone: 'muted', text: ckqText('ckq_delta_no_sample', '未知（本期无样本）') };
  const prev = d.previous_success_rate;
  const prevTotal = Number((d.previous || {}).attempt_records) || 0;
  const prevKnown = prev !== null && prev !== undefined && prev !== ''
    && Number.isFinite(Number(prev)) && prevTotal > 0;
  if (!prevKnown) return { known: false, tone: 'muted', text: ckqText('ckq_delta_no_previous', '未知（无上期数据）') };
  const raw = d.success_rate_delta === null || d.success_rate_delta === undefined
    ? cur.pct / 100 - Number(prev) : Number(d.success_rate_delta);
  if (!Number.isFinite(Number(raw))) {
    return { known: false, tone: 'muted', text: ckqText('ckq_delta_no_previous', '未知（无上期数据）') };
  }
  const pts = Math.round(Number(raw) * 1000) / 10;      // 百分点，保留 1 位
  if (!pts) return { known: true, tone: 'muted', text: ckqText('ckq_delta_flat', '持平') };
  const delta = (pts > 0 ? '+' : '-') + Math.abs(pts).toFixed(1);      // 固定 1 位：-6 与 +5.1 不会一个整数一个小数
  return { known: true, tone: pts > 0 ? 'pos' : 'neg', pts,
           text: ckqText('ckq_delta_value', '较上期 {delta} 个百分点', { delta }) };
}

// 耗时：没样本 → 未知（不当作 0 毫秒）；单位跟着量级走，超过 1 秒按秒保留 1 位小数
function ckqDur(ms) {
  if (ms === null || ms === undefined || ms === '') return '';
  const n = Number(ms);
  if (!Number.isFinite(n)) return '';
  if (n < 1000) return ckqText('ckq_ms', '{n} 毫秒', { n: Math.round(n) });
  return ckqText('ckq_sec', '{n} 秒', { n: String(Math.round(n / 100) / 10) });
}
function ckqUnknownSpan(role, note) {
  return `<span class="ckq-unknown" data-role="${role}" data-known="0">${esc(unknownText())}</span>`
    + (note ? `<small class="muted"> ${esc(note)}</small>` : '');
}
function ckqRateCell(p) {
  const r = ckqRate(p);
  if (!r) return ckqUnknownSpan('ckq-rate', ckqText('ckq_rate_no_data', '无数据'));
  const detail = ckqText('ckq_rate_detail', '{signed}/{total} 次成功',
    { signed: ckN(r.signed), total: ckN(r.total) });
  return `<span data-role="ckq-rate" data-known="1"><b>${esc(fmtPct(r.pct, 1, unknownText()))}</b>`
    + `<small class="ck-sample"> ${esc(detail)}</small></span>`;
}
function ckqDurationCell(p) {
  const d = (p || {}).duration || {};
  const avg = d.available === true ? d.avg_ms : null;
  if (avg === null || avg === undefined) {
    return ckqUnknownSpan('ckq-duration', ckqText('ckq_dur_no_sample', '无耗时样本'));
  }
  const missing = Number(d.missing) || 0;
  return `<span data-role="ckq-duration" data-known="1"><b>${esc(ckqDur(avg))}</b>`
    + `<small class="muted"> P95 ${esc(ckqDur(d.p95_ms))}</small>`
    + (missing
      ? `<small class="muted ckq-note" title="${esc(ckqText('ckq_dur_missing', '{n} 条记录没有可用的起止时间，未计入平均耗时与 P95', { n: missing }))}">`
        + `${esc(ckqText('ckq_dur_missing_short', '{n} 条缺时刻', { n: missing }))}</small>`
      : '')
    + `</span>`;
}
function ckqRetryCell(p) {
  const d = p || {};
  const r = d.retried || {};
  if (r.no_data === true || r.ratio === null || r.ratio === undefined) {
    return ckqUnknownSpan('ckq-retry', ckqText('ckq_retry_no_record', '无签到记录'));
  }
  const done = Number(r.records) || 0;
  const total = Number(d.records) || 0;
  const max = Number(r.max_attempts) || 0;
  return `<span data-role="ckq-retry"><b>${esc(fmtPct(Number(r.ratio) * 100, 1, unknownText()))}</b>`
    + `<small class="muted"> ${esc(ckqText('ckq_retry_detail', '{done}/{total} 条重试过', { done: ckN(done), total: ckN(total) }))}</small>`
    + (max > 1 ? `<small class="muted"> ${esc(ckqText('ckq_retry_max', '最多 {n} 次', { n: ckN(max) }))}</small>` : '')
    + `</span>`;
}
function ckqDeltaCell(p) {
  const d = ckqDelta(p);
  const tag = d.known ? `<span class="ckq-delta ${d.tone}" data-role="ckq-delta" data-known="1">`
    : `<span class="ckq-delta muted" data-role="ckq-delta" data-known="0">`;
  return tag + esc(d.text) + '</span>';
}

// 失败分类：后端以后新增的 key 并进「未知」一档（附在 extra 里，悬停能看出是哪些），不静默丢掉
function ckqKinds(p) {
  const raw = (p || {}).failure_kinds || {};
  const rows = CKQ_KINDS.map(key => ({ key, label: ckqKindLabel(key), count: Number(raw[key]) || 0, extra: [] }));
  const extraKeys = Object.keys(raw).filter(key => CKQ_KINDS.indexOf(key) < 0 && Number(raw[key]) > 0);
  if (extraKeys.length) {
    const bucket = rows[rows.length - 1];                     // unknown
    bucket.count += extraKeys.reduce((sum, key) => sum + (Number(raw[key]) || 0), 0);
    bucket.extra = extraKeys;
  }
  return rows.filter(row => row.count > 0);
}
function ckqFailText(rows) {
  return rows.length
    ? rows.map(row => `${row.label} ${ckN(row.count)}`).join(' · ')
    : ckqText('ckq_fail_none', '没有失败');
}
function ckqFailBar(rows, total) {
  if (!rows.length) return '';
  const all = total > 0 ? total : 1;
  return '<span class="ckq-bar" aria-hidden="true">' + rows.map(row =>
    `<i class="ckq-seg ckq-seg-${esc(row.key)}" style="width:${Math.round(row.count / all * 1000) / 10}%"></i>`).join('') + '</span>';
}
// 悬停明细：每类「名字 次数 占比」，按「 · 」分段——i18n 的整句翻译会逐段翻，英文界面下也读得出来
function ckqFailHover(rows, total) {
  const all = total > 0 ? total : 0;
  return rows.map(row => `${row.label} ${ckN(row.count)} ${fmtPct(all ? row.count / all * 100 : 0, 1, unknownText())}`).join(' · ');
}
function ckqFailCell(p, key) {
  const d = p || {};
  const rows = ckqKinds(d);
  const total = Number(d.failure_total) || rows.reduce((sum, row) => sum + row.count, 0);
  if (!rows.length) {
    const empty = (Number(d.records) || 0) > 0
      ? ckqText('ckq_fail_none', '没有失败')
      : ckqText('ckq_rate_no_data', '无数据');
    return `<span class="ckq-fail-empty muted" data-role="ckq-fail">${esc(empty)}</span>`;
  }
  const open = key !== null && key !== undefined && _ckqOpen === key;
  const toggle = (key === null || key === undefined) ? ''
    : `<button type="button" class="btn sm ghost ckq-toggle" data-ckq-act="fail" data-arg="${esc(key)}"`
      + ` aria-expanded="${open}">${esc(open ? ckqText('ckq_fail_hide', '收起明细') : ckqText('ckq_fail_show', '失败明细'))}</button>`;
  return `<div class="ckq-fail" data-role="ckq-fail" title="${esc(ckqFailHover(rows, total))}">`
    + ckqFailBar(rows, total)
    + `<span class="ckq-fail-text">${esc(ckqFailText(rows))}</span>${toggle}</div>`;
}
// 展开后的失败明细：每类的次数与占失败的比例 + 未知结果码 / 无活动两条口径说明
function ckqFailDetail(p) {
  const d = p || {};
  const rows = ckqKinds(d);
  const total = Number(d.failure_total) || rows.reduce((sum, row) => sum + row.count, 0);
  // 后端以后新增的分类 key 不写进可见文字（英文界面会中英混排），只放进 title 供排障时悬停查看
  const lines = rows.map(row => `<div class="ckq-detail-line" data-kind="${esc(row.key)}">`
    + `<span class="ckq-kind ckq-kind-${esc(row.key)}"${row.extra && row.extra.length ? ` title="${esc(row.extra.join(' / '))}"` : ''}>${esc(row.label)}</span>`
    + `<b>${ckN(row.count)}</b>`
    + `<small class="muted">${esc(fmtPct(total ? row.count / total * 100 : 0, 1, unknownText()))}</small>`
    + `</div>`).join('');
  const extras = [];
  const unknownResult = Number(d.unknown_result) || 0;
  const noActivity = Number(d.no_activity) || 0;
  if (unknownResult) {
    extras.push(ckqText('ckq_unknown_result', '{n} 条结果码不认识，按未成功计入分母', { n: ckN(unknownResult) }));
  }
  if (noActivity) {
    extras.push(ckqText('ckq_no_activity', '{n} 条无活动记录不进成功率分母', { n: ckN(noActivity) }));
  }
  return `<div class="ckq-detail" data-role="ckq-fail-detail">`
    + `<div class="ckq-detail-title">${esc(ckqText('ckq_fail_total', '失败共 {n} 条', { n: ckN(total) }))}</div>`
    + `<div class="ckq-detail-lines">${lines || `<span class="muted">${esc(ckqText('ckq_fail_none', '没有失败'))}</span>`}</div>`
    + (extras.length ? `<div class="ckq-detail-extra">${extras.map(x => `<span class="hint">${esc(x)}</span>`).join('')}</div>` : '')
    + `</div>`;
}

function ckqPlatformName(p) {
  return String((p || {}).platform_name || '') || ckqText('ckq_platform_unknown', '未知平台');
}
function ckqRow(p, nowMs) {
  const d = p || {};
  const platform = String(d.platform || '');
  const key = platform || '__unknown';
  const open = _ckqOpen === key;
  const accounts = Number(d.accounts) || 0;
  return `<tr class="ckq-row${open ? ' ckq-row-open' : ''}" data-role="ckq-row" data-platform="${esc(key)}">`
    + `<td><div class="ckq-pf"><b>${esc(ckqPlatformName(d))}</b>`
    + `<small class="muted">${esc(ckqText('ckq_accounts', '{n} 个账号', { n: ckN(accounts) }))}</small></div></td>`
    + `<td>${ckqRateCell(d)}</td>`
    + `<td>${ckqFailCell(d, key)}</td>`
    + `<td>${ckqDurationCell(d)}</td>`
    + `<td>${ckqRetryCell(d)}</td>`
    + `<td>${ckqDeltaCell(d)}</td>`
    + `</tr>`
    + (open
      ? `<tr class="ckq-detail-row" data-role="ckq-detail" data-platform="${esc(key)}"><td colspan="6">${ckqFailDetail(d)}</td></tr>`
      : '');
}
function ckqTotalRow(summary) {
  const s = summary || {};
  return `<tr class="ckq-total" data-role="ckq-total">`
    + `<td><div class="ckq-pf"><b>${esc(ckqText('ckq_sum_total', '合计'))}</b>`
    + `<small class="muted">${esc(ckqText('ckq_total_records', '共 {n} 条记录', { n: ckN(Number(s.records) || 0) }))}</small></div></td>`
    + `<td>${ckqRateCell(s)}</td>`
    + `<td>${ckqFailCell(s, null)}</td>`
    + `<td>${ckqDurationCell(s)}</td>`
    + `<td>${ckqRetryCell(s)}</td>`
    + `<td>${ckqDeltaCell(s)}</td></tr>`;
}

// 区块外的「统计窗口 / 数据时间」：窗口按日历日给范围，数据生成时刻走 fmtRel
function ckqMetaHtml(nowMs) {
  const data = _ckqData;
  if (!data) return '';
  const win = data.window || {};
  const now = Number.isFinite(nowMs) ? nowMs : Date.now();
  const at = parseDateMs(data.generated_at);
  const rel = at === null ? unknownText() : fmtRel(at, { now, placeholder: unknownText() });
  const range = win.from && win.to ? `${fmtDate(win.from)} – ${fmtDate(win.to)}` : '';
  return `<span class="ckq-meta">${range ? `<span class="ckq-range">${esc(range)}</span>` : ''}`
    + `<span class="ckq-gen"${fmtRelTitle(data.generated_at)}>${esc(ckqText('ckq_generated', '数据生成于 {at}', { at: rel }))}</span></span>`;
}
function ckqBodyHtml(nowMs) {
  const days = _ckqDays;
  const chips = CKQ_DAYS.map(n => `<button type="button" class="chip chip-btn ckq-day${n === days ? ' active' : ''}"`
    + ` data-ckq-act="days" data-arg="${n}" aria-pressed="${n === days}">${esc(ckqDaysText(n))}</button>`).join('');
  const head = `<div class="ckq-bar-row"><span class="ckq-window">${esc(ckqText('ckq_window', '统计窗口'))}</span>`
    + `<span class="ckq-days">${chips}</span>${ckqMetaHtml(nowMs)}</div>`;
  if (_ckqError) {
    return head + `<p class="ckq-error">${esc(ckqText('ckq_load_failed', '签到质量读取失败：{reason}', { reason: _ckqError }))}</p>`;
  }
  const data = _ckqData;
  if (!data) return head + `<p class="hint">${esc(ckqText('ckq_loading', '正在读取签到质量…'))}</p>`;
  const platforms = Array.isArray(data.platforms) ? data.platforms : [];
  const table = platforms.length
    ? `<div class="table-wrap"><table class="ckq-table"><thead><tr>`
      + `<th>${esc(ckqText('ckq_col_platform', '平台'))}</th>`
      + `<th>${esc(ckqText('ckq_col_rate', '成功率（样本）'))}</th>`
      + `<th>${esc(ckqText('ckq_col_fail', '失败分布'))}</th>`
      + `<th>${esc(ckqText('ckq_col_duration', '平均耗时 / P95'))}</th>`
      + `<th>${esc(ckqText('ckq_col_retry', '重试占比'))}</th>`
      + `<th>${esc(ckqText('ckq_col_delta', '与上周期'))}</th>`
      + `</tr></thead><tbody>${platforms.map(p => ckqRow(p, nowMs)).join('')}</tbody>`
      + `<tfoot>${ckqTotalRow(data.summary)}</tfoot></table></div>`
    : `<p class="hint">${esc(ckqText('ckq_empty', '还没有可统计的签到记录'))}</p>`;
  return head + table + `<p class="hint">${esc(ckqText('ckq_hint',
    '成功率 =（成功 + 已签）÷ 可判定记录，无活动与未签到不进分母；样本为 0 的行写「未知」，不按 0% 计，也不参与合计。'))}</p>`;
}
function ckqSectionHtml() {
  return `<div class="card ckq-card">`
    + `<div class="card-h"><span class="card-title">${Icon('check', 15)}${esc(ckqText('ckq_title', '签到质量'))}</span>`
    + `<span class="card-hint">${esc(ckqText('ckq_sub', '按平台看最近几天稳不稳：成功率、失败分类、耗时与重试、与上期对比'))}</span>`
    + `<span class="card-h-actions"><button type="button" class="btn sm" data-ckq-act="refresh">`
    + `${Icon('refresh', 13)}${esc(ckqText('ckq_refresh', '刷新'))}</button></span></div>`
    + `<div class="card-b ckq-body" id="ckq-body">${ckqBodyHtml()}</div></div>`;
}
function ckqRender(nowMs) {
  const html = ckqBodyHtml(nowMs);
  const host = (typeof document !== 'undefined' && document.getElementById) ? document.getElementById('ckq-body') : null;
  if (host) host.innerHTML = html;
  return html;
}
async function ckqLoad(force) {
  const days = ckqDayKey(_ckqDays);
  const hit = _ckqCache.get(days);
  if (!force && hit && Date.now() - hit.at < CKQ_CACHE_MS) return hit.data;
  const data = await API.checkinsQuality({ days });
  _ckqCache.set(days, { at: Date.now(), data });
  return data;
}
// 只重画 #ckq-body：整页 render 会把筛选 / 日期 / 展开状态全冲掉（本轮要求「切换不整页刷新」）
async function ckqMount(force) {
  const seq = ++_ckqSeq;
  let data = null, err = '';
  try {
    data = await ckqLoad(force);
  } catch (e) {
    err = (e && e.message) || unknownText();
  }
  if (seq !== _ckqSeq) return null;          // 连点窗口按钮：只认最后一次
  _ckqData = data;
  _ckqError = err;
  return ckqRender();
}
function ckqSetDays(days) {
  const next = ckqDayKey(days);
  if (next === _ckqDays) return Promise.resolve(ckqRender());
  _ckqDays = next;
  _ckqOpen = '';
  const hit = _ckqCache.get(next);
  if (hit && Date.now() - hit.at < CKQ_CACHE_MS) {
    _ckqData = hit.data;
    _ckqError = '';
    return Promise.resolve(ckqRender());
  }
  _ckqData = null;
  _ckqError = '';
  ckqRender();                               // 先按新窗口画骨架，按钮立刻切过去
  return ckqMount();
}
function ckqToggle(key) {
  const next = String(key || '');
  _ckqOpen = _ckqOpen === next ? '' : next;
  return ckqRender();
}

// 今日成功率：与上面质量区同一套分母（成功 + 已签 + 未成功），
// 修的是签到页只能靠「成功 / 覆盖账号」心算的老口径——那样无活动与未签到会被算成失败，比质量区低一截。
function ckRateOf(summary) {
  const s = summary || {};
  const signed = (Number(s.success) || 0) + (Number(s.already) || 0);
  const failed = Number(s.failed) || 0;
  const denom = signed + failed;
  return { signed, failed, denom, rate: denom ? signed / denom : null };
}
function ckRateCard(summary) {
  const r = ckRateOf(summary);
  const known = r.rate !== null;
  const value = known ? esc(fmtPct(r.rate * 100, 1, unknownText())) : esc(unknownText());
  const sub = known
    ? ckqText('ck_rate_detail', '{signed}/{total} 次成功', { signed: ckN(r.signed), total: ckN(r.denom) })
    : ckqText('ck_rate_no_data', '无数据：当天没有可判定的签到');
  return ckStatCard(esc(ckqText('ck_rate_label', '今日成功率')), 'check', known ? 'ok' : '', value, esc(sub), false);
}

function ckFailedBlock(board) {
  const bad = (board.items || []).filter(x => x.state === 'failed');
  if (!bad.length) {
    return `<div class="card ck-alert ck-alert-ok">
      <span class="ck-alert-ico">${Icon('check', 16)}</span>
      <div class="ck-alert-main"><b>当天没有未成功账号</b><small>没有失败 / 限流 / 登录失效的账号</small></div>
    </div>`;
  }
  // 只有后端判定可重跑的才进批量（已成功 / 终态失败 / 待完成条件 / 需重新登录都不算）
  const rerunnable = bad.filter(ckRerunAllowed);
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
      ${rerunnable.length ? `<button type="button" class="btn sm primary" data-ck-act="rerun-all">${Icon('refresh', 13)}重跑可重跑失败（${rerunnable.length}）</button>` : ''}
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

// ---- 手动补跑（2026-12-28）：可重跑的行给「重新跑」，可重跑失败还能一键批量
//
// 能不能重跑只认后端 board.items[].rerun（allowed + reason）：终态失败（凭据被吊销、设备被占用）、
// 待完成条件（如「30 日内首次付费」）、已成功、需重新登录、回收站里的账号——后端一律拒，前端不另写规则，
// 这里只负责把原因原样显示出来，并在点下去之前弹一次确认（目标账号 / 上次失败原因 / 将做什么）。
function ckRerunAllowed(x) { return !!(x && x.rerun && x.rerun.allowed); }
function ckRerunChip(x) {
  if (!x.has_record) return '';
  if (ckRerunAllowed(x)) {
    return `<button type="button" class="btn sm ghost ck-rerun" data-ck-act="rerun" data-arg="${x.record_id}" title="重新向平台发一次签到请求">${Icon('refresh', 12)}<span>重新跑</span></button>`;
  }
  const why = (x.rerun && x.rerun.reason) || '';
  if (!why) return '';
  return `<span class="chip ck-muted-chip ck-rerun-off" title="${esc(why)}">不可重跑</span>`;
}
function ckRerunWho(x) {
  const { name, alias } = ckDisplay(x);
  return (alias && alias !== name ? name + '（' + alias + '）' : name) + ' · '
    + (x.platform_name || x.platform || '未知平台') + ' · #' + x.account_id;
}
function ckRerunLines(x) {
  return [
    ['目标账号', ckRerunWho(x)],
    ['上次结果', (CHECKIN_STATE_NAME[x.state] || x.state) + (x.result ? ' · ' + x.result : '')
      + (x.code ? '（' + x.code + '）' : '') + (x.finished_at ? ' · ' + fmtDT(x.finished_at) : '')],
    ['上次失败原因', x.message || '平台没有给出文字原因'],
    ['尝试次数', `已试 ${x.attempts || 1} 次，这次会是第 ${(Number(x.attempts) || 1) + 1} 次`],
    ['将做什么', '对这一条签到记录重新向平台发一次签到请求；只更新当天这一条记录，尝试记录里多一行'],
    ['不会做的', '不改自动补跑的间隔与截止时间；终态失败、待完成条件、已成功的记录不会被重跑'],
  ];
}
function ckRerunBatchLines(rows, date) {
  const names = rows.slice(0, 6).map(x => ckDisplay(x).name).join('、') + (rows.length > 6 ? ' 等' : '');
  return [
    ['目标账号', `${rows.length} 个可重跑的账号：${names}`],
    ['上次结果', '都是未成功、且属于临时失败（限流 / 网络 / 平台短暂异常）的记录'],
    ['将做什么', '逐条重新发一次签到请求（一次跑一条），结果逐条列出来'],
    ['不会做的', '不会把已成功 / 终态失败 / 待完成条件 / 需重新登录的记录带进去（后端再筛一遍）'],
    ['日期', date || '今天'],
  ];
}
async function ckRunRerun(btn, rows) {
  await withLoading(btn, async () => {
    let out = null, err = null;
    try {
      out = rows.length === 1
        ? await API.rerunCheckin(rows[0].record_id)
        : await API.rerunBatch(rows.map(x => ({ kind: 'checkin', id: x.record_id })));
    } catch (e) { err = e; }
    closeModal();
    _ckCache.clear();
    await render('checkins');
    if (err) return toast(err.message, 'err');
    if (rows.length === 1) return toast(out.message || '重跑完成', out.ok ? 'ok' : 'err');
    openRerunResults(out, '签到补跑结果');
    if (!out.ok) toast('这次没有成功的补跑，逐条看结果清单', 'err');
  });
}
function ckAskRerun(rows) {
  if (!rows.length) return toast('这些记录已经不在当前这一天里，刷新后再试', 'err');
  if (rows.length === 1) {
    return openConfirm('重新跑这次签到？', ckRerunLines(rows[0]), '重新跑', btn => ckRunRerun(btn, rows));
  }
  openConfirm(`重跑这 ${rows.length} 个可重跑失败？`, ckRerunBatchLines(rows, _ckLastDate), '重新跑',
    btn => ckRunRerun(btn, rows));
}
function ckRerunSingle(recordId) {
  const row = ((_ckBoard && _ckBoard.items) || []).find(x => String(x.record_id) === String(recordId));
  if (!row) return toast('这条记录已经不在当前这一天里，刷新后再试', 'err');
  ckAskRerun([row]);
}
// 「重跑今天所有可重跑失败」：勾选集合由后端按看板自己挑（/api/checkins/rerun-failures），
// 面板只传日期——不可重跑的不可能被带进去。
function ckRerunAllFailed() {
  const rows = ((_ckBoard && _ckBoard.items) || []).filter(x => x.state === 'failed' && ckRerunAllowed(x));
  if (!rows.length) return toast('这一天没有可重跑的失败（终态失败与待完成条件不会被重跑）', 'err');
  openConfirm(`重跑 ${_ckLastDate || '今天'} 所有可重跑失败？`, ckRerunBatchLines(rows, _ckLastDate), '全部重跑',
    btn => withLoading(btn, async () => {
      let out = null, err = null;
      try { out = await API.rerunFailures(_ckDate || ''); } catch (e) { err = e; }
      closeModal();
      _ckCache.clear();
      await render('checkins');
      if (err) return toast(err.message, 'err');
      openRerunResults(out, '签到补跑结果');
    }));
}

// ---- 失败根因（2026-12-29）：GET /api/checkins/failures —— 近 7 / 14 / 30 天按根因归类
//
// 质量区回答「这个平台稳不稳」，这一块回答「为什么没签成」：八类根因各多少条、各占多少、波及几个账号、
// 最近一次是什么时候，并给 1–2 条打码后的代表样本。口径与后端 services/checkin_failure_reason.py 同源，
// 前端不另算一套（不重算占比、不自己判根因）：share_pct 直接用后端给的（合计恒为 100.0）。
// 文案全部走 code（js/i18n.js 的 FAIL_TEXT 中英各一份），页面里不写中文字面量——英文界面才翻得干净。
const CFR_DAYS = [7, 14, 30];
const CFR_DEFAULT_DAYS = 7;
const CFR_CACHE_MS = 10000;
let _cfrDays = CFR_DEFAULT_DAYS;
let _cfrCache = new Map();     // days -> { at, data }
let _cfrData = null;
let _cfrError = '';
let _cfrSeq = 0;               // 连点窗口按钮时只认最后一次请求

function cfrDayKey(days) {
  const n = Number(days);
  return CFR_DAYS.indexOf(n) >= 0 ? n : CFR_DEFAULT_DAYS;
}
function cfrText(code, params) {
  const core = (typeof window !== 'undefined' && window.AIC_I18N_CORE) ? window.AIC_I18N_CORE : null;
  return core && typeof core.failText === 'function' ? core.failText(code, params) : '';
}
function cfrReasonText(reason) {
  // 没登记的根因码原样显示（好让人去补判据），已登记的八类一律出界面语言
  return cfrText('cfr_reason_' + String(reason || '')) || String(reason || '');
}
function cfrBar(items, total) {
  if (!items.length) return '';
  const all = total > 0 ? total : 1;
  return '<span class="ckq-bar" aria-hidden="true">' + items.map(item =>
    `<i class="cfr-seg cfr-seg-${esc(item.reason)}" style="width:${Math.round(Number(item.count) / all * 1000) / 10}%"></i>`).join('') + '</span>';
}
function cfrSampleHtml(sample) {
  const parts = [sample.alias || ('#' + sample.account_id), sample.checkin_date || '',
    sample.code || '', sample.message || ''].filter(piece => String(piece || '').trim());
  return `<div class="cfr-sample">${parts.map(piece => esc(String(piece))).join(' · ')}</div>`;
}
function cfrItemHtml(item, nowMs) {
  const share = Number(item.share_pct) || 0;
  const at = item.last_at ? parseDateMs(item.last_at) : null;
  const last = at === null ? '' : { label: cfrText('cfr_last'), at: fmtRel(at, { now: nowMs, placeholder: unknownText() }) };
  const samples = (item.samples || []).map(cfrSampleHtml).join('');
  return `<div class="cfr-item" data-role="cfr-item" data-reason="${esc(item.reason)}">`
    + `<div class="cfr-item-h"><span class="cfr-name">${esc(cfrReasonText(item.reason))}</span>`
    + `<b class="cfr-count">${ckN(item.count)}</b>`
    + `<span class="cfr-share">${esc(fmtPct(share, 1, unknownText()))}</span>`
    + `<span class="cfr-accts">${esc(cfrText('cfr_accts', { n: ckN(item.accounts) }))}</span>`
    + (last ? `<span class="cfr-last"${fmtRelTitle(item.last_at)}>${esc(last.label)} <span>${esc(last.at)}</span></span>` : '')
    + `</div><div class="cfr-samples">${samples || `<span class="cfr-sample">${esc(cfrText('cfr_no_sample'))}</span>`}</div></div>`;
}
function cfrBodyHtml(nowMs) {
  const days = _cfrDays;
  const chips = CFR_DAYS.map(n => `<button type="button" class="chip chip-btn ckq-day${n === days ? ' active' : ''}"`
    + ` data-cfr-act="days" data-arg="${n}" aria-pressed="${n === days}">${esc(cfrText('cfr_days', { n }))}</button>`).join('');
  const head = `<div class="ckq-bar-row"><span class="ckq-window">${esc(cfrText('cfr_window'))}</span>`
    + `<span class="ckq-days">${chips}</span></div>`;
  if (_cfrError) {
    return head + `<p class="ckq-error">${esc(cfrText('cfr_load_failed', { reason: _cfrError }))}</p>`;
  }
  const data = _cfrData;
  if (!data) return head + `<p class="hint">${esc(cfrText('cfr_loading'))}</p>`;
  const items = (Array.isArray(data.reasons) ? data.reasons : []).filter(item => Number(item.count) > 0);
  const total = Number(data.total) || 0;
  const summary = `<p class="cfr-sum">${esc(cfrText('cfr_total', { n: ckN(total), m: ckN(data.accounts) }))}`
    + (Number(data.unknown_count) ? ` <span class="muted">${esc(cfrText('cfr_unknown_note', { n: ckN(data.unknown_count) }))}</span>` : '')
    + `</p>`;
  if (!items.length) return head + summary + `<p class="hint">${esc(cfrText('cfr_empty'))}</p>`;
  return head + summary + cfrBar(items, total)
    + `<div class="cfr-list">${items.map(item => cfrItemHtml(item, nowMs)).join('')}</div>`
    + `<p class="hint">${esc(cfrText('cfr_hint'))}</p>`;
}
function cfrSectionHtml() {
  return `<div class="card cfr-card">`
    + `<div class="card-h"><span class="card-title">${Icon('alert', 15)}${esc(cfrText('cfr_title'))}</span>`
    + `<span class="card-hint">${esc(cfrText('cfr_sub'))}</span>`
    + `<span class="card-h-actions"><button type="button" class="btn sm" data-cfr-act="refresh">`
    + `${Icon('refresh', 13)}${esc(cfrText('cfr_refresh'))}</button></span></div>`
    + `<div class="card-b cfr-body" id="cfr-body">${cfrBodyHtml()}</div></div>`;
}
function cfrRender(nowMs) {
  const html = cfrBodyHtml(nowMs);
  const host = (typeof document !== 'undefined' && document.getElementById) ? document.getElementById('cfr-body') : null;
  if (host) host.innerHTML = html;
  return html;
}
async function cfrLoad(force) {
  const days = cfrDayKey(_cfrDays);
  const hit = _cfrCache.get(days);
  if (!force && hit && Date.now() - hit.at < CFR_CACHE_MS) return hit.data;
  const data = await API.checkinsFailures({ days });
  _cfrCache.set(days, { at: Date.now(), data });
  return data;
}
async function cfrMount(force) {
  const seq = ++_cfrSeq;
  let data = null, err = '';
  try {
    data = await cfrLoad(force);
  } catch (e) {
    err = (e && e.message) || unknownText();
  }
  if (seq !== _cfrSeq) return null;
  _cfrData = data;
  _cfrError = err;
  return cfrRender();
}
function cfrSetDays(days) {
  const next = cfrDayKey(days);
  if (next === _cfrDays) return Promise.resolve(cfrRender());
  _cfrDays = next;
  const hit = _cfrCache.get(next);
  if (hit && Date.now() - hit.at < CFR_CACHE_MS) {
    _cfrData = hit.data;
    _cfrError = '';
    return Promise.resolve(cfrRender());
  }
  return cfrMount(false);
}

// ---- 页面
async function pageCheckins() {
  const board = await ckLoad(false);
  const s = board.summary || {};
  const all = board.items || [];
  _ckLastDate = board.date;
  _ckLastToday = board.today;
  _ckBoard = board;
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
    ${hasAccounts ? ckqSectionHtml() : ''}
    ${hasAccounts ? cfrSectionHtml() : ''}
    ${hasRecords ? ckFailedBlock(board) : ''}
    ${hasAccounts && hasRecords ? ckToolbar(board, filtered) : ''}
    ${main}
    <p class="hint ck-foot-hint"><span>口径：未成功 = 失败 / 限流 / 登录失效 / 渠道拦截等；无活动 = 平台本期没有签到活动或未实装签到；未参与 = 当天没有签到记录。通道为空的老记录显示「未记录」，不按账号当前设置倒推。</span></p>`;
  // 质量区自己异步取数：区块先出骨架，数据到了只替换 #ckq-body，不重新 render 整页
  return { html, after: () => { if (hasAccounts) { ckqMount(); cfrMount(); } } };
}

// ---- 页面自己的事件委托（只认 data-ck-*，不影响别的页面）
document.addEventListener('click', e => {
  // 签到质量区的按钮走 data-ckq-*：切换窗口 / 展开失败明细 / 刷新都只重画 #ckq-body，
  // 不整页 render（日期、筛选、展开状态都不丢）。仍然是模块顶层的一次性委托。
  // 失败根因区（data-cfr-*）：切换窗口 / 刷新只重画 #cfr-body，同样不整页 render
  const f = e.target.closest ? e.target.closest('[data-cfr-act]') : null;
  if (f && f.closest('#content')) {
    const fAct = f.dataset.cfrAct, fArg = f.dataset.arg || '';
    if (fAct === 'days') { cfrSetDays(Number(fArg)); return; }
    if (fAct === 'refresh') { cfrMount(true); return; }
    return;
  }
  const q = e.target.closest ? e.target.closest('[data-ckq-act]') : null;
  if (q && q.closest('#content')) {
    const qAct = q.dataset.ckqAct, qArg = q.dataset.arg || '';
    if (qAct === 'days') { ckqSetDays(Number(qArg)); return; }
    if (qAct === 'fail') { ckqToggle(qArg); return; }
    if (qAct === 'refresh') { ckqMount(true); return; }
    return;
  }
  const el = e.target.closest ? e.target.closest('[data-ck-act]') : null;
  if (!el || !el.closest('#content')) return;
  const act = el.dataset.ckAct, arg = el.dataset.arg || '';
  if (act === 'state') _ckState = arg || 'all';
  else if (act === 'group') _ckGroup = arg || 'list';
  else if (act === 'reset') ckResetFilters();
  else if (act === 'refresh') { ckRefresh(); return; }
  else if (act === 'balance') { ckRefreshBalance(Number(arg)); return; }
  else if (act === 'rerun') { ckRerunSingle(arg); return; }
  else if (act === 'rerun-all') { ckRerunAllFailed(); return; }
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
