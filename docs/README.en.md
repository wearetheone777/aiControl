<p align="center">
  <img src="desktop-tauri/app-icon/app-icon.png" width="128" alt="aiControl"/>
  <h1 align="center">aiControl · AI Check-in Management Platform</h1>
  <p align="center">
    Visual dashboard + multi-account automated check-in engine<br/>
    Windows / macOS / Linux (Tauri 2) · Android (APK) · Browser
  </p>
</p>

<p align="center">
  <a href="https://github.com/wearetheone777/aiControl/actions/workflows/build.yml"><img src="https://github.com/wearetheone777/aiControl/actions/workflows/build.yml/badge.svg" alt="build"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT"/></a>
  <img src="https://img.shields.io/badge/python-3.10+-blue" alt="python"/>
  <img src="https://img.shields.io/badge/platform-windows%20%7C%20macos%20%7C%20linux%20%7C%20android-lightgrey" alt="platform"/>
</p>

> Badges take effect once you replace `wearetheone777` with your GitHub username; prebuilt installers are available on the [Releases](../../releases) page (pushing a `v*` tag triggers Actions to automatically produce artifacts for all four platforms).

---

A locally resident check-in management console for AI platforms: daily automated check-ins, credit ledger with balance reconciliation, balance trends and to-do lists, cron task orchestration with tiered catch-up runs, the WorkBuddy growth center, credit lottery, anomaly alerts and daily reports (email / Feishu / WeCom / DingTalk / Telegram / PushPlus / ServerChan / Bark / Webhook), plus pluggable adapters reserved for mainstream Chinese AI platforms. Platforms that only expose HTTP endpoints—such as self-hosted check-in sites and New API relay stations—can be integrated by simply filling in a request template in the dashboard; accounts, settings, and custom platforms can be exported as passphrase-encrypted backups and restored when switching machines. Beyond HTTP there are three more channels: taking over the desktop client (CDP), having a running WorkBuddy client send requests on your behalf, and UI clicks; the dashboard automatically hides any entry the current device doesn't support. The account pool can also be exposed as a local API gateway speaking the OpenAI / Anthropic / Codex compatible protocols, ready for direct use by tools like Claude Code and Cline.

**One Python backend runs on all four platforms**—not four rewrites, but the same codebase packaged into a Tauri shell, a Chaquopy APK, and the browser respectively:

