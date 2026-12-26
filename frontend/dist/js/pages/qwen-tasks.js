// 千问办公任务中心：每天做了哪些任务、获得 / 消耗 / 净得多少积分、用了哪个模型
let _qtDays = 7;
let _qtAccount = '';

const QT_STATUS = {
  done: ['ok', '已完成'],
  failed: ['failed', '失败'],
  running: ['running', '执行中'],
  pending: ['unconfirmed', '待确认'],
  skipped: ['skipped', '已跳过'],
};
const QT_DAYS = [[7, '近 7 天'], [14, '近 14 天'], [30, '近 30 天']];

function qtNum(v, digits = 4) {
  const n = Number(v);
  if (!Number.isFinite(n)) return '0';
  if (!digits) return String(Math.round(n));
  return n.toFixed(digits).replace(/\.?0+$/, '') || '0';
}
function qtSigned(v) {
  const n = Number(v) || 0;
  return (n > 0 ? '+' : '') + qtNum(n, 4);
}
function qtStatusTag(status) {
  const [tone, label] = QT_STATUS[status] || ['gray', status || '—'];
  return tag(tone, label);
}

async function pageQwenTasks() {
  const data = await API.qwenTaskCenter(_qtDays, _qtAccount || undefined);
  const accounts = data.accounts || [];
  const today = (data.summary && data.summary.today) || {};
  const win = (data.summary && data.summary.window) || {};
  const days = data.groups || [];
  // 每个账号今日完成 / 净得（从今日分组里按 account_id 汇总）
  const todayByAccount = {};
  ((days.find(g => g.date === data.today) || {}).items || []).forEach(it => {
    const s = todayByAccount[it.account_id] || (todayByAccount[it.account_id] = { tasks: 0, done: 0, net: 0 });
    s.tasks += 1;
    if (it.status === 'done') s.done += 1;
    s.net += Number(it.net_points) || 0;
  });
  const stats = `<div class="stats wide">
    ${statCard('今日完成任务', 'tasks', 'ok', today.done || 0, `${today.tasks || 0} 条记录`)}
    ${statCard('今日获得积分', 'coins', 'accent', '+' + qtNum(today.reward || 0, 0), `共 ${data.days} 天 +${qtNum(win.reward || 0, 0)}`)}
    ${statCard('今日消耗积分', 'coins', 'warn', '-' + qtNum(today.consumed || 0), `共 ${data.days} 天 -${qtNum(win.consumed || 0)}`)}
    ${statCard('今日净得积分', 'coins', 'ok', qtSigned(today.net || 0), `共 ${data.days} 天 ${qtSigned(win.net || 0)}`)}
  </div>`;
  // 消耗闸：后端 overview 返回每个账号（或全部账号合计）的每日上限 / 今日已消耗 / 剩余
  const gate = data.consume_gate || {};
  const gateCap = Number(gate.consume_cap) || 0;
  const gateLeft = gate.remaining === null || gate.remaining === undefined ? null : Number(gate.remaining);
  const gateChips = `<div class="tv-metrics qt-gate">
    <span class="chip">每日消耗上限 <b>${gateCap > 0 ? qtNum(gateCap, 4) : '不限'}</b>${gateCap > 0 ? '<span> 积分 / 账号</span>' : ''}</span>
    <span class="chip">今日已消耗 <b>${qtNum(gate.consumed_today, 4)}</b></span>
    ${gateLeft === null ? '' : `<span class="chip">剩余 <b>${qtNum(gateLeft, 4)}</b></span>`}
  </div>`;
  const dayBtns = QT_DAYS.map(([d, label]) =>
    `<button class="btn sm ${d === data.days ? 'primary' : 'ghost'}" data-act="qt-days" data-arg="${d}">${label}</button>`).join('');
  const acctOpts = accounts.map(a =>
    `<option value="${a.id}"${String(a.id) === String(_qtAccount) ? ' selected' : ''}>${esc(a.alias)}</option>`).join('');
  const acctRow = accounts.length
    ? `<div class="qt-accts">${accounts.map(a => {
        const t = todayByAccount[a.id] || { tasks: 0, done: 0, net: 0 };
        const intl = a.task_center_supported === false;
        const body = intl
          ? `<span class="hint">${esc(a.note || '该版本暂不支持任务中心')}</span>`
          : `<span class="hint">今日 ${t.done}/${t.tasks} 完成 · 净得 ${qtSigned(t.net)}</span>
        <button class="btn sm" data-act="qt-run" data-id="${a.id}">立即执行</button>`;
        return `<span class="qt-acct">
        <b data-i18n-skip>${esc(a.alias)}</b>
        ${tag(a.status === 'active' ? 'ok' : 'gray', a.status === 'active' ? '启用中' : '未启用')}
        ${a.edition === 'intl' ? tag('gray', '国际版') : ''}
        ${body}
      </span>`;
      }).join('')}</div>`
    : emptyBlock('还没有千问办公账号', 'user');
  const headCard = `<div class="card">
    <div class="card-h">
      <span class="card-title">千问办公任务中心</span>
      <span class="card-hint">每天最多 3 个任务 · 每个 +30 积分 · 最便宜档位 flash</span>
      <span class="card-h-actions">
        <button class="btn sm primary" data-act="qt-run-all">${Icon('play', 13)}全部执行</button>
        <button class="btn sm" data-act="qwen-browser-import">从浏览器登录态导入</button>
      </span>
    </div>
    <div class="card-b">
      <div class="qt-bar">
        <div class="qt-seg">${dayBtns}</div>
        <select id="qt-account" class="qt-select" aria-label="选择千问办公账号">
          <option value="">全部千问办公账号</option>${acctOpts}
        </select>
      </div>
      <p class="hint">任务中心每天 0 点刷新（官方帮助中心规则：个人版每天最多 3 个任务，每个任务积分以页面为准，当前每个 +30 积分）。</p>
      ${gateChips}
      <p class="hint">自动执行只做净赚任务，用最便宜的模型档位；消耗积分按平台会话账单回读，获得积分按任务完成奖励记录。</p>
      ${acctRow}
    </div>
  </div>`;
  const dayCards = days.map(g => {
    const rows = g.items.map(it => `<tr>
      <td><span data-i18n-skip>${esc(it.account_alias || ('#' + it.account_id))}</span></td>
      <td><div class="qt-task"><b data-i18n-skip>${esc(it.name || it.task_id)}</b>${it.description ? `<small data-i18n-skip>${esc(it.description)}</small>` : ''}</div></td>
      <td>${qtStatusTag(it.status)}</td>
      <td class="qt-plus">+${qtNum(it.reward_points, 0)}</td>
      <td class="qt-minus">-${qtNum(it.consumed_points)}</td>
      <td class="qt-net">${qtSigned(it.net_points)}</td>
      <td><code>${esc(it.model || '—')}</code></td>
      <td>${it.finished_at ? fmtDT(it.finished_at) : (it.started_at ? fmtDT(it.started_at) : '—')}</td>
      <td>${esc(it.message || '')}</td>
    </tr>`).join('');
    return `<div class="card qt-day">
      <div class="card-h">
        <span class="card-title">${esc(g.date)}</span>
        <span class="card-hint">${g.done}/${g.tasks} 完成</span>
        <span class="qt-nums">
          <span class="qt-plus">+${qtNum(g.reward, 0)} 积分</span>
          <span class="qt-minus">-${qtNum(g.consumed)} 积分</span>
          <span class="qt-net">净得 ${qtSigned(g.net)}</span>
        </span>
      </div>
      <div class="card-b qt-day-body">
        <div class="table-wrap"><table class="table qt-table">
          <thead><tr><th>账号</th><th>任务</th><th>状态</th><th>获得积分</th><th>消耗积分</th><th>净得</th><th>模型</th><th>完成时间</th><th>说明</th></tr></thead>
          <tbody>${rows}</tbody>
        </table></div>
      </div>
    </div>`;
  }).join('');
  const emptyCard = days.length ? '' : `<div class="card"><div class="card-b">${emptyBlock('还没有千问办公任务记录', 'tasks')}
    <p class="hint" style="text-align:center">到「任务可视化 → 从模板新建」选「千问办公任务中心」，或点上面的「立即执行」。</p></div></div>`;
  return {
    html: `<div class="qt-page">${stats}${headCard}${dayCards}${emptyCard}</div>`,
    after: () => {
      const sel = document.getElementById('qt-account');
      if (sel) sel.addEventListener('change', () => { _qtAccount = sel.value; render('qwen-tasks'); });
    },
  };
}
