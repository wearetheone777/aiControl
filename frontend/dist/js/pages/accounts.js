// 账号详情、添加账号、凭据维护
const EDITION_NAME = { cn: '国内版', intl: '国际版' };

// F61 回收站：软删除的账号在这里恢复（回到删除前的状态）或彻底删除（连带签到 / 积分记录）
async function openTrash() {
  let items;
  try { items = await API.trashList(); } catch (err) { return toast(err.message, 'err'); }
  const rows = items.map(t => `<tr>
      <td><div class="cell-person">${avatar(t.alias, t.platform)}<div><b>${esc(t.alias)}</b><small>${esc(t.platform_name || t.platform)} · 删除前 ${esc(t.prev_status === 'active' ? '启用' : t.prev_status === 'disabled' ? '已停用' : t.prev_status)}</small></div></div></td>
      <td class="muted"${fmtRelTitle(t.deleted_at)}>${esc(fmtRel(t.deleted_at))}</td>
      <td>${t.expired ? '<span class="tag failed">已到期</span>' : `<span class="tag ok">剩 ${t.days_left} 天</span>`}</td>
      <td style="text-align:right;white-space:nowrap">
        <button class="btn sm" data-act="trash-restore" data-id="${t.id}">${Icon('check', 13)}恢复</button>
        <button class="btn sm ghost danger" data-act="trash-purge" data-id="${t.id}" data-alias="${esc(t.alias)}">${Icon('x', 13)}彻底删除</button></td>
    </tr>`).join('');
  openModal('账号回收站', `<div class="card-b" style="padding:0">
    <div class="table-wrap"><table><thead><tr><th>账号</th><th>删除时间</th><th>可恢复</th><th></th></tr></thead>
    <tbody>${rows || '<tr><td colspan="4" class="muted" style="text-align:center;padding:18px">回收站是空的</td></tr>'}</tbody></table></div></div>
    <p class="hint">删除的账号保留 30 天，到期后自动彻底删除。恢复会回到删除前的状态；彻底删除会连带签到记录与积分流水，不可恢复。</p>
    ${items.length ? `<div class="form-foot"><button class="btn ghost danger" data-act="trash-purge-all" data-trash-count="${items.length}">${Icon('x', 13)}清空回收站</button>
      <button class="btn" data-act="close-modal">关闭</button></div>` : ''}`, true);
}
const TIER_SHORT = { B: '待实装', C: '需浏览器 / GUI', D: '待验证', none: '无签到机制' };
// 签到通道：账号可以指定走哪条；'' 是自动（HTTP 优先，必要时按开关回退到本机客户端）
const CHANNEL_NAME = { http: 'HTTP 接口', rpc: '客户端代发', cdp: '客户端接管', gui: '界面点击', browser: '浏览器', mock: '演示', platform_client: '平台客户端', none: '通道不可用' };

// 签到记录的通道标签：老记录（加列之前写入的）没有通道信息，如实写"未记录"，
// 不拿账号现在的通道设置去冒充当时的通道
function channelChip(channel, detail) {
  const key = channel || (detail && detail.channel) || '';
  if (!key) return '<span class="chip ck-unknown" title="这条记录写入时还没有采集通道">未记录</span>' + signinSourceChip(detail);
  return `<span class="chip" title="这次签到走的通道">${esc(CHANNEL_NAME[key] || key)}</span>` + signinSourceChip(detail);
}

// 账号详情顶部的"最近签到结果"：最近一次的结果徽标 / 签到时间 / 获得积分 / 积分变化 / 原因 / 通道，
// 下面附最近 14 天小表看趋势；底部的「签到记录」保留完整历史。
function checkinResultSection(recs) {
  const latest = (recs || [])[0];
  if (!latest) {
    return `<div class="section-h"><span>最近签到结果</span></div>
      <div class="ck-latest">${emptyBlock('还没有签到记录', 'inbox')}</div>`;
  }
  const detail = latest.detail_json || {};
  const before = Number(latest.points_before) || 0, after = Number(latest.points_after) || 0;
  const delta = after - before;
  const deltaText = delta > 0 ? `+${delta}` : delta < 0 ? `${delta}` : '±0';
  const gained = Number(latest.gained_points) || 0;
  const balanceNote = checkinBalanceSummary(detail);
  const reason = detail.message || '';
  // 顶部的「获得积分」与下面的小表用同一套写法：0 分是「±0」，未知是「未知」，绝不写 0
  const gainedText = checkinPointsText(gained, true, checkinStateOf(latest.result));
  const recent = recs.slice(0, 14);
  const hasLegacy = recent.some(r => !(r.channel || (r.detail_json || {}).channel));
  const rows = recent.map(r => {
    const d = r.detail_json || {};
    const b = Number(r.points_before) || 0, a = Number(r.points_after) || 0, diff = a - b;
    const diffText = diff > 0 ? `+${diff}` : diff < 0 ? `${diff}` : '±0';
    const state = checkinStateOf(r.result);            // 与签到页同一套五态，同一记录两页同一个词
    const g = checkinPointsText(r.gained_points, true, state);
    return `<tr>
      <td class="num muted">${esc(r.checkin_date)}</td>
      <td>${checkinStateTag(state)}${r.attempts > 1 ? `<span class="muted" title="当天第 ${r.attempts} 次运行"> ×${r.attempts}</span>` : ''}</td>
      <td class="${g.startsWith('+') ? 'pos' : 'muted'}">${esc(g)}</td>
      <td class="num muted">${r.points_before}<span class="arrow">${Icon('arrow', 12)}</span><b class="after">${r.points_after}</b><span class="ck-delta ${diff > 0 ? 'pos' : diff < 0 ? 'neg' : 'muted'}">${diffText}</span></td>
      <td class="wrap ck-reason" data-i18n-skip>${d.message ? `<span class="clamp2" title="${esc(d.message)}">${esc(d.message)}</span>` : '—'}</td>
      <td>${channelChip(r.channel, d)}</td>
    </tr>`;
  }).join('');
  return `<div class="section-h"><span>最近签到结果</span><span class="card-hint">最近 14 天</span></div>
    <div class="ck-latest">
      <div class="ck-latest-top">
        <span class="ck-tags">${tag(latest.result)}${latest.attempts > 1 ? `<span class="muted" title="当天第 ${latest.attempts} 次运行"> ×${latest.attempts}</span>` : ''}</span>
        <span class="ck-when"><em>签到时间</em>${esc(fmtDT(latest.finished_at || latest.started_at))}</span>
      </div>
      <div class="ck-grid">
        <div><span>获得积分</span><b class="${gainedText.startsWith('+') ? 'pos' : 'muted'}">${esc(gainedText)}</b></div>
        <div><span>积分变化</span><b>${esc(before)}<span class="arrow">${Icon('arrow', 12)}</span>${esc(after)}<span class="ck-delta ${delta > 0 ? 'pos' : delta < 0 ? 'neg' : 'muted'}">（${deltaText}）</span></b></div>
        <div><span>通道</span><b>${channelChip(latest.channel, detail)}</b></div>
      </div>
      ${balanceNote ? `<div class="ck-msg"><span class="ck-label">余额口径</span>${balanceNote}</div>` : ''}
      ${reason ? `<div class="ck-msg"><span class="ck-label">失败 / 提示原因</span><p data-i18n-skip>${esc(reason)}</p></div>` : ''}
    </div>
    <div class="table-wrap" style="margin-top:8px"><table>
      <thead><tr><th>日期</th><th>结果</th><th>获得</th><th>积分变化</th><th>原因</th><th>通道</th></tr></thead>
      <tbody>${rows}</tbody>
    </table></div>
    ${hasLegacy ? '<p class="hint">标为「未记录」的是这次改动之前写入的老记录：当时没有采集通道，不按账号现在的设置倒推。</p>' : ''}`;
}

// 签到历史（2026-12-28）：最近 N 天逐日一行——日期、结果、获得积分、失败原因、通道。
// 默认只摊开最近 7 天，其余折在「展开其余 N 天」里；失败行的类别一眼可见，点开看平台原文摘要。
// 五态文案、得分写法、结论全部与签到页同源（ui.js 的 CHECKIN_STATE_* 与后端 checkin_history）。
function checkinHistoryRow(g) {
  const state = g.state || 'not_run';
  const fail = g.failure || null;
  const pts = checkinPointsText(g.gained_points, g.gained_known !== false, state);
  const raw = g.message || g.platform_error_description || g.platform_error || '';
  const failTone = !fail ? '' : (fail.kind === 'temporary' ? 'orange'
    : (fail.kind === 'terminal' || fail.kind === 'relogin') ? 'failed' : 'gray');
  const failTag = fail ? `<span class="tag ${failTone}">${esc(AIC_LABELS.checkinFailureText(fail.kind))}</span>` : '';
  // 失败行：类别先摆出来（一眼看出是能等重试、还是只能本人重登），平台原文折在展开里
  const reason = !fail
    ? (raw ? `<span class="clamp1" data-i18n-skip title="${esc(raw)}">${esc(raw)}</span>` : '<span class="muted">—</span>')
    : (raw
      ? `<details class="ck-hist-why"><summary>${failTag}<span class="muted">看平台原文</span></summary><p data-i18n-skip>${esc(raw)}</p></details>`
      : failTag);
  const channel = g.has_record === false ? '<span class="muted">—</span>' : channelChip(g.channel, {});
  // 重试次数（2026-12-28）：有重试就写「重试 N 次」，展开看每次尝试的时间与原因（后端 detail.attempts_log）
  const attempts = Number(g.attempts) || 0;
  const logs = Array.isArray(g.attempts_log) ? g.attempts_log : [];
  const retry = g.retried
    ? `<details class="ck-hist-retry" data-role="ck-hist-retry" data-attempts="${attempts}">
        <summary><span class="chip" title="${esc(aicText('ck_attempts_title', { n: attempts }) || `当天共 ${attempts} 次尝试`)}">${esc(aicText('ck_retry_count', { n: Math.max(1, attempts - 1) }) || `重试 ${attempts - 1} 次`)}</span><span class="muted">${esc(aicText('ck_attempts_show') || '看每次尝试')}</span></summary>
        <ol class="ck-attempts">${logs.length
          ? logs.map(checkinAttemptRow).join('')
          : `<li class="muted">${esc(aicText('ck_attempts_missing') || '没有留下每次尝试的明细（老记录）')}</li>`}</ol>
      </details>`
    : '';
  return `<tr class="ck-hist-row" data-role="ck-hist-row" data-state="${esc(state)}">
      <td class="num muted">${esc(g.date)}</td>
      <td>${checkinStateTag(state)}${retry}</td>
      <td class="${pts.startsWith('+') ? 'pos' : 'muted'}">${esc(pts)}</td>
      <td class="wrap">${reason}</td>
      <td>${channel}</td>
    </tr>`;
}

// 一次尝试：第几次 / 什么时候（相对时间，悬停看确切时刻）/ 结果码 / 原因摘要
function checkinAttemptRow(a) {
  const n = Number(a.n) || 0;
  const when = a.at ? `<span title="${esc(fmtDT(a.at))}">${esc(fmtRel(a.at))}</span>` : '<span class="muted">—</span>';
  const code = a.code ? ` · <span class="mono">${esc(a.code)}</span>` : '';
  const why = a.message ? `<div class="ck-attempt-why" data-i18n-skip>${esc(a.message)}</div>` : '';
  return `<li>${esc(aicText('ck_attempt_no', { n }) || `第 ${n} 次`)} · ${when} · ${esc(a.result || '—')}${code}${why}</li>`;
}

function checkinHistorySection(hist) {
  if (!hist || !Array.isArray(hist.items) || !hist.items.length) return '';
  const items = hist.items;
  const folded = Math.max(1, Math.min(Number(hist.collapsed_days) || 7, items.length));
  const sum = hist.summary || {};
  const table = body => `<div class="table-wrap ck-hist-wrap"><table class="ck-hist">
      <thead><tr><th>日期</th><th>结果</th><th>获得积分</th><th>失败原因</th><th>通道</th></tr></thead>
      <tbody>${body}</tbody></table></div>`;
  // 合计只说已知的部分：有几天余额没取到就明写「N 天未知」，绝不把未知当 0 加进去
  const unknownDays = Number(sum.gained_unknown_days) || 0;
  const total = Number(sum.gained_points) || 0;
  const totalText = unknownDays
    ? `已知到账 ${total > 0 ? '+' + total : '±0'}（${unknownDays} 天余额未知，不按 0 计）`
    : (total > 0 ? `已知到账 +${total}` : '已知到账 ±0');
  const retried = Number(sum.retried_days) || 0;
  return `<div class="section-h" data-role="ck-history"><span>签到历史</span>
      <span class="card-hint">近 ${Number(hist.days) || items.length} 天 · 成功 ${Number(sum.success) || 0} / 已领取 ${Number(sum.already) || 0} / 未成功 ${Number(sum.failed) || 0} / 无活动 ${Number(sum.no_activity) || 0} / 未参与 ${Number(sum.not_run) || 0}</span></div>
    ${table(items.slice(0, folded).map(checkinHistoryRow).join(''))}
    ${items.length > folded ? `<details class="ck-hist-more" data-role="ck-history-more"><summary>展开其余 ${items.length - folded} 天</summary>${table(items.slice(folded).map(checkinHistoryRow).join(''))}</details>` : ''}
    <p class="hint" data-role="ck-history-total">${esc(totalText)}${retried ? ` · ${retried} 天重试过` : ''}</p>`;
}

// 通道下拉：不可选项留在列表里但标出原因，免得用户以为"没这个功能"。
// 选项原样挂在容器上，切换时据此更新说明（弹窗里可能没有平台目录可查）
function channelSelect(selected, options) {
  return `<span class="channel-pick" data-channel-options="${esc(JSON.stringify(options || []))}">
    <select id="acct-channel" data-change="acct-channel">${(options || []).map(o =>
      `<option value="${esc(o.key)}"${(selected || '') === o.key ? ' selected' : ''}${o.available ? '' : ' disabled'}>${esc(o.label)}${o.available ? '' : '（不可用）'}</option>`).join('')}</select></span>`;
}

function proxySelect(id, selected, proxies) {
  return `<select id="${id}">
    <option value="">直连（不使用代理）</option>
    ${(proxies || []).map(p => `<option value="${p.id}"${Number(selected) === p.id ? ' selected' : ''}>${esc(p.label)} · ${esc(p.url)}${p.enabled ? '' : '（已停用）'}</option>`).join('')}
  </select>`;
}

function syncChannelHint() {
  const select = document.getElementById('acct-channel');
  const hint = document.querySelector('#modal-root [data-role="channel-hint"]');
  if (!select || !hint) return;
  const wrap = select.closest('.channel-pick');
  let options = [];
  try { options = JSON.parse(wrap?.dataset.channelOptions || '[]'); } catch { options = []; }
  const hit = options.find(o => o.key === select.value) || {};
  hint.textContent = hit.available === false ? (hit.reason || '这台设备不支持') : (hit.hint || '');
}

