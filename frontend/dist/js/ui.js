// 通用 UI 工具：转义、标签、时间、提示、弹窗、头像、趋势图
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

const TAG_CLASS = {
  ok: 'ok', success: 'ok', green: 'ok', sent: 'ok',
  already: 'gray', skipped: 'gray', pending: 'gray', expired: 'gray', none: 'gray',
  inactive: 'gray', no_entry: 'gray', unsupported: 'gray',
  failed: 'failed', no_session: 'failed', red: 'failed', restricted: 'failed', channel_blocked: 'failed',
  orange: 'orange', warn: 'orange', partial: 'orange', notified: 'orange', cooldown: 'orange', device_rejected: 'orange',
  todo: 'gray', limited: 'orange', unconfirmed: 'orange',
  accent: 'accent', running: 'accent', dry_run: 'accent',
};
const TAG_TEXT = {
  ok: '成功', already: '已签到', failed: '失败', no_session: '登录失效',
  sent: '已发送', skipped: '已跳过', pending: '待发送', partial: '部分成功',
  success: '成功', running: '运行中',
  inactive: '无签到活动', cooldown: '稍后重试', device_rejected: '设备号已用', no_entry: '未实装', dry_run: '演练',
  restricted: '账号受限', channel_blocked: '渠道拦截', unsupported: '不支持',
  // F13 七态（后端 services/result_state.py 同名 key）
  todo: '今日未签', none: '无可领', limited: '限流', unconfirmed: '待确认',
};
const tag = (status, text) =>
  `<span class="tag ${TAG_CLASS[status] || 'gray'}">${esc(text ?? TAG_TEXT[status] ?? status)}</span>`;

// 签到五态（key 与后端 checkin_board.SUMMARY_STATES 同名）：账号页与签到页共用这一份文案。
// 2026-12-28 统一：already 以前在账号页写「已签到」、在签到页写「已签」，同一条记录两个词；
// 「获得积分」一处写 0、一处写 ±0，看着像「已领取 = +0」。现在两页都从这里取，改文案只改这一处。
const CHECKIN_STATE_NAME = {
  success: '签到成功', already: '已领取', failed: '未成功', no_activity: '无活动', not_run: '未参与',
};
const CHECKIN_STATE_TONE = {
  success: 'ok', already: 'accent', failed: 'failed', no_activity: 'gray', not_run: 'dashed',
};
const CHECKIN_STATE_PRIORITY = { failed: 0, not_run: 1, no_activity: 2, already: 3, success: 4 };

// 适配器结果码 → 五态（与后端 checkin_board.state_of 同规则）：两页都以它为准，不各判各的
function checkinStateOf(result) {
  const r = String(result || '');
  if (!r) return 'not_run';
  if (r === 'ok') return 'success';
  if (r === 'already') return 'already';
  if (r === 'inactive' || r === 'unsupported' || r === 'no_entry') return 'no_activity';
  return 'failed';
}

// 五态徽标：不认识的 state 走「未知状态」兜底，不冒充成功，也不把原始 key 丢给用户
function checkinStateTag(state, text) {
  const key = Object.prototype.hasOwnProperty.call(CHECKIN_STATE_NAME, state) ? state : '';
  const label = text ?? CHECKIN_STATE_NAME[key] ?? '未知状态';
  return `<span class="tag ${CHECKIN_STATE_TONE[key] || 'gray'}">${esc(label)}</span>`;
}

// 得分写法（两页同一套）：有到账数就显示 +n；未执行 / 无活动 / 未成功显示「—」；
// 值未知显示「未知」（绝不写 0）；确实为 0 显示「±0」，负数原样
function checkinPointsText(value, known = true, state = 'success') {
  const has = value !== null && value !== undefined && value !== '' && isFinite(Number(value));
  const n = has ? Number(value) : NaN;
  if (known && has && n > 0) return '+' + n;
  if (state === 'not_run' || state === 'no_activity' || state === 'failed') return '—';
  if (!known || !has) return '未知';
  return n < 0 ? String(n) : '±0';
}

