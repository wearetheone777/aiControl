// 抽奖面板：只保留百度搭子账号选择 + 官方「好运充能站」抽奖转盘（同源代理 /app/booster）
async function pageLottery() {
  const [lots, accts] = await Promise.all([API.lotteries(), API.accounts()]);
  const realLots = lots.filter(l => l.real);
  if (!realLots.length) return `<div class="card">${emptyBlock('暂无抽奖活动', 'gift')}</div>`;
  const cards = realLots.map(l => {
    const pool = accts.filter(a => a.platform === l.platform && !a.demo);
    const opts = pool.map((a, idx) => `<option data-i18n-skip value="${a.id}"${idx === 0 ? ' selected' : ''}>${esc(a.alias)}${a.username ? '（@' + esc(a.username) + '）' : ''}</option>`).join('');
    const first = pool.length ? pool[0].id : '';
    const frameUrl = `/app/booster?account_id=${encodeURIComponent(first)}`;
    return `<div class="card lottery-real" data-real-lottery="${l.id}">
      <div class="official-widget-bar">
        <select id="lottery-acct-${l.id}" data-change="real-lottery-acct" data-id="${l.id}" ${pool.length ? '' : 'disabled'} aria-label="选择百度搭子账号">
          <option value="">${pool.length ? '选择百度搭子账号' : '还没有可用的百度搭子账号'}</option>${opts}</select>
      </div>
      ${pool.length
        ? `<div class="official-widget-shell" data-official-shell="${l.id}">
            <div class="official-lottery-loading" data-official-loading="${l.id}"><span class="spinner"></span><span>正在加载官方抽奖转盘…</span></div>
            <iframe class="official-lottery-frame" id="official-frame-${l.id}" src="${frameUrl}" title="百度搭子官方抽奖转盘" allow="clipboard-read; clipboard-write; fullscreen"></iframe>
          </div>`
        : `<div class="official-lottery-empty">${emptyBlock('请先在账号页添加百度搭子账号', 'user')}</div>`}
    </div>`;
  }).join('');
  return {
    html: `<div class="lottery-page">${cards}</div>`,
    after: () => {
      installOfficialWidgetResize();
      realLots.forEach(l => {
        const pool = accts.filter(a => a.platform === l.platform && !a.demo);
        const sel = document.getElementById('lottery-acct-' + l.id);
        if (pool.length && sel) {
          sel.value = String(pool[0].id);
          watchOfficialWidget(l.id);
        }
      });
    },
  };
}

// --- 只截取官方「好运充能站」弹窗（3x3 抽奖转盘）嵌入面板，不展示完整充能计划页面 ---
const _officialWidgetTimers = {};
const _officialWidgetGen = {};

function rescaleOfficialWidget(frame) {
  const scale = Number(frame.dataset.officialScale || 1);
  if (frame.dataset.officialMode !== 'zoom') return;
  let doc;
  try { doc = frame.contentDocument; } catch (e) { return; }
  if (!doc || !doc.documentElement) return;
  const z = Math.max(1, scale);
  doc.documentElement.style.setProperty('--aic-official-zoom', String(z));
  if (!doc.getElementById('aic-official-zoom-style')) {
    const style = doc.createElement('style');
    style.id = 'aic-official-zoom-style';
    style.textContent = '[data-app-modal] > [class*="card-"]{zoom:var(--aic-official-zoom,1)!important}';
    (doc.head || doc.documentElement).appendChild(style);
  }
  for (const modal of doc.querySelectorAll('[data-app-modal]')) {
    for (const card of modal.children) {
      if (String(card.className || '').includes('card-')) card.style.setProperty('zoom', String(z), 'important');
    }
  }
}

