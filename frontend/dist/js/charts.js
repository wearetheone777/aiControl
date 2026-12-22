// 手写 SVG 折线图 / 迷你走势线：零依赖，颜色全部走 CSS 变量（深浅色与 4 套主题色切换不用重绘）
// 用法：把 Charts.line(points, opts) / Charts.sparkline(points) 返回的 HTML 拼进页面，渲染后调用 Charts.bind() 绑定悬停与点击提示。
(function () {
  let _uid = 0;
  const fmt = n => Number(n || 0).toLocaleString('zh-CN');
  function axisNum(v) {
    const n = Number(v || 0);
    const abs = Math.abs(n);
    if (abs >= 1000000) return (n / 1000000).toFixed(1).replace(/\.0$/, '') + 'M';
    if (abs >= 10000) return (n / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
    return fmt(Math.round(n));
  }
  const escAttr = s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

  // points: [{ date, balance, gained, spent, observed }]
  // opts: { unit, ariaLabel, ticks }（ticks = X 轴标签数量上限，默认 6）
  function line(points, opts = {}) {
    const pts = (points || []).map(p => ({
      date: String(p.date || ''),
      balance: Number(p.balance || 0),
      gained: Number(p.gained || 0),
      spent: Number(p.spent || 0),
      observed: p.observed !== false,
    }));
    if (!pts.length) return '';
    const W = 600, H = 200, pl = 46, pr = 14, pt = 16, pb = 26;
    const iw = W - pl - pr, ih = H - pt - pb, base = pt + ih;
    const vals = pts.map(p => p.balance);
    let lo = Math.min(...vals), hi = Math.max(...vals);
    if (hi === lo) { hi = lo + Math.max(1, Math.abs(lo) * 0.1 || 1); lo = Math.min(lo, hi - 1); if (lo === hi) lo = hi - 1; }
    else { const pad = Math.max(1, Math.round((hi - lo) * 0.1)); hi += pad; lo = Math.max(0, lo - pad); }
    const X = i => pl + (pts.length > 1 ? i * iw / (pts.length - 1) : iw / 2);
    const Y = v => pt + ih - (v - lo) / (hi - lo) * ih;
    const P = pts.map((p, i) => [X(i), Y(p.balance)]);
    const gid = 'crgrad' + (++_uid);
    const area = `M${P[0][0]},${base} ${P.map(([x, y]) => `L${x.toFixed(1)},${y.toFixed(1)}`).join(' ')} L${P[P.length - 1][0]},${base} Z`;
    const segs = [];
    for (let i = 1; i < pts.length; i++) {
      const [x0, y0] = P[i - 1], [x1, y1] = P[i];
      const solid = pts[i].observed && pts[i - 1].observed;
      segs.push(`<line class="cr-seg ${solid ? 'solid' : 'dash'}" x1="${x0.toFixed(1)}" y1="${y0.toFixed(1)}" x2="${x1.toFixed(1)}" y2="${y1.toFixed(1)}"/>`);
    }
    const dots = P.map(([x, y], i) => pts[i].observed
      ? `<circle class="cr-dot" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="2.6"/>` : '').join('');
    const grid = [hi, (hi + lo) / 2, lo].map((v, i) => {
      const y = Y(v);
      return `<line class="cr-grid" x1="${pl}" x2="${W - pr}" y1="${y.toFixed(1)}" y2="${y.toFixed(1)}" ${i === 2 ? 'stroke-dasharray="0"' : ''}/>
      <text class="cr-ax" x="${pl - 8}" y="${(y + 3.5).toFixed(1)}" text-anchor="end">${escAttr(axisNum(v))}</text>`;
    }).join('');
    const count = Math.max(2, Math.min(opts.ticks || 6, pts.length));
    const idxs = [];
    for (let k = 0; k < count; k++) {
      const idx = Math.round(k * (pts.length - 1) / (count - 1));
      if (!idxs.includes(idx)) idxs.push(idx);
    }
    const xLabels = idxs.map(i => `<text class="cr-ax" x="${P[i][0].toFixed(1)}" y="${H - 7}" text-anchor="${i === 0 ? 'start' : i === pts.length - 1 ? 'end' : 'middle'}">${escAttr(pts[i].date.slice(5))}</text>`).join('');
    const last = pts[pts.length - 1];
    const lastLabel = last.observed
      ? `<text class="cr-ax cr-val" x="${Math.min(W - pr, Math.max(pl, P[P.length - 1][0])).toFixed(1)}" y="${Math.max(12, P[P.length - 1][1] - 8).toFixed(1)}" text-anchor="${P[P.length - 1][0] > W - 60 ? 'end' : 'middle'}">${escAttr(fmt(last.balance))}</text>` : '';
    const hitW = Math.max(8, iw / Math.max(1, pts.length - 1));
    const hits = pts.map((p, i) => {
      const tip = `${p.date} · 余额 ${fmt(p.balance)} · 获得 +${fmt(p.gained)} / 消耗 -${fmt(p.spent)}${p.observed ? '' : '（无快照，沿用上一次快照）'}`;
      const [x, y] = P[i];
      return `<rect class="cr-hit" x="${(x - hitW / 2).toFixed(1)}" y="${pt}" width="${hitW.toFixed(1)}" height="${ih}" fill="transparent" data-tip="${escAttr(tip)}" data-x="${x.toFixed(1)}" data-y="${y.toFixed(1)}"><title>${escAttr(tip)}</title></rect>`;
    }).join('');
    return `<div class="cr-chart" data-cr-chart>
      <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${escAttr(opts.ariaLabel || '余额趋势')}">
        <defs><linearGradient id="${gid}" x1="0" x2="0" y1="0" y2="1">
          <stop offset="0" stop-color="var(--accent)" stop-opacity=".22"/><stop offset="1" stop-color="var(--accent)" stop-opacity="0"/>
        </linearGradient></defs>
        ${grid}
        <path class="cr-area" d="${area}" fill="url(#${gid})"/>
        ${segs.join('')}
        ${dots}
        ${xLabels}
        ${lastLabel}
        <line class="cr-guide" x1="0" x2="0" y1="${pt}" y2="${base}" opacity="0"/>
        ${hits}
      </svg>
      <div class="cr-tip" role="status"></div>
    </div>`;
  }

  // 迷你走势线：只画折线和最近一个点，给 Hero 卡片做量级参照
  function sparkline(points) {
    const pts = (points || []).filter(p => p.observed !== false).map(p => Number(p.balance || 0));
    if (pts.length < 2) return '';
    const W = 120, H = 30, pad = 3;
    const lo = Math.min(...pts), hi = Math.max(...pts);
    const span = hi - lo || 1;
    const xy = pts.map((v, i) => [pad + i * (W - pad * 2) / (pts.length - 1), pad + (H - pad * 2) * (1 - (v - lo) / span)]);
    const d = xy.map(([x, y], i) => `${i ? 'L' : 'M'}${x.toFixed(1)},${y.toFixed(1)}`).join(' ');
    const [lx, ly] = xy[xy.length - 1];
    return `<svg class="cr-spark" viewBox="0 0 ${W} ${H}" aria-hidden="true"><path d="${d}"/><circle cx="${lx.toFixed(1)}" cy="${ly.toFixed(1)}" r="2.2"/></svg>`;
  }

  function bind(root = document) {
    root.querySelectorAll('[data-cr-chart]').forEach(box => {
      if (box.dataset.crBound === '1') return;
      box.dataset.crBound = '1';
      const tip = box.querySelector('.cr-tip');
      const guide = box.querySelector('.cr-guide');
      const svg = box.querySelector('svg');
      if (!tip || !svg) return;
      let pinned = null;
      const show = rect => {
        const x = Number(rect.dataset.x || 0), y = Number(rect.dataset.y || 0);
        tip.innerHTML = rect.dataset.tip || '';
        tip.style.left = Math.min(82, Math.max(18, x / 600 * 100)) + '%';
        tip.style.top = Math.max(6, y / 200 * 100) + '%';
        tip.classList.add('on');
        if (guide) { guide.setAttribute('x1', x); guide.setAttribute('x2', x); guide.setAttribute('opacity', 1); }
      };
      box.querySelectorAll('.cr-hit').forEach(rect => {
        rect.addEventListener('mouseenter', () => { if (pinned === null) show(rect); });
        rect.addEventListener('click', ev => {
          ev.stopPropagation();
          pinned = pinned === rect ? null : rect;
          if (pinned) show(pinned); else { tip.classList.remove('on'); if (guide) guide.setAttribute('opacity', 0); }
        });
      });
      box.addEventListener('mouseleave', () => {
        if (pinned) return;
        tip.classList.remove('on');
        if (guide) guide.setAttribute('opacity', 0);
      });
    });
  }

  window.Charts = { line, sparkline, bind };
})();
