// 积分中心：参考多账号工作台（TraeWorkAssistant / CreditDaddy / NextAgentX 的「平台通道 + 账号列表 + 账号详情」）
// 左侧按平台通道筛选并列出全部真实账号（展示账号名称），右侧是选中账号的平台真实积分与本地记录。
let _creditsDays = 30;
let _creditsSel = null;           // 选中的账号 id
let _creditsChannel = 'all';      // 平台通道筛选：all / platform key
let _creditsQuery = '';           // 账号搜索
let _creditsLedgerAll = false;    // 本地流水：false 只看当前账号，true 看全部账号
let _creditsDetailCache = { days: null, at: 0, map: null };   // 切换账号不重复打平台接口（点「刷新」清空）
const CREDITS_CACHE_MS = 15000;
const RP_PACKAGE_TYPE = { grant_point: '发放积分', event_bonus: '活动奖励', subscription: '订阅',
  user_quota: '套餐额度', addon_quota: '加量包' };   // user_quota / addon_quota：Qoder 的套餐额度与加量包
const RP_SOURCE = { login_bonus: '每日签到', daily_login_grant: '每日登录赠送',
  growth_plan_2026_bonus: '成长计划奖励' };
const RP_CHANGE_TYPE = { reward: '奖励', free_grant: '免费发放' };
const CR_CHANNEL = { http: 'HTTP 接口', rpc: '客户端代发', cdp: '客户端接管', gui: '界面点击', browser: '浏览器' };

function creditsRefresh() {
  _creditsDetailCache = { days: null, at: 0, map: null };
  return render('credits');
}
function rpNum(v) { const n = Number(v); return v === null || v === undefined || v === '' || !Number.isFinite(n) ? null : n; }
function rpFmt(v) { const n = rpNum(v); return n === null ? '—' : String(Math.round(n * 100) / 100); }
function rpDaysLeft(date) {
  if (!date) return null;
  const t = new Date(date + 'T23:59:59').getTime();
  return Number.isFinite(t) ? Math.ceil((t - Date.now()) / 86400000) : null;
}
function crChannelLabel(a) {
  return (a.channel_info && a.channel_info.label) || CR_CHANNEL[a.channel] || '自动';
}
function crTodayLabel(a) {
  const map = { ok: '今日已签到', already: '今日已签到', inactive: '无活动', failed: '签到失败',
    no_session: '登录失效', restricted: '受限', cooldown: '冷却中', channel_blocked: '通道拦截',
    no_entry: '未实装', dry_run: '演练' };
  // F13 七态：优先用后端给的统一状态文字（限流会带分钟数），老数据回落到按结果码翻译
  return a.today_result ? (a.today_state_text || map[a.today_result] || a.today_result) : '今日未签到';
}

