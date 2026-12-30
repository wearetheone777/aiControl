<p align="center">
  <img src="desktop-tauri/app-icon/app-icon.png" width="128" alt="aiControl"/>
  <h1 align="center">aiControl · AI 签到管理平台</h1>
  <p align="center">
    可视化面板 + 多账号自动签到引擎<br/>
    Windows / macOS / Linux（Tauri 2）· Android（APK）· 浏览器
  </p>
</p>

<p align="center">
  <a href="https://github.com/wearetheone777/aiControl/actions/workflows/build.yml"><img src="https://github.com/wearetheone777/aiControl/actions/workflows/build.yml/badge.svg" alt="build"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT"/></a>
  <img src="https://img.shields.io/badge/python-3.10+-blue" alt="python"/>
  <img src="https://img.shields.io/badge/platform-windows%20%7C%20macos%20%7C%20linux%20%7C%20android-lightgrey" alt="platform"/>
</p>

> `wearetheone777` 替换为你的 GitHub 用户名后徽章即生效；预编译安装包在 [Releases](../../releases) 页（推送 `v*` tag 由 Actions 自动产出四平台产物）。

---

一个本机常驻的 AI 平台签到管理台：每日自动签到、积分流水与余额校准、余额趋势与待办清单、cron 任务编排与阶梯补跑、WorkBuddy 成长中心、积分抽奖、异常告警与每日日报（邮件 / 飞书 / 企业微信 / 钉钉 / Telegram / PushPlus / Server酱 / Bark / Webhook），并为国内主流 AI 平台预留可插拔适配器。自建签到站、New API 中转站这类只有 HTTP 接口的平台，在面板里填一份请求模板就能接入；账号、设置和自定义平台可以导出口令加密的备份，换机器时还原。HTTP 之外还有三条通道：接管桌面客户端（CDP）、让运行中的 WorkBuddy 客户端代发请求、界面点击；面板会按当前设备支持什么自动隐藏入口。账号池还能以 OpenAI / Anthropic / Codex 兼容协议开成本地 API 网关，给 Claude Code、Cline 这类工具直接用。

**一套 Python 后端跑遍四端**——不是重写四遍，是同一份代码分别装进 Tauri 壳、Chaquopy APK 和浏览器：

