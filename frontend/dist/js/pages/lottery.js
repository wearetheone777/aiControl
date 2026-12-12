// 抽奖面板
async function pageLottery() {
  const [lots, accts] = await Promise.all([API.lotteries(), API.accounts(), getPlatforms()]);
  if (!lots.length) return `<div class="card">${emptyBlock('暂无抽奖活动', 'gift')}</div>`;
  const opts = accts.map(a => `<option value="${a.id}">${esc(a.alias)}（${a.points_after ?? 0} 积分）</option>`).join('');
  return `<div class="grid-cards">${lots.map(l => {
    const prizes = l.prizes || [];
    const maxW = Math.max(1, ...prizes.map(p => p.weight || 1));
    const ready = l.enabled && accts.length > 0;
    return `<div class="card lottery">
      <div class="lottery-top">
        <div class="cell-person">${avatar(l.name, l.platform)}<div><b>${esc(l.name)}</b><small>${esc(platformName(l.platform))}</small></div></div>
        ${tag(l.enabled ? 'ok' : 'gray', l.enabled ? '进行中' : '已停用')}
      </div>
      <div class="lottery-cost"><span>单次消耗</span><b>${l.cost_points}</b><span>积分</span></div>
      <div class="prizes">${prizes.map(p => `
        <div class="prize">
          <span class="prize-name" title="${esc(p.name)}">${esc(p.name)}</span>
          <span class="prize-bar"><i style="width:${(p.weight || 0) / maxW * 100}%"></i></span>
          <span class="prize-w">${p.weight}%</span>
        </div>`).join('')}</div>
      <div class="lottery-actions">
        <select id="draw-acct-${l.id}" ${accts.length ? '' : 'disabled'}><option value="">选择账号</option>${opts}</select>
        <button class="btn primary sm" data-act="draw" data-id="${l.id}"${ready ? '' : ' disabled'}>${Icon('gift', 14)}抽奖</button>
        <button class="btn sm" data-act="records" data-id="${l.id}">记录</button>
      </div>
    </div>`;
  }).join('')}</div>`;
}

async function openLotteryRecords(id) {
  const recs = await API.lotteryRecords(id);
  const rows = recs.map(r => `<tr>
      <td class="num muted">${fmtDT(r.ts)}</td>
      <td><b>${esc(r.prize)}</b></td>
      <td class="muted">-${r.cost_points}</td>
      <td class="${r.won_points > 0 ? 'pos' : 'muted'}">${r.won_points > 0 ? '+' + r.won_points : '—'}</td>
    </tr>`).join('');
  const total = recs.reduce((s, r) => s + r.won_points - r.cost_points, 0);
  openModal('中奖记录', `
    <p class="hint" style="margin-bottom:12px">共 ${recs.length} 次 · 净收益 <b class="${total >= 0 ? 'pos' : 'neg'}">${total >= 0 ? '+' : ''}${total}</b> 积分</p>
    <div class="table-wrap"><table>
      <thead><tr><th>时间</th><th>奖品</th><th>消耗</th><th>获得</th></tr></thead>
      <tbody>${rows || emptyRow(4, '暂无记录')}</tbody>
    </table></div>`);
}
