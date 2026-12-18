// 任务可视化：任务列表、新建 / 编辑、执行日志（每个账号每个动作的结果）
const ACTION_NAME = { checkin: '签到', reconcile: '巡检补签', balance_sync: '刷新余额', claim: '领任务奖励', growth: '成长中心', lottery: '抽奖', expire_check: '过期检查' };
const RESULT_NAME = {
  ok: '已完成', already: '无需处理', inactive: '不可用', unsupported: '不支持', cooldown: '稍后重试', failed: '失败',
  no_session: '登录失效', device_rejected: '设备号已用', restricted: '账号受限', channel_blocked: '渠道拦截', no_entry: '未实装', dry_run: '演练',
};
const RUN_NAME = { success: '全部完成', partial: '部分完成', failed: '未完成', running: '运行中' };
const MODE_NAME = { off: '关闭', inspect: '只查不做', auto: '自动执行' };
const MODE_LEVEL = { off: 0, inspect: 1, auto: 2 };
// 成长中心里"只查不做"的子项查到了可做的事、但按设置没有执行：和"本来就没得做"分开显示
const inspected = u => u.result === 'already' && !!u.detail?.actionable;
const resultTag = u => tag(inspected(u) ? 'dry_run' : u.result, inspected(u) ? '只查未做' : (RESULT_NAME[u.result] || u.result));
const growthName = key => (_catalog.growth?.items || []).find(i => i.key === key)?.name || key;
// 任务编辑弹窗两次 change 事件之间要记住的状态：各动作原来的平台、已选的成长中心子项
let _form = {};

async function pageTasks() {
  const [tasks, jobs] = await Promise.all([API.tasks(), API.jobs(), getActions(true), getPlatforms()]);
  const list = jobs.jobs || [], report = list.find(j => j.id === 'report');
  const head = jobs.running
    ? `<span class="card-hint"><i class="dot"></i>调度器运行中 · ${list.length - (report ? 1 : 0)} 个任务作业${report ? ` · 日报 ${fmtDT(report.next_run).slice(11)}` : ''}</span>`
    : `<span class="card-hint off"><i class="dot"></i>调度器未启动</span>`;
  const body = tasks.map(t => {
    const steps = (t.adapter_actions || []).map(actionChip).join(' ');
    const retry = t.retry_at
      ? `<button class="chip orange" data-act="cancel-retry" data-id="${t.id}" title="取消这次补跑">${Icon('clock', 12)}${fmtDT(t.retry_at)} 补跑 · 取消</button>` : '';
    return `<div class="task">
      <div class="task-main">
        <div class="task-name"><span data-i18n-skip>${esc(t.name)}</span>${tag(t.enabled ? 'ok' : 'gray', t.enabled ? '已启用' : '已停用')}${retry}</div>
        <div class="task-meta"><span class="chip mono">${Icon('clock', 12)}${esc(cronText(t.cron))}</span>${steps}
          <span class="chip" title="被限流、网络不通的项目按这个间隔自动补跑">${Icon('refresh', 12)}${(t.options?.stagger || []).join(' / ')} 分钟后补跑 · ${t.options?.deadline || '22:00'} 截止</span></div>
      </div>
      <div class="task-times">
        <span>上次运行<b>${t.last_run ? fmtDT(t.last_run) : '尚未运行'}</b></span>
        <span>下次运行<b>${t.next_run ? fmtDT(t.next_run) : '—'}</b></span>
      </div>
      <div class="task-actions">
        <label class="switch" title="${t.enabled ? '停用任务' : '启用任务'}"><input type="checkbox" data-act="toggle" data-id="${t.id}"${t.enabled ? ' checked' : ''}><i></i></label>
        <button class="btn sm" data-act="edit-task" data-id="${t.id}">${Icon('file', 14)}编辑</button>
        <button class="btn sm" data-act="logs" data-id="${t.id}">日志</button>
        <button class="btn sm primary" data-act="run-task" data-id="${t.id}">${Icon('play', 13)}立即运行</button>
      </div>
    </div>`;
  }).join('');
  return `<div class="card">
    <div class="card-h"><span class="card-title">自动化任务</span>${head}
      <span class="card-h-actions" style="display:flex;gap:6px">
        <button class="btn sm ghost" data-act="export-task-runs-csv">${Icon('send', 13)}导出日志 CSV</button>
        <button class="btn sm" data-act="new-from-template" title="从内置模板一键创建">${Icon('file', 14)}从模板新建</button>
        <button class="btn primary sm" data-act="new-task">${Icon('tasks', 14)}新建任务</button>
      </span></div>
    <div style="padding-bottom:4px">${body || emptyBlock('还没有任务，点右上角「新建任务」', 'tasks')}</div>
  </div>`;
}

