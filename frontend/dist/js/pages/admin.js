// P11 多用户：用户管理 + 审计日志 + 全局设置。仅 role=admin 可见。
// 所有增删改按钮走 app.js 的 ACT 表（data-act），保持和现有页面一致的事件委托。

const ROLE_NAME = { admin: '管理员', user: '普通用户' };
const AUDIT = { limit: 50, offset: 0, username: '', action: '' };
// 与归属相关的审计动作给可读文案；没登记的动作照旧只显示动作码（筛选与排障都按码走）。
// 中文写在这里、英文登记在 js/i18n-en.js（零构建面板的既有 i18n 口径）。
const AUDIT_ACTION_LABEL = {
  gateway_keys_owner_adopt_admin: '网关 Key 归属回填（归给管理员）',
  legacy_orphan_backfill: '存量无主行回填',
  legacy_orphan_backfill_failed: '存量无主行回填失败',
};
// 可读名 + 灰色动作码：只给中文名的话管理员就没法按动作码搜索了
function auditActionCell(action) {
  const code = action || '—';
  const label = AUDIT_ACTION_LABEL[code];
  if (!label) return `<span data-i18n-skip>${esc(code)}</span>`;
  return `${label} <small class="muted" data-i18n-skip>${esc(code)}</small>`;
}

function adminUsersCard(users) {
  const rows = (users || []).map(u => `<tr>
    <td><div class="cell-person">${avatar(u.username, String(u.id))}<div><b>${esc(u.username)}</b><small>ID ${u.id}</small></div></div></td>
    <td>${tag(u.role === 'admin' ? 'accent' : 'gray', ROLE_NAME[u.role] || u.role || '—')}</td>
    <td>${tag(u.disabled ? 'failed' : 'ok', u.disabled ? '已停用' : '启用中')}</td>
    <td class="muted">${esc(fmtDT(u.created_at))}</td>
    <td class="muted">${esc(fmtDT(u.last_login))}</td>
    <td>
      <button class="btn sm ghost" data-act="user-toggle" data-id="${u.id}" data-disabled="${u.disabled ? 1 : 0}">${u.disabled ? '启用' : '停用'}</button>
      <button class="btn sm ghost" data-act="user-role" data-id="${u.id}" data-name="${esc(u.username)}" data-role="${esc(u.role)}">改角色</button>
      <button class="btn sm ghost" data-act="user-reset" data-id="${u.id}" data-name="${esc(u.username)}">重置密码</button>
      <button class="btn sm ghost danger" data-act="user-del" data-id="${u.id}" data-name="${esc(u.username)}">删除</button>
    </td></tr>`).join('');
  return `<div class="card">
    <div class="card-h"><span class="card-title">用户管理</span><span class="card-hint">共 ${(users || []).length} 个账号</span></div>
    <div class="card-b">
      <div class="table-wrap"><table>
        <thead><tr><th>用户</th><th>角色</th><th>状态</th><th>创建时间</th><th>最近登录</th><th>操作</th></tr></thead>
        <tbody>${rows || emptyRow(6, '还没有用户', 'users')}</tbody>
      </table></div>
      <div class="section-h" style="margin-top:18px"><span>新建用户</span></div>
      <form id="admin-new-user" class="admin-new-user" autocomplete="off">
        <label class="field">用户名<input name="username" maxlength="40" required placeholder="登录用户名"></label>
        <label class="field">密码<input name="password" type="password" autocomplete="new-password" required placeholder="初始密码"></label>
        <label class="field" style="max-width:130px">角色<select name="role">
          <option value="user">普通用户</option><option value="admin">管理员</option></select></label>
        <button class="btn primary" type="submit">${Icon('zap', 14)}创建用户</button>
      </form>
    </div>
  </div>`;
}

function adminOrphansCard(orphans) {
  if (orphans && orphans.error) {
    return `<div class="card"><div class="card-b">${emptyBlock('孤儿数据加载失败：' + orphans.error, 'alert')}${retryBlock()}</div></div>`;
  }
  if (!orphans || !orphans.length) return '';
  const rows = orphans.map(o => `<tr>
    <td><b>#${o.owner_id}</b></td>
    <td>账号 ${o.accounts || 0} · 任务 ${o.tasks || 0}</td>
    <td>签到 ${o.checkin_records || 0} · 流水 ${o.point_ledgers || 0}</td>
    <td>共 ${o.total || 0} 条</td>
    <td><button class="btn sm ghost" data-act="orphan-transfer" data-id="${o.owner_id}">转移</button>
      <button class="btn sm ghost danger" data-act="orphan-purge" data-id="${o.owner_id}">清空</button></td>
  </tr>`).join('');
  return `<div class="card">
    <div class="card-h"><span class="card-title">孤儿数据</span><span class="card-hint">用户已删除但业务数据还在，仅管理员可见</span></div>
    <div class="card-b">
      <div class="table-wrap"><table>
        <thead><tr><th>Owner</th><th>账号 / 任务</th><th>签到 / 流水</th><th>总量</th><th>操作</th></tr></thead>
        <tbody>${rows}</tbody>
      </table></div>
      <p class="hint">可以转给现有用户，或直接清空；清空不可恢复。</p>
    </div>
  </div>`;
}


