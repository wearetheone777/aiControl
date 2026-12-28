// 通知历史（2026-12-28）：GET /api/notify 按渠道 / 状态 / 时间筛，未送达的行就地重投。
// 口径（与后端 serialize.notification 对齐）：
//   - 只有 status === 'sent' 才算送达；pending / skipped / failed / sending 都是「没送到」；
//   - 未送达必带原因（后端 reason 字段，老记录也有兜底句），界面不再只给一个「失败」；
//   - 时间是 sent_at（发送 / 尝试发送的时刻），一律走 fmtRel，悬停看 fmtDT；没时间就是「未知」；
//   - 重投走 POST /api/notify/resend（服务端原子认领 + 写审计），成功后就地改状态，不再重复发。
const NB_LIMIT = 200;
const NB_RANGES = [[24, '最近 24 小时'], [168, '最近 7 天'], [720, '最近 30 天'], [0, '全部时间']];
const NB_STATUS_FILTERS = [['', '全部'], ['undelivered', '未送达'], ['pending', '未送达（待发送）'],
  ['skipped', '未送达（已跳过）'], ['sending', '重投中'], ['sent', '已送达']];
// 状态码 → 色调 / 词条 code / 中文兜底。没登记的 code 走「未知状态」，绝不把原始 code 丢给用户
const NB_STATUS = {
  sent: { tone: 'ok', code: 'nb_status_sent', zh: '已送达', delivered: true },
  failed: { tone: 'failed', code: 'nb_status_failed', zh: '未送达', delivered: false },
  skipped: { tone: 'gray', code: 'nb_status_skipped', zh: '未送达（已跳过）', delivered: false },
  pending: { tone: 'orange', code: 'nb_status_pending', zh: '未送达（待发送）', delivered: false },
  sending: { tone: 'accent', code: 'nb_status_sending', zh: '重投中', delivered: false },
};
// 允许重投的状态：与后端 notifier.UNDELIVERED_STATUSES 同一份口径（sending 不再点）
const NB_RESENDABLE = ['failed', 'skipped', 'pending'];

let _nbFilter = { channel: '', status: '', hours: 0 };
let _nbRows = [];          // 当前列表（重投后就地改这里，再重画表格体）
let _nbChannels = [];      // 渠道 key → 名字（来自 GET /api/notify/config）
let _nbSeq = 0;

function nbStatusInfo(status) {
  const key = String(status || '');
  if (Object.prototype.hasOwnProperty.call(NB_STATUS, key)) return NB_STATUS[key];
  return { tone: 'gray', code: 'nb_status_unknown', zh: '未知状态', delivered: false, unknown: true };
}

// 状态徽标：送达 / 未送达（细分跳过、待发送、重投中）/ 未知
function nbStatusTag(status) {
  const info = nbStatusInfo(status);
  return tag(info.tone, aicText(info.code) || info.zh);
}

// 未送达的原因：后端 reason 优先（一定非空），再退 error，最后给一句「没有记录原因」
function nbReasonText(row) {
  const r = row || {};
  const raw = String(r.reason || r.error || '').trim();
  return raw || (aicText('nb_reason_missing') || '没有记录原因');
}

function nbChannelName(key, channels) {
  const k = String(key || '');
  if (!k || k === 'none') return aicText('nb_channel_none') || '未配置渠道';
  const hit = (channels || []).find(c => c && c.key === k);
  if (hit && hit.name) return String(hit.name);
  return aicText('nb_channel_unknown') || '未知渠道';
}

// 事件名表在设置页里（EVENT_NAME），两页共用一份；没登记的 code 不原样透出
function nbEventName(event) {
  const key = String(event || '');
  if (!key) return '';
  const table = (typeof EVENT_NAME !== 'undefined') ? EVENT_NAME : null;
  const hit = table && Object.prototype.hasOwnProperty.call(table, key) ? table[key] : '';
  return hit || (aicText('nb_event_unknown') || '未知事件');
}

function nbChannelIcon(key) {
  const k = String(key || '');
  if (k === 'email') return 'mail';
  if (k === 'wecom' || k === 'dingtalk' || k === 'feishu' || k === 'slack' || k === 'discord') return 'chat';
  if (k === 'webhook') return 'link';
  return 'bell';
}

