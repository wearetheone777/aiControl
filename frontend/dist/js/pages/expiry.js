// 积分到期面板（F129）：把各账号即将过期的积分按「今天 / 24 小时 / 3 天 / 7 天 / 30 天」摊开，
// 每笔写清平台通道、账号、到期日、还剩多久、紧急度、来源（平台上报 / 规则估算）与提醒状态。
// 数据来自 /api/credits/expiry-board（后端统一算概览口径），逐笔清单在前端筛选 / 分组 / 排序。
// 带时分秒的到期时刻（WorkBuddy 逐包「平台奖励积分」，如 2026-12-24 00:21:43）按精确时刻倒计时；
// 只报到期日（YYYY-MM-DD）的按到期日当天 23:59:59 结束估算，界面如实写明，不编造时刻。
// 页面自己的交互全部走 data-exp-* 委托，不往 app.js 的动作表里加东西。
let _expGroup = 'timeline';     // timeline 时间线 / account 按账号 / platform 按平台
let _expUrgency = 'all';        // all / overdue / today / d3 / d7 / d30 / later
let _expPlatform = '';          // 平台 key
let _expAccount = '';           // 账号 id（字符串）
let _expSource = 'all';         // all / reported / rule
let _expRemind = 'all';         // all / notified / pending
let _expSort = 'soonest';       // soonest 到期最近 / points 积分最多 / account 按账号名
let _expQuery = '';             // 搜索：账号 / 平台 / 分组 / 标签 / 通道
let _expCache = { at: 0, data: null };
let _expAcctMap = new Map();
const EXP_CACHE_MS = 10000;
// 互斥的紧急度分组：[key, 文案, 图标]。文案同时用于图例、行内标签与按账号 / 按平台的色条
const EXP_LEVELS = [
  ['overdue', '已过期未标记', 'alert'],
  ['today', '今天到期', 'bell'],
  ['d3', '1–3 天内', 'clock'],
  ['d7', '4–7 天内', 'clock'],
  ['d30', '8–30 天内', 'clock'],
  ['later', '30 天以上', 'clock'],
];
const EXP_LEVEL_LABEL = Object.fromEntries(EXP_LEVELS.map(([key, label]) => [key, label]));
// 筛选 chips 用累计口径（3 天内 = 含今天到 3 天后），与顶部概览卡同一口径
const EXP_CHIPS = [
  ['all', '全部'], ['overdue', '已过期'], ['today', '今天到期'], ['d3', '3 天内'],
  ['d7', '7 天内'], ['d30', '30 天内'], ['later', '30 天以上'],
];
const EXP_CHANNEL = {
  http: 'HTTP 接口', rpc: '客户端代发', cdp: '客户端接管', gui: '界面点击',
  browser: '浏览器', mock: '演示', none: '无可用通道',
};

function expNum(n) { return fmtGroup(n, unknownText()); }
function expFmtLeft(sec) {
  const s = Math.max(0, Math.floor(sec));
  return `${pad(Math.floor(s / 3600))}:${pad(Math.floor((s % 3600) / 60))}:${pad(s % 60)}`;
}
function expChannelChip(channel) {
  return `<span class="chip">${EXP_CHANNEL[channel || ''] || '自动'}</span>`;
}
function expStatusTag(status) {
  if (status === 'disabled') return tag('gray', '账号停用');
  if (status === 'expired') return tag('failed', '登录失效');
  if (status === 'restricted') return tag('failed', '账号受限');
  return '';
}
function expGroupsBy(rows, keyFn) {
  const map = new Map();
  for (const x of rows) {
    const key = keyFn(x);
    if (!map.has(key)) map.set(key, []);
    map.get(key).push(x);
  }
  return map;
}

// ---- 数据加载（10 秒缓存：筛选 / 分组 / 排序不重复打接口；「刷新」强制重取）
async function expLoad(force) {
  if (!force && _expCache.data && Date.now() - _expCache.at < EXP_CACHE_MS) return _expCache.data;
  const [board, accts] = await Promise.all([API.expiryBoard(), API.accounts().catch(() => [])]);
  _expCache = { at: Date.now(), data: { board, accts: accts || [] } };
  return _expCache.data;
}
function expRefresh() {
  _expCache = { at: 0, data: null };
  _expFcCache = { at: 0, days: 0, data: null };
  return render('expiry');
}
// 倒计时的终点：就用后端给的 seconds_left 折算成绝对时刻，避免浏览器与服务端时区不一致
function expPrepare(board) {
  const now = Date.now();
  return (board.items || []).map(x => ({ ...x, _endMs: now + Number(x.seconds_left || 0) * 1000 }));
}
function expInUrgency(x, key) {
  const d = Number(x.days_left);
  if (key === 'overdue') return d < 0;
  if (key === 'today') return d === 0;
  if (key === 'd3') return d >= 0 && d <= 3;
  if (key === 'd7') return d >= 0 && d <= 7;
  if (key === 'd30') return d >= 0 && d <= 30;
  if (key === 'later') return d > 30;
  return true;
}
function expFilter(items) {
  const q = (_expQuery || '').trim().toLowerCase();
  const rows = items.filter(x => {
    if (!expInUrgency(x, _expUrgency)) return false;
    if (_expPlatform && x.platform_key !== _expPlatform) return false;
    if (_expAccount && String(x.account_id) !== String(_expAccount)) return false;
    if (_expSource !== 'all' && x.source !== _expSource) return false;
    if (_expRemind === 'notified' && !x.notified) return false;
    if (_expRemind === 'pending' && x.notified) return false;
    if (!q) return true;
    const a = _expAcctMap.get(x.account_id) || {};
    const hay = [x.alias, a.username, x.platform, x.platform_key, x.group_name, (x.tags || []).join(' '),
      EXP_CHANNEL[x.channel || ''] || '自动', x.expire_at, x.label].join(' ').toLowerCase();
    return hay.includes(q);
  });
  const n = v => Number(v || 0);
  if (_expSort === 'points') rows.sort((a, b) => n(b.points) - n(a.points) || a.days_left - b.days_left);
  else if (_expSort === 'account') rows.sort((a, b) => String(a.alias).localeCompare(String(b.alias)) || a.days_left - b.days_left);
  else rows.sort((a, b) => a.days_left - b.days_left || n(b.points) - n(a.points) || a.account_id - b.account_id);
  return rows;
}
function expRel(days) {
  const d = Number(days);
  if (!Number.isFinite(d)) return '—';
  if (d < 0) return `已过期 ${-d} 天`;
  if (d === 0) return '今天到期';
  if (d === 1) return '明天到期';
  return `还剩 ${d} 天`;
}
function expDayRel(days) {
  const d = Number(days);
  if (!Number.isFinite(d)) return '—';
  if (d < 0) return `已过期 ${-d} 天`;
  if (d === 0) return '今天';
  if (d === 1) return '明天';
  return `${d} 天后`;
}
function expHasFilter() {
  return _expUrgency !== 'all' || !!_expPlatform || !!_expAccount || _expSource !== 'all'
    || _expRemind !== 'all' || !!(_expQuery || '').trim();
}

