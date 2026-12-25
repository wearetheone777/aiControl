// 小浣熊每日任务面板：每个账号今日各项任务状态、积分、历史（按天）与手动执行
let _xhxDays = 7;
let _xhxAccount = '';

const XHX_STATUS = {
  done: ['ok', '已完成'],
  manual: ['warn', '需人工'],
  failed: ['err', '失败'],
  skipped: ['gray', '已跳过'],
  pending: ['gray', '未完成'],
};
const XHX_DAYS = [[7, '近 7 天'], [14, '近 14 天'], [30, '近 30 天']];

function xhxStatusTag(status) {
  const [tone, label] = XHX_STATUS[status] || ['gray', status || '—'];
  return tag(tone, label);
}

// 打卡天数口径：platform_checkin 是平台侧累计打卡天数（社区日历 / 资产真值），叫「累计打卡」；
// 没同步过社区记录才退回本机每日积分连续天数（local_daily_points），叫「本机连续打卡」，不冒充平台累计。
function xhxStreakLabel(a) {
  const n = a.streak_days || 0;
  if (a.streak_source === 'platform_checkin') return `累计打卡 ${n} 天`;
  return `本机连续打卡 ${n} 天`;
}

function xhxTaskRows(tasks, accountId) {
  return (tasks || []).map(t => {
    const detail = t.detail || {};
    const launch = detail.launch_url ? `<div><a href="${esc(detail.launch_url)}">用桌面端打开今日案例</a></div>` : '';
    const draws = Array.isArray(detail.draws) && detail.draws.length
      ? `<div class="hint">抽奖：${detail.draws.map(d => esc(d.prize || '')).join('、')}</div>` : '';
    const retry = t.status !== 'done'
      ? `<button class="btn sm ghost" data-act="xhx-run-task" data-id="${accountId}" data-arg="${esc(t.key)}">重试</button>` : '';
    return `<tr>
      <td><div class="qt-task"><b>${esc(t.name)}</b>${t.attempts > 1 ? `<small>第 ${t.attempts} 次尝试</small>` : ''}</div></td>
      <td>${xhxStatusTag(t.status)}</td>
      <td class="qt-plus">${t.points ? '+' + t.points : '—'}</td>
      <td>${t.finished_at ? fmtDT(t.finished_at) : '—'}</td>
      <td>${esc(t.message || '')}${launch}${draws}</td>
      <td>${retry}</td>
    </tr>`;
  }).join('');
}