function actionChip(s) {
  const scope = !s.platform || s.platform === 'all' ? '全部账号' : platformName(s.platform);
  const items = s.action === 'growth' && s.options?.items
    ? '（' + Object.entries(s.options.items).map(([key, mode]) => `${growthName(key)}·${MODE_NAME[mode]}`).join('、') + '）' : '';
  return `<span class="chip">${esc(scope)} · ${esc(ACTION_NAME[s.action] || s.action)}${esc(items)}</span>`;
}

// ---------------------------------------------------------------- 新建 / 编辑
async function openTaskEditor(id) {
  const [catalog] = await Promise.all([getActions(true), getPlatforms()]);
  let task = null;
  if (id) {
    task = (await API.tasks()).find(t => t.id === id);
    if (!task) return toast('任务不存在', 'err');
  }
  const acts = task?.adapter_actions || [];
  const scopes = [...new Set(acts.map(a => a.platform || 'all'))];
  const growth = acts.find(a => a.action === 'growth');
  _form = { platforms: Object.fromEntries(acts.map(a => [a.action, a.platform || 'all'])), growth: growth?.options?.items || {} };
  // 各动作的平台不一样的老任务：范围一栏显示"保持原样"，保存时不改动它们
  const scope = !task || scopes.length <= 1 ? (scopes[0] || 'all') : 'mixed';
  const options = task?.options || { stagger: [5, 15, 30, 60], deadline: '22:00' };
  openModal(task ? '编辑任务' : '新建任务', `
    <div id="task-form">
      <label class="field">任务名称<input id="task-name" maxlength="40" value="${esc(task?.name || '')}" placeholder="例如：早间签到"></label>
      <label class="field">运行时间（cron，五段：分 时 日 月 周）
        <span class="cron-row"><input id="task-cron" class="mono" value="${esc(task?.cron || '0 8 * * *')}" spellcheck="false" autocomplete="off">
          <span class="hint" id="task-cron-hint"></span></span></label>
      <fieldset><legend>账号范围与动作</legend>
        <label class="field">账号范围<select id="task-platform">${scopeOptions(scope)}</select></label>
        <div class="check-grid" id="task-actions">${catalog.actions.map(a => actionCheck(a, acts.some(x => x.action === a.key))).join('')}</div>
        <div id="task-growth"></div>
      </fieldset>
      <fieldset><legend>没做完时自动补跑</legend>
        <div class="field-row">
          <label class="field">每隔多久补跑一次（分钟）<input id="task-stagger" value="${esc((options.stagger || []).join(', '))}" placeholder="5, 15, 30, 60"></label>
          <label class="field">当天截止<input id="task-deadline" type="time" value="${esc(options.deadline || '22:00')}"></label>
        </div>
        <p class="hint">被限流、网络不通、服务端异常的项目按上面的间隔各补跑一次，只补当天还没有结论的账号和动作。需要人处理的（登录失效、账号受限、渠道拦截）不补跑。</p>
      </fieldset>
      <div class="form-foot stick">
        <span style="display:flex;align-items:center;gap:14px">
          <label class="check inline"><input type="checkbox" id="task-enabled"${task && !task.enabled ? '' : ' checked'}><span><b>启用这个任务</b></span></label>
          ${task ? `<button class="btn sm ghost danger" data-act="delete-task" data-id="${task.id}">删除任务</button>` : ''}</span>
        <span style="display:flex;gap:8px"><button class="btn" data-act="close-modal">取消</button>
          <button class="btn primary" data-act="save-task" data-id="${task ? task.id : ''}">${Icon('check', 14)}保存</button></span>
      </div>
    </div>`);
  syncCronHint();
  syncTaskEditor();
}

