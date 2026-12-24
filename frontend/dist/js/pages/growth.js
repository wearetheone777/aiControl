// 成长任务中心（F125）与旅行巡检（F126）——参考 workbuddy2api-panel 的「任务中心」/「旅行巡检」，
// 但只做「看清楚 + 把已达标 / 待接单的合法操作一键做掉」：aiControl 不伪造任务进度（AGENTS 红线）。
const GROWTH_STATE = {
  claimable: ['ok', '可领奖'], to_accept: ['accent', '待接单'], in_progress: ['orange', '进行中'],
  claimed: ['gray', '已领取'], locked: ['gray', '未解锁'],
};
const GROWTH_SOURCE = { default: '默认', mp: '小程序', level: '等级' };
const TRAVEL_STATE = {
  idle: ['ok', '空闲 · 可派出'], traveling: ['accent', '旅行中'], arrived: ['orange', '已到达 · 可领奖'],
  no_buddy: ['gray', '无 Buddy'],
};
// 成长中心执行记录（action_records）的结果 → 标签色调
const GROWTH_RUN_TONE = {
  ok: 'ok', already: 'ok', failed: 'failed', no_session: 'failed', restricted: 'failed',
  channel_blocked: 'failed', cooldown: 'orange', device_rejected: 'orange', dry_run: 'accent',
};
let _growthDays = 7;

function growthTaskRows(tasks) {
  return (tasks || []).map(t => {
    const [tone, label] = GROWTH_STATE[t.state] || ['gray', t.state || '—'];
    const reward = t.reward_credit ? `+${pfNum(t.reward_credit)} 积分`
      : (t.reward_energy ? `+${pfNum(t.reward_energy)} 能量` : (t.reward_buddy ? 'Buddy' : '—'));
    const prog = t.progress_known ? `${t.current || 0}/${t.target || 0}` : '—';
    return `<tr>
      <td><b>${esc(t.title || t.code)}</b>${t.description ? `<small class="muted" style="display:block">${esc(t.description)}</small>` : ''}
        <small class="muted" style="display:block" data-i18n-skip>${esc(t.code)}</small></td>
      <td class="muted">${esc(GROWTH_SOURCE[t.source] || t.source || '—')}</td>
      <td>${tag(tone, label)}</td>
      <td class="num muted">${esc(prog)}</td>
      <td class="num">${esc(reward)}</td>
      <td class="wrap muted">${esc(t.guidance || '—')}</td>
    </tr>`;
  }).join('');
}

function growthAccountCard(a, travel) {
  const s = a.summary || {};
  const head = `<div class="card-h cr-h"><span class="card-title">${esc(a.alias)}</span>
    <span class="card-hint">#${a.account_id} · WorkBuddy${a.intl ? ' · 国际版' : ''}
      ${a.fetched_at ? ` · 读取于 ${esc((a.fetched_at || '').replace('T', ' '))}` : ''}</span>
    <span class="card-h-actions" style="display:flex;gap:6px;flex-wrap:wrap">
      ${a.ok ? `<span class="chip">可领 ${s.claimable || 0}</span><span class="chip">待接 ${s.to_accept || 0}</span>
        <span class="chip">进行中 ${s.in_progress || 0}</span><span class="chip">已领 ${s.claimed || 0}</span>` : ''}
      <button class="btn sm" type="button" data-act="growth-run-one" data-id="${a.account_id}">${Icon('play', 13)}处理此账号</button>
      <button class="btn sm ghost" type="button" data-act="growth-travel-one" data-id="${a.account_id}">${Icon('refresh', 13)}巡检旅行</button>
    </span></div>`;
  if (!a.ok) {
    return `<div class="card">${head}<div class="card-b"><p class="hint">
      ${Icon('alert', 14)} ${esc(a.error || '任务清单读取失败')}${a.skipped ? '（已跳过）' : ''}</p></div></div>`;
  }
  const rows = growthTaskRows(a.tasks);
  const errs = (a.errors || []).length ? `<p class="hint">${Icon('alert', 14)} 部分渠道读取不完整：${esc((a.errors || []).join('；'))}</p>` : '';
  const t = travel || {};
  const [tone, tlabel] = TRAVEL_STATE[t.state] || ['gray', t.state_text || '状态未知'];
  const travelLine = t.ok === false ? `<p class="hint">${Icon('alert', 14)} 旅行状态：${esc(t.error || '读取失败')}</p>`
    : (t.supported === false ? `<p class="hint"> Buddy 旅行：${esc(t.state_text || '不支持')}</p>`
      : `<p class="hint">Buddy 旅行：${t.has_buddy ? `Buddy「${esc(t.buddy_name || '未命名')}」` : '还没有领养 Buddy'} ·
          ${tag(tone, tlabel)}${t.daily_limit_reached ? ' · 今日名额已用完' : ''}${t.eta ? ' · ' + esc(t.eta) : ''}
          ${t.reward_credit ? ` · 到站可领 +${pfNum(t.reward_credit)}` : ''}</p>`);
  return `<div class="card">${head}<div class="card-b">${errs}${travelLine}
    <div class="table-wrap"><table><thead><tr>
      <th>任务</th><th>来源</th><th>状态</th><th>进度</th><th>奖励</th><th>说明</th>
    </tr></thead><tbody>${rows || emptyRow(6, '这个账号没有下发成长任务')}</tbody></table></div>
    ${growthHistory(a)}
  </div></div>`;
}

