// 任务可视化统一页：WorkBuddy 成长任务 / 千问办公任务 / 小浣熊每日任务 三平台总览 + 各自的详细页签 + 自动编排
// 三个平台各自的详细页面复用原有 pageGrowth / pageQwenTasks / pageXhxTasks，旧路由由 app.js 重定向到对应页签。
let _tvTab = 'overview';
let _tvDays = 7;

const TV_TABS = [
  ['overview', '三平台总览'],
  ['workbuddy', 'WorkBuddy 成长任务'],
  ['qwenwork', '千问办公任务'],
  ['xiaohuanxiong', '小浣熊每日任务'],
  ['auto', '自动化编排'],
];
const TV_DAYS = [[7, '近 7 天'], [14, '近 14 天'], [30, '近 30 天']];
const TV_TONE = {
  done: 'ok', claimable: 'ok', to_accept: 'accent', in_progress: 'orange', claimed: 'gray',
  locked: 'gray', manual: 'warn', failed: 'failed', pending: 'unconfirmed', running: 'running',
  skipped: 'skipped', inactive: 'gray', unsupported: 'gray', dry_run: 'accent',
  cooldown: 'orange', no_session: 'failed', restricted: 'failed', device_rejected: 'orange',
  channel_blocked: 'failed', already: 'ok', ok: 'ok',
};
const tvTag = (status, label) => tag(TV_TONE[status] || 'gray', label || status || '—');
const tvNum = (v, digits = 0) => {
  const n = Number(v);
  if (!Number.isFinite(n)) return '0';
  if (!digits) return String(Math.round(n));
  return n.toFixed(digits).replace(/\.?0+$/, '') || '0';
};
const tvSigned = v => {
  const n = Number(v) || 0;
  return (n > 0 ? '+' : '') + tvNum(n, 4);
};
// 最近一次执行回写：状态 / 时间 / 失败原因（来自 action_records / 任务中心的落库记录）
const tvLastRun = a => {
  const lr = a.last_run;
  if (!lr) return '';
  return `<p class="hint tv-last-run">最近执行：${tvTag(lr.status, lr.status_label)}${lr.time ? ' ' + fmtDT(lr.time) : ''}${lr.name ? ' · ' + esc(lr.name) : ''}${lr.message ? ' · ' + esc(lr.message) : ''}</p>`;
};

function tvTabBar(active) {
  const tabs = TV_TABS.map(([key, label]) =>
    `<button class="btn sm ${key === active ? 'primary' : 'ghost'}" data-act="tv-tab" data-arg="${key}" data-tv-tab="${key}">${label}</button>`).join('');
  const days = active === 'overview'
    ? `<div class="qt-seg" style="margin-left:auto">${TV_DAYS.map(([d, label]) =>
        `<button class="btn sm ${d === _tvDays ? 'primary' : 'ghost'}" data-act="tv-days" data-arg="${d}">${label}</button>`).join('')}</div>`
    : '';
  return `<div class="card tv-tabbar"><div class="card-b"><div class="qt-bar" style="margin:0">
    <div class="qt-seg">${tabs}</div>${days}</div></div></div>`;
}

function tvAccountSummary(p, a) {
  const s = a.summary || {};
  if (p.key === 'workbuddy') {
    return `可领 ${s.claimable || 0} · 待接 ${s.to_accept || 0} · 进行中 ${s.in_progress || 0} · 已领 ${s.claimed || 0}`;
  }
  if (p.key === 'qwenwork') {
    return `今日 ${s.done || 0}/${s.tasks || 0} 完成 · 净得 ${tvSigned(s.net || 0)}`;
  }
  return `今日 ${s.done || 0}/${s.total || 0} 完成 · +${s.today_points || 0} 积分 · 余额 ${s.balance ?? '—'} · 累计打卡 ${s.streak_days || 0} 天`;
}

function tvRunButton(p, a) {
  if (p.key === 'workbuddy') {
    return `<button class="btn sm ghost" data-act="growth-run-one" data-id="${a.id}">处理此账号</button>`;
  }
  if (p.key === 'qwenwork') {
    return `<button class="btn sm ghost" data-act="qt-run" data-id="${a.id}">立即执行</button>`;
  }
  return `<button class="btn sm ghost" data-act="xhx-run" data-id="${a.id}">立即执行</button>`;
}