// ---- 概览卡
function expStatCard(label, ico, tone, points, count, accounts, danger) {
  return `<div class="card stat exp-stat">
    <div class="stat-top"><span class="stat-label">${label}</span><span class="stat-ico ${tone}">${Icon(ico, 16)}</span></div>
    <div class="stat-value${danger ? ' danger' : ''}">${expNum(points)}<small class="exp-unit">积分</small></div>
    <div class="stat-sub">${count} 笔 · ${accounts} 个账号</div>
  </div>`;
}
function expStats(board) {
  const b = board.buckets || {};
  const get = k => b[k] || { count: 0, points: 0, accounts: 0 };
  const card = (label, ico, tone, k, danger) => expStatCard(label, ico, tone, get(k).points, get(k).count, get(k).accounts, danger);
  return `<div class="exp-stats">
    ${card('今日到期', 'bell', 'warn', 'today', true)}
    ${card('24 小时内', 'clock', 'warn', 'within_24h')}
    ${card('3 天内', 'clock', '', 'within_3d')}
    ${card('7 天内', 'clock', '', 'within_7d')}
    ${card('30 天内', 'clock', '', 'within_30d')}
    ${card('已过期未标记', 'alert', 'warn', 'overdue', true)}
  </div>`;
}

// ---- 未来 N 天到期预测（2026-12-28）：后端 expiry_forecast 的按日聚合，未知不当 0 ----
// 只读聚合 point_expiries：按到期日分组，每组写清账号、到期分、来源记录（平台上报 / 规则估算）。
// 金额未知的条目显示「未知」，合计只加已知部分，并明写「另有 N 条金额未知（不按 0 计）」；
// 完全没有到期数据的账号单独数出来，绝不写「0 分到期」。窗口默认 7 天，可切 14 / 30 天。
let _expFcDays = 7;
let _expFcCache = { at: 0, days: 0, data: null };
const EXP_FC_WINDOWS = [7, 14, 30];

async function expFcLoad(days, force) {
  const win = Number(days) || 7;
  if (!force && _expFcCache.data && _expFcCache.days === win && Date.now() - _expFcCache.at < EXP_CACHE_MS) {
    return _expFcCache.data;
  }
  const data = await API.expiryForecast(win);
  _expFcCache = { at: Date.now(), days: win, data };
  return data;
}

// 来源：平台上报 / 规则估算（estimate 是后端算好的，不按 ref_id 猜），后面跟来源标签或记录号
function expFcSource(item) {
  const label = item.estimated ? '规则估算' : '平台上报';
  const detail = item.label || item.ref_id || '';
  return `<span class="chip exp-fc-src">${esc(label)}${detail ? `<b data-i18n-skip>${esc(detail)}</b>` : ''}</span>`;
}

function expFcItem(item) {
  const pts = item.points === null || item.points === undefined ? null : Number(item.points);
  // 未知就是不显示数字（expNum 走「未知」占位），不写 0
  const ptsHtml = pts === null
    ? `<b class="exp-fc-unknown" title="${esc(aicText('fc_points_unknown') || '平台没有报这条的分数，不按 0 计')}">${esc(unknownText())}</b>`
    : `<b>${esc(expNum(pts))}</b>`;
  return `<div class="exp-fc-row">
    <span class="exp-fc-who">${avatar(item.alias, item.platform_key)}
      <b data-i18n-skip>${esc(item.alias)}</b>
      <span class="chip" data-i18n-skip>${esc(item.platform)}</span>
      ${expStatusTag(item.account_status)}</span>
    <span class="exp-fc-meta">${expFcSource(item)}</span>
    <span class="exp-fc-pts">${ptsHtml}<small>积分</small></span>
  </div>`;
}