// 最近执行记录：来自 action_records 的 growth 动作（今日 + 近 N 天历史，时间列是真实执行时间）
function growthHistory(a) {
  const history = a.history || [];
  const rows = [];
  history.forEach(day => {
    (day.items || []).forEach((it, idx) => rows.push(`<tr>
      <td>${idx === 0 ? `<b>${esc(day.date)}</b>` : ''}</td>
      <td><b data-i18n-skip>${esc(it.name || it.target || '')}</b></td>
      <td>${tag(GROWTH_RUN_TONE[it.result] || 'gray', it.status_label || it.result || '—')}</td>
      <td class="${it.points ? 'qt-plus' : ''}">${it.points ? '+' + it.points : '—'}</td>
      <td>${it.time ? fmtDT(it.time) : '—'}</td>
      <td>${esc(it.message || '')}</td>
    </tr>`));
  });
  const todayCount = (a.runs || []).length;
  return `<div class="tv-hist">
    <div class="growth-hist-h">最近执行记录 <span class="hint">近 ${_growthDays} 天 · 今日 ${todayCount} 项</span></div>
    ${rows.length ? `<div class="table-wrap"><table class="table qt-table"><thead><tr>
      <th>日期</th><th>动作</th><th>结果</th><th>积分</th><th>时间</th><th>说明</th>
    </tr></thead><tbody>${rows.join('')}</tbody></table></div>`
      : `<p class="hint">近 ${_growthDays} 天还没有成长中心执行记录。</p>`}
  </div>`;
}

