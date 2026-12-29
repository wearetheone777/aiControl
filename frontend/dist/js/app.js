// 应用入口：路由、渲染、事件委托
const PAGES = {
  dashboard: ['总览', '今日签到与积分全景', pageDashboard, true],
  report: ['体检报告', '一键体检：凭据 / 签到 / 账目 / 到期 / 作业 / 通知六类现状，可复制成 Markdown', pageHealthReport],
  diagnostics: ['一键诊断', '凭据 / 签到 / 备份演练 / 作业 / 性能五块合成一条结论，可复制成 Markdown', pageDiagnostics],
  checkins: ['每日签到', '每天每个账号的签到状态、积分、通道与失败原因', pageCheckins, true],
  accounts: ['账号详情', '每个 AI 账号的签到与积分情况', pageAccounts],
  health: ['账号健康', '每个账号一行：凭据状态、最后成功鉴权、近 7 天签到成功率与最近余额', pageHealth],
  credits: ['积分中心', '流水明细与过期预警', pageCredits],
  expiry: ['积分到期', '快过期积分：平台通道、账号、到期时间与紧急度', pageExpiry, true],
  tasks: ['任务可视化', '自动化任务编排与执行记录', pageTasks],
  lottery: ['抽奖面板', '百度搭子官方抽奖转盘', pageLottery],
  growth: ['成长任务', 'WorkBuddy 成长任务清单与旅行巡检', pageGrowth],
  'qwen-tasks': ['千问任务中心', '千问办公任务中心每日任务与积分收支', pageQwenTasks],
  'xhx-tasks': ['小浣熊每日任务', '小浣熊每日任务状态、积分、历史与手动执行', pageXhxTasks],
  gateway: ['API 网关', '账号池的兼容接口、Key 与用量', pageGateway],
  runlog: ['运行日志', '服务端运行日志（写盘前已脱敏）', pageRunlog],
  jobs: ['定时作业', '周期、下次运行、上次结果与连续失败', pageJobs],
  'notify-history': ['通知历史', '按渠道 / 状态 / 时间筛选，未送达可重投', pageNotifyHistory],
  switcher: ['客户端账号', '把本机客户端一键切到指定账号的登录态', pageSwitcher],
  settings: ['通知与平台', '通知通道配置与平台支持清单', pageSettings],
  admin: ['用户与审计', '多用户账号、操作审计与全局设置', pageAdmin],
};
let current = 'dashboard';
let renderSeq = 0;

// 普通模式 / 已登录主界面。多用户未登录时由 showAuthGate 顶掉，不会走到这里。
// 旧页面路由（成长任务 / 千问任务中心 / 小浣熊每日任务）统一并进「任务可视化」的对应页签
const TV_ALIAS = { growth: 'workbuddy', 'qwen-tasks': 'qwenwork', 'xhx-tasks': 'xiaohuanxiong' };
async function render(page) {
  if (!isAppReady()) return;
  if (TV_ALIAS[page]) { _tvTab = TV_ALIAS[page]; page = 'tasks'; }
  if (page === 'admin' && !isAdmin()) page = 'dashboard';
  if (page === 'runlog' && AUTH.mode === 'multi' && !isAdmin()) page = 'dashboard';   // 运行日志多用户下只有管理员能看
  if (page === 'switcher' && AUTH.mode === 'multi' && !isAdmin()) page = 'dashboard';  // 客户端账号切换的接口多用户下全部仅管理员
  current = page;
  const seq = ++renderSeq;
  document.querySelectorAll('.nav-item').forEach(a => a.classList.toggle('active', a.dataset.page === page));
  const [title, sub, fn, withStats] = PAGES[page];
  document.getElementById('page-title').textContent = title;
  document.getElementById('page-sub').textContent = sub;
  const c = document.getElementById('content');
  c.innerHTML = skeleton(withStats);
  try {
    const out = await fn();
    if (seq !== renderSeq) return;
    c.innerHTML = typeof out === 'string' ? out : out.html;
    if (out.after) out.after();
  } catch (err) {
    if (seq !== renderSeq) return;
    c.innerHTML = `<div class="card">${emptyBlock('加载失败：' + err.message, 'alert')}${retryBlock()}</div>`;
  }
}

