// P11 多用户：登录 / 初始化管理员。single 模式下这一层完全不挂载。
const AUTH = { mode: 'single', config: null, user: null, initialized: false, registering: false };

// 把登录后的会话落到 sessionStorage，后续所有 API 请求由 API.req 自动带 Bearer
function authStoreSession(data) {
  if (data && data.token) sessionStorage.setItem('aic_session', data.token);
  if (data && data.user) AUTH.user = data.user;
}

function authClearSession() {
  sessionStorage.removeItem('aic_session');
  AUTH.user = null;
}

function authToken() {
  return sessionStorage.getItem('aic_session');
}

// 渲染全屏登录容器。auth-root 本身是可见的开关，由 app.js 控制。
function pageLogin() {
  const initializing = AUTH.config && AUTH.config.initialized === false;
  const registering = !initializing && !!(AUTH.registering && AUTH.config && AUTH.config.registration_enabled);
  const setupRequired = !!(initializing && AUTH.config && AUTH.config.setup_required);
  const canRegister = !initializing && !!(AUTH.config && AUTH.config.registration_enabled);
  const title = initializing ? '初始化管理员' : (registering ? '注册账号' : '登录 aiControl');
  const sub = initializing
    ? '第一次进入多用户模式，先设置管理员账号。'
    : (registering ? '注册后直接登录，账号和数据只属于你自己。' : '用你的账号登录，继续管理签到平台。');
  const submitText = initializing ? '创建管理员' : (registering ? '注册并登录' : '登录');
  const autocomplete = (initializing || registering) ? 'new-password' : 'current-password';
  const switchHtml = canRegister
    ? `<div class="auth-switch"><a href="#" id="auth-switch">${registering ? '已有账号？去登录' : '还没有账号？注册'}</a></div>`
    : '';
  return `<div class="auth-shell">
    <div class="auth-card card">
      <div class="auth-brand"><span class="brand-mark"><span data-icon="sparkles"></span></span>
        <div class="brand-text"><b>aiControl</b><small>AI 签到管理平台</small></div></div>
      <h2>${esc(title)}</h2>
      <p class="hint">${esc(sub)}</p>
      <form id="auth-form" autocomplete="on">
        <label class="field">用户名<input name="username" type="text" autocomplete="username" maxlength="40" required autofocus placeholder="用户名"></label>
        <label class="field">密码<input name="password" type="password" autocomplete="${autocomplete}" required placeholder="密码"></label>
        ${registering ? '<label class="field">确认密码<input name="confirm" type="password" autocomplete="new-password" required placeholder="再输一次密码"></label>' : ''}
        ${setupRequired ? '<label class="field">初始化令牌<input name="setup_token" type="text" autocomplete="off" required placeholder="部署时设置的 AICTRL_SETUP_TOKEN"></label>' : ''}
        <div id="auth-error" class="auth-error" role="alert"></div>
        <button class="btn primary auth-submit" type="submit">${Icon(initializing ? 'zap' : 'arrow', 16)}${esc(submitText)}</button>
      </form>
      ${switchHtml}
    </div>
  </div>`;
}

// 挂载表单事件。渲染后调用；每次渲染只绑一次，避免重复提交。
function renderAuthGate() {
  const root = document.getElementById('auth-root');
  if (!root) return;
  const form = document.getElementById('auth-form');
  if (!form) return;
  const switchLink = document.getElementById('auth-switch');
  if (switchLink) {
    switchLink.onclick = e => {
      e.preventDefault();
      AUTH.registering = !AUTH.registering;
      showAuthGate(AUTH.config);
    };
  }
  form.onsubmit = async e => {
    e.preventDefault();
    const btn = form.querySelector('[type=submit]');
    const errBox = document.getElementById('auth-error');
    const username = form.querySelector('[name=username]').value.trim();
    const password = form.querySelector('[name=password]').value;
    if (errBox) errBox.textContent = '';
    if (!username || !password) {
      if (errBox) errBox.textContent = '用户名和密码都要填';
      return;
    }
    const initializing = AUTH.config && AUTH.config.initialized === false;
    const registering = !initializing && !!(AUTH.registering && AUTH.config && AUTH.config.registration_enabled);
    const confirm = form.querySelector('[name=confirm]');
    if (registering && confirm && confirm.value !== password) {
      if (errBox) errBox.textContent = '两次输入的密码不一致';
      return;
    }
    const setupInput = form.querySelector('[name=setup_token]');
    try {
      let data;
      if (initializing) {
        data = await withLoading(btn, () => API.authInit({
          username, password, setup_token: setupInput ? setupInput.value : '',
        }));
      } else if (registering) {
        data = await withLoading(btn, async () => {
          await API.authRegister({ username, password });
          return API.authLogin({ username, password });
        });
      } else {
        data = await withLoading(btn, () => API.authLogin({ username, password }));
      }
      authStoreSession(data);
      // 初始化成功后就不再是未初始化状态
      if (initializing && AUTH.config) AUTH.config.initialized = true;
      AUTH.registering = false;
      if (typeof window.onAuthenticated === 'function') window.onAuthenticated(data);
    } catch (err) {
      if (errBox) errBox.textContent = err.message || '操作失败';
      toast(err.message || '操作失败', 'err');
    }
  };
}