// P14：账号列表的本地筛选（搜索 + 状态）。筛选状态放在页面级变量里，切换页面回来还在
let _acctQuery = '';
let _acctFilter = 'all';
let _acctGroup = '';          // 按分组筛选：'' 全部；'__none__' 未分组；其余是分组名
let _acctTag = '';            // 按标签筛选：'' 全部；其余是标签名
let _acctEdition = '';        // F05 补：按版本（国内 / 国际）筛选：'' 全部；'cn' / 'intl'
// 通道筛选：'' 全部；'src:local' / 'src:external' 按 /api/accounts/credential-expiry 的 session_source，
// 'auto' 与其余签到通道 key 按 accounts.channel（后端 channel_service 的白名单）。两类维度分开前缀，一眼分清。
let _acctChannelFilter = '';
let _acctPlatform = '';       // 按 accounts.platform 分类筛选（与通道筛选同时生效）
let _acctSel = new Set();     // 多选：当前勾选的账号 id
// F67 账号列表视图：table 表格 / cards 卡片；偏好记在 localStorage
let _acctView = 'table';
try { _acctView = localStorage.getItem('aic_acct_view') === 'cards' ? 'cards' : 'table'; } catch (e) {}

function accountMatches(a, q, filter, group, tag, edition, channelFilter, credMap, platform) {
  if (filter && filter !== 'all') {
    if (filter === 'expired' || filter === 'restricted') { if (a.status !== filter) return false; }
    else if (filter === 'disabled') { if (a.status === 'active' || a.status === 'expired' || a.status === 'restricted') return false; }
    else if (filter === 'failed') { if (!(a.fail_list || []).length) return false; }
    else if (filter === 'ok') { if (!(a.success_list || []).length) return false; }
    else if (filter === 'pending') { if (a.status !== 'active' || a.today_result) return false; }
  }
  if (group) {
    if (group === '__none__') { if ((a.group_name || '').trim()) return false; }
    else if ((a.group_name || '') !== group) return false;
  }
  if (tag && !((a.tags || []).includes(tag))) return false;
  if (edition && (a.edition || 'cn') !== edition) return false;
  if (platform && (a.platform || '') !== platform) return false;
  // 通道下拉与搜索 / 标签 / 版本 / 状态 chip 同时生效（AND）。'src:' 走凭据来源，其余走账号签到通道（'' = 自动）
  if (channelFilter) {
    if (channelFilter.startsWith('src:')) {
      const cw = credMap && credMap.get(Number(a.id));
      if (!cw || (cw.session_source || '') !== channelFilter.slice(4)) return false;
    } else if (channelFilter === 'auto') {
      if (a.channel || '') return false;
    } else if ((a.channel || '') !== channelFilter) return false;
  }
  const text = (q || '').trim().toLowerCase();
  if (!text) return true;
  return [a.alias, a.platform, a.platform_name, a.status, a.group_name, ...(a.tags || [])]
    .some(v => String(v || '').toLowerCase().includes(text));
}

function groupOptions(accts, groups) {
  const names = new Set((groups || []).map(x => x.name));
  accts.forEach(a => { if ((a.group_name || '').trim()) names.add(a.group_name); });
  return [...names].sort();
}

function tagOptions(accts, tags) {
  const names = new Set((tags || []).map(x => x.name));
  accts.forEach(a => (a.tags || []).forEach(t => names.add(t)));
  return [...names].sort();
}

function batchBar(shown, total) {
  const n = _acctSel.size;
  if (!shown.length) return '';
  const btn = (act, label, cls = '') => `<button class="btn sm ${cls}" type="button" data-act="${act}">${label}</button>`;
  return `<div class="batch-bar${n ? ' active' : ''}">
    <label class="check inline"><input type="checkbox" id="acct-select-all"${shown.length && shown.every(a => _acctSel.has(a.id)) ? ' checked' : ''}><span>全选当前 ${shown.length} 个</span></label>
    <span class="hint" data-role="batch-count">${n ? `已选 ${n} 个` : '勾选账号后可批量操作'}</span>
    <span class="batch-actions">
      ${btn('batch-checkin', `${Icon('play', 13)}批量签到`)}${btn('batch-probe', `${Icon('check', 13)}批量测试`)}
      ${btn('batch-enable', '启用')}${btn('batch-disable', '停用')}
      ${btn('batch-group', '设分组')}${btn('batch-tags', '设标签')}${btn('batch-delete', `${Icon('x', 13)}删除`, 'ghost danger')}
      ${n ? btn('batch-clear', '取消选择', 'ghost') : ''}
    </span>
  </div>`;
}

// F12 批量签到实时进度：进度弹窗里的一行（弹窗外壳在 pages/progress.js，任务页「立即执行」共用）。
// state：wait 等待中 / run 签到中 / done 已出结果
function bpRow(a, state, r) {
  const status = state === 'wait' ? tag('none', '等待中')
    : state === 'run' ? `<span class="tag accent bp-run"><span class="spinner"></span>签到中</span>`
    // F13 七态：跟账号页徽标同一套状态（限流 N 分钟 / 待确认），r 里是流式事件带的 state
    : `<span class="bp-res">${stateTag({ today_state: r.state, today_state_kind: r.state_kind, today_state_text: r.state_text, today_retry_at: r.retry_at })}<small>${esc(r.message || '')}</small></span>`;
  const pts = state === 'done' && r.gained_points > 0 ? `<span class="pts">+${r.gained_points}<small>积分</small></span>` : '';
  // 账号名是用户自己起的：英文界面下也不翻译（data-i18n-skip）
  return `<div class="row bp-row ${state}" data-bp-id="${a.id}">
    ${avatar(a.alias, String(a.id))}
    <div class="row-main"><b data-i18n-skip>${esc(a.alias || '#' + a.id)}</b><small>${esc(a.platform || '')}</small></div>
    ${pts}${status}
  </div>`;
}

// 走 /api/checkins/run-stream：每完成一个账号推一条，边跑边出结果，不用等全部跑完。
// ids 省略 = 全部启用的账号（顶栏「立即签到」用）。点「停止」或关掉弹窗就不再跑后面的账号
// （正在跑的那个会跑完）；结束后刷新当前页的今日状态
let _batchStreamActive = false;    // 批量签到流进行中：双击入口/重复触发会重开弹窗并中断上一条流，这里直接拦截
async function batchCheckinStream(ids, label = '批量签到') {
  if (_batchStreamActive) return toast('批量签到正在进行中，请等这一批跑完', 'err');
  _batchStreamActive = true;
  try {
  const view = openProgress({
    title: label, label, row: bpRow,
    hint: '逐个账号签到，账号之间按「错峰」设置等待',
    stopped: v => `已停止：完成 ${v.done} / ${v.total}`,
    lost: v => ({ headline: v.done ? `连接中断：完成 ${v.done} / ${v.total}` : '连接中断，没有拿到结果' }),
  });
  let ok = 0;
  await view.run('/api/checkins/run-stream', ids ? { ids } : {}, ev => {
    if (ev.type === 'start') {
      view.setRows(ev.queue);
      view.count(ev.total ? `0 / ${ev.total}` : '没有启用中的账号，没有可签到的');
    } else if (ev.type === 'running') {
      view.update(ev.id, 'run');
    } else if (ev.type === 'result') {
      if (ev.ok) ok += 1;
      view.update(ev.id, 'done', ev);
      view.tick();
    } else if (ev.type === 'done') {
      view.finish({
        headline: ev.total ? `签到完成：成功 ${ok} / ${ev.total}` : '',
        toast: ev.total ? `${label}：成功 ${ok} / ${ev.total}` : '没有启用中的账号',
      });
    }
  });
  } finally { _batchStreamActive = false; }
}

// 凭据单元格：凭据来源 / 是否只读与消费方数量 / 活性状态与最后成功鉴权。数据来自后端只读巡检
// （/api/accounts/credential-expiry）。状态码走 labels.js 与 i18n.js 的词表，没登记的 code 走统一兜底
// 「未知状态」，不把原始 code 丢给用户；文案一律取自词条表（aicText），页面代码不硬编码中文
// 「最后成功鉴权」这一句：天数的起算点可能是凭据写入时刻（一次都没成功鉴权时），
// 所以天数要跟起算点一起说——「从未成功过 6 天前」这种自相矛盾的拼法不能再出现
function credLastAuthHtml(cw) {
  // 没取到就写「未知」：以前这里给「—」，前端还会自己 Math.round 天数——刚鉴权过会显示
  // 「0 天前」，天数算不出来会显示「NaN 天前」（2026-12-28 修）。天数一律交给 fmtRel。
  if (!cw) return esc(unknownText());
  if (!cw.last_auth_ok_at) {
    const rel = fmtRel(cw.credential_issued_at);
    if (!cw.credential_issued_at || rel === unknownText()) return esc(aicText('cred_never_auth'));
    return esc(aicText('cred_never_auth_since_issued', { at: fmtDT(cw.credential_issued_at), rel: rel }));
  }
  const when = esc(fmtDT(cw.last_auth_ok_at));
  const age = fmtRel(cw.last_auth_ok_at);
  return `${when} <span class="muted"${fmtRelTitle(cw.last_auth_ok_at)}>${esc(age)}</span>`;
}

// 「剩余」：后端给的数值是「决定续期的那个令牌」的到期时间，必须把令牌名写出来，
// 否则「状态 即将到期」旁边摆一个「已过期 33.6 小时」看着就是自相矛盾
function credHoursText(cw) {
  if (!cw || cw.expiry_known === false || cw.expires_in_hours == null) return aicText('cred_expiry_unknown');
  const h = Number(cw.expires_in_hours);
  const base = h >= 0 ? aicText('cred_hours_left', { h: h.toFixed(1) })
    : aicText('cred_hours_expired', { h: Math.abs(h).toFixed(1) });
  const token = cw.effective_expires_token === 'refresh' ? aicText('cred_token_refresh') : aicText('cred_token_access');
  return `${base} · ${token}`;
}

// 「状态」：访问令牌已经过期、本处还能自动续期时，如实写「访问令牌已过期，可自动续期」，
// 不再用一个「即将到期」把「已经过期」这件事盖住
function credStateCell(cw) {
  if (!cw) return '—';
  if (cw.access_token_expired && (cw.can_refresh || cw.renewable)) {
    return tag('orange', aicText('cred_state_access_expired_renewable'));
  }
  const label = cw.category_label || AIC_LABELS.credentialStateText(cw.state);
  const tone = cw.state === 'ok' ? 'ok' : cw.state === 'expired' ? 'failed' : 'orange';
  return tag(tone, label);
}

function livenessCell(cw) {
  const source = AIC_LABELS.sessionSourceText(cw.session_source);
  const count = Math.max(1, Number(cw.consumer_count) || 1);
  const readOnly = !!cw.read_only;
  // 只读（来源不允许续期，或同一账号还有别的写者）时写明「该账号有 N 个消费方，本处只读」，原因放进 title
  const access = readOnly
    ? `<span class="chip" title="${esc(cw.read_only_reason || '')}">${esc(aicText('cred_read_only_consumers', { n: count }))}</span>`
    : `<span class="chip">${esc(aicText('cred_writable'))}</span> <span class="chip">${esc(aicText('cred_consumers'))} <b>${count}</b></span>`;
  const state = cw.liveness_state || '';
  const label = aicCodeText(state);
  const tone = cw.terminal ? 'failed'
    : (state === 'stale' || state === 'transient') ? 'orange' : state === 'alive' ? 'ok' : 'gray';
  // 外部会话：多一行「可迁移」提示。这批账号的来源只是客户端 auth 文件的只读快照，客户端一旦切号就会失效，
  // 用户从「通道 → 外部会话」筛出来就能看到它们该迁移；详情弹窗里是真正的迁移入口
  const migrate = cw.migrate_guide
    ? `<div class="acct-cred-line" data-role="cred-migrate" data-available="${cw.migrate_guide.available ? '1' : '0'}"><span class="chip" title="${esc(aicText('migrate_step_snapshot'))}">${esc(aicText('migrate_chip'))}</span></div>`
    : '';
  // 四段各自成行：1440 宽下这一列本来就窄，靠换行读全，不靠横滚（配套 CSS 见 .acct-cred-cell）
  return `<div class="acct-cred" data-role="cred-cell">
    <div class="acct-cred-line" data-role="cred-source" data-source="${esc(cw.session_source || '')}"><span class="chip">${esc(source)}</span></div>
    ${migrate}
    <div class="acct-cred-line" data-role="cred-access" data-read-only="${readOnly ? '1' : '0'}">${access}</div>
    <div class="acct-cred-line" data-role="cred-liveness" data-state="${esc(state)}">${tag(tone, label)}</div>
    <div class="acct-cred-line muted" data-role="cred-last-auth"><span>${esc(aicText('cred_last_auth'))}</span> ${credLastAuthHtml(cw)}</div>
  </div>`;
}

