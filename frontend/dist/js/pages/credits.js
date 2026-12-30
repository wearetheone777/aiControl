// 积分中心：参考多账号工作台（TraeWorkAssistant / CreditDaddy / NextAgentX 的「平台通道 + 账号列表 + 账号详情」）
// 左侧按平台通道筛选并列出全部真实账号（展示账号名称），右侧是选中账号的平台真实积分与本地记录。
let _creditsDays = 30;
let _creditsSel = null;           // 选中的账号 id
let _creditsChannel = 'all';      // 平台通道筛选：all / platform key
let _creditsQuery = '';           // 账号搜索
let _creditsLedgerAll = false;    // 本地流水：false 只看当前账号，true 看全部账号
let _creditsTrendDays = 30;       // 余额趋势窗口：7 / 14 / 30 天
let _creditsFlowDays = 'today';   // 积分进出窗口：today 一天以内按小时 / 7·14·30 按天
let _creditsTrendScope = 'all';   // 余额趋势范围：all 全站 / one 当前选中账号
let _trendsMetric = 'balance';    // 30 天趋势指标：balance 余额 / checkin_rate 签到成功率 / expiry 到期积分
let _trendsDays = 30;             // 30 天趋势窗口：7 / 14 / 30 天
let _trendsGroup = '';            // 30 天趋势分组：'' 合计 / account 逐账号 / platform 逐平台
let _trendsCache = { key: '', at: 0, data: null };   // 同参数 60 秒内复用（切指标 / 窗口 / 分组才重取）
let _creditsEcalDay = null;       // 到期日历展开的日期（距今天数，0 = 今天）
let _creditsLedgerType = 'all';   // 本地流水类型筛选
let _creditsLedgerTime = 'all';   // 本地流水时间筛选：all / 7 / 30 / 90
let _creditsLedgerQ = '';         // 本地流水关键字
let _creditsLedgerLimit = 50;     // 本地流水显示条数（「显示更多」每次 +50）
let _creditsDetailCache = { days: null, at: 0, map: null };   // 切换账号不重复打平台接口（点「刷新」清空）
let _creditsOverviewCache = { at: 0, data: null };            // 5 个总览接口的短时缓存（筛选账号 / 切天数不重复请求）
let _creditsTrendCache = {};                                   // 余额趋势按 范围|账号|天数 缓存
let _creditsDetailJob = null;                                  // 正在进行的平台实时积分读取（同一批账号不重复发）
let _creditsAutoSel = null;                                    // 加载中自动选中的账号：实时数据读完后重新按「优先读取成功」挑
const CREDITS_CACHE_MS = 15000;
const CREDITS_OVERVIEW_MS = 20000;
const CREDITS_TREND_MS = 60000;
const CREDITS_LEDGER_PAGE = 50;
// 类型标签对齐后端权威映射：notifier._LEDGER_LABEL + 动作名（runner._save 以动作名为 reason）
const CREDITS_REASON = { signin: ['accent', '签到'], growth: ['ok', '成长中心'], claim: ['accent', '任务奖励'],
  lottery: ['orange', '抽奖'], task: ['accent', '任务'], expire: ['red', '过期'], adjust: ['gray', '余额校准'] };
const RP_PACKAGE_TYPE = { grant_point: '发放积分', event_bonus: '活动奖励', subscription: '订阅',
  user_quota: '套餐额度', addon_quota: '加量包' };   // user_quota / addon_quota：Qoder 的套餐额度与加量包
const RP_SOURCE = { login_bonus: '每日签到', daily_login_grant: '每日登录赠送',
  growth_plan_2026_bonus: '成长计划奖励' };
const RP_CHANGE_TYPE = { reward: '奖励', free_grant: '免费发放' };
const CR_CHANNEL = { http: 'HTTP 接口', rpc: '客户端代发', cdp: '客户端接管', gui: '界面点击', browser: '浏览器' };