// 平台真实积分详情（统一结构）：余额 + 积分包（若平台支持）+ 消耗 / 发放流水（若平台支持）
function realPointsBody(a, r, opts = {}) {
  if (!r || !r.supported) return '';
  if (!r.ok) {
    return `<p class="hint">${Icon('alert', 14)} 平台真实积分读取失败：${esc(r.error || r.message || '未知错误')}</p>`;
  }
  const b = r.balance || {};
  const packages = r.packages || [];
  const active = packages.filter(p => (rpNum(p.left) || 0) > 0);
  const usage = r.usage || { ok: false, items: [], total_count: 0 };
  const charge = r.charge || { ok: false, items: [], total_count: 0 };
  const hasPkgs = r.packages_supported === true || (r.packages_supported === undefined && packages.length > 0);
  const hasRecords = r.records_supported === true || r.records_supported === undefined;
  const maxRows = opts.compact ? 6 : 15;
  const showPkgs = opts.compact ? active.slice(0, 10) : active;
  const pkgRows = showPkgs.map(p => {
    const d = rpDaysLeft(p.expire_at);
    const unit = p.unit ? ` <small class="muted">${esc(p.unit)}</small>` : '';
    // package_type 只有部分平台给（只认已知枚举，其余照原样显示）；平台没标类型时仍然叫作「积分包」，不让类型列空着
    const typeLabel = RP_PACKAGE_TYPE[p.package_type] || p.package_type || '积分包';
    // product 有的是可读名称（如 Trae 的「签到奖励」），有的是平台包号（如 WorkBuddy 的 TCACA_code_…）；包号才加「包号」前缀
    const prodCode = p.product && /^[A-Za-z0-9_-]+$/.test(p.product) && /[0-9_]/.test(p.product);
    const prod = p.product && p.product !== 'dumate'
      ? `<small class="muted"> · ${prodCode ? '包号 ' : ''}${esc(p.product)}</small>` : '';
    const expire = p.expire_at
      ? `${esc(p.expire_at)}${d === null ? '' : ` <span class="chip">${d} 天</span>`}`
      : '<span title="平台接口没有返回这个积分包的到期日">未提供</span>';
    return `<tr>
      <td class="num muted">${expire}</td>
      <td>${esc(typeLabel)}${prod}</td>
      <td class="num"><b>${rpFmt(p.left)}</b>${unit}</td>
      <td class="num muted">${rpFmt(p.total)}${unit}</td>
      <td class="num muted">${rpFmt(p.used)}${unit}</td>
      <td>${tag(p.status === 'active' ? 'ok' : 'gray', p.status || '—')}</td>
    </tr>`;
  }).join('');
  const usageItems = (usage.items || []).slice(0, maxRows);
  const usageRows = usageItems.map(it => {
    const ch = rpNum(it.change);
    const label = it.reason || it.operation || it.conversation || it.service_name || (it.product ? '模型调用消耗' : '消耗');
    const extra = [
      it.conversation && it.conversation !== label ? it.conversation : '',
      it.skill_code ? `技能 ${it.skill_code}${it.skill_calls ? ' ×' + it.skill_calls : ''}` : '',
      it.service_name && it.service_name !== label ? it.service_name : '',
    ].filter(Boolean).join(' · ');
    return `<tr>
      <td class="num muted">${fmtDT(it.ts)}</td>
      <td><div class="cell-inline"><b>${esc(label)}</b>${extra ? `<small>${esc(extra)}</small>` : ''}</div></td>
      <td class="num ${ch !== null && ch < 0 ? 'neg' : 'muted'}">${ch === null ? '—' : (ch >= 0 ? '+' : '') + rpFmt(ch)}</td>
    </tr>`;
  }).join('');
  const chargeItems = (charge.items || []).slice(0, maxRows);
  const chargeRows = chargeItems.map(it => {
    const ch = rpNum(it.change);
    const kind = RP_CHANGE_TYPE[it.change_type] || it.change_type || '';
    return `<tr>
      <td class="num muted">${fmtDT(it.ts)}</td>
      <td>${esc(RP_SOURCE[it.source] || it.source || '—')}${kind ? ` <span class="chip">${esc(kind)}</span>` : ''}</td>
      <td>${esc(RP_PACKAGE_TYPE[it.package_type] || it.package_type || '—')}</td>
      <td class="num pos">${ch === null ? '—' : '+' + rpFmt(ch)}</td>
      <td class="num muted">${esc(it.expires_at || '—')}</td>
    </tr>`;
  }).join('');
  const usageMeta = usage.ok
    ? `近 ${r.days} 天共 ${usage.total_count} 笔，合计消耗 ${rpFmt(usage.consumed_points)} 积分${(usage.items || []).length < usage.total_count ? ` · 显示最近 ${usageItems.length} 笔` : ''}`
    : (usage.error || '查询失败');
  const chargeMeta = charge.ok
    ? `近 ${r.days} 天共 ${charge.total_count} 笔${charge.items.length < charge.total_count ? ` · 显示最近 ${chargeItems.length} 笔` : ''}`
    : (charge.error || '查询失败');
  const pkgsSection = hasPkgs ? `
    <div class="section-h" style="margin-top:14px"><span>积分包</span><span class="card-hint">${active.length} 个未用完${active.length > showPkgs.length ? ` · 只显示最早到期的 ${showPkgs.length} 个` : ''}</span></div>
    <div class="table-wrap"><table>
      <thead><tr><th>到期日</th><th>类型</th><th>剩余</th><th>总额</th><th>已用</th><th>状态</th></tr></thead>
      <tbody>${pkgRows || emptyRow(6, '没有未用完的积分包')}</tbody>
    </table></div>` : '';
  const recordsSection = hasRecords ? `
    <div class="section-h" style="margin-top:14px"><span>消耗记录</span><span class="card-hint">${esc(usageMeta)}</span></div>
    ${usage.ok ? `<div class="table-wrap"><table>
      <thead><tr><th>时间</th><th>说明</th><th>变动</th></tr></thead>
      <tbody>${usageRows || emptyRow(3, '这段时间没有消耗记录')}</tbody></table></div>` : ''}
    <div class="section-h" style="margin-top:14px"><span>发放记录</span><span class="card-hint">${esc(chargeMeta)}</span></div>
    ${charge.ok ? `<div class="table-wrap"><table>
      <thead><tr><th>时间</th><th>来源</th><th>类型</th><th>变动</th><th>到期日</th></tr></thead>
      <tbody>${chargeRows || emptyRow(5, '这段时间没有发放记录')}</tbody></table></div>` : ''}` : '';
  return `
    <div class="backup-nums">
      <span>可用积分<b>${rpFmt(b.points_exact ?? b.points)}</b><small>平台实时余额（整数显示 ${rpFmt(b.points)}）</small></span>
      ${(b.total !== null && b.total !== undefined) || (b.used !== null && b.used !== undefined)
        ? `<span>总积分 / 已用<b>${rpFmt(b.total)} / ${rpFmt(b.used)}</b><small>${b.is_subscribed ? '订阅账号' : '平台口径'}</small></span>` : ''}
      ${hasPkgs ? `<span>未用完积分包<b>${active.length}</b><small>另有 ${Math.max(0, packages.length - active.length)} 个已用完</small></span>` : ''}
      ${hasRecords && usage.ok ? `<span>近 ${r.days} 天消耗<b>${rpFmt(usage.consumed_points)}</b><small>${usage.total_count} 笔</small></span>` : ''}
      ${hasRecords && charge.ok ? `<span>近 ${r.days} 天发放<b>${charge.total_count} 笔</b><small>平台发放记录</small></span>` : ''}
    </div>
    ${pkgsSection}
    ${recordsSection}
    <p class="hint">数据直接来自平台接口${hasRecords ? '（quota_overview / records/usage / records/charge）' : '（余额接口）'}，只读查询、不消耗积分；抓取于 ${esc(r.fetched_at || '—')}。</p>`;
}