async function pageAccounts() {
  // 第四轮：分组 / 标签、回收站数量失败要区分「确实为空」与「读取失败」，不能静默吞成空 / 0
  let groupsErr = '', trashErr = '';
  // 凭据活性（最后成功鉴权 / 消费方数量 / 本处只读）：后端只读巡检的结果，读失败不挡列表。
  // 下面一共 5 个请求：第 4 个是能力矩阵（结果由 getCapabilities 自己缓存），解构时要用占位跳过它，
  // 否则 credReport 拿到的是能力矩阵、巡检结果被丢掉，凭据列永远只有「—」
  const [accts, groups, trashCount, , credReport] = await Promise.all([
    API.accounts(),
    API.accountGroups().catch(err => { groupsErr = (err && err.message) || '加载失败'; return { groups: [], tags: [] }; }),
    API.trashList().then(t => t.length).catch(err => { trashErr = (err && err.message) || '加载失败'; return null; }),
    getCapabilities(),
    (API.credentialExpiry ? API.credentialExpiry().catch(() => null) : Promise.resolve(null))]);
  const credMap = new Map(((credReport && credReport.items) || []).map(i => [Number(i.account_id), i]));
  // 清理已经不存在的勾选（账号被删 / 换页后）
  const alive = new Set(accts.map(a => a.id));
  [..._acctSel].forEach(id => { if (!alive.has(id)) _acctSel.delete(id); });
  const shown = accts.filter(a => accountMatches(a, _acctQuery, _acctFilter, _acctGroup, _acctTag, _acctEdition, _acctChannelFilter, credMap, _acctPlatform));
  // 表格行与卡片视图共用同一份「账号显示要素」，免得两处口径不一致
  const acctBits = a => {
    let status;
    if (a.status === 'expired') status = tag('no_session');
    else if (a.status === 'restricted') status = tag('restricted');
    else if (a.status !== 'active') status = tag('none', '已停用');
    else status = stateTag(a);                       // F13 七态：已签 / 今日未签 / 无可领 / 限流 N 分钟 / 待确认 / 失败 / 令牌失效
    // 站点只认浏览器会话 / 弹了质询页：提示去浏览器里登录一次
    if (a.needs_browser) status += ' ' + tag('orange', '需浏览器登录');
    const ok = (a.success_list || []).length, fail = (a.fail_list || []).length;
    // 已实装的平台不额外标注；其余写清楚处于哪一步，免得把演示数据当成真实签到
    const tier = a.real || !TIER_SHORT[a.tier] ? '' : ` · ${TIER_SHORT[a.tier]}`;
    // 指定过通道的账号在名字下面标出来：经客户端签的用的是客户端里当前登录的账号，和凭据无关
    const via = a.channel ? `<small>经${esc(CHANNEL_NAME[a.channel] || a.channel)}</small>` : '';
    // 分组 / 标签 / 账号名是用户自己起的名字：英文界面下也不翻译（data-i18n-skip）；title 写全名，截断后悬停可看
    const grp = a.group_name ? `<span class="chip" data-i18n-skip title="分组：${esc(a.group_name)}">${esc(a.group_name)}</span> ` : '';
    const tg = (a.tags || []).map(t => `<span class="chip" data-i18n-skip title="标签：${esc(t)}">${esc(t)}</span> `).join('');
    const meta = (grp || tg) ? `<small class="acct-meta">${grp}${tg}</small>` : '';
    const btn = (act, ico, text) => `<button class="btn sm ghost" data-act="${act}" data-id="${a.id}">${Icon(ico, 13)}${text}</button>`;
    const person = `${a.username ? '<span class="acct-uname">@' + esc(a.username) + '</span> · ' : ''}${esc(a.platform_name || a.platform)}${esc(tier)}`;
    const cw = credMap.get(Number(a.id));
    // 外部会话账号：多一个「迁移」入口——直接在这个账号上发起一次本项目自己的登录。
    // 平台没有本项目登录方式时不给按钮（后端 available=false），只留凭据单元格里那行「可迁移」说明
    const migrateBtn = cw && cw.migrate_guide && cw.migrate_guide.available
      ? `<button class="btn sm ghost" data-act="migrate-login" data-id="${a.id}" data-platform="${esc(a.platform || '')}">${Icon('refresh', 13)}${aicText('migrate_action')}</button>`
      : '';
    const actions = `${btn('run-one', 'play', '签到')}${a.real ? btn('probe', 'check', '测试') : ''}${btn('edit-credential', 'file', '凭据')}${migrateBtn}${btn('detail', 'file', '明细')}`;
    return { status, ok, fail, via, meta, person, actions,
             cred: cw ? livenessCell(cw) : '<span class="muted">—</span>' };
  };
  const rows = shown.map(a => {
    const b = acctBits(a);
    return `<tr>
      <td><input class="acct-check" type="checkbox" data-acct-check="${a.id}"${_acctSel.has(a.id) ? ' checked' : ''} aria-label="选择 ${esc(a.alias)}"></td>
      <td><div class="cell-person">${avatar(a.alias, a.platform)}<div><b data-i18n-skip title="${esc(a.alias)}">${esc(a.alias)}</b><small>${b.person}</small>${b.via}${b.meta}</div></div></td>
      <td>${b.status}</td>
      <td>${a.today_gained > 0 ? `<span class="pos">+${a.today_gained}</span>` : '<span class="muted">—</span>'}</td>
      <td class="num muted">${fmtNum(a.points_before)}<span class="arrow">${Icon('arrow', 13)}</span><b class="after">${fmtNum(a.points_after)}</b></td>
      <td class="muted">累计 <b>${fmtInt(a.total_days)}</b><span class="sep">·</span>${streakText(a)}</td>
      <td>${tag(b.ok ? 'ok' : 'none', b.ok + ' 成功')}${b.fail ? tag('failed', b.fail + ' 失败') : ''}</td>
      <td class="acct-cred-cell" data-cell="cred">${b.cred}</td>
      <td style="text-align:right;white-space:nowrap">${b.actions}</td>
    </tr>`;
  }).join('');
  const cards = shown.map(a => {
    const b = acctBits(a);
    return `<div class="acct-card">
      <div class="acct-card-h">
        <input class="acct-check" type="checkbox" data-acct-check="${a.id}"${_acctSel.has(a.id) ? ' checked' : ''} aria-label="选择 ${esc(a.alias)}">
        ${avatar(a.alias, a.platform)}
        <div class="acct-card-name"><b data-i18n-skip title="${esc(a.alias)}">${esc(a.alias)}</b><small>${b.person}</small>${b.via}${b.meta}</div>
      </div>
      <div>${b.status}</div>
      <div>${b.cred}</div>
      <div class="acct-card-stats">
        <span>今日获得 <b class="${a.today_gained > 0 ? 'pos' : 'muted'}">${a.today_gained > 0 ? '+' + a.today_gained : '—'}</b></span>
        <span>积分 <b>${fmtNum(a.points_before)}</b><span class="arrow">${Icon('arrow', 12)}</span><b class="after">${fmtNum(a.points_after)}</b></span>
        <span>累计 <b>${fmtInt(a.total_days)}</b> 天 · ${streakText(a)}</span>
        <span>${tag(b.ok ? 'ok' : 'none', b.ok + ' 成功')}${b.fail ? tag('failed', b.fail + ' 失败') : ''}</span>
      </div>
      <div class="acct-card-foot">${b.actions}</div>
    </div>`;
  }).join('');
  const listHtml = _acctView === 'cards'
    ? (shown.length ? `<div class="acct-cards">${cards}</div>`
      : emptyBlock(accts.length ? '没有匹配的账号' : '还没有账号，点右上角「添加账号」'))
    : `<div class="table-wrap acct-table-wrap"><table>
      <thead><tr><th style="width:26px"><span class="sr-only">选择</span></th><th>账号</th><th>今日签到</th><th>获得积分</th><th>签到前 → 签到后</th><th>签到天数</th><th>成功 / 失败</th><th class="acct-cred-cell">凭据活性</th><th></th></tr></thead>
      <tbody>${rows || emptyRow(9, accts.length ? '没有匹配的账号' : '还没有账号，点右上角「添加账号」')}</tbody>
    </table></div>`;
  const filters = [['all', '全部'], ['pending', '今日未签到'], ['failed', '有失败'], ['expired', '登录失效'], ['restricted', '受限'], ['disabled', '已停用']];
  const groupsList = groupOptions(accts, groups.groups);
  const tagsList = tagOptions(accts, groups.tags);
  const groupSel = `<select id="acct-group-filter" data-change="acct-group" aria-label="按分组筛选"><option value="">全部分组</option>${
    groupsList.map(n => `<option value="${esc(n)}"${_acctGroup === n ? ' selected' : ''}>${esc(n)}</option>`).join('')
  }<option value="__none__"${_acctGroup === '__none__' ? ' selected' : ''}>未分组</option></select>`;
  const tagSel = tagsList.length ? `<select id="acct-tag-filter" data-change="acct-tag" aria-label="按标签筛选"><option value="">全部标签</option>${
    tagsList.map(n => `<option value="${esc(n)}"${_acctTag === n ? ' selected' : ''}>${esc(n)}</option>`).join('')}</select>` : '';
  // F05 补：按版本筛选（账号的版本从凭据里的 edition / 国际站域名读出来）
  const editionSel = `<select id="acct-edition-filter" data-change="acct-edition" aria-label="按版本筛选"><option value="">全部版本</option>
    <option value="cn"${_acctEdition === 'cn' ? ' selected' : ''}>国内版</option><option value="intl"${_acctEdition === 'intl' ? ' selected' : ''}>国际版</option></select>`;
  // 通道下拉：分组列出「凭据来源」（与凭据列同一口径，来自 /api/accounts/credential-expiry）与
  // 「签到通道」（accounts.channel 的实际取值 + 后端白名单；空串 = 自动签到）。
  // 选项标签一律走 i18n-en.js，英文界面不出现 CJK。
  const channelLabels = [['src:local', '本项目登录'], ['src:external', '外部会话（只读）'],
    ['auto', '自动签到'], ['http', 'HTTP'], ['rpc', 'RPC'], ['cdp', 'CDP'], ['gui', 'GUI']];
  const channelOpt = ([key, label]) => `<option value="${esc(key)}"${_acctChannelFilter === key ? ' selected' : ''}>${esc(aicText(label) || label)}</option>`;
  const channelSel = `<select id="acct-channel-filter" data-change="acct-channel" aria-label="按通道筛选">
    <option value=""${_acctChannelFilter === '' ? ' selected' : ''}>${esc(aicText('全部通道') || '全部通道')}</option>
    <optgroup label="${esc(aicText('凭据来源') || '凭据来源')}">${channelLabels.slice(0, 2).map(channelOpt).join('')}</optgroup>
    <optgroup label="${esc(aicText('签到通道') || '签到通道')}">${channelLabels.slice(2).map(channelOpt).join('')}</optgroup>
  </select>`;
  // 平台下拉：按 accounts.platform 分组、按账号数降序，选项显示中文/英文平台名与数量。
  // 中文名取 PLATFORM_NAME（与后端 registry.platform_name 一致），英文走 aicText 字典；未登记的平台用 key。
  const PLATFORM_NAME = {
    badazi: '百度搭子 DuMate', codearts: 'CodeArts', doubao: '豆包', loomy: '讯飞 Loomy',
    minimax: 'MiniMax', officeace: 'OfficeAce', qoder: 'Qoder', qwenwork: '千问办公 QwenWork',
    trae: 'Trae CN', workbuddy: 'WorkBuddy', xiaohuanxiong: '办公小浣熊',
  };
  const platformCounts = new Map();
  accts.forEach(a => {
    const key = a.platform || '';
    if (!key) return;
    // 默认用平台目录中文名（registry.platform_name 的口径），不拿带账号后缀的 platform_name
    const cur = platformCounts.get(key) || { count: 0, name: PLATFORM_NAME[key] || key };
    cur.count += 1;
    platformCounts.set(key, cur);
  });
  const platformOptions = [...platformCounts.entries()]
    .sort((x, y) => y[1].count - x[1].count || String(aicText(x[1].name) || x[1].name).localeCompare(String(aicText(y[1].name) || y[1].name), 'zh-CN'))
    .map(([key, info]) => `<option value="${esc(key)}"${_acctPlatform === key ? ' selected' : ''}>${esc(aicText(info.name + ' (' + info.count + ')') || (aicText(info.name) || info.name) + ' (' + info.count + ')')}</option>`).join('');
  if (_acctPlatform && !platformCounts.has(_acctPlatform)) _acctPlatform = '';
  const platformSel = `<select id="acct-platform-filter" data-change="acct-platform" aria-label="按平台筛选"><option value=""${_acctPlatform === '' ? ' selected' : ''}>全部平台</option>${platformOptions}</select>`;
  const filtering = _acctQuery || _acctFilter !== 'all' || _acctGroup || _acctTag || _acctEdition || _acctChannelFilter || _acctPlatform;
  const filterBar = `<div class="account-filter">
      <input id="acct-search" type="search" placeholder="搜索账号 / 平台 / 标签…" value="${esc(_acctQuery)}" data-change="acct-search" aria-label="搜索账号">
      ${groupsErr ? `<span class="hint">${Icon('alert', 13)} 分组 / 标签读取失败：${esc(groupsErr)} <button class="chip chip-btn" type="button" data-act="retry-page">重试</button></span>` : ''}
      ${groupsList.length ? groupSel : ''}${tagSel}${editionSel}${platformSel}${channelSel}
      ${filters.map(([k, label]) => `<button class="chip chip-btn${_acctFilter === k ? ' active' : ''}" type="button" data-act="filter-accounts" data-arg="${k}">${label}</button>`).join('')}
      ${filtering ? `<button class="btn sm ghost" data-act="clear-account-filter">清除</button>` : ''}
    </div>`;
  return `<div class="card">
    <div class="card-h"><span class="card-title">全部账号</span><span class="card-hint">共 ${accts.length} 个${shown.length !== accts.length ? ` · 显示 ${shown.length} 个` : ''}</span>
      <span class="card-h-actions acct-card-h-actions" style="display:flex;gap:6px;flex-wrap:wrap">
        <span style="display:inline-flex;gap:2px" role="group" aria-label="账号列表视图">
          <button class="chip chip-btn${_acctView === 'table' ? ' active' : ''}" type="button" data-act="acct-view" data-arg="table">表格</button>
          <button class="chip chip-btn${_acctView === 'cards' ? ' active' : ''}" type="button" data-act="acct-view" data-arg="cards">卡片</button>
        </span>
        <button class="btn sm ghost" data-act="export-accounts-csv">${Icon('send', 13)}导出 CSV</button>
        <button class="btn sm ghost" data-export-open="accounts" title="按数据集 / 格式 / 时间范围导出（默认脱敏）">${Icon('send', 13)}导出</button>
        <button class="btn sm ghost" data-act="open-trash" title="${trashCount === null ? '回收站数量读取失败：' + esc(trashErr) : '删除的账号在这里恢复或彻底删除'}">${Icon('file', 13)}回收站${trashCount === null ? ' (?)' : (trashCount ? ` (${trashCount})` : '')}</button>
        ${trashCount === null ? `<span class="hint">${Icon('alert', 13)} 回收站数量读取失败：${esc(trashErr)} <button class="chip chip-btn" type="button" data-act="retry-page">重试</button></span>` : ''}
        ${canUseHost() && capOK('local_import') ? `<button class="btn sm" data-act="scan-all">${Icon('sparkles', 13)}发现本机账号</button>` : ''}
        <button class="btn primary sm" data-act="add-account">${Icon('user', 14)}添加账号</button>
      </span></div>
    <div class="card-b" style="padding-top:8px">${accts.length ? filterBar + batchBar(shown, accts.length) : ''}${listHtml}</div>
  </div>`;
}

// 连续天数：平台报了才叫"连续"，本机数出来的只能叫"本期累计"，别把两者混成一个说法
function streakText(a) {
  const n = fmtInt(a.streak_days ?? 0, '0');
  if (a.streak_source === 'platform_checkin') {
    return `<span title="平台侧累计打卡天数（小浣熊社区日历真值）">累计打卡 <b>${n}</b></span>`;
  }
  if (a.streak_source === 'local' || a.streak_source === 'local_daily_points') {
    return `<span title="平台没有上报连续天数，这是本机按签到记录数出来的">本期 <b>${n}</b></span>`;
  }
  return `连续 <b>${n}</b>`;
}

// 重登引导（诊断到动作 → 可操作向导）：后端按状态与凭据来源给步骤码（凭据台账项的 relogin_guide），
// 这里画成步骤条：带序号、当前步高亮、每步一句「现在你要做什么」；客户端名与凭据文件路径旁给「复制」，
// 复制出来就是能直接粘的文本。文案全在 i18n.js / i18n-en.js，页面不硬编码。
// 没登记的步骤码走兜底句；认不出的来源按通用的重登流程画；不需要人处理的账号后端不给引导，这里返回空串
const RELOGIN_STEPS = {
  client_relogin: g => ['relogin_client_relogin', { client: g.client }],
  client_check: g => ['relogin_client_check', { client: g.client }],
  panel_reimport_local: () => ['relogin_panel_reimport_local', {}],
  panel_browser_login: () => ['relogin_panel_browser_login', {}],
  panel_paste: () => ['relogin_panel_paste', {}],
  external_readonly: () => ['relogin_external_readonly', {}],
  panel_sync: () => ['relogin_panel_sync', {}],
  reexport: () => ['relogin_reexport', {}],
  verify_after_import: () => ['relogin_verify', {}],
  auto_retry: () => ['relogin_auto_retry', {}],
  // MiniMax 专属：客户端切号 → 从客户端导入的凭据不再代表原账号；改走本程序自己的设备授权
  minimax_root_cause: () => ['relogin_minimax_root_cause', {}],
  minimax_device_auth: () => ['relogin_minimax_device_auth', {}],
};
// 步骤条上每一步的短标签（“现在你要做什么”的标题）；没登记的步骤码用兜底标题
const RELOGIN_STEP_TITLES = {
  client_relogin: 'relogin_step_title_client_relogin',
  client_check: 'relogin_step_title_client_check',
  panel_reimport_local: 'relogin_step_title_panel_reimport_local',
  panel_browser_login: 'relogin_step_title_panel_browser_login',
  panel_paste: 'relogin_step_title_panel_paste',
  external_readonly: 'relogin_step_title_external_readonly',
  panel_sync: 'relogin_step_title_panel_sync',
  reexport: 'relogin_step_title_reexport',
  verify_after_import: 'relogin_step_title_verify_after_import',
  auto_retry: 'relogin_step_title_auto_retry',
  minimax_root_cause: 'relogin_step_title_minimax_root_cause',
  minimax_device_auth: 'relogin_step_title_minimax_device_auth',
};
const RELOGIN_KINDS = ['local', 'external', 'import'];
const RELOGIN_GENERIC_STEPS = ['client_relogin', 'panel_paste', 'verify_after_import'];

