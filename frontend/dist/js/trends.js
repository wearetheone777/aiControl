// 30 天趋势区（积分中心）：积分余额 / 签到成功率 / 到期积分三条线，窗口 7 / 14 / 30 天。
// 数据来自只读接口 GET /api/trends（services/trends.py）。
// 口径：未知日 known=false、value=null —— 图上直接断开（Charts.trend 不连线、不补 0），图例写明「空白=未知」。
// 文案一律走 aicText 词条（中文原文在 js/i18n.js 的 TEXT 表，英文在 js/i18n-en.js），未知值只用「未知」一种写法。
const TREND_METRICS = [
  { key: 'balance', label: '积分余额', icon: 'coins', group: 'account', groupLabel: '按账号', empty: 'tr_empty_balance',
    emptyTpl: '这段时间还没有余额快照：签到或刷新余额后每天会记一次' },
  { key: 'checkin_rate', label: '签到成功率', icon: 'tasks', group: 'platform', groupLabel: '按平台', empty: 'tr_empty_rate',
    emptyTpl: '这段时间还没有可判定的签到记录' },
  { key: 'expiry', label: '到期积分', icon: 'clock', group: 'account', groupLabel: '按账号', empty: 'tr_empty_expiry',
    emptyTpl: '还没有任何到期记录：同步到期数据后这里会有走势' },
];
const TREND_WINDOWS = [7, 14, 30];
const TREND_MAX_SERIES = 5;              // 图上最多画几条（逐账号时不至于糊成一团），其余进明细表

function trText(code, tpl, params) {
  return aicText(code, params) || fillTpl(tpl, params);
}
function trendMetric(key) {
  return TREND_METRICS.find(m => m.key === key) || TREND_METRICS[0];
}
function trNum(v) {
  if (v === null || v === undefined || v === '' || typeof v === 'boolean') return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}
function trUnknown() { return aicText('value_unknown') || '未知'; }

// 数值 → 展示文字：积分整数 + 「积分」，比率一位小数 + 「%」（与页面其它比率一致）
function trValueText(data, value) {
  const v = trNum(value);
  if (v === null) return trUnknown();
  const unit = (data && data.unit) || {};
  const decimals = Number.isFinite(Number(unit.decimals)) ? Number(unit.decimals) : 0;
  const text = decimals > 0 ? v.toFixed(decimals) : fmtGroup(v, trUnknown());
  return unit.suffix ? text + unit.suffix : text + ' 积分';
}

function trDateTipFrom(point) {
  return String((point && point.date) || '');
}

// 悬停文字（每列一条）：未知写「未知」，已知带样本数；多序列时逐条列出来
function trendSeriesTip(data, i) {
  const series = data.series || [];
  const date = trDateTipFrom((series[0] || { points: [] }).points[i]);
  if (series.length === 1) {
    const p = (series[0].points || [])[i] || {};
    if (!p.known || trNum(p.value) === null) {
      if (data.metric === 'checkin_rate') {
        return trText('tr_tip_rate_unknown', '{date} · 成功率未知（当天没有可判定的签到）', { date });
      }
      if (data.metric === 'expiry') {
        return trText('tr_tip_expiry_unknown', '{date} · 到期数据未知（还没有任何到期记录）', { date });
      }
      return trText('tr_tip_balance_unknown', '{date} · 余额未知（当天及之前没有余额快照）', { date });
    }
    const value = trValueText(data, p.value);
    if (data.metric === 'checkin_rate') {
      return trText('tr_tip_rate', '{date} · 成功率 {value} · {signed}/{samples} 次成功',
        { date, value, signed: p.signed || 0, samples: p.samples || 0 });
    }
    if (data.metric === 'expiry') {
      return p.unknown_count
        ? trText('tr_tip_expiry_partial', '{date} · 到期 {value} · {count} 笔（{unknown} 笔金额未知，不按 0 计）',
          { date, value, count: p.count || 0, unknown: p.unknown_count })
        : trText('tr_tip_expiry', '{date} · 到期 {value} · {count} 笔', { date, value, count: p.count || 0 });
    }
    return p.partial
      ? trText('tr_tip_balance_partial', '{date} · 余额 {value}（{known}/{total} 个账号有快照，其余未计入）',
        { date, value, known: p.accounts_known, total: p.accounts_total })
      : trText('tr_tip_balance', '{date} · 余额 {value}', { date, value });
  }
  const parts = series.map(s => {
    const p = (s.points || [])[i] || {};
    return `${s.label} ${trValueText(data, p.value)}`;
  });
  return [date, ...parts].join(' · ');
}

function trendLegendHtml(data) {
  const shown = (data.series || []).slice(0, TREND_MAX_SERIES);
  const colors = ['var(--accent)', 'var(--ok)', 'var(--warn)', 'var(--avatar-fg-1)', 'var(--avatar-fg-2)'];
  const items = shown.map((s, i) => `<span class="tr-leg"><i class="tr-sw" style="background:${colors[i % colors.length]}"></i>${esc(s.label)}`
    + ` <b>${esc(trValueText(data, s.current))}</b></span>`).join('');
  const more = (data.series || []).length > shown.length
    ? `<span class="tr-leg muted">${esc(trText('tr_legend_more', '图上只画最近值最高的 {n} 条，其余见下表', { n: shown.length }))}</span>` : '';
  return `<div class="tr-legend" data-role="tr-legend">${items}${more}`
    + `<span class="tr-leg tr-leg-gap"><i class="tr-sw tr-sw-gap"></i>${esc(trText('tr_legend_gap', '空白=未知（断开，不画成 0）'))}</span></div>`;
}