| 端 | 形态 | 说明 |
|---|---|---|
| Windows / macOS / Linux | Tauri 2 桌面应用（约 15 MB） | Rust 壳拉起 Python 后端子进程，窗口加载本地面板，单实例、关窗回收 |
| Android | APK（约 44 MB，arm64-v8a / x86_64） | [Chaquopy](https://chaquo.com/chaquopy/) 内置 CPython 3.12 与全部依赖，前台服务常驻 + WorkManager 补跑 + 开机自启 |
| 任意平台 | 浏览器模式 | `./start.sh` / `start.bat`，零壳，自动建环境开面板 |

## 界面

<table>
  <tr>
    <td><img src="docs/screenshots/dashboard.png" alt="总览"/></td>
    <td><img src="docs/screenshots/accounts.png" alt="账号详情"/></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/credits.png" alt="积分中心"/></td>
    <td><img src="docs/screenshots/tasks.png" alt="任务可视化"/></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/lottery.png" alt="抽奖面板"/></td>
    <td><img src="docs/screenshots/gateway.png" alt="API 网关"/></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/settings.png" alt="通知与平台"/></td>
    <td></td>
  </tr>
</table>

手机宽度（≤600px）自动切换底部标签栏布局，APK 内即此形态：

<img src="docs/screenshots/mobile.png" alt="移动端" width="400"/>

新协作者上手（目录地图、开发约定、最小上手路径）见 [docs/ONBOARDING.md](docs/ONBOARDING.md)，文档配图与来源见 [docs/illustrations/](docs/illustrations/README.md)。

## 核心能力

- **签到引擎**：`probe → checkin → balance` 分层，账号+日期唯一键幂等（重复跑不重复加分），登录失效自动标记账号
- **积分账本**：每笔流水记录增减与平台真实余额；余额对不上（在别处消费过）自动补一条 `adjust` 校准流水
- **过期预警**：≤3 天紧急 / ≤7 天预警（阈值面板可调），同一笔积分只提醒一次
- **导出与备份**：积分流水 / 签到记录 / 账号清单 / 任务运行日志可导出 CSV（UTF-8 BOM，可按账号、任务与最近 N 天筛选，不含凭据）；支持口令加密的跨机器备份，以及每天定时落到 `data/backups/` 的本机自动备份（保留最近若干份，面板可一键还原）。自动备份的开关只有一处：设置里的「每天备份时间」（默认 03:30，留空 = 关闭），与账号角色无关（多用户下限制的是「谁可以操作宿主级备份接口」）。保留策略是「最多保留份数 / 最多保留天数 / 总体积上限」三条独立上限同时生效、先到者删（最新一份永远留着），所以实际留下的是三者里最严的那个——只按份数保留就把天数设成 0（不限）；桌面端 03:30 通常没在运行，开机后 60 秒会检查一次「今天那份是不是错过了」，错过就补一份（一天最多一份，重复启动不重复备份）；可选开启「云端同步（WebDAV）」，每天备份后再传一份口令加密的备份到自己的 WebDAV 目录，换设备填同样的地址和同步口令即可列出并还原
- **积分中心**：每天记一次平台真实余额（快照），总览和账号详情给余额趋势图（7 / 14 / 30 天）；平台不报过期日时按该平台公开的积分时效规则估算过期批次（Qoder 当日窗口、MiniMax 30 天、WorkBuddy 月底清零），估算的条目一律标"估算"，平台一旦上报真实过期日就以平台的为准。积分中心是「平台通道 + 左侧账号列表 + 右侧账号详情」的多账号工作台（参考 TraeWorkAssistant / CreditDaddy / NextAgentX）：按平台通道标签筛选账号、可按账号名称搜索、账号列表突出显示账号名、**平台用户名（@username）**、平台/#ID/通道/今日状态，选中后在详情里可改账号名、切换签到通道（自动 / HTTP / 客户端代发 / 接管 / 浏览器）并查看真实积分；演示账号（mock 凭据）不进入积分中心，真实库里可一键清理。百度搭子直接读 `quota_overview` 的 `totalPoints - usedPoints` 作为真实可用积分，并把全部积分包（类型、剩余、过期日，过期日同步进过期清单）与近 N 天消耗 / 发放逐笔流水（`records/usage`、`records/charge`）展示在选中账号的积分详情与账号「签到明细」里；其余平台走统一的真实余额入口（Trae / WorkBuddy / 豆包 / CodeArts 等有余额接口的直接读实时余额，读不到或平台没有余额接口时如实说明并展示本地记录）；本地记账流水带账号列，可切换只看当前账号或全部账号。积分页顶部是分平台概览（每个平台的账号数、已知余额合计、近 30 天积分进出、将过期积分，点卡片只看该平台的账号）、近 30 天每日积分进出柱状图和未来 60 天到期日历（红 ≤ 7 天、橙 ≤ 30 天、浅色 31–60 天）
- **外观偏好**：设置页「外观」卡片可选主题色（默认蓝 / 翡翠绿 / 琥珀橙 / 玫红 / 紫罗兰，浅色与深色主题各有适配）、界面密度（舒适 / 紧凑：压缩内容间距、卡片内边距、表格行高）与字体大小（小 94% / 标准 / 大 108%，整页等比缩放）；点一下立即生效，存在当前浏览器 localStorage，首屏渲染前由内联脚本应用（不闪默认值），不影响其他设备。同一张卡片里还能开关总览页的六块内容（指标卡 / 签到趋势 / 余额趋势 / 待办 / 即将过期 / 任务条），偏好同样本地存储，全部隐藏时给出恢复提示；同一处的排序列表用箭头调整这六块的先后，总览页按这个顺序排
- **界面语言**：简体中文 / English。默认跟随浏览器语言，设置页「外观 → 语言」里可以固定（只存在当前浏览器，切换后整页刷新）。所有页面都已英文化（登录、导航与顶栏、总览、账号、积分中心、任务、抽奖面板、API 网关、运行日志、客户端账号、通知与平台、用户与审计）；后端给的动态长句（探测消息、审计详情、平台说明）与平台 / 客户端品牌名保留原文
- **待办**：总览一张待办卡，收登录失效、账号受限、有启用账号却没启用签到 / 补跑任务（自动签到不会执行）、今天没跑成、在等补跑、积分将过期、登录凭证将过期（含只有续期令牌快到期的情况）、没配通知渠道；日报里的"需要处理"用同一份口径
- **全局搜索（Ctrl+K / ⌘K）**：面板顶部「搜索」按钮或快捷键呼出，一个关键词同时搜账号（别名 / 平台用户名 @username / 平台 / 分组 / 标签）、任务（名称 / cron / 动作）、通知记录（标题 / 正文 / 事件）、网关请求日志（池 / 模型 / 错误码 / 错误信息）与任务执行日志；结果分组展示（每组最多 5 条），↑ ↓ 选择、Enter 打开——账号直接开签到明细、任务执行日志直接开执行日志、网关请求带着池和模型筛选跳到网关页；Esc 关闭。`GET /api/search?q=&limit=`，多用户下按 owner 隔离，不含凭据内容
- **通知与告警**：14 个渠道（QQ 邮箱、飞书、企业微信群机器人、企业微信应用、钉钉、PushPlus、Server酱、Bark、Telegram、Discord、Slack、ntfy、QQ 官方机器人、自定义 Webhook），可以同时配多个；QQ 官方机器人支持群、单聊和频道目标，App 访问令牌按有效期缓存，发送返回失效时自动重取一次；自定义 Webhook 填签名密钥后按发送的原始 JSON 字节计算 HMAC-SHA256，带 `X-AIControl-Timestamp` 与 `X-AIControl-Signature: sha256=…`，还可设同地址最小发送间隔，触发时不丢通知、按剩余秒数排精确重发；登录失效、账号受限、签到没成功、登录凭证将过期、积分过期按事件开关，同一账号同一事件当天只发一次；每天一份日报（时间可调、可关，到点没开机就在下次启动时补发）。各渠道的请求格式按公开实现写成，只用本地回放和本机接收端验证过；另有只读的**入站回调** `POST /api/inbound/event`：设备级 `inbound_secret` 的 HMAC-SHA256 签名（`时间戳 + "." + 原始字节`）+ ±300 秒时间窗 + 同签名去重 + 每来源 IP 限流，不走面板令牌，只开放 `ping` 与 `quota_card` 两个只读动作，没有任何写操作（多用户下只有管理员能设密钥）
- **桌面通知与托盘**：桌面应用有托盘图标（菜单：今日已签 x / y、各平台状态 ▸、打开面板 / 立即签到 / 退出，左键单击显示窗口；Windows 与 macOS，Linux 暂未开启）；菜单顶部那一行是今天的签到进度，悬停在图标上也能看到同一句，「各平台状态」里每个平台一行已签 / 启用（每 30 秒刷新，数字和总览页同一个口径）；关窗只是收进托盘，后台的定时签到照常跑，要从托盘「退出」才真正结束。桌面应用里，签到没成功、登录失效、积分将过期这些事件除了走配置的通知渠道，还会弹一条系统通知（和安卓一致；日报不弹，沿用「通知与平台」里的事件开关）。通知由后端交给 Tauri 壳弹出，窗口收着也会弹。在一台 Windows 开发机上用临时数据目录实际跑过：关窗收进托盘（第一次弹一条提示通知）、左键托盘图标显示窗口、菜单的「立即签到」让面板签了一次、菜单顶部的今日进度和各平台状态（空库 / 只有停用账号 / 有签成也有失败三种数据，壳开着时改数据菜单跟着变）、托盘「退出」后壳和后端一起结束；macOS / Linux 还没跑过
- **任务编排**：cron 表达式、启停、逐项执行日志；任务页点「立即运行」有实时进度——逐个账号 × 动作出一条结果显示一条（和批量签到共用进度弹窗），可以中途停止，手上的那项跑完后面的不再执行；一个任务可组合签到、巡检补签、领任务奖励、成长中心、抽奖、刷新余额、过期检查。被限流或网络不通的项目按 5 / 15 / 30 / 60 分钟的阶梯自动补跑到当天截止（两项都可调），重启后补跑不丢；平台给了开窗时间的（如 Qoder 每日 10:05 才可领）按开窗时刻补，到点之前不重试；设备休眠/关机错过的任务，启动时自动补跑（当天 20 小时内），安卓端另有 WorkManager 定时唤醒。任务页「从模板新建」内置早间签到 / 晚间补签 / 刷新余额 / 过期检查 / WorkBuddy 成长中心 / 保活巡游（每 6 小时只读回读一次余额）六个模板，选一个就能建（可以顺手换账号范围，默认用模板自带的范围），建好后照常编辑
- **成长中心（WorkBuddy）**：任务领奖、小程序任务、活动任务、礼包与补偿、Buddy 旅行、Buddy 盲盒、补登卡、连登兑换、开盲盒逐项开关；不可逆的四项（补登卡、连登兑换、开盲盒、Buddy 盲盒）默认只查不做，任务里只能比全局设置更保守；每账号每日写请求上限。接口按公开实现写成，还没用真实账号联调
- **任务可视化与执行确认（dry-run）**：任务可视化页把 WorkBuddy 成长任务、千问办公任务、小浣熊每日任务统一成三平台总览与各自页签（另含自动化编排）。会真实写入的按钮（一键领取 / 接单、旅行巡检、处理此账号、千问立即执行 / 全部执行、小浣熊立即执行 / 单项重试 / 全部执行、账号详情里的成长中心执行）都先调对应接口的 `dry_run=true` 预览：列出目标账号 / 任务、预计积分、预计写请求、影响范围、风险与预计消耗；点弹窗里的「确认执行」才真正执行，结果弹窗逐项显示结果与失败原因并刷新页面，账号头部回写「最近执行」状态与失败原因。不传 `dry_run` 时接口仍按原行为直接执行；预览只读、不发写请求不写记录，确认执行写 `automation.run` 审计，写记录仍按账号 / 日期 / 动作 / 目标唯一幂等
- **抽奖面板**：百度搭子只嵌入官方「好运充能站」抽奖转盘弹窗（同源代理 `/app/booster`，按所选百度搭子账号注入登录态并隐藏官方外层页面；官方转盘与抽奖动效原样保留，切换账号重载；后端预热只读接口并短缓存，首屏约 2 秒），后台任务仍可走 `growth-plan/draw` 接口（消耗平台次数不扣本地积分，中奖积分自动校准余额）；另有本地奖池活动（按配置权重本地随机）用于没有平台抽奖接口的平台
- **账号视图**：账号页右上角可在「表格 / 卡片」两种视图间切换（偏好存 localStorage）；卡片按账号展示头像、别名、@平台用户名、平台与分组 / 标签、今日签到状态（含需浏览器登录提示）、今日获得积分、签到前后积分、累计天数与连登、成功 / 失败计数，以及签到 / 测试 / 凭据 / 明细按钮；搜索、筛选（状态 / 分组 / 标签 / 版本：国内版或国际版）、批量勾选在两种视图下同样可用；勾选后可批量签到 / 测试 / 启停 / 设分组 / 设标签 / 删除，其中批量签到有实时进度弹窗：逐个账号出结果（成功 / 已签到 / 失败原因与获得积分），可以中途停止（`POST /api/checkins/run-stream`，SSE 推送）；顶栏「立即签到」和待办里的「去签到」也是这个弹窗，跑全部启用的账号
- **今日签到七态**：账号页、积分中心的「今日签到」和批量签到进度弹窗把平台的十几种结果码收敛成七种状态——**已签**（ok / already）、**今日未签**（今天还没跑）、**无可领**（平台本期没活动 / 没有这个动作）、**限流 N 分钟**（被限流，`retry_after` 换算成还剩几分钟，徽标每 30 秒自己刷新，到点变成「限流（可再试）」）、**待确认**（客户端点了按钮却读不到明确结果，到点复核）、**失败**、**令牌失效**；限流与待确认的到点时间写在徽标的 `title` 与接口的 `today_retry_at` 里，任务补跑仍按原来的阶梯走
- **凭据续期**：带续期令牌的账号（Trae / Qoder / WorkBuddy / MiniMax 等）不用等 accessToken 过期——凭据写入 / 续期时刻满 N 天（默认 15）就主动换一次新的，后台每 N 小时（默认 6，可关）巡视一遍；换到的新令牌照常回写账号库（Trae / Qoder 还回写客户端快照）。客户端正在登录的账号不插手（续期只能有一方，两边同时轮换会互相作废），失败只记运行日志、不反复重试。设置页「告警事件」卡片里可改这两个数字。凭据来源、只读降级、失败分类与活性判定见下文「凭据与会话管理」
- **账号回收站**：删账号是软删除，进回收站保留 30 天，期间可一键恢复（回到删除前的启用/失效/停用状态），到期或被手动清空才连带签到记录、积分流水一起彻底删除；回收站里的账号对所有任务、网关和统计不可见
- **添加账号**：按平台列出要填的凭据字段。Trae、WorkBuddy、Qoder、百度搭子、豆包（豆包工作客户端）、有道 LobsterAI 可以从本机客户端导入登录态（只读客户端文件；WorkBuddy / 办公小浣熊 / 千问办公 / OfficeAce 导入会记下客户端登录态文件，客户端自己续期轮换令牌导致旧凭据被拒（WorkBuddy / 千问办公 401、小浣熊 200003、OfficeAce 401/403）时会先从该文件同步最新凭据并重试一次，不直接把账号判成失效）；MiniMax Code 导入的凭据也由客户端续期：aiControl 只从 auth.json 同步，不代刷共享 refreshToken（令牌过期时请打开 MiniMax Code 自动续期后再点「测试连接」）；Trae、Qoder、WorkBuddy、百度搭子、豆包可以浏览器登录，登录后凭据自动写进账号；浏览器登录用每账号独立的一次性 profile，成功、取消、超时或窗口关闭后都会删掉本地 Cookie 档案（安卓应用内登录没有后端档案，不涉及清理）；安卓 App 里「浏览器登录」改在应用内的登录页（WebView）里完成，登录后登录态自动交回后端入池（APK 构建通过，真机上还没完成过一次）。有道 LobsterAI 的令牌到期前自动续期
- **自定义平台**：一份请求模板（`base_url` + `probe` / `checkin` / `balance` 三个步骤，每步写 method / path / headers / body 和成功、已签、登录失效的判定条件）描述一个签到站，保存后和内置平台一样加账号、跑任务。只允许 https，回环、链路本地、组播、保留段地址一律拒掉，内网地址放行；模板里的 `{字段}` 从凭据取值，另有 `{today}` / `{date}` / `{ts}` / `{unix}`。不想手写：设置页「新建自定义平台」里可以选一个 HAR 文件（浏览器开发者工具「网络」面板「另存为 HAR」），按地址认出签到 / 查余额的接口、把凭据换成占位符、从响应里认出余额字段，填好表单后由你过目再保存；HAR 里的凭据值不会进草稿，文件也不会保存。同一弹窗里还能用**本地抓包代理**（F02 补）：点「开始抓包」后只在本机 `127.0.0.1:<端口>` 监听，下载并信任本机 CA 证书后把系统 / 浏览器的 HTTP 代理指过来，操作一遍目标平台再点「生成草稿」，走的是同一条 HAR 猜测；抓到的内容只在内存环形缓冲里，停掉 / 清空 / 退出即失，上游证书照常校验（校验不过回 502）
- **备份与还原**：账号凭据、通知等设置、自定义平台导出成一个口令加密的 JSON 文件（口令经 PBKDF2 派生密钥，与本机密钥无关，可以跨机搬运）。导出前先显示导出预览（将导出多少账号 / 设置 / 自定义平台、是否包含凭据），确认后才落盘；可以取消勾选「包含账号凭据与通知密钥」只导出账号元数据（平台 / 别名 / 状态）、非密钥类设置与自定义平台，文件里不含任何 token / Cookie / Webhook 地址 / 密码。导入前先预览会新增、跳过多少，本机缺哪些平台，以及这份备份是否包含凭据；合并模式只补本机没有的，覆盖模式先清空（不含凭据的备份还原后账号要重新填凭据；多用户下只清当前用户自己的数据）。备份里也带网关的 Key（库里只有哈希，原样导出）、模型路由、网关设置和子 Key 的账号白名单（导入时按「平台 + 别名」改写账号 id，对不上的跳过）；不含凭据的备份里 Key 一律按「禁用」带过去、还原后要逐个重新启用，自定义出站请求头也不导；多用户下 Key 按用户隔离，网关设置只有管理员能随备份导出 / 还原
- **云端同步（WebDAV / S3）**：设置页「云端同步（WebDAV / S3）」卡片先选同步后端——**WebDAV** 填目录地址、账号密码（可空）；**S3 兼容对象存储**（AWS S3 / Cloudflare R2 / MinIO / 阿里云 OSS）填端点地址、存储桶、区域、对象前缀（可选）、Access Key / Secret Key，路径风格可切（MinIO / R2 用路径风格，AWS 新桶可改虚拟主机风格）——两边都填同步口令。SigV4 签名用标准库 hmac / hashlib 在本地算，不引云 SDK；只发 ListObjectsV2（list-type=2）+ PUT / GET / DELETE。每天本机自动备份写完后，接着把一份口令加密的备份上传到远端（也可以点「立即同步」）；换一台设备填同样的配置和同步口令，点「刷新列表」就能看到云端备份并还原（默认只补本机没有的，勾「还原时覆盖本机」是整库替换）。只动自己上传的 `aicontrol-sync-` 开头的文件，别的东西不读不删；云端保留最近若干份（默认 10）。WebDAV 密码、S3 Secret Key 与同步口令加密保存、不回显；多用户下仅管理员可用。真实网盘 / NAS 的 WebDAV 服务与真实 S3 服务都还没联调过（见 `docs/REAL-WORLD-VERIFICATION.md`）。
- **存储占用与清理**：「通知与平台 → 存储占用与清理」按用途列出数据目录占用（数据库含 WAL / SHM、自动备份、留证截图、浏览器配置、其他文件）与合计 / 占比；「立即清理过期数据」一次删掉回收站里超 30 天的账号、7 天前的留证截图、90 天前的网关用量、超出保留份数的自动备份（手动放进 backups/ 的文件、账号与设置不动），并回报各动作数量与释放的 KB；网关用量在每次启动时也会按 90 天清理一次。`GET /api/maintenance/storage`、`POST /api/maintenance/cleanup`（多用户仅管理员）
- **诊断包**：「通知与平台 → 诊断包」一键导出排障用 zip：doctor 自检报告、脱敏配置快照（通知密钥只留是否已设置、邮箱打码、网关 Key 只留元信息）、数据表行数与按平台 × 状态的账号计数、`/healthz` 同源的聚合健康快照；只读不改数据，账号凭据 / 通知密码与 Webhook 地址 / 网关 Key 明文与前缀 / 会话令牌都不进包，多用户模式下仅管理员可导出（`GET /api/diagnostics/export`）
- **运行日志**：「运行日志」页看服务端自己的运行记录——接口 500（带异常栈）、调度器维护作业（通知重发 / 网关测活 / 自动备份）的异常、每次任务运行的一行摘要、网关的意外异常、uvicorn 与 APScheduler 冒出来的告警、服务启动与停止、客户端账号建档 / 切换 / 回滚的结果，以及切号期间后台作业的暂挂 / 恢复（「切号互斥：已暂挂后台作业」「切号互斥：恢复后台作业」）和因此没启动的那一轮（「因切号而跳过本轮」）。日志写在数据目录 `logs/run.log`（2 MB 轮转、留 3 份），写盘之前统一脱敏：令牌、Bearer、敏感键值、Cookie / Authorization 头、PEM 私钥、32 位以上的十六进制与 base64 长串一律换成 `***`，不记请求体与查询串。同一套脱敏也用在其它几个出口：任务执行日志、动作 / 签到记录里平台返回的文字、通知（落库的正文与失败原因、实际发到各渠道的内容）和网关请求日志，都在落库 / 外发之前过一遍——断网时 httpx 的异常文字里带着完整请求地址（查询串里就有令牌），不会再原样进日志、进通知、发到外部渠道。按至少级别 / 时间范围 / 关键词筛选，5 秒自动刷新，可清空（二次确认）；「复制」把当前列表复制成纯文本，「打开目录」在文件管理器里打开 `logs` 文件夹（安卓上没有这个按钮）；多用户下只有管理员能看（`GET` / `DELETE /api/runlog`、`POST /api/runlog/open-folder`）
- **客户端账号 · ZCode 冷切换**：「客户端账号」页里的 ZCode 是冷切换——它启动后会把内存里的登录写回 `credentials.json`，所以 aiControl 不替你关它：切换或建档前先完全退出 ZCode，在跑就拒绝（切换 409、建档回 `client_running`），零写入。切号只动 5 个文件：`credentials.json`、`config.json`、`provider_config.json`、`telemetry-state.json` 整份换成目标账号快照里的，`setting.json` 只合并 provider 家族那 4 个键（语言、窗口、上次会话等偏好都保留）；会话库 `cli/db/db.sqlite` 与 `v2/tasks-index.sqlite` 不在任何改写清单里。用法：在 ZCode 里登录账号 A → 完全退出 → 页面点「为当前账号建档」→ 换账号 B 重复一次；之后每个账号旁有「预检」（只算不切）：弹窗列出将要改写的 5 个文件、目标账号与它有几代快照、当前登录、以及不会被碰的会话库（字节数与修改时间，切完可对照），确认无误再点「确认切换」。接口：`GET /api/switcher/preflight?client=zcode&uid=…`（管理员；不写任何文件、不关不启客户端），`GET /api/switcher/clients` 多给 `requires_stopped` / `switch_files` / `merge_files` / `never_touch` / `auto_accounts` 供面板渲染；切后校验三态（verified / file_only / unverified），不符自动回滚到切换前的 `last` 快照。ZCode 的登录态是整份加密凭据，识别不出「客户端里登录过哪些账号」，所以每个账号都要自己建档一次（Trae / WorkBuddy 那种自动发现对它不适用，面板上的引导也不一样）。未验证：真实客户端上的切号（后端流程与面板都用临时 HOME 和假钩子测过）。切号后的 provider 家族自动对齐、只读巡检工具与每日检查见下文「ZCode 渠道对齐」；切换前先走预检弹窗见「面板可见性」。
- **签到通道**：同一个平台的动作可以走 HTTP 接口，也可以走本机客户端——接管客户端界面调它自己的签到接口（CDP）、让运行中的 WorkBuddy 用自己的登录态代发请求（不接触凭据）、或按窗口比例坐标点击。账号可以指定通道，默认自动：有 HTTP 适配器的先走 HTTP，遇到登录失效 / 渠道拦截 / 没填凭据时才按开关回退，冷却和普通失败不回退。每次经客户端的操作都截图留证（保留 7 天），签到记录里能看到走的哪条通道（`/api/checkins` 返回 `channel`；加列前的老记录显示「未记录」）；账号详情顶部「最近签到结果」显示最近一次的结果、签到时间、获得积分、积分前后变化、原因与通道，并附最近 14 天小表
- **API 网关**：`/gateway/v1` 下四条路由（chat/completions、messages、responses、models），三种入口先归一成一套内部格式再分发到账号池；SSE 流式带空闲 keep-alive，上游断流下发明确的错误事件而不是卡住；选号支持最早过期 / 余额最多 / 轮询 / 加权随机（余额 × 成功率）/ P2C（抽两个比成功率与延迟）五种策略，带余额保留阈值、单账号并发、会话粘连与每请求换号上限；上游 429 按「账号 × 模型」冷却、5xx / 401 / 受限 / 空内容按账号冷却或熔断，同账号的其他模型仍可服务；冷却中的账号按可调间隔（默认 30 分钟）做一次只读测活，登录态恢复了就提前放回账号池并通知（余额耗尽到早上的不测）；主 Key 与子 Key（日请求数、总请求上限、到期时间、账号白名单、模型白名单（支持 `*` 通配）、限定池名）只存哈希，可按来源 IP / CIDR 设白名单；用量按池 / 模型 / 账号 / Key / 日聚合，保留 90 天，Token 用量透视给出各维度的入词 / 出词 / 推理 tokens（含占出词比例与估算标记）/ 缓存命中与 P50 / P95，每日趋势可在请求数与出词 tokens 之间切换；`/healthz` 给出不含敏感信息的聚合健康快照。面板「请求日志」每请求一行（时间、池 / 模型、账号、Key、协议、状态、TTFT、耗时、入 / 出 tokens、推理 tokens 与占比、输出速率 tok/s、错误），可按成功 / 失败、今天 / 7 天 / 30 天 / 全部时间、池与关键字（模型 / 错误码 / 错误信息）筛选并分页，还能按当前筛选导出 CSV（最新在前、最多 1000 条、不含凭据）；「账号池健康」列出网关池每个账号的可用性（可用 / 冷却中 / 忙碌 / 余额不足 / 缺凭据 / 失效 / 受限 / 停用）、余额与保留阈值、账号与逐模型冷却原因及倒计时、下次测活、在途并发、近 7 天成功率 / 平均延迟与最近一次失败原因，每个账号可单独点「测活」（只读 probe，通过就解除账号冷却并通知，失效 / 受限如实标记）或「解除冷却」（清账号与模型冷却、放回池子，确认后执行）。客户端没带会话标识时，按 Key + 用户线索派生当天稳定的 UUID v7 会话 id（同一用户当天落在同一账号，跨天轮换，换 Key 或换用户就不同）；网关设置里可以给每个上游请求追加自定义出站头（比如 `X-Private-Data` 这类"别拿我的对话去训练"的隐私头，带一键预设；不覆盖适配器已经设置的同名头）；每个账号还能点「测模型配额」（F53 补）：逐个模型发一次 `max_tokens=1` 的最小请求（会消耗一点真实额度，先确认），按回包把结论写回同一套模型冷却（可用 / 被限流 / 失效 / 受限 / 没测成），不记用量与质量统计。设置页「DNS 解析（DoH）」打开后，适配器与网关上游的直连请求先用 DoH 把域名解析成 IP 再按 IP 建连（TLS 校验与 Host 头仍是原域名；默认阿里 DNS 的 `https://223.5.5.5/resolve`，可用 `auto / v4 / v6` 选地址族；失败自动回退系统 DNS；绑了出站代理的账号交给代理解析、不改写）
- **按号出站代理**：设置页「出站代理池」支持 HTTP(S) / SOCKS5 代理增删改查、启停、批量导入、出口 IP / 延迟检测和到期提醒；带用户名密码的地址加密保存、接口只回显脱敏地址。账号详情和添加账号时可绑定代理，绑定作用于 HTTP 适配器、API 网关上游和百度搭子官方抽奖代理；未绑定、停用或过期自动直连，客户端窗口 / 浏览器配置通道继续使用各自宿主的网络。完整备份包含代理与账号绑定，不含凭据的备份不导出代理；多用户按 owner 隔离。账号被平台判为受限时，同平台、同一代理出口的其它账号会在网关选号里避让一段时间（「关联冷却」，默认 30 分钟，0 = 关闭，可在代理卡片里改；直连账号不归组，整组一起解除）。
- **国内 / 国际合池**：同一平台的国内版与国际版账号默认混在同一个池里按选号策略挑；网关设置里可改成「先用国内」（国内还有可用账号就不碰国际，国内全冷却 / 失效才回落）或「只走国内」（国际账号根本不进池）；账号池健康表给国际账号标「国际版」，一眼看出这一轮用的是哪边。IPv4 / IPv6 地址族多池还没做
- **推理模型的工具调用还原**：有些推理模型不按结构化 `tool_calls` 回，而是把调用写进正文。请求本身声明了 `tools` 时，网关认三种写法——`<tool_call>{...}</tool_call>`（也认 `<tool_calls>`）、```tool_call 代码块、整段正文就是一个带 `tool_calls` 数组的 JSON——把它们还原成标准 `tool_calls` / Anthropic `tool_use`，正文只留标记之外的内容，收尾原因改成 `tool_calls`；流式里被切开的分片先扣住再拼，没闭合或不是合法 JSON 的一律当正文原样下发（宁可不解，也不吞内容）；没声明 `tools` 的请求完全不动
- **推理档位（effort）**：三种入口表达「想让它想多深」的字段各不相同——OpenAI 的 `reasoning_effort`、Responses 的 `reasoning.effort`、Anthropic 的 `thinking.budget_tokens` / `output_config.effort`——网关在归一时统一成 `none / low / medium / high`（`minimal` 并入 low、`xhigh` / `max` 并入 high；Anthropic 的思考预算按 < 8k / < 32k / 其余 分三档）。目前只有 Qoder 上游把它带进请求体（`parameters.reasoning_effort`），百度搭子照旧只透传调用方原样的 OpenAI 参数，WorkBuddy / Trae / CodeArts 没有证据表明接受这个参数、不默认加。认不出的值当作没指定，不会因此回 400
- **网关推理 token 成本护栏（P1-5）**：先观测后拦截、护栏默认全关。观测层把每次上游调用的 `reasoning_tokens` 单独落 `gateway_usage`（OpenAI 的 `completion_tokens_details.reasoning_tokens` / Responses 的 `output_tokens_details.reasoning_tokens` / 顶层 `reasoning_tokens` 直接取；上游没报但收到了思考链时按文本粗估并标 `reasoning_estimated=1`），用量聚合与请求日志新增推理 tokens、占出词比例与估算标记。护栏层三个网关设置默认全关：`gateway_reasoning_token_budget`（单请求累计推理 tokens 超预算即中止，OpenAI 出口 `finish_reason=length` / Anthropic `stop_reason=max_tokens`，日志记 `code=reasoning_budget`）、`gateway_request_timeout_s`（单请求墙钟总超时，到点明确报 `timeout`，不冷却账号）、`gateway_reasoning_effort_default`（调用方没带档位且上游声明支持时注入，目前仅 Qoder；WorkBuddy / Trae / CodeArts 不注入）
- **宿主能力矩阵**：`GET /api/capabilities` 报告这台设备支持哪些能力、检出了哪些客户端、WorkBuddy 密钥是否就绪；安卓上桌面专属能力整块隐藏。设置页的「桌面能力」卡片给开关、密钥获取、代发自检和界面点击校准
- **凭据安全**：账号凭据与通知密钥 Fernet 加密落库；Windows 上密钥文件（`data/.secret.key`）用当前 Windows 用户的 DPAPI 包一层（老的明文密钥文件照读并自动迁移成 DPAPI 包装；换 Windows 用户 / 机器时 DPAPI 解不开，要带上原密钥或用口令备份还原）；Linux / Android / macOS 照旧是明文密钥文件；本地 API 带随机令牌，同机其他进程无法访问；读客户端进程内存、`--inspect` 启动客户端这类动作默认不自动做，每次都要在面板上确认

## 快速开始

### 桌面应用

```bash
python tools/setup_desktop.py --install    # 一次性：Rust 工具链 + 检查 MSVC / WebView2
python tools/build_desktop.py              # 开发构建（后端用仓库 venv，改代码即生效）
python tools/build_desktop.py --bundle     # 出安装包 → dist/aiControl_*-setup.exe / .dmg / .deb / .AppImage
python tools/verify_desktop.py --exe <安装后的 exe>   # 装完自检
```

### Android APK

```bash
python tools/setup_android.py    # 一次性：JDK 17 / Android SDK / Gradle 装进 .toolchain/，不碰系统环境
python tools/build_apk.py        # → dist/aiControl-<版本>-release.apk（自动同步源码 + 校验产物）
adb install -r dist/aiControl-2.1.0-release.apk
```

要求 Android 8.0+。构建脚本会把 `backend/app` 与 `frontend/dist` 同步进工程，并校验 APK 内容（Python 运行时 / 后端模块 / cryptography 原生扩展 / 面板文件）。

### 浏览器模式

```bash
./start.sh          # Windows 双击 start.bat，macOS 双击 start.command
```

首次运行自动建 `backend/.venv` 并装依赖，打开 **http://127.0.0.1:8123**。参数：`--port`（被占自动顺延）、`--data-dir`、`--tz`、`--no-browser`。

首次启动自动建库，并写入 2 个默认任务和 1 个演示抽奖（`ima 每日抽奖`）；示例账号不再自动写入（`seed.py` 的 `SAMPLES` 为空），要试玩请在面板里手动添加 mock 凭据的账号。

### 服务端 / NAS 部署（多用户）

同一份后端可以部署在服务器或 NAS 上给多人用，数据按用户隔离：

```bash
docker compose up -d                                  # 默认多用户模式，首次访问初始化管理员
AICTRL_SETUP_TOKEN=随机串 docker compose up -d        # 可选：初始化时必须提供这个令牌
AICTRL_AUTH=single AICTRL_TOKEN=随机串 docker compose up -d   # 单用户免登录（必须设令牌）
# 浏览器打开 http://<主机>:8123；多用户首次会让你初始化管理员；
# 之后在「用户与审计」页建用户 / 开关注册 / 看审计日志。
```

数据落在宿主机 `./data`（SQLite + 密钥），容器重建不丢。Linux 服务器 / NAS 也可以不用 Docker、直接装成 systemd 服务：

```bash
sudo bash tools/install_systemd.sh                 # 默认装到 /opt/aiControl，监听 127.0.0.1:8123
sudo bash tools/install_systemd.sh --dir /srv/aicontrol --data-dir /srv/aicontrol-data --port 9000
```

脚本会建系统用户 `aicontrol`、同步代码、建 venv 装依赖，并按 [deploy/ai-control.service](deploy/ai-control.service) 模板生成 `/etc/systemd/system/ai-control.service`（路径 / 端口 / 数据目录写进单元文件，`ProtectSystem=full`、`NoNewPrivileges=true`、优雅停机 30 秒）；口令类环境变量（如 `AICTRL_SETUP_TOKEN`）放 `/etc/ai-control.env`，不写进单元文件。默认 `AICTRL_AUTH=multi`，首次访问初始化管理员；对外访问同样要套 TLS 反向代理，日志走 journald（`journalctl -u ai-control -f`）。多用户模式下每个用户只看到自己的账号、流水、任务、通知设置与网关 Key；管理员看全部。宿主级能力（客户端账号、本机导入、浏览器登录、截图/界面点击）在多用户模式下只允许管理员使用，普通用户走 HTTP / 凭据模式。删除用户时可以选择保留、转移给其他用户或清空他的业务数据；保留下来的孤儿数据可以在「用户与审计」页再转移或清空；管理员开放注册后，登录页会出现注册入口，注册成功直接登录；用户可以在右上角修改自己的密码，旧会话会全部失效；审计日志支持按用户/动作筛选和分页。定时任务、日报和网关请求都按资源 owner 执行：用户 A 的任务不会碰用户 B 的账号，用户 A 的网关 Key 只用 A 自己的账号。会话令牌只存哈希，默认 7 天过期；密码用 scrypt 哈希，连续登录失败会限速锁定。容器只监听明文 HTTP，对外访问要自己套 TLS 反向代理；单用户模式监听非环回地址但没设 `AICTRL_TOKEN` 时服务会拒绝启动。

桌面端与 APK 保持单用户（零门槛，无登录页）；`AICTRL_AUTH=multi` 只影响服务端。

## 通知配置

在「通知与平台」页按渠道填表保存（安卓端只能这样配），可以同时配置多个渠道，告警和日报会发到每一个配置了的渠道：

| 渠道 | 要填的 | 说明 |
|---|---|---|
| QQ 邮箱 | 发件账号、授权码、SMTP 服务器、端口、收件人（可选） | HTML 邮件；授权码在邮箱设置 → 账户 → 开启 SMTP 服务后生成，不是登录密码 |
| 飞书机器人 | Webhook 地址、加签密钥（可选） | 群设置 → 群机器人 → 自定义机器人，发卡片消息 |
| 企业微信 | Webhook 地址或 key | 群聊里添加的机器人，发 Markdown 消息 |
| 钉钉群机器人 | access_token、加签密钥（可选） | 安全设置选「加签」时填加签密钥 |
| PushPlus | token | 微信里收消息 |
| Server酱 | SendKey | 微信里收消息，Server酱 Turbo 或 Server酱³ |
| Bark | 推送地址或 device_key、分组（可选） | iPhone 通知；分组名会写进推送的 group，留空用 aiControl |
| Telegram | Bot Token、Chat ID、API 域名（可选）、代理（可选） | 国内网络一般要填代理或自建反代的 API 域名 |
| 企业微信应用 | CorpID、AgentId、应用 Secret、接收人（可选，默认 @all） | 自建应用的消息接口；access_token 缓存到快过期，失效自动重取并重发一次 |
| Discord | Webhook 地址 | 频道里的 Webhook，发 embed 消息 |
| Slack | Incoming Webhook 地址 | 发纯文本消息 |
| ntfy | 推送地址（ntfy.sh/主题 或自建）、Token（可选） | 手机上的 ntfy App 收消息 |
| 自定义 Webhook | 地址、Bearer Token（可选） | POST 一段 JSON（`source` / `event` / `level` / `title` / `text` / `lines` / `time`），回 2xx 即算成功 |
| QQ 官方机器人 | AppID、AppSecret、目标类型（group / user / channel）、目标 ID | QQ 开放平台机器人页面；AppID + AppSecret 换访问令牌并缓存，失效时清缓存重试一次；目标支持群 / 单聊 / 频道 |

每个渠道有「发送测试」。发送结果和失败原因都记在「通知记录」里，没配置的渠道记为"已跳过"；瞬时失败（超时 / 5xx）会自动重试一次，仍失败记为"失败"，并自动排一次 5 分钟后的重发（最多 2 次，4xx 配置类错误不排，成功直接转"已发送"）；面板上也可以随时点「重发」把那条记录按原渠道再发一次。

告警按事件开关：积分将过期、签到没成功、登录失效、账号受限、登录凭证将过期、日报。正常时安静——被限流、网络不通这类还会自动补跑的不报，等当天补跑结束仍没成才报；登录凭证只提醒不能自动续期的。日报默认 21:30，内容是当天签到情况、今日积分与余额、近 7 天积分进出（获得 / 消耗 / 净）、最长连登账号与天数、需要处理的事项、即将过期的积分、成长中心收获，以及下一次任务（或等待补跑）的时间；「查看今天的日报」只预览，「立即发送」马上发一份。

密钥 Fernet 加密存库，界面只回显"已设置"。桌面/浏览器模式也可用环境变量配置邮箱和飞书（面板保存过的项优先）：

```bash
AICTRL_SMTP_USER=你的QQ号@qq.com  AICTRL_SMTP_PASSWORD=邮箱授权码   # 不是登录密码
AICTRL_MAIL_TO=接收邮箱@qq.com
AICTRL_FEISHU_WEBHOOK=https://open.feishu.cn/open-apis/bot/v2/hook/xxx
AICTRL_FEISHU_SECRET=加签密钥            # 可选
AICTRL_EXPIRE_CRITICAL_DAYS=3  AICTRL_EXPIRE_WARN_DAYS=7
AICTRL_TZ=Asia/Shanghai  AICTRL_DRY_RUN=0  AICTRL_TOKEN=随机串
AICTRL_ALLOWED_HOSTS=panel.example.com,panel.example.com:8443   # 可选：限制 Host 头（防 DNS 重绑定），留空不限
```

环境变量只管邮箱和飞书两项，其余渠道在面板里配。

## 平台适配器

38 个国内主流 AI 平台已注册，面板按级别分组显示，**接入真实接口的有 15 个**，其余走 MockAdapter 演示全链路：

- **已接入（23）**：Trae CN、WorkBuddy（国内版、国际版）、Qoder（国内版 / 国际版）、百度搭子（按官方客户端形状头签到，网页端 / 客户端两端各查各领，双端 500 积分；每日免费抽奖在签到后自动抽一次，`growth-plan/draw` 带 `X-Bce-Request-Id` 幂等键）、豆包、有道 LobsterAI、智谱清言、MiniMax（Code 每日签到，签名 HTTP 接口，可从本机 MiniMax Code 客户端导入登录态）、CodeArts（华为云码道：AK/SK 签名的活动签到 + 积分统计，也可走客户端通道）、ModelScope 魔搭（只读：魔粒余额与发放 / 消耗流水，cookie 鉴权；魔粒随登录每日自动发放，没有可领的签到接口——没有真实 Cookie，接口按公开实现回放）、妙手 CatPaw（只读：可用 Credits 与套餐版本（体验版 / 专业版），`X-Auth-Token` 桌面网关；没有签到接口——没有真实 token，接口按公开实现回放，匿名只核对了 401）、千问办公 QwenWork（只读：account-context 的积分余额与套餐；可从本机千问办公客户端导入登录态（QwenWorkCN/QwenWork 的 auth-v2.dat），真实测试国内 286.74 / 国际 0 积分；没有签到接口；国内版另有任务中心每日积分任务（每日最多 3 个 × 30 积分）——`qwen_tasks` 动作用最便宜 `flash` 档位只做净赚任务，面板「千问任务中心」页看每日收支）、mirasim（只读：`auth.mirasim.ai` 的用户资料 + `relay.mirasim.ai` 的个人额度（按笔到期，接口单位「分」÷100）；没有签到接口——本机连不上两个域名，接口按公开实现回放）、讯飞 Loomy（积分汇总（永久积分 + 每日赠送积分）+ 每日签到（`POST daily-check-in`，+每日积分；要安全验证时提示到客户端手领）；`token` + `X-Loomy-Client` 头，假 token 匿名核对到 401 / code 100002）、ZCode 智谱 CLI（只读：BigModel Coding Plan 窗口额度（提示次数 / 使用时长）或 z.ai 余额（Token 包，按到期）；没有签到；活动领取需人机验证未接——`token` 凭据，假 token 匿名核对到 401）、小米 MiMo（只读：控制台余额（充值 / 赠送，元）；`cookie`；没有签到接口——假 Cookie 匿名核对到 302 重定向登录）、LongCat（只读：Token 资源包余量与逐包明细，带到期日的进过期提醒；`cookie`；没有签到接口——匿名 401 `code:401`、`user-current` 未登录是 200+`loginStatus:0`）、Meoo 秒悟（只读：积分余额与逐笔发放（每日首登 / 邀请 / 订阅，带到期日）；`cookie`；每日首登积分由网页登录触发，本适配器不代领——匿名 401 `NEED_LOGIN`、`user/me` 未登录是 200+`data:null`）、Token Harbor（只读：从 dashboard 页面读免费额度已用百分比（余额按剩余 % 记）与重置倒计时；`cookie` + 浏览器形请求头；没有签到接口——匿名 307 重定向登录）、River AI（只读：Billing 美元余额；WorkOS 会话 `cookie` 直连（不做令牌兑换）；没有签到接口——匿名 401）、办公小浣熊 / 商汤小浣熊（积分余额与四桶构成（每日 / 每月 / 奖励 / 加油包）+ 每日积分：先读 `office/v3/setting_info` 的 `daily_point_claim` 判今日是否到账，未到账才 POST `desktop/v1/login/points/grant`（客户端登录发放那条路，空 body、幂等；带 `X-Client-Platform` / `X-Client-Version` / `X-Client-Device-ID`）；网页端 `points/v2/daily-claim` 要阿里云滑块验证码，不代领、不绕过；凭据 Cookie 里的 `raccoon_token` 拼 Bearer，API 在裸域 `xiaohuanxiong.com`；可从本机商汤小浣熊桌面客户端导入登录态，真实 12271 积分；另有社区 21 天打卡挑战（community 2026-winter）「社区打卡」动作：同意规则 / 日历 / 补签 / 领累计奖励 / 转盘抽奖，每日打卡本身需在桌面端发送当日案例首轮生成，未打卡时给出 `office-raccoon://` 唤起链接）；另有「小浣熊每日任务」定时任务（每天 08:25，`xhx_tasks` 动作）+ 导航页「小浣熊每日任务」（六项：每日积分 / 社区打卡（自动）/ 社区今日打卡 / 新人任务 / 邀请好友 / 积分余额，接口 `GET /api/xiaohuanxiong/task-center`、`POST /api/xiaohuanxiong/task-center/run`，真实执行见 REAL-WORLD 第 139 条））、OfficeAce（只读：订阅积分与赠送积分包（含到期日）/ 套餐；读本机 OfficeAce 桌面端本地服务 https://127.0.0.1:3004，登录态从 ~/.office-claw/session.cookie 导入，客户端没开时如实报 service_down；没有签到——真实 330.23 积分）、WPS 灵犀（每日签到 + 灵点余额与资源包（带到期日）；WPS 会话 `cookie`，先查任务状态 `claimed` 直接已签、`available` 才 POST `daily_check_in/claim?date=`，当天奖励走任务状态里的当日奖励链，不读周期累计字段——匿名 401 `UserUnauthorized`）——签到接口按公开实现写成。真实账号联调进度见 [docs/REAL-WORLD-VERIFICATION.md](docs/REAL-WORLD-VERIFICATION.md)：Trae CN、百度搭子、WorkBuddy 国际版是真实签到成功；Qoder 真实只读通过、真实领取到 10:00 窗口未开（`cooldown/not_open`）；豆包真实只读通过、签到被平台风控拒绝（`710010702`）。智谱清言的 token 约 24 小时过期，不自动续期；有道 LobsterAI 只报签到结果，不记余额；MiniMax Code 真实探测通过（今日已签返回 already），领取成功路径待未签到日补验；CodeArts 的真实签到已跑通（2026-12-25：#55–#60 六个账号真实领取每日 50 积分并回读余额确认；此前报「+50 积分」是假成功——平台领取失败返回 HTTP 400 + error_code 且响应体无 code 字段，被读成业务码 0，已修为「以平台回执到账状态为准」，幂等键改用 uid 摘要）；ModelScope 只做了匿名端点核对（假 cookie → 401）
- **需浏览器 / GUI（4）**：ima、TeleAgent、AS Studio、AutoClaw
- **待验证（15）**：扣子、讯飞星火、秘塔 AI、天工、百川、360 智脑、知乎直答、夸克、海螺 AI、可灵、即梦、Midjourney、ChatGPT、Claude、Gemini——没发现可靠实现
- **无签到机制（4）**：文心一言、Kimi、通义千问、腾讯元宝（签到只在手机 App）

### 自定义平台

自建签到站、New API 中转站这类只有 HTTP 接口的平台不用写代码：在「通知与平台」页的「自定义平台」里新建，填一份请求模板。

```json
{
  "base_url": "https://newapi.example.com",
  "headers": {"Authorization": "Bearer {token}"},
  "steps": {
    "probe":   {"method": "GET", "path": "/api/user/", "points": "data.quota"},
    "checkin": {"method": "POST", "path": "/api/sign_in",
                "success": [{"path": "message", "eq": "success"}],
                "already": [{"path": "message", "eq": "already sign in"}],
                "gained": "data.quota"},
    "balance": {"method": "GET", "path": "/api/user/", "points": "data.quota"}
  }
}
```

- 平台的 `fields` 里声明账号要填的凭据字段（例如 `[{"key": "token", "label": "令牌", "secret": true}]`），模板里的 `{token}` 就从凭据取值；另有 `{today}` / `{date}`（当天）、`{ts}`、`{unix}`（秒级时间戳）
- 步骤可以只给其中几个：没有 `checkin` 的平台只读余额，`probe` 缺省时用 `balance` 代替
- 判定条件每条是 `{"path", "op", "value"}`，`op` 支持 `eq / ne / in / gt / lt / exists / truthy / contains`；接口通了但成功、已签哪组都不符合时记失败，原因里带上平台返回的内容
- `points` 不写时按常见字段名（`quota`、`balance`、`points`、`credits`、`left_score` 等）在响应里自动认余额，保存后点「测试」核对认出来的数对不对（「测试」只查不签）
- 地址限制：只允许 https；主机名解析到回环、链路本地、组播、保留段的直接拒掉，内网地址放行（自建网关常在局域网里）。校验是"检查时解析"，挡不住 DNS 重绑定，要绝对隔离请靠出站防火墙

### 签到通道

HTTP 走不通的账号可以改由本机客户端完成。三条通道各有适用面：

| 通道 | 用谁的登录态 | 适用 | 前提 |
|---|---|---|---|
| HTTP 接口 | 账号库里保存的凭据 | 有真实适配器的平台（默认） | 凭据有效 |
| 客户端代发 | 客户端当前登录的账号 | WorkBuddy：被渠道拦截（11-128）、凭据失效、没填凭据时 | WorkBuddy 客户端在运行 |
| 客户端接管（CDP） | 客户端当前登录的账号 | WorkBuddy（调界面内部接口）、CodeArts（点界面）；没有 HTTP 接口的平台 | 客户端能带调试端口启动 |
| 界面点击 | 客户端当前登录的账号 | 没有调试端口的界面、原生弹窗 | Windows + 已解锁桌面 |

账号详情里可以单独指定通道；「通知与平台 → 桌面能力」里有两个开关：HTTP 走不通时是否改走本机客户端（默认关）、
客户端没开调试端口时是否自动重启它（默认关，重启会打断正在用的客户端）。经客户端签的账号用的是客户端里当前登录的那个号，
配置里能核对的会核对，核对不了的在结论里写明。

怎么操作某个客户端写在 `backend/app/channels/specs/<key>.json` 里（可执行文件位置、进程名、调试端口、选哪一页、
就绪判据、每个动作在页面里调什么）。客户端改版后可以在数据目录的 `channel-clients/` 放一份同名 JSON 覆盖，
不用重新打包。WorkBuddy 5.6.2 起的加密登录态需要先取得客户端内嵌的密钥（内存扫描或 `--inspect`，面板上点确认才执行，
取到后经 DPAPI 加密缓存在本机），之后"从本机客户端导入"就能直接读。

### API 网关

把账号池的额度以兼容协议开给本机其他 AI 工具。默认关闭，在「API 网关」页打开后，工具里把 Base URL 填成
面板给出的 `http://127.0.0.1:<端口>/gateway`，模型名可以写成 `池/模型`（如 `workbuddy/glm-5`）指定走哪个池。

- 三种协议入口：OpenAI `chat/completions`、Anthropic `messages`（含 `count_tokens`）、Codex `responses`；
  入口不同，内部只有一套消息格式，出口再各自渲染
- 五个上游：WorkBuddy、Trae、Qoder、CodeArts、百度搭子，请求改写与签名按公开实现写成
  （WorkBuddy 强制流式并带会话三头；Trae 走 `x-ide-token` 与客户端指纹头；Qoder 是"编码后再签名"的
  `Bearer COSY.<payload>.<md5>`；CodeArts 每请求做 `SDK-HMAC-SHA256` 签名；百度搭子用账号的网页 / 桌面端
  Cookie 换 app token 后打 `dumate-svc.baidu.com/gateway/apis/v1`，模型名如 `badazi/model-text`、
  `badazi/glm-53`、`badazi/deepseek-v4-pro`、`badazi/kimi-k31`，完整列表见 `/v1/models`，令牌 401 时自动刷新并同账号重试一次）
- 选号与保护：默认最早过期优先，可切余额最多、轮询、加权随机或 P2C；后两种按近 7 天用量画像（成功率、平均延迟）选号，冷启动按成功率 1.0 算；余额低于保留阈值的账号不参与；
  单账号并发默认 1（全忙时取在途最少的降级顶上）；同一会话在几分钟内粘在同一账号；一个请求最多换号 3 次，
  **首字已经发出后不再换号**
- 错误处置：401 换号并把账号标成登录失效；429 按 `Retry-After` 冷却（钳在 60 秒到 7 天）；
  5xx 连续三次熔断，30 分钟起翻倍、封顶 6 小时；403 / 11140 标记账号受限；余额耗尽冷却到次日凌晨；
  上游回 200 但没有任何内容按失败处理并告警
- `11128` 是网关绕不开的限制：上游按请求指纹拦截非官方客户端，换号换模型都没用。
  aiControl 收到即停、给该池冷却 10 分钟、告警，并把上游原话返回调用方；
  **不改写请求去绕过这个判定**，按平台自己的说明反复触发可能导致账号被封
- Key：主 Key 不限，子 Key 可设每日请求数、总请求上限、到期时间、账号白名单、模型白名单（支持 `*` 通配）与限定池；只在生成那一次显示明文，库里存 SHA-256 哈希。网关设置里还能配来源 IP / CIDR 白名单。
  监听地址改成非环回后必须至少有一个启用的 Key

WorkBuddy 池与百度搭子池**都已用真实账号联调通过**（各跑过非流式与流式；百度搭子用本机 #11 的桌面端 Cookie
换 token 后经网关完成两次对话，usage 正常落库）；Trae / Qoder / CodeArts 三个池**没有对真实服务发过请求**。
转发链路用真 httpx 配假上游跑通，见「开发」一节。

### 备份与迁移

「通知与平台」页最下面的「备份与迁移」：填一个口令，导出账号凭据、通知设置和自定义平台（一个 JSON 文件）。还原时选好备份文件，先点「先看内容」预览会新增、跳过多少，再选"只补本机没有的"（默认）或"覆盖还原"（先清空）导入。口令只用来派生密钥（PBKDF2），文件里没有口令本身，也和本机的 `.secret.key` 无关，所以可以搬到另一台机器还原；忘了口令，这份备份就打不开。数据目录换过机器时，有些凭据在本机就解不开，这些账号照样会导出，但导出、预览、导入结果里都会提示还原后要重新填写凭据。

**云端同步（WebDAV / S3）**：上面这份口令加密备份可以顺手放到自己的 WebDAV 目录或 S3 兼容对象存储里，换设备时直接从云端列出并还原。在设置页「云端同步（WebDAV / S3）」卡片里选后端、填地址 / 桶与同步口令并开启，之后每天自动备份完成后同步一份；定时同步跟着上面的自动备份时间走。只读写自己上传的 `aicontrol-sync-*.json`，远端别的东西不读不删；多用户下仅管理员可用。真实网盘 / NAS 的 WebDAV 与真实 S3 服务都还没联调过。

### 凭据与会话管理

同一份登录态常常被 aiControl、外部工具（wb2api 等）、官方客户端多方使用，谁都可能去续期；而 refreshToken 多为一次性轮换，服务端一旦判定重放就吊销整条会话族。下面这几件事都在回答同一个问题：这份登录态这里能不能动。

- **凭据来源**（`services/session_source.py`，不改表结构，类型放在凭据 JSON 的 `session_source` 里；老凭据没写这个字段的按既有标记推断）：
  - `local` 本项目登录：aiControl 自己登录 / 扫码拿到、或一直由 aiControl 续期的会话——可续期、可回写。
  - `external` 外部会话（只读）：凭据里带 `authFile`（客户端 auth 目录）或 `externalSession`（wb2api 等）指针，只读借用，不续期、不回写。指针是硬证据，显式声明也盖不过它。
  - `import` 导入快照（只读）：手动粘贴 / 备份还原来的，且这个平台只认 aiControl 自己登录的会话（目前是 WorkBuddy）；其它平台粘贴来的凭据一直由 aiControl 续期，仍按 `local`。
- **只读源禁止 refresh**：不是靠调用方写 if 判断——只读来源的类上根本没有 `refresh` / `write_back`，属性一访问就抛 `ReadOnlySourceError`。手动「续期」对只读来源直接拒绝：不构造适配器、不发任何请求。客户端托管的 `authFile` 指针另给明确说法（这份登录态由本机客户端持有并自动续期，aiControl 只读同步，请在客户端确认已登录后点「测试连接」）。
- **写者占用检测与降级只读**（`services/session_writers.py`）：续期之前先回答「这个账号还有别人在写吗」。检测三类持有者——本库里另一个账号行持同一平台账号（按 uid / JWT 身份比对，跨属主也算，它自己也在续期时才算写者）、设置的外部目录（`workbuddy_auth_dirs`，wb2api 的 auths/ 等）里同 uid 的会话、已绑定的客户端快照与本处是同一条会话。只要存在另一个写者，本处降级为只读：不续期、不发请求，由持有会话的一方去续；账号页写「该账号有 N 个消费方，本处只读」和原因。报告里只有计数、文件名、账号别名与属主 id，不带任何令牌。只读、不联网、不改库；任何一步读不出来都按「没发现」处理，不连带打断签到。
- **三段式错误分类**（`adapters/authfail.py`，适配器与服务层共用同一套判定）：鉴权 / 续期失败分三类，各有各的去处——`transient` 临时失败（网络 / 5xx / 超时）令牌没毛病，只是这一下没通，才进重试队列；`revoked` 被吊销（平台原文带 revoked / invalid_token / invalid_grant / login again，或 `WWW-Authenticate` 头里写了）是终态，不重试，只能人工重登——被吊销的会话越试越糟；`expired` 按本地到期时间判已过期，只读来源直接终态、能续的来源允许续一次。服务端只回了 no_session 却没给原文的，不把账号判死，照旧退避、到阈值再通知。
- **续期互斥（跨进程锁）**（`services/locks.py`）：手动续期与定时巡视走同一个入口 `refresh_account`，两层锁——进程内账号线程锁把本进程的并发续期串行化，跨进程文件锁把「面板 + 定时任务 + CLI」串行化。另一个进程正拿着这个账号在刷新 / 写入时，这一下跳过（`refresh_busy`，不算失败、不进重试队列）；等锁的进程拿到锁后先看凭据是不是刚被别的进程换过，是就直接复用、不再发请求。
- **活性告警**（`services/credential_probe.py`）：巡检只看到期时间不够——本地没过期不等于服务端还认它，两个已被服务端吊销的会话曾被报成「正常」。以「最后一次成功鉴权」为准（复用 `checkin_records` 的 ok / already 与 `action_records` 的 ok，不改表结构）：有效期未过但连续 N 天没有一次成功鉴权，判「疑似已被吊销」（默认 3 天，环境变量 `AICTRL_CRED_LIVENESS_DAYS` 可改，0 = 关闭），进每日凭据前瞻的告警，随「登录凭证将过期」这个事件开关发；平台原文说被吊销的判终态，不重试。账号详情里给出人工动作提示——去哪台客户端、做什么、做完回来点什么，不写笼统的「需人工」。
- **通知发不出去要明说**：告警发没发出去记在每个账号的台账里。没配渠道、渠道关了、发送失败，账号详情都会写「最近一条登录失效告警没有发出去」和原因；每日前瞻的运行日志汇总「没发出去 N 条」与原因，接口返回 `notify_result`（`delivered` / `channel_ready` / `undelivered[]`）。不静默通过。

### ZCode 渠道对齐

「有 Start Plan 额度，但聊天里选不到 / 显示未就绪」多半是家族 / 套餐错位：客户端真正消费的是 `setting.json` 的 `providerFamilyConnectionSelections[家族].kind`，它是客户端对旧键一次性迁移的产物——只换 `credentials.json` 不够，这个键还指着上一个账号的套餐时，模型页显示「未就绪」，发送回落到要真 API Key 的模板 provider。

- **切号后自动对齐 provider 家族**（`switcher/provider_align.py`）：ZCode 切号流程在还原快照之后多一步——用这个账号在 aiControl 里自己的会话问 z.ai 的 `billing/balance`，以服务端返回的 `providerId` / `plan_id` 为准（家族归属不在本地配置里猜），把当前家族（`providerFamilyDomain`）、家族连接方式（kind：start-plan / individual-coding-plan / team-coding-plan）和默认模型（`provider_config.json` 的 `defaultModelSelection`）指向带额度的套餐。三条约定：已经是目标状态一个字节都不写；凭据来源是只读（external / import，别的工具在用这条会话）时只给建议、不碰客户端配置；决定要写却写不进去时抛错，由切号流程回滚，不停在「切了但指错渠道」的中间态。服务端答案走可注入的函数，测试里注入假数据、不发真实网络请求。
- **只读巡检工具** `tools/check_zcode_provider_alignment.py`：只读本机 ZCode 数据目录（默认 `~/.zcode/v2`，`--home` 可指定）的 `setting.json`、`provider_config.json` 与日志里的 `billing/balance` 记录（48 小时内最新一次成功响应，`--max-age-hours` 可放宽），不读 `credentials.json`、不联网。默认 dry-run 只给结论；`--json` 输出一份 JSON；`--apply` 才真的写入（先打 dry-run 预览到 stderr、先备份原文件）。退出码：`0` 一致、`2` 错位、`3` 无法判定（没有额度记录 / 记录过期 / 像是没登录 / 余额不在 start-plan 上 / 额度已用完），`1` 是工具自身出错（没装客户端、参数或读文件出错）。
- **每日巡检顺带检查**：每天 07:30 的凭据到期前瞻（`AICTRL_CREDENTIAL_WATCH_CRON` 可改）盘点账号时，用同一份判定只读检查一次 ZCode 的 provider 对齐，没装客户端就跳过。一致记一行信息，错位与无法判定记警告；错位时发一条告警，写清认到哪个家族 / 套餐、期望与实际的 kind、建议动作，同一错位同一天只报一次，沿用「登录凭证将过期」事件开关，发不出去在巡检汇总里明说。巡检只报警不改文件——要动手去跑工具的 `--apply`。面板 ZCode 卡片上的「重新检查」只调只读接口 `GET /api/switcher/zcode/provider-alignment`。

### 面板可见性

后端已经具备的能力，在面板上要看得见。新增文案中英双语，页面代码只传词条 code、不硬编码中文；没登记的状态码一律显示「未知状态」，不把原始 code 丢给用户。

- **账号页凭据列**（数据来自只读巡检 `GET /api/accounts/credential-expiry`）：每个账号能看到凭据来源（本项目登录 / 外部会话（只读）/ 导入快照（只读））、是否只读与消费方数量（只读时写「该账号有 N 个消费方，本处只读」，原因放在悬停提示里）、最后成功鉴权时间与几天前、活性状态四态——活性正常 / 疑似已被吊销 / 已被吊销（终态）/ 临时失败（可重试）。账号详情的「凭据续期」段落另有续期归属、剩余时长、人工动作提示和「告警没有发出去」。
- **ZCode 卡片的 provider 对齐**（「客户端账号」页）：ZCode 卡片显示一致 / 错位 / 无法判定与检查时间；错位时写认到哪个家族 / 套餐、期望与实际的 kind、下一步（「在客户端「设置 → 模型设置」把 X 家族的连接方式改成 start-plan」），后端给的原始结论照登。卡片上唯一的动作是「重新检查」：只调只读接口，不 apply、不写客户端配置；接口读失败不挡页面，对齐块写「检查出错」和原因。
- **切换账号先走预检**：「切换到此账号」不再用原生确认框直接切，而是先打开预检弹窗——列出将改写的文件（整份替换 / 键级合并）、目标账号与它有几代快照、当前登录、以及不会被碰的会话库（字节数与修改时间）；点弹窗里的「确认切换」才真的切。预检说现在不能切、或预检请求本身失败，都停在那里并说明原因。

接入内置平台：

1. `backend/app/adapters/` 新建类，继承 `BaseAdapter`，实现 `probe/checkin/balance`（可选 `claim/reconcile/growth/lottery`）
2. 在 `factory.py` 的 `REAL_ADAPTERS` 里登记；没登记的平台拿到的是 `UnimplementedAdapter`，示例凭据走 `MockAdapter`
3. 面板添加账号（手填凭据、从本机客户端导入或浏览器登录，凭据自动加密）
4. 用本地回放写单测（`tests/test_adapters.py`），并在 `registry.py` 里补上平台条目和说明

纯 Python 适配器无需改安卓工程即可进 APK。机制调研融合了这些开源项目：

| 项目 | 借鉴机制 |
|---|---|
| `l-da-da/credit-board` (MIT) | probe→checkin→claim→balance 分层、能力标记 |
| `BorisSun0424-boop/zaoba` (MIT) | 主跑+补跑调度、dry-run、登录态持久化；智谱清言的签到接口与 `X-Sign` 本地签名算法 |
| `best2207/doubao-checkin` (MIT) | 豆包活动接口的客户端信封参数、签到链路与结果码 |
| `L0NE-6/LobsterAI-AutoCheckin` (MIT) | 有道 LobsterAI 的签到链路、refreshToken 续期、桌面端登录态库的位置 |
| `Minatoxiaohu/agent-auto-signin` | 纯 HTTP 适配器、幂等返回 |
| `luoleiyong/TraeAutoCheckin` | Trae 凭据/token 刷新、多账号 |
| `baidang201/agent-checkin-automation` | 只读 probe→幂等写→失败不重试 |
| `Sitoi/dailycheckin` (MIT) | 飞书 / 企业微信 / 钉钉 / PushPlus / Server酱 / Bark / Telegram 的消息格式与成功判定 |

各项目的许可证、版权声明和具体用到了什么，见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)；`Minatoxiaohu/agent-auto-signin` 的许可证没有核实，只采用了接口路径这类事实。