function creditsClearCaches() {
  _crAuditCache = { at: 0, key: '', data: null };          // 账目自检清单跟着一起失效
  _creditsDetailCache = { days: null, at: 0, map: null };
  _creditsOverviewCache = { at: 0, data: null };
  _creditsTrendCache = {};
  _trendsCache = { key: '', at: 0, data: null };
  _creditsDetailJob = null;
  _creditsAutoSel = null;
}
function creditsRefresh() {
  creditsClearCaches();
  return render('credits');
}
// 平台实时积分读取慢（单账号最慢 10~20 秒）：先渲染页面，读完写缓存并刷新一次
function creditsRunDetails(accts, days) {
  if (_creditsDetailJob && _creditsDetailJob.days === days) return _creditsDetailJob.promise;
  const job = { days, promise: null };
  job.promise = Promise.all(accts.map(async a => {
    try { return { a, r: await API.accountPoints(a.id, days) }; }
    catch (err) { return { a, r: { ok: false, supported: true, error: err.message } }; }
  })).then(details => {
    if (_creditsDetailJob !== job) return details;          // 已被新的请求（换天数 / 点刷新）取代
    _creditsDetailJob = null;
    _creditsDetailCache = { days, at: Date.now(), map: new Map(details.map(x => [x.a.id, x.r])) };
    if (_creditsSel === _creditsAutoSel) _creditsSel = null;   // 自动选中的不算数，读完重新挑首选账号
    _creditsAutoSel = null;
    if (current === 'credits' && _creditsDays === days) render('credits');
    return details;
  }, () => {
    if (_creditsDetailJob === job) _creditsDetailJob = null;
    return [];
  });
  _creditsDetailJob = job;
  return job.promise;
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
  const legs = Array.isArray(r.credit_legs) ? r.credit_legs : [];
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
  const legsSection = legs.length ? `
    <div class="section-h" style="margin-top:14px"><span>积分来源分组</span><span class="card-hint">今日 / 长期 / 赠送包</span></div>
    <div class="table-wrap"><table>
      <thead><tr><th>来源</th><th>剩余</th><th>总额</th><th>已用</th></tr></thead>
      <tbody>${legs.map(g => `<tr>
        <td>${esc(g.name || '—')}</td>
        <td class="num"><b>${rpFmt(g.left)}</b></td>
        <td class="num muted">${rpFmt(g.total)}</td>
        <td class="num muted">${rpFmt(g.used)}</td>
      </tr>`).join('')}</tbody>
    </table></div>` : '';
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
    ${r.expiry_note ? `<p class="hint">${Icon('alert', 14)} ${esc(r.expiry_note)}</p>` : ''}
    ${legsSection}
    ${pkgsSection}
    ${recordsSection}
    <p class="hint">数据直接来自平台接口${hasRecords ? '（quota_overview / records/usage / records/charge）' : '（余额接口）'}，只读查询、不消耗积分；抓取于 ${esc(r.fetched_at || '—')}。</p>`;
}

function creditsAccountRow(x, selectedId) {
  const { a, r } = x;
  const real = r && r.supported && r.ok;
  const pts = real ? rpFmt(r.balance.points_exact ?? r.balance.points) : (a.points_after ?? 0);
  const source = real ? '平台实时' : (x.pending && !r ? '读取中…'
    : (a.balance_source === 'snapshot' ? '本地快照' : (a.balance_source === 'ledger' ? '本地记账' : '暂无记录')));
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
  const pending = !!x.pending && !r;            // 平台实时积分还在读：先给占位，读完自动刷新
  const sourceTag = pending ? tag('gray', '读取中…')
    : !r || !r.supported ? tag('gray', '仅本地记录')
    : detailOk ? tag('ok', '平台真实数据') : tag('orange', '平台读取失败');
  const daysCtl = [7, 30, 90].map(d => `<button class="chip chip-btn${d === _creditsDays ? ' active' : ''}" type="button"
      data-act="credits-days" data-arg="${d}">${d} 天</button>`).join('');
  const realHtml = pending
    ? `<p class="hint">${Icon('refresh', 14)} 正在读取平台实时积分，读完会自动刷新。</p>`
    : !r || !r.supported
      ? `<p class="hint">${Icon('coins', 14)} ${esc((r && r.message) || '这个平台暂未提供平台真实积分明细，下面显示本地记录。')}</p>`
      : realPointsBody(a, r);
  const latest = (a.success_list || [])[0];
  return `<div class="card pts-detail">
    <div class="card-h cr-h" style="align-items:flex-start;flex-wrap:wrap;gap:8px">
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
        <span class="card-hint">${detailOk ? '来自平台接口 · 实时' : (pending ? '读取中…' : (!r || !r.supported ? '该平台暂未提供平台明细接口' : '平台读取失败'))}</span></div>
      ${realHtml}
      <div class="section-h" style="margin-top:14px"><span>本地记录概览</span>
        <span class="card-hint">来自本机签到与流水（账号 #${a.id}，不是平台实时值）</span></div>
      <div class="backup-nums">
        <span>本地已知余额<b>${a.points_after ?? 0}</b><small>${a.balance_source === 'snapshot' ? '平台快照' : a.balance_source === 'ledger' ? '本地流水推算' : '暂无记录'}</small></span>
        <span>今日签到<b>${esc(crTodayLabel(a))}${a.today_gained ? ' · +' + a.today_gained : ''}</b><small>${(a.success_list || []).length} 成功 / ${(a.fail_list || []).length} 失败</small></span>
        <span>${streakLabel(a.streak_source, '连续签到')}<b>${a.streak_days ?? 0} 天</b><small>${a.streak_source === 'platform_checkin' ? '平台累计打卡天数' : (a.streak_source === 'local' || a.streak_source === 'local_daily_points') ? '本机按签到记录数' : '平台上报'}</small></span>
        <span>累计签到<b>${a.total_days ?? 0} 天</b><small>账号 #${a.id}</small></span>
      </div>
    </div>
  </div>`;
}

// ---------------------------------------------------------------- F30 分平台概览 / 每日进出 / 到期日历
const pfNum = n => fmtGroup(n, unknownText());
function crPctText(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return '—';
  return n >= 10 ? String(Math.round(n)) : String(Math.round(n * 10) / 10);
}
function crSigned(n) { const v = Number(n) || 0; return `${v >= 0 ? '+' : '-'}${pfNum(Math.abs(v))}`; }
function crIsoDay(d) { return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; }
function crDayOffset(off) { const n = new Date(); return new Date(n.getFullYear(), n.getMonth(), n.getDate() + off); }

// 总览 4 接口短时缓存：切换筛选 / 搜索不重复打接口；「刷新」按钮清空
async function creditsOverview() {
  const hit = _creditsOverviewCache;
  if (hit.data && Date.now() - hit.at < CREDITS_OVERVIEW_MS) return hit.data;
  const [ledgerAll, expAll, acctsAll, pf] = await Promise.all([API.ledger(), API.expiries(), API.accounts(), API.creditPlatforms(30)]);
  const data = { ledgerAll, expAll, acctsAll, pf };
  _creditsOverviewCache = { at: Date.now(), data };
  return data;
}
// 余额趋势：范围 all 传 null（全站合计），one 传当前选中账号；按 范围|账号|天数 缓存 60 秒
async function creditsTrendData(scope, accountId, days) {
  const key = `${scope}|${accountId || ''}|${days}`;
  const hit = _creditsTrendCache[key];
  if (hit && Date.now() - hit.at < CREDITS_TREND_MS) return hit.data;
  const data = await API.creditTrend(scope === 'one' ? accountId : null, days);
  _creditsTrendCache[key] = { at: Date.now(), data };
  return data;
}

// 30 天趋势（余额 / 签到成功率 / 到期积分）：只读接口，未知日由后端给 value=null + known=false，
// 前端按 known 断开折线（不画成 0）。同一组参数 60 秒内复用，切指标 / 窗口 / 分组才重新取。
async function trendsLoad(metric, days, group) {
  const key = `${metric}|${days}|${group || ''}`;
  if (_trendsCache.key === key && _trendsCache.data && Date.now() - _trendsCache.at < CREDITS_TREND_MS) {
    return _trendsCache.data;
  }
  const data = await API.trends({ metric, days, group_by: group || '' });
  _trendsCache = { key, at: Date.now(), data };
  return data;
}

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

// F133 一天以内：按小时画的签到积分柱（上方该小时获得、下方消耗；悬停标题写清签到得分与笔数）。
// 24 个桶永远齐（后端补 0），所以没有流水的日子也照样画出坐标轴与 0。
function creditsHourlyBars(hr) {
  const buckets = hr && Array.isArray(hr.hours) ? hr.hours : [];
  if (buckets.length !== 24) return emptyBlock('按小时数据读取失败，稍后重试', 'alert') + retryBlock();
  const tw = hr.total || {};
  const maxIn = Math.max(1, ...buckets.map(b => Number(b.gained) || 0));
  const maxOut = Math.max(1, ...buckets.map(b => Number(b.spent) || 0));
  const bars = buckets.map(b => {
    const tip = `${b.label}：签到 +${pfNum(b.signin_gained)}（${pfNum(b.signin_count)} 笔）· 获得 +${pfNum(b.gained)} · 消耗 -${pfNum(b.spent)} · 流水 ${pfNum(b.count)} 笔`;
    return `<div class="dbar" title="${esc(tip)}">
      <i style="height:${Math.round((Number(b.gained) || 0) / maxIn * 100)}%"></i><em style="height:${Math.round((Number(b.spent) || 0) / maxOut * 100)}%"></em>
      <span>${Number(b.hour) % 3 === 0 ? String(b.hour).padStart(2, '0') : ''}</span></div>`;
  }).join('');
  return `<div class="dbars hbars">${bars}</div>
    <div class="pf-legend"><span><i class="sw in"></i>获得 ${pfNum(tw.gained || 0)}</span><span><i class="sw out"></i>消耗 ${pfNum(tw.spent || 0)}</span>
      <span>其中签到 ${pfNum(tw.signin_count || 0)} 笔 · +${pfNum(tw.signin_gained || 0)}</span>
      <span class="muted">按小时分桶（每小时一桶）</span></div>
    <p class="hint"><b data-i18n-skip>${esc(hr.date)}</b> <span>按本地记账流水的小时位分桶：签到得分只取 reason 为 signin / checkin 的正向流水；没有流水的时段补 0；7 / 14 / 30 天仍是按天。</span></p>`;
}

// 每天两根柱：上半是获得的，下半是消耗的，各自按自己的最大值缩放（两边量级差得多时才都看得见）
function creditsDailyBars(tr) {
  const pts = (tr && tr.points) || [];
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

// ---- 第一批改版：Hero / 快过期专区 / 余额构成 / 流水筛选 ----
function crExpStats(exp) {
  const up = exp.filter(x => Number(x.days_left) >= 0);
  const expired = exp.filter(x => Number(x.days_left) < 0);
  const sum = arr => arr.reduce((s, x) => s + Number(x.points || 0), 0);
  const in30 = up.filter(x => x.days_left <= 30), in7 = up.filter(x => x.days_left <= 7);
  return { up, expired, in30, in7, s30: sum(in30), c30: in30.length, s7: sum(in7), c7: in7.length,
    notified: exp.filter(x => Object.keys(x.notified_flags || {}).length).length };
}
// 到期未知：平台积分包里 expire_at 为空且还有剩余的（来自已拉取的账号详情，不新增请求）
function crUnknownExpiry(details) {
  let pkgs = 0, points = 0;
  for (const x of details) {
    const r = x.r;
    if (!r || !r.supported || !r.ok) continue;
    for (const p of (r.packages || [])) {
      const left = Number(p.left || 0);
      if (left > 0 && !p.expire_at) { pkgs += 1; points += left; }
    }
  }
  return { pkgs, points };
}
// 本地流水 CSV 导出参数：与页面当前筛选一致（仅当前账号时带 account_id，选了时间窗时带 days）。
// 后端 /api/credits/ledger.csv 已支持这两个参数（days 校验 0..3650），不传就是全部账号全部时间。
function creditsLedgerCsvParams() {
  const out = {};
  if (!_creditsLedgerAll && _creditsSel) out.account_id = _creditsSel;
  if (_creditsLedgerTime !== 'all') {
    const days = Number(_creditsLedgerTime);
    if (Number.isInteger(days) && days >= 0 && days <= 3650) out.days = days;
  }
  return out;
}

// 导出按钮的提示：写清这次导出的范围与时间窗，并说明导出的是全量流水表（不受页面最近 500 条限制）
function creditsLedgerCsvHint() {
  const p = creditsLedgerCsvParams();
  const scope = p.account_id ? `账号 #${p.account_id}` : '全部账号';
  const time = p.days ? `近 ${p.days} 天` : '全部时间';
  return `导出 CSV：${scope} · ${time}（变动后余额(本地流水累计)列与流水表一致；导出当前筛选的全部记录，不受页面最近 500 条限制）`;
}

function crNoteText(x) {
  if (!x.note) return '—';
  if (x.reason === 'signin') return `签到奖励 · ${x.note}`;
  if (x.reason === 'lottery') return x.note.replace('->', ' · ');
  return x.note;
}
function crHeroCard(label, ico, tone, value, sub, extra = '') {
  return `<div class="card stat cr-hero-card">
    <div class="stat-top"><span class="stat-label">${label}</span><span class="stat-ico ${tone}">${Icon(ico, 16)}</span></div>
    <div class="stat-value">${value}</div>
    <div class="stat-sub">${sub}</div>
    ${extra ? `<div class="cr-hero-extra">${extra}</div>` : ''}
  </div>`;
}

// 快过期排行（按平台）：横向进度条，点击筛该平台账号
function crExpRanking(exp, pf, acctMap) {
  const up = exp.filter(x => Number(x.days_left) >= 0 && Number(x.days_left) <= 30);
  if (!up.length) return emptyBlock('30 天内没有即将过期的积分', 'clock');
  const map = new Map();
  for (const x of up) {
    // /api/credits/expiries 里的 platform 是显示名（如 Trae CN），筛选要用的平台 key 从账号表取
    const key = (acctMap && acctMap.get(x.account_id) && acctMap.get(x.account_id).platform) || x.platform || 'unknown';
    const hit = map.get(key) || { key, name: x.platform || x.platform_name || key, points: 0, count: 0, soonest: x.expire_at };
    hit.points += Number(x.points || 0);
    hit.count += 1;
    if (x.expire_at && (!hit.soonest || x.expire_at < hit.soonest)) hit.soonest = x.expire_at;
    map.set(key, hit);
  }
  const pfMap = new Map((pf.platforms || []).map(p => [p.key, p]));
  const rows = [...map.values()].sort((a, b) => b.points - a.points);
  const max = Math.max(...rows.map(r => r.points), 1);
  return `<div class="cr-rank">${rows.map(r => {
    const bal = Number((pfMap.get(r.key) || {}).balance || 0);
    const share = bal > 0 ? `${crPctText(r.points / bal * 100)}%` : '—';
    const w = Math.max(4, Math.round(r.points / max * 100));
    const active = _creditsChannel === r.key;
    return `<button type="button" class="cr-rank-row${active ? ' active' : ''}" data-act="credits-channel-tab"
        data-arg="${esc(r.key)}" aria-pressed="${active}" title="只看 ${esc(r.name)} 的账号">
      <span class="cr-rank-head"><b>${esc(r.name)}</b><small>${r.count} 笔 · 最近 ${esc(r.soonest || '—')}</small></span>
      <span class="cr-rank-bar"><i style="width:${w}%"></i></span>
      <span class="cr-rank-val"><b>${pfNum(r.points)}</b><small>占平台余额 ${share}</small></span>
    </button>`;
  }).join('')}</div>`;
}

