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

  // points: [{ date, balance, gained, spent, observed, known }]
  // known === false 的点是「未知」（当天及之前没有任何可沿用的快照）：不连线、不画点、不补 0。
  // observed === false 的点仍然是已知的（沿用上一次快照），只是画成空心 + 虚线段。
  // opts: { unit, ariaLabel, ticks }（ticks = X 轴标签数量上限，默认 6）
  function line(points, opts = {}) {
    const pts = (points || []).map(p => ({
      date: String(p.date || ''),
      balance: p.known === false ? null : Number(p.balance || 0),
      gained: Number(p.gained || 0),
      spent: Number(p.spent || 0),
      observed: p.observed !== false,
      known: p.known !== false,
    }));
    if (!pts.length) return '';
    const vals = pts.filter(p => p.known).map(p => p.balance);
    if (!vals.length) return '';                      // 全是未知：不画一条 0 线
    const W = 600, H = 200, pl = 46, pr = 14, pt = 16, pb = 26;
    const iw = W - pl - pr, ih = H - pt - pb, base = pt + ih;
    let lo = Math.min(...vals), hi = Math.max(...vals);
    if (hi === lo) { hi = lo + Math.max(1, Math.abs(lo) * 0.1 || 1); lo = Math.min(lo, hi - 1); if (lo === hi) lo = hi - 1; }
    else { const pad = Math.max(1, Math.round((hi - lo) * 0.1)); hi += pad; lo = Math.max(0, lo - pad); }
    const X = i => pl + (pts.length > 1 ? i * iw / (pts.length - 1) : iw / 2);
    const Y = v => pt + ih - (v - lo) / (hi - lo) * ih;
    const P = pts.map((p, i) => [X(i), p.known ? Y(p.balance) : null]);
    const gid = 'crgrad' + (++_uid);
    // 连续已知的点各自连成一段（未知处断开，绝不跨过未知从 0 拉起）
    let area = '', runs = 0, run = [];
    const flush = () => {
      if (run.length < 2) { run = []; return; }
      runs += 1;
      area += `M${run[0][0].toFixed(1)},${base} ` + run.map(([x, y]) => `L${x.toFixed(1)},${y.toFixed(1)}`).join(' ')
        + ` L${run[run.length - 1][0].toFixed(1)},${base} Z `;
      run = [];
    };
    P.forEach(pt => { if (pt[1] === null) flush(); else run.push(pt); });
    flush();
    const segs = [];
    for (let i = 1; i < pts.length; i++) {
      if (P[i][1] === null || P[i - 1][1] === null) continue;      // 未知处没有线段
      const [x0, y0] = P[i - 1], [x1, y1] = P[i];
      const solid = pts[i].observed && pts[i - 1].observed;
      segs.push(`<line class="cr-seg ${solid ? 'solid' : 'dash'}" x1="${x0.toFixed(1)}" y1="${y0.toFixed(1)}" x2="${x1.toFixed(1)}" y2="${y1.toFixed(1)}"/>`);
    }
    const dots = P.map((pt, i) => pt[1] !== null && pts[i].observed
      ? `<circle class="cr-dot" cx="${pt[0].toFixed(1)}" cy="${pt[1].toFixed(1)}" r="2.6"/>` : '').join('');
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
    const lastIdx = pts.reduce((acc, p, i) => (p.known ? i : acc), -1);
    const lastLabel = lastIdx >= 0 && pts[lastIdx].observed
      ? `<text class="cr-ax cr-val" x="${Math.min(W - pr, Math.max(pl, P[lastIdx][0])).toFixed(1)}" y="${Math.max(12, P[lastIdx][1] - 8).toFixed(1)}" text-anchor="${P[lastIdx][0] > W - 60 ? 'end' : 'middle'}">${escAttr(fmt(pts[lastIdx].balance))}</text>` : '';
    const hitW = Math.max(8, iw / Math.max(1, pts.length - 1));
    const hits = pts.map((p, i) => {
      const tip = p.known
        ? `${p.date} · 余额 ${fmt(p.balance)} · 获得 +${fmt(p.gained)} / 消耗 -${fmt(p.spent)}${p.observed ? '' : '（无快照，沿用上一次快照）'}`
        : `${p.date} · 余额未知（当天及之前没有余额快照）`;
      const [x, y] = P[i];
      return `<rect class="cr-hit" x="${(x - hitW / 2).toFixed(1)}" y="${pt}" width="${hitW.toFixed(1)}" height="${ih}" fill="transparent" data-tip="${escAttr(tip)}" data-x="${x.toFixed(1)}" data-y="${(y === null ? pt + ih / 2 : y).toFixed(1)}"><title>${escAttr(tip)}</title></rect>`;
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

  // 多序列趋势（30 天趋势区：余额 / 签到成功率 / 到期积分）
  // series: [{ key, label, color, points: [{ date, value, known }] }]
  // 未知点（known=false 或 value=null）一律断开：不连线、不画点、不补 0，只有连续已知的点连成一段。
  // opts: { ariaLabel, tips(i) → 该日提示文字, valueText(v), xLabel(date), ticks, floorZero, axis(v) }
  const TR_COLORS = ['var(--accent)', 'var(--ok)', 'var(--warn)', 'var(--avatar-fg-1)', 'var(--avatar-fg-2)', 'var(--text-3)'];
  const trNum = v => (v === null || v === undefined || v === '' || typeof v === 'boolean')
    ? null : (Number.isFinite(Number(v)) ? Number(v) : null);

  function trend(series, opts = {}) {
    const lists = (series || []).map((s, i) => ({
      key: String(s.key === undefined || s.key === null ? 's' + i : s.key),
      label: String(s.label || ''),
      color: s.color || TR_COLORS[i % TR_COLORS.length],
      points: (s.points || []).map(p => {
        const v = p.known === false ? null : trNum(p.value);
        return { date: String(p.date || ''), value: v, known: v !== null };
      }),
    })).filter(s => s.points.length);
    if (!lists.length) return '';
    const dates = lists[0].points.map(p => p.date);
    const values = [];
    lists.forEach(s => s.points.forEach(p => { if (p.known) values.push(p.value); }));
    if (!values.length) return '';              // 全是未知：不画一条 0 线，交给页面写「未知」
    const W = 640, H = 220, pl = 46, pr = 16, pt = 16, pb = 28;
    const iw = W - pl - pr, ih = H - pt - pb, base = pt + ih;
    let lo = Math.min(...values), hi = Math.max(...values);
    if (hi === lo) { const pad = Math.max(1, Math.abs(hi) * 0.1 || 1); hi += pad; lo -= pad; }
    else { const pad = Math.max(1, (hi - lo) * 0.12); hi += pad; lo -= pad; }
    if (opts.floorZero) lo = Math.max(0, lo);
    const X = i => pl + (dates.length > 1 ? i * iw / (dates.length - 1) : iw / 2);
    const Y = v => pt + ih - (v - lo) / (hi - lo) * ih;
    const n = v => Number(v).toFixed(1);
    const axis = v => (opts.axis ? opts.axis(v) : axisNum(v));
    const grid = [hi, (hi + lo) / 2, lo].map(v => {
      const y = Y(v);
      return `<line class="tr-grid" x1="${pl}" x2="${W - pr}" y1="${n(y)}" y2="${n(y)}"/>`
        + `<text class="tr-ax" x="${pl - 8}" y="${n(y + 3.5)}" text-anchor="end">${escAttr(axis(v))}</text>`;
    }).join('');
    let lines = '', dots = '', lastLabels = '';
    lists.forEach(s => {
      let d = '', runs = 0, run = [];
      const flush = () => {
        if (!run.length) return;
        runs += 1;
        d += (d ? ' ' : '') + run.map((pt, j) => `${j ? 'L' : 'M'}${n(pt[0])},${n(pt[1])}`).join(' ');
        run = [];
      };
      s.points.forEach((p, i) => { if (p.known) run.push([X(i), Y(p.value)]); else flush(); });
      flush();
      if (!runs) return;
      const lastIdx = s.points.reduce((acc, p, i) => (p.known ? i : acc), -1);
      lines += `<path class="tr-line" data-series="${escAttr(s.key)}" data-runs="${runs}" d="${d}" style="stroke:${s.color}"/>`;
      s.points.forEach((p, i) => {
        if (!p.known) return;
        dots += `<circle class="tr-dot" data-series="${escAttr(s.key)}" data-date="${escAttr(p.date)}"`
          + ` data-value="${p.value}" cx="${n(X(i))}" cy="${n(Y(p.value))}" r="2.6" style="stroke:${s.color}"/>`;
      });
      const lastText = opts.valueText ? opts.valueText(s.points[lastIdx].value) : axisNum(s.points[lastIdx].value);
      const lastX = Math.min(W - pr, Math.max(pl, X(lastIdx)));
      // 末值标签贴到右边（或左边）时改成右 / 左对齐：居中的文字会越过 viewBox 被卡片裁掉（2026-12-29 验收）
      const half = Math.max(12, String(lastText).length * 3.1);
      const anchor = lastX + half > W - 2 ? 'end' : lastX - half < 2 ? 'start' : 'middle';
      lastLabels += `<text class="tr-ax tr-val" x="${n(lastX)}"`
        + ` y="${n(Math.max(12, Y(s.points[lastIdx].value) - 8))}" text-anchor="${anchor}" style="fill:${s.color}">`
        + `${escAttr(lastText)}</text>`;
    });
    const count = Math.max(2, Math.min(opts.ticks || 6, dates.length));
    const idxs = [];
    for (let k = 0; k < count; k++) {
      const idx = Math.round(k * (dates.length - 1) / (count - 1));
      if (!idxs.includes(idx)) idxs.push(idx);
    }
    const xLabels = idxs.map(i => `<text class="tr-ax" x="${n(X(i))}" y="${H - 7}" text-anchor="${i === 0 ? 'start' : i === dates.length - 1 ? 'end' : 'middle'}">${escAttr(opts.xLabel ? opts.xLabel(dates[i]) : dates[i].slice(5))}</text>`).join('');
    const hitW = Math.max(8, iw / Math.max(1, dates.length - 1));
    // 未知日的悬停锚点取该列中间（有已知序列就用它的 y），不落在 0 的刻度上
    const anchorY = i => {
      for (const s of lists) if (s.points[i] && s.points[i].known) return Y(s.points[i].value);
      return pt + ih / 2;
    };
    const hits = dates.map((date, i) => {
      const tip = opts.tips ? opts.tips(i) : date;
      return `<rect class="tr-hit" data-idx="${i}" data-date="${escAttr(date)}" data-tip="${escAttr(tip)}" data-x="${n(X(i))}"`
        + ` data-y="${n(anchorY(i))}" x="${n(X(i) - hitW / 2)}" y="${pt}" width="${n(hitW)}"`
        + ` height="${ih}" fill="transparent"><title>${escAttr(tip)}</title></rect>`;
    }).join('');
    return `<div class="tr-chart" data-tr-chart>
      <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${escAttr(opts.ariaLabel || '')}">
        ${grid}
        <line class="tr-axis" x1="${pl}" x2="${W - pr}" y1="${n(base)}" y2="${n(base)}"/>
        ${lines}
        ${dots}
        ${xLabels}
        ${lastLabels}
        <line class="tr-guide" x1="0" x2="0" y1="${pt}" y2="${base}" opacity="0"/>
        ${hits}
      </svg>
      <div class="tr-tip" role="status"></div>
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
    // cr-chart：余额趋势；tr-chart：三指标趋势（多条序列、未知段断开）——同一套悬停逻辑
    root.querySelectorAll('[data-cr-chart], [data-tr-chart]').forEach(box => {
      if (box.dataset.crBound === '1') return;
      box.dataset.crBound = '1';
      const tip = box.querySelector('.cr-tip') || box.querySelector('.tr-tip');
      const guide = box.querySelector('.cr-guide') || box.querySelector('.tr-guide');
      const svg = box.querySelector('svg');
      if (!tip || !svg) return;
      // viewBox 尺寸跟着图走（cr-chart 600x200，tr-chart 640x220），百分比定位才不会错位
      const vb = String(svg.getAttribute('viewBox') || '').split(/\s+/).map(Number);
      const vw = vb[2] > 0 ? vb[2] : 600, vh = vb[3] > 0 ? vb[3] : 200;
      let pinned = null;
      const show = rect => {
        const x = Number(rect.dataset.x || 0), y = Number(rect.dataset.y || 0);
        tip.innerHTML = rect.dataset.tip || '';
        tip.style.left = Math.min(82, Math.max(18, x / vw * 100)) + '%';
        tip.style.top = Math.max(6, y / vh * 100) + '%';
        tip.classList.add('on');
        if (guide) { guide.setAttribute('x1', x); guide.setAttribute('x2', x); guide.setAttribute('opacity', 1); }
      };
      box.querySelectorAll('.cr-hit, .tr-hit').forEach(rect => {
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

  window.Charts = { line, trend, sparkline, bind, axisLabel: axisNum };
})();