// 重投结果的写法：成功 / 已送达无需重发 / 正在重投 / 再次失败（带原因）——四种都说清
function nbResendOutcome(res) {
  const r = res || {};
  if (r.ok) return { tone: 'ok', text: aicText('nb_resend_ok') || '重投成功：已送达' };
  if (r.already) return { tone: 'ok', text: aicText('nb_resend_already') || '已送达，无需重发' };
  if (String(r.status) === 'sending') {
    return { tone: 'orange', text: aicText('nb_resend_busy') || '上一次重投还在进行中，请稍候' };
  }
  const why = String(r.message || '').trim() || (aicText('nb_reason_missing') || '没有记录原因');
  return { tone: 'failed', text: aicText('nb_resend_fail', { reason: why }) || fillTpl('重投失败：{reason}', { reason: why }) };
}

function nbOutcomeHtml(row) {
  const one = (row && row._outcome) || null;
  if (!one || !one.text) return '';
  return '<div class="nb-outcome" data-tone="' + esc(one.tone || 'gray') + '">' + esc(one.text) + '</div>';
}

// 时间列的副标题：说清「为什么没有时间」。没发出去就没有发送时刻——skipped 是「已跳过」，
// pending / failed / sending 是「未发送」，两种都不是「时间丢了」。
// （2026-12-28 真实界面验收：那 59 条 status=skipped、一个渠道都没配，从来没发过；
//   原来那句「旧记录未保存时间」会让人以为是发成功了只是没记下来，是误导。）
function nbTimeNote(row) {
  const status = String((row || {}).status || '');
  if (status === 'skipped') return aicText('nb_time_skipped_note') || '已跳过，无发送时间';
  if (status === 'pending' || status === 'sending' || status === 'failed') {
    return aicText('nb_time_unsent_note') || '未发送，无发送时间';
  }
  return aicText('nb_time_missing_note') || '无发送时间';
}

// 时间列：相对时间（fmtRel：刚刚 / 今天 HH:mm / 昨天 HH:mm / N 天前）+ 悬停确切时刻（fmtDT）。
// 没有时间就是「未知」+ 上面那句准确的原因——绝不拿现在的时间顶上（那是伪造）。
function nbTimeHtml(row) {
  const at = (row || {}).sent_at;
  const ms = parseDateMs(at);
  if (ms === null) {
    return '<span class="muted" title="'
      + esc(aicText('nb_time_missing_hint') || '这条通知没有保存发送时间：没有发出去（跳过 / 待发送 / 失败）就不会有发送时刻') + '">'
      + esc(aicText('value_unknown') || '未知') + '</span>'
      + '<small class="nb-time-note">' + esc(nbTimeNote(row)) + '</small>';
  }
  return '<span title="' + esc(fmtDT(ms)) + '">' + esc(fmtRel(ms)) + '</span>';
}

function nbResendBtnHtml(row) {
  const n = row || {};
  if (n.delivered || n.channel === 'none' || NB_RESENDABLE.indexOf(String(n.status)) < 0) return '';
  return '<button class="btn sm ghost" type="button" data-act="nb-resend" data-id="' + esc(n.id) + '"'
    + ' title="' + esc(aicText('nb_resend_hint') || '按原渠道再发一次（同一条重复点只发一次）') + '">'
    + Icon('send', 12) + esc(aicText('nb_resend') || '重投') + '</button>';
}

