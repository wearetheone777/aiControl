// 抽奖面板：平台真实抽奖（百度搭子，实时读平台次数/奖池/中奖记录）+ 本地奖池活动（配置权重随机）
async function pageLottery() {
  const [lots, accts] = await Promise.all([API.lotteries(), API.accounts()]);
  if (!lots.length) return `<div class="card">${emptyBlock('暂无抽奖活动', 'gift')}</div>`;
  const realLots = lots.filter(l => l.real);
  const localLots = lots.filter(l => !l.real);

  const localCards = localLots.map(l => {
    const prizes = l.prizes || [];
    const maxW = Math.max(1, ...prizes.map(p => p.weight || 1));
    const pool = accts.filter(a => !a.demo);
    const opts = pool.map(a => `<option value="${a.id}">${esc(a.alias)}${a.username ? '（@' + esc(a.username) + '）' : ''} · ${a.points_after ?? 0} 积分</option>`).join('');
    const ready = l.enabled && pool.length > 0;
    return `<div class="card lottery">
      <div class="lottery-top">
        <div class="cell-person">${avatar(l.name, l.platform)}<div><b>${esc(l.name)}</b><small>${esc(platformName(l.platform))} · 本地奖池</small></div></div>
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
        <select id="draw-acct-${l.id}" ${pool.length ? '' : 'disabled'}><option value="">选择账号</option>${opts}</select>
        <button class="btn primary sm" data-act="draw" data-id="${l.id}"${ready ? '' : ' disabled'}>${Icon('gift', 14)}抽奖</button>
        <button class="btn sm" data-act="records" data-id="${l.id}">记录</button>
      </div>
    </div>`;
  }).join('');

  const realCards = realLots.map(l => {
    const pool = accts.filter(a => a.platform === l.platform && !a.demo);
    const opts = pool.map(a => `<option value="${a.id}">${esc(a.alias)}${a.username ? '（@' + esc(a.username) + '）' : ''}</option>`).join('');
    return `<div class="card lottery lottery-real" data-real-lottery="${l.id}">
      <div class="lottery-top">
        <div class="cell-person">${avatar(l.name, l.platform)}<div><b>${esc(l.name)}</b>
          <small>${esc(platformName(l.platform))} · 平台真实抽奖</small></div></div>
        <span>${tag('accent', '平台实时')} ${tag(l.enabled ? 'ok' : 'gray', l.enabled ? '进行中' : '已停用')}</span>
      </div>
      <div class="lottery-actions" style="border-top:none;padding-top:12px">
        <select id="draw-acct-${l.id}" data-change="real-lottery-acct" data-id="${l.id}" ${pool.length ? '' : 'disabled'}>
          <option value="">${pool.length ? '选择账号查看抽奖次数与奖品' : '还没有该平台的真实账号'}</option>${opts}</select>
        <button class="btn primary sm" data-act="draw-real" data-id="${l.id}" ${l.enabled && pool.length ? '' : 'disabled'}>${Icon('gift', 14)}立即抽奖</button>
        <button class="btn sm" data-act="records" data-id="${l.id}">我的抽奖记录</button>
      </div>
      <div class="real-lottery-box" data-real-status="${l.id}"><p class="hint">选择账号查看平台剩余抽奖次数与奖池（只读，不消耗次数）。</p></div>
    </div>`;
  }).join('');

  return {
    html: `
      ${realCards ? `<div class="section-h"><span>平台真实抽奖</span>
        <span class="card-hint">次数、奖品池、中奖记录实时读自平台；抽奖消耗平台机会，不扣本地积分</span></div>
        <div class="grid-cards">${realCards}</div>` : ''}
      ${localCards ? `<div class="section-h"><span>本地奖池活动</span>
        <span class="card-hint">按面板里配置的权重本地随机，平台没有接入抽奖接口时使用</span></div>
        <div class="grid-cards">${localCards}</div>` : ''}`,
    after: () => {
      realLots.forEach(l => {
        const pool = accts.filter(a => a.platform === l.platform && !a.demo);
        const sel = document.getElementById('draw-acct-' + l.id);
        if (pool.length && sel) {
          sel.value = String(pool[0].id);
          loadRealLottery(l.id, pool[0].id);
        }
      });
    },
  };
}

const LOTTERY_PRIZE_TYPE = { PHYSICAL: ['实物', 'orange'], POINTS: ['积分', 'accent'],
  MEMBERSHIP: ['会员', 'accent'], SURPRISE: ['惊喜', 'warn'] };