function fitOfficialWidget(frame) {
  const shell = frame.closest('.official-widget-shell');
  if (!shell) return;
  const avail = Math.floor(shell.clientWidth || 0);
  if (!avail) return;
  if (avail >= 645) {
    const scale = Math.min(1.4, avail / 645);
    const w = Math.round(645 * scale);
    const h = Math.round(540 * scale);
    frame.dataset.officialMode = 'zoom';
    frame.dataset.officialScale = String(scale);
    frame.style.transform = 'none';
    frame.style.width = `${w}px`;
    frame.style.height = `${h}px`;
    shell.style.height = `${h}px`;
    rescaleOfficialWidget(frame);
  } else {
    const scale = avail / 645;
    frame.dataset.officialMode = 'shrink';
    frame.dataset.officialScale = '1';
    frame.style.width = '645px';
    frame.style.height = '540px';
    frame.style.transform = `scale(${scale})`;
    shell.style.height = `${Math.round(540 * scale)}px`;
  }
}

function installOfficialWidgetResize() {
  if (window._aicOfficialFit) return;
  window._aicOfficialFit = true;
  window.addEventListener('resize', () => {
    document.querySelectorAll('.official-lottery-frame').forEach(fitOfficialWidget);
  });
}

function findOfficialModal(doc) {
  const nodes = [...doc.querySelectorAll('[data-app-modal]'), ...doc.querySelectorAll('[class*="overlay-"]')];
  for (const node of nodes) {
    const text = node.innerText || '';
    if (text.includes('好运充能站') || text.includes('我的奖品') || text.includes('立即充能')
        || node.querySelector('[class*="grid-cols-3"]')) return node;
  }
  return null;
}

function isolateOfficialModal(doc, overlay) {
  if (!doc.getElementById('aic-official-isolate')) {
    const style = doc.createElement('style');
    style.id = 'aic-official-isolate';
    style.textContent = 'html,body{margin:0!important;padding:0!important;background:transparent!important;overflow:hidden!important;}';
    (doc.head || doc.documentElement).appendChild(style);
  }
  const children = [...overlay.children];
  const card = children.find(c => c.querySelector && c.querySelector('button[aria-label="关闭"]'))
    || children.find(c => String(c.className || '').includes('card-'))
    || children.find(c => !String(c.className || '').includes('DragBar'));
  if (!card) return false;
  // 沿着 overlay 到 body 的祖先链，把同级节点全部隐藏（只留抽奖弹窗这一支）
  let node = overlay;
  while (node && node !== doc.body && node.parentElement) {
    const parent = node.parentElement;
    for (const sib of [...parent.children]) {
      if (sib === node || ['SCRIPT', 'STYLE', 'LINK', 'TEMPLATE', 'NOSCRIPT'].includes(sib.tagName)) continue;
      sib.style.setProperty('display', 'none', 'important');
    }
    node = parent;
  }
  for (const c of children) {
    if (c !== card) c.style.setProperty('display', 'none', 'important');
  }
  let p = card;
  while (p && p !== doc.documentElement) {
    if (p === overlay) {
      p.style.setProperty('display', 'flex', 'important');
      p.style.setProperty('align-items', 'center', 'important');
      p.style.setProperty('justify-content', 'center', 'important');
      p.style.setProperty('position', 'fixed', 'important');
      p.style.setProperty('inset', '0', 'important');
      p.style.setProperty('width', '100vw', 'important');
      p.style.setProperty('height', '100vh', 'important');
      p.style.setProperty('padding', '0', 'important');
      p.style.setProperty('margin', '0', 'important');
      p.style.setProperty('background', 'transparent', 'important');
      p.style.setProperty('overflow', 'hidden', 'important');
      p.style.setProperty('visibility', 'visible', 'important');
      p.style.setProperty('opacity', '1', 'important');
      p.style.setProperty('animation', 'none', 'important');
    } else if (p === card) {
      p.style.setProperty('display', 'block', 'important');
      p.style.setProperty('visibility', 'visible', 'important');
      p.style.setProperty('opacity', '1', 'important');
      p.style.setProperty('animation', 'none', 'important');
      p.style.setProperty('margin', '0', 'important');
      p.style.setProperty('flex', 'none', 'important');
    } else {
      p.style.setProperty('display', 'block', 'important');
      p.style.setProperty('visibility', 'visible', 'important');
    }
    p = p.parentElement;
  }
  for (const b of card.querySelectorAll('button[aria-label="关闭"]')) b.style.setProperty('display', 'none', 'important');
  // 去掉底部其他用户中奖播报与「我的奖品」入口，并收起多余留白
  const inner = card.firstElementChild;
  if (inner) {
    for (const el of [...inner.children]) {
      const text = el.innerText || '';
      if (text.includes('抽中了') || text.includes('我的奖品')) el.style.setProperty('display', 'none', 'important');
    }
    inner.style.setProperty('min-height', '0', 'important');
    inner.style.setProperty('max-height', 'none', 'important');
    inner.style.setProperty('height', '540px', 'important');
    card.style.setProperty('height', '540px', 'important');
  }
  doc.documentElement.style.setProperty('background', 'transparent', 'important');
  doc.body.style.setProperty('margin', '0', 'important');
  doc.body.style.setProperty('background', 'transparent', 'important');
  doc.body.style.setProperty('overflow', 'hidden', 'important');
  const frame = doc.defaultView && doc.defaultView.frameElement;
  if (frame) rescaleOfficialWidget(frame);
  return true;
}

