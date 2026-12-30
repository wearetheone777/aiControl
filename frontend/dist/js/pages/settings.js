// 通知与平台
const EVENT_NAME = {
  expire_critical: '积分过期·紧急', expire_warn: '积分过期·预警', checkin_failed: '签到没成功', no_session: '登录失效',
  restricted: '账号受限', cred_expiring: '登录凭证将过期', cred_patrol_failed: '凭据续期失败', daily_report: '日报', test: '测试',
  gateway_blocked: '网关被风控拦截', gateway_empty: '网关收到空响应', quota_card: '配额卡',
};
// 通知记录的筛选：'' 全部，'alerts' 只看告警，其余是事件名
const AUTO_RETRY_MAX = 2;    // F24：与后端 notifier.ASYNC_RETRY_MAX 一致
let _noteFilter = '';

// 渠道有哪些设置项（标签、占位、是不是密钥、有没有填过）由后端给，这里只负责渲染
function notifyField(f) {
  if (!f.secret) {
    return `<label class="field">${esc(f.label)}<input name="${f.key}" value="${esc(f.value ?? '')}" placeholder="${esc(f.placeholder)}"${f.type === 'number' ? ' type="number" step="1"' : ''}></label>`;
  }
  // 密钥不回显：留空表示不修改，填了就覆盖
  return `<div class="field">
    <div class="field-label"><span>${esc(f.label)}</span>${f.set ? tag('ok', '已设置') : ''}</div>
    <div class="secret-wrap">
      <input name="${f.key}" type="password" autocomplete="new-password" placeholder="${f.set ? '留空保持不变' : esc(f.placeholder)}">
      ${f.set ? `<button class="btn sm" type="button" data-act="clear-secret" data-arg="${f.key}" data-label="${esc(f.label)}">清除</button>` : ''}
    </div>
  </div>`;
}

function channelCard(ch) {
  return `<div class="card channel-card" data-channel="${ch.key}">
    <div class="card-h"><span class="card-title">${Icon(ch.icon, 16)}${esc(ch.name)}</span>
      <span class="card-h-actions">${tag(ch.configured ? 'ok' : 'gray', ch.configured ? '已配置' : '未配置')}
        <button class="btn sm" type="button" data-act="test-channel" data-arg="${ch.key}" data-name="${esc(ch.name)}">发送测试</button></span></div>
    <div class="card-b"><p class="hint">${esc(ch.hint)}</p>${ch.fields.map(notifyField).join('')}</div>
  </div>`;
}

// F98 入站回调：外部系统带签名调用 /api/inbound/event（只读：ping / quota_card）。
// 密钥是一份设备级的设置（多用户下只有管理员能改），所以这个区块只给管理员看（单用户模式人人可见）
function inboundCard(cfg) {
  return `<div class="card">
    <div class="card-h"><span class="card-title">${Icon('link', 16)}入站回调</span><span class="card-hint">外部系统带签名调用 aiControl（只读）</span></div>
    <div class="card-b"><p class="hint">外部系统可以 POST /api/inbound/event 读取这台机器的配额卡：请求头带 X-AIControl-Timestamp 与 X-AIControl-Signature（HMAC-SHA256，算法与自定义 Webhook 的签名相同）；只开放 ping 和 quota_card 两个只读动作，没有任何写操作。密钥留空表示未启用。</p>
      ${notifyField({ key: 'inbound_secret', label: '入站回调签名密钥（可选）', placeholder: '填了就启用；不能带空格', secret: true, set: cfg.inbound_secret_set })}
    </div>
  </div>`;
}

// 凭据到期预警提前量（2026-12-29）：只展示后端算好的生效值，前端不重算——
// 口径唯一落点是 services/cred_lead_hours.describe()（平台覆盖 > 全局设置 > 环境变量 > 内置 72 小时）。
// 每一段都是独立文本节点（英文界面按节点翻译，不靠整句正则猜）；冒号并进标签那一段——
// 单独一个「：」文本节点里没有汉字，翻译器会直接跳过，英文界面就留着全角冒号（2026-12-29 修）。
function credLeadLine(cfg) {
  const eff = (cfg && cfg.cred_expiry_lead_effective) || {};
  const hours = eff.default_hours != null ? eff.default_hours : (cfg && cfg.cred_expiry_lead_hours);
  if (hours == null) return '';
  const source = eff.default_source_label ? `<span>（${esc(eff.default_source_label)}）</span>` : '';
  const rows = Array.isArray(eff.overrides) ? eff.overrides : [];
  const list = rows.length
    ? `<span>${rows.map(row => esc(row.platform_name || row.platform) + ' ' + fmtInt(row.hours) + ' 小时').join('、')}</span>`
    : '<span>未单独设置</span>';
  return `<p class="hint" data-role="cred-lead-hours"><span>凭据到期预警提前量：</span>`
    + `<span>全局 ${fmtInt(hours)} 小时</span>${source}<span> · </span><span>平台覆盖：</span>${list}</p>`;
}

function eventsCard(cfg) {
  return `<div class="card">
    <div class="card-h"><span class="card-title">告警事件</span><span class="card-hint">出问题才发，正常时安静 · 同一账号同一事件当天只发一次</span></div>
    <div class="card-b">
      <div class="check-grid">${cfg.event_groups.map(g => `<label class="check"><input type="checkbox" name="notify_events" value="${g.key}"${cfg.events[g.key] ? ' checked' : ''}><span><b>${esc(g.name)}</b><small>${esc(g.hint)}</small></span></label>`).join('')}</div>
      <div class="notify-nums">
        <label class="field">剩余几天内算预警<input name="expire_warn_days" type="number" min="0" max="3650" value="${cfg.expire_warn_days}"></label>
        <label class="field">剩余几天内算紧急<input name="expire_critical_days" type="number" min="0" max="3650" value="${cfg.expire_critical_days}"></label>
        <label class="field">登录凭证提前几天提醒<input name="cred_warn_days" type="number" min="1" max="90" value="${cfg.cred_warn_days}"></label>
        <label class="field">日报发送时间<input name="daily_report_time" type="time" value="${esc(cfg.daily_report_time)}"></label>
        <label class="field">批量签到错峰上限（秒）<input name="checkin_jitter_seconds" type="number" min="0" max="60" value="${cfg.checkin_jitter_seconds ?? 0}"><small class="hint">多账号批量 / 调度签到时，账号之间随机等 1–N 秒；0 = 关闭</small></label>
        <label class="field">签到失败重试次数（含首次）<input name="checkin_retry_attempts" type="number" min="1" max="6" value="${cfg.checkin_retry_attempts ?? 3}"><small class="hint">网络 / 5xx / 超时这类临时失败当天最多试几次；1 = 不重试；账号失效、需重登、平台明确拒绝不重试</small></label>
        <label class="field">重试间隔（秒，逗号分隔）<input name="checkin_retry_delays" value="${esc(cfg.checkin_retry_delays || '60,300')}"><small class="hint">依次递增：第 1 次重试前等 60 秒、第 2 次前等 300 秒</small></label>
        ${AUTH.mode === 'multi' && !isAdmin() ? '' : `
        <label class="field">凭据巡视间隔（小时）<input name="credential_patrol_hours" type="number" min="0" max="168" value="${cfg.credential_patrol_hours ?? 6}"><small class="hint">每隔几小时看一遍凭据；0 = 关闭（改完保存后按新间隔重排）</small></label>
        <label class="field">续期令牌满几天主动续<input name="credential_renew_age_days" type="number" min="1" max="365" value="${cfg.credential_renew_age_days ?? 15}"><small class="hint">等 accessToken 过期再续风险太大；客户端正在登录的账号不插手</small></label>`}
      </div>
      ${credLeadLine(cfg)}
      <p class="hint">被限流、网络不通这类还会自动补跑的不算问题，等当天补跑结束仍没成才报。登录凭证只提醒不能自动续期的（凭据里没有续期令牌的）；到点时没开机，日报会在下次启动时补发。</p>
    </div>
  </div>`;
}

// F42 补：cooldownMinutes 是关联冷却时长（设置项 proxy_group_cooldown_minutes，分钟）。它不在 notify-form 里，
// 所以单独给一个保存按钮，不跟着「保存通知设置」走
function proxyCard(list, cooldownMinutes, err) {
  const rows = (list || []).map(p => {
    const expiry = p.days_left == null ? ''
      : p.days_left < 0 ? tag('failed', '已过期')
      : p.days_left <= 3 ? tag('orange', p.days_left + ' 天后到期')
      : `<span class="muted">${esc(p.expires_at)}</span>`;
    const last = p.last_checked_at
      ? `${p.last_ok ? tag('ok', p.last_ip || '可用') : tag('failed', '检测失败')} <small class="muted">${esc(fmtDT(p.last_checked_at))}${p.last_error ? ' · ' + esc(p.last_error) : ''}</small>`
      : '<span class="muted">尚未检测</span>';
    return `<div class="channel">
      <div class="row-main"><b>${esc(p.label)}${p.enabled ? '' : tag('gray', '停用')} ${expiry}</b>
        <small>${esc(p.url)} · 出口：${last}</small></div>
      <span style="display:flex;gap:6px;flex-wrap:wrap">
        <button class="btn sm" data-act="test-proxy" data-id="${p.id}">${Icon('link', 13)}检测出口</button>
        <button class="btn sm ghost" data-act="toggle-proxy" data-id="${p.id}" data-enabled="${p.enabled ? '1' : ''}">${p.enabled ? '停用' : '启用'}</button>
        <button class="btn sm ghost" data-act="delete-proxy" data-id="${p.id}" data-name="${esc(p.label)}">${Icon('x', 13)}删除</button>
      </span></div>`;
  }).join('');
  return `<div class="card" data-card="proxies">
    <div class="card-h"><span class="card-title">出站代理池</span>
      <span class="card-hint">按账号绑定 HTTP(S) / SOCKS5 代理；地址中的用户名密码加密保存且不回显</span>
      <span class="card-h-actions" style="display:flex;gap:6px">
        <button class="btn sm" data-act="import-proxies">${Icon('file', 14)}批量导入</button>
        <button class="btn sm primary" data-act="new-proxy">${Icon('zap', 14)}新建代理</button></span></div>
    <div class="card-b">${err
      ? `${emptyBlock('代理池加载失败：' + err, 'alert')}
        <div class="cr-empty-actions"><button class="btn sm" type="button" data-act="go" data-arg="settings">${Icon('refresh', 12)}重试</button></div>`
      : (rows || emptyBlock('还没有代理。新建后在账号详情里绑定到具体账号。', 'link'))}
      <p class="hint">代理只接管 HTTP 接口、网关上游与官方抽奖代理；依赖本机客户端窗口或浏览器配置的通道仍使用该客户端的网络。停用或到期后，绑定账号自动回退直连。</p>
      ${AUTH.mode === 'multi' && !isAdmin() ? '' : `
    <div style="display:flex;gap:12px;align-items:flex-end;flex-wrap:wrap;margin-top:14px">
      <label class="field" style="margin:0;max-width:420px">关联冷却（分钟）<input id="proxy-group-cooldown" type="number" min="0" max="10080" step="1" value="${esc(cooldownMinutes ?? 30)}"><small class="hint">账号被平台判为受限时，同平台、同一代理出口的其它账号在网关选号里避让这么久；0 = 关闭。改小或关闭只影响之后新触发的冷却，已经挂着的到点自动恢复，也可以在「API 网关」页手动解除</small></label>
      <button class="btn sm" type="button" data-act="save-proxy-cooldown">保存关联冷却时长</button>
      </div>`}
      </div></div>
  </div>`;
}