function tvTaskRows(p, tasks) {
  return (tasks || []).map(t => {
    const launch = p.key === 'xiaohuanxiong' && t.launch_url
      ? `<div><a href="${esc(t.launch_url)}">用桌面端打开今日案例</a></div>` : '';
    const draws = p.key === 'xiaohuanxiong' && Array.isArray(t.draws) && t.draws.length
      ? `<div class="hint">抽奖：${t.draws.map(d => esc(d)).join('、')}</div>` : '';
    const desc = t.description && t.description !== t.name
      ? `<small data-i18n-skip>${esc(t.description)}</small>` : '';
    // 时间列：有真实执行记录来源的显示记录时间；平台清单不带完成时间的明确标「本次读取」，不伪装成完成时间
    const timeCell = parseDateMs(t.time) === null ? '—'
      : (t.time_source === 'fetched'
        ? `<span class="hint" title="平台任务清单不带逐任务完成时间">本次读取</span> ${fmtDT(t.time)}`
        : `<span title="来自本机执行记录">${fmtDT(t.time)}</span>`);
    return `<tr>
      <td><div class="qt-task"><b data-i18n-skip>${esc(t.name)}</b>${desc}</div></td>
      <td>${tvTag(t.status, t.status_label)}</td>
      <td class="${(t.points || t.reward_points) ? 'qt-plus' : ''}">${esc(t.reward_label || ((t.points || t.reward_points) ? '+' + (t.points || t.reward_points) : '—'))}</td>
      <td>${timeCell}</td>
      <td>${esc(t.message || '')}${launch}${draws}</td>
    </tr>`;
  }).join('');
}