function nbRowHtml(row, channels) {
  const n = row || {};
  const info = nbStatusInfo(n.status);
  const event = nbEventName(n.event);
  // 「原因」标成一个独立文字节点：英文界面下翻成 Reason，后面的值是后端原文
  const why = info.delivered ? ''
    : '<small class="nb-why" title="' + esc(nbReasonText(n)) + '">'
      + '<span class="nb-why-k">' + esc(aicText('nb_reason') || '原因') + '</span> '
      + '<span class="nb-why-v">' + esc(nbReasonText(n)) + '</span></small>';
  // data-status 只写认得的状态码：陌生 code 不进 DOM（界面上也不显示）
  const statusAttr = info.unknown ? '' : ' data-status="' + esc(n.status) + '"';
  return '<tr class="nb-row' + (info.delivered ? '' : ' undelivered') + '" data-id="' + esc(n.id)
    + '"' + statusAttr + '>'
    + '<td class="num">' + nbTimeHtml(n) + '</td>'
    + '<td><span class="chip">' + Icon(nbChannelIcon(n.channel), 13) + esc(nbChannelName(n.channel, channels)) + '</span></td>'
    + '<td><div class="cell-inline"><b>' + esc(n.title || aicText('nb_untitled') || '无标题') + '</b>'
      + (event ? '<small>' + esc(event) + '</small>' : '') + '</div></td>'
    + '<td>' + nbStatusTag(n.status) + why + nbOutcomeHtml(n) + '</td>'
    + '<td><div class="nb-acts">' + nbResendBtnHtml(n)
      + '<button class="btn sm ghost" type="button" data-act="nb-detail" data-id="' + esc(n.id)
      + '" aria-expanded="false">' + esc(aicText('nb_expand') || '展开原因') + '</button></div></td>'
    + '</tr>';
}

// 展开行：原因 / 正文摘要 / 自动重试计划（后端 F24）。默认收起，点「展开原因」才显示
function nbDetailHtml(row) {
  const n = row || {};
  const retryAt = parseDateMs(n.retry_at);
  const retry = retryAt === null ? '' : '<div><span class="hint">'
    + esc(aicText('nb_retry_planned') || '计划自动重试') + '</span>'
    + ' <b title="' + esc(fmtDT(retryAt)) + '">' + esc(fmtRel(retryAt)) + '</b>'
    + ' <span class="hint">' + esc(aicText('nb_retry_count') || '已自动重试')
    + ' ' + esc(fmtInt(n.retry_count, unknownText())) + '</span></div>';
  const summary = String(n.summary || '').trim();
  return '<tr class="nb-detail" id="nb-detail-' + esc(n.id) + '" data-id="' + esc(n.id) + '" hidden>'
    + '<td colspan="5"><div class="nb-detail-box">'
    + '<div><span class="hint">' + esc(aicText('nb_reason') || '原因') + '</span> <b>' + esc(nbReasonText(n)) + '</b></div>'
    + (summary ? '<div><span class="hint">' + esc(aicText('nb_summary') || '内容摘要') + '</span> <span>' + esc(summary) + '</span></div>' : '')
    + retry
    + '<div><span class="hint">' + esc(aicText('nb_status_code') || '状态码') + '</span> <span class="mono">'
    + esc(n.status || '') + '</span></div>'
    + '</div></td></tr>';
}

function nbTableHtml(rows, channels) {
  const list = rows || [];
  const chans = channels || _nbChannels;
  if (!list.length) {
    const filtered = !!(_nbFilter.channel || _nbFilter.status || _nbFilter.hours);
    const text = filtered
      ? (aicText('nb_empty_filtered') || '没有符合条件的通知记录')
      : (aicText('nb_empty_all') || '还没有通知记录：告警、日报与测试消息都会记在这里');
    return emptyRow(5, text, 'bell');
  }
  return list.map(row => nbRowHtml(row, chans) + nbDetailHtml(row)).join('');
}

// 时间窗口 → since（后端收 YYYY-MM-DDTHH:MM[:SS]）；0 表示全部时间，不传
function nbSince(hours, nowMs) {
  const h = Number(hours);
  if (!Number.isFinite(h) || h <= 0) return '';
  const now = Number.isFinite(nowMs) ? nowMs : Date.now();
  const d = new Date(now - h * 3600000);
  return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate())
    + 'T' + pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
}

function nbQuery(filter, nowMs) {
  const f = filter || _nbFilter || {};
  const q = new URLSearchParams();
  if (f.channel) q.set('channel', f.channel);
  if (f.status) q.set('status', f.status);
  const since = nbSince(f.hours, nowMs);
  if (since) q.set('since', since);
  q.set('limit', String(NB_LIMIT));
  return '?' + q.toString();
}