// F13 七态结果机的徽标：状态文字以后端 today_state_text 为准（限流带"N 分钟"）。
// 限流 / 待确认挂 data-until，每 30 秒就地更新剩余分钟，到点后停跳
function stateTag(a) {
  const key = a.today_state || 'todo';
  const kind = a.today_state_kind || key;          // window = 还没到平台开窗时间（文案与限流分开）
  const text = a.today_state_text || TAG_TEXT[key] || key;
  const until = a.today_retry_at
    ? ` data-until="${esc(a.today_retry_at)}" data-kind="${kind}" title="到点再试：${esc(fmtDT(a.today_retry_at))}"`
    : '';
  return `<span class="tag ${TAG_CLASS[key] || 'gray'}"${until}>${esc(text)}</span>`;
}
function countdownSpan(left) {
  const minutes = Math.max(1, Math.ceil(left / 60));
  if (minutes < 60) return `${minutes} 分钟`;
  const hours = Math.floor(minutes / 60), rest = minutes % 60;
  return rest ? `${hours} 小时 ${rest} 分钟` : `${hours} 小时`;
}
function countdownText(kind, left) {
  const span = countdownSpan(left);
  if (kind === 'rotation') return left > 0 ? '轮换待命（明天再领）' : '轮换待命（可再试）';
  if (kind === 'window') return left > 0 ? `未开窗 ${span}` : '未开窗（可再试）';
  if (kind === 'limited') return left > 0 ? `限流 ${span}` : '限流（可再试）';
  return left > 0 ? `待确认（${span}后复核）` : '待确认';
}
function tickCountdowns() {
  document.querySelectorAll('.tag[data-until]').forEach(el => {
    const untilMs = parseDateMs(el.dataset.until);
    if (untilMs === null) { el.removeAttribute('data-until'); return; }
    const left = (untilMs - Date.now()) / 1000;
    el.textContent = countdownText(el.dataset.kind, left);
    if (left <= 0) el.removeAttribute('data-until');   // 到点后不再每 30 秒敲一次 DOM
  });
}
setInterval(tickCountdowns, 30000);

const pad = n => String(n).padStart(2, '0');

// 安全日期解析口径（2026-12-28 修订）：接受合法 ISO / 'YYYY-MM-DD HH:mm[:ss]' 字符串、Date 实例、
// 以及秒级 / 毫秒级 epoch（自动识别，见 normalizeEpoch）。null / undefined / '' / 0 / 负数 / 布尔 /
// NaN / Infinity / 非法字符串一律返回 null，绝不抛 RangeError。
// 旧口径把秒级时间戳直接判成非法（后端有些接口给的就是秒），界面上只剩下一个「—」——这次一并修掉。
const MIN_SEC_EPOCH = 1e8;        // 1973-03：再小的数字不可能是时间戳（0 / -1 这类脏值要落到 null）
const MIN_MS_EPOCH = 1e11;        // 1973-03 的毫秒值：数字 ≥ 这个数才按毫秒解释
const MAX_DATE_MS = 8.64e15;

// 秒 / 毫秒自动识别：绝对值 ≥ 1e11 当毫秒，1e8 ~ 1e11 当秒（×1000）。更小的数不猜单位，直接判非法——
// 「0」和「-1」是脏值，不是 1970 年。
function normalizeEpoch(n) {
  if (!Number.isFinite(n)) return null;
  const abs = Math.abs(n);
  const ms = abs >= MIN_MS_EPOCH ? n : abs >= MIN_SEC_EPOCH ? n * 1000 : null;
  if (ms === null || !Number.isFinite(ms) || Math.abs(ms) > MAX_DATE_MS) return null;
  return ms;
}

function parseDateMs(value) {
  if (value === null || value === undefined || typeof value === 'boolean') return null;
  let d = null;
  if (value instanceof Date) {
    d = value;
  } else if (typeof value === 'number') {
    return normalizeEpoch(value);
  } else if (typeof value === 'string') {
    const s = value.trim();
    if (!s) return null;
    if (/^[+-]?\d+(\.\d+)?$/.test(s)) return normalizeEpoch(Number(s));
    const isoLike = /^\d{4}-\d{2}-\d{2} /.test(s) ? s.replace(' ', 'T') : s;
    d = new Date(isoLike);
  } else {
    return null;
  }
  if (!d) return null;
  if (Number.isNaN(d.getTime())) return null;              // Invalid Date 兜底，别输出 NaN-NaN-NaN
  const ms = d.getTime();
  if (!Number.isFinite(ms) || Math.abs(ms) > MAX_DATE_MS) return null;
  return ms;
}

function toSafeISOString(value, fallback = null) {
  const ms = parseDateMs(value);
  if (ms === null) return fallback;
  try { return new Date(ms).toISOString(); } catch (e) { return fallback; }
}

