# aiControl 融合功能清单（GitHub 检索版）

> 生成时间：2026-12-17
> 目的：把 GitHub 上同类开源项目（AI 平台签到 / 多账号管理 / 账号池网关 / 客户端切换）的功能点做一次系统盘点，与 aiControl 当前实现逐项比对，形成按模块分组、可直接排期的功能清单。
> 相关文档：[PLAN-github-fusion.md](PLAN-github-fusion.md)（第一轮设计）、[REAL-WORLD-VERIFICATION.md](REAL-WORLD-VERIFICATION.md)（真实环境联调记录）。
> 说明：Star 数、许可证、最近推送日期均为 2026-12-17 通过 `gh api` 抓取；许可证以仓库 `LICENSE` 实际声明为准（`NOASSERTION` 需人工再核）。

---

## 1. 检索方法与范围

本轮用 `gh search repos` + `gh api .../readme` 覆盖了四类关键词，共核对 30 余个仓库：

| 关键词组 | 用法 | 代表命中 |
|---|---|---|
| 平台名 + checkin / signin | Trae、Qoder、WorkBuddy、MiniMax、豆包、智谱 | 88lin/workbuddy-auto-signin、ggzhzc/workbuddy-trae-checkin、wallechfox/qoder-checkin |
| 网关形态 | workbuddy2api、trae2api、cli2api、checkin-panel | linguo2625469/workbuddy2api-panel、yreidev/workbuddy2api-panel、niyouqianma/workbuddy2api-hub、BingLi37/checkin-panel |
| 账号管理与切换 | 账号切换、switch、账号管理台 | smart-open/TraeWorkAssistant、NextAgentX/qoder-trae-workbuddy-switch、techysy/CreditDaddy |
| 额度监控 / 通用签到 | AI 额度监控、签到 面板、checkin | binux/qiandao、aceHubert/newapi-ai-check-in、nanvon/cc-bar |

### 1.1 重点参考项目