function creditsAccountRow(x, selectedId) {
  const { a, r } = x;
  const real = r && r.supported && r.ok;
  const pts = real ? rpFmt(r.balance.points_exact ?? r.balance.points) : (a.points_after ?? 0);
  const source = real ? '平台实时' : (a.balance_source === 'snapshot' ? '本地快照' : (a.balance_source === 'ledger' ? '本地记账' : '暂无记录'));
  const status = a.status === 'expired' ? tag('no_session') : a.status === 'restricted' ? tag('restricted')
    : a.status === 'active' ? '' : tag('none', '已停用');
  return `<button type="button" class="pts-account-row${a.id === selectedId ? ' active' : ''}"
      data-act="credits-select" data-arg="${a.id}" aria-pressed="${a.id === selectedId}" title="${esc(a.alias)} · ${esc(a.platform_name || a.platform)} · #${a.id}">
    ${avatar(a.alias, a.platform)}
    <span class="pts-account-main">
      <b><span data-i18n-skip>${esc(a.alias)}</span>${status}</b>
      <small class="pts-uname"${a.username ? ' data-i18n-skip' : ''}>${a.username ? '@' + esc(a.username) : '用户名未获取'}</small>
      <small>${esc(a.platform_name || a.platform)} · #${a.id} · ${esc(crChannelLabel(a))} · ${esc(crTodayLabel(a))}</small>
    </span>
    <span class="pts-account-value"><b>${pts}</b><small>${source}</small></span>
  </button>`;
}

function creditsChannelSwitch(a) {
  const opts = (a.channel_info && a.channel_info.options) || [];
  if (!opts.length) return '';
  const cur = a.channel || '';
  const activeOpt = opts.find(o => o.key === cur) || opts[0] || {};
  return `<div class="pts-channel-switch">
    <span class="pts-label">签到通道</span>
    ${opts.map(o => `<button type="button" class="pts-option${cur === o.key ? ' active' : ''}"
      data-act="credits-set-channel" data-id="${a.id}" data-channel="${esc(o.key)}"
      ${o.available ? '' : 'disabled'} title="${esc(o.available ? (o.hint || '') : (o.reason || '不可用'))}">${esc(o.label)}</button>`).join('')}
    <span class="hint">${esc(activeOpt.hint || '')}</span>
  </div>`;
}

