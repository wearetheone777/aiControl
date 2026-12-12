// 账号详情
async function pageAccounts() {
  const accts = await API.accounts();
  const rows = accts.map(a => {
    let status;
    if (a.status === 'expired') status = tag('no_session');
    else if (a.status !== 'active') status = tag('none', '已停用');
    else status = tag(a.today_result || 'none', a.today_result ? undefined : '未签到');
    const ok = (a.success_list || []).length, fail = (a.fail_list || []).length;
    return `<tr>
      <td><div class="cell-person">${avatar(a.alias, a.platform)}<div><b>${esc(a.alias)}</b><small>${esc(a.platform_name || a.platform)}</small></div></div></td>
      <td>${status}</td>
      <td>${a.today_gained > 0 ? `<span class="pos">+${a.today_gained}</span>` : '<span class="muted">—</span>'}</td>
      <td class="num muted">${a.points_before ?? '—'}<span class="arrow">${Icon('arrow', 13)}</span><b class="after">${a.points_after ?? '—'}</b></td>
      <td class="muted">累计 <b>${a.total_days}</b><span class="sep">·</span>连续 <b>${a.streak_days}</b></td>
      <td>${tag('ok', ok + ' 成功')}${fail ? tag('failed', fail + ' 失败') : ''}</td>
      <td style="text-align:right"><button class="btn sm ghost" data-act="detail" data-id="${a.id}">明细</button></td>
    </tr>`;
  }).join('');
  return `<div class="card">
    <div class="card-h"><span class="card-title">全部账号</span><span class="card-hint">共 ${accts.length} 个</span></div>
    <div class="card-b" style="padding-top:8px"><div class="table-wrap"><table>
      <thead><tr><th>账号</th><th>今日签到</th><th>获得积分</th><th>签到前 → 签到后</th><th>签到天数</th><th>成功 / 失败</th><th></th></tr></thead>
      <tbody>${rows || emptyRow(7, '暂无账号')}</tbody>
    </table></div></div>
  </div>`;
}

async function openAccountDetail(id) {
  const [accts, recs] = await Promise.all([API.accounts(), API.checkins(id)]);
  const a = accts.find(x => x.id === id);
  if (!a) return toast('账号不存在', 'err');
  const rows = recs.map(r => `<tr>
      <td class="num muted">${r.checkin_date}</td>
      <td>${tag(r.result)}</td>
      <td class="${r.gained_points > 0 ? 'pos' : 'muted'}">${r.gained_points > 0 ? '+' + r.gained_points : '—'}</td>
      <td class="num muted">${r.points_before}<span class="arrow">${Icon('arrow', 12)}</span><b class="after">${r.points_after}</b></td>
      <td class="num muted">${r.streak_days} 天</td>
    </tr>`).join('');
  openModal(`${a.alias} · 签到明细`, `
    <div class="summary">
      ${avatar(a.alias, a.platform)}
      <div class="summary-grid">
        <div><span>当前积分</span><b>${a.points_after ?? 0}</b></div>
        <div><span>连续签到</span><b>${a.streak_days} 天</b></div>
        <div><span>累计签到</span><b>${a.total_days} 天</b></div>
        <div><span>成功 / 失败</span><b>${(a.success_list || []).length} / ${(a.fail_list || []).length}</b></div>
      </div>
    </div>
    <div class="table-wrap"><table>
      <thead><tr><th>日期</th><th>结果</th><th>获得</th><th>积分变化</th><th>连续</th></tr></thead>
      <tbody>${rows || emptyRow(5, '暂无签到记录')}</tbody>
    </table></div>`);
}
