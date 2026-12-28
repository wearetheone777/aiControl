// 任务可视化：任务列表、新建 / 编辑、执行日志（每个账号每个动作的结果）
const ACTION_NAME = { checkin: '签到', reconcile: '巡检补签', balance_sync: '刷新余额', claim: '领任务奖励', community_checkin: '社区打卡', growth: '成长中心', lottery: '抽奖', qwen_tasks: '千问任务中心', xhx_tasks: '小浣熊每日任务', expire_check: '过期检查', expiry_sync: '积分到期同步' };
const RESULT_NAME = {
  ok: '已完成', already: '无需处理', inactive: '不可用', unsupported: '不支持', cooldown: '稍后重试', failed: '失败',
  no_session: '登录失效', device_rejected: '设备号已用', restricted: '账号受限', channel_blocked: '渠道拦截', no_entry: '未实装', dry_run: '演练',
};
const RUN_NAME = { success: '全部完成', partial: '部分完成', failed: '未完成', running: '运行中' };
const MODE_NAME = { off: '关闭', inspect: '只查不做', auto: '自动执行' };
const MODE_LEVEL = { off: 0, inspect: 1, auto: 2 };
// 成长中心里"只查不做"的子项查到了可做的事、但按设置没有执行：和"本来就没得做"分开显示
// （执行日志里的结果把它放在 detail.actionable，实时进度的事件把它放在顶层）
const inspected = u => u.result === 'already' && !!(u.actionable ?? u.detail?.actionable);
const resultTag = u => tag(inspected(u) ? 'dry_run' : u.result, inspected(u) ? '只查未做' : (RESULT_NAME[u.result] || u.result));
const growthName = key => (_catalog.growth?.items || []).find(i => i.key === key)?.name || key;
// 任务编辑弹窗两次 change 事件之间要记住的状态：各动作原来的平台、已选的成长中心子项
let _form = {};