async function pageGrowth() {
  const [tasks, travel] = await Promise.all([API.growthTasks({ days: _growthDays }), API.growthTravel()]);
  const accounts = tasks.accounts || [];
  const travelMap = new Map((travel.accounts || []).map(x => [x.account_id, x]));
  const totals = accounts.reduce((acc, a) => {
    const s = a.summary || {};
    acc.claimable += s.claimable || 0; acc.to_accept += s.to_accept || 0;
    acc.in_progress += s.in_progress || 0; acc.claimed += s.claimed || 0;
    return acc;
  }, { claimable: 0, to_accept: 0, in_progress: 0, claimed: 0 });

  const head = `<div class="card">
    <div class="card-h cr-h"><span class="card-title">成长任务 · WorkBuddy</span>
      <span class="card-hint">只读扫描每个账号的成长任务清单（默认 + 小程序 + 等级任务）；写操作按「通知与平台 → 成长中心」设置</span>
      <span class="card-h-actions" style="display:flex;gap:6px;flex-wrap:wrap">
        <button class="btn sm ghost" type="button" data-act="growth-refresh">${Icon('refresh', 13)}刷新</button>
        <button class="btn sm" type="button" data-act="growth-run-all">${Icon('play', 13)}一键领取 / 接单（全部）</button>
        <button class="btn sm" type="button" data-act="growth-travel-all">${Icon('sparkles', 13)}旅行巡检（全部）</button></span></div>
    <div class="card-b">
      <div class="qt-bar"><div class="qt-seg">${[[7, '近 7 天'], [14, '近 14 天'], [30, '近 30 天']].map(([d, label]) =>
        `<button class="btn sm ${d === _growthDays ? 'primary' : 'ghost'}" data-act="growth-days" data-arg="${d}">${label}</button>`).join('')}</div></div>
      <p class="hint">和参考实现的区别：workbuddy2api-panel 会用行为事件 / 假对话把 18 个任务「一键完成 17/18」；
        aiControl <b>不伪造任务进度</b>——这里只把已完成待领的奖励领掉、把待接的任务接下；
        其余任务需要你在客户端 / 网页真实完成（列表里标了说明）。旅行巡检只做到站领奖 / 空闲派出，
        领养 Buddy 遵循成长中心「领养 Buddy」子项（默认只查不做）。</p>
      <div class="stats wide">
        ${statCard('账号', 'user', 'accent', accounts.length, 'WorkBuddy 账号（含未启用）')}
        ${statCard('可领奖任务', 'gift', 'ok', totals.claimable, '已完成未领，一键可领')}
        ${statCard('待接单任务', 'tasks', 'accent', totals.to_accept, '未接单，一键可接')}
        ${statCard('进行中任务', 'clock', 'warn', totals.in_progress, `已领 ${totals.claimed} 项`)}
      </div>
    </div>
  </div>`;
  const cards = accounts.length
    ? accounts.map(a => growthAccountCard(a, travelMap.get(a.account_id))).join('')
    : `<div class="card"><div class="card-b">${emptyBlock('还没有 WorkBuddy 账号：先在「账号详情」页添加或从本机客户端导入', 'user')}</div></div>`;
  return { html: `${head}${cards}` };
}

function growthResultModal(title, r) {
  const rows = (r.accounts || []).map(a => {
    const units = (a.results || []).map(u => `<li><b data-i18n-skip>${esc(u.target || u.action || '')}</b> — ${esc(String(u.result || ''))}
      ${u.gained_points ? `（+${pfNum(u.gained_points)} 积分）` : ''}${u.message ? '：' + esc(u.message) : ''}</li>`).join('');
    return `<div class="channel"><div class="row-main"><b data-i18n-skip>${esc(a.alias)}</b>
      <small class="${a.ok ? 'pos' : 'neg'}">${esc(a.message || (a.ok ? '成功' : '失败'))}</small></div>
      ${units ? `<ul class="report-lines">${units}</ul>` : ''}</div>`;
  }).join('');
  openModal(title, rows || '<p class="hint">没有账号需要处理。</p>');
}

async function growthRun(btn, body) {
  if (!confirm('按成长中心设置对账号执行「领取已完成奖励 / 接单 / 活动任务 / 礼包补偿」？\n只领已达标或待接的任务，不伪造任务进度。')) return;
  try {
    const r = await withLoading(btn, () => API.runGrowthTasks(body));
    toast(r.message || '任务处理完成', r.ok ? 'ok' : 'err');
    growthResultModal('成长任务处理结果', r);
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}

async function growthTravelRun(btn, body) {
  if (!confirm('对账号执行旅行巡检：到站领奖、空闲派出（领养 Buddy 按成长中心设置）？')) return;
  try {
    const r = await withLoading(btn, () => API.runGrowthTravel(body));
    toast(r.message || '旅行巡检完成', r.ok ? 'ok' : 'err');
    growthResultModal('旅行巡检结果', r);
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}