function reloginStepText(step, client) {
  const make = Object.prototype.hasOwnProperty.call(RELOGIN_STEPS, step) ? RELOGIN_STEPS[step] : null;
  if (!make) return aicText('relogin_step_unknown');
  const [code, params] = make({ client });
  return aicText(code, params);
}

function reloginStepTitle(step) {
  const code = Object.prototype.hasOwnProperty.call(RELOGIN_STEP_TITLES, step) ? RELOGIN_STEP_TITLES[step] : '';
  return (code && aicText(code)) || aicText('relogin_step_title_unknown');
}

// 「复制」按钮：复制的是后端给的那段原文（客户端名 / 凭据文件路径），不拼不脱敏——本来就不含任何令牌。
// Clipboard API 只在 https / localhost 下有，没有就退回临时 textarea + execCommand。
async function copyReloginText(el) {
  const text = String((el && el.dataset && el.dataset.copy) || '');
  if (!text) return;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      const box = document.createElement('textarea');
      box.value = text;
      document.body.appendChild(box);
      box.select();
      const ok = document.execCommand && document.execCommand('copy');
      box.remove();
      if (!ok) throw new Error('copy blocked');
    }
    toast(aicText('relogin_copied'));
  } catch (e) {
    toast(aicText('relogin_copy_failed'), 'err');
  }
}

// 能一键复制的入口（客户端名 / 凭据文件路径）：只有后端给了才画
function reloginCopyHtml(g) {
  const list = Array.isArray(g.copy) ? g.copy.filter(c => c && c.value) : [];
  if (!list.length) return '';
  const rows = list.map(c => `<div class="relogin-copy-row" data-role="relogin-copy">
      <span class="relogin-copy-label">${esc(aicText(c.code) || '')}</span>
      <code class="relogin-copy-value">${esc(String(c.value))}</code>
      <button class="btn sm" type="button" data-act="copy-relogin" data-copy="${esc(String(c.value))}">${Icon('copy', 13)}${aicText('relogin_copy_btn')}</button>
    </div>`).join('');
  return `<div class="relogin-copy">${rows}</div>`;
}

function reloginGuideHtml(cw) {
  const g = cw && cw.relogin_guide;
  if (!g) return '';
  const knownKind = RELOGIN_KINDS.includes(g.kind);
  const steps = knownKind && Array.isArray(g.steps) && g.steps.length ? g.steps : RELOGIN_GENERIC_STEPS;
  const client = g.client || '';
  const current = Number.isInteger(g.current) ? g.current : 0;
  // 步骤条：序号 + 短标签 + 一句「现在你要做什么」；当前步加 current 类高亮，并标「现在」
  // data-step 只放认得的步骤码：认不出的统一写 unknown，免得把后端的新码原样丢进页面
  const items = steps.map((step, idx) => `<li class="${idx === current ? 'relogin-step current' : 'relogin-step'}" data-step="${esc(Object.prototype.hasOwnProperty.call(RELOGIN_STEPS, step) ? step : 'unknown')}">
      <span class="relogin-step-no" title="${esc(aicText('relogin_step_no', { n: idx + 1 }))}">${idx + 1}</span>
      <div class="relogin-step-body">
        <b>${esc(reloginStepTitle(step))}${idx === current ? `<span class="chip relogin-now">${aicText('relogin_now')}</span>` : ''}</b>
        <p>${esc(reloginStepText(step, client))}</p>
      </div>
    </li>`).join('');
  // 上一次重新导入的验证也没过：先说清「你已经试过了、还是那一步」，不把当前步往前挪来假装有进度
  const retryHint = g.failed_import_at
    ? `<p class="hint" data-role="relogin-retry-hint">${esc(aicText('relogin_retry_hint', { at: fmtDT(g.failed_import_at) }))}</p>`
    : '';
  // 入口只有后端说给才画（external 来源只读：不给续期按钮，也不给重新导入按钮）；点开的是已有的凭据编辑器
  const entry = g.entry === 'reimport' && cw.account_id != null
    ? `<p class="hint" data-role="relogin-entry"><button class="btn primary" data-act="reimport-credential" data-id="${cw.account_id}">${Icon('refresh', 14)}${aicText('relogin_entry')}</button> <span class="muted">${aicText('relogin_identity_hint')}</span></p>`
    : '';
  // 设备授权入口：直接发起一次设备授权（最短的重授权路径）。授权那一步由用户本人在浏览器里完成，
  // 这里只把地址与设备码显示出来，不代填任何凭据
  const deviceEntry = g.entry === 'device_auth' && cw.account_id != null && cw.platform
    ? `<p class="hint" data-role="relogin-entry"><button class="btn primary" data-act="device-auth" data-id="${cw.account_id}" data-platform="${esc(cw.platform)}">${Icon('play', 14)}${aicText('relogin_entry_device_auth')}</button> <span class="muted">${aicText('relogin_device_auth_hint')}</span></p>`
    : '';
  const kindLabel = typeof AIC_LABELS !== 'undefined' && AIC_LABELS.sessionSourceText ? AIC_LABELS.sessionSourceText(g.kind) : '';
  return `<div class="relogin-guide" data-role="relogin-guide" data-kind="${esc(knownKind ? g.kind : 'unknown')}" data-state="${esc(g.state || '')}">
    <div class="section-h"><span>${aicText('relogin_title')}</span>${kindLabel ? `<span class="chip">${esc(kindLabel)}</span>` : ''}</div>
    ${retryHint}
    <ol class="relogin-bar" data-role="relogin-bar">${items}</ol>
    ${reloginCopyHtml(g)}${entry}${deviceEntry}</div>`;
}

// 外部会话账号的「迁移到本项目登录」引导（后端 migrate_guide）：external 凭据里只存了本机客户端
// auth 文件的位置，客户端一切号 / 一重新登录，这份快照就不再代表这个账号（2026-12-27 21:59 #38 事故）。
// 这里引导在这个账号上做一次本项目自己的登录：拿到 aiControl 自己的会话，由本项目独立续期。
// 只做引导——不代填凭据、不代输验证码，也不改账号数据；迁移成功与否只由用户本人那次登录的结果决定。
const MIGRATE_STEP_TEXT = {
  migrate_step_snapshot: ['migrate_step_title_snapshot', 'migrate_step_snapshot'],
  migrate_step_login: ['migrate_step_title_login', 'migrate_step_login'],
  migrate_step_done: ['migrate_step_title_done', 'migrate_step_done'],
};

function migrateGuideHtml(cw) {
  const g = cw && cw.migrate_guide;
  if (!g || cw.account_id == null) return '';
  // 认不出的步骤码一律走兜底句，不把后端的原始码丢进页面
  const steps = Array.isArray(g.steps) && g.steps.length ? g.steps : Object.keys(MIGRATE_STEP_TEXT);
  const items = steps.map((step, idx) => {
    const pair = MIGRATE_STEP_TEXT[step];
    const title = pair ? aicText(pair[0]) : aicText('migrate_title');
    const text = pair ? aicText(pair[1]) : aicText('migrate_step_unknown');
    return `<li class="relogin-step${idx === 0 ? ' current' : ''}" data-step="${esc(pair ? step : 'unknown')}">
      <span class="relogin-step-no" title="${esc(aicText('relogin_step_no', { n: idx + 1 }))}">${idx + 1}</span>
      <div class="relogin-step-body">
        <b>${esc(title)}${idx === 0 ? `<span class="chip relogin-now">${aicText('relogin_now')}</span>` : ''}</b>
        <p>${esc(text)}</p>
      </div>
    </li>`;
  }).join('');
  // 入口只有平台真有本项目自己的登录方式才给按钮；没有就如实说明，不假装能一键迁移
  const entry = g.available
    ? `<p class="hint" data-role="migrate-entry"><button class="btn primary" type="button" data-act="migrate-login" data-id="${esc(String(cw.account_id))}" data-platform="${esc(cw.platform || '')}">${Icon('play', 14)}${aicText('migrate_entry')}</button> <span class="muted">${esc(aicText('migrate_hint'))}</span></p>`
    : `<p class="hint" data-role="migrate-unavailable"><span class="chip">${esc(aicText('migrate_no_login'))}</span></p>`;
  return `<div class="relogin-guide" data-role="migrate-guide" data-kind="external" data-available="${g.available ? '1' : '0'}" data-auth-file="${g.auth_file ? '1' : '0'}">
    <div class="section-h"><span>${aicText('migrate_title')}</span><span class="chip">${esc(AIC_LABELS.sessionSourceText('external'))}</span></div>
    <ol class="relogin-bar" data-role="migrate-bar">${items}</ol>
    ${entry}</div>`;
}

// 导入后的探针结果就地展示（成功 / 失败 + 时间 + 平台原文）。结论来自 reimport_verify——
// 那就是导入后那次只读探针的返回值，这里只画不判，失败绝不画成成功。
let _reimportResult = null;      // {accountId, verify}

function rememberReimportResult(accountId, verify) {
  if (!verify || accountId == null) return;
  _reimportResult = { accountId: +accountId, verify };
}

function reimportResultHtml(cw) {
  const hit = _reimportResult;
  if (!hit || !cw || cw.account_id == null || +cw.account_id !== hit.accountId) return '';
  const v = hit.verify || {};
  const at = fmtDT(v.verified_at);
  if (v.ok) {
    return `<div class="relogin-result ok" data-role="relogin-result" data-ok="1">
      <p>${tag('ok', aicText('relogin_imported_verified'))}</p>
      <p class="hint">${esc(aicText('relogin_verify_ok', { at }))}</p></div>`;
  }
  const lines = [
    [aicText('relogin_verify_kind'), v.failure_kind || v.result || ''],
    [aicText('relogin_verify_platform'), v.platform_error || ''],
    [aicText('relogin_verify_code'), v.platform_error_code || ''],
    [aicText('relogin_verify_http'), v.http_status == null ? '' : String(v.http_status)],
  ].filter(([, val]) => String(val || '') !== '');
  const detail = lines.map(([k, val]) => `<dt>${esc(k)}</dt><dd>${esc(String(val))}</dd>`).join('');
  // 失败原因默认收起（details 不带 open）：想追因的展开看平台原文，不想看的先看结论
  return `<div class="relogin-result err" data-role="relogin-result" data-ok="0">
    <p>${tag('failed', aicText('relogin_import_unverified_short'))}</p>
    <p class="hint">${esc(aicText('relogin_verify_fail', { at }))}</p>
    <details data-role="relogin-failure-detail"><summary>${esc(aicText('relogin_verify_detail'))}</summary>
      <dl>${detail}</dl></details></div>`;
}

// 重新导入时导入接口会顺带做恢复验证（响应里的 reimport_verify）：结论要说出来——验证没过不能只报「已更新」
function reimportOutcome(r, fallback) {
  const v = r && r.reimport_verify;
  if (!v) return { msg: fallback, type: 'ok' };
  if (v.ok) return { msg: aicText('relogin_imported_verified') || fallback, type: 'ok' };
  const reason = v.platform_error || v.message || v.result || '';
  return { msg: aicText('relogin_import_unverified', { reason }) || fallback, type: 'err' };
}

// F06 补：活动档期月历（账号详情弹窗）——服务端 campaigns() 已把起止日期换算成 UTC+8 的 YYYY-MM-DD，
// 这里只做纯日期网格（周一起始），不再做时区换算；today 也由服务端给（与 active / 起止日期同一口径）。
const CAMP_WEEKDAYS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
const CAMP_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

function campaignMarkClass(c) {
  if (!c || !c.active) return 'cal-mark-off';
  if (c.status === 'CLAIMABLE') return 'cal-mark-claim';
  if (c.status === 'CLAIMED') return 'cal-mark-done';
  return 'cal-mark-open';
}

function campaignCalendar(data, monthOverride) {
  const rows = (data && Array.isArray(data.campaigns))
    ? data.campaigns.filter(c => c && typeof c === 'object') : [];
  const today = (data && CAMP_DATE_RE.test(String(data.today || ''))) ? String(data.today) : '';
  let month = /^\d{4}-\d{2}$/.test(String(monthOverride || '')) ? String(monthOverride) : '';
  if (!month && today) month = today.slice(0, 7);
  if (!month) {
    const first = rows.find(c => CAMP_DATE_RE.test(String(c.start_at || '')) || CAMP_DATE_RE.test(String(c.end_at || '')));
    if (!first) return '';
    month = String(first.start_at || first.end_at).slice(0, 7);
  }
  const y = Number(month.slice(0, 4)), m = Number(month.slice(5, 7));
  if (!(y > 0) || !(m >= 1 && m <= 12)) return '';
  const mm = String(m).padStart(2, '0');
  const total = new Date(Date.UTC(y, m, 0)).getUTCDate();                // m 是 1–12，UTC 的 m 月天数就是当月天数
  const lead = (new Date(Date.UTC(y, m - 1, 1)).getUTCDay() + 6) % 7;     // 周一为一周第一天
  const firstDay = `${y}-${mm}-01`, lastDay = `${y}-${mm}-${String(total).padStart(2, '0')}`;
  const rangeOf = c => ({
    s: CAMP_DATE_RE.test(String(c.start_at || '')) ? String(c.start_at) : '',
    e: CAMP_DATE_RE.test(String(c.end_at || '')) ? String(c.end_at) : '',
  });
  const covers = (c, day) => {
    const { s, e } = rangeOf(c);
    if (!s && !e) return false;                                         // 起止都缺：不知道覆盖哪几天，不涂色
    return (!s || s <= day) && (!e || day <= e);
  };
  const inMonth = c => {
    const { s, e } = rangeOf(c);
    return (s || firstDay) <= lastDay && (e || lastDay) >= firstDay;
  };
  const cell = (cls, date, title, inner) => `<td class="${cls}"${date ? ` data-date="${date}"` : ''}${title ? ` title="${esc(title)}"` : ''}>${inner}</td>`;
  const cells = [];
  for (let i = 0; i < lead; i++) cells.push(cell('cal-cell cal-blank', '', '', ''));
  for (let d = 1; d <= total; d++) {
    const day = `${month}-${String(d).padStart(2, '0')}`;
    const hit = rows.filter(c => covers(c, day));
    const cls = ['cal-cell'];
    if (day === today) cls.push('cal-today');
    if (hit.length) cls.push('cal-has-camp');
    if (hit.some(c => c.active)) cls.push('cal-active');
    if (hit.some(c => c.active && c.status === 'CLAIMABLE')) cls.push('cal-claimable');
    const marks = hit.map(c => `<i class="cal-mark ${campaignMarkClass(c)}"></i>`).join('');
    const tip = hit.length
      ? `${day}：` + hit.map(c => `${c.key || ''} ${c.start_at || '—'} ~ ${c.end_at || '—'}`
          + `${c.amount ? ' · +' + c.amount : ''} · ${c.active ? (c.status || '—') : '不在档期'}`).join('；')
      : day;
    cells.push(cell(cls.join(' '), day, tip, `<span class="cal-num">${d}</span><span class="cal-marks">${marks}</span>`));
  }
  while (cells.length % 7) cells.push(cell('cal-cell cal-blank', '', '', ''));
  const weeks = [];
  for (let i = 0; i < cells.length; i += 7) weeks.push(`<tr>${cells.slice(i, i + 7).join('')}</tr>`);
  const legend = rows.filter(inMonth);
  const legendHtml = legend.length
    ? `<div class="cal-legend">${legend.map(c => `<span class="cal-legend-item"><i class="cal-mark ${campaignMarkClass(c)}"></i><b data-i18n-skip>${esc(c.key || '')}</b><span class="muted">${esc(c.start_at || '—')} ~ ${esc(c.end_at || '—')}${c.amount ? ' · ' + esc(c.amount) : ''}</span></span>`).join('')}</div>`
    : '<p class="hint">本月没有档期活动</p>';
  return `<div class="cal-wrap" data-role="campaign-calendar" data-month="${esc(month)}">
    <div class="cal-title"><b>${esc(month)}</b><span class="muted">档期月历</span>${today ? `<span class="muted">今日</span><span class="muted" data-i18n-skip>${esc(today)}</span>` : ''}</div>
    <table class="cal-grid"><thead><tr>${CAMP_WEEKDAYS.map(w => `<th>${esc(w)}</th>`).join('')}</tr></thead>
    <tbody>${weeks.join('')}</tbody></table>
    ${legendHtml}
  </div>`;
}

