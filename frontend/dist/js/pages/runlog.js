// F76 运行日志：服务端运行日志（接口 500、调度器 / uvicorn 冒到顶层的错误等），内容在写盘前已脱敏（F95）。
// 筛选条件放在模块变量里；自动刷新和输入关键词时只重画列表区，工具栏不动，焦点和下拉选项都不会丢。
const RL_LIMIT = 500;
const RL_LEVELS = [['', '全部'], ['warn', '警告'], ['error', '错误']];
const RL_HOURS = [[1, '最近 1 小时'], [24, '最近 24 小时'], [168, '最近 7 天'], [0, '全部时间']];
const RL_TAG = { INFO: ['accent', '信息'], WARNING: ['orange', '警告'], ERROR: ['failed', '错误'], CRITICAL: ['failed', '严重'] };
let _rlFilter = { level: '', hours: 0, q: '' };
let _rlAuto = false;
let _rlTimer = null;
let _rlSeq = 0;

function runlogQuery() {
  const q = new URLSearchParams({ limit: RL_LIMIT });
  if (_rlFilter.level) q.set('level', _rlFilter.level);
  if (_rlFilter.hours) q.set('hours', _rlFilter.hours);
  if (_rlFilter.q) q.set('q', _rlFilter.q);
  return '?' + q.toString();
}

function runlogLine(x) {
  const [tone, label] = RL_TAG[x.level] || ['gray', x.level];
  return `<div class="rl-line"><span class="rl-time">${esc(x.time)}</span>${tag(tone, label)}
    <span class="rl-src" title="${esc(x.source)}">${esc(x.source)}</span><span class="rl-msg">${esc(x.message)}</span></div>`;
}

function runlogListHtml(r) {
  const lines = r.lines || [], files = r.files || [];
  const total = files.reduce((sum, f) => sum + f.bytes, 0);
  const empty = r.scanned ? '没有符合条件的日志' : '还没有日志：接口异常、调度器或网关报错时会记在这里';
  const note = [
    `按时间先后 · 共 ${r.returned} 条（扫描 ${r.scanned} 条）`,
    r.truncated ? `符合条件的超过 ${RL_LIMIT} 条，只显示最新 ${RL_LIMIT} 条` : '',
    r.origin === 'file' ? '进程刚启动或日志刚清空，显示的是日志文件回读' : '',
    `日志文件 ${fmtBytes(r.file_bytes)}` + (files.length > 1 ? `（另有 ${files.length - 1} 个轮转备份，合计 ${fmtBytes(total)}）` : ''),
  ].filter(Boolean).join(' · ');
  return `<div class="rl-list" id="rl-list">${lines.map(runlogLine).join('') || emptyBlock(empty, 'file')}</div>
    <div class="form-foot"><span class="hint">${esc(note)}</span></div>`;
}

async function pageRunlog() {
  const r = await API.get('/api/runlog' + runlogQuery());
  const chip = (arg, active, label) => `<button class="chip chip-btn${active ? ' active' : ''}" type="button"
    data-act="rl-level" data-arg="${arg}">${esc(label)}</button>`;
  const option = ([v, label]) => `<option value="${v}"${_rlFilter.hours === v ? ' selected' : ''}>${label}</option>`;
  return { html: `<div class="card">
    <div class="card-h"><span class="card-title">运行日志</span>
      <span class="card-hint">写盘前已脱敏：令牌、密钥、密码一律记成 ***</span>
      <span class="card-h-actions">
        <label class="check inline" title="每 5 秒刷新一次列表"><input type="checkbox" id="rl-auto"${_rlAuto ? ' checked' : ''}>自动刷新</label>
        <button class="btn sm" type="button" data-act="rl-refresh">${Icon('refresh', 13)}刷新</button>
        <button class="btn sm ghost danger" type="button" data-act="rl-clear" title="清空内存缓冲、日志文件和轮转备份">清空</button></span></div>
    <div class="card-b">
      <div style="display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-bottom:12px">
        <span>${RL_LEVELS.map(([v, label]) => chip(v, _rlFilter.level === v, label)).join(' ')}</span>
        <select id="rl-hours" aria-label="时间范围">${RL_HOURS.map(option).join('')}</select>
        <input id="rl-q" type="search" value="${esc(_rlFilter.q)}" placeholder="搜来源 / 内容" maxlength="80"
          autocomplete="off" style="min-width:180px;flex:1">
      </div>
      <div id="rl-body">${runlogListHtml(r)}</div>
    </div>
  </div>`, after() { runlogBind(); } };
}

// 只重画列表区和页脚：自动刷新、改筛选、输关键词都走这里，搜索框不丢焦点
async function refreshRunlogList() {
  const seq = ++_rlSeq;
  try {
    const r = await API.get('/api/runlog' + runlogQuery());
    if (seq !== _rlSeq || !document.getElementById('rl-body') || current !== 'runlog') return;
    const sticky = runlogAtBottom();      // 重画前先记下是否贴着底部
    document.getElementById('rl-body').innerHTML = runlogListHtml(r);
    runlogScroll(sticky);
  } catch (err) { toast(err.message, 'err'); }
}


function runlogAtBottom() {
  const list = document.getElementById('rl-list');
  if (!list) return true;
  return list.scrollHeight - list.scrollTop - list.clientHeight < 32;   // 原本就贴着底部才继续贴底
}
function runlogScroll(bottom) {
  const list = document.getElementById('rl-list');
  if (bottom && list) list.scrollTop = list.scrollHeight;
}

// 自动刷新：每次重画后重新挂 5 秒计时器；离开本页后计时器触发时发现页面不是运行日志，就不再续
function runlogArm() {
  clearTimeout(_rlTimer);
  if (!_rlAuto) return;
  _rlTimer = setTimeout(async () => {
    if (current !== 'runlog' || !_rlAuto) return;
    await refreshRunlogList();
    runlogArm();
  }, 5000);
}

// 工具栏（等级 chip / 时间范围 / 关键词 / 自动刷新）不在重画区 #rl-body 里，每次进页面绑一次就够
let _rlQTimer = null;
function runlogBind() {
  runlogScroll(true);
  runlogArm();
  const auto = document.getElementById('rl-auto');
  if (auto) auto.onchange = () => { _rlAuto = auto.checked; runlogArm(); if (_rlAuto) refreshRunlogList(); };
  const hours = document.getElementById('rl-hours');
  if (hours) hours.onchange = () => { _rlFilter.hours = +hours.value; refreshRunlogList(); };
  const q = document.getElementById('rl-q');
  if (q) q.oninput = () => {
    clearTimeout(_rlQTimer);
    _rlQTimer = setTimeout(() => { _rlFilter.q = q.value.trim(); refreshRunlogList(); }, 250);
  };
}

async function runlogLevel(btn) {
  _rlFilter.level = btn.dataset.arg || '';
  // 等级 chip 不随列表重画，选中态在这里同步
  document.querySelectorAll('[data-act=rl-level]').forEach(b => b.classList.toggle('active', b === btn));
  await refreshRunlogList();
}

async function runlogRefresh(btn) { await withLoading(btn, () => refreshRunlogList()); }

// 清空不弹系统确认框（安卓 WebView 里不一定可用）：第一次点变成"再点一次确认"
async function runlogClear(btn) {
  if (!btn.dataset.confirm) {
    btn.dataset.confirm = '1';
    btn.innerHTML = '再点一次确认清空';
    return;
  }
  try {
    await withLoading(btn, () => API.del('/api/runlog'));
    toast('运行日志已清空');
    await refreshRunlogList();
  } catch (err) { toast(err.message, 'err'); }
}