async function pageXhxTasks() {
  const data = await API.xhxTaskCenter(_xhxDays, _xhxAccount || undefined);
  const accounts = data.accounts || [];
  const today = (data.summary && data.summary.today) || {};
  const win = (data.summary && data.summary.window) || {};
  const groups = data.groups || [];
  const todayGroup = groups.find(g => g.date === data.date) || { accounts: [] };
  const todayByAccount = {};
  (todayGroup.accounts || []).forEach(s => { todayByAccount[s.account_id] = s; });

  const stats = `<div class="stats wide">
    ${statCard('今日完成', 'tasks', 'ok', today.done || 0, `${today.tasks || 0} 项任务 · 需人工 ${today.manual || 0} · 失败 ${today.failed || 0}`)}
    ${statCard('今日获得积分', 'coins', 'accent', '+' + (today.points || 0), `共 ${data.days} 天 +${win.points || 0}`)}
    ${statCard('积分余额合计', 'coins', 'ok', today.balance || 0, `${accounts.length} 个小浣熊账号`)}
    ${statCard('今日待处理', 'alert', (today.manual || today.failed) ? 'warn' : 'ok', (today.manual || 0) + (today.failed || 0), `需人工 ${today.manual || 0} · 失败 ${today.failed || 0}`)}
  </div>`;

  const dayBtns = XHX_DAYS.map(([d, label]) =>
    `<button class="btn sm ${d === data.days ? 'primary' : 'ghost'}" data-act="xhx-days" data-arg="${d}">${label}</button>`).join('');
  const acctOpts = accounts.map(a =>
    `<option value="${a.id}"${String(a.id) === String(_xhxAccount) ? ' selected' : ''}>${esc(a.alias)}</option>`).join('');
  const acctRow = accounts.length
    ? `<div class="qt-accts">${accounts.map(a => `<span class="qt-acct">
        <b data-i18n-skip>${esc(a.alias)}</b>
        ${tag(a.status === 'active' ? 'ok' : 'gray', a.status === 'active' ? '启用中' : '未启用')}
        <span class="hint">今日 +${a.today_points || 0} · 余额 ${a.balance ?? '—'} · ${xhxStreakLabel(a)}</span>
        <button class="btn sm" data-act="xhx-run" data-id="${a.id}">立即执行</button>
      </span>`).join('')}</div>`
    : emptyBlock('还没有办公小浣熊账号', 'user');

  const headCard = `<div class="card">
    <div class="card-h">
      <span class="card-title">小浣熊每日任务</span>
      <span class="card-hint">每日积分 · 社区 21 天打卡 · 新人任务 · 邀请 · 余额</span>
      <button class="btn sm primary" data-act="xhx-run-all">全部执行</button>
    </div>
    <div class="card-b">
      <div class="qt-bar">
        <div class="qt-seg">${dayBtns}</div>
        <select id="xhx-account" class="qt-select" aria-label="选择小浣熊账号">
          <option value="">全部小浣熊账号</option>${acctOpts}
        </select>
      </div>
      <p class="hint">每日积分：每天 00:00 发放，未到账时先走客户端登录发放接口；还没到账就接管官方小浣熊桌面客户端点「领取积分」（滑块验证由客户端自己完成，用完退出客户端），回读已领取才算完成。</p>
      <p class="hint">社区打卡：补签 / 累计奖励 / 转盘自动执行；今日打卡由 aiControl 接管官方桌面客户端点「去打卡」→「发送」，用今日案例真实发首轮生成后计入（不伪造进度）。客户端没装 / 正在运行没开调试端口时才记需人工。</p>
      <p class="hint">定时任务：小浣熊每日任务每天 08:25 自动执行（08:00 全平台签到之后）。</p>
      ${acctRow}
    </div>
  </div>`;

  const acctCards = accounts.map(a => {
    const slot = todayByAccount[a.id] || { tasks: [], points: 0, done: 0, total: 0 };
    const rows = slot.tasks.length ? xhxTaskRows(slot.tasks, a.id)
      : '<tr><td colspan="6" class="hint">今天还没有执行记录，点「立即执行」跑一次</td></tr>';
    return `<div class="card xhx-acct">
      <div class="card-h">
        <span class="card-title" data-i18n-skip>${esc(a.alias)}</span>
        <span class="card-hint">今日 +${a.today_points || 0} 积分 · 余额 ${a.balance ?? '—'} · ${xhxStreakLabel(a)} · 最近 ${a.last_run ? fmtDT(a.last_run) : '—'}</span>
        <button class="btn sm" data-act="xhx-run" data-id="${a.id}">立即执行</button>
      </div>
      <div class="card-b">
        <div class="table-wrap"><table class="table qt-table">
          <thead><tr><th>任务</th><th>状态</th><th>积分</th><th>时间</th><th>说明</th><th>操作</th></tr></thead>
          <tbody>${rows}</tbody>
        </table></div>
      </div>
    </div>`;
  }).join('');

  const dayCards = groups.map(g => {
    const blocks = g.accounts.map(slot => `<div class="card-h" style="padding:0 0 6px">
        <b data-i18n-skip>${esc(slot.alias)}</b>
        <span class="card-hint">${slot.done}/${slot.total} 完成 · 需人工 ${slot.manual} · 失败 ${slot.failed} · +${slot.points} 积分</span>
      </div>
      <div class="table-wrap"><table class="table qt-table">
        <thead><tr><th>任务</th><th>状态</th><th>积分</th><th>时间</th><th>说明</th><th>操作</th></tr></thead>
        <tbody>${xhxTaskRows(slot.tasks, slot.account_id)}</tbody>
      </table></div>`).join('<div style="height:12px"></div>');
    return `<div class="card qt-day">
      <div class="card-h">
        <span class="card-title">${esc(g.date)}</span>
        <span class="card-hint">${g.done}/${g.total} 完成 · 需人工 ${g.manual} · 失败 ${g.failed}</span>
        <span class="qt-nums"><span class="qt-plus">+${g.points} 积分</span></span>
      </div>
      <div class="card-b qt-day-body">${blocks}</div>
    </div>`;
  }).join('');

  const emptyCard = groups.length ? '' : `<div class="card"><div class="card-b">${emptyBlock('还没有小浣熊每日任务记录', 'tasks')}
    <p class="hint" style="text-align:center">点上面的「立即执行」，或等每天 08:25 的「小浣熊每日任务」定时任务。</p></div></div>`;

  return {
    html: `<div class="qt-page">${stats}${headCard}${acctCards}${dayCards}${emptyCard}</div>`,
    after: () => {
      const sel = document.getElementById('xhx-account');
      if (sel) sel.addEventListener('change', () => { _xhxAccount = sel.value; render('xhx-tasks'); });
    },
  };
}