// P0 批量操作：把勾选的账号 id 发给 /api/accounts/batch，汇总结果并用 toast 报告
// （批量签到不在这里：它走实时进度弹窗，见 accounts.js 的 batchCheckinStream）
let _batchBusy = false;             // 批量请求进行中：互斥，防连点重复提交
async function runBatch(btn, action, extra = {}) {
  const ids = [..._acctSel];
  if (!ids.length) return toast('先勾选账号', 'err');
  if (_batchBusy) return toast('上一批操作还在进行中，请稍候', 'err');
  _batchBusy = true;
  const labels = { probe: '批量测试', enable: '批量启用', disable: '批量停用',
    delete: '移入回收站', group: '设置分组', tags: '设置标签' };
  // 禁用整个批量操作区，而不是只禁用被点的那个按钮：批处理进行中不允许再触发其它批量动作
  const batchBtns = [...document.querySelectorAll('.batch-actions button')];
  batchBtns.forEach(b => { b.disabled = true; });
  try {
    const r = await withLoading(btn, () => API.batchAccounts({ ids, action, ...extra }));
    const okCount = (r.data || []).filter(x => x.ok).length;
    toast(`${labels[action] || action}：完成 ${okCount}/${ids.length}`);
    if (action === 'delete') _acctSel.clear();
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
  finally {
    _batchBusy = false;
    batchBtns.forEach(b => { b.disabled = false; });
  }
}

function openBatchPrompt(title, label, placeholder, onSubmit) {
  openModal(title, `<label class="field">${esc(label)}<input id="batch-value" placeholder="${esc(placeholder)}" maxlength="120"></label>
    <div class="form-foot stick"><button class="btn" data-act="close-modal">取消</button>
      <button class="btn primary" id="batch-ok">${Icon('check', 14)}应用</button></div>`);
  const input = document.getElementById('batch-value');
  const submit = async () => {
    const value = input.value.trim();
    closeModal();
    await onSubmit(value);
  };
  document.getElementById('batch-ok').addEventListener('click', submit);
  input.addEventListener('keydown', e => { if (e.key === 'Enter') submit(); });
  input.focus();
}

// ---- F71 全局搜索（Ctrl+K）：账号 / 任务 / 通知记录 / 网关请求日志 / 任务执行日志
let _backupExport = null;       // F81 导出预览确认后的参数（口令 + 是否包含凭据）
let _searchSeq = 0;
let _searchTimer = null;
let _searchIndex = -1;

const SEARCH_GROUPS = [['accounts', '账号'], ['tasks', '任务'], ['notifications', '通知记录'],
  ['requests', '网关请求'], ['task_logs', '任务执行日志']];
const ACCT_STATUS_TAG = { active: ['ok', '启用'], disabled: ['gray', '停用'],
  expired: ['failed', '登录失效'], restricted: ['failed', '受限'] };

function searchItemHtml(kind, item, q) {
  if (kind === 'accounts') {
    const [tone, label] = ACCT_STATUS_TAG[item.status] || ['gray', item.status];
    const extra = [item.group_name ? '分组 ' + item.group_name : '',
      item.tags && item.tags.length ? '标签 ' + item.tags.join('、') : ''].filter(Boolean).join(' · ');
    return `<div class="gsearch-item" role="option" data-act="gsearch-open" data-kind="account" data-id="${item.id}">
      ${avatar(item.alias, item.platform)}
      <div class="gs-main"><b>${esc(item.alias)}${item.username ? ` <span class="muted">@${esc(item.username)}</span>` : ''}</b>
        <small>${esc(item.platform_name)} · #${item.id}${extra ? ' · ' + esc(extra) : ''}</small></div>
      <span class="gs-side">${tag(tone, label)}</span></div>`;
  }
  if (kind === 'tasks') {
    return `<div class="gsearch-item" role="option" data-act="gsearch-open" data-kind="task" data-id="${item.id}">
      <span class="gs-side">${tag(item.enabled ? 'ok' : 'gray', item.enabled ? '启用' : '停用')}</span>
      <div class="gs-main"><b>${esc(item.name)}</b>
        <small>${esc(cronText(item.cron))}${item.next_run ? ' · 下次 ' + fmtDT(item.next_run) : ''}</small></div>
      <span class="gs-side muted">${Icon('tasks', 14)}</span></div>`;
  }
  if (kind === 'notifications') {
    // 2026-12-28：状态与原因统一走通知历史页那两份（未送达不再显示成「失败」了事，陌生状态码不透出）
    const ev = (typeof EVENT_NAME !== 'undefined' && EVENT_NAME[item.event])
      || (typeof nbEventName === 'function' ? nbEventName(item.event) : item.event) || '通知';
    const why = item.delivered ? '' : (item.reason || item.error || '');
    return `<div class="gsearch-item" role="option" data-act="gsearch-open" data-kind="notification" data-id="${item.id}">
      <div class="gs-main"><b>${esc(item.title || '(无标题)')}</b>
        <small>${esc(ev)} · ${esc(item.channel)}${why ? ' · ' + esc(why) : ''} · ${item.sent_at ? fmtDT(item.sent_at) : (aicText('value_unknown') || '未知')}</small></div>
      <span class="gs-side">${nbStatusTag(item.status)}</span></div>`;
  }
  if (kind === 'requests') {
    const poolName = (typeof POOL_LABEL !== 'undefined' && POOL_LABEL[item.pool]) || item.pool;
    const ok = item.status === 'ok';
    return `<div class="gsearch-item" role="option" data-act="gsearch-open" data-kind="request" data-id="${item.id}"
      data-pool="${esc(item.pool)}" data-model="${esc(item.model)}">
      <div class="gs-main"><b>${esc(poolName)} · ${esc(item.model)}</b>
        <small>${esc(item.account || '未记账号')}${item.code ? ' · ' + esc(item.code) : ''}${item.error ? ' · ' + esc(item.error) : ''} · ${fmtDT(item.ts)}</small></div>
      <span class="gs-side">${tag(ok ? 'ok' : 'failed', ok ? '成功' : '失败')}</span></div>`;
  }
  return `<div class="gsearch-item" role="option" data-act="gsearch-open" data-kind="task_log" data-id="${item.id}" data-task="${item.task_id}">
    <div class="gs-main"><b>${esc(item.task_name)} · ${esc(item.status)}</b>
      <small>${esc(item.snippet)} · ${fmtDT(item.started_at)}</small></div>
    <span class="gs-side muted">${Icon('file', 14)}</span></div>`;
}

function renderSearchResults(data, note) {
  const box = document.getElementById('gsearch-results');
  if (!box) return;
  if (!data) {
    box.innerHTML = `<div class="gsearch-empty">${esc(note || '')}</div>`;
    _searchIndex = -1;
    return;
  }
  const html = SEARCH_GROUPS.map(([key, label]) => {
    const items = data[key] || [];
    if (!items.length) return '';
    const capped = data.counts[key] >= data.limit ? `（最多显示 ${data.limit} 条）` : '';
    return `<div class="gsearch-group"><div class="gsearch-h"><span>${label}</span><small>${items.length} 条${capped}</small></div>
      ${items.map(item => searchItemHtml(key, item, data.q)).join('')}</div>`;
  }).join('');
  box.innerHTML = html || `<div class="gsearch-empty">没有找到和「${esc(data.q)}」匹配的账号、任务、通知或日志</div>`;
  _searchIndex = -1;
}

function setSearchActive(index) {
  const items = [...document.querySelectorAll('#gsearch-results .gsearch-item')];
  if (!items.length) { _searchIndex = -1; return; }
  _searchIndex = Math.max(0, Math.min(items.length - 1, index));
  items.forEach((el, i) => el.classList.toggle('active', i === _searchIndex));
  if (items[_searchIndex].scrollIntoView) items[_searchIndex].scrollIntoView({ block: 'nearest' });
}

async function runGlobalSearch(q) {
  const seq = ++_searchSeq;
  const box = document.getElementById('gsearch-results');
  if (!q) {
    renderSearchResults(null, '输入关键词：账号名 / @用户名 / 平台 / 分组 / 标签 / 任务 / 通知 / 网关模型或错误码 / 任务日志');
    return;
  }
  if (box) box.innerHTML = '<div class="gsearch-empty">搜索中…</div>';
  try {
    const data = await API.search(q);
    if (seq !== _searchSeq) return;
    renderSearchResults(data);
  } catch (err) {
    if (seq !== _searchSeq) return;
    renderSearchResults(null, '搜索失败：' + err.message);
  }
}

function openGlobalSearch() {
  if (!isAppReady()) return;
  const existing = document.getElementById('gsearch-input');
  if (existing) { existing.focus(); existing.select(); return; }
  _searchSeq++;
  clearTimeout(_searchTimer);
  _searchIndex = -1;
  openModal('全局搜索', `<div class="gsearch">
    <div class="gsearch-input">${Icon('search', 16)}
      <input id="gsearch-input" type="search" autocomplete="off" spellcheck="false" maxlength="80"
        placeholder="搜索账号 / @用户名 / 任务 / 通知 / 网关请求 / 任务日志…" aria-label="全局搜索关键词"></div>
    <div id="gsearch-results" role="listbox"></div>
    <div class="gsearch-foot"><span>↑ ↓ 选择 · Enter 打开 · Esc 关闭</span><span>Ctrl / ⌘ + K 随时呼出</span></div>
  </div>`, true);
  renderSearchResults(null, '输入关键词：账号名 / @用户名 / 平台 / 分组 / 标签 / 任务 / 通知 / 网关模型或错误码 / 任务日志');
  const input = document.getElementById('gsearch-input');
  input.addEventListener('input', () => {
    const q = input.value.trim();
    clearTimeout(_searchTimer);
    _searchTimer = setTimeout(() => runGlobalSearch(q), 180);
  });
  input.addEventListener('keydown', e => {
    const items = [...document.querySelectorAll('#gsearch-results .gsearch-item')];
    if (e.key === 'ArrowDown') { e.preventDefault(); if (items.length) setSearchActive(_searchIndex + 1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); if (items.length) setSearchActive(Math.max(0, _searchIndex - 1)); }
    else if (e.key === 'Enter') {
      e.preventDefault();
      const pick = items[_searchIndex >= 0 ? _searchIndex : 0];
      if (pick) pick.click();
    }
  });
  setTimeout(() => input.focus(), 30);
}

async function openSearchResult(data) {
  const kind = data.kind;
  closeModal();
  if (kind === 'account') { await render('accounts'); openAccountDetail(+data.id); return; }
  if (kind === 'task') { _tvTab = 'auto'; await render('tasks'); return; }
  if (kind === 'notification') { await render('settings'); return; }
  if (kind === 'request') {
    _reqFilter = { status: '', pool: data.pool || '', q: data.model || '', days: 0 };
    _reqOffset = 0;
    await render('gateway');
    return;
  }
  if (kind === 'task_log') { _tvTab = 'auto'; await render('tasks'); openTaskLogs(+data.task); return; }
}

// ---- 自动化动作：dry-run 预览 + 显式确认执行 + 结果回写
const RUN_RESULT_TEXT = {
  ok: ['ok', '成功'], already: ['ok', '已完成'], inactive: ['gray', '未启用'],
  unsupported: ['gray', '不支持'], dry_run: ['accent', '演练'], cooldown: ['orange', '稍后重试'],
  failed: ['failed', '失败'], no_session: ['failed', '登录失效'], restricted: ['failed', '账号受限'],
  device_rejected: ['orange', '设备号已用'], channel_blocked: ['failed', '渠道拦截'],
  no_entry: ['gray', '未实装'],
};
const runResultText = r => RUN_RESULT_TEXT[r] || ['gray', r || '—'];

function previewItemRows(p) {
  return (p.accounts || []).map(a => {
    const items = (a.items || []).map(it => {
      // 动作列：消耗闸拦截 / 不划算跳过 用枚举文案（未知 code 落到「其他原因」，不显示原始 code）
      const action = it.will_run ? tag('accent', '将执行')
        : tag('gray', it.blocked_by ? AIC_LABELS.taskCodeText(it.blocked_by)
          : (it.worthwhile === false ? '不划算' : '跳过'));
      const worthwhile = it.worthwhile === undefined || it.worthwhile === null ? '—'
        : (it.worthwhile ? tag('ok', '划算') : tag('gray', '不划算'));
      const net = it.expected_net_points === undefined || it.expected_net_points === null ? '—'
        : ((it.expected_net_points > 0 ? '+' : '') + it.expected_net_points);
      return `<tr>
      <td><b data-i18n-skip>${esc(it.name || it.key || '')}</b>${it.mode ? ` <span class="hint">${esc(it.mode)}</span>` : ''}</td>
      <td>${action}</td>
      <td>${worthwhile}</td>
      <td class="${it.expected_points ? 'qt-plus' : ''}">${it.expected_points ? '+' + it.expected_points : '—'}</td>
      <td class="num ${it.expected_net_points > 0 ? 'qt-plus' : ''}">${net}</td>
      <td>${it.expected_writes ? it.expected_writes + ' 次' : '—'}</td>
      <td>${esc(it.message || '')}${it.risk ? `<div class="hint">${esc(it.risk)}</div>` : ''}</td>
    </tr>`;
    }).join('');
    const hl = (a.highlights || []).map(h => `<li>${esc(h.name || '')}${h.points ? `（+${h.points} 积分）` : ''}</li>`).join('');
    const gate = a.consume_cap === undefined ? ''
      : ` <small class="hint">· <span>每日消耗上限 <b>${a.consume_cap}</b></span> · <span>今日已消耗 <b>${a.consumed_today || 0}</b></span></small>`;
    return `<div class="channel"><div class="row-main"><b data-i18n-skip>${esc(a.alias || ('#' + a.account_id))}</b>
      ${a.will_run ? tag('accent', '将执行') : tag('gray', '跳过')}
      <small class="hint">预计 +${a.expected_points || 0} 积分 · 写请求 ${a.expected_writes || 0} 次</small>${gate}</div>
      ${a.skip_reason ? `<p class="hint">${esc(a.skip_reason)}</p>` : ''}
      ${items ? `<div class="table-wrap"><table class="table qt-table"><thead><tr><th>任务</th><th>动作</th><th>是否划算</th><th>预计积分</th><th>预计净得</th><th>预计写请求</th><th>说明 / 风险</th></tr></thead><tbody>${items}</tbody></table></div>` : ''}
      ${hl ? `<ul class="report-lines">${hl}</ul>` : ''}
      ${(a.warnings || []).map(w => `<p class="hint">${Icon('alert', 14)} ${esc(w)}</p>`).join('')}
    </div>`;
  }).join('');
}

function previewModalHtml(p) {
  const s = p.summary || {};
  return `<div class="tv-preview">
    <p><b>${esc(p.action_name || p.action || '')}</b></p>
    <p class="hint">${esc(p.note || '')}</p>
    <div class="tv-metrics">
      <span class="chip">账号 ${s.accounts || 0}（将执行 ${s.runnable || 0}）</span>
      <span class="chip">将执行 ${s.will_run || 0} 项</span>
      <span class="chip qt-plus">预计 +${s.expected_points || 0} 积分</span>
      <span class="chip">预计写请求 ${s.expected_writes || 0} 次</span>
    </div>
    ${p.impact ? `<p><b>影响范围：</b>${esc(p.impact)}</p>` : ''}
    ${p.expected_consumption ? `<p class="hint">预计消耗：${esc(p.expected_consumption)}</p>` : ''}
    ${(p.risks || []).length ? `<div class="tv-risks"><b>风险提示：</b><ul class="report-lines">${p.risks.map(r => `<li>${esc(r)}</li>`).join('')}</ul></div>` : ''}
    ${previewItemRows(p) || '<p class="hint">没有需要执行的账号。</p>'}
    <div class="form-foot stick"><button class="btn ghost" type="button" data-act="preview-cancel">取消</button>
      <button class="btn primary" type="button" data-act="preview-confirm">确认执行</button></div>
  </div>`;
}

let _pendingAutomation = null;
let _confirmBusy = false;           // 预览确认中的互斥：连点只执行一遍

function automationResultModal(title, r) {
  const units = Array.isArray(r.data) ? r.data
    : (r.accounts || []).flatMap(a => (a.results || []).map(u => ({
      ...u, alias: a.alias, account_id: a.account_id, message: u.message || a.message || '' })));
  const rows = units.map(u => {
    // 任务结果 code：consume_cap / not_worthwhile 是「未执行」而不是「未启用」，主标签直接用 code 文案；
    // 其它已知 code 以副提示显示，未知 code 落到「其他原因」，不把原始 code 直接露给用户
    const gateCode = u.code === 'consume_cap' || u.code === 'not_worthwhile';
    const [tone, label] = gateCode
      ? [u.code === 'consume_cap' ? 'orange' : 'gray', AIC_LABELS.taskCodeText(u.code)]
      : runResultText(u.result || u.status);
    const codeText = u.code && !gateCode ? AIC_LABELS.taskCodeText(u.code) : '';
    const codeHint = codeText && codeText !== '其他原因' ? `<div class="hint">${esc(codeText)}</div>` : '';
    return `<tr>
      <td><span data-i18n-skip>${esc(u.alias || ('#' + (u.account_id || '')))}</span></td>
      <td><b data-i18n-skip>${esc(u.target_name || u.name || u.target || u.action || '')}</b></td>
      <td>${tag(tone, label)}${codeHint}</td>
      <td class="${u.gained_points ? 'qt-plus' : ''}">${u.gained_points ? '+' + u.gained_points : '—'}</td>
      <td>${esc(u.message || '')}</td>
    </tr>`;
  }).join('');
  const body = `<p>${esc(r.message || '')}</p>${units.length ? `<div class="table-wrap"><table class="table qt-table"><thead><tr>
    <th>账号</th><th>任务 / 动作</th><th>结果</th><th>积分</th><th>说明 / 失败原因</th></tr></thead><tbody>${rows}</tbody></table></div>`
    : '<p class="hint">没有执行结果。</p>'}`;
  openModal(title, body, true);
}

// 先请求 dry-run 预览弹窗；用户点「确认执行」后才真正执行并把结果回写页面
async function previewAndRun(btn, { preview, execute, title, resultTitle, onDone }) {
  return withLoading(btn, async () => {
    let p;
    try { p = await preview(); } catch (err) { toast(err.message, 'err'); return; }
    if (!p || !p.dry_run) { toast('预览接口没有返回 dry-run 结果', 'err'); return; }
    _pendingAutomation = async () => {
      const r = await execute();
      closeModal();
      toast(r.message || '已执行', r.ok === false ? 'err' : 'ok');
      if (onDone) await onDone(r); else await render(current);
      automationResultModal(resultTitle || title || '执行结果', r);
    };
    openModal(title || '执行前预览', previewModalHtml(p), true);
  });
}

const ACT = {
  // 第五轮：错误态里的「重试」——重画当前页（各页的加载失败区块都挂这个动作）
  'retry-page': () => render(current),
  'preview-cancel': () => { _pendingAutomation = null; closeModal(); },
  'preview-confirm': el => {
    const fn = _pendingAutomation;
    if (!fn) return closeModal();
    if (_confirmBusy) return toast('正在执行，请稍候', 'err');   // 连点两次只执行一遍
    _confirmBusy = true;
    return withLoading(el, async () => {
      try { await fn(); _pendingAutomation = null; }
      catch (err) { toast(err.message, 'err'); }
      finally { _confirmBusy = false; }
    });
  },
  go: el => render(el.dataset.arg),
  detail: el => openAccountDetail(+el.dataset.id),
  // 首页凭据告警条（2026-12-29）：点开即把这批未读标成已读；单行「已读」只点掉那一条；
  // 「全部标为已读」清完就把整块收掉。角标就地更新，不整页重绘（展开的清单不该自己跳没了）。
  'cred-alert-open': el => credAlertMarkAllRead(el, false),
  // 告警一键处理（2026-12-29）：主 / 次按钮把人送到该类型的入口（重登向导 / 凭据编辑器 / 签到页 / 作业页），
  // 同时把「试过什么」记到后端并只读重查；已解决的那条当场收掉。写操作仍由用户或页内显式按钮完成。
  'cred-alert-act': el => withLoading(el, () => credAlertAct(el)),
  'cred-alert-read': el => withLoading(el, () => credAlertReadOne(el)),
  'cred-alerts-read-all': el => withLoading(el, () => credAlertMarkAllRead(el, true)),
  // 账号健康：切排序（带 sort 重新取，排序只由后端算一份）/ 刷新 / 点行去账号详情
  'health-sort': el => { healthSetSort(el.dataset.arg); return render('health'); },
  'health-refresh': () => { hlthRefresh(); return render('health'); },
  'health-open': el => healthOpen(el.dataset.id),
  // 账号健康页的凭据健康周报：点开才取数（折起来不白打一次）/ 切本周与上周 / 刷新 / 复制 Markdown / 收起
  'weekly-open': () => { weeklyOpen(true); return render('health'); },
  'weekly-close': () => { weeklyOpen(false); return render('health'); },
  'weekly-week': el => { weeklySetWeek(el.dataset.arg); return render('health'); },
  'weekly-archive': el => { weeklySetArchive(el.dataset.arg); return render('health'); },
  'weekly-refresh': el => withLoading(el, async () => { weeklyRefresh(); await render('health'); }),
  'weekly-copy': el => withLoading(el, () => weeklyCopyMarkdown()),
  // 体检报告：切窗口（窗口变了就重新聚合）/ 切视图（用同一份结果，不重取）/ 重新体检 / 复制 Markdown
  'rpt-days': el => { rptSetDays(el.dataset.arg); return render(current); },
  'rpt-view': el => { rptSetView(el.dataset.arg); return render(current); },
  'rpt-refresh': el => withLoading(el, async () => { rptRefresh(); await render(current); }),
  'rpt-copy': el => withLoading(el, () => rptCopyReport()),
  // 一键诊断（2026-12-29）：切窗口 / 重新诊断（丢掉缓存重跑五块）/ 复制 Markdown（与 CLI 同一份文本）
  'doc-open': () => render('diagnostics'),          // 总览「今日健康摘要」卡头的快捷入口
  'doc-days': el => { docSetDays(el.dataset.arg); return render(current); },
  'doc-refresh': el => withLoading(el, async () => { docRefresh(); await render(current); }),
  'doc-copy': el => withLoading(el, () => docCopyMarkdown()),
  logs: el => openTaskLogs(+el.dataset.id),
  // 账号详情里的余额趋势切换 7 / 14 / 30 天
  'trend-days': el => {
    document.querySelectorAll('#modal-root [data-act=trend-days]')
      .forEach(b => b.classList.toggle('active', b === el));
    drawBalanceTrend(+el.dataset.id, +el.dataset.days);
  },
  'add-account': () => openAddAccount(),
  // 自定义平台
  'new-platform': () => openPlatformEditor(''),
  'edit-platform': el => openPlatformEditor(el.dataset.arg),
  'test-platform': el => openPlatformTest(el.dataset.arg),
  'run-platform-test': el => runPlatformTest(el),
  'pf-save': el => savePlatform(el),
  // F02 补：本地抓包代理（在新建自定义平台弹窗里）
  'cap-toggle': el => toggleCapture(el),
  'cap-refresh': () => refreshCaptureBox(),
  'cap-clear': () => clearCapture(),
  'cap-ca': () => downloadCaptureCa(),
  'cap-draft': () => draftFromCapture(),
  'pf-add-field': () => {
    const box = document.getElementById('pf-fields');
    box.insertAdjacentHTML('beforeend', platformFieldRow());
    box.lastElementChild.querySelector('[data-fk]').focus();
  },
  'pf-del-field': el => {
    const rows = document.querySelectorAll('#pf-fields [data-field-row]');
    if (rows.length > 1) el.closest('[data-field-row]').remove();
    else toast('至少要留一个凭据字段', 'err');
  },
  'del-platform': el => {
    if (!confirm(`删除自定义平台「${el.dataset.name}」？该平台的账号要先删掉。`)) return;
    return withLoading(el, async () => {
      try { await API.deletePlatform(el.dataset.arg); await getPlatforms(true); toast('已删除'); await render(current); }
      catch (err) { toast(err.message, 'err'); }
    });
  },
  'new-proxy': () => openProxyEditor(),
  'import-proxies': () => openProxyImport(),
  'submit-proxy-import': el => importProxies(el),
  'save-proxy': el => saveProxy(el),
  'test-proxy': el => testProxy(el),
  'toggle-proxy': el => toggleProxy(el),
  'delete-proxy': el => deleteProxy(el),
  // F42 补 关联冷却时长（按出口分组避让多久），在「出站代理池」卡片里单独保存
  'save-proxy-cooldown': el => saveProxyCooldown(el),
  // F43 补 HTTPDNS（DoH）设置，单独保存（整台设备的设置）
  'save-httpdns': el => saveHttpdns(el),
  // P14 数据导出：积分流水 / 签到记录 CSV（不含凭据）
  'export-ledger-csv': el => withLoading(el, async () => {
    try {
      const p = creditsLedgerCsvParams();
      const text = await API.ledgerCsv(p.account_id, p.days);
      downloadText('aicontrol-ledger-' + fmtDate(Date.now()) + '.csv', text);
      toast(`流水已导出（${p.account_id ? '账号 #' + p.account_id : '全部账号'} · ${p.days ? '近 ' + p.days + ' 天' : '全部时间'}）`);
    } catch (err) { toast(err.message, 'err'); }
  }),
  'export-checkins-csv': el => withLoading(el, async () => {
    try {
      const text = await API.checkinsCsv();
      downloadText('aicontrol-checkins-' + fmtDate(Date.now()) + '.csv', text);
      toast('签到记录已导出');
    } catch (err) { toast(err.message, 'err'); }
  }),
  // P1 数据导出：账号清单 / 任务运行日志 CSV（不含凭据）
  'export-accounts-csv': el => withLoading(el, async () => {
    try {
      const text = await API.accountsCsv();
      downloadText('aicontrol-accounts-' + fmtDate(Date.now()) + '.csv', text);
      toast('账号清单已导出');
    } catch (err) { toast(err.message, 'err'); }
  }),
  'export-task-runs-csv': el => withLoading(el, async () => {
    try {
      const text = await API.taskRunsCsv();
      downloadText('aicontrol-task-runs-' + fmtDate(Date.now()) + '.csv', text);
      toast('任务运行日志已导出');
    } catch (err) { toast(err.message, 'err'); }
  }),
  // 真实积分详情：切换最近 N 天 / 重新读取平台数据
  'credits-days': el => { _creditsDays = +el.dataset.arg || 30; render(current); },
  'credits-select': el => { _creditsSel = +el.dataset.arg; _creditsLedgerLimit = CREDITS_LEDGER_PAGE; render(current); },
  'credits-channel-tab': el => { _creditsChannel = el.dataset.arg || 'all'; render(current); },
  'credits-ledger-scope': el => { _creditsLedgerAll = el.dataset.arg === 'all'; _creditsLedgerLimit = CREDITS_LEDGER_PAGE; render(current); },
  // 积分中心改版：余额趋势窗口 / 范围、到期日历展开、本地流水筛选与分页
  'credits-trend-days': el => { _creditsTrendDays = +el.dataset.arg || 30; render(current); },
  'credits-trend-scope': el => { _creditsTrendScope = el.dataset.arg === 'one' ? 'one' : 'all'; render(current); },
  // F133 积分进出窗口：一天以内按小时 / 7·14·30 天按天
  'credits-flow-days': el => { _creditsFlowDays = el.dataset.arg || 'today'; render(current); },
  // 30 天趋势区（余额 / 签到成功率 / 到期积分）：三指标切换、窗口 7/14/30、合计 / 按账号 / 按平台
  'trends-metric': el => { _trendsMetric = el.dataset.arg || 'balance'; _trendsGroup = ''; render(current); },
  'trends-days': el => { _trendsDays = +el.dataset.arg || 30; render(current); },
  'trends-group': el => { _trendsGroup = el.dataset.arg || ''; render(current); },
  'credits-ecal-day': el => {
    const off = +el.dataset.arg;
    _creditsEcalDay = _creditsEcalDay === off ? null : off;
    render(current);
  },
  'credits-ledger-type': el => { _creditsLedgerType = el.dataset.arg || 'all'; _creditsLedgerLimit = CREDITS_LEDGER_PAGE; render(current); },
  'credits-ledger-time': el => { _creditsLedgerTime = el.dataset.arg || 'all'; _creditsLedgerLimit = CREDITS_LEDGER_PAGE; render(current); },
  'credits-ledger-more': () => { _creditsLedgerLimit += CREDITS_LEDGER_PAGE; render(current); },
  'credits-set-channel': el => creditsSetChannel(el),
  'credits-rename': el => creditsRename(el),
  'credits-rename-save': el => creditsSaveAlias(el),
  'refresh-credits': () => creditsRefresh(),
  // 任务可视化：三平台页签切换 / 总览天数，以及三个平台各自的执行入口
  'tv-tab': el => { _tvTab = el.dataset.arg || 'overview'; render('tasks'); },
  'tv-days': el => { _tvDays = +el.dataset.arg || 7; render('tasks'); },
  // 千问办公任务中心：切换天数 / 立即执行 / 全部执行（真实发起任务，会消耗少量积分）
  'qt-days': el => { _qtDays = +el.dataset.arg || 7; render(current); },
  'qt-run': el => {
    const id = +el.dataset.id;
    return previewAndRun(el, {
      preview: () => API.qwenTaskCenterRun(id, true),
      execute: () => API.qwenTaskCenterRun(id),
    });
  },
  'qt-run-all': el => previewAndRun(el, {
    preview: () => API.qwenTaskCenterRunAll(true),
    execute: () => API.qwenTaskCenterRunAll(),
  }),
  // 小浣熊每日任务：切换天数 / 单账号执行 / 单项重试 / 全部执行（先预览，确认后真实领取每日积分与社区转盘）
  'xhx-days': el => { _xhxDays = +el.dataset.arg || 7; render(current); },
  'xhx-run': el => {
    const id = +el.dataset.id;
    return previewAndRun(el, {
      preview: () => API.xhxTaskCenterRun(id, null, true),
      execute: () => API.xhxTaskCenterRun(id),
    });
  },
  'xhx-run-task': el => {
    const id = +el.dataset.id;
    const task = el.dataset.arg;
    return previewAndRun(el, {
      preview: () => API.xhxTaskCenterRun(id, [task], true),
      execute: () => API.xhxTaskCenterRun(id, [task]),
    });
  },
  'xhx-run-all': el => previewAndRun(el, {
    preview: () => API.xhxTaskCenterRun(null, null, true),
    execute: () => API.xhxTaskCenterRun(),
  }),
  // 自动备份（P14）：立即备份 / 从自动备份还原
  // P14 账号筛选：状态 chip 与搜索框
  'filter-accounts': el => { _acctFilter = el.dataset.arg || 'all'; render(current); },
  // F67 账号列表视图切换：表格 / 卡片，偏好存 localStorage
  'acct-view': el => {
    _acctView = el.dataset.arg === 'cards' ? 'cards' : 'table';
    try { localStorage.setItem('aic_acct_view', _acctView); } catch (e) {}
    render(current);
  },
  'clear-account-filter': () => { _acctQuery = ''; _acctFilter = 'all'; _acctGroup = ''; _acctTag = ''; _acctEdition = ''; _acctChannelFilter = ''; _acctPlatform = ''; render(current); },
  // P0 批量操作：对勾选的账号执行 checkin / probe / enable / disable / delete / group / tags
  'batch-clear': () => { _acctSel.clear(); render(current); },
  // F12：批量签到走实时进度弹窗（逐个账号出结果），其余批量操作仍是一次请求
  'batch-checkin': () => {
    const ids = [..._acctSel];
    if (!ids.length) return toast('先勾选账号', 'err');
    return batchCheckinStream(ids);
  },
  'batch-probe': el => runBatch(el, 'probe'),
  'batch-enable': el => {
    if (!_acctSel.size) return toast('先勾选要启用的账号', 'err');
    if (!confirm(`启用选中的 ${_acctSel.size} 个账号？启用后它们会进入定时签到与批量操作范围。`)) return;
    return runBatch(el, 'enable');
  },
  'batch-disable': el => {
    if (!_acctSel.size) return toast('先勾选要停用的账号', 'err');
    if (!confirm(`停用选中的 ${_acctSel.size} 个账号？停用后定时签到与批量操作都会跳过它们（记录保留，可再启用）。`)) return;
    return runBatch(el, 'disable');
  },
  'batch-delete': el => {
    if (!_acctSel.size) return toast('先勾选要删除的账号', 'err');
    if (!confirm(`把选中的 ${_acctSel.size} 个账号移入回收站？回收站保留 30 天，期间可恢复；到期后自动彻底删除。`)) return;
    runBatch(el, 'delete');
  },
  // F61 回收站
  'open-trash': () => openTrash(),
  'trash-restore': el => withLoading(el, async () => {
    try { const r = await API.trashRestore(+el.dataset.id); toast(r.message); await render(current); await openTrash(); }
    catch (err) { toast(err.message, 'err'); }
  }),
  'trash-purge': el => {
    if (!confirm(`彻底删除「${el.dataset.alias}」？签到记录与积分流水会一起删除，不能恢复。`)) return;
    withLoading(el, async () => {
      try { const r = await API.trashPurge(+el.dataset.id); toast(r.message); await render(current); await openTrash(); }
      catch (err) { toast(err.message, 'err'); }
    });
  },
  'trash-purge-all': el => {
    const count = +el.dataset.trashCount || 0;
    const base = '清空回收站？里面的账号及其签到记录、积分流水会全部彻底删除，不能恢复。';
    if (!confirm(count ? `清空回收站（共 ${count} 个账号）？里面的账号及其签到记录、积分流水会全部彻底删除，不能恢复。` : base)) return;
    withLoading(el, async () => {
      try { const r = await API.trashPurgeAll(); toast(r.message); await render(current); await openTrash(); }
      catch (err) { toast(err.message, 'err'); }
    });
  },
  'batch-group': el => {
    if (!_acctSel.size) return toast('先勾选要分组的账号', 'err');
    openBatchPrompt(`设分组（选中的 ${_acctSel.size} 个账号）`, '分组名（留空 = 移出分组）', '工作号', async val => {
      await runBatch(el, 'group', { group_name: val });
    });
  },
  'batch-tags': el => {
    if (!_acctSel.size) return toast('先勾选要设标签的账号', 'err');
    openBatchPrompt(`设标签（选中的 ${_acctSel.size} 个账号）`, '标签（逗号分隔，留空 = 清空标签）', '主力, 常用', async val => {
      await runBatch(el, 'tags', { tags: val });
    });
  },
  'run-auto-backup': el => withLoading(el, async () => {
    try { const r = await API.runAutoBackup(); toast(r.message); await render(current); }
    catch (err) { toast(err.message, 'err'); }
  }),
  'save-auto-backup': el => withLoading(el, async () => {
    const time = (document.getElementById('auto-backup-time')?.value || '').trim();
    const keep = parseInt(document.getElementById('auto-backup-keep')?.value, 10);
    const days = parseInt(document.getElementById('auto-backup-days')?.value, 10);
    const maxMbRaw = (document.getElementById('auto-backup-max-mb')?.value || '').trim();
    const maxMb = maxMbRaw === '' ? 2048 : parseInt(maxMbRaw, 10);
    const dir = (document.getElementById('auto-backup-dir')?.value || '').trim();
    // 演练时间：留空 = 单独关掉这个作业（自动备份照旧）
    const drillTime = (document.getElementById('backup-drill-time')?.value || '').trim();
    if (!Number.isInteger(keep) || keep < 3 || keep > 90) return toast('保留份数要在 3–90 之间（默认 14）', 'err');
    if (!Number.isInteger(days) || days < 1 || days > 3650) return toast('保留天数要在 1–3650 之间', 'err');
    if (!Number.isInteger(maxMb) || maxMb < 0 || maxMb > 102400) return toast('体积上限填 0–102400 之间的整数（0 = 不限）', 'err');
    try {
      // 备份保留份数走新键 backup_keep（默认 14、范围 3–90）；后端仍认旧键 auto_backup_keep（老页面写下的值照样生效）
      await API.saveNotifyConfig({ auto_backup_time: time, backup_keep: keep,
                                   auto_backup_days: days, auto_backup_max_mb: maxMb, auto_backup_dir: dir,
                                   backup_drill_time: drillTime });
      toast((time ? '已开启定时自动备份' : '已关闭定时自动备份')
        + '；' + (drillTime ? '每天 ' + drillTime + ' 演练最新一份备份' : '已关闭每日备份演练'));
      await render(current);
    } catch (err) { toast(err.message, 'err'); }
  }),
  'restore-auto-backup': el => withLoading(el, async () => {
    const name = el.dataset.arg;
    if (!confirm(`用自动备份 ${name} 覆盖还原？当前的账号、设置与自定义平台会被替换；还原前会自动生成一份安全快照（auto-safety-…）作为回退点，仍建议先导出备份。`)) return;
    try {
      const r = await API.restoreAutoBackup(name, 'replace');
      toast(r.message || '已还原'); await getPlatforms(true); await render(current);
    } catch (err) { toast(err.message, 'err'); }
  }),
  // F104 云端同步（WebDAV）：表单在设置页「云端同步（WebDAV）」卡片里；测试连接用的是还没保存的表单值
  'save-sync': el => withLoading(el, async () => {
    const keep = parseInt(document.getElementById('sync-keep')?.value, 10);
    if (!Number.isInteger(keep) || keep < 1 || keep > 60) return toast('云端保留份数要在 1–60 之间', 'err');
    try {
      const r = await API.saveSyncConfig({ ...syncForm(), sync_keep: keep,
        sync_enabled: document.getElementById('sync-enabled')?.checked || false,
        sync_include_credentials: document.getElementById('sync-include-credentials')?.checked || false });
      toast(r.message + (r.data.problem ? `：${r.data.problem}` : '')); await render(current);
    } catch (err) { toast(err.message, 'err'); }
  }),
  'test-sync': el => withLoading(el, async () => {
    try { const r = await API.testSync(syncForm()); toast(r.message); }
    catch (err) { toast(err.message, 'err'); }
  }),
  'run-sync': el => withLoading(el, async () => {
    try { const r = await API.runSync(); toast(r.message); await loadSyncFiles(); await render(current); }
    catch (err) { toast(err.message, 'err'); }
  }),
  'sync-list': el => withLoading(el, async () => {
    try { await loadSyncFiles(); await render(current); }
    catch (err) { toast(err.message, 'err'); }
  }),
  'restore-sync': el => withLoading(el, async () => {
    const syncMsg = '用选中的云端备份还原？确定 = 只补本机没有的账号和设置；勾了「还原时覆盖本机」则是整库覆盖，当前的账号、设置、自定义平台与网关 Key 会被替换。';
    if (!confirm(syncMsg + '覆盖模式还原前会自动生成一份安全快照（auto-safety-…）作为回退点。')) return;
    const mode = document.getElementById('sync-replace')?.checked ? 'replace' : 'merge';
    try {
      const r = await API.restoreSync(el.dataset.arg, mode);
      toast(r.message || '已还原'); await getPlatforms(true); await render(current);
    } catch (err) { toast(err.message, 'err'); }
  }),
  // P0 通知：重发一条 failed 的通知
  'resend-notify': el => withLoading(el, async () => {
    try { const r = await API.resendNotify(+el.dataset.id); toast(r.message, r.ok ? 'ok' : 'err'); await render(current); }
    catch (err) { toast(err.message, 'err'); }
  }),
  // 通知历史页：重投（第一次点只是确认，第二次才发；服务端原子认领，重复点不会重复发）、展开原因、刷新
  'nb-resend': el => nbResend(el),
  'nb-detail': el => nbToggleDetail(el),
  'nb-refresh': el => withLoading(el, () => nbRefreshList()),
  // 定时作业区：重新取一次总览（汇总与表格一起更新）
  'jobs-refresh': el => withLoading(el, () => render('jobs')),
  // 作业区「备份还原演练」那一行的「详情」：逐表对账 + 最近几次结论
  'jobs-drill-detail': () => showJobsDrillDetail(),
  // 页面内跳转（设置页的通知记录 → 通知历史）
  'go-page': el => render(el.dataset.arg),
  // 备份
  // F81 导出备份：先看导出预览（带不带凭据、各导出多少），确认后才加密落盘
  'export-backup': el => {
    const passphrase = document.getElementById('bk-pass').value;
    const include = document.getElementById('bk-include-cred').checked;
    if (!passphrase) return toast('先填备份口令', 'err');
    withLoading(el, async () => {
      try {
        const r = await API.backupPlan(include);
        const d = r.data;
        _backupExport = { passphrase, include: d.include_credentials };
        openModal('导出预览', `
          <p class="hint">核对要导出的内容。口令只用来加密这份文件，不会写进文件里；关掉窗口不会导出。</p>
          <div class="backup-nums">
            <span>账号<b>${d.accounts}</b><small>${d.include_credentials
              ? `其中 ${d.accounts_with_credentials} 个带凭据，${d.accounts_without_credentials} 个本来就没填`
              : '只导元数据（平台 / 别名 / 状态），不含凭据'}</small></span>
            <span>设置<b>${d.settings}</b><small>${d.include_credentials ? '含通知密钥（在加密文件里）' : '不含通知密码 / Webhook 等密钥项'}</small></span>
            <span>自定义平台<b>${d.custom_platforms}</b><small>请求模板与字段定义</small></span>
            <span>网关 Key<b>${d.gateway_keys}</b><small>${d.include_credentials ? '含标签 / 配额 / 模型与账号白名单' : '一律按「禁用」带过去，还原后要逐个重新启用'}</small></span>
            <span>模型路由<b>${d.gateway_routes}</b><small>公开模型 → 池 / 上游模型</small></span>
            <span>网关设置<b>${d.gateway_settings}</b><small>${d.pool_members ? `含 Key 的账号白名单 ${d.pool_members} 条` : '跨池顺序、冷却、保留阈值等'}</small></span>
            <span>凭据<b>${d.include_credentials ? '包含' : '不包含'}</b><small>${d.include_credentials ? '文件泄露等于凭据泄露，请保管好' : '可以放心分享配置文件'}</small></span>
          </div>
          <div class="form-foot stick"><span class="hint">文件用口令加密成 JSON，可以跨机搬运。</span>
            <span style="display:flex;gap:8px"><button class="btn" type="button" data-act="close-modal">取消</button>
              <button class="btn primary" type="button" data-act="backup-export-confirm">${Icon('send', 14)}确认导出</button></span></div>`);
      } catch (err) { toast(err.message, 'err'); }
    });
  },
  'backup-export-confirm': el => withLoading(el, async () => {
    if (!_backupExport) return toast('导出参数已失效，请重新点导出', 'err');
    try {
      const r = await API.exportBackup(_backupExport.passphrase, _backupExport.include);
      downloadJson(r.data.filename, r.data.file);
      closeModal();
      toast(r.message);
    } catch (err) { toast(err.message, 'err'); }
  }),
  'preview-backup': el => withLoading(el, async () => {
    if (!_backupFile) return toast('先选一个备份文件', 'err');
    try {
      const r = await API.previewBackup(_backupFile.content, document.getElementById('bk-pass').value);
      document.getElementById('bk-preview').innerHTML = backupSummary(r.data);
      toast(r.message);
    } catch (err) { toast(err.message, 'err'); }
  }),
  'import-backup': el => withLoading(el, async () => {
    if (!_backupFile) return toast('先选一个备份文件', 'err');
    const mode = document.querySelector('[name="bk-mode"]:checked').value;
    const replaceMsg = '覆盖还原会先清空本机的账号、通知设置与自定义平台，确定继续？';
    if (mode === 'replace' && !confirm(replaceMsg + '（还原前会自动生成一份安全快照 auto-safety-… 作为回退点，仍建议先导出备份）')) return;
    try {
      const r = await API.importBackup(_backupFile.content, document.getElementById('bk-pass').value, mode);
      _backupFile = null;
      toast(r.message);
      // 备份里可能带着本机没有的自定义平台：平台目录要重新取
      await getPlatforms(true);
      render(current);
    } catch (err) { toast(err.message, 'err'); }
  }),
  // 待办里的"去签到"：和顶栏那个按钮同一件事，省得先跳页再找按钮（都走实时进度弹窗）
  'checkin-now': () => batchCheckinStream(null, '立即签到'),
  'edit-credential': el => openCredentialEditor(+el.dataset.id),
  // 重登引导里的「重新导入登录态」：打开同一个凭据编辑器（复用已有的导入通道，不加登录 / 密码输入框）
  'reimport-credential': el => openCredentialEditor(+el.dataset.id),
  // 重登向导里的「复制」：复制客户端名 / 凭据文件路径（后端给的原文，不含任何令牌）
  'copy-relogin': el => copyReloginText(el),
  'close-modal': () => closeModal(),
  'rl-level': el => runlogLevel(el),
  // 运行日志超长消息的折叠 / 展开：切换截断块与全文块的 hidden，并更新按钮文字
  'rl-toggle': el => {
    const box = el.closest('.rl-msg');
    if (!box) return;
    const clip = box.querySelector('.rl-clip'), full = box.querySelector('.rl-full');
    if (!clip || !full) return;
    const open = full.hidden === false;
    full.hidden = open; clip.hidden = !open;
    el.textContent = open ? '展开全文' : '收起';
  },
  'rl-refresh': el => runlogRefresh(el),
  'rl-copy': () => runlogCopy(),
  'rl-open': el => runlogOpen(el),
  'rl-clear': el => runlogClear(el),
  'scan-local': el => scanLocal(el),
  'import-local': el => importLocal(el),
  'scan-browser': el => scanBrowserImport(el),
  'import-browser': el => importBrowserAccount(el),
  'qwen-browser-import': () => openQwenBrowserImport(),
  'scan-all': el => openDiscover(el),
  'discover-import': el => discoverImport(el),
  'start-login': el => startLogin(el),
  // 凭据台账里的「设备授权」：直接发起一次设备授权（最短的重授权路径）
  'device-auth': el => startDeviceAuth(el),
  // 外部会话账号的「迁移到本项目登录」：在同一个账号上发起一次本项目自己的登录 / 授权
  'migrate-login': el => migrateAccount(el),
  'copy-device-code': el => copyDeviceCode(el),
  'cancel-login': el => cancelLogin(el),
  'reopen-login': el => reopenLogin(el),
  'copy-login-url': el => copyLoginUrl(el),
  'open-login-url': el => openLoginUrl(el),
  'paste-callback': el => pasteCallback(el),
  'save-account': el => saveAccount(el),
  'save-account-proxy': el => saveAccountProxy(el),
  'save-credential': el => saveCredential(el),
  'new-task': () => openTaskEditor(),
  'new-from-template': () => openTaskTemplates(),
  'use-template': el => useTemplate(el),
  'edit-task': el => openTaskEditor(+el.dataset.id),
  'save-task': el => saveTask(el),
  'delete-task': el => deleteTask(el),
  'cancel-retry': el => cancelRetry(el),
  'growth-run': el => runGrowth(el),
  'save-growth': el => withLoading(el, async () => {
    const items = {};
    document.querySelectorAll('[data-growth-item]').forEach(s => { items[s.dataset.growthItem] = s.value; });
    try {
      await API.saveGrowthPolicy({ items, daily_write_cap: Number(document.querySelector('[data-growth-cap]').value) });
      toast('成长中心设置已保存');
      await render(current);
    } catch (err) { toast(err.message, 'err'); }
  }),
  probe: el => withLoading(el, async () => {
    await probeAccount(+el.dataset.id);
    await render(current);
  }),
  'run-one': el => withLoading(el, async () => {
    try {
      const d = (await API.runCheckin(+el.dataset.id)).data[0];
      const gain = d.gained_points > 0 ? `（+${d.gained_points}）` : '';
      const wait = d.retry_after > 0 ? `，${Math.ceil(d.retry_after / 60)} 分钟后可再试` : '';
      const bad = d.result === 'failed' || d.result === 'no_session' || d.result === 'no_entry';
      toast(`${d.alias}：${d.message}${gain}${wait}`, bad ? 'err' : 'ok');
      await render(current);
    } catch (err) { toast(err.message, 'err'); }
  }),
  // F12 后续：「立即运行」走实时进度弹窗（逐项出结果），跑完在里面给「执行日志」入口
  'run-task': el => runTaskStream(+el.dataset.id, el.dataset.name || ''),
  // 手动补跑（2026-12-28）：只给后端判定可重跑的任务，点击先弹一次确认；批量同样只带可重跑项
  'rerun-task': el => rerunTaskConfirm(+el.dataset.id),
  'rerun-tasks-all': () => rerunTasksAll(),
  'test-channel': el => withLoading(el, async () => {
    // 测试用的是存下来的值：先把这一个渠道的设置存了再发
    const body = {};
    el.closest('[data-channel]').querySelectorAll('input[name]').forEach(input => {
      const value = String(input.value).trim();
      if (input.type === 'number') body[input.name] = Number(input.value);
      else if (input.type !== 'password' || value) body[input.name] = input.value;   // 密钥留空表示不修改
    });
    try {
      await API.saveNotifyConfig(body);
      const r = await API.testChannel(el.dataset.arg);
      toast(`${el.dataset.name}：${r.message}`, r.ok ? 'ok' : 'err');
    } catch (err) { toast(err.message, 'err'); }
    await render(current);
  }),
  'preview-report': () => openReportPreview(),
  'send-report': el => withLoading(el, async () => {
    try {
      const r = await API.sendReport();
      toast(r.message, r.ok ? 'ok' : 'err');
      closeModal();
      await render(current);
    } catch (err) { toast(err.message, 'err'); }
  }),
  'preview-quota-card': () => openQuotaCardPreview(),
  'send-quota-card': el => withLoading(el, async () => {
    try {
      const r = await API.sendQuotaCard();
      toast(r.message, r.ok ? 'ok' : 'err');
      closeModal();
      await render(current);
    } catch (err) { toast(err.message, 'err'); }
  }),
  'filter-notes': el => { _noteFilter = el.dataset.arg; render('settings'); },
  'save-notify': el => withLoading(el, async () => {
    const form = document.getElementById('notify-form');
    const body = { notify_events: [...form.querySelectorAll('input[name=notify_events]:checked')].map(input => input.value) };
    [...form.querySelectorAll('input[name]')].forEach(input => {
      if (input.name === 'notify_events') return;
      const value = String(input.value).trim();
      if (input.type === 'number') body[input.name] = Number(input.value);
      else if (input.type !== 'password' || value) body[input.name] = input.value;   // 密钥留空表示不修改
    });
    try {
      await API.saveNotifyConfig(body);
      toast('通知设置已保存');
      await render(current);
    } catch (err) { toast(err.message, 'err'); }
  }),
  'clear-secret': el => withLoading(el, async () => {
    try {
      await API.saveNotifyConfig({ [el.dataset.arg]: '' });
      toast('已清除' + (el.dataset.label || '密钥'));
      await render(current);
    } catch (err) { toast(err.message, 'err'); }
  }),
  // 取 WorkBuddy 密钥要读客户端进程的内存、或临时把客户端启动一次：先让用户确认，再把 confirm 交给后端
  'get-key': el => withLoading(el, async () => {
    const channel = document.getElementById('key-channel')?.value || 'auto';
    const how = channel === 'memory' ? '内存扫描' : channel === 'inspect' ? '--inspect' : '自动';
    if (!confirm(`获取 WorkBuddy 密钥（${how}）：会读取 WorkBuddy 客户端进程的内存，或临时把客户端带调试口启动一次。\n只读，不改客户端的任何文件；杀毒软件可能对此提示。继续？`)) return;
    const log = document.getElementById('key-log');
    if (log) log.innerHTML = '<p class="hint">正在获取，内存扫描最长约 75 秒，--inspect 要等客户端起来…</p>';
    let keep = '';
    try {
      const ticket = await API.hostStepUp('workbuddy_key');
      const r = await API.getWorkbuddyKey({ confirm: true, channel, stepup: ticket.data.nonce });
      const steps = (r.data.steps || []).map(step => `<li>${esc(step)}</li>`).join('');
      keep = `<p class="hint">${r.ok ? '' : Icon('alert', 14) + ' '}${esc(r.message)}${r.data.elapsed ? ` · 用了 ${r.data.elapsed} 秒` : ''}</p>`
        + (steps ? `<ul class="report-lines">${steps}</ul>` : '');
      toast(r.message, r.ok ? 'ok' : 'err');
    } catch (err) { toast(err.message, 'err'); }
    // 缓存状态变了：重新取这一页，再把刚打出来的过程放回去
    await render('settings');
    const again = document.getElementById('key-log');
    if (again && keep) again.innerHTML = keep;
  }),
  'clear-key': el => withLoading(el, async () => {
    try { const r = await API.clearWorkbuddyKey(); toast(r.message); await render(current); }
    catch (err) { toast(err.message, 'err'); }
  }),
  'rpc-test': el => withLoading(el, async () => {
    const log = document.getElementById('rpc-log');
    if (log) log.innerHTML = '<p class="hint">正在握手…</p>';
    try {
      const r = await API.rpcTest();
      const d = r.data || {};
      const detail = d.today_checked_in == null ? ''
        : ` · 今日${d.today_checked_in ? '已' : '未'}签到${d.streak_days != null ? `，连签 ${d.streak_days} 天` : ''}${d.total_credits != null ? `，加油站积分 ${d.total_credits}` : ''}`;
      if (log) log.innerHTML = `<p class="hint">${r.ok ? '' : Icon('alert', 14) + ' '}${esc(r.message + detail)}${d.elapsed ? ` · ${d.elapsed} 秒` : ''}</p>`;
      toast(r.message + detail, r.ok ? 'ok' : 'err');
    } catch (err) { toast(err.message, 'err'); }
  }),
  'gui-refresh': el => withLoading(el, async () => {
    let list;
    try { list = await API.guiWindows(document.getElementById('gui-title')?.value || ''); }
    catch (err) { return toast(err.message, 'err'); }
    const select = document.getElementById('gui-window');
    if (!select) return;
    select.innerHTML = list.length ? list.map(w => `<option value="${w.hwnd}">${esc(w.title.slice(0, 60))} · ${esc(w.class)} · `
      + `${w.rect[2] - w.rect[0]}×${w.rect[3] - w.rect[1]}${w.minimized ? ' · 最小化' : ''}</option>`).join('')
      : '<option value="">没有匹配的窗口</option>';
    toast(list.length ? `找到 ${list.length} 个窗口` : '没有匹配的窗口');
  }),
  'gui-click': el => withLoading(el, async () => {
    const select = document.getElementById('gui-window');
    if (!select || !select.value) return toast('先刷新并选中一个窗口', 'err');
    const x = Number(document.getElementById('gui-x').value), y = Number(document.getElementById('gui-y').value);
    if (!(x >= 0 && x <= 1 && y >= 0 && y <= 1)) return toast('X / Y 是 0 到 1 之间的比例', 'err');
    try {
      const ticket = await API.hostStepUp('gui_test');
      const r = await API.guiTest({ hwnd: Number(select.value), x, y, activate: document.getElementById('gui-activate').checked, stepup: ticket.data.nonce });
      const box = document.getElementById('gui-shot');
      if (box) box.innerHTML = (r.data.screenshot
        ? `<img alt="点击后的窗口截图" style="max-width:100%;border:1px solid var(--line);border-radius:8px;margin-top:6px" src="${r.data.screenshot}">`
        : '') + `<p class="hint">点击位置：屏幕 (${r.data.point.join(', ')})。窗口没显示出来时截到的是黑屏。</p>`;
      toast(r.message);
    } catch (err) { toast(err.message, 'err'); }
  }),
  // 签到记录里的留证截图
  'shot': el => openScreenshot(el.dataset.arg),
  // 网关
  'save-gateway': el => saveGateway(el),
  // F71 全局搜索结果：打开账号详情 / 跳任务 / 跳通知 / 网关请求按池+模型筛 / 任务执行日志
  'gsearch-open': el => openSearchResult(el.dataset),
  // F125 / F126 成长任务中心与旅行巡检
  'growth-days': el => { _growthDays = +el.dataset.arg || 7; render(current); },
  'growth-refresh': () => render(current),
  'growth-run-all': el => growthRun(el, {}),
  'growth-run-one': el => growthRun(el, { account_ids: [+el.dataset.id] }),
  'growth-travel-all': el => growthTravelRun(el, {}),
  'growth-travel-one': el => growthTravelRun(el, { account_ids: [+el.dataset.id] }),
  // F127 积分构成：按账号展开逐包明细
  'credits-composition-detail': el => openCompositionDetail(+el.dataset.id),
  'credits-composition-refresh': el => loadComposition(true, el),
  'gw-new-key': () => openNewKey(),
  'gw-create-key': el => createKey(el),
  // F122 账号级模型规则
  'gw-rule-new': () => openRuleModal(0),
  'gw-rule-edit': el => openRuleModal(+el.dataset.id),
  'gw-rule-save': el => saveRule(el),
  'gw-rule-del': el => {
    if (!confirm(`删除模型规则「${el.dataset.name}」？挂在它上面的账号立即恢复可用。`)) return;
    return withLoading(el, async () => {
      try { await API.deleteGatewayModelRule(el.dataset.id); toast('规则已删除'); await render(current); }
      catch (err) { toast(err.message, 'err'); }
    });
  },
  'gw-add-route': () => {
    const box = document.getElementById('gw-routes');
    box.insertAdjacentHTML('beforeend', '<div class="field-row" data-route-row><input data-rm placeholder="公开模型名" maxlength="60">'
      + '<input data-rp placeholder="池，如 workbuddy" maxlength="20">'
      + '<input data-ru placeholder="上游模型名（可空）" maxlength="60">'
      + '<input data-rc placeholder="能力（可空）ctx=128k out=8k reasoning" maxlength="60"></div>');
    box.lastElementChild.querySelector('[data-rm]').focus();
  },
  'gw-toggle-key': el => withLoading(el, async () => {
    try {
      await API.updateGatewayKey(el.dataset.id, { enabled: el.dataset.on === '1' });
      toast(el.dataset.on === '1' ? 'Key 已启用' : 'Key 已禁用');
      await render(current);
    } catch (err) { toast(err.message, 'err'); }
  }),
  'gw-del-key': el => {
    if (!confirm(`删除网关 Key「${el.dataset.label}」？正在用它的工具会立刻连不上。`)) return;
    return withLoading(el, async () => {
      try { await API.deleteGatewayKey(el.dataset.id); toast('已删除'); await render(current); }
      catch (err) { toast(err.message, 'err'); }
    });
  },
  'gw-days': el => { _usageDays = +el.dataset.arg; render(current); },
  'gw-metric': el => { _usageMetric = ['tokens', 'cost'].includes(el.dataset.arg) ? el.dataset.arg : 'calls'; render(current); },
  // P0-1 失败诊断：清空筛选
  'gw-fail-clear': () => { _failFilter = { key_id: '', account_id: '', trace: '' }; render(current); },
  'gw-fail-refresh': () => render(current),
  // P0-1 价格目录本地覆盖
  'gw-price-save': el => savePriceOverrides(el),
  // P0-2 客户端接入：预览 / 一键写入 / 恢复原配置
  'gw-clients-preview': el => previewClients(el),
  'gw-clients-apply': el => applyClients(el),
  'gw-clients-restore': el => restoreClientConfig(el),
  'gw-req-status': el => { _reqFilter = { ..._reqFilter, status: el.dataset.arg || '' }; _reqOffset = 0; render(current); },
  'gw-req-days': el => { _reqFilter = { ..._reqFilter, days: +el.dataset.arg || 0 }; _reqOffset = 0; render(current); },
  'gw-req-page': el => { _reqOffset = Math.max(0, _reqOffset + (+el.dataset.arg || 0) * REQ_PAGE); render(current); },
  'gw-req-refresh': () => render(current),
  // F52 补：按当前请求日志筛选导出 CSV（最多 1000 条）
  'gw-req-csv': el => withLoading(el, async () => {
    try {
      const text = await API.gatewayRequestsCsv({ ..._reqFilter, limit: 1000 });
      downloadText('aicontrol-gateway-requests-' + fmtDate(Date.now()) + '.csv', text);
      toast('请求日志已导出：当前筛选最多 1000 条，不含凭据');
    } catch (err) { toast(err.message, 'err'); }
  }),
  // F53 账号池健康里的单账号操作：只读测活 / 手动解除冷却
  'gw-probe': el => withLoading(el, async () => {
    try {
      const r = await API.gatewayPoolProbe(+el.dataset.id);
      toast(r.message, r.ok ? 'ok' : 'err');
      await render(current);
    } catch (err) { toast(err.message, 'err'); }
  }),
  'gw-probe-models': el => {
    const alias = el.dataset.alias || ('#' + el.dataset.id);
    if (!confirm(`对「${alias}」逐个模型发一次最小请求（1 个 token）探测配额——会消耗一点真实额度，继续？`)) return;
    withLoading(el, async () => {
      try {
        const r = await API.gatewayPoolProbeModels(+el.dataset.id);
        const label = { ok: '可用', limited: '被限流', error: '没测成', expired: '登录失效', restricted: '账号受限' };
        toast(r.message, (r.results || []).some(x => x.result === 'ok') ? 'ok' : 'err');
        await render(current);
        const rows = (r.results || []).map(x => `<li><b data-i18n-skip>${esc(x.model)}</b>：${esc(label[x.result] || x.result)}${x.message ? ' — ' + esc(x.message) : ''}</li>`).join('');
        openModal(`模型配额探测 · ${alias}`, rows ? `<ul class="report-lines">${rows}</ul>` : `<p class="hint">${esc(r.message)}</p>`);
      } catch (err) { toast(err.message, 'err'); }
    });
  },
  'gw-revive': el => {
    if (!confirm(`解除「${el.dataset.alias}」的冷却，立即放回账号池？如果平台仍在限流或账号确实有问题，下一次请求会再触发冷却与告警。`)) return;
    withLoading(el, async () => {
      try {
        const r = await API.gatewayPoolRevive(+el.dataset.id);
        toast(r.message);
        await render(current);
      } catch (err) { toast(err.message, 'err'); }
    });
  },
  // F77 外观偏好：点一下存 localStorage 并立即应用（CSS 变量实时生效，不重绘整页，避免设置页等待接口）
  'set-appearance': el => {
    const key = el.dataset.key, value = el.dataset.value;
    if (!(key in APPEARANCE_DEFAULTS)) return;
    applyAppearance({ [key]: value });
    document.querySelectorAll(`[data-act="set-appearance"][data-key="${key}"]`).forEach(btn =>
      btn.classList.toggle('active', btn.dataset.value === value));
    toast('外观已更新');
  },
  // F79 界面语言：存进 localStorage 后整页刷新（静态导航和已经画出来的页面一起换语言）
  'set-lang': el => I18N.set(el.dataset.value),
  // F78 首页卡片显隐：点一下切换并记进 localStorage，选中态直接改 class（下次回总览页生效）
  'toggle-dash-card': el => {
    const key = el.dataset.arg;
    const found = DASH_CARDS.find(([k]) => k === key);
    if (!found) return;
    const hidden = new Set(hiddenDashCards());
    if (hidden.has(key)) hidden.delete(key); else hidden.add(key);
    try { localStorage.setItem('aic_dash_cards', JSON.stringify([...hidden])); } catch (e) {}
    el.classList.toggle('active', !hidden.has(key));
    toast((hidden.has(key) ? '已隐藏：' : '已显示：') + found[1]);
  },
  // F78 首页卡片排序：在显示顺序里上移 / 下移一位，只重画开关和排序列表（下次回总览页生效）
  'dash-card-move': el => {
    const key = el.dataset.arg, dir = el.dataset.dir === 'up' ? -1 : 1;
    const order = dashCardOrder(), i = order.indexOf(key), j = i + dir;
    const found = DASH_CARDS.find(([k]) => k === key);
    if (!found || i < 0 || j < 0 || j >= order.length) return;
    [order[i], order[j]] = [order[j], order[i]];
    try { localStorage.setItem('aic_dash_order', JSON.stringify(order)); } catch (e) {}
    syncDashCards();
    toast((dir < 0 ? '已上移：' : '已下移：') + found[1]);
  },
  // F87 存储清理：确认后删过期数据（回收站超期账号 / 7 天前截图 / 90 天前网关用量 / 超出的自动备份）
  'cleanup-storage': el => {
    if (!confirm('清理过期数据？会彻底删除回收站超期账号、7 天前截图、90 天前网关用量和超出的自动备份，不能恢复。')) return;
    withLoading(el, async () => {
      try {
        const r = await API.cleanupStorage();
        toast(r.message);
        await render(current);
      } catch (err) { toast(err.message, 'err'); }
    });
  },
  // F88 诊断包：带会话 / 令牌头取 zip，按后端给的文件名下载
  'export-diagnostics': el => withLoading(el, async () => {
    try {
      const headers = {};
      const token = sessionStorage.getItem('aic_token');
      if (token) headers['X-AIC-Token'] = token;
      const session = sessionStorage.getItem('aic_session');
      if (session) headers['Authorization'] = 'Bearer ' + session;
      const r = await fetch('/api/diagnostics/export', { headers });
      if (!r.ok) {
        let msg = 'HTTP ' + r.status;
        try { msg = (await r.json()).detail || msg; } catch (_) {}
        throw new Error(msg);
      }
      const blob = await r.blob();
      const cd = r.headers.get('content-disposition') || '';
      const m = /filename="?([^";]+)"?/.exec(cd);
      const name = m ? m[1] : 'aicontrol-diagnostics.zip';
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url; a.download = name;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      toast('诊断包已导出：' + name);
    } catch (err) { toast(err.message, 'err'); }
  }),
  // 账号详情里改签到通道
  'save-channel': el => withLoading(el, async () => {
    const select = document.getElementById('acct-channel');
    if (!select) return;
    try {
      const r = await API.updateAccount(+el.dataset.id, { channel: select.value });
      toast(`签到通道已设为「${r.channel_info.label}」`);
      await render(current);
      openAccountDetail(+el.dataset.id);
    } catch (err) { toast(err.message, 'err'); }
  }),
  // 本机登录态是加密信封时，从导入结果直接跳到「桌面能力」取密钥
  'goto-capabilities': () => { closeModal(); render('settings'); toast('在「桌面能力」卡片里点「获取密钥」'); },
  // 客户端账号（P9 登录态切换）；sw-precheck 只算不切，sw-do-switch 是预检弹窗里点了「确认切换」
  'sw-snapshot': el => swSnapshot(el, el.dataset.key),
  'sw-do-snapshot': el => swDoSnapshot(el, el.dataset.key),
  'sw-switch': el => swSwitch(el, el.dataset.key, el.dataset.uid, el.dataset.name),
  'sw-precheck': el => swPrecheck(el, el.dataset.key, el.dataset.uid, el.dataset.name),
  // ZCode 卡片上的 provider 对齐「重新检查」：只读巡检，不 apply
  'sw-zcode-recheck': el => swZcodeRecheck(el, el.dataset.key),
  'sw-do-switch': el => swRunSwitch(el.dataset.key, el.dataset.uid, el.dataset.name),
  'sw-bind': el => swBind(el, el.dataset.key, el.dataset.uid),
  'sw-do-bind': el => swDoBind(el, el.dataset.key, el.dataset.uid),
  'sw-rollback': el => swRollback(el, el.dataset.key),
  // 浏览器兜底（P10）
  'browser-login': el => browserLogin(el, el.dataset.id),
  'browser-login-again': el => browserLoginAgain(el, el.dataset.id),
  'browser-close': el => browserClose(el, el.dataset.id),
  // 多用户（P11）管理员动作
  'user-toggle': el => withLoading(el, async () => {
    const disabled = el.dataset.disabled !== '1';
    try {
      await API.updateUser(+el.dataset.id, { disabled });
      toast(disabled ? '用户已停用' : '用户已启用');
      await render('admin');
    } catch (err) { toast(err.message, 'err'); }
  }),
  'user-role': el => {
    const next = el.dataset.role === 'admin' ? 'user' : 'admin';
    if (!confirm(`把「${el.dataset.name}」的角色改为${next === 'admin' ? '管理员' : '普通用户'}？`)) return;
    withLoading(el, async () => {
      try {
        await API.updateUser(+el.dataset.id, { role: next });
        toast('角色已更新');
        await render('admin');
      } catch (err) { toast(err.message, 'err'); }
    });
  },
  'user-reset': el => {
    const password = prompt(`为「${el.dataset.name}」设置新密码（至少 8 位）：`);
    if (!password) return;
    withLoading(el, async () => {
      try {
        await API.updateUser(+el.dataset.id, { password });
        toast('密码已重置');
      } catch (err) { toast(err.message, 'err'); }
    });
  },
  'user-del': el => withLoading(el, async () => {
    const id = +el.dataset.id, name = el.dataset.name;
    let users = [];
    try { users = await API.adminUsers(); } catch (err) { toast(err.message, 'err'); return; }
    const others = users.filter(u => u.id !== id);
    const options = others.map(u => `<option value="${u.id}">${esc(u.username)}</option>`).join('');
    openModal(`删除用户 · ${name}`, `<form id="user-del-form">
      <p class="hint">删除后，这个用户的账号、任务、流水、通知设置和网关 Key 怎么处理？</p>
      <label class="check"><input type="radio" name="del-mode" value="keep" checked><span><b>保留业务数据</b><small>数据仍挂在已删除用户名下，只有管理员能看到；之后不能再从面板转移</small></span></label>
      <label class="check"><input type="radio" name="del-mode" value="transfer"${others.length ? '' : ' disabled'}><span><b>转移给其他用户</b><small>账号、任务、流水、设置、网关 Key 全部转给下面选中的用户</small></span></label>
      <label class="field">接收用户<select name="to_user_id"${others.length ? '' : ' disabled'}>${options || '<option value="">没有其他用户</option>'}</select></label>
      <label class="check"><input type="radio" name="del-mode" value="purge"><span><b>同时删除业务数据</b><small>不可恢复：账号、任务、流水等全部清除</small></span></label>
      <div class="form-foot"><button type="button" class="btn ghost" data-act="close-modal">取消</button>
        <button type="button" class="btn danger" data-act="user-del-confirm" data-id="${id}">确认删除</button></div>
    </form>`);
  }),
  'user-del-confirm': el => withLoading(el, async () => {
    const form = document.getElementById('user-del-form');
    const mode = form?.querySelector('input[name=del-mode]:checked')?.value || 'keep';
    const to = form?.querySelector('[name=to_user_id]')?.value || '';
    if (mode === 'transfer' && !to) return toast('请选择接收用户', 'err');
    const query = mode === 'transfer' ? `?mode=transfer&to_user_id=${encodeURIComponent(to)}`
      : (mode === 'purge' ? '?mode=purge' : '');
    try {
      await API.deleteUser(+el.dataset.id, query);
      closeModal();
      toast('用户已删除');
      await render('admin');
    } catch (err) { toast(err.message, 'err'); }
  }),
  'orphan-transfer': el => withLoading(el, async () => {
    const owner = el.dataset.id;
    let users = [];
    try { users = await API.adminUsers(); } catch (err) { toast(err.message, 'err'); return; }
    if (!users.length) return toast('没有可接收的用户', 'err');
    const options = users.map(u => `<option value="${u.id}">${esc(u.username)}</option>`).join('');
    openModal('转移孤儿数据', `<form id="orphan-transfer-form">
      <p class="hint">把 owner #${owner} 留下的账号、任务、流水、设置等转给下面选中的用户。</p>
      <label class="field">接收用户<select name="to_user_id">${options}</select></label>
      <div class="form-foot"><button type="button" class="btn ghost" data-act="close-modal">取消</button>
        <button type="button" class="btn primary" data-act="orphan-transfer-confirm" data-id="${owner}">确认转移</button></div>
    </form>`);
  }),
  'orphan-transfer-confirm': el => withLoading(el, async () => {
    const form = document.getElementById('orphan-transfer-form');
    const to = form?.querySelector('[name=to_user_id]')?.value;
    if (!to) return toast('请选择接收用户', 'err');
    try {
      await API.transferOrphan(+el.dataset.id, +to);
      closeModal();
      toast('孤儿数据已转移');
      await render('admin');
    } catch (err) { toast(err.message, 'err'); }
  }),
  'orphan-purge': el => {
    const id = el.dataset.id;
    if (!confirm(`清空 owner #${id} 的全部业务数据？此操作不可恢复。`)) return;
    withLoading(el, async () => {
      try {
        await API.purgeOrphan(+id);
        toast('孤儿数据已清空');
        await render('admin');
      } catch (err) { toast(err.message, 'err'); }
    });
  },
  'change-password': el => withLoading(el, async () => {
    const form = document.getElementById('password-form');
    const current = form.querySelector('[name=current]').value;
    const next = form.querySelector('[name=new]').value;
    const confirm = form.querySelector('[name=confirm]').value;
    if (!current || !next) return toast('当前密码和新密码都要填', 'err');
    if (next.length < 8) return toast('新密码至少 8 位', 'err');
    if (next !== confirm) return toast('两次输入的新密码不一致', 'err');
    try {
      const data = await API.changePassword({ "current_password": current, "new_password": next });
      authStoreSession(data);
      closeModal();
      toast('密码已修改，其他设备上的登录已失效');
    } catch (err) { toast(err.message, 'err'); }
  }),
  'audit-filter': el => withLoading(el, () => {
    AUDIT.username = (document.getElementById('audit-username')?.value || '').trim();
    AUDIT.action = (document.getElementById('audit-action')?.value || '').trim();
    AUDIT.offset = 0;
    return render('admin');
  }),
  'audit-reset': el => withLoading(el, () => {
    AUDIT.username = '';
    AUDIT.action = '';
    AUDIT.offset = 0;
    return render('admin');
  }),
  'audit-page': el => withLoading(el, () => {
    AUDIT.offset = Number(el.dataset.offset) || 0;
    return render('admin');
  }),
  'settings-save': el => withLoading(el, async () => {
    const days = Number(document.getElementById('admin-session-days')?.value);
    try {
      await API.saveAdminSettings({
        registration_enabled: document.getElementById('admin-registration')?.checked || false,
        session_days: days,
      });
      toast('设置已保存');
      await render('admin');
    } catch (err) { toast(err.message, 'err'); }
  }),
};

