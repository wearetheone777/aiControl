// 客户端账号：本机客户端的登录态切换（P9）。列出检出的客户端、当前登录谁、已建档的账号
const SW_STAGE_LABEL = {
  precheck: '预检', stop: '关闭客户端', backup: '备份当前', restore: '还原快照',
  start: '重启客户端', verify: '校验身份', rollback: '回滚',
};
// 步骤状态也要有中文标签：只映射 tone、把 status code 当文字显示，界面上就会出现「预检 info」「预检 ok」。
// 没登记的 code 一律走统一兜底，不把后端代码丢给用户
const SW_STATUS_TAG = { ok: 'ok', warn: 'orange', error: 'red', info: 'gray', running: 'accent' };
const SW_STATUS_LABEL = { ok: '通过', info: '提示', warn: '警告', error: '失败', running: '进行中' };
const SW_STAGE_UNKNOWN = '未知步骤';
const SW_STATUS_UNKNOWN = '未知状态';

function swClientCard(c) {
  const live = c.current || {};
  const current = live.logged_in
    ? `<b>${esc(live.uid)}</b>${!c.marker || live.uid === c.marker ? '' : tag('orange', '与标记不一致')}`
    : `<span class="muted">${esc(live.message || '未登录')}</span>`;
  const accounts = swAccounts(c);
  // requires_stopped（ZCode 这类冷切换客户端）：不替用户关，在跑就拒绝；卡片上要说清楚，别让人以为点了就会自动关
  const cold = c.requires_stopped === true;
  return `<div class="card">
    <div class="card-h"><span class="card-title">${esc(c.name)}</span>
      <span class="card-hint">${esc(c.layout)} · ${esc(c.exe || '未找到可执行文件')}${c.version ? ' · v' + esc(c.version) : ''}</span>
      <span class="card-h-actions">${c.running ? tag('ok', '运行中') : tag('gray', '未运行')}
        ${tag('accent', c.edition === 'intl' ? '国际版' : '国内版')}${cold ? tag('orange', '冷切换') : ''}</span></div>
    <div class="card-b">
      <div class="backup-nums">
        <span>当前登录<b style="font-size:15px">${current}</b>
          <small>探测 ${esc(c.current ? c.current.message || '只读' : '')}${c.marker ? ' · 面板标记 ' + esc(c.marker) : ''}</small></span>
        <span>已建档<b>${(c.slots || []).length}</b><small>快照按账号两代备份 + last</small></span>
        <span>登录态目录<b class="sm">${esc(c.live_dir)}</b><small>${c.installed ? '只在本机生效' : '这台机器没装这个客户端'}</small></span>
      </div>
      ${cold ? `<p class="hint" style="margin:10px 0 0">${swColdHint(c)}</p>` : ''}
      ${swAlignBlock(c)}
      ${swAccountRows(c, accounts)}
      <div class="form-foot"><span class="hint">${esc(I18N.lang === 'en' ? (c.note_en || c.note || '') : (c.note || ''))}</span>
        ${c.marker ? `<button class="btn ghost" data-act="sw-rollback" data-key="${esc(c.key)}">${Icon('refresh', 14)}回滚到上一个账号</button>` : ''}
        <button class="btn primary" data-act="sw-snapshot" data-key="${esc(c.key)}">${Icon('user', 14)}为当前账号建档</button></div>
    </div>
  </div>`;
}