// 重投后就地更新一行：成功 → sent，失败 → 保持未送达并把原因换成这次的原因；然后只重画表格体
function nbApplyResend(id, res, err) {
  const row = (_nbRows || []).find(r => String(r.id) === String(id));
  // 接口回的形状是 { ok, message, data: 服务端结果 }：状态 / 已送达 / 时间在 data 里。
  // 以前只读顶层，status 永远是 undefined——「上一次重投还在进行中」那句永远显示不出来，
  // 重投成功后时间列也刷不新（2026-12-28 与时间列一起修）。顶层 ok / message 优先，那是接口给用户的话。
  const flat = (res && res.data && typeof res.data === 'object') ? Object.assign({}, res.data, res) : (res || {});
  const outcome = err
    ? { tone: 'failed', text: (aicText('nb_resend_error', { reason: (err && err.message) || '请求异常' })
        || fillTpl('重投失败：{reason}', { reason: (err && err.message) || '请求异常' })) }
    : nbResendOutcome(flat);
  const r = flat;
  if (row && !err && r.ok) {
    row.status = String(r.status || 'sent');
    row.delivered = true;
    row.reason = '';
    row.error = '';
    if (r.sent_at) row.sent_at = r.sent_at;
  } else if (row && !err && String(r.status) === 'sent') {   // 已经被别的路径发出去过
    row.status = 'sent';
    row.delivered = true;
    row.reason = '';
    row.error = '';
  }
  if (row) {
    row._outcome = outcome;
    if (err) row.reason = (err && err.message) || row.reason;   // 这次请求本身失败：原因就是它
    else if (!row.delivered && r.message) row.reason = String(r.message);
  }
  nbPaint();
  return outcome;
}

// 只重画表格体：工具栏（筛选下拉）与焦点都不动
function nbPaint() {
  const body = document.getElementById('nb-tbody');
  if (body) body.innerHTML = nbTableHtml(_nbRows, _nbChannels);
}

function nbToolbarHtml(channels) {
  const chans = channels || _nbChannels;
  const opt = (value, label, active) => '<option value="' + esc(value) + '"'
    + (String(active) === String(value) ? ' selected' : '') + '>' + esc(label) + '</option>';
  const channelOpts = [opt('', aicText('nb_all_channels') || '全部渠道', _nbFilter.channel)];
  chans.forEach(c => channelOpts.push(opt(c.key, c.name, _nbFilter.channel)));
  channelOpts.push(opt('none', aicText('nb_channel_none') || '未配置渠道', _nbFilter.channel));
  return '<div class="nb-filters">'
    + '<label class="field inline"><span>' + esc(aicText('nb_channel') || '渠道') + '</span>'
    + '<select id="nb-channel" aria-label="' + esc(aicText('nb_channel') || '渠道') + '">' + channelOpts.join('') + '</select></label>'
    + '<label class="field inline"><span>' + esc(aicText('nb_status') || '状态') + '</span>'
    + '<select id="nb-status" aria-label="' + esc(aicText('nb_status') || '状态') + '">'
    + NB_STATUS_FILTERS.map(pair => opt(pair[0], pair[1], _nbFilter.status)).join('') + '</select></label>'
    + '<label class="field inline"><span>' + esc(aicText('nb_range') || '时间范围') + '</span>'
    + '<select id="nb-hours" aria-label="' + esc(aicText('nb_range') || '时间范围') + '">'
    + NB_RANGES.map(pair => opt(pair[0], pair[1], _nbFilter.hours)).join('') + '</select></label>'
    + '</div>';
}

async function pageNotifyHistory() {
  const [cfg, rows] = await Promise.all([
    API.notifyConfig().catch(() => ({ channels: [] })),
    API.get('/api/notify' + nbQuery(_nbFilter)),
  ]);
  _nbChannels = (cfg && cfg.channels) || [];
  _nbRows = rows || [];
  const count = aicText('nb_count', { n: fmtInt(_nbRows.length, unknownText()) })
    || fillTpl('共 {n} 条', { n: _nbRows.length });
  return {
    html: '<div class="card">'
      + '<div class="card-h"><span class="card-title">' + esc(aicText('nb_title') || '通知历史') + '</span>'
      + '<span class="card-hint">' + esc(aicText('nb_hint') || '只有真的发出去才算送达；未送达带原因，可按原渠道重投') + '</span>'
      + '<span class="card-h-actions"><span class="hint" id="nb-count">' + esc(count) + '</span>'
      + '<button class="btn sm" type="button" data-act="nb-refresh">' + Icon('refresh', 13)
      + esc(aicText('nb_refresh') || '刷新') + '</button></span></div>'
      + '<div class="card-b">'
      + nbToolbarHtml(_nbChannels)
      + '<div class="table-wrap"><table>'
      + '<thead><tr><th>' + esc(aicText('nb_col_time') || '时间') + '</th>'
      + '<th>' + esc(aicText('nb_channel') || '渠道') + '</th>'
      + '<th>' + esc(aicText('nb_col_title') || '标题') + '</th>'
      + '<th>' + esc(aicText('nb_status') || '状态') + '</th>'
      + '<th>' + esc(aicText('nb_col_actions') || '操作') + '</th></tr></thead>'
      + '<tbody id="nb-tbody">' + nbTableHtml(_nbRows, _nbChannels) + '</tbody>'
      + '</table></div></div></div>',
    after() { nbBind(); },
  };
}