function openProxyImport() {
  openModal('批量导入代理', `
    <label class="field">一行一个：名称 | 代理地址 | 到期日（到期日可省略，名称和 URL 也可省略名称）
      <textarea id="proxy-import-text" class="mono-area" rows="10" spellcheck="false" placeholder="住宅 A | http://user:pass@host:8080 | 2027-01-31&#10;socks5://host:1080"></textarea></label>
    <p class="hint">地址会逐个校验并以加密形式保存；错误行只回报原因，不回显密码。</p>
    <div class="form-foot stick"><button class="btn primary" data-act="submit-proxy-import">${Icon('check', 14)}导入</button></div>`);
}

async function importProxies(btn) {
  const text = document.getElementById('proxy-import-text')?.value || '';
  if (!text.trim()) return toast('先粘贴至少一行代理', 'err');
  try {
    const r = await withLoading(btn, () => API.importProxies({ text }));
    toast(r.message, r.failed ? 'err' : 'ok');
    closeModal();
    await render('settings');
  } catch (err) { toast(err.message, 'err'); }
}

function openProxyEditor() {
  openModal('新建出站代理', `
    <label class="field">代理名称<input id="proxy-label" maxlength="60" placeholder="例如：住宅出口 A"></label>
    <label class="field">代理地址<input id="proxy-url" placeholder="http://user:pass@host:8080 或 socks5://host:1080"></label>
    <label class="field">到期日（可选）<input id="proxy-expiry" type="date"><small class="hint">到期后自动停止使用并回退直连；面板在 3 天内提示</small></label>
    <div class="form-foot stick"><span class="hint">保存后不会显示完整地址；需要换地址时请新建或重新填写。</span>
      <button class="btn primary" data-act="save-proxy">${Icon('check', 14)}保存代理</button></div>`);
}

async function saveProxy(btn) {
  const label = (document.getElementById('proxy-label')?.value || '').trim();
  const url = (document.getElementById('proxy-url')?.value || '').trim();
  const expires_at = document.getElementById('proxy-expiry')?.value || null;
  if (!label || !url) return toast('代理名称和地址都要填写', 'err');
  try {
    await withLoading(btn, () => API.createProxy({ label, url, expires_at }));
    toast('代理已创建');
    closeModal();
    await render('settings');
  } catch (err) { toast(err.message, 'err'); }
}

async function testProxy(btn) {
  try {
    const r = await withLoading(btn, () => API.testProxy(+btn.dataset.id));
    toast(r.message, r.ok ? 'ok' : 'err');
    await render('settings');
  } catch (err) { toast(err.message, 'err'); }
}

async function toggleProxy(btn) {
  try {
    await withLoading(btn, () => API.updateProxy(+btn.dataset.id, { enabled: !btn.dataset.enabled }));
    toast(btn.dataset.enabled ? '代理已停用，绑定账号回退直连' : '代理已启用');
    await render('settings');
  } catch (err) { toast(err.message, 'err'); }
}

async function deleteProxy(btn) {
  if (!confirm(`删除代理「${btn.dataset.name}」？绑定它的账号会恢复直连。`)) return;
  try {
    const r = await withLoading(btn, () => API.deleteProxy(+btn.dataset.id));
    toast(r.message);
    await render('settings');
  } catch (err) { toast(err.message, 'err'); }
}

// F42 补 关联冷却时长：单独保存。它和通知设置存在一起（PUT /api/notify/config），但不放进 notify-form，
// 免得点「保存通知设置」时把这个还没填完的框一起提交上去。保存后不整页重绘，输入框回填后端实际存的值。
async function saveProxyCooldown(btn) {
  const input = document.getElementById('proxy-group-cooldown');
  const raw = (input?.value || '').trim();
  const value = Number(raw);
  if (raw === '' || !Number.isInteger(value) || value < 0 || value > 10080) {
    return toast('关联冷却时长要填 0 到 10080 之间的整数（分钟）', 'err');
  }
  try {
    const saved = await withLoading(btn, () => API.saveNotifyConfig({ proxy_group_cooldown_minutes: value }));
    input.value = saved.proxy_group_cooldown_minutes ?? value;
    toast('关联冷却时长已保存');
  } catch (err) { toast(err.message, 'err'); }
}

// F43 补 HTTPDNS（DoH）：整台设备的设置（GLOBAL_KEYS），多用户下只有管理员能改，所以这张卡片只给管理员看
function dnsCard(cfg) {
  return `<div class="card" data-card="httpdns">
    <div class="card-h"><span class="card-title">DNS 解析（DoH）</span>
      <span class="card-hint">直连上游时用 DNS over HTTPS 解析出 IP 再连接，保留 SNI 与 Host</span></div>
    <div class="card-b">
      <p class="hint">打开后，适配器与网关上游的直连请求先用 DoH 把域名解析成 IP，再按 IP 建连（TLS 仍按原域名校验、Host 头仍是原域名）。绑了出站代理的账号交给代理解析，不走这里；DoH 失败、超时或没有记录时自动退回系统 DNS。结果按记录 TTL 缓存（30 秒到 1 小时），失败结果缓存 30 秒。</p>
      <label class="check"><input type="checkbox" id="httpdns-enabled"${cfg.httpdns_enabled ? ' checked' : ''}><span><b>开启 DoH 解析</b><small>只对没绑代理的上游请求生效：适配器（签到 / 余额 / 探测）与网关上游</small></span></label>
      <div style="display:flex;gap:12px;flex-wrap:wrap;margin-top:12px">
        <label class="field" style="margin:0;min-width:280px">地址族
          <select id="httpdns-family">
            <option value="auto"${cfg.httpdns_family === 'auto' ? ' selected' : ''}>auto：IPv4 优先，没有 IPv4 再试 IPv6</option>
            <option value="v4"${cfg.httpdns_family === 'v4' ? ' selected' : ''}>v4：只用 IPv4</option>
            <option value="v6"${cfg.httpdns_family === 'v6' ? ' selected' : ''}>v6：只用 IPv6</option>
          </select></label>
        <label class="field" style="margin:0;min-width:320px;flex:1">DoH 地址
          <input id="httpdns-endpoint" value="${esc(cfg.httpdns_endpoint || '')}" placeholder="https://223.5.5.5/resolve">
          <small class="hint">填返回 Status / Answer 的 JSON 接口（GET ?name=…&type=A|AAAA）；默认阿里 DNS 的 223.5.5.5，用 IP 访问不依赖系统 DNS。多个地址用英文逗号分隔：并发竞速，最快响应的生效；同一域名解析出多个 IP 时按请求轮流使用</small></label>
      </div>
      <div class="form-foot"><span class="hint">改完点保存；正在跑的请求不受影响。</span>
        <button class="btn sm" type="button" data-act="save-httpdns">${Icon('check', 14)}保存 DNS 设置</button></div>
    </div>
  </div>`;
}

async function saveHttpdns(btn) {
  const enabled = !!document.getElementById('httpdns-enabled')?.checked;
  const family = document.getElementById('httpdns-family')?.value || 'auto';
  const endpoint = (document.getElementById('httpdns-endpoint')?.value || '').trim();
  const endpoints = [...new Set(endpoint.split(',').map(one => one.trim()).filter(Boolean))];
  if (!endpoints.length || endpoints.some(one => !/^https:\/\/\S+$/.test(one))) return toast('DoH 地址要以 https:// 开头', 'err');
  try {
    await withLoading(btn, () => API.saveNotifyConfig({
      httpdns_enabled: enabled, httpdns_family: family, httpdns_endpoint: endpoints.join(',') }));
    toast('DNS 设置已保存');
  } catch (err) { toast(err.message, 'err'); }
}

function notesTable(notes, channels) {
  const names = { none: ['alert', '未配置渠道'] };
  channels.forEach(c => { names[c.key] = [c.icon, c.name]; });
  const filter = (key, label) =>
    `<button class="chip chip-btn${_noteFilter === key ? ' active' : ''}" type="button" data-act="filter-notes" data-arg="${key}">${label}</button>`;
  const rows = notes.map(n => {
    const [icon, name] = names[n.channel] || ['bell', n.channel];
    // 2026-12-28：状态、原因、时间、重发口径统一到通知历史页那份（nbStatusTag / nbReasonText / nbTimeHtml）——
    // 之前这里用 tag(n.status)，未送达只写一个「失败」、新状态码原样透出、没时间写成「—」，三处都不符合口径
    const info = nbStatusInfo(n.status);
    const retryHint = (n.status === 'failed' && n.retry_at)
      ? ` <span class="hint" title="瞬时错误会每 5 分钟自动重发一次，最多 ${AUTO_RETRY_MAX} 次">自动重试 ${fmtInt(n.retry_count, unknownText())}/${AUTO_RETRY_MAX} · ${esc(fmtDT(n.retry_at).slice(11))}</span>`
      : '';
    const resend = (!info.delivered && n.channel !== 'none' && NB_RESENDABLE.indexOf(String(n.status)) >= 0)
      ? ` <button class="btn sm ghost" data-act="resend-notify" data-id="${n.id}">重发</button>` : '';
    return `<tr>
      <td><span class="chip">${Icon(icon, 13)}${esc(name)}</span></td>
      <td>${tag({ critical: 'red', warn: 'warn' }[n.level] || 'accent', nbEventName(n.event) || (aicText('nb_title') || '通知'))}</td>
      <td><div class="cell-inline"><b>${esc(n.title || aicText('nb_untitled') || '—')}</b></div></td>
      <td>${nbStatusTag(n.status)}${info.delivered ? '' : `<small class="nb-why" title="${esc(nbReasonText(n))}"><span class="nb-why-k">${esc(aicText('nb_reason') || '原因')}</span> <span class="nb-why-v">${esc(nbReasonText(n))}</span></small>`}${retryHint}${resend}</td>
      <td class="num muted">${nbTimeHtml(n)}</td>
    </tr>`;
  }).join('');
  return `<div class="card">
    <div class="card-h"><span class="card-title">通知记录</span><span class="card-hint">最近 200 条</span>
      <span class="card-h-actions">${filter('', '全部')}${filter('alerts', '只看告警')}${filter('daily_report', '日报')}
        <button class="btn sm" type="button" data-act="go-page" data-arg="notify-history" title="按渠道 / 状态 / 时间筛，未送达可重投">${Icon('mail', 13)}通知历史</button></span></div>
    <div class="card-b" style="padding-top:6px"><div class="table-wrap"><table>
      <thead><tr><th>渠道</th><th>事件</th><th>标题</th><th>状态</th><th>时间</th></tr></thead>
      <tbody>${rows || emptyRow(5, '暂无通知记录', 'bell')}</tbody>
    </table></div></div>
  </div>`;
}