// 面板账号列表：一个 uid 一行。后端 /api/switcher/clients 已在 accounts 里按 uid 合并了
// 「客户端里认得的账号」(profiles) 与「已建档快照」(slots)；老版本后端没有 accounts 字段时，
// 这里按 uid 把两份列表兜底合并成同样形状，避免同一个账号显示两遍。
function swAccounts(client) {
  if (Array.isArray(client.accounts)) return client.accounts;
  const live = client.current || {};
  const slots = new Map((client.slots || []).map(s => [s.uid, s]));
  const rows = new Map();
  const add = (uid, profile, slot) => {
    if (!uid || rows.has(uid)) return;
    const account = (slot && slot.account) || null;
    const alias = (account && account.alias) || '';
    const profileName = (profile && profile.name) || '';
    const name = profileName && profileName !== uid ? profileName : (alias || profileName || uid);
    const hasSnapshot = !!(slot || (profile && profile.has_snapshot));
    const hasCookies = profile ? !!(profile.has_cookies) : !!slot;
    const hasCredential = !!(profile && profile.has_credential);
    rows.set(uid, {
      uid, name,
      active: !!((profile && profile.active) || (live.logged_in && live.uid === uid)),
      marked: !!client.marker && client.marker === uid,
      in_client: !!profile,
      has_cookies: hasCookies,
      has_snapshot: hasSnapshot,
      has_credential: hasCredential,
      source: (profile && profile.source) || (slot ? '已建档快照' : ''),
      files: (slot && slot.files) || 0,
      saved_at: (slot && slot.saved_at) || '',
      probed_uid: (slot && slot.probed_uid) || '',
      account,
      can_switch: hasSnapshot || hasCookies || hasCredential,
      can_bind: hasSnapshot,
    });
  };
  (client.profiles || []).forEach(p => add(p.uid, p, slots.get(p.uid)));
  (client.slots || []).forEach(s => add(s.uid, null, s));
  return [...rows.values()].sort((a, b) =>
    (Number(b.active) - Number(a.active)) || String(a.uid).localeCompare(String(b.uid)));
}

function swAccountState(a) {
  const parts = [];
  if (a.in_client) {
    if (!a.has_cookies) parts.push('没有保存 Cookie');
    else if (a.has_snapshot || !a.has_credential) parts.push('已保存登录态');
    else parts.push('可用账号库凭据自动建档');
  }
  if (a.has_snapshot) {
    const detail = [a.files ? a.files + ' 个文件' : '',
      a.saved_at ? '保存于 ' + fmtDT(a.saved_at) : ''].filter(Boolean).join('，');
    parts.push(detail ? `已有快照（${detail}）` : '已有快照');
  }
  return parts.join(' · ') || '已保存登录态';
}

function swAccountRows(client, accounts) {
  // auto_accounts=false（ZCode 这类整份加密的凭据文件）识别不出客户端里登录过的账号：每个账号都得先在客户端登录、
  // 完全退出、再点「为当前账号建档」。这时不能说「登录过的账号会自动出现」，否则用户等半天也等不来
  const manual = client.auto_accounts === false;
  if (!accounts.length) {
    return emptyBlock(manual
      ? '还没有可切换的账号：这个客户端的登录态不能自动识别。先在客户端里登录账号并完全退出，再点「为当前账号建档」，每个账号建一次档'
      : '还没有建档的账号：先在客户端登录账号，回来后账号会自动出现在上面的「客户端已保存的账号」里，直接点「切换到此账号」即可自动建档', 'user');
  }
  const rows = accounts.map(a => swAccountRow(client, a)).join('');
  return `<div class="section-h" style="margin-top:14px"><span>客户端已保存的账号档案</span>
    <span class="card-hint">${manual ? '先在客户端登录并完全退出，再点「为当前账号建档」' : '在客户端里登录过的账号会自动出现在这里，可直接切换'}</span></div>${rows}`;
}

// 冷切换客户端（requires_stopped）卡片上的提示：不替用户关客户端；会改写哪些文件、哪些绝不会碰（都来自 spec）
function swColdHint(c) {
  const items = [];
  if ((c.switch_files || []).length) items.push(`切换会改写：<span data-i18n-skip>${esc(c.switch_files.join('、'))}</span>`);
  if ((c.merge_files || []).length) items.push(`只动指定键的文件：<span data-i18n-skip>${esc(c.merge_files.join('、'))}</span>`);
  if ((c.never_touch || []).length) items.push(`不会碰的文件：<span data-i18n-skip>${esc(c.never_touch.join('、'))}</span>`);
  return '这类客户端不替你关闭：切换或建档前请先完全退出它，否则会被拒绝。' + (items.length ? `<br>${items.join('；')}` : '');
}

const ZCODE_KEY = 'zcode';
const ALIGN_CLI = 'python tools/check_zcode_provider_alignment.py --json';