function scopeOptions(selected) {
  const real = _platforms.filter(p => p.real), demo = _platforms.filter(p => !p.real);
  const opt = (value, label) => `<option value="${value}"${value === selected ? ' selected' : ''}>${label}</option>`;
  return opt('all', '全部启用中的账号')
    + (selected === 'mixed' ? opt('mixed', '各动作的平台不同（保持原样）') : '')
    + `<optgroup label="已实装 · 可真实签到">${real.map(p => opt(p.key, p.name)).join('')}</optgroup>`
    + `<optgroup label="其他平台（演示）">${demo.map(p => opt(p.key, `${p.name}（演示）`)).join('')}</optgroup>`;
}

function actionCheck(a, checked) {
  // platforms 为 null 表示不看适配器（抽奖、过期检查），哪个平台都能选
  const support = a.platforms?.length ? ` 目前只有 ${a.platforms.map(platformName).join('、')} 接入。` : '';
  return `<label class="check" data-action="${a.key}"><input type="checkbox" data-role="task-action" value="${a.key}"${checked ? ' checked' : ''}>
    <span><b>${esc(a.name)}</b><small>${esc(a.hint)}${esc(support)}</small></span></label>`;
}

// 范围一变，重新判断哪些动作能勾；成长中心子项跟着"是否勾了成长中心"出现或收起
function syncTaskEditor() {
  const scope = document.getElementById('task-platform')?.value;
  if (!scope) return;
  const isReal = !!_platforms.find(p => p.key === scope)?.real;
  document.querySelectorAll('#task-actions .check').forEach(label => {
    const action = _catalog.actions.find(a => a.key === label.dataset.action);
    // 选了具体的已实装平台却没有这个动作的，勾不了；演示平台走 Mock，每个动作都能试
    const usable = action.scope === 'global' || !isReal || scope === 'all' || scope === 'mixed'
      || !action.platforms || action.platforms.includes(scope);
    const input = label.querySelector('input');
    input.disabled = !usable;
    label.classList.toggle('off', !usable);
    if (!usable) input.checked = false;
  });
  _form.growth = { ..._form.growth, ...readGrowthItems() };
  document.getElementById('task-growth').innerHTML = growthOptions(_form.growth);
}

function growthOptions(selected) {
  if (!document.querySelector('#task-actions input[value=growth]')?.checked) return '';
  return `<div class="growth-items">
    <p class="hint" style="margin-bottom:10px">成长中心子项：留「按设置」就用「通知与平台」里的开关；这里只能把子项关掉或降成只查，不能把只查不做的改成自动。</p>
    <div class="check-grid">${_catalog.growth.items.map(item => `<label class="check"><span><b>${esc(item.name)}${item.irreversible ? tag('orange', '不可逆') : ''}</b>
      <small>设置里是「${MODE_NAME[item.mode]}」</small></span>
      <select data-role="growth-item" data-key="${item.key}" aria-label="${esc(item.name)}">${growthModeOptions(item, selected[item.key])}</select></label>`).join('')}</div></div>`;
}

function growthModeOptions(item, selected) {
  const level = MODE_LEVEL[item.mode];
  // 「按设置」具体是哪一档写在名字下面那行，下拉里不重复，留给名字的宽度才够
  const options = [['', '按设置'], ['off', '关闭']];
  if (level >= 1) options.push(['inspect', '只查不做']);
  if (level >= 2) options.push(['auto', '自动执行']);
  return options.map(([value, label]) => `<option value="${value}"${(selected || '') === value ? ' selected' : ''}>${label}</option>`).join('');
}

function readGrowthItems() {
  const items = {};
  document.querySelectorAll('select[data-role=growth-item]').forEach(s => { if (s.value) items[s.dataset.key] = s.value; });
  return items;
}

