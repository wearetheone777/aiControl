"""平台注册中心：每个 AI 平台一个条目。

字段含义：
  verified  有可参考的开源实现（面板沿用这个标记）
  tier      融合计划（docs/PLAN-github-fusion.md §2.3）的分级：
              A  已实装真实适配器      B  有参考实现，待实装
              C  要走 CDP / GUI 通道   D  本轮未发现实现
              none 平台本身没有签到机制
  editions  客户端 × 版本：各版本是否有每日活动（国内版 / 国际版的接口和令牌互不通用）
  fields    添加账号时要填的凭据字段，前端据此渲染表单
  local_import  能否从本机已登录的客户端直接导入登录态
  alias_identity  授权成功后要不要把平台给的账号标识挂到别名后面（<别名> · <标识>）。
                  默认不开：别名是用户自己起的，别人的平台不擅自改；MiniMax 开是因为同一台机器
                  上常驻多个号（150 / 157），别名不带标识就分不清谁是谁
  validity  该平台积分的时效规则（平台不报过期日时用来估算）：
              daily 当日窗口 / rolling 每笔 N 天 / month_end 月底清零

"本版本是否带真实适配器"不写在这里，由 factory.REAL_ADAPTERS 派生，避免循环依赖。
"""
from __future__ import annotations

from typing import Optional

_CN = {"label": "国内版", "checkin": True}
_CN_ONLY = {"cn": _CN}
_CN_READONLY = {"cn": {"label": "国内版", "checkin": False}}
_BOTH_READONLY = {"cn": {"label": "国内版", "checkin": False},
                  "intl": {"label": "国际版", "checkin": False}}
_BOTH = {"cn": _CN, "intl": {"label": "国际版", "checkin": True}}
_INTL_NO_CHECKIN = {"cn": _CN, "intl": {"label": "国际版", "checkin": False}}