function tvPlatformCard(p) {
  const s = p.summary || {};
  let metrics = '';
  if (p.key === 'workbuddy') {
    metrics = `<span class="chip">可领取 ${s.claimable || 0}</span><span class="chip">待接单 ${s.to_accept || 0}</span>
      <span class="chip">进行中 ${s.in_progress || 0}</span><span class="chip">已领取 ${s.claimed || 0}</span>
      <span class="chip">今日执行 ${s.today_done || 0}/${s.today_runs || 0}</span>`;
  } else if (p.key === 'qwenwork') {
    metrics = `<span class="chip">今日完成 ${s.done || 0}/${s.tasks || 0}</span>
      <span class="chip qt-plus">+${tvNum(s.reward || 0)} 积分</span>
      <span class="chip qt-minus">-${tvNum(s.consumed || 0, 4)} 积分</span>
      <span class="chip qt-net">净得 ${tvSigned(s.net || 0)}</span>`;
  } else {
    metrics = `<span class="chip">今日完成 ${s.done || 0}/${s.tasks || 0}</span>
      <span class="chip qt-plus">+${s.points || 0} 积分</span>
      <span class="chip">需人工 ${s.manual || 0}</span><span class="chip">失败 ${s.failed || 0}</span>
      <span class="chip">余额 ${s.balance ?? '—'}</span>`;
  }
  const runBtn = p.key === 'workbuddy'
    ? `<button class="btn sm" data-act="growth-run-all">${Icon('play', 13)}一键领取 / 接单</button>`
    : (p.key === 'qwenwork'
      ? `<button class="btn sm" data-act="qt-run-all">${Icon('play', 13)}全部执行</button>`
      : `<button class="btn sm" data-act="xhx-run-all">${Icon('play', 13)}全部执行</button>`);
  const hist = (p.history || []).slice(0, 7).map(h =>
    `<span class="chip">${esc(String(h.date || '').slice(5))} 完成 ${h.done || 0}${h.manual ? ' · 需人工 ' + h.manual : ''}${h.failed ? ' · 失败 ' + h.failed : ''}${h.points ? ' · +' + h.points : ''}</span>`).join('');
  const LIMIT = 8;
  const accounts = (p.accounts || []).map(a => {
    const tasks = a.tasks || [];
    const shown = tasks.slice(0, LIMIT);
    const emptyText = a.note || (p.key === 'workbuddy' ? '没有读到成长任务（账号未启用或平台读取失败）' : '今天还没有执行记录');
    const rows = shown.length ? tvTaskRows(p, shown) : emptyRow(5, emptyText);
    const more = tasks.length > LIMIT
      ? `<p class="hint">另有 ${tasks.length - LIMIT} 项，点右上角「查看全部」看完整列表</p>` : '';
    const travel = p.key === 'workbuddy' && a.travel && a.travel.state
      ? ` · Buddy 旅行：${esc(a.travel.state_text || a.travel.state)}` : '';
    return `<div class="tv-acct" data-account="${a.id}">
      <div class="tv-acct-h">
        <b data-i18n-skip>${esc(a.alias)}</b>
        ${tag(a.status === 'active' ? 'ok' : 'gray', a.status === 'active' ? '启用中' : '未启用')}
        ${a.edition === 'intl' ? tag('gray', '国际版') : ''}
        <span class="hint">${tvAccountSummary(p, a)}${travel}</span>
        <span class="tv-acct-actions">${a.task_center_supported === false ? '' : tvRunButton(p, a)}</span>
      </div>
      ${tvLastRun(a)}
      ${(a.error || (a.edition === 'intl' && a.note)) ? `<p class="hint">${Icon('alert', 14)} ${esc(a.error || a.note)}</p>` : ''}
      <div class="table-wrap"><table class="table qt-table">
        <thead><tr><th>任务</th><th>状态</th><th>奖励</th><th>时间</th><th>说明</th></tr></thead>
        <tbody>${rows}</tbody>
      </table></div>${more}
    </div>`;
  }).join('');
  return `<div class="card tv-platform" data-platform="${p.key}">
    <div class="card-h cr-h">
      <span class="card-title">${esc(p.name)}</span>
      <span class="card-hint">${p.account_count || 0} 个账号 · 近 ${_tvDays} 天</span>
      <span class="card-h-actions">${runBtn}
        <button class="btn sm ghost" data-act="tv-tab" data-arg="${p.key}">查看全部 →</button></span>
    </div>
    <div class="card-b">
      <div class="tv-metrics">${metrics}</div>
      ${hist ? `<div class="tv-hist">${hist}</div>` : ''}
      ${accounts || emptyBlock('还没有账号', 'user')}
    </div>
  </div>`;
}