// cron 的即时校验：五段、每段的取值和范围。保存时服务端还会再校验一遍
function cronCheck(expr) {
  const parts = String(expr || '').trim().split(/\s+/);
  const range = [[0, 59], [0, 23], [1, 31], [1, 12], [0, 7]];
  if (parts.length !== 5) return { ok: false, text: '要有 5 段：分 时 日 月 周，例如 0 8 * * *' };
  for (let i = 0; i < 5; i++) {
    if (!/^(\*|\d+(?:-\d+)?)(?:\/\d+)?(?:,(\*|\d+(?:-\d+)?)(?:\/\d+)?)*$/.test(parts[i])) return { ok: false, text: `第 ${i + 1} 段「${parts[i]}」不是合法的取值` };
    for (const part of parts[i].split(',')) {
      if (part === '*') continue;
      const [from, to] = part.split('/')[0].split('-').map(Number);
      if (from < range[i][0] || from > range[i][1] || (to !== undefined && (to < range[i][0] || to > range[i][1]))) {
        return { ok: false, text: `第 ${i + 1} 段「${part}」超出范围 ${range[i][0]}–${range[i][1]}` };
      }
    }
  }
  return { ok: true, text: cronText(expr) };
}

function syncCronHint() {
  const input = document.getElementById('task-cron'), hint = document.getElementById('task-cron-hint');
  if (!input || !hint) return;
  const check = cronCheck(input.value);
  hint.textContent = check.ok ? `✓ ${check.text}` : check.text;
  hint.classList.toggle('danger-text', !check.ok);
}

function parseStagger(text) {
  const parts = String(text || '').split(/[,，\s]+/).filter(Boolean);
  if (!parts.length || parts.some(p => !/^\d+$/.test(p) || +p < 1 || +p > 720)) return null;
  return parts.map(Number);
}

