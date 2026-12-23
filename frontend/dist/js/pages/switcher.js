// 客户端账号：本机客户端的登录态切换（P9）。列出检出的客户端、当前登录谁、已建档的账号
const SW_STAGE_LABEL = {
  precheck: '预检', stop: '关闭客户端', backup: '备份当前', restore: '还原快照',
  start: '重启客户端', verify: '校验身份', rollback: '回滚',
};
const SW_STATUS_TAG = { ok: 'ok', warn: 'orange', error: 'red', info: 'gray', running: 'accent' };

function swClientCard(c) {
  const live = c.current || {};
  const current = live.logged_in
    ? `<b>${esc(live.uid)}</b>${live.uid === c.marker ? '' : tag('orange', '与标记不一致')}`
    : `<span class="muted">${esc(live.message || '未登录')}</span>`;
  const slots = (c.slots || []).map(s => swSlotRow(c, s)).join('');
  return `<div class="card">
    <div class="card-h"><span class="card-title">${esc(c.name)}</span>
      <span class="card-hint">${esc(c.layout)} · ${esc(c.exe || '未找到可执行文件')}${c.version ? ' · v' + esc(c.version) : ''}</span>
      <span class="card-h-actions">${c.running ? tag('ok', '运行中') : tag('gray', '未运行')}
        ${tag('accent', c.edition === 'intl' ? '国际版' : '国内版')}</span></div>
    <div class="card-b">
      <div class="backup-nums">
        <span>当前登录<b style="font-size:15px">${current}</b>
          <small>探测 ${esc(c.current ? c.current.message || '只读' : '')}${c.marker ? ' · 面板标记 ' + esc(c.marker) : ''}</small></span>
        <span>已建档<b>${(c.slots || []).length}</b><small>快照按账号两代备份 + last</small></span>
        <span>登录态目录<b class="sm">${esc(c.live_dir)}</b><small>${c.installed ? '只在本机生效' : '这台机器没装这个客户端'}</small></span>
      </div>
      ${swProfileRows(c)}
      ${slots || emptyBlock('还没有建档的账号：先在客户端登录账号，回来后账号会自动出现在上面的「客户端已保存的账号」里，直接点「切换到此账号」即可自动建档', 'user')}
      <div class="form-foot"><span class="hint">${esc(c.note || '')}</span>
        ${c.marker ? `<button class="btn ghost" data-act="sw-rollback" data-key="${esc(c.key)}">${Icon('refresh', 14)}回滚到上一个账号</button>` : ''}
        <button class="btn primary" data-act="sw-snapshot" data-key="${esc(c.key)}">${Icon('user', 14)}为当前账号建档</button></div>
    </div>
  </div>`;
}

// 客户端内已保存的账号档案（百度搭子 DuMate 等多档案客户端）：可直接切换，不要求先建档
function swProfileRows(client) {
  const profiles = client.profiles || [];
  if (!profiles.length) return '';
  const rows = profiles.map(p => `<div class="channel">
    <div class="row-main"><b><span data-i18n-skip>${esc(p.name || p.uid)}</span>${p.active ? ' ' + tag('accent', '当前登录') : ''}</b>
      <small>${esc(p.uid)}${p.source ? ' · ' + esc(p.source) : ''} · ${p.has_cookies ? (p.has_snapshot ? '已有快照' : p.has_credential ? '可用账号库凭据自动建档' : '已保存登录态') : '没有保存 Cookie'}</small></div>
    ${p.active ? '' : (p.has_cookies
      ? `<button class="btn sm primary" data-act="sw-switch" data-key="${esc(client.key)}" data-uid="${esc(p.uid)}"
          data-name="${esc(client.name)}">${Icon('play', 12)}切换到此账号</button>`
      : tag('orange', '缺少 Cookie，请重新登录'))}
  </div>`).join('');
  return `<div class="section-h" style="margin-top:14px"><span>客户端已保存的账号档案</span>
    <span class="card-hint">在客户端里登录过的账号会自动出现在这里，可直接切换</span></div>${rows}`;
}

