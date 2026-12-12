// 安卓壳用 ?token=xxx 打开页面：取到后存起来并从地址栏去掉，之后每个 API 请求都带上
(() => {
  const u = new URL(location.href);
  const t = u.searchParams.get('token');
  if (!t) return;
  sessionStorage.setItem('aic_token', t);
  u.searchParams.delete('token');
  history.replaceState(null, '', u.pathname + u.search + u.hash);
})();

// 统一 API 封装
const API = {
  async req(path, opts = {}) {
    const headers = { 'Content-Type': 'application/json', ...(opts.headers || {}) };
    const token = sessionStorage.getItem('aic_token');
    if (token) headers['X-AIC-Token'] = token;
    const r = await fetch(path, { ...opts, headers });
    const ct = r.headers.get('content-type') || '';
    const data = ct.includes('json') ? await r.json() : await r.text();
    if (!r.ok) throw new Error((data && (data.detail || data.message)) || 'HTTP ' + r.status);
    return data;
  },
  get(p) { return this.req(p); },
  post(p, body) { return this.req(p, { method: 'POST', body: body ? JSON.stringify(body) : undefined }); },
  put(p, body) { return this.req(p, { method: 'PUT', body: JSON.stringify(body) }); },
  del(p) { return this.req(p, { method: 'DELETE' }); },
  health: () => API.get('/api/health'),
  dashboard: () => API.get('/api/dashboard'),
  platforms: () => API.get('/api/dashboard/platforms'),
  accounts: () => API.get('/api/accounts'),
  checkins: id => API.get('/api/checkins' + (id ? '?account_id=' + id : '')),
  runCheckin: id => API.post('/api/checkins/run' + (id ? '?account_id=' + id : '')),
  ledger: () => API.get('/api/credits/ledger'),
  expiries: () => API.get('/api/credits/expiries'),
  expireCheck: notify => API.post('/api/credits/expire-check?notify=' + (notify ? 'true' : 'false')),
  tasks: () => API.get('/api/tasks'),
  jobs: () => API.get('/api/tasks/jobs/now'),
  taskRuns: id => API.get('/api/tasks/' + id + '/runs'),
  updateTask: (id, body) => API.put('/api/tasks/' + id, body),
  runTask: id => API.post('/api/tasks/' + id + '/run'),
  lotteries: () => API.get('/api/lottery'),
  lotteryRecords: id => API.get('/api/lottery/' + id + '/records'),
  draw: (id, acct) => API.post(`/api/lottery/${id}/draw?account_id=${acct}`),
  notifications: () => API.get('/api/notify'),
  notifyConfig: () => API.get('/api/notify/config'),
  saveNotifyConfig: body => API.put('/api/notify/config', body),
  testEmail: () => API.post('/api/notify/test-email'),
  testFeishu: () => API.post('/api/notify/test-feishu'),
};
