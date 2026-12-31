// API 网关：开关与设置、Key 管理、池状态、用量统计、请求日志
const POOL_LABEL = { workbuddy: 'WorkBuddy', trae: 'Trae', qoder: 'Qoder', codearts: 'CodeArts', badazi: '百度搭子' };
const PROTOCOL_LABEL = { openai: 'OpenAI', anthropic: 'Anthropic', codex: 'Codex' };
let _usageDays = 7;
let _usageMetric = 'calls';                 // 每日趋势图指标：calls 请求数 / tokens 出词 tokens / cost 估算成本
let _reqFilter = { status: '', pool: '', q: '', days: 0, ip: '', ua: '' };
let _reqOffset = 0;
let _failFilter = { key_id: '', account_id: '', trace: '' };   // P0-1 失败诊断筛选
const REQ_PAGE = 25;
// P0-1 估算成本：金额很小（一次几分之一美分），小金额多留两位小数
// 成本符号跟随后端 pricing.currency()（默认 USD；CNY 用 ¥），不再固定写 $
const fmtCost = (v, cur) => { const n = Number(v || 0); const sym = String(cur || 'USD').toUpperCase() === 'CNY' ? '¥' : '$'; return sym + (Math.abs(n) >= 1 ? n.toFixed(2) : n.toFixed(4)); };
const pct = v => `${(Number(v || 0) * 100).toFixed(1)}%`;

function gatewayHead(state) {
  const tone = state.enabled ? 'ok' : 'gray';
  return `<div class="card">
    <div class="card-h"><span class="card-title">API 网关</span>
      <span class="card-hint">把账号池的额度以 OpenAI / Anthropic / Codex 兼容协议给本机其他工具用</span>
      <span class="card-h-actions">${tag(tone, state.enabled ? '已开启' : '已关闭')}</span></div>
    <div class="card-b">
      ${canUseAdminApi() ? `<label class="check"><input type="checkbox" id="gw-enabled"${state.enabled ? ' checked' : ''}>
        <span><b>开启网关</b><small>关闭时 /gateway 一律回 404，账号不会被外部工具消耗</small></span></label>`
        : '<p class="hint">网关开关与选号策略是整台设备的设置，多用户下由管理员修改。</p>'}
      <div class="backup-nums" style="margin-top:14px">
        <span>Base URL<b class="sm">${esc(state.base_url)}</b><small>工具里填这个，模型名可写 <code>池/模型</code> 指定走哪个池</small></span>
        <span>监听<b>${state.loopback ? tag('ok', '仅本机') : tag('orange', '非环回')}</b>
          <small>${state.loopback ? '只有这台电脑能连' : (state.needs_key ? '还没建 Key，开启后任何人都能连——先建 Key' : '已建 Key，请确认每个 Key 的配额')}</small></span>
        <span>已接入池<b>${state.registered.length}</b><small>${state.registered.map(p => POOL_LABEL[p] || p).join('、') || '无'}</small></span>
        <span>近 7 天<b>${state.totals.calls} 次</b><small>失败 ${state.totals.failed} · 出词 ${state.totals.output_tokens} tokens · 推理 ${state.totals.reasoning_tokens || 0} tokens</small></span>
      </div>
      <p class="hint">网关用的是账号库里保存的凭据，与签到共用同一套续期逻辑；网关请求本身就算账号活跃，不另发保活请求。
        上游会按请求指纹拦截非官方客户端（11128）：aiControl 收到即停、给该池冷却 10 分钟并告警，不改写请求绕过判定。
        按平台自己的说明，反复触发可能导致账号被封。</p>
    </div>
  </div>`;
}

// F51 自定义出站请求头：面板上一行一个「Name: value」，保存时转成 JSON 对象；直接写 JSON 对象也认
const headerLines = headers => Object.entries(headers || {}).map(([k, v]) => `${k}: ${v}`).join('\n');
function parseHeaderLines(text) {
  text = (text || '').trim();
  if (!text) return {};
  if (text[0] === '{') return JSON.parse(text);              // 写的是 JSON：格式不对就直接报错，不去猜
  const out = {};
  for (const line of text.split('\n')) {
    if (!line.trim()) continue;
    const at = line.indexOf(':');
    if (at < 1) throw new Error('出站请求头每行写成「Name: value」');
    out[line.slice(0, at).trim()] = line.slice(at + 1).trim();
  }
  return out;
}