function creditsSelectedCard(x) {
  const { a, r } = x;
  const detailOk = r && r.supported && r.ok;
  const sourceTag = !r || !r.supported ? tag('gray', '仅本地记录')
    : detailOk ? tag('ok', '平台真实数据') : tag('orange', '平台读取失败');
  const daysCtl = [7, 30, 90].map(d => `<button class="chip chip-btn${d === _creditsDays ? ' active' : ''}" type="button"
      data-act="credits-days" data-arg="${d}">${d} 天</button>`).join('');
  const realHtml = !r || !r.supported
    ? `<p class="hint">${Icon('coins', 14)} ${esc((r && r.message) || '这个平台暂未提供平台真实积分明细，下面显示本地记录。')}</p>`
    : realPointsBody(a, r);
  const latest = (a.success_list || [])[0];
  return `<div class="card pts-detail">
    <div class="card-h" style="align-items:flex-start;flex-wrap:wrap;gap:8px">
      <div class="pts-detail-title">${avatar(a.alias, a.platform)}
        <div><h2><span data-i18n-skip>${esc(a.alias)}</span>${a.status !== 'active' ? ' ' + tag(a.status) : ''}</h2>
          <small class="pts-uname"${a.username ? ' data-i18n-skip' : ''}>${a.username ? '@' + esc(a.username) : '用户名未获取'}</small>
          <small>${esc(a.platform_name || a.platform)} · 账号 #${a.id} · ${esc(crTodayLabel(a))}</small></div></div>
      <span class="card-h-actions" style="display:flex;gap:6px;flex-wrap:wrap">
        <button class="btn sm ghost" type="button" data-act="credits-rename" data-id="${a.id}" data-alias="${esc(a.alias)}">${Icon('file', 12)}改名</button>
        <button class="btn sm ghost" type="button" data-act="detail" data-id="${a.id}">${Icon('search', 12)}签到明细</button>
        <button class="btn sm ghost" type="button" data-act="refresh-credits">${Icon('refresh', 12)}刷新</button>
      </span>
    </div>
    <div class="card-b">
      <div class="pts-detail-banner">
        <span>${sourceTag}</span>
        <span>账号 <b data-i18n-skip>${esc(a.alias)}</b>（#${a.id} · ${esc(a.platform_name || a.platform)}）</span>
        <span>用户名：<b${a.username ? ' data-i18n-skip' : ''}>${a.username ? '@' + esc(a.username) : '未获取'}</b></span>
        <span>当前通道：<b>${esc(crChannelLabel(a))}</b></span>
        <span>平台状态：<b>${esc(a.status)}</b></span>
        ${latest ? `<span>最近成功：<b>${esc(latest.date)}</b>${latest.gained ? `（+${latest.gained}）` : ''}</span>` : ''}
        <span class="pts-days">${daysCtl}</span>
      </div>
      ${creditsChannelSwitch(a)}
      <div class="section-h" style="margin-top:4px"><span>平台真实积分</span>
        <span class="card-hint">${detailOk ? '来自平台接口 · 实时' : (!r || !r.supported ? '该平台暂未提供平台明细接口' : '平台读取失败')}</span></div>
      ${realHtml}
      <div class="section-h" style="margin-top:14px"><span>本地记录概览</span>
        <span class="card-hint">来自本机签到与流水（账号 #${a.id}，不是平台实时值）</span></div>
      <div class="backup-nums">
        <span>本地已知余额<b>${a.points_after ?? 0}</b><small>${a.balance_source === 'snapshot' ? '平台快照' : a.balance_source === 'ledger' ? '本地流水推算' : '暂无记录'}</small></span>
        <span>今日签到<b>${esc(crTodayLabel(a))}${a.today_gained ? ' · +' + a.today_gained : ''}</b><small>${(a.success_list || []).length} 成功 / ${(a.fail_list || []).length} 失败</small></span>
        <span>${a.streak_source === 'local' ? '本期累计' : '连续签到'}<b>${a.streak_days ?? 0} 天</b><small>${a.streak_source === 'local' ? '本机按签到记录数' : '平台上报'}</small></span>
        <span>累计签到<b>${a.total_days ?? 0} 天</b><small>账号 #${a.id}</small></span>
      </div>
    </div>
  </div>`;
}

// ---------------------------------------------------------------- F30 分平台概览 / 每日进出 / 到期日历
const pfNum = n => Number(n || 0).toLocaleString('zh-CN');

function creditsPlatformCards(pf) {
  if (!pf.platforms.length) return emptyBlock('还没有真实账号的积分数据：添加账号或跑一次「刷新余额」后会出现在这里', 'coins');
  return `<div class="pf-grid">${pf.platforms.map(p => `
    <button type="button" class="pf-card${_creditsChannel === p.key ? ' active' : ''}" data-act="credits-channel-tab" data-arg="${esc(p.key)}"
      title="只看这个平台的账号">
      <span class="pf-head"><b>${esc(p.name)}</b><small>${p.accounts} 个账号${p.active < p.accounts ? ` · ${p.active} 个启用` : ''}</small></span>
      <span class="pf-balance"><b>${pfNum(p.balance)}</b><small>积分${p.unknown ? ` · ${p.unknown} 个账号余额未知` : ''}</small></span>
      <span class="pf-flow"><span>近 ${pf.days} 天 <b class="pos">+${pfNum(p.gained)}</b>${p.spent ? ` <b class="neg">−${pfNum(p.spent)}</b>` : ''}</span>
        ${p.expiring ? tag(p.expiring_7d ? 'red' : 'orange', `${pfNum(p.expiring)} 将过期`) : `<span class="muted">${pf.days} 天内无过期</span>`}</span>
    </button>`).join('')}</div>`;
}

