// 通知与平台
const EVENT_NAME = {
  expire_critical: '积分过期·紧急', expire_warn: '积分过期·预警', checkin_failed: '签到没成功', no_session: '登录失效',
  restricted: '账号受限', cred_expiring: '登录凭证将过期', daily_report: '日报', test: '测试',
};
// 通知记录的筛选：'' 全部，'alerts' 只看告警，其余是事件名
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
      </div>
      <p class="hint">被限流、网络不通这类还会自动补跑的不算问题，等当天补跑结束仍没成才报。登录凭证只提醒不能自动续期的（凭据里没有续期令牌的）；到点时没开机，日报会在下次启动时补发。</p>
    </div>
  </div>`;
}

function notesTable(notes, channels) {
  const names = { none: ['alert', '未配置渠道'] };
  channels.forEach(c => { names[c.key] = [c.icon, c.name]; });
  const filter = (key, label) =>
    `<button class="chip chip-btn${_noteFilter === key ? ' active' : ''}" type="button" data-act="filter-notes" data-arg="${key}">${label}</button>`;
  const rows = notes.map(n => {
    const [icon, name] = names[n.channel] || ['bell', n.channel];
    return `<tr>
      <td><span class="chip">${Icon(icon, 13)}${esc(name)}</span></td>
      <td>${tag({ critical: 'red', warn: 'warn' }[n.level] || 'accent', EVENT_NAME[n.event] || n.event || '通知')}</td>
      <td><div class="cell-inline"><b>${esc(n.title || '—')}</b>${n.error ? `<small title="${esc(n.error)}">${esc(n.error)}</small>` : ''}</div></td>
      <td>${tag(n.status)}</td>
      <td class="num muted">${n.sent_at ? fmtDT(n.sent_at) : '—'}</td>
    </tr>`;
  }).join('');
  return `<div class="card">
    <div class="card-h"><span class="card-title">通知记录</span><span class="card-hint">最近 200 条</span>
      <span class="card-h-actions">${filter('', '全部')}${filter('alerts', '只看告警')}${filter('daily_report', '日报')}</span></div>
    <div class="card-b" style="padding-top:6px"><div class="table-wrap"><table>
      <thead><tr><th>渠道</th><th>事件</th><th>标题</th><th>状态</th><th>时间</th></tr></thead>
      <tbody>${rows || emptyRow(5, '暂无通知记录', 'bell')}</tbody>
    </table></div></div>
  </div>`;
}

async function openReportPreview() {
  try {
    const r = await API.reportPreview();
    openModal('今天的日报', `
      <p class="hint">这是现在发出去会看到的内容。预览本身不发送。</p>
      <ul class="report-lines">${r.data.lines.map(line => `<li>${esc(line)}</li>`).join('')}</ul>
      <div class="form-foot stick"><span class="hint">${esc(r.data.title)}</span>
        <button class="btn primary" data-act="send-report">${Icon('send', 14)}立即发送</button></div>`);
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

async function pageSettings() {
  const [cfg, notes, catalog] = await Promise.all([
    API.notifyConfig(), API.notifications(_noteFilter), getActions(true), getPlatforms()]);
  const real = _platforms.filter(p => p.real);
  const pending = _platforms.filter(p => p.verified && !p.real);
  const rest = _platforms.filter(p => !p.verified);

  return `
    <form id="notify-form" class="notify-form" autocomplete="off">
      ${eventsCard(cfg)}
      <div class="channels">${cfg.channels.map(channelCard).join('')}</div>
      <div class="form-foot notify-foot"><span class="hint">密钥在本机加密保存，留空表示不修改。桌面端也可以用环境变量 AICTRL_SMTP_* / AICTRL_FEISHU_* 配置邮箱和飞书，在面板保存过的项以面板为准。</span>
        <span style="display:flex;gap:8px"><button class="btn" type="button" data-act="preview-report">${Icon('file', 14)}查看今天的日报</button>
          <button class="btn primary" type="submit">${Icon('check', 14)}保存通知设置</button></span></div>
    </form>
    ${notesTable(notes, cfg.channels)}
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
