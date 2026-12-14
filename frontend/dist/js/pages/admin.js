// P11 多用户：用户管理 + 审计日志 + 全局设置。仅 role=admin 可见。
// 所有增删改按钮走 app.js 的 ACT 表（data-act），保持和现有页面一致的事件委托。

const ROLE_NAME = { admin: '管理员', user: '普通用户' };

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

function adminAuditCard(logs) {
  const rows = (logs || []).map(l => `<tr>
    <td class="muted">${esc(fmtDT(l.ts))}</td>
    <td><b>${esc(l.username || '—')}</b></td>
    <td>${esc(l.action || '—')}</td>
    <td><div class="cell-inline"><span>${esc(l.detail || '')}</span></div></td>
    <td class="muted">${esc(l.ip || '—')}</td>
  </tr>`).join('');
  return `<div class="card">
    <div class="card-h"><span class="card-title">审计日志</span><span class="card-hint">最近 ${(logs || []).length} 条</span></div>
    <div class="card-b" style="padding-top:6px">
      <div class="table-wrap"><table>
        <thead><tr><th>时间</th><th>用户</th><th>动作</th><th>详情</th><th>来源 IP</th></tr></thead>
        <tbody>${rows || emptyRow(5, '暂无审计日志', 'file')}</tbody>
      </table></div>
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
  let users = [], logs = [], settings = null;
  try {
    [users, logs, settings] = await Promise.all([
      API.adminUsers(), API.audit(200), API.adminSettings(),
    ]);
  } catch (err) {
    return `<div class="card"><div class="card-b">${emptyBlock('加载失败：' + err.message, 'alert')}</div></div>`;
  }
  return adminUsersCard(users) + adminAuditCard(logs) + adminSettingsCard(settings);
}