function expFcDay(day) {
  const parts = [];
  if (day.unknown_count) {
    parts.push(`<span class="chip exp-fc-partial" title="${esc(aicText('fc_partial_title') || '这些条目平台没报分数，合计只算已知部分')}">${esc(aicText('fc_partial_chip', { n: day.unknown_count }) || `${day.unknown_count} 条未知`)}</span>`);
  }
  if (Number(day.estimated_points) > 0) {
    parts.push(`<span class="chip" title="${esc(aicText('fc_est_title') || '按平台积分时效规则估算的部分')}">${esc(aicText('fc_est_chip', { n: expNum(day.estimated_points) }) || `估算占 ${expNum(day.estimated_points)} 积分`)}</span>`);
  }
  // 这一天只有「金额未知」的条目时，合计必须是「未知」而不是 0——合计只加已知部分
  const knownTotal = Number(day.points) || 0;
  const dayPoints = knownTotal > 0 ? `${esc(expNum(knownTotal))} 积分` : esc(unknownText());
  return `<section class="exp-fc-day" data-fc-date="${esc(day.date)}">
    <div class="exp-day-h">
      <span class="exp-day-dot exp-tone-today"></span>
      <b class="exp-day-date">${esc(fmtDate(day.date))}</b>
      <span class="exp-lv">${esc(expDayRel(day.days_left))}</span>
      <span class="exp-day-sum">${dayPoints}</span>
      <span class="exp-day-sum">${day.count} 笔 · ${day.accounts} 个账号</span>
      ${parts.join('')}
    </div>
    <div class="exp-fc-items">${(day.items || []).map(expFcItem).join('') || `<div class="ue-empty">${esc(aicText('fc_day_empty') || '这一天没有可列的到期条目')}</div>`}</div>
  </section>`;
}

function expForecastCard(fc, err) {
  const days = _expFcDays;
  const windows = EXP_FC_WINDOWS.map(n =>
    `<button type="button" class="chip chip-btn${_expFcDays === n ? ' active' : ''}" data-exp-act="forecast-days" data-arg="${n}" aria-pressed="${_expFcDays === n}">${n} 天</button>`).join('');
  const head = `<div class="card-h cr-h"><span class="card-title">${esc(aicText('fc_title', { n: days }) || `未来 ${days} 天到期预测`)}</span>
      <span class="card-hint">${esc(aicText('fc_hint') || '按到期日分组 · 金额未知的条目不按 0 计')}</span>
      <span class="card-h-actions exp-fc-win" role="group" aria-label="${esc(aicText('fc_window_aria') || '预测窗口')}">${windows}</span></div>`;
  let body;
  if (err) {
    body = `<div class="ue-empty">${esc(aicText('fc_load_failed', { reason: err }) || `到期预测读取失败：${err}`)}</div>
      <div class="exp-empty-act"><button type="button" class="btn sm" data-exp-act="forecast-reload">${Icon('refresh', 12)}重试</button></div>`;
  } else if (!fc) {
    body = `<div class="ue-empty">${esc(aicText('fc_loading') || '正在读取到期预测…')}</div>`;
  } else {
    const total = fc.total || {};
    const dayList = Array.isArray(fc.days) ? fc.days : [];
    const unknownAccounts = Number(total.unknown_accounts) || 0;
    // 合计只加已知部分：一条已知的都没有时写「合计 未知」，绝不写「合计 0 积分」
    const knownTotalPoints = Number(total.points) || 0;
    const tail = [aicText('fc_total', { n: knownTotalPoints > 0 ? `${expNum(knownTotalPoints)} 积分` : unknownText() })
      || `合计 ${knownTotalPoints > 0 ? expNum(knownTotalPoints) + ' 积分' : unknownText()}`];
    if (Number(total.count) > 0) tail.push(`${Number(total.count)} 笔 · ${Number(total.accounts) || 0} 个账号`);
    if (Number(total.unknown_count) > 0) {
      tail.push(aicText('fc_unknown_items', { n: fmtGroup(total.unknown_count) }) || `另有 ${fmtGroup(total.unknown_count)} 条金额未知（不按 0 计）`);
    }
    if (unknownAccounts > 0) {
      tail.push(aicText('fc_unknown_accounts', { n: unknownAccounts }) || `${unknownAccounts} 个账号没有任何到期数据（未知，不当作 0）`);
    }
    if (fc.generated_at) tail.push(aicText('fc_generated_at', { at: fmtRel(fc.generated_at) }) || `数据生成于 ${fmtRel(fc.generated_at)}`);
    body = dayList.length
      ? `<div class="exp-fc-days">${dayList.map(expFcDay).join('')}</div>`
      : `<div class="ue-empty">${esc(aicText('fc_empty', { n: days }) || `未来 ${days} 天没有积分到期`)}</div>`;
    body += `<p class="hint exp-fc-total">${tail.map(esc).join(' · ')}</p>`;
  }
  return `<div class="card exp-fc-card" id="exp-forecast">${head}<div class="card-b">${body}</div></div>`;
}