## 架构

```
aiControl/
├── backend/                  # 唯一后端（纯 Python，无编译依赖）
│   ├── app/                  #   Starlette + 标准库 sqlite3 + APScheduler
│   │   ├── adapters/         #   平台适配器层（可插拔）
│   │   ├── channels/         #   通道层：CDP 接管 / 界面点击 / 进程密钥 / 本机 RPC / 截图留证
│   │   ├── gateway/          #   OpenAI / Anthropic / Codex 兼容网关：路由、选号、Key、用量、四个上游
│   │   ├── switcher/         #   登录态切换：快照库、客户端定位配置、六步流程、身份探测与 token 回写、与后台作业的互斥
│   │   ├── services/         #   签到 / 积分 / 过期 / 通知 / 调度 / 设置 / 自定义平台 / 备份 / 通道选择
│   │   └── api/              #   REST 路由
│   ├── desktop_main.py       #   桌面入口（Tauri 壳子进程，AIC_READY 协议）
│   └── tests/                #   4023 项测试（2026-12-30 全量实测：4020 passed / 2 skipped / 1 failed；唯一失败为本机沙箱写注册表被拒的已知环境项 `test_autostart::test_windows_registry_run_entry_toggle`）
├── frontend/dist/            # 零构建原生 JS 面板（桌面/手机自适应）
├── desktop-tauri/src-tauri/  # Tauri 2 壳：Rust 管理后端进程 + 窗口 + NSIS
├── android/                  # Gradle + Chaquopy 壳：前台服务 + WebView + WorkManager
├── tools/                    # setup/build/verify 脚本（安卓与桌面各一套）
├── extension/                # Chrome MV3 扩展：当前站点 Cookie / Token 一键导入本地面板（F105）
└── .github/workflows/        # Actions：APK + NSIS + dmg + deb/AppImage 四平台产物
```