// 每笔过期条目的剩余时间进度条（按 60 天窗口示意）
function crExpiringList(exp) {
  const items = exp.filter(x => Number(x.days_left) >= 0 && Number(x.days_left) <= 60)
    .sort((a, b) => a.days_left - b.days_left || b.points - a.points);
  if (!items.length) return emptyBlock('未来 60 天没有会过期的积分', 'clock');
  const rows = items.map(x => {
    const left = Math.max(0, Math.min(60, Number(x.days_left)));
    const w = Math.max(3, Math.round(left / 60 * 100));
    const tone = x.days_left <= 3 ? 'var(--danger)' : x.days_left <= 7 ? 'var(--warn)' : x.days_left <= 14 ? '#c9a227' : 'var(--accent)';
    const flags = Object.keys(x.notified_flags || {}).length;
    return `<div class="cr-exp-row">
      <div class="cr-exp-main">
        <div class="cr-exp-title"><b data-i18n-skip>${esc(x.alias)}</b>
          <span class="muted">${esc(x.platform_name || x.platform)}</span>
          ${x.label ? `<span class="chip" data-i18n-skip>${esc(x.label)}</span>` : ''}
          ${x.precise ? '<span class="chip" title="平台逐笔上报，带时分秒">精确时刻</span>' : ''}
          ${x.estimated ? tag('orange', '规则估算') : tag('accent', '平台上报')}
          ${flags ? `<span class="chip">${Icon('bell', 12)}已提醒</span>` : ''}</div>
        <div class="cr-prog" title="剩余 ${x.days_left} 天（按 60 天窗口示意）"><i style="width:${w}%;background:${tone}"></i></div>
        <div class="cr-exp-meta"><span>到期 ${esc(x.expire_at)}</span><span>剩余 ${x.days_left} 天</span><span class="muted">按 60 天窗口示意</span></div>
      </div>
      <div class="cr-exp-pts"><b>${pfNum(x.points)}</b><small>积分</small></div>
    </div>`;
  }).join('');
  return `<div class="cr-exp-list">${rows}</div>
    <p class="hint">按 60 天窗口示意剩余时间：条越长表示离到期越远，不是平台承诺的总有效期。</p>`;
}

function crEcalByOff(exp) {
  const byOff = new Map();
  for (const x of exp) {
    const off = Number(x.days_left);
    if (!(off >= 0) || off > 59) continue;      // 已过期的单独提示，不混进「今天」格
    const hit = byOff.get(off) || { points: 0, items: [] };
    hit.points += Number(x.points || 0);
    hit.items.push(x);
    byOff.set(off, hit);
  }
  return byOff;
}

function creditsExpiryCalendar(exp, byOff) {
  if (!byOff.size) return emptyBlock('未来 60 天没有会过期的积分', 'clock');
  const max = Math.max(1, ...[...byOff.values()].map(v => v.points));
  const now = new Date();
  const cells = Array.from({ length: 60 }, (_, offset) => {
    const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() + offset), hit = byOff.get(offset);
    const iso = crIsoDay(d);
    const tone = hit ? (offset <= 7 ? 'red' : offset <= 30 ? 'orange' : 'later') : '';
    const depth = hit ? Math.max(1, Math.ceil(hit.points / max * 3)) : 0;
    const active = _creditsEcalDay === offset;
    const who = hit ? hit.items.slice(0, 3).map(x => `${x.alias}（${pfNum(x.points)}）`).join('、') + (hit.items.length > 3 ? ' 等' : '') : '';
    const tip = `${iso}：${hit ? `${pfNum(hit.points)} 积分过期 · ${who}` : '没有过期'}`;
    return `<button type="button" class="ecal-day${tone ? ` ${tone}` : ''}${depth ? ` d${depth}` : ''}${offset === 0 ? ' today' : ''}${d.getDate() === 1 ? ' month' : ''}${active ? ' active' : ''}"
      data-act="credits-ecal-day" data-arg="${offset}" aria-pressed="${active}" title="${esc(tip)}">${d.getDate()}</button>`;
  }).join('');
  return `<div class="ecal">${cells}</div>
    <div class="pf-legend"><span>从今天起 60 天，格子里是几号</span>
      <span><i class="sw" style="background:var(--danger)"></i>7 天内</span><span><i class="sw" style="background:var(--warn)"></i>8–30 天</span>
      <span><i class="sw" style="background:var(--accent-soft);box-shadow:inset 0 0 0 1px var(--accent)"></i>31–60 天</span>
      <span class="muted">点某一天在下面展开当天到期的积分</span></div>`;
}

function crEcalDetail(byOff) {
  if (_creditsEcalDay === null || _creditsEcalDay === undefined) {
    return `<p class="hint cr-ecal-hint">点日历里任意一天，查看当天到期的积分条目</p>`;
  }
  const off = _creditsEcalDay;
  const iso = crIsoDay(crDayOffset(off));
  const hit = byOff.get(off);
  const head = `<div class="section-h cr-ecal-detail-h"><span>${iso}</span><span class="card-hint">${hit ? `${hit.items.length} 笔` : '没有到期积分'}</span></div>`;
  if (!hit) return `<div class="cr-ecal-detail">${head}<p class="hint">这一天没有到期的积分</p></div>`;
  const rows = hit.items.slice().sort((a, b) => b.points - a.points).map(x => {
    const flags = Object.keys(x.notified_flags || {}).length;
    return `<div class="cr-ecal-row">
      <div class="cell-person">${avatar(x.alias, x.platform)}<div><b data-i18n-skip>${esc(x.alias)}</b><small>${esc(x.platform_name || x.platform)} · 到期 ${esc(x.expire_at)}${x.label ? ` · ${esc(x.label)}` : ''}</small></div></div>
      <div class="cr-ecal-tags">${x.estimated ? tag('orange', '规则估算') : tag('accent', '平台上报')}${flags ? `<span class="chip">${Icon('bell', 12)}已提醒</span>` : '<span class="chip">未提醒</span>'}</div>
      <div class="cr-ecal-pts"><b>${pfNum(x.points)}</b><small>积分</small></div>
    </div>`;
  }).join('');
  return `<div class="cr-ecal-detail">${head}<div class="cr-ecal-rows">${rows}</div></div>`;
}

// 已过期但尚未标记为过期（days_left < 0）：单独提示，不混进今天格子，也不在 24h 倒计时里
function crExpiredBanner(expired) {
  if (!expired || !expired.length) return '';
  const pts = expired.reduce((s, x) => s + Number(x.points || 0), 0);
  const rows = expired.slice().sort((a, b) => a.days_left - b.days_left).map(x => `<div class="cr-expired-row">
      <span data-i18n-skip>${esc(x.alias)}</span>
      <small>${esc(x.platform_name || x.platform)} · ${esc(x.expire_at)}</small>
      <span class="chip orange">已过 ${Math.abs(x.days_left)} 天</span>
      <b>${pfNum(x.points)}</b><small>积分</small>
    </div>`).join('');
  return `<div class="cr-expired-bar" role="note">${Icon('alert', 14)}
    <div class="cr-expired-main">
      <div><b>已过期但尚未标记：</b>${expired.length} 笔 · ${pfNum(pts)} 积分</div>
      <div class="hint">这些积分已过到期日但状态仍未标记为已过期，不在 24 小时倒计时里；下次「过期检查」会把它们标为已过期。</div>
      <div class="cr-expired-rows">${rows}</div>
    </div>
  </div>`;
}

// 过期口径拆分：平台上报 / 规则估算 / 到期未知
function crExpSourceCard(exp, unknown, notified) {
  const rep = exp.filter(x => !x.estimated && Number(x.days_left) >= 0);
  const est = exp.filter(x => x.estimated && Number(x.days_left) >= 0);
  const expiredCount = exp.filter(x => Number(x.days_left) < 0).length;
  const sum = arr => arr.reduce((s, x) => s + Number(x.points || 0), 0);
  return `<div class="card">
    <div class="card-h cr-h"><span class="card-title">过期口径拆分</span>
      <span class="card-hint">计划到期不代表平台已确认 · 余额未知账号不计入占比</span></div>
    <div class="card-b">
      <div class="cr-src-grid">
        <div class="cr-src"><small>平台上报</small><b>${pfNum(sum(rep))}</b>
          <span>${rep.length} 笔 · 平台确认的到期日</span></div>
        <div class="cr-src"><small>规则估算</small><b>${pfNum(sum(est))}</b>
          <span>${est.length} 笔 · 按平台积分时效规则估算</span></div>
        <div class="cr-src"><small>到期未知</small><b>${pfNum(unknown.points)}</b>
          <span>${unknown.pkgs} 个积分包 · 平台未提供到期日</span></div>
      </div>
      <p class="hint"><span>已发送提醒 ${notified} 笔（同一笔积分只提醒一次）</span>${expiredCount ? ` · <span>另有 ${expiredCount} 笔已过期未标记</span>` : ''}</p>
    </div>
  </div>`;
}

// 平台余额构成：100% 堆叠条 + 图例；余额未知不参与占比分母，用灰段示意
function crBalanceMix(pf) {
  const total = Number(pf.total.balance || 0);
  const totalAcc = Number(pf.total.accounts || 0);
  const unknown = Number(pf.total.unknown || 0);
  if (!(total > 0) && !unknown) return emptyBlock('还没有各平台的余额快照', 'coins');
  const rows = (pf.platforms || []).filter(p => Number(p.balance || 0) > 0)
    .sort((a, b) => Number(b.balance) - Number(a.balance));
  if (total <= 0) {
    return `<p class="hint">已知余额合计为 0 或全部未知；${unknown} 个账号余额未知。</p>`;
  }
  const top = rows.slice(0, 6), rest = rows.slice(6);
  const segs = top.map((p, i) => ({ key: p.key, name: p.name, balance: Number(p.balance), cls: 'cr-seg-' + (i + 1) }));
  if (rest.length) {
    segs.push({ key: '', name: '其他', balance: rest.reduce((s, p) => s + Number(p.balance || 0), 0),
      cls: 'cr-seg-other', other: true });
  }
  const unknownShare = unknown > 0 ? Math.min(25, Math.max(4, Math.round(unknown / Math.max(1, totalAcc) * 100))) : 0;
  const knownShare = 100 - unknownShare;
  const bar = segs.map(sg => {
    const w = (sg.balance / total * knownShare).toFixed(2);
    const pct = crPctText(sg.balance / total * 100) + '%';
    const label = `${sg.name} ${pfNum(sg.balance)}（${pct}）`;
    return sg.key
      ? `<button type="button" class="cr-mix-seg ${sg.cls}" style="width:${w}%" data-act="credits-channel-tab"
          data-arg="${esc(sg.key)}" title="${esc(label)}" aria-label="${esc(label)}"></button>`
      : `<span class="cr-mix-seg ${sg.cls}" style="width:${w}%" title="${esc(label)}"></span>`;
  }).join('') + (unknownShare
    ? `<span class="cr-mix-seg cr-seg-unknown" style="width:${unknownShare}%" title="余额未知 ${unknown} 个账号（仅示意，不参与占比）"></span>` : '');
  const legend = segs.map(sg => {
    const pct = crPctText(sg.balance / total * 100) + '%';
    const inner = `<i class="cr-mix-sw ${sg.cls}"></i><span>${esc(sg.name)}</span><b>${pfNum(sg.balance)}</b><small>${pct}</small>`;
    return sg.key
      ? `<button type="button" class="cr-mix-leg${_creditsChannel === sg.key ? ' active' : ''}" data-act="credits-channel-tab" data-arg="${esc(sg.key)}">${inner}</button>`
      : `<span class="cr-mix-leg">${inner}</span>`;
  }).join('') + (unknownShare
    ? `<span class="cr-mix-leg cr-mix-leg-unknown"><i class="cr-mix-sw cr-seg-unknown"></i><span>余额未知</span><b>${unknown} 个账号</b><small>不计入占比</small></span>` : '');
  return `<div class="cr-mix-bar" role="img" aria-label="平台余额构成">${bar}</div>
    <div class="cr-mix-legend">${legend}</div>
    <p class="hint">按已知余额合计占比；余额未知的账号不计入分母，灰段仅为示意。</p>`;
}