function setHealth(ok) {
  const s = document.getElementById('side-status');
  s.classList.toggle('off', !ok);
  s.querySelector('.status-text').textContent = ok ? '服务运行中' : '服务离线';
}

const content = document.getElementById('content');
content.addEventListener('click', e => {
  const el = e.target.closest('[data-act]');
  if (el && ACT[el.dataset.act]) ACT[el.dataset.act](el);
});
// 弹窗挂在 #content 之外，按钮走同一套动作表
const modalRoot = document.getElementById('modal-root');
modalRoot.addEventListener('click', e => {
  const el = e.target.closest('[data-act]');
  if (el && ACT[el.dataset.act]) ACT[el.dataset.act](el);
});
// 弹窗里的联动：选平台后换凭据表单；换了签到通道就换说明；任务编辑器里换了范围或勾了动作后，重新判断能勾的动作和成长中心子项
modalRoot.addEventListener('change', e => {
  if (e.target.dataset.change === 'add-platform') renderAddPlatform();
  if (e.target.dataset.change === 'acct-channel') syncChannelHint();
  if (e.target.dataset.change === 'real-lottery-acct') { loadRealLottery(+e.target.dataset.id, e.target.value); }
  if (e.target.closest('#task-form')) syncTaskEditor();
});
// 账号页的下拉筛选（分组 / 标签）与批量勾选
content.addEventListener('change', async e => {
  const ch = e.target.dataset.change;
  if (ch === 'real-lottery-acct') { loadRealLottery(+e.target.dataset.id, e.target.value); return; }
  // 账号健康页 · 周报的「历史周」下拉：选中就读那一周的存档（空值 = 回到本周 / 上周实时预览）
  if (ch === 'weekly-archive') { weeklySetArchive(e.target.value || ''); await render('health'); return; }
  if (ch === 'acct-group') { _acctGroup = e.target.value || ''; await render(current); return; }
  if (ch === 'acct-tag') { _acctTag = e.target.value || ''; await render(current); return; }
  if (ch === 'acct-edition') { _acctEdition = e.target.value || ''; await render(current); return; }
  if (ch === 'acct-channel') { _acctChannelFilter = e.target.value || ''; await render(current); return; }
  if (ch === 'acct-platform') { _acctPlatform = e.target.value || ''; await render(current); return; }
  if (e.target.id === 'gw-req-pool') { _reqFilter = { ..._reqFilter, pool: e.target.value || '' }; _reqOffset = 0; await render(current); return; }
  if (e.target.id === 'gw-fail-key') { _failFilter = { ..._failFilter, key_id: e.target.value || '' }; await render(current); return; }
  if (e.target.id === 'gw-fail-account') { _failFilter = { ..._failFilter, account_id: e.target.value || '' }; await render(current); return; }
  if (e.target.id === 'acct-select-all') {
    const checked = e.target.checked;
    document.querySelectorAll('[data-acct-check]').forEach(cb => {
      const id = +cb.dataset.acctCheck;
      if (checked) _acctSel.add(id); else _acctSel.delete(id);
    });
    await render(current);
    return;
  }
  if (e.target.dataset && e.target.dataset.acctCheck !== undefined) {
    const id = +e.target.dataset.acctCheck;
    if (e.target.checked) _acctSel.add(id); else _acctSel.delete(id);
    // 只更新批量栏文字，不必整页重绘（避免丢失滚动位置）
    const bar = document.querySelector('.batch-bar');
    if (bar) {
      bar.classList.toggle('active', _acctSel.size > 0);
      const hint = bar.querySelector('[data-role="batch-count"]');
      if (hint) hint.textContent = _acctSel.size ? `已选 ${_acctSel.size} 个` : '勾选账号后可批量操作';
    }
  }
});
modalRoot.addEventListener('input', e => { if (e.target.id === 'task-cron') syncCronHint(); });
// 积分中心账号搜索：输入即筛（详情走 15 秒缓存，不会重复打平台接口）
let _creditsSearchTimer = null;
content.addEventListener('input', e => {
  if (e.target.id !== 'credits-search') return;
  _creditsQuery = e.target.value || '';
  clearTimeout(_creditsSearchTimer);
  _creditsSearchTimer = setTimeout(async () => {
    const pos = e.target.selectionStart;
    await render('credits');
    const input = document.getElementById('credits-search');
    if (input) { input.focus(); try { input.setSelectionRange(pos, pos); } catch (_) {} }
  }, 220);
});
// 积分中心流水搜索：输入即筛（总览接口有 20 秒缓存，不会重复打接口）；保留焦点与光标
let _creditsLedgerTimer = null;
content.addEventListener('input', e => {
  if (e.target.id !== 'credits-ledger-q') return;
  _creditsLedgerQ = e.target.value || '';
  _creditsLedgerLimit = CREDITS_LEDGER_PAGE;
  clearTimeout(_creditsLedgerTimer);
  _creditsLedgerTimer = setTimeout(async () => {
    const pos = e.target.selectionStart;
    await render('credits');
    const input = document.getElementById('credits-ledger-q');
    if (input) { input.focus(); try { input.setSelectionRange(pos, pos); } catch (_) {} }
  }, 220);
});
// 账号搜索：输入即筛，记下关键词，重新渲染列表时保留；焦点不丢靠渲染后还原
let _acctSearchTimer = null;
content.addEventListener('input', e => {
  if (e.target.id !== 'acct-search') return;
  _acctQuery = e.target.value || '';
  clearTimeout(_acctSearchTimer);
  _acctSearchTimer = setTimeout(async () => {
    const pos = e.target.selectionStart;
    await render(current);
    const input = document.getElementById('acct-search');
    if (input) { input.focus(); try { input.setSelectionRange(pos, pos); } catch (_) {} }
  }, 220);
});
// F52 网关请求日志搜索：输入即筛（防抖），保留焦点与光标
let _gwReqTimer = null;
content.addEventListener('input', e => {
  if (e.target.id !== 'gw-req-q') return;
  _reqFilter = { ..._reqFilter, q: e.target.value || '' };
  clearTimeout(_gwReqTimer);
  _gwReqTimer = setTimeout(async () => {
    _reqOffset = 0;
    const pos = e.target.selectionStart;
    await render(current);
    const input = document.getElementById('gw-req-q');
    if (input) { input.focus(); try { input.setSelectionRange(pos, pos); } catch (_) {} }
  }, 250);
});
// F123 请求日志按来源 IP / User-Agent 筛选（输入即筛，防抖，保留焦点与光标）
let _gwSrcTimer = null;
content.addEventListener('input', e => {
  if (e.target.id !== 'gw-req-ip' && e.target.id !== 'gw-req-ua') return;
  const id = e.target.id;
  _reqFilter = { ..._reqFilter, [id === 'gw-req-ip' ? 'ip' : 'ua']: (e.target.value || '').trim() };
  clearTimeout(_gwSrcTimer);
  _gwSrcTimer = setTimeout(async () => {
    _reqOffset = 0;
    const pos = e.target.selectionStart;
    await render(current);
    const input = document.getElementById(id);
    if (input) { input.focus(); try { input.setSelectionRange(pos, pos); } catch (_) {} }
  }, 250);
});
// P0-1 失败诊断：按 trace 搜索（输入即筛，防抖，保留焦点与光标）
let _gwFailTimer = null;
content.addEventListener('input', e => {
  if (e.target.id !== 'gw-fail-trace') return;
  _failFilter = { ..._failFilter, trace: (e.target.value || '').trim() };
  clearTimeout(_gwFailTimer);
  _gwFailTimer = setTimeout(async () => {
    const pos = e.target.selectionStart;
    await render(current);
    const input = document.getElementById('gw-fail-trace');
    if (input) { input.focus(); try { input.setSelectionRange(pos, pos); } catch (_) {} }
  }, 300);
});
// 通知设置是个真正的表单：在输入框里按回车等于点保存
content.addEventListener('submit', e => {
  if (e.target.id === 'notify-form') {
    e.preventDefault();
    ACT['save-notify'](e.target.querySelector('[type=submit]'));
    return;
  }
  if (e.target.id === 'admin-new-user') {
    e.preventDefault();
    const form = e.target;
    const body = {
      username: form.querySelector('[name=username]').value.trim(),
      password: form.querySelector('[name=password]').value,
      role: form.querySelector('[name=role]').value,
    };
    withLoading(form.querySelector('[type=submit]'), async () => {
      try {
        await API.createUser(body);
        form.reset();
        toast('用户已创建');
        await render('admin');
      } catch (err) { toast(err.message, 'err'); }
    });
  }
});
content.addEventListener('change', async e => {
  // 桌面能力里的通道开关：勾一下存一下，不用再点保存
  const flag = e.target.closest('[data-cap-flag]');
  if (flag) {
    try {
      await API.saveCapabilities({ [flag.dataset.capFlag]: flag.checked });
      toast(flag.checked ? '已打开' : '已关闭');
    } catch (err) { flag.checked = !flag.checked; toast(err.message, 'err'); }
    return;
  }
  const file = e.target.closest('#bk-file');
  if (file && file.files && file.files[0]) {
    const picked = file.files[0];
    const hint = document.getElementById('bk-file-hint');
    try {
      _backupFile = { name: picked.name, content: JSON.parse(await picked.text()) };
      document.getElementById('bk-preview').innerHTML = '<p class="hint">文件已读取，填上口令后点「先看内容」核对。</p>';
      if (hint) hint.textContent = '已选文件：' + picked.name;
      toast('已读取备份文件：' + picked.name);
    } catch (err) {
      _backupFile = null;
      // 预览区里可能还是上一个文件的内容，一并清掉，免得看着像已经读好了
      document.getElementById('bk-preview').innerHTML = '';
      if (hint) hint.textContent = '还没选文件。';
      toast('这个文件不是合法的 JSON：' + err.message, 'err');
    }
    return;
  }
  const el = e.target.closest('[data-act="toggle"]');
  if (!el) return;
  try {
    await API.updateTask(+el.dataset.id, { enabled: el.checked });
    toast(el.checked ? '任务已启用' : '任务已停用');
  } catch (err) {
    el.checked = !el.checked;
    toast(err.message, 'err');
  }
});