为什么后端不用 FastAPI/SQLAlchemy：安卓端 Chaquopy 的包仓库没有 pydantic-core（Rust 扩展）和 SQLAlchemy 的 wheel——纯 Python + sqlite3 标准库才能一套代码进 APK。

## CI / Releases

推送 `v*` tag（或手动 Dispatch）触发 [`.github/workflows/build.yml`](.github/workflows/build.yml)：android（ubuntu + Chaquopy）与 desktop 三平台矩阵并行构建，产物挂到 GitHub Release。本地工具链（`.toolchain/`，约 1.6 GB）只在需要本地打包时才安装。

## 开发

```bash
cd backend && python -m pip install -r requirements.txt
python -m app.cli doctor      # 运行环境自检：数据目录 / 密钥 / 数据库 / 凭据 / 宿主 / 通知 / 任务 / 网关；macOS 另查钥匙串配置与受保护目录读取权限
python -m app.cli expiring [--days N] [--json]   # 列出即将过期的积分（口径同 /api/credits/expiries，按到期日排序）
python -m app.cli backup-export --output backup-v2.json --passphrase "口令"   # 导出 v2 完整备份（含 8+1 张历史/任务表、SHA-256 清单与压缩）
python -m app.cli backup-import --file backup-v2.json --passphrase "口令" --mode replace   # 还原（先校验清单，replace 前自动写安全快照并单事务执行）
python -m app.tools.health_report --days 7          # 一键体检 Markdown：凭据 / 签到 / 账目 / 到期 / 作业 / 通知六类现状（--json 连结构一起出，--lang en 出英文）
python -m app.tools.daily_report --at 2026-12-29T21:30   # 日报 Markdown：签到 / 积分 / 待办 + 昨日三块结论（凭据告警 / 备份演练 / 签到与积分）
python -m app.tools.weekly_credential [--lang en] [--at 2026-12-29T10:00]   # 凭据健康周报 Markdown：本周新增到期 / 失效与上周对比、本周已修复、未来 7 天内到期、最需处理前 3 条（--json 出结构）
python -m app.tools.doctor [--days 7]                # 一键诊断 Markdown：凭据 / 签到 / 备份演练 / 作业 / 性能五块合成一条命令（与 python -m app.cli doctor 的自检不同口径）
python -m app.tools.backup_drill <备份文件>          # 备份还原演练：核 manifest + 临时库里还原对账，输出结论与差异（--manifest-only 只核结构，--json 出结构）
curl -s http://127.0.0.1:8123/api/health            # 存活探针 → {"ok":true,"service":"aiControl"}；聚合健康快照在 /healthz
python -m pytest tests -q     # 4023 项（2026-12-30 在 dev `89d6d56` + 本批隔离回归固化上全量实测：4020 passed / 2 skipped / 1 failed，711.27 秒（0:11:51），退出码 1；唯一失败为本机沙箱拒写 HKCU 的已知环境项 `test_autostart.py::test_windows_registry_run_entry_toggle`（WinError 5，单跑同样失败）；口径=本机 Windows 全量 pytest，AICTRL_DATA_DIR 用绝对路径 C:\code\zcode\aiControl\.worktrees\ledger-recon\backend\tests\.testdata（合入后主目录同一口径）；2 skipped 均为本机环境跳过：test_deploy_template.py:58 因 WSL bash 看不到 Windows 绝对路径而跳过 bash -n（静态断言已全部执行，Linux/CI 与原生 POSIX bash 照常执行），test_path_expand.py:102 为 POSIX 专属用例（Windows 不跑）；失败项 0 条；含 i18n 英文覆盖守护 14 项（后端词条表 375 个 code + 标签映射 29 个 + 运行时整句 20 个原因码 / 4 个动作码 / 25 组面板整句 + 前端词条 522 条全量断言，枚举为空即红）+ 核心只读接口性能护栏 10 项（30 账号 × 30 天签到/流水夹具上 /api/accounts 6 条 SQL、/api/checkins/daily 6 条、/api/credits/by-platform 4 条，账号 5→30 与历史 30→90 天条数不变，checkin_records 查询不许全表扫描）+ 多用户隔离对撞自检 1 项 + 演练 C1–C13 与宿主凭据入口隔离回归 14 项 + 顶层 OR 绕过 owner 过滤回归 1 项 + 全局搜索 / 作业清单按 owner 隔离 9 项 + 共享抽奖删除语义 4 项 + reset_data 只归零 users 自增计数 3 项 + ZCode 冷切换预检与五条边界 14 项 + 面板冷切换卡片与预检弹窗 12 项 + 切号与后台作业互斥 10 项 + 每日凭据前瞻顺带的 ZCode provider 对齐检查 16 项 + 面板可见性 37 项 + 凭据重登引导闭环 8 项）：任务可视化自动化动作 dry-run 预览 + 显式确认执行（/api/qwenwork/task-center/run·run-all、/api/xiaohuanxiong/task-center/run、/api/growth/tasks/run、/api/growth/travel/run、/api/accounts/{id}/actions/run 支持 dry_run 布尔，预览只读不写、确认执行写 automation.run 审计；前端 previewAndRun 预览弹窗 + 结果弹窗；task-visualization 三平台 last_run）/ 网关推理 token 成本护栏（reasoning_tokens 观测 / 默认关闭的预算·总超时·默认档位）/ 积分到期自动同步（balance_sync 末尾 WorkBuddy 逐包 + expire_check 扫描前全平台，10 分钟节流 / 单轮最多 20 次逐包 / 失败只记 action_records；keepalive 不做逐包；豆包剩余字段优先、累计口径标注；千问办公无到期字段）/ 任务可视化三平台统一总览（/api/task-visualization：WorkBuddy 成长任务+执行历史 / 千问办公 / 小浣熊每日任务）/ 小浣熊每日任务（六项任务 / 每日积分 granted=false 回读判定 + 官方桌面客户端点「领取积分」/ 社区自动与今日打卡经客户端真实发首轮生成 / 新人任务与邀请 / 历史与面板接口 / 08:25 自动任务）/ 积分中心「一天以内」按小时分桶（/api/credits/hourly，0–23 时每小时签到得分 / 获得 / 消耗 / 笔数，空时段补 0；7/14/30 天仍按天）/ 每日签到状态面板（/api/checkins/daily 概览口径 + 逐账号明细 + 导航页 checkins.js + 筛选分组）/ 积分到期面板（/api/credits/expiry-board 口径 + 逐笔清单 + 导航页 expiry.js）/ 千问办公任务中心（flash 档位 / 每日 3 任务 × 30 积分 / 账单回读消耗）/ 百度搭子每日免费抽奖自动任务（签到任务末尾补 lottery 动作 / 抽奖请求形状 / 剩余次数严格解析）/ 小浣熊社区 21 天打卡与转盘抽奖 / 办公小浣熊只读余额 / WPS 灵犀每日签到与灵点余额（Cookie；先查再领）/ S3 兼容对象存储同步（SigV4 AWS 示例向量 / 路径与虚拟主机风格 / 假 S3 回放）/ 会话即额度站点只读适配器（小米 MiMo / LongCat / Meoo 秒悟 / Token Harbor / River AI；Cookie；无签到）/ 本地抓包代理（127.0.0.1 抓包转发 + 转 HAR 草稿）/ 浏览器扩展（MV3 会话导入 core / manifest）/ 百度搭子扫码登录（Passport 二维码流程，不打开浏览器）/ Qoder PAT 兑换 job token/ 豆包 / AS Studio / AutoClaw 客户端定位配置（模拟页面实跑）/ HTTPDNS（DoH）解析切换（直连上游按解析 IP 建连，SNI / Host 保留；默认关闭）/ Loomy 邀请码只读接口（后端）/ ModelScope 魔搭只读额度（余额 / 发放与消耗流水 / 无签到接口）/ 妙手 CatPaw 只读额度（Credits + 套餐；无签到接口）/ 千问办公 QwenWork 只读额度（account-context 余额 + 套餐；无签到接口）/ mirasim 只读额度（用户资料 + 按笔到期的个人额度）/ 讯飞 Loomy（积分汇总 + 每日签到；要安全验证时提示手领）/ ZCode 智谱 CLI（BigModel 窗口额度 / z.ai 余额，只读）/ 适配器入口主备与按入口熔断（主 / 备切换、熔断、半开恢复、写请求不盲目重发，含网关流式上游入口切换）/ WorkBuddy / Qoder / Trae 积分包逐包明细 / 主动模型配额探测（1 token 最小请求 / 回写模型冷却）/ 入站回调（只读 / 签名 / 时间窗 / 重放 / 限流）/ 配额卡与 Webhook 参考接收端（验签 / 时间窗 / 重放 / 限流）/ /v1/models 能力字段（路由 caps 声明）/ 多用户跨用户隔离与自定义平台过滤 / 网关开关严格布尔 / 多用户面板与接口（普通用户不带仅管理员的请求）/ 按号代理端到端（本地真实代理）/ 云端同步（WebDAV / S3 回放）/ 关联冷却按出口分组 / 多用户下整台设备的设置归属 / 各出口脱敏（任务执行日志 / 动作与签到记录 / 通知落库与外发 / 网关请求日志）/ 推理档位三种入口归一 / 按号出站代理池 / Webhook HMAC 签名与发送间隔 / 一次性浏览器登录档案清理 / macOS 钥匙串与磁盘权限诊断 / 账号 × 模型 429 冷却（含路由改写后的规范模型与流式隔离）/ QQ 官方机器人令牌与错误脱敏 / 目标路由 / 失败分类 / 账号按版本筛选 / 从 HAR 归纳自定义平台模板（含非标准端口与 Referer 脱敏）/ 任务执行队列实时进度 / 安卓应用内登录 / 客户端账号切换日志 / 保活巡游模板 / 运行日志复制与打开目录 / 托盘账号状态 / 国内 / 国际合池 / 推理模型工具调用还原 / 凭据按令牌年龄续期与巡视（每日到期前瞻顺带做 ZCode provider 对齐检查：错位告警、同日去重、未送达明说）/ 面板可见性（账号页：凭据来源 · 只读与消费方数量 · 最后成功鉴权 · 活性四态；ZCode 卡片：provider 对齐状态、错位时的下一步与只读的「重新检查」；客户端账号页「切换」先走预检弹窗）/ 凭据重登与重新导入的引导闭环（账号详情对已吊销 / 疑似被吊销的账号按凭据来源给恢复步骤：哪台客户端重登、回面板点哪个按钮，并给「重新导入登录态」入口；重新导入先核对是不是同一个账号，不是就拒绝；导入后自动做一次只读验证并落台账，通过才恢复；终态凭据禁止自动续期）/ 七态结果机（含限流 / 未开窗倒计时）/ 开窗时刻纳入补跑 / 流式批量签到 / 备份带网关数据 / 运行日志与脱敏 / 分平台汇总 / 任务模板 / 更多通知渠道的请求体与失败分类 / 网关派生会话 id 与出站头 / 签到幂等 / 余额校准与快照 / 余额趋势 / 待办清单 / 积分时效规则 / ZCode 桌面端冷切换（5 文件键级对齐、会话库不碰、只算不切的预检与面板预检弹窗）/ 切号与后台作业互斥（暂挂 / 跳过本轮 / 结束即恢复）/
                              # 过期去重 / 各渠道请求体与当日去重 / 日报 / 任务与阶梯补跑 / 成长中心 /
                              # 登录与凭据导入（含 WorkBuddy / 小浣熊 / 千问办公 / OfficeAce 客户端凭据自动同步）/ 抽奖 / 设置存取 / API 令牌 /
                              # 自定义平台模板与地址限制 / 备份导出预览导入 / 豆包·LobsterAI·智谱清言回放 /
                              # 账号回收站（软删除 / 恢复 / 到期清理）/ 网关冷却自动测活 / 通知 5 分钟异步重试 / 网关请求日志与账号池健康 / 全局搜索 / 诊断包 / 备份导出预览与不含凭据备份 / 日报增强 / 网关账号测活与解除冷却 / systemd 部署模板 / 宿主探测 / 文件权限诊断 / 存储占用与清理 /
                              # CDP 页面客户端与接管流程 / WorkBuddy 信封与 wbipc / 通道选择与回退 / 桌面能力接口 /
                              # 网关归一与三种出口 / 四个上游的请求构造与签名 / 选号与冷却熔断 / Key 与配额 / 用量 /
                              # 登录态快照轮转与回滚链 / 六步切换与防误覆盖守卫 / Trae 信封重加密 / 跨机快照拒绝 /
                              # 浏览器会话启动与页面内请求 / 触发判定与通道回退 / 浏览器登录接口 / 多用户隔离对撞自检（pytest -m isolation）/
                              # 顶层 OR 绕过 owner 过滤回归 / 全局搜索与作业清单按 owner 隔离
python -m pytest tests -m isolation -q
                              # 只跑多用户隔离对撞自检（约 10–20 秒；默认全量里也带着它）：把 tools/verify_multiuser_isolation.py 跑成一条测试，
                              # 起本机 second instance（独立 DATA_DIR backend/tests/.testdata-isolation、随机回环端口，不依赖 Docker），
                              # 两个普通用户各写一份数据交叉对撞 450 项；环境起不了实例时 skip。详见 docs/MULTIUSER-ISOLATION-DRILL.md
python -m pytest tests/test_switcher_zcode.py tests/test_switcher_zcode_e2e.py tests/test_frontend_switcher_zcode.py -q
                              # 只跑 ZCode 冷切换（后端 22 + 14、前端 12）：spec 被面板消费、只算不切的预检、五条边界
                              # （客户端未运行 / 目标账号不存在 / 凭据缺失损坏 / 快照三代轮转 / 校验失败回滚）。
                              # 全部用临时 HOME 模拟 ~/.zcode，不读写真实 ~/.zcode、不执行真实切号；端到端那 14 条的数据目录
                              # 独立用 backend/tests/.testdata-zcode（快照库 / 密钥 / 日志 / 调度器锁），账号库沿用会话的 DB_PATH
python ../tools/verify_channels.py all
                              # 本机通道自检：真浏览器跑 CDP（执行 JS / 按文字点击 / 截图）、浏览器兜底（页面内 fetch 带 Cookie / 会话复用）、
                              # 自建窗口跑界面点击、列出检出的客户端与密钥状态、信封加解密往返。不启动 AI 客户端，也不读它们的内存
python ../tools/verify_client_specs.py
                              # F03 定位配置验证：5 份配置静态校验 + headless 浏览器在模拟页面上实跑
                              # 豆包弹窗签到 / AS Studio 账号菜单余额 / AutoClaw 积分弹层（16/16）
python ../tools/verify_dumate_qr.py
                              # F02 百度搭子扫码登录冒烟：假扫码流程后端 + headless 浏览器跑入口 / 二维码 / 自动建号（11/11）
python ../tools/verify_extension.py
                              # F105 浏览器扩展冒烟：假面板 + chrome 存根跑四站点导入 / 不支持站点禁用 / 令牌写回（9/9）
python -m app.cli probe --all  # 全部启用中的账号只读探测 + 余额（不签到、不记账）
python ../tools/verify_panel.py --url http://127.0.0.1:8123 --username admin --password ...
                              # 真浏览器（headless Chrome/Edge）登录面板并逐页冒烟
python ../tools/verify_docker.py --base-url http://127.0.0.1:8123
                              # 多用户服务端冒烟：初始化 / 登录 / 用户隔离 / 注册 / 改密 / 审计
python ../tools/verify_p0.py
python ../tools/verify_p1.py
python ../tools/verify_p14.py
python ../tools/verify_multi_settings.py
python ../tools/verify_quota_card.py
python ../tools/verify_inbound.py
python ../tools/verify_quota_probe.py
python ../tools/verify_invites.py
python ../tools/verify_community.py        # 小浣熊社区 21 天打卡面板卡片（临时数据目录 + 本机假社区端点 + 无头浏览器，11 项）
python ../tools/verify_autostart.py
python ../tools/verify_httpdns.py
python ../tools/verify_capture_proxy.py
python ../tools/verify_sync_s3.py
python ../tools/verify_local_accounts.py
                              # 用本机已登录的客户端账号做只读实测（去掉刷新令牌与授权文件指针，不签发、不写库、不改客户端文件；输出不含凭据）
                              # 本地冒烟回归：verify_p0 12 项 / verify_p1 30 项 / verify_p14 17 项 / verify_multi_settings 18 项 / verify_quota_card 15 项 / verify_inbound 15 项 / verify_quota_probe 14 项 / verify_invites 14 项 / verify_autostart 12 项 / verify_httpdns 17 项 / verify_capture_proxy 13 项 / verify_sync_s3 14 项
```