function campaignScheduleHtml(campaigns) {
  if (!campaigns || !campaigns.ok) return '';
  const rows = campaigns.campaigns || [];
  return `
    <div class="section-h"><span>活动档期</span><span class="card-hint">${esc(campaigns.note || '')}</span></div>
    ${rows.length ? campaignCalendar(campaigns) : ''}
    ${rows.length ? `<div class="table-wrap"><table>
      <thead><tr><th>活动</th><th>类型</th><th>开始</th><th>结束</th><th>状态</th><th>奖励</th></tr></thead>
      <tbody>${rows.map(c => `<tr>
        <td><span data-i18n-skip>${esc(c.key)}</span></td>
        <td>${esc(c.action)}</td>
        <td class="num muted">${esc(c.start_at || '—')}</td>
        <td class="num muted">${esc(c.end_at || '—')}</td>
        <td>${c.active ? tag(c.status === 'CLAIMABLE' ? 'ok' : 'gray', c.status || '—') : tag('gray', '不在档期')}</td>
        <td class="num">${c.amount ? c.amount : '—'}</td>
      </tr>`).join('')}</tbody></table></div>` : `<p class="hint">现在没有活动档期</p>`}`;
}

async function openAccountDetail(id) {
  // 点开先给加载态：要串 8 个接口，慢的时候别让用户以为点了没反应；失败给错误态 + 带原因 toast
  openModal('账号详情', `<div class="empty"><span class="spinner"></span><div>正在读取账号详情…</div></div>`, true);
  // 平台实时积分要打平台接口、可能很慢：单独发起，不挡首屏——弹窗先用本地数据画出来（含最近签到结果），
  // 实时积分回来后再补摘要和「平台真实积分」那一段
  const realPointsPromise = API.accountPoints(id, 30).catch(() => null);
  let accts, recs, actions, catalog, proxies, campaigns, invites, community, credWatch, hist;
  // 签到历史单独容错：它挂了不该让整个账号详情打不开（其余接口仍是硬依赖）
  const historyPromise = (API.checkinHistory ? API.checkinHistory(id, 30).catch(() => null) : Promise.resolve(null));
  try {
    [accts, recs, actions, catalog, proxies, campaigns, invites, community, credWatch, hist] = await Promise.all([API.accounts(), API.checkins(id), API.accountActions(id), getActions(true), API.proxies().catch(() => []), API.accountCampaigns(id).catch(() => null), API.accountInvites(id).catch(() => null), API.accountCommunity(id).catch(() => null), (API.credentialExpiry ? API.credentialExpiry(id).catch(() => null) : Promise.resolve(null)), historyPromise]);
  } catch (err) {
    realPointsPromise.catch(() => {});
    const why = (err && err.message) || '未知错误';
    openModal('账号详情', emptyBlock('账号详情加载失败：' + why, 'alert')
      + `<div class="cr-empty-actions"><button class="btn sm" type="button" data-act="detail" data-id="${id}">重试</button></div>`, true);
    toast('打开账号详情失败：' + why, 'err');
    return;
  }
  const a = accts.find(x => x.id === id);
  if (!a) { realPointsPromise.catch(() => {}); closeModal(); return toast('账号不存在', 'err'); }
  const rows = recs.map(r => {
    const detail = r.detail_json || {};
    // 经客户端通道的日子标出通道，并给一个看留证截图的入口
    const via = (detail.channel ? `<span class="chip" title="这次动作经的通道">${esc(CHANNEL_NAME[detail.channel] || detail.channel)}</span>` : '') + signinSourceChip(detail);
    const shot = detail.screenshot ? `<button class="btn sm ghost" data-act="shot" data-arg="${esc(detail.screenshot)}">${Icon('file', 12)}截图</button>` : '';
    const state = checkinStateOf(r.result);
    const gainedText = checkinPointsText(r.gained_points, true, state);
    return `<tr>
      <td class="num muted">${r.checkin_date}</td>
      <td>${checkinStateTag(state)}${r.attempts > 1 ? `<span class="muted" title="当天第 ${r.attempts} 次运行"> ×${r.attempts}</span>` : ''}${via}</td>
      <td class="${gainedText.startsWith('+') ? 'pos' : 'muted'}">${esc(gainedText)}</td>
      <td class="num muted">${r.points_before}<span class="arrow">${Icon('arrow', 12)}</span><b class="after">${r.points_after}</b></td>
      <td class="num muted">${r.streak_days} 天${shot ? `<span class="sep">·</span>${shot}` : ''}</td>
    </tr>`;
  }).join('');
  const last = (a.fail_list || [])[0];
  const validity = a.validity ? `<p class="hint">积分时效：${esc(a.validity.note || a.validity.kind)}。平台没报过期日时，过期提醒按这条规则估算。</p>` : '';
  // F06：活动档期（目前 Qoder 有）——月历 + 起止日期、状态、奖励；备注写清刷新时间 / 限领规则
  const campaignBox = campaignScheduleHtml(campaigns);
  // F06 补：Qoder 国际版多账号轮换——今天轮到谁、本账号下次轮到哪天
  const rotation = campaigns && campaigns.rotation && campaigns.rotation.applicable ? campaigns.rotation : null;
  const rotationBox = rotation ? `<p class="hint">国际版轮换：${rotation.is_today ? '今天轮到本账号' : `今天轮到「${esc(rotation.today_alias || '—')}」`}；本账号下次轮到 ${esc(rotation.next_turn_date || '—')}（每台设备每天限领一个账号，按账号顺序轮换）${rotation.message ? '；' + esc(rotation.message) : ''}</p>` : '';
  // F19：邀请码只读展示（目前 Loomy 有）——只展示，不给邀请 / 绑定入口
  const inviteBox = invites && invites.ok ? `
    <div class="section-h"><span>邀请码</span><span class="card-hint">${esc(invites.note || '')}</span></div>
    ${(invites.invites || []).length ? `<div class="table-wrap"><table>
      <thead><tr><th>邀请码</th><th>已用</th><th>上限</th><th>状态</th></tr></thead>
      <tbody>${invites.invites.map(v => `<tr>
        <td><code>${esc(v.code)}</code></td>
        <td class="num muted">${Number(v.used) || 0}</td>
        <td class="num muted">${v.limit ? Number(v.limit) : '—'}</td>
        <td>${esc(v.status || '—')}</td>
      </tr>`).join('')}</tbody></table></div>` : `<p class="hint">还没有邀请码</p>`}` : '';
  // F119：小浣熊社区 21 天打卡（xiaohuanxiong）——今日状态 / 累计天数 / 剩余抽奖 / 抽奖记录
  const communityBox = community && community.ok ? (() => {
    const draws = community.draws || [];
    const today = community.today || '';
    const drawRows = draws.map(d => {
      const isToday = today && fmtDate(d.at, '') === today;
      return `<tr>
        <td>${esc(d.prize || '—')}</td>
        <td class="num muted">${esc(fmtDT(d.at))}${isToday ? ' <span class="chip accent">今日</span>' : ''}</td>
      </tr>`;
    }).join('');
    return `
    <div class="section-h"><span>小浣熊社区打卡</span><span class="card-hint">社区 21 天打卡挑战 · 每日打卡需在桌面端用当日案例完成首轮生成</span></div>
    <div class="summary-grid">
      <div><span>今日社区打卡</span><b>${community.today_checked_in ? tag('ok', '已打卡') : tag('orange', '待打卡')}</b></div>
      <div><span>累计打卡</span><b>${Number(community.total_checkin_days) || 0} 天</b></div>
      <div><span>剩余抽奖</span><b>${community.draw_count == null ? '—' : Number(community.draw_count) + ' 次'}</b></div>
      <div><span>坚果余额</span><b>${community.nut_balance == null ? '—' : esc(community.nut_balance)}</b></div>
    </div>
    ${draws.length ? `<div class="table-wrap"><table>
      <thead><tr><th>抽奖奖品</th><th>抽奖时间</th></tr></thead>
      <tbody>${drawRows}</tbody></table></div>` : `<p class="hint">还没有抽奖记录</p>`}`;
  })() : (community && community.supported && !community.ok
    ? `<div class="section-h"><span>小浣熊社区打卡</span></div><p class="hint">社区打卡状态读取失败：${esc(community.error || community.message || '')}</p>`
    : '');
  // 凭据续期归属（credential watch 只读）：client_managed / renew_owner=client 必须显示人话，不是只留 code
  const cw = credWatch && (credWatch.items || [])[0];
  // 剩余时间带上令牌名（访问令牌 / 续期令牌），状态与剩余才不会各说一件事
  const cwHours = cw ? credHoursText(cw) : '—';
  // 单写多读：同一账号还有另一个写者（本库另一行 / 外部目录 / 共享的客户端快照）时后端把本处降级为只读，
  // 这里明写「该账号有 N 个消费方，本处只读」和原因，别让用户以为续期按钮坏了
  const credReadOnly = cw && cw.read_only ? `
    <p class="hint" data-role="cred-read-only"><span class="chip">${cw.consumer_count > 1 ? `该账号有 ${Number(cw.consumer_count)} 个消费方，本处只读` : '本处只读'}</span>${cw.read_only_reason ? ' ' + esc(cw.read_only_reason) : ''}</p>` : '';
  // 告警没发出去这件事本身要可见：这个账号最近一条登录失效告警若是 skipped / failed（没配渠道 / 渠道挂了），
  // 就在这里写明——不能只在接口里躺着
  const credAlert = cw && cw.alert_delivery && (cw.alert_delivery.status === 'skipped' || cw.alert_delivery.status === 'failed') ? `
    <p class="hint" data-role="cred-alert-undelivered"><span class="chip">最近一条登录失效告警没有发出去</span>${cw.alert_delivery.error ? ' ' + esc(cw.alert_delivery.error) : ''}</p>` : '';
  // 活性：最后成功鉴权（多久以前）+ 活性状态 + 消费方数量。判定在后端做，界面只负责显示
  const livenessLabel = cw ? ((window.I18N && I18N.codeText) ? I18N.codeText(cw.liveness_state) : '未知状态') : '';
  const livenessTone = cw && cw.terminal ? 'failed' : (cw && cw.liveness_state === 'stale' ? 'orange' : 'ok');
  // 最后成功鉴权（含天数与起算点）：与账号表同一份口径，见 credLastAuthHtml
  const lastAuthHtml = cw ? credLastAuthHtml(cw) : '—';
  const consumerText = cw ? String(Number(cw.consumer_count || 1)) : '—';
  // 诊断到动作：已吊销 / 疑似被吊销时按来源给出具体步骤（哪台客户端重登、回面板点哪个按钮）与重新导入入口；
  // 有引导就不再显示下面那句笼统提示（它让人去点并不存在的「测试连接」）。后端没给引导的老接口照旧显示
  const credGuide = reloginGuideHtml(cw);
  // 外部会话账号先摆「迁移到本项目登录」：它回答的是「这个账号现在还能用，但随时会被客户端切号带走」，
  // 与下面「恢复步骤」（已经坏了怎么修）不是一件事，两段可以同时出现
  const credMigrate = migrateGuideHtml(cw);
  const credAction = credGuide || (cw && cw.manual_action && cw.manual_action.label ? `
    <p class="hint" data-role="cred-manual-action"><span class="chip">${cw.manual_action.action === 'relogin' ? '需要重新登录' : '需要人工确认'}</span> ${esc(cw.manual_action.label)}</p>` : '');
  const credBox = cw ? `
    <div class="section-h"><span>凭据续期</span><span class="card-hint">${esc(cw.category_label || AIC_LABELS.credentialStateText(cw.state))}</span></div>
    <div class="summary-grid">
      <div><span>凭据来源</span><b>${esc(cw.session_source_label || AIC_LABELS.sessionSourceText(cw.session_source))}</b></div>
      <div><span>续期归属</span><b>${esc(AIC_LABELS.renewOwnerText(cw.renew_owner))}</b></div>
      <div><span>续期方式</span><b>${esc(AIC_LABELS.renewCapabilityText(cw.renew_capability))}</b></div>
      <div><span>状态</span><b>${credStateCell(cw)}</b></div>
      <div><span>剩余</span><b>${esc(cwHours)}</b></div>
      <div><span>最后成功鉴权</span><b>${lastAuthHtml}</b></div>
      <div><span>活性</span><b>${livenessLabel ? tag(livenessTone, livenessLabel) : '—'}</b></div>
      <div><span>消费方</span><b>${esc(consumerText)}</b></div>
    </div>
    ${credReadOnly}
    ${credAlert}
    ${credMigrate}
    ${credAction}
    ${reimportResultHtml(cw)}
    ${cw.reason ? `<p class="hint">${esc(cw.reason)}</p>` : ''}` : '';
  const info = a.channel_info || {};
  const channelBox = (info.options || []).length > 1 ? `
    <div class="local-import"><label class="field" style="margin:0;min-width:220px">签到通道${channelSelect(a.channel, info.options)}</label>
      <span class="hint" data-role="channel-hint">${esc((info.options.find(o => o.key === (a.channel || '')) || {}).hint || '')}</span>
      <button class="btn sm" data-act="save-channel" data-id="${a.id}">${Icon('check', 13)}保存通道</button></div>` : '';
  const proxyBox = `<div class="local-import"><label class="field" style="margin:0;min-width:260px">出站代理
      ${proxySelect('acct-proxy', a.proxy_id, proxies)}</label>
      <span class="hint">HTTP 接口、网关上游与官方抽奖代理走此出口；未绑定、停用或到期时自动直连。</span>
      <button class="btn sm" data-act="save-account-proxy" data-id="${a.id}">${Icon('check', 13)}保存代理</button></div>`;
  // 浏览器兜底（P10）：有请求模板的自定义平台才有这个通道
  const browserOpt = (info.options || []).find(o => o.key === 'browser');
  const browserBox = canUseHost() && browserOpt && browserOpt.available ? `
    <div class="local-import">
      <span class="hint">${a.needs_browser
        ? '今天这次像是站点只认浏览器会话 / 弹了质询页：在打开的窗口里登录一次，再重跑签到。'
        : '站点只认浏览器会话或弹质询页时，用系统 Edge / Chrome 带着浏览器登录态去签。'}</span>
      <button class="btn sm" data-act="browser-login" data-id="${a.id}">${Icon('link', 13)}浏览器登录</button>
      <button class="btn sm ghost" data-act="browser-close" data-id="${a.id}">关闭窗口</button></div>`
    : (browserOpt ? `<p class="hint">${esc(browserOpt.reason || '浏览器通道不可用')}</p>` : '');
  openModal(`${a.alias}${a.username ? '（@' + a.username + '）' : ''} · 签到明细`, `
    <div class="summary" data-role="acct-detail" data-id="${a.id}">
      ${avatar(a.alias, a.platform)}
      <div class="summary-grid">
        <div><span data-role="rp-label">当前积分</span><b data-role="rp-value">${fmtNum(a.points_after, '0')}</b></div>
        <div><span>${streakLabel(a.streak_source, '连续签到')}</span><b>${fmtInt(a.streak_days)} 天</b></div>
        <div><span>累计签到</span><b>${fmtInt(a.total_days)} 天</b></div>
        <div><span>成功 / 失败</span><b>${(a.success_list || []).length} / ${(a.fail_list || []).length}</b></div>
      </div>
    </div>
    ${checkinResultSection(recs)}
    ${checkinHistorySection(hist)}
    ${credBox}
    ${channelBox}
    ${proxyBox}
    ${browserBox}
    ${last ? `<p class="hint">最近一次没签成（${esc(last.date)}，${esc(TAG_TEXT[last.result] || last.result)}）：${esc((last.reason || []).join('；'))}</p>` : ''}
    ${validity}
    ${campaignBox}
    ${rotationBox}
    ${inviteBox}
    ${communityBox}
    <div data-role="rp-box"></div>
    <div class="section-h"><span>余额趋势</span>
      <span class="trend-days">
        ${[7, 14, 30].map(d => `<button class="chip chip-btn${d === 14 ? ' active' : ''}" type="button"
          data-act="trend-days" data-id="${a.id}" data-days="${d}">${d} 天</button>`).join('')}
      </span></div>
    <div class="chart" data-chart="balance"></div>
    <p class="hint" data-note="balance">正在读取余额记录…</p>
    ${growthSection(a, actions, catalog)}
    <div class="section-h"><span>签到记录</span></div>
    <div class="table-wrap"><table>
      <thead><tr><th>日期</th><th>结果</th><th>获得</th><th>积分变化</th><th>连续</th></tr></thead>
      <tbody>${rows || emptyRow(5, '暂无签到记录')}</tbody>
    </table></div>`, true);
  drawBalanceTrend(a.id, 14);
  realPointsPromise.then(realPoints => {
    const box = document.querySelector('#modal-root [data-role="acct-detail"]');
    if (!box || Number(box.dataset.id) !== id) return;      // 弹窗关了或换了账号：别写串
    const label = box.querySelector('[data-role="rp-label"]');
    const value = box.querySelector('[data-role="rp-value"]');
    if (label) label.textContent = '当前积分' + (realPoints && realPoints.ok ? '（平台实时）' : '');
    if (value && realPoints && realPoints.ok) value.textContent = rpFmt(realPoints.balance.points_exact ?? realPoints.balance.points);
    const slot = document.querySelector('#modal-root [data-role="rp-box"]');
    if (slot) {
      slot.innerHTML = realPoints && realPoints.supported
        ? `<div class="section-h"><span>平台真实积分</span><span class="card-hint">${realPoints.ok ? '实时读取 · ' + esc(realPoints.fetched_at || '') : ''}</span></div>${realPointsBody(a, realPoints, { compact: true })}`
        : '';
    }
  }).catch(() => {});
}

