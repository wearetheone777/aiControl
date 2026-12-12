// 通知与平台
const SECRET_FIELDS = {
  smtp_password: '授权码',
  feishu_webhook: 'Webhook',
  feishu_secret: '加签密钥',
};
const PLAIN_FIELDS = ['smtp_user', 'smtp_host', 'smtp_port', 'mail_to'];
const NUMBER_FIELDS = ['smtp_port', 'expire_warn_days', 'expire_critical_days'];

function notifyForm(cfg) {
  const text = (name, label, value, attrs = '') =>
    `<label class="field">${label}<input name="${name}" value="${esc(value ?? '')}" ${attrs}></label>`;
  const secret = (name, label, isSet, ph) => `
    <div class="field">
      <div class="field-label"><span>${label}</span>${isSet ? `<span class="tag ok">已设置</span>` : ''}</div>
      <div class="secret-wrap">
        <input name="${name}" type="password" autocomplete="new-password" placeholder="${isSet ? '留空保持不变' : ph}">
        ${isSet ? `<button class="btn sm" type="button" data-act="clear-secret" data-arg="${name}">清除</button>` : ''}
      </div>
    </div>`;
  return `
    <div class="card">
      <div class="card-h"><span class="card-title">通知设置</span><span class="card-hint">保存后立即生效 · 密钥在本机加密存储</span></div>
      <div class="card-b">
        <form id="notify-form" autocomplete="off">
          <div class="form-grid">
            <fieldset>
              <legend>QQ 邮箱</legend>
              ${text('smtp_user', '发件账号', cfg.smtp_user, 'placeholder="12345@qq.com"')}
              ${secret('smtp_password', '授权码', cfg.smtp_password_set, 'QQ 邮箱生成的 SMTP 授权码')}
              ${text('mail_to', '收件人', cfg.mail_to, 'placeholder="默认发给自己"')}
              <div class="field-row">
                ${text('smtp_host', 'SMTP 服务器', cfg.smtp_host)}
                ${text('smtp_port', '端口', cfg.smtp_port, 'type="number" min="1" max="65535"')}
              </div>
              <p class="hint">QQ 邮箱 → 设置 → 账户 → 开启 SMTP 服务并生成授权码（不是 QQ 登录密码）。</p>
            </fieldset>
            <fieldset>
              <legend>飞书机器人</legend>
              ${secret('feishu_webhook', 'Webhook 地址', cfg.feishu_webhook_set, 'https://open.feishu.cn/open-apis/bot/v2/hook/…')}
              ${secret('feishu_secret', '加签密钥（可选）', cfg.feishu_secret_set, '机器人开启签名校验时填写')}
              <p class="hint">目标群 → 设置 → 群机器人 → 添加「自定义机器人」，复制 Webhook 地址。</p>
            </fieldset>
          </div>
          <div class="form-foot">
            <div class="thresh">
              <span>剩余</span><input name="expire_critical_days" type="number" min="0" max="3650" value="${esc(cfg.expire_critical_days)}" aria-label="紧急阈值"><span>天内 → <b class="neg">紧急</b></span>
              <span class="sep">·</span>
              <span>剩余</span><input name="expire_warn_days" type="number" min="0" max="3650" value="${esc(cfg.expire_warn_days)}" aria-label="预警阈值"><span>天内 → <b style="color:var(--warn)">预警</b></span>
            </div>
            <button class="btn primary" type="button" data-act="save-notify"><span data-icon="check"></span>保存设置</button>
          </div>
        </form>
      </div>
    </div>`;
}

async function pageSettings() {
  const [cfg, notes] = await Promise.all([API.notifyConfig(), API.notifications(), getPlatforms()]);
  const channel = (ico, name, desc, on, act) => `
    <div class="channel">
      <span class="stat-ico ${on ? 'accent' : ''}">${Icon(ico, 16)}</span>
      <div class="row-main"><b>${name}</b><small>${desc}</small></div>
      ${tag(on ? 'ok' : 'gray', on ? '已配置' : '未配置')}
      <button class="btn sm" data-act="${act}">发送测试</button>
    </div>`;
  const CH = { email: ['mail', '邮箱'], feishu: ['message', '飞书'] };
  const nrows = notes.map(n => {
    const [ico, name] = CH[n.channel] || ['bell', n.channel];
    return `<tr>
      <td><span class="chip">${Icon(ico, 13)}${name}</span></td>
      <td><div class="cell-inline"><b>${esc(n.title || '—')}</b>${n.error ? `<small title="${esc(n.error)}">${esc(n.error)}</small>` : ''}</div></td>
      <td>${tag(n.status)}</td>
      <td class="num muted">${n.sent_at ? fmtDT(n.sent_at) : '—'}</td>
    </tr>`;
  }).join('');
  const verified = _platforms.filter(p => p.verified), pending = _platforms.filter(p => !p.verified);

  return `
    ${notifyForm(cfg)}
    <div class="grid-2 even">
      <div class="card">
        <div class="card-h"><span class="card-title">通知通道</span><span class="card-hint">过期预警推送</span></div>
        <div class="card-b">
          ${channel('mail', 'QQ 邮箱', 'HTML 邮件，列出账号、积分与过期日', cfg.smtp_configured, 'test-email')}
          ${channel('message', '飞书机器人', '卡片消息，紧急时红色告警', cfg.feishu_configured, 'test-feishu')}
          <div class="channel">
            <span class="stat-ico warn">${Icon('clock', 16)}</span>
            <div class="row-main"><b>预警阈值</b><small>同一笔积分只提醒一次，避免重复打扰</small></div>
            <span class="chip">≤ ${cfg.expire_critical_days} 天 紧急</span><span class="chip">≤ ${cfg.expire_warn_days} 天 预警</span>
          </div>
          <p class="hint">桌面端也可以用环境变量配置：AICTRL_SMTP_USER / AICTRL_SMTP_PASSWORD / AICTRL_MAIL_TO，AICTRL_FEISHU_WEBHOOK（加签用 AICTRL_FEISHU_SECRET）。在面板保存过的项以面板为准。</p>
        </div>
      </div>
      <div class="card">
        <div class="card-h"><span class="card-title">通知记录</span><span class="card-hint">最近 100 条</span></div>
        <div class="card-b" style="padding-top:6px"><div class="table-wrap"><table>
          <thead><tr><th>通道</th><th>标题</th><th>状态</th><th>时间</th></tr></thead>
          <tbody>${nrows || emptyRow(4, '暂无通知记录', 'bell')}</tbody>
        </table></div></div>
      </div>
    </div>
    <div class="card">
      <div class="card-h"><span class="card-title">平台支持</span><span class="card-hint">已验证 ${verified.length} · 待验证 ${pending.length}</span></div>
      <div class="card-b">
        <p class="hint" style="margin-bottom:14px">已验证：有开源实现可参考，可直接接入适配器。待验证：暂未发现可靠的通用签到实现，已预留适配器位。悬停查看说明。</p>
        <div class="pills">${verified.map(x => `<span class="tag ok" title="${esc(x.note)}">${Icon('check', 12)}${esc(x.name)}</span>`).join('')}</div>
        <div class="pills">${pending.map(x => `<span class="tag dashed" title="${esc(x.note)}">${esc(x.name)}</span>`).join('')}</div>
      </div>
    </div>`;
}