| Platform | Form | Description |
|---|---|---|
| Windows / macOS / Linux | Tauri 2 desktop app (~15 MB) | Rust shell spawns the Python backend as a subprocess; the window loads the local dashboard; single instance, resources reclaimed on window close |
| Android | APK (~44 MB, arm64-v8a / x86_64) | [Chaquopy](https://chaquo.com/chaquopy/) bundles CPython 3.12 with all dependencies; persistent foreground service + WorkManager catch-up runs + auto-start on boot |
| Any platform | Browser mode | `./start.sh` / `start.bat`, no shell, automatically sets up the environment and opens the dashboard |

## Screenshots

<table>
  <tr>
    <td><img src="docs/screenshots/dashboard.png" alt="Overview"/></td>
    <td><img src="docs/screenshots/accounts.png" alt="Account details"/></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/credits.png" alt="Credit center"/></td>
    <td><img src="docs/screenshots/tasks.png" alt="Task visualization"/></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/lottery.png" alt="Lottery panel"/></td>
    <td><img src="docs/screenshots/gateway.png" alt="API gateway"/></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/settings.png" alt="Notifications & platforms"/></td>
    <td></td>
  </tr>
</table>

At mobile widths (≤600px) the layout automatically switches to a bottom tab bar; this is what the APK uses:

<img src="docs/screenshots/mobile.png" alt="Mobile" width="400"/>

## Core Features

- **Check-in engine**: layered `probe → checkin → balance`, idempotent via a unique account+date key (re-runs never award duplicate credits), and accounts with expired logins are flagged automatically
- **Credit ledger**: every transaction records the delta along with the platform's real balance; if the balance doesn't match (credits were spent elsewhere), an `adjust` reconciliation entry is added automatically
- **Expiry alerts**: urgent at ≤3 days / warning at ≤7 days (thresholds adjustable in the dashboard); each batch of credits is alerted only once
- **Export & backup**: credit transactions / check-in records / account lists / task run logs can be exported as CSV (UTF-8 BOM, filterable by account, task, and last N days, credentials excluded); passphrase-encrypted cross-machine backups are supported, along with local automatic backups saved daily to `data/backups/` (the most recent ones are retained, with one-click restore from the dashboard); an optional "Cloud sync (WebDAV)" uploads an extra passphrase-encrypted copy to your own WebDAV directory after each daily backup—when switching devices, just enter the same address and sync passphrase to list and restore
- **Credits Center**: Records each platform's real balance once a day (snapshot); the overview and account details show balance trend charts (7 / 14 / 30 days). When a platform doesn't report an expiry date, expiring batches are estimated from that platform's published credit validity rules (Qoder same-day window, MiniMax 30 days, WorkBuddy cleared at month end); estimated entries are always tagged "estimated", and once a platform reports a real expiry date, the platform's value takes precedence. The Credits Center is a multi-account workbench of "platform channel + account list on the left + account details on the right" (after TraeWorkAssistant / CreditDaddy / NextAgentX): filter accounts by platform-channel tabs, search by account name, with the account list highlighting the account name, **platform username (@username)**, platform / #ID / channel, and today's status; once selected, the details pane lets you rename the account, switch its check-in channel (auto / HTTP / client relay / takeover / browser), and view real credits. Demo accounts (mock credentials) never enter the Credits Center, and a real database can clean them up with one click. Baidu Dazi reads `totalPoints - usedPoints` from `quota_overview` directly as the real available credits, and shows all credit packages (type, remaining, expiry date — expiry dates are also synced into the expiring list) plus an item-by-item ledger of consumption / grants over the past N days (`records/usage`, `records/charge`) in the selected account's credit details and the account's "check-in details"; all other platforms go through a unified real-balance entry point (Trae / WorkBuddy / Doubao / CodeArts and others with a balance API read the live balance directly; when it can't be read or the platform has no balance API, that is stated as-is and local records are shown instead). The local ledger carries an account column and can be switched to show only the current account or all accounts. The top of the credits page is a per-platform overview (each platform's account count, total known balance, credit inflow/outflow over the last 30 days, and credits expiring soon; clicking a card shows only that platform's accounts), plus a bar chart of daily credit inflow/outflow over the last 30 days and an expiry calendar for the next 60 days (red ≤ 7 days, orange ≤ 30 days, light shading 31–60 days)
- **Appearance Preferences**: The "Appearance" card on the settings page offers theme colors (default blue / emerald green / amber orange / rose / violet, each adapted for both light and dark themes), interface density (comfortable / compact: tighter content spacing, card padding, and table row heights), and font size (small 94% / standard / large 108%, whole-page proportional scaling); each takes effect immediately on click, is stored in the current browser's localStorage, is applied by an inline script before the first paint (no flash of default values), and does not affect other devices. The same card also toggles the six overview blocks (metric cards / check-in trend / balance trend / to-dos / expiring soon / task bar); these preferences are stored locally as well, with a restore hint shown when everything is hidden. In the same place, a sortable list lets you reorder the six blocks with arrows, and the overview page lays them out in that order
- **Interface Language**: Simplified Chinese / English. Defaults to the browser's language and can be pinned in the settings page's "Appearance → Language" (stored only in the current browser; the whole page reloads after switching). All pages are English-localized (login, navigation and top bar, overview, accounts, credits center, tasks, lottery panel, API gateway, run logs, client accounts, notifications & platforms, users & audit); dynamic long sentences coming from the backend (probe messages, audit details, platform descriptions) and platform / client brand names remain in their original text
- **To-dos**: One to-do card on the overview collects login invalidated, account restricted, today's run didn't succeed, waiting for a make-up run, credits expiring soon, login credentials expiring (including cases where only the renewal token is near expiry), and no notification channel configured; the daily report's "needs attention" uses the same criteria
- **Global Search (Ctrl+K / ⌘K)**: Invoked from the "Search" button at the top of the panel or by keyboard shortcut; a single keyword searches accounts (alias / platform username @username / platform / group / tags), tasks (name / cron / actions), notification records (title / body / event), gateway request logs (pool / model / error code / error message), and task execution logs all at once; results are grouped (up to 5 per group), select with ↑ ↓ and open with Enter — an account opens its check-in details directly, a task execution log opens the execution log directly, and a gateway request jumps to the gateway page with the pool and model filters pre-applied; Esc closes. Backed by `GET /api/search?q=&limit=`, isolated by owner under multi-user, and never includes credential contents
- **Notifications & Alerts**: 14 channels (QQ Mail, Feishu, WeCom group bot, WeCom app, DingTalk, PushPlus, ServerChan, Bark, Telegram, Discord, Slack, ntfy, QQ official bot, custom Webhook), and multiple can be configured at once; the QQ official bot supports group, direct-message, and channel targets, caches app access tokens by validity period, and automatically re-fetches once when a send comes back invalid; a custom Webhook with a signing key computes HMAC-SHA256 over the raw JSON bytes sent, carries `X-AIControl-Timestamp` and `X-AIControl-Signature: sha256=…`, and can also set a minimum send interval per address — when triggered, no notification is dropped and a precise resend is scheduled by the seconds remaining. Login invalidated, account restricted, check-in failure, login credentials expiring soon, and credits expiry can each be toggled per event, with the same account + same event sent at most once per day; one daily report per day (time adjustable, can be turned off; backfilled at the next startup if the machine wasn't on at the scheduled time). Each channel's request format is written to match its public implementation and has been verified only via local replay and a local receiving endpoint. There is also a read-only **inbound callback** `POST /api/inbound/event`: an HMAC-SHA256 signature with a device-level `inbound_secret` (`timestamp + "." + raw bytes`), a ±300-second time window, duplicate-signature dedup, and per-source-IP rate limiting; it doesn't use panel tokens, exposes only the two read-only actions `ping` and `quota_card`, and performs no write operations (only admins can set the secret under multi-user)
- **Desktop Notifications & Tray**: The desktop app has a tray icon (menu: today's check-ins x / y, per-platform status ▸, open panel / check in now / quit; left-click shows the window; Windows and macOS, Linux not yet enabled). The top row of the menu is today's check-in progress, and hovering over the icon shows the same line; "per-platform status" lists one row per platform with signed-in / enabled counts (refreshed every 30 seconds, the numbers matching the overview page's criteria). Closing the window only tucks it into the tray, and background scheduled check-ins keep running; only "Quit" from the tray actually ends things. In the desktop app, events such as check-in failure, login invalidated, and credits expiring soon pop a system notification in addition to the configured notification channels (matching Android; the daily report doesn't pop and follows the event toggles in "Notifications & Platforms"). Notifications are handed from the backend to the Tauri shell to display, and they pop even while the window is tucked away. Actually exercised on a Windows dev machine with a temporary data directory: closing the window tucked it into the tray (a hint notification popped the first time), left-clicking the tray icon showed the window, the menu's "check in now" performed one check-in in the panel, the menu's top today-progress line and per-platform status were verified across three data states (empty database / only disabled accounts / a mix of successes and failures, with the menu updating as the data changed while the shell was open), and quitting from the tray ended both the shell and the backend; macOS / Linux haven't been exercised yet
- **Task Orchestration**: Cron expressions, start/stop, and per-item execution logs; "Run now" on the tasks page shows real-time progress — one result line per account × action, streamed as it completes (sharing the progress dialog with batch check-in), with mid-run stopping supported: the item in flight finishes and nothing after it runs. A single task can combine check-in, patrol make-up check-in, claim task rewards, growth center, lottery, refresh balance, and expiry check. Items blocked by rate limits or network failures are automatically made up on a 5 / 15 / 30 / 60-minute ladder until the same-day cutoff (both adjustable), and make-up runs survive restarts; when a platform publishes an open-window time (e.g., Qoder can only be claimed after 10:05 daily), the make-up runs at the open-window moment with no retries before then; tasks missed because the device slept or was shut down are automatically made up at startup (within 20 hours of the same day), and Android additionally wakes on schedule via WorkManager. "New from template" on the tasks page ships six built-in templates — morning check-in / evening make-up check-in / refresh balance / expiry check / WorkBuddy growth center / keep-alive patrol (a read-only balance re-read every 6 hours) — pick one to create a task (you can swap the account scope along the way; it defaults to the template's own scope), and it stays editable as usual afterwards
- **成长中心**：任务领奖、小程序任务、活动任务、礼包与补偿、Buddy 旅行、Buddy 盲盒、补登卡、连登兑换、开盲盒逐项开关；四项不可逆操作（补登卡、连登兑换、开盲盒、Buddy 盲盒）默认只查询不执行，任务级设置只能比全局设置更保守，且有每账号每日写入请求上限；接口基于公开实现编写，尚未与真实账号进行集成测试
- **抽奖面板**：百度搭子仅嵌入官方“好运充能站”抽奖转盘弹窗（同源代理 `/app/booster`：注入所选百度搭子账号的登录状态并隐藏官方外层页面；官方转盘和抽奖动画保持原样，切换账号时重新加载；后端对只读 API 进行预热并短缓存，首屏加载约 2 秒），后台任务仍可通过 `growth-plan/draw` API 进行（消耗平台次数，不扣除本地积分，赢得的积分自动与余额同步）；对于没有平台侧抽奖 API 的平台，还有本地奖池活动（本地随机抽奖，权重由配置决定）
- **账号视图**：账号页面右上角可在“表格”和“卡片”视图间切换（偏好设置存储在 localStorage 中）；每张卡片显示账号头像、别名、平台 @username、平台及分组/标签、今日签到状态（包括需要浏览器登录时的提示）、今日获取积分、签到前后积分、累计天数和连签、成功/失败次数，以及签到 / 测试 / 凭据 / 详情按钮；搜索、筛选（状态 / 分组 / 标签 / 版本：国内或国际）和多选功能在两种视图下表现一致；账号选中后可进行批量签到 / 测试 / 启用禁用 / 设置分组 / 设置标签 / 删除，批量签到时有实时进度对话框：结果逐个账号流式返回（成功 / 已签到 / 失败原因和获取积分），且可中途停止 (`POST /api/checkins/run-stream`, SSE 推送)；顶部栏的“立即签到”和待办事项中的“前往签到”会打开相同的对话框，运行所有已启用的账号
- **今日签到七态**：账号页面、积分中心的“今日签到”以及批量签到进度对话框将平台的十余种结果码归纳为七种状态 —— **已签到** (ok / already)，**今日未签到**（今日尚未运行），**无可领取**（平台本期无活动 / 无此操作），**限流 N 分钟**（限流；`retry_after` 被转换为剩余分钟数，徽章每 30 秒自动刷新，时间到后变为“限流（可重试）”），**待确认**（客户端点击了按钮但未读取到明确结果；到期后重新检查），**失败**，**Token 无效**；限流和待确认状态的到期时间写入徽章的 `title` 和 API 的 `today_retry_at` 中，任务补跑仍遵循原有的退避机制
- **凭据续期**：具备续期能力的 Token（Trae / Qoder / WorkBuddy / MiniMax 等）不等待 accessToken 过期 —— 自凭据写入或上次续期起，每过 N 天（默认 15 天），后台会主动更换一次新凭据（默认每 N 小时执行一次，可关闭）；新获取的 Token 像往常一样写回账号存储中（Trae / Qoder 还会写回客户端快照）。客户端正在登录的账号不做处理（续期必须由单方负责；同时在两侧轮换会互相失效），失败仅记录在运行日志中，绝不循环重试。两个数值均可在设置页面的“提醒事件”卡片中修改
- **账号回收站**：删除账号是软删除 —— 它会进入回收站并保留 30 天，在此期间可一键恢复（恢复到删除前的启用 / 无效 / 禁用状态）；只有在保留期到期或手动清空回收站时，签到记录和积分历史才会被永久删除；回收站中的账号对所有任务、网关和统计信息均不可见
- **添加账号**：每平台列出了需要填写的凭据字段。Trae、WorkBuddy、Qoder、百度搭子、豆包（豆包工作客户端）和有道 LobsterAI 可以从本地桌面客户端导入登录状态（仅读取客户端文件）；Trae、Qoder、WorkBuddy、百度搭子和豆包支持浏览器登录，登录后凭据自动写入账号；浏览器登录使用每个账号独立的临时配置文件，在成功、取消、超时或窗口关闭后，本地 cookie 配置文件会被删除（安卓应用内登录无后端配置文件，不涉及清理）；在安卓 App 中，“浏览器登录”改为在应用内登录页面 (WebView) 完成，登录后登录状态自动交回后端并进入账号池（APK 构建正常，但尚未在真机上完成过一次）。有道 LobsterAI 的 Token 会在过期前自动续期
- **自定义平台**：一个请求模板（`base_url` 加上三个步骤 `probe` / `checkin` / `balance`，每个步骤定义了 method / path / headers / body 以及成功、已签到和登录过期的匹配条件）描述了一个签到站点；保存后，您可以像内置平台一样添加账号并运行任务。仅允许 https；回环、链路本地、组播和保留地址始终被拒绝，而内网地址是允许的；模板中的 `{field}` 占位符从凭据中获取值，同时也支持 `{today}` / `{date}` / `{ts}` / `{unix}`。如果您不想手动编写：在设置页面的“新建自定义平台”下，您可以导入一个 HAR 文件（浏览器 DevTools 的“Network”面板，“Save as HAR”），它会根据 URL 识别签到 / 余额端点，将凭据替换为占位符，并从响应中检测余额字段 —— 表单填写完成后，您在保存前进行审核；HAR 中的凭据值绝不会进入草稿，文件本身也不会被存储
- **备份与还原**：账号凭据、通知等设置以及自定义平台导出为密码短语加密的 JSON 文件（密码短语通过 PBKDF2 派生密钥，独立于机器本地密钥，因此文件可以在不同机器间移动）。导出前会显示导出预览（将导出多少账号 / 设置 / 自定义平台以及是否包含凭据），确认后才会写入文件；您可以取消勾选“包含账号凭据和通知密钥”，仅导出账号元数据（平台 / 别名 / 状态）、非敏感设置和自定义平台，文件中不保留任何 token / Cookie / webhook URL / 密码。导入前，预览会显示将添加或跳过多少项、本地缺少哪些平台以及备份是否包含凭据；合并模式仅填入本地缺失的内容，而覆盖模式则先清除（还原不含凭据的备份后，账号需要重新输入凭据；在多用户模式下，仅清除当前用户自己的数据）。备份还携带网关密钥（存储仅保留哈希值，按原样导出）、模型路由、网关设置以及子密钥账号白名单（导入时，通过匹配“平台 + 别名”重写账号 ID，不匹配的将被跳过
- **诊断包**：「通知与平台 → 诊断包」一键导出排障用 zip：doctor 自检报告、脱敏配置快照（通知密钥只留是否已设置、邮箱打码、网关 Key 只留元信息）、数据表行数与按平台 × 状态的账号计数、`/healthz` 同源的聚合健康快照；只读不改数据，账号凭据 / 通知密码与 Webhook 地址 / 网关 Key 明文与前缀 / 会话令牌都不进包，多用户模式下仅管理员可导出（`GET /api/diagnostics/export`）
- **运行日志**：「运行日志」页看服务端自己的运行记录——接口 500（带异常栈）、调度器维护作业（通知重发 / 网关测活 / 自动备份）的异常、每次任务运行的一行摘要、网关的意外异常、uvicorn 与 APScheduler 冒出来的告警、服务启动与停止、客户端账号建档 / 切换 / 回滚的结果。日志写在数据目录 `logs/run.log`（2 MB 轮转、留 3 份），写盘之前统一脱敏：令牌、Bearer、敏感键值、Cookie / Authorization 头、PEM 私钥、32 位以上的十六进制与 base64 长串一律换成 `***`，不记请求体与查询串。同一套脱敏也用在其它几个出口：任务执行日志、动作 / 签到记录里平台返回的文字、通知（落库的正文与失败原因、实际发到各渠道的内容）和网关请求日志，都在落库 / 外发之前过一遍——断网时 httpx 的异常文字里带着完整请求地址（查询串里就有令牌），不会再原样进日志、进通知、发到外部渠道。按至少级别 / 时间范围 / 关键词筛选，5 秒自动刷新，可清空（二次确认）；「复制」把当前列表复制成纯文本，「打开目录」在文件管理器里打开 `logs` 文件夹（安卓上没有这个按钮）；多用户下只有管理员能看（`GET` / `DELETE /api/runlog`、`POST /api/runlog/open-folder`）
- **签到通道**：同一个平台的动作可以走 HTTP 接口，也可以走本机客户端——接管客户端界面调它自己的签到接口（CDP）、让运行中的 WorkBuddy 用自己的登录态代发请求（不接触凭据）、或按窗口比例坐标点击。账号可以指定通道，默认自动：有 HTTP 适配器的先走 HTTP，遇到登录失效 / 渠道拦截 / 没填凭据时才按开关回退，冷却和普通失败不回退。每次经客户端的操作都截图留证（保留 7 天），签到记录里能看到走的哪条通道
- **API 网关**：`/gateway/v1` 下四条路由（chat/completions、messages、responses、models），三种入口先归一成一套内部格式再分发到账号池；SSE 流式带空闲 keep-alive，上游断流下发明确的错误事件而不是卡住；选号支持最早过期 / 余额最多 / 轮询 / 加权随机（余额 × 成功率）/ P2C（抽两个比成功率与延迟）五种策略，带余额保留阈值、单账号并发、会话粘连与每请求换号上限；上游 429 按「账号 × 模型」冷却、5xx / 401 / 受限 / 空内容按账号冷却或熔断，同账号的其他模型仍可服务；冷却中的账号按可调间隔（默认 30 分钟）做一次只读测活，登录态恢复了就提前放回账号池并通知（余额耗尽到早上的不测）；主 Key 与子 Key（日请求数、总请求上限、到期时间、账号白名单、模型白名单（支持 `*` 通配）、限定池名）只存哈希，可按来源 IP / CIDR 设白名单；用量按池 / 模型 / 账号 / Key / 日聚合，保留 90 天，Token 用量透视给出各维度的入词 / 出词 / 缓存命中与 P50 / P95，每日趋势可在请求数与出词 tokens 之间切换；`/healthz` 给出不含敏感信息的聚合健康快照。面板「请求日志」每请求一行（时间、池 / 模型、账号、Key、协议、状态、TTFT、耗时、入 / 出 tokens、输出速率 tok/s、错误），可按成功 / 失败、今天 / 7 天 / 30 天 / 全部时间、池与关键字（模型 / 错误码 / 错误信息）筛选并分页，还能按当前筛选导出 CSV（最新在前、最多 1000 条、不含凭据）；「账号池健康」列出网关池每个账号的可用性（可用 / 冷却中 / 忙碌 / 余额不足 / 缺凭据 / 失效 / 受限 / 停用）、余额与保留阈值、账号与逐模型冷却原因及倒计时、下次测活、在途并发、近 7 天成功率 / 平均延迟与最近一次失败原因，每个账号可单独点「测活」（只读 probe，通过就解除账号冷却并通知，失效 / 受限如实标记）或「解除冷却」（清账号与模型冷却、放回池子，确认后执行）。客户端没带会话标识时，按 Key + 用户线索派生当天稳定的 UUID v7 会话 id（同一用户当天落在同一账号，跨天轮换，换 Key 或换用户就不同）；网关设置里可以给每个上游请求追加自定义出站头（比如 `X-Private-Data` 这类"别拿我的对话去训练"的隐私头，带一键预设；不覆盖适配器已经设置的同名头）；每个账号还能点「测模型配额」（F53 补）：逐个模型发一次 `max_tokens=1` 的最小请求（会消耗一点真实额度，先确认），按回包把结论写回同一套模型冷却（可用 / 被限流 / 失效 / 受限 / 没测成），不记用量与质量统计。设置页「DNS 解析（DoH）」打开后，适配器与网关上游的直连请求先用 DoH 把域名解析成 IP 再按 IP 建连（TLS 校验与 Host 头仍是原域名；默认阿里 DNS 的 `https://223.5.5.5/resolve`，可用 `auto / v4 / v6` 选地址族；失败自动回退系统 DNS；绑了出站代理的账号交给代理解析、不改写）
- **按号出站代理**：设置页「出站代理池」支持 HTTP(S) / SOCKS5 代理增删改查、启停、批量导入、出口 IP / 延迟检测和到期提醒；带用户名密码的地址加密保存、接口只回显脱敏地址。账号详情和添加账号时可绑定代理，绑定作用于 HTTP 适配器、API 网关上游和百度搭子官方抽奖代理；未绑定、停用或过期自动直连，客户端窗口 / 浏览器配置通道继续使用各自宿主的网络。完整备份包含代理与账号绑定，不含凭据的备份不导出代理；多用户按 owner 隔离。账号被平台判为受限时，同平台、同一代理出口的其它账号会在网关选号里避让一段时间（「关联冷却」，默认 30 分钟，0 = 关闭，可在代理卡片里改；直连账号不归组，整组一起解除）。
- **国内 / 国际合池**：同一平台的国内版与国际版账号默认混在同一个池里按选号策略挑；网关设置里可改成「先用国内」（国内还有可用账号就不碰国际，国内全冷却 / 失效才回落）或「只走国内」（国际账号根本不进池）；账号池健康表给国际账号标「国际版」，一眼看出这一轮用的是哪边。IPv4 / IPv6 地址族多池还没做
- **Tool-call restoration for reasoning models**: Some reasoning models don't return structured `tool_calls` and instead write the calls into the message body. When the request itself declares `tools`, the gateway recognizes three forms — `<tool_call>{...}</tool_call>` (also accepts `<tool_calls>`), ```tool_call code blocks, and a body that is nothing but a JSON object with a `tool_calls` array — and restores them into standard `tool_calls` / Anthropic `tool_use`; the body keeps only content outside the markers, and the finish reason is changed to `tool_calls`. In streaming, fragments split across chunks are held back and reassembled first; anything unclosed or invalid as JSON is always passed through as-is as body content (better to skip parsing than to swallow content). Requests that don't declare `tools` are left completely untouched.
- **Reasoning effort**: The three entry points express "how deeply you want it to think" through different fields — OpenAI's `reasoning_effort`, the Responses API's `reasoning.effort`, and Anthropic's `thinking.budget_tokens` / `output_config.effort`. The gateway normalizes them all to `none / low / medium / high` (`minimal` folds into low, `xhigh` / `max` fold into high; Anthropic thinking budgets are binned into three tiers: < 8k / < 32k / everything else). At present only the Qoder upstream carries it into the request body (`parameters.reasoning_effort`); Baidu Dazi continues to pass through the caller's OpenAI parameters verbatim; for WorkBuddy / Trae / CodeArts there is no evidence they accept this parameter, and none of them add it by default. Unrecognized values are treated as unspecified and never trigger a 400.
- **Host capability matrix**: `GET /api/capabilities` reports which capabilities this device supports, which clients were detected, and whether the WorkBuddy key is ready; on Android, desktop-only capabilities are hidden entirely. The "Desktop capabilities" card on the settings page provides toggles, key retrieval, a send-on-behalf self-check, and UI click calibration.
- **Credential security**: Account credentials and notification keys are stored encrypted with Fernet; on Windows, the key file (`data/.secret.key`) is additionally wrapped with the current Windows user's DPAPI (legacy plaintext key files are still read and automatically migrated to the DPAPI-wrapped form; when switching Windows users or machines, DPAPI can no longer decrypt them — you must supply the original key or restore from a passphrase backup); on Linux / Android / macOS it remains a plaintext key file; the local API carries a random token, so other processes on the same machine cannot access it; operations such as reading client process memory or launching a client with `--inspect` are never performed automatically by default — each one requires confirmation in the panel.

## Quick Start

### Desktop App

```bash
python tools/setup_desktop.py --install    # One-time: Rust toolchain + checks for MSVC / WebView2
python tools/build_desktop.py              # Dev build (backend uses the repo venv; code changes take effect immediately)
python tools/build_desktop.py --bundle     # Build installers → dist/aiControl_*-setup.exe / .dmg / .deb / .AppImage
python tools/verify_desktop.py --exe <installed exe>   # Post-install self-check
```

### Android APK

```bash
python tools/setup_android.py    # One-time: installs JDK 17 / Android SDK / Gradle into .toolchain/, leaving the system environment untouched
python tools/build_apk.py        # → dist/aiControl-<version>-release.apk (auto-syncs sources + verifies artifacts)
adb install -r dist/aiControl-2.1.0-release.apk
```

Requires Android 8.0+. The build script syncs `backend/app` and `frontend/dist` into the project and verifies the APK contents (Python runtime / backend modules / cryptography native extension / panel files).

### Browser Mode

```bash
./start.sh          # On Windows double-click start.bat; on macOS double-click start.command
```

The first run automatically creates `backend/.venv` and installs dependencies, then opens **http://127.0.0.1:8123**. Options: `--port` (auto-increments when taken), `--data-dir`, `--tz`, `--no-browser`.

The first launch automatically creates the database and seeds 2 default tasks and 1 demo draw (`ima daily draw`); sample accounts are no longer auto-inserted (`SAMPLES` in `seed.py` is empty) — to try it out, manually add accounts with mock credentials in the panel.

### Server / NAS Deployment (Multi-User)

The same backend can be deployed on a server or NAS for multiple users, with data isolated per user:

```bash
docker compose up -d                                  # Default multi-user mode; initialize the admin on first visit
AICTRL_SETUP_TOKEN=<random-string> docker compose up -d        # Optional: this token must be provided at initialization
AICTRL_AUTH=single AICTRL_TOKEN=<random-string> docker compose up -d   # Single-user without login (token must be set)
# Open http://<host>:8123 in a browser; multi-user mode will ask you to initialize an admin on first visit;
# afterwards, create users / toggle registration / view audit logs on the "Users & Audit" page.
```

Data lands on the host at `./data` (SQLite + keys) and survives container rebuilds. Linux servers / NAS can also skip Docker and install directly as a systemd service:

```bash
sudo bash tools/install_systemd.sh                 # Installs to /opt/aiControl by default, listening on 127.0.0.1:8123
sudo bash tools/install_systemd.sh --dir /srv/aicontrol --data-dir /srv/aicontrol-data --port 9000
```
The script creates a system user `aicontrol`, syncs the code, builds a venv and installs dependencies, and generates `/etc/systemd/system/ai-control.service` from the [deploy/ai-control.service](deploy/ai-control.service) template (paths / ports / the data directory are written into the unit file, along with `ProtectSystem=full`, `NoNewPrivileges=true`, and a 30-second graceful shutdown); secret-type environment variables (such as `AICTRL_SETUP_TOKEN`) go into `/etc/ai-control.env`, not into the unit file. The default is `AICTRL_AUTH=multi`, with the admin initialized on first visit; external access likewise needs a TLS reverse proxy in front, and logs go to journald (`journalctl -u ai-control -f`). In multi-user mode, each user only sees their own accounts, transaction history, tasks, notification settings, and gateway Key; the admin sees everything. Host-level capabilities (client accounts, local import, browser login, screenshots/UI clicks) are admin-only in multi-user mode; regular users use HTTP / credential mode. When deleting a user, you can choose to keep their business data, transfer it to other users, or wipe it; retained orphan data can later be transferred or wiped again on the "Users & Audit" page; once the admin enables open registration, a sign-up entry appears on the login page, and a successful registration logs the user in directly; users can change their own password from the top-right corner, which invalidates all old sessions; audit logs support filtering by user/action and pagination. Scheduled tasks, daily reports, and gateway requests all execute under the resource owner: user A's tasks never touch user B's accounts, and user A's gateway Key only operates on A's own accounts. Session tokens are stored as hashes only and expire after 7 days by default; passwords are hashed with scrypt, and consecutive failed logins trigger rate limiting and lockout. The container only listens on plain-text HTTP; external access requires your own TLS reverse proxy; in single-user mode, when listening on a non-loopback address without `AICTRL_TOKEN` set, the service refuses to start.

Desktop and APK builds stay single-user (zero setup, no login page); `AICTRL_AUTH=multi` only affects the server side.

## Notification Configuration

On the "Notifications & Platforms" page, fill in the form per channel and save (this is the only way to configure on Android); you can configure multiple channels at once, and alerts and daily reports are sent to every configured channel:

| Channel | Fields to fill in | Notes |
|---|---|---|
| QQ Mail | Sender account, authorization code, SMTP server, port, recipients (optional) | HTML email; the authorization code is generated after enabling the SMTP service under Mail Settings → Accounts — it is not the login password |
| Feishu bot | Webhook URL, signing secret (optional) | Group Settings → Group Bots → Custom Bot; sends card messages |
| WeCom | Webhook URL or key | The bot added in a group chat; sends Markdown messages |
| DingTalk group bot | access_token, signing secret (optional) | When "Sign" is selected in the security settings, fill in the signing secret |
| PushPlus | token | Receive messages in WeChat |
| ServerChan | SendKey | Receive messages in WeChat; ServerChan Turbo or ServerChan³ |
| Bark | Push URL or device_key, group (optional) | iPhone notifications; the group name is written into the push's `group` field, and if left empty aiControl is used |
| Telegram | Bot Token, Chat ID, API domain (optional), proxy (optional) | On networks in mainland China you generally need to fill in a proxy or an API domain of your own reverse proxy |
| WeCom app | CorpID, AgentId, app Secret, recipients (optional, defaults to @all) | The message API of a self-built app; the access_token is cached until near expiry, and when invalid it is re-fetched automatically and the message resent once |
| Discord | Webhook URL | The webhook from a channel; sends embed messages |
| Slack | Incoming Webhook URL | Sends plain-text messages |
| ntfy | Push URL (ntfy.sh/topic or self-hosted), Token (optional) | Receive messages in the ntfy app on your phone |
| Custom webhook | URL, Bearer Token (optional) | POSTs a JSON payload (`source` / `event` / `level` / `title` / `text` / `lines` / `time`); a 2xx response counts as success |
| Official QQ bot | AppID, AppSecret, target type (group / user / channel), target ID | From the bot page on the QQ Open Platform; AppID + AppSecret are exchanged for an access token and cached, and when it expires the cache is cleared and retried once; targets support groups / direct chats / channels |

Each channel has a "Send Test". Send results and failure reasons are recorded in the "Notification Log"; unconfigured channels are logged as "Skipped"; transient failures (timeouts / 5xx) are automatically retried once, and if they still fail they are logged as "Failed", with a resend automatically scheduled for 5 minutes later (up to 2 times; 4xx configuration-type errors are not scheduled, and success moves straight to "Sent"); on the panel you can also click "Resend" at any time to send that record again through its original channel.

Alerts are toggled per event: points about to expire, failed check-ins, login invalidation, account restricted, login credentials about to expire, and the daily report. Quiet in normal operation — events like rate limiting or network outage, which will be picked up automatically by a catch-up run, are not reported; an alert only fires if, after that day's catch-up run ends, it still hasn't succeeded; for login credentials, only those that cannot be auto-renewed trigger a reminder. The daily report defaults to 21:30 and covers that day's check-in status, today's points and balances, point inflow/outflow over the last 7 days (earned / spent / net), the account with the longest check-in streak and its length in days, items needing attention, points about to expire, Growth Center gains, and the time of the next task (or pending catch-up run); "View Today's Report" only previews, while "Send Now" sends one immediately.

Keys are stored in the database encrypted with Fernet, and the UI only echoes back "Set". Desktop/browser mode can also configure mail and Feishu via environment variables (items saved in the panel take precedence):

```bash
AICTRL_SMTP_USER=your-QQ-number@qq.com  AICTRL_SMTP_PASSWORD=mail-authorization-code   # not the login password
AICTRL_MAIL_TO=recipient@qq.com
AICTRL_FEISHU_WEBHOOK=https://open.feishu.cn/open-apis/bot/v2/hook/xxx
AICTRL_FEISHU_SECRET=signing-secret            # optional
AICTRL_EXPIRE_CRITICAL_DAYS=3  AICTRL_EXPIRE_WARN_DAYS=7
AICTRL_TZ=Asia/Shanghai  AICTRL_DRY_RUN=0  AICTRL_TOKEN=random-string
AICTRL_ALLOWED_HOSTS=panel.example.com,panel.example.com:8443   # optional: restrict the Host header (guards against DNS rebinding); leave empty for no restriction
```

Environment variables only cover mail and Feishu; all other channels are configured in the panel.

## Platform Adapters

38 mainstream Chinese AI platforms are registered, displayed in the panel grouped by tier; **15 of them are wired to real APIs**, while the rest go through the MockAdapter to demo the full pipeline:
- **Integrated (15)**: Trae CN, WorkBuddy (domestic and international editions), Qoder (domestic / international), Baidu Dazi, Doubao, Youdao LobsterAI, Zhipu Qingyan, MiniMax (Code daily check-in via a signed HTTP API; login state can be imported from the local MiniMax Code client), CodeArts (Huawei Cloud CodeArts: event check-in signed with AK/SK + points statistics; can also go through the client channel), ModelScope (read-only: Moli balance and grant/spend history, cookie auth; Moli is granted automatically each day on login and there is no claimable check-in endpoint — no real Cookie, endpoints replayed from public implementations), Miaoshou CatPaw (read-only: available Credits and plan edition (Trial / Pro), `X-Auth-Token` desktop gateway; no check-in endpoint — no real token, endpoints replayed from public implementations, only 401 verified anonymously), QwenWork (read-only: points balance and plan from account-context, Bearer token + `X-QwenWork-*` client headers; no check-in endpoint — no real token, the domestic endpoint returned 401 in anonymous verification, the international gateway is unreachable from this machine), mirasim (read-only: user profile from `auth.mirasim.ai` + personal quota from `relay.mirasim.ai` (expires per grant; the API unit is "fen" (cents), ÷100); no check-in endpoint — both domains unreachable from this machine, endpoints replayed from public implementations), iFlytek Loomy (points summary (permanent points + daily bonus points) + daily check-in (`POST daily-check-in`, +daily points; prompts you to claim manually in the client when security verification kicks in); `token` + `X-Loomy-Client` headers, fake token verified anonymously at 401 / code 100002), ZCode Zhipu CLI (read-only: BigModel Coding Plan window quota (prompt count / usage duration) or z.ai balance (Token packs, by expiry); no check-in; event redemption requires human verification and isn't integrated — `token` credential, fake token verified anonymously at 401) — check-in endpoints are written from public implementations. For real-account integration progress, see [docs/REAL-WORLD-VERIFICATION.md](docs/REAL-WORLD-VERIFICATION.md): Trae CN, Baidu Dazi, and WorkBuddy International have had real check-in successes; Qoder passed real read-only verification, and a real claim found the 10:00 window not yet open (`cooldown/not_open`); Doubao passed real read-only verification, with its check-in rejected by platform risk control (`710010702`). Zhipu Qingyan's token expires in about 24 hours and does not auto-renew; Youdao LobsterAI only reports the check-in result and does not record balances; MiniMax Code passed real probing (a day already checked in returns "already"), with the successful-claim path still awaiting verification on a not-yet-checked-in day; CodeArts real-account integration is still pending (endpoints cross-checked against public implementations and signature vectors); ModelScope has only had anonymous endpoint verification (fake cookie → 401)
- **Requires browser / GUI (4)**: ima, TeleAgent, AS Studio, AutoClaw
- **Pending verification (15)**: Coze, iFlytek Spark, Metaso AI, Tiangong, Baichuan, 360 Brain, Zhihu Direct Answer, Quark, Hailuo AI, Kling, Dreamina, Midjourney, ChatGPT, Claude, Gemini — no reliable implementations found
- **No check-in mechanism (4)**: ERNIE Bot, Kimi, Tongyi Qianwen, Tencent Yuanbao (check-in exists only in the mobile app)

### Custom Platforms

Platforms that offer nothing but HTTP APIs — self-hosted check-in sites, New API relay stations, and the like — need no code: create a new entry under "Custom Platforms" on the "Notifications & Platforms" page and fill in a request template.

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

- Declare the credential fields an account needs to fill in under the platform's `fields` (e.g. `[{"key": "token", "label": "令牌", "secret": true}]`); `{token}` in the template then takes its value from the credentials. Also available: `{today}` / `{date}` (today's date), `{ts}`, `{unix}` (second-level timestamp)
- Only some of the steps need to be given: a platform without `checkin` is read-only for the balance, and when `probe` is missing, `balance` is used in its place
- Each match condition is `{"path", "op", "value"}`; `op` supports `eq / ne / in / gt / lt / exists / truthy / contains`. If the API call goes through but matches neither the success nor the already-checked-in set, it is recorded as a failure, with the platform's response included in the reason
- When `points` is omitted, the balance is auto-detected in the response by common field names (`quota`, `balance`, `points`, `credits`, `left_score`, etc.); after saving, click "Test" to check that the detected number is right ("Test" only queries, it never checks in)
- Address restrictions: only https is allowed; hostnames that resolve to loopback, link-local, multicast, or reserved ranges are rejected outright, while intranet addresses are allowed (self-hosted gateways are often on a LAN). Validation resolves "at check time", which cannot stop DNS rebinding — for airtight isolation, rely on an outbound firewall

### Check-in Channels

For accounts where HTTP doesn't work, the check-in can instead be completed by the local client. The three channels each have their own scope:

| Channel | Whose login state | Applies to | Prerequisite |
|---|---|---|---|
| HTTP API | Credentials saved in the account store | Platforms with a real adapter (default) | Valid credentials |
| Client relay | The account currently logged into the client | WorkBuddy: blocked by the channel (11-128), credentials invalid, or no credentials filled in | The WorkBuddy client is running |
| Client takeover (CDP) | The account currently logged into the client | WorkBuddy (calls the UI's internal API), CodeArts (clicks the UI); platforms without an HTTP API | The client can be started with a debug port |
| UI clicking | The account currently logged into the client | UIs without a debug port, native dialogs | Windows + unlocked desktop |

The channel can be set individually in the account details. Under "Notifications & Platforms → Desktop capabilities" there are two switches: whether to fall back to the local client when HTTP doesn't go through (off by default),
and whether to automatically restart the client when it has no debug port open (off by default — restarting interrupts a client that's in use). Accounts checked in through the client use whichever account is currently logged into that client;
anything that can be verified against the configuration is verified, and anything that can't is spelled out in the result.
How each client is to be operated is defined in `backend/app/channels/specs/<key>.json` (the executable's location, process name, debug port, which page to select, readiness criteria, and what each action calls within the page). After a client update, you can drop a same-named JSON into `channel-clients/` under the data directory to override it, no repackaging needed. The encrypted login state used by WorkBuddy 5.6.2 and later requires first obtaining the key embedded in the client (via a memory scan or `--inspect`; it only runs after you click to confirm on the panel, and once obtained it is cached locally, encrypted with DPAPI), after which "Import from local client" can read it directly.

### API Gateway

Exposes the quota in the account pools to other local AI tools over compatible protocols. Disabled by default; after enabling it on the "API Gateway" page, set the Base URL in your tool to the `http://127.0.0.1:<port>/gateway` shown on the panel, and write the model name as `pool/model` (e.g. `workbuddy/glm-5`) to pick which pool to route through.

- Three protocol entry points: OpenAI `chat/completions`, Anthropic `messages` (including `count_tokens`), and Codex `responses`; the entry points differ, but internally there is only one message format, with each endpoint rendering its own output on the way out
- Five upstreams: WorkBuddy, Trae, Qoder, CodeArts, and Baidu Dazi; request rewriting and signing are written to match the publicly documented implementations (WorkBuddy forces streaming and carries the three session headers; Trae uses `x-ide-token` and client fingerprint headers; Qoder uses the encode-then-sign `Bearer COSY.<payload>.<md5>`; CodeArts signs every request with `SDK-HMAC-SHA256`; Baidu Dazi exchanges the account's web / desktop Cookie for an app token and then calls `dumate-svc.baidu.com/gateway/apis/v1`, with model names such as `badazi/model-text`, `badazi/glm-53`, `badazi/deepseek-v4-pro`, `badazi/kimi-k31` — see `/v1/models` for the full list; on a 401 the token is refreshed automatically and the same account retried once)
- Account selection and protection: earliest-expiry-first by default, switchable to most remaining balance, round-robin, weighted random, or P2C; the latter two pick accounts based on a usage profile of the last 7 days (success rate, average latency), with cold start counted as a success rate of 1.0; accounts below the reserve-balance threshold are excluded; per-account concurrency defaults to 1 (when all are busy, the account with the fewest in-flight requests is used as a degraded fallback); the same session sticks to one account for a few minutes; a request switches accounts at most 3 times, and **once the first token has been sent out, no more account switching**
- Error handling: on 401, switch accounts and mark the account as logged out; on 429, cool down per `Retry-After` (clamped between 60 seconds and 7 days); three consecutive 5xx responses trip the circuit breaker, starting at 30 minutes, doubling each time, capped at 6 hours; 403 / 11140 marks the account as restricted; an exhausted balance cools the account down until the early hours of the next day; an upstream 200 with no content at all is treated as a failure and raises an alert
- `11128` is a limitation the gateway cannot work around: the upstream blocks unofficial clients by request fingerprint, and neither switching accounts nor switching models makes any difference. When aiControl receives it, it stops immediately, puts that pool into a 10-minute cooldown, raises an alert, and returns the upstream's original message to the caller; **the gateway does not rewrite requests to bypass this check**, and per the platform's own statement, repeatedly triggering it may lead to the account being banned
- Keys: the master Key is unrestricted; sub-Keys can set a daily request count, total request cap, expiry time, account whitelist, model whitelist (supports `*` wildcards), and pool restrictions; the plaintext is shown only once, when generated, and only a SHA-256 hash is stored in the database. The gateway settings also support a source IP / CIDR whitelist. Once the listen address is changed away from loopback, at least one enabled Key is required

The WorkBuddy pool and the Baidu Dazi pool **have both passed integration testing with real accounts** (each tested in both non-streaming and streaming modes; for Baidu Dazi, the desktop client Cookie of local account #11 was exchanged for a token and two conversations were completed through the gateway, with usage recorded to the database as expected); the Trae / Qoder / CodeArts pools **have never sent a request to the real services**. The forwarding pipeline was tested end to end with real httpx against a fake upstream; see the "Development" section.

### Backup and Migration

"Backup and Migration" sits at the bottom of the "Notifications & Platforms" page: enter a passphrase to export account credentials, notification settings, and custom platforms (a single JSON file). To restore, select the backup file, click "Preview contents" first to see how many items will be added or skipped, then choose "Only add what's missing locally" (default) or "Overwrite restore" (clears everything first) to import. The passphrase is only used to derive a key (PBKDF2); the file contains neither the passphrase itself nor anything tied to the local `.secret.key`, so the backup can be moved to another machine and restored there; if the passphrase is forgotten, the backup cannot be opened. When the data directory has been carried over from another machine, some credentials cannot be decrypted locally; those accounts are still exported, but the export, preview, and import results all note that the credentials must be re-entered after restoration.

**Cloud sync (WebDAV)**: the passphrase-encrypted backup above can also be placed into your own WebDAV directory, so when switching devices you can list it from the cloud and restore directly. In the "Cloud Sync (WebDAV)" card on the settings page, fill in the address and the sync passphrase and turn it on; afterwards, one copy is synced after each daily automatic backup. Scheduled sync follows the automatic backup schedule above. It only reads and writes its own uploaded `aicontrol-sync-*.json` files; other files in the directory are neither read nor deleted. In multi-user mode, only administrators can use this. The WebDAV services of real cloud drives / NAS devices have not been integration-tested yet.

To integrate a built-in platform:

1. Create a new class under `backend/app/adapters/` that inherits `BaseAdapter` and implements `probe/checkin/balance` (optionally `claim/reconcile/growth/lottery`)
2. Register it in `REAL_ADAPTERS` in `factory.py`; unregistered platforms get `UnimplementedAdapter`, and sample credentials are handled by `MockAdapter`
3. Add the account from the panel (credentials entered by hand, imported from a local client, or browser login; credentials are encrypted automatically)
4. Write unit tests using local replay (`tests/test_adapters.py`), and add the platform entry and description in `registry.py`

Pure-Python adapters can be bundled into the APK without touching the Android project. The mechanism research drew on these open-source projects:

| Project | Mechanisms borrowed |
|---|---|
| `l-da-da/credit-board` (MIT) | probe→checkin→claim→balance layering, capability flags |
| `BorisSun0424-boop/zaoba` (MIT) | main-run + make-up-run scheduling, dry-run, login state persistence; Zhipu Qingyan's check-in API and `X-Sign` local signing algorithm |
| `best2207/doubao-checkin` (MIT) | client envelope parameters for Doubao's activity API, check-in flow and result codes |
| `L0NE-6/LobsterAI-AutoCheckin` (MIT) | Youdao LobsterAI's check-in flow, refreshToken renewal, and the location of the desktop login state store |
| `Minatoxiaohu/agent-auto-signin` | pure HTTP adapter, idempotent responses |
| `luoleiyong/TraeAutoCheckin` | Trae credential/token refresh, multi-account |
| `baidang201/agent-checkin-automation` | read-only probe→idempotent write→no retry on failure |
| `Sitoi/dailycheckin` (MIT) | message formats and success detection for Feishu / WeCom / DingTalk / PushPlus / ServerChan / Bark / Telegram |
For each project's license, copyright notice, and exactly what was used, see [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md); the license of `Minatoxiaohu/agent-auto-signin` was not verified—only facts such as API paths were adopted.

## Architecture

```
aiControl/
├── backend/                  # the sole backend (pure Python, no compiled dependencies)
│   ├── app/                  #   Starlette + stdlib sqlite3 + APScheduler
│   │   ├── adapters/         #   platform adapter layer (pluggable)
│   │   ├── channels/         #   channel layer: CDP takeover / UI clicks / process secrets / local RPC / screenshot evidence
│   │   ├── gateway/          #   OpenAI / Anthropic / Codex-compatible gateway: routing, account selection, Key, usage, four upstreams
│   │   ├── switcher/         #   login-state switching: snapshot store, client locator config, six-step flow, identity probing & token write-back
│   │   ├── services/         #   check-in / points / expiry / notifications / scheduling / settings / custom platforms / backup / channel selection
│   │   └── api/              #   REST routes
│   ├── desktop_main.py       #   desktop entry point (Tauri shell subprocess, AIC_READY protocol)
│   └── tests/                #   3683 tests (measured 2026-12-29)
├── frontend/dist/            # zero-build vanilla JS panel (desktop/mobile adaptive)
├── desktop-tauri/src-tauri/  # Tauri 2 shell: Rust manages the backend process + windows + NSIS
├── android/                  # Gradle + Chaquopy shell: foreground service + WebView + WorkManager
├── tools/                    # setup/build/verify scripts (one set each for Android and desktop)
├── extension/                # Chrome MV3 extension: one-click import of the current site's Cookie / Token into the local panel (F105)
└── .github/workflows/        # Actions: APK + NSIS + dmg + deb/AppImage artifacts for four platforms
```

Why the backend doesn't use FastAPI/SQLAlchemy: Chaquopy's package repository on the Android side has no wheels for pydantic-core (a Rust extension) or SQLAlchemy—only pure Python + the stdlib sqlite3 gets a single codebase into the APK.

## CI / Releases

Pushing a `v*` tag (or a manual Dispatch) triggers [`.github/workflows/build.yml`](.github/workflows/build.yml): android (ubuntu + Chaquopy) and the desktop three-platform matrix build in parallel, with artifacts attached to the GitHub Release. The local toolchain (`.toolchain/`, about 1.6 GB) is installed only when local packaging is needed.

## Development

```bash
cd backend && python -m pip install -r requirements.txt
python -m app.cli doctor      # runtime environment self-check: data directory / secrets / database / credentials / host / notifications / jobs / gateway; on macOS also checks Keychain configuration and read access to protected directories
python -m app.tools.health_report --days 7        # one-shot health report as Markdown: credentials / check-ins / ledger / expiry / jobs / notifications (--json adds the structure, --lang en prints English)
python -m app.tools.daily_report --at 2026-12-29T21:30   # daily report as Markdown: check-ins / points / todos + yesterday's three conclusion blocks
python -m app.tools.backup_drill <backup-file>    # backup restore drill: verify the manifest and reconcile inside a temp database (--manifest-only checks structure only)
curl -s http://127.0.0.1:8123/api/health          # liveness probe -> {"ok":true,"service":"aiControl"}; the aggregate health snapshot is at /healthz
python -m pytest tests -q     # 3683 tests (full pytest on dev dbf8bfd, measured 2026-12-29: 3679 passed / 3 failed / 1 skipped in 615s; the 1 skip is the local WSL-bash environment case in test_deploy_template.py:58, the 3 failures are known reds — two hardcoded built-in job-list assertions that do not know `backup_drill`, plus the daily-rollup conclusion test leaking a raw dict; see "Current known reds" in the Chinese README): browser extension (MV3 session import core / manifest) / Baidu Dazi QR-code login (Passport QR flow, no browser opened) / Qoder PAT exchange for job token/ Doubao / AS Studio / AutoClaw client locator config (live runs against simulated pages) / HTTPDNS (DoH) resolution switching (direct upstream connections established from resolved IPs, SNI / Host preserved; off by default) / Loomy invitation-code read-only API (backend) / ModelScope read-only quota (balance / grant & consumption ledger / no check-in API) / Miaoshou Cat
                              # Custom platform templates and address restrictions / Backup export preview and import / Doubao·LobsterAI·Zhipu Qingyan replay /
                              # Account recycle bin (soft delete / restore / expiry cleanup) / Gateway cooldown auto liveness check / 5-minute async notification retry / Gateway request logs and account pool health / Global search / Diagnostic bundle / Backup export preview and credential-free backup / Daily report enhancements / Gateway account liveness check and cooldown release / systemd deployment template / Host detection / File permission diagnostics / Storage usage and cleanup /
                              # CDP page clients and takeover flow / WorkBuddy envelope and wbipc / Channel selection and fallback / Desktop capability interface /
                              # Gateway normalization and three egress types / Request construction and signing for the four upstreams / Account selection and cooldown circuit breaking / Keys and quotas / Usage /
                              # Login-state snapshot rotation and rollback chain / Six-step switching and accidental-overwrite guard / Trae envelope re-encryption / Cross-machine snapshot rejection /
                              # Browser session launch and in-page requests / Trigger detection and channel fallback / Browser login interface
python ../tools/verify_channels.py all
                              # Local channel self-check: real browser running CDP (execute JS / click by text / screenshots), browser fallback (in-page fetch with cookies / session reuse),
                              # self-created window running UI clicks, listing detected clients and key status, envelope encrypt/decrypt round trip. Does not launch AI clients or read their memory
python ../tools/verify_client_specs.py
                              # F03 locator config verification: static validation of 5 configs + headless browser live runs on mock pages
                              # Doubao popup check-in / AS Studio account-menu balance / AutoClaw points popup (16/16)
python ../tools/verify_dumate_qr.py
                              # F02 Baidu Dazi QR-code login smoke test: fake QR-scan-flow backend + headless browser running entry / QR code / auto account creation (11/11)
python ../tools/verify_extension.py
                              # F105 browser extension smoke test: fake panel + chrome stub running four-site import / disabling on unsupported sites / token write-back (9/9)
python -m app.cli probe --all  # Read-only probe + balance for all enabled accounts (no check-ins, no bookkeeping)
python ../tools/verify_panel.py --url http://127.0.0.1:8123 --username admin --password ...
                              # Real browser (headless Chrome/Edge) logs into the panel and runs a page-by-page smoke test
python ../tools/verify_docker.py --base-url http://127.0.0.1:8123
                              # Multi-user server smoke test: initialization / login / user isolation / registration / password change / audit
python ../tools/verify_p0.py
python ../tools/verify_p1.py
python ../tools/verify_p14.py
python ../tools/verify_multi_settings.py
python ../tools/verify_quota_card.py
python ../tools/verify_inbound.py
python ../tools/verify_quota_probe.py
python ../tools/verify_invites.py
python ../tools/verify_autostart.py
python ../tools/verify_httpdns.py
                              # Local smoke regression: verify_p0 12 checks / verify_p1 30 checks / verify_p14 17 checks / verify_multi_settings 18 checks / verify_quota_card 15 checks / verify_inbound 15 checks / verify_quota_probe 14 checks / verify_invites 14 checks / verify_autostart 12 checks / verify_httpdns 17 checks
```
Verified by testing (Windows 11): desktop end-to-end (shell → backend → window → token 401 → 1-second reclaim after force-kill → single-instance forwarding), NSIS silent installation, APK build and content verification, all seven dashboard pages rendered at desktop 1280px / mobile 390px, notification config save / validate / clear, port-conflict fallthrough to the next port, and startup catch-up runs. Changes after P2 / P3 / P4 (task orchestration, Growth Center settings, 9 notification channels, daily report preview and sending, alert triggering with same-day deduplication, balance snapshots and trend charts, todo list, points-expiry estimation) were only smoke-tested in browser mode with local replay and demo accounts. Of the P5 / P6 changes, custom platforms and encrypted backups were tested live against a locally hosted fake HTTPS platform (success / already-checked-in / failure determination, loopback addresses and http templates rejected, account able to check in after a backup was imported into another empty database, preview and import in the dashboard); the add-account form, the scan entry for local client import, and the upgrade of demo accounts in an old database were smoke-tested in browser mode. The three adapters for Doubao, Youdao LobsterAI, and Zhipu Qingyan, plus Doubao's browser login, were tested only with local replay and a fake login window. Four items in P7's channel layer were verified against real programs: wbipc proxy forwarding completed a handshake with the locally running WorkBuddy 5.12.3 and read check-in status and resource quota (checked in today, 75-day streak, 7500 points); CDP takeover of the same client read the same data and saved evidence screenshots; page-level CDP ran on local Chrome 158 for executing JS, locating and clicking by text, reading back UI changes, taking screenshots, and reading cookies; and UI clicking was verified end-to-end with a self-built window covering window enumeration, coordinate conversion, click delivery, and PrintWindow screenshots. The desktop backend's PyInstaller artifact was rebuilt and run to verify it (location config ships with the package; capability matrix and channel interface work normally). P8's gateway was exercised with real httpx against a fake upstream: streaming and non-streaming forwarding, 429 account rotation, pool-wide cooldown on 11128, empty content treated as failure, and a clear error when the stream cuts off after the first token; the WorkBuddy pool was also exercised with a real account — one non-streaming `hy4` call (body + reasoning chain + usage) and one streaming call (121 frames up to `[DONE]`), with the upstream not blocking on request fingerprints. P7's memory scan also retrieved keys from the real client (hit in 76 seconds, keyId validation passed, DPAPI cache), and after importing two local login states, HTTP read-only probes both passed; CodeArts's signature matched an independently hand-calculated vector byte for byte; and the dashboard's "API Gateway" page passed 16 smoke items in a real browser (toggle save, the Key shown only once with only a hash stored in the database, models with a Key working, 401 on a wrong Key, usage table and daily chart). P9's login-state switching was verified read-only locally: with WorkBuddy running and its login state inside an encrypted envelope, the probe still read out the plaintext uid; Trae CN/International and Qoder CN/International IDEs were all detected, with their login-state directories reported; and the dashboard's "Client Accounts" page rendered successfully in a real browser with screenshots archived. Baidu Dazi (DuMate) is now integrated into the Client Accounts page: it reads auth.json + .cookie-key to probe the current account profile (bceAccountId); multiple profiles already saved inside the client can be switched directly (only activeProfileId and the top-level cookies are changed); the snapshot collects only the two files auth.json and .cookie-key. **The write paths for profile creation / switching / rollback have not been run against the real client** (that would close and restart the client the user is actively using); they were tested only against fake client directories and fake hooks. P10's browser fallback passed live testing on local Edge: all four items — session launch, in-page fetch with cookies, session reuse, and close — passed, and a fake site (an endpoint that only accepts browser sessions) verified that the login state follows the profile. P12's stability wrap-up: `doctor` ran cleanly on both the demo database and the real data directory; `probe --all` performed read-only probes of 6 accounts (WorkBuddy: one ok, one no_session already marked expired), and along the way found and fixed the issue of "a renamed old demo account being treated as a real account by the real adapter"; renewal attribution was wired into the check-in / renewal / gateway paths with snapshot write-back added; Docker multi-user passed all 10 API smoke items and all 13 real-browser smoke items, with data retained across restarts; and APK 2.1.0 was rebuilt and passed content verification. Details in [docs/REAL-WORLD-VERIFICATION.md](docs/REAL-WORLD-VERIFICATION.md), [docs/DOCKER-VERIFICATION.md](docs/DOCKER-VERIFICATION.md), and [docs/ANDROID-VERIFICATION.md](docs/ANDROID-VERIFICATION.md).

**Known limitations**: the APK has been rebuilt at 2.1.0 with its content verified (including the P11 dashboard page and the new backend modules), but real-device execution is still unverified (no device/emulator is currently connected); the Docker image and multi-user flow have been verified on WSL2 (10 API smoke items, 13 real-browser smoke items, data retained across restarts); only the backend of the desktop installer was rebuilt and verified; macOS/Linux artifacts are produced by CI and have not been run locally; data does not sync automatically across clients (backups can be moved between devices via passphrase-encrypted backup or "Cloud Sync (WebDAV)" — this is not real-time sync); the release APK is signed with a debug certificate; the macOS package is not notarized. A few more notes: real-account integration status is documented in [docs/REAL-WORLD-VERIFICATION.md](docs/REAL-WORLD-VERIFICATION.md) (check-ins succeeded on Trae CN, Baidu Dazi, and WorkBuddy International; the Qoder window was not open; Doubao was rejected by platform risk control with 710010702; the MiniMax Code adapter is integrated — real probe passed, "checked in today" returned already, and the successful-claim path still needs verification on a not-yet-checked-in day); there are no claimable rewards available on WorkBuddy's Growth Center for real-path integration testing yet; Zhipu Qingyan's token expires after about 24 hours and is not auto-renewed; custom platform address validation does not stop DNS rebinding; in the channel layer, WorkBuddy's claim write path (`checkin()`) has not been tested live (it was already checked in that day, so only a read-only status query was run), and memory scanning plus `--inspect` key extraction, the CodeArts UI ladder, and UI click coordinates on the real client have not yet been verified on a real machine; reading process memory and simulated input may be intercepted by antivirus heuristics — add aiControl to the whitelist if needed. The gateway's Trae / Qoder / CodeArts pools have never sent real conversation requests to the real services (the WorkBuddy pool and the Baidu Dazi pool have been integration-tested); two inferences reconstructed from usage in Qoder's signature are flagged in code comments; CodeArts's max_tokens clamping requires the model catalog, and catalog probing has not been done; account selection implements five strategies (earliest expiry / most balance / round-robin / weighted random / P2C), and the last three depend on real accounts' consumption profiles and cooldown recovery, so their effectiveness still awaits more real-world integration testing to validate. Aside from Baidu Dazi profile switching, which ran the full six steps plus rollback successfully against a fake client directory, the login-state switching write paths have not been verified against the real client (to avoid interrupting a client in use); CodeBuddy's login state cannot be read out, so the client UI is authoritative after switching; the browser fallback has only been tested against a local fake site, AgentRouter has no available account, and Doubao's working web page is already covered by the browser click channel; MiniMax Code has been switched to a signed HTTP adapter (login state can be imported from local MiniMax Code) — real probe / renewal / idempotency passed, and the successful-claim path awaits verification on a not-yet-checked-in day; Doubao's cookie decryption and post-switch validation have not been done; renewal attribution is wired into the check-in / renewal / gateway paths (accounts currently logged in on the client are renewed by the client itself, and after aiControl performs a renewal it writes the new token back into the Trae / Qoder snapshots).

## License

[MIT](LICENSE)