// 留证截图：接口回的是 data URL（图片标签带不上访问令牌），所以取回来再塞进 img
async function openScreenshot(path) {
  try {
    const r = await API.screenshot(path);
    openModal('通道留证截图', `<img alt="签到时的界面截图" style="max-width:100%;border-radius:8px" src="${r.image_url}">
      <p class="hint">${esc(path)} · 截图保留 7 天</p>`);
  } catch (err) { toast(err.message, 'err'); }
}

// 浏览器兜底（P10）：打开可见窗口让用户登录，后端等探到登录态后自动关窗口
async function browserLogin(btn, id) {
  if (!confirm('会打开一个浏览器窗口停在这个站点。在窗口里登录完成后，后端探测到登录态会自动关闭它。\n\n登录窗口会保持到探测到登录成功或超时。')) return;
  try {
    const r = await withLoading(btn, () => API.browserLogin({ account_id: id, wait_seconds: 90 }));
    if (r.logged_in) {
      toast(r.message);
      closeModal();
      await render(current);
    } else {
      openModal('浏览器登录', `<p class="hint">${esc(r.message)}</p>
        <p class="hint">窗口保持打开，登录好之后点下面的「再次检查」；不想再用了就点「关闭窗口」。</p>
        <div class="form-foot"><button class="btn ghost" data-act="browser-close" data-id="${id}">关闭窗口</button>
          <button class="btn primary" data-act="browser-login-again" data-id="${id}">再次检查</button></div>`);
    }
  } catch (err) { toast(err.message, 'err'); }
}

async function browserLoginAgain(btn, id) {
  try {
    const r = await withLoading(btn, () => API.browserLogin({ account_id: id, wait_seconds: 30 }));
    if (r.logged_in) { toast(r.message); closeModal(); await render(current); }
    else openModal('浏览器登录', `<p class="hint">${esc(r.message)}</p>
      <div class="form-foot"><button class="btn primary" data-act="browser-login-again" data-id="${id}">再试一次</button></div>`);
  } catch (err) { toast(err.message, 'err'); }
}

async function browserClose(btn, id) {
  try {
    const r = await withLoading(btn, () => API.browserClose(id));
    toast(r.message);
    closeModal();
  } catch (err) { toast(err.message, 'err'); }
}

// 账号详情里的余额趋势：切 7 / 14 / 30 天只重画这张图
async function drawBalanceTrend(id, days) {
  const root = document.querySelector('#modal-root [data-chart="balance"]');
  const note = document.querySelector('#modal-root [data-note="balance"]');
  if (!root) return;
  let t;
  try { t = await API.creditTrend(id, days); } catch (err) { if (note) note.textContent = '余额趋势读取失败：' + err.message; return; }
  if (note) {
    const full = t.coverage.observed === t.coverage.days;
    note.textContent = t.empty
      ? '这个账号还没有余额快照：跑一次「刷新余额」或签到后就会记录每天的真实余额。'
      : `${t.coverage.observed}/${t.coverage.days} 天取到过平台余额${full ? '' : '，其余沿用上一次'}；`
        + (t.change === null ? '暂时算不出变化。' : `这段时间${t.change >= 0 ? '多了 ' + t.change : '少了 ' + Math.abs(t.change)} 分。`);
  }
  if (t.empty) { root.innerHTML = ''; return; }
  renderChart(root, t.points.map(p => ({ label: p.date.slice(5), value: p.balance, observed: p.observed })), {
    tip: p => `<b>${p.value}</b> 积分 · ${esc(p.label)}${p.observed ? '' : '（沿用上次快照）'}`,
  });
}

// 成长中心：每个子项一行，写明它在设置里是自动还是只查。只查不做的子项只有「查询」，没有「执行」——
// 后端对这类执行请求同样会拒绝，这里的按钮只是不让人白点一次
function growthSection(a, actions, catalog) {
  const growth = catalog.growth;
  // 已实装的平台上没有成长中心的（Trae、Qoder、百度搭子）不显示；演示账号走 Mock，可以试
  if (!growth || (a.real && !catalog.actions.find(x => x.key === 'growth').platforms.includes(a.platform))) return '';
  const others = actions.filter(r => r.action !== 'growth').slice(0, 8);
  const rows = growth.items.map(item => {
    const record = actions.find(r => r.action === 'growth' && r.target === item.key);
    const notes = (record?.detail_json?.notes || []).join('；') || record?.detail_json?.message || '';
    const day = record && record.checkin_date !== localToday() ? ` <span class="muted num">${record.checkin_date}</span>` : '';
    const buttons = item.mode === 'off' ? '<span class="muted">已关闭</span>'
      : `<button class="btn sm" data-act="growth-run" data-id="${a.id}" data-item="${item.key}" data-mode="inspect">${Icon('search', 13)}查询</button>` +
        (item.mode === 'auto' ? `<button class="btn sm primary" data-act="growth-run" data-id="${a.id}" data-item="${item.key}" data-mode="auto">${Icon('play', 13)}执行</button>` : '');
    return `<tr>
      <td class="wrap name"><b>${esc(item.name)}</b>${item.irreversible ? tag('orange', '不可逆') : ''}<small>${esc(item.hint)}</small></td>
      <td>${tag(item.mode === 'auto' ? 'ok' : 'none', MODE_NAME[item.mode])}</td>
      <td>${record ? resultTag(record) + day : '<span class="muted">—</span>'}</td>
      <td class="wrap">${esc(notes)}</td>
      <td style="text-align:right;white-space:nowrap">${buttons}</td>
    </tr>`;
  }).join('');
  const otherRows = others.map(r => `<tr>
      <td>${esc(ACTION_NAME[r.action] || r.action)}${r.target ? `<span class="muted"> ${esc((r.detail_json || {}).name || r.target)}</span>` : ''}</td>
      <td class="num muted">${r.checkin_date}</td><td>${resultTag(r)}</td>
      <td class="${r.gained_points > 0 ? 'pos' : r.gained_points < 0 ? 'neg' : 'muted'}">${r.gained_points > 0 ? '+' + r.gained_points : r.gained_points < 0 ? r.gained_points : '—'}</td>
      <td class="wrap">${esc((r.detail_json || {}).message || '')}</td></tr>`).join('');
  return `<div class="section-h"><span>成长中心</span>
      <span class="card-hint">每个账号每天最多 ${growth.daily_write_cap} 个写请求 · 开关在「通知与平台」里改</span></div>
    <div class="table-wrap"><table>
      <thead><tr><th>子项</th><th>设置</th><th>最近结果</th><th>明细</th><th></th></tr></thead>
      <tbody>${rows}</tbody></table></div>
    ${otherRows ? `<div class="section-h" style="margin-top:18px"><span>其他动作记录</span></div>
      <div class="table-wrap"><table><thead><tr><th>动作</th><th>日期</th><th>结果</th><th>积分</th><th>说明</th></tr></thead>
      <tbody>${otherRows}</tbody></table></div>` : ''}`;
}

const localToday = () => {
  const d = new Date();
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
};

async function runGrowth(btn) {
  const execute = btn.dataset.mode === 'auto';
  const item = _catalog.growth.items.find(i => i.key === btn.dataset.item);
  const id = +btn.dataset.id;
  const body = { action: 'growth', items: [btn.dataset.item], mode: execute ? 'auto' : 'inspect' };
  if (!execute) return runGrowthDirect(btn, id, item, body);
  return previewAndRun(btn, {
    title: '执行前预览',
    resultTitle: '执行结果',
    preview: () => API.runAction(id, { ...body, dry_run: true }),
    execute: () => API.runAction(id, body),
  });
}

async function runGrowthDirect(btn, id, item, body) {
  try {
    const r = await withLoading(btn, () => API.runAction(id, body));
    const u = r.data[0];
    // 结果说明多半已带着子项名，别重复一遍
    const text = u.message.startsWith(item.name) ? u.message : `${item.name}：${u.message}`;
    toast(`${text}${u.gained_points > 0 ? `（+${u.gained_points}）` : ''}`, r.ok ? 'ok' : 'err');
    await render(current);
    openAccountDetail(id);
  } catch (err) { toast(err.message, 'err'); }
}

// ---------------------------------------------------------------- 添加账号 / 更新凭据
function platformOptions() {
  const real = _platforms.filter(p => p.real), others = _platforms.filter(p => !p.real);
  const opt = p => `<option value="${esc(p.key)}">${esc(p.name)}${p.real ? '' : '（' + esc(p.tier_label || '演示') + '）'}</option>`;
  return `<optgroup label="已实装 · 可真实签到">${real.map(opt).join('')}</optgroup>
    <optgroup label="其他平台（演示 / 未实装）">${others.map(opt).join('')}</optgroup>`;
}

function platformSummary(p) {
  const editions = Object.entries(p.editions || {});
  const name = keys => keys.map(k => EDITION_NAME[k] || k).join('、');
  const notes = [];
  // 自定义平台没有"国内版 / 国际版"一说，目录里给它补的默认 editions 不写进提示
  if (p.custom) notes.push('自定义平台：按面板里配置的请求模板发请求，改了模板下次签到就生效');
  else if (p.real) {
    const withCheckin = editions.filter(([, v]) => v.checkin).map(([k]) => k);
    const without = editions.filter(([, v]) => !v.checkin).map(([k]) => k);
    if (withCheckin.length) notes.push(`${name(withCheckin)}有每日签到，可以自动领取`);
    if (without.length) notes.push(`${name(without)}没有签到活动，只能查余额`);
  } else if (p.tier === 'none') {
    notes.push('这个平台没有签到机制，添加后不会产生签到记录');
  } else {
    notes.push('这个平台还没有实装真实签到，签到时会如实显示"未实装"');
  }
  return [p.note, ...notes].filter(Boolean).join('；');
}

// 凭据字段由后端的平台目录给出：secret 渲染成密码框，wide 渲染成多行
function credentialFields(p) {
  const fields = (p && p.fields) || [];
  if (!fields.length) {
    return `<label class="field span-2">凭据（JSON，可选；已实装的平台之外只用于演示）<textarea id="cred-raw" rows="5" autocomplete="off"
      placeholder='{"mock": true, "points": 100, "signin_points": 10}'></textarea></label>`;
  }
  const one = f => {
    const id = 'cred-' + f.key, req = f.required ? ' required' : '';
    if (f.type === 'select') {
      return `<label class="field">${esc(f.label)}<select id="${id}"${req}>${f.options.map(o =>
        `<option value="${esc(o)}">${esc(EDITION_NAME[o] || o)}</option>`).join('')}</select></label>`;
    }
    if (f.wide) return `<label class="field span-2">${esc(f.label)}<textarea id="${id}" rows="3" autocomplete="off"${req}></textarea></label>`;
    return `<label class="field">${esc(f.label)}<input id="${id}" type="${f.secret ? 'password' : 'text'}" autocomplete="new-password"${req}></label>`;
  };
  return fields.map(one).join('');
}

function readCredential(p) {
  const fields = (p && p.fields) || [];
  if (!fields.length) {
    const raw = (document.getElementById('cred-raw')?.value || '').trim();
    if (raw) {
      let parsed;
      try { parsed = JSON.parse(raw); } catch { parsed = null; }
      if (!parsed || typeof parsed !== 'object') throw new Error('凭据必须是 JSON 对象');
    }
    return raw || null;
  }
  const cred = {};
  for (const f of fields) {
    const value = (document.getElementById('cred-' + f.key)?.value || '').trim();
    if (value) cred[f.key] = value;
    else if (f.required) throw new Error(`请填写${f.label}`);
  }
  return JSON.stringify(cred);
}

// 国内版、国际版登录入口不同的平台，登录前要先选版本。凭据表单里已经有版本下拉的（Qoder）直接用那一个
function loginEditionField(p) {
  const hasField = (p.fields || []).some(f => f.key === 'edition');
  if (!(p.login && p.login.editions) || hasField) return '';
  return `<label class="login-edition">版本<select data-role="login-edition">${['cn', 'intl'].map(k =>
    `<option value="${k}">${EDITION_NAME[k]}</option>`).join('')}</select></label>`;
}