document.querySelectorAll('.nav-item').forEach(a => {
  const go = () => render(a.dataset.page);
  a.addEventListener('click', go);
  a.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); go(); } });
});

// ---- 暗色模式（P0）：localStorage 记住选择；没选过跟随系统
function currentTheme() { return document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light'; }
function applyTheme(theme) {
  document.documentElement.setAttribute('data-theme', theme);
  const m = document.querySelector('meta[name="theme-color"]');
  if (m) m.setAttribute('content', theme === 'dark' ? '#0f1115' : '#f6f7f9');
  const btn = document.getElementById('btn-theme');
  if (btn) {
    btn.querySelector('[data-icon]').innerHTML = svgOf(theme === 'dark' ? 'sun' : 'moon');
    const label = btn.querySelector('.btn-text');
    if (label) label.textContent = theme === 'dark' ? '浅色' : '深色';
  }
}
try {
  if (window.matchMedia) {
    window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', ev => {
      if (!localStorage.getItem('aic_theme')) { applyTheme(ev.matches ? 'dark' : 'light'); if (appReady) render(current); }
    });
  }
} catch (e) {}
applyTheme(currentTheme());
// ---- F77 外观偏好：主题色 / 界面密度 / 字体大小（localStorage；首屏前由 index.html 内联脚本先设一次）
const APPEARANCE_DEFAULTS = { accent: 'indigo', density: 'comfortable', font: 'normal' };
function currentAppearance() {
  const out = {};
  Object.keys(APPEARANCE_DEFAULTS).forEach(key => {
    let value = APPEARANCE_DEFAULTS[key];
    try { value = localStorage.getItem('aic_' + key) || value; } catch (e) {}
    out[key] = value;
  });
  return out;
}
function applyAppearance(next) {
  const cur = { ...currentAppearance(), ...(next || {}) };
  Object.keys(APPEARANCE_DEFAULTS).forEach(key => {
    if (cur[key] === APPEARANCE_DEFAULTS[key]) document.documentElement.removeAttribute('data-' + key);
    else document.documentElement.setAttribute('data-' + key, cur[key]);
    if (next && key in next) {
      try { localStorage.setItem('aic_' + key, cur[key]); } catch (e) {}
    }
  });
}
applyAppearance();
// ---- F78 首页卡片显隐（localStorage：aic_dash_cards = 被隐藏的卡片 key 数组；只存在这台设备）
const DASH_CARDS = [['stats', '指标卡'], ['trend', '签到趋势'], ['balance', '余额趋势'],
  ['todo', '待办'], ['expiring', '即将过期'], ['tasks', '任务条']];
