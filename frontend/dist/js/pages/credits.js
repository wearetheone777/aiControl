// 积分中心
async function pageCredits() {
  const [ledger, exp] = await Promise.all([API.ledger(), API.expiries()]);
  const sum = days => exp.filter(x => x.days_left <= days).reduce((s, x) => s + x.points, 0);
  const notified = exp.filter(x => Object.keys(x.notified_flags || {}).length).length;
  const REASON = { signin: ['accent', '签到'], lottery: ['orange', '抽奖'], task: ['accent', '任务'], expire: ['red', '过期'], adjust: ['gray', '调整'] };
  // 流水说明补全：签到只有平台名，抽奖用 -> 连接奖品
  const noteText = x => !x.note ? '—'
    : x.reason === 'signin' ? `签到奖励 · ${x.note}`
    : x.reason === 'lottery' ? x.note.replace('->', ' · ')
    : x.note;

  const lrows = ledger.map(x => {
    const [cls, name] = REASON[x.reason] || ['gray', x.reason];
    return `<tr>
      <td class="num muted">${fmtDT(x.ts)}</td>
      <td>${esc(noteText(x))}</td>
      <td>${tag(cls, name)}</td>
      <td class="${x.change >= 0 ? 'pos' : 'neg'}">${x.change >= 0 ? '+' : ''}${x.change}</td>
      <td class="num">${x.balance_after}</td>
    </tr>`;
  }).join('');

  const tone = lv => (lv === 'red' ? 'var(--danger)' : lv === 'orange' ? 'var(--warn)' : 'var(--text)');
  const erows = exp.map(x => `<tr>
      <td><div class="cell-person">${avatar(x.alias, x.platform)}<div><b>${esc(x.alias)}</b><small>${esc(x.platform)}</small></div></div></td>
      <td class="num" style="font-weight:600;color:${tone(x.level)}">${x.points}</td>
      <td class="num muted">${x.expire_at}${x.estimated ? `<span class="chip" style="margin-left:6px" title="平台没报过期日，按该平台公开的积分时效规则估算">估算</span>` : ''}</td>
      <td>${tag(x.level, x.days_left + ' 天')}</td>
      <td class="muted">${Object.keys(x.notified_flags || {}).length ? `<span class="chip">${Icon('bell', 12)}已提醒</span>` : '未提醒'}</td>
    </tr>`).join('');
  const estimated = exp.filter(x => x.estimated).length;

  return `
    <div class="stats three">
      ${statCard('30 天内将过期', 'coins', 'warn', sum(30), `${exp.length} 笔`, false)}
      ${statCard('7 天内将过期', 'clock', 'warn', sum(7), `${exp.filter(x => x.days_left <= 7).length} 笔`, sum(7) > 0)}
      ${statCard('已发送提醒', 'bell', 'accent', notified, '同一笔积分只提醒一次', false)}
    </div>
    <div class="card">
      <div class="card-h"><span class="card-title">积分流水</span><span class="card-hint">最近 500 条</span>
        <span class="card-h-actions"><button class="btn sm" data-act="export-ledger-csv">${Icon('send', 13)}导出 CSV</button></span></div>
      <div class="card-b" style="padding-top:8px"><div class="table-wrap"><table>
        <thead><tr><th>时间</th><th>说明</th><th>类型</th><th>变动</th><th>余额</th></tr></thead>
        <tbody>${lrows || emptyRow(5, '暂无流水')}</tbody>
      </table></div></div>
    </div>
    <div class="card">
      <div class="card-h"><span class="card-title">过期清单</span><span class="card-hint">红色 ≤ 7 天 · 橙色 ≤ 30 天${estimated ? ` · ${estimated} 笔为规则估算` : ''}</span>
        <span class="card-h-actions"><button class="btn sm ghost" data-act="export-checkins-csv">${Icon('send', 13)}导出签到记录 CSV</button></span></div>
      <div class="card-b" style="padding-top:8px"><div class="table-wrap"><table>
        <thead><tr><th>账号</th><th>积分</th><th>过期日</th><th>剩余</th><th>通知</th></tr></thead>
        <tbody>${erows || emptyRow(5, '暂无过期积分')}</tbody>
      </table></div></div>
    </div>`;
}