// 两种免手填的方式放在同一个区块里：读本机客户端的登录态、在浏览器里登录后自动写入。
// target 有值时写入已有账号（覆盖凭据），否则属于"添加账号"流程。
// 按宿主能力摆入口：没有本机客户端的宿主（安卓）不显示导入；登录在哪儿打开由后端决定
// （安卓壳是应用内登录页，见 waitingMarkup）。设备码流程（device）按「设备授权」叫：
// 授权页上要确认的是设备码，不是网页登录——名字要说清这一步到底要做什么
function loginOptionsBox(p, target) {
  if (!p) return '';
  const canImport = !!p.local_import && capOK('local_import');
  const canBrowser = !!p.browser_import;
  if (!canUseHost() || (!canImport && !canBrowser && !p.login)) return '';
  const t = target ? ` data-target="${target}"` : '';
  const newAttr = target ? '' : ' data-create-new="1"';    // 显式新建账号入口：同 uid 允许并存
  // 设备码流程按「设备授权」叫：授权页上要确认的是设备码，不是网页登录
  const isDevice = !!(p.login && p.login.kind === 'device');
  const buttons = [
    canBrowser ? `<button class="btn sm" data-act="scan-browser"${t}>${Icon('search', 13)}从浏览器登录态导入</button>` : '',
    canImport ? `<button class="btn sm" data-act="scan-local"${t}>${Icon('sparkles', 13)}从本机客户端导入</button>` : '',
    p.login && p.login.qr ? `<button class="btn sm" data-act="start-login" data-method="qr"${t}>扫码登录</button>` : '',
    p.login ? `<button class="btn sm primary" data-act="start-login"${t}>${Icon('play', 13)}${isDevice ? '设备授权' : '浏览器登录'}</button>` : '',
    p.login && !target ? `<button class="btn sm" data-act="start-login"${newAttr}>新建独立账号登录</button>` : '',
  ].filter(Boolean).join('');
  const hints = [
    canBrowser && '直接读取本机 Chrome / Edge 里已登录的网页登录态（只读，不需要装扩展；浏览器运行时要先关掉）',
    canImport && '读取这台电脑上已登录客户端的登录态（只读，不改客户端文件）',
    p.login && p.login.qr && p.login.qr_hint,
    p.login && '登录识别到已存在的同一账号时会替换该账号凭据；要刻意并存独立会话请用「新建独立账号登录」'
  ].filter(Boolean).join('；');
  // 平台自己的登录说明单独成段（MiniMax 的根因就写在这一段里）：单独成段才能整句翻译
  const loginHint = p.login && p.login.hint
    ? `<span class="hint" data-role="login-hint">${esc(p.login.hint)}</span>` : '';
  return `<div class="local-import" data-platform="${esc(p.key)}">${loginEditionField(p)}${buttons}
    <span class="hint">${esc(hints)}</span>${loginHint}<div class="scan-result"></div></div>`;
}

function renderAddPlatform() {
  const p = _platforms.find(x => x.key === document.getElementById('add-platform')?.value);
  if (!p) return;
  const channels = (p.channels || []).length > 1 ? `
    <label class="field" style="margin-top:12px">签到通道${channelSelect('', p.channels)}
      <span class="hint" data-role="channel-hint">${esc((p.channels.find(o => o.key === '') || {}).hint || '')}</span></label>` : '';
  document.getElementById('add-platform-body').innerHTML = `
    <p class="hint">${esc(platformSummary(p))}</p>${loginOptionsBox(p)}${channels}`;
  document.getElementById('add-cred').innerHTML = credentialFields(p);
}

async function openAddAccount() {
  const [, , proxies] = await Promise.all([getPlatforms(), getCapabilities(), API.proxies().catch(() => [])]);
  openModal('添加账号', `
    <label class="field">平台<select id="add-platform" data-change="add-platform">${platformOptions()}</select></label>
    <div id="add-platform-body"></div>
    <label class="field">账号名称<input id="add-alias" placeholder="例如：主号、工作号" maxlength="40"></label>
    <div class="form-grid">
      <label class="field">分组（可选）<input id="add-group" placeholder="例如：工作号" maxlength="40"></label>
      <label class="field">标签（可选，逗号分隔）<input id="add-tags" placeholder="例如：主力, 付费" maxlength="120"></label>
    </div>
    <label class="field">出站代理${proxySelect('add-proxy', null, proxies)}<small class="hint">可留空直连；代理在「设置 → 出站代理池」管理</small></label>
    <div class="form-grid" id="add-cred"></div>
    <div class="form-foot stick"><span class="hint">凭据在本机加密保存，不会回显。</span>
      <span style="display:flex;gap:8px"><button class="btn" data-act="save-account">保存</button>
      <button class="btn primary" data-act="save-account" data-test="1">${Icon('check', 14)}保存并测试</button></span></div>`);
  renderAddPlatform();
}

async function openCredentialEditor(id) {
  const [accts] = await Promise.all([API.accounts(), getPlatforms(), getCapabilities()]);
  const a = accts.find(x => x.id === id);
  if (!a) return toast('账号不存在', 'err');
  const p = _platforms.find(x => x.key === a.platform);
  const hintCode = !canUseHost() ? 'cred_editor_hint_plain'
    : capOK('local_import') ? 'cred_editor_hint_host' : 'cred_editor_hint_browser';
  openModal(`更新凭据 · ${a.alias}`, `
    <p class="hint">${esc(aicText(hintCode))}</p>
    ${loginOptionsBox(p, a.id)}
    <div class="form-grid" id="add-cred">${credentialFields(p)}</div>
    <div class="form-foot stick"><button class="btn" data-act="close-modal">取消</button>
      <button class="btn primary" data-act="save-credential" data-id="${a.id}" data-alias="${esc(a.alias)}" data-platform="${esc(a.platform)}">${Icon('check', 14)}保存并测试</button></div>`);
}

async function probeAccount(id) {
  try {
    const r = await API.probeAccount(id);
    const points = r.data && r.data.points != null ? `，余额 ${r.data.points}` : '';
    toast(r.ok ? `登录态正常${points}` : r.message, r.ok ? 'ok' : 'err');
  } catch (err) { toast(err.message, 'err'); }
}

async function scanLocal(btn) {
  const box = btn.closest('.local-import');
  const platform = _platforms.find(p => p.key === box.dataset.platform);
  let items;
  try { items = await withLoading(btn, () => API.scanLocal(platform.key)); }
  catch (err) { return toast(err.message, 'err'); }
  const out = box.querySelector('.scan-result');
  if (!items.length) {
    out.innerHTML = `<p class="hint">这台电脑上没有找到 ${esc(platform.name)} 的登录态。请先安装客户端并登录一次，再点一遍。</p>`;
    return;
  }
  const target = btn.dataset.target ? ` data-target="${btn.dataset.target}"` : '';
  out.innerHTML = items.map(i => {
    const detail = i.error || i.note || (i.edition ? `版本：${EDITION_NAME[i.edition] || esc(i.edition)}` : '');
    // 加密信封 + 本机没密钥：给一个直接去「桌面能力」取密钥的入口，省得用户自己找
    const needKey = !i.ready && i.needs_key
      ? `<button class="btn sm primary" data-act="goto-capabilities">${Icon('zap', 13)}获取密钥</button>` : '';
    return `<div class="channel"><div class="row-main"><b>${esc(i.label)}</b><small>${esc(detail)}</small></div>
      ${i.ready ? tag('ok', '可导入') : tag('failed', '不可导入')}
      ${i.ready ? `<button class="btn sm primary" data-act="import-local" data-source="${esc(i.source)}"${target}>导入</button>` : needKey}</div>`;
  }).join('');
}

async function importLocal(btn) {
  const platform = btn.closest('.local-import').dataset.platform;
  const target = btn.dataset.target;
  if (target && !confirm(`用本机客户端当前登录态覆盖账号 #${target} 已保存的凭据？原凭据会被替换且无法找回。`)) return;
  const body = { platform, source: btn.dataset.source, ...(target ? { account_id: target } : {}) };
  try {
    // 覆盖已有账号 = 重新导入：后端先核对是不是同一个账号（不是就 409），导入后做一次只读验证并落台账
    const r = await withLoading(btn, () => API.importLocal(body));
    const outcome = reimportOutcome(r, target ? '已用本机登录态更新凭据' : '已导入账号');
    toast(outcome.msg, outcome.type);
    closeModal();
    // 覆盖已有账号时后端已做过恢复验证：把结论就地显示在账号详情里（成功 / 失败 + 平台原文），
    // 不再只弹一句 toast 就完事——用户要看到「这次导入到底过没过、没过是因为什么」
    if (target && r && r.reimport_verify) rememberReimportResult(+target, r.reimport_verify);
    await render(current);
    if (target && r && r.reimport_verify) await openAccountDetail(+target);
  } catch (err) { toast(err.message, 'err'); }
}

