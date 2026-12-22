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
    },
    // F07「会话即额度」站点：只读余额，凭据就是网页登录 Cookie（整串）
    {
      key: 'mimo',
      name: '小米 MiMo',
      defaultAlias: '小米 MiMo（网页导入）',
      host: 'xiaomimimo.com',
      cookieUrls: ['https://platform.xiaomimimo.com/'],
      storageKeys: [],
      capture: function (cookies) {
        var header = cookieHeader(cookies);
        if (!header) throw new Error('当前站点还没有可用的 Cookie，请先登录小米 MiMo 控制台');
        return { credential: { cookie: header }, defaultAlias: '小米 MiMo（网页导入）' };
      }
    },
    {
      key: 'longcat',
      name: 'LongCat',
      defaultAlias: 'LongCat（网页导入）',
      host: 'longcat.chat',
      cookieUrls: ['https://longcat.chat/'],
      storageKeys: [],
      capture: function (cookies) {
        var header = cookieHeader(cookies);
        if (!header) throw new Error('当前站点还没有可用的 Cookie，请先登录 LongCat');
        return { credential: { cookie: header }, defaultAlias: 'LongCat（网页导入）' };
      }
    },
    {
      key: 'meoo',
      name: 'Meoo 秒悟',
      defaultAlias: 'Meoo 秒悟（网页导入）',
      host: 'meoo.com',
      cookieUrls: ['https://meoo.com/'],
      storageKeys: [],
      capture: function (cookies) {
        var header = cookieHeader(cookies);
        if (!header) throw new Error('当前站点还没有可用的 Cookie，请先登录 meoo.com');
        return { credential: { cookie: header }, defaultAlias: 'Meoo 秒悟（网页导入）' };
      }
    },
    {
      key: 'tokenharbor',
      name: 'Token Harbor',
      defaultAlias: 'Token Harbor（网页导入）',
      host: 'tokenharbor.ai',
      cookieUrls: ['https://tokenharbor.ai/'],
      storageKeys: [],
      capture: function (cookies) {
        var header = cookieHeader(cookies);
        if (!header) throw new Error('当前站点还没有可用的 Cookie，请先登录 Token Harbor');
        return { credential: { cookie: header }, defaultAlias: 'Token Harbor（网页导入）' };
      }
    },
    {
      key: 'river',
      name: 'River AI',
      defaultAlias: 'River AI（网页导入）',
      host: 'river.ai',
      cookieUrls: ['https://console.river.ai/', 'https://auth.console.river.ai/', 'https://login.console.river.ai/'],
      storageKeys: [],
      capture: function (cookies) {
        var header = cookieHeader(cookies);
        if (!header) throw new Error('当前站点还没有可用的 Cookie，请先登录 console.river.ai');
        return { credential: { cookie: header }, defaultAlias: 'River AI（网页导入）' };
      }
    },
    {
      key: 'xiaohuanxiong',
      name: '办公小浣熊',
      defaultAlias: '办公小浣熊（网页导入）',
      host: 'xiaohuanxiong.com',
      cookieUrls: ['https://office.xiaohuanxiong.com/', 'https://xiaohuanxiong.com/'],
      storageKeys: [],
      capture: function (cookies) {
        var header = cookieHeader(cookies);
        if (!header) throw new Error('当前站点还没有可用的 Cookie，请先登录办公小浣熊');
        return { credential: { cookie: header }, defaultAlias: '办公小浣熊（网页导入）' };
      }
    },
    {
      key: 'lingxi',
      name: 'WPS 灵犀',
      defaultAlias: 'WPS 灵犀（网页导入）',
      host: 'lingxi.kdocs.cn',
      cookieUrls: ['https://lingxi.kdocs.cn/', 'https://www.kdocs.cn/'],
      storageKeys: [],
      capture: function (cookies) {
        var header = cookieHeader(cookies);
        if (!header) throw new Error('当前站点还没有可用的 Cookie，请先登录 WPS 灵犀');
        return { credential: { cookie: header }, defaultAlias: 'WPS 灵犀（网页导入）' };
      }
    },
    {
      // 千问办公网页端：登录态是 HttpOnly Cookie，适配器 cookie 模式用它调 qwenwork.cn 的账号上下文 / 任务中心
      key: 'qwenwork',
      name: '千问办公 QwenWork',
      defaultAlias: '千问办公（网页导入）',
      host: 'qwenwork.cn',
      cookieUrls: ['https://qwenwork.cn/', 'https://qwenwork.cn/app/'],
      storageKeys: [],
      capture: function (cookies) {
        var header = cookieHeader(cookies);
        if (!header) throw new Error('当前站点还没有千问办公登录态，请先登录 qwenwork.cn');
        return { credential: { cookie: header, edition: 'cn' }, defaultAlias: '千问办公（网页导入）' };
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