// 每日账目自检（只读）：本地流水净额 vs 平台余额变化。reasons / prev_source 走枚举文案，未知值有兜底。
function tvAuditNum(v, digits = 4) {
  if (v === null || v === undefined || v === '') return '—';
  return tvNum(v, digits);
}
function tvAuditSigned(v) {
  if (v === null || v === undefined || v === '') return '—';
  return tvSigned(v);
}
function tvAuditCard(audit) {
  const L = window.AIC_LABELS || {};
  const reasonText = code => (L.auditReasonText ? L.auditReasonText(code) : '其他原因');
  const sourceText = code => (L.auditSourceText ? L.auditSourceText(code) : '其他来源');
  const head = `<span class="card-title">每日账目自检</span>
      <span class="card-hint">本地流水净额与平台余额变化对账（只读）</span>`;
  if (!audit || audit.error || audit.ok === false) {
    const why = (audit && (audit.error || audit.message)) || '未知错误';
    return `<div class="card tv-audit"><div class="card-h">${head}</div><div class="card-b">
      <p class="hint">${Icon('alert', 14)}<span>每日账目自检读取失败：</span><span>${esc(why)}</span>
        <button class="btn sm ghost" data-act="retry-page">重试</button></p></div></div>`;
  }
  const s = audit.summary || {};
  const rows = (audit.accounts || []).map(r => {
    const reasons = (r.reasons || []).map(code => `<span class="chip">${esc(reasonText(code))}</span>`).join(' ');
    return `<tr>
      <td><b data-i18n-skip>${esc(r.alias || ('#' + r.account_id))}</b></td>
      <td>${esc(r.platform || '—')}</td>
      <td class="num">${tvAuditNum(r.today_balance, 0)}</td>
      <td class="num muted">${esc(r.prev_day || '—')}</td>
      <td class="num muted">${tvAuditNum(r.prev_balance, 0)}</td>
      <td>${r.prev_source ? esc(sourceText(r.prev_source)) : '—'}</td>
      <td class="num ${Number(r.platform_delta) < 0 ? 'neg' : (Number(r.platform_delta) > 0 ? 'pos' : 'muted')}">${tvAuditSigned(r.platform_delta)}</td>
      <td class="num">${tvAuditNum(r.local_net, 4)}</td>
      <td class="num muted">${tvAuditNum(r.local_net_ex_adjust, 4)}</td>
      <td class="num ${r.anomaly ? 'neg' : ''}">${tvAuditSigned(r.diff)}</td>
      <td>${reasons || '—'}</td>
    </tr>`;
  }).join('');
  return `<div class="card tv-audit"><div class="card-h">${head}
      <span class="card-h-actions">${tag(s.anomalies ? 'failed' : 'ok', s.anomalies ? '有异常' : '正常')}</span></div>
    <div class="card-b">
      <div class="tv-metrics">
        <span class="chip">检查账号 <b>${s.checked || 0}</b></span>
        <span class="chip">异常 <b>${s.anomalies || 0}</b></span>
        <span class="chip">有平台差额 <b>${s.with_delta || 0}</b></span>
        <span class="chip">阈值 <b>${audit.threshold ?? '—'}</b></span>
        <span class="chip">${esc(audit.date || '')}</span>
      </div>
      ${rows ? `<div class="table-wrap"><table class="table qt-table">
        <thead><tr><th>账号</th><th>平台</th><th>今日余额</th><th>上一快照日</th><th>上一快照</th><th>上一来源</th><th>平台变化</th><th>本地净额</th><th>不含校准</th><th>差额</th><th>原因</th></tr></thead>
        <tbody>${rows}</tbody></table></div>` : `<p class="hint">今天没有账目异常</p>`}
      <p class="hint">口径：本地净额 = 当天积分流水合计；不含校准 = 去掉余额校准（adjust）；平台变化 = 今日余额 - 上一快照余额；差额 = 本地净额 - 平台变化。只读，不改任何数据。</p>
    </div></div>`;
}

async function pageTaskOverview() {
  const [data, audit] = await Promise.all([
    API.taskVisualization(_tvDays),
    API.creditsDailyAudit().catch(err => ({ error: err.message })),
  ]);
  const platforms = data.platforms || [];
  const cards = platforms.map(tvPlatformCard).join('');
  const note = `<div class="card"><div class="card-b"><p class="hint">数据来源：WorkBuddy 成长任务是实时只读扫描——平台任务清单不带逐任务完成时间，能从本机成长中心执行记录回填的显示执行时间，回填不到的时间列标「本次读取」；执行记录来自本地动作流水。千问办公与小浣熊来自各自任务中心的落库记录；千问办公国际版暂不支持任务中心。手动执行 / 重试调用各平台已有的真实执行接口，aiControl 不伪造任务进度。</p></div></div>`;
  return { html: `<div class="qt-page tv-page">${tvAuditCard(audit)}${cards || emptyBlock('没有任务数据', 'tasks')}${note}</div>` };
}

async function pageTasks() {
  const bar = tvTabBar(_tvTab);
  let body = '';
  let after = null;
  if (_tvTab === 'auto') {
    body = await pageTasksAuto();
  } else if (_tvTab === 'workbuddy') {
    const out = await pageGrowth();
    body = typeof out === 'string' ? out : out.html;
    after = out && out.after;
  } else if (_tvTab === 'qwenwork') {
    const out = await pageQwenTasks();
    body = typeof out === 'string' ? out : out.html;
    after = out && out.after;
  } else if (_tvTab === 'xiaohuanxiong') {
    const out = await pageXhxTasks();
    body = typeof out === 'string' ? out : out.html;
    after = out && out.after;
  } else {
    const out = await pageTaskOverview();
    body = out.html;
    after = out.after;
  }
  return { html: `<div class="tv-page">${bar}${body}</div>`, after: () => { if (after) after(); } };
}