function hiddenDashCards() {
  try {
    const raw = JSON.parse(localStorage.getItem('aic_dash_cards') || '[]');
    return Array.isArray(raw) ? raw.filter(x => typeof x === 'string') : [];
  } catch (e) { return []; }
}
function dashCardVisible(key) { return !hiddenDashCards().includes(key); }
// F78 首页卡片排序（localStorage：aic_dash_order = 卡片 key 的显示顺序）。没记录过或不认识的 key 按默认顺序补在后面
function dashCardOrder() {
  const keys = DASH_CARDS.map(([k]) => k);
  let saved = [];
  try {
    const raw = JSON.parse(localStorage.getItem('aic_dash_order') || '[]');
    saved = Array.isArray(raw) ? raw.filter(x => keys.includes(x)) : [];
  } catch (e) { saved = []; }
  return [...new Set(saved), ...keys.filter(k => !saved.includes(k))];
}
// F71 全局搜索入口：顶部按钮与 Ctrl+K / ⌘K
document.getElementById('btn-search').addEventListener('click', () => openGlobalSearch());
document.addEventListener('keydown', e => {
  if ((e.ctrlKey || e.metaKey) && !e.altKey && (e.key === 'k' || e.key === 'K')) {
    if (!isAppReady()) return;
    e.preventDefault();
    openGlobalSearch();
  }
});
document.getElementById('btn-theme').addEventListener('click', () => {
  const next = currentTheme() === 'dark' ? 'light' : 'dark';
  try { localStorage.setItem('aic_theme', next); } catch (e) {}
  applyTheme(next);
  // 趋势图是内联 SVG：重绘当前页让新主题的变量生效（render 很快，数据不变）
  if (appReady) render(current);
});