function fmtDT(s, placeholder = '—') {
  const ms = parseDateMs(s);
  if (ms === null) return placeholder;
  const d = new Date(ms);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

// 到秒的时刻：同一分钟内连点也要看得出「真的重跑了」（ZCode 卡片的「检查于」就是这种场景）
function fmtDTSec(s, placeholder = '—') {
  const ms = parseDateMs(s);
  if (ms === null) return placeholder;
  const d = new Date(ms);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function fmtDate(s, placeholder = '—') {
  // 纯日期串（平台给的到期日就是 'YYYY-MM-DD'）原样返回：日期是「日历日」，不是时刻，
  // 按 UTC 解析再转本地会把它在负时区整体挪一天
  if (typeof s === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(s.trim())) return s.trim();
  const ms = parseDateMs(s);
  if (ms === null) return placeholder;
  const d = new Date(ms);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

// ---- 相对时间（2026-12-28）：全站唯一入口，所有页面的时间展示都调这里 ----
// 判定表（diff = 现在 − 该时刻；切天按本机时区的日历日，不按整数 24 小时）：
//   未来不足 1 分钟            → 刚刚
//   diff < 1 分钟              → 刚刚
//   1 分钟 ≤ diff < 1 小时     → N 分钟前
//   同一天 且 diff < 6 小时    → N 小时前
//   同一天（更早）             → 今天 HH:mm
//   昨天（日历日差 1）         → 昨天 HH:mm
//   2 ≤ 日历日差 ≤ 30          → N 天前（N 就是日历日差，所以永远不会出现「0 天前」）
//   日历日差 > 30              → YYYY-MM-DD
// 值未知（null / 0 / '' / NaN / 非法字符串）→「未知」，不是 0、不是空串、不是 NaN。
const REL_MIN_MS = 60000;
const REL_HOUR_MS = 3600000;
const REL_HOURS_LIMIT = 6;        // 同一天内的分界：6 小时内说「N 小时前」，更早直接说几点
const REL_DAYS_LIMIT = 30;        // 超过 30 天给日期，别再说「87 天前」
// i18n.js 的 TEXT 表里是正式词条；这里只是 i18n 没加载 / 词条漏登记时的兜底，
// 保证时间永远不显示成空串——兜底本身也走 relText，未知 code 一律「未知」
const unknownText = () => aicText('value_unknown') || '未知';
const REL_TEXT = {
  value_unknown: '未知',
  rel_just_now: '刚刚',
  rel_minutes_ago: '{n} 分钟前',
  rel_hours_ago: '{n} 小时前',
  rel_today_at: '今天 {at}',
  rel_yesterday_at: '昨天 {at}',
  rel_days_ago: '{n} 天前',
};
function relText(code, params) {
  const fromI18n = aicText(code, params);
  if (fromI18n) return fromI18n;
  const tpl = REL_TEXT[code];
  if (!tpl) return REL_TEXT.value_unknown;
  return tpl.replace(/\{(\w+)\}/g, (all, name) => (params && params[name] != null ? String(params[name]) : ''));
}
// 本机时区的「第几天」序号：用本地零点换算，跨时区一律按本机时区切天
function localDayIndex(ms) {
  const d = new Date(ms);
  return Math.round(new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime() / 86400000);
}
function fmtRel(value, opts) {
  const o = opts || {};
  const nowMs = Number.isFinite(o.now) ? o.now : Date.now();
  const placeholder = o.placeholder != null ? o.placeholder : relText('value_unknown');
  const ms = parseDateMs(value);
  if (ms === null) return placeholder;
  const hm = fmtDT(ms).slice(11);
  const diff = nowMs - ms;
  if (diff < 0) {                                    // 未来：不编「N 分钟后」，同一天只说几点
    if (-diff < REL_MIN_MS) return relText('rel_just_now');
    return localDayIndex(nowMs) === localDayIndex(ms) ? relText('rel_today_at', { at: hm }) : fmtDate(ms);
  }
  if (diff < REL_MIN_MS) return relText('rel_just_now');
  if (diff < REL_HOUR_MS) return relText('rel_minutes_ago', { n: Math.floor(diff / REL_MIN_MS) });
  const day = localDayIndex(nowMs) - localDayIndex(ms);
  if (day <= 0) {
    return diff < REL_HOURS_LIMIT * REL_HOUR_MS
      ? relText('rel_hours_ago', { n: Math.floor(diff / REL_HOUR_MS) })
      : relText('rel_today_at', { at: hm });
  }
  if (day === 1) return relText('rel_yesterday_at', { at: hm });
  if (day <= REL_DAYS_LIMIT) return relText('rel_days_ago', { n: day });
  return fmtDate(ms);
}
// 悬停看确切时刻：单元格里显示相对时间，title 给完整时间（属性值，调用处直接拼进标签）
function fmtRelTitle(value) {
  const ms = parseDateMs(value);
  return ms === null ? '' : ` title="${esc(fmtDT(ms))}"`;
}

// 词条：中文原文在 i18n.js 的表里，页面只传 code 与参数，页面代码不硬编码中文。
// i18n.js 总是在页面脚本之前加载；万一没加载就给空串，不让页面因为一句文案整个渲染失败
function aicText(code, params) {
  return (window.I18N && I18N.text) ? I18N.text(code, params) : '';
}

// 凭据活性状态码 → 文案（i18n.js 的 codeText，没登记的 code 走统一兜底）
function aicCodeText(code) {
  return (window.I18N && I18N.codeText) ? I18N.codeText(code) : '';
}

let _toastTimer;
function toast(msg, type = 'ok') {
  const t = document.getElementById('toast');
  t.className = 'toast' + (type === 'err' ? ' err' : '');
  t.innerHTML = Icon(type === 'err' ? 'alert' : 'check', 16) + `<span>${esc(msg)}</span>`;
  clearTimeout(_toastTimer);
  // 用强制重排代替 rAF：页面在后台时 rAF 不触发，提示条会不出现
  void t.offsetWidth;
  t.classList.add('show');
  _toastTimer = setTimeout(() => t.classList.remove('show'), 3200);
}

// 第五轮：弹窗的键盘可达性。打开时把焦点移进弹窗、Tab / Shift+Tab 只在弹窗内循环、关闭后焦点回到触发元素。
// 之前只绑了 Esc：焦点留在触发按钮上，第一次 Tab 就走到背后页面，关掉弹窗也没人把焦点还回去。
const FOCUSABLE_SEL = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
let _modalReturnFocus = null;

function modalFocusables(dialog) {
  // 在真浏览器里永远成立；测试里的极简 DOM stub 可能没有 querySelectorAll，此时按「没有可聚焦元素」处理
  if (!dialog || typeof dialog.querySelectorAll !== 'function') return [];
  return [...dialog.querySelectorAll(FOCUSABLE_SEL)].filter(el => el.offsetParent !== null || el === document.activeElement);
}

const _onModalKey = e => {
  if (e.key === 'Escape') { closeModal(); return; }
  if (e.key !== 'Tab') return;
  const dialog = document.querySelector('#modal-root .modal');
  if (!dialog) return;
  const items = modalFocusables(dialog);
  if (!items.length) { e.preventDefault(); return; }
  const first = items[0], last = items[items.length - 1];
  if (!dialog.contains(document.activeElement)) { e.preventDefault(); (e.shiftKey ? last : first).focus(); return; }
  if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
  else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
};
// 关闭弹窗时的收尾钩子：弹窗里有没做完的事（进行中的批量签到）靠它停下来；只管当前这一个弹窗
let _modalOnClose = null;
const onModalClose = fn => { _modalOnClose = fn; };
// wide：放宽表格的弹窗（账号详情、执行日志），默认宽度放不下五列
function openModal(title, body, wide = false) {
  const root = document.getElementById('modal-root');
  const alreadyOpen = !!root.querySelector('.modal-mask');
  // 记录触发元素：关闭后把焦点还回去（叠加打开的弹窗只认最外层那个触发元素）
  if (!alreadyOpen) {
    const active = document.activeElement;
    _modalReturnFocus = active && active !== document.body && typeof active.focus === 'function' ? active : null;
  }
  _modalOnClose = null;
  root.innerHTML = `<div class="modal-mask"><div class="modal${wide ? ' wide' : ''}" role="dialog" aria-modal="true" aria-label="${esc(title)}" tabindex="-1">
    <div class="modal-h"><h3>${esc(title)}</h3><button class="icon-btn" data-close aria-label="关闭">${Icon('x', 16)}</button></div>
    <div class="modal-b">${body}</div></div></div>`;
  const mask = root.firstElementChild;
  mask.addEventListener('mousedown', e => { if (e.target === mask) closeModal(); });
  mask.querySelector('[data-close]').addEventListener('click', closeModal);
  document.addEventListener('keydown', _onModalKey);
  // 焦点进入弹窗：优先第一个可聚焦控件，没有就聚焦弹窗本身（Tab 从它开始）
  const dialog = mask.querySelector('.modal');
  const first = modalFocusables(dialog)[0];
  const focusTarget = first || dialog;
  if (focusTarget && typeof focusTarget.focus === 'function') focusTarget.focus();
}
function closeModal() {
  const root = document.getElementById('modal-root');
  const wasOpen = !!root.querySelector('.modal-mask');
  root.innerHTML = '';
  document.removeEventListener('keydown', _onModalKey);
  const back = _modalReturnFocus;
  _modalReturnFocus = null;
  const hook = _modalOnClose;
  _modalOnClose = null;
  if (hook) hook();
  // 焦点还给触发元素；它已经被重绘掉（例如保存后整页刷新）就落到主内容区，不留焦点在 body 上
  if (wasOpen) {
    const stillThere = back && (typeof document.contains !== 'function' || document.contains(back));
    const target = stillThere && typeof back.focus === 'function' ? back : null;
    if (target) target.focus();
    else {
      const content = document.getElementById('content');
      if (content) {
        if (content.tabIndex < 0) content.tabIndex = -1;
        content.focus();
      }
    }
  }
}

// 头像底色 / 字色跟随主题（暗色模式由 CSS 变量覆盖）
const AVATAR_COLORS = [1, 2, 3, 4, 5, 6].map(i => [`var(--avatar-bg-${i})`, `var(--avatar-fg-${i})`]);
function avatar(name, key = '') {
  let h = 0;
  for (const ch of (key || name || '')) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  const [bg, fg] = AVATAR_COLORS[h % AVATAR_COLORS.length];
  return `<span class="avatar" style="background:${bg};color:${fg}">${esc((name || '?').trim().charAt(0))}</span>`;
}

function statCard(label, ico, tone, value, sub, danger) {
  return `<div class="card stat">
    <div class="stat-top"><span class="stat-label">${label}</span><span class="stat-ico ${tone || ''}">${Icon(ico, 16)}</span></div>
    <div class="stat-value${danger ? ' danger' : ''}">${value}</div>
    <div class="stat-sub">${sub}</div>
  </div>`;
}

const emptyBlock = (text, ico = 'inbox') => `<div class="empty">${Icon(ico, 28)}<div>${esc(text)}</div></div>`;
// 第五轮：加载失败不能只是一行红字——统一给一个可点的重试入口（默认重画当前页）
const retryBlock = (act = 'retry-page') =>
  `<div class="cr-empty-actions"><button class="btn sm" type="button" data-act="${act}">${Icon('refresh', 12)}重试</button></div>`;

// 备份文件下载：不经过后端二次跳转，直接在前端把 JSON 存成文件
function downloadJson(name, obj) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(obj, null, 2)], { type: 'application/json' }));
  const a = document.createElement('a');
  a.href = url; a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}
