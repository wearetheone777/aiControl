// 安卓壳用 ?token=xxx 打开页面：取到后存起来并从地址栏去掉，之后每个 API 请求都带上
(() => {
  const u = new URL(location.href);
  const t = u.searchParams.get('token');
  if (!t) return;
  sessionStorage.setItem('aic_token', t);
  u.searchParams.delete('token');
  history.replaceState(null, '', u.pathname + u.search + u.hash);
})();

// CSV 导出用的查询串：空值不拼
function csvQuery(obj) {
  const q = new URLSearchParams();
  Object.entries(obj || {}).forEach(([k, v]) => { if (v !== undefined && v !== null && v !== '') q.set(k, v); });
  const s = q.toString();
  return s ? '?' + s : '';
}

// 所有请求共用的登录头：桌面 / 浏览器壳的访问令牌，多用户模式的会话
function authHeaders(headers = {}) {
  const token = sessionStorage.getItem('aic_token');
  if (token) headers['X-AIC-Token'] = token;
  const session = sessionStorage.getItem('aic_session');
  if (session) headers['Authorization'] = 'Bearer ' + session;
  return headers;
}

// 统一 API 封装
const API = {
  async req(path, opts = {}) {
    const headers = authHeaders({ 'Content-Type': 'application/json', ...(opts.headers || {}) });
    const r = await fetch(path, { ...opts, headers });
    const ct = r.headers.get('content-type') || '';
    const data = ct.includes('json') ? await r.json() : await r.text();
    if (!r.ok) {
      // 保留 status：多用户模式下 401 要清会话并跳登录；登录/初始化自己失败不能把刚拿到的会话清掉，
      // 这几个接口由调用方按错误提示处理，health/config 在未登录时也会被调用。
      const err = new Error((data && (data.detail || data.message)) || 'HTTP ' + r.status);
      err.status = r.status;
      if (r.status === 401
        && !/^\/api\/auth\/(login|init|health|config)$/.test(path)
        && path !== '/api/health'
        && path !== '/api/auth/health') {
        sessionStorage.removeItem('aic_session');
        window.dispatchEvent(new CustomEvent('aic:unauthorized'));
      }
      throw err;
    }
    return data;
  },
  // 流式接口（SSE）：带上和 req 一样的登录头，每来一条 data: 就回调一次 onEvent(解析后的 JSON)。
  // signal 用来中途停止（浏览器会断开连接，服务端就不再往下跑）
  async streamPost(path, body, onEvent, signal) {
    const r = await fetch(path, { method: 'POST', signal,
      headers: authHeaders({ 'Content-Type': 'application/json', Accept: 'text/event-stream' }),
      body: JSON.stringify(body || {}) });
    if (!r.ok) {
      let data = null;
      try { data = await r.json(); } catch (e) { /* 非 JSON 的错误体 */ }
      const err = new Error((data && (data.detail || data.message)) || 'HTTP ' + r.status);
      err.status = r.status;
      if (r.status === 401) {
        sessionStorage.removeItem('aic_session');
        window.dispatchEvent(new CustomEvent('aic:unauthorized'));
      }
      throw err;
    }
    const reader = r.body.getReader(), decoder = new TextDecoder();
    let buf = '';
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const parts = buf.split('\n\n');
      buf = parts.pop();
      parts.forEach(part => {
        const line = part.split('\n').find(l => l.startsWith('data:'));
        if (line) onEvent(JSON.parse(line.slice(5).trim()));
      });
    }
  },
  get(p) { return this.req(p); },
  post(p, body) { return this.req(p, { method: 'POST', body: body ? JSON.stringify(body) : undefined }); },
  put(p, body) { return this.req(p, { method: 'PUT', body: JSON.stringify(body) }); },
  del(p) { return this.req(p, { method: 'DELETE' }); },
  health: () => API.get('/api/health'),
  dashboard: () => API.get('/api/dashboard'),
  platforms: () => API.get('/api/dashboard/platforms'),
  accounts: () => API.get('/api/accounts'),
  addAccount: body => API.post('/api/accounts', body),
  accountGroups: () => API.get('/api/accounts/groups'),
  batchAccounts: body => API.post('/api/accounts/batch', body),
  trashList: () => API.get('/api/accounts/trash'),
  trashRestore: id => API.post('/api/accounts/trash/' + id + '/restore', {}),
  trashPurge: id => API.post('/api/accounts/trash/' + id + '/purge', {}),
  trashPurgeAll: () => API.post('/api/accounts/trash/purge-all', {}),
  updateAccount: (id, body) => API.put('/api/accounts/' + id, body),
  proxies: () => API.get('/api/proxies'),
  createProxy: body => API.post('/api/proxies', body),
  importProxies: body => API.post('/api/proxies/import', body),
  updateProxy: (id, body) => API.put('/api/proxies/' + id, body),
  deleteProxy: id => API.del('/api/proxies/' + id),
  testProxy: id => API.post('/api/proxies/' + id + '/test', {}),
  probeAccount: id => API.post(`/api/accounts/${id}/probe`),
  // 凭据到期前瞻（只读）：续期归属 renew_owner / 续期能力 renew_capability
  credentialExpiry: accountId => API.get('/api/accounts/credential-expiry' + csvQuery({ account_id: accountId })),
  accountPoints: (id, days) => API.get(`/api/accounts/${id}/points` + csvQuery({ days })),
  accountCampaigns: id => API.get(`/api/accounts/${id}/campaigns`),
  accountInvites: id => API.get(`/api/accounts/${id}/invites`),
  accountCommunity: id => API.get(`/api/accounts/${id}/community`),
  refreshAccount: id => API.post(`/api/accounts/${id}/refresh`),
  scanLocal: platform => API.get('/api/import/scan?platform=' + encodeURIComponent(platform)),
  scanAllLocal: () => API.get('/api/import/scan-all'),
  importLocal: body => API.post('/api/accounts/import', body),
  importBatch: body => API.post('/api/accounts/import-batch', body),
  accountsCsv: () => API.get('/api/accounts.csv'),
  taskRunsCsv: (taskId, days) => API.get('/api/tasks/runs.csv' + csvQuery({ task_id: taskId, days })),
  startLogin: body => API.post('/api/login/start', body),
  loginStatus: id => API.get('/api/login/status?session_id=' + encodeURIComponent(id)),
  loginCallback: (id, url) => API.post('/api/login/callback', { session_id: id, url }),
  cancelLogin: id => API.post('/api/login/cancel', { session_id: id }),
  // F100 应用内登录页（安卓）：登录页被关掉、或当初没能打开时，让宿主再开一次
  openLogin: id => API.post('/api/login/open', { session_id: id }),
  checkins: id => API.get('/api/checkins' + (id ? '?account_id=' + id : '')),
  // F132 每日签到状态面板：按日期（YYYY-MM-DD，缺省今天）取概览 + 逐账号明细
  checkinsDaily: date => API.get('/api/checkins/daily' + csvQuery({ date })),
  // 签到质量报表：近 N 天（7 / 14 / 30）按平台聚合的成功率 / 失败分类 / 耗时 / 重试 / 与上期对比
  checkinsQuality: (params = {}) => API.get('/api/checkins/quality' + csvQuery(params)),
  // 签到失败根因（2026-12-29）：八类根因的条数 / 占比 / 账号数 / 代表样本，窗口 7 / 14 / 30 天
  checkinsFailures: (params = {}) => API.get('/api/checkins/failures' + csvQuery(params)),
  checkinHistory: (id, days) => API.get('/api/checkins/history' + csvQuery({ account_id: id, days })),
  runCheckin: id => API.post('/api/checkins/run' + (id ? '?account_id=' + id : '')),
  // 面板一键补跑（2026-12-28）：单条签到记录 / 单个任务 / 显式批量 / 某一天所有可重跑失败。
  // 能不能跑由后端复判（终态失败 / 待完成条件 / 已成功一律 409 并带原因），前端只负责把它显示出来。
  rerunCheckin: id => API.post('/api/checkins/' + id + '/rerun', {}),
  rerunTask: id => API.post('/api/tasks/' + id + '/rerun', {}),
  rerunBatch: targets => API.post('/api/rerun/batch', { targets }),
  rerunFailures: date => API.post('/api/checkins/rerun-failures' + csvQuery({ date }), {}),
  // 千问办公任务中心：每日任务完成与积分收支记录 / 立即执行
  qwenTaskCenter: (days, accountId) => API.get('/api/qwenwork/task-center' + csvQuery({ days, account_id: accountId })),
  qwenTaskCenterRun: (accountId, dryRun) => API.post('/api/qwenwork/task-center/run',
    { account_id: accountId, ...(dryRun ? { dry_run: true } : {}) }),
  qwenTaskCenterRunAll: dryRun => API.post('/api/qwenwork/task-center/run-all', dryRun ? { dry_run: true } : {}),
  // 任务可视化：WorkBuddy 成长任务 / 千问办公 / 小浣熊每日任务统一总览（只读）
  taskVisualization: (days, refresh) => API.get('/api/task-visualization' + csvQuery({ days, refresh: refresh ? 1 : undefined })),
  // 小浣熊每日任务：今日任务状态 / 历史 / 手动执行（单账号、单任务或全部账号）
  xhxTaskCenter: (days, accountId) => API.get('/api/xiaohuanxiong/task-center' + csvQuery({ days, account_id: accountId })),
  xhxTaskCenterRun: (accountId, tasks, dryRun) => API.post('/api/xiaohuanxiong/task-center/run',
    { ...(accountId ? { account_id: accountId } : {}), ...(tasks && tasks.length ? { tasks } : {}),
      ...(dryRun ? { dry_run: true } : {}) }),
  // F131 千问办公：从本机浏览器登录态导入（扫描本机 Chrome / Edge，不需要扩展）
  qwenBrowserScan: () => API.get('/api/qwenwork/browser-scan'),
  qwenBrowserImport: body => API.post('/api/qwenwork/browser-import', body),
  ledger: () => API.get('/api/credits/ledger'),
  // 每日账目自检：本地流水净额 vs 平台余额变化（只读）
  creditsDailyAudit: params => API.get('/api/credits/daily-audit' + csvQuery(params)),
  // 账目自检异常清单（可逐条看：类型 / 差额 / 平台原文 / 建议动作）+ 单条幂等重算 + 重算历史
  auditItems: (params = {}) => API.get('/api/credits/audit-items' + csvQuery(params)),
  auditRecalc: itemId => API.post('/api/credits/audit-items/recalc' + csvQuery({ item_id: itemId }), {}),
  auditHistory: (params = {}) => API.get('/api/credits/audit-items/history' + csvQuery(params)),
  ledgerCsv: (id, days) => API.get('/api/credits/ledger.csv' + csvQuery({ account_id: id, days })),
  // 统一数据导出（四数据集 × CSV/JSON，默认脱敏）：导出前的行数预览 + 导出（正文与响应头一起拿）
  exportPreview: (params = {}) => API.get('/api/export' + csvQuery({ ...params, preview: 1 })),
  async exportData(params = {}) {
    // 不走 API.req：导出要的是正文 + 响应头里的行数 / 截断标记 / 文件名（req 只回解析后的正文）
    const r = await fetch('/api/export' + csvQuery(params), { headers: authHeaders({}) });
    if (!r.ok) {
      let detail = '';
      try { const data = await r.json(); detail = (data && (data.detail || data.message)) || ''; } catch (e) { /* 非 JSON 错误体 */ }
      const err = new Error(detail || 'HTTP ' + r.status);
      err.status = r.status;
      throw err;
    }
    const text = await r.text();
    const headerNum = name => {
      const raw = r.headers.get(name);
      if (raw === null || raw === '') return null;
      const n = Number(raw);
      return Number.isFinite(n) ? n : null;
    };
    const disposition = r.headers.get('content-disposition') || '';
    const named = /filename="([^"]+)"/.exec(disposition);
    return {
      text,
      dataset: r.headers.get('X-Export-Dataset') || params.dataset || '',
      format: r.headers.get('X-Export-Format') || params.format || 'csv',
      rows: headerNum('X-Export-Rows'), limit: headerNum('X-Export-Limit'),
      truncated: r.headers.get('X-Export-Truncated') === '1',
      filename: named ? named[1] : ('aicontrol-' + (params.dataset || 'export') + '.' + (params.format || 'csv')),
    };
  },
  checkinsCsv: (id, days) => API.get('/api/checkins.csv' + csvQuery({ account_id: id, days })),
  resendNotify: id => API.post('/api/notify/resend', { id }),
  autoBackups: () => API.get('/api/backup/auto'),
  runAutoBackup: () => API.post('/api/backup/auto'),
  restoreAutoBackup: (filename, mode) => API.post('/api/backup/auto/restore', { filename, mode }),
  expiries: () => API.get('/api/credits/expiries'),
  // 积分到期预测（只读）：未来 N 天按日聚合 + 按账号清单；金额未知的条目 points=null，不当 0
  expiryForecast: days => API.get('/api/credits/expiry-forecast' + csvQuery({ days })),
  // F129 积分到期面板：概览口径 + 逐笔清单（平台通道、账号、紧急度、提醒状态）
  expiryBoard: () => API.get('/api/credits/expiry-board'),
  // 账号健康总览（只读聚合）：每账号一行，sort=severity|name|last_auth|platform，days 默认 7
  healthAccounts: (params = {}) => API.get('/api/health/accounts' + csvQuery(params)),
  // 凭据告警未读台账（2026-12-29）：没有配通知渠道时，面板首页是告警唯一出口。
  // 后端按 (账号, 事件类型, 日期) 去重落库，点掉才清；read 传 {all:true} 或 {ids:[..]}
  credAlerts: () => API.get('/api/credential-alerts'),
  credAlertsRead: body => API.post('/api/credential-alerts/read', body),
  // 告警一键处理（2026-12-29）：登记本次动作 + 后端只读重查。已解决 → 该条归档；没解决 → 保留并写回结果。
  // 只做这两件事：不重登、不改凭据、不签到、不跑演练——落点由后端给的 route 交给面板导航。
  credAlertAct: body => API.post('/api/credential-alerts/act', body),
  // 一键体检报告（只读聚合）：六类现状 + 与命令行同一份 Markdown，days=1..30（面板给 7 / 14 / 30）
  healthReport: (params = {}) => API.get('/api/health/report' + csvQuery(params)),
  // 一键诊断（只读）：与 python -m app.tools.doctor 同一份结论——markdown 是 CLI 打印的那份文本，
  // report 是 CLI --json 打印的那个结构；页面不算任何一项数字
  diagnosticsOverview: (params = {}) => API.get('/api/diagnostics/overview' + csvQuery(params)),
  // 凭据健康周报（只读聚合，2026-12-29）：与 python -m app.tools.weekly_credential 同一份 Markdown，
  // week=this|last；返回 Markdown（中英各一份）+ 四块结构化数据（本周 vs 上周 / 已修复 / 即将到期 / Top3）
  credentialWeekly: (params = {}) => API.get('/api/credentials/weekly' + csvQuery(params)),
  // 周报存档清单（只读，2026-12-29）：最近 N 周（默认 12）的已存档周报摘要，健康页「历史周」下拉用；
  // 传 archived=<该周任意一天> 给上面的 credentialWeekly 就是读那一周的存档（不重算）
  credentialWeeklyHistory: (params = {}) => API.get('/api/credentials/weekly/history' + csvQuery(params)),
  // 把 WorkBuddy 逐包「平台奖励积分」的精确到期时刻 + 来源标签同步进 point_expiries
  expirySync: accountId => API.post('/api/credits/expiry-sync' + csvQuery({ account_id: accountId })),
  // 余额趋势：accountId 传空是全部账号合计，days 是 7 / 14 / 30
  creditTrend: (accountId, days) => API.get('/api/credits/trend?' + new URLSearchParams(
    { ...(accountId ? { account_id: accountId } : {}), days: days || 30 })),
  // F133 积分中心「一天以内」：该日 0–23 时每小时一个桶（签到得分 / 获得 / 消耗 / 笔数）
  creditsHourly: (accountId, date) => API.get('/api/credits/hourly' + csvQuery({ account_id: accountId, date })),
  creditPlatforms: days => API.get('/api/credits/by-platform' + (days ? '?days=' + days : '')),
  // 30 天趋势（余额 / 签到成功率 / 到期积分）：metric=balance|checkin_rate|expiry，group_by=account|platform
  // 未知日由后端给 value=null + known=false，前端据此断开，不画成 0
  trends: (params = {}) => API.get('/api/trends' + csvQuery(params)),
  todos: () => API.get('/api/dashboard/todos'),
  expireCheck: notify => API.post('/api/credits/expire-check?notify=' + (notify ? 'true' : 'false')),
  tasks: () => API.get('/api/tasks'),
  jobs: () => API.get('/api/tasks/jobs/now'),
  taskRuns: id => API.get('/api/tasks/' + id + '/runs'),
  createTask: body => API.post('/api/tasks', body),
  taskTemplates: () => API.get('/api/tasks/templates'),
  createTaskFromTemplate: (key, body) => API.post('/api/tasks/templates/' + encodeURIComponent(key), body || {}),
  updateTask: (id, body) => API.put('/api/tasks/' + id, body),
  deleteTask: id => API.del('/api/tasks/' + id),
  cancelRetry: id => API.del('/api/tasks/' + id + '/retry'),
  runTask: id => API.post('/api/tasks/' + id + '/run'),
  // 动作目录（任务编辑器、成长中心设置据此渲染）与按账号执行
  actions: () => API.get('/api/actions'),
  saveGrowthPolicy: body => API.put('/api/actions/growth', body),
  accountActions: id => API.get('/api/accounts/' + id + '/actions'),
  runAction: (id, body) => API.post('/api/accounts/' + id + '/actions/run', body),
  lotteries: () => API.get('/api/lottery'),
  notifications: event => API.get('/api/notify' + (event ? '?event=' + encodeURIComponent(event) : '')),
  // 通知历史页：渠道 / 状态 / 时间筛选（status=undelivered 是全部未送达）+ 未送达重投（服务端原子幂等）
  notifyHistory: (params = {}) => API.get('/api/notify' + csvQuery(params)),
  // 定时作业区：周期 / 下次运行 / 上次结果与耗时 / 连续失败（从未运行 last_run=null）
  jobsOverview: () => API.get('/api/jobs/overview'),
  // 每日自动备份演练的最近几次结论（作业区「上次结论 + 逐表对账」用；limit 默认 5）
  backupDrillHistory: (limit) => API.get('/api/backup/drill/history?limit=' + encodeURIComponent(limit || 5)),
  notifyConfig: () => API.get('/api/notify/config'),
  saveNotifyConfig: body => API.put('/api/notify/config', body),
  testChannel: key => API.post('/api/notify/test', { channel: key }),
  reportPreview: () => API.get('/api/notify/report'),
  sendReport: () => API.post('/api/notify/report'),
  // F98 配额卡：预览 / 立即推送（自定义 Webhook 的 JSON 里带 card 字段）
  quotaCardPreview: () => API.get('/api/notify/quota-card'),
  sendQuotaCard: () => API.post('/api/notify/quota-card'),
  // 自定义平台（请求模板）与加密备份
  customPlatforms: () => API.get('/api/platforms'),
  customPlatform: key => API.get('/api/platforms/' + encodeURIComponent(key)),
  createPlatform: body => API.post('/api/platforms', body),
  updatePlatform: (key, body) => API.put('/api/platforms/' + encodeURIComponent(key), body),
  deletePlatform: key => API.del('/api/platforms/' + encodeURIComponent(key)),
  testPlatform: (key, body) => API.post('/api/platforms/' + encodeURIComponent(key) + '/test', body),
  // F08：从 HAR 文件猜一份自定义平台的草稿（只猜不存）
  importHar: har => API.post('/api/platforms/har-import', { har }),
  // F02 补：本地抓包代理（只绑 127.0.0.1）—— 状态 / 开始 / 停止 / 清空 / 抓到的请求 / 生成草稿
  captureStatus: () => API.get('/api/capture/status'),
  captureStart: body => API.post('/api/capture/start', body || {}),
  captureStop: () => API.post('/api/capture/stop', {}),
  captureClear: () => API.post('/api/capture/clear', {}),
  captureFlows: (limit = 50) => API.get('/api/capture/flows?limit=' + limit),
  captureDraft: () => API.post('/api/capture/draft', {}),
  backupPlan: include => API.post('/api/backup/plan', { include_credentials: !!include }),
  exportBackup: (passphrase, include_credentials = true) => API.post('/api/backup/export', { passphrase, include_credentials }),
  previewBackup: (file, passphrase) => API.post('/api/backup/preview', { file, passphrase }),
  importBackup: (file, passphrase, mode) => API.post('/api/backup/import', { file, passphrase, mode }),
  // F104 云端同步（WebDAV）：配置、测试连接、立即同步、列出云端备份、从云端还原（多用户下仅管理员）
  syncConfig: () => API.get('/api/sync/config'),
  saveSyncConfig: body => API.put('/api/sync/config', body),
  testSync: body => API.post('/api/sync/test', body || {}),
  runSync: () => API.post('/api/sync/upload'),
  syncList: () => API.get('/api/sync/list'),
  restoreSync: (filename, mode) => API.post('/api/sync/restore', { filename, mode }),
  // 桌面能力：宿主能力矩阵与通道开关、WorkBuddy 密钥、客户端代发自检、留证截图、界面点击校准
  capabilities: () => API.get('/api/capabilities'),
  saveCapabilities: body => API.put('/api/capabilities', body),
  hostStepUp: action => API.post('/api/host/step-up', { action }),
  getWorkbuddyKey: body => API.post('/api/host/workbuddy-key', body),
  clearWorkbuddyKey: () => API.del('/api/host/workbuddy-key'),
  rpcTest: () => API.post('/api/host/rpc-test'),
  screenshot: path => API.get('/api/screenshots?path=' + encodeURIComponent(path)),
  guiWindows: title => API.get('/api/host/gui/windows?title=' + encodeURIComponent(title || '')),
  guiTest: body => API.post('/api/host/gui/test', body),
  // API 网关：设置与状态、Key 管理、用量
  gateway: () => API.get('/api/gateway'),
  saveGateway: body => API.put('/api/gateway', body),
  gatewayKeys: () => API.get('/api/gateway/keys'),
  createGatewayKey: body => API.post('/api/gateway/keys', body),
  updateGatewayKey: (id, body) => API.put('/api/gateway/keys/' + id, body),
  deleteGatewayKey: id => API.del('/api/gateway/keys/' + id),
  gatewayUsage: days => API.get('/api/gateway/usage?days=' + (days || 7)),
  gatewayRequests: (params = {}) => API.get('/api/gateway/requests' + csvQuery(params)),
  gatewayRequestsCsv: (params = {}) => API.get('/api/gateway/requests.csv' + csvQuery(params)),
  gatewayPoolHealth: () => API.get('/api/gateway/pool-health'),
  gatewayPoolRevive: id => API.post('/api/gateway/pool-health/' + id + '/revive'),
  gatewayPoolProbe: id => API.post('/api/gateway/pool-health/' + id + '/probe'),
  // F125 / F126 成长任务中心与旅行巡检（WorkBuddy）
  growthTasks: (params = {}) => API.get('/api/growth/tasks' + csvQuery(params)),
  runGrowthTasks: body => API.post('/api/growth/tasks/run', body || {}),
  growthTravel: (params = {}) => API.get('/api/growth/travel' + csvQuery(params)),
  runGrowthTravel: body => API.post('/api/growth/travel/run', body || {}),
  // F127 / F128 积分构成与余额采样
  creditsComposition: (params = {}) => API.get('/api/credits/composition' + csvQuery(params)),
  creditsBalanceHistory: (params = {}) => API.get('/api/credits/balance-history' + csvQuery(params)),
  // F122 账号级模型规则
  gatewayModelRules: () => API.get('/api/gateway/model-rules'),
  createGatewayModelRule: body => API.post('/api/gateway/model-rules', body),
  updateGatewayModelRule: (id, body) => API.put('/api/gateway/model-rules/' + id, body),
  deleteGatewayModelRule: id => API.del('/api/gateway/model-rules/' + id),
  applyGatewayModelRule: (id, body) => API.post('/api/gateway/model-rules/' + id + '/apply', body),
  // F53 补：主动模型配额探测（手动；会花 1 token 级的真实额度）
  gatewayPoolProbeModels: id => API.post('/api/gateway/pool-health/' + id + '/probe-models'),
  // P0-1 价格目录（内置 + 本地覆盖）
  gatewayPricing: () => API.get('/api/gateway/pricing'),
  saveGatewayPricing: body => API.put('/api/gateway/pricing', body),
  // P0-2 本机客户端接入：检出、预览、写入（写前备份）、恢复
  gatewayClients: (params = {}) => API.get('/api/gateway/clients' + csvQuery(params)),
  gatewayClientsPreview: body => API.post('/api/gateway/clients/preview', body),
  gatewayClientsApply: body => API.post('/api/gateway/clients/apply', body),
  gatewayClientsRestore: body => API.post('/api/gateway/clients/restore', body),
  // 登录态切换：客户端检出、建档、切换、回滚、绑定账号；preflight 只算不切（GET，后端不写任何文件）
  switcherClients: () => API.get('/api/switcher/clients'),
  switcherPreflight: (client, uid) => API.get('/api/switcher/preflight?' + new URLSearchParams({ client, uid })),
  // ZCode provider 对齐（只读巡检）：每日凭据前瞻里那次检查的同一份逻辑，面板「重新检查」用
  switcherZcodeAlignment: () => API.get('/api/switcher/zcode/provider-alignment'),
  switcherSnapshot: body => API.post('/api/switcher/snapshot', body),
  switcherSwitch: body => API.post('/api/switcher/switch', body),
  switcherRollback: body => API.post('/api/switcher/rollback', body),
  switcherBind: body => API.post('/api/switcher/bind', body),
  // 浏览器兜底（P10）：状态、首次登录、关闭会话
  browserStatus: id => API.get('/api/browser/status?account_id=' + encodeURIComponent(id)),
  browserLogin: body => API.post('/api/browser/login', body),
  browserClose: id => API.post('/api/browser/close', { account_id: id }),
  // P11 多用户：认证与管理员接口。single 模式下这些接口不用，页面不会调。
  authConfig: () => API.get('/api/auth/config'),
  authInit: body => API.post('/api/auth/init', body),
  authRegister: body => API.post('/api/auth/register', body),
  authLogin: body => API.post('/api/auth/login', body),
  changePassword: body => API.put('/api/auth/password', body),
  authLogout: () => API.post('/api/auth/logout'),
  authMe: () => API.get('/api/auth/me'),
  adminUsers: () => API.get('/api/admin/users'),
  adminOrphans: () => API.get('/api/admin/orphans'),
  transferOrphan: (ownerId, toUserId) => API.post('/api/admin/orphans/' + ownerId + '/transfer', { to_user_id: toUserId }),
  purgeOrphan: ownerId => API.post('/api/admin/orphans/' + ownerId + '/purge', {}),
  createUser: body => API.post('/api/admin/users', body),
  updateUser: (id, body) => API.put('/api/admin/users/' + id, body),
  deleteUser: (id, query = '') => API.del('/api/admin/users/' + id + query),
  audit: (limit = 50, offset = 0, username = '', action = '') => {
    const q = new URLSearchParams({ limit, offset });
    if (username) q.set('username', username);
    if (action) q.set('action', action);
    return API.get('/api/admin/audit?' + q.toString());
  },
  adminSettings: () => API.get('/api/admin/settings'),
  saveAdminSettings: body => API.put('/api/admin/settings', body),
  // F71 全局搜索：账号 / 任务 / 通知记录 / 网关请求日志 / 任务执行日志
  search: (q, limit) => API.get('/api/search' + csvQuery({ q, limit })),
  // F87 存储占用与清理
  storage: () => API.get('/api/maintenance/storage'),
  cleanupStorage: () => API.post('/api/maintenance/cleanup', {}),
};