// ---- 最近到期倒计时 + 紧急度分布
function expNextCard(board) {
  const nxt = board.next;
  const hint = '带时分秒的到期时刻按精确时刻倒计时；只给到期日的按当天 23:59:59 结束估算';
  let body;
  if (!nxt) {
    body = `<div class="ue-empty">当前没有即将到期的积分</div>`;
  } else {
    const endMs = Date.now() + Number(nxt.seconds_left || 0) * 1000;
    const acct = _expAcctMap.get(nxt.account_id) || {};
    const channel = acct.channel || '';
    body = `<div class="exp-next">
      <div class="exp-next-head">${avatar(nxt.alias, nxt.platform_key)}
        <div class="exp-next-who">
          <div class="exp-row-title"><b data-i18n-skip>${esc(nxt.alias)}</b>
            ${acct.username ? `<span class="muted" data-i18n-skip>@${esc(acct.username)}</span>` : ''}
            <span class="chip" data-i18n-skip>${esc(nxt.platform)}</span>${expChannelChip(channel)}</div>
          <div class="exp-row-meta"><span>到期 <b>${esc(nxt.expire_at)}</b></span><span>${expRel(nxt.days_left)}</span>${nxt.label ? `<span class="chip" data-i18n-skip>${esc(nxt.label)}</span>` : ''}</div>
        </div>
        <div class="exp-row-pts"><b>${expNum(nxt.points)}</b><small>积分</small></div>
      </div>
      <div class="exp-next-cd"><span>倒计时</span><b data-exp-end="${endMs}">${expFmtLeft(nxt.seconds_left)}</b>
        <button class="btn sm ghost" data-act="detail" data-id="${nxt.account_id}">查看账号</button></div>
    </div>${expUpcoming(board, nxt.id)}`;
  }
  return `<div class="card exp-next-card">
    <div class="card-h cr-h"><span class="card-title">最近到期倒计时</span><span class="card-hint">${hint}</span></div>
    <div class="card-b">${body}</div>
  </div>`;
}
// 紧接着要过期的几笔（倒计时卡下面的一小列，让卡里的空间说点有用的）
function expUpcoming(board, skipId) {
  const rest = (board.items || []).filter(x => x.days_left >= 0 && x.id !== skipId)
    .sort((a, b) => Number(a.seconds_left) - Number(b.seconds_left) || Number(b.points) - Number(a.points)).slice(0, 3);
  if (!rest.length) return '';
  return `<div class="exp-up">
    <div class="exp-up-title">接下来</div>
    ${rest.map(x => `<div class="exp-up-row">
      <span class="exp-up-date">${esc(x.expire_at)}</span>
      <b data-i18n-skip>${esc(x.alias)}</b>
      <span class="muted" data-i18n-skip>${esc(x.platform)}</span>${x.label ? `<span class="chip" data-i18n-skip>${esc(x.label)}</span>` : ''}
      <span class="exp-up-pts">${expNum(x.points)} 积分</span>
    </div>`).join('')}
  </div>`;
}
// ---- 临期额度卡（参考 magpie 用量看板的配额卡片）：每账号一张
// 色阶对齐 magpie 的 expColor：≤3 天红、≤7 天橙、≤14 天黄、更远绿（角标 / 进度条 / 到期文字共用）
function expTierColor(days) {
  const d = Number(days);
  return d <= 3 ? '#f85149' : d <= 7 ? '#e78c08' : d <= 14 ? '#c9a227' : '#3fb950';
}
function expTierLabel(days) {
  const d = Number(days);
  if (d < 0) return `已过期 ${-d} 天`;
  if (d === 0) return '今天到期';
  if (d === 1) return '明天到期';
  if (d <= 14) return `${d} 天后到期`;
  return `还剩 ${d} 天`;
}
function expQuotaCards(rows) {
  if (!rows || !rows.length) return expEmptyFiltered();
  const map = new Map();
  for (const x of rows) {
    const hit = map.get(x.account_id) || {
      id: x.account_id, alias: x.alias, platform: x.platform, platform_key: x.platform_key,
      channel: x.channel, account_status: x.account_status, total: 0, count: 0,
      reported: 0, estimated: 0, labels: [], soonest: null, soonestDays: null,
      soonestPoints: 0, soonestLabel: '', soonestPrecise: false, soonestEstimated: false,
    };
    const pts = Number(x.points || 0);
    hit.total += pts;
    hit.count += 1;
    if (x.estimated) hit.estimated += pts; else hit.reported += pts;
    if (x.label && !hit.labels.includes(x.label)) hit.labels.push(x.label);
    // 最快到期：先比到期时刻，同一时刻取金额大的（与列表排序一致）
    const s = String(x.expire_at || '');
    if (!hit.soonest || s < hit.soonest || (s === hit.soonest && pts > hit.soonestPoints)) {
      hit.soonest = s; hit.soonestDays = x.days_left; hit.soonestPoints = pts;
      hit.soonestLabel = x.label || ''; hit.soonestPrecise = !!x.precise; hit.soonestEstimated = !!x.estimated;
    }
    map.set(x.account_id, hit);
  }
  const list = [...map.values()].sort((a, b) =>
    String(a.soonest).localeCompare(String(b.soonest)) || b.total - a.total);
  const cards = list.map(r => {
    const days = Number(r.soonestDays);
    const color = expTierColor(days);
    const frac = r.total > 0 ? Math.max(0.03, Math.min(1, r.soonestPoints / r.total)) : 0;
    const labels = r.labels.slice(0, 2).map(l => `<span class="chip" data-i18n-skip>${esc(l)}</span>`).join('');
    const more = r.labels.length > 2 ? `<span class="chip">+${r.labels.length - 2}</span>` : '';
    const src = [r.reported ? tag('accent', '平台上报') : '', r.estimated ? tag('orange', '规则估算') : ''].join('');
    // 积分包名是平台给的数据（不翻译，单独跳过）；外面只留界面文字，英文侧由字典换掉标签
    const soonLabel = r.soonestLabel ? ` <span data-i18n-skip>${esc(r.soonestLabel)}</span>` : '';
    return `<div class="expq-card">
      <div class="expq-head">${avatar(r.alias, r.platform_key)}
        <div class="expq-who"><b data-i18n-skip>${esc(r.alias)}</b>
          <span class="expq-meta"><span class="chip" data-i18n-skip>${esc(r.platform)}</span>${expStatusTag(r.account_status)}</span></div>
        <i class="expq-badge" style="background:${color}">${esc(expTierLabel(days))}</i>
      </div>
      <div class="expq-row"><span class="expq-label">最快到期${soonLabel}</span>
        <b>${expNum(r.soonestPoints)}</b><small>积分</small>
        <span class="expq-date" style="color:${color}">${esc(String(r.soonest).slice(0, 16))}${r.soonestPrecise ? ' 精确' : ''}</span></div>
      <div class="expq-bar" title="这笔占该账号到期合计 ${Math.round(r.soonestPoints / Math.max(1, r.total) * 100)}%">
        <i style="width:${(frac * 100).toFixed(1)}%;background:${color}"></i></div>
      <div class="expq-row expq-sub"><span class="expq-label">到期合计</span>
        <b>${expNum(r.total)}</b><small>积分 · ${r.count} 笔</small></div>
      <div class="expq-foot">${labels}${more}${src}
        <button type="button" class="btn sm ghost" data-exp-act="account" data-arg="${r.id}">只看这个账号</button></div>
    </div>`;
  }).join('');
  return `<div class="card exp-list-card">
    <div class="card-h cr-h"><span class="card-title">临期额度卡 · 按账号</span>
      <span class="card-hint">每账号一张 · 首行是最快到期的那一笔 · 色条 = 它占该账号到期合计的比例 · 颜色 ≤3 天红 / ≤7 天橙 / ≤14 天黄 / 更久绿</span></div>
    <div class="card-b"><div class="expq-grid">${cards}</div>
      <p class="hint">卡上的分数只算平台上报 / 规则估算写进到期清单的积分；平台没给到期日的余额不在这里凑数（不混算）。</p></div>
  </div>`;
}


