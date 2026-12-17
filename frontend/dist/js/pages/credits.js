// 积分中心：多账号视角 —— 账号选择 → 选中账号的平台真实积分 + 本地记录
let _creditsDays = 30;
let _creditsSel = null;           // 选中的账号 id
let _creditsLedgerAll = false;    // 本地流水：false 只看当前账号，true 看全部账号
let _creditsDetailCache = { days: null, at: 0, map: null };   // 切换账号不重复打平台接口（点「刷新」清空）
const CREDITS_CACHE_MS = 15000;

function creditsRefresh() {
  _creditsDetailCache = { days: null, at: 0, map: null };
  return render('credits');
}
const RP_PACKAGE_TYPE = { grant_point: '发放积分', event_bonus: '活动奖励', subscription: '订阅' };
const RP_SOURCE = { login_bonus: '每日签到', daily_login_grant: '每日登录赠送',
  growth_plan_2026_bonus: '成长计划奖励' };
const RP_CHANGE_TYPE = { reward: '奖励', free_grant: '免费发放' };
const CR_CHANNEL = { http: 'HTTP 接口', rpc: '客户端代发', cdp: '客户端接管', gui: '界面点击', browser: '浏览器' };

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
  return a.today_result ? (map[a.today_result] || a.today_result) : '今日未签到';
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
  const hasPkgs = r.packages_supported === true || r.packages_supported === undefined && packages.length > 0;
  const hasRecords = r.records_supported === true || r.records_supported === undefined;
  const maxRows = opts.compact ? 6 : 15;
  const showPkgs = opts.compact ? active.slice(0, 10) : active;
  const pkgRows = showPkgs.map(p => {
    const d = rpDaysLeft(p.expire_at);
    return `<tr>
      <td class="num muted">${esc(p.expire_at || '—')}${d === null ? '' : ` <span class="chip">${d} 天</span>`}</td>
      <td>${esc(RP_PACKAGE_TYPE[p.package_type] || p.package_type || '—')}${p.product && p.product !== 'dumate' ? `<small class="muted"> · ${esc(p.product)}</small>` : ''}</td>
      <td class="num"><b>${rpFmt(p.left)}</b></td>
      <td class="num muted">${rpFmt(p.total)}</td>
      <td class="num muted">${rpFmt(p.used)}</td>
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
      ${b.total !== null && b.total !== undefined || b.used !== null && b.used !== undefined
        ? `<span>总积分 / 已用<b>${rpFmt(b.total)} / ${rpFmt(b.used)}</b><small>${b.is_subscribed ? '订阅账号' : '平台口径'}</small></span>` : ''}
      ${hasPkgs ? `<span>未用完积分包<b>${active.length}</b><small>另有 ${Math.max(0, packages.length - active.length)} 个已用完</small></span>` : ''}
      ${hasRecords && usage.ok ? `<span>近 ${r.days} 天消耗<b>${rpFmt(usage.consumed_points)}</b><small>${usage.total_count} 笔</small></span>` : ''}
      ${hasRecords && charge.ok ? `<span>近 ${r.days} 天发放<b>${charge.total_count} 笔</b><small>平台发放记录</small></span>` : ''}
    </div>
    ${pkgsSection}
    ${recordsSection}
    <p class="hint">数据直接来自平台接口${hasRecords ? '（quota_overview / records/usage / records/charge）' : '（余额接口）'}，只读查询、不消耗积分；抓取于 ${esc(r.fetched_at || '—')}。</p>`;
}

function creditsAccountChip(x, selectedId) {
  const { a, r } = x;
  const real = r && r.supported && r.ok;
  const pts = real ? rpFmt(r.balance.points_exact ?? r.balance.points) : (a.points_after ?? 0);
  const source = real ? '平台实时' : (a.balance_source === 'snapshot' ? '本地快照' : (a.balance_source === 'ledger' ? '本地记账' : '暂无记录'));
  const status = a.status === 'expired' ? tag('no_session') : a.status === 'restricted' ? tag('restricted')
    : a.status === 'active' ? '' : tag('none', '已停用');
  const today = a.today_result ? tag(a.today_result) : tag('none', '今日未签到');
  return `<button type="button" class="pts-account${a.id === selectedId ? ' active' : ''}"
      data-act="credits-select" data-arg="${a.id}" aria-pressed="${a.id === selectedId}">
    ${avatar(a.alias, a.platform)}
    <span class="pts-account-main">
      <b>${esc(a.alias)}${status}</b>
      <small>${esc(a.platform_name || a.platform)} · #${a.id} · ${esc(crChannelLabel(a))}</small>
    </span>
    <span class="pts-account-value"><b>${pts}</b><small>${source}</small></span>
    ${today}
  </button>`;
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
  return `<div class="card">
    <div class="card-h">
      <span class="card-title">${avatar(a.alias, a.platform)} ${esc(a.alias)} · 积分详情</span>
      <span class="card-hint">${esc(a.platform_name || a.platform)} · 账号 #${a.id} · ${esc(crTodayLabel(a))}</span>
      <span class="card-h-actions" style="display:flex;gap:6px;flex-wrap:wrap">${daysCtl}
        <button class="btn sm ghost" type="button" data-act="refresh-credits">${Icon('refresh', 12)}刷新</button></span>
    </div>
    <div class="card-b">
      <div class="pts-detail-banner">
        <span>${sourceTag}</span>
        <span>账号 <b>${esc(a.alias)}</b>（#${a.id} · ${esc(a.platform_name || a.platform)}）</span>
        <span>签到通道：<b>${esc(crChannelLabel(a))}</b></span>
        <span>平台状态：<b>${esc(a.status)}</b></span>
        ${latest ? `<span>最近成功：<b>${esc(latest.date)}</b>${latest.gained ? `（+${latest.gained}）` : ''}</span>` : ''}
      </div>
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

async function pageCredits() {
  const [ledger, exp, accts] = await Promise.all([API.ledger(), API.expiries(), API.accounts()]);
  const cached = _creditsDetailCache;
  const fresh = cached.map && cached.days === _creditsDays && Date.now() - cached.at < CREDITS_CACHE_MS
    && (accts || []).every(a => cached.map.has(a.id)) && cached.map.size === (accts || []).length;
  let details;
  if (fresh) {
    details = (accts || []).map(a => ({ a, r: cached.map.get(a.id) }));
  } else {
    details = await Promise.all((accts || []).map(async a => {
      try { return { a, r: await API.accountPoints(a.id, _creditsDays) }; }
      catch (err) { return { a, r: { ok: false, supported: true, error: err.message } }; }
    }));
    _creditsDetailCache = { days: _creditsDays, at: Date.now(), map: new Map(details.map(x => [x.a.id, x.r])) };
  }
  const acctMap = new Map((accts || []).map(a => [a.id, a]));
  const byId = new Map(details.map(x => [x.a.id, x]));
  if (_creditsSel === null || !byId.has(_creditsSel)) {
    const preferred = details.find(x => x.r && x.r.ok && x.r.supported) || details[0];
    _creditsSel = preferred ? preferred.a.id : null;
  }
  const selected = byId.get(_creditsSel) || null;
  const chips = details.map(x => creditsAccountChip(x, _creditsSel)).join('');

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
    const acct = a ? `<div class="cell-person">${avatar(a.alias, a.platform)}<div><b>${esc(a.alias)}</b>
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
      <td><div class="cell-person">${avatar(x.alias, x.platform)}<div><b>${esc(x.alias)}</b><small>${esc(x.platform)}</small></div></div></td>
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

  return `
    <div class="stats three">
      ${statCard('30 天内将过期', 'coins', 'warn', sum(30), `${exp.length} 笔`, false)}
      ${statCard('7 天内将过期', 'clock', 'warn', sum(7), `${exp.filter(x => x.days_left <= 7).length} 笔`, sum(7) > 0)}
      ${statCard('已发送提醒', 'bell', 'accent', notified, '同一笔积分只提醒一次', false)}
    </div>
    <div class="card">
      <div class="card-h"><span class="card-title">选择账号</span>
        <span class="card-hint">共 ${details.length} 个账号 · 点账号卡片切换下方积分详情（支持多账号）</span></div>
      <div class="card-b" style="padding-top:10px">
        ${chips ? `<div class="pts-account-grid">${chips}</div>` : emptyBlock('还没有账号：先在「账号详情」页添加账号', 'user')}
      </div>
    </div>
    ${selected ? creditsSelectedCard(selected) : ''}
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