| 仓库 | ★ | 许可证 | 语言 | 最近推送 | 一句话定位 / 可借鉴点 |
|---|---:|---|---|---|---|
| [linguo2625469/workbuddy2api-panel](https://github.com/linguo2625469/workbuddy2api-panel) | 5187 | MIT | Go | 2026-10-21 | WorkBuddy 多账号转 OpenAI 兼容网关 + 成长任务一键完成 17 项 + Web 面板（热配置、日志、补偿可观测） |
| [88lin/workbuddy-auto-signin](https://github.com/88lin/workbuddy-auto-signin) | 3188 | MIT | Python | 2026-12-14 | WorkBuddy / Qoder CN 每日签到 + 成长中心全流程（旅行/派 Buddy/任务/盲盒/补登/兑换）；单向幂等、多账号轮转 |
| [niyouqianma/workbuddy2api-hub](https://github.com/niyouqianma/workbuddy2api-hub) | 817 | MIT | Python | 2026-12-17 | 四出口（WorkBuddy 双域 / CodeArts / 小浣熊）统一网关 + Python/Go 双内核 + 每账号独立代理槽 |
| [smart-open/TraeWorkAssistant](https://github.com/smart-open/TraeWorkAssistant) | 654 | MIT | Rust | 2026-12-17 | 六应用多账号助手：六通道录入（OAuth/扫码/PAT/抓包/auth 文件扫描）、登录态切换、积分看板、三协议网关、MITM 代理、6 层设备标识重置 |
| [NextAgentX/qoder-trae-workbuddy-switch](https://github.com/NextAgentX/qoder-trae-workbuddy-switch) | 659 | NOASSERTION（PolyForm Noncommercial） | Rust | 2026-12-17 | WorkBuddy/Trae/Qoder 六作用域账号工作台：待办概览、切号回滚、用量/限流、托盘、`⌘K` 搜索、导出默认不含 token（只借鉴设计） |
| [yreidev/workbuddy2api-panel](https://github.com/yreidev/workbuddy2api-panel) | 324 | AGPL-3.0 | Go | 2026-12-17 | 增强分支：Anthropic Messages / Responses、主备入口 + HTTPDNS、按号代理池、双域合池、客户端密钥到期/模型/分组、面板一键更新 |
| [techysy/CreditDaddy](https://github.com/techysy/CreditDaddy) | 256 | NOASSERTION（历史的 1.8 前为 MIT） | JavaScript | 2026-12-16 | 十余条产品线多账号管理与每日领取：本机导入、客户端一键换号、隐私授权窗口、免费额度站点捕获、凭据导出导入、托盘 |
| [ggzhzc/workbuddy-trae-checkin](https://github.com/ggzhzc/workbuddy-trae-checkin) | 188 | 无 | JavaScript | 2026-11-02 | Cloudflare Worker 版三平台签到：扫码登录、七态结果机、冷却与强制重试 |
| [autumnsentiment/Trae2api-cn](https://github.com/autumnsentiment/Trae2api-cn) | 133 | MIT | Python | 2026-12-12 | Trae CN 多渠道转 OpenAI/Responses API（Remote / Solo / IDE Agent / Work） |
| [shuishuipingan/trae2api-hub](https://github.com/shuishuipingan/trae2api-hub) | 124 | MIT | Python | 2026-12-14 | Trae 国际/国内双区多账号网关、模型目录、额度预警/自动降级 |
| [BingLi37/checkin-panel](https://github.com/BingLi37/checkin-panel) | 60 | MIT | Python | 2026-09-14 | New API 中转站签到面板：HTTP 优先 / 浏览器兜底、`checkin_after` 开放时刻 |
| [caigee-cmd/cli2api](https://github.com/caigee-cmd/cli2api) | 259 | MIT | Go | 2026-12-16 | CLI 登录态转 API：provider/region 注册、key 按 region 授权、可选签到 |
| [aceHubert/newapi-ai-check-in](https://github.com/aceHubert/newapi-ai-check-in) | 277 | BSD-2-Clause | Python | 2026-12-17 | NewAPI 站点签到（WAF/页面自动化） |
| [qilimixingkong/trae-checkin](https://github.com/qilimixingkong/trae-checkin) | 0 | MIT | Python | 2026-09-21 | Trae 多账号：独立设备指纹、自动续期、一键切号、本地看板 |
| [king78big/workbuddy-checkin-live](https://github.com/king78big/workbuddy-checkin-live) | 4 | 无 | JavaScript | 2026-12-15 | Trae/WorkBuddy 双平台 Worker 版：每账号剩余积分与到期、收益趋势 |
| [Indigo1024/checkin-panel](https://github.com/Indigo1024/checkin-panel) | 0 | MIT | Python | 2026-12-17 | AnyRouter / AgentRouter 签到与余额面板（Web UI、OAuth/Profile、重试与备份模板） |
| [ddGuo/dsh-workbuddy-switcher](https://github.com/ddGuo/dsh-workbuddy-switcher) | 10 | MIT | JavaScript | 2026-12-16 | 存档 WorkBuddy 账号并免重启切换 |

> 许可证提醒：`NextAgentX/qoder-trae-workbuddy-switch`（PolyForm Noncommercial）、`yreidev/workbuddy2api-panel`（AGPL-3.0）、`techysy/CreditDaddy`（NOASSERTION）**只借鉴设计，不复制代码**；MIT/BSD 仓库的功能按"重新实现 + 标注参考"处理。

---

## 2. aiControl 当前功能基线（已实现）

| 模块 | 现状 |
|---|---|
| 平台适配器 | 8 个真实 HTTP 适配器：Trae（CN/国际）、WorkBuddy（CN/国际，含成长中心 9 项）、Qoder（CN/国际）、百度搭子、豆包（含浏览器点击通道）、有道 LobsterAI、智谱清言、MiniMax Code（签名 HTTP）；另有 Mock 与自定义模板平台 |
| 签到通道 | HTTP、客户端代发（wbipc）、CDP 接管、界面点击（GUI 坐标）、浏览器兜底（系统 Edge/Chrome 页面内 fetch + 豆包点击适配器）；`ChainedAdapter` 自动回退 |
| 验证码/风控 | 不做人机验证自动破解；遇到质询页只识别 + 等待上限 + 通知人工；`11-128` 整池冷却、`11140` 标记受限 |
| 任务调度 | cron 任务、启停、执行日志、阶梯补跑、重启补跑、WorkManager（Android）；定时备份（本机密钥） |
| 通知 | 14 个渠道（邮件 / 飞书 / 企微群机器人 / 企业微信应用 / 钉钉 / PushPlus / Server酱 / Bark / Telegram / Discord / Slack / ntfy / QQ 官方机器人 / Webhook）、事件去重、日报、测试发送 |
| 积分 | 每日余额快照、7/14/30 天趋势、过期预警、规则估算、积分流水、CSV 导出（流水 / 签到记录） |
| 成长中心 | WorkBuddy 9 项（任务领奖、小程序任务、活动任务、礼包补偿、旅行、Buddy 盲盒、补登卡、连登兑换、开盲盒）；写请求上限；不可逆项默认只查不做 |
| API 网关 | `/gateway/v1` 四路由（chat/completions、messages、responses、models）；池：WorkBuddy / Trae / Qoder / CodeArts / 百度搭子；5 种选号策略；冷却熔断、会话粘连、主/子 Key（日限额、账号白名单）、用量 P50/P95；请求日志筛选分页、Token 用量透视（含缓存）、账号池健康面板 |
| 账号管理 | 本机客户端导入（Trae/WorkBuddy/Qoder/百度搭子/豆包/MiniMax/LobsterAI）、浏览器/OAuth/设备码登录（部分平台）、账号列表搜索与状态筛选、全局搜索 Ctrl+K（账号 / 任务 / 通知 / 网关请求 / 任务日志）、凭据编辑 |
| 登录态切换 | 快照建档 / 切换 / 回滚 / 绑定账号（Trae、Qoder、WorkBuddy、豆包、百度搭子等）；百度搭子支持直接切换客户端内已保存的账号档案；续期归属判定；续期写回 Trae/Qoder 快照与 MiniMax 授权文件 |
| 账号回收站 | 删除=软删除（30 天可恢复，回到删除前状态），到期自动彻底删除；回收站页恢复/彻底删除/清空（F61） |
| 网关恢复加速 | 冷却账号按间隔只读测活，登录态恢复提前放回池子并通知（F46）；通知瞬时失败 5 分钟自动重发、封顶 2 次（F24） |
| 多用户 | single / multi 模式、登录页、管理员页、审计日志、owner 隔离、开放注册、孤儿数据管理；Docker 镜像与 compose |
| 数据与运维 | doctor 自检、口令加密跨机备份（导出预览 + 可选不含凭据）、定时自动备份与一键还原、加密备份导入预览（含网关 Key / 路由 / 设置计数）、诊断包导出、存储占用与清理、运行日志页（写盘前脱敏）、截图留证、CLI（scan/import/probe/checkin/doctor） |
| 端形态 | Tauri 2 桌面（Windows/macOS/Linux）、Chaquopy Android APK、浏览器模式、Docker |
| 测试 | 1556 项 pytest（2026-12-21）、真浏览器冒烟脚本（verify_panel / verify_docker / verify_p0 / verify_p1 / verify_p14 / verify_multi_settings / verify_channels / verify_quota_card / verify_inbound / verify_quota_probe / verify_invites） |

---

## 3. 融合功能清单（按模块）

状态列：✅ 已有；🟡 部分有 / 有差距；❌ 没有。
优先级：**P0** 最值得先做；**P1** 次之；**P2** 锦上添花。
工作量：S（≤1 天）/ M（2–4 天）/ L（一周以上）。

### 3.1 平台适配与账号覆盖

| # | 功能 | 状态 | 来源 | 优先级 | 工作量 | 说明 / 验收 |
|---|---|---|---|---|---|---|
| F01 | CodeArts（华为云码道）适配器：签到 + 余额 + 网关池 | 🟡 适配器已实现（3ad78e6），无真实 AK/SK 未联调 | TraeWorkAssistant、workbuddy2api-hub | P0 | M | 参考 Kiro/CodeArts 的 AK/SK 与浏览器 OAuth（PKCE+DPoP）实现；补齐签到与余额；验收：真实账号签到成功、网关可选该池 |
| F02 | 账号多渠道录入：OAuth / 设备码 / 扫码 / PAT / auth 文件扫描 / 抓包导入 | 🟡 缺扫码、PAT、抓包 | TraeWorkAssistant、CreditDaddy、ggzhzc | P1 | L | 已有本机导入 + 浏览器登录 + 设备码（Trae/Qoder）；补 WorkBuddy 扫码登录、Qoder PAT 导入、MITM 本地代理抓包入池（桌面专属，可选） |
| F03 | 客户端定位配置补齐：豆包工作 / AS Studio / AutoClaw / CodeArts GUI | 🟡 部分 | TraeWorkAssistant、CreditDaddy | P1 | M | 参考实现里都有对应界面描述；补齐 `app/channels/specs/` 与定位验证工具 |
| F04 | 更多平台：ZCode（智谱 CLI）、mirasim、妙手、ModelScope、讯飞 Loomy、Kimi Code、QwenWork | 🟡 **ModelScope（魔搭）只读适配器已做（2026-12-21，第二十四轮）**：`app/adapters/modelscope.py`（cookie 鉴权）——`GET /openapi/v1/magicubes/balance` 取魔粒余额（`total_balance` 优先、`available_balance` 兜底），`GET /openapi/v1/magicubes/transactions` 的 `EARN` / `SPEND_CONFIRM` / `EXPIRE` 进 `points_detail` 的发放 / 消耗流水（按 days 过滤、limit 截断、最新日期在前）；`capabilities=("probe","balance")`，**无签到接口**主动回 `unsupported`；`registry` 里 tier A、只读版（`has_checkin` False），`aicontrol-backend.spec` 已登记。验收：`tests/test_modelscope.py` 9 项；匿名实测端点（假 cookie → 401 InvalidAuthentication）。接口事实取自 techysy/CreditDaddy 的 `src/modelscopeClient.js`（只取事实、独立实现）；**未验证**：没有真实 Cookie，200 路径与真实流水形状只来自参考实现与回放；没做本机导入与「今日发放 / 长期」拆包。**妙手（美团 CatPaw）只读适配器也已做（第二十五轮）**：`app/adapters/catpaw.py`（`X-Auth-Token` 头）——`GET https://catx.nocode.cn/api/gateway/auth/current-user`（probe）与 `/credit/balance`（`data.availableCredits` + `userPlan` 的套餐名 / 到期 / 下次刷新；`expire_at` 只展示不写过期提醒）；`capabilities=("probe","balance")`，无每日签到 → `checkin()` 回 `unsupported`；`registry` tier A、只读版；`tests/test_catpaw.py` 10 项；匿名实测两个接口带假 token → HTTP 401 `code:4011 Authentication failed`（据此归 `no_session`）。未验证：无真实 token，真实 200 响应只来自参考实现与回放；本机导入（加密凭据解密）未做。**千问办公 QwenWork 只读适配器也已做（第二十六轮）**：`app/adapters/qwenwork.py`（Bearer token + `X-QwenWork-*` 头；国内 `gateway.qwenwork.cn` / 国际 `gateway.qwenwork.ai` 的 `account-context` 一次取 user / plan / quota；`remaining` 优先、null 时 `total - used` 兜底）；`capabilities=("probe","balance")`，无每日签到 → `checkin()` 回 `unsupported`；`registry` tier A、cn / intl 只读版；`tests/test_qwenwork.py` 11 项；匿名实测国内端点 401 `INVALID_TOKEN`（国际本机 TLS 握手失败未核对）。未验证：无真实 token，真实 200 响应只来自参考实现与回放；本机导入与设备码登录未做。**mirasim 只读适配器也已做（第二十七轮）**：`app/adapters/mirasim.py`（Bearer token）——`GET https://auth.mirasim.ai/auth/me`（用户资料）与 `GET https://relay.mirasim.ai/v1/credits/activity?limit=50`（`balance.remaining` + 按笔 `lots`，单位「分」÷100；按笔到期进积分包行并合并进 `expiries`）；`capabilities=("probe","balance")`，无签到 → `checkin()` 回 `unsupported`；`registry` tier A、只读版；`tests/test_mirasim.py` 8 项；429 → cooldown 并提示绑出站代理。未验证：本机到 auth / relay 两个域名都 TLS 握手失败（curl 也超时），端点存在性与真实 200 响应都没核对，只有参考实现与回放；本机导入与续期未做。**讯飞 Loomy 适配器也已做（第二十八轮，带每日签到）**：`app/adapters/loomy.py`（`token` + `X-Loomy-Client: loomy-desktop/2.0.0` 头；`GET https://loomy.xunfei.cn/api/workspace/auth/points-summary` 积分汇总（永久积分 + 每日赠送积分，待签到不假设日额度，显式 `dailyLimitPoints` / `dailyConsumedPoints` 优先），`POST /points/daily-check-in {"businessDate"}` 每日签到，空汇总先 `POST /points/first-login` 初始化）；`capabilities=("probe","checkin","balance")`，`has_checkin` True；签到日期变化同一次重查后重提交一次、要安全验证提示到客户端手领、被拒按 failed；`tests/test_loomy.py` 13 项；匿名实测假 token → HTTP 401 `code:100002 会话失效`（据此归 no_session）。未验证：无真实 token，真实 200 汇总 / 签到回执只来自参考实现与回放；本机导入、旧版 `points/records` 降级、模型目录、邀请码未做。**ZCode（智谱 CLI / Z.ai）只读适配器也已做（第二十九轮）**：`app/adapters/zcode.py`（Bearer token + 可选 `device_mid`）——`GET open.bigmodel.cn/api/monitor/usage/quota/limit` 窗口额度（提示次数 / 使用时长）+ `/api/biz/subscription/list` 订阅，空窗口或失败再试 `GET zcode.z.ai/api/v1/zcode-plan/billing/balance` 余额（过期 one_time 包过滤、周期包保留、无 balances 时从 active 套餐 entitlements 派生）；`capabilities=("probe","balance")`，无签到 → `checkin()` 回 `unsupported`；活动领取（preview + claim，需人机验证）不接；`registry` tier A、只读版；`tests/test_zcode.py` 11 项；匿名实测 bigmodel 假 token → HTTP 200 `code:401`、zcode.z.ai → HTTP 401。未验证：无真实 token，真实 200 形状只来自参考实现与回放；本机导入、多候选 token / 版本探测未做。其余平台（Kimi Code）在参考实现里没有可用的额度接口事实（只在模型名里出现），暂不做，等接口样本 | CreditDaddy、TraeWorkAssistant | P2 | L | 先做"余额/额度监控 + 保活"只读模式，有签到接口的（ZCode 活动领取）再做签到 |
| F05 | 平台 × 版本双域模型：同一平台国内/国际双池与独立账号库 | ✅ 网关三档跨域策略 + 账号页按版本筛选已做（2026-12-19）；账号表不单列 `edition` 列，版本仍从凭据的 `edition` / 国际域名读 | yreidev、NextAgentX | P1 | M | 账号本来就是一行一个登录态，国际版账号在自己的凭据里带 `edition=intl` 或国际站域名，等于已经有了独立账号库；这一轮补的是**网关侧怎么用**：`pool.edition_of`（`edition=intl` 或 `workbuddy.ai` 域名 → 国际版，读不出来按国内版）、`candidates` 按 `gateway_cross_domain` 过滤——`merge` 混池（老行为、默认）/ `cn_first` 国内有可用账号就只用国内、全冷却或失效才回落国际 / `off` 国际账号根本不进池；候选与账号池健康都带 `edition`，面板给国际账号标「国际版」。设置项走 `/api/gateway`，面板「调度设置」里有下拉。验收：`tests/test_gateway.py` 6 项 + 浏览器冒烟 8 项（REAL-WORLD 第 66 条）。**账号页按版本筛选（2026-12-19 补）**：`account_overview` 带 `edition`（和 `pool.edition_of` 同一口径），账号页筛选条多一个「全部版本 / 国内版 / 国际版」下拉（中英文都有），和其它筛选（搜索 / 状态 / 分组 / 标签）一起生效、清除筛选时一并复位。验收：`tests/test_p1.py` 1 项（国内号 / 国际号 / 国际站域名 / 演示号）+ 浏览器冒烟 4 项（REAL-WORLD 第 79 条） |
| F06 | Qoder 国际版每日限一账号的风控处理与档期月历 | 🟡 已提示限领；**档期展示已做（2026-12-20，第十八轮）**：Qoder 账号详情多一块「活动档期」——`qoder.campaigns()` 读 `/sash/api/v1/me/campaigns`（checkin 用的同一接口），列出所有活动的 campaignKey / actionType / 起止日期（UTC+8）/ claimStatus / 奖励 / 是否在档期，并注明「每日 Credits 活动 10:00（UTC+8）刷新；国际版每台设备每天限领一个账号」；接口 `GET /api/accounts/{id}/campaigns`（其它平台 supported=false）。**未做：国际版多账号时自动按顺序轮换**（要按设备协调，先不碰）。验收：`tests/test_adapters.py` 2 项 + `tests/test_p1.py` 1 项 + 真实账号浏览器核对（REAL-WORLD 第 94 条） | TraeWorkAssistant、88lin | P2 | S | 面板展示每月档期/刷新时间；国际版多账号时自动按顺序轮换 |
| F07 | Token Harbor / 小米 MiMo / River AI / ModelScope / LongCat / Meoo 等"会话即额度"站点的通用 Cookie 捕获框架 | ❌ | CreditDaddy | P2 | M | 配置驱动的网页会话捕获 + 到期提醒；只做只读额度监控 |
| F08 | 自定义平台模板扩展：从 HAR / 浏览器录制生成模板 | 🟡 HAR 导入已做（2026-12-19）；「浏览器录制」没做（HAR 本来就能从开发者工具导出，不再单列） | qd-today/qd、BingLi37 | P2 | M | 做法：`services/har_import.py` + `POST /api/platforms/har-import`（只猜不存，保存仍走原接口、由人过目后提交）；设置页「新建自定义平台」里选 HAR 文件 → 按地址关键词挑出签到（地址带 sign_in / checkin / claim 的写入请求，没有才退回只读的 GET 并提示核对）、查余额 / 查登录态（返回 JSON 里带数字余额字段的 GET）三个请求；凭据换成占位符（`Authorization: Bearer {token}`、`Cookie: {cookie}`、`X-Api-Key` 一类、查询串 / 请求体里名字像凭据的参数），凭据字段自动列出；认不出名字但一眼像密钥的请求头不带进草稿、在 notes 里说明；非标准 HTTPS 端口保留在 `base_url`，Referer 去掉查询串 / 片段 / 账号信息；从响应里认出余额字段与「到账多少」的取值路径，按 success / code / message 给成功条件；请求体里当天的日期 / 时间戳换成 `{date}` / `{unix}`；只看出现最多的主机、只读前 3000 条、丢掉统计参数。验收：`tests/test_har_import.py` 15 项（合成 HAR，含「草稿里没有 HAR 里的凭据值」「草稿原样通过保存校验」「8443 端口与 Referer」）；真实浏览器 6 项（REAL-WORLD 第 76 条）。未验证：真实站点的 HAR 里猜得准不准（只有合成样本） |

### 3.2 签到与自动化能力

| # | 功能 | 状态 | 来源 | 优先级 | 工作量 | 说明 / 验收 |
|---|---|---|---|---|---|---|
| F10 | 成长任务一键完成（WorkBuddy 17 项：对话/领养/画布/模板/专家/技能/主题/资料库等） | 🟡 已接 9 项，缺事件链补全 | workbuddy2api-panel、TraeWorkAssistant | P0 | L | 参考实现用纯 API 触发任务事件链（含对话、领养前置修复、桌面事件链）；只做不伪造进度类，需评估平台条款风险；验收：每项单独开关、只领已完成奖励、写请求上限 |
| F11 | 定时任务族细分化：签到（早/晚）、连登管家（兑换+抽奖）、活跃上报、旅行、token 保活 各自独立开关与时间点 | ✅ 任务模板已做：内置早间签到（08:05）/ 晚间补签（20:00）/ 刷新余额（07:40）/ 过期检查（09:00）/ WorkBuddy 成长中心（10:30）五个模板，任务页「从模板新建」一键创建，可选账号范围（默认按模板自带范围，建好后照常编辑）；`GET /api/tasks/templates`、`POST /api/tasks/templates/{key}`（可改名称 / 时间 / 范围或绑定账号，校验与手工新建共用 `_validated`；过期检查是全局动作，不写入账号范围）；**保活巡游（2026-12-19 补）**：每 6 小时（`0 */6 * * *`）回读一次账号余额的只读模板，同一天重复跑不重复记账；它让登录态定期用上一回，对令牌到期策略有没有实际帮助没有在真实账号上核对。连登管家（连登兑换 + 抽奖）/ 旅行轮询两类模板没做：前者是不可逆动作，模板不该替用户默认打开；后者要先有旅行事件链的轮询（见 F15）——都要先拍板 | workbuddy2api-panel、88lin | P1 | M | 2026-12-18 完成，tests/test_task_templates.py 12 项（保活巡游：只带只读动作、建好能跑、同一天跑两次只记一条），真实浏览器 3 步走通（保活巡游模板没在浏览器里看） |
| F12 | 批量签到与任务执行队列（多选账号、按分组、实时进度、跳过已签/过期） | ✅ 多选 + 批量操作（`POST /api/accounts/batch`，f8454af）；批量签到实时进度已做（2026-12-19）；任务执行队列的实时进度已做（2026-12-19） | TraeWorkAssistant、NextAgentX | P0 | M | 账号页多选后可批量签到 / 测试 / 启停 / 设分组 / 设标签 / 删除（按分组整批：先用分组筛选再「全选当前」）。批量签到走 `POST /api/checkins/run-stream`（SSE）：先推 start（队列），之后每个账号推 running / result，最后 done；已签过的照常返回「已签到」，登录失效 / 受限的账号如实报结果、不悄悄跳过；看不到的 id 报「账号不存在」，重复 id 只跑一次，错峰设置照常生效；点「停止」或关掉弹窗后，手上的账号跑完、后面的不再执行；没收到 done 就断线时提示「连接中断」。流在线程池里逐段生成，每段重新绑定 owner（multi 下普通用户的签到记录落在他自己名下，有用例）。顶栏「立即签到」与待办里的「去签到」也走同一个弹窗（全部启用的账号；没有启用账号时直接提示）。**任务「立即运行」的实时进度**：走 `POST /api/tasks/{id}/run-stream`（SSE）。执行仍是同一条 `run_task`（只多了一个可选的进度回调），定时 / 补跑 / `POST /run` 不传，行为不变。事件：start（预估队列：按任务的动作顺序列出账号 × 动作，每项带 key 与 index）→ 正要开始一项推 running → 每出一条结果推 result → done 汇总。result 带 F13 的七态字段 `state / state_kind / state_text / retry_at`（徽标和账号页、批量签到弹窗同一套：已签 / 限流 N 分钟 / 未开窗 / 待确认 / 令牌失效；签到以外的动作成了叫「已完成」）、任务层的结论 `outcome`（done 当天了结 / pending 等补跑 / fail 要人处理）、`units`（这个账号 × 动作一共几条：成长中心子项 > 1 时主行画汇总，每条子项各占一行缩进在下面、不计进度）。两种七态表达不了的沿用执行日志里的叫法：当天已有结论没再跑的「已有结论，未重复执行」、成长中心「只查未做」。弹窗外壳抽成 `frontend/dist/js/pages/progress.js`，批量签到 / 顶栏「立即签到」/ 待办「去签到」共用，行为不变。同一个任务正在跑时回 409（开流前查一次；查完到开跑之间撞上的，流里回一条 busy）。点「停止」、关掉弹窗或断开后手上那一项跑完就停：运行记录照常收尾（不留「运行中」、任务锁释放、该补跑的照常排、日志写明中止），后面的行标「未执行」，正在跑的那行标「结果未收到，见执行日志」；没收到 done 就断线提示「连接中断」。汇总行写成功 / 失败 / 待补跑三个数（不重复计），结尾如实写「N 项将于 HH:MM 补跑」或「N 项没完成，今天不再补跑」，等补跑的行标「待补跑」（排不上的换成「今天不再补跑」）；跑完给「执行日志」入口。预估里多出来的行（账号中途失效，后面的动作不再轮到它）标「未执行」，执行时才冒出来的行（未知动作、无匹配账号）按动作顺序插回原位。多用户下按任务自己的 owner 执行，签到记录 / 运行记录落在任务主人名下（管理员替别人点也一样，有用例）。手机宽度（390px）弹窗不横向溢出（结果另起一行缩进在账号名下）。验收：`tests/test_task_stream.py` 24 项；真实浏览器冒烟 63 项（临时数据目录 + headless Chrome，全走 Mock）：混合任务逐行出结果与成长中心子项、无匹配账号的行、停止、409、断流、批量签到不变、390px、英文界面。未验证：真实平台上的限流 / 未开窗徽标（这两态是往返回值里塞出来看的），安卓 / Tauri 壳里没看 |
| F13 | 七态结果机（已签 / 今日未签 / 无可领 / 限流 N 分钟 / 待确认 / 失败 / 令牌失效） | ✅ 七态收敛 + 面板徽标 + 限流倒计时已做（2026-12-19） | ggzhzc、TraeWorkAssistant | P1 | S | 统一枚举在 `backend/app/services/result_state.py`（`state_of` / `describe` / `label`）：`ok·already`→已签，当天无记录→今日未签，`inactive·no_entry·unsupported`→无可领，`cooldown`→限流（`retry_after` 换算成剩几分钟 + `retry_at` 到点时间），`cooldown+code=unconfirmed`→待确认，`no_session`→令牌失效，其余（含未知新码）→失败、不藏起来。账号总览新增 `today_state / today_state_text / today_retry_at / today_retry_after`（`today_result` 保留不动），账号页表格与卡片、积分中心「今日签到」、批量签到进度弹窗统一用这套文字；徽标上挂 `data-until`，页面里每 30 秒就地刷新「限流 N 分钟」，到点变成「限流（可再试）」并停止跳动。验收：`tests/test_result_states.py` 28 项（含 F14 后补的「未开窗」一项）+ 改过的 `test_checkin_stream.py` 一项断言；真实浏览器冒烟 8 项（见 REAL-WORLD-VERIFICATION 第 62 条） |
| F14 | 当日守卫 + 轮询补签：两次定时 + 轮询到窗口开放（如 Qoder 10:00 开窗） | ✅ `checkin_after` 已纳入调度（2026-12-19） | oracis、88lin、BingLi37 | P1 | S | `AdapterResult.checkin_after`（本地时间、秒精度）承载平台给的"下一次可领 / 开窗"绝对时刻：Qoder 未开窗时给当天 10:05；`runner` 把它带进动作单元与记录明细（`action_records` / `checkin_records` 的 `detail_json`），`task_service.plan_retry(options, retry_after, now, step, opens_at)` 在"阶梯间隔"和"平台冷却"之外再取这个绝对时间里最晚的一个——到点前不强行重试、到点自动补跑，跨进程重启也不会飘；窗口晚于当天截止就今天不再补。执行日志写「10:05 开窗后补跑」，面板徽标同属七态里的「限流」但文案是「未开窗 N 分钟」（`today_state_kind=window`）。验收：`tests/test_checkin_window.py` 11 项 + `test_adapters.py` 的 Qoder 未开窗用例补了 `checkin_after` 断言，浏览器冒烟 11 项（REAL-WORLD 第 63 条） |
| F15 | WorkBuddy 成长中心「事件链」：旅行 / Buddy / 领养 / 抽奖次数轮询 | 🟡 旅行/盲盒/领养（`buddy_adopt`）已接；活动任务（`activities`）已有实现与 2 项回放用例（2026-12-20 核对，原「缺活动任务轮询」描述过时），未用真实账号验证过 | 88lin、workbuddy2api-panel | P1 | M | 补领养 `first_buddy`（参考实现已修复 travelAdopt 前置）与活动任务轮询；不可逆动作保持"只查不做"默认 |
| F16 | 保活策略：令牌按年龄续期、每 N 小时巡视（WorkBuddy / Trae / MiniMax） | ✅ 按令牌年龄续期 + 6 小时巡视已做（2026-12-19） | qingzhu-ai-public、CreditDaddy | P1 | S | `accounts.credential_issued_at` 记录凭据（含续期令牌）写入 / 续期时刻（老库自动补列，旧的账号回落到 `created_at`，两者都没有就不动）；`credential_service.credential_age_days / renew_candidates / patrol`：满 N 天（设置 `credential_renew_age_days`，默认 15）且带续期令牌、不归客户端管的启用账号主动续一次；调度器 `cred_patrol` 每 N 小时（设置 `credential_patrol_hours`，默认 6，0 = 关闭）巡视一遍，没到龄不写日志、失败只记运行日志；续期走已有 `refresh_account`（客户端托管的账号照旧跳过、新令牌回写账号库与快照）。所有凭据写入点（新建 / 改 / 本机导入 / 浏览器登录 / 续期 / 备份还原 / CLI）统一走 `credential_service.credential_fields` 打时间戳，备份带上 `credential_issued_at`。验收：`tests/test_credential_patrol.py` 12 项，设置页两个数值项冒烟 7 项（REAL-WORLD 第 64 条） |
| F17 | 账号间隔抖动 / 随机延迟（多账号签到错峰） | ✅ 设置 `checkin_jitter_seconds`（0–60，默认 0 关闭） | Mumeione、88lin | P1 | S | 批量签到与调度时给账号间加 1–5 秒随机间隔，降低风控关联 |
| F18 | 登录失效/过期前自动提醒与凭据自助修复入口 | ✅ | codeDDW、CreditDaddy | — | — | 已有 `cred_warn_days`、事件告警、待办清单 |
| F19 | 邀请/裂变任务（不伪造：只提示人工完成） | ✅ **只读展示已做（2026-12-21，第三十 / 三十一轮，Loomy）**：`LoomyAdapter.invites()` → `GET https://loomyad.xunfei.cn/api/v1/invitation-codes`（头 `token`）→ `data.list[]` 归一成 `{id, code, used, limit, status}`（生产 `inviteCode/usedCount/maxUses/status` 与客户端 bundle `code/usedCount/limit` 两种都认），`code` 100002 / 020002 或 HTTP 401 → 会话失效，空列表先 `POST points/first-login` 初始化再查；接口 `GET /api/accounts/{id}/invites`（没有 `invites()` 的平台 supported=false，账号不存在 404）；只读、不自动化（绑定 `/points/activation` 写接口不做）。验收：`tests/test_loomy.py` 新增 3 项 + `tests/test_p1.py` 新增 1 项；匿名实测假 token → HTTP 200 `code:100002 登录已失效`。**面板展示（第三十一轮）**：`frontend/dist/js/pages/accounts.js` 账号详情弹窗「邀请码」只读块（`API.accountInvites(id)`，表格 邀请码 / 已用 / 上限 / 状态 + 后端只读说明；空列表「还没有邀请码」；没有 `invites()` 的平台 supported=false → 不显示；没有任何邀请 / 绑定按钮），`i18n-en.js` 4 条英文 + `test_i18n.py` 的 `BACKEND_ORIGIN` 登记只读说明；`LoomyAdapter` 加可选凭据覆盖 `workspace_base` / `points_base`（冒烟钩子）。验收：`tools/verify_invites.py` 14/14（临时数据目录 + 本机假 Loomy 端点 + headless 浏览器：接口、字段归一、supported=false、中文块、只读无按钮、英文 Invite codes、假端点无写请求）；`tests/test_loomy.py` 18 项（含 base 覆盖路由）。其它平台（WorkBuddy 等）没有可用的只读邀请码接口事实；真实 Loomy 邀请码响应未用真号核对 | 88lin、workbuddy2api-panel | P2 | S | 面板展示邀请码与任务说明；不自动化 |
| F111 | 百度搭子积分抽奖接入：平台真实抽奖状态（剩余次数 / 奖品池 / 我的中奖记录）+ 真实抽奖（`growth-plan/draw`，request_id 幂等键）接入任务 `lottery` 动作；抽奖面板同源代理官方页面并只截取官方「好运充能站」转盘弹窗（无新窗口入口/冗余说明，账号下拉只列百度搭子，接口预热+短缓存+快速跳过慢任务接口） | ✅ 真实账号 #11 只显示官方转盘弹窗；首屏 6.6s → 2.59s（二次 2.05s）；未点击抽奖，真实机会未消耗 | 自研（官方 H5 弹窗截取 + 代理缓存） | P0 | M | 平台真实抽奖消耗平台次数不扣本地积分；官方弹窗自带抽奖动效与领奖 |

### 3.3 通知与告警

| # | 功能 | 状态 | 来源 | 优先级 | 工作量 | 说明 / 验收 |
|---|---|---|---|---|---|---|
| F20 | 真实渠道发送核对（邮件 / 飞书 / 企业微信等） | 🟡 有实现，有真实凭据未核对 | Sitoi/dailycheckin、ggzhzc | P0 | S | 需要用户提供至少一个真实渠道；核对各渠道的请求格式与响应判定，补发送失败告警 |
| F21 | 更多通知渠道：QQ 官方机器人、Bark 分组、企业微信应用消息、钉钉加签、Discord/Slack | ✅ Discord / Slack / 企业微信应用消息 / ntfy / QQ 官方机器人均已接入，共 14 个渠道；QQ 官方机器人用 AppID + AppSecret 换取访问令牌，按 AppID 缓存、Secret 变更后重取，发送遇 401 或失效码时清缓存重试一次；群 / 单聊走 v2 OpenID 接口，频道走频道消息接口，消息截到 2000 字，应用凭据与目标 ID 加密落库且不回显。验收：`tests/test_qq_bot_channel.py` 9 项 + `tests/test_notify_channels_extra.py` 50 项 + 通知相关 122 项回归。未验证：没有真实 QQ 开放平台机器人凭据，未向真实群 / 单聊 / 频道发送；主动消息权限与平台当前错误码需真机联调核对 | Sitoi、ggzhzc | P2 | S | 2026-12-19 完成 |
| F22 | 通知内容增强：签到资产与收益趋势、连登天数、下次执行时间 | ✅ 日报新增：近 7 天积分进出（获得 / 消耗 / 净，窗口内无流水不出行）、最长连登（今天已签账号里 streak_days 最大且 >1）、下一次任务（启用任务里最早的 next_run；有更早的 retry_at 时写「等待补跑」）；原有的今日积分 / 需要处理 / 即将过期汇总保留 | king78big、NextAgentX | P2 | S | 2026-12-18 完成，tests/test_report_extra.py 5 项（含多用户按 owner 隔离） |
| F23 | 异常红牌告警 + 失败原因日志（账号级、一次告警后静默） | ✅ | DewellNaa、ggzhzc | — | — | 已有 `no_session`/`restricted`/`checkin_failed` 去重 |
| F24 | 通知渠道真实发送失败时的重试与降级 | ✅ 瞬时错误同步重试一次（3ad78e6）+ 面板手动重发；异步重试已做：瞬时失败自动排 5 分钟后的重发（最多 2 次，4xx 配置类不排），成功直接转 sent 并清排队，面板显示「自动重试 n/2」 | Sitoi | P2 | S | 验收：tests/test_notify_retry.py 8 项 |

### 3.4 积分与用量洞察

| # | 功能 | 状态 | 来源 | 优先级 | 工作量 | 说明 / 验收 |
|---|---|---|---|---|---|---|
| F30 | 积分看板升级：KPI / 趋势 / 日热度 / 到期日历分平台互不混装 | ✅ 积分页新增三块：分平台概览（每个平台的账号数 / 已知余额合计 / 近 N 天积分进出 / N 天内将过期积分与最近过期日，点卡片只看该平台的账号）、近 30 天每日积分进出柱状图（获得与消耗各自按最大值缩放）、未来 60 天到期日历（红 ≤ 7 天 / 橙 ≤ 30 天 / 浅色 31–60 天，悬停看当天哪些账号的积分过期）；`GET /api/credits/by-platform?days=`，口径与余额趋势一致（不含回收站与演示账号），没有快照的账号单独计数、不按 0 冒充。「月底清零」的专门日历视图未单独做 | TraeWorkAssistant、NextAgentX | P1 | M | 2026-12-19 完成，tests/test_credits_platform.py 4 项，真实浏览器核对渲染与卡片筛选 |
| F31 | 积分包逐包明细（Qoder / WorkBuddy / MiniMax 套餐余量与到期） | 🟡 百度搭子已完整接入并在积分中心 / 账号详情渲染积分包表格与逐笔流水（F110）；Trae 已带总额/已用；**WorkBuddy 已接逐包（2026-12-20，第十四轮）**：`workbuddy._balance()` 读 resource-summary 的 `data.Packages` 归一化成积分包（total/left/used/frozen、product=PackageCode、unit、status=active/exhausted），经既有 `points_detail()` 在积分中心 / 账号详情的积分包表格渲染（前端没改）；真实账号实测 3 个包（2 个还有余额、1 个用完，包余量合计与 `TotalCredits` 对得上），平台没给到期日 / 类型（显示「—」）；**Qoder 已接余额与逐包（2026-12-20，第十五轮）**：`qoder._balance()` 读 `GET /sash/api/v2/me/usage` 的 `qoderUsage`——余额 = `userQuota.remaining` + `addOnQuota.remaining`，两个桶归一化成积分包（package_type=`user_quota` / `addon_quota`，全 0 的桶不算包；`expiresAt` / `refreshAt` 是 9999 年的永久值 → expire_at 留空）；真实账号实测：CN 账号余额 0（无包）、国际版账号余额 1185（addOnQuota 1200/15/1185）。积分中心 / 账号详情的 `RP_PACKAGE_TYPE` 加「套餐额度 / 加量包」两个标签。验收：`tests/test_adapters.py` 新增 3 项（Qoder）+ 2 项（WorkBuddy）+ 真实账号联调（REAL-WORLD 第 90、91 条）；**Trae 已接逐包（2026-12-20，第十六轮）**：`trae._packages()` 把 `user_entitlement_pack_list` 里有 `quota.credits_limit` 的条目归一化成积分包（total/left/used、expire_at/start_at、package_type=group_name、product=display_desc，无额度的「免费」权益跳过）；真实账号实测 30 个包 / 28 个未用完（每日签到 100 用 97.29 剩 2.71、每月登录积分 500），balance 2753 / 3050 / 297。验收：`tests/test_adapters.py` 新增 1 项（Trae）+ 真实账号联调（REAL-WORLD 第 92 条）。**Trae 真实过期日（2026-12-20，第十九轮）**：`trae._expiry_groups()` 把未用完的包按到期日聚合成 `expiries` 放进 balance detail，`checkin_service.register_expiry` 写进 point_expiries（source=reported，ref=pkg:<date>），`apply_expiry_rules` 见到 reported 就清掉估算（REAL-WORLD 第 95 条）。MiniMax 仍未接（没有余额接口；凭据快照过期已改为自动从客户端 authFile 同步，2026-12-20 第十七轮）；Qoder 签到成功 / 已签后 `_with_balance` 回填真实余额（2026-12-20 第二十轮） | TraeWorkAssistant、CreditDaddy | P1 | M | 读平台 resource-summary 的 packages 字段，展示「今日 / 长期 / 赠送包」三腿 |
| F32 | 用量与限流透视：账号 × 模型限流状态、冷却倒计时、余额护栏提示 | ✅ 网关页「账号池健康」面板：每个网关池账号一行——状态（可用 / 冷却中 / 忙碌 / 余额不足 / 缺凭据 / 登录失效 / 账号受限 / 已停用）、余额与保留阈值、冷却原因 + 恢复倒计时 + 下次测活 ETA、在途并发 / 上限、近 7 天成功率 / 平均延迟、最近一次失败码与原因；`GET /api/gateway/pool-health`，多用户按 owner 隔离；每行可「测活」或「解除冷却」（见 F53） | NextAgentX、yreidev | P1 | M | 2026-12-18 完成，tests/test_gateway_health.py 8 项 |
| F33 | 网关用量按模型/账号的 P50/P95 与费用估算 | ✅ | yreidev | — | — | 已有 P50/P95；费用估算可按平台积分倍率补 |
| F34 | 积分规则估算更精确：Qoder 当日窗口、MiniMax 30 天、WorkBuddy 月底清零 | ✅ | 88lin、zaoba | — | — | 已实现 |
| F35 | Token / 上下文用量统计（本地调用日志） | ✅ 用量聚合补上缓存命中维度（totals / 按池 / 按模型 / 按账号 / 按 Key / 每日都带 cached_tokens）；按池 / 模型 / 账号 / Key 表格展示入词 / 出词 / P50 / P95 / 失败；每日趋势可在「请求数 / 出词 tokens」之间切换；请求日志显示每请求的入 / 出 tokens 与输出速率（tok/s，按首字后的解码时间算） | TraeWorkAssistant、NextAgentX | P2 | S | 2026-12-18 完成，tests/test_gateway_logs.py |

### 3.5 API 网关

| # | 功能 | 状态 | 来源 | 优先级 | 工作量 | 说明 / 验收 |
|---|---|---|---|---|---|---|
| F40 | 模型路由与别名：`namespace/model` 前缀、模型级映射、默认模型改写 | ✅ 路由表 + 上游模型名改写（f8454af）；✅ 补：`/v1/models` 带能力字段（2026-12-20，第十轮）：模型路由条目新增可选 `caps`（「ctx=128k out=8k reasoning」，接受 `context_length / max_output_tokens / reasoning` 归一化 dict，数字支持 128k 千位写法）；`GET /gateway/v1/models` 在对应条目上原样带出这些键——只作展示，不参与选号 / 不改写请求 / 不计费，没声明的条目不多出键。老写法（值是字符串的池名、只填 pool/model 的对象）行为不变；备份导入沿用同一套 `gw.update` 校验。面板「加一条路由」行新增第 4 个「能力（可空）」输入框。验收：`tests/test_gateway_model_caps.py` 7 项 + 网关 / 备份 / i18n 回归。倍率（积分成本）字段没做——各家计价规则要真实账号核对才有意义，先只带上下文与推理标识。 | yreidev、NextAgentX、TraeWorkAssistant | P0 | M | 面板配置"公开模型 → 上游池/模型"映射；`/v1/models` 返回能力字段（倍率、上下文、限流） |
| F41 | 子 Key 增强：到期时间、月度/总量上限、模型白名单、分组/账号池范围 | ✅ `models` / `pool_scope` / `expires_at` / `total_limit` 已在鉴权与 `/v1/models` 求交 | yreidev、TraeWorkAssistant | P1 | M | `gateway_keys` 加 `models`、`expires_at`、`pool_scope`、`total_limit`；网关鉴权时求交 |
| F42 | 按号代理：每个账号独立 HTTP/SOCKS5 代理槽、批量导入、连通测试、出口 IP 查看、到期提醒 | 🟡 已合并旧 Codex 分支的代理主体并适配当前架构：加密代理池 CRUD / 批量导入 / 启停 / 出口检测 / 到期待办；账号绑定与 HTTP 适配器、网关上游、官方抽奖代理接线；完整备份携带代理与绑定、不含凭据包不导出；多用户按 owner 隔离。验收：`tests/test_proxies.py` 9 项 + 网关 / 抽奖 / 备份 / i18n 回归。关联冷却按出口分组已做（2026-12-20）：账号被平台判为受限时，同平台、同一代理出口的其它启用账号在网关选号里避让一段时间——设置项 `proxy_group_cooldown_minutes`（默认 30 分钟，0 = 关闭，设置页代理卡片可改）；直连账号不归组；整组一起解除，测活成功只清自己，同一触发者在冷却期内再判受限不续时。验收：`tests/test_proxy_group_cooldown.py` 17 项；面板入口只核对到管理员能看到时长输入框（REAL-WORLD 第 81 条）。接线已用本地真实代理进程做端到端核对（`tests/test_proxy_e2e.py` 13 项：适配器 / 网关上游 / 官方抽奖的请求确实从代理走，未绑 / 停用 / 过期直连，代理不通是既有网络错误形态）。未验证：真实代理出口与真实受限事件。未连真实代理端点验证 SOCKS5 出口 | yreidev、workbuddy2api-hub | P1 | L | 2026-12-19 从旧分支选择性移植 |
| F43 | 主备入口与 HTTPDNS 切换、按入口熔断 | 🟡 主备入口 + 按入口熔断已做（适配器 + 网关流式上游，2026-12-20 第二十二 / 二十三轮）：`app/adapters/entries.py` 按平台版本登记入口（WorkBuddy 国内 `copilot.tencent.com` → `www.codebuddy.cn`，国际 `www.workbuddy.ai` → `www.codebuddy.ai`，Trae 国内 `api.trae.cn`）；连接失败 / 网关 502·503·504 算入口级故障，连续 2 次熔断 300 秒、半开再失败冷却翻倍封顶 1800 秒、有响应清零，全熔断时挑最早解封的；`HttpAdapter.send` 选入口并在「请求肯定没送达（连接失败）」或读请求遇 5xx 时同调用换入口，读超时与写请求遇 5xx 不重发（避免重放签到 / 领取），下一次请求避开故障入口；凭据里显式 `endpoint` / `host` 仍排第一顺位。网关 `/v2/chat/completions` 流式上游（WorkBuddy 池）走同一份入口健康：`gateway/upstreams/workbuddy.py` 的 `entry_plan` + `gateway/server.py` 的 `_entry_urls / _entry_report`，`ConnectError / ConnectTimeout` 同一次 `_attempt` 内换下一个健康入口重试，读超时 / 连接中断 / 5xx 不重放 POST，全部入口连不上仍按账号网络冷却。验收：`tests/test_adapter_entries.py` 14 项（11 适配器 + 3 网关）+ 网关回归 274 passed；真实只读核对（REAL-WORLD 第 98 条）——匿名请求下国内 / 国际的备用入口与主入口返回同一套 JSON 信封，真实 intl 账号 #5 在 `www.workbuddy.ai` 与 `www.codebuddy.ai` 只读 probe 均 ok（`www.codebuddy.cn` 对该令牌 401，不混用）。**未做：HTTPDNS 解析切换**；网关侧入口切换只有回放验证，没在真实网关流量上看过 | yreidev | P2 | M | WorkBuddy / Trae 等多入口域名，上游失败自动切备用入口 |
| F44 | 上游出站请求头对齐官方客户端（UA、X-IDE-*、设备头、会话 id 形状） | 🟡 已有部分对齐；UA / 头字段可配置这一半有了（2026-12-19 核对） | yreidev、workbuddy2api-panel | P1 | M | 「UA / 头字段可配置」已有：网关设置里的自定义出站请求头（F51 的 `gateway_extra_headers`，`Name: value` 行或 JSON 对象）可以给上游补 UA、X-IDE-* 这类头，不覆盖适配器已设的同名头。没做的：「官方客户端对照」表——要有真实客户端的抓包才能建，各平台默认发的头是否和官方客户端一致没有核对过 |
| F45 | 会话缓存与粘性增强：客户端无会话 id 时派生稳定会话 id（UUID v7），存盘重启不变，换号先回到历史账号 | 🟡 派生已做：请求没有显式会话标识（`user` / `session_id` / `conversation_id` / `prompt_cache_key`）时，取 `metadata.user_id` / `X-Session-Id` / `X-Conversation-Id` / 系统提示词哈希作线索，HMAC-SHA256(服务端密钥, Key id:本地日期:线索) 填 v7 随机位、时间戳位取当天零点——同一 Key + 同一用户当天 id 完全一致、跨天换号、换 Key 或换用户即不同；粘性会话仍随 `gateway_state` 落盘；没有任何线索时保持原行为（首条用户消息哈希）；显式标识原样使用，跨 Key 共享粘连记录这一点未改 | yreidev | P1 | S | 2026-12-18 完成，tests/test_gateway_session_headers.py（含两个账号的粘连路由） |
| F46 | 模型级错误处置：限流 / 余额不足 / 登录失效分别处置、自动换号重试；冷却账号定时测活提前恢复 | ✅ 冷却/熔断已有；自动测活：冷却中账号按 `gateway_probe_minutes`（默认 30 分钟）只读 probe，恢复即提前出冷却并记 `gateway_recovered` 通知（网关事件组、当天去重）；no_session 标失效、restricted 标受限；余额耗尽到早上的不测；调度器每 5 分钟扫一轮，面板显示下次测活 ETA | yreidev、workbuddy2api-panel | P1 | S | 验收：tests/test_gateway_probe.py 10 项（候选节流 / 恢复 / 熔断计数清除 / 状态清理 / 异常容错 / 调度短路由） |
| F47 | 流式 / 非流式统一：出站强制 stream、SSE 白名单重建、非流式本地聚合 | ✅ | linguo、yreidev | — | — | 已实现 |
| F48 | 推理模型兼容：`reasoning_content` 回填、thinking 块、effort 档位、工具调用还原 | ✅ 推理链、工具调用还原、effort 档位归一已做（2026-12-19 / 2026-12-20） | linguo、TraeWorkAssistant | P1 | M | 工具调用还原在 `backend/app/gateway/tooltext.py`，识别规则写在模块头（宁可不认、不乱猜）：`<tool_call>{...}</tool_call>` / `<tool_calls>`（大小写不敏感、块内可放 `{"tool_calls":[...]}`）、```tool_call 代码块、整段正文就是一个带 `tool_calls` 数组的 JSON；name 取 name / tool / function.name，arguments 取 arguments / parameters / input / args（字符串要能 `json.loads`，否则整块留作正文），id 由 name+arguments 算 sha1 前 12 位（流式与非流式一致）。**只在这个请求声明了 `tools` 时启用**；解析不了的块原样留在正文里。非流式在 `_complete` 还原并改收尾原因为 `tool_calls`；流式用 `StreamFilter` 把被切开的分片先扣住、凑齐再发"开始 + 参数增量"两帧，没收尾的一律当正文吐出。验收：`tests/test_tooltext.py` 13 项 + `tests/test_gateway.py` 5 项（非流式还原、没声明 tools 时不动、跨帧还原、半截标记当正文、Anthropic 出口变 `tool_use`）。**effort 档位（2026-12-20 补）**：`internal.effort_of` 在归一时把三种入口的「想让它想多深」统一成 `ChatRequest.effort`（`""` 没指定 / `none` / `low` / `medium` / `high`）——OpenAI 读 `reasoning_effort`、Responses 读 `reasoning.effort`、Anthropic 优先读 `output_config.effort`、否则按 `thinking.budget_tokens` 分档（< 8192 low、< 32768 medium、其余 high，界线是可调的经验值）；`minimal`→low、`xhigh` / `max`→high、大小写不敏感，认不出的值当作没指定、不回 400。出站只有 Qoder 带上（`build_body` 归一值优先、为空退回请求里原样的 `reasoning_effort`，所以 openai 入口只有 minimal / xhigh / 大小写变体会变成归一后的 low / high，其余逐字节不变）；百度搭子照旧只透传调用方原样的 OpenAI 参数；WorkBuddy / Trae / CodeArts 没有证据表明上游接受这个参数，不默认往请求体里加（`upstreams/base.py` 模块头有说明）。验收：`tests/test_gateway_effort.py` 28 个用例函数（参数化后 123 项：三入口取值与边界、完整链路到 Qoder 请求体、badazi 不多出字段、不带档位的请求逐字段与改动前一致）+ 网关回归 250 项。未验证：真实 Qoder 上游对 low / medium / high 的实际表现没有真实账号核对；WorkBuddy / Trae / CodeArts 是否接受推理档位参数未知 |
| F49 | 联网搜索 / 生图 / web_search 工具代执行 | 🟡 路由表已含 search 模型 | TraeWorkAssistant、yreidev | P2 | M | 把上游搜索接口包成 Anthropic Messages 兼容形态，Codex 走 MCP |
| F50 | 企业号模型目录：按账号拉取企业开通模型，只派给有该模型的号 | ❌ | yreidev | P2 | M | 企业号专属模型（如 Claude）自动路由 |
| F51 | 对话隐私头（`X-Private-Data`） | 🟡 可配置但默认不发：网关设置新增「自定义出站请求头」（`gateway_extra_headers`，`Name: value` 行或 JSON 对象；保存时校验头名 token / 值无换行；不覆盖适配器已设的同名头，不注入 host 等传输层头）+「加上禁止训练头」预设（`POST /api/gateway/privacy-headers` 写入 `X-Private-Data: true`）；取值 `true` 是自定的，没查到官方约定；对签名上游（CodeArts）签名后追加的头是否被接受未验证 | yreidev | P2 | S | 2026-12-18 完成，tests/test_gateway_session_headers.py |
| F52 | 网关观测：每请求一行表格日志（TTFB / token 速率 / uid）、`/healthz` 标识、请求日志筛选 | ✅ 面板「请求日志」每请求一行（时间 / 池·模型 / 账号 / Key / 协议 / 状态 / TTFT / 耗时 / 入出 tokens / tok/s / 错误）；筛选：成功 / 失败、今天 / 7 天 / 30 天 / 全部时间、池下拉、关键字（模型 / 错误码 / 错误信息，LIKE 通配符已转义）；分页 25 条/页并显示「第 x–y 条，共 n 条」；`GET /api/gateway/requests`；`/healthz` 池健康已有（F85） | linguo、yreidev | P1 | S | 2026-12-18 完成，tests/test_gateway_logs.py 10 项 |
| F53 | 模型限流探测（账号 × 模型配额）与一键复活 | ✅ 账号级测活 / 一键复活已有；本轮补上已观测的模型级 429：网关把普通 429 只记到「账号 × 模型」，同账号其他模型继续可选，账号级 5xx / 401 / 403 和余额耗尽仍冷却全账号；成功只清本次模型，会话粘连不会绕过模型冷却，状态落 `gateway_state` 重启仍在；健康面板列出每个模型的冷却倒计时，手动复活一次清账号与全部模型冷却，账号测活只清账号级、不误清没有实测的模型倒计时。验收：`tests/test_gateway_model_limits.py` 8 项 + 网关联动回归。**主动模型配额探测（2026-12-20，第十三轮）**：`gateway/quota_probe.py` + `POST /api/gateway/pool-health/{account_id}/probe-models`（body 可带 `{"models": [...]}`；不带就用该账号冷却中的模型 + 路由里指向本池的模型 + 本池近 30 天用过的模型，最多 10 个）。每个模型发一次 `max_tokens=1` 的最小请求（1 条 user 消息 "hi"）：正常回帧 → `ok` 并清该模型的冷却；429 → `limited` 并记该模型冷却（Retry-After 照旧钳 [60 秒, 7 天]）；401/403/余额耗尽/5xx → `expired` / `restricted` 等并在账号状态上标失效 / 受限（同正常转发）；模型未注册 / 参数错（11102 等）→ `error` 不改冷却；缺凭据 / 连不上 / 超时 → `error` 不改冷却。不写 `gateway_usage`、不挂调度；面板「账号池健康」每行加「测模型配额」按钮（点了先 confirm 说明会消耗真实额度，结果弹窗逐模型列出）。验收：`tests/test_gateway_quota_probe.py` 8 项（假上游回放）+ `tools/verify_quota_probe.py` 14/14（临时数据目录 + headless 浏览器 + 本机假上游）+ 真实账号联调（REAL-WORLD 第 89 条：workbuddy #5 `hy4` 200 可用；`hy4-preview` / `hy4-preview-f` 上游 400/11102 已弃用、不算账号故障） | NextAgentX | P2 | M | 2026-12-20 主动模型配额探测 |
| F54 | 网关 IPv4/IPv6 与多池跨域合池（cn_first / merge / off） | 🟡 跨域合池那半已做（2026-12-19）；IPv4 / IPv6 地址族多池没做 | yreidev | P1 | M | 跨域合池见 F05（面板选策略、请求按策略路由，已验收）；IPv4 / IPv6 部分需要真实网络条件（同一上游按地址族分组、按家族挑号与计冷却），本轮没做，也没有可验证的环境 |
| F55 | 网关凭据批量导出与迁移（导出只含 token 可选、二次确认） | ✅ 口令加密备份与定时自动备份都带网关数据：网关 Key 按库里的存法原样导出（哈希、提示、标签、配额、模型 / 池范围、到期，库里没有明文）、模型路由表（是一项网关设置）、全部网关设置、子 Key 的账号白名单（导入时按「平台 + 别名」改写账号 id，对不上的跳过并计数）。规则：不含凭据的包里 Key 一律按「禁用」带过去（本机同名账号若已有凭据，否则等于凭空放开访问），自定义出站请求头整项不导（值是手填的自由文本，可能夹着密钥）；多用户下 Key 按 owner 隔离，网关设置是全局的、仅管理员导出 / 还原。没有「只导网关」的单独文件；运行态（冷却 / 熔断 / 粘连）不导 | NextAgentX、yreidev | P2 | S | 2026-12-19 完成，tests/test_backup_gateway.py 12 项（含跨 owner 的覆盖导入） |
| F107 | 百度搭子接入 API 网关池：Cookie 换 app token → 云端 OpenAI 兼容网关，流式 / 非流式、401 刷新重试、模型目录、`badazi/模型` 前缀 | ✅ 真实账号 #11 非流式与流式联调通过，usage 正常落库 | 自研（参考同作者 dumate2api MIT） | P0 | M | 账号池第五个上游；凭据与签到 / 本机导入共用；`/v1/models` 列出云端可用模型 |

### 3.6 账号管理与客户端切换

| # | 功能 | 状态 | 来源 | 优先级 | 工作量 | 说明 / 验收 |
|---|---|---|---|---|---|---|
| F60 | 账号分组 / 标签 / 多选批量操作 | ✅ 分组 / 标签 / 多选批量（f8454af） | TraeWorkAssistant、NextAgentX | P0 | M | `accounts` 加 `group`/`tags`；分组批量签到、启停、删除、导出 |
| F61 | 账号回收站（软删除，30 天可恢复） | ✅ 删除改软删除（status='deleted' + deleted_at/deleted_prev_status），列表/详情/批量/任务/网关/积分/待办/统计全部隐身；回收站页可恢复（回到删除前状态）/彻底删除/清空，超 30 天启动与打开列表时自动清理 | NextAgentX | P1 | S | 2026-12-18 完成，tests/test_trash.py 10 项 |
| F62 | 自动发现本机客户端账号并一键入池（多客户端扫描） | ✅ `GET /api/import/scan-all` + `POST /api/accounts/import-batch`（自动跳过重复）+ 面板「发现本机账号」 | TraeWorkAssistant、CreditDaddy | P1 | S | `POST /api/import/scan-all` + 面板"发现 N 个本机登录态"卡片，勾选批量导入 |
| F63 | 登录态切换：快照管理 / 回滚 / 客户端关停处理 / 切换进度 | ✅ 百度搭子客户端已接入（F108） | TraeWorkAssistant、NextAgentX | — | — | 已有（未对真实客户端做写路径验证） |
| F64 | 设备标识隔离与重置（Trae 6 层设备号、豆包快照切换） | 🟡 已有设备号提取 | TraeWorkAssistant | P2 | L | 涉及"生成/重置设备标识"——与 §3.4 红线冲突，先做"每账号独立设备号派生"的只读方案，重置需人工确认 |
| F65 | WorkBuddy 客户端热切换（免重启） | ❌ | CreditDaddy、ddGuo | P2 | M | 观察客户端是否有热加载信号，否则仍走退出-写入-重启 |
| F66 | 账号登录态过期提醒 + 一键重新登录 | ✅ | CreditDaddy | — | — | 已有待办 + 浏览器登录 |
| F67 | 账号卡片/表格双视图与程序位切换 | ✅ 账号页右上角「表格 / 卡片」chip 切换（localStorage `aic_acct_view` 持久化）；卡片（auto-fill 网格，移动端单列）展示头像、别名、@平台用户名、平台、分组 / 标签、今日状态（含需浏览器登录）、今日获得积分、签到前后积分、累计 / 连续天数、成功 / 失败数、通道与操作按钮；表格与卡片共用同一套显示要素；搜索 / 筛选 / 批量勾选在两种视图下都可用；每账号指定签到通道（程序位）此前已有 | NextAgentX | P2 | M | 2026-12-18 完成，真实浏览器验证 13 项 |
| F68 | 客户端权限诊断（macOS 钥匙串 / 磁盘访问） | ✅ POSIX `.secret.key` 权限位检查已有；macOS 新增 `macos_keychain` / `disk_access` 两项 doctor 检查：用不会主动弹授权框的 `security list-keychains -d user` / `default-keychain -d user` 核对用户钥匙串与默认项，逐个尝试列举桌面 / 文稿 / 下载目录；命令缺失、失败、超时或被 TCC 拒绝都给 warn 与对应修复路径，Windows / Linux 不加这两项。验收：`tests/test_doctor.py` 4 项（非 macOS 跳过、正常配置、失败 / 拒绝、缺命令 / 超时）。未验证：Windows 上只用注入的回放结果验证，未在真实 macOS 上核对 TCC 文案与目录行为 | NextAgentX | P2 | S | 2026-12-19 完成 |
| F108 | 百度搭子 DuMate 接入客户端账号切换：auth.json 账号档案探测 / 多档案直接切换 / 仅快照 auth.json + .cookie-key / 六步切换与回滚 | ✅ 真实客户端只读探测两个档案（我谁敌 / usecanwe777），切换流程在假 auth.json 上完整跑通 | 自研（本机客户端实际布局核对） | P0 | M | 客户端账号页显示已保存账号档案，可直接切到另一个档案，无需重新登录 |
| F109 | 百度搭子真实积分：`quota_overview` 可用余额（total-used）与积分包明细，签到成功后自动刷新 | ✅ 真实账号 #11 回读 4529 积分（total 15690 / used 11160.63，14 个未用完的包），已回填账号 #11 快照 | 自研（参考 dumate2api MIT） | P0 | S | 积分中心显示平台真实可用积分，不再只是本地签到流水推算 |
| F110 | 积分中心 / 签到明细「平台真实积分」详情页：平台通道标签 + 左侧账号列表（账号名称 / 平台用户名 @username / 平台 / #ID / 通道 / 今日状态 / 来源）+ 右侧账号详情；余额、积分包（含到期）、近 N 天消耗与发放逐笔流水；真实积分包过期日同步进过期清单；所有平台 / 通道统一入口；详情内可改账号名与切换签到通道 | ✅ 参考 TraeWorkAssistant / CreditDaddy / NextAgentX 工作台重设计；百度搭子完整明细（#11 5029 分 / 15 个未用完包 / 892 笔消耗 / 19 笔发放）；默认 `points_detail` 覆盖所有 HTTP 适配器（Trae #7 2810、WorkBuddy #5 439、豆包 #12/#13 2700 等实测；无余额接口平台明确说明）；账号指定客户端通道也能用 HTTP 读积分；演示账号隐藏且已从真实库清理（备份在 data-backup-20261218-before-demo-purge） | 自研（参考 dumate2api MIT） | P0 | M | 积分中心不再混杂演示数据；多账号按名称、平台用户名与平台通道清晰区分；用户名取自 JWT / 本机客户端真实登录信息 |
| F111 | 豆包真实积分发放流水（quota/records） | ✅ `DoubaoAdapter.points_detail()` 覆盖基类默认：余额取活动详情的 `progress.total_amount`；发放流水取 `/alice/ug/campaign/quota/records/`（`create_time_ms` 毫秒、`amount`、`task_code` / `task_name`、`record_id`）——按 days 窗口过滤、按 limit 截断、最新在前（source=task_name、change_type=task_code、package_id=record_id）。逐笔消耗 / 积分包 / 到期日没有接口，如实标注不支持（不拿本地账本冒充）。真实账号 #12 实测：balance 2900、30 天 13 条发放、最近 3 条 daily_signin 200 点。验收：`tests/test_b_tier.py` 新增 2 项（REAL-WORLD 第 97 条） | 自研（F110 扩展） | P2 | S | 2026-12-20 豆包真实发放流水 |

### 3.7 界面与交互

| # | 功能 | 状态 | 来源 | 优先级 | 工作量 | 说明 / 验收 |
|---|---|---|---|---|---|---|
| F70 | 暗色模式 / 主题切换（浅 / 深 / 跟随系统） | ✅ 深浅主题切换（f8454af） | TraeWorkAssistant、yreidev、NextAgentX | P0 | M | CSS 变量 + `prefers-color-scheme`；图表同步适配 |
| F71 | 全局搜索与快捷键（`⌘K` / `Ctrl+K` 跨页搜索） | ✅ 顶部「搜索」按钮与 Ctrl+K / ⌘K 呼出弹窗；一个关键词同搜账号（别名 / @用户名 / 平台 / 分组 / 标签）、任务（名称 / cron / 动作）、通知记录（标题 / 正文 / 事件）、网关请求日志（池 / 模型 / 错误码 / 错误信息）与任务执行日志；分组展示、每组最多 5 条、↑↓ 选择 / Enter 打开（账号开签到明细、任务日志开执行日志、网关请求带池+模型筛选跳网关页）/ Esc 关闭；`GET /api/search?q=&limit=` 多用户按 owner 隔离、LIKE 通配符转义 | NextAgentX | P1 | S | 2026-12-18 完成，tests/test_search.py 6 项 |
| F72 | 移动端适配与底部标签栏 | ✅ | — | — | — | 已有（≤600px） |
| F73 | 托盘图标：一键签到、账号状态浮窗、结果通知 | ✅ 托盘、一键签到、结果通知、账号状态都已在 Windows 上实际跑通；macOS / Linux 未验证 | CreditDaddy、NextAgentX | P1 | M | Tauri 2 的 `tray-icon`：托盘菜单「打开面板 / 立即签到 / 退出」，图标直接用应用图标，左键单击显示窗口；关窗改为收进托盘（后台任务照常跑，第一次收起时弹一条提示），托盘「退出」才结束并回收后端；「立即签到」是让面板点一下顶栏的按钮，走和手点一样的进度弹窗；后端没起来时（错误页）关窗照常退出；APK 仍用原有系统通知。只在 Windows / macOS 目标上开（Linux 的 CI 构建机没装 appindicator 开发库，要开得先改 CI）。`cargo build`（debug）通过；用一次性标识的调试壳在 Windows 上实际跑过（临时数据目录）：关窗后窗口隐藏、进程与后端都在；托盘图标在系统溢出区里，左键点它窗口重新显示；菜单三项齐全，「立即签到」让面板签了一次（签到记录落库），「退出」后壳和后端一起结束（REAL-WORLD 第 68 条）。未验证：真实鼠标右键打开菜单（模拟鼠标在 Win11 溢出区里不生效，改用给托盘窗口发回调消息）、macOS、Linux（没开托盘）。**账号状态浮窗（2026-12-19 补齐）**：后端 `desktop_main.py` 启动后立刻、之后每 30 秒算一份摘要（四个数字和总览页同口径：账号总数 / 启用数 / 今日成功 + 已签 / 今日有问题的记录数，外加各平台「已签 / 启用」，只算启用的账号；只有数字和平台名，不带账号别名），内容变了才打一行 `AIC_STATUS {...}`；壳收到后改菜单顶部那一行（今日已签 x / y，有失败带「，失败 n」；没有账号 / 没有启用的账号各有各的文字）、「各平台状态 ▸」子菜单和托盘悬停提示——只改菜单项文字、往子菜单里增减行，不整份重建菜单（Windows 上托盘是拿着菜单句柄弹出来的，`set_menu` 会把正开着的右键菜单销毁掉）；后端没起来时那一行写「账号状态不可用（后端没起来）」。验收：`cargo test` 2 项、`tests/test_device_notify.py` 12 项（其中 5 项是账号状态）；一次性标识的调试壳在 Windows 上实际跑过三种数据，并在壳开着时改数据看到菜单跟着变（REAL-WORLD 第 70 条）。未验证：悬停提示没有真的悬上去看 |
| F74 | 系统通知 / 桌面通知 | ✅ 桌面端已实现，Windows 上实际看到过系统通知；安卓系统通知原有 | CreditDaddy | P2 | S | 做法：后端 `services/device.py` 在桌面壳下（`AICTRL_HOST=desktop` 且 stdout 是管道）把事件通知写成一行 `AIC_NOTIFY {"title","body"}`（纯 ASCII、先过 `runlog.redact` 脱敏；日报不发；stdout 是终端时不打），Tauri 壳读后端 stdout 的线程在就绪后继续读，收到即用 `tauri-plugin-notification` 弹系统通知——走壳不走页面，窗口收着也照常；沿用「通知与平台」里的事件开关。`tests/test_device_notify.py` 7 项 + Rust `cargo test` 协议解析 1 项；`cargo build`（debug）通过；用真实入口 `desktop_main.py` 起子进程核对协议（签到遇到登录失效 → 收到「登录失效：演示掉线」）。系统通知在 Windows 上真正弹出来过（一次性标识的调试壳、临时数据目录：关窗收进托盘时的提示通知，和事件通知走壳里同一个函数，截图核对）。未安装的 exe 上吐司的标题显示成了启动它的程序名（「Windows PowerShell 5.1」），安装包装好之后显示的应用名没有看过。未验证：事件类通知的吐司没有单独截图（只核对到协议行与壳不报错）、安装后的桌面应用、macOS / Linux、点通知回到窗口 |
| F75 | 面板一键更新 / 版本提醒 | ❌ | yreidev、NextAgentX | P2 | L | Tauri updater + 桌面版；Android 应用内更新（需签名方案） |
| F76 | 操作日志页（筛选/复制/打开目录/清空） | ✅ 运行日志落文件：数据目录 `logs/run.log`（2 MB 轮转留 3 份）+ 内存缓冲 500 条，重启时预读文件末尾；桥接挂在根记录器和 `uvicorn` 日志器上（uvicorn 默认日志配置把 propagate 关了，只挂根记录器抓不到它的告警），每次 install() 补挂；记接口未处理异常（500，含异常栈，不记请求体与查询串）、调度器里通知重发 / 网关测活 / 自动备份三个维护作业的异常、每次任务运行的一行摘要（有失败记为警告）、网关的意外异常（带异常栈）、服务启动 / 停止；面板「运行日志」页按至少级别 / 时间范围 / 关键词筛选，5 秒自动刷新、刷新、清空（二次确认）；`GET` / `DELETE /api/runlog`，多用户下仅管理员（没登录 401、普通用户 403，有用例）、导航里只对管理员显示。**客户端账号的建档 / 切换 / 回滚各记一行（2026-12-19）**：成功且中间没有告警是信息，失败或哪一步有告警是警告，没点确认的切换不记。**复制、打开目录已补（2026-12-19）**：「复制」把当前列表（按筛选后的样子）复制成纯文本，每行 `时间 级别 [来源] 内容`（局域网 http 下没有 `navigator.clipboard` 时退回 `execCommand`）；「打开目录」由后端在文件管理器里打开 `数据目录/logs`（`POST /api/runlog/open-folder`，仅管理员，多用户下进审计；安卓壳没有桌面可开——按钮不显示、接口 422；系统里没有 `xdg-open` 时回 422 并说明日志在哪），读取接口多带 `folder` / `can_open`，页脚写出目录 | NextAgentX | P1 | M | 2026-12-19 完成，tests/test_runlog.py 35 项（含按 uvicorn 默认日志配置仍能抓到、被清掉后补挂、按系统挑打开方式、安卓不开、多用户 401 / 403 与审计、客户端账号切换结果记日志），真实浏览器验证（复制后剪贴板里的内容、打开目录、英文界面） |
| F77 | 主题色 / 密度 / 字体大小偏好 | ✅ 设置页「外观」卡片：5 种主题色（默认蓝 / 翡翠绿 / 琥珀橙 / 玫红 / 紫罗兰，浅色与深色主题各自适配 `--accent*` 变量）、界面密度（舒适 / 紧凑：压缩内容间距、卡片内边距、表格行高、列表行高）、字体大小（小 94% / 标准 / 大 108% 整页 zoom）；localStorage 持久化（`aic_accent` / `aic_density` / `aic_font`），index.html 内联脚本首屏前应用；点选即时生效不重绘整页 | TraeWorkAssistant | P2 | S | 2026-12-18 完成，无后端改动（全量 843 项仍通过）；真实浏览器验证 18 项 |
| F78 | 数据面板首页自定义卡片显隐 | ✅ 显隐已做：设置页「外观 → 首页卡片」6 个开关（指标卡 / 签到趋势 / 余额趋势 / 待办 / 即将过期 / 任务条），localStorage `aic_dash_cards` 持久化，总览页按偏好不渲染被隐藏的卡片，全隐藏时显示兜底提示；排序已做（2026-12-19）：排序列表用箭头上下移，顺序存 localStorage（aic_dash_order），总览页六块按顺序放进同一个两列网格（指标卡 / 任务条占整行），显隐开关跟着顺序排 | CreditDaddy | P2 | S | 2026-12-18 完成，真实浏览器验证 14 项；排序 2026-12-19 完成，真实浏览器验证 |
| F79 | 网站 i18n（简体中文 / English） | ✅ 全部页面已英文化（2026-12-19）：登录、导航与顶栏、总览、账号、积分中心、任务、抽奖面板、API 网关、运行日志、客户端账号、通知与平台（含设置页全部卡片）、用户与审计 | NextAgentX | P2 | M | 做法：零构建的面板没有编译期文案替换，改在 DOM 层翻译——页面代码照旧写中文；`js/i18n.js` 在英文界面下把文字节点和 title / placeholder / aria-label / alt 里登记过的中文换成英文，MutationObserver 跟上之后的动态渲染，confirm / prompt 的文字也过一遍；字典是 `js/i18n-en.js`（整句 + 正则样式，含后端生成的待办标题与状态文字），用「 · 」接成的整句逐段翻（顿号「、」接成的列表只有每段翻完都不含中文时才按列表翻，英文用逗号接）。语言存 localStorage（`aic_lang`：zh / en），没存过时浏览器语言以 en 开头就用英文；设置页「外观 → 语言」可切（存偏好后整页刷新），`<html lang>` 与页面标题跟着变。不翻译 script / style / textarea 和标了 `data-i18n-skip` 的元素（账号名、任务名、分组、标签、客户端档案名等用户数据）。新增界面文字时在字典里补一行即可。「其余页面」（积分中心、API 网关、通知设置 / 通知与平台、客户端账号、用户与审计、抽奖面板）已于 2026-12-19 补完，每页在临时数据目录 + headless Edge 切到 English 看过（REAL-WORLD 第 78 条）；渠道名 / 字段标签 / 能力说明 / 成长中心说明 / 存储用途说明 / 告警事件说明等后端固定文字也一并登记进字典（`BACKEND_ORIGIN` / `RUNTIME_JOINED`）。`tests/test_i18n.py` 6 项（字典格式、每条中文都还出现在前端或后端源码里、加载顺序、用 node 实跑翻译核心函数，含顿号列表不半翻的断言）；真实浏览器实测（REAL-WORLD 第 69、78 条）。已知局限：用户数据正好和某条界面文字一模一样、又没标不翻译时会被翻掉；后端生成的动态长句（探测消息、客户端注释、审计详情、平台说明的 title、通道说明、错误信息）和日志内容不翻；平台 / 客户端品牌名保留原文；英文更长，账号页操作列在 1280 宽下要横向滚动；只看了深色主题与桌面宽度，安卓 / Tauri 壳里没试 |

### 3.8 数据、备份与运维

| # | 功能 | 状态 | 来源 | 优先级 | 工作量 | 说明 / 验收 |
|---|---|---|---|---|---|---|
| F80 | 定时自动备份与一键还原 | ✅ | — | — | — | 已做（本机密钥、保留份数） |
| F81 | 跨机迁移：口令加密备份 + 只含非凭据的导出 | ✅ 口令备份 + 导出预览（`POST /api/backup/plan` → 面板弹窗显示账号 / 设置 / 自定义平台数量与是否含凭据，确认后才加密导出）+ 不含凭据导出（`include_credentials=false`：账号只导平台 / 别名 / 状态元数据，通知密钥类设置不导，不含任何 token / Cookie / Webhook 地址 / 密码；仍用口令加密）；导入预览标明「不含凭据 / 含凭据（n 个）」 | NextAgentX | P1 | S | 2026-12-18 完成，tests/test_backup_export.py 4 项 |
| F82 | CSV / 数据导出（流水、签到记录、账号清单） | ✅ 流水 / 签到 / 账号清单 / 任务运行日志 CSV，均支持时间范围参数；另加网关请求日志 CSV（`/api/gateway/requests.csv`，沿用请求日志筛选，最多 1000 条、不含凭据） | qd-today | P1 | S | 加账号清单 CSV、任务执行日志 CSV；导出支持时间范围 |
| F83 | 应用内升级（旧 JSON → SQLite、备份迁移） | ✅ | TraeWorkAssistant | — | — | 已有迁移机制 |
| F84 | Docker 多后端/单文件部署、Linux systemd 一键安装 | ✅ `deploy/ai-control.service` 单元模板 + `tools/install_systemd.sh`（建系统用户 / tar 同步代码排除数据与构建产物 / venv 装依赖 / sed 填占位符写 `/etc/systemd/system/ai-control.service` / daemon-reload + enable + restart，支持 `--dir --port --user --data-dir --host --no-start`；`ProtectSystem=full`、`NoNewPrivileges=true`、`PrivateTmp=true`、优雅停机 30s、口令走 `/etc/ai-control.env`） | yreidev、workbuddy2api-hub | P2 | S | 2026-12-18 完成，tests/test_deploy_template.py 2 项 |
| F85 | 健康检查与探活接口（池健康、队列、调度） | ✅ 公开 `/healthz`（聚合池健康 / 冷却数 / 最近错误码 / 调度器，无敏感字段） | linguo、yreidev | P1 | S | `/healthz` 返回各池可用账号数、冷却数、最近错误；供反向代理/LB 使用 |
| F86 | 优雅停机与在途请求排空 | ✅ | yreidev | — | — | 已有（uvicorn） |
| F87 | 数据目录占用 / 日志轮转 / 清理策略 | ✅ 数据占用与清理已做：`maintenance.storage()` 按用途拆分占用（数据库 / 自动备份 / 截图 / 浏览器配置 / 其他）+ 设置页「存储占用与清理」卡片；`maintenance.cleanup()` 一键清理回收站超期账号 / 7 天前截图 / 90 天前网关用量 / 超出的自动备份并回报释放字节数；网关用量此前没有任何调用方清理（prune 未接线），现在启动时清一次（main.py）+ 手动清理；日志文件轮转随 F76 落地（2026-12-19 更正）：运行日志写在 `数据目录/logs/run.log`，2 MB 一轮转、留 3 份（2026-12-20 更正：轮转按编码后的字节数算，此前按字符数算、中文多时文件能超出上限三倍；`tests/test_runlog.py` 有用例），面板「运行日志」页清空时一并删掉；stdout / journald / logcat 照旧 | NextAgentX | P1 | S | 2026-12-18 完成，tests/test_storage_maintenance.py 3 项 |
| F88 | 诊断包导出（脱敏日志 + doctor 报告 + 配置快照） | ✅ `GET /api/diagnostics/export`（多用户仅管理员）返回 `aicontrol-diagnostics-YYYYMMDD-HHMMSS.zip`：README + doctor.json（自检报告）+ config.json（脱敏配置快照：通知密钥只留 set 标记、邮箱打码、网关 Key 只留元信息不含 hint/hash）+ stats.json（数据表行数 + 平台×状态账号计数，不含别名）+ health.json（`/healthz` 同源）；面板「通知与平台 → 诊断包」一键下载 | NextAgentX | P2 | S | 2026-12-18 完成，tests/test_diagnostics.py 3 项 |
| F89 | OAuth / 凭据导入导出兼容通用迁移格式 | ❌ | CreditDaddy | P2 | S | 可选：兼容标准 OAuth 迁移 JSON |

### 3.9 多用户与安全

| # | 功能 | 状态 | 来源 | 优先级 | 工作量 | 说明 / 验收 |
|---|---|---|---|---|---|---|
| F90 | 多用户 + 角色 + 审计日志 | ✅ | luoyechenfei | — | — | 已有 |
| F91 | 面板访问密码 / 防爆破 / 限流 | ✅ | CreditDaddy | — | — | multi 登录失败限速已有；single 可配 `API_TOKEN` |
| F92 | Host 头校验 / CSRF / IP 白名单 | ✅ `AICTRL_ALLOWED_HOSTS` + 写请求 Origin 同源校验 + 网关 `gateway_ip_allowlist`（IP / CIDR） | CreditDaddy、yreidev | P1 | S | 非环回监听时校 Host、Origin；网关 IP 白名单配置 |
| F93 | 安全响应头（CSP 等） | ✅ CSP / X-Content-Type-Options / X-Frame-Options / Referrer-Policy / Permissions-Policy | linguo、yreidev | P1 | S | 面板响应加 CSP / X-Content-Type-Options / Referrer-Policy |
| F94 | 本地加密保险库（DPAPI 保护的主密码） | ✅ **Windows DPAPI 保护 `.secret.key` 已做（2026-12-21，第三十二轮，用户「全部权限」）**：`app/security.py` 把新的 `.secret.key` 写成 `b"AIC-DPAPI1\n" + CryptProtectData(密钥)`（当前 Windows 用户范围、`CRYPTPROTECT_UI_FORBIDDEN`、先做 DPAPI 往返校验再原子写盘）；老的明文密钥照读 → 往返校验后原子迁移成 DPAPI 包装（失败保持明文）；`secret_key()` / `read_key_bytes()` / `key_protected()` 与 `SecretKeyError`（DPAPI 换了 Windows 用户 / 机器时明示）；`gateway/pool.py` 的 HMAC 密钥与 `doctor` 的 secret_key 检查改用上述函数（不再直接读文件原始字节），doctor ok 消息标「（Windows DPAPI 保护）」。Linux / Android / macOS 照旧明文（没有 DPAPI）。验收：`tests/test_security_dpapi.py` 8 项（真实 Windows DPAPI 往返、新密钥包装、老明文兼容 + 迁移、损坏 blob → SecretKeyError、非 Windows 回退、pool 取未包装密钥、doctor 报 DPAPI）；真实数据拷贝验证：明文 44 字节 → DPAPI 315 字节、文件不含明文密钥、11 个账号凭据解密 OK、加解密往返正常。跨机迁移仍走口令备份（`backup_service` 对 DPAPI 透明） | TraeWorkAssistant | P2 | M | Windows 上密钥落盘由当前 Windows 用户的 DPAPI 保护 |
| F95 | 凭据脱敏日志白名单（写盘前脱敏 token/JWT/Bearer） | ✅ 运行日志在写盘和进缓冲之前统一脱敏（`runlog.redact`）：JWT、Bearer / Basic、敏感键的值（查询串 / JSON / k=v）、Cookie / Authorization 头、PEM 私钥、32 位以上的十六进制与 base64 长串一律换成 ***；cron、URL 路径、短 ID 这些普通文本不动。**其它出口也接上了（2026-12-20 补）**：平台返回的错误文字除了进运行日志，还会落进任务执行日志、动作记录（`action_records.detail_json`）、签到记录（`checkin_records.detail_json`，经 `/api/checkins` 原样返回、也进备份）、通知记录并经通知渠道发到外部、网关请求日志——这几处现在都在落库 / 外发之前过同一套脱敏（`task_service._log` 与任务收尾的 `results_json`、`runner._save`、`checkin_service._record_detail` / `_outcome`、`notifier._insert` / `_record` / `deliver`、`gateway/usage.record`；整包结构用 `runlog.redact_deep`）。动机是断网时 httpx 的异常文字带着完整请求地址，查询串里就有 `access_token`，以前会原样进执行日志和通知正文。通知发送失败的判定仍看原始错误文本（关键词不受脱敏影响），只有落库和回给面板的那份是脱敏后的 | NextAgentX、tslshuli | P1 | S | 2026-12-19 完成，tests/test_runlog.py 里 18 组脱敏用例 + 写盘后回读文件确认不含原令牌；2026-12-20 补：`tests/test_redact_exits.py` 9 项（真实 Trae 适配器 + 回放器抛带令牌的连接异常：执行日志、签到记录、返回值、动作记录、任务收尾的 `results_json`（内存里 unit 的 detail 与单账号异常兜底的 message）、通知落库 / 外发正文 / 发送失败原因、先落 pending 再发送的记录、网关请求日志、普通文字不被误伤）。逐个核查过不到达凭据的出口：抽奖记录只存奖品名、审计日志只有本地文字、网关冷却状态只存类别、登录流程不落库文字、适配器的 `snapshot` 说明走 `runner._save`。已知局限：别名等用户数据长得像密钥（32 位以上带数字的 base64 串、`key: xxx` 形状）时在这些出口里也会被抹成 `***` |
| F96 | 写请求日上限与不可逆动作只查不做 | ✅ | 88lin、qingzhu | — | — | 成长中心已有 |
| F97 | 隐私授权窗口（隔离一次性浏览器会话） | ✅ 每个账号独立 profile；浏览器登录窗口在成功、取消、超时、窗口提前关闭时都会删除该 profile（Windows 只读文件先改权限再删，结束进程最多等两轮；路径为根目录 / 点目录时不删），安卓宿主应用内登录没有后端档案、显式跳过。验收：`tests/test_login.py` 2 项 + 浏览器登录 / 宿主登录 / B 档适配器回归 120 项。未验证：没有用真实 Chrome / Edge 观察进程退出后的实际删除，只通过假启动与临时档案回放 | CreditDaddy | P2 | S | 2026-12-19 完成 |
| F98 | 回调签名 / 外部联动（Webhook 回调、配额卡推送） | ✅ 自定义 Webhook 的出站签名与发送节流已做：可选 `webhook_secret`（加密落库、不回显），对实际发送的 UTF-8 原始 JSON 字节计算 HMAC-SHA256，密钥串为 `时间戳 + "." + 原始字节`，请求头带 `X-AIControl-Timestamp` / `X-AIControl-Signature: sha256=...`；可选 `webhook_min_interval`（0–3600 秒），同地址窗口内不并发、不丢通知，按剩余秒数排精确异步重发，失败的发送会归还窗口；未配置时保持旧请求不变。**配额卡（2026-12-20）**：`services/quota_card.py` 把当前额度汇总成版本化 JSON（`type/version/generated_at/window_days/total/platforms`，口径同 `/api/credits/by-platform`：演示与回收站账号不计、余额取每账号最近一天快照、没有快照记 unknown、不拿 0 冒充）；`GET /api/notify/quota-card` 预览（不发送）、`POST` 立即推（通知记录 event=quota_card，不属于告警、不弹安卓系统通知、不进「只看告警」筛选）；带配额卡的通知在 Webhook 的 JSON 里多一个 `card` 字段、签名覆盖整份字节，其它渠道发文字版；通知与平台页加「推送配额卡」按钮（预览弹窗 → 立即推送）。**接收端参考实现** `tools/webhook_receiver.py`（纯标准库，可自跑或照抄）：验签（按原始字节）、时间窗 ±300 秒（可调，0=关）、同一签名 2× 时间窗内只收一次（重放 409）、每来源 IP 60 次/60 秒（超了 429 + Retry-After）、请求体上限 64 KB。验收：`tests/test_quota_card.py` 7 项 + `tests/test_webhook_receiver.py` 6 项 + `tools/verify_quota_card.py` 15/15（临时数据目录、headless 浏览器点按钮、本机参考接收端验签收下配额卡、通知记录 quota_card/sent、同包重放 409、改一字节 401）；通知 / i18n 回归 147 + 6 项。**入站回调（2026-12-20，第十二轮，用户选 A）**：`POST /api/inbound/event`，不走面板令牌（`TokenMiddleware` 对 `web.INBOUND_PATH` 放行——single 的 X-AIC-Token 与 multi 的会话都不要求），自己验签；密钥 `inbound_secret`（加密落库、不回显、整台设备一份 `GLOBAL_KEYS`，多用户下只有管理员能设，没设 = 503 关闭）；算法同 Webhook 出站签名（`时间戳 + "." + 原始字节` 的 HMAC-SHA256）、时间窗 ±300 秒、同签名 600 秒内重放 409、每来源 IP 30 次/60 秒（429 + Retry-After）、64 KB 上限；只读白名单只有 `ping` 与 `quota_card`（返回配额卡 JSON），未知动作 400 并列出允许动作，没有任何写操作。通知与平台页加「入站回调」密钥输入（只给管理员 / 单用户看）。验收：`tests/test_inbound.py` 8 项 + `tools/verify_inbound.py` 15/15 + `tools/verify_multi_settings.py` 18/18（管理员看得到入站密钥框、普通用户看不到且改不动整台设备的值）+ 相关回归 85 项。未验证：没有连真实外部调用方（自写脚本 / n8n 等）联调；没有连真实外部接收端（n8n / Home Assistant / 自建服务）验签 / 限流联调；定时自动推送配额卡未做（只有手动推） | CreditDaddy | P2 | L | 2026-12-20 配额卡 + 参考接收端 + 入站回调 |

### 3.10 端形态与打包

| # | 功能 | 状态 | 来源 | 优先级 | 工作量 | 说明 / 验收 |
|---|---|---|---|---|---|---|
| F100 | Android 登录 WebView（内置 OAuth 授权页 + 拦截回跳） | 🟡 后端、安卓壳、面板三段都已实现，本机回放验证 + APK 构建通过；真机上没有完成过一次登录入池 | Liqevu324/trae-checkin-android | P1 | M | 做法：安卓上后端没有「系统浏览器 + 调试协议」这一套，改由宿主完成登录。后端新增 `app/logins/host.py`（`HostedLogin`）：`login_service.start` 在带应用内登录页的宿主上（能力矩阵 `login_webview`，只有安卓壳为真，且原生壳带 `openLogin`）不找浏览器，登记一次待完成的登录，把要打开的地址、要拦截的回跳地址、要读 Cookie 的地址交给壳（`AppBridge.openLogin`，不含凭据）；原生 `LoginActivity` 用 WebView 打开登录页，每次加载完、之后每两秒把「当前地址 + Cookie 快照」经 `PythonBridge` → `bootstrap.login_report` 报回，地址落到回跳地址（`/authorize`）时这条链接按「粘贴回调链接」同一条路交给流程；后端起巡检线程替面板轮询进度（设备授权要轮询平台），有了结论就落库（只落一次）、`loginDone` 通知壳关页，并把结论留给面板来读。Cookie 只在后端与登录流程之间流转，回给壳的只有 status / message。接口：`POST /api/login/complete`（交回登录态）、`POST /api/login/open`（重开登录页），取消沿用 `/api/login/cancel`（壳内走 `bootstrap.login_cancel`）；都是宿主级接口（多用户下没登录 401、普通用户 403），巡检线程和报回线程按发起人的 owner 作用域重新绑定，账号不会落到 owner_id=0。壳打不开登录页时按流程退回：回跳类、设备授权类照旧「自己打开链接」，Cookie 类（百度搭子、豆包）明说只能手填。面板：`start` 响应带 `host=webview` 时等待框只显示进度和「重新打开登录页 / 取消登录」，发起时提示「登录页已打开」，取消时登录恰好已成功则以成功为准；按宿主能力摆入口，安卓上不再显示「从本机客户端导入」「发现本机账号」；桌面 / 浏览器模式的响应只多出三个空字段，行为不变。验证：`tests/test_login_host.py` 36 项（五个平台的宿主流程、Cookie 报回与落库、回跳拦截、巡检线程（出错不退出、记一次运行日志）、并发只落一次、取消 / 超时 / 重开 / 清理、非法输入、多用户鉴权与归属、桌面行为不变、`bootstrap.py` 直连入口），`tests/test_i18n.py` 6 项；headless Chrome 冒烟 22 项（把后端伪装成安卓壳 + 假的原生壳，临时数据目录：等待框走应用内登录分支、没有登录链接和导入按钮、发起时提示、壳收到同一会话的 openLogin 且说明里没有凭据、重开、交回登录态后只建一个账号并自动收尾、取消、英文文案）；`tools/build_apk.py` 构建通过（JDK 17 + Android SDK 35 + Gradle，装在 worktree 的 `.toolchain/` 里：`BUILD SUCCESSFUL`，`LoginActivity` / `AppBridge` / `PythonBridge` 进了 dex，`app/logins/host.pyc` 同步进包，清单里声明了登录页）。未验证：真机上没有完成过一次登录入池——各平台登录页在 WebView 里能不能走完（有的站点会拦 WebView 的 UA、要靠 App 唤起）、回跳拦截、Cookie 读取、登录页被系统回收后的恢复、面板在后台时轮询被限速的表现，都只在回放里对过；APK 没有装到设备上跑过；英文界面下后端生成的等待提示仍是中文 |
| F101 | Android 应用内更新 / 版本检查 | ❌ | — | P2 | L | 检测新版本 + 下载 APK + 安装（需 FileProvider） |
| F102 | Tauri 自动更新与发布流程 | ❌ | yreidev | P2 | L | `tauri-plugin-updater` + 签名密钥 |
| F103 | macOS 公证（notarization）与正式签名 | ❌ | TraeWorkAssistant | P2 | M | Apple Developer 账号 + 公证脚本 |
| F104 | 多端数据同步 | 🟡 WebDAV 已做（2026-12-20）：每天本机自动备份之后，把一份口令加密的备份上传到自己的 WebDAV 目录（网盘 / NAS 的通用协议）；换一台设备填同样的地址和同步口令，就能列出云端备份并还原（默认只补本机没有的，勾选后整库覆盖）。只读写自己上传的 `aicontrol-sync-*.json`，目录里别的东西不读不删；云端保留最近 N 份（默认 10）；WebDAV 密码与同步口令加密保存、不回显；多用户下仅管理员。设置页「云端同步（WebDAV）」卡片：保存 / 测试连接 / 立即同步 / 刷新列表 / 还原。验收：`tests/test_sync.py` 37 项（内存版 WebDAV 回放 MKCOL / PUT / GET / DELETE / PROPFIND）+ 面板冒烟 `tools/verify_p14.py` 17/17。未做：S3；未验证：真实 WebDAV 服务、还原到第二台真实设备、英文界面的实际观感 | — | P2 | L | 各端数据独立；可选：WebDAV/S3 加密备份同步 |
| F105 | 浏览器扩展 / 油猴脚本 | ❌ | — | P2 | M | 捕获当前页面 Cookie / Token 一键导入本地面板 |
| F106 | 桌面壳托盘常驻与开机自启 | 🟡 Android 开机自启已有，桌面侧可补开机自启 | NextAgentX、TraeWorkAssistant | P2 | S | Tauri `autostart` 插件（用户可选） |

---

## 4. 建议排期

### 4.1 立刻可做（P0，1–2 周）

1. **F70 暗色模式**：纯前端改动，收益高，无需外部条件。
2. **F12 批量签到 + 多选 UI**：后端 API + 账号列表多选，直接解决"多账号逐个点"的痛点。（已完成：多选 + 批量操作 + 实时进度弹窗，2026-12-19，见 3.2 的 F12 行）
3. **F60 账号分组 / 标签 / 批量操作**：与 F12 同一批数据模型改动。
4. **F40 模型路由与别名**：网关从"裸模型名"升级为"公开模型 → 池/上游模型"的映射，解决同名模型覆盖。
5. **F10 成长任务事件链补全**：参考实现很成熟；注意只做真实事件上报、不伪造进度，动作做开关与限额。
6. **F20 真实通知渠道核对**：需要用户提供真实渠道凭据（或缺省视为待办）。
7. **F01 CodeArts 适配器补齐**：签到 + 余额 + 网关池，与已有 CodeArts 网关上游打通。

### 4.2 随后（P1）

- F15 领养 / 活动任务轮询；F11 任务模板；F13 七态结果与倒计时；F14 窗口轮询；F16 age-based 续期；F17 错峰间隔。
- F30 积分看板分平台；F31 积分包明细；F32 网关账号池健康面板；F41 子 Key 增强；F42 按号代理（L）；F44 出站头对齐；F45 粘性会话落盘；F46 冷却账号自动测活；F48 工具调用还原；F52 网关请求日志；F54 跨域合池。
- F61 账号回收站；F62 一键扫描全部本机账号；F71 全局搜索；F73 托盘；F76 运行日志页；F81–F82 导出增强；F85 `/healthz`；F87 日志轮转；F92–F93 安全头与 Host 校验；F95 日志脱敏；F100 Android 登录 WebView。

### 4.3 锦上添花（P2）

F04 新平台、F07 会话额度站点、F08 HAR 模板、F21 更多通知渠道、F24 通知重试、F35 Token 用量页、F43 HTTPDNS、F49 联网搜索 / 生图、F50 企业号模型目录、F51 隐私头、F53 模型限流探测、F55 网关凭据导出、F64 设备标识（仅派生不重置）、F65 热切换、F67 卡片视图、F68 权限诊断、F74 桌面通知、F75/F101/F102 更新、F77–F79 主题/i18n、F84 systemd、F88 诊断包、F89 迁移格式、F94 保险库、F97 隐私窗口、F98 外部联动、F103 macOS 公证、F104 多端同步、F105 浏览器扩展、F106 开机自启。

---

## 5. 红线与不做项

- 不做批量注册小号、转售额度、绕过平台风控或伪造任务进度（多个参考 README 也明确声明禁止）。
- 不做人机验证自动破解、隐身浏览器内核（verification 浏览器兜底只等待/通知人工）。
- 不生成或重置设备标识用于规避风控；设备号只做"每账号独立派生"的只读隔离。
- 指纹清洗 / 身份句改写只在参考实现中作为绕过内容审核的手段存在，本项目不采用。
- 非 MIT/AGPL/NOASSERTION 仓库只借鉴设计，不复制代码。

---

## 6. 现状差距速览（一句话）

| 维度 | aiControl | 头部队列项目（TraeWorkAssistant / workbuddy2api-panel / CreditDaddy） |
|---|---|---|
| 平台覆盖 | 8 个真实平台 | 10–15 条产品线（多 ZCode / mirasim / 妙手等） |
| 成长中心 / 任务自动化 | WorkBuddy 9 项 | WorkBuddy 17–19 项事件链 + 小程序 / 活动 |
| 网关 | 5 池 + 5 策略 + 三协议 + P50/P95 | 多平台池 + 模型路由 + 按号代理 + 企业模型目录 + 搜索 / 生图 |
| 账号管理 | 搜索 / 筛选 / 导入 / 登录 | 分组、批量、回收站、卡片视图、扫码 / PAT / 抓包导入 |
| 界面 | 深浅主题、主题色 / 密度 / 字号、托盘与桌面通知（Windows 实测）、Ctrl+K、卡片视图、运行日志页；界面语言简中 / English（全部页面，见 F79） | 暗色 / 多主题、托盘、`⌘K`、卡片视图、桌面通知 |
| 运维 | doctor、定时备份、Docker、APK、运行日志与脱敏、诊断包、systemd 安装模板、存储占用与清理、日志轮转 | 一键更新、诊断包、HTTPDNS、日志轮转、systemd |

> 本清单作为后续迭代依据；新增条目请直接在此文件追加编号（F107 起）。