已实测（Windows 11）：桌面端到端（壳→后端→窗口→令牌 401→强杀后 1s 回收→单实例转发）、NSIS 静默安装、APK 构建与内容校验、面板七页桌面 1280px / 手机 390px 渲染、通知配置保存校验清除、端口冲突顺延、启动补跑；P2 / P3 / P4 之后的改动（任务编排、成长中心设置、9 个通知渠道、日报预览与发送、告警触发与当日去重、余额快照与趋势图、待办清单、积分时效估算）只用本地回放和演示账号在浏览器模式下冒烟过。P5 / P6 的改动里，自定义平台和加密备份对着本机起的 https 假平台实测过（成功 / 已签 / 失败判定、回环地址和 http 模板被拒、备份导进另一个空库后账号能签到、面板里的预览与导入）；添加账号表单、本机客户端导入的扫描入口、老库演示账号的升级在浏览器模式下冒烟过。豆包、有道 LobsterAI、智谱清言三个适配器和豆包的浏览器登录只用本地回放和假的登录窗口测过。P7 的通道层对着真实程序验过四条：wbipc 代发对本机运行中的 WorkBuddy 5.12.3 握手成功并读到签到状态与资源额度（今日已签、连签 75 天、7500 分）；CDP 接管同一个客户端读到同样的数并落了留证截图；页面级 CDP 在本机 Chrome 158 上跑通执行 JS、按文字定位点击、界面变化回读、截图、读 Cookie；界面点击用自建窗口跑通窗口枚举、坐标换算、投递点击、PrintWindow 截图。桌面后端的 PyInstaller 产物重新构建并跑起来验证过（定位配置随包、能力矩阵与通道接口正常）。P8 的网关用真 httpx 配假上游跑通了流式与非流式转发、429 换号、11128 整池冷却、空内容按失败、首字后断流的明确报错；并用真实账号跑通了 WorkBuddy 池：`hy4` 非流式一次（正文 + 思考链 + usage）、流式一次（121 帧到 `[DONE]`），上游没有按请求指纹拦截；P7 的内存扫描也在真客户端上取到了密钥（76 秒命中、keyId 校验通过、DPAPI 缓存），两份本机登录态导入后 HTTP 只读探测均通过；CodeArts 的签名与独立手算的向量逐字节一致；面板「API 网关」页在真浏览器里 16 项冒烟通过（开关保存、Key 只显示一次且库里只有哈希、带 Key 的 models 正常、错 Key 401、用量表与每日图）。P9 的登录态切换在本机只读验证过：WorkBuddy 运行中、登录态是加密信封，探测仍读出明文 uid；Trae 国内/国际、Qoder 国内/国际 IDE 都检出并给出登录态目录；面板「客户端账号」页在真浏览器里渲染通过并截图入库；百度搭子 DuMate 已接入客户端账号页：读 auth.json + .cookie-key 探测当前账号档案（bceAccountId），客户端内已保存的多账号档案可直接切换（只改 activeProfileId 与顶层 cookies），快照只收 auth.json 与 .cookie-key 两个文件。ZCode 智谱桌面端也已接入：credentials.json 整份替换 + config / setting / provider_config / telemetry-state 的键级对齐（只碰这 5 个文件，会话库 cli/db/db.sqlite 与 v2/tasks-index.sqlite 不在任何清单里），身份探测三层降级（project-key-location 键名 → 明文 user_info / JWT → 明确报未确认，不猜），切后三态校验（verified / file_only / unverified）且校验不符自动回滚；客户端在运行时直接 409、不提供强制切换（运行中写登录态会被内存旧值覆盖）——**真实 ZCode 客户端的切号尚未执行**（会打断用户正在跑的会话），只在假 v2 目录上测过。**建档/切换/回滚的写路径没有对真实客户端跑过**（会关闭并重启用户正在用的客户端），只在假客户端目录与假钩子上测过。P10 的浏览器兜底在本机 Edge 上实测通过：启动会话、页面内 fetch 带 Cookie、会话复用、关闭四项全过，假站点（只认浏览器会话的接口）验证登录态随 profile 走。P12 的稳定性收尾：`doctor` 在演示库与真实数据目录上跑通；`probe --all` 对 6 个账号做了只读探测（WorkBuddy 一个 ok、一个 no_session 并已标记过期），顺带发现并修复了"改名后的旧演示账号被真实适配器当成真号"；续期归属接进签到 / 续期 / 网关链路并补了快照回写；Docker 多用户 10 项 API 冒烟和 13 项真实浏览器冒烟全过、重启后数据保留；APK 2.1.0 已重新构建并通过内容校验。记录见 [docs/REAL-WORLD-VERIFICATION.md](docs/REAL-WORLD-VERIFICATION.md)、[docs/DOCKER-VERIFICATION.md](docs/DOCKER-VERIFICATION.md)、[docs/ANDROID-VERIFICATION.md](docs/ANDROID-VERIFICATION.md)。

