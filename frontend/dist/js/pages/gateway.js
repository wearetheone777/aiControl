// API 网关：开关与设置、Key 管理、池状态、用量统计
const POOL_LABEL = { workbuddy: 'WorkBuddy', trae: 'Trae', qoder: 'Qoder', codearts: 'CodeArts', badazi: '百度搭子' };
const PROTOCOL_LABEL = { openai: 'OpenAI', anthropic: 'Anthropic', codex: 'Codex' };
let _usageDays = 7;

function gatewayHead(state) {
  const tone = state.enabled ? 'ok' : 'gray';
  return `<div class="card">
    <div class="card-h"><span class="card-title">API 网关</span>
      <span class="card-hint">把账号池的额度以 OpenAI / Anthropic / Codex 兼容协议给本机其他工具用</span>
      <span class="card-h-actions">${tag(tone, state.enabled ? '已开启' : '已关闭')}</span></div>
    <div class="card-b">
      <label class="check"><input type="checkbox" id="gw-enabled"${state.enabled ? ' checked' : ''}>
        <span><b>开启网关</b><small>关闭时 /gateway 一律回 404，账号不会被外部工具消耗</small></span></label>
      <div class="backup-nums" style="margin-top:14px">
        <span>Base URL<b class="sm">${esc(state.base_url)}</b><small>工具里填这个，模型名可写 <code>池/模型</code> 指定走哪个池</small></span>
        <span>监听<b>${state.loopback ? tag('ok', '仅本机') : tag('orange', '非环回')}</b>
          <small>${state.loopback ? '只有这台电脑能连' : (state.needs_key ? '还没建 Key，开启后任何人都能连——先建 Key' : '已建 Key，请确认每个 Key 的配额')}</small></span>
        <span>已接入池<b>${state.registered.length}</b><small>${state.registered.map(p => POOL_LABEL[p] || p).join('、') || '无'}</small></span>
        <span>近 7 天<b>${state.totals.calls} 次</b><small>失败 ${state.totals.failed} · 出词 ${state.totals.output_tokens} tokens</small></span>
      </div>
      <p class="hint">网关用的是账号库里保存的凭据，与签到共用同一套续期逻辑；网关请求本身就算账号活跃，不另发保活请求。
        上游会按请求指纹拦截非官方客户端（11128）：aiControl 收到即停、给该池冷却 10 分钟并告警，不改写请求绕过判定。
        按平台自己的说明，反复触发可能导致账号被封。</p>
    </div>
  </div>`;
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
        ${num('gateway_keep_balance', '余额保留阈值', '低于这个余额的账号不参与网关')}
        ${num('gateway_account_concurrency', '单账号并发', '同一个账号同时跑几个请求')}
        ${num('gateway_max_switches', '每请求最多换号', '首字发出后不再换号')}
        ${num('gateway_sticky_minutes', '会话粘连（分钟）', '同一会话在这段时间内固定用同一个账号')}
        ${num('gateway_keepalive_seconds', 'SSE 空闲（秒）', '上游安静多久发一次 keep-alive 注释帧')}
        ${num('gateway_timeout_seconds', '上游超时（秒）', '整个请求的等待上限')}
        ${num('gateway_probe_minutes', '冷却测活间隔（分钟）', '每这么久对冷却中的账号只读探测一次，恢复了提前放回池子；0 = 关闭')}
      </div>
      <div class="section-h" style="margin-top:18px"><span>池顺序</span><span class="card-hint">${order}</span></div>
      <label class="field">跨池顺序（逗号分隔，靠前的先用）
        <input data-gw="gateway_pool_order" value="${esc((s.gateway_pool_order || []).join(', '))}"></label>
      <div class="section-h" style="margin-top:18px"><span>来源 IP 白名单</span>
        <span class="card-hint">留空表示允许所有来源；填 IP 或 CIDR（逗号分隔，如 192.168.1.0/24），只放行列表里的来源</span></div>
      <label class="field">网关来源 IP 白名单
        <input data-gw="gateway_ip_allowlist" value="${esc((s.gateway_ip_allowlist || []).join(', '))}" placeholder="留空不限，例如 127.0.0.1, 192.168.1.0/24"></label>
      <div class="section-h" style="margin-top:18px"><span>模型路由</span>
        <span class="card-hint">把公开模型名指到某个池并（可选）改写上游模型名；优先于跨池顺序，也列在 /v1/models</span></div>
      <div id="gw-routes">${routes.length ? routes.map(([model, target]) => {
        const pool = typeof target === 'string' ? target : (target.pool || '');
        const up = typeof target === 'string' ? '' : (target.model || '');
        return `<div class="field-row" data-route-row><input data-rm value="${esc(model)}" placeholder="公开模型名" maxlength="60">
          <input data-rp value="${esc(pool)}" placeholder="池，如 workbuddy" maxlength="20">
          <input data-ru value="${esc(up)}" placeholder="上游模型名（可空）" maxlength="60"></div>`;
      }).join('') : ''}</div>
      <div class="form-foot"><span class="hint">改完点保存；下一批请求就按新设置选号。</span>
        <button class="btn" type="button" data-act="gw-add-route">${Icon('zap', 13)}加一条路由</button>
        <button class="btn primary" type="button" data-act="save-gateway">${Icon('check', 14)}保存网关设置</button></div>
    </div>
  </div>`;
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
      <div class="row-main"><b>${esc(c.alias)}</b><small>${esc(c.reason)} · ${c.retry_after} 秒后恢复${esc(probe(c))}</small></div>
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

function gatewayKeys(keys) {
  const row = k => `<div class="channel">
    <div class="row-main"><b>${esc(k.label)}${k.master ? tag('accent', '主 Key') : ''}${k.enabled ? '' : tag('gray', '已禁用')}${k.expired ? tag('failed', '已过期') : ''}</b>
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
      <p class="hint">Key 只在生成那一次显示，库里存的是哈希。主 Key 不限账号；子 Key 可以设每日请求数与账号白名单。
        监听地址改成非环回后必须至少有一个启用的 Key。</p></div>
  </div>`;
}

function gatewayUsage(state) {
  const t = state.totals;
  const latency = (r, key) => (r[key] ? r[key] + ' ms' : '—');
  const table = (title, rows, nameKey) => `<div><div class="section-h"><span>${title}</span></div>
    <div class="table-wrap"><table><thead><tr><th></th><th>次数</th><th>出词</th><th>P50</th><th>P95</th><th>失败</th></tr></thead><tbody>
      ${rows.length ? rows.map(r => `<tr><td><b>${esc(nameKey === 'account' ? (r.name ? '账号 #' + r.name : '未记账号') : r.name)}</b></td>
        <td class="num muted">${r.calls}</td><td class="num muted">${r.output_tokens}</td>
        <td class="num muted">${latency(r, 'p50_ms')}</td><td class="num muted">${latency(r, 'p95_ms')}</td>
        <td class="${r.failed ? 'neg' : 'muted'}">${r.failed}</td></tr>`).join('') : emptyRow(6, '还没有请求')}</tbody></table></div></div>`;
  const errors = state.recent.filter(r => r.status !== 'ok').slice(0, 8);
  return `<div class="card">
    <div class="card-h"><span class="card-title">用量</span>
      <span class="card-hint">近 ${state.days} 天 · 记录保留 90 天</span>
      <span class="card-h-actions">${[7, 14, 30].map(d => `<button class="chip chip-btn${d === state.days ? ' active' : ''}"
        type="button" data-act="gw-days" data-arg="${d}">${d} 天</button>`).join('')}</span></div>
    <div class="card-b">
      <div class="backup-nums">
        <span>请求<b>${t.calls}</b><small>失败 ${t.failed}</small></span>
        <span>入词<b>${t.input_tokens}</b><small>缓存命中 ${t.cached_tokens}</small></span>
        <span>出词<b>${t.output_tokens}</b><small>credits ${t.credits}</small></span>
        <span>P50 / P95<b>${t.p50_ms} / ${t.p95_ms} ms</b><small>首字 ${t.p50_ttft_ms} / ${t.p95_ttft_ms} ms</small></span>
      </div>
      <div class="grid-2" style="margin-top:14px">${table('按池', state.by_pool, 'pool')}${table('按模型', state.by_model, 'model')}</div>
      <div class="grid-2">${table('按账号', state.by_account, 'account')}${table('按 Key', state.by_key, 'key')}</div>
      <div class="section-h" style="margin-top:16px"><span>每日</span></div>
      <div class="chart" data-chart="gw"></div>
      <div class="section-h" style="margin-top:16px"><span>最近失败</span></div>
      ${errors.length ? errors.map(r => `<div class="channel"><div class="row-main">
        <b>${esc(POOL_LABEL[r.pool] || r.pool)} · ${esc(r.model)}</b>
        <small>${esc(r.error || r.code)} · ${fmtDT(r.ts)}${r.account_id ? ' · 账号 #' + r.account_id : ''}</small></div>
        ${tag('failed', r.code || r.status)}</div>`).join('') : '<p class="hint">还没有失败记录。</p>'}
    </div>
  </div>`;
}

async function pageGateway() {
  const state = await API.gateway();
  const usage = await API.gatewayUsage(_usageDays);
  const merged = { ...state, ...usage };
  return { html: gatewayHead(state) + gatewaySettings(state) + gatewayPools(state) + gatewayKeys(state.keys)
    + gatewayUsage(merged), after: () => {
      const root = document.querySelector('#content [data-chart="gw"]');
      if (root && merged.daily.length) {
        renderChart(root, merged.daily.map(d => ({ label: d.date.slice(5), value: d.calls })),
          { unit: '次请求', tip: p => `<b>${p.value}</b> 次 · ${esc(p.label)}` });
      } else if (root) {
        root.innerHTML = '';
      }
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
    if (key === 'gateway_pool_order' || key === 'gateway_ip_allowlist') {
      body[key] = input.value.split(/[,，\s]+/).filter(Boolean);
    } else if (key === 'gateway_strategy') {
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
    if (!model || (!pool && !upstream)) return;
    routes[model] = upstream ? { ...(pool ? { pool } : {}), model: upstream } : pool;
  });
  body.gateway_model_routes = routes;
  try {
    await withLoading(btn, () => API.saveGateway(body));
    toast('网关设置已保存');
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}
