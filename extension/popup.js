// aiControl 浏览器扩展弹窗：读当前站点的 Cookie（智谱另读 localStorage 里的设备号），POST 到本机面板建账号。
(function () {
  'use strict';
  var CORE = window.AIC_EXT_CORE;
  var DEFAULT_PANEL = 'http://127.0.0.1:8123';
  var $ = function (id) { return document.getElementById(id); };

  function loadSettings() {
    return new Promise(function (resolve) {
      try {
        chrome.storage.local.get({ panelUrl: DEFAULT_PANEL, token: '' }, function (items) {
          resolve(items || { panelUrl: DEFAULT_PANEL, token: '' });
        });
      } catch (e) { resolve({ panelUrl: DEFAULT_PANEL, token: '' }); }
    });
  }

  function saveSettings(panelUrl, token) {
    return new Promise(function (resolve) {
      try { chrome.storage.local.set({ panelUrl: panelUrl, token: token }, function () { resolve(); }); }
      catch (e) { resolve(); }
    });
  }

  function activeTab() {
    return new Promise(function (resolve) {
      try { chrome.tabs.query({ active: true, currentWindow: true }, function (tabs) { resolve((tabs && tabs[0]) || null); }); }
      catch (e) { resolve(null); }
    });
  }

  function cookiesFor(url) {
    return new Promise(function (resolve) {
      try {
        chrome.cookies.getAll({ url: url }, function (cookies) {
          var err = chrome.runtime && chrome.runtime.lastError;
          if (err) { resolve([]); return; }
          resolve(cookies || []);
        });
      } catch (e) { resolve([]); }
    });
  }

  function readStorage(tabId, key) {
    return new Promise(function (resolve) {
      if (tabId === undefined || tabId === null || !chrome.scripting || !chrome.scripting.executeScript) { resolve(''); return; }
      try {
        chrome.scripting.executeScript({
          target: { tabId: tabId },
          func: function (k) { try { return localStorage.getItem(k) || ''; } catch (e) { return ''; } },
          args: [key]
        }, function (results) {
          var err = chrome.runtime && chrome.runtime.lastError;
          if (err) { resolve(''); return; }
          var first = results && results[0];
          resolve(first && typeof first.result === 'string' ? first.result : '');
        });
      } catch (e) { resolve(''); }
    });
  }

  function setStatus(text, kind) {
    var box = $('status');
    box.textContent = text || '';
    box.className = kind || '';
  }

  async function collect(platform, tab) {
    var all = [];
    var urls = platform.cookieUrls || [];
    for (var i = 0; i < urls.length; i++) {
      var list = await cookiesFor(urls[i]);
      for (var j = 0; j < list.length; j++) all.push(list[j]);
    }
    var storage = {};
    var keys = platform.storageKeys || [];
    for (var k = 0; k < keys.length; k++) storage[keys[k]] = await readStorage(tab.id, keys[k]);
    return CORE.capture(platform.key, all, storage);
  }

  function normalizePanel(value) {
    var url = String(value || '').trim().replace(/\/+$/, '');
    if (!/^https?:\/\/[^\s]+$/i.test(url)) throw new Error('面板地址要以 http:// 或 https:// 开头');
    return url;
  }

  async function init() {
    var settings = await loadSettings();
    $('panel-url').value = settings.panelUrl || DEFAULT_PANEL;
    $('token').value = settings.token || '';
    var tab = await activeTab();
    var platform = tab ? CORE.platformForUrl(tab.url || '') : null;
    window.__aicPopup = { tab: tab, platform: platform };
    if (!platform) {
      $('site').textContent = '当前站点暂不支持';
      $('hint').textContent = '支持：豆包 / 百度搭子 / ModelScope / 智谱清言 / 小米 MiMo / LongCat / Meoo 秒悟 / Token Harbor / River AI / 办公小浣熊 / WPS 灵犀 / 千问办公';
      $('capture').disabled = true;
      $('alias').disabled = true;
      return;
    }
    $('site').textContent = platform.name;
    $('hint').textContent = '支持一键导入到本机 aiControl';
    $('alias').value = platform.defaultAlias || '';
    $('capture').disabled = false;
    $('alias').disabled = false;
  }

  async function capture() {
    var state = window.__aicPopup || {};
    var platform = state.platform;
    if (!platform) return;
    var button = $('capture');
    button.disabled = true;
    setStatus('正在读取当前站点登录态…', '');
    try {
      var panelUrl = normalizePanel($('panel-url').value);
      var token = ($('token').value || '').trim();
      await saveSettings(panelUrl, token);
      var built;
      try { built = await collect(platform, state.tab || {}); }
      catch (e) { setStatus(e && e.message ? e.message : String(e), 'err'); return; }
      var alias = ($('alias').value || '').trim() || built.defaultAlias;
      var headers = { 'Content-Type': 'application/json' };
      if (token) headers['X-AIC-Token'] = token;
      var reply;
      try {
        reply = await fetch(panelUrl + '/api/accounts', {
          method: 'POST', headers: headers,
          body: JSON.stringify({ platform: platform.key, alias: alias, credential_ref: JSON.stringify(built.credential) })
        });
      } catch (e) { setStatus('连不上面板（' + panelUrl + '）：' + (e && e.message ? e.message : '网络错误'), 'err'); return; }
      var data = null;
      try { data = await reply.json(); } catch (e) { data = null; }
      if (!reply.ok) {
        setStatus('导入失败：' + ((data && (data.detail || data.message)) || ('HTTP ' + reply.status)), 'err');
        return;
      }
      setStatus('已导入：' + ((data && data.alias) || alias) + (data && data.id ? '（#' + data.id + '）' : ''), 'ok');
      $('alias').value = platform.defaultAlias || '';
    } finally {
      button.disabled = false;
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    $('capture').addEventListener('click', capture);
    init();
  });
})();