async function saveTask(btn) {
  const id = btn.dataset.id;
  const name = document.getElementById('task-name').value.trim();
  if (!name) return toast('请填写任务名称', 'err');
  const cron = document.getElementById('task-cron').value.trim();
  const check = cronCheck(cron);
  if (!check.ok) return toast('运行时间' + check.text, 'err');
  const scope = document.getElementById('task-platform').value;
  const actions = [...document.querySelectorAll('#task-actions input[data-role=task-action]:checked')].map(input => {
    const action = { platform: scope === 'mixed' ? (_form.platforms[input.value] || 'all') : scope, action: input.value };
    if (input.value === 'growth') {
      const items = { ..._form.growth, ...readGrowthItems() };
      if (Object.keys(items).length) action.options = { items };
    }
    return action;
  });
  if (!actions.length) return toast('至少勾选一个动作', 'err');
  const stagger = parseStagger(document.getElementById('task-stagger').value);
  if (!stagger) return toast('补跑间隔要填 1–720 之间的分钟数，多个用逗号分隔', 'err');
  const body = { name, cron, adapter_actions: actions, enabled: document.getElementById('task-enabled').checked,
    options: { stagger, deadline: document.getElementById('task-deadline').value || '22:00' } };
  try {
    await withLoading(btn, () => id ? API.updateTask(+id, body) : API.createTask(body));
    closeModal();
    toast(id ? '任务已保存' : '任务已创建');
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}

// 删除不弹系统确认框（安卓 WebView 里不一定可用）：第一次点变成"再点一次确认"
async function deleteTask(btn) {
  if (!btn.dataset.confirm) {
    btn.dataset.confirm = '1';
    btn.textContent = '再点一次确认删除（连同运行记录）';
    return;
  }
  try {
    await withLoading(btn, () => API.deleteTask(+btn.dataset.id));
    closeModal();
    toast('任务已删除');
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}

async function cancelRetry(btn) {
  try {
    await withLoading(btn, () => API.cancelRetry(+btn.dataset.id));
    toast('已取消补跑');
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}

// ---------------------------------------------------------------- 模板
// 内置模板是预填好的任务：选一个、（可选）换个账号范围就建好了，之后照常编辑
async function openTaskTemplates() {
  let list;
  try { [list] = await Promise.all([API.taskTemplates(), getPlatforms()]); }
  catch (err) { return toast(err.message, 'err'); }
  const rows = list.map(t => `
    <div style="display:flex;align-items:center;gap:16px;padding:13px 0;border-top:1px solid var(--line)">
      <div style="flex:1;min-width:0">
        <div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px"><b data-i18n-skip>${esc(t.name)}</b>
          <span class="chip mono">${Icon('clock', 12)}${esc(cronText(t.cron))}</span></div>
        <div class="hint" style="margin-top:4px">${esc(t.description)}</div>
      </div>
      <button class="btn sm primary" data-act="use-template" data-key="${esc(t.key)}" data-global="${t.global ? '1' : ''}">${Icon('check', 13)}使用</button>
    </div>`).join('');
  // 范围第一项是"按模板默认"：不动就保留模板自带的范围（比如成长中心只给 WorkBuddy 账号跑）
  openModal('从模板新建任务', `
    <label class="field">账号范围<select id="tpl-platform"><option value="">按模板默认范围</option>${scopeOptions('')}</select>
      <span class="hint" style="display:block">只在模板指定的账号范围上生效；「过期检查」对全部账号生效，不受影响。建好后随时可以编辑。</span></label>
    ${rows}
    <div class="form-foot stick"><button class="btn" data-act="close-modal">取消</button></div>`);
}

async function useTemplate(btn) {
  const scope = document.getElementById('tpl-platform')?.value;
  try {
    const task = await withLoading(btn, () => API.createTaskFromTemplate(btn.dataset.key, scope && !btn.dataset.global ? { platform: scope } : {}));
    closeModal();
    toast(`已创建「${task.name}」`);
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}

// ---------------------------------------------------------------- 执行日志
async function openTaskLogs(id) {
  const [runs, tasks] = await Promise.all([API.taskRuns(id), API.tasks()]);
  const task = tasks.find(t => t.id === id);
  const body = runs.length ? runs.map((r, i) => {
    const secs = r.finished_at ? ((new Date(r.finished_at) - new Date(r.started_at)) / 1000).toFixed(1) : '—';
    const retry = r.retry_at ? `<span class="chip orange">${Icon('clock', 12)}${fmtDT(r.retry_at)} 补跑</span>` : '';
    return `<details class="run"${i === 0 ? ' open' : ''}>
      <summary>${tag(r.status, RUN_NAME[r.status])}<b>${r.kind === 'retry' ? `第 ${r.step} 次补跑` : '定时 / 手动运行'}</b>
        <span class="muted num">${fmtDT(r.started_at)} · 耗时 ${secs}s</span>${retry}</summary>
      <div class="run-body">${resultsTable(r.results)}<div class="log">${esc(r.log)}</div></div>
    </details>`;
  }).join('') : emptyBlock('暂无执行日志', 'file');
  openModal(`${task ? task.name : '任务'} · 执行日志`, body, true);
}

function resultsTable(units) {
  if (!units?.length) return '';
  const rows = units.map(u => {
    const label = u.target ? `${ACTION_NAME[u.action] || u.action}·${u.target_name}` : (u.target_name || ACTION_NAME[u.action] || u.action);
    // 当天已有结论、这次没再跑的项目：积分是早先那次拿到的，这里不重复显示
    const points = u.skipped ? '—' : (u.gained_points > 0 ? '+' + u.gained_points : (u.gained_points < 0 ? String(u.gained_points) : '—'));
    return `<tr>
      <td><div class="cell-inline"><b>${esc(u.alias)}</b><small>${esc(platformName(u.platform))}</small></div></td>
      <td>${esc(label)}${u.attempts > 1 ? `<span class="muted" title="当天第 ${u.attempts} 次运行"> ×${u.attempts}</span>` : ''}</td>
      <td>${u.skipped ? tag('skipped', '已有结论，未重复执行') : resultTag(u)}</td>
      <td class="${points.startsWith('+') ? 'pos' : points.startsWith('-') ? 'neg' : 'muted'}">${points}</td>
      <td class="wrap">${esc(u.message)}</td>
    </tr>`;
  }).join('');
  return `<div class="table-wrap"><table>
    <thead><tr><th>账号</th><th>动作</th><th>结果</th><th>积分</th><th>说明</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}