PLATFORMS: dict[str, dict] = {
    # ---- A：已实装真实适配器 ----
    "trae": {
        "name": "Trae CN", "verified": True, "tier": "A", "channel": "http", "editions": _INTL_NO_CHECKIN,
        "note": "国内版每日签到；一个设备号每天只能签一个账号", "local_import": True,
        "login": {"kind": "oauth", "needs": ["device_id"],
                  "hint": "官方授权页登录后自动跳回本机。设备号要用装过 Trae 客户端的机器上的那个：浏览器登录不会注册设备。"},
        "fields": [
            {"key": "token", "label": "accessToken", "secret": True, "required": True},
            {"key": "device_id", "label": "设备号（客户端在服务端注册过的那个）", "required": True},
            {"key": "refresh_token", "label": "refreshToken（可选）", "secret": True},
        ],
    },
    "workbuddy": {
        "name": "WorkBuddy", "verified": True, "tier": "A", "channel": "http", "editions": _BOTH,
        "note": "国内版、国际版都有每日签到和成长中心（国际版接口同路径，部分子项不适用）", "local_import": True,
        "validity": {"kind": "month_end", "note": "月底清零（活动另有截止时间时以活动为准）"},
        "login": {"kind": "device", "editions": True,
                  "qr": True, "qr_hint": "用微信扫码登录国内版：在面板里显示二维码，不打开浏览器；国际版没有配置微信扫码，请用浏览器登录",
                  "hint": "打开 WorkBuddy 登录页，登录后自动读取登录态；国内版、国际版要分别登录。"},
        "fields": [
            {"key": "accessToken", "label": "accessToken", "secret": True, "required": True},
            {"key": "refreshToken", "label": "refreshToken（可选，用于自动续期）", "secret": True},
            {"key": "uid", "label": "uid"},
            {"key": "enterpriseId", "label": "enterpriseId"},
            {"key": "domain", "label": "domain（workbuddy.ai 结尾即国际版）"},
        ],
    },
    "qoder": {
        "name": "Qoder", "verified": True, "tier": "A", "channel": "http", "editions": _BOTH,
        "note": "国内版、国际版都有每日 100 Credits；国际版每台设备每天限领一个账号；token 可直接填 PAT（pt- 开头，自动兑换 job token 用于签到 / 余额）", "local_import": True,
        "validity": {"kind": "daily", "note": "当日窗口：当天没用完的 Credits 会清零"},
        "login": {"kind": "device", "editions": True,
                  "hint": "打开 Qoder 设备授权页，选择账号授权后自动完成；国内版、国际版要分别登录。"},
        "fields": [
            {"key": "token", "label": "accessToken / PAT（pt- 开头）", "secret": True, "required": True},
            {"key": "edition", "label": "版本", "type": "select", "options": ["cn", "intl"], "required": True},
            {"key": "refresh_token", "label": "refreshToken（可选）", "secret": True},
            {"key": "machine_id", "label": "machine-id（可选，设备标识）"},
            {"key": "machine_token", "label": "machineToken（可选，设备风控标识）", "secret": True},
            {"key": "machine_code", "label": "machineCode（可选）"},
            {"key": "machine_type", "label": "machineType（可选）"},
        ],
    },
    "badazi": {
        "name": "百度搭子 DuMate", "verified": True, "tier": "A", "channel": "http", "editions": _CN_ONLY,
        "note": "每日登录积分 500；建议直接从本机桌面端导入登录态", "local_import": True,
        "login": {"kind": "cookie", "hint": "弹出一个独立的浏览器窗口，登录百度账号后自动读取登录态。",
                  "qr": True, "qr_hint": "用百度 App 扫码登录：在面板里显示二维码，不打开浏览器"},
        "fields": [
            {"key": "cookie", "label": "Cookie（console.bce.baidu.com）", "secret": True, "required": True, "wide": True},
            {"key": "csrf", "label": "csrftoken（取自 bce-user-info 这个 Cookie 的值）"},
        ],
    },
    "doubao": {
        "name": "豆包", "verified": True, "tier": "A", "channel": "http", "editions": _CN_ONLY,
        "note": "国内版每日签到，另可领取活动任务奖励；可从本机豆包工作客户端导入登录态", "local_import": True,
        "login": {"kind": "cookie", "hint": "弹出一个独立的浏览器窗口，登录豆包网页版后自动读取登录态。"},
        "fields": [
            {"key": "cookie", "label": "Cookie（www.doubao.com，至少要有 sessionid）", "secret": True, "required": True,
             "wide": True},
        ],
    },
    "youdao": {
        "name": "有道 LobsterAI", "verified": True, "tier": "A", "channel": "http", "editions": _CN_ONLY,
        "note": "每日签到；建议从桌面端导入登录态，到期前自动续期", "local_import": True,
        "fields": [
            {"key": "accessToken", "label": "accessToken", "secret": True, "required": True},
            {"key": "refreshToken", "label": "refreshToken（可选，用于自动续期）", "secret": True},
            {"key": "clientVersion", "label": "客户端版本号（可选，活动查不到时指定）"},
        ],
    },
    "zhipu": {
        "name": "智谱清言", "verified": True, "tier": "A", "channel": "http", "editions": _CN_ONLY,
        "note": "每日登录积分；token 约 24 小时过期，本版本不自动续期，过期后要更新凭据", "local_import": False,
        "fields": [
            {"key": "token", "label": "token（Cookie 里的 chatglm_token）", "secret": True, "required": True},
            {"key": "device_id", "label": "设备 ID（可选，默认从 token 里取）"},
        ],
    },
    "modelscope": {
        "name": "ModelScope 魔搭", "verified": True, "tier": "A", "channel": "http",
        "editions": _CN_READONLY,
        "note": "只读：魔粒余额与发放 / 消耗流水；魔粒随登录每日自动发放，没有可领的签到接口", "local_import": False,
        "fields": [
            {"key": "cookie", "label": "Cookie（modelscope.cn 的 havana 登录会话）", "secret": True,
             "required": True, "wide": True},
        ],
    },
    "catpaw": {
        "name": "妙手 CatPaw", "verified": True, "tier": "A", "channel": "http",
        "editions": _CN_READONLY,
        "note": "只读：可用 Credits 与套餐（体验版 / 专业版、下次刷新时间）；没有签到接口，"
                "凭据由妙手客户端登录轮转，失效请在客户端重新登录后更新 token",
        "local_import": False,
        "fields": [
            {"key": "token", "label": "X-Auth-Token（妙手桌面客户端的访问令牌）", "secret": True,
             "required": True, "wide": True},
        ],
    },
    "qwenwork": {
        "name": "千问办公 QwenWork", "verified": True, "tier": "A", "channel": "http",
        "editions": _BOTH_READONLY,
        "note": "只读：account-context 的积分余额与套餐（国内 gateway.qwenwork.cn / 国际 gateway.qwenwork.ai）；"
                "没有每日签到接口，token 由官方客户端续期，过期请重新登录后更新；"
                "可从本机千问办公客户端导入登录态（QwenWorkCN / QwenWork 的 auth-v2.dat）；"
                "也能从浏览器导入网页登录态（凭据 cookie + edition，适配器用 Cookie 调网页端 "
                "/user/v2/account-context 与任务中心）：面板「从浏览器登录态导入」直接只读本机 Chrome / Edge "
                "里已登录的 qwenwork.cn，不需要装扩展（浏览器正在运行时要先关掉；Chrome 127+ 的 App-Bound "
                "加密会自动用浏览器无头自解）；Chrome 扩展仍是兜底渠道；"
                "国内版支持任务中心每日积分任务（任务可视化里选「千问办公任务中心」模板，用最便宜的模型档位）",
        "local_import": True,
        "browser_import": True,
        "fields": [
            {"key": "token", "label": "token（千问办公 account-context 的 Bearer 令牌）", "secret": True,
             "required": False, "wide": True},
            {"key": "cookie", "label": "cookie（浏览器登录 qwenwork.cn 的 Cookie，可用「从浏览器登录态导入」或扩展一键导入）", "secret": True,
             "required": False, "wide": True},
            {"key": "edition", "label": "版本", "type": "select", "options": ["cn", "intl"], "required": True},
        ],
    },
    "mirasim": {
        "name": "mirasim", "verified": True, "tier": "A", "channel": "http",
        "editions": _CN_READONLY,
        "note": "只读：个人额度（按笔到期，单位「额度」= 接口「分」÷100）；没有签到接口。"
                "额度接口 relay.mirasim.ai 对大陆直连可能 429，请给账号绑出站代理；"
                "token 过期请在客户端重新登录后更新",
        "local_import": False,
        "fields": [
            {"key": "token", "label": "token（mirasim 登录凭据）", "secret": True, "required": True, "wide": True},
        ],
    },
    "loomy": {
        "name": "讯飞 Loomy", "verified": True, "tier": "A", "channel": "http", "editions": _CN_ONLY,
        "note": "Loomy 2.0：积分汇总（永久积分 + 每日赠送积分）与每日签到（+每日积分）；"
                "签到要安全验证时请到 Loomy 客户端里手动领取；"
                "可从 magpie 插件的登录态导入（plugin-auth.json 的 loomy 条目）",
        "local_import": True,
        "fields": [
            {"key": "token", "label": "token（Loomy 客户端会话 token）", "secret": True, "required": True,
             "wide": True},
        ],
    },
    "zcode": {
        "name": "ZCode 智谱 CLI", "verified": True, "tier": "A", "channel": "http",
        "editions": _CN_READONLY,
        "note": "只读：BigModel Coding Plan 窗口额度（提示次数 / 使用时长）或 z.ai 余额（Token 包，按到期）；"
                "没有每日签到；活动领取需要人机验证，未接入；凭据为 ZCode 的 coding-plan API key 或 zcodejwttoken",
        "local_import": False,
        "fields": [
            {"key": "token", "label": "token（ZCode 凭据：coding-plan API key 或 zcodejwttoken）", "secret": True,
             "required": True, "wide": True},
            {"key": "device_mid", "label": "X-Device-Mid（可选，客户端设备号）"},
        ],
    },
    # ---- F07：会话即额度站点（只读余额，凭据 = 网页登录 Cookie；没有签到接口）----
    "mimo": {
        "name": "小米 MiMo", "verified": True, "tier": "A", "channel": "http", "editions": _CN_READONLY,
        "note": "只读：小米 MiMo 控制台余额（充值余额 / 赠送余额）；没有每日签到接口，"
                "失效请重新登录 platform.xiaomimimo.com 后更新 Cookie",
        "local_import": False,
        "fields": [
            {"key": "cookie", "label": "Cookie（platform.xiaomimimo.com 的登录会话）", "secret": True,
             "required": True, "wide": True},
        ],
    },
    "longcat": {
        "name": "LongCat", "verified": True, "tier": "A", "channel": "http", "editions": _CN_READONLY,
        "note": "只读：Token 资源包余量与逐包明细（带到期日的进过期提醒）；没有签到接口，"
                "失效请重新登录 longcat.chat 后更新 Cookie",
        "local_import": False,
        "fields": [
            {"key": "cookie", "label": "Cookie（longcat.chat 的登录会话）", "secret": True,
             "required": True, "wide": True},
        ],
    },
    "meoo": {
        "name": "Meoo 秒悟", "verified": True, "tier": "A", "channel": "http", "editions": _CN_READONLY,
        "note": "只读：积分余额与逐笔发放（每日首登 / 邀请 / 订阅，带到期日的进过期提醒）；"
                "每日首登积分由网页登录触发，本适配器不代领；失效请重新登录 meoo.com 后更新 Cookie",
        "local_import": False,
        "fields": [
            {"key": "cookie", "label": "Cookie（meoo.com 的登录会话）", "secret": True,
             "required": True, "wide": True},
        ],
    },
    "tokenharbor": {
        "name": "Token Harbor", "verified": True, "tier": "A", "channel": "http", "editions": _BOTH_READONLY,
        "note": "只读：从 dashboard 页面读免费额度已用百分比（余额按剩余百分比记）与重置倒计时；"
                "没有签到接口，失效请在浏览器重新登录 tokenharbor.ai 后更新 Cookie",
        "local_import": False,
        "fields": [
            {"key": "cookie", "label": "Cookie（tokenharbor.ai 的登录会话）", "secret": True,
             "required": True, "wide": True},
        ],
    },
    "river": {
        "name": "River AI", "verified": True, "tier": "A", "channel": "http", "editions": _BOTH_READONLY,
        "note": "只读：Billing 账户余额（美元）；没有签到接口，WorkOS 会话失效请重新登录 console.river.ai 后更新 Cookie",
        "local_import": False,
        "fields": [
            {"key": "cookie", "label": "Cookie（console.river.ai 的登录会话）", "secret": True,
             "required": True, "wide": True},
        ],
    },

    "xiaohuanxiong": {
        "name": "办公小浣熊", "verified": True, "tier": "A", "channel": "http", "editions": _CN_ONLY,
        "note": "积分余额与四桶构成（每日 / 每月 / 奖励 / 加油包）+ 每日积分：先读 setting_info 判今日是否到账，"
                "未到账才 POST desktop/v1/login/points/grant（客户端登录发放那条路，幂等；没到账再经官方桌面客户端点「领取积分」）；"
                "登录主路是本机浏览器 OAuth 回环（/code/authorize → 127.0.0.1 回调 → 换 token），"
                "Cookie（raccoon_token）降为兜底：客户端 / 浏览器里那份会话仍可手动更新或从桌面端导入；"
                "网页端每日签到（points/v2/daily-claim）要阿里云滑块验证码，不代领、不绕过，遇到如实标「需人工（滑块）」并给领取链接；"
                "另有社区 21 天打卡挑战（community 2026-winter）「社区打卡」动作：同意规则 / 读日历 / 补签 / 领累计奖励 / 转盘，"
                "每日打卡本身由桌面端用当日案例完成首轮生成触发（适配器给出唤起链接，不伪造进度）；"
                "失效请重新登录 office.xiaohuanxiong.com 后更新 Cookie（含 raccoon_token）；"
                "可从本机商汤小浣熊桌面客户端导入登录态（~/.office-raccoon/agent/config/auth.json）",
        "local_import": True,
        "login": {"kind": "oauth",
                  "hint": "打开商汤小浣熊授权页，登录并确认授权后页面自动跳回本机完成登录"
                          "（浏览器没自动跳回时，把 office-raccoon://auth/callback?code=… 链接粘回面板）。"},
        "fields": [
            {"key": "cookie", "label": "Cookie（兜底：office.xiaohuanxiong.com 的登录会话，含 raccoon_token）", "secret": True,
             "required": True, "wide": True},
        ],
    },
    "officeace": {
        "name": "OfficeAce", "verified": True, "tier": "A", "channel": "http", "editions": _CN_ONLY,
        "note": "华为云 OfficeAce 每日签到（+50「每日签到有礼」）与订阅积分（总额 / 已用 / 剩余 + 赠送积分包与到期日）；"
                "凭据是华为云 OAuth 临时凭据（与 CodeArts 同一个 IAM 账号，refresh_token 一次性轮换，自动续期）。"
                "推荐用「浏览器登录」走华为云授权（授权码 + PKCE + DPoP，本机回环收回调，一次拿齐 AK / SK / "
                "security_token / refresh_token）；下表手填 AK / SK 兼容旧账号。"
                "旧的本地只读凭据（oc_sid）只留给既有账号，新建账号不再提供，也没有签到",
        "login": {"kind": "oauth",
                  "hint": "「浏览器登录」= 华为云授权页授权码登录（PKCE + DPoP，本机 127.0.0.1 回环收回调）：一次拿到整套凭据并自动续期，"
                          "推荐新建账号用它；下面手填 AK / SK 仍可用，适合已经有临时凭据的旧账号（security_token 过期要自己换）"},
        "local_import": True,
        "fields": [
            {"key": "ak", "label": "Access Key（AK，华为云 OAuth 临时凭据）", "secret": True},
            {"key": "sk", "label": "Secret Key（SK）", "secret": True},
            {"key": "security_token", "label": "security_token", "secret": True},
            {"key": "refresh_token", "label": "refresh_token（用于自动续期）", "secret": True},
        ],
    },
    "lingxi": {
        "name": "WPS 灵犀", "verified": True, "tier": "A", "channel": "http", "editions": _CN_ONLY,
        "note": "每日签到（+100 灵点，七天一轮第七天 200）与灵点余额 / 资源包（带到期日的进过期提醒）；"
                "凭据为 WPS 会话 Cookie（wps_sid / kso_sid / rtk 等），失效请重新登录 lingxi.kdocs.cn 后更新",
        "local_import": False,
        "fields": [
            {"key": "cookie", "label": "Cookie（lingxi.kdocs.cn 的 WPS 会话）", "secret": True,
             "required": True, "wide": True},
        ],
    },
    # ---- B：有参考实现，待实装 ----
    "minimax": {
        "name": "MiniMax", "verified": True, "tier": "A", "channel": "http", "editions": _BOTH,
        "note": "MiniMax Code 每日签到 + 积分余额（会员摘要给总额 / 购买与签到赠送拆分，credit/details 给逐包剩余与到期日）；"
                "登录态走 aiControl 自己的设备授权（client mcode-public + PKCE），不读也不改 MiniMax Code 客户端的登录态",
        # 别名挂上平台给的账号标识（150minimax / 157minimaxcode…）：同一个平台常有多个号在库里，
        # 别名不带标识就分不清谁是谁。标识只来自平台返回，取不到就不挂（不编造）。
        "alias_identity": True,
        # 旧「从本机客户端导入」通道保留为兜底，默认关：它和客户端共用同一枚一次性 refreshToken
        "local_import": False,
        "local_import_opt_in": True,
        "local_import_warning": "会与 MiniMax Code 客户端共用同一枚一次性 refreshToken：两边各自续期会互相作废、"
                                "把对方踢下线（2026-12-22 已真实发生）",
        "validity": {"kind": "rolling", "days": 30, "note": "每笔积分 30 天内有效"},
        "login": {"kind": "device", "editions": True,
                  "hint": "「设备授权」：浏览器打开 MiniMax 授权页，确认面板给出的设备码即完成授权；拿到的是 aiControl 自己的令牌，之后由本程序单飞续期，不碰客户端登录态。根因（2026-12-27 21:59）：MiniMax 客户端切到了 157 号，从客户端导入的凭据不再代表 150 号——去客户端重新登录修不好这个账号，要在这里重做一次设备授权。"},
        "fields": [
            {"key": "accessToken", "label": "accessToken", "secret": True, "required": True},
            {"key": "refreshToken", "label": "refreshToken（可选，用于自动续期）", "secret": True},
            {"key": "edition", "label": "版本（cn 国内版 / intl 国际版，默认 cn）"},
        ],
    },
    # ---- C：要走 CDP / GUI 通道，或只读 ----
    "codearts": {
        "name": "CodeArts", "verified": True, "tier": "A", "channel": "http", "editions": _CN_ONLY,
        "note": "华为云码道（国内站）每日签到与积分统计：AK/SK 签名 HTTP 接口；也可走客户端通道。"
                "推荐用「浏览器登录」走华为云授权（授权码 + PKCE + DPoP，本机回环收回调，一次拿齐 AK / SK / "
                "security_token / refresh_token，之后自动续期）；下表手填 AK / SK 兼容旧账号",
        "login": {"kind": "oauth",
                  "hint": "「浏览器登录」= 华为云授权页授权码登录（PKCE + DPoP，本机 127.0.0.1 回环收回调）：一次拿到整套凭据并自动续期，"
                          "推荐新建账号用它；下面手填 AK / SK 仍可用，适合已经有临时凭据的旧账号（security_token 过期要自己换）"},
        "fields": [
            {"key": "ak", "label": "Access Key（AK）", "secret": True, "required": True},
            {"key": "sk", "label": "Secret Key（SK）", "secret": True, "required": True},
            {"key": "security_token", "label": "security_token（OAuth 临时凭据可选）", "secret": True},
            {"key": "uid", "label": "账号标识 uid（可选，客户端指纹用）"},
        ],
    },
    "ima":      {"name": "ima",            "verified": True, "tier": "C", "channel": "gui",   "note": "GUI / 巡检"},
    "teleagent": {"name": "TeleAgent",     "verified": True, "tier": "C", "channel": "http",  "note": "HTTP 接口签到，待验证"},
    "astudio":  {"name": "AS Studio",      "verified": True, "tier": "C", "channel": "gui",   "note": "登录即发放，只读余额"},
    "autoclaw": {"name": "AutoClaw",       "verified": True, "tier": "C", "channel": "http",  "note": "只读余额"},
    # ---- D：本轮未发现实现 ----
    "coze":          {"name": "扣子 Coze",   "verified": False, "tier": "D", "channel": "tbd", "note": "未发现签到实现"},
    "wenxin":        {"name": "文心一言",     "verified": False, "tier": "none", "channel": "tbd", "note": "平台无签到机制"},
    "kimi":          {"name": "Kimi",         "verified": False, "tier": "none", "channel": "tbd", "note": "平台无签到机制，仅有额度查询"},
    "qianwen":       {"name": "通义千问",     "verified": False, "tier": "none", "channel": "tbd", "note": "平台无签到机制"},
    "yuanbao":       {"name": "腾讯元宝",     "verified": False, "tier": "none", "channel": "tbd", "note": "签到只在手机 App，网页未确认"},
    "xinghuo":       {"name": "讯飞星火",     "verified": False, "tier": "D", "channel": "tbd", "note": "待验证"},
    "secret":        {"name": "秘塔 AI",      "verified": False, "tier": "D", "channel": "tbd", "note": "待验证"},
    "tiangong":      {"name": "天工",         "verified": False, "tier": "D", "channel": "tbd", "note": "待验证"},
    "baichuan":      {"name": "百川",         "verified": False, "tier": "D", "channel": "tbd", "note": "待验证"},
    "360zhinao":     {"name": "360 智脑",     "verified": False, "tier": "D", "channel": "tbd", "note": "待验证"},
    "zhihu":         {"name": "知乎直答",     "verified": False, "tier": "D", "channel": "tbd", "note": "待验证"},
    "quark":         {"name": "夸克",         "verified": False, "tier": "D", "channel": "tbd", "note": "待验证"},
    "hailuo":        {"name": "海螺 AI",      "verified": False, "tier": "D", "channel": "tbd", "note": "待验证"},
    "keling":        {"name": "可灵",         "verified": False, "tier": "D", "channel": "tbd", "note": "待验证"},
    "jimeng":        {"name": "即梦",         "verified": False, "tier": "D", "channel": "tbd", "note": "待验证"},
    "midjourney":    {"name": "Midjourney",   "verified": False, "tier": "D", "channel": "tbd", "note": "仅订阅，无签到"},
    "chatgpt":       {"name": "ChatGPT",      "verified": False, "tier": "D", "channel": "tbd", "note": "仅用量查询"},
    "claude":        {"name": "Claude",       "verified": False, "tier": "D", "channel": "tbd", "note": "仅用量查询"},
    "gemini":        {"name": "Gemini",       "verified": False, "tier": "D", "channel": "tbd", "note": "仅用量查询"},
}

