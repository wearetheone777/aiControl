// 应用入口：路由、渲染、事件委托
const PAGES = {
  dashboard: ['总览', '今日签到与积分全景', pageDashboard, true],
  accounts: ['账号详情', '每个 AI 账号的签到与积分情况', pageAccounts],
  credits: ['积分中心', '流水明细与过期预警', pageCredits],
  tasks: ['任务可视化', '自动化任务编排与执行记录', pageTasks],
  lottery: ['抽奖面板', '积分抽奖与中奖记录', pageLottery],
  settings: ['通知与平台', '通知通道配置与平台支持清单', pageSettings],
};
let current = 'dashboard';
let renderSeq = 0;

async function render(page) {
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
    c.innerHTML = `<div class="card">${emptyBlock('加载失败：' + err.message, 'alert')}</div>`;
  }
}

const ACT = {
  go: el => render(el.dataset.arg),
  detail: el => openAccountDetail(+el.dataset.id),
  logs: el => openTaskLogs(+el.dataset.id),
  records: el => openLotteryRecords(+el.dataset.id),
  // 账号详情里的余额趋势切换 7 / 14 / 30 天
  'trend-days': el => {
    document.querySelectorAll('#modal-root [data-act=trend-days]')
      .forEach(b => b.classList.toggle('active', b === el));
    drawBalanceTrend(+el.dataset.id, +el.dataset.days);
  },
  'add-account': () => openAddAccount(),
  // 待办里的"去签到"：和顶栏那个按钮同一件事，省得先跳页再找按钮
  'checkin-now': el => withLoading(el, async () => {
    try { const r = await API.runCheckin(); toast(r.message); await render(current); }
    catch (err) { toast(err.message, 'err'); }
  }),
  'edit-credential': el => openCredentialEditor(+el.dataset.id),
  'close-modal': () => closeModal(),
  'scan-local': el => scanLocal(el),
  'import-local': el => importLocal(el),
  'start-login': el => startLogin(el),
  'cancel-login': el => cancelLogin(el),
  'copy-login-url': el => copyLoginUrl(el),
  'open-login-url': el => openLoginUrl(el),
  'paste-callback': el => pasteCallback(el),
  'save-account': el => saveAccount(el),
  'save-credential': el => saveCredential(el),
  'new-task': () => openTaskEditor(),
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
  'run-task': el => withLoading(el, async () => {
    const id = +el.dataset.id;
    try {
      const r = await API.runTask(id);
      toast(r.message);
      await render(current);
      openTaskLogs(id);
    } catch (err) { toast(err.message, 'err'); }
  }),  draw: el => withLoading(el, async () => {
    const id = +el.dataset.id;
    const acct = document.getElementById('draw-acct-' + id).value;
    if (!acct) return toast('请先选择账号', 'err');
    try {
      const r = await API.draw(id, acct);
      toast(r.ok ? `抽奖结果：${r.data.prize}（${r.data.won_points > 0 ? '+' + r.data.won_points : '未中奖'}）` : r.message, r.ok ? 'ok' : 'err');
      await render(current);
      openLotteryRecords(id);
    } catch (err) { toast(err.message, 'err'); }
  }),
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
// 弹窗里的联动：选平台后换凭据表单；任务编辑器里换了范围或勾了动作后，重新判断能勾的动作和成长中心子项
modalRoot.addEventListener('change', e => {
  if (e.target.dataset.change === 'add-platform') renderAddPlatform();
  if (e.target.closest('#task-form')) syncTaskEditor();
});
modalRoot.addEventListener('input', e => { if (e.target.id === 'task-cron') syncCronHint(); });
// 通知设置是个真正的表单：在输入框里按回车等于点保存
content.addEventListener('submit', e => {
  if (e.target.id !== 'notify-form') return;
  e.preventDefault();
  ACT['save-notify'](e.target.querySelector('[type=submit]'));
});
content.addEventListener('change', async e => {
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

document.getElementById('btn-checkin').addEventListener('click', e => withLoading(e.currentTarget, async () => {
  try { const r = await API.runCheckin(); toast(r.message); await render(current); }
  catch (err) { toast(err.message, 'err'); }
}));
document.getElementById('btn-expire').addEventListener('click', e => withLoading(e.currentTarget, async () => {
  try {
    const r = await API.expireCheck(true);
    toast(r.message + (r.data.sent ? ' · 已推送通知' : ''));
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}));

API.health().then(() => setHealth(true)).catch(() => setHealth(false));
render('dashboard');