**已知边界**：APK 已按 2.1.0 重新构建并校验内容（含 P11 面板页与新后端模块），但真机运行仍未验证（当前没有连接设备/模拟器）；Docker 镜像与多用户流程已在 WSL2 实机验证（10 项 API 冒烟、13 项真实浏览器冒烟、重启后数据保留）；桌面安装包只重新构建并验证了后端；macOS/Linux 产物由 CI 生成、本机未跑；各端数据不自动互通（可用口令加密备份或「云端同步（WebDAV / S3）」在设备间搬运备份，不是实时同步）；release APK 使用调试证书签名；macOS 包未做公证。另外几条：真实账号联调情况见 [docs/REAL-WORLD-VERIFICATION.md](docs/REAL-WORLD-VERIFICATION.md)（Trae CN、百度搭子、WorkBuddy 国际版签到成功，Qoder 窗口未开，豆包被平台 710010702 风控拒绝；MiniMax Code 适配器已接入，真实探测通过、今日已签返回 already，领取成功路径待未签到日补验）；WorkBuddy 成长中心的真实写路径还没有可领项可供联调；智谱清言的 token 约 24 小时过期，不自动续期；自定义平台的地址校验挡不住 DNS 重绑定；通道层里 WorkBuddy 的领取写路径（`checkin()`）没有实测（当天已签，只跑过只读的状态查询），内存扫描与 `--inspect` 取密钥、CodeArts 的界面阶梯、界面点击在真实客户端上的坐标都还没实机验证；读进程内存和模拟输入可能被杀软启发式拦截，需要时把 aiControl 加白名单。网关的 Trae / Qoder / CodeArts 三个池没有对真实服务发过对话请求（WorkBuddy 池与百度搭子池已联调），Qoder 的签名有两处按用法还原的推断已在代码注释标注；CodeArts 的 max_tokens 夹取需要模型目录，目录探测没做；选号已实现五种策略（最早过期 / 余额最多 / 轮询 / 加权随机 / P2C），后三种依赖真实账号的消耗画像与冷却恢复，效果仍待更多真实联调验证。登录态切换的写路径除了百度搭子档案切换在假客户端目录上跑通完整六步与回滚外，未对真实客户端验证（避免打断正在用的客户端）；CodeBuddy 的登录态读不出，切换后以客户端界面为准；浏览器兜底只有本地假站点实测，AgentRouter 没有可用账号，豆包工作网页已由浏览器点击通道覆盖；MiniMax Code 已改用签名 HTTP 适配器（可从本机 MiniMax Code 导入登录态），真实探测/续期/幂等通过，领取成功路径待未签到日验证；豆包的 Cookie 解密与切换后校验没做；续期归属已接进签到 / 续期 / 网关链路（客户端正在登录的账号由客户端续期，aiControl 续期后会把新 token 回写 Trae / Qoder 快照）。