// 日报预览按当前语言取正文（2026-12-29）：后端同时给中文成品 lines 与英文成品 lines_en。
// 中文界面照旧用 lines（一个字都不变）；英文界面用 lines_en，后端还没升级给不出英文时给 ASCII 兜底，
// 绝不把中文长句当正文显示（与报告页 RPT_EN_FALLBACK 同一口径）。发到渠道的日报仍是中文。
const REPORT_EN_FALLBACK = '(text unavailable)';
function reportPreviewIsEn() {
  const lang = window.I18N && window.I18N.lang;
  if (lang === 'en' || lang === 'zh') return lang === 'en';
  const html = document.documentElement && document.documentElement.lang;
  return String(html || '').toLowerCase().indexOf('en') === 0;
}
function reportPreviewLines(data) {
  const zh = (data && Array.isArray(data.lines)) ? data.lines : [];
  const en = (data && Array.isArray(data.lines_en)) ? data.lines_en : null;
  if (!reportPreviewIsEn()) return zh;
  return en && en.length ? en : zh.map(() => REPORT_EN_FALLBACK);
}
function reportPreviewTitle(data) {
  if (!reportPreviewIsEn()) return (data && data.title) || '';
  return (data && data.title_en) || REPORT_EN_FALLBACK;
}

async function openReportPreview() {
  try {
    const r = await API.reportPreview();
    openModal('今天的日报', `
      <p class="hint">这是现在发出去会看到的内容。预览本身不发送。</p>
      <ul class="report-lines">${reportPreviewLines(r.data).map(line => `<li data-i18n-skip>${esc(line)}</li>`).join('')}</ul>
      <div class="form-foot stick"><span class="hint">${esc(reportPreviewTitle(r.data))}</span>
        <button class="btn primary" data-act="send-report">${Icon('send', 14)}立即发送</button></div>`);
  } catch (err) { toast(err.message, 'err'); }
}

// F98 配额卡：把当前每个平台的额度汇总成一张卡，推到已配置的通知渠道（Webhook 的 JSON 里带 card 字段）
async function openQuotaCardPreview() {
  try {
    const r = await API.quotaCardPreview();
    openModal('配额卡', `
      <p class="hint">这是现在推出去会看到的内容。预览本身不发送。自定义 Webhook 的 JSON 里带 card 字段（type: quota_card），其它渠道发下面的文字版。</p>
      <ul class="report-lines">${r.data.lines.map(line => `<li>${esc(line)}</li>`).join('')}</ul>
      <div class="form-foot stick"><span class="hint">${esc(r.data.title)}</span>
        <button class="btn primary" data-act="send-quota-card">${Icon('send', 14)}立即推送</button></div>`);
  } catch (err) { toast(err.message, 'err'); }
}

// 成长中心：逐项开关 + 每日写请求上限。这里是唯一的"总闸"——任务里只能比这里更保守
function growthForm(growth) {
  return `
    <div class="card">
      <div class="card-h"><span class="card-title">成长中心</span><span class="card-hint">WorkBuddy · 任务和手动执行都按这里的设置</span></div>
      <div class="card-b">
        ${growth.items.map(item => `<div class="channel">
          <div class="row-main"><b>${esc(item.name)}${item.irreversible ? tag('orange', '不可逆') : ''}${item.mode !== item.default ? tag('accent', '已改') : ''}</b><small>${esc(item.hint)}</small></div>
          <select class="growth-mode" data-growth-item="${item.key}" aria-label="${esc(item.name)}">${Object.entries(MODE_NAME).map(([mode, label]) =>
            `<option value="${mode}"${item.mode === mode ? ' selected' : ''}>${label}</option>`).join('')}</select>
        </div>`).join('')}
        <label class="field" style="margin-top:14px;max-width:320px">每个账号每天的写请求上限
          <input data-growth-cap type="number" min="1" max="${growth.max_write_cap}" value="${growth.daily_write_cap}"></label>
        <p class="hint">「只查不做」的子项只发查询，不消耗任何东西；要让它自动执行，只能在这里改，任务里不能把只查不做的升成自动。写请求指领取、派出、兑换、抽奖这类会改变平台状态的操作，查询不计入。</p>
        <div class="form-foot"><span class="hint">成长中心的接口还没有用真实账号联调过，建议先保持默认。</span>
          <button class="btn primary" data-act="save-growth">${Icon('check', 14)}保存成长中心设置</button></div>
      </div>
    </div>`;
}

// 自定义平台：请求模板驱动的通用适配器（自建服务 / New API 中转站）
const STEP_NAME = { probe: '登录态检查', checkin: '签到', balance: '余额' };
const SAMPLE_TEMPLATE = {
  base_url: 'https://newapi.example.com',
  headers: { Authorization: 'Bearer {token}' },
  steps: {
    probe: { method: 'GET', path: '/api/user', points: 'data.quota', session: [{ path: 'code', eq: 401 }] },
    checkin: { method: 'POST', path: '/api/sign_in', body: { day: '{today}' },
      success: [{ path: 'code', eq: 0 }], already: [{ path: 'msg', contains: '已签' }], gained: 'data.award' },
    balance: { method: 'GET', path: '/api/user', points: 'data.quota' },
  },
};

function platformCard(list, err) {
  const row = p => `<div class="channel">
    <div class="row-main"><b><span data-i18n-skip>${esc(p.name)}</span><span class="chip mono" style="margin-left:6px">${esc(p.key)}</span>
      ${p.accounts ? tag('accent', p.accounts + ' 个账号') : tag('gray', '没有账号')}</b>
      <small>${p.note ? `<span data-i18n-skip>${esc(p.note)}</span> · ` : ''}${(p.steps || []).map(s => STEP_NAME[s] || s).join('、') || '没有可用步骤'}</small></div>
    <span style="display:flex;gap:6px">
      <button class="btn sm ghost" data-act="test-platform" data-arg="${esc(p.key)}">${Icon('link', 13)}测试</button>
      <button class="btn sm ghost" data-act="edit-platform" data-arg="${esc(p.key)}">${Icon('file', 13)}编辑</button>
      <button class="btn sm ghost" data-act="del-platform" data-arg="${esc(p.key)}" data-name="${esc(p.name)}">${Icon('x', 13)}删除</button></span>
  </div>`;
  return `<div class="card">
    <div class="card-h"><span class="card-title">自定义平台</span>
      <span class="card-hint">用请求模板接自建签到站、New API 中转站</span>
      <button class="btn sm primary card-h-actions" data-act="new-platform">${Icon('zap', 14)}新建平台</button></div>
    <div class="card-b">${err
      ? `${emptyBlock('自定义平台加载失败：' + err, 'alert')}
        <div class="cr-empty-actions"><button class="btn sm" type="button" data-act="go" data-arg="settings">${Icon('refresh', 12)}重试</button></div>`
      : (list.length ? list.map(row).join('') : emptyBlock('还没有自定义平台', 'link'))}
      <p class="hint">模板只允许 https，且不能指向本机或链路本地地址（内网自建服务可以）。凭据字段决定「添加账号」里要填什么，
        模板里的 <code>{字段}</code> 就从那里取值，另有 <code>{today}</code> / <code>{ts}</code> / <code>{unix}</code>。
        余额字段 <code>points</code> 可以不写，会按常见字段名（quota、balance、credits 等）自动认，配完先点「测试」核对。</p></div>
  </div>`;
}

function platformFieldRow(f = {}) {
  return `<div class="field-row" data-field-row>
    <input data-fk value="${esc(f.key || '')}" placeholder="字段名，如 token" maxlength="40" aria-label="字段名">
    <input data-fl value="${esc(f.label || '')}" placeholder="显示名称，如 accessToken" maxlength="40" aria-label="显示名称">
    <label class="check tight"><input data-fs type="checkbox"${f.secret ? ' checked' : ''}><span>密钥</span></label>
    <label class="check tight"><input data-fr type="checkbox"${f.required === false ? '' : ' checked'}><span>必填</span></label>
    <button class="btn sm ghost" type="button" data-act="pf-del-field">${Icon('x', 13)}</button>
  </div>`;
}

