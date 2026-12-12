// 总览
async function pageDashboard() {
  const d = await API.dashboard();
  const t = d.today, e = d.expiring;
  const items = e.items || [];
  const expRows = items.length ? items.map(x => `
    <div class="row">
      ${avatar(x.alias, String(x.account_id))}
      <div class="row-main"><b>${esc(x.alias)}</b><small>${x.expire_at} 过期</small></div>
      <span class="pts${x.days_left <= 3 ? ' danger' : ''}">${x.points}<small>积分</small></span>
      ${tag(x.level, x.days_left + ' 天后')}
    </div>`).join('') : emptyBlock('暂无即将过期的积分', 'check');
  const more = e.count > items.length
    ? `<div class="hint" style="text-align:center;padding-top:10px">还有 ${e.count - items.length} 项，见积分中心</div>` : '';

  return {
    html: `
      <div class="stats">
        ${statCard('账号总数', 'user', '', d.accounts.total, `启用中 ${d.accounts.active}`)}
        ${statCard('今日签到成功', 'tasks', 'ok', t.success, `已签到 ${t.already} · 失败 ${t.failed}`)}
        ${statCard('今日获得积分', 'coins', 'accent', '+' + t.gained_points, `流水累计 ${t.ledger_points}`)}
        ${statCard('7 天内过期积分', 'clock', 'warn', e.points_7d, `${e.count} 项即将过期`, e.points_7d > 0)}
      </div>
      <div class="grid-2">
        <div class="card">
          <div class="card-h"><span class="card-title">近 7 日签到趋势</span><span class="card-hint">成功次数</span></div>
          <div class="card-b"><div class="chart" id="trend-chart"></div></div>
        </div>
        <div class="card">
          <div class="card-h"><span class="card-title">即将过期</span><span class="card-hint">按剩余天数排序</span></div>
          <div class="card-b" style="padding-top:4px">${expRows}${more}</div>
        </div>
      </div>
      <div class="card strip">
        <span class="strip-item">任务总数<b>${d.tasks.total}</b></span>
        <span class="strip-item">启用中<b>${d.tasks.enabled}</b></span>
        <span class="strip-item">上次执行<b>${d.tasks.last_run ? fmtDT(d.tasks.last_run) : '尚未运行'}</b></span>
        <button class="btn sm" data-act="go" data-arg="tasks" style="margin-left:auto">查看任务</button>
      </div>`,
    after: () => renderChart(
      document.getElementById('trend-chart'),
      d.trend.map(x => ({ label: x.date.slice(5), value: x.success })),
    ),
  };
}