function swSlotRow(client, slot) {
  const bound = slot.account
    ? (slot.account.alias ? `<b data-i18n-skip>${esc(slot.account.alias)}</b>` : `<b>账号 #${slot.account.account_id}</b>`)
    : '<span class="muted">未绑定账号</span>';
  const isCurrent = client.marker && client.marker === slot.uid;
  return `<div class="channel">
    <div class="row-main"><b>${esc(slot.uid)}${isCurrent ? tag('accent', '当前标记') : ''}</b>
      <small>${bound} · ${slot.files} 个文件 · 保存于 ${slot.saved_at ? fmtDT(slot.saved_at) : '未知'}
        ${slot.probed_uid && slot.probed_uid !== slot.uid ? ' · ' + tag('orange', '保存时身份是 ' + esc(slot.probed_uid)) : ''}</small></div>
    <span style="display:flex;gap:6px">
      <button class="btn sm ghost" data-act="sw-bind" data-key="${esc(client.key)}" data-uid="${esc(slot.uid)}">绑定账号</button>
      <button class="btn sm primary" data-act="sw-switch" data-key="${esc(client.key)}" data-uid="${esc(slot.uid)}"
        data-name="${esc(client.name)}">${Icon('play', 12)}切换到此账号</button></span>
  </div>`;
}

async function pageSwitcher() {
  const data = await API.switcherClients();
  if (!data.supported) {
    return `<div class="card">${emptyBlock(data.reason || '这台设备不支持登录态切换：只有 Windows 桌面端能操作客户端登录态', 'alert')}</div>`;
  }
  const installed = data.clients.filter(c => c.installed);
  const missing = data.clients.filter(c => !c.installed);
  const missingLine = missing.length ? `<p class="hint">这台机器没装：${missing.map(c => esc(c.name)).join('、')}。
    装了之后会自动出现在这里；路径不对可以在数据目录的 switcher-clients/ 下放一份同名覆盖配置。</p>` : '';
  return `<div class="card">
      <div class="card-h"><span class="card-title">怎么用</span>
        <span class="card-hint">整文件快照还原，不解密、不改写客户端登录态</span></div>
      <div class="card-b"><p class="hint" style="margin:0">
        在客户端里登录过的账号会自动出现在下面的列表里，直接点「切换到此账号」即可，不用手工建档：
        切换时当前登录的现场会自动存成它自己的快照，目标账号没有快照时用账号库里的凭据按客户端格式自动合成。
        流程是「关闭客户端 → 备份当前 → 清残留 → 还原目标快照 → 重启 → 校验身份」，失败自动回滚；
        想手动给当前登录账号留一份快照，也可以点「为当前账号建档」。切换会关闭并重启客户端，里面的未保存内容可能丢失。
        快照可能有绑定本机与 Windows 用户的内容（DPAPI / safeStorage），换机器后无法还原。</p></div>
    </div>
    ${installed.map(swClientCard).join('') || `<div class="card">${emptyBlock('没有检出可切换的客户端（Trae / WorkBuddy / CodeBuddy / Qoder / 豆包 / 百度搭子）', 'inbox')}</div>`}
    ${missingLine ? `<div class="card"><div class="card-b">${missingLine}</div></div>` : ''}`;
}

function swStepList(steps) {
  return steps.map(s => `<div class="channel"><div class="row-main">
      <b>${esc(SW_STAGE_LABEL[s.stage] || s.stage)} ${tag(SW_STATUS_TAG[s.status] || 'gray', s.status)}</b>
      <small>${esc(s.message)}</small></div></div>`).join('');
}

async function swSnapshot(btn, key) {
  const data = await API.switcherClients();
  const client = data.clients.find(c => c.key === key);
  const live = client && client.current;
  openModal(`为 ${client ? client.name : key} 建档`, `
    <p class="hint">建档会先<b>关闭这个客户端</b>再读它的登录态文件（防止文件锁下拷贝出坏快照），读完自动重启。
      当前探测到客户端登录的是：<b>${live && live.logged_in ? esc(live.uid) : '未识别'}</b>
      ${live && !live.logged_in ? '（' + esc(live.message || '未登录') + '）' : ''}。</p>
    <label class="field">这条快照归哪个账号（uid）
      <input id="sw-uid" value="${esc(live && live.uid ? live.uid : '')}" placeholder="客户端里的账号标识" maxlength="64">
      <small class="hint">uid 是客户端登录态里的账号标识，不是 aiControl 的账号 ID；下面可以选一个 aiControl 账号绑定，方便以后看卡片</small></label>
    <label class="field">绑定到 aiControl 账号（可选）
      <select id="sw-account"><option value="">不绑定</option></select></label>
    <div class="form-foot"><span class="hint">客户端里没保存的内容会丢失。</span>
      <button class="btn primary" data-act="sw-do-snapshot" data-key="${esc(key)}">${Icon('check', 14)}确认建档</button></div>`);
  const select = document.getElementById('sw-account');
  try {
    const accounts = await API.accounts();
    const platform = (client && client.platforms && client.platforms[0]) || '';
    accounts.filter(a => !platform || a.platform === platform)
      .forEach(a => select.insertAdjacentHTML('beforeend',
        `<option value="${a.id}">#${a.id} ${esc(a.alias)}（${esc(platformName(a.platform))}）</option>`));
  } catch (err) { /* 账号列表拿不到不影响建档 */ }
}