function watchOfficialWidget(id) {
  clearInterval(_officialWidgetTimers[id]);
  delete _officialWidgetTimers[id];
  const shell = document.querySelector(`[data-official-shell="${id}"]`);
  if (shell) shell.classList.remove('is-ready');
  const initialFrame = document.getElementById('official-frame-' + id);
  if (initialFrame) fitOfficialWidget(initialFrame);
  let triggered = false;
  let elapsed = 0;
  const tick = () => {
    const frame = document.getElementById('official-frame-' + id);
    if (!frame) { clearInterval(timer); delete _officialWidgetTimers[id]; return; }
    fitOfficialWidget(frame);
    let doc;
    try { doc = frame.contentDocument; } catch (e) { doc = null; }
    if (!doc || !doc.body) return;
    let overlay = findOfficialModal(doc);
    if (!overlay && !triggered) {
      const trigger = doc.querySelector('img[src*="go-prize-btn"], img[class*="goPrizeImg"]');
      if (trigger) {
        triggered = true;
        const target = trigger.closest('.cursor-pointer') || trigger.parentElement || trigger;
        target.click();
      }
    }
    if (overlay) {
      if (isolateOfficialModal(doc, overlay)) {
        const sh = document.querySelector(`[data-official-shell="${id}"]`);
        if (sh) sh.classList.add('is-ready');
        fitOfficialWidget(frame);
        clearInterval(timer);
        delete _officialWidgetTimers[id];
        return;
      }
    }
    elapsed += 100;
    if (elapsed > 30000) {
      clearInterval(timer);
      delete _officialWidgetTimers[id];
      const load = document.querySelector(`[data-official-loading="${id}"]`);
      if (load) load.innerHTML = `${Icon('alert', 14)}<span>官方抽奖转盘加载超时，请刷新页面重试</span>`;
    }
  };
  const timer = setInterval(tick, 100);
  _officialWidgetTimers[id] = timer;
  setTimeout(tick, 40);
}

// 切换百度搭子账号：重载官方页面，等新文档加载完再重新截取抽奖转盘（避免读到旧页面的弹窗）
function loadRealLottery(id, accountId) {
  if (!accountId) return;
  const frame = document.getElementById('official-frame-' + id);
  const url = `/app/booster?account_id=${encodeURIComponent(accountId)}`;
  if (!frame) return;
  clearInterval(_officialWidgetTimers[id]);
  delete _officialWidgetTimers[id];
  const shell = frame.closest('.official-widget-shell');
  if (shell) shell.classList.remove('is-ready');
  const load = document.querySelector(`[data-official-loading="${id}"]`);
  if (load) load.innerHTML = '<span class="spinner"></span><span>正在加载官方抽奖转盘…</span>';
  const gen = (_officialWidgetGen[id] || 0) + 1;
  _officialWidgetGen[id] = gen;
  frame.onload = () => {
    if ((_officialWidgetGen[id] || 0) !== gen) return;
    frame.onload = null;
    watchOfficialWidget(id);
  };
  frame.src = `${url}&_r=${Date.now()}`;
}