function trendTableHtml(data) {
  const series = data.series || [];
  if (series.length < 2) return '';
  const rows = series.map(s => {
    const change = trNum(s.change);
    const diff = change === null ? trUnknown()
      : `<span class="${change >= 0 ? 'pos' : 'neg'}">${change >= 0 ? '+' : ''}${esc(trValueText(data, change))}</span>`;
    return `<tr><td>${esc(s.label)}</td><td class="num">${esc(trValueText(data, s.current))}</td>`
      + `<td class="num">${diff}</td><td class="num muted">${s.known_days}/${(s.points || []).length}</td></tr>`;
  }).join('');
  return `<div class="table-wrap tr-table"><table>
      <thead><tr><th>${esc(trText('tr_col_name', '名称'))}</th><th>${esc(trText('tr_col_current', '最近已知'))}</th>`
    + `<th>${esc(trText('tr_col_change', '区间变化'))}</th><th>${esc(trText('tr_col_known', '已知天数'))}</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
}

function trendSummaryText(data) {
  const cov = data.coverage || {};
  const window = (data.window || {});
  return trText('tr_sum', '窗口 {from} → {to} · 已知 {known} 天 · 未知 {unknown} 天',
    { from: (window.from || '').slice(5), to: (window.to || '').slice(5),
      known: cov.known_days || 0, unknown: cov.unknown_days || 0 });
}

function trendChipsHtml(data, state) {
  const metric = trendMetric(state && state.metric);
  const group = (state && state.group) || '';
  const metricTabs = TREND_METRICS.map(m => `<button class="chip chip-btn${m.key === metric.key ? ' active' : ''}" type="button"`
    + ` data-act="trends-metric" data-arg="${m.key}" aria-pressed="${m.key === metric.key}">${Icon(m.icon, 13)}${esc(m.label)}</button>`).join('');
  const dayChips = TREND_WINDOWS.map(d => `<button class="chip chip-btn${d === (state && state.days) ? ' active' : ''}" type="button"`
    + ` data-act="trends-days" data-arg="${d}" aria-pressed="${d === (state && state.days)}">${d} 天</button>`).join('');
  const groups = [[trText('tr_group_total', '合计'), ''], [metric.groupLabel, metric.group]];
  const groupChips = groups.map(([label, key]) => `<button class="chip chip-btn${group === key ? ' active' : ''}" type="button"`
    + ` data-act="trends-group" data-arg="${key}" aria-pressed="${group === key}">${esc(label)}</button>`).join('');
  return { metricTabs, dayChips, groupChips };
}

// 整块卡片的 body（失败 / 空 / 有数据三种态都只走这一个出口）
function trendBodyHtml(data, state, err) {
  const metric = trendMetric(state && state.metric);
  if (err) return emptyBlock(trText('tr_load_failed', '趋势加载失败：{reason}', { reason: err }), 'alert') + retryBlock();
  if (!data) return `<p class="hint">${esc(trText('tr_loading', '正在读取趋势…'))}</p>`;
  if (data.empty) return emptyBlock(trText(metric.empty, metric.emptyTpl), metric.icon);
  const series = (data.series || []).slice(0, TREND_MAX_SERIES).map((s, i) => ({
    key: s.key, label: s.label, color: ['var(--accent)', 'var(--ok)', 'var(--warn)', 'var(--avatar-fg-1)', 'var(--avatar-fg-2)'][i % 5],
    points: s.points,
  }));
  const chart = Charts.trend(series, {
    ariaLabel: metric.label,
    floorZero: data.metric !== 'checkin_rate',
    tips: i => trendSeriesTip(data, i),
    valueText: v => trValueText(data, v),
    axis: v => (data.unit && data.unit.kind === 'ratio' ? `${Math.round(v)}%` : Charts.axisLabel(v)),
  });
  return `${chart}
    ${trendLegendHtml(data)}
    <p class="hint tr-sum" data-role="tr-summary">${esc(trendSummaryText(data))}</p>
    ${trendTableHtml(data)}`;
}

// 积分中心用的整张卡片
function trendsCardHtml(data, state, err) {
  const metric = trendMetric(state && state.metric);
  // 标题跟着窗口走：选 7 天就写 7 天趋势，别一律写「30 天趋势」（2026-12-29 验收）
  const days = Number((state && state.days) || (data && data.days) || 30);
  const { metricTabs, dayChips, groupChips } = trendChipsHtml(data || { metric: metric.key }, state);
  return `<div class="card cr-trend-card" id="cr-trends-card" data-role="trends-card" data-metric="${metric.key}">
    <div class="card-h cr-h"><span class="card-title">${esc(trText('tr_title', '{n} 天趋势', { n: days }))}</span>
      <span class="card-hint">${esc(trText('tr_hint', '按天聚合 · 空白=未知（不画成 0）'))}</span>
      <span class="card-h-actions cr-ctl">${metricTabs}<span class="cr-ctl-sep"></span>${dayChips}`
    + `<span class="cr-ctl-sep"></span>${groupChips}</span></div>
    <div class="card-b">${trendBodyHtml(data, state, err)}</div>
  </div>`;
}

window.TrendsUI = { metrics: TREND_METRICS, windows: TREND_WINDOWS, seriesTip: trendSeriesTip,
  legendHtml: trendLegendHtml, tableHtml: trendTableHtml, bodyHtml: trendBodyHtml, cardHtml: trendsCardHtml,
  valueText: trValueText, metric: trendMetric };
