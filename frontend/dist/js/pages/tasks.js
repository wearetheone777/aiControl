// 任务可视化
const ACTION_NAME = { checkin: '签到', expire_check: '过期检查' };

async function pageTasks() {
  const [tasks, jobs] = await Promise.all([API.tasks(), API.jobs(), getPlatforms()]);
  const head = jobs.running
    ? `<span class="card-hint"><i class="dot"></i>调度器运行中 · ${(jobs.jobs || []).length} 个定时作业</span>`
    : `<span class="card-hint off"><i class="dot"></i>调度器未启动</span>`;
  const body = tasks.map(t => {
    const steps = (t.adapter_actions || []).map(s =>
      `<span class="chip">${esc(s.platform === 'all' ? '全部账号' : platformName(s.platform))} · ${esc(ACTION_NAME[s.action] || s.action)}</span>`).join(' ');
    return `<div class="task">
      <div class="task-main">
        <div class="task-name">${esc(t.name)}${tag(t.enabled ? 'ok' : 'gray', t.enabled ? '启用' : '停用')}</div>
        <div class="task-meta"><span class="chip mono">${Icon('clock', 12)}${esc(cronText(t.cron))}</span>${steps}</div>
      </div>
      <div class="task-times">
        <span>上次运行<b>${t.last_run ? fmtDT(t.last_run) : '尚未运行'}</b></span>
        <span>下次运行<b>${t.next_run ? fmtDT(t.next_run) : '—'}</b></span>
      </div>
      <div class="task-actions">
        <label class="switch" title="${t.enabled ? '停用任务' : '启用任务'}"><input type="checkbox" data-act="toggle" data-id="${t.id}"${t.enabled ? ' checked' : ''}><i></i></label>
        <button class="btn sm" data-act="logs" data-id="${t.id}">${Icon('file', 14)}日志</button>
        <button class="btn sm primary" data-act="run-task" data-id="${t.id}">${Icon('play', 13)}立即运行</button>
      </div>
    </div>`;
  }).join('');
  return `<div class="card">
    <div class="card-h"><span class="card-title">自动化任务</span>${head}</div>
    <div style="padding-bottom:4px">${body || emptyBlock('暂无任务')}</div>
  </div>`;
}

async function openTaskLogs(id) {
  const runs = await API.taskRuns(id);
  const body = runs.length ? runs.map(r => {
    const secs = r.finished_at ? ((new Date(r.finished_at) - new Date(r.started_at)) / 1000).toFixed(1) : '—';
    return `<div class="log-item">
      <div class="log-head">${tag(r.status)}<span class="muted num">${fmtDT(r.started_at)}</span><span class="muted">耗时 ${secs}s</span></div>
      <div class="log">${esc(r.log)}</div>
    </div>`;
  }).join('') : emptyBlock('暂无执行日志', 'file');
  openModal('执行日志', body);
}