// ZCode 卡片上的 provider 对齐块：每日凭据前瞻那次只读检查的结论（一致 / 错位 / 无法判定）。
// 错位时给可执行的下一步；块里唯一的动作是「重新检查」（只调只读巡检接口），这里绝不 apply、不写客户端配置。
// 后端原样给的结论（note）照登不翻译。没有对齐数据（旧版本后端 / 不是 ZCode）时整块不画
function swAlignBlock(c) {
  const r = c.provider_alignment;
  if (!r || !r.state) return '';
  const state = r.state;
  const label = AIC_LABELS.providerAlignText(state);
  const tone = state === 'aligned' ? 'ok' : state === 'misaligned' ? 'failed' : state === 'no_quota' ? 'orange' : 'gray';
  // 目标套餐在客户端里已经不可用（expected_available === false）时，不能再叫用户切过去：
  // 换一套「先去客户端确认套餐状态」的文案；判不出来（null）时也说「先确认」而不是断言它可用
  const planGone = r.expected_available === false;
  const detail = state === 'misaligned'
    ? `<div><div>${esc(aicText('align_recognized', { family: r.family, plan: r.plan, provider: r.provider_id }))}</div>
        <div>${esc(aicText('align_kinds', { expected: r.expected, actual: r.actual || '—' }))}</div></div>
       <p class="hint" data-role="zcode-align-next"><b>${esc(aicText(planGone ? 'align_next_step_unavailable' : 'align_next_step', { family: r.family, kind: r.expected }))}</b></p>`
    : '';
  const extra = r.note || r.reason || '';
  return `<div class="section-h" style="margin-top:14px" data-role="zcode-align" data-state="${esc(state)}" data-plan-available="${r.expected_available === true ? '1' : r.expected_available === false ? '0' : '?'}">
      <span>${esc(aicText('align_title'))}</span>
      <span class="card-hint">${tag(tone, label)}${planGone ? ' ' + tag('orange', aicText('align_plan_unavailable')) : ''}<span>${esc(aicText('align_checked_at'))}</span> <span data-i18n-skip>${esc(fmtDTSec(r.checked_at))}</span></span>
    </div>
    ${detail}${extra ? `<p class="hint muted" data-i18n-skip>${esc(extra)}</p>` : ''}
    <p class="hint">${esc(aicText('align_read_only_hint'))} · ${esc(aicText('align_cli_hint'))}<code data-i18n-skip>${ALIGN_CLI}</code>${esc(aicText('align_cli_exit'))}</p>
    <div><button class="btn sm ghost" type="button" data-act="sw-zcode-recheck" data-key="${esc(c.key)}">${Icon('refresh', 12)}${esc(aicText('align_recheck'))}</button></div>`;
}

// 「重新检查」：只调只读巡检接口（GET），拿到结果后重画当前页；读失败只提示，不改任何东西
async function swZcodeRecheck(btn) {
  let result;
  try {
    result = await withLoading(btn, () => API.switcherZcodeAlignment());
  } catch (err) {
    // 失败也要说话：只写一行 console 或什么都不提示，用户会以为按钮没反应
    return toast(aicText('align_recheck_failed', { reason: (err && err.message) || '' }), 'err');
  }
  // 成功给一条带秒级时刻的 toast：同一分钟内连点两次也看得出确实重跑了
  toast(aicText('align_recheck_ok', { at: fmtDTSec(result && result.checked_at) }));
  await render(current);
}