function expMixCard(board) {
  const levels = board.levels || [];
  const total = levels.reduce((s, x) => s + Number(x.points || 0), 0);
  const segs = total > 0 ? levels.filter(x => Number(x.points) > 0).map(x =>
    `<i class="exp-stack-seg exp-tone-${x.key}" style="width:${(Number(x.points) / total * 100).toFixed(2)}%"></i>`).join('') : '';
  const rows = levels.map(x => {
    const active = _expUrgency === x.key;
    return `<button type="button" class="exp-leg-row${active ? ' active' : ''}" data-exp-act="urgency" data-arg="${x.key}" aria-pressed="${active}">
      <i class="exp-sw exp-tone-${x.key}"></i>
      <span class="exp-leg-label">${EXP_LEVEL_LABEL[x.key] || x.key}</span>
      <span class="exp-leg-num">${x.count} 笔</span>
      <span class="exp-leg-num">${expNum(x.points)} 积分</span>
      <span class="exp-leg-num muted">${x.accounts} 个账号</span>
    </button>`;
  }).join('');
  return `<div class="card exp-mix-card">
    <div class="card-h cr-h"><span class="card-title">紧急度分布</span>
      <span class="card-hint">按互斥的紧急度分组 · 点一行只看这一档</span></div>
    <div class="card-b">
      <div class="exp-stack" aria-hidden="true">${segs}</div>
      <div class="exp-leg">${rows}</div>
    </div>
  </div>`;
}

// ---- 筛选栏
function expSelect(kind, value, options, skip) {
  const opts = options.map(([val, label]) => `<option value="${esc(val)}"${String(value) === String(val) ? ' selected' : ''}${skip && val ? ' data-i18n-skip' : ''}>${esc(label)}</option>`).join('');
  return `<select class="exp-select" data-exp-change="${kind}" aria-label="${kind}">${opts}</select>`;
}
function expToolbar(all, filtered) {
  const platforms = [...new Map(all.map(x => [x.platform_key, x.platform])).entries()]
    .map(([key, name]) => [key, name]).sort((a, b) => a[1].localeCompare(b[1]));
  const acctIds = [...new Set(all.map(x => x.account_id))];
  const accounts = acctIds.map(id => {
    const x = all.find(y => y.account_id === id);
    return [String(id), x ? x.alias : `#${id}`];
  }).sort((a, b) => a[1].localeCompare(b[1]));
  const chips = EXP_CHIPS.map(([key, label]) => {
    const active = _expUrgency === key;
    return `<button type="button" class="chip chip-btn${active ? ' active' : ''}" data-exp-act="urgency" data-arg="${key}" aria-pressed="${active}">${label}</button>`;
  }).join('');
  const views = [['timeline', '时间线'], ['account', '按账号'], ['platform', '按平台'], ['quota', '临期额度卡']].map(([key, label]) => {
    const active = _expGroup === key;
    return `<button type="button" class="chip chip-btn${active ? ' active' : ''}" data-exp-act="group" data-arg="${key}" aria-pressed="${active}">${label}</button>`;
  }).join('');
  const totalPts = filtered.reduce((s, x) => s + Number(x.points || 0), 0);
  const acctCount = new Set(filtered.map(x => x.account_id)).size;
  return `<div class="card exp-filter-card">
    <div class="card-h cr-h"><span class="card-title">筛选与分组</span>
      <span class="card-hint">筛选结果：${filtered.length} 笔 · 合计 ${expNum(totalPts)} 积分 · 涉及 ${acctCount} 个账号</span></div>
    <div class="card-b">
      <div class="exp-filter-row">
        <input id="exp-search" class="pts-search exp-search" type="search" value="${esc(_expQuery)}"
          placeholder="搜索账号 / 平台 / 分组 / 标签…" aria-label="搜索到期条目">
        ${expHasFilter() ? `<button type="button" class="btn sm" data-exp-act="reset">重置筛选</button>` : ''}
        <button type="button" class="btn sm" data-exp-act="refresh">${Icon('refresh', 13)}刷新</button>
        <button type="button" class="btn sm" data-exp-act="rescan">${Icon('bell', 13)}重新扫描</button>
        <button type="button" class="btn sm ghost" data-export-open="expiries" data-export-caption="到期记录">${Icon('send', 13)}导出</button>
      </div>
      <div class="exp-filter-row"><span class="exp-filter-label">紧急度</span>${chips}</div>
      <div class="exp-filter-row"><span class="exp-filter-label">视图</span>${views}</div>
      <div class="exp-filter-row exp-filter-selects">
        <label class="exp-field"><span>平台</span>${expSelect('platform', _expPlatform, [['', '全部平台'], ...platforms])}</label>
        <label class="exp-field"><span>账号</span>${expSelect('account', _expAccount, [['', '全部账号'], ...accounts], true)}</label>
        <label class="exp-field"><span>来源</span>${expSelect('source', _expSource, [['all', '全部来源'], ['reported', '平台上报'], ['rule', '规则估算']])}</label>
        <label class="exp-field"><span>提醒</span>${expSelect('remind', _expRemind, [['all', '全部'], ['notified', '已提醒'], ['pending', '未提醒']])}</label>
        <label class="exp-field"><span>排序</span>${expSelect('sort', _expSort, [['soonest', '最早过期优先'], ['points', '积分最多优先'], ['account', '按账号名']])}</label>
      </div>
    </div>
  </div>`;
}