// 文本文件下载（CSV 导出等）：内容已经是完整文本（含 BOM），直接存成文件
function downloadText(name, text, type = 'text/csv;charset=utf-8') {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = document.createElement('a');
  a.href = url; a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}
const emptyRow = (colspan, text, ico) => `<tr><td colspan="${colspan}">${emptyBlock(text, ico)}</td></tr>`;

function skeleton(withStats) {
  const block = h => `<div class="card skeleton" style="height:${h}px"></div>`;
  return withStats
    ? `<div class="stats">${block(118).repeat(4)}</div><div class="grid-2">${block(300)}${block(300)}</div>`
    : `${block(120)}${block(320)}`;
}

async function withLoading(btn, fn) {
  const html = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span><span class="btn-text">执行中…</span>';
  try { return await fn(); }
  finally { btn.disabled = false; btn.innerHTML = html; }
}

function cronText(cron) {
  const p = String(cron || '').trim().split(/\s+/);
  if (p.length === 5 && p[2] === '*' && p[3] === '*') {
    const hm = `${pad(p[1])}:${pad(p[0])}`;
    if (p[4] === '*') return `每天 ${hm}`;
    if (p[4] === '1-5') return `工作日 ${hm}`;
  }
  return cron || '';
}

let _platforms = [];
let _platformsReq;
// 平台目录：内置平台不变，自定义平台增删改 / 备份导入后会变，改过之后用 getPlatforms(true) 重新取
function getPlatforms(refresh = false) {
  if (refresh || !_platformsReq) {
    _platformsReq = API.platforms().then(list => (_platforms = list)).catch(err => { _platformsReq = null; throw err; });
  }
  return _platformsReq;
}
const platformName = key => {
  const hit = _platforms.find(p => p.key === key);
  return hit ? hit.name : key;
};