TIER_LABELS = {"A": "已实装", "B": "待实装", "C": "需浏览器 / GUI", "D": "待验证", "none": "无签到机制",
               "X": "自定义平台"}

# 用户在面板里配的自定义平台（模板驱动）。由 custom_service 在启动 / 增删后刷新进来，
# 这样所有查平台元数据的地方（账号校验、总览目录、平台名）都能一并看到它们。
_CUSTOM: dict[str, dict] = {}


def set_custom(entries: dict) -> None:
    _CUSTOM.clear()
    _CUSTOM.update(entries or {})


def custom_keys() -> set:
    return set(_CUSTOM)


def all_platforms() -> dict:
    return {**PLATFORMS, **_CUSTOM}


def get_platform(key: str) -> Optional[dict]:
    return all_platforms().get(key)


def platform_name(key: str) -> str:
    p = get_platform(key)
    return p["name"] if p else key


def local_import_allowed(key: str) -> bool:
    """这个平台此刻能不能从本机已登录的客户端导入登录态。

    默认只看 local_import；标了 local_import_opt_in 的平台（MiniMax）是兜底通道，必须显式设置
    AICTRL_<平台>_LOCAL_IMPORT=1 才放行——它的 refreshToken 与客户端共用会互相踢下线。
    """
    meta = get_platform(key) or {}
    if meta.get("local_import"):
        return True
    if not meta.get("local_import_opt_in"):
        return False
    from .. import config          # 延迟导入：registry 在导入期被很多模块引用
    return bool(config.local_import_opt_in(key))


def has_checkin(key: str, edition: str = "cn") -> bool:
    """该平台指定版本是否有每日签到活动；没登记版本的平台按国内版处理。"""
    editions = (get_platform(key) or {}).get("editions") or _CN_ONLY
    return bool((editions.get(edition) or editions.get("cn") or {}).get("checkin"))