// 筛选变了就重查一次（只重画表格体 + 计数，不整页重绘）：输入焦点与滚动位置都保住
async function nbRefreshList() {
  const seq = ++_nbSeq;
  const body = document.getElementById('nb-tbody');
  if (body && !body.querySelector('.nb-row')) {
    body.innerHTML = '<tr><td colspan="5"><div class="empty"><span class="spinner"></span><div>'
      + esc(aicText('nb_loading') || '正在读取通知历史…') + '</div></div></td></tr>';
  }
  try {
    const rows = await API.get('/api/notify' + nbQuery(_nbFilter));
    if (seq !== _nbSeq || current !== 'notify-history') return;
    _nbRows = rows || [];
    nbPaint();
    const count = document.getElementById('nb-count');
    if (count) {
      count.textContent = aicText('nb_count', { n: fmtInt(_nbRows.length, unknownText()) })
        || fillTpl('共 {n} 条', { n: _nbRows.length });
    }
  } catch (err) {
    if (seq !== _nbSeq || current !== 'notify-history') return;
    const why = (err && err.message) || '请求异常';
    const text = aicText('nb_load_failed', { reason: why }) || fillTpl('通知历史加载失败：{reason}', { reason: why });
    if (body) body.innerHTML = '<tr><td colspan="5">' + emptyBlock(text, 'alert') + '</td></tr>';
    toast(text, 'err');
  }
}

function nbBind() {
  const on = (id, key) => {
    const el = document.getElementById(id);
    if (el) el.onchange = () => { _nbFilter[key] = key === 'hours' ? +el.value : el.value; nbRefreshList(); };
  };
  on('nb-channel', 'channel');
  on('nb-status', 'status');
  on('nb-hours', 'hours');
}

// 展开 / 收起原因：同行下面的明细行，按钮 aria-expanded 跟着变
function nbToggleDetail(btn) {
  const id = btn && btn.dataset ? btn.dataset.id : '';
  const row = document.getElementById('nb-detail-' + id);
  if (!row) return null;
  const open = row.hasAttribute('hidden');
  if (open) row.removeAttribute('hidden'); else row.setAttribute('hidden', '');
  btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  btn.textContent = open ? (aicText('nb_collapse') || '收起') : (aicText('nb_expand') || '展开原因');
  return open;
}

// 重投：第一次点变成「再点一次确认重投」，第二次才真的发（服务端还有原子认领兜底，重复点不会重复发）
async function nbResend(btn) {
  if (!btn || btn.dataset.busy === '1') return null;
  const id = btn.dataset.id;
  if (!btn.dataset.confirm) {
    btn.dataset.confirm = '1';
    btn.innerHTML = Icon('alert', 12) + esc(aicText('nb_resend_confirm') || '再点一次确认重投');
    return null;
  }
  btn.dataset.busy = '1';
  try {
    const res = await withLoading(btn, () => API.post('/api/notify/resend', { id: +id }));
    const outcome = nbApplyResend(id, res);
    toast(outcome.text, outcome.tone === 'ok' ? 'ok' : 'err');
    return res;
  } catch (err) {
    const outcome = nbApplyResend(id, null, err);
    toast(outcome.text, 'err');
    return null;
  } finally {
    delete btn.dataset.busy;
    delete btn.dataset.confirm;
  }
}