function swAccountRow(client, a) {
  const badge = a.active ? ' ' + tag('accent', '当前登录') : (a.marked ? ' ' + tag('accent', '当前标记') : '');
  const bound = a.account
    ? `${tag('ok', '已绑定')} ${a.account.alias ? `<b data-i18n-skip>${esc(a.account.alias)}</b>` : `<b>账号 #${a.account.account_id}</b>`}`
    : '<span class="muted">未绑定账号</span>';
  const source = a.source && a.source !== '已建档快照' && a.source !== '已保存登录态' && a.source !== '当前登录'
    ? ' · ' + esc(a.source) : '';
  const state = swAccountState(a);
  return `<div class="channel">
    <div class="row-main"><b><span data-i18n-skip>${esc(a.name || a.uid)}</span>${badge}</b>
      <small><span data-i18n-skip>${esc(a.uid)}</span> · ${esc(state)}${source}
        ${a.probed_uid && a.probed_uid !== a.uid ? ' · ' + tag('orange', '保存时身份是 ' + esc(a.probed_uid)) : ''}</small>
      <small>${bound}</small></div>
    <span style="display:flex;gap:6px">
      ${a.can_bind ? `<button class="btn sm ghost" data-act="sw-bind" data-key="${esc(client.key)}" data-uid="${esc(a.uid)}">绑定账号</button>` : ''}
      ${a.can_switch ? `<button class="btn sm ghost" data-act="sw-precheck" data-key="${esc(client.key)}" data-uid="${esc(a.uid)}"
        data-name="${esc(client.name)}" title="只算不切：先看清会改写哪些文件">${Icon('search', 12)}预检</button>` : ''}
      ${a.can_switch
        ? `<button class="btn sm primary" data-act="sw-switch" data-key="${esc(client.key)}" data-uid="${esc(a.uid)}" title="${esc(aicText('switch_via_precheck'))}"
          data-name="${esc(client.name)}">${Icon('play', 12)}切换到此账号</button>`
        : tag('orange', '缺少 Cookie，请重新登录')}</span>
  </div>`;
}

