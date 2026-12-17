// 积分中心
let _creditsDays = 30;
const RP_PACKAGE_TYPE = { grant_point: '发放积分', event_bonus: '活动奖励', subscription: '订阅' };
const RP_SOURCE = { login_bonus: '每日签到', daily_login_grant: '每日登录赠送',
  growth_plan_2026_bonus: '成长计划奖励' };
const RP_CHANGE_TYPE = { reward: '奖励', free_grant: '免费发放' };

function rpNum(v) { const n = Number(v); return v === null || v === undefined || v === '' || !Number.isFinite(n) ? null : n; }
function rpFmt(v) { const n = rpNum(v); return n === null ? '—' : String(Math.round(n * 100) / 100); }
function rpDaysLeft(date) {
  if (!date) return null;
  const t = new Date(date + 'T23:59:59').getTime();
  return Number.isFinite(t) ? Math.ceil((t - Date.now()) / 86400000) : null;
}

// 平台真实积分详情（百度搭子等支持平台）：余额 + 积分包 + 消耗 / 发放流水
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
  const maxRows = opts.compact ? 6 : 15;
  const showPkgs = opts.compact ? active.slice(0, 10) : active;
  const pkgRows = showPkgs.map(p => {
    const d = rpDaysLeft(p.expire_at);
    return `<tr>
      <td class="num muted">${esc(p.expire_at || '—')}${d === null ? '' : ` <span class="chip${d <= 7 ? ' red' : d <= 30 ? ' orange' : ''}">${d} 天</span>`}</td>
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
  return `
    <div class="backup-nums">
      <span>可用积分<b>${rpFmt(b.points_exact ?? b.points)}</b><small>平台实时余额（整数显示 ${rpFmt(b.points)}）</small></span>
      <span>总积分 / 已用<b>${rpFmt(b.total)} / ${rpFmt(b.used)}</b><small>${b.is_subscribed ? '订阅账号' : '个人积分包'}</small></span>
      <span>未用完积分包<b>${active.length}</b><small>另有 ${Math.max(0, packages.length - active.length)} 个已用完</small></span>
      <span>近 ${r.days} 天消耗<b>${usage.ok ? rpFmt(usage.consumed_points) : '—'}</b><small>${usage.ok ? usage.total_count + ' 笔' : '读取失败'}</small></span>
      <span>近 ${r.days} 天发放<b>${charge.ok ? charge.total_count + ' 笔' : '—'}</b><small>${charge.ok ? '平台发放记录' : '读取失败'}</small></span>
    </div>
    <div class="section-h" style="margin-top:14px"><span>积分包</span><span class="card-hint">${active.length} 个未用完${active.length > showPkgs.length ? ` · 只显示最早到期的 ${showPkgs.length} 个` : ''}</span></div>
    <div class="table-wrap"><table>
      <thead><tr><th>到期日</th><th>类型</th><th>剩余</th><th>总额</th><th>已用</th><th>状态</th></tr></thead>
      <tbody>${pkgRows || emptyRow(6, '没有未用完的积分包')}</tbody>
    </table></div>
    <div class="section-h" style="margin-top:14px"><span>消耗记录</span><span class="card-hint">${esc(usageMeta)}</span></div>
    ${usage.ok ? `<div class="table-wrap"><table>
      <thead><tr><th>时间</th><th>说明</th><th>变动</th></tr></thead>
      <tbody>${usageRows || emptyRow(3, '这段时间没有消耗记录')}</tbody></table></div>` : ''}
    <div class="section-h" style="margin-top:14px"><span>发放记录</span><span class="card-hint">${esc(chargeMeta)}</span></div>
    ${charge.ok ? `<div class="table-wrap"><table>
      <thead><tr><th>时间</th><th>来源</th><th>类型</th><th>变动</th><th>到期日</th></tr></thead>
      <tbody>${chargeRows || emptyRow(5, '这段时间没有发放记录')}</tbody></table></div>` : ''}
    <p class="hint">数据直接来自平台接口（quota_overview / records/usage / records/charge），只读查询、不消耗积分；抓取于 ${esc(r.fetched_at || '—')}。</p>`;
}

function realPointsCard(a, r) {
  return `<div class="card">
    <div class="card-h"><span class="card-title">平台真实积分 · ${esc(a.alias)}</span>
      <span class="card-hint">${esc(a.platform_name || a.platform)} · 实时读取平台接口</span>
      <span class="card-h-actions" style="display:flex;gap:6px;flex-wrap:wrap">
        ${[7, 30, 90].map(d => `<button class="chip chip-btn${d === _creditsDays ? ' active' : ''}" type="button"
          data-act="credits-days" data-arg="${d}">${d} 天</button>`).join('')}
        <button class="btn sm ghost" type="button" data-act="refresh-credits">${Icon('refresh', 12)}刷新</button>
      </span></div>
    <div class="card-b">${realPointsBody(a, r)}</div>
  </div>`;
}
async function pageCredits() {
  const [ledger, exp, accts] = await Promise.all([API.ledger(), API.expiries(), API.accounts()]);
  const details = await Promise.all((accts || []).map(async a => {
    try { return { a, r: await API.accountPoints(a.id, _creditsDays) }; }
    catch (err) { return { a, r: { ok: false, supported: true, error: err.message } }; }
  }));
  const realCards = details.filter(x => x.r && x.r.supported).map(x => realPointsCard(x.a, x.r)).join('');
  const sum = days => exp.filter(x => x.days_left <= days).reduce((s, x) => s + x.points, 0);
  const notified = exp.filter(x => Object.keys(x.notified_flags || {}).length).length;
  const REASON = { signin: ['accent', '签到'], lottery: ['orange', '抽奖'], task: ['accent', '任务'], expire: ['red', '过期'], adjust: ['gray', '调整'] };
  // 流水说明补全：签到只有平台名，抽奖用 -> 连接奖品
  const noteText = x => !x.note ? '—'
    : x.reason === 'signin' ? `签到奖励 · ${x.note}`
    : x.reason === 'lottery' ? x.note.replace('->', ' · ')
    : x.note;

  const lrows = ledger.map(x => {
    const [cls, name] = REASON[x.reason] || ['gray', x.reason];
    return `<tr>
      <td class="num muted">${fmtDT(x.ts)}</td>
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

  return `
    <div class="stats three">
      ${statCard('30 天内将过期', 'coins', 'warn', sum(30), `${exp.length} 笔`, false)}
      ${statCard('7 天内将过期', 'clock', 'warn', sum(7), `${exp.filter(x => x.days_left <= 7).length} 笔`, sum(7) > 0)}
      ${statCard('已发送提醒', 'bell', 'accent', notified, '同一笔积分只提醒一次', false)}
    </div>
    ${realCards || `<div class="card"><div class="card-b"><p class="hint" style="margin:0">${Icon('coins', 14)} 当前账号里还没有支持「平台真实积分明细」的账号（百度搭子支持余额、积分包、消耗/发放流水）；下面显示的是本地记账流水。</p></div></div>`}
    <div class="card">
      <div class="card-h"><span class="card-title">本地记账流水</span><span class="card-hint">签到 / 抽奖 / 余额校准的本地记录（不是平台逐笔流水） · 最近 500 条</span>
        <span class="card-h-actions"><button class="btn sm" data-act="export-ledger-csv">${Icon('send', 13)}导出 CSV</button></span></div>
      <div class="card-b" style="padding-top:8px"><div class="table-wrap"><table>
        <thead><tr><th>时间</th><th>说明</th><th>类型</th><th>变动</th><th>余额</th></tr></thead>
        <tbody>${lrows || emptyRow(5, '暂无流水')}</tbody>
      </table></div></div>
    </div>
    <div class="card">
      <div class="card-h"><span class="card-title">过期清单</span><span class="card-hint">红色 ≤ 7 天 · 橙色 ≤ 30 天${estimated ? ` · ${estimated} 笔为规则估算` : ''}</span>
        <span class="card-h-actions"><button class="btn sm ghost" data-act="export-checkins-csv">${Icon('send', 13)}导出签到记录 CSV</button></span></div>
      <div class="card-b" style="padding-top:8px"><div class="table-wrap"><table>
        <thead><tr><th>账号</th><th>积分</th><th>过期日</th><th>剩余</th><th>通知</th></tr></thead>
        <tbody>${erows || emptyRow(5, '暂无过期积分')}</tbody>
      </table></div></div>
    </div>`;
}