let _caps = null, _capsReq;
// 宿主能力矩阵（GET /api/capabilities）：这台设备支持哪些能力。面板据此决定入口怎么摆——
// 安卓上没有本机客户端导入，「浏览器登录」走应用内登录页（F100）而不是系统浏览器。
// 拿不到（旧后端、接口出错）就当都支持：宁可照旧显示，也不凭空藏掉入口
function getCapabilities(refresh = false) {
  // 这个接口多用户下仅管理员：普通用户不去请求（免得每页都吃一次 403），按拿不到处理
  if (typeof canUseHost === 'function' && !canUseHost()) return Promise.resolve(null);
  if (refresh || !_capsReq) {
    _capsReq = API.capabilities().then(caps => (_caps = caps)).catch(() => { _capsReq = null; return null; });
  }
  return _capsReq;
}
function capOK(name) { return !(_caps && _caps.capabilities && _caps.capabilities[name] === false); }

let _catalog = {}, _catalogReq;
// 动作目录 + 成长中心设置：用到时取一次；设置改过后用 getActions(true) 重新取
function getActions(refresh = false) {
  if (refresh || !_catalogReq) {
    _catalogReq = API.actions().then(list => (_catalog = list)).catch(err => { _catalogReq = null; throw err; });
  }
  return _catalogReq;
}