// 本地流水筛选：类型 / 时间 / 关键字；返回 { rows, total, shown }
function crLedgerReasonTypes(ledger) {
  const fixed = ['signin', 'growth', 'claim', 'lottery', 'adjust'];
  const keys = [...fixed];
  for (const x of ledger) {
    const r = x.reason || '';
    if (r && !keys.includes(r)) keys.push(r);
  }
  return keys.map(key => ({ key, name: (CREDITS_REASON[key] || ['gray', key])[1] }));
}
function crLedgerView(ledger, acctMap) {
  let rows = _creditsLedgerAll ? ledger.slice() : ledger.filter(x => x.account_id === _creditsSel);
  if (_creditsLedgerType !== 'all') rows = rows.filter(x => (x.reason || '') === _creditsLedgerType);
  if (_creditsLedgerTime !== 'all') {
    const days = Number(_creditsLedgerTime) || 30;
    const d = new Date(); d.setHours(0, 0, 0, 0); d.setDate(d.getDate() - (days - 1));
    const cutoff = crIsoDay(d);
    rows = rows.filter(x => { const d = fmtDate(x.ts, ''); return d && d >= cutoff; });
  }
  const q = (_creditsLedgerQ || '').trim().toLowerCase();
  if (q) {
    rows = rows.filter(x => {
      const a = acctMap.get(x.account_id);
      const label = (CREDITS_REASON[x.reason] || [null, x.reason || ''])[1];
      return [a && a.alias, a && a.username, a && (a.platform_name || a.platform), label,
        x.reason, crNoteText(x), x.ref_id, '#' + x.account_id]
        .some(v => String(v || '').toLowerCase().includes(q));
    });
  }
  return { rows, total: rows.length, shown: rows.slice(0, _creditsLedgerLimit) };
}