async function pageTasksAuto() {
  const [tasks, jobs] = await Promise.all([API.tasks(), API.jobs(), getActions(true), getPlatforms()]);
  const list = jobs.jobs || [], report = list.find(j => j.id === 'report');
  const head = jobs.running
    ? `<span class="card-hint"><i class="dot"></i>调度器运行中 · ${list.length - (report ? 1 : 0)} 个任务作业${report ? ` · 日报 ${fmtDT(report.next_run).slice(11)}` : ''}</span>`
    : `<span class="card-hint off"><i class="dot"></i>调度器未启动</span>`;
  // 可重跑的失败任务：按钮与批量都只认后端 /api/tasks 的 rerun.allowed（与接口同一份判定）
  const rerunnableTasks = tasks.filter(t => t.rerun && t.rerun.allowed);
  const body = tasks.map(t => {
    const steps = (t.adapter_actions || []).map(actionChip).join(' ');
    const rr = t.rerun || {};
    const lastBad = t.last_run_summary && t.last_run_summary.status && t.last_run_summary.status !== 'success';
    const rerunChip = rr.allowed
      ? `<button class="btn sm" data-act="rerun-task" data-id="${t.id}" title="按最近一次运行再跑一遍（只重跑有意义的项）">${Icon('refresh', 13)}重新跑</button>`
      : (lastBad ? `<span class="chip" title="${esc(rr.reason || '不可重跑')}">不可重跑</span>` : '');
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
        ${rerunChip}
        <label class="switch" title="${t.enabled ? '停用任务' : '启用任务'}"><input type="checkbox" data-act="toggle" data-id="${t.id}"${t.enabled ? ' checked' : ''}><i></i></label>
        <button class="btn sm" data-act="edit-task" data-id="${t.id}">${Icon('file', 14)}编辑</button>
        <button class="btn sm" data-act="logs" data-id="${t.id}">日志</button>
        <button class="btn sm primary" data-act="run-task" data-id="${t.id}" data-name="${esc(t.name)}">${Icon('play', 13)}立即运行</button>
      </div>
    </div>`;
  }).join('');
  return `<div class="card">
    <div class="card-h"><span class="card-title">自动化任务</span>${head}
      <span class="card-h-actions" style="display:flex;gap:6px">
        ${rerunnableTasks.length ? `<button class="btn sm ghost" data-act="rerun-tasks-all">${Icon('refresh', 13)}重跑可重跑失败（${rerunnableTasks.length}）</button>` : ''}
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

// ---------------------------------------------------------------- 手动补跑（2026-12-28）
// 只给「最近一次运行里有临时失败」的任务（后端 /api/tasks 的 rerun.allowed，与 /rerun 接口同一份判定）。
// 点下去先弹一次确认（目标任务 / 上次运行 / 能不能重跑与原因 / 将做什么），跑完新增一条 kind=rerun 的执行记录。
function taskRerunLines(t) {
  const lr = t.last_run_summary || {};
  const rr = t.rerun || {};
  const last = lr.id
    ? '#' + lr.id + ' · ' + (RUN_NAME[lr.status] || lr.status || '—') + (lr.finished_at ? ' · ' + fmtDT(lr.finished_at) : '')
    : '还没有运行记录';
  return [
    ['目标任务', (t.name || '#' + t.id) + '（#' + t.id + '）'],
    ['上次运行', last],
    ['能不能重跑', rr.allowed ? '可以：上次有临时失败（限流 / 网络 / 平台短暂异常）' : (rr.reason || '不可重跑')],
    ['将做什么', '把任务的动作再跑一遍（当天已有结论的签到会幂等跳过），新增一条执行记录，日志最前面标 [RERUN]'],
    ['不会做的', '不改自动补跑的间隔与截止时间；终态失败、待完成条件、已成功的任务不会被重跑'],
  ];
}
async function rerunTaskConfirm(id) {
  let tasks = [];
  try { tasks = await API.tasks(); } catch (err) { return toast(err.message, 'err'); }
  const t = tasks.find(x => x.id === Number(id));
  if (!t) return toast('任务不存在', 'err');
  if (!(t.rerun && t.rerun.allowed)) return toast((t.rerun && t.rerun.reason) || '这个任务不能重跑', 'err');
  openConfirm(`重新跑任务「${t.name || t.id}」？`, taskRerunLines(t), '重新跑', btn => withLoading(btn, async () => {
    let out = null, err = null;
    try { out = await API.rerunTask(t.id); } catch (e) { err = e; }
    closeModal();
    await render(current);
    if (err) return toast(err.message, 'err');
    toast(out.message || '补跑完成', out.ok ? 'ok' : 'err');
  }));
}
async function rerunTasksAll() {
  let tasks = [];
  try { tasks = await API.tasks(); } catch (err) { return toast(err.message, 'err'); }
  const targets = tasks.filter(t => t.rerun && t.rerun.allowed);
  if (!targets.length) return toast('没有可重跑的失败任务（终态失败与待完成条件不会被重跑）', 'err');
  const names = targets.slice(0, 6).map(t => t.name || '#' + t.id).join('、') + (targets.length > 6 ? ' 等' : '');
  openConfirm(`重跑这 ${targets.length} 个可重跑的失败任务？`, [
    ['目标任务', names],
    ['将做什么', '逐个任务再跑一遍（一次一个），每个任务新增一条执行记录（kind=rerun），结果逐条列出来'],
    ['不会做的', '不改自动补跑策略；不可重跑的任务会被后端再筛一遍，不会被执行'],
  ], '全部重跑', btn => withLoading(btn, async () => {
    let out = null, err = null;
    try { out = await API.rerunBatch(targets.map(t => ({ kind: 'task', id: t.id }))); } catch (e) { err = e; }
    closeModal();
    await render(current);
    if (err) return toast(err.message, 'err');
    openRerunResults(out, '任务补跑结果');
  }));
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

// ---------------------------------------------------------------- 立即执行（实时进度）
// F12 后续：「立即执行」不再等整个任务跑完才出结果，而是走进度弹窗（外壳在 pages/progress.js，和批量签到共用）：
// 走 /api/tasks/{id}/run-stream，每出一条结果画一行。执行本身还是服务端那一条 run_task（和定时、同步接口同一个）。
//
// 行 = 账号 × 动作，按任务的动作顺序排。state：wait 等待中 / run 执行中 / done 已出结果 / skip 没有执行到 /
// unknown 断开时正在跑、结果没收到。成长中心这类一个账号出多条子项的动作：主行是这一组的汇总，每条子项各占一行
// 缩进在下面、不计进进度。结果徽标是 F13 的七态（和账号页、批量签到弹窗同一套文字，事件里带 state_text）；
// 另有两种七态表达不了的，沿用执行日志里的叫法：当天已有结论没再跑的、成长中心「只查未做」的。
// 补跑：outcome 是 pending 的项等任务阶梯补跑；排没排上（过了截止时间 / 次数用完）要等汇总事件才知道，
// 所以「待补跑」「今天不再补跑」的标记在收到 done 之后才落上去。
let _retryPlanned;                 // undefined 还没收到汇总；true 排了补跑；false 今天不再补跑

function taskRow(item, state, r) {
  const account = item.id != null;                 // 不针对单个账号的项（过期检查、未知动作、无匹配账号）没有账号
  const what = item.target ? `${item.action_name}·${item.target_name}` : (item.action_name || item.action);
  const lead = item.sub                           // 子项行：不重复头像和账号，只写这一条是什么
    ? `<div class="row-main"><b>${esc(item.target_name || what)}</b><small>${esc(item.action_name)} · 第 ${item.unit + 1} 项</small></div>`
    : `${avatar(item.alias || what, String(item.key))}
      <div class="row-main"><b${account ? ' data-i18n-skip' : ''}>${esc(item.alias || what)}</b><small>${esc([item.platform ? platformName(item.platform) : '', what].filter(Boolean).join(' · '))}</small></div>`;
  let pts = '';
  if (state === 'done' && !r.skipped && r.gained_points) pts = r.gained_points > 0
    ? `<span class="pts">+${r.gained_points}<small>积分</small></span>` : `<span class="pts danger">${r.gained_points}<small>积分</small></span>`;
  let status;
  if (state === 'wait') status = tag('none', '等待中');
  else if (state === 'run') status = `<span class="tag accent bp-run"><span class="spinner"></span>执行中</span>`;
  else if (state === 'skip') status = tag('none', '未执行');
  else if (state === 'unknown') status = tag('orange', '结果未收到，见执行日志');
  else if (r.skipped) status = `<span class="bp-res">${tag('skipped', '已有结论，未重复执行')}<small>${esc(r.message || '')}</small></span>`;
  else if (r.multi) status = `<span class="bp-res">${tag(r.tone, r.label)}<small>${esc(r.note)}</small></span>`;
  else if (inspected(r)) status = `<span class="bp-res">${tag('dry_run', '只查未做')}<small>${esc(r.message || '')}</small></span>`;
  else {
    // 七态徽标：状态文字以后端 state_text 为准（限流 N 分钟 / 待确认 / 未开窗），限流的挂上到点时间会倒数
    const mark = r.outcome === 'pending' && _retryPlanned !== undefined
      ? `<span class="tp-note${_retryPlanned ? '' : ' off'}">${_retryPlanned ? '待补跑' : '今天不再补跑'}</span>` : '';
    status = `<span class="bp-res">${stateTag({ today_state: r.state, today_state_kind: r.state_kind, today_state_text: r.state_text, today_retry_at: r.retry_at })}${mark}<small title="${esc(r.message || '')}">${esc(r.message || '')}</small></span>`;
  }
  return `<div class="row bp-row tp-row${item.sub ? ' sub' : ''} ${state}">${lead}${pts}${status}</div>`;
}

// 一个账号 × 动作的多条子项收齐后，主行画汇总：徽标取最差的一档，说明里是各档的数量
function groupSummary(group) {
  const list = group.list.filter(Boolean);
  const ok = list.filter(e => e.ok).length;
  const pending = list.filter(e => e.outcome === 'pending').length;
  const failed = list.length - ok - pending;
  const retryText = _retryPlanned === false ? '今天不再补跑' : '待补跑';
  const note = [`共 ${group.units} 项`, `成功 ${ok}`];
  if (pending) note.push(`${retryText} ${pending}`);
  if (failed) note.push(`失败 ${failed}`);
  return { multi: true, label: failed ? '失败' : (pending ? retryText : '已完成'), tone: failed ? 'failed' : (pending ? 'orange' : 'ok'),
    note: note.join(' · '), gained_points: list.reduce((sum, e) => sum + (e.skipped ? 0 : e.gained_points), 0) };
}

// 汇总里"几点补跑"：和同步接口那句话（执行完成：…，N 项将于 HH:MM 补跑）同一个口径
const retryTime = ev => fmtDT(ev.retry_at).slice(11);

let _taskStreamActive = false;      // 任务立即执行流进行中：拦截再次触发（防双击重开中断上一条流）
async function runTaskStream(id, name = '') {
  if (_taskStreamActive) return toast('任务正在执行中，请等在跑的这一次结束', 'err');
  _taskStreamActive = true;
  try {
  const heading = n => (n ? `任务「${n}」 · 立即执行` : '任务 · 立即执行');
  const leftovers = { wait: 'skip', run: 'unknown' };     // 没跑到 / 断开时正在跑的行：收场时标清楚，不留「等待中」「执行中」
  const logsButton = `<button class="btn sm" data-act="logs" data-id="${id}">${Icon('file', 14)}执行日志</button>`;
  const view = openProgress({
    title: heading(name), row: taskRow, label: '任务执行', wide: true, extra: logsButton, stackHead: true, leftovers,
    hint: '逐个账号、逐个动作执行，出一条结果显示一条；账号之间按「错峰」设置等待',
    stopped: v => `已停止：已出结果 ${v.done} 项，后面的没有执行`,
    lost: v => ({ headline: v.done ? `连接中断：已出结果 ${v.done} 项，其余见执行日志` : '连接中断，没有拿到结果',
      toast: `任务执行：连接中断，已出结果 ${v.done} 项` }),
  });
  _retryPlanned = undefined;
  const groups = new Map();                // key → { units, list }：这个账号 × 动作收到的结果（多子项的先攒着）
  const markRetry = () => {                // 汇总事件到了：等补跑的行标上到底还补不补（重画一遍即可）
    groups.forEach((group, key) => {
      if (!group.list.some(e => e && e.outcome === 'pending')) return;
      if (group.units > 1) {
        view.update(key, 'done', groupSummary(group));
        group.list.forEach((e, i) => e && view.update(`${key}#${i}`, 'done', e));
      } else view.update(key, 'done', group.list[0]);
    });
  };
  await view.run(`/api/tasks/${id}/run-stream`, {}, ev => {
    if (ev.type === 'start') {
      if (ev.name) view.title(heading(ev.name));
      view.setRows(ev.queue);                    // 预估队列：先列出「等待中」，实际结果以推上来的为准
      view.tick();
    } else if (ev.type === 'running') {
      if (!view.update(ev.key, 'run')) view.add(ev, 'run', undefined, { beforeIndex: ev.index });
    } else if (ev.type === 'result') {
      const group = groups.get(ev.key) || { units: 1, list: [] };
      group.units = Math.max(group.units, ev.units || 1);
      group.list[ev.unit] = ev;
      groups.set(ev.key, group);
      if (group.units > 1) {                     // 一个账号 × 动作的多条子项：每条各占一行，接在前一条后面，不计进度
        const key = `${ev.key}#${ev.unit}`;
        if (!view.has(key)) {
          view.add({ ...ev, key, sub: true }, 'done', ev,
            { after: ev.unit > 0 ? `${ev.key}#${ev.unit - 1}` : ev.key, uncounted: true });
        }
        if (group.list.filter(Boolean).length >= group.units) {      // 收齐了：主行画这一组的汇总
          const summary = groupSummary(group);
          if (!view.update(ev.key, 'done', summary)) view.add(ev, 'done', summary, { beforeIndex: ev.index });
        }
      } else if (!view.update(ev.key, 'done', ev)) {
        view.add(ev, 'done', ev, { beforeIndex: ev.index });   // 不在预估里的（未知动作、无匹配账号）：按动作顺序插
      }
      view.tick();
    } else if (ev.type === 'done') {
      _retryPlanned = !!ev.retry_at;
      markRetry();
      // 成 / 败 / 待补跑：汇总里的 failed 把等补跑的也算在里头，这里拆开说，三个数不重复
      const counts = [`成功 ${ev.ok}`, `失败 ${ev.failed - ev.pending}`];
      if (ev.pending) counts.push(`待补跑 ${ev.pending}`);
      counts.push(`共 ${ev.total}${ev.skipped ? `（另有 ${ev.skipped} 项当天已有结论，未重复执行）` : ''}`);
      const retry = ev.retry_at ? `${ev.pending} 项将于 ${retryTime(ev)} 补跑`
        : (ev.pending ? `${ev.pending} 项没完成，今天不再补跑` : '');
      const done = `执行完成：${RUN_NAME[ev.status] || ev.status}`;
      view.finish({
        headline: ev.aborted ? `已中止：${counts.join(' · ')}` : [done, ...counts, retry].filter(Boolean).join(' · '),
        toast: ev.aborted ? `任务已中止：成功 ${ev.ok} 失败 ${ev.failed} 共 ${ev.total}`
          : `${done}${ev.retry_at ? `，${ev.pending} 项将于 ${retryTime(ev)} 补跑` : ''}`,
        toastType: ev.status === 'failed' ? 'err' : 'ok', leftovers,
      });
      if (!ev.aborted) view.fill();              // 没轮到的行已标「未执行」：进度条按真正跑了的算到头
    } else if (ev.type === 'busy') {
      view.finish({ headline: ev.message, toast: ev.message, toastType: 'err', extra: '' });
    } else if (ev.type === 'error') {
      view.finish({ headline: `出错：${ev.message}`, toast: ev.message, toastType: 'err', leftovers });
    }
  });
  } finally { _taskStreamActive = false; }
}

// ---------------------------------------------------------------- 执行日志
async function openTaskLogs(id) {
  // 先上加载态，失败给错误态 + 带原因 toast，别静默无反应
  openModal('执行日志', `<div class="empty"><span class="spinner"></span><div>正在读取执行日志…</div></div>`, true);
  let runs, tasks;
  try {
    [runs, tasks] = await Promise.all([API.taskRuns(id), API.tasks()]);
  } catch (err) {
    const why = (err && err.message) || '未知错误';
    openModal('执行日志', emptyBlock('执行日志加载失败：' + why, 'alert')
      + `<div class="cr-empty-actions"><button class="btn sm" type="button" data-act="logs" data-id="${id}">重试</button></div>`, true);
    toast('打开执行日志失败：' + why, 'err');
    return;
  }
  const task = tasks.find(t => t.id === id);
  const body = runs.length ? runs.map((r, i) => {
    const finMs = parseDateMs(r.finished_at), startMs = parseDateMs(r.started_at);
    const secs = (finMs !== null && startMs !== null) ? Math.max(0, (finMs - startMs) / 1000).toFixed(1) : '—';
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
      <td class="wrap">${u.message ? `<span class="clamp3" title="${esc(u.message)}">${esc(u.message)}</span>` : '—'}</td>
    </tr>`;
  }).join('');
  return `<div class="table-wrap"><table>
    <thead><tr><th>账号</th><th>动作</th><th>结果</th><th>积分</th><th>说明</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}