function adminAuditCard(logs, total) {
  const items = logs || [];
  total = total || 0;
  const pages = Math.max(1, Math.ceil(total / AUDIT.limit));
  const page = Math.floor(AUDIT.offset / AUDIT.limit) + 1;
  const rows = items.map(l => `<tr>
    <td class="muted">${esc(fmtDT(l.ts))}</td>
    <td><b>${esc(l.username || '—')}</b></td>
    <td>${auditActionCell(l.action)}</td>
    <td><div class="cell-inline"><span>${esc(l.detail || '')}</span></div></td>
    <td class="muted">${esc(l.ip || '—')}</td>
  </tr>`).join('');
  return `<div class="card">
    <div class="card-h"><span class="card-title">审计日志</span><span class="card-hint">共 ${total} 条</span></div>
    <div class="card-b" style="padding-top:6px">
      <div class="admin-new-user" style="margin-bottom:12px">
        <label class="field">用户<input id="audit-username" value="${esc(AUDIT.username)}" placeholder="按用户名筛选"></label>
        <label class="field">动作<input id="audit-action" value="${esc(AUDIT.action)}" placeholder="如 login / user.create"></label>
        <button class="btn" data-act="audit-filter">筛选</button>
        <button class="btn ghost" data-act="audit-reset">重置</button>
      </div>
      <div class="table-wrap"><table>
        <thead><tr><th>时间</th><th>用户</th><th>动作</th><th>详情</th><th>来源 IP</th></tr></thead>
        <tbody>${rows || emptyRow(5, '没有匹配的审计日志')}</tbody>
      </table></div>
      <div class="form-foot">
        <span class="hint">第 ${page}/${pages} 页</span>
        <span>
          <button class="btn sm ghost" data-act="audit-page" data-offset="${Math.max(0, AUDIT.offset - AUDIT.limit)}"${AUDIT.offset <= 0 ? ' disabled' : ''}>上一页</button>
          <button class="btn sm ghost" data-act="audit-page" data-offset="${AUDIT.offset + AUDIT.limit}"${page >= pages ? ' disabled' : ''}>下一页</button>
        </span>
      </div>
    </div>
  </div>`;
}

function adminSettingsCard(cfg) {
  const c = cfg || { registration_enabled: false, session_days: 7 };
  return `<div class="card">
    <div class="card-h"><span class="card-title">全局设置</span></div>
    <div class="card-b">
      <label class="check inline"><input type="checkbox" id="admin-registration"${c.registration_enabled ? ' checked' : ''}><span><b>开放注册</b></span></label>
      <label class="field" style="max-width:220px;margin-top:12px">会话有效期（天）
        <input id="admin-session-days" type="number" min="1" max="365" value="${Number(c.session_days) || 7}"></label>
      <p class="hint">会话天数改动后，之后新登录的会话按新设置过期；已有会话的有效期不变。</p>
      <div class="form-foot"><span class="hint">注册开关由服务端控制，客户端只保存这个标志。</span>
        <button class="btn primary" data-act="settings-save">${Icon('check', 14)}保存设置</button></div>
    </div>
  </div>`;
}

async function pageAdmin() {
  // 角色判断在 app.js 里已经挡过一次，这一层再兜一次：非 admin 不给拉管理接口
  if (!AUTH.user || AUTH.user.role !== 'admin') {
    return `<div class="card"><div class="card-b">${emptyBlock('只有管理员可以查看用户与审计', 'alert')}</div></div>`;
  }
  let users = [], logs = [], settings = null, orphans = [];
  try {
    [users, logs, settings, orphans] = await Promise.all([
      API.adminUsers(), API.audit(AUDIT.limit, AUDIT.offset, AUDIT.username, AUDIT.action),
      API.adminSettings(), API.adminOrphans().catch(err => ({ error: err.message })),
    ]);
  } catch (err) {
    return `<div class="card"><div class="card-b">${emptyBlock('加载失败：' + err.message, 'alert')}${retryBlock()}</div></div>`;
  }
  return adminUsersCard(users) + adminOrphansCard(orphans)
    + adminAuditCard(logs.items || [], logs.total || 0) + adminSettingsCard(settings);
}