// ---- 逐笔清单（时间线）
function expRow(x) {
  const a = _expAcctMap.get(x.account_id) || {};
  const flags = x.notify_kind === 'critical' ? tag('failed', '紧急') : x.notify_kind === 'warn' ? tag('orange', '预警') : '';
  const remind = x.notified ? `<span class="chip">${Icon('bell', 12)}已提醒</span>${flags}` : '<span class="chip">未提醒</span>';
  const group = x.group_name ? `<span class="chip"><span>分组</span><b data-i18n-skip>${esc(x.group_name)}</b></span>` : '';
  const tags = (x.tags || []).slice(0, 3).map(t => `<span class="chip exp-tag" data-i18n-skip>${esc(t)}</span>`).join('');
  const countdown = x.days_left >= 0
    ? `<span>倒计时</span><b class="exp-cd" data-exp-end="${x._endMs}">${expFmtLeft(Math.floor((x._endMs - Date.now()) / 1000))}</b>`
    : '';
  return `<div class="exp-row exp-tone-${x.bucket}">
    <div class="exp-row-main">
      <div class="exp-row-title">
        <b data-i18n-skip>${esc(x.alias)}</b>
        ${a.username ? `<span class="muted" data-i18n-skip>@${esc(a.username)}</span>` : ''}
        <span class="chip" data-i18n-skip>${esc(x.platform)}</span>${expChannelChip(x.channel)}${group}${tags}
      </div>
      <div class="exp-row-tags">
        <span class="exp-lv exp-tone-${x.bucket}">${EXP_LEVEL_LABEL[x.bucket] || x.bucket}</span>
        ${x.estimated ? tag('orange', '规则估算') : tag('accent', '平台上报')}
        ${x.label ? `<span class="chip exp-src-label" data-i18n-skip title="积分来源">${esc(x.label)}</span>` : ''}
        ${x.precise ? '<span class="chip" title="平台逐笔上报，带时分秒">精确时刻</span>' : ''}
        ${remind}${expStatusTag(x.account_status)}
      </div>
      <div class="exp-row-meta">
        <span>到期 <b>${esc(x.expire_at)}</b></span>
        <span>${expRel(x.days_left)}</span>
        ${countdown}
        <span class="muted">#${x.account_id}</span>
        <button class="btn sm ghost exp-open" data-act="detail" data-id="${x.account_id}">查看账号</button>
      </div>
    </div>
    <div class="exp-row-pts"><b>${expNum(x.points)}</b><small>积分</small></div>
  </div>`;
}
function expEmptyFiltered() {
  return `<div class="card"><div class="card-b">${emptyBlock('没有符合筛选条件的积分到期条目', 'search')}
    <div class="exp-empty-act"><button type="button" class="btn sm" data-exp-act="reset">重置筛选</button></div></div></div>`;
}
function expTimeline(rows) {
  if (!rows.length) return expEmptyFiltered();
  // 按「到期日」分组：同一天的精确时刻条目归到同一天，行内再显示各自的时分秒
  const days = expGroupsBy(rows, x => String(x.expire_at || '').slice(0, 10));
  const keys = [...days.keys()].sort();
  return `<div class="card exp-list-card">
    <div class="card-h cr-h"><span class="card-title">到期时间线</span>
      <span class="card-hint">按到期日从近到远排列 · 每笔标注平台通道、账号、来源与提醒状态</span></div>
    <div class="card-b exp-timeline">${keys.map(d => {
      const list = days.get(d);
      const pts = list.reduce((s, x) => s + Number(x.points || 0), 0);
      const first = list[0];
      return `<section class="exp-day">
        <div class="exp-day-h">
          <span class="exp-day-dot exp-tone-${first.bucket}"></span>
          <b class="exp-day-date">${esc(d)}</b>
          <span class="exp-lv exp-tone-${first.bucket}">${expDayRel(first.days_left)}</span>
          <span class="exp-day-sum">${list.length} 笔 · ${expNum(pts)} 积分</span>
        </div>
        <div class="exp-day-body">${list.map(expRow).join('')}</div>
      </section>`;
    }).join('')}</div>
  </div>`;
}