function lotteryPrizeValue(p) {
  if (p.value === null || p.value === undefined) return p.type === 'SURPRISE' ? '随机积分' : '—';
  if (p.type === 'PHYSICAL' || p.type === 'MEMBERSHIP') return `价值 ¥${p.value}`;
  if (p.type === 'POINTS') return `${p.value} 积分`;
  return String(p.value);
}

async function loadRealLottery(id, accountId) {
  const box = document.querySelector(`[data-real-status="${id}"]`);
  if (!box) return;
  box.innerHTML = `<p class="hint">正在读取平台抽奖状态…</p>`;
  let r;
  try { r = await API.lotteryStatus(id, accountId); }
  catch (err) { box.innerHTML = `<p class="hint">${Icon('alert', 14)} 读取失败：${esc(err.message)}</p>`; return; }
  if (!r.supported) { box.innerHTML = `<p class="hint">${esc(r.message || '这个活动不是平台实时抽奖')}</p>`; return; }
  if (!r.ok) { box.innerHTML = `<p class="hint">${Icon('alert', 14)} ${esc(r.error || '抽奖状态读取失败')}</p>`; return; }
  const remaining = r.remaining_draws;
  const prizes = r.prizes || [];
  const mine = r.my_prizes || [];
  const prizeRows = prizes.map(p => {
    const [label, tone] = LOTTERY_PRIZE_TYPE[p.type] || [p.type || '奖品', 'gray'];
    return `<div class="real-prize">${tag(tone, label)}<b title="${esc(p.name || '')}">${esc(p.name || '—')}</b>
      <span class="muted">${esc(lotteryPrizeValue(p))}</span></div>`;
  }).join('');
  const mineRows = mine.slice(0, 10).map(p => {
    const [label, tone] = LOTTERY_PRIZE_TYPE[p.type] || [p.type || '奖品', 'gray'];
    return `<tr><td class="num muted">${p.draw_time ? fmtDT(p.draw_time) : '—'}</td>
      <td><b>${esc(p.name || '—')}</b> ${tag(tone, label)}</td>
      <td class="num muted">${esc(p.status || '—')}</td></tr>`;
  }).join('');
  box.innerHTML = `
    <div class="real-lottery-head">
      <div class="lottery-cost"><span>剩余抽奖次数</span><b>${remaining === null || remaining === undefined ? '—' : remaining}</b><span>次</span></div>
      ${remaining > 0 ? tag('ok', '可以抽奖') : (remaining === 0 ? tag('gray', '暂无抽奖次数') : '')}
      <span class="hint">抓取于 ${esc(r.fetched_at || '—')}</span>
    </div>
    <div class="section-h" style="margin-top:12px"><span>奖品池</span><span class="card-hint">平台列出的 ${prizes.length} 个奖品</span></div>
    <div class="real-prizes">${prizeRows || '<p class="hint">平台没有返回奖品池</p>'}</div>
    <div class="section-h" style="margin-top:10px"><span>我的中奖记录</span>
      <span class="card-hint">共 ${mine.length} 条${mine.length > 10 ? ' · 显示最近 10 条' : ''}</span></div>
    <div class="table-wrap"><table>
      <thead><tr><th>时间</th><th>奖品</th><th>状态</th></tr></thead>
      <tbody>${mineRows || emptyRow(3, '还没有中奖记录')}</tbody></table></div>`;
  const btn = document.querySelector(`[data-act="draw-real"][data-id="${id}"]`);
  if (btn) btn.disabled = !(remaining > 0);
}

async function drawRealLottery(btn) {
  const id = +btn.dataset.id;
  const sel = document.getElementById('draw-acct-' + id);
  const accountId = sel ? sel.value : '';
  if (!accountId) return toast('先选择账号', 'err');
  const who = sel.options[sel.selectedIndex]?.textContent || `账号 #${accountId}`;
  if (!confirm(`用「${who}」抽一次奖？\n\n会消耗该账号在平台上的 1 次抽奖机会，抽奖结果不可撤回。`)) return;
  try {
    const r = await withLoading(btn, () => API.draw(id, accountId));
    toast(r.message || (r.ok ? `抽奖结果：${r.data.prize}` : '抽奖失败'), r.ok ? 'ok' : 'err');
    await loadRealLottery(id, accountId);
  } catch (err) { toast(err.message, 'err'); }
}

async function openLotteryRecords(id) {
  const recs = await API.lotteryRecords(id);
  const rows = recs.map(r => `<tr>
      <td class="num muted">${fmtDT(r.ts)}</td>
      <td><b>${esc(r.prize)}</b></td>
      <td class="muted">${r.cost_points > 0 ? '-' + r.cost_points : '平台次数'}</td>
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
