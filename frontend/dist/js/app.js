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
  'run-task': el => withLoading(el, async () => {
    const id = +el.dataset.id;
    try {
      const r = await API.runTask(id);
      toast(r.message);
      await render(current);
      openTaskLogs(id);
    } catch (err) { toast(err.message, 'err'); }
  }),
  draw: el => withLoading(el, async () => {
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
  'test-email': el => withLoading(el, async () => {
    try { const r = await API.testEmail(); toast('QQ 邮箱：' + r.message); await render(current); }
    catch (err) { toast(err.message, 'err'); }
  }),
  'test-feishu': el => withLoading(el, async () => {
    try { const r = await API.testFeishu(); toast('飞书：' + r.message); await render(current); }
    catch (err) { toast(err.message, 'err'); }
  }),
  'save-notify': el => withLoading(el, async () => {
    const fd = new FormData(document.getElementById('notify-form'));
    const body = {};
    PLAIN_FIELDS.forEach(k => { body[k] = fd.get(k); });
    NUMBER_FIELDS.forEach(k => { body[k] = Number(fd.get(k)); });
    // 密钥类留空表示"不修改"，所以没有值就不提交
    Object.keys(SECRET_FIELDS).forEach(k => {
      const v = String(fd.get(k) || '').trim();
      if (v) body[k] = v;
    });
    try {
      await API.saveNotifyConfig(body);
      toast('通知设置已保存');
      await render(current);
    } catch (err) { toast(err.message, 'err'); }
  }),
  'clear-secret': el => withLoading(el, async () => {
    const key = el.dataset.arg;
    try {
      await API.saveNotifyConfig({ [key]: '' });
      toast('已清除' + SECRET_FIELDS[key]);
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
    const sent = r.data.email && r.data.email.status === 'sent' || r.data.feishu && r.data.feishu.status === 'sent';
    toast(r.message + (sent ? ' · 已推送通知' : ''));
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}));

API.health().then(() => setHealth(true)).catch(() => setHealth(false));
render('dashboard');