// 面积趋势图：按容器宽度绘制，悬停显示引导线与数值
let _chartSeq = 0;
// pts: [{label, value, observed?}]；opts.unit 是提示里的量词，opts.tip 可以整段自定义提示。
// observed === false 的点（余额沿用之前一次的快照）画成空心，免得把"没有新数据"看成"余额没变"。
function renderChart(root, pts, opts = {}) {
  if (!root || !pts.length) return;
  const tipText = opts.tip || (p => `<b>${p.value}</b> ${esc(opts.unit || '次成功')} · ${esc(p.label)}`);
  let lastW = 0;
  const draw = () => {
    const w = Math.max(280, Math.floor(root.clientWidth));
    if (w === lastW) return;
    lastW = w;
    const H = 208, pl = 34, pr = 12, pt = 30, pb = 30;
    const iw = w - pl - pr, ih = H - pt - pb, base = pt + ih;
    const max = Math.max(1, ...pts.map(p => p.value));
    const X = i => pl + (pts.length > 1 ? i * iw / (pts.length - 1) : iw / 2);
    const Y = v => pt + ih - v / max * ih;
    const P = pts.map((p, i) => [X(i), Y(p.value)]);
    let line = `M${P[0][0]},${P[0][1]}`;
    for (let i = 1; i < P.length; i++) {
      const [x0, y0] = P[i - 1], [x1, y1] = P[i], cx = (x0 + x1) / 2;
      line += ` C${cx},${y0} ${cx},${y1} ${x1},${y1}`;
    }
    const gid = 'cg' + (++_chartSeq);
    const every = iw / pts.length < 48 ? 2 : 1;
    const [lx, ly] = P[P.length - 1];
    const parts = [
      `<defs><linearGradient id="${gid}" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="var(--accent)" stop-opacity=".2"/><stop offset="1" stop-color="var(--accent)" stop-opacity="0"/></linearGradient></defs>`,
      `<line x1="${pl}" x2="${w - pr}" y1="${pt}" y2="${pt}" stroke="var(--grid)" stroke-dasharray="3 5"/>`,
      `<line x1="${pl}" x2="${w - pr}" y1="${base}" y2="${base}" stroke="var(--axis)"/>`,
      `<text x="${pl - 10}" y="${pt + 4}" text-anchor="end" class="ax">${max}</text>`,
      `<text x="${pl - 10}" y="${base + 4}" text-anchor="end" class="ax">0</text>`,
      `<path d="${line} L${lx},${base} L${P[0][0]},${base} Z" fill="url(#${gid})"/>`,
      `<path d="${line}" fill="none" stroke="var(--accent)" stroke-width="2.25" stroke-linecap="round" stroke-linejoin="round"/>`,
      ...P.map(([x, y], i) => pts[i].observed === false
        ? `<circle cx="${x}" cy="${y}" r="2.5" fill="var(--dot-bg)" stroke="var(--dot-stroke)" stroke-width="2"/>`
        : `<circle cx="${x}" cy="${y}" r="3" fill="var(--dot-bg)" stroke="var(--dot-stroke-2)" stroke-width="2"/>`),
      ...(pts[P.length - 1].value > 0 ? [`<circle cx="${lx}" cy="${ly}" r="10" fill="var(--accent)" opacity=".14"/>`,
        `<circle cx="${lx}" cy="${ly}" r="4.5" fill="var(--accent)"/>`,
        `<text x="${lx}" y="${ly - 14}" text-anchor="end" class="ax val">${pts[P.length - 1].value}</text>`] : []),
      ...pts.map((p, i) => i % every ? '' : `<text x="${P[i][0]}" y="${H - 6}" text-anchor="middle" class="ax">${esc(p.label)}</text>`),
      `<line class="guide" y1="${pt - 4}" y2="${base}" stroke="var(--guide)" stroke-dasharray="3 4" opacity="0"/>`,
      `<circle class="halo" r="10" fill="var(--accent)" opacity="0"/>`,
      `<circle class="hdot" r="4.5" fill="var(--dot-bg)" stroke="var(--accent)" stroke-width="2.5" opacity="0"/>`,
    ];
    root.innerHTML = `<svg width="100%" height="100%">${parts.join('')}</svg><div class="chart-tip"></div>`;
    const svg = root.querySelector('svg'), tip = root.querySelector('.chart-tip');
    const guide = root.querySelector('.guide'), halo = root.querySelector('.halo'), hd = root.querySelector('.hdot');
    svg.addEventListener('mousemove', ev => {
      const r = svg.getBoundingClientRect();
      const x = (ev.clientX - r.left) * w / r.width;
      let idx = 0, best = Infinity;
      P.forEach(([px], i) => { const d = Math.abs(px - x); if (d < best) { best = d; idx = i; } });
      const [px, py] = P[idx];
      guide.setAttribute('x1', px); guide.setAttribute('x2', px); guide.setAttribute('opacity', 1);
      halo.setAttribute('cx', px); halo.setAttribute('cy', py); halo.setAttribute('opacity', .16);
      hd.setAttribute('cx', px); hd.setAttribute('cy', py); hd.setAttribute('opacity', 1);
      tip.innerHTML = tipText(pts[idx]);
      tip.style.left = Math.min(86, Math.max(14, px / w * 100)) + '%';
      tip.style.top = py / H * 100 + '%';
      tip.style.opacity = 1;
    });
    svg.addEventListener('mouseleave', () => {
      [guide, halo, hd].forEach(n => n.setAttribute('opacity', 0));
      tip.style.opacity = 0;
    });
  };
  draw();
  if (window.ResizeObserver) new ResizeObserver(draw).observe(root);
}