// 「24 小时内即将到期」：把最紧急的积分单独置顶展示。
// 平台只返回到期日（YYYY-MM-DD，没有时分秒），倒计时按到期日当天 23:59:59 结束估算，界面上如实说明，不编造具体时刻。
// 到期结束时刻：带时分秒的（WorkBuddy 逐包奖励积分，如 2026-12-24 00:21:43）按精确时刻，
// 只有日期的按当天 23:59:59 结束估算（与后端 expiry_board 同一口径）
function crExpireEndMs(x) {
  const t = String(x.expire_at || '').trim();
  if (!t) return NaN;
  const ms = parseDateMs(t.length > 10 ? t : t + 'T23:59:59');
  return ms === null ? NaN : ms;
}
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
    const end = crExpireEndMs(x);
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
        <div class="ue-title"><b data-i18n-skip>${esc(x.alias)}</b>${tag('accent', x.platform)}${x.label ? `<span class="chip" data-i18n-skip>${esc(x.label)}</span>` : ''}${x.precise ? '<span class="chip" title="平台逐笔上报，带时分秒">精确时刻</span>' : ''}${x.estimated ? `<span class="chip orange" title="平台没报过期日，按该平台公开的积分时效规则估算">估算</span>` : ''}</div>
        <div class="ue-meta">到期${x.precise ? '时间' : '日'} <b>${esc(x.expire_at)}</b>${x.days_left === 0 ? '（今天）' : x.days_left === 1 ? '（明天）' : ''} · 倒计时${x.precise ? '' : '约'} <b data-ue-end="${x._end}">${esc(crFmtLeft(x.seconds_left))}</b></div>
      </div>
      <div class="ue-pts"><b>${pfNum(x.points)}</b><small>积分</small></div>
    </div>`).join('');
  let body;
  if (urgent.length) {
    body = `<div class="ue-list">${rows}</div>`;
  } else {
    const next = (exp || []).map(x => ({ ...x, _end: crExpireEndMs(x) }))
      .filter(x => x._end > Date.now()).sort((a, b) => a._end - b._end)[0];
    body = `<div class="ue-empty">未来 24 小时内没有即将过期的积分${next ? `；下一笔是 <b data-i18n-skip>${esc(next.alias)}</b>（${esc(next.platform_name || next.platform)}）的 <b>${pfNum(next.points)}</b> 积分，${esc(next.expire_at)} 到期（${next.days_left} 天后）` : ''}</div>`;
  }
  const hint = urgent.length
    ? `${urgent.length} 笔 · 合计 ${pfNum(total)} 积分 · 带时分秒的按精确时刻倒计时，只给到期日的按当天 23:59:59 结束估算`
    : '带时分秒的按精确时刻倒计时，只给到期日的按当天 23:59:59 结束估算';
  return `<div class="card ue-card">
    <div class="card-h cr-h"><span class="card-title">24 小时内即将到期</span>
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
  const ov = await creditsOverview();
  // 只要真实账号：演示账号（mock 凭据）及它们的本地记录不进入积分中心
  const accts = (ov.acctsAll || []).filter(a => !a.demo);
  const demoIds = new Set((ov.acctsAll || []).filter(a => a.demo).map(a => a.id));
  const ledger = (ov.ledgerAll || []).filter(x => !demoIds.has(x.account_id));
  const exp = (ov.expAll || []).filter(x => !demoIds.has(x.account_id));
  const pf = ov.pf;
  const cached = _creditsDetailCache;
  const fresh = cached.map && cached.days === _creditsDays && Date.now() - cached.at < CREDITS_CACHE_MS
    && accts.every(a => cached.map.has(a.id)) && cached.map.size === accts.length;
  let details;
  let pending = false;
  if (fresh) {
    details = accts.map(a => ({ a, r: cached.map.get(a.id) }));
  } else {
    // 不等全部平台实时积分：先用上次结果 / 本地快照把页面渲染出来，读完自动刷新
    const stale = cached.map && cached.days === _creditsDays ? cached.map : null;
    pending = accts.length > 0;
    details = accts.map(a => ({ a, r: stale ? (stale.get(a.id) || null) : null, pending }));
    if (pending) creditsRunDetails(accts, _creditsDays);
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
    if (pending && _creditsSel !== null) _creditsAutoSel = _creditsSel;
  }
  const selected = details.find(x => x.a.id === _creditsSel) || null;
  const acctMap = new Map(accts.map(a => [a.id, a]));

  // 余额趋势：范围默认全站，可切当前账号；7 / 14 / 30 天
  const trendScope = _creditsTrendScope === 'one' && selected ? 'one' : 'all';
  const trendAcct = trendScope === 'one' ? selected.a.id : null;
  let trend = null, trend30 = null, trendErr = '';
  try {
    trend = await creditsTrendData(trendScope, trendAcct, _creditsTrendDays);
    trend30 = _creditsTrendDays === 30 ? trend : await creditsTrendData(trendScope, trendAcct, 30);
  } catch (err) { trendErr = err.message || '加载失败'; }
  // F128 今日余额采样（30 分钟粒度）：只读，失败不影响趋势图
  let intraday = null, intradayErr = '';
  try {
    intraday = await API.creditsBalanceHistory({ days: 1, ...(trendAcct ? { account_id: trendAcct } : {}) });
  } catch (err) { intraday = { empty: true, total: [] }; intradayErr = (err && err.message) || '加载失败'; }
  // F133 一天以内按小时：该日 0–23 时每小时的签到得分 / 获得 / 消耗 / 笔数（只读，失败只影响这一块）
  let hourly = null;
  try {
    hourly = await API.creditsHourly(trendAcct);
  } catch (err) { hourly = null; }
  // 积分进出窗口：today = 一天以内按小时；7 / 14 / 30 天按天（沿用趋势接口，窗口不同才多取一次）
  const flowDays = _creditsFlowDays === 'today' ? null : (+_creditsFlowDays || 30);
  let flow = trend;
  if (flowDays && flowDays !== Number(_creditsTrendDays)) {
    try { flow = await creditsTrendData(trendScope, trendAcct, flowDays); }
    catch (err) { flow = null; }
  }

  // 30 天趋势（余额 / 签到成功率 / 到期积分）：失败只影响这一块，不影响页面其它区
  let trends = null, trendsErr = '';
  try { trends = await trendsLoad(_trendsMetric, _trendsDays, _trendsGroup); }
  catch (err) { trendsErr = (err && err.message) || '加载失败'; }
  const st = crExpStats(exp);
  const urgent = creditsUrgent(exp);
  const urgentTotal = urgent.reduce((s, x) => s + Number(x.points || 0), 0);
  const knownBalance = Number(pf.total.balance || 0);
  const expirePct = knownBalance > 0 ? st.s30 / knownBalance * 100 : null;
  const unknownExp = crUnknownExpiry(details);
  const t30 = trend30 && !trend30.empty ? trend30 : null;
  const netChange = t30 && t30.change !== null && t30.change !== undefined ? Number(t30.change) : null;
  const netSub = t30
    ? `<span>有快照 ${t30.coverage.observed}/${t30.coverage.days} 天</span> · <span>首末快照差</span>`
    : (trendErr ? '趋势加载失败' : '还没有余额快照');
  const netValue = netChange === null ? '—'
    : `<span class="${netChange >= 0 ? 'pos' : 'neg'}">${crSigned(netChange)}</span>`;
  const netExtra = t30 && t30.points.some(p => p.observed) ? Charts.sparkline(t30.points) : '';

  const hero = `<div class="cr-hero">
    ${crHeroCard('已知余额合计', 'coins', 'accent', pfNum(knownBalance),
      `<span>${pf.total.accounts} 个真实账号</span>${pf.total.unknown ? ` · <span>${pf.total.unknown} 个账号余额未知</span>` : ''} · <span>余额取最近快照</span>`)}
    ${crHeroCard('近 30 天净增', 'dashboard', 'ok', netValue, netSub, netExtra)}
    ${crHeroCard('30 天内将过期', 'clock', 'warn',
      `<span class="${st.s7 ? 'danger-text' : ''}">${pfNum(st.s30)}</span>`,
      `<span>${st.c30} 笔</span>${expirePct === null ? '' : ` · <span>占已知余额 ${crPctText(expirePct)}%</span>`} · <span>7 天内 ${pfNum(st.s7)}</span>`)}
    ${crHeroCard('24 小时内即将到期', 'bell', 'warn',
      urgent.length ? `${urgent.length} 笔` : '无',
      urgent.length
        ? `<span>${pfNum(urgentTotal)} 积分</span> · <span>最近到期 <b data-ue-end="${urgent[0]._end}">${esc(crFmtLeft(urgent[0].seconds_left))}</b></span>`
        : '未来 24 小时内没有即将过期的积分',
      urgent.length ? `<a class="btn sm ghost cr-hero-link" href="#cr-urgent">${Icon('clock', 12)}查看明细</a>` : '')}
  </div>`;

  const trendDaysCtl = [7, 14, 30].map(d => `<button class="chip chip-btn${d === _creditsTrendDays ? ' active' : ''}" type="button"
      data-act="credits-trend-days" data-arg="${d}">${d} 天</button>`).join('');
  const trendScopeCtl = `<button class="chip chip-btn${trendScope === 'all' ? ' active' : ''}" type="button"
      data-act="credits-trend-scope" data-arg="all">全站</button>
    <button class="chip chip-btn${trendScope === 'one' ? ' active' : ''}" type="button"
      data-act="credits-trend-scope" data-arg="one"${selected ? '' : ' disabled title="先在下面选中一个账号"'}>当前账号</button>`;
  let trendBody;
  if (trendErr) {
    trendBody = emptyBlock(`趋势数据加载失败：${trendErr}`, 'alert') + retryBlock();
  } else if (!trend || trend.empty) {
    trendBody = `${emptyBlock('这段时间还没有余额快照：签到或刷新余额后每天会记录一次', 'coins')}
      <div class="cr-empty-actions"><button class="btn sm" type="button" data-act="refresh-credits">${Icon('refresh', 12)}去刷新余额</button></div>`;
  } else {
    const sums = trend.points.reduce((s, p) => ({ g: s.g + Number(p.gained || 0), o: s.o + Number(p.spent || 0) }), { g: 0, o: 0 });
    const ledgerNet = sums.g - sums.o;
    trendBody = `${Charts.line(trend.points, { ariaLabel: '余额趋势' })}
      <div class="pf-legend cr-trend-meta">
        <span><span>近 ${trend.days} 天获得</span> <b class="pos">+${pfNum(sums.g)}</b></span>
        <span>消耗 <b class="neg">-${pfNum(sums.o)}</b></span>
        <span>记账净额 <b class="${ledgerNet >= 0 ? 'pos' : 'neg'}">${crSigned(ledgerNet)}</b></span>
        <span class="muted"><span>有快照 ${trend.coverage.observed}/${trend.coverage.days} 天</span></span>
      </div>
      <p class="hint cr-trend-note">实线 / 圆点：当天有余额快照；虚线：当天没有快照，沿用上一次快照。<span>空白：那天还没有任何快照（未知，不画成 0）。</span>${trend.change === null || trend.change === undefined ? '' : `<span class="cr-note-diff">区间首末快照差 ${crSigned(trend.change)}</span>`}</p>`;
  }
  // 积分进出：一天以内按小时分桶（签到得分 / 获得 / 消耗 / 笔数），7 / 14 / 30 天仍是按天
  const flowCtl = [['today', '一天以内 · 按小时'], ['7', '7 天'], ['14', '14 天'], ['30', '30 天']].map(([v, label]) =>
    `<button class="chip chip-btn${_creditsFlowDays === v ? ' active' : ''}" type="button"
      data-act="credits-flow-days" data-arg="${v}">${label}</button>`).join('');
  const flowHourly = _creditsFlowDays === 'today';
  const flowTitle = flowHourly ? '今日签到积分 · 按小时' : `近 ${flowDays || _creditsTrendDays} 天每日积分进出`;
  const flowHint = flowHourly ? '一天以内按小时分桶（0–23 时，没流水的时段补 0）' : '本地记账流水的获得与消耗（按天）';
  const flowBody = flowHourly ? creditsHourlyBars(hourly) : creditsDailyBars(flow || { points: [] });
  const trendCard = `<div class="card cr-trend-card">
    <div class="card-h cr-h"><span class="card-title">余额趋势</span>
      <span class="card-hint">余额取本地快照，虚线表示当天没有新快照</span>
      <span class="card-h-actions cr-ctl">${trendDaysCtl}<span class="cr-ctl-sep"></span>${trendScopeCtl}</span></div>
    <div class="card-b">${trendBody}
      <div class="section-h" style="margin-top:14px"><span>${flowTitle}</span>
        <span class="card-hint">${flowHint}</span>
        <span class="card-h-actions cr-ctl">${flowCtl}</span></div>
      ${flowBody}
      ${!trendErr && trend ? creditsTrendAccounts(trend.accounts) : ''}
      ${creditsIntraday(intraday, trendScope === 'one' && selected ? selected.a.alias : '全站', intradayErr)}
    </div>
  </div>`;
  // 30 天趋势卡：三条线（余额 / 签到成功率 / 到期积分）可切，窗口 7/14/30，未知段断开
  const trendsCard = TrendsUI.cardHtml(trends, { metric: _trendsMetric, days: _trendsDays, group: _trendsGroup }, trendsErr);
  const compositionCard = `<div class="card" id="cr-composition-card">
    <div class="card-h cr-h"><span class="card-title">积分构成</span>
      <span class="card-hint">余额由哪些积分包组成（逐包名称 / 剩余 / 到期）+ 套餐类型；逐包只读查询</span>
      <span class="card-h-actions"><button class="btn sm ghost" type="button" data-act="credits-composition-refresh">${Icon('refresh', 13)}刷新构成</button></span></div>
    <div class="card-b" id="cr-composition-body"><p class="hint">正在读取积分构成…</p></div>
  </div>`;

  const riskCol = `<div class="cr-risk-col">
    <div id="cr-urgent">${creditsUrgentCard(exp)}</div>
    <div class="card">
      <div class="card-h cr-h"><span class="card-title">即将过期排行 · 按平台</span>
        <span class="card-hint">30 天内将过期 · 点一行只看该平台账号</span></div>
      <div class="card-b">${crExpRanking(exp, pf, acctMap)}</div>
    </div>
    ${crExpSourceCard(exp, unknownExp, st.notified)}
  </div>`;

  const byOff = crEcalByOff(exp);
  const calendarCard = `<div class="card">
    <div class="card-h cr-h"><span class="card-title">到期日历 · 未来 60 天</span>
      <span class="card-hint">颜色越深将过期的积分越多 · 红 ≤ 7 天，橙 ≤ 30 天 · 点格子看当天明细</span></div>
    <div class="card-b">
      ${crExpiredBanner(st.expired)}
      ${creditsExpiryCalendar(exp, byOff)}
      ${crEcalDetail(byOff)}
    </div>
  </div>`;
  const expiringCard = `<div class="card">
    <div class="card-h cr-h"><span class="card-title">将过期积分 · 剩余时间</span>
      <span class="card-hint">进度条按 60 天窗口示意剩余时间，不是平台承诺的总有效期</span></div>
    <div class="card-b">${crExpiringList(exp)}</div>
  </div>`;

  // 临期额度卡（参考 magpie 用量看板的配额卡片，按账号一张）：复用到期页的 expQuotaCards
  const quotaCard = exp.length ? `<div class="card">
    <div class="card-h cr-h"><span class="card-title">临期额度卡 · 按账号</span>
      <span class="card-hint">每账号一张 · 最快到期那笔占该账号到期合计的比例 · ≤3 天红 / ≤7 天橙 / ≤14 天黄 / 更久绿</span></div>
    <div class="card-b">${expQuotaCards(exp)}</div>
  </div>` : '';

  const tabs = [{ key: 'all', name: '全部通道', count: details.length }, ...channels].map(ch =>
    `<button type="button" class="pts-tab${_creditsChannel === ch.key ? ' active' : ''}" data-act="credits-channel-tab"
      data-arg="${esc(ch.key)}">${esc(ch.name)}<span>${ch.count}</span></button>`).join('');

  const ledgerScopeCtl = selected ? `
    <button class="chip chip-btn${!_creditsLedgerAll ? ' active' : ''}" type="button" data-act="credits-ledger-scope" data-arg="one">仅 ${esc(selected.a.alias)}</button>
    <button class="chip chip-btn${_creditsLedgerAll ? ' active' : ''}" type="button" data-act="credits-ledger-scope" data-arg="all">全部账号</button>` : '';

  const reasonTypes = crLedgerReasonTypes(ledger);
  const lv = crLedgerView(ledger, acctMap);
  const typeChips = [{ key: 'all', name: '全部' }, ...reasonTypes].map(t =>
    `<button class="chip chip-btn${_creditsLedgerType === t.key ? ' active' : ''}" type="button"
      data-act="credits-ledger-type" data-arg="${esc(t.key)}">${esc(t.name)}</button>`).join('');
  const timeChips = [['7', '近 7 天'], ['30', '近 30 天'], ['90', '近 90 天'], ['all', '全部时间']].map(([v, label]) =>
    `<button class="chip chip-btn${_creditsLedgerTime === v ? ' active' : ''}" type="button"
      data-act="credits-ledger-time" data-arg="${v}">${label}</button>`).join('');
  const ledgerRows = lv.shown.map(x => {
    const [cls, name] = CREDITS_REASON[x.reason] || ['gray', x.reason];
    const a = acctMap.get(x.account_id);
    const acct = a ? `<div class="cell-person">${avatar(a.alias, a.platform)}<div><b data-i18n-skip>${esc(a.alias)}</b>
        <small>${esc(a.platform_name || a.platform)} · #${a.id}</small></div></div>`
      : `<span class="muted">账号 #${x.account_id ?? '—'}</span>`;
    return `<tr>
      <td class="num muted">${fmtDT(x.ts)}</td>
      <td>${acct}</td>
      <td class="cr-note"${crNoteText(x) === '—' ? '' : ` title="${esc(crNoteText(x))}"`}><span class="clamp2">${esc(crNoteText(x))}</span></td>
      <td>${tag(cls, name)}</td>
      <td class="${x.change >= 0 ? 'pos' : 'neg'}">${x.change >= 0 ? '+' : ''}${x.change}</td>
      <td class="num">${x.balance_after}</td>
    </tr>`;
  }).join('');
  const ledgerFiltered = _creditsLedgerType !== 'all' || _creditsLedgerTime !== 'all' || !!(_creditsLedgerQ || '').trim();
  const ledgerBody = ledgerRows || emptyRow(6, ledgerFiltered ? '没有符合筛选条件的流水' : '暂无流水');

  const tone = lvl => (lvl === 'red' ? 'var(--danger)' : lvl === 'orange' ? 'var(--warn)' : 'var(--text)');
  const erows = exp.map(x => `<tr>
      <td><div class="cell-person">${avatar(x.alias, x.platform)}<div><b data-i18n-skip>${esc(x.alias)}</b><small>${esc(x.platform_name || x.platform)}</small></div></div></td>
      <td class="num" style="font-weight:600;color:${tone(x.level)}">${x.points}</td>
      <td class="num muted">${esc(x.expire_at)}${x.estimated ? `<span class="chip" style="margin-left:6px" title="平台没报过期日，按该平台公开的积分时效规则估算">估算</span>` : ''}</td>
      <td>${tag(x.level, x.days_left + ' 天')}</td>
      <td class="muted">${Object.keys(x.notified_flags || {}).length ? `<span class="chip">${Icon('bell', 12)}已提醒</span>` : '未提醒'}</td>
    </tr>`).join('');
  const estimated = exp.filter(x => x.estimated).length;
  const selName = selected ? `账号 #${selected.a.id} ${selected.a.alias}` : '全部账号';

  const pendingNotice = pending
    ? `<div class="card cr-pending" role="status"><p class="hint">${Icon('refresh', 14)} 正在向平台读取 ${accts.length} 个账号的实时积分（部分账号可能要十几秒），页面先显示本地快照，读完后会自动刷新。</p></div>`
    : '';

  const html = `
    ${pendingNotice}${hero}
    ${trendsCard}
    <div class="cr-main-grid">${trendCard}${riskCol}</div>
    ${compositionCard}
    <div class="cr-two">${calendarCard}${expiringCard}</div>
    ${quotaCard}
    <div class="card">
      <div class="card-h cr-h"><span class="card-title">平台余额构成</span>
        <span class="card-hint">按已知余额合计占比 · 点一段只看该平台账号 · 余额未知的账号不参与占比</span></div>
      <div class="card-b">${crBalanceMix(pf)}</div>
    </div>
    <div class="card">
      <div class="card-h cr-h"><span class="card-title">分平台概览</span>
        <span class="card-hint">点卡片只看该平台的账号 · ${pf.total.accounts} 个真实账号，已知余额合计 ${pfNum(pf.total.balance)}${pf.total.unknown ? `（${pf.total.unknown} 个账号余额未知）` : ''}</span></div>
      <div class="card-b">${creditsPlatformCards(pf)}</div>
    </div>
    <div class="card">
      <div class="card-h cr-h"><span class="card-title">平台通道</span>
        <span class="card-hint">切换通道筛选账号 · 当前 ${accts.length} 个真实账号（演示数据不显示）</span></div>
      <div class="card-b" style="padding-top:10px"><div class="pts-channel-tabs">${tabs}</div></div>
    </div>
    <div class="pts-workspace">
      <div class="card pts-side">
        <div class="card-h cr-h" style="padding:12px 14px"><span class="card-title">账号列表</span>
          <span class="card-hint">${filtered.length}/${details.length}</span></div>
        <div class="card-b pts-side-body">
          <input id="credits-search" class="pts-search" type="search" placeholder="搜索账号名称 / 平台 / #ID…"
            value="${esc(_creditsQuery)}" aria-label="搜索账号">
          <div class="pts-account-list">${filtered.map(x => creditsAccountRow(x, _creditsSel)).join('') || emptyBlock('没有匹配的账号', 'user')}</div>
        </div>
      </div>
      ${selected ? creditsSelectedCard(selected) : `<div class="card"><div class="card-b">${emptyBlock('还没有真实账号：先在「账号详情」页添加或从本机客户端导入', 'user')}</div></div>`}
    </div>
    ${auditSectionHtml()}
    <div class="card" id="cr-ledger">
      <div class="card-h cr-h"><span class="card-title">本地记账流水 · ${esc(selName)}</span>
        <span class="card-hint">签到 / 成长 / 任务奖励 / 抽奖 / 余额校准的本地记录（不是平台逐笔流水；最多取最近 500 条）</span>
        <span class="card-h-actions" style="display:flex;gap:6px;flex-wrap:wrap">${ledgerScopeCtl}
          <button class="btn sm" data-act="export-ledger-csv" title="${esc(creditsLedgerCsvHint())}">${Icon('send', 13)}导出 CSV</button>
          <button class="btn sm ghost" data-export-open="ledgers" title="按数据集 / 格式 / 时间范围导出（默认脱敏）">${Icon('send', 13)}导出</button></span></div>
      <div class="card-b" style="padding-top:8px">
        <div class="cr-filters">
          <div class="cr-filter-row"><span class="cr-filter-label">类型</span>${typeChips}</div>
          <div class="cr-filter-row"><span class="cr-filter-label">时间</span>${timeChips}</div>
          <div class="cr-filter-row"><span class="cr-filter-label">搜索</span>
            <input id="credits-ledger-q" class="pts-search cr-ledger-q" type="search" placeholder="搜索账号 / 说明…"
              value="${esc(_creditsLedgerQ)}" aria-label="搜索流水"></div>
        </div>
        <div class="table-wrap"><table>
          <thead><tr><th>时间</th><th>账号</th><th>说明</th><th>类型</th><th>变动</th><th title="本地流水累计的余额（不是平台实时余额）；导出 CSV 列名：变动后余额(本地流水累计)">变动后余额(本地流水累计)</th></tr></thead>
          <tbody>${ledgerBody}</tbody>
        </table></div>
        <div class="cr-ledger-foot">
          <span class="hint">共 ${lv.total} 条 · 已显示 ${lv.shown.length} 条（基于最近 500 条本地流水）</span>
          ${lv.total > lv.shown.length ? `<button class="btn sm" type="button" data-act="credits-ledger-more">显示更多（还有 ${lv.total - lv.shown.length} 条）</button>` : ''}
        </div>
      </div>
    </div>
    <div class="card">
      <div class="card-h cr-h"><span class="card-title">过期清单（全部账号）</span><span class="card-hint">红色 ≤ 7 天 · 橙色 ≤ 30 天${estimated ? ` · ${estimated} 笔为规则估算` : ''}</span>
        <span class="card-h-actions"><button class="btn sm ghost" data-act="export-checkins-csv">${Icon('send', 13)}导出签到记录 CSV</button></span></div>
      <div class="card-b" style="padding-top:8px"><div class="table-wrap"><table>
        <thead><tr><th>账号</th><th>积分</th><th>过期日</th><th>剩余</th><th>通知</th></tr></thead>
        <tbody>${erows || emptyRow(5, '暂无过期积分')}</tbody>
      </table></div></div>
    </div>`;
  return { html, after: () => { Charts.bind(); loadComposition(false); loadAudit(false); } };
}