async function pageSwitcher() {
  // ZCode 卡片要显示 provider 对齐状态（每日凭据前瞻那次检查的同一份逻辑，只读）。接口读失败不挡页面：
  // 对齐块写「检查出错」和原因；旧版本后端没有这个接口时卡片照常画、对齐块不显示
  const [data, align] = await Promise.all([
    API.switcherClients(),
    API.switcherZcodeAlignment
      ? API.switcherZcodeAlignment().catch(err => ({ state: 'error', reason: (err && err.message) || '' }))
      : Promise.resolve(null),
  ]);
  if (!data.supported) {
    return `<div class="card">${emptyBlock(data.reason || '这台设备不支持登录态切换：只有 Windows 桌面端能操作客户端登录态', 'alert')}</div>`;
  }
  const installed = data.clients.filter(c => c.installed);
  installed.forEach(c => { if (c.key === ZCODE_KEY) c.provider_alignment = align; });
  const missing = data.clients.filter(c => !c.installed);
  const missingLine = missing.length ? `<p class="hint">这台机器没装：${missing.map(c => esc(c.name)).join('、')}。
    装了之后会自动出现在这里；路径不对可以在数据目录的 switcher-clients/ 下放一份同名覆盖配置。</p>` : '';
  // 冷切换客户端（requires_stopped）的用法和别的不一样：不自动关、账号不会自动出现。只在这种客户端装了的时候才显示
  const cold = installed.filter(c => c.requires_stopped === true);
  const coldCard = cold.length ? `<div class="card">
      <div class="card-h"><span class="card-title">冷切换客户端怎么用</span>
        <span class="card-hint">${cold.map(c => esc(c.name)).join('、')}</span></div>
      <div class="card-b"><p class="hint" style="margin:0">ZCode 这类客户端切换时必须先完全退出：它启动后会把内存里的登录写回文件。先在客户端里登录账号并完全退出，点「为当前账号建档」；每个账号建一次档，之后在这里切换。点账号旁的「预检」可以先看清会改写哪些文件。</p></div>
    </div>` : '';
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
    ${coldCard}
    ${installed.map(swClientCard).join('') || `<div class="card">${emptyBlock('没有检出可切换的客户端（Trae / WorkBuddy / CodeBuddy / Qoder / 豆包 / 百度搭子 / ZCode）', 'inbox')}</div>`}
    ${missingLine ? `<div class="card"><div class="card-b">${missingLine}</div></div>` : ''}`;
}

function swStepList(steps) {
  return steps.map(s => `<div class="channel"><div class="row-main">
      <b>${esc(SW_STAGE_LABEL[s.stage] || SW_STAGE_UNKNOWN)} ${tag(SW_STATUS_TAG[s.status] || 'gray', SW_STATUS_LABEL[s.status] || SW_STATUS_UNKNOWN)}</b>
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

// 只算不切的预检：先看清「真点切换会改写什么」，再决定切不切。只调 /api/switcher/preflight（GET），
// 后端那边不写任何文件、不关不启客户端；这里也绝不调切换接口——切不切由弹窗里的「确认切换」决定。
// 预检请求本身失败（设备不支持 / 参数被拒 / 网络错误）时和「现在不能切换」一样挡住，把原因写出来
async function swPrecheck(btn, key, uid, name) {
  let plan;
  try {
    plan = await withLoading(btn, () => API.switcherPreflight(key, uid));
  } catch (err) {
    return openModal(aicText('preflight_failed_title'),
      `<p class="hint">${esc(aicText('preflight_blocked', { reason: (err && err.message) || '' }))}</p>
       <div class="form-foot"><button class="btn ghost" data-act="close-modal">取消</button></div>`, true);
  }
  openModal('切换预检（只算不切）', swPlanHtml(plan, key, uid, name), true);
}

function swPlanHtml(plan, key, uid, name) {
  plan = plan || {};
  const target = plan.target || {};
  const current = plan.current || {};
  const snapshot = target.snapshot || {};
  const ready = plan.ready === true;
  const fileRows = (plan.files || []).map(f => `<tr>
      <td><span data-i18n-skip>${esc(f.path)}</span>${f.keys && f.keys.length ? `<br><small data-i18n-skip>${esc(f.keys.join('、'))}</small>` : ''}</td>
      <td>${f.mode === 'merge' ? '键级合并' : '整份替换'}</td>
      <td>${f.mode === 'merge' || f.in_snapshot ? tag('ok', '已就绪') : tag('orange', '不在快照里')}</td></tr>`).join('');
  const untouched = (plan.untouched || []).map(u => `<li><span data-i18n-skip>${esc(u.path)}</span>
      <small data-i18n-skip>${u.exists ? `${fmtBytes(u.size)} · ${fmtDT(Number(u.mtime_ns) / 1e6)}` : '不存在'}</small></li>`).join('');
  const warnings = (plan.warnings || []).map(w => `<li>${esc(w)}</li>`).join('');
  return `<p class="hint">${ready ? '可以切换。点「确认切换」才会真的改写文件。' : '现在不能切换'}${esc(plan.message || '')}</p>
    <div class="backup-nums">
      <span>目标账号<b style="font-size:15px" data-i18n-skip>${esc(target.name || target.uid || uid)}</b>
        <small>${snapshot.exists ? '已有快照' : '没有快照'} <span data-i18n-skip>${esc((snapshot.generations || []).join(' / '))}</span></small></span>
      <span>当前登录<b style="font-size:15px" data-i18n-skip>${esc(current.logged_in ? current.uid : '未识别')}</b>
        <small>${current.matches_marker ? '' : '与面板标记不一致，切换时不会回写账号槽'}</small></span>
    </div>
    <div class="section-h" style="margin-top:14px"><span>将要改写的文件</span>
      <span class="card-hint">整份替换 = 用快照覆盖这个文件；键级合并 = 只改列出的键，其它偏好保留</span></div>
    <table class="table"><thead><tr><th>文件</th><th>方式</th><th>快照里</th></tr></thead><tbody>${fileRows}</tbody></table>
    <div class="section-h" style="margin-top:14px"><span>不会被碰的文件</span>
      <span class="card-hint">会话库与任务索引不在任何改写清单里：切换前后的字节数与修改时间应保持一致</span></div>
    <ul style="margin:0">${untouched}</ul>
    ${warnings ? `<ul style="margin:0">${warnings}</ul>` : ''}
    ${swStepList(plan.steps || [])}
    <div class="form-foot">
      ${ready ? `<button class="btn primary" data-act="sw-do-switch" data-key="${esc(key)}" data-uid="${esc(uid)}"
        data-name="${esc(name)}">${Icon('play', 14)}确认切换</button>` : ''}
      <button class="btn ghost" data-act="close-modal">取消</button></div>`;
}

// 「切换到此账号」先走预检弹窗：列出会改写的文件、目标账号与当前登录、不会碰的会话库；
// 弹窗里点「确认切换」才真的切（swRunSwitch）。预检没通过（不能切，或预检请求本身失败）就停在那里
async function swSwitch(btn, key, uid, name) {
  await swPrecheck(btn, key, uid, name);
}

// 真的切换：预检弹窗里点了「确认切换」。关闭 → 备份 → 还原 → 重启 → 校验，失败自动回滚
async function swRunSwitch(key, uid, name) {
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