// 安卓返回键：有弹窗先关弹窗（原生壳在 onKeyDown 里调用 window.AIC.closeOverlay()）
function closeOverlay() {
  if (!document.querySelector('#modal-root .modal-mask')) return false;
  closeModal();
  return true;
}
window.AIC = { closeOverlay };

// F87 字节数格式化：B / KB / MB / GB（给存储占用卡片用）
const fmtBytes = n => {
  const v = Math.max(0, Number(n) || 0);
  if (v < 1024) return Math.round(v) + ' B';
  const units = ['KB', 'MB', 'GB', 'TB'];
  let x = v, i = -1;
  do { x /= 1024; i += 1; } while (x >= 1024 && i < units.length - 1);
  return (x >= 100 ? x.toFixed(0) : x.toFixed(1)) + ' ' + units[i];
};

// 脏值兜底（2026-12-25 健壮性批次）：余额 / 积分 / 天数 / 百分比 / 计数。
// 缺失（null / undefined / 空串 / 布尔）、非有限数（NaN / ±Infinity）一律回落到占位符，
// 绝不把 undefined / NaN / Infinity 显示到界面上；超大有限数照常显示（不出现 Infinity 字样）。
function fmtNum(value, placeholder = '—') {
  if (value === null || value === undefined || value === '' || typeof value === 'boolean') return placeholder;
  const n = Number(value);
  if (!Number.isFinite(n)) return placeholder;
  return String(Math.round(n * 100) / 100);
}
function fmtInt(value, placeholder = '—') {
  if (value === null || value === undefined || value === '' || typeof value === 'boolean') return placeholder;
  const n = Number(value);
  if (!Number.isFinite(n)) return placeholder;
  return String(Math.trunc(n));
}
// 千分位计数（2026-12-28）：页面里原先散落的 Number(n || 0).toLocaleString('zh-CN') 会把「没取到」
// 写成 0——这里统一成「未知值回落占位符」，调用处传 placeholder 就能显示「未知」而不是 0。
function fmtGroup(value, placeholder = '—') {
  if (value === null || value === undefined || value === '' || typeof value === 'boolean') return placeholder;
  const n = Number(value);
  if (!Number.isFinite(n)) return placeholder;
  return Math.round(n).toLocaleString('zh-CN');
}
function fmtPct(value, digits = 1, placeholder = '—') {
  if (value === null || value === undefined || value === '' || typeof value === 'boolean') return placeholder;
  const n = Number(value);
  if (!Number.isFinite(n)) return placeholder;
  const f = Math.pow(10, Math.max(0, Math.min(4, digits | 0)));
  return String(Math.round(n * f) / f) + '%';
}