// F131 千问办公：从本机浏览器登录态导入（不装扩展）。只读本机 Chrome / Edge 里的 Cookie，
// 后端调 account-context 确认是哪个账号；已导入过的按 uid / Cookie 认出并更新凭据。
async function scanBrowserImport(btn) {
  const box = btn.closest('.local-import');
  const out = box.querySelector('.scan-result');
  out.innerHTML = '<p class="hint">正在扫描本机浏览器…</p>';
  let r;
  try { r = await withLoading(btn, () => API.qwenBrowserScan()); }
  catch (err) { out.innerHTML = ''; return toast(err.message, 'err'); }
  const list = r.candidates || [];
  if (!list.length) {
    out.innerHTML = '<p class="hint">没有在本机浏览器里找到千问办公的登录态：请先在 Chrome / Edge 里登录 qwenwork.cn，再点一次。</p>';
    return;
  }
  const target = btn.dataset.target ? ` data-target="${btn.dataset.target}"` : '';
  const labels = { browser_running: '浏览器运行中', app_bound: 'App-Bound 加密', invalid: '未登录', error: '读取失败' };
  out.innerHTML = list.map(c => {
    const title = `${esc(c.browser)}${c.profile ? ' · ' + esc(c.profile) : ''}${c.edition === 'intl' ? '（国际版）' : ''}`;
    const who = c.account
      ? `${esc(c.account.name || '—')}${c.account.uid ? `（uid ${esc(c.account.uid)}）` : ''}${c.account.balance != null ? ` · ${esc(String(c.account.balance))} 积分` : ''}`
      : '';
    const base = ` data-id="${esc(c.profile_id || '')}" data-edition="${esc(c.edition || '')}"`;
    if (c.status === 'ready') {
      return `<div class="channel"><div class="row-main"><b>${title}</b><small>${esc(who || c.message)}</small></div>
        ${tag('ok', '可导入')}<button class="btn sm primary" data-act="import-browser"${base}${target}>导入</button></div>`;
    }
    if (c.status === 'existing') {
      return `<div class="channel"><div class="row-main"><b>${title}</b><small>${esc(who || c.message)}</small></div>
        ${tag('ok', `已导入 #${c.existing_account.id}（${c.existing_account.alias}）`)}
        <button class="btn sm" data-act="import-browser"${base} data-account="${c.existing_account.id}"${target}>更新凭据</button></div>`;
    }
    const tone = c.status === 'invalid' ? 'failed' : 'warn';
    const again = c.status === 'browser_running'
      ? `<button class="btn sm" data-act="scan-browser"${target}>重新检测</button>` : '';
    return `<div class="channel"><div class="row-main"><b>${title}</b><small>${esc(c.message || '')}</small></div>
      ${tag(tone, labels[c.status] || '不可导入')}${again}</div>`;
  }).join('');
}

async function importBrowserAccount(btn) {
  const target = btn.dataset.target || btn.dataset.account || '';
  if (target && !confirm(`用本机浏览器登录态覆盖账号 #${target} 已保存的凭据？原凭据会被替换且无法找回。`)) return;
  const body = { profile_id: btn.dataset.id, edition: btn.dataset.edition || '' };
  if (target) body.account_id = +target;
  try {
    // 覆盖已有账号 = 重新导入：后端先核对是不是同一个账号（不是就 409），原本失效的账号导入后做一次只读验证
    const r = await withLoading(btn, () => API.qwenBrowserImport(body));
    const outcome = reimportOutcome(r, r.message || '已从浏览器登录态导入');
    toast(outcome.msg, outcome.type);
    closeModal();
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}

// 千问任务中心页的快捷入口：不经过「添加账号」表单，直接扫描本机浏览器并导入。
function openQwenBrowserImport() {
  openModal('从浏览器登录态导入 · 千问办公', `
    <div class="local-import" data-platform="qwenwork">
      <button class="btn sm primary" data-act="scan-browser">${Icon('search', 13)}扫描本机浏览器</button>
      <span class="hint">只读本机 Chrome / Edge 里的 qwenwork.cn 登录态，不需要装扩展；浏览器正在运行时要先关掉它。</span>
      <div class="scan-result"></div>
    </div>
    <p class="hint">识别到账号后点「导入」就会建成千问办公账号；已经导入过的会按账号认出并更新凭据。也可以到「账号」页添加账号时用同一个入口。</p>`);
  const btn = document.querySelector('#modal-root .local-import [data-act="scan-browser"]');
  if (btn) scanBrowserImport(btn);
}

// P1 一键发现本机账号：扫描所有支持导入的客户端，勾选后批量导入（后端自动跳过已导入过的凭据）
let _discover = [];
async function openDiscover(btn) {
  let r;
  try { r = await withLoading(btn, () => API.scanAllLocal()); }
  catch (err) { return toast(err.message, 'err'); }
  _discover = [];
  const blocks = r.platforms.map(entry => {
    if (entry.error) {
      return `<div class="channel"><div class="row-main"><b>${esc(entry.name)}</b><small>${esc(entry.error)}</small></div>${tag('failed', '扫描失败')}</div>`;
    }
    if (!entry.items.length) return '';
    const rows = entry.items.map(i => {
      const detail = i.error || i.note || (i.edition ? `版本：${EDITION_NAME[i.edition] || esc(i.edition)}` : '');
      const needKey = !i.ready && i.needs_key
        ? `<button class="btn sm primary" data-act="goto-capabilities">${Icon('zap', 13)}获取密钥</button>` : '';
      if (i.ready) {
        const idx = _discover.push({ platform: entry.platform, source: i.source, label: i.label }) - 1;
        return `<label class="check channel"><input type="checkbox" data-discover-check="${idx}" checked>
          <span><b>${esc(i.label)}</b><small>${esc(detail)}</small></span>${tag('ok', '可导入')}</label>`;
      }
      return `<div class="channel"><div class="row-main"><b>${esc(i.label)}</b><small>${esc(detail)}</small></div>
        ${tag('failed', '不可导入')}${needKey}</div>`;
    }).join('');
    return `<div class="section-h"><span>${esc(entry.name)}</span><span class="card-hint">${entry.ready} 个可导入</span></div>${rows}`;
  }).filter(Boolean).join('');
  const html = `<p class="hint">只读取这台电脑上已登录客户端的登录态，不改动客户端文件；已导入过的凭据会自动跳过。</p>
    ${blocks || emptyBlock('这台电脑上没有发现可导入的登录态，请先安装并登录对应客户端。', 'user')}
    <div class="form-foot stick"><span class="hint">共发现 ${r.ready} 个可导入登录态</span>
      <span style="display:flex;gap:8px"><button class="btn" data-act="close-modal">取消</button>
      ${_discover.length ? `<button class="btn primary" data-act="discover-import">${Icon('check', 14)}导入选中的</button>` : ''}</span></div>`;
  openModal('发现本机账号', html, true);
}

async function discoverImport(btn) {
  const items = [...document.querySelectorAll('#modal-root [data-discover-check]:checked')]
    .map(cb => _discover[+cb.dataset.discoverCheck]).filter(Boolean)
    .map(x => ({ platform: x.platform, source: x.source }));
  if (!items.length) return toast('先勾选要导入的登录态', 'err');
  try {
    const r = await withLoading(btn, () => API.importBatch({ items }));
    toast(r.message, r.failed ? 'err' : 'ok');
    closeModal();
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}

// ---------------------------------------------------------------- 浏览器登录
// s.host === 'webview'：这次登录在应用内登录页里进行（安卓壳，F100）。登录页由壳打开、盯着，
// 这里不需要登录链接，也不需要粘回调链接；页面被关掉时可以让宿主再开一次
function waitingMarkup(s) {
  if (s.kind === 'qr') {
    return `<div class="login-wait">
    ${s.qr ? `<img alt="登录二维码" data-role="qr" src="${esc(s.qr)}" style="width:200px;height:200px;display:block;margin:0 auto 10px;background:#fff;padding:6px;border-radius:8px">` : ''}
    <p class="hint" data-role="status">${esc(s.message)}</p>
    <div><button class="btn sm ghost" data-act="cancel-login">取消登录</button></div></div>`;
  }
  if (s.host === 'webview') {
    return `<div class="login-wait">
    <p class="hint" data-role="status">${esc(s.message)}</p>
    <div><button class="btn sm" data-act="reopen-login">${Icon('refresh', 14)}重新打开登录页</button>
      <button class="btn sm ghost" data-act="cancel-login">取消登录</button></div></div>`;
  }
  return `<div class="login-wait">
    <p class="hint" data-role="status">${esc(s.message)}</p>
    ${s.kind === 'device' && s.device_code ? `<div class="field">设备码（授权页上要确认的就是这一串）
      <span class="login-url"><input readonly value="${esc(s.device_code)}" data-role="device-code" aria-label="设备码">
        <button class="btn sm" data-act="copy-device-code">复制</button></span></div>` : ''}
    <div class="field">登录链接（浏览器没有自动打开时，复制到浏览器里打开）
      <span class="login-url"><input readonly value="${esc(s.url)}" data-role="url" aria-label="登录链接">
        <button class="btn sm" data-act="copy-login-url">复制</button><button class="btn sm" data-act="open-login-url">打开</button></span></div>
    ${s.kind === 'oauth' ? `<div class="field">登录后页面没有自动跳回来（浏览器不在这台电脑上时）：把地址栏里以 http://127.0.0.1 开头的完整链接粘到这里
      <span class="login-url"><input placeholder="http://127.0.0.1:…/authorize?…" data-role="callback" aria-label="回调链接">
        <button class="btn sm" data-act="paste-callback">提交</button></span></div>` : ''}
    <div><button class="btn sm ghost" data-act="cancel-login">取消登录</button></div></div>`;
}

async function startLogin(btn) {
  const box = btn.closest('.local-import');
  const modal = box.closest('.modal');
  const p = _platforms.find(x => x.key === box.dataset.platform);
  const body = { platform: p.key, options: {}, ...(btn.dataset.target ? { account_id: btn.dataset.target } : {}) };
  if (btn.dataset.createNew) body.create_new = true;
  if (btn.dataset.method) body.options.method = btn.dataset.method;
  const alias = (modal.querySelector('#add-alias')?.value || '').trim();
  if (alias) body.alias = alias;
  if ((p.login.needs || []).includes('device_id')) {
    const deviceId = (modal.querySelector('#cred-device_id')?.value || '').trim();
    if (!deviceId) return toast('请先填写设备号：浏览器登录不会注册设备，要用装过 Trae 客户端的机器上的那个号', 'err');
    body.options.device_id = deviceId;
  }
  const edition = modal.querySelector('#cred-edition')?.value || box.querySelector('[data-role=login-edition]')?.value;
  if (edition) body.options.edition = edition;
  let session;
  try { session = await withLoading(btn, () => API.startLogin(body)); }
  catch (err) { return toast(err.message, 'err'); }
  box.querySelector('.scan-result').innerHTML = waitingMarkup(session);
  box.dataset.session = session.session_id;
  delete box.dataset.done;
  // 应用内登录页（安卓壳）：登录在另一个页面上进行，面板这边只剩轮询进度；提示一声登录页已经打开了
  if (session.host === 'webview') toast('登录页已打开');
  pollLogin(box, session.session_id);
}

// 从凭据台账直接发起一次设备授权：这是最短的重授权路径。
// 只做引导——地址与设备码显示出来，授权那一步由用户本人在浏览器里完成（不代填密码 / 验证码）
async function startDeviceAuth(btn) {
  const guide = btn.closest('[data-role="relogin-guide"]');
  const platform = btn.dataset.platform;
  const accountId = btn.dataset.id;
  const p = _platforms.find(x => x.key === platform);
  if (!p || !p.login) return toast('这个平台的登录入口不在了', 'err');
  const body = { platform, options: {}, account_id: Number(accountId) };
  if (!(p.fields || []).some(f => f.key === 'edition')) body.options.edition = 'cn';
  let session;
  try { session = await withLoading(btn, () => API.startLogin(body)); }
  catch (err) { return toast(err.message, 'err'); }
  const box = guide || btn.parentElement;
  box.insertAdjacentHTML('beforeend', waitingMarkup(session));
  box.dataset.session = session.session_id;
  box.dataset.target = accountId;
  pollLogin(box, session.session_id);
}

// 外部会话账号「迁移到本项目登录」：在这个账号上发起一次本项目自己的登录 / 授权
// （设备码还是浏览器登录由后端按平台决定，与「凭据」里那次登录同一个接口）。
// 只做引导：授权那一步由用户本人在浏览器里完成，这里不代填凭据、不代输验证码；
// 也不改账号数据——来源变成 local 是那次登录成功后的自然结果（session_owner=aiControl）。
async function migrateAccount(btn) {
  const platform = btn.dataset.platform;
  const accountId = btn.dataset.id;
  const p = _platforms.find(x => x.key === platform);
  if (!p || !p.login) return toast(aicText('migrate_no_login'), 'err');
  const body = { platform, options: {}, account_id: Number(accountId) };
  // 与 startDeviceAuth 同一口径：平台没有版本字段时按国内版发起，免得后端挑不到 flow
  if (!(p.fields || []).some(f => f.key === 'edition')) body.options.edition = 'cn';
  // 迁移的结论画在弹窗里：设备码 / 登录链接 / 进度都摆在这里，关闭弹窗不会中断后端会话
  openModal(aicText('migrate_modal_title'), `<div data-role="migrate-run" data-id="${esc(String(accountId))}">
    <p class="hint" data-role="migrate-why">${esc(aicText('migrate_step_snapshot'))}</p>
    <p class="hint" data-role="migrate-how">${esc(aicText('migrate_step_login'))}</p>
    <div class="local-import" data-platform="${esc(platform)}" data-target="${esc(String(accountId))}" data-role="migrate-box">
      <span class="hint">${esc(aicText('migrate_hint'))}</span><div class="scan-result"></div></div>
    <p class="hint" data-role="migrate-started">${esc(aicText('migrate_started'))}</p></div>`, true);
  let session;
  try { session = await API.startLogin(body); }
  catch (err) { return toast(err.message, 'err'); }
  const box = document.querySelector('#modal-root [data-role="migrate-box"]');
  if (!box) return;                       // 弹窗被关掉：会话还在，账号页的「凭据」里能接着看
  const slot = box.querySelector('.scan-result');
  if (slot) slot.innerHTML = waitingMarkup(session);
  box.dataset.session = session.session_id;
  box.dataset.target = String(accountId);  // 结果按「改已有账号」报，不报成新增
  delete box.dataset.done;
  pollLogin(box, session.session_id);
}

// 轮询只认发起时的那一个会话；这次登录有了结论（成功 / 失败 / 取消）就停，
// 之后服务端回的"会话不存在"不会把面板上的结论盖掉
async function pollLogin(box, session) {
  const panel = box.querySelector('.login-wait');
  if (!panel || box.dataset.done || box.dataset.session !== session) return;   // 弹窗关了、已有结论、或期间发起了新的一次
  let r;
  try { r = await API.loginStatus(session); }
  catch (err) {
    if (!box.dataset.done && box.dataset.session === session) panel.querySelector('[data-role=status]').textContent = err.message;
    return;
  }
  if (box.dataset.done || box.dataset.session !== session) return;
  if (r.status === 'pending') {
    panel.querySelector('[data-role=status]').textContent = r.message;
    const qr = panel.querySelector('[data-role=qr]');
    if (qr && r.qr && qr.getAttribute('src') !== r.qr) qr.setAttribute('src', r.qr);
    setTimeout(() => pollLogin(box, session), 2000);
    return;
  }
  handleLoginResult(box, r);
}

async function handleLoginResult(box, r) {
  const panel = box.querySelector('.login-wait');
  if (r.status === 'pending') { pollLogin(box, box.dataset.session); return; }
  box.dataset.done = '1';
  if (r.status === 'failed') {
    panel.querySelector('[data-role=status]').textContent = `${r.message}。可以重新点「浏览器登录」`;
    panel.querySelector('[data-act=cancel-login]')?.remove();
    panel.querySelector('[data-act=reopen-login]')?.remove();        // 应用内登录页那次已经结束了
    panel.querySelector('[data-role=callback]')?.closest('.field')?.remove();     // 会话已结束，再粘也没有用
    return;
  }
  const loginBtn = box.querySelector('[data-act="start-login"]');
  // 从凭据台账发起的设备授权也算「改已有账号」（那里没有 start-login 按钮）
  const updating = !!loginBtn?.dataset.target || !!box.dataset.target;
  const replaced = !updating && !loginBtn?.dataset.createNew && r.replaced;
  closeModal();
  const probe = r.probe || {};
  if (probe.ok) {
    const points = probe.data && probe.data.points != null ? `，余额 ${probe.data.points}` : '';
    toast(`${updating || replaced ? '凭据已更新' : '已添加'} ${r.account.alias}，登录态正常${points}`);
  } else {
    toast(`已写入 ${r.account.alias}，但测试连接没通过：${probe.message || '未知原因'}`, 'err');
  }
  await render(current);
}

async function cancelLogin(btn) {
  const box = btn.closest('.local-import');
  const session = box.dataset.session;
  try {
    await API.cancelLogin(session);
    if (box.dataset.done) return;                 // 取消请求还在路上时登录恰好成功了：以成功为准
    // 应用内登录页那一次（安卓壳）：取消时登录恰好已经有了结论，后端会留着它等面板读——读得到"已成功"就以它为准，
    // 账号已经建了，不能报成"已取消"。读不到（自己开浏览器那一路，取消后会话就作废了）照旧
    const verdict = await API.loginStatus(session).catch(() => null);
    if (box.dataset.done) return;
    if (verdict && verdict.status === 'ok') return handleLoginResult(box, verdict);
    box.dataset.done = '1';
    box.querySelector('.login-wait')?.remove();
    toast('已取消登录');
  } catch (err) { toast(err.message, 'err'); }
}

// 设备码复制：授权页上要确认的就是这一串，能复制最省事（手打容易错）
async function copyDeviceCode(btn) {
  const input = btn.parentElement.querySelector('input');
  try { await navigator.clipboard.writeText(input.value); toast('设备码已复制'); }
  catch { input.select(); toast('请按 Ctrl+C 复制选中的设备码'); }
}

async function copyLoginUrl(btn) {
  const input = btn.parentElement.querySelector('input');
  try { await navigator.clipboard.writeText(input.value); toast('登录链接已复制'); }
  catch { input.select(); toast('请按 Ctrl+C 复制选中的链接'); }
}

async function openLoginUrl(btn) {
  window.open(btn.parentElement.querySelector('input').value, '_blank');
}

// 应用内登录页被关掉了（切回面板、系统回收）：让宿主对着同一个会话再开一次，登录进度不丢
async function reopenLogin(btn) {
  const box = btn.closest('.local-import');
  if (box.dataset.done) return toast('这次登录已经结束，请重新点「浏览器登录」', 'err');
  try {
    await withLoading(btn, () => API.openLogin(box.dataset.session));
    toast('登录页已打开');
  } catch (err) { toast(err.message, 'err'); }
}

async function pasteCallback(btn) {
  const box = btn.closest('.local-import');
  const value = btn.parentElement.querySelector('input').value.trim();
  if (!value) return toast('请先粘贴回调链接', 'err');
  if (box.dataset.done) return toast('这次登录已经结束，请重新点「浏览器登录」', 'err');
  try { handleLoginResult(box, await withLoading(btn, () => API.loginCallback(box.dataset.session, value))); }
  catch (err) { toast(err.message, 'err'); }
}

async function saveAccount(btn) {
  const platform = _platforms.find(p => p.key === document.getElementById('add-platform')?.value);
  let credential;
  try { credential = readCredential(platform); }
  catch (err) { return toast(err.message, 'err'); }
  const alias = (document.getElementById('add-alias')?.value || '').trim();
  if (!alias) return toast('请填写账号名称', 'err');
  const body = { platform: platform.key, alias, credential_ref: credential || '' };
  const channel = document.getElementById('acct-channel')?.value;
  if (channel) body.channel = channel;
  const group = (document.getElementById('add-group')?.value || '').trim();
  if (group) body.group_name = group;
  const tags = (document.getElementById('add-tags')?.value || '').trim();
  if (tags) body.tags = tags;
  const proxy = document.getElementById('add-proxy')?.value;
  body.proxy_id = proxy ? Number(proxy) : null;
  try {
    const a = await withLoading(btn, () => API.addAccount(body));
    closeModal();
    if (btn.dataset.test) await probeAccount(a.id);
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}

async function saveAccountProxy(btn) {
  const id = +btn.dataset.id;
  const value = document.getElementById('acct-proxy')?.value || '';
  try {
    await withLoading(btn, () => API.updateAccount(id, { proxy_id: value ? Number(value) : null }));
    toast(value ? '出站代理已保存' : '账号已恢复直连');
  } catch (err) { toast(err.message, 'err'); }
}

async function saveCredential(btn) {
  const platform = _platforms.find(p => p.key === btn.dataset.platform);
  let credential;
  try { credential = readCredential(platform); }
  catch (err) { return toast(err.message, 'err'); }
  if (!credential) return toast('请填写凭据，或用「从本机客户端导入」', 'err');
  const id = +btn.dataset.id;
  // 覆盖已有凭据不可找回：先二次确认，取消就不发请求
  const who = btn.dataset.alias ? `「${btn.dataset.alias}」` : `账号 #${id}`;
  if (!confirm(`用新填写的凭据覆盖${who}已保存的凭据？原凭据会被替换且无法找回，保存后会立即测试新凭据。`)) return;
  try {
    // 覆盖已有凭据 = 重新导入：后端先核对是不是同一个账号（不是就 409）；账号原本失效时保存即做恢复验证并落台账，
    // 结论随响应回来，不再重复探一次；其它情况照旧保存后立刻测试
    const r = await withLoading(btn, () => API.updateAccount(id, { credential_ref: credential }));
    closeModal();
    if (r && r.reimport_verify) {
      // 恢复验证的结论就地显示：重开账号详情，把「鉴权成功 / 失败 + 时间 + 平台原文」画在里面
      const outcome = reimportOutcome(r, '');
      toast(outcome.msg, outcome.type);
      rememberReimportResult(id, r.reimport_verify);
      await render(current);
      await openAccountDetail(id);
    } else {
      await probeAccount(id);
      await render(current);
    }
  } catch (err) { toast(err.message, 'err'); }
}