// ---- 按账号汇总
function expByAccount(rows) {
  if (!rows.length) return expEmptyFiltered();
  const map = new Map();
  for (const x of rows) {
    const hit = map.get(x.account_id) || { id: x.account_id, alias: x.alias, platform: x.platform, platform_key: x.platform_key,
      channel: x.channel, account_status: x.account_status, points: 0, count: 0,
      soonest: x.expire_at, days_left: x.days_left, levels: {} };
    hit.points += Number(x.points || 0);
    hit.count += 1;
    hit.levels[x.bucket] = (hit.levels[x.bucket] || 0) + Number(x.points || 0);
    if (x.expire_at < hit.soonest) { hit.soonest = x.expire_at; hit.days_left = x.days_left; }
    map.set(x.account_id, hit);
  }
  const list = [...map.values()].sort((a, b) => a.soonest.localeCompare(b.soonest) || b.points - a.points);
  return `<div class="card exp-list-card">
    <div class="card-h cr-h"><span class="card-title">按账号汇总</span>
      <span class="card-hint">每个账号一行 · 色条是各紧急度的积分占比 · 点按钮只看该账号</span></div>
    <div class="card-b"><div class="exp-groups">${list.map(r => {
      const a = _expAcctMap.get(r.id) || {};
      const total = r.points || 1;
      const segs = EXP_LEVELS.filter(([k]) => r.levels[k]).map(([k]) =>
        `<i class="exp-stack-seg exp-tone-${k}" style="width:${(r.levels[k] / total * 100).toFixed(2)}%"></i>`).join('');
      const active = String(_expAccount) === String(r.id);
      return `<div class="exp-gcard${active ? ' active' : ''}">
        <div class="exp-gcard-head">${avatar(r.alias, r.platform_key)}
          <div class="exp-gcard-who"><div class="exp-row-title"><b data-i18n-skip>${esc(r.alias)}</b>
            ${a.username ? `<span class="muted" data-i18n-skip>@${esc(a.username)}</span>` : ''}
            <span class="chip" data-i18n-skip>${esc(r.platform)}</span>${expChannelChip(r.channel)}${expStatusTag(r.account_status)}</div>
            <div class="exp-row-meta"><span>${r.count} 笔</span><span>最近到期 <b>${esc(r.soonest)}</b></span><span>${expRel(r.days_left)}</span></div></div>
          <div class="exp-row-pts"><b>${expNum(r.points)}</b><small>积分</small></div>
        </div>
        <div class="exp-stack exp-stack-sm">${segs}</div>
        <div class="exp-gcard-foot"><span class="muted">#${r.id}</span>
          <button type="button" class="btn sm ghost" data-exp-act="account" data-arg="${r.id}">只看这个账号</button></div>
      </div>`;
    }).join('')}</div></div>
  </div>`;
}

// ---- 按平台汇总
function expByPlatform(rows) {
  if (!rows.length) return expEmptyFiltered();
  const map = new Map();
  for (const x of rows) {
    const hit = map.get(x.platform_key) || { key: x.platform_key, name: x.platform, points: 0, count: 0,
      accounts: new Set(), soonest: x.expire_at, days_left: x.days_left, levels: {} };
    hit.points += Number(x.points || 0);
    hit.count += 1;
    hit.accounts.add(x.account_id);
    hit.levels[x.bucket] = (hit.levels[x.bucket] || 0) + Number(x.points || 0);
    if (x.expire_at < hit.soonest) { hit.soonest = x.expire_at; hit.days_left = x.days_left; }
    map.set(x.platform_key, hit);
  }
  const list = [...map.values()].sort((a, b) => b.points - a.points);
  const max = Math.max(...list.map(r => r.points), 1);
  const sum = list.reduce((s, r) => s + r.points, 0) || 1;
  return `<div class="card exp-list-card">
    <div class="card-h cr-h"><span class="card-title">按平台汇总</span>
      <span class="card-hint">条形按筛选结果内积分占比 · 点一行只看这个平台</span></div>
    <div class="card-b"><div class="exp-pf-list">${list.map(r => {
      const active = _expPlatform === r.key;
      const w = Math.max(4, Math.round(r.points / max * 100));
      const pct = Math.round(r.points / sum * 1000) / 10;
      return `<button type="button" class="exp-pf-row${active ? ' active' : ''}" data-exp-act="platform" data-arg="${esc(r.key)}" aria-pressed="${active}">
        <span class="exp-pf-head"><b data-i18n-skip>${esc(r.name)}</b>
          <small>${r.accounts.size} 个账号 · ${r.count} 笔 · 最近到期 ${esc(r.soonest)}</small></span>
        <span class="exp-pf-bar"><i style="width:${w}%"></i></span>
        <span class="exp-pf-val"><b>${expNum(r.points)}</b><small>积分 · 占比 ${pct}%</small></span>
      </button>`;
    }).join('')}</div></div>
  </div>`;
}