// ---- 口径展示对齐（2026-12-25）：签到天数口径 / 签到来源 / CodeArts 余额明细 ----
// 签到天数口径：platform_checkin = 平台侧累计打卡天数（小浣熊社区日历 / 资产真值）；
// local / local_daily_points = 本机按签到记录或每日积分任务数出来的，只叫「本期累计」；
// 其余（reported）才是平台上报的连签天数。
function streakLabel(source, fallback) {
  if (source === 'platform_checkin') return '累计打卡';
  if (source === 'local' || source === 'local_daily_points') return '本期累计';
  return fallback || '连签天数';
}

// 签到来源标注：小浣熊每日积分经桌面客户端领取时 channel=cdp、detail.source=platform_client；
// 优先用后端落库的 source_label（后端 xhx_tasks 还会写「平台客户端回读已到账」），缺了按 source 兜底；
// 没有来源信息（老记录）不显示。
const SIGNIN_SOURCE_NAME = {
  platform_client: '平台客户端领取',
  http_grant: 'HTTP 每日积分发放',
  platform_already: '平台已到账',
  http_failed: 'HTTP 领取失败',
};
function signinSourceLabel(detail) {
  const d = detail || {};
  if (d.source_label) return String(d.source_label);
  return SIGNIN_SOURCE_NAME[d.source] || '';
}
function signinSourceChip(detail) {
  const label = signinSourceLabel(detail);
  if (!label) return '';
  const src = detail && detail.source ? String(detail.source) : '';
  return `<span class="chip" data-signin-source="${esc(src)}" title="这次签到 / 每日积分的来源">${esc(label)}</span>`;
}

// CodeArts 等余额回读带 total / used / points(剩余) / expiring(当日到期额度，次日过期) 的账单口径：
// 只在 detail 里真有这些字段时显示，别的平台不显示空行；数字最多两位小数。
function checkinBalanceSummary(detail) {
  const d = detail || {};
  const num = v => (v === null || v === undefined || v === '' || typeof v === 'boolean' || !Number.isFinite(Number(v))) ? null : Number(v);
  const fmt = v => String(Math.round(v * 100) / 100);
  const total = num(d.total), used = num(d.used), remain = num(d.points), expiring = num(d.expiring);
  if (total === null && used === null && expiring === null) return '';
  const parts = [];
  if (remain !== null) parts.push(`<span>剩余 <b>${fmt(remain)}</b></span>`);
  if (total !== null) parts.push(`<span>总额 <b>${fmt(total)}</b></span>`);
  if (used !== null) parts.push(`<span>已用 <b>${fmt(used)}</b></span>`);
  if (expiring !== null) parts.push(`<span title="当日到期额度：平台返回的 package_credit_expiring_amount（签到所得当日额度次日过期）">当日到期额度 <b>${fmt(expiring)}</b></span>`);
  if (d.expire_at) parts.push(`<span>到期 <b>${esc(d.expire_at)}</b></span>`);
  return `<div class="ck-balance-note">${parts.join('<span class="sep">·</span>')}</div>`;
}