// ---- 账目自检异常清单（2026-12-28）：可逐条展开 + 单条幂等重算 ----
// 数据来自 /api/credits/audit-items（异常条目：账号 / 日期 / 问题类型 / 差额 / 平台原文 / 建议动作）。
// 每条可展开看四项：类型、差额（平台变化 vs 本地净额）、平台原文摘要、建议动作；
// 「重算」是幂等的（天然键写入 + 先量差额），所以点了就执行、不弹二次确认，结果写在条目里（成功 / 仍异常 / 失败原因）。
let _crAuditDays = 1;                    // 1 今天 / 7 近 7 天 / 31 近 31 天（后端单次上限 31 天）
let _crAuditCache = { at: 0, key: '', data: null };
const CR_AUDIT_MS = 15000;
const CR_AUDIT_RANGES = [[1, '今天'], [7, '近 7 天'], [31, '近 31 天']];

function auditDay(offset) {
  const now = new Date();
  return fmtDate(new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() - offset * 86400000);
}
function auditRangeParams(days) {
  const span = Math.max(1, Math.min(31, Number(days) || 1));
  return { from: auditDay(span - 1), to: auditDay(0) };
}

function auditSectionHtml() {
  const chips = CR_AUDIT_RANGES.map(([days, label]) =>
    `<button type="button" class="chip chip-btn${_crAuditDays === days ? ' active' : ''}" data-audit-act="range" data-arg="${days}" aria-pressed="${_crAuditDays === days}">${label}</button>`).join('');
  return `<div class="card" id="cr-audit">
    <div class="card-h cr-h"><span class="card-title">账目自检异常清单</span>
      <span class="card-hint">本地流水净额 vs 平台余额变化 · 逐条展开看类型 / 差额 / 平台原文 / 建议动作 · 「重算」幂等，不删数据</span>
      <span class="card-h-actions" style="display:flex;gap:6px;flex-wrap:wrap" role="group" aria-label="自检范围">${chips}
        <button type="button" class="btn sm ghost" data-audit-act="reload">${Icon('refresh', 12)}刷新</button></span></div>
    <div class="card-b" id="cr-audit-body" style="padding-top:8px">${auditBodyHtml(null, '')}</div>
  </div>`;
}