async function pageExpiry() {
  const data = await expLoad(false);
  // 到期预测单独容错：它挂了不该让整页打不开（其余区块照常渲染）
  let fc = null, fcErr = '';
  try { fc = await expFcLoad(_expFcDays, false); } catch (err) { fcErr = (err && err.message) || '请求异常'; }
  const board = data.board || { items: [], buckets: {}, levels: [], next: null, total: { count: 0, points: 0, accounts: 0 } };
  _expAcctMap = new Map((data.accts || []).map(a => [a.id, a]));
  const all = expPrepare(board);
  const filtered = expFilter(all);
  const hasAny = all.length > 0;

  let main;
  if (!hasAny) {
    main = `<div class="card"><div class="card-b">${emptyBlock('暂无积分到期记录：签到或读取余额时会把平台上报的到期日登记进来；没有到期日的平台按积分时效规则估算', 'clock')}
      <div class="exp-empty-act"><button type="button" class="btn sm" data-exp-act="rescan">${Icon('bell', 13)}重新扫描</button>
        <button type="button" class="btn sm" data-act="go" data-arg="credits">去积分中心</button></div></div></div>`;
  } else if (_expGroup === 'account') {
    main = expByAccount(filtered);
  } else if (_expGroup === 'platform') {
    main = expByPlatform(filtered);
  } else if (_expGroup === 'quota') {
    main = expQuotaCards(filtered);
  } else {
    main = expTimeline(filtered);
  }

  const html = `
    ${expStats(board)}
    ${expForecastCard(fc, fcErr)}
    <div class="exp-top">${expNextCard(board)}${expMixCard(board)}</div>
    ${expToolbar(all, filtered)}
    ${main}
    <p class="hint"><span>口径：到期时间来自平台上报（WorkBuddy 逐包奖励积分带时分秒与来源标签，如「Buddy 加油站签到」）或按平台积分时效规则估算（标签区分）；只给到期日的按当天 23:59:59 结束估算；已过期未标记 = 过了到期日但还没被「过期检查」标成已过期；演示账号与回收站账号不计入。豆包额度是累计发放口径（无剩余字段时标累计口径，不入账）；千问办公到期时间来自客户端分池接口（每笔的 valid_to，取最早到期且有余额的那笔）；Trae 国际版不发请求。</span>
      <span>数据生成于</span> <b>${esc(board.generated_at || '—')}</b></p>`;
  return { html, after: () => expTickCountdowns() };
}

// ---- 倒计时每秒跳一次（只改数字，不重绘页面）
function expTickCountdowns() {
  document.querySelectorAll('#content [data-exp-end]').forEach(el => {
    const left = Math.floor((Number(el.dataset.expEnd) - Date.now()) / 1000);
    el.textContent = left > 0 ? expFmtLeft(left) : '00:00:00';
  });
}
setInterval(expTickCountdowns, 1000);

// 预测区自己的失败重试：只重取这一块（不清整页缓存）
async function expFcReload(btn) {
  await withLoading(btn, async () => {
    try { await expFcLoad(_expFcDays, true); } catch (_) { /* 失败也重画：卡片里会写明原因 */ }
    await render('expiry');
  });
}

async function expRescan(btn) {
  await withLoading(btn, async () => {
    try {
      // 先把 WorkBuddy 逐包「平台奖励积分」的精确到期 / 来源标签同步进来（失败不拦着后面的过期检查）
      try { await API.expirySync(); } catch (_) {}
      const r = await API.expireCheck(false);
      if (r && r.ok) { toast('已重新扫描到期积分'); await expRefresh(); return; }
      // 失败要带后端给的原因，不能只写「扫描失败」；没给原因也要说清
      const why = (r && (r.message || r.error)) || '后端未返回失败原因';
      toast('扫描失败：' + why, 'err');
    } catch (err) { toast('扫描失败：' + ((err && err.message) || '请求异常'), 'err'); }
  });
}

// ---- 页面自己的事件委托（只认 data-exp-*，不影响别的页面）
document.addEventListener('click', e => {
  const el = e.target.closest ? e.target.closest('[data-exp-act]') : null;
  if (!el || !el.closest('#content')) return;
  const act = el.dataset.expAct, arg = el.dataset.arg || '';
  if (act === 'urgency') _expUrgency = arg || 'all';
  else if (act === 'group') _expGroup = arg || 'timeline';
  else if (act === 'platform') _expPlatform = _expPlatform === arg ? '' : arg;
  else if (act === 'account') _expAccount = String(_expAccount) === arg ? '' : arg;
  else if (act === 'reset') {
    _expUrgency = 'all'; _expPlatform = ''; _expAccount = ''; _expSource = 'all';
    _expRemind = 'all'; _expSort = 'soonest'; _expQuery = '';
  } else if (act === 'refresh') { expRescan(el); return; }
  else if (act === 'rescan') { expRescan(el); return; }
  else if (act === 'forecast-days') { _expFcDays = Number(arg) || 7; }
  else if (act === 'forecast-reload') { expFcReload(el); return; }
  else return;
  render('expiry');
});
document.addEventListener('change', e => {
  const el = e.target.closest ? e.target.closest('[data-exp-change]') : null;
  if (!el || !el.closest('#content')) return;
  const kind = el.dataset.expChange;
  if (kind === 'platform') _expPlatform = el.value || '';
  else if (kind === 'account') _expAccount = el.value || '';
  else if (kind === 'source') _expSource = el.value || 'all';
  else if (kind === 'remind') _expRemind = el.value || 'all';
  else if (kind === 'sort') _expSort = el.value || 'soonest';
  else return;
  render('expiry');
});
let _expSearchTimer = null;
document.addEventListener('input', e => {
  if (!e.target || e.target.id !== 'exp-search') return;
  _expQuery = e.target.value || '';
  clearTimeout(_expSearchTimer);
  _expSearchTimer = setTimeout(async () => {
    const pos = e.target.selectionStart;
    await render('expiry');
    const input = document.getElementById('exp-search');
    if (input) { input.focus(); try { input.setSelectionRange(pos, pos); } catch (_) {} }
  }, 220);
});