// 每天两根柱：上半是获得的，下半是消耗的，各自按自己的最大值缩放（两边量级差得多时才都看得见）
function creditsDailyBars(tr) {
  const pts = tr.points || [];
  if (!pts.some(p => p.gained || p.spent)) return emptyBlock('还没有积分流水', 'coins');
  const maxIn = Math.max(1, ...pts.map(p => p.gained)), maxOut = Math.max(1, ...pts.map(p => p.spent));
  const sumIn = pts.reduce((s, p) => s + p.gained, 0), sumOut = pts.reduce((s, p) => s + p.spent, 0);
  return `<div class="dbars">${pts.map((p, i) => `
    <div class="dbar" title="${p.date}：获得 ${pfNum(p.gained)} · 消耗 ${pfNum(p.spent)}">
      <i style="height:${Math.round(p.gained / maxIn * 100)}%"></i><em style="height:${Math.round(p.spent / maxOut * 100)}%"></em>
      <span>${(pts.length - 1 - i) % 5 === 0 ? p.date.slice(5).replace('-', '/') : ''}</span></div>`).join('')}</div>
    <div class="pf-legend"><span><i class="sw in"></i>获得 ${pfNum(sumIn)}</span><span><i class="sw out"></i>消耗 ${pfNum(sumOut)}</span>
      <span class="muted">按本地记账流水，不是平台逐笔流水</span></div>`;
}

function creditsExpiryCalendar(exp) {
  const byDay = new Map();
  for (const x of exp) {
    const offset = Math.max(0, x.days_left);          // 已过期待标记的并入今天
    if (offset > 59) continue;
    const hit = byDay.get(offset) || { points: 0, who: [] };
    hit.points += x.points;
    hit.who.push(`${x.alias}（${pfNum(x.points)}）`);
    byDay.set(offset, hit);
  }
  if (!byDay.size) return emptyBlock('未来 60 天没有会过期的积分', 'clock');
  const max = Math.max(...[...byDay.values()].map(v => v.points));
  const now = new Date();
  const cells = Array.from({ length: 60 }, (_, offset) => {
    const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() + offset), hit = byDay.get(offset);
    const iso = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
    const tone = hit ? (offset <= 7 ? 'red' : offset <= 30 ? 'orange' : 'later') : '', depth = hit ? Math.max(1, Math.ceil(hit.points / max * 3)) : 0;
    return `<span class="ecal-day${tone ? ` ${tone} d${depth}` : ''}${offset === 0 ? ' today' : ''}${d.getDate() === 1 ? ' month' : ''}"
      title="${iso}：${hit ? `${pfNum(hit.points)} 积分过期 · ${esc(hit.who.slice(0, 3).join('、'))}${hit.who.length > 3 ? ' 等' : ''}` : '没有过期'}">${d.getDate()}</span>`;
  }).join('');
  return `<div class="ecal">${cells}</div>
    <div class="pf-legend"><span>从今天起 60 天，格子里是几号</span>
      <span><i class="sw" style="background:var(--danger)"></i>7 天内</span><span><i class="sw" style="background:var(--warn)"></i>8–30 天</span>
      <span><i class="sw" style="background:var(--accent-soft);box-shadow:inset 0 0 0 1px var(--accent)"></i>31–60 天</span>
      <span class="muted">悬停看当天有哪些账号的积分过期</span></div>`;
}