### 本机已知环境失败项

有几条用例的成败取决于**跑测试的那台机器**，而不是代码。它们不是被测逻辑的缺陷，写在这里是为了别人看到红色输出时不必重新排查：

- **`tests/test_deploy_template.py::test_install_script_syntax_and_wiring`（Windows + WSL bash）**
  这条用例要求 `bash -n tools/install_systemd.sh` 通过。Windows 上 `shutil.which("bash")` 往往命中 **WSL 的 bash**（`%LOCALAPPDATA%\Microsoft\WindowsApps\bash.EXE`），而 WSL 不认 Windows 路径，反斜杠被吃掉成 `C:codezcode...`，于是 `bash -n` 必然返回 127 并报 `No such file or directory`。
  现在的做法：静态断言（`set -euo pipefail`、`deploy/ai-control.service` 引用、`systemctl` 调用、模板 `@占位符@` 全覆盖）在所有平台照常执行；之后用一次 `bash -c 'test -f "$1"'` 探测这个 bash 能不能看到 Windows 绝对路径——看得到（Git Bash / MSYS2 / 原生 POSIX bash）就**真跑 `bash -n`**，看不到（WSL bash）就 `pytest.skip` 并在 skip 原因里点名具体 bash 路径。
  因此：**Linux / CI 一定会执行 `bash -n`**（`sys.platform` 不是 `win32` 时探测分支根本不进），Windows + WSL bash 显示 1 skipped。不要为了让本机变绿而删掉这条断言，也不要把“文件存在”当作通过条件。
