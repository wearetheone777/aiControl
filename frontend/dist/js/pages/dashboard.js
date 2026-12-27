// 总览
const TODO_ICON = { no_session: 'user', restricted: 'alert', not_run: 'tasks', checkin_failed: 'alert',
  retry_pending: 'clock', expire: 'coins', cred_expiring: 'refresh', no_channel: 'bell' };

async function pageDashboard() {
  // 待办 / 余额趋势失败要单独记下来：失败不能被当成「一切正常」或「还没有快照」的空态
  let todosErr = '', trendErr = '';
  const errMsg = err => (err && err.message) || '请求失败';
  const [d, todos, trend] = await Promise.all([
    API.dashboard(),
    API.todos().catch(err => { todosErr = errMsg(err); return { items: [], count: 0, issues: 0 }; }),
    API.creditTrend(null, 14).catch(err => { trendErr = errMsg(err); return null; })]);
  const t = d.today, e = d.expiring;
  const items = e.items || [];
  const expRows = items.length ? items.map(x => `
    <div class="row">
      ${avatar(x.alias, String(x.account_id))}
      <div class="row-main"><b title="${esc(x.alias)}">${esc(x.alias)}</b><small>${esc(fmtDate(x.expire_at))} 过期${x.estimated ? '（按平台规则估算）' : ''}</small></div>
      <span class="pts${x.days_left <= 3 ? ' danger' : ''}">${x.points}<small>积分</small></span>
      ${tag(x.level, x.days_left <= 0 ? '今天到期' : x.days_left + ' 天后')}
    </div>`).join('') : emptyBlock('暂无即将过期的积分', 'check');
  const more = e.count > items.length
    ? `<div class="hint" style="text-align:center;padding-top:10px">还有 ${e.count - items.length} 项，见积分中心</div>` : '';

  const todoRows = todosErr ? emptyBlock('待办加载失败：' + todosErr, 'alert') + retryBlock() : (todos.items || []).length ? todos.items.map(x => `
    <div class="row todo ${x.level}">
      ${Icon(TODO_ICON[x.key] || 'bell', 15)}
      <div class="row-main"><b>${esc(x.title)}</b><small>${esc(x.detail)}</small></div>
      ${x.count ? `<span class="pts">${x.count}<small>项</small></span>` : ''}
      <button class="btn sm ghost" data-act="${x.action === 'checkin' ? 'checkin-now' : 'go'}"
        ${x.action === 'checkin' ? '' : `data-arg="${x.page}"`}>${x.action === 'checkin' ? '去签到' : '查看'}</button>
    </div>`).join('') : `<div class="all-clear">${Icon('check', 16)}一切正常，没有要处理的事</div>`;

  const balancePoints = (trend?.points || []).map(p => ({ label: p.date.slice(5), value: p.balance, observed: p.observed }));
  const change = trend?.change;
  const balanceCard = trendErr ? emptyBlock('余额趋势加载失败：' + trendErr, 'alert') + retryBlock() : trend && !trend.empty ? `
    <div class="chart" id="balance-chart"></div>
    <p class="hint">余额取平台回读到的真实值，${trend.coverage.observed}/${trend.coverage.days} 天有快照${trend.coverage.observed === trend.coverage.days ? '' : '，其余沿用上一次（图上空心点）'}。
      ${change ? `两周内${change > 0 ? '多了 ' + change : '少了 ' + Math.abs(change)} 分。` : ''}</p>`
    : `${emptyBlock('还没有余额快照', 'coins')}<p class="hint" style="text-align:center">给账号加一个「刷新余额」动作，或在任务里勾上它，就会开始记录每天的真实余额。</p>`;

  // F78 首页卡片显隐：被隐藏的卡片直接不出现在 HTML 里（偏好存 localStorage）；排序在下面按 dashCardOrder() 放进同一个网格
  const show = dashCardVisible;
  const statsHtml = show('stats') ? `<div class="stats wide">
        ${statCard('账号总数', 'user', '', d.accounts.total, `启用中 ${d.accounts.active}`)}
        ${statCard('今日签到成功', 'tasks', 'ok', t.success, `已签到 ${t.already} · 失败 ${t.failed}`)}
        ${statCard('今日获得积分', 'coins', 'accent', '+' + fmtInt(t.gained_points, '0'), `流水累计 ${t.ledger_points}`)}
        ${statCard('待处理', 'alert', todosErr ? 'warn' : (todos.count ? 'warn' : 'ok'), todosErr ? '—' : todos.count,
          todosErr ? esc('待办读取失败：' + todosErr) : (todos.count ? `共 ${todos.issues} 件事 · 7 天内过期 ${e.points_7d} 分` : '一切正常'), !!todosErr)}
      </div>` : '';
  const trendCard = `<div class="card">
          <div class="card-h"><span class="card-title">近 7 日签到趋势</span><span class="card-hint">成功次数</span></div>
          <div class="card-b"><div class="chart" id="trend-chart"></div></div>
        </div>`;
  const balanceCardHtml = `<div class="card">
          <div class="card-h"><span class="card-title">近 14 日余额</span><span class="card-hint">全部账号合计</span></div>
          <div class="card-b">${balanceCard}</div>
        </div>`;
  const todoCard = `<div class="card">
          <div class="card-h"><span class="card-title">待办</span><span class="card-hint">${todos.count ? todos.count + ' 项要处理' : '出问题时才出现'}</span>
            <button class="btn sm ghost" data-act="go" data-arg="settings" style="margin-left:auto">通知设置</button></div>
          <div class="card-b" style="padding-top:4px">${todoRows}</div>
        </div>`;
  const expiringCard = `<div class="card">
          <div class="card-h"><span class="card-title">即将过期</span><span class="card-hint">按剩余天数排序</span></div>
          <div class="card-b" style="padding-top:4px">${expRows}${more}</div>
        </div>`;
  const stripHtml = show('tasks') ? `<div class="card strip wide">
        <span class="strip-item">任务总数<b>${d.tasks.total}</b></span>
        <span class="strip-item">启用中<b>${d.tasks.enabled}</b></span>
        <span class="strip-item">上次执行<b>${d.tasks.last_run ? fmtDT(d.tasks.last_run) : '尚未运行'}</b></span>
        <button class="btn sm" data-act="go" data-arg="tasks" style="margin-left:auto">查看任务</button>
      </div>` : '';
  // F78 排序：六块按设置的先后放进同一个两列网格，指标卡和任务条占满整行；全部隐藏时给兜底提示
  const blocks = { stats: statsHtml, trend: show('trend') ? trendCard : '', balance: show('balance') ? balanceCardHtml : '',
    todo: show('todo') ? todoCard : '', expiring: show('expiring') ? expiringCard : '', tasks: stripHtml };
  const shown = dashCardOrder().map(key => blocks[key]).filter(Boolean);
  const allHidden = shown.length ? '' : `<div class="card"><div class="card-b">${emptyBlock('首页卡片都已隐藏', 'inbox')}
        <p class="hint" style="text-align:center">到「通知与平台 → 外观 → 首页卡片」里可以把它们重新打开。</p></div></div>`;
  return {
    html: shown.length ? `<div class="dash-grid">${shown.join('')}</div>` : allHidden,
    after: () => {
      renderChart(document.getElementById('trend-chart'),
        d.trend.map(x => ({ label: x.date.slice(5), value: x.success })));
      if (balancePoints.length) {
        renderChart(document.getElementById('balance-chart'), balancePoints, {
          tip: p => `<b>${p.value}</b> 积分 · ${esc(p.label)}${p.observed ? '' : '（沿用上次快照）'}`,
        });
      }
    },
  };
}