// 「24 小时内即将到期」：把最紧急的积分单独置顶展示。
// 平台只返回到期日（YYYY-MM-DD，没有时分秒），倒计时按到期日当天 23:59:59 结束估算，界面上如实说明，不编造具体时刻。
function crFmtLeft(sec) {
  const s = Math.max(0, Math.floor(sec));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  if (h > 0) return `${h} 小时 ${m} 分 ${r} 秒`;
  if (m > 0) return `${m} 分 ${r} 秒`;
  return `${r} 秒`;
}
function creditsUrgent(exp) {
  const now = Date.now();
  return (exp || []).map(x => {
    const end = new Date(x.expire_at + 'T23:59:59').getTime();
    return { ...x, _end: end, seconds_left: Math.floor((end - now) / 1000) };
  }).filter(x => x.seconds_left > 0 && x.seconds_left <= 86400)
    .sort((a, b) => a.seconds_left - b.seconds_left || b.points - a.points);
}
function creditsUrgentCard(exp) {
  const urgent = creditsUrgent(exp);
  const total = urgent.reduce((s, x) => s + Number(x.points || 0), 0);
  const rows = urgent.map(x => `<div class="ue-row">
      <span class="ue-dot"></span>
      <div class="ue-main">
        <div class="ue-title"><b data-i18n-skip>${esc(x.alias)}</b>${tag('accent', x.platform)}${x.estimated ? `<span class="chip orange" title="平台没报过期日，按该平台公开的积分时效规则估算">估算</span>` : ''}</div>
        <div class="ue-meta">到期日 <b>${esc(x.expire_at)}</b>${x.days_left === 0 ? '（今天）' : x.days_left === 1 ? '（明天）' : ''} · 倒计时约 <b data-ue-end="${x._end}">${esc(crFmtLeft(x.seconds_left))}</b></div>
      </div>
      <div class="ue-pts"><b>${pfNum(x.points)}</b><small>积分</small></div>
    </div>`).join('');
  let body;
  if (urgent.length) {
    body = `<div class="ue-list">${rows}</div>`;
  } else {
    const next = (exp || []).map(x => ({ ...x, _end: new Date(x.expire_at + 'T23:59:59').getTime() }))
      .filter(x => x._end > Date.now()).sort((a, b) => a._end - b._end)[0];
    body = `<div class="ue-empty">未来 24 小时内没有即将过期的积分${next ? `；下一笔是 <b data-i18n-skip>${esc(next.alias)}</b>（${esc(next.platform)}）的 <b>${pfNum(next.points)}</b> 积分，${esc(next.expire_at)} 到期（${next.days_left} 天后）` : ''}</div>`;
  }
  const hint = urgent.length
    ? `${urgent.length} 笔 · 合计 ${pfNum(total)} 积分 · 平台只返回到期日（无时分秒），倒计时按到期日当天结束估算`
    : '平台只返回到期日（无时分秒），倒计时按到期日当天结束估算';
  return `<div class="card ue-card">
    <div class="card-h"><span class="card-title">24 小时内即将到期</span>
      <span class="card-hint">${hint}</span></div>
    <div class="card-b">${body}</div>
  </div>`;
}
function crTickCountdowns() {
  document.querySelectorAll('[data-ue-end]').forEach(el => {
    const left = Math.floor((Number(el.dataset.ueEnd) - Date.now()) / 1000);
    el.textContent = left > 0 ? crFmtLeft(left) : '即将到期';
  });
}
setInterval(crTickCountdowns, 1000);