- **`tests/test_autostart.py::test_windows_registry_run_entry_toggle`（Windows 注册表写入被拒）**
  这条用例带 `skipif(not WIN)`，只会在 Windows 上跑；它写 HKCU 下一个临时子键（`Software\aiControl-test-autostart-<pid>`，不碰真实 Run 项）。在受限沙箱 / 非交互会话里写注册表会被拒（`WinError 5 拒绝访问`），单独跑或用普通终端跑能通过。
  因此：CI 的 ubuntu 直接 skip（非 Windows，不会因为它变红）；本机遇到它失败先单独重跑一次再判断。

### 当前已知红（2026-12-29 实测，不是本机环境项）

**0 条。** 2026-12-30 在 dev `d27a803`（含核心只读接口性能护栏与断连用例时序修复）+ 本批签到与积分流水每日对账上前台全量实测（口径=本机 Windows 全量 pytest，`AICTRL_DATA_DIR=C:\code\zcode\aiControl\.worktrees\ledger-recon\backend\tests\.testdata`）：4023 项 = 4020 passed / 2 skipped / 1 failed，711.27 秒（0:11:51），退出码 1；唯一失败为本机沙箱拒写 HKCU 的已知环境项 `test_autostart.py::test_windows_registry_run_entry_toggle`（WinError 5，单跑同样失败，见上「已知红」）；2 skipped 均为本机环境项——`test_deploy_template.py:58`（WSL bash 看不到 Windows 绝对路径，按约定跳过 `bash -n`，静态断言照常执行，Linux/CI 与原生 POSIX bash 照常执行）与 `test_path_expand.py:102`（POSIX 专属用例，Windows 不跑）。除两项环境跳过与本机注册表沙箱失败外，没有产品级固定失败项。

**曾经的一条已知偶发，本批已修（不再需要盯着它）**：`test_task_stream.py::test_disconnect_reported_over_asgi_stops_before_the_next_item`
曾在一次较慢的全量里红过一次（同一棵树复跑绿、单独重复 40+ 次全绿、与 dev 同法跑的基线全量也是 0 红）。机制是运行侧
`task_service.py` 的顺序「先报 running → 错峰等待 → emit.check() 判断断开」，而用例把「running 事件已写出」当成
「该项已在执行中」的同步点：断开若正好落在这两步之间，该项会被当成「还没开始」直接中止（日志落成「成功1 … 已中止」）——
运行侧这样中止是它允许的语义，用例却把它记成了失败。现在用例改成确定性同步，**断言一条没动**：小B 那条 running 分片要等
`run_checkin` 里的 `entered` 置上才写出去（于是「这一条到了连接上」= 「小B 正在执行」），并在写出去的同一刻报
`http.disconnect`（Starlette 的流任务平时堵在取下一条事件上、anyio 的线程调用带 shield，只有刚写完一条分片、正要取下一条的
那个检查点才收得到取消）。三类稳定性跑法全绿：单跑 30 次、8 个 CPU 烤机进程并行 12 次、与 `test_perf_guard.py` 配对跑 10 次；
反向验证（把 `api/tasks.py` 的 `progress()` 改成无视断开继续处理）该用例必红（`ran` 多出小C、日志变成「成功3 共3」），还原后复绿。

本批（`88de83a` 之上）修掉两条曾经自红的用例，都不是产品缺陷：`test_provider_dryrun.py` 的两条接口用例把现场钉在 `2026-12-28 04:30` 却让接口读真实时钟，真实时间一过 `DEFAULT_MAX_AGE_HOURS=48` 就从 `misaligned` 掉成 `billing_log_stale`（`0b1c6f9` 当天绿、两天后自红，单跑也红）——夹具现在把 `provider_dryrun.datetime` 钉在同一个 `NOW`；`test_channels.py` 的 `use_tmp_local_dirs` 只隔离了 `_env_dir`，漏了 Home 下的 `~/.workbuddy{,-ai}/auth`（`local._WB_HOME_AUTH_DIRS` 走 `Path.home()`），本机 2026-12-30 05:35 客户端刷新登录态后凭空多扫出 1 项——夹具现在同时把 `Path.home()` 指到 `tmp_path`。

同一批还修掉账号详情「凭据续期」卡片的一处英文漏翻：该卡片的 reason 整句由 `services/credential_watch.py` 拼中文，`i18n-en.js` 原先只登记了两句客户端托管型，抽查 13 句里 11 句在英文界面仍是中文（含「凭据未到期」）。按整句 / 正则词条补齐 10 条 exact + 10 条 pattern（中文原文一字未改），真句已加进 `test_i18n_audit_scan.py` 的 `AUDITED_RENDERED` 样本，`test_i18n.py` 的 `BACKEND_ORIGIN` 同步登记来源；`index.html` 的 `i18n-en.js?v=` 按内容指纹重算。

`dbf8bfd` 时期记录的 3 条红——`tests/test_api.py::test_tasks_create_run_logs` 与 `tests/test_job_overview.py::test_every_job_has_name_schedule_and_next_run`（内置作业清单写死在断言里，`backup_drill` 没登记）、`tests/test_daily_rollup.py::test_three_blocks_appear_with_conclusions`（日报「凭据告警」结论句把 `{'code': 'relative.expired', 'params': {...}}` 原始字典漏进句子）——都在 `ff81769` 之前修掉了。看到红色时先按上面「本机已知环境失败项」排查环境，再怀疑代码。

## License

[MIT](LICENSE)
