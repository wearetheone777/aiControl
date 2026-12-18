// 实时进度弹窗（F12）：一项一项出结果的流式执行共用——账号页批量签到 / 顶栏「立即签到」/ 待办「去签到」
// 走 /api/checkins/run-stream，任务页「立即执行」走 /api/tasks/{id}/run-stream。
//
// 这里只管外壳：标题行（计数）、进度条、结果列表（行的增改）、停止 / 关闭即中止、断线与出错的收尾、
// 结束后刷新当前页。行怎么画由入口给（row(item, state, result)），事件怎么解读也由入口给。
//
// 行的状态：wait 等待中 / run 执行中 / done 已出结果；入口还可以用自己的状态（任务页的「未执行」）。
// leftovers：收场时把还停在旧状态里的行换成给定的状态（如 { wait: 'skip', run: 'unknown' }）；不给就原样留着。
// 行靠 key 识别：同一个 key 反复 update 是就地重画；一个账号 × 动作出多条结果时（成长中心子项）入口自己加行，
// 加的时候标 uncounted——子行不计进「已完成 / 总数」，进度按账号 × 动作数，不按结果条数。
//
// 用法：
//   const view = openProgress({ title, hint, row, label, stopped, lost, extra, leftovers });
//   await view.run(path, body, ev => { … view.setRows / update / add / tick，收到汇总时 view.finish(…) … });
// stackHead：标题行较长时（任务的汇总）让提示另起一行，不跟标题挤在同一行
function openProgress(opts) {
  const { title, hint = '', row, label = '', stopped, lost, extra = '', wide = false, stackHead = false,
    leftovers } = opts;
  // 上一个弹窗还开着（连点、或从别的入口又触发了一次）：先让它按"关闭"收尾，免得两条流往同一个列表里写
  if (document.querySelector('#modal-root .modal-mask')) closeModal();
  openModal(title, `<div class="bp-head${stackHead ? ' stack' : ''}"><b id="bp-count">正在开始…</b>
      <span class="hint">${esc(hint)}</span></div>
    <div class="bp-bar"><i id="bp-bar"></i></div>
    <div class="bp-list" id="bp-list"></div>
    <div class="form-foot"><span id="bp-extra" style="display:flex;gap:8px"></span>
      <span style="display:flex;gap:8px"><button class="btn ghost" id="bp-stop">停止</button>
        <button class="btn" data-act="close-modal">关闭</button></span></div>`, wide);
  // 只认自己这一次画出来的元素：上一个弹窗被关掉后它的收尾是异步才跑到的，那时同名 id 已经是下一个弹窗的了
  const $ = id => document.getElementById(id);
  const dom = { count: $('bp-count'), bar: $('bp-bar'), list: $('bp-list'), extra: $('bp-extra'), stop: $('bp-stop'),
    title: document.querySelector('#modal-root .modal-h h3') };
  const live = el => !!el && el.isConnected;      // 弹窗已经被别的弹窗顶掉时，这个 view 什么都不要再碰
  const ctl = new AbortController();
  dom.stop.onclick = () => ctl.abort();
  onModalClose(() => ctl.abort());              // 点 × / 遮罩 / Esc 关掉弹窗 = 中止
  const rows = new Map();                       // key → { item, state, result, counted }
  const order = [];                             // 行的显示顺序（key）
  let ended = false;                            // finish 调过才算收场：之后的断线 / 出错不再重复收尾
  let finishing = null;                         // 收场时刷新当前页的那个 promise

  const el = key => (live(dom.list) ? Array.from(dom.list.children).find(n => n.dataset.bpKey === key) : null);
  // 行的根元素上标 data-bp-key，之后靠它找到这一行就地重画（入口的 row() 不用管）
  const html = (key, rec) => String(row(rec.item, rec.state, rec.result)).trim()
    .replace(/^<(\w+)(\s|>)/, `<$1 data-bp-key="${esc(key)}"$2`);
  const paint = key => { const node = el(key); if (node) node.outerHTML = html(key, rows.get(key)); };

  function add(item, state, result, where) {
    const key = String(item.key != null ? item.key : item.id);
    if (rows.has(key)) return;
    let at = order.length;
    if (where && where.top) at = 0;
    else if (where && where.after != null) { const i = order.indexOf(String(where.after)); if (i >= 0) at = i + 1; }
    else if (where && where.beforeIndex != null) at = order.findIndex(k => rows.get(k).item.index > where.beforeIndex);
    if (at < 0) at = order.length;
    order.splice(at, 0, key);
    rows.set(key, { item: { ...item, key }, state, result, counted: !(where && where.uncounted) });
    if (!live(dom.list)) return;
    const markup = html(key, rows.get(key));
    const prev = at > 0 ? el(order[at - 1]) : null;
    if (prev) prev.insertAdjacentHTML('afterend', markup);
    else if (at === 0 && dom.list.firstElementChild) dom.list.firstElementChild.insertAdjacentHTML('beforebegin', markup);
    else dom.list.insertAdjacentHTML('beforeend', markup);
  }

  const view = {
    // 已完成 / 总数都只数"计入进度"的行：标了 uncounted 的（一个账号 × 动作下面的子项）不算
    get done() { let n = 0; rows.forEach(r => { if (r.counted && r.state === 'done') n += 1; }); return n; },
    // 总数 = 已出结果的 + 还在排队 / 执行中的。预估之外加进来的行（未知动作、无匹配账号）算进来，
    // 收场时被标成「未执行」这类不再是进行中的行不算，免得跑完了进度条还差一截
    get total() {
      let n = 0;
      rows.forEach(r => { if (r.counted && (r.state === 'done' || r.state === 'wait' || r.state === 'run')) n += 1; });
      return n;
    },
    signal: ctl.signal,
    count(text) { if (live(dom.count)) dom.count.textContent = text; },
    title(text) { if (live(dom.title)) dom.title.textContent = text; },
    // 标题行写「已完成 / 总数」，进度条走到相应位置
    tick() {
      this.count(`${this.done} / ${this.total}`);
      this.fill();
    },
    // 只走进度条不动标题：收场后行被标成「未执行」这类不再计入总数，正常跑完时条要按剩下的重算到头。
    // 中途停掉的不调（行也退出了计数），条留在停下的位置，免得看着像跑完了
    fill() {
      if (live(dom.bar)) dom.bar.style.width = (this.total ? Math.round(this.done * 100 / this.total) : 100) + '%';
    },
    // start 事件：按给定顺序列出等待中的行（每项有 key 或 id）
    setRows(items) {
      rows.clear();
      order.length = 0;
      if (live(dom.list)) dom.list.innerHTML = '';
      items.forEach(item => add(item, 'wait'));
    },
    // 就地重画一行；这个 key 还不在列表里时什么都不做并返回 false
    update(key, state, result) {
      key = String(key);
      const rec = rows.get(key);
      if (!rec) return false;
      rec.state = state;
      if (result !== undefined) rec.result = result;
      paint(key);
      return true;
    },
    // 新加一行并画出来。where：{ after: key } 接在某一行的后面；{ beforeIndex: n } 接在第一个 index 更大的行前面；
    // { top: true } 放最前；省略 = 接在末尾。where.uncounted：这一行不计进「已完成 / 总数」
    add,
    has: key => rows.has(String(key)),
    // 收场：写标题、把还停在旧状态里的行换成 leftovers 指定的状态、去掉「停止」、提示、刷新当前页。只会生效一次
    finish({ headline, toast: message, toastType = 'ok', extra: buttons = (typeof extra === 'function' ? extra() : extra),
      leftovers: marks = leftovers } = {}) {
      if (ended) return finishing;
      ended = true;
      if (live(dom.count) && headline) dom.count.textContent = headline;
      if (marks) rows.forEach((rec, key) => { if (marks[rec.state]) { rec.state = marks[rec.state]; paint(key); } });
      if (live(dom.stop)) dom.stop.remove();
      if (live(dom.extra)) dom.extra.innerHTML = buttons || '';
      if (message) toast(message, toastType);
      finishing = render(current);
      return finishing;
    },
    // 跑一条流：入口的 onEvent 只管业务事件；停止 / 断线 / 出错三种收尾在这里，文案跟着入口走
    async run(path, body, onEvent) {
      const cutShort = () => {                   // 中途断的：服务端还要把手上的那一项跑完才收尾，过几秒再把页面刷新一遍
        setTimeout(() => { if (ended) render(current); }, 4000); };
      try {
        await API.streamPost(path, body, onEvent, ctl.signal);
        if (!ended) {                            // 没收到汇总连接就断了：结果可能不完整，如实说
          const mine = lost ? lost(this) : {};
          this.finish({
            headline: mine.headline ?? (this.done ? `连接中断：完成 ${this.done} / ${this.total}` : '连接中断，没有拿到结果'),
            toast: mine.toast ?? `${label}：连接中断，完成 ${this.done} / ${this.total}`, toastType: 'err' });
          cutShort();
        }
      } catch (err) {
        if (!ended) {
          if (err.name === 'AbortError') {
            this.finish({ headline: stopped ? stopped(this) : `已停止：完成 ${this.done} / ${this.total}` });
            cutShort();
          } else this.finish({ headline: err.status === 409 ? err.message : `出错：${err.message}`, toast: err.message, toastType: 'err' });
        }
      }
      if (finishing) await finishing;           // 等当前页刷新完再算结束
    },
  };
  return view;
}