async function openPlatformEditor(key) {
  let p = { key: '', name: '', note: '', fields: [{ key: 'token', label: 'accessToken', secret: true, required: true }], template: SAMPLE_TEMPLATE };
  if (key) { try { p = await API.customPlatform(key); } catch (err) { return toast(err.message, 'err'); } }
  openModal(key ? `编辑自定义平台 · ${p.name}` : '新建自定义平台', `
    <div class="form-grid">
      <label class="field">平台标识<input id="pf-key" value="${esc(p.key)}" maxlength="24" ${key ? 'disabled' : ''} placeholder="小写字母开头，如 newapi"></label>
      <label class="field">显示名称<input id="pf-name" value="${esc(p.name)}" maxlength="40" placeholder="自建网关"></label>
    </div>
    <label class="field">说明<input id="pf-note" value="${esc(p.note || '')}" maxlength="200" placeholder="面板上给自己看的备注"></label>
    ${key ? '' : `<div class="section-h"><span>从 HAR 文件猜一份</span>
      <label class="btn sm ghost" style="cursor:pointer">${Icon('file', 13)}选择 HAR 文件<input id="pf-har" type="file" accept=".har,application/json" hidden></label></div>
    <p class="hint">在浏览器开发者工具的「网络」面板里操作一遍签到，右键「另存为 HAR」，再选进来：按地址认出签到 / 查余额的接口，把凭据换成占位符，填好下面的表单——过目改完再保存。文件只在本地解析，不会保存。</p>
    <div id="pf-har-notes"></div>
    <div class="section-h"><span>从本地抓包生成</span>
      <span style="display:flex;gap:6px">
        <button class="btn sm ghost" type="button" id="cap-toggle" data-act="cap-toggle">${Icon('zap', 13)}开始抓包</button>
        <button class="btn sm ghost" type="button" data-act="cap-refresh">${Icon('refresh', 13)}刷新</button>
        <button class="btn sm ghost" type="button" data-act="cap-draft">${Icon('file', 13)}生成草稿</button>
      </span></div>
    <div id="cap-box"><p class="hint">正在读取抓包代理状态…</p></div>`}
    <div class="section-h"><span>凭据字段</span>
      <button class="btn sm ghost" type="button" data-act="pf-add-field">${Icon('zap', 13)}加一个字段</button></div>
    <div id="pf-fields">${p.fields.map(platformFieldRow).join('') || platformFieldRow()}</div>
    <label class="field">请求模板（JSON）<textarea id="pf-template" class="mono-area" rows="16" spellcheck="false">${esc(JSON.stringify(p.template, null, 2))}</textarea></label>
    <div class="form-foot stick"><span class="hint">保存后在「添加账号」里就能选它；模板不合法会被拒绝并说明哪里不对。</span>
      <button class="btn primary" type="button" data-act="pf-save" data-key="${esc(key || '')}">${Icon('check', 14)}保存平台</button></div>`, true);
  if (!key) refreshCaptureBox();
}

function collectPlatformForm() {
  const fields = [...document.querySelectorAll('#pf-fields [data-field-row]')].map(row => ({
    key: row.querySelector('[data-fk]').value.trim(),
    label: row.querySelector('[data-fl]').value.trim(),
    secret: row.querySelector('[data-fs]').checked,
    required: row.querySelector('[data-fr]').checked,
  })).filter(f => f.key);
  let template;
  try { template = JSON.parse(document.querySelector('#pf-template').value); }
  catch (err) { throw new Error('请求模板不是合法 JSON：' + err.message); }
  return { key: document.querySelector('#pf-key').value.trim(), name: document.querySelector('#pf-name').value.trim(),
    note: document.querySelector('#pf-note').value.trim(), fields, template };
}

// 把后端猜好的草稿填进表单（不保存，过目后自己点保存）；草稿里只有占位符，没有凭据值
function applyPlatformDraft(d, notes) {
  if (!document.getElementById('pf-template')) return false;     // 等后端的时候弹窗被关了
  if (!document.querySelector('#pf-key').value) document.querySelector('#pf-key').value = d.key || '';
  if (!document.querySelector('#pf-name').value) document.querySelector('#pf-name').value = d.name || '';
  document.getElementById('pf-fields').innerHTML = (d.fields || []).map(platformFieldRow).join('') || platformFieldRow();
  document.querySelector('#pf-template').value = JSON.stringify(d.template, null, 2);
  if (notes) notes.innerHTML = (d.notes || []).map(n => `<p class="hint">${Icon('alert', 13)} ${esc(n)}</p>`).join('');
  return true;
}

// F08：选了 HAR 文件 → 后端猜一份草稿 → 填进这个表单（不保存，过目后自己点保存）。
// 文件内容只在这里读一次、发给本机后端；后端返回的草稿里只有占位符，没有 HAR 里的凭据值
async function importHarFile(input) {
  const file = input.files && input.files[0];
  if (!file) return;
  const notes = document.getElementById('pf-har-notes');
  try {
    if (file.size > 64 * 1024 * 1024) throw new Error('HAR 文件太大了（超过 64 MB）：在开发者工具里只保留接口请求再导出');
    let har;
    try { har = JSON.parse(await file.text()); }
    catch (err) { throw new Error('HAR 文件不是合法的 JSON：' + err.message); }
    const d = await API.importHar(har);
    if (!applyPlatformDraft(d, notes)) return;
    toast(`已按 HAR 填好表单：认出 ${(d.fields || []).length} 个凭据字段，请核对后保存`);
  } catch (err) {
    if (notes) notes.innerHTML = `<p class="hint">${Icon('alert', 13)} ${esc(err.message)}</p>`;
    toast(err.message, 'err');
  } finally { input.value = ''; }
}
// 弹窗是整块 innerHTML 画出来的，文件框用事件委托接（不写内联 onclick，CSP 不允许）
document.addEventListener('change', e => { if (e.target && e.target.id === 'pf-har') importHarFile(e.target); });

// F02 补：本地抓包代理（只监听 127.0.0.1）—— 在「新建自定义平台」弹窗里起 / 停、看抓到的请求
let _capStatus = null;