// 顶栏「立即签到」：全部启用的账号，逐个出结果（F12 实时进度弹窗）
document.getElementById('btn-checkin').addEventListener('click', () => batchCheckinStream(null, '立即签到'));
document.getElementById('btn-expire').addEventListener('click', e => withLoading(e.currentTarget, async () => {
  try {
    const r = await API.expireCheck(true);
    toast(r.message + (r.data.sent ? ' · 已推送通知' : ''));
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}));

// ---- 多用户（P11）启动与会话
// 这些函数保持在文件末尾：前面的 render / ACT / 事件绑定都是定义阶段，启动时才调用。
let appReady = false;

function isAppReady() { return appReady; }
function isAdmin() { return AUTH.mode === 'multi' && !!(AUTH.user && AUTH.user.role === 'admin'); }
function canUseHost() { return AUTH.mode !== 'multi' || isAdmin(); }
// 仅管理员接口对应的能力（能力探测、存储占用、定时自动备份、云端同步、诊断包、网关设置）：
// single 模式人人可用，多用户下只有管理员。面板据此决定请求不请求、入口显示不显示
function canUseAdminApi() { return AUTH.mode !== 'multi' || isAdmin(); }

function showAuthGate(cfg) {
  appReady = false;
  renderSeq++; // 让正在 await 的 render 失效，401 时不会往隐藏的主界面写骨架/错误卡
  AUTH.config = cfg || AUTH.config;
  const root = document.getElementById('auth-root');
  if (!root) return;
  // 多用户未登录：遮住整个主界面，避免底下的定时刷新还在跑
  document.querySelector('.app').hidden = true;
  root.hidden = false;
  root.innerHTML = pageLogin();
  renderAuthGate();
  // 图标是在 icons.js 里一次性渲染 [data-icon] 的，这里是后插入的节点，要单独补一次
  root.querySelectorAll('[data-icon]').forEach(el => {
    el.innerHTML = svgOf(el.dataset.icon);
    el.classList.add('icon');
  });
  const first = root.querySelector('input[name=username]');
  if (first) first.focus();
}

function showApp() {
  appReady = true;
  const root = document.getElementById('auth-root');
  if (root) { root.hidden = true; root.innerHTML = ''; }
  document.querySelector('.app').hidden = false;
  // 多用户模式才显示管理员入口和退出按钮；single 模式保持原样
  const nav = document.getElementById('nav-admin');
  if (nav) nav.hidden = !isAdmin();
  const navLog = document.getElementById('nav-runlog');
  if (navLog) navLog.hidden = !canUseHost();      // 运行日志是宿主级数据：single 模式和管理员可见
  const logout = document.getElementById('btn-logout');
  if (logout) logout.hidden = AUTH.mode !== 'multi';
  const pwd = document.getElementById('btn-password');
  if (pwd) pwd.hidden = AUTH.mode !== 'multi';
  renderSeq++;
  render('dashboard');
  refreshHealth();
  refreshCapabilities();
}

// 登录后由 auth.js 回调；拿 /me 补齐用户角色，失败就退回登录页
window.onAuthenticated = async () => {
  try {
    AUTH.user = await API.authMe();
    showApp();
  } catch (err) { showAuthGate(AUTH.config); }
};

function refreshHealth() {
  API.health().then(() => setHealth(true)).catch(() => setHealth(false));
}
function refreshCapabilities() {
  getCapabilities().then(caps => {
    if (!caps) return;
    const nav = document.getElementById('nav-switcher');
    if (nav) nav.hidden = (AUTH.mode === 'multi' && !isAdmin()) || !(caps && caps.capabilities && caps.capabilities.login_switch);
  });
}

document.getElementById('btn-password').addEventListener('click', () => {
  openModal('修改密码', `<form id="password-form">
    <p class="hint">改完密码后，其他设备上的登录会立即失效；当前设备会换用新会话。</p>
    <label class="field">当前密码<input name="current" type="password" autocomplete="current-password" required></label>
    <label class="field">新密码<input name="new" type="password" autocomplete="new-password" required placeholder="至少 8 位"></label>
    <label class="field">确认新密码<input name="confirm" type="password" autocomplete="new-password" required></label>
    <div class="form-foot"><button type="button" class="btn ghost" data-act="close-modal">取消</button>
      <button type="button" class="btn primary" data-act="change-password">保存新密码</button></div>
  </form>`);
});

document.getElementById('btn-logout').addEventListener('click', () => withLoading(document.getElementById('btn-logout'), async () => {
  try { await API.authLogout(); } catch (err) { /* 服务端会话已失效也要退回登录页 */ }
  authClearSession();
  showAuthGate(AUTH.config);
}));

// 任意 API 收到 401 都会触发：清会话、停掉主界面渲染、跳登录页
window.addEventListener('aic:unauthorized', () => {
  authClearSession();
  showAuthGate(AUTH.config);
});

(async () => {
  // 用配置接口决定走哪条路：拿不到配置就按 single 处理，保持旧行为
  let cfg = null;
  try { cfg = await API.authConfig(); } catch (err) { cfg = null; }
  AUTH.config = cfg;
  AUTH.mode = cfg && cfg.auth === 'multi' ? 'multi' : 'single';
  if (AUTH.mode === 'multi') {
    const token = authToken();
    if (!token) return showAuthGate(cfg);
    // 有会话先验证，再进主界面；过期 / 伪造的 token 直接回登录页
    try { AUTH.user = await API.authMe(); }
    catch (err) { return showAuthGate(cfg); }
  }
  showApp();
})();