// 平台原文摘要：只放能对上的数字（今日余额 / 上一快照 / 平台变化 / 本地净额 / 采样 / 重复流水）
function auditEvidenceParts(item) {
  const ev = item.evidence || {};
  const src = code => (window.AIC_LABELS && AIC_LABELS.auditSourceText ? AIC_LABELS.auditSourceText(code) : (code || ''));
  const parts = [];
  const add = (label, value) => { if (value !== null && value !== undefined && value !== '') parts.push(`${label} <b>${esc(value)}</b>`); };
  add('今日余额', auditNumberText(ev.today_balance));      // 未知写「未知」，不写 0
  if (ev.today_source) parts.push(`来源 <b>${esc(src(ev.today_source))}</b>`);
  add('上一快照日', ev.prev_day);
  parts.push(`上一快照 <b>${esc(auditNumberText(ev.prev_balance))}</b>`);
  if (ev.prev_source) parts.push(`上一来源 <b>${esc(src(ev.prev_source))}</b>`);
  parts.push(`平台变化 <b>${esc(auditNumberText(ev.platform_delta))}</b>`);
  parts.push(`本地净额 <b>${esc(auditNumberText(ev.local_net))}</b>`);
  if (ev.local_net_ex_adjust !== null && ev.local_net_ex_adjust !== undefined) {
    parts.push(`不含校准 <b>${esc(auditNumberText(ev.local_net_ex_adjust))}</b>`);
  }
  if (ev.adjust_net !== null && ev.adjust_net !== undefined && Number(ev.adjust_net) !== 0) {
    parts.push(`含余额校准 <b>${esc(auditNumberText(ev.adjust_net))}</b>`);
  }
  const samples = Array.isArray(ev.balance_samples) ? ev.balance_samples : [];
  if (samples.length) parts.push(`余额采样 <b>${samples.length}</b>`);
  const dups = Array.isArray(ev.duplicates) ? ev.duplicates : [];
  if (dups.length) parts.push(`重复流水 <b>${dups.length}</b>`);
  return parts.length ? parts.join(' · ') : esc(unknownText());
}

// 上次重算：什么时候 + 当时的结论徽标 + 后端记下的原因（不重新拼一句差额，免得又变成「未知」）
function auditLastText(last) {
  if (!last || !last.ts) return esc(aicText('audit_never_recalced') || '还没有重算过');
  const tone = auditResultTone(last.result);
  const label = auditResultLabel({ result: last.result });
  const reason = last.reason ? ` <span data-i18n-skip>${esc(last.reason)}</span>` : '';
  return `${esc(aicText('audit_last_prefix') || '上次重算')} <span title="${esc(fmtDT(last.ts))}">${esc(fmtRel(last.ts))}</span> <span class="tag ${esc(tone)}">${esc(label)}</span>${reason}`;
}

function auditItemHtml(item, threshold) {
  const kind = auditKindText(item.kind, item.title);
  const tone = auditKindTone(item.kind);
  const diff = auditNumberText(item.diff);
  const platform = auditNumberText(item.platform_delta);
  const local = auditNumberText(item.local_net);
  const rule = auditNumberText(threshold === undefined ? null : threshold);
  const lastText = auditLastText(item.recalc && item.recalc.last ? item.recalc.last : null);
  return `<details class="cr-audit-item" data-audit-id="${esc(item.id)}" data-audit-kind="${esc(item.kind)}">
    <summary class="cr-audit-sum">
      <span class="tag ${tone}">${esc(kind)}</span>
      <b class="num">${esc(item.date || '')}</b>
      <span class="cr-audit-who" data-i18n-skip>${esc(item.alias || '')}</span>
      <span class="chip" data-i18n-skip>${esc(item.platform || '')}</span>
      <span class="cr-audit-diff">差额 <b>${esc(diff)}</b></span>
      <span class="cr-audit-state" data-audit-state></span>
    </summary>
    <div class="cr-audit-body">
      <dl class="cr-audit-fields">
        <div><dt>类型</dt><dd>${esc(kind)}</dd></div>
        <div><dt>差额</dt><dd>平台变化 <b>${esc(platform)}</b> · 本地净额 <b>${esc(local)}</b> · 差额 <b>${esc(diff)}</b>（阈值 ${esc(rule)}）</dd></div>
        <div><dt>平台原文摘要</dt><dd>${auditEvidenceParts(item)}</dd></div>
        <div><dt>建议动作</dt><dd data-i18n-skip>${esc(item.advice || '—')}</dd></div>
      </dl>
      <div class="cr-audit-foot">
        <button class="btn sm" type="button" data-audit-act="recalc" data-id="${esc(item.id)}">${Icon('refresh', 12)}重算</button>
        <span class="cr-audit-result" data-audit-result role="status" aria-live="polite"></span>
        <span class="cr-audit-last">${lastText}</span>
      </div>
    </div>
  </details>`;
}

function auditBodyHtml(data, err) {
  if (err) {
    return `<p class="hint">${Icon('alert', 14)} ${esc(aicText('audit_load_failed', { reason: err }) || `账目自检读取失败：${err}`)}</p>${retryBlock('retry-page')}`;
  }
  if (!data) return `<p class="hint">${esc(aicText('audit_loading') || '正在读取账目自检…')}</p>`;
  const items = Array.isArray(data.items) ? data.items : [];
  const sum = data.summary || {};
  const byKind = sum.by_kind || {};
  const kindChips = Object.keys(byKind).filter(k => Number(byKind[k]) > 0)
    .map(k => `<span class="tag ${auditKindTone(k)}">${esc(auditKindText(k))} <b>${Number(byKind[k])}</b></span>`).join('');
  const head = `<div class="cr-audit-head"><span class="cr-audit-sum-text">${esc(aicText('audit_summary', { checked: fmtGroup(sum.checked || 0), open: fmtGroup(sum.open || 0) }) || `检查 ${fmtGroup(sum.checked || 0)} 条 · 异常 ${fmtGroup(sum.open || 0)} 条`)}</span>${kindChips}
    <span class="muted">${esc(data.from || '')}${data.to && data.to !== data.from ? ' ~ ' + data.to : ''}</span></div>`;
  if (!items.length) {
    const emptyText = Number(data.days) > 1 ? (aicText('audit_empty_range') || '这段时间没有账目异常') : (aicText('audit_empty_today') || '今天没有账目异常');
    return head + `<div class="ue-empty">${Icon('check', 26)}<div>${esc(emptyText)}</div></div>`;
  }
  return head + `<div class="cr-audit-list">${items.map(it => auditItemHtml(it, sum.threshold !== undefined ? sum.threshold : data.threshold)).join('')}</div>`;
}

async function loadAudit(force) {
  const bodyEl = document.getElementById('cr-audit-body');
  if (!bodyEl) return;
  const params = auditRangeParams(_crAuditDays);
  const key = `${params.from}|${params.to}`;
  if (!force && _crAuditCache.data && _crAuditCache.key === key && Date.now() - _crAuditCache.at < CR_AUDIT_MS) {
    bodyEl.innerHTML = auditBodyHtml(_crAuditCache.data, '');
    return _crAuditCache.data;
  }
  bodyEl.innerHTML = auditBodyHtml(null, '');
  try {
    const data = await API.auditItems(params);
    _crAuditCache = { at: Date.now(), key, data };
    const live = document.getElementById('cr-audit-body');
    if (live) live.innerHTML = auditBodyHtml(data, '');
    return data;
  } catch (err) {
    const live = document.getElementById('cr-audit-body');
    if (live) live.innerHTML = auditBodyHtml(null, (err && err.message) || '请求异常');
    return null;
  }
}

// 单条重算：loading → 结果写进条目（成功的把行首状态也改成「已平」，失败的不动状态）
async function auditRunRecalc(btn) {
  const id = btn.dataset.id || '';
  const item = btn.closest ? btn.closest('[data-audit-id]') : null;
  if (!item) return null;
  const resultNode = item.querySelector ? item.querySelector('[data-audit-result]') : null;
  const stateNode = item.querySelector ? item.querySelector('[data-audit-state]') : null;
  const res = await auditRecalcItem(btn, id, resultNode);
  if (stateNode) {
    if (res && res.resolved) stateNode.innerHTML = `<span class="tag ok">${esc(aicText('audit_state_paid') || '账已平')}</span>`;
    else if (res) stateNode.innerHTML = `<span class="tag orange">${esc(aicText('audit_state_open') || '仍异常')}</span>`;
    else stateNode.innerHTML = `<span class="tag failed">${esc(aicText('audit_state_failed') || '重算失败')}</span>`;
  }
  if (res) { _crAuditCache = { at: 0, key: '', data: null }; }   // 下次打开重新取清单
  return res;
}