function capBoxHtml(st, flows) {
  const table = rows => `<div class="table-wrap"><table><thead><tr><th>方法</th><th>主机</th><th>路径</th><th>状态</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  if (!st.running) {
    const rows = (flows.items || []).slice(-8).reverse().map(f => `<tr>
      <td class="mono">${esc(f.method)}</td><td><span data-i18n-skip>${esc(f.host)}</span></td>
      <td class="mono" style="max-width:200px;overflow:hidden;text-overflow:ellipsis"><span data-i18n-skip>${esc(f.path)}</span></td>
      <td class="num">${f.status || '—'}</td></tr>`).join('');
    return `<p class="hint">不想手工导出 HAR 可以点「开始抓包」：代理只监听本机 127.0.0.1，抓到的内容只在内存里，停掉或清空就没了。</p>
      ${rows ? table(rows) + `<p class="hint">上次抓到的请求还有 ${flows.total} 条，可以直接点「生成草稿」。</p>` : ''}`;
  }
  const rows = (flows.items || []).slice(-8).reverse().map(f => `<tr>
    <td class="mono">${esc(f.method)}</td><td><span data-i18n-skip>${esc(f.host)}</span></td>
    <td class="mono" style="max-width:200px;overflow:hidden;text-overflow:ellipsis"><span data-i18n-skip>${esc(f.path)}</span></td>
    <td class="num">${f.status || '—'}</td></tr>`).join('');
  return `<p class="hint">代理已开在下面的地址：先下载并信任 CA 证书，再把系统或浏览器的 HTTP 代理设成这个地址，然后在浏览器里操作一遍目标平台（比如打开页面点一次签到），回来点「刷新」→「生成草稿」。静态资源和预检请求不计。</p>
    <p class="mono" data-i18n-skip>127.0.0.1:${st.port}</p>
    <div style="display:flex;gap:6px;margin:6px 0">
      <button class="btn sm ghost" type="button" data-act="cap-ca">${Icon('file', 13)}下载 CA 证书</button>
      <button class="btn sm ghost" type="button" data-act="cap-clear">${Icon('x', 13)}清空</button></div>
    ${rows ? table(rows) : ''}
    <p class="hint">已抓到 ${flows.total} 条请求（最多留最近 ${st.max_flows} 条）。</p>`;
}

async function refreshCaptureBox() {
  const box = document.getElementById('cap-box');
  if (!box) return;
  try {
    const [st, flows] = await Promise.all([API.captureStatus(), API.captureFlows(20)]);
    if (!document.getElementById('cap-box')) return;
    _capStatus = st;
    document.getElementById('cap-box').innerHTML = capBoxHtml(st, flows);
    const btn = document.getElementById('cap-toggle');
    if (btn) btn.innerHTML = st.running ? `${Icon('x', 13)}停止抓包` : `${Icon('zap', 13)}开始抓包`;
  } catch (err) { box.innerHTML = `<p class="hint">${Icon('alert', 13)} ${esc(err.message)}</p>`; }
}

async function toggleCapture(btn) {
  try {
    const st = await withLoading(btn, () => (_capStatus && _capStatus.running ? API.captureStop() : API.captureStart({})));
    _capStatus = st;
    toast(st.running ? '抓包已开始，代理地址见弹窗' : '抓包已停止');
    await refreshCaptureBox();
  } catch (err) { toast(err.message, 'err'); }
}

async function clearCapture() {
  try { const r = await API.captureClear(); toast(r.message || '已清空'); await refreshCaptureBox(); }
  catch (err) { toast(err.message, 'err'); }
}

async function downloadCaptureCa() {
  try { downloadText('aicontrol-capture-ca.pem', await API.req('/api/capture/ca.pem'), 'application/x-pem-file'); }
  catch (err) { toast(err.message, 'err'); }
}

async function draftFromCapture() {
  const notes = document.getElementById('pf-har-notes');
  try {
    const d = await API.captureDraft();
    if (!applyPlatformDraft(d, notes)) return;
    toast(`已按抓到的请求填好表单：认出 ${(d.fields || []).length} 个凭据字段，请核对后保存`);
  } catch (err) {
    if (notes) notes.innerHTML = `<p class="hint">${Icon('alert', 13)} ${esc(err.message)}</p>`;
    toast(err.message, 'err');
  }
}

async function savePlatform(btn) {
  let body;
  try { body = collectPlatformForm(); } catch (err) { return toast(err.message, 'err'); }
  const key = btn.dataset.key;
  try {
    await withLoading(btn, () => (key ? API.updatePlatform(key, body) : API.createPlatform(body)));
    toast(key ? '自定义平台已保存' : '自定义平台已创建');
    closeModal();
    // 新建 / 改名后平台目录变了：先重新取，「添加账号」的下拉和「平台支持」才跟得上
    await getPlatforms(true);
    render(current);
  } catch (err) { toast(err.message, 'err'); }
}

async function openPlatformTest(key) {
  let p;
  try { p = await API.customPlatform(key); } catch (err) { return toast(err.message, 'err'); }
  const inputs = (p.fields || []).map(f => `<label class="field"><span data-i18n-skip>${esc(f.label || f.key)}</span>
    <input data-cred="${esc(f.key)}" type="${f.secret ? 'password' : 'text'}" autocomplete="off"></label>`).join('');
  openModal(`测试模板 · ${p.name}`, `
    <p class="hint">填一份凭据，按模板试跑一遍。签到只查不做——不会真的领取。</p>
    <div class="form-grid">${inputs}</div>
    <div id="pf-result"></div>
    <div class="form-foot stick"><span class="hint">请求会真的发到你填的地址，请确认那是你自己的服务。</span>
      <button class="btn primary" data-act="run-platform-test" data-arg="${esc(key)}">${Icon('link', 14)}开始测试</button></div>`);
}

async function runPlatformTest(btn) {
  const cred = {};
  document.querySelectorAll('#modal-root [data-cred]').forEach(el => { if (el.value.trim()) cred[el.dataset.cred] = el.value.trim(); });
  if (!Object.keys(cred).length) return toast('先填一份凭据', 'err');
  const box = document.getElementById('pf-result');
  box.innerHTML = '<p class="hint">正在按模板发请求…</p>';
  try {
    const r = await withLoading(btn, () => API.testPlatform(btn.dataset.arg, { credential: JSON.stringify(cred), action: 'all' }));
    box.innerHTML = `<div class="section-h"><span>结果</span></div>` + Object.entries(r.data.steps).map(([step, out]) => `
      <div class="channel"><div class="row-main"><b>${STEP_NAME[step] || step}${tag(out.result === 'unsupported' ? 'gray' : out.result, out.result)}</b>
        <small>${esc(out.message || '')}${out.points != null ? ` · 余额 ${out.points}` : ''}${out.gained ? ` · 到账 ${out.gained}` : ''}</small></div></div>`).join('')
      + `<p class="hint">${esc(r.message)}</p>`;
  } catch (err) { box.innerHTML = `<p class="hint">${Icon('alert', 14)} ${esc(err.message)}</p>`; }
}

// 备份：口令加密的账号 / 设置 / 自定义平台快照，可在另一台机器还原
let _backupFile = null;
let _autoBackups = null;
// 第四轮：设置页四块接口失败要区分「确实为空」与「加载失败」，失败原因记在这里给卡片用
const _settingsErrs = { proxies: '', custom: '', autoBackup: '', sync: '' };

function autoBackupBox() {
  const info = _autoBackups || { files: [], keep: 14, days: 14, max_mb: 2048, dir: '', time: '' };
  const rows = (info.files || []).map(f => `<tr>
      <td><b>${esc(f.filename)}</b></td>
      <td class="num muted">${f.size ? (f.size / 1024).toFixed(1) + ' KB' : '—'}</td>
      <td style="text-align:right"><button class="btn sm ghost" data-act="restore-auto-backup" data-arg="${esc(f.filename)}">${Icon('refresh', 12)}还原</button></td>
    </tr>`).join('');
  return `<div class="section-h"><span>定时自动备份</span></div>
    <p class="hint">每天在这个时间用本机密钥把账号、设置与自定义平台备份到备份目录里，按「份数 / 天数 / 总体积」三条上限先删最旧的（最新一份永远留着）；不填时间就是关闭。保留份数可设 3–90（默认 14），改了只影响之后的清理，已经生成的备份不会被当场删。删之前会先校验是不是本工具生成的 v2 备份，手工放进目录的文件、auto-safety-* 安全快照与历史 .db.bak-* 一律不碰，正在被演练 / 还原引用的那份也跳过。自动备份只用于本机还原，换机器请用上面的口令备份。</p>
    <div class="form-grid">
      <label class="field">每天备份时间<input id="auto-backup-time" type="time" value="${esc(info.time || '')}"></label>
      <label class="field">每天演练时间<input id="backup-drill-time" type="time" value="${esc(info.drill_time || '')}"></label>
      <label class="field">最多保留份数（3–90，默认 14）<input id="auto-backup-keep" type="number" min="3" max="90" step="1" value="${info.keep || 14}"></label>
      <label class="field">最多保留天数<input id="auto-backup-days" type="number" min="1" max="3650" step="1" value="${info.days || 14}"></label>
      <label class="field">总体积上限（MB）<input id="auto-backup-max-mb" type="number" min="0" max="102400" step="64" value="${info.max_mb == null ? 2048 : info.max_mb}"></label>
      <label class="field">备份目录（留空 = 数据目录/backups）<input id="auto-backup-dir" type="text" value="${esc(info.dir || '')}" placeholder="留空用默认目录"></label>
    </div>
    <div class="form-foot" style="margin-top:8px"><span class="hint">${_settingsErrs.autoBackup
      ? '自动备份列表加载失败：' + esc(_settingsErrs.autoBackup)
      : (info.files && info.files.length ? `已有 ${info.files.length} 份自动备份` : '还没有自动备份')}</span>
      <span style="display:flex;gap:8px">${_settingsErrs.autoBackup
        ? `<button class="btn sm" type="button" data-act="go" data-arg="settings">${Icon('refresh', 13)}重试</button>` : ''}<button class="btn sm" data-act="save-auto-backup">${Icon('check', 13)}保存设置</button>
        <button class="btn sm" data-act="run-auto-backup">${Icon('send', 13)}立即备份</button></span></div>
    ${occupancyBox(info)}
    ${rows ? `<div class="table-wrap" style="margin-top:10px"><table>
      <thead><tr><th>自动备份文件</th><th>大小</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>` : ''}`;
}

// 备份占用卡片（2026-12-29）：总数 / 总占用 / 最老最新 + 按「自动备份 / 手工文件 / 安全快照」分组的数量与体积。
// 数据来自 /api/backup/auto 的 data.occupancy（与备份列表同一个响应，不另发一次请求）；
// 分组口径由后端给出（deletable 标记哪一类会被清理），前端不自己判断文件名。
function occupancyBox(info) {
  const occ = info && info.occupancy;
  if (!occ) return '';
  const g = occ.groups || {};
  const groups = ['auto', 'manual', 'safety'].map(k => g[k]).filter(Boolean);
  const cell = item => `<tr>
      <td><b>${esc(item.name || item.key)}</b> ${item.deletable ? tag('ok', '按份数清理') : tag('gray', '不清理')}</td>
      <td class="num">${fmtInt(item.count)} 份</td>
      <td class="num muted">${fmtBytes(item.bytes)}</td>
      <td class="muted">${item.oldest_at ? esc(fmtDT(item.oldest_at)) : '—'}</td>
      <td class="muted">${item.newest_at ? esc(fmtDT(item.newest_at)) : '—'}</td>
    </tr>`;
  const est = occ.keep_estimate || {};
  const legacy = occ.legacy || {};
  return `<div class="section-h" style="margin-top:14px"><span>备份占用</span></div>
    <div class="form-grid">
      <label class="field">备份总数<div class="mono">${fmtInt(occ.count)} 个文件</div></label>
      <label class="field">备份总占用<div class="mono">${fmtBytes(occ.bytes)}（${fmtInt(occ.bytes)} 字节）</div></label>
      <label class="field">最老一份<div class="mono">${occ.oldest_at ? esc(fmtDT(occ.oldest_at)) : '—'}</div></label>
      <label class="field">最新一份<div class="mono">${occ.newest_at ? esc(fmtDT(occ.newest_at)) : '—'}</div></label>
    </div>
    <p class="hint">保留 ${fmtInt(est.keep)} 份 ≈ ${fmtBytes(est.bytes)}${est.count ? `（按现在 ${fmtInt(est.count)} 份自动备份平均 ${fmtNum(est.avg_mb)} MB/份 估）` : '（还没有自动备份，暂时估不出体积）'}；目录 <span class="mono">${esc(occ.dir || '')}</span></p>
    <div class="table-wrap"><table>
      <thead><tr><th>类型</th><th>份数</th><th>体积</th><th>最老</th><th>最新</th></tr></thead>
      <tbody>${groups.map(cell).join('')}</tbody></table></div>
    ${legacy.count ? `<p class="hint">数据目录下另有 ${fmtInt(legacy.count)} 份 *.bak-* 历史备份，占 ${fmtBytes(legacy.bytes)}：不在备份目录里，保留策略不会动它们（只在这里让人看见还占多少盘）。</p>` : ''}`;
}

// F104 云端同步：把口令加密的备份传到自己的 WebDAV / S3 兼容对象存储，另一台设备填同样的地址和同步口令就能列出并还原。
// 配置随页面加载；云端文件列表要连远端，只在点「刷新列表」或同步之后才取。
let _syncConfig = null;
let _syncFiles = null;

function syncSecret(id, label, isSet) {
  // 密钥不回显：留空表示不修改，填了就覆盖
  return `<div class="field">
    <div class="field-label"><span>${esc(label)}</span>${isSet ? tag('ok', '已设置') : ''}</div>
    <div class="secret-wrap"><input id="${id}" type="password" autocomplete="new-password" placeholder="${isSet ? '留空保持不变' : ''}"></div>
  </div>`;
}

function syncBox() {
  const c = _syncConfig || {};
  const backend = c.backend === 's3' ? 's3' : 'webdav';
  const rows = (_syncFiles || []).map(f => `<tr>
      <td><b>${esc(f.filename)}</b></td>
      <td class="num muted">${f.size ? (f.size / 1024).toFixed(1) + ' KB' : '—'}</td>
      <td style="text-align:right"><button class="btn sm ghost" data-act="restore-sync" data-arg="${esc(f.filename)}">${Icon('refresh', 12)}还原</button></td>
    </tr>`).join('');
  const last = c.last_at
    ? `上次同步：<span${fmtRelTitle(c.last_at)}>${esc(fmtRel(c.last_at))}</span> · ${esc(c.last_result || '')}`
    : '还没有同步过';
  return `<div class="section-h"><span>云端同步（WebDAV / S3）</span></div>
    ${_settingsErrs.sync ? `${emptyBlock('云端同步配置加载失败：' + _settingsErrs.sync, 'alert')}
      <div class="cr-empty-actions"><button class="btn sm" type="button" data-act="go" data-arg="settings">${Icon('refresh', 12)}重试</button></div>` : ''}
    <p class="hint">每天自动备份之后，再把一份口令加密的备份上传到自己的 WebDAV 目录或 S3 兼容对象存储（AWS S3 / Cloudflare R2 / MinIO / 阿里云 OSS）。换一台设备填同样的地址和同步口令，就能在下面列出云端的备份并还原。只动自己上传的 aicontrol-sync- 开头的文件，别的东西不读不删。</p>
    <div class="form-grid">
      <label class="field">同步后端<select id="sync-backend">
        <option value="webdav"${backend === 'webdav' ? ' selected' : ''}>WebDAV（网盘 / NAS）</option>
        <option value="s3"${backend === 's3' ? ' selected' : ''}>S3 兼容对象存储（AWS S3 / Cloudflare R2 / MinIO / 阿里云 OSS）</option></select></label>
      ${syncSecret('sync-passphrase', '同步口令（加密云端备份，换设备还原时要用）', c.passphrase_set)}
      <label class="field">云端保留最近几份<input id="sync-keep" type="number" min="1" max="60" step="1" value="${c.keep || 10}"></label>
    </div>
    <div class="form-grid" data-sync-pane="webdav"${backend === 's3' ? ' hidden' : ''}>
      <label class="field">WebDAV 目录地址<input id="sync-url" value="${esc(c.url || '')}" placeholder="https://dav.example.com/dav/aicontrol/" autocomplete="off"></label>
      <label class="field">WebDAV 账号（没有就留空）<input id="sync-username" value="${esc(c.username || '')}" autocomplete="off"></label>
      ${syncSecret('sync-password', 'WebDAV 密码', c.password_set)}
    </div>
    <div class="form-grid" data-sync-pane="s3"${backend === 's3' ? '' : ' hidden'}>
      <label class="field">S3 端点地址<input id="s3-endpoint" value="${esc(c.endpoint || '')}" placeholder="https://s3.us-east-1.amazonaws.com" autocomplete="off"></label>
      <label class="field">存储桶（Bucket）<input id="s3-bucket" value="${esc(c.bucket || '')}" placeholder="my-bucket" autocomplete="off"></label>
      <label class="field">区域（Region）<input id="s3-region" value="${esc(c.region || 'us-east-1')}" placeholder="us-east-1" autocomplete="off"></label>
      <label class="field">对象前缀（可选）<input id="s3-prefix" value="${esc(c.prefix || '')}" placeholder="aicontrol/" autocomplete="off"></label>
      <label class="field">Access Key<input id="s3-access-key" value="${esc(c.access_key || '')}" autocomplete="off"></label>
      ${syncSecret('s3-secret-key', 'Secret Key', c.secret_key_set)}
      <label class="check"><input type="checkbox" id="s3-path-style"${c.path_style !== false ? ' checked' : ''}><span>路径风格（Path-style：MinIO / R2 勾上；AWS 新桶可取消改虚拟主机风格）</span></label>
    </div>
    <div class="form-foot" style="margin-top:8px"><span class="hint">${last}</span>
      <span style="display:flex;gap:12px;align-items:center;flex-wrap:wrap">
        <label class="check"><input type="checkbox" id="sync-enabled"${c.enabled ? ' checked' : ''}><span>开启定时同步</span></label>
        <label class="check"><input type="checkbox" id="sync-include-credentials"${c.include_credentials !== false ? ' checked' : ''}><span>备份包含凭据</span></label>
        <button class="btn sm" data-act="save-sync">保存</button>
        <button class="btn sm" data-act="test-sync">测试连接</button>
        <button class="btn sm" data-act="run-sync">立即同步</button>
        <button class="btn sm ghost" data-act="sync-list">刷新列表</button></span></div>
    ${c.enabled && c.problem ? `<p class="hint">${Icon('alert', 14)} ${esc(c.problem)}</p>` : ''}
    ${c.enabled && !c.auto_backup_time ? `<p class="hint">定时同步跟着上面的自动备份时间走：先在那里填好每天备份时间。</p>` : ''}
    ${_syncFiles ? (_syncFiles.length ? `<div class="table-wrap" style="margin-top:10px"><table>
      <thead><tr><th>云端备份</th><th>大小</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>
      <label class="check" style="margin-top:8px"><input type="checkbox" id="sync-replace"><span>还原时覆盖本机</span></label>`
      : `<p class="hint" style="margin-top:8px">云端目录里还没有同步备份。</p>`) : ''}`;
}

// 「云端同步」卡片里的表单值：后端、地址 / 端点 / 桶，以及填了的密码 / 密钥 / 同步口令（留空 = 沿用已保存的，不传）
function syncForm() {
  const val = id => (document.getElementById(id)?.value || '').trim();
  const body = { sync_backend: val('sync-backend') || 'webdav',
    sync_url: val('sync-url'), sync_username: val('sync-username'),
    s3_endpoint: val('s3-endpoint'), s3_bucket: val('s3-bucket'), s3_region: val('s3-region'),
    s3_prefix: val('s3-prefix'), s3_access_key: val('s3-access-key'),
    s3_path_style: document.getElementById('s3-path-style')?.checked !== false };
  for (const [id, key] of [['sync-password', 'sync_password'], ['sync-passphrase', 'sync_passphrase'],
                           ['s3-secret-key', 's3_secret_key']]) {
    if (val(id)) body[key] = val(id);
  }
  return body;
}

// 切换「同步后端」：WebDAV / S3 两组输入框互换显示（不整页重绘，页面里已填的值保留）
document.addEventListener('change', e => {
  if (!e.target || e.target.id !== 'sync-backend') return;
  const s3 = e.target.value === 's3';
  document.querySelectorAll('[data-sync-pane]').forEach(pane => {
    pane.hidden = (pane.dataset.syncPane === 's3') !== s3;
  });
});

async function loadSyncFiles() {
  _syncFiles = (await API.syncList()).data.files;
}

// 这两块（定时自动备份 / 云端同步）的接口都是管理员接口：多用户下的普通用户不显示，判定写在下面两行模板表达式里。
// 提醒后人别在模板里写行内 `//` 注释——那是模板字符串的正文，会原样渲染到页面上（2026-12-29 修）。
function backupCard() {
  return `<div class="card">
    <div class="card-h"><span class="card-title">备份与迁移</span><span class="card-hint">账号凭据 + 通知设置 + 自定义平台 + 网关 Key / 模型路由</span> <span class="chip mono">v2 · SHA-256</span></div>
    <div class="card-b">
      <p class="hint"><span>签到记录</span> + <span>任务</span> <span class="mono">· v2 · 8+1 tables · zlib · SHA-256</span></p>
      ${AUTH.mode === 'multi' && !isAdmin() ? '' : autoBackupBox()}
      ${AUTH.mode === 'multi' && !isAdmin() ? '' : syncBox()}
      <div class="section-h"><span>口令备份（跨机器搬运）</span></div>
      <label class="field" style="max-width:340px">备份口令<input id="bk-pass" type="password" autocomplete="new-password" placeholder="导出和导入要用同一个口令"></label>
      <label class="check" style="margin-top:10px"><input type="checkbox" id="bk-include-cred" checked>
        <span><b>包含账号凭据与通知密钥</b><small>取消勾选只导出账号元数据（平台 / 别名 / 状态）、非密钥类设置与自定义平台，不含任何 token / Cookie / Webhook 地址 / 密码；文件仍用口令加密，还原后账号要重新填写凭据。网关 Key 里只有哈希，但取消勾选后会按「禁用」带过去，还原后要逐个重新启用</small></span></label>
      <div class="form-foot" style="margin-top:12px"><span class="hint">口令只用来派生密钥（PBKDF2-SHA256 + 随机盐），文件里不存口令；忘了口令这份备份就再也打不开。点导出后先显示导出预览，确认后才落盘。</span>
        <button class="btn" data-act="export-backup">${Icon('send', 14)}导出备份文件</button></div>
      <div class="section-h"><span>导入还原</span></div>
      <label class="field" style="max-width:420px">备份文件<input id="bk-file" type="file" accept="application/json,.json"></label>
      <div class="check-grid">
        <label class="check"><input type="radio" name="bk-mode" value="merge" checked><span><b>只补本机没有的</b><small>同名账号、已有设置、同一把网关 Key 保留本机版本</small></span></label>
        <label class="check"><input type="radio" name="bk-mode" value="replace"><span><b>覆盖还原</b><small>先清空本机账号、设置、自定义平台与网关 Key</small></span></label>
      </div>
      <p class="hint"><span>覆盖还原</span> <span class="mono">→</span> <span>历史快照</span> <span class="mono">auto-safety-* × 20 · atomic tx · v1 keep uncarried</span></p>
      <div id="bk-preview"></div>
      <div class="form-foot"><span class="hint" id="bk-file-hint">${_backupFile ? '已选文件：' + esc(_backupFile.name || '备份文件') : '还没选文件。'}</span>
        <span style="display:flex;gap:8px"><button class="btn" data-act="preview-backup">先看内容</button>
          <button class="btn primary" data-act="import-backup">${Icon('refresh', 14)}导入还原</button></span></div>
    </div>
  </div>`;
}

// F77 外观偏好：主题色 / 界面密度 / 字体大小（localStorage 持久化，只影响当前浏览器）
const APPEARANCE_ACCENTS = [['indigo', '默认蓝', '#4f6bf5'], ['emerald', '翡翠绿', '#0f9f6e'],
  ['amber', '琥珀橙', '#d97706'], ['rose', '玫红', '#e0457b'], ['violet', '紫罗兰', '#7357d6']];
const APPEARANCE_DENSITIES = [['comfortable', '舒适'], ['compact', '紧凑']];
const APPEARANCE_FONTS = [['small', '小'], ['normal', '标准'], ['large', '大']];
// F79 界面语言：auto 跟随浏览器；选项文字两种语言都写上，免得切过去之后找不到怎么切回来
const I18N_LANGS = [['auto', '跟随浏览器 / Auto'], ['zh', '简体中文'], ['en', 'English']];

function appearanceCard() {
  const cur = currentAppearance();
  const chip = (key, value, label, extra = '') => `<button class="chip chip-btn${cur[key] === value ? ' active' : ''}"
    type="button" data-act="set-appearance" data-key="${key}" data-value="${value}">${extra}${esc(label)}</button>`;
  return `<div class="card">
    <div class="card-h"><span class="card-title">外观</span>
      <span class="card-hint">主题色 / 界面密度 / 字体大小 · 只存在这台设备的浏览器里，点一下立即生效</span></div>
    <div class="card-b">
      <div class="section-h"><span>主题色</span><span class="card-hint">浅色 / 深色主题各有适配</span></div>
      <div class="pills">${APPEARANCE_ACCENTS.map(([key, name, color]) => chip('accent', key, name,
        `<i style="display:inline-block;width:9px;height:9px;border-radius:50%;background:${color};margin-right:5px"></i>`)).join('')}</div>
      <div class="section-h" style="margin-top:16px"><span>界面密度</span><span class="card-hint">紧凑会压缩内容间距、卡片内边距与表格行高</span></div>
      <div class="pills">${APPEARANCE_DENSITIES.map(([key, name]) => chip('density', key, name)).join('')}</div>
      <div class="section-h" style="margin-top:16px"><span>字体大小</span><span class="card-hint">整页等比缩放（小 94% / 标准 / 大 108%）</span></div>
      <div class="pills">${APPEARANCE_FONTS.map(([key, name]) => chip('font', key, name)).join('')}</div>
      <div class="section-h" style="margin-top:16px"><span>语言 / Language</span><span class="card-hint">界面语言：默认跟随浏览器，只存在这台设备</span></div>
      <div class="pills">${I18N_LANGS.map(([key, name]) => `<button class="chip chip-btn${I18N.stored() === key ? ' active' : ''}"
        type="button" data-act="set-lang" data-value="${key}" data-i18n-skip>${esc(name)}</button>`).join('')}</div>
      <div class="section-h" style="margin-top:16px"><span>首页卡片</span><span class="card-hint">点一下显示 / 隐藏总览页的对应卡片，箭头调整先后（只存在这台设备）</span></div>
      <div class="pills" id="dash-pills">${dashCardsListHtml().pills}</div>
      <div class="hint" style="margin-top:10px">显示顺序（从上到下）</div>
      <div class="dash-order" id="dash-order">${dashCardsListHtml().order}</div>
    </div>
  </div>`;
}

// F78 首页卡片的开关与排序：开关跟着显示顺序排；排序列表两端的方向键不可点
function dashCardsListHtml() {
  const name = key => (DASH_CARDS.find(([k]) => k === key) || [, key])[1];
  const order = dashCardOrder();
  const arrow = (key, dir, label, off) => `<button type="button" class="btn sm ghost" data-act="dash-card-move" data-arg="${key}"
    data-dir="${dir}" aria-label="${label}${name(key)}" title="${label}${name(key)}"${off ? ' disabled' : ''}>${dir === 'up' ? '↑' : '↓'}</button>`;
  return {
    pills: order.map(key => `<button class="chip chip-btn${dashCardVisible(key) ? ' active' : ''}" type="button"
      data-act="toggle-dash-card" data-arg="${key}">${esc(name(key))}</button>`).join(''),
    order: order.map((key, i) => `<span class="dash-order-item${dashCardVisible(key) ? '' : ' off'}">${i + 1}. ${esc(name(key))}
      ${arrow(key, 'up', '上移', i === 0)}${arrow(key, 'down', '下移', i === order.length - 1)}</span>`).join(''),
  };
}

function syncDashCards() {
  const parts = dashCardsListHtml();
  const pills = document.getElementById('dash-pills'), order = document.getElementById('dash-order');
  if (pills) pills.innerHTML = parts.pills;
  if (order) order.innerHTML = parts.order;
}

// F88 诊断包：doctor 自检报告 + 脱敏配置快照 + 数据统计 + 健康快照打成一个 zip
function diagCard() {
  return `<div class="card">
    <div class="card-h"><span class="card-title">诊断包</span>
      <span class="card-hint">排障用 zip：doctor 自检报告 + 脱敏配置快照 + 数据表统计 + 聚合健康快照</span></div>
    <div class="card-b">
      <p class="hint">只读导出，不改任何数据。账号凭据、通知密码 / Webhook 地址、网关 Key 明文与前缀、会话令牌都不会打进包里（邮箱会打码）；多用户模式下仅管理员可以导出，把 zip 外传前仍请自行确认内容。</p>
      <div class="form-foot"><span class="hint">文件名形如 aicontrol-diagnostics-YYYYMMDD-HHMMSS.zip</span>
        <button class="btn" type="button" data-act="export-diagnostics">${Icon('file', 14)}导出诊断包</button></div>
    </div>
  </div>`;
}

function backupSummary(info) {
  const credNote = info.includes_credentials === false
    ? '不含凭据'
    : `含凭据${info.accounts_with_credentials ? '（' + info.accounts_with_credentials + ' 个）' : ''}`;
  const verNote = info.legacy_format
    ? 'v1 · legacy (keep history)'
    : 'v2 · manifest' + (info.manifest_verified ? ' · SHA-256 OK' : '');
  const histHtml = info.history_included && info.history_tables
    ? `<p class="hint mono">tables: ${Object.entries(info.history_tables).map(([k, n]) => esc(k) + '=' + n).join(' · ')}</p>`
    : (info.history_note ? `<p class="hint">${esc(info.history_note)}</p>` : '');
  return `<div class="backup-nums">
    <span>格式<b class="sm">${esc(verNote)}</b><small>v${esc(String(info.version ?? ''))}</small></span>
    <span>账号<b>${info.accounts}</b><small>新增 ${info.accounts_new} · 同名 ${info.accounts_same} · ${credNote}</small></span>
    <span>设置<b>${info.settings}</b><small>本机没有的 ${info.settings_new}</small></span>
    <span>自定义平台<b>${info.custom_platforms}</b><small>新增 ${info.custom_platforms_new}</small></span>
    <span>网关 Key<b>${info.gateway_keys ?? 0}</b><small>新增 ${info.gateway_keys_new ?? 0} · 模型路由 ${info.gateway_routes ?? 0} 条 · 网关设置 ${info.gateway_settings ?? 0} 项</small></span>
    <span>池成员<b>${info.pool_members ?? 0}</b><small>子 Key 的账号白名单 · 对不上账号 ${info.pool_members_unmatched ?? 0}</small></span>
    <span>导出时间<b class="sm">${esc(fmtDT(info.created_at))}</b>
      <small>${info.missing_platforms.length ? '缺平台：' + info.missing_platforms.join('、') : '平台齐全'}</small></span>
  </div>${info.includes_credentials === false ? `<p class="hint">${Icon('alert', 14)} 这份备份不含账号凭据（也没有通知密钥）：还原后这些账号要重新填写凭据。${info.gateway_keys ? '网关 Key 按禁用状态还原，确认无误后在网关页逐个重新启用。' : ''}</p>` : ''}${info.pool_members_unmatched ? `<p class="hint">${Icon('alert', 14)} 有 ${info.pool_members_unmatched} 条 Key 的账号白名单在备份里对不上账号（账号不在备份里，或缺平台 / 别名），还原时会跳过这几条。</p>` : ''}${info.unreadable_credentials ? `<p class="hint">${Icon('alert', 14)} 有 ${info.unreadable_credentials} 个账号的凭据在导出的机器上就解不开（多半是数据目录换过机器、没带上 .secret.key），还原后这些账号要重新填写凭据。</p>` : ''}` + histHtml;
}

// ---------------------------------------------------------------- 桌面能力（通道层）
// 宿主能力矩阵：这台设备支持哪些通道、各客户端检没检出、WorkBuddy 密钥是否就绪。
// 安卓上没有桌面客户端，后端回的矩阵全是"不支持"，整张卡片不显示
const FORM_NAME = { desktop: '桌面安装包', browser: '浏览器模式', android: '安卓 App' };
const OS_NAME = { win32: 'Windows', darwin: 'macOS', linux: 'Linux' };
// 只属于安卓的能力（应用内登录页，F100）：这张卡片在安卓上本来就不显示，别处在桌面端报"不支持"
const ANDROID_ONLY = new Set(['login_webview']);

function capabilityRow(key, caps) {
  const meta = caps.labels[key];
  const state = meta.later ? tag('gray', '后续版本') : caps.capabilities[key] ? tag('ok', '可用') : tag('none', '这台设备不支持');
  return `<div class="channel"><div class="row-main"><b>${esc(meta.name)}${state}</b><small>${esc(meta.hint)}</small></div></div>`;
}

function clientState(c) {
  if (!c.supported) return tag('none', '这台设备不支持');
  if (!c.installed) return tag('gray', '未安装');
  if (c.listening) return tag('ok', '调试端口已开');
  return c.running ? tag('orange', '运行中 · 没开调试端口') : tag('accent', '已安装');
}

function desktopCard(caps) {
  if (!caps || caps.host.android || (AUTH.mode === 'multi' && !isAdmin())) return '';
  const h = caps.host, key = caps.workbuddy_key;
  const where = `${FORM_NAME[h.form] || h.form} · ${OS_NAME[h.os] || h.os}${caps.capabilities.gui ? (h.interactive ? ' · 桌面已解锁' : ' · 桌面未解锁') : ''}`;
  const flags = Object.entries(caps.flag_info).map(([name, info]) => `
    <label class="check"><input type="checkbox" data-cap-flag="${name}"${caps.flags[name] ? ' checked' : ''}>
      <span><b>${esc(info.name)}</b><small>${esc(info.hint)}</small></span></label>`).join('');
  // F106 开机自启：只有桌面安装包（壳传了 --shell-exe）才有
  const auto = caps.autostart || {};
  const autoBox = auto.available ? `
    <div class="section-h" style="margin-top:18px"><span>开机自启</span>
      <span class="card-hint">登录系统后自动启动 aiControl 桌面壳</span></div>
    <label class="check"><input type="checkbox" data-cap-flag="autostart"${auto.enabled ? ' checked' : ''}>
      <span><b>开机自动启动 aiControl</b><small>只写当前用户的启动项（不需要管理员权限）；取消勾选即删掉这一项</small></span></label>` : '';
  const clients = caps.clients.length ? caps.clients.map(c => `<div class="channel">
      <div class="row-main"><b>${esc(c.name)}${c.version ? `<span class="chip mono" style="margin-left:6px">${esc(c.version)}</span>` : ''}
        ${clientState(c)}${c.verified ? '' : tag('orange', '未用真实客户端核对')}</b>
      <small>${esc(I18N.lang === 'en' ? (c.note_en || c.note || '') : (c.note || ''))}${c.exe ? ` · ${esc(c.exe)}` : ''}</small></div></div>`).join('')
    : emptyBlock('还没有可接管的客户端配置', 'link');
  const keyBox = !caps.capabilities.process_keys ? '' : `
    <div class="section-h"><span>WorkBuddy 密钥</span><span class="card-hint">客户端 5.6.2 起登录态是加密信封，导入前要先取得客户端内嵌的密钥</span></div>
    <div class="backup-nums">
      <span>本机缓存<b>${key.cached ? '已就绪' : '没有'}</b>
        <small>${key.cached ? `${esc(key.source)} · ${esc(fmtDT(key.saved_at))}` : '获取后经 Windows DPAPI 加密存在本机，换机器或换系统用户失效'}</small></span>
      <span>本机登录态<b>${key.login_states.encrypted} 份加密</b>
        <small>${key.envelope_key_ids.length ? 'keyId ' + esc(key.envelope_key_ids.join('、')) : '没有加密的登录态'}${key.login_states.plain ? ` · ${key.login_states.plain} 份明文` : ''}</small></span>
      <span>状态<b>${key.needed ? tag('orange', '需要获取') : key.matches ? tag('ok', '对得上') : tag('none', '—')}</b>
        <small>${!key.client_installed ? '没装 WorkBuddy 客户端' : key.client_running ? '客户端正在运行：走内存扫描' : '客户端没在运行：走 --inspect（会临时启动一次）'}</small></span>
    </div>
    <div class="local-import">
      <label class="field" style="margin:0;min-width:280px">获取方式<select id="key-channel">
        <option value="auto">自动（按客户端是否在运行选）</option>
        <option value="memory">内存扫描（客户端在运行时）</option>
        <option value="inspect">--inspect（客户端没在运行时）</option></select></label>
      <button class="btn primary" data-act="get-key">${Icon('zap', 14)}获取密钥</button>
      ${key.on_disk ? `<button class="btn" data-act="clear-key">清除缓存</button>` : ''}
      <span class="hint">会读取客户端进程的内存，或临时把客户端带调试口启动一次：只读，不改客户端的任何文件。杀毒软件可能对此提示，需要时把 aiControl 加进白名单。</span>
      <div class="scan-result" id="key-log"></div>
    </div>`;
  const rpcBox = !caps.capabilities.rpc ? '' : `
    <div class="section-h"><span>客户端代发自检</span><span class="card-hint">${esc(caps.rpc.message)}</span></div>
    <div class="local-import"><button class="btn" data-act="rpc-test">${Icon('link', 14)}让客户端查一次签到状态</button>
      <span class="hint">只握手并做一次只读查询，不签到。要账号的「签到通道」选了「客户端代发」才会用它签到，并且要求 WorkBuddy 客户端一直在运行。</span>
      <div class="scan-result" id="rpc-log"></div></div>`;
  const guiBox = !caps.capabilities.gui ? '' : `
    <div class="section-h"><span>界面点击校准</span><span class="card-hint">给没有调试端口的界面定坐标；比例按窗口客户区算，换分辨率和缩放不用改</span></div>
    <div class="local-import">
      <input id="gui-title" placeholder="窗口标题关键字" style="max-width:200px" aria-label="窗口标题关键字">
      <button class="btn" data-act="gui-refresh">${Icon('refresh', 14)}刷新窗口列表</button>
      <select id="gui-window" style="min-width:260px;max-width:100%"><option value="">先刷新窗口列表</option></select>
      <label class="field" style="margin:0;max-width:104px">X 比例<input id="gui-x" type="number" min="0" max="1" step="0.05" value="0.5"></label>
      <label class="field" style="margin:0;max-width:104px">Y 比例<input id="gui-y" type="number" min="0" max="1" step="0.05" value="0.5"></label>
      <label class="check tight"><input id="gui-activate" type="checkbox"><span>先置前，用真实鼠标点</span></label>
      <button class="btn primary" data-act="gui-click">${Icon('search', 14)}点击并截图</button>
      <span class="hint">默认只把鼠标消息投给选中的窗口，不动你当前的焦点；勾上「置前」会抢焦点。这一期还没有客户端走界面点击，这里是校准工具。</span>
      <div class="scan-result" id="gui-shot"></div>
    </div>`;
  return `<div class="card">
    <div class="card-h"><span class="card-title">桌面能力</span><span class="card-hint">${esc(where)}</span></div>
    <div class="card-b">
      <p class="hint">除 HTTP 接口外的能力都依赖这台电脑上的客户端或系统接口。账号可以在「账号详情」里指定签到通道；这里的两个开关决定什么时候自动改走客户端。</p>
      <div class="check-grid">${Object.keys(caps.labels).filter(key => !ANDROID_ONLY.has(key)).map(key => capabilityRow(key, caps)).join('')}</div>
      <div class="section-h" style="margin-top:18px"><span>通道开关</span></div>
      <div class="check-grid">${flags}</div>
      ${autoBox}
      <div class="section-h" style="margin-top:18px"><span>可接管的客户端</span>
        <span class="card-hint">定位配置在 app/channels/specs/，客户端改版后可在数据目录的 channel-clients/ 里覆盖</span></div>
      ${clients}
      ${keyBox}${rpcBox}${guiBox}
    </div>
  </div>`;
}

// F87 存储占用与清理：数据目录按用途拆分的占用 + 一键清理过期数据
function storageCard(info) {
  const total = Math.max(1, info.total_bytes);
  const rows = info.parts.map(p => `<div class="channel">
      <div class="row-main"><b>${esc(p.name)}</b><small>${esc(p.hint || '')}${p.files ? ' · ' + p.files + ' 个文件' : ''}</small></div>
      <span class="num" style="margin-left:auto">${fmtBytes(p.bytes)}</span>
      <span class="muted num" style="width:46px;text-align:right">${p.bytes ? Math.round(p.bytes / total * 100) + '%' : '—'}</span>
    </div>`).join('');
  return `<div class="card">
    <div class="card-h"><span class="card-title">存储占用与清理</span>
      <span class="card-hint">数据目录 ${esc(info.data_dir)} · 合计 ${fmtBytes(info.total_bytes)}</span></div>
    <div class="card-b">${rows}
      <p class="hint">「立即清理」会彻底删除：回收站里超过 30 天的账号、7 天前的留证截图、90 天前的网关用量、超出保留份数的自动备份。账号、设置与手动放进 backups/ 的文件不受影响。</p>
      <div class="form-foot"><span class="hint">占用为打开本页时的实时统计。</span>
        <button class="btn" type="button" data-act="cleanup-storage">${Icon('refresh', 14)}立即清理过期数据</button></div>
    </div>
  </div>`;
}

async function pageSettings() {
  const [cfg, notes, catalog, , custom, caps, storageInfo, proxies] = await Promise.all([
    API.notifyConfig(), API.notifications(_noteFilter), getActions(true), getPlatforms(),
    API.customPlatforms().then(list => { _settingsErrs.custom = ''; return list; })
      .catch(err => { _settingsErrs.custom = err.message || '加载失败'; return []; }),
    // 旧后端没有这个接口：没有桌面能力卡片也不影响这一页的其他部分
    // 能力探测、存储占用、定时自动备份、云端同步的接口多用户下仅管理员：普通用户不去请求（对应的卡片本来就不显示）
    canUseAdminApi() ? API.capabilities().catch(() => null) : null,
    canUseAdminApi() ? API.storage().catch(() => null) : null,
    API.proxies().then(list => { _settingsErrs.proxies = ''; return list; })
      .catch(err => { _settingsErrs.proxies = err.message || '加载失败'; return []; })]);
  _autoBackups = canUseAdminApi() ? await API.autoBackups().then(r => { _settingsErrs.autoBackup = ''; return r.data; })
    .catch(err => { _settingsErrs.autoBackup = err.message || '加载失败'; return null; }) : null;
  _syncConfig = canUseAdminApi() ? await API.syncConfig().then(r => { _settingsErrs.sync = ''; return r.data; })
    .catch(err => { _settingsErrs.sync = err.message || '加载失败'; return null; }) : null;
  const real = _platforms.filter(p => p.real);
  const pending = _platforms.filter(p => p.verified && !p.real);
  const rest = _platforms.filter(p => !p.verified);

  // 诊断包 / 入站回调这类接口多用户下只有管理员能调：普通用户不显示对应的块（canUseAdminApi()）。
  // 这类判定只能写成表达式，别在模板里写行内 `//` 注释——那会被当正文渲染出来（2026-12-29 修）。
  return `
    <form id="notify-form" class="notify-form" autocomplete="off">
      ${eventsCard(cfg)}
      <div class="channels">${cfg.channels.map(channelCard).join('')}</div>
      ${canUseAdminApi() ? inboundCard(cfg) : ''}
      <div class="form-foot notify-foot"><span class="hint">密钥在本机加密保存，留空表示不修改。桌面端也可以用环境变量 AICTRL_SMTP_* / AICTRL_FEISHU_* 配置邮箱和飞书，在面板保存过的项以面板为准。</span>
        <span style="display:flex;gap:8px"><button class="btn" type="button" data-act="preview-report">${Icon('file', 14)}查看今天的日报</button>
          <button class="btn" type="button" data-act="preview-quota-card">${Icon('file', 14)}推送配额卡</button>
          <button class="btn primary" type="submit">${Icon('check', 14)}保存通知设置</button></span></div>
    </form>
    ${notesTable(notes, cfg.channels)}
    ${appearanceCard()}
    ${desktopCard(caps)}
    ${platformCard(custom, _settingsErrs.custom)}
    ${proxyCard(proxies, cfg.proxy_group_cooldown_minutes, _settingsErrs.proxies)}
    ${canUseAdminApi() ? dnsCard(cfg) : ''}
    ${backupCard()}
    ${canUseAdminApi() ? diagCard() : ''}
    ${storageInfo ? storageCard(storageInfo) : ''}
    ${growthForm(catalog.growth)}
    <div class="card">
      <div class="card-h"><span class="card-title">平台支持</span><span class="card-hint">可真实签到 ${real.length} · 待实装 ${pending.length} · 其他 ${rest.length}</span></div>
      <div class="card-b">
        <p class="hint" style="margin-bottom:14px">可真实签到：本版本已接入平台的签到接口。待实装：有开源实现可参考，还没有接入。其他：未发现可靠实现，或平台本身没有签到机制。悬停查看说明；真实账号在「账号详情」里添加。</p>
        <div class="pills">${real.map(x => `<span class="tag ok" title="${esc(x.note)}">${Icon('check', 12)}${esc(x.name)}</span>`).join('')}</div>
        <div class="pills">${pending.map(x => `<span class="tag orange" title="${esc(x.note)}">${esc(x.name)}</span>`).join('')}</div>
        <div class="pills">${rest.map(x => `<span class="tag dashed" title="${esc(x.tier_label ? x.tier_label + '：' : '')}${esc(x.note)}">${esc(x.name)}</span>`).join('')}</div>
      </div>
    </div>`;
}