async function swDoSnapshot(btn, key) {
  const uid = (document.getElementById('sw-uid').value || '').trim();
  const account = document.getElementById('sw-account').value;
  if (!uid) return toast('先填 uid', 'err');
  try {
    const body = { client: key, uid, confirm: true };
    if (account) body.account_id = Number(account);
    const result = await withLoading(btn, () => API.switcherSnapshot(body));
    openModal(result.ok ? '建档完成' : '建档失败', swStepList(result.steps || []) +
      `<div class="form-foot"><button class="btn primary" data-act="close-modal">知道了</button></div>`);
    if (result.ok) await render(current);
  } catch (err) { toast(err.message, 'err'); }
}

async function swSwitch(btn, key, uid, name) {
  if (!confirm(`切换到账号 ${uid}？\n\n会关闭并重启「${name}」，客户端里未保存的内容可能丢失。\n失败会自动回滚到切换前的登录态。`)) return;
  openModal('正在切换…', `<p class="hint">关闭 → 备份 → 还原 → 重启 → 校验，通常 10–40 秒。请不要同时操作客户端。</p>`);
  try {
    const result = await API.switcherSwitch({ client: key, uid, confirm: true });
    openModal(result.ok ? '切换完成' : '切换失败', swStepList(result.steps || []) +
      `<p class="hint">${esc(result.message || '')}</p>
       <div class="form-foot">
         <button class="btn ghost" data-act="sw-rollback" data-key="${esc(key)}">${Icon('refresh', 14)}回滚到上一个账号</button>
         <button class="btn primary" data-act="close-modal">知道了</button></div>`);
    await render(current);
  } catch (err) {
    openModal('切换失败', `<p class="hint">${esc(err.message)}</p>
      <div class="form-foot"><button class="btn primary" data-act="close-modal">知道了</button></div>`);
  }
}

async function swBind(btn, key, uid) {
  try {
    const accounts = await API.accounts();
    const options = accounts.map(a => `<option value="${a.id}">#${a.id} ${esc(a.alias)}（${esc(platformName(a.platform))}）</option>`).join('');
    openModal('绑定账号', `
      <p class="hint">把快照 <b>${esc(uid)}</b> 绑到账号库里的某条账号，卡片上就会显示它的别名。</p>
      <label class="field">aiControl 账号<select id="sw-bind-account">${options}</select></label>
      <div class="form-foot"><button class="btn primary" data-act="sw-do-bind" data-key="${esc(key)}" data-uid="${esc(uid)}">绑定</button></div>`);
  } catch (err) { toast(err.message, 'err'); }
}

async function swDoBind(btn, key, uid) {
  const accountId = Number(document.getElementById('sw-bind-account').value);
  if (!accountId) return toast('先选一个账号', 'err');
  try {
    const result = await withLoading(btn, () => API.switcherBind({ client: key, uid, account_id: accountId }));
    toast(result.message);
    closeModal();
    await render(current);
  } catch (err) { toast(err.message, 'err'); }
}

async function swRollback(btn, key) {
  if (!confirm('回滚到上一个账号？会还原切换前的 last 快照并重启客户端。')) return;
  try {
    const result = await withLoading(btn, () => API.switcherRollback({ client: key }));
    openModal(result.ok ? '已回滚' : '回滚失败', swStepList(result.steps || []) +
      `<p class="hint">${esc(result.message || '')}</p>
       <div class="form-foot"><button class="btn primary" data-act="close-modal">知道了</button></div>`);
    if (result.ok) await render(current);
  } catch (err) { toast(err.message, 'err'); }
}