// ---- F128 余额趋势：按账号明细 + 今日 30 分钟采样 ----
function creditsTrendAccounts(rows) {
  if (!rows || !rows.length) return '';
  const trs = rows.map(a => {
    const net = a.net_change === null || a.net_change === undefined ? '—' : crSigned(a.net_change);
    const netCls = a.net_change > 0 ? 'pos' : (a.net_change < 0 ? 'neg' : 'muted');
    return `<tr>
      <td><b>${esc(a.alias)}</b>${a.platform ? `<small class="muted" style="display:block">${esc(a.platform)}</small>` : ''}</td>
      <td class="num">${a.current === null || a.current === undefined ? '—' : pfNum(a.current)}</td>
      <td class="num muted">${a.min === null || a.min === undefined ? '—' : pfNum(a.min)}</td>
      <td class="num muted">${a.max === null || a.max === undefined ? '—' : pfNum(a.max)}</td>
      <td class="num ${netCls}">${net}</td>
      <td class="num muted">+${pfNum(a.today_gained || 0)} / -${pfNum(a.today_spent || 0)}</td>
      <td class="num muted">+${pfNum(a.month_gained || 0)} / -${pfNum(a.month_spent || 0)}</td>
      <td class="num muted">今 +${pfNum(a.est_today_gained || 0)}/-${pfNum(a.est_today_spent || 0)}<br>月 +${pfNum(a.est_month_gained || 0)}/-${pfNum(a.est_month_spent || 0)}</td>
      <td class="num muted">${a.samples || 0}</td></tr>`;
  }).join('');
  return `<div class="section-h" style="margin-top:14px"><span>按账号明细</span>
      <span class="card-hint">当前 / 区间最低·最高 / 净变化 · 今日·本月是本地记账进出（下界）· 最后一列按 30 分钟采样差值估算（下界，不等于精确值）</span></div>
    <div class="table-wrap"><table><thead><tr><th>账号</th><th>当前</th><th>最低</th><th>最高</th><th>净变化</th>
      <th>今日 记账 +/−</th><th>本月 记账 +/−</th><th>采样估算 今日 / 本月</th><th>采样点</th></tr></thead>
      <tbody>${trs}</tbody></table></div>`;
}

function creditsIntraday(hist, scopeLabel, err) {
  const total = (hist && hist.total) || [];
  const head = `<div class="section-h" style="margin-top:14px"><span>今日余额采样（30 分钟粒度）</span>
      <span class="card-hint">${esc(scopeLabel)} · ${total.length} 个采样点 · 每次观测到余额就记一个 30 分钟桶（保留 30 天）</span></div>`;
  if (err) {
    return `${head}${emptyBlock('今日余额采样加载失败：' + err, 'alert')}${retryBlock()}`;
  }
  if (!total.length) {
    return `${head}<p class="hint">还没有余额采样：签到 / 刷新余额后每 30 分钟记一个桶（同一桶留最后一个值）。</p>`;
  }
  const pts = total.map((p, i) => {
    const cur = Number(p.balance), prev = i ? Number(total[i - 1].balance) : cur;
    return { date: p.bucket.slice(5, 10) + ' ' + p.bucket.slice(11, 16), balance: cur,
      gained: Math.max(0, cur - prev), spent: Math.max(0, prev - cur), observed: true };
  });
  return `${head}${Charts.line(pts, { ariaLabel: '今日余额采样' })}
    <p class="hint cr-trend-note">按 30 分钟桶采样（同一桶留最后一个值），提示里的获得 / 消耗是相邻采样差值（下界估计）。</p>`;
}

// ---- F127 积分构成（逐包）：按账号列出积分包组成与套餐类型 ----
let _crComposition = null, _crCompositionAt = 0;
const CR_COMPOSITION_MS = 60000;

function compositionBody(data) {
  if (!data) return '<p class="hint">正在读取积分构成…</p>';
  const rows = data.accounts || [];
  if (!rows.length) return emptyBlock('还没有可读取积分构成的账号', 'coins');
  const body = rows.map(a => {
    if (!a.supported) {
      return `<tr><td><b>${esc(a.alias)}</b><small class="muted" style="display:block">${esc(a.platform || '')}</small></td>
        <td colspan="5" class="muted">${esc(a.error || '这个平台没有逐包积分构成接口')}</td></tr>`;
    }
    if (!a.ok) {
      return `<tr><td><b>${esc(a.alias)}</b><small class="muted" style="display:block">${esc(a.platform || '')}</small></td>
        <td>${tag('gray', '—')}</td><td colspan="3" class="wrap">${esc(a.error || '读取失败')}</td><td></td></tr>`;
    }
    const groups = (a.groups || []).slice(0, 3).map(g => `<span class="chip" data-i18n-skip>${esc(g.name)} ${pfNum(g.remain)}</span>`).join(' ');
    const more = (a.groups || []).length > 3 ? ` <small class="muted">等 ${(a.groups || []).length} 类包</small>` : '';
    const srcs = (a.sources || []).slice(0, 3).map(s => `<span class="chip" data-i18n-skip title="积分来源">${esc(s.label)} ${pfNum(s.remain)}</span>`).join(' ');
    const srcMore = (a.sources || []).length > 3 ? ` <small class="muted">等 ${(a.sources || []).length} 类来源</small>` : '';
    return `<tr>
      <td><b>${esc(a.alias)}</b><small class="muted" style="display:block">${esc(a.platform || '')} · 未用完 ${a.active_count} / 共 ${a.packages_total} 个包</small></td>
      <td>${tag(a.plan === 'standard' ? 'ok' : (a.plan === 'activity' ? 'orange' : 'gray'), a.plan_label || '未识别')}</td>
      <td class="num"><b>${pfNum(a.remain)}</b><small class="muted"> / ${pfNum(a.size)}</small></td>
      <td class="wrap">${groups || '<span class="muted">—</span>'}${more}${srcs ? `<div class="muted" style="margin-top:4px">来源 ${srcs}${srcMore}</div>` : ''}</td>
      <td class="num muted">${a.expiring_7d ? `<span class="neg">${pfNum(a.expiring_7d)}</span>` : '0'} / ${pfNum(a.expiring_30d || 0)}</td>
      <td><button class="btn sm ghost" type="button" data-act="credits-composition-detail" data-id="${a.account_id}">${Icon('file', 12)}明细</button></td>
    </tr>`;
  }).join('');
  return `<div class="table-wrap"><table><thead><tr><th>账号</th><th>套餐类型</th><th>剩余 / 总额</th><th>构成摘要（按包名）</th>
      <th class="num">7 天 / 30 天内到期</th><th></th></tr></thead><tbody>${body}</tbody></table></div>
    <p class="hint"><span>逐包查询（只读）：套餐类型按包名关键词判定（判不出来显示「未识别」，不猜）。</span>${data.note ? `<span>${esc(data.note)}</span>` : ''}</p>`;
}

async function loadComposition(force) {
  const bodyEl = document.getElementById('cr-composition-body');
  if (!bodyEl) return;
  if (!force && _crComposition && Date.now() - _crCompositionAt < CR_COMPOSITION_MS) {
    bodyEl.innerHTML = compositionBody(_crComposition);
    return;
  }
  if (_crComposition) bodyEl.innerHTML = compositionBody(_crComposition);
  try {
    const data = await API.creditsComposition(force ? { refresh: 1 } : {});
    _crComposition = data;
    _crCompositionAt = Date.now();
    const el = document.getElementById('cr-composition-body');
    if (el) el.innerHTML = compositionBody(data);
  } catch (err) {
    const el = document.getElementById('cr-composition-body');
    if (el) el.innerHTML = `<p class="hint">${Icon('alert', 14)} 读取积分构成失败：${esc(err.message)}</p>`;
  }
}

function openCompositionDetail(accountId) {
  const a = _crComposition && (_crComposition.accounts || []).find(x => x.account_id === accountId);
  if (!a) { toast('还没有读取到该账号的积分构成', 'err'); return; }
  const rows = (a.packages || []).map(p => `<tr>
      <td><b>${esc(p.name || '未命名包')}</b>${p.package_code ? `<small class="muted" style="display:block" data-i18n-skip>${esc(p.package_code)}</small>` : ''}</td>
      <td>${p.source ? `<span class="chip" data-i18n-skip>${esc(p.source)}</span>` : '<span class="muted">—</span>'}</td>
      <td class="num muted">${esc(p.end_time || p.end_date || '未提供')}${p.end_estimated ? ' <span class="chip">推断</span>' : ''}</td>
      <td class="num"><b>${pfNum(p.remain)}</b></td><td class="num muted">${pfNum(p.size)}</td>
      <td class="num muted">${pfNum(p.used)}</td>
      <td>${tag(p.status === 'active' ? 'ok' : 'gray', p.status === 'active' ? '未用完' : '已用完')}</td></tr>`).join('');
  openModal(`积分构成 · ${a.alias}`, `
    <div class="backup-nums">
      <span>剩余 / 总额<b>${pfNum(a.remain)} / ${pfNum(a.size)}</b><small>${a.active_count} 个未用完，共 ${a.packages_total} 个包</small></span>
      <span>套餐类型<b>${esc(a.plan_label || '未识别')}</b><small>${a.plan_evidence ? '命中：' + esc(a.plan_evidence) : '按包名判不出，不猜'}</small></span>
      <span>7 / 30 天内到期<b>${pfNum(a.expiring_7d || 0)} / ${pfNum(a.expiring_30d || 0)}</b><small>平台给了到期日的包</small></span></div>
    <div class="table-wrap" style="margin-top:10px"><table><thead><tr><th>积分包</th><th>来源</th><th>到期时间</th><th>剩余</th><th>总额</th><th>已用</th><th>状态</th></tr></thead>
      <tbody>${rows || emptyRow(7, '这个账号没有积分包')}</tbody></table></div>`);
}

async function creditsSetChannel(btn) {
  const id = +btn.dataset.id;
  const channel = btn.dataset.channel || '';
  try {
    const r = await withLoading(btn, () => API.updateAccount(id, { channel }));
    toast(`账号「${r.alias}」签到通道已设为「${(r.channel_info && r.channel_info.label) || '自动'}」`);
    creditsClearCaches();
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
    creditsClearCaches();
    await render('credits');
  } catch (err) { toast(err.message, 'err'); }
}

// ---- 账目自检的事件委托（只认 data-audit-*，不影响别的页面）----
// 切范围只重画这一块（不整页重取），重算不弹二次确认（幂等），结果写在条目里。
document.addEventListener('click', e => {
  const el = e.target && e.target.closest ? e.target.closest('[data-audit-act]') : null;
  if (!el || !el.closest('#content')) return;
  const act = el.dataset.auditAct, arg = el.dataset.arg || '';
  if (act === 'range') {
    _crAuditDays = Number(arg) || 1;
    document.querySelectorAll('#cr-audit [data-audit-act="range"]').forEach(b => {
      const on = b.dataset.arg === String(_crAuditDays);
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    loadAudit(false);
    return;
  }
  if (act === 'reload') { loadAudit(true); return; }
  if (act === 'recalc') { auditRunRecalc(el); }
});