async function pageCredits() {
  const [ledgerAll, expAll, acctsAll, pf, daily] = await Promise.all([API.ledger(), API.expiries(), API.accounts(),
    API.creditPlatforms(30), API.creditTrend(null, 30)]);
  // 只要真实账号：演示账号（mock 凭据）及它们的本地记录不进入积分中心
  const accts = (acctsAll || []).filter(a => !a.demo);
  const demoIds = new Set((acctsAll || []).filter(a => a.demo).map(a => a.id));
  const ledger = (ledgerAll || []).filter(x => !demoIds.has(x.account_id));
  const exp = (expAll || []).filter(x => !demoIds.has(x.account_id));
  const cached = _creditsDetailCache;
  const fresh = cached.map && cached.days === _creditsDays && Date.now() - cached.at < CREDITS_CACHE_MS
    && accts.every(a => cached.map.has(a.id)) && cached.map.size === accts.length;
  let details;
  if (fresh) {
    details = accts.map(a => ({ a, r: cached.map.get(a.id) }));
  } else {
    details = await Promise.all(accts.map(async a => {
      try { return { a, r: await API.accountPoints(a.id, _creditsDays) }; }
      catch (err) { return { a, r: { ok: false, supported: true, error: err.message } }; }
    }));
    _creditsDetailCache = { days: _creditsDays, at: Date.now(), map: new Map(details.map(x => [x.a.id, x.r])) };
  }
  // 平台通道（按账号的平台分组）
  const channels = [];
  const seenCh = new Set();
  for (const a of accts) {
    if (seenCh.has(a.platform)) continue;
    seenCh.add(a.platform);
    channels.push({ key: a.platform, name: a.platform_name || a.platform, count: accts.filter(x => x.platform === a.platform).length });
  }
  channels.sort((x, y) => String(x.name).localeCompare(String(y.name), 'zh-CN'));
  if (_creditsChannel !== 'all' && !channels.some(c => c.key === _creditsChannel)) _creditsChannel = 'all';
  const q = (_creditsQuery || '').trim().toLowerCase();
  const filtered = details.filter(x => {
    if (_creditsChannel !== 'all' && x.a.platform !== _creditsChannel) return false;
    if (!q) return true;
    return [x.a.alias, x.a.username, x.a.platform_name, x.a.platform, '#' + x.a.id, crChannelLabel(x.a)]
      .some(v => String(v || '').toLowerCase().includes(q));
  });
  if (_creditsSel === null || !filtered.some(x => x.a.id === _creditsSel)) {
    const preferred = filtered.find(x => x.r && x.r.ok && x.r.supported) || filtered[0];
    _creditsSel = preferred ? preferred.a.id : null;
  }
  const selected = details.find(x => x.a.id === _creditsSel) || null;
  const acctMap = new Map(accts.map(a => [a.id, a]));

  const tabs = [{ key: 'all', name: '全部通道', count: details.length }, ...channels].map(ch =>
    `<button type="button" class="pts-tab${_creditsChannel === ch.key ? ' active' : ''}" data-act="credits-channel-tab"
      data-arg="${esc(ch.key)}">${esc(ch.name)}<span>${ch.count}</span></button>`).join('');

  const sum = days => exp.filter(x => x.days_left <= days).reduce((s, x) => s + x.points, 0);
  const notified = exp.filter(x => Object.keys(x.notified_flags || {}).length).length;
  const REASON = { signin: ['accent', '签到'], lottery: ['orange', '抽奖'], task: ['accent', '任务'], expire: ['red', '过期'], adjust: ['gray', '调整'] };
  const noteText = x => !x.note ? '—'
    : x.reason === 'signin' ? `签到奖励 · ${x.note}`
    : x.reason === 'lottery' ? x.note.replace('->', ' · ')
    : x.note;
  const ledgerRows = (_creditsLedgerAll ? ledger : ledger.filter(x => x.account_id === _creditsSel)).map(x => {
    const [cls, name] = REASON[x.reason] || ['gray', x.reason];
    const a = acctMap.get(x.account_id);
    const acct = a ? `<div class="cell-person">${avatar(a.alias, a.platform)}<div><b data-i18n-skip>${esc(a.alias)}</b>
        <small>${esc(a.platform_name || a.platform)} · #${a.id}</small></div></div>`
      : `<span class="muted">账号 #${x.account_id ?? '—'}</span>`;
    return `<tr>
      <td class="num muted">${fmtDT(x.ts)}</td>
      <td>${acct}</td>
      <td>${esc(noteText(x))}</td>
      <td>${tag(cls, name)}</td>
      <td class="${x.change >= 0 ? 'pos' : 'neg'}">${x.change >= 0 ? '+' : ''}${x.change}</td>
      <td class="num">${x.balance_after}</td>
    </tr>`;
  }).join('');

  const tone = lv => (lv === 'red' ? 'var(--danger)' : lv === 'orange' ? 'var(--warn)' : 'var(--text)');
  const erows = exp.map(x => `<tr>
      <td><div class="cell-person">${avatar(x.alias, x.platform)}<div><b data-i18n-skip>${esc(x.alias)}</b><small>${esc(x.platform)}</small></div></div></td>
      <td class="num" style="font-weight:600;color:${tone(x.level)}">${x.points}</td>
      <td class="num muted">${x.expire_at}${x.estimated ? `<span class="chip" style="margin-left:6px" title="平台没报过期日，按该平台公开的积分时效规则估算">估算</span>` : ''}</td>
      <td>${tag(x.level, x.days_left + ' 天')}</td>
      <td class="muted">${Object.keys(x.notified_flags || {}).length ? `<span class="chip">${Icon('bell', 12)}已提醒</span>` : '未提醒'}</td>
    </tr>`).join('');
  const estimated = exp.filter(x => x.estimated).length;
  const selName = selected ? `账号 #${selected.a.id} ${selected.a.alias}` : '全部账号';
  const scopeCtl = selected ? `
    <button class="chip chip-btn${!_creditsLedgerAll ? ' active' : ''}" type="button" data-act="credits-ledger-scope" data-arg="one">仅 ${esc(selected.a.alias)}</button>
    <button class="chip chip-btn${_creditsLedgerAll ? ' active' : ''}" type="button" data-act="credits-ledger-scope" data-arg="all">全部账号</button>` : '';
  const urgentCount = creditsUrgent(exp).length;

  return `
    <div class="stats three">
      ${statCard('30 天内将过期', 'coins', 'warn', sum(30), `${exp.length} 笔${urgentCount ? ` · 24 小时内 ${urgentCount} 笔` : ''}`, false)}
      ${statCard('7 天内将过期', 'clock', 'warn', sum(7), `${exp.filter(x => x.days_left <= 7).length} 笔`, sum(7) > 0)}
      ${statCard('已发送提醒', 'bell', 'accent', notified, '同一笔积分只提醒一次', false)}
      ${creditsUrgentCard(exp)}
    </div>
    <div class="card">
      <div class="card-h"><span class="card-title">分平台概览</span>
        <span class="card-hint">点卡片只看该平台的账号 · ${pf.total.accounts} 个真实账号，已知余额合计 ${pfNum(pf.total.balance)}${pf.total.unknown ? `（${pf.total.unknown} 个账号余额未知）` : ''}</span></div>
      <div class="card-b">${creditsPlatformCards(pf)}</div>
    </div>
    <div class="cr-two">
      <div class="card"><div class="card-h"><span class="card-title">近 ${daily.days} 天每日积分进出</span>
        <span class="card-hint">本地记账流水的获得与消耗</span></div>
        <div class="card-b">${creditsDailyBars(daily)}</div></div>
      <div class="card"><div class="card-h"><span class="card-title">到期日历 · 未来 60 天</span>
        <span class="card-hint">颜色越深将过期的积分越多 · 红 ≤ 7 天，橙 ≤ 30 天</span></div>
        <div class="card-b">${creditsExpiryCalendar(exp)}</div></div>
    </div>
    <div class="card">
      <div class="card-h"><span class="card-title">平台通道</span>
        <span class="card-hint">切换通道筛选账号 · 当前 ${accts.length} 个真实账号（演示数据不显示）</span></div>
      <div class="card-b" style="padding-top:10px"><div class="pts-channel-tabs">${tabs}</div></div>
    </div>
    <div class="pts-workspace">
      <div class="card pts-side">
        <div class="card-h" style="padding:12px 14px"><span class="card-title">账号列表</span>
          <span class="card-hint">${filtered.length}/${details.length}</span></div>
        <div class="card-b pts-side-body">
          <input id="credits-search" class="pts-search" type="search" placeholder="搜索账号名称 / 平台 / #ID…"
            value="${esc(_creditsQuery)}" aria-label="搜索账号">
          <div class="pts-account-list">${filtered.map(x => creditsAccountRow(x, _creditsSel)).join('') || emptyBlock('没有匹配的账号', 'user')}</div>
        </div>
      </div>
      ${selected ? creditsSelectedCard(selected) : `<div class="card"><div class="card-b">${emptyBlock('还没有真实账号：先在「账号详情」页添加或从本机客户端导入', 'user')}</div></div>`}
    </div>
    <div class="card">
      <div class="card-h"><span class="card-title">本地记账流水 · ${esc(selName)}</span>
        <span class="card-hint">签到 / 抽奖 / 余额校准的本地记录（不是平台逐笔流水）</span>
        <span class="card-h-actions" style="display:flex;gap:6px;flex-wrap:wrap">${scopeCtl}
          <button class="btn sm" data-act="export-ledger-csv">${Icon('send', 13)}导出 CSV</button></span></div>
      <div class="card-b" style="padding-top:8px"><div class="table-wrap"><table>
        <thead><tr><th>时间</th><th>账号</th><th>说明</th><th>类型</th><th>变动</th><th>余额</th></tr></thead>
        <tbody>${ledgerRows || emptyRow(6, '暂无流水')}</tbody>
      </table></div></div>
    </div>
    <div class="card">
      <div class="card-h"><span class="card-title">过期清单（全部账号）</span><span class="card-hint">红色 ≤ 7 天 · 橙色 ≤ 30 天${estimated ? ` · ${estimated} 笔为规则估算` : ''}</span>
        <span class="card-h-actions"><button class="btn sm ghost" data-act="export-checkins-csv">${Icon('send', 13)}导出签到记录 CSV</button></span></div>
      <div class="card-b" style="padding-top:8px"><div class="table-wrap"><table>
        <thead><tr><th>账号</th><th>积分</th><th>过期日</th><th>剩余</th><th>通知</th></tr></thead>
        <tbody>${erows || emptyRow(5, '暂无过期积分')}</tbody>
      </table></div></div>
    </div>`;
}

