// aiControl 浏览器扩展核心：站点 → 平台映射、Cookie 头拼装、凭据构造（纯函数，无 chrome API，可在 node 里测）
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.AIC_EXT_CORE = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  function hostMatches(host, base) {
    return host === base || host.endsWith('.' + base);
  }

  function cookieHeader(cookies) {
    return (cookies || [])
      .filter(function (c) { return c && c.name && c.value !== undefined && c.value !== null && String(c.value) !== ''; })
      .map(function (c) { return c.name + '=' + c.value; })
      .join('; ');
  }

  function mergeCookies(lists) {
    var seen = new Map();
    (lists || []).forEach(function (list) {
      (list || []).forEach(function (c) {
        if (!c || !c.name || c.value === undefined || c.value === null || String(c.value) === '') return;
        if (!seen.has(c.name)) seen.set(c.name, c);
      });
    });
    return Array.from(seen.values());
  }

  function cookieValue(cookies, name) {
    var hit = (cookies || []).find(function (c) { return c && c.name === name && c.value; });
    if (!hit) return '';
    return String(hit.value).trim().replace(/^["']+|["']+$/g, '');
  }

  var PLATFORMS = [
    {
      key: 'doubao',
      name: '豆包',
      defaultAlias: '豆包（网页导入）',
      host: 'doubao.com',
      cookieUrls: ['https://www.doubao.com/'],
      storageKeys: [],
      capture: function (cookies) {
        var header = cookieHeader(cookies);
        if (!cookieValue(cookies, 'sessionid') && !cookieValue(cookies, 'sessionid_ss')) {
          throw new Error('当前站点还没有豆包登录态（缺少 sessionid），请先登录');
        }
        return { credential: { cookie: header }, defaultAlias: '豆包（网页导入）' };
      }
    },
    {
      key: 'badazi',
      name: '百度搭子 DuMate',
      defaultAlias: '百度搭子（网页导入）',
      host: 'baidu.com',
      cookieUrls: ['https://console.bce.baidu.com/', 'https://www.baidu.com/'],
      storageKeys: [],
      capture: function (cookies) {
        var merged = mergeCookies([cookies]);
        var csrf = cookieValue(merged, 'bce-user-info');
        if (!csrf) throw new Error('没有找到百度搭子控制台会话（缺少 bce-user-info），请先打开 console.bce.baidu.com 登录');
        if (!cookieValue(merged, 'bce-sessionid') && !cookieValue(merged, 'bce-long-term-sessionid')) {
          throw new Error('控制台会话不完整（缺少 bce-sessionid），请先在 console.bce.baidu.com 打开搭子页面');
        }
        return { credential: { cookie: cookieHeader(merged), csrf: csrf }, defaultAlias: '百度搭子（网页导入）' };
      }
    },
    {
      key: 'modelscope',
      name: 'ModelScope 魔搭',
      defaultAlias: '魔搭（网页导入）',
      host: 'modelscope.cn',
      cookieUrls: ['https://www.modelscope.cn/'],
      storageKeys: [],
      capture: function (cookies) {
        var header = cookieHeader(cookies);
        if (!header) throw new Error('当前站点还没有可用的 Cookie，请先登录 ModelScope');
        return { credential: { cookie: header }, defaultAlias: '魔搭（网页导入）' };
      }
    },
    {
      key: 'zhipu',
      name: '智谱清言',
      defaultAlias: '智谱清言（网页导入）',
      host: 'chatglm.cn',
      cookieUrls: ['https://chatglm.cn/', 'https://www.chatglm.cn/'],
      storageKeys: ['chatglm-deid'],
      capture: function (cookies, storage) {
        var token = cookieValue(cookies, 'chatglm_token');
        if (!token) throw new Error('当前站点还没有智谱清言登录态（缺少 chatglm_token），请先登录');
        var deviceId = String((storage || {})['chatglm-deid'] || '').trim();
        var credential = { token: token };
        if (deviceId) credential.device_id = deviceId;
        return { credential: credential, defaultAlias: '智谱清言（网页导入）' };
      }
    }
  ];

  function platformForUrl(url) {
    var host;
    try { host = new URL(url).hostname.toLowerCase(); } catch (e) { return null; }
    return PLATFORMS.find(function (p) { return hostMatches(host, p.host); }) || null;
  }

  function capture(platformKey, cookies, storage) {
    var platform = PLATFORMS.find(function (p) { return p.key === platformKey; });
    if (!platform) throw new Error('不支持的平台：' + platformKey);
    return platform.capture(mergeCookies([cookies]), storage || {});
  }

  return {
    PLATFORMS: PLATFORMS,
    platformForUrl: platformForUrl,
    cookieHeader: cookieHeader,
    cookieValue: cookieValue,
    mergeCookies: mergeCookies,
    capture: capture
  };
});