async function addPrivacyHeaders(btn) {
  try {
    await withLoading(btn, () => API.post('/api/gateway/privacy-headers'));
    toast('已加上禁止训练头（X-Private-Data）');
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}

function gatewaySettings(state) {
  const s = state.settings;
  const num = (key, label, hint) => `<label class="field">${esc(label)}
    <input data-gw="${key}" type="number" value="${esc(s[key])}"><small class="hint">${esc(hint)}</small></label>`;
  const order = (state.settings.gateway_pool_order || []).map(p =>
    `<span class="chip">${esc(POOL_LABEL[p] || p)}</span>`).join('');
  const routes = Object.entries(s.gateway_model_routes || {});
  return `<div class="card">
    <div class="card-h"><span class="card-title">调度设置</span>
      <span class="card-hint">选号策略、保留阈值、换号上限与会话粘连</span></div>
    <div class="card-b">
      <div class="notify-nums">
        <label class="field">选号策略<select data-gw="gateway_strategy">
          ${Object.entries(state.strategies).map(([k, v]) => `<option value="${k}"${s.gateway_strategy === k ? ' selected' : ''}>${esc(v)}</option>`).join('')}</select></label>
        <label class="field">国内 / 国际合池<select data-gw="gateway_cross_domain">
          ${Object.entries(state.cross_domain || {}).map(([k, v]) => `<option value="${k}"${s.gateway_cross_domain === k ? ' selected' : ''}>${esc(v)}</option>`).join('')}</select><small class="hint">同一平台国内版与国际版账号怎么进池：合并 / 国内优先 / 只走国内</small></label>
        ${num('gateway_keep_balance', '余额保留阈值', '低于这个余额的账号不参与网关')}
        ${num('gateway_account_concurrency', '单账号并发', '同一个账号同时跑几个请求')}
        ${num('gateway_max_switches', '每请求最多换号', '首字发出后不再换号')}
        ${num('gateway_sticky_minutes', '会话粘连（分钟）', '同一会话在这段时间内固定用同一个账号')}
        ${num('gateway_keepalive_seconds', 'SSE 空闲（秒）', '上游安静多久发一次 keep-alive 注释帧')}
        ${num('gateway_timeout_seconds', '上游超时（秒）', '整个请求的等待上限')}
        ${num('gateway_probe_minutes', '冷却测活间隔（分钟）', '每这么久对冷却中的账号只读探测一次，恢复了提前放回池子；0 = 关闭')}
      </div>
      <div class="section-h" style="margin-top:18px"><span>推理 token 成本护栏</span>
        <span class="card-hint">默认全关；先观测用量页与请求日志里的 reasoning tokens，需要时再开预算 / 超时 / 默认档位</span></div>
      <div class="notify-nums">
        <label class="field">默认推理档位<select data-gw="gateway_reasoning_effort_default">
          ${[['', '关闭（不注入）'], ['none', 'none（关闭推理）'], ['low', 'low（低）'], ['medium', 'medium（中）'], ['high', 'high（高）']].map(([v, label]) =>
            `<option value="${v}"${(s.gateway_reasoning_effort_default || '') === v ? ' selected' : ''}>${esc(label)}</option>`).join('')}</select>
          <small class="hint">调用方没带档位且上游支持时注入（目前只有 Qoder）；关闭 = 不注入任何档位</small></label>
        ${num('gateway_reasoning_token_budget', '推理 token 预算（0 = 关闭）', '单请求累计推理 tokens 超过预算就中止并收尾 finish_reason=length；0 = 关闭（默认，不改响应）')}
        ${num('gateway_request_timeout_s', '单请求总超时（秒，0 = 关闭）', '整个请求从发起到收尾的墙钟上限，到点明确报超时；0 = 关闭（默认，沿用上游超时）')}
      </div>
      <div class="section-h" style="margin-top:18px"><span>池顺序</span><span class="card-hint">${order}</span></div>
      <label class="field">跨池顺序（逗号分隔，靠前的先用）
        <input data-gw="gateway_pool_order" value="${esc((s.gateway_pool_order || []).join(', '))}"></label>
      <div class="section-h" style="margin-top:18px"><span>来源 IP 白名单</span>
        <span class="card-hint">留空表示允许所有来源；填 IP 或 CIDR（逗号分隔，如 192.168.1.0/24），只放行列表里的来源</span></div>
      <label class="field">网关来源 IP 白名单
        <input data-gw="gateway_ip_allowlist" value="${esc((s.gateway_ip_allowlist || []).join(', '))}" placeholder="留空不限，例如 127.0.0.1, 192.168.1.0/24"></label>
      <label class="field">网关来源 IP 黑名单
        <input data-gw="gateway_ip_blacklist" value="${esc((s.gateway_ip_blacklist || []).join(', '))}" placeholder="命中即 403 ip_blocked：不选号、不写请求日志。黑名单优先于白名单"></label>
      <div class="section-h" style="margin-top:18px"><span>自定义出站请求头</span>
        <span class="card-hint">随每个上游请求额外带上的 HTTP 头；上游适配器已经设置的同名头不会被覆盖</span></div>
      <label class="field">出站请求头（一行一个「Name: value」，也可以写 JSON 对象；典型用法是 X-Private-Data 这类"不要拿我的对话去训练"的隐私头）
        <textarea data-gw="gateway_extra_headers" rows="3" placeholder="X-Private-Data: true">${esc(headerLines(s.gateway_extra_headers))}</textarea></label>
      <button class="btn" type="button" data-gw-privacy>${Icon('check', 14)}加上禁止训练头</button>
      <div class="section-h" style="margin-top:18px"><span>模型路由</span>
        <span class="card-hint">把公开模型名指到某个池并（可选）改写上游模型名；优先于跨池顺序，也列在 /v1/models</span></div>
      <div id="gw-routes">${routes.length ? routes.map(([model, target]) => {
        const pool = typeof target === 'string' ? target : (target.pool || '');
        const up = typeof target === 'string' ? '' : (target.model || '');
        const caps = typeof target === 'string' ? ''
          : [target.context_length && `ctx=${target.context_length}`, target.max_output_tokens && `out=${target.max_output_tokens}`,
             target.reasoning && 'reasoning'].filter(Boolean).join(' ');
        return `<div class="field-row" data-route-row><input data-rm value="${esc(model)}" placeholder="公开模型名" maxlength="60">
          <input data-rp value="${esc(pool)}" placeholder="池，如 workbuddy" maxlength="20">
          <input data-ru value="${esc(up)}" placeholder="上游模型名（可空）" maxlength="60">
          <input data-rc value="${esc(caps)}" placeholder="能力（可空）ctx=128k out=8k reasoning" maxlength="60"></div>`;
      }).join('') : ''}</div>
      <div class="form-foot"><span class="hint">改完点保存；下一批请求就按新设置选号。</span>
        <button class="btn" type="button" data-act="gw-add-route">${Icon('zap', 13)}加一条路由</button>
        <button class="btn primary" type="button" data-act="save-gateway">${Icon('check', 14)}保存网关设置</button></div>
    </div>
  </div>`;
}


// F122 账号级模型规则：哪些账号能用 / 不能用哪些模型（参考 workbuddy2api-panel 的「模型规则」视图）
function gatewayModelRules(state) {
  const data = state.modelRules || { rules: [], accounts: [] };
  const err = state.modelRulesErr || '';
  const rows = data.rules.map(rule => `<tr>
      <td><b>${esc(rule.name)}</b>${rule.enabled ? '' : ' ' + tag('gray', '已停用')}${rule.note
        ? `<small class="muted" style="display:block">${esc(rule.note)}</small>` : ''}</td>
      <td>${tag(rule.mode === 'allow' ? 'ok' : 'orange', rule.mode === 'allow' ? '白名单' : '黑名单')}</td>
      <td class="wrap">${(rule.models || []).map(m => `<span class="chip" data-i18n-skip>${esc(m)}</span>`).join(' ')}</td>
      <td class="num muted">${rule.min_credits ? rule.min_credits : '—'}</td>
      <td>${rule.accounts.length} 个账号</td>
      <td class="wrap"><button class="btn sm" type="button" data-act="gw-rule-edit" data-id="${rule.id}">编辑</button>
        <button class="btn sm ghost" type="button" data-act="gw-rule-del" data-id="${rule.id}" data-name="${esc(rule.name)}">删除</button></td>
    </tr>`).join('');
  return `<div class="card">
    <div class="card-h"><span class="card-title">模型规则</span>
      <span class="card-hint">按账号限制可用模型：黑名单里的模型这些号不能用；白名单则是这些号只能用规则里的模型。deny 优先，保存即生效</span>
      <span class="card-h-actions"><button class="btn sm" type="button" data-act="gw-rule-new">${Icon('zap', 13)}新建规则</button></span></div>
    <div class="card-b">
      <p class="hint">模型名支持 * 通配，写 <code data-i18n-skip>workbuddy/*pro*</code> 或裸模型名都认。黑名单可填「积分线」：只在账号积分低于这个数时生效，余额涨回来自动恢复（余额未知按 0 算，照拦）。全池候选都被规则挡住时网关回 400 model_not_allowed，不像 503 那样让客户端误以为上游抖动。</p>
      <div class="table-wrap"><table><thead><tr><th>规则</th><th>模式</th><th>模型</th><th>积分线</th><th>账号</th><th>操作</th></tr></thead>
        <tbody>${err ? `<tr><td colspan="6">${emptyBlock('模型规则加载失败：' + err, 'alert')}${retryBlock()}</td></tr>` : (rows || emptyRow(6, '还没有模型规则'))}</tbody></table></div>
    </div>
  </div>`;
}

async function openRuleModal(ruleId) {
  let data;
  try { data = await API.gatewayModelRules(); } catch (err) { return toast(err.message, 'err'); }
  const rule = ruleId ? (data.rules || []).find(r => r.id === ruleId) : null;
  const attached = new Set(rule ? rule.accounts : []);
  const accounts = (data.accounts || []).map(a => `<label class="check"><input type="checkbox" name="rule-acct" value="${a.id}"${attached.has(a.id) ? ' checked' : ''}>
      <span>${esc(a.alias)} <small class="muted">${esc(POOL_LABEL[a.platform] || a.platform)} · ${a.balance}</small></span></label>`).join('');
  openModal(rule ? '编辑模型规则' : '新建模型规则', `
    <label class="field">规则名<input id="rule-name" maxlength="60" value="${esc(rule ? rule.name : '')}" placeholder="例如：贵模型只给高积分号"></label>
    <div class="form-grid">
      <label class="field">模式<select id="rule-mode">
        <option value="deny"${!rule || rule.mode === 'deny' ? ' selected' : ''}>黑名单：这些模型这些号不能用</option>
        <option value="allow"${rule && rule.mode === 'allow' ? ' selected' : ''}>白名单：这些号只能用这些模型</option></select></label>
      <label class="field">积分线（只对黑名单）<input id="rule-min" type="number" min="0" value="${rule ? rule.min_credits : 0}"><small class="hint">0 = 不看积分；填 N 表示只在账号积分低于 N 时生效</small></label>
    </div>
    <label class="field">模型（逗号或空格分隔，支持 * 通配）<textarea id="rule-models" rows="2" placeholder="hy4, workbuddy/*pro*">${esc(rule ? rule.models.join(', ') : '')}</textarea></label>
    <label class="field">备注（可选）<input id="rule-note" maxlength="200" value="${esc(rule ? rule.note : '')}"></label>
    <div class="field"><span class="field-label">挂到这些账号（可多选，留空表示先不挂）</span>
      <div class="check-grid">${accounts || '<p class="hint">网关池里还没有账号。</p>'}</div></div>
    <div class="form-foot stick"><span class="hint">规则改动对所有挂着它的账号立即生效。</span>
      <button class="btn primary" type="button" data-act="gw-rule-save" data-id="${rule ? rule.id : ''}">${Icon('check', 14)}保存规则</button></div>`);
}

async function saveRule(btn) {
  const body = {
    name: document.getElementById('rule-name').value.trim(),
    mode: document.getElementById('rule-mode').value,
    min_credits: Number(document.getElementById('rule-min').value || 0),
    models: (document.getElementById('rule-models').value || '').trim(),
    accounts: [...document.querySelectorAll('#modal-root input[name="rule-acct"]:checked')].map(cb => +cb.value),
    note: document.getElementById('rule-note').value.trim(),
  };
  const id = btn.dataset.id;
  try {
    await withLoading(btn, () => id ? API.updateGatewayModelRule(id, body) : API.createGatewayModelRule(body));
    closeModal();
    toast('模型规则已保存');
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}

function gatewayPools(state) {
  const rows = Object.entries(state.pools).map(([name, p]) => `<tr>
      <td><b>${esc(POOL_LABEL[name] || name)}</b></td>
      <td>${p.ready ? tag('ok', '可用') : tag('orange', '冷却中')}</td>
      <td class="num muted">${p.available} / ${p.total}</td>
      <td class="wrap">${p.ready ? '<span class="muted">—</span>'
        : esc(p.reason || '冷却') + ' · ' + p.retry_after + ' 秒后恢复'}</td></tr>`).join('');
  const probe = c => c.next_probe == null ? ''
    : ` · ${c.probed ? '下次测活' : '将测活'} ${Math.round(c.next_probe / 60)} 分钟后`;
  const cooling = state.cooling.length ? state.cooling.map(c => `<div class="channel">
      <div class="row-main"><b data-i18n-skip>${esc(c.alias)}</b><small>${esc(c.reason)} · ${c.retry_after} 秒后恢复${esc(probe(c))}</small></div>
    </div>`).join('')
    : '<p class="hint">没有正在冷却的账号。</p>';
  return `<div class="card">
    <div class="card-h"><span class="card-title">账号池</span>
      <span class="card-hint">在跑的请求 ${Object.values(state.inflight).reduce((a, b) => a + b, 0)} 个 · 保留阈值 ${state.keep_balance}</span></div>
    <div class="card-b">
      <div class="table-wrap"><table><thead><tr><th>池</th><th>状态</th><th>可用 / 总数</th><th>说明</th></tr></thead>
        <tbody>${rows || emptyRow(4, '还没有接入的池')}</tbody></table></div>
      <div class="section-h" style="margin-top:16px"><span>正在冷却</span></div>${cooling}
    </div>
  </div>`;
}

// F32 账号池健康：每个账号可用性、余额、冷却倒计时、在途并发、7 日质量与最近失败
const HEALTH_LABEL = { ready: '可用', cooling: '冷却中', busy: '忙碌', low_balance: '余额不足',
  no_credential: '缺凭据', expired: '登录失效', restricted: '账号受限', disabled: '已停用' };
const HEALTH_TONE = { ready: 'ok', cooling: 'orange', busy: 'accent', low_balance: 'orange',
  no_credential: 'gray', expired: 'failed', restricted: 'failed', disabled: 'gray' };

function gatewayPoolHealth(state) {
  const h = state.health;
  const s = h.summary;
  const rows = h.accounts.map(a => {
    const c = a.cooling;
    const models = (a.model_cooling || []).map(m => `<small class="muted">模型限流：<span data-i18n-skip>${esc(m.model)}</span> · ${fmtWait(m.retry_after)}后恢复</small>`).join('<br>');
    const accountCool = c ? `${esc(c.reason || '冷却')} · ${fmtWait(c.retry_after)}后恢复${c.next_probe != null
      ? ` · 下次测活 ${fmtWait(c.next_probe)}后` : ''}` : '';
    const cool = [accountCool, models].filter(Boolean).join('<br>') || '<span class="muted">—</span>';
    const bal = a.balance == null ? '<span class="muted">—</span>'
      : `<span class="${a.low_balance ? 'neg' : ''}">${a.balance}</span>${a.low_balance
        ? `<small class="muted"> &lt; ${a.keep_balance}</small>` : ''}`;
    // 与用量表同一小数位（fmtPct 1 位小数）：后端 ok_rate 是 4 位小数比例，不再取整丢失精度
    const rate = a.ok_rate == null ? '<span class="muted">—</span>'
      : `${fmtPct(a.ok_rate * 100, 1)} <small class="muted">${a.ok}/${a.calls}${a.avg_ms ? ' · ' + a.avg_ms + ' ms' : ''}</small>`;
    const failErr = a.last_failure ? String(a.last_failure.error || '') : '';
    const fail = a.last_failure
      ? `<span class="neg">${esc(a.last_failure.code || '失败')}</span> <small class="muted"><span class="clamp2"${failErr ? ` title="${esc(failErr)}"` : ''}>${esc(failErr)}</span> · ${fmtDT(a.last_failure.ts)}</small>`
      : '<span class="muted">—</span>';
    const ops = [];
    if (a.cooling || (a.model_cooling || []).length) ops.push(`<button class="btn sm ghost" type="button" data-act="gw-revive"
      data-id="${a.id}" data-alias="${esc(a.alias)}" title="手动清除冷却与熔断计数">解除冷却</button>`);
    if (!['expired', 'restricted', 'disabled', 'no_credential'].includes(a.status)) ops.push(
      `<button class="btn sm ghost" type="button" data-act="gw-probe" data-id="${a.id}"
        data-alias="${esc(a.alias)}" title="只读探测一次登录态，通过就放回账号池">${Icon('refresh', 12)}测活</button>`);
    if (!['expired', 'restricted', 'disabled', 'no_credential'].includes(a.status)) ops.push(
      `<button class="btn sm ghost" type="button" data-act="gw-probe-models" data-id="${a.id}"
        data-alias="${esc(a.alias)}" title="逐个模型发一次 1 token 的最小请求探测配额（会消耗一点额度）">${Icon('zap', 12)}测模型配额</button>`);
    const action = ops.length ? `<span style="display:inline-flex;gap:6px;flex-wrap:wrap">${ops.join('')}</span>`
      : '<span class="muted">—</span>';
    return `<tr>
      <td><b data-i18n-skip>${esc(a.alias)}</b> <span class="muted">#${a.id}</span>${a.edition === 'intl'
        ? ' ' + tag('gray', '国际版') : ''}</td>
      <td>${esc(POOL_LABEL[a.platform] || a.platform)}</td>
      <td>${tag(HEALTH_TONE[a.status] || 'gray', HEALTH_LABEL[a.status] || a.status)}</td>
      <td class="num">${bal}</td>
      <td class="num muted">${a.inflight} / ${a.concurrency}</td>
      <td class="wrap">${cool}</td>
      <td class="num">${rate}</td>
      <td class="wrap">${fail}</td>
      <td class="wrap">${action}</td>
    </tr>`;
  }).join('');
  return `<div class="card">
    <div class="card-h"><span class="card-title">账号池健康</span>
      <span class="card-hint">近 ${h.days} 天质量 · 保留阈值 ${h.keep_balance} · 单账号并发 ${h.concurrency} · 在途 ${s.inflight}</span></div>
    <div class="card-b">
      <div class="backup-nums">
        <span>账号<b>${s.total}</b><small>网关池里的全部账号</small></span>
        <span>可用<b>${s.ready}</b><small>现在能被选中</small></span>
        <span>冷却中<b>${s.cooling}</b><small>${s.busy} 个忙碌 · ${s.low_balance} 个余额不足${s.group_cooling ? ' · 关联冷却 ' + s.group_cooling + ' 个' : ''}</small></span>
        <span>不可用<b>${s.expired + s.restricted + s.disabled + s.no_credential}</b>
          <small>失效 ${s.expired} · 受限 ${s.restricted} · 停用 ${s.disabled} · 缺凭据 ${s.no_credential}</small></span>
      </div>
      <div class="table-wrap" style="margin-top:14px"><table><thead><tr>
        <th>账号</th><th>池</th><th>状态</th><th>余额</th><th>并发</th><th>冷却</th><th>7 日成功率</th><th>最近失败</th><th>操作</th>
      </tr></thead><tbody>${rows || emptyRow(9, '网关池里还没有账号')}</tbody></table></div>
    </div>
  </div>`;
}

function gatewayKeys(keys) {
  // 归属可见性（multi 后端下发 owner_id / owner_name / owner_missing）：管理员要能看出这条 Key 是谁的、
  // 哪条没有可用属主。single 模式后端不下发这三个字段，两个分支都不渲染，外观与改动前一致。
  // 用户名是用户数据，标 data-i18n-skip 免得和界面文字撞车被翻译掉。
  const ownerChip = k => k.owner_missing ? tag('failed', '归属缺失')
    : (k.owner_name ? `<span class="chip">归属 <b data-i18n-skip>${esc(k.owner_name)}</b></span>` : '');
  const row = k => `<div class="channel">
    <div class="row-main"><b><span data-i18n-skip>${esc(k.label)}</span>${k.master ? tag('accent', '主 Key') : ''}${k.enabled ? '' : tag('gray', '已禁用')}${k.expired ? tag('failed', '已过期') : ''}</b>${ownerChip(k)}
      <small><code>${esc(k.hint)}</code> · ${k.daily_limit ? '每天 ' + k.daily_limit + ' 次' : '不限请求数'}
        · ${k.allow_accounts.length ? '限定 ' + k.allow_accounts.length + ' 个账号' : '全部账号'}
        · ${k.total_limit ? '总计 ' + k.total_limit + ' 次' : '不限总量'}
        ${k.models && k.models.length ? ' · 模型 ' + esc(k.models.join('、')) : ''}
        ${k.pool_scope && k.pool_scope.length ? ' · 池 ' + esc(k.pool_scope.map(p => POOL_LABEL[p] || p).join('/')) : ''}
        ${k.expires_at ? ' · 到期 ' + fmtDT(k.expires_at) : ''}
        · 最后使用 ${k.last_used ? fmtDT(k.last_used) : '从未'}</small></div>
    <span style="display:flex;gap:6px">
      <button class="btn sm ghost" data-act="gw-toggle-key" data-id="${k.id}" data-on="${k.enabled ? 0 : 1}">${k.enabled ? '禁用' : '启用'}</button>
      <button class="btn sm ghost" data-act="gw-del-key" data-id="${k.id}" data-label="${esc(k.label)}">${Icon('x', 13)}删除</button></div>
  </div>`;
  return `<div class="card">
    <div class="card-h"><span class="card-title">网关 Key</span><span class="card-hint">与面板令牌分开；调用方带 Authorization: Bearer &lt;Key&gt;</span>
      <button class="btn sm primary card-h-actions" data-act="gw-new-key">${Icon('zap', 14)}生成 Key</button></div>
    <div class="card-b">${keys.length ? keys.map(row).join('') : emptyBlock('还没有 Key：只监听本机时可以不建，工具直接连就行', 'link')}
      ${keys.some(k => k.owner_missing) ? '<p class="hint">带「归属缺失」的 Key 没有可用属主：网关调用会返回 403 missing_owner，管理员应把它归给具体用户（或删除后重新生成）。</p>' : ''}
      <p class="hint">Key 只在生成那一次显示，库里存的是哈希。主 Key 不限账号；子 Key 可以设每日请求数与账号白名单。
        监听地址改成非环回后必须至少有一个启用的 Key。</p></div>
  </div>`;
}

function gatewayUsage(state) {
  const t = state.totals;
  const currency = state.currency || 'USD';
  const latency = (r, key) => (r[key] ? r[key] + ' ms' : '—');
  const unpriced = r => r.unpriced_calls ? ` <small class="muted" title="未定价模型的调用次数">未定价 ${r.unpriced_calls}</small>` : '';
  // F33 补：积分倍率（cost = 定价表基准 base_cost × multiplier）；倍率非 1 或分组已按倍率调整时给角标
  const multBadge = r => {
    if (r.multiplier !== undefined && r.multiplier !== null && Number(r.multiplier) !== 1) {
      return ` <small class="muted" title="积分倍率">×${Number(r.multiplier)}</small>`;
    }
    if (r.base_cost !== undefined && Number(r.base_cost) !== Number(r.cost)) {
      return ' <small class="muted" title="已按积分倍率调整">倍率已计</small>';
    }
    return '';
  };
  const reasonCell = r => {
    const tokens = Number(r.reasoning_tokens || 0);
    if (!tokens) return '—';
    const share = r.output_tokens ? ` <small class="muted">${pct(r.reasoning_share)}</small>` : '';
    const est = r.reasoning_estimated_calls ? ` <small class="muted" title="上游未报 reasoning_tokens，按思考链估算">≈${r.reasoning_estimated_calls}</small>` : '';
    return `${tokens}${share}${est}`;
  };
  const table = (title, rows, nameKey) => `<div><div class="section-h"><span>${title}</span></div>
    <div class="table-wrap"><table><thead><tr><th></th><th>次数</th><th>入词</th><th>出词</th><th>推理</th><th>P50</th><th>P95</th><th>成本</th><th>失败</th></tr></thead><tbody>
      ${rows.length ? rows.map(r => `<tr><td><b${nameKey === 'account' ? '' : ' data-i18n-skip'}>${esc(nameKey === 'account' ? (r.name ? '账号 #' + r.name : '未记账号') : r.name)}</b></td>
        <td class="num muted">${r.calls}</td><td class="num muted">${r.input_tokens || 0}</td>
        <td class="num muted">${r.output_tokens}</td><td class="num muted">${reasonCell(r)}</td>
        <td class="num muted">${latency(r, 'p50_ms')}</td><td class="num muted">${latency(r, 'p95_ms')}</td>
        <td class="num muted" title="${esc(currency)}">${fmtCost(r.cost, currency)}${multBadge(r)}${unpriced(r)}</td>
        <td class="${r.failed ? 'neg' : 'muted'}">${r.failed}</td></tr>`).join('') : emptyRow(9, '还没有请求')}</tbody></table></div></div>`;
  const pz = state.pricing || { overrides: {} };
  return `<div class="card">
    <div class="card-h"><span class="card-title">用量</span>
      <span class="card-hint">近 ${state.days} 天 · 记录保留 90 天 · 成本按下方价格目录估算（${esc(currency)}）</span>
      <span class="card-h-actions">${[7, 14, 30].map(d => `<button class="chip chip-btn${d === state.days ? ' active' : ''}"
        type="button" data-act="gw-days" data-arg="${d}">${d} 天</button>`).join('')}</span></div>
    <div class="card-b">
      <div class="backup-nums">
        <span>请求<b>${t.calls}</b><small>失败 ${t.failed}</small></span>
        <span>入词<b>${t.input_tokens}</b><small>缓存命中 ${t.cached_tokens}</small></span>
        <span>出词<b>${t.output_tokens}</b><small>credits ${t.credits}</small></span>
        <span>推理<b>${t.reasoning_tokens || 0}</b><small>占出词 ${pct(t.reasoning_share)}${t.reasoning_estimated_calls ? ` · 估算 ${t.reasoning_estimated_calls} 次` : ''}</small></span>
        <span>估算成本<b>${fmtCost(t.cost, currency)}</b><small>${esc(currency)} · 按价格目录${t.unpriced_calls ? ` · 未定价 ${t.unpriced_calls} 次` : ''}${t.base_cost !== undefined && Number(t.base_cost) !== Number(t.cost) ? ' · 含积分倍率' : ''}</small></span>
        <span>P50 / P95<b>${t.p50_ms} / ${t.p95_ms} ms</b><small>首字 ${t.p50_ttft_ms} / ${t.p95_ttft_ms} ms</small></span>
      </div>
      <div class="grid-2" style="margin-top:14px">${table('按池', state.by_pool, 'pool')}${table('按模型', state.by_model, 'model')}</div>
      <div class="grid-2">${table('按账号', state.by_account, 'account')}${table('按 Key', state.by_key, 'key')}</div>
      <div class="section-h" style="margin-top:16px"><span>每日</span>
        <span class="card-hint">${[['calls', '请求数'], ['tokens', '出词 tokens'], ['cost', '成本']].map(([k, label]) =>
          `<button class="chip chip-btn${_usageMetric === k ? ' active' : ''}" type="button"
            data-act="gw-metric" data-arg="${k}">${label}</button>`).join(' ')}</span></div>
      <div class="chart" data-chart="gw"></div>
      <details style="margin-top:16px">
        <summary class="hint">价格目录（内置 ${pz.builtin_count || 0} 个模型，本地覆盖 ${pz.override_count || 0} 个）— 点击编辑本地覆盖</summary>
        <label class="field">本地覆盖（JSON 对象：模型名 → {input, output, cached, reasoning}，单位 ${esc(currency)} / 百万 tokens；键支持 * 通配，带「池/」前缀的模型名也能匹配）
          <textarea id="gw-price-json" rows="6" spellcheck="false">${esc(JSON.stringify(pz.overrides || {}, null, 2))}</textarea></label>
        <label class="field">积分倍率（JSON 对象：模型名 → 倍率数字，基准为上方模型定价表算出的成本；不写默认 1，0 表示免积分期；支持 * 通配，带「池/」前缀也能匹配）
          <textarea id="gw-mult-json" rows="4" spellcheck="false">${esc(JSON.stringify(pz.multipliers || {}, null, 2))}</textarea></label>
        <div class="form-foot"><span class="hint">${esc(pz.note || '')}</span>
          <button class="btn" type="button" data-act="gw-price-save">${Icon('check', 14)}保存价格覆盖</button></div>
      </details>
    </div>
  </div>`;
}

// 把毫秒数写成人类可读的等待时长（冷却倒计时 / 测活间隔）
function fmtWait(seconds) {
  const s = Math.max(0, Math.round(seconds || 0));
  if (s >= 3600) return `${Math.floor(s / 3600)} 小时 ${Math.floor((s % 3600) / 60)} 分`;
  if (s >= 60) return `${Math.floor(s / 60)} 分 ${s % 60} 秒`;
  return `${s} 秒`;
}

// F52 请求日志：每请求一行（TTFT / 耗时 / token 速率 / 账号 / Key / 状态），支持筛选与分页
function gatewayRequests(state) {
  const r = state.requests;
  const f = _reqFilter;
  const pools = [...new Set([...Object.keys(POOL_LABEL), ...r.items.map(x => x.pool)])];
  const chip = (act, arg, active, label) => `<button class="chip chip-btn${active ? ' active' : ''}" type="button"
    data-act="${act}" data-arg="${arg}">${esc(label)}</button>`;
  const rows = r.items.map(x => {
    const ok = x.status === 'ok';
    const proto = `${PROTOCOL_LABEL[x.protocol] || x.protocol}${x.stream ? ' · 流式' : ' · 非流式'}`;
    const who = x.account_id ? `<b data-i18n-skip>${esc(x.account || ('#' + x.account_id))}</b> <span class="muted">#${x.account_id}</span>`
      : '<span class="muted">—</span>';
    const keyCell = x.key_id ? `<span data-i18n-skip>${esc(x.key || ('#' + x.key_id))}</span>` : '<span class="muted">本机</span>';
    return `<tr>
      <td class="muted" title="${esc(x.ts)}">${esc((x.ts || '').slice(11, 19))}${x.trace ? `<small class="muted" style="display:block" data-i18n-skip>${esc(x.trace)}</small>` : ''}</td>
      <td><b>${esc(POOL_LABEL[x.pool] || x.pool)}</b><small class="muted" style="display:block">${esc(x.model)}</small></td>
      <td class="wrap">${who}</td>
      <td>${keyCell}</td>
      <td class="muted">${esc(proto)}</td>
      <td>${tag(ok ? 'ok' : 'failed', ok ? '成功' : (x.code || '失败'))}</td>
      <td class="wrap">${x.client_ip || x.user_agent ? `<span data-i18n-skip>${esc(x.client_ip || '—')}</span>${x.user_agent ? `<small class="muted" style="display:block" title="${esc(x.user_agent)}">${esc(x.user_agent.slice(0, 48))}${x.user_agent.length > 48 ? '…' : ''}</small>` : ''}` : '<span class="muted">未记录</span>'}</td>
      <td class="num muted">${x.ttft_ms ? x.ttft_ms + ' ms' : '—'}</td>
      <td class="num muted">${x.ms ? x.ms + ' ms' : '—'}</td>
      <td class="num muted">↑${x.input_tokens} ↓${x.output_tokens}</td>
      <td class="num muted">${x.reasoning_tokens ? `${x.reasoning_estimated ? '≈' : ''}${x.reasoning_tokens}${x.output_tokens ? ` <small>${pct(x.reasoning_share)}</small>` : ''}` : '—'}</td>
      <td class="num muted">${x.tps ? x.tps + ' tok/s' : '—'}</td>
      <td class="wrap">${x.error ? `<span class="neg">${esc(x.error)}</span>` : '<span class="muted">—</span>'}</td>
    </tr>`;
  }).join('');
  const from = r.total ? r.offset + 1 : 0;
  const to = Math.min(r.offset + r.items.length, r.total);
  return `<div class="card">
    <div class="card-h"><span class="card-title">请求日志</span>
      <span class="card-hint">最新在前 · 第 ${from}–${to} 条，共 ${r.total} 条 · 每页 ${r.limit} 条</span>
      <span class="card-h-actions">
        <button class="btn sm ghost" type="button" data-act="gw-req-csv" title="按当前筛选导出（最多 1000 条，不含凭据）">${Icon('send', 13)}导出 CSV</button>
        <button class="btn sm" type="button" data-act="gw-req-refresh">${Icon('refresh', 13)}刷新</button></span></div>
    <div class="card-b">
      <div class="toolbar" style="display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-bottom:12px">
        <span>${[['', '全部'], ['ok', '成功'], ['failed', '失败']].map(([v, label]) =>
          chip('gw-req-status', v, f.status === v, label)).join(' ')}</span>
        <span>${[[0, '全部时间'], [1, '今天'], [7, '7 天'], [30, '30 天']].map(([v, label]) =>
          chip('gw-req-days', v, f.days === v, label)).join(' ')}</span>
        <select id="gw-req-pool" aria-label="按池筛选" style="min-width:120px">
          <option value="">全部池</option>
          ${pools.map(p => `<option value="${esc(p)}"${f.pool === p ? ' selected' : ''}>${esc(POOL_LABEL[p] || p)}</option>`).join('')}
        </select>
        <input id="gw-req-q" value="${esc(f.q || '')}" placeholder="搜模型 / 错误码 / 错误信息" maxlength="80" style="min-width:200px;flex:1">
        <input id="gw-req-ip" value="${esc(f.ip || '')}" placeholder="来源 IP（输入即筛）" maxlength="64" style="min-width:140px">
        <input id="gw-req-ua" value="${esc(f.ua || '')}" placeholder="User-Agent 片段（输入即筛）" maxlength="80" style="min-width:170px">
      </div>
      <div class="table-wrap"><table><thead><tr>
        <th>时间</th><th>池 / 模型</th><th>账号</th><th>Key</th><th>协议</th><th>状态</th>
        <th>来源</th><th>TTFT</th><th>耗时</th><th>入 / 出 tokens</th><th>推理</th><th>速率</th><th>错误</th>
      </tr></thead><tbody>${rows || emptyRow(13, '没有符合条件的请求')}</tbody></table></div>
      <div class="form-foot">
        <span class="hint">速率按首字之后的解码时间算（没有 TTFT 记录时按总耗时算）。</span>
        <button class="btn sm" type="button" data-act="gw-req-page" data-arg="-1"${r.offset <= 0 ? ' disabled' : ''}>上一页</button>
        <button class="btn sm" type="button" data-act="gw-req-page" data-arg="1"${r.offset + r.items.length >= r.total ? ' disabled' : ''}>下一页</button>
      </div>
    </div>
  </div>`;
}

// P0-2 客户端接入：预览每个客户端将改写的字段（密钥只显示脱敏后的值）
function clientsPreviewHtml(data) {
  const rows = (data.clients || []).map(c => {
    const tone = c.status === 'ok' ? 'ok' : (c.status === 'unknown' ? 'failed' : 'gray');
    const label = c.status === 'ok' ? '已存在' : (c.status === 'unknown' ? '格式不认识' : '未创建');
    const fields = c.fields || [];
    const table = fields.length ? `<div class="table-wrap"><table><thead><tr><th>字段</th><th>当前值</th><th>将改为</th></tr></thead><tbody>
      ${fields.map(x => `<tr><td><code data-i18n-skip>${esc(x.field)}</code></td>
        <td class="wrap">${x.current ? `<span data-i18n-skip>${esc(x.current)}</span>` : '<span class="muted">—</span>'}</td>
        <td class="wrap">${x.changed ? `<b data-i18n-skip>${esc(x.next)}</b>` : `<span class="muted" data-i18n-skip>${esc(x.next)}</span>`}</td></tr>`).join('')}
    </tbody></table></div>` : '';
    return `<div class="channel">
      <div class="row-main"><b>${esc(c.name)}</b> ${tag(tone, label)}
        <small><code>${esc(c.path)}</code>${c.reason ? ' · ' + esc(c.reason) : ''}</small></div>
      <div style="margin-top:8px">${table}
        ${(c.notes || []).map(n => `<p class="hint">${esc(n)}</p>`).join('')}
        ${c.status !== 'unknown' ? `<p class="hint">${c.changed ? '高亮字段将被改写；其它设置原样保留' : '连接字段已是目标值（或未填写要改的值），不会改动文件'}</p>` : ''}
      </div>
      ${c.backup && c.backup.available ? `<div class="form-foot"><span class="hint">已备份接入前的原配置（${esc(c.backup.created_at || '')}${c.backup.existed ? '' : ' · 原来没有这个文件'}）</span>
        <button class="btn sm ghost" type="button" data-act="gw-clients-restore" data-client="${c.key}" data-name="${esc(c.name)}">${Icon('refresh', 12)}恢复原配置</button></div>` : ''}
    </div>`;
  }).join('');
  return rows || emptyBlock('没有检出可接入的客户端', 'link');
}

function gatewayClientsCard(state) {
  const data = state.clients;
  if (!data) return '';
  const routes = Object.keys((state.settings && state.settings.gateway_model_routes) || {});
  return `<div class="card">
    <div class="card-h"><span class="card-title">接入客户端</span>
      <span class="card-hint">把本机 Claude Code / Codex 的连接字段指向这个网关 · 写前备份 · 可一键恢复 · 只改连接字段</span></div>
    <div class="card-b">
      <div class="form-grid">
        <label class="field">网关地址（Base URL）<input id="gw-cli-base" value="${esc(data.base_url || state.base_url || '')}" maxlength="300"></label>
        <label class="field">API Key（可空）<input id="gw-cli-key" type="password" autocomplete="off" placeholder="网关里生成的 Key；仅本机监听可留空"></label>
        <label class="field">模型名（可空）<input id="gw-cli-model" value="${esc(routes[0] || '')}" maxlength="80" placeholder="例如 workbuddy/glm-5"></label>
      </div>
      <div class="check-grid">
        ${(data.clients || []).map(c => `<label class="check"><input type="checkbox" name="gw-cli-client" value="${c.key}" data-name="${esc(c.name)}" checked><span>${esc(c.name)}</span></label>`).join('')}
      </div>
      <div class="form-foot"><span class="hint">本机主目录：<code>${esc(data.home || '')}</code>；Codex 只写密钥的环境变量名（AICONTROL_API_KEY），不写明文。</span>
        <button class="btn" type="button" data-act="gw-clients-preview">${Icon('refresh', 13)}预览改写</button>
        <button class="btn primary" type="button" data-act="gw-clients-apply">${Icon('check', 14)}一键接入</button></div>
      <div id="gw-clients-preview" style="margin-top:12px">${clientsPreviewHtml(data)}</div>
    </div>
  </div>`;
}

function clientsPayload() {
  const base_url = (document.getElementById('gw-cli-base')?.value || '').trim();
  const api_key = document.getElementById('gw-cli-key')?.value || '';
  const model = (document.getElementById('gw-cli-model')?.value || '').trim();
  const clients = [...document.querySelectorAll('input[name="gw-cli-client"]:checked')].map(cb => cb.value);
  if (!clients.length) throw new Error('先勾选要接入的客户端');
  if (!base_url) throw new Error('先填网关地址（Base URL）');
  return { clients, base_url, api_key, model };
}

async function previewClients(btn) {
  let payload;
  try { payload = clientsPayload(); } catch (err) { return toast(err.message, 'err'); }
  try {
    const data = await withLoading(btn, () => API.gatewayClientsPreview(payload));
    const box = document.getElementById('gw-clients-preview');
    if (box) box.innerHTML = clientsPreviewHtml(data);
    toast('已按当前输入刷新改写预览');
  } catch (err) { toast(err.message, 'err'); }
}

async function applyClients(btn) {
  let payload;
  try { payload = clientsPayload(); } catch (err) { return toast(err.message, 'err'); }
  const names = [...document.querySelectorAll('input[name="gw-cli-client"]:checked')].map(cb => cb.dataset.name || cb.value);
  if (!confirm(`将备份并改写这些本机客户端配置文件的连接字段：${names.join('、')}。\n原文件会先备份到数据目录，之后可以一键恢复。继续？`)) return;
  await withLoading(btn, async () => {
    try {
      const r = await API.gatewayClientsApply(payload);
      const lines = (r.results || []).map(x => `<li><b>${esc(x.name)}</b>：${esc(x.message)}${(x.notes || []).length ? `<br><small class="hint">${x.notes.map(esc).join('；')}</small>` : ''}</li>`).join('');
      toast(r.ok ? '已接入所选客户端' : '部分客户端未处理，请看结果', r.ok ? 'ok' : 'err');
      await render(current);
      openModal('客户端接入结果', `<ul class="report-lines">${lines}</ul>`);
    } catch (err) { toast(err.message, 'err'); }
  });
}

async function restoreClientConfig(btn) {
  const key = btn.dataset.client, name = btn.dataset.name || key;
  if (!confirm(`把「${name}」恢复成接入前的原配置？接入后改的连接字段会被覆盖回去。`)) return;
  await withLoading(btn, async () => {
    try {
      const r = await API.gatewayClientsRestore({ clients: [key] });
      toast(r.ok ? '已恢复原配置' : '没有恢复成功，看看提示', r.ok ? 'ok' : 'err');
      await render(current);
    } catch (err) { toast(err.message, 'err'); }
  });
}

// P0-1 价格目录：保存本地覆盖（数据目录 gateway_pricing.json）；F33 补同时保存积分倍率 multipliers
async function savePriceOverrides(btn) {
  const raw = (document.getElementById('gw-price-json')?.value || '').trim();
  const multEl = document.getElementById('gw-mult-json');
  const mRaw = multEl ? (multEl.value || '').trim() : '';
  let prices, multipliers;
  try { prices = raw ? JSON.parse(raw) : {}; } catch (err) { return toast('价格覆盖不是合法 JSON：' + err.message, 'err'); }
  if (!prices || typeof prices !== 'object' || Array.isArray(prices)) return toast('价格覆盖要是一个 JSON 对象（模型名 → 单价）', 'err');
  const payload = { prices };
  if (multEl) {
    try { multipliers = mRaw ? JSON.parse(mRaw) : {}; } catch (err) { return toast('积分倍率不是合法 JSON：' + err.message, 'err'); }
    if (!multipliers || typeof multipliers !== 'object' || Array.isArray(multipliers)) return toast('积分倍率要是一个 JSON 对象（模型名 → 倍率数字）', 'err');
    payload.multipliers = multipliers;
  }
  await withLoading(btn, async () => {
    try { await API.saveGatewayPricing(payload); toast('价格目录已保存'); await render(current); }
    catch (err) { toast(err.message, 'err'); }
  });
}

// P0-1 失败诊断：按 Key / 账号 / trace 过滤，只看失败请求（错误码 / 上游原话 / 耗时 / TTFT，已脱敏）
function gatewayFailures(state) {
  const f = _failFilter;
  const data = state.failures || { items: [], total: 0 };
  const keys = state.keys || [];
  const accounts = (state.health && state.health.accounts) || [];
  const rows = (data.items || []).map(x => `<tr>
      <td class="muted" title="${esc(x.ts)}">${esc(fmtDT(x.ts))}</td>
      <td><code data-i18n-skip>${esc(x.trace || '—')}</code></td>
      <td><b>${esc(POOL_LABEL[x.pool] || x.pool)}</b><small class="muted" style="display:block">${esc(x.model)}</small></td>
      <td class="wrap">${x.account_id ? `<b data-i18n-skip>${esc(x.account || ('#' + x.account_id))}</b>` : '<span class="muted">—</span>'}</td>
      <td>${x.key_id ? `<span data-i18n-skip>${esc(x.key || ('#' + x.key_id))}</span>` : '<span class="muted">本机</span>'}</td>
      <td>${tag('failed', x.code || '失败')}</td>
      <td class="wrap">${x.error ? `<span class="neg">${esc(x.error)}</span>` : '<span class="muted">—</span>'}</td>
      <td class="num muted">${x.ttft_ms ? x.ttft_ms + ' ms' : '—'}</td>
      <td class="num muted">${x.ms ? x.ms + ' ms' : '—'}</td>
    </tr>`).join('');
  return `<div class="card">
    <div class="card-h"><span class="card-title">失败诊断</span>
      <span class="card-hint">仅失败请求（最新在前，最多 30 条）· 错误信息落库前已脱敏 · 按 Key / 账号 / trace 过滤</span>
      <span class="card-h-actions"><button class="btn sm" type="button" data-act="gw-fail-refresh">${Icon('refresh', 13)}刷新</button></span></div>
    <div class="card-b">
      <div class="toolbar" style="display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-bottom:12px">
        <select id="gw-fail-key" aria-label="按 Key 筛选失败" style="min-width:140px">
          <option value="">全部 Key</option>
          ${keys.map(k => `<option value="${k.id}"${String(f.key_id) === String(k.id) ? ' selected' : ''}>${esc(k.label)}</option>`).join('')}
        </select>
        <select id="gw-fail-account" aria-label="按账号筛选失败" style="min-width:150px">
          <option value="">全部账号</option>
          ${accounts.map(a => `<option value="${a.id}"${String(f.account_id) === String(a.id) ? ' selected' : ''}>${esc(a.alias)} #${a.id}</option>`).join('')}
        </select>
        <input id="gw-fail-trace" value="${esc(f.trace || '')}" placeholder="trace（8 位十六进制，响应头 X-AIC-Trace）" maxlength="40" style="min-width:200px;flex:1">
        <button class="btn sm ghost" type="button" data-act="gw-fail-clear">清空筛选</button>
      </div>
      <div class="table-wrap"><table><thead><tr>
        <th>时间</th><th>trace</th><th>池 / 模型</th><th>账号</th><th>Key</th><th>错误码</th><th>上游原话</th><th>TTFT</th><th>耗时</th>
      </tr></thead><tbody>${rows || emptyRow(9, '没有符合条件的失败请求')}</tbody></table></div>
      <p class="hint">共 ${data.total || 0} 条失败${f.trace ? ' · 当前 trace：' + esc(f.trace) : ''}。一条请求换号重试时，多次上游尝试共用同一个 trace，在「请求日志」也能按 trace 搜到成功的尝试。</p>
    </div>
  </div>`;
}

async function pageGateway() {
  let modelRulesErr = '';
  const [state, usage, requests, health, failures, pricing, clients, modelRules] = await Promise.all([
    API.gateway(), API.gatewayUsage(_usageDays),
    API.gatewayRequests({ limit: REQ_PAGE, offset: _reqOffset, ..._reqFilter }),
    API.gatewayPoolHealth(),
    API.gatewayRequests({ status: 'failed', limit: 30, key_id: _failFilter.key_id,
      account_id: _failFilter.account_id, trace: _failFilter.trace }),
    API.gatewayPricing(),
    canUseAdminApi() ? API.gatewayClients() : Promise.resolve(null),
    API.gatewayModelRules().catch(err => { modelRulesErr = (err && err.message) || '加载失败'; return { rules: [], accounts: [] }; }),
  ]);
  const merged = { ...state, ...usage, requests, health, failures, pricing, clients, modelRules, modelRulesErr };
  return { html: gatewayHead(state) + (canUseAdminApi() ? gatewayClientsCard(merged) : '') + (canUseAdminApi() ? gatewaySettings(state) : '')
    + gatewayModelRules(merged) + gatewayPools(state) + gatewayPoolHealth(merged) + gatewayKeys(state.keys) + gatewayUsage(merged)
    + gatewayFailures(merged) + gatewayRequests(merged), after: () => {
      const root = document.querySelector('#content [data-chart="gw"]');
      if (root && merged.daily.length) {
        const metric = _usageMetric;
        const key = metric === 'tokens' ? 'output_tokens' : (metric === 'cost' ? 'cost' : 'calls');
        const cost = metric === 'cost';
        renderChart(root, merged.daily.map(d => ({ label: d.date.slice(5), value: Number(d[key] || 0) })),
          { unit: cost ? (merged.currency || 'USD') + ' 估算成本' : (metric === 'tokens' ? '出词 tokens' : '次请求'),
            tip: p => cost
              ? `<b>${fmtCost(p.value, merged.currency || 'USD')}</b> ${esc(merged.currency || 'USD')} · ${esc(p.label)}`
              : `<b>${p.value}</b> ${metric === 'tokens' ? 'tokens' : '次'} · ${esc(p.label)}` });
      } else if (root) {
        root.innerHTML = '';
      }
      // F51 预设按钮不走 app.js 的动作表：页面自己绑
      document.querySelector('#content [data-gw-privacy]')?.addEventListener('click', ev => addPrivacyHeaders(ev.currentTarget));
    } };
}

async function openNewKey() {
  openModal('生成网关 Key', `
    <label class="field">名称<input id="k-label" placeholder="例如：本机 Claude Code" maxlength="40"></label>
    <div class="form-grid">
      <label class="field">类型<select id="k-kind">
        <option value="sub">子 Key（可限配额与账号）</option><option value="master">主 Key（不限）</option></select></label>
      <label class="field">每天请求数<input id="k-limit" type="number" min="0" value="0"><small class="hint">0 表示不限</small></label>
      <label class="field">总请求上限<input id="k-total" type="number" min="0" value="0"><small class="hint">0 表示不限</small></label>
      <label class="field">到期时间（可选）<input id="k-expires" type="datetime-local"><small class="hint">留空表示永不过期</small></label>
    </div>
    <label class="field">限定账号（留空表示全部）<input id="k-accounts" placeholder="账号 ID，逗号分隔"></label>
    <label class="field">限定模型（留空表示全部，逗号分隔，支持 * 通配）<input id="k-models" placeholder="例如 wb-pro, workbuddy/*"></label>
    <div class="field"><span class="field-label">限定池（不选表示全部池）</span>
      <div class="check-grid">${Object.entries(POOL_LABEL).map(([key, name]) =>
        `<label class="check"><input type="checkbox" name="k-pool" value="${key}"><span>${esc(name)}</span></label>`).join('')}</div>
    </div>
    <div class="form-foot stick"><span class="hint">生成后只显示这一次。</span>
      <button class="btn primary" data-act="gw-create-key">${Icon('check', 14)}生成</button></div>`);
}

async function createKey(btn) {
  const accounts = (document.getElementById('k-accounts').value || '').split(/[,，\s]+/).filter(Boolean);
  const models = (document.getElementById('k-models').value || '').split(/[,，\s]+/).filter(Boolean);
  const pools = [...document.querySelectorAll('#modal-root input[name="k-pool"]:checked')].map(cb => cb.value);
  const expiresRaw = document.getElementById('k-expires').value;
  try {
    const r = await withLoading(btn, () => API.createGatewayKey({
      label: document.getElementById('k-label').value.trim() || '未命名',
      kind: document.getElementById('k-kind').value,
      daily_limit: Number(document.getElementById('k-limit').value || 0),
      total_limit: Number(document.getElementById('k-total').value || 0),
      expires_at: expiresRaw ? expiresRaw : null,
      models,
      pool_scope: pools,
      allow_accounts: accounts.map(Number),
    }));
    openModal('Key 已生成', `
      <p class="hint">把它填到工具的 API Key 里，Base URL 用网关地址。关掉这个窗口就再也看不到完整 Key 了。</p>
      <div class="login-url"><input readonly value="${esc(r.key)}" aria-label="网关 Key">
        <button class="btn sm" data-act="copy-login-url">复制</button></div>
      <div class="form-foot"><button class="btn" data-act="close-modal">我已保存</button></div>`);
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}

async function saveGateway(btn) {
  const body = { gateway_enabled: !!document.getElementById('gw-enabled').checked };
  document.querySelectorAll('#content [data-gw]').forEach(input => {
    const key = input.dataset.gw;
    if (key === 'gateway_pool_order' || key === 'gateway_ip_allowlist' || key === 'gateway_ip_blacklist') {
      body[key] = input.value.split(/[,，\s]+/).filter(Boolean);
    } else if (key === 'gateway_extra_headers') {
      try { body[key] = parseHeaderLines(input.value); } catch (err) { return toast(err.message, 'err'); }
    } else if (key === 'gateway_strategy' || key === 'gateway_cross_domain' || key === 'gateway_reasoning_effort_default') {
      body[key] = input.value;
    } else {
      body[key] = Number(input.value);
    }
  });
  const routes = {};
  document.querySelectorAll('#gw-routes [data-route-row]').forEach(row => {
    const model = row.querySelector('[data-rm]').value.trim();
    const pool = row.querySelector('[data-rp]').value.trim().toLowerCase();
    const upstream = (row.querySelector('[data-ru]')?.value || '').trim();
    const caps = (row.querySelector('[data-rc]')?.value || '').trim();
    if (!model || (!pool && !upstream && !caps)) return;
    routes[model] = { ...(pool ? { pool } : {}), ...(upstream ? { model: upstream } : {}), ...(caps ? { caps } : {}) };
    if (Object.keys(routes[model]).length === 1 && pool) routes[model] = pool;   // 只填了池，保持字符串写法
  });
  body.gateway_model_routes = routes;
  try {
    await withLoading(btn, () => API.saveGateway(body));
    toast('网关设置已保存');
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}