async function creditsSetChannel(btn) {
  const id = +btn.dataset.id;
  const channel = btn.dataset.channel || '';
  try {
    const r = await withLoading(btn, () => API.updateAccount(id, { channel }));
    toast(`账号「${r.alias}」签到通道已设为「${(r.channel_info && r.channel_info.label) || '自动'}」`);
    _creditsDetailCache = { days: null, at: 0, map: null };
    await render('credits');
  } catch (err) { toast(err.message, 'err'); }
}

function creditsRename(btn) {
  const id = +btn.dataset.id;
  const cur = btn.dataset.alias || '';
  openModal('修改账号名称', `
    <label class="field">账号名称（用于区分多个账号，最长 40 字）
      <input id="cr-alias" maxlength="40" value="${esc(cur)}" placeholder="例如：主号、工作号"></label>
    <div class="form-foot"><button class="btn" data-act="close-modal">取消</button>
      <button class="btn primary" data-act="credits-rename-save" data-id="${id}">${Icon('check', 14)}保存</button></div>`);
  setTimeout(() => { const el = document.getElementById('cr-alias'); if (el) { el.focus(); el.select(); } }, 20);
}

async function creditsSaveAlias(btn) {
  const id = +btn.dataset.id;
  const alias = (document.getElementById('cr-alias')?.value || '').trim();
  if (!alias) return toast('账号名称不能为空', 'err');
  try {
    await withLoading(btn, () => API.updateAccount(id, { alias }));
    toast('账号名称已修改');
    closeModal();
    await render('credits');
  } catch (err) { toast(err.message, 'err'); }
}
