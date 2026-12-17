# aiControl × GitHub 开源项目功能融合计划

> 状态：**P0–P11 全部已实施（2026-12-14）**｜调研日期：2026-12-13
> 实施进度：P0 内核修正完成；P1 完成 Trae CN、WorkBuddy 国内版、Qoder（国内版 / 国际版）、百度搭子四个真实适配器；P2 完成任务体系（`run_action` 统一入口、WorkBuddy 成长中心逐项开关与写请求上限、阶梯补跑、任务编辑弹窗和逐项执行日志）；P3 完成通知与告警（邮件、飞书、企业微信等 9 个渠道，告警按账号和事件当日去重，日报定时发送、错过时补发）；P4 完成积分中心增强（每天余额快照与趋势、总览待办清单、连续天数口径、平台积分时效规则估算过期日、续期令牌寿命纳入提醒）；P5 完成"从本机客户端导入"和"浏览器登录"两条免手填路径（都是这四个平台），面板新增"添加账号"入口和命令行 `python -m app.cli`。P6 完成自定义平台（请求模板驱动，只允许 https，拒绝回环与链路本地地址）、口令加密的备份导出 / 导入（合并或覆盖），以及豆包、有道 LobsterAI、智谱清言三个适配器和豆包的浏览器登录；MiniMax Code、AgentRouter、千问办公没做（原因见 P6）。P7 完成通道层：宿主能力矩阵（`GET /api/capabilities`）、页面级 CDP 客户端与接管流程、界面点击（Windows）、WorkBuddy 信封解密与密钥获取（内存扫描 / `--inspect` / DPAPI 缓存）、wbipc 客户端代发、通道选择与回退、截图留证；客户端定位配置外置成 JSON，可在数据目录覆盖。WorkBuddy 的加密登录态现在能从本机客户端导入了（P6 时是"暂不支持"）。P8 完成 OpenAI 兼容网关：`/gateway/v1` 下的 chat/completions、messages、responses、models 四条路由，三种入口归一成一套内部格式、四种上游适配（WorkBuddy / Trae / Qoder / CodeArts）、选号与并发、冷却与熔断、会话粘连、主/子 Key 与日配额、用量表与面板「API 网关」页。Trae 的 refreshToken 续期只对"浏览器登录"拿到的 refreshToken 有效；从桌面客户端导入的 token 属于另一支客户端，续期要带设备签名，仍没做。还没做的还有 千问办公（没有公开实现）、MiniMax Code 与 AgentRouter（只有浏览器自动化的参考实现，排在 P10）、豆包工作 / AS Studio / AutoClaw 的客户端定位配置（本机没装，没有可核对的界面）。七个适配器、五条登录流程和成长中心接口都**没有用真实账号在平台上联调过**，接口按参考实现写，测试用本地回放；只有"登录窗口 → 读 Cookie → 关浏览器"这一段用本机 Chrome 加本地测试页实测过；P7 的通道层在本机对着真实程序验证过（wbipc 代发与 CDP 接管都对着运行中的 WorkBuddy 5.12.3 只读跑通），但这不等于签到的写路径联调过；P8 的网关用假上游跑通了转发链路（真 httpx 语义、换号、冷却、Key 鉴权），四个上游都没有对真实服务发过一次对话请求；通知渠道只对本机接收端发过，没有向真实的邮件、飞书等服务发过；P4 的平台积分时效规则（Qoder 当日窗口、MiniMax 30 天、WorkBuddy 月底清零）来自公开参考实现，没有向平台核实过，面板和通知里都标"估算"。
> 调研方式：`gh search repos` 跑 4 批共 60 组关键词 → 51 个候选仓库取元数据（50 个仍在）→ 对其中 42 个读 README，对 6 个仓库的 8 个脚本读源码抽取接口。
> 评审后补查（六项扩展能力）：对 7 个仓库读源码（`TraeWorkAssistant`、`LiSeafood/AiCheckin`、`gaoren7716-lab`、`zaoba`、`credit-board`、`checkin-panel`、`Penicillin508`）；另读 4 个非商业或无许可证仓库的 README 与设计文档，只提炼设计，不复制代码。
> 评审二轮补查（国内版 / 国际版、千问办公）：核实了三个官方页面（千问办公个人版权益、`qwenwork.ai`、`trae.ai/pricing`）；新增参考仓库 `CreditDaddy`、`workbuddy2api-panel` 等 6 个。
> 说明：**没有用真实账号联调过任何平台**。接口、错误码均来自公开仓库的 README 与源码，实装时以当时抓包/联调为准。

---

## 0. 结论先行

1. **aiControl 的"管理外壳"是齐的，"签到能力"是空的。** 账本、过期预警、cron 补跑、抽奖、四端壳都在，但 `factory.py` 对全部 33 个平台返回 `MockAdapter`，没有任何一条真实签到链路。README 里的"已验证 13 个"只表示"有参考实现"，不表示能签。
2. **最该融合的是四件事**：① 真实适配器（先做证据最硬的 Trae CN / WorkBuddy / Qoder CN）；② 凭据体系（多通道导入、refreshToken 轮换回写、凭证到期预警）；③ 运行纪律（先查后领、回读确认、失败不硬重试、按账号冷却、当日轮询补签）；④ 通知与告警（多渠道 + 失败告警 + 日报）。
3. **有一个现有缺陷必须先修**：签到失败会写入当日记录，之后的补跑把它当"今日已签到"并计为成功（已复现，见 §1.2 第 2 条）。接真实平台后，早上失败一次，午间补跑就会报成功。
4. **六项扩展能力一并纳入**（评审意见）：登录态切换、OpenAI 兼容 API 网关、GUI 坐标点击与 CDP 接管、进程密钥获取、多用户、浏览器兜底。设计见 §3.5–§3.11（其中 §3.11 是国内版 / 国际版的统一处理方式）。它们多数只能在桌面端运行，Android 端按宿主能力矩阵裁剪（§3.4）。
5. **P0 前置修正，再加十一期**：P0 内核修正 → P1 首批适配器 + 添加账号 → P2 任务体系 → P3 通知告警 → P4 积分中心 → P5 本机导入与登录辅助 → P6 扩展平台与自定义平台 → P7 通道框架（CDP / GUI / 密钥）→ P8 API 网关 → P9 登录态切换 → P10 浏览器兜底 → P11 多用户与服务端形态。
6. **一个发现让扩展部分变简单**：WorkBuddy 5.6.2+ 的信封密钥是客户端编译期内嵌的静态值，可以带 `--inspect` 启动客户端后用 Inspector 协议只读取出；CDP 接管、浏览器兜底、取密钥三件事共用同一个纯 Python CDP 客户端，不需要 Playwright 和 Node（§3.5、§3.6）。
7. **网关有一个绕不开的限制**：上游会按请求指纹拦截非官方客户端的请求（`11128`），换号、换模型都没用。计划的处理是停止、给该池冷却 10 分钟、告警，并在用户文档里说明反复触发可能导致封号；不改写请求去绕过判定（§3.4、§3.10）。
8. **国内版和国际版不是一对一镜像**：有每日签到活动的只有 Trae CN、WorkBuddy 国内版、Qoder（两个版本都有）、豆包（只有国内版）；Trae 国际版和 WorkBuddy 国际版没有签到活动；千问办公正好相反——国内版从 2026-11-01 起不再有每日登录积分，国际版每天登录送 200 积分（限时）。所以"两个版本都支持"在计划里的含义是：每个客户端两个版本都能登录、看余额、切换登录态、进网关；签到只做平台确实提供活动的版本（§3.11）。

---

## 1. 现状与缺口

### 1.1 已有能力（保留不动）

签到引擎 `probe → checkin → balance`、账号+日期幂等、积分账本与余额校准、过期预警（QQ 邮箱 + 飞书 + 安卓系统通知）、APScheduler cron 与启动补跑、抽奖面板、Fernet 凭据加密、本地 API 令牌、Tauri / Chaquopy APK / 浏览器三形态同一份后端。

### 1.2 缺口（逐条对过代码）

| # | 缺口 | 位置 | 影响 |
|---|---|---|---|
| 1 | 没有真实适配器 | `backend/app/adapters/factory.py:8-11` | 所有平台都是 Mock |
| 2 | **失败记录阻断当日重试，且被计为成功** | `services/checkin_service.py:53-59`、`services/task_service.py:71` | 已复现：失败 → 之后每次返回 `already` |
| 3 | 凭据是静态字符串 | `services/checkin_service.py:61`、`api/accounts.py` | 无法续期、无法回写轮换后的 token |
| 4 | 任务动作只有 `checkin` / `expire_check` | `services/task_service.py:41-70` | `claim` / `reconcile` / `lottery` 在 `adapters/base.py` 有定义但没人调用 |
| 5 | 面板没有"添加账号 / 编辑任务 / 新建抽奖"入口 | `frontend/dist/js/pages/accounts.js`、`tasks.js`、`lottery.js` | 只能靠直接调 API |
| 6 | 通知只有 2 个渠道，且只服务过期预警 | `services/notifier.py`、`checkin_service.py:157-199` | 签到失败、登录失效、账号受限都不推送 |
| 7 | 没有余额快照与趋势 | `api/dashboard.py:22-28` | 趋势只有"7 日签到成功数 / 获得积分"，看不到消耗 |
| 8 | 平台分级是布尔值，与事实不符 | `adapters/registry.py` | 见 §2.3 |
| 9 | 没有数据库迁移机制 | `db.py:133-134`（只有 `CREATE TABLE IF NOT EXISTS`） | 新增列后老库不会升级 |
| 10 | CI 不跑测试 | `.github/workflows/build.yml` | 只有 android / desktop / release 三个 job |
| 11 | PyInstaller 隐式导入清单要手工维护 | `backend/aicontrol-backend.spec`（`hiddenimports`） | 新增模块漏登记会导致桌面包运行时 ImportError |

**第 2 条的复现**（仓库 venv，数据目录用系统临时目录，跑完即删）：

```
run #1: result='failed' message='模拟签到失败'
run #2: result='already' message='今日已签到（幂等跳过）'
run #3: result='already' message='今日已签到（幂等跳过）'
checkin_records rows: [(1, 'failed')]
```

Mock 永远成功，所以现有 27 项测试覆盖不到这条路径。

---

## 2. GitHub 检索结果

### 2.1 方法

| 批次 | 关键词类型 | 代表词 | 结果 |
|---|---|---|---|
| 1 | 泛搜 | 签到 AI、ai checkin、auto checkin、签到 面板、签到 积分 | 命中 WorkBuddy / Trae 两条主线 |
| 2 | 中文平台名 | WorkBuddy 签到、Trae 签到、Qoder 签到、智谱 签到、Kimi 签到… | 仅 WorkBuddy、Trae 有结果，其余为空 |
| 3 | 英文平台名 | qoder checkin、trae checkin、workbuddy checkin、doubao checkin、积分签到 | 补齐 Qoder / 豆包；miniMax / zhipu / coze / kimi / cursor 全空 |
| 4 | registry 内"已验证"平台逐个查 | 智谱清言、GLM、minimax code、ima、CodeArts、百度搭子、TeleAgent、AutoClaw、AS Studio、豆包工作 | 除 AutoClaw（仅 `credit-board`）、豆包工作（`Penicillin508`）外全空 |

**结论**：独立维护的签到实现只集中在 **Trae、WorkBuddy、Qoder** 三个平台（各有 5 个以上独立仓库）；豆包、LobsterAI、New API 中转站有 1–3 个；其余平台只出现在少数几个"多平台聚合脚本"里，或根本没有签到机制。

### 2.2 候选仓库（★ 为 2026-12-13 抓取值）

**WorkBuddy 系**

| 仓库 | ★ | 许可证 | 语言 | 可借鉴点 | 去向 |
|---|---|---|---|---|---|
| 88lin/workbuddy-auto-signin | 3075 | MIT | Python | 成长中心全流程（旅行/派 Buddy/任务/盲盒/补登/连登兑换）、幂等、多账号轮转、跨平台凭据探测 | P1 P2 |
| L0NE-6/WorkBuddy-Daily | 822 | MIT（README 另有转载声明） | Python | 45 项成长任务、国际版活跃链、回读确认、错误分类（`11140` / `11-128`）、登录工具 | P1 P2 |
| Coco-katarina/workbuddy-checkin | 59 | MIT | PowerShell | 多时点补签（9/12/15/18/21 点）、令牌只在内存 | P2 |
| gaoren7716-lab/gaoren-workbuddy-checkin | 26 | MIT | Python | `wbipc` 命名管道通道（零凭据接触）、`--doctor` 自检、内存扫描取密钥（`keyId` 校验） | P5 P7 P9 |
| Maquer/workbuddy-checkin | 10 | MIT | Python | 授权 State 登录流程、过期前 24h 预刷新、`12153` 失效标记 | P1 P5 |
| qingzhu-ai-public/workbuddy-account-manager-public | 9 | MIT | — | 刷新令牌按年龄续期（满 15 天换新 / 每 6 小时巡视）、**不可逆动作只查不做**、写请求日上限、按 uid 去重、切换登录态前自动备份并支持回滚 | P2 P4 P6 P9 |
| tslshuli/workbuddy-checkin-public | 5 | MIT | Python | 客户端 5.6.2+ 加密信封说明、长效令牌优先、日志双重白名单脱敏 | P0 P1 |
| oracis/workbuddy-checkin | 3 | MIT | Python | 当日守卫、轮询补签、续期写回（排他锁 + 竞态检测） | P2 |
| IceNoproblem/workbuddy-signin-web | 1 | MIT | Python | Web 控制台形态、扫码登录、7 种通知渠道、失效告警 | P3 |

**Trae / Qoder / 豆包 / LobsterAI 系**

| 仓库 | ★ | 许可证 | 语言 | 可借鉴点 | 去向 |
|---|---|---|---|---|---|
| L0NE-6/Trae-AutoCheckin | 89 | MIT（README 另有转载声明） | Python | `9074` 冷却、Token 轮换缓存、只读积分监控、网页 OAuth 换 token | P1 P5 |
| wallechfox/qoder-checkin | 14 | MIT | Python | 设备标识 + token 提取写回、到期主动刷新、无 `cryptography` 时退回系统 CNG | P1 P5 |
| L0NE-6/LobsterAI-AutoCheckin | 12 | MIT（README 另有转载声明） | Python | 有道 LobsterAI 接口链、JWT `exp` 续期、context 回读 | P6 |
| xiaoyinge/trae-signin-gui | 10 | 无 | Rust | 本地回调端口自动捕获、积分口径（总量 − 已用）、错过重试阶梯 5/15/30/60 分钟 | P2 P4 |
| Liqevu324/trae-checkin-android | 3 | MIT | Java | **Android 内置 OAuth 授权页**、失败原因日志、闹钟补签 | P5 |
| sunp-1/qoder-checkin | 2 | MIT | Python | 四态结果、`--once` 把重试交给调度器、DPAPI 需桌面会话 | P0 P2 |
| ziyouvip/qoder-checkin-dual | 0 | Apache-2.0 | Python | 国际/国内双版本路由、结果信封、续期余量 72h | P1 |
| Mumeione/ai-credits-auto-checkin | 0 | MIT | Kotlin | Android 端实证、账号间隔抖动、按 JWT 身份标识去重、"连续签到"口径说明 | P1 P4 |
| ChenLun-dev/Trae-Checkin | 0 | MIT | Python | 真实设备号约束、一设备一账号、设备号提取脚本 | P1 |
| best2207/doubao-checkin | 0 | MIT | Python | 豆包纯 HTTP（Cookie）、`silent-poll` 轮询补签、`doctor` 自检 | P6 |
| Penicillin508/doubao-daily-checkin | 0 | MIT | Python | "待确认台账"、只读判重、脱敏、系统 Edge 的 headless 网页通道 + 屏幕兜底 | P0 P7 P10 |

**多账号管理器 / 面板**

| 仓库 | ★ | 许可证 | 语言 | 可借鉴点 | 去向 |
|---|---|---|---|---|---|
| smart-open/TraeWorkAssistant | 635 | MIT | Rust | 六应用能力矩阵、账号录入五通道（OAuth / 扫码 / PAT / 抓包 / auth 文件扫描）、应用内调度 + 系统计划任务双轨、登录态切换与设备标识隔离、三协议 API 网关多池调度 | P5 P8 P9 |
| NextAgentX/qoder-trae-workbuddy-switch | 560 | **PolyForm Noncommercial 1.0.0** | Rust | 待办式概览（要重新登录 / 今日未签 / 积分将过期 / 客户端没开）、作用域 = 平台 × 区域、切号进度与失败自动回滚、额度暴露为兼容接口 | P4 P8 P9（只借鉴设计） |
| BingLi37/checkin-panel | 59 | MIT | Python | New API 中转站签到、`checkin_after` 开放时刻、HTTP 优先 / 浏览器兜底的触发条件与质询上限 | P6 P10 |
| Ginkgoooo/newapi-auto-checkin | 82 | MIT | JS | 配置导入导出（覆盖 / 合并）、站点管理 | P6 |
| onlyveyou/wb-checkin | 4 | NOASSERTION（README：个人自用） | Rust | 积分总量/剩余/已用 + 近 14 日逐日消耗 + 今日/7 日/30 日对照、客户端路径自动探测、内置网关的产品形态 | P4 P5 P8 |
| luoyechenfei/ai-checkin | 5 | 无 | JS | **自定义平台 + 积分字段路径**（常见字段自动识别）、授权 7 天到期提醒、多用户 / 审计日志 / 可开关注册 | P0 P6 P11 |
| LiSeafood/AiCheckin | 2 | MIT | Python | 零依赖 AES-GCM/CBC、写回原子替换 + 备份、"登录一个跑一次即入库"、`--inspect` 只读取密钥、信封格式 | P5 P7 P9 |
| codeDDW/super-checkin | 2 | 无 | Python | 凭证有效期预警（解析 JWT `exp`，提前 7 天）、凭证自助修复入口 | P4 |
| 3338320742zh-collab/wb-trae-checkin | 5 | MIT | JS | 结果码 OK/ALREADY/INACTIVE/RETRY_LATER/NO_AUTH/NO_SESSION、独立重试策略模块 | P0 |

**通用框架与参考实现**

| 仓库 | ★ | 许可证 | 语言 | 可借鉴点 | 去向 |
|---|---|---|---|---|---|
| Sitoi/dailycheckin | 8788 | MIT | Python | 11 种通知渠道的统一抽象 | P3 |
| qd-today/qd | 5614 | MIT | Python | HAR + 模板定义任务 → 自定义平台请求模板 | P6 |
| BorisSun0424-boop/zaoba | 222 | MIT | JS | **平台可行性核验**（谁有签到机制）、dry-run / probe、日报、积分时效对照表、客户端 CDP 接管流程与操作阶梯 | P0 P3 P7 |
| ggzhzc/workbuddy-trae-checkin | 179 | 无 | JS | 七态结果机（含"待确认""限流 N 分钟""令牌失效"）、扫码与设备授权入口 | P0 P5 |
| jiang7f/checkin-agentrouter | 20 | MIT | Python | 余额查询失败不重复触发 OAuth；只有明确进入登录页才判定登录过期 | P0 |
| DewellNaa/ai-token-checkin-workers | 12 | NOASSERTION（README：严禁商业盈利） | JS | "静默打卡 + 异常红牌告警"、MiniMax 设备授权 | P3 |
| Minatoxiaohu/agent-auto-signin | 9 | NOASSERTION（未读 LICENSE 原文） | Python | 五端接口与凭据来源表、输出契约 | P6 |
| l-da-da/credit-board | 1 | MIT | JS | probe→checkin→claim→balance 分层、账号校验、当天成功后停轮询、55 行 CDP 客户端、`window.wb.account` 内部接口、按元素中心点击 | 已吸收 P7 |
| baidang201/agent-checkin-automation | 0 | MIT（`workbuddy-checkin/` 子目录除外） | Python | 只读探测 → 幂等写 → 失败不重试 → 巡检兜底 | 已吸收 |

读过但未列表的仓库：`xiaocao666tzh/Airport-Checkin`（机场）、`luoleiyong/TraeAutoCheckin`（无许可证，能力被 `L0NE-6` 与 `xiaoyinge` 覆盖）、`AISYLE5/CreditPanel`（仓库只有 README）、`GitOfUser/workbuddy-checkin`（无许可证；坐标点击的另一种做法，本计划优先用无障碍树定位）、`ssdewa/linux-do-max`（无许可证；linux.do 的浏览器自动化）、`shuishuipingan/workbuddy-qoder-trae-hub`（NOASSERTION；网关按模型与区域选路的设计参考，不复制代码）。

**评审二轮新增**（第一轮的关键词没覆盖 `2api` 和 `Qwen Office`，补搜后才出现）：

| 仓库 | ★ | 许可证 | 语言 | 可借鉴点 | 去向 |
|---|---|---|---|---|---|
| linguo2625469/workbuddy2api-panel | 5149 | MIT | Go | WorkBuddy 账号池转 OpenAI 兼容接口；自动完成任务中心任务；账号池可视化、配置热更新 | P8 |
| misakano7545/workbuddy2api-panel | 1867 | MIT | Go | 上一行的分支 | P8 |
| niyouqianma/workbuddy2api-hub | 741 | MIT | Python | Python 实现的 WorkBuddy 本地网关，与本项目技术栈一致 | P8 |
| HanawaBanana/workbuddy2api | 172 | MIT | Go | 延续仓库（原 `Sliverkiss/workbuddy2api` 已删库） | P8 |
| techysy/CreditDaddy | 255 | AGPL-3.0（v1.8.0 及以前为 MIT） | JavaScript | 十余条产品线的多账号管理与每日领取；国内 / 国际版筛选；Qoder 国际版领取；客户端一键换号；浏览器登录（设备码、授权码 + PKCE）；本机导入。与 aiControl 的目标形态最接近 | P1 P5 P7 P9（只借鉴设计） |
| yreidev/workbuddy2api-panel | 289 | AGPL-3.0 | Go | 国内 / 国际双域合池 | P8（只借鉴设计） |

### 2.3 平台分级重评

现状 `registry.py` 只有 `verified: True/False`，13 个标"已验证"。按本轮检索重评为四级：

| 级别 | 标准 | 平台 | 处理 |
|---|---|---|---|
| **A** | ≥5 个独立实现、有 MIT、纯 HTTP 可行、凭据不要求客户端常驻（OAuth 或长效令牌） | Trae CN、WorkBuddy（国内版）、Qoder（国内版、国际版） | P1 实装 |
| **B** | 1–3 个独立实现 | 豆包（`best2207` 纯 HTTP）、LobsterAI（有道）、MiniMax Code（设备授权）、百度搭子、New API 中转站、AgentRouter、智谱清言（`zaoba`：纯接口 + 本地签名） | P6 实装 |
| **C+** | 平台有每日活动，但没有任何公开实现 | 千问办公国际版（每日登录 200 积分，限时） | P6 先做可行性调研，再决定是否实装（§3.11） |
| **C** | 只在聚合脚本里出现，或只读 / 需 GUI | CodeArts（GUI 点击；`TraeWorkAssistant` 称支持 AK/SK 或华为云 OAuth）、ima、TeleAgent、AS Studio（登录即发放）、AutoClaw（只读余额） | P7 的 CDP / GUI 通道接入 CodeArts、豆包工作、AS Studio、AutoClaw；ima、TeleAgent 待验证 |
| **D** | 本轮未发现实现 | 扣子、文心一言、讯飞星火、秘塔、天工、百川、360 智脑、知乎直答、夸克、可灵、即梦、Midjourney、ChatGPT、Claude、Gemini | 标"待验证" |
| **无** | 平台本身没有签到机制，或该版本没有 | Kimi、文心一言、通义千问、智谱开放平台（`zaoba` 2026-10-31 核验）；腾讯元宝（签到只在手机 App）；Trae 国际版、WorkBuddy 国际版、千问办公国内版（§3.11） | **新增状态**，不再写"待验证" |

需要纠正的现有标注：

- **扣子**：现标"已验证 / GUI 签到"，本轮 4 组关键词均无结果，无依据 → 降为 D。
- **Kimi / 文心 / 通义**：现标"未发现可信通用签到仓库" → 改为"平台无签到机制"（`zaoba` 核验）。
- **智谱清言**：有 1 个实现（`zaoba`，Node），需移植签名算法 → B 级末位。
- 新增候选：**ZCode**（智谱 CLI，活动领取制）、**Qoder 国际版**（已升为 A 级）、**WorkBuddy 国际版**（与国内版令牌不通用，无签到接口）、**千问办公**（两个版本，见 §3.11）。`CreditDaddy` 的产品线里还有 mirasim、妙手、讯飞 Loomy、ModelScope、QuWork 等，本轮没有逐一核实。

### 2.4 许可证约束

| 类别 | 仓库 | 处理 |
|---|---|---|
| MIT / Apache-2.0 | `88lin`、`L0NE-6`（三个）、`Maquer`、`wallechfox`、`ziyouvip`、`best2207`、`qd`、`Sitoi`、`zaoba`、`checkin-panel` 等 | 可移植逻辑，新增 `THIRD-PARTY-NOTICES.md` 保留版权与许可声明 |
| MIT + 额外转载声明 | `L0NE-6` 三个仓库：LICENSE 为 MIT，README 另写"禁止付费包装、搬运引流、冒充作者" | aiControl 是 MIT 开源项目，移植可行；须保留作者与项目署名 |
| 非商业 / 不明确 | `NextAgentX`（PolyForm Noncommercial）、`DewellNaa`（README 声明严禁商业盈利）、`onlyveyou`（个人自用条款）、`Minatoxiaohu`（GitHub 标 NOASSERTION，未读 LICENSE 原文） | **只借鉴产品设计，不复制代码** |
| 无许可证 | `ggzhzc`、`xiaoyinge`、`codeDDW`、`luoyechenfei`、`luoleiyong` 等 | 默认保留所有权利：只采用"接口与错误码"这类事实，不复制代码 |
| 部分受限 | `baidang201/workbuddy-checkin/`（"仅供个人自用、禁止商用"） | 不移植该子目录 |

---

## 3. 融合设计

### 3.1 功能对照矩阵

| 功能域 | 融合进来的能力 | 主要来源 | 期 |
|---|---|---|---|
| **凭据与账号** | 多通道凭据（手填 / 粘贴 token JSON / OAuth / 本机客户端导入）；refreshToken 轮换回写；凭证到期预警；按 JWT 身份标识去重 | `Maquer`、`tslshuli`、`青竹 Buddy`、`super-checkin`、`Mumeione` | P1 P4 P5 |
| **签到与任务** | 先查后领；回读确认；失败不硬重试；按账号冷却；当日轮询补签 + 重试阶梯；活动未下发时等待 | `baidang201`、`L0NE-6`、`oracis`、`ggzhzc`、`sunp-1` | P0 P2 |
| **成长中心** | 旅行、任务接单/领奖、盲盒、补登卡、连登兑换；逐项开关；不可逆动作默认只查不做；写请求日上限 | `88lin`、`L0NE-6`、`青竹 Buddy` | P2 |
| **积分中心** | 余额快照与 7/14/30 日趋势；总量/剩余/已用三口径；积分时效规则；口径标注（平台无"连续签到"字段时显示"本期累计"） | `onlyveyou`、`xiaoyinge`、`Mumeione`、`zaoba` | P4 |
| **通知与告警** | 渠道插件化（企业微信 / PushPlus / Bark / Server酱 / Telegram / 钉钉 / 自定义 Webhook）；失败、登录失效、账号受限告警；静默成功；日报 | `Sitoi`、`IceNoproblem`、`DewellNaa`、`zaoba` | P3 |
| **面板** | 添加账号向导；任务编辑；待办概览（要重新登录 / 今日未签 / 积分将过期 / 凭证将过期）；平台四级展示 | `luoyechenfei`、`NextAgentX`（设计）、`super-checkin` | P1 P2 P4 |
| **自定义平台** | 请求模板（method / path / headers / body + 成功判定 + 积分字段路径） | `luoyechenfei`、`qd` | P6 |
| **备份** | 加密导出 / 导入（账号凭据 + 设置） | `Ginkgoooo`、`青竹 Buddy` | P6 |
| **通道层** | CDP 接管（JS 直调 / 选择器 / 文字定位 / 截图留证）；GUI 坐标点击（无障碍树定位优先）；宿主能力矩阵 | `zaoba`、`credit-board`、`GitOfUser` | P7 |
| **密钥获取** | wbipc 代发；`--inspect` 只读取密钥；内存扫描并用 `keyId` 校验 | `gaoren7716-lab`、`LiSeafood` | P7 |
| **浏览器兜底** | 系统浏览器 + 每账号独立 profile；HTTP 失败才触发；质询交回用户 | `checkin-panel`、`Penicillin508`、`zaoba` | P10 |
| **多用户** | 单/多用户模式开关；用户 / 会话 / 角色 / 审计；数据归属隔离；Docker 形态 | `luoyechenfei`（设计） | P11 |
| **登录态切换** | 整文件快照还原；关客户端 → 备份 → 清残留 → 还原 → 校验 → 回滚；设备标识随快照恢复；续期只由一方负责 | `TraeWorkAssistant`、`NextAgentX`（设计）、`LiSeafood` | P9 |
| **API 网关** | OpenAI / Anthropic / Codex 三协议入口；四个账号池；选号、冷却与熔断；Key 与配额；用量统计 | `TraeWorkAssistant`、`workbuddy2api-panel`、`workbuddy-qoder-trae-hub`（设计） | P8 |
| **国内版 / 国际版** | 账号按"客户端 × 版本"建模；两版各自的域名、登录方式、登录态位置；签到只做有活动的版本 | `CreditDaddy`（设计）、`ziyouvip`、`88lin`、`L0NE-6` | P1 P5 P6 P9 |

### 3.2 适配器统一模型

**结果状态机**（融合 `agent-auto-signin` 输出契约、`ggzhzc` 七态、`wb-trae-checkin` 结果码）：

| 状态 | 含义 | 当日终态 | 计入任务成功 | 记账 |
|---|---|---|---|---|
| `ok` | 本次领取成功 | 是 | 是 | 加积分 |
| `already` | 平台返回今日已签 | 是 | 是 | 不加分 |
| `inactive` | 活动未开启 / 今日不可领 | 是（当天） | 是 | — |
| `pending` | 活动未下发（如 Qoder 开窗前） | 否 | 否 | — |
| `cooldown` | 限流（HTTP 429 或平台限流码） | 否，冷却到点重试 | 否 | — |
| `unconfirmed` | 已提交但未拿到回执 | 否，下一轮只读复查 | 否 | — |
| `failed` | 网络 / 解析 / 未知错误 | 否 | 否 | — |
| `device_rejected` | 设备校验失败，或设备号当日已被占用 | 是（需人工处理设备号） | 否 | — |
| `restricted` | 账号受限 | 是，标记并告警 | 否 | — |
| `no_session` | 登录态失效 | 是，账号标 `expired` 并告警 | 否 | — |

**运行纪律（5 条，写进 runner）**

1. 先查后领：任何写请求前先调 status，已签不发写请求。
2. 回读确认：成功以领取后的余额/状态回读为准，不以 HTTP 200 为准。
3. 失败不硬重试：一次任务内每账号每动作最多提交一次；重试交给调度层的补跑阶梯。
4. 冷却按账号：限流只冷却该账号，不影响同任务的其他账号。
5. 凭据只进不出：日志、面板、通知对响应体做白名单裁剪，只输出结论字段。

**凭据模型**：`accounts.credential_ref` 从"加密的字符串"升级为"加密的 JSON 文档"，由 `CredentialStore` 读写。

```json
{
  "access_token": "...", "refresh_token": "...",
  "expires_at": "2026-12-20T08:00:00", "refreshed_at": "2026-12-13T08:00:00",
  "uid": "...", "nickname": "...", "auth_mode": "manual | oauth | imported",
  "device": { "device_id": "..." }
}
```

续期判定取两个来源里更早到的那个：AT 剩余不足 24h（`Maquer`）或刷新令牌年龄满 15 天（`青竹 Buddy`，平台侧约 30 天不用即作废）。每账号一把线程锁；同一账号不要与其他签到工具同时跑，否则会互相轮换导致双双失效（`L0NE-6`、`ziyouvip` 均有提示）。

**模块布局**

```
backend/app/adapters/
  base.py          # AdapterResult 状态机、BaseAdapter(ctx)
  http.py          # 新：httpx 封装（超时 / UA / 仅网络错误重试 1 次 / 响应白名单）
  credentials.py   # 新：CredentialStore（读写 + Fernet + 每账号锁 + 续期判定）
  factory.py       # 按平台(+区域) 构造适配器并注入 ctx
  registry.py      # 四级分级 + 凭据方式 + 区域 + 参考仓库
  mock.py
  trae.py  workbuddy.py  qoder.py          # P1
  doubao.py  lobsterai.py  minimax.py  dumate.py  newapi.py  generic.py   # P6
backend/app/services/
  runner.py        # 新：run_action() —— 状态机 / 冷却 / 记录，统一入口
  credential_service.py   # 新：导入 / 续期 / 到期预警
  host.py  auth.py         # 新：宿主能力矩阵（P7）/ 多用户会话（P11）
backend/app/channels/      # 新（P7、P10）：HTTP 之外的通道
  cdp.py  gui.py  keys.py  browser.py   # CDP 客户端 / GUI 点击 / 密钥获取 / 浏览器兜底
backend/app/switcher/       # 新（P9）：登录态快照与切换
  profiles.py  flow.py  sync.py  clients/
backend/app/gateway/        # 新（P8）：OpenAI / Anthropic / Codex 兼容网关
  server.py  pool.py  keys.py  upstreams/
```

依赖不变：`httpx` 已有；AES-GCM / AES-CBC 用现有 `cryptography`；Windows DPAPI 走 `ctypes`。Chaquopy 约束不被破坏。

### 3.3 首批适配器链路

全部来自公开仓库 README 与源码（`88lin/signin.py`、`L0NE-6/trae_checkin.py`、`L0NE-6/workbuddy_daily.py`、`wallechfox/qoder_core.py`）。**未经真实联调。**

| | Trae CN | WorkBuddy（国内版） | Qoder CN |
|---|---|---|---|
| Host | `https://api.trae.com.cn` / `api.trae.cn` | `https://copilot.tencent.com` | `https://openapi.qoder.com.cn`（国际版 `openapi.qoder.sh`） |
| 查状态 | `/trae/api/v2/ug/checkin_credits/status` | `/v2/billing/meter/checkin-activity-status`（`Maquer` 用 `/v2/billing/meter/checkin-status`） | `/sash/api/v1/me/campaigns` |
| 领取 | `/trae/api/v2/ug/checkin_credits/claim` | `/v2/billing/meter/daily-checkin` | `/sash/api/v1/me/campaigns/{cid}/claim`（路径由两个片段拼出，实装时核对） |
| 回读余额 | `/trae/api/v2/pay/user_current_entitlement_list` | `/billing/meter/get-user-resource-summary` | 同活动列表的 `credits` 字段 |
| 续期 | `/trae/api/v3/oauth/ExchangeToken` | `/v2/plugin/auth/token/refresh`（国内另有 `www.codebuddy.cn` 同路径；国际版在 `www.workbuddy.ai`） | `/api/v1/deviceToken/refresh` |
| 关键请求头 | `x-device-id`、`Authorization`、`x-cloudide-token`、`x-app-version`、`X-User-Region` | `Authorization`、`X-User-Id`、`X-Tenant-Id`、`X-Enterprise-Id`、`X-Domain`、`X-Client-Platform` | `Authorization` + 8 个 `Cosy-*`（MachineId / MachineToken / MachineCode / MachineHostname / MachineType / MachineOS / ClientType / Version） |
| 今日已签 | `9004`；`9095` | `code=10001` | `claimStatus` |
| 特殊错误 | `9074` 设备校验失败；`9095` 设备当日已签 | `12153` 会话失效；`11140` 账号受限；`11-128` 渠道拦截 | `401 TOKEN_EXPIRE` |
| 硬约束 | `x-device-id` 必须是客户端在服务端注册过的号；**一个设备号一天只能签一个账号**；refreshToken 是轮换链，必须回写 | 客户端 5.6.2+ 登录态是 AES-256-GCM 信封，密钥只在进程内存 → 走长效令牌通道 | 没有公开登录接口；token 与 `Cosy-*` 设备标识只在客户端本地；活动约 10:00 开窗、窗口 24 小时 |
| 积分口径 | 可用余额 = `usage_summary.total_amount − consumed_amount`；签到奖励包 31 天到期 | 多套餐包聚合 | Credits，当日窗口 |
| Android 可行性 | 有实证（`trae-checkin-android` 用 WebView 走官方 OAuth） | 有实证（`Mumeione`，token 在电脑上提取后粘贴） | 官网设备授权（`ggzhzc`） |

Qoder 国际版的差异：接口在 `https://openapi.qoder.sh`，登录态在 `%APPDATA%\com.qoder.app*`，并且每台设备每天只能领一个国际版账号（§3.11）。两个版本的活动都只对试用和付费订阅账号开放，免费体验版自 2026-11-19 起不再开放领取。

### 3.4 宿主能力矩阵

六项扩展能力里，多数依赖桌面客户端或操作系统接口，Android 端不具备。做法是新增 `services/host.py` 的 `capabilities()`，接口 `GET /api/capabilities` 返回当前宿主支持哪些能力；面板据此隐藏入口，runner 跳过宿主不支持的动作。

| 能力 | 桌面端（Tauri） | 浏览器模式 | Android APK |
|---|---|---|---|
| HTTP 适配器 | 支持 | 支持 | 支持 |
| 登录态切换 | 支持（Windows 先行） | 支持（需本机装有客户端） | 不支持（没有桌面客户端） |
| OpenAI 兼容网关 | 支持 | 支持 | 默认关闭，可在面板开启 |
| CDP 接管 | 支持 | 支持 | 不支持 |
| GUI 坐标点击 | 支持（Windows 先行，macOS 其后） | 同桌面端 | 不支持 |
| 进程密钥获取 | 仅 Windows | 同桌面端 | 不支持 |
| 多用户 | 默认单用户 | 默认单用户 | 保持单用户 |
| 浏览器兜底 | 支持（系统 Edge / Chrome） | 同桌面端 | 后续走系统 WebView |

**仍然不纳入的三项**（前两项不在你点名的六项之内；第三项是网关里的一个做法，见 §3.10）：

| 能力 | 不纳入的理由 |
|---|---|
| 生成或重置全新设备标识 | 作用是绕过"一个设备号一天只签一个账号"的限制。本计划只做"切换账号时恢复该账号自己的真实设备标识" |
| 人机验证自动破解、隐身浏览器内核 | 浏览器兜底用系统浏览器；遇到需要人点的验证时切回可见窗口交给用户。不引入 `cloakbrowser` 这类内核，也不做验证码识别 |
| 改写请求以绕过上游的客户端指纹判定 | 上游用请求指纹拦截非官方客户端（`11128`）。参考实现会剥离其他工具的标识、改写身份句和工具名后重试；这是在对抗平台的渠道限制，而且按它自己的文档，反复触发会导致账号被封。aiControl 收到即停、冷却并告警 |

### 3.5 CDP 接管与 GUI 点击

**CDP 客户端**（`backend/app/channels/cdp.py`，新）：纯 Python，不依赖 Playwright / Node。协议只用到四件事：

- `GET http://127.0.0.1:<port>/json/list` 取调试 target；
- `Runtime.evaluate`（`returnByValue` / `awaitPromise` / `userGesture`）执行页面内 JS；
- `Input.dispatchMouseEvent` / `Input.dispatchKeyEvent` 在元素中心点击、按键；
- `Page.captureScreenshot` 截图留证。

WebSocket 帧用标准库实现（本机回环足够）。`credit-board` 的同类客户端只有 55 行，可作对照。

**接管流程**（`zaoba` 的做法）：客户端在运行就先提示退出（这类客户端是单实例，`--remote-debugging-port` 只对首个实例生效）→ 选空闲端口 → 带 `--remote-debugging-port=<port>` 拉起 → 等 `/json/version` → 按 `pageUrlMatch` 选中页面 target → 操作 → 按配置决定是否退出客户端。

**操作阶梯**（前者失败才降级到后者）：

1. 页面内直接调 JS。WorkBuddy 调 `window.wb.account.checkinStatus()` / `checkin()`，这是客户端自己用的接口（`credit-board`）。
2. 等指定选择器出现（客户端刚启动时界面是逐步渲染的）。
3. 按 CSS 选择器点击。
4. 按文字关键词找元素点击，用 `doneKeywords`（如"已签到""明天再来"）判定已完成。
5. 点击后在 0 / 2 / 4 / 6 秒回读；读不到明确结果记为 `unconfirmed`，截图留证。

**GUI 坐标点击**（不经 CDP）：Windows 用 `ctypes` 调 `user32`（找窗口、置前、`SendInput`）。元素定位优先用 UI Automation 的文本与无障碍树，其次才是固定坐标（每个客户端一份坐标配置，按窗口客户区比例换算，适配分辨率与缩放）。适用场景是没有调试端口的客户端、原生弹窗、系统安全提示。需要已解锁的交互桌面会话；CDP 通道在窗口最小化时可跑。

**解锁的平台**：CodeArts（头像 → 活动福利 → 每日签到）、豆包工作、AS Studio（每天确保登录一次并读余额）、AutoClaw（只读余额）；同时是 A 级三家的备用通道。

### 3.6 进程密钥获取

**要解决的问题**：WorkBuddy 客户端 5.6.2 起，本地登录态里的 token 是 AES-256-GCM 信封，磁盘上没有明文。拿到密钥才能读出本机登录态（导入），也才能把别的账号的 token 重新加密写回（登录态切换）。

**信封格式**（`LiSeafood`、`gaoren7716-lab` 源码一致）：外层 `{"$wbEncrypted":1,"envelope":"<base64>"}`；内层 `{"suite":1,"keyId":"<16 位 hex>","nonce":b64(12 字节),"authTag":b64(16 字节),"ciphertext":"..."}`。密钥是客户端编译期内嵌的 44 字符 base64 静态串，所有安装相同，不是用户数据；AES 密钥 = SHA-256(该字符串的 UTF-8 字节)，`keyId` = SHA-256(AES 密钥) 十六进制前 16 位；AAD 由固定域标识、suite、keyId 与字段序号拼成。

**三条通道，按优先级**：

| 通道 | 做法 | 拿到什么 | 属性 |
|---|---|---|---|
| wbipc 代发 | 读客户端数据目录的 `wbipc/endpoint.json`（endpoint + ticket），连命名管道 `\\.\pipe\wbipc-<id>`，JSON-RPC 2.0 握手 → `broker/GetPipe` → `http(method, path, body)` | 不拿密钥；由运行中的客户端用自己的登录态代发请求 | 不读内存、不写客户端文件；要求客户端在运行 |
| Inspect | 客户端完全退出 → 带 `--inspect=<port>` 启动 → 等 `/json/list` → 连主进程 target → `Runtime.evaluate` 调 `process._linkedBinding('electron_browser_workbuddy_storage').loggerGet()` → 退出客户端。`TraeWorkAssistant` 的等价做法是设 `ELECTRON_RUN_AS_NODE=1` 把客户端当 Node 运行，调同一个函数 | 密钥本身 | 只读，不修改客户端任何数据 |
| 内存扫描 | `OpenProcess(PROCESS_QUERY_INFORMATION \| PROCESS_VM_READ)` → `VirtualQueryEx` 枚举可读区域 → `ReadProcessMemory` 分块读 → 找 44 字符 base64 候选 → 用信封里的 `keyId` 校验 | 密钥本身 | 只读另一进程的内存，不调用 `WriteProcessMemory`；不需要调试权限；进程名 `WorkBuddy.exe` / `WorkBuddyAI.exe` / `CodeBuddy.exe`；多进程并行，串行约半分钟 |

**约束**：仅桌面端；默认关闭，每次使用前弹确认；密钥只驻留内存，需要缓存时用 DPAPI 加密后存 `data/`（换机器或换系统用户即失效）；`keyId` 对不上说明客户端更新换了密钥，重新获取；读其他进程内存可能触发杀软的启发式告警，文档里说明并建议加白名单。依赖只有 `ctypes` 和现有的 `cryptography`。

两个实施细节要留意：Inspect 通道必须自己做好"客户端已完全退出"的检测，因为 `--inspect` 只对首个实例生效（`LiSeafood` 的脚本这里有个未导入变量的缺陷，检测实际被跳过）；用 `ctypes` 直调 DPAPI 可能被安全防护拦截，被拦时改走 PowerShell 的 `ProtectedData.Unprotect`（`LiSeafood` 就是这样处理的）。

### 3.7 浏览器兜底

**触发条件**（由适配器声明，不是无条件回退）：HTTP 通道遇到 ① 站点只认浏览器会话（New API 类站点的 OAuth 会话过期）；② 响应是 Cloudflare 质询页（页面含 `cdn-cgi/challenge-platform`）或 Turnstile 页；③ 接口变更导致 HTTP 解析失败但网页可用。适配器返回 `needs_browser`，runner 给该账号排一次浏览器通道任务。

**引擎**：系统已装的 Edge / Chrome，带 `--remote-debugging-port=<port>` 和每账号独立的 `--user-data-dir` 启动，复用 §3.5 的 CDP 客户端操作页面。不引入 Playwright，不下载浏览器内核（`Penicillin508` 就是直接用系统 Edge；`checkin-panel` 用的 `cloakbrowser` 首次要下载约 500 MB，不采用）。

**登录**：首次弹可见窗口，用户自己完成登录，登录态落进该账号的 profile 目录；之后默认 headless。

**质询**：真实浏览器环境下的自动质询等它走完，设次数与超时上限（参照 `checkin-panel`）；需要人点的验证切回可见窗口并通知用户。

**Android**：Chaquopy 里没有 Playwright。后续可以用系统 WebView 经 Java 桥做同构通道，列为后续项。

**目标平台**：New API 中转站、智谱清言网页、MiniMax Code 网页、豆包工作网页。

### 3.8 多用户

**模式开关** `AICTRL_AUTH=single|multi`，默认 `single`，行为与现在完全一致（本地令牌 `X-AIC-Token`，没有登录页）。`multi` 才启用登录。桌面端和 APK 保持单用户。

**数据模型**：新表 `users`（用户名、密码哈希与盐、角色、是否禁用）、`sessions`（会话令牌哈希、过期时间）、`audit_logs`（谁在什么时候做了什么）。密码哈希用标准库 `hashlib.scrypt`，平台不支持时回退 `pbkdf2_hmac`，不引入 bcrypt。

**数据归属**：业务表统一加可空的 `owner_id`。从 P0 起新建的表一律带上；老表在本期迁移，回填给第一位管理员。普通用户只看到自己的账号、任务、抽奖、通知与渠道设置；管理员可看全部，并管理用户、全局设置和审计日志。

**鉴权**：面板会话用 `Authorization: Bearer <会话令牌>`，在现有 `TokenMiddleware` 的位置上扩展。不走 Cookie，所以不存在 CSRF 问题。会话令牌只存哈希，默认 7 天过期；登录失败按用户名加 IP 限速并锁定。

**注册与找回**：默认关闭注册，管理员可开开放注册或手动建用户；找回密码由管理员重置。

**服务端形态**：多用户主要面向服务器 / NAS 部署，所以本期同时补上 Dockerfile 与 `docker-compose.yml`（`python:3.12-slim` + 后端 + 静态面板，数据卷挂 `data/`），CI 增加镜像构建。面板默认仍只绑 `127.0.0.1`，需要对外时由用户显式设置并自行套 TLS 反向代理。

**参考**：`luoyechenfei/ai-checkin` 的功能点（可开关的注册、每用户独立的账号与通知、审计日志）。该仓库无许可证，只借鉴功能设计。

### 3.9 登录态切换

**思路**：整文件快照还原，不解密、不改写客户端的登录态（`TraeWorkAssistant` 的做法）。每个账号在客户端登录过一次后，把它的登录态文件整份存成快照；切换就是"关客户端 → 备份当前 → 清残留 → 还原目标快照 → 重启 → 校验是不是目标账号"，失败自动回滚。这样做不需要 WorkBuddy 的信封密钥，也不需要自己重新加密 token。

**范围**：Trae（国内版、国际版）、WorkBuddy / CodeBuddy（国内版、国际版）、Qoder（国内版、国际版，各有 IDE 与 Work 两套登录态）、豆包（只有国内版）、百度搭子 DuMate（国内版，单客户端 `auth.json` 多账号档案，可直接切换档）；千问办公的登录态位置要先调研（§3.11）。Windows 先行。CodeArts 没有客户端登录态文件，不涉及。

**面板上怎么用**：第一次使用是"登录一个、建档一个"——在客户端里登录账号 A，回到面板点「为当前账号建档」；再登录 B，再建档。之后每个已建档的账号是一张卡片，点「在客户端中切换到这个账号」即可。切换会关闭并重启客户端，关闭前弹确认（客户端里未保存的内容可能丢失）。

**各客户端的登录态位置**（Windows；`TraeWorkAssistant` 主干的 macOS 分支只有预留，没有实现）：

| 客户端 | 位置 | 格式 | 设备标识是否随快照 |
|---|---|---|---|
| Trae CN | `%APPDATA%\Trae CN\User\globalStorage\storage.json`、`state.vscdb` | `tc` 信封（AES-128-CBC，密钥由内置常量派生）；vscdb 是 SQLite | 是（快照含 `machineid`、`aha\`、`Partitions\trae-webview`） |
| WorkBuddy | `%LOCALAPPDATA%\CodeBuddyExtension\Data\Public\auth\workbuddy-desktop.info` | JSON；5.6.2 起 token 是 `$wbEncrypted` 信封，`account.uid` 仍是明文 | 不涉及 |
| CodeBuddy CN | `%APPDATA%\CodeBuddy CN\User\globalStorage\state.vscdb` | SQLite，Electron safeStorage | 未读到 |
| Qoder CN | IDE：`%APPDATA%\QoderCN\User\globalStorage\state.vscdb`；Work：`%APPDATA%\com.qodercn.app.stable\auth.v1.dat` | `v10` + AES-256-GCM，密钥受 DPAPI 包裹 | 是（每账号一个 `device_profile.machine_id`） |
| 豆包 | `%LOCALAPPDATA%\Doubao\User Data` | Chromium profile。快照内容：`Local State`、`Last Version`、根级的 `saman_app_state` 与 `saman_shell_db_storage`，以及每个 Profile 下的 `Network\Cookies*`、`Local Storage\leveldb`、`Session Storage`、`DoubaoStorage`、`Preferences` | 不涉及 |
| 百度搭子 DuMate | `%APPDATA%\qianfan-desktop-app` 下的 `auth.json` + `.cookie-key`（`accountProfiles` 保存多个账号档案，`activeProfileId` 指向当前账号） | Electron Cookie 罐：`auth.json` 里密文为 base64(iv12+tag16+AES-GCM)，密钥在 `.cookie-key` | 不涉及（每账号数据在 `qianfan_desk_xdg/<bceAccountId>` 各自独立，不随快照复制） |
| CodeArts | 没有找到客户端登录态文件，不支持切换；它的账号走 OAuth 或 AK/SK 进 aiControl 账号库 | — | — |

**国际版的差异**：Qoder 国际版的登录态在 `%APPDATA%\com.qoder.app*`（国内版是 `com.qodercn.app*`）；WorkBuddy 国际版客户端的 auth 文件布局是另一种变体；Trae 国际版的路径未读到。两个版本的登录态互不通用，面板上账号按"客户端 × 版本"区分，切换只在同一客户端的同一版本内进行。

**流程（六步）**：

1. 预检：目标账号的快照存在；确认客户端当前登录的是谁；豆包先向服务端确认目标快照的会话仍然有效。
2. 关客户端：面板确认后，按进程名枚举，先发 `WM_CLOSE` 等 5–8 秒，仍不退再按 PID 结束。
3. 备份当前：存为 `last` 快照；只有探测到的登录 uid 与记录一致时，才回写该账号自己的快照。
4. 清残留再写入：Trae、Qoder 删 `code.lock` 与 `state.vscdb-wal` / `-shm`；CodeBuddy 删后两者；WorkBuddy 删 `.logged-out`。
5. 还原目标快照并重启客户端，校验身份：Trae 20 秒内读 `dynamicConfig.log` 里的 `uid`；WorkBuddy 30 秒内看 `account-snapshot.json` 的 `primary.uid`；Qoder 解出当前登录 id 比对；豆包没有切换后校验，只确认进程存活并提示用户核对。
6. 回滚：还原出错或快照无效（0 个文件、缺关键文件），先试上一代快照，再不行还原 `last` 并重启。校验超时只告警，不自动回滚。

**快照保留**：每个账号两代（`.bak`、`.bak2`）加一份 `last`，存放在 `data/profiles_<客户端>/<uid>/`，整体用 Fernet 加密。快照里可能有绑定本机与系统用户的内容（DPAPI、safeStorage），换机器或换系统用户后无法还原，面板要提示。没有快照的账号不允许切换，提示"先在客户端登录一次并建档"；不采用"用账号库里的 token 合成登录文件"的做法，因为客户端是否接受明文字段没有依据。

**切回去时恢复现场**：快照里带着该账号的界面会话数据（豆包的 Local Storage 与 Session Storage、Trae 的 `Partitions\trae-webview`），切回这个账号时一并还原。

**设备标识隔离**：只做"还原该账号自己的真实设备标识"。Trae 和 Qoder 的设备标识本来就在快照里，还原即带回。不生成或重置设备标识（§3.4）。

**续期只能有一方**：Trae、WorkBuddy 的 refreshToken 是轮换链，客户端和 aiControl 同时续期同一个账号会互相作废。规则是：客户端当前登录着的账号由客户端续期，aiControl 只读取；其余账号由 aiControl 续期，并把新 token 写回它自己的快照（Trae `tc`、Qoder `v10` 可以重新加密；两个参考实现都没有回写 WorkBuddy 的代码，WorkBuddy 只走长效令牌通道、不写快照）。切走某个账号时，先把它最新的登录态补进快照。Trae 的轮换还会作废客户端自己手里的那一份，等于把用户正在用的客户端踢下线，`CreditDaddy` 因此有意不做 Trae 的自动续期，和这条规则一致。

**接口**：`GET /api/switcher/clients`（检出哪些客户端、当前登录谁）、`POST /api/switcher/snapshot`（为当前登录的账号建档）、`POST /api/switcher/switch`（切到指定账号，返回每一步进度）、`POST /api/switcher/rollback`。

### 3.10 OpenAI 兼容 API 网关

**定位**：后端里的一个可选模块，把账号池里的额度以 OpenAI / Anthropic / Codex 三种兼容协议暴露给本机其他 AI 工具（Cursor、Claude Code、OpenCode、Cline 等）。账号池与签到共用同一个账号库和凭据体系（§3.2），不另外维护一份 token。

**对外接口**（三种协议的路径与请求格式和 `TraeWorkAssistant` 一致，按 OpenAI 或 Anthropic 兼容方式配置的工具只需把 Base URL 指向 `http://127.0.0.1:<端口>/gateway`）：

- `GET /gateway/v1/models`；`POST /gateway/v1/chat/completions`（OpenAI）、`/gateway/v1/messages`（Anthropic）、`/gateway/v1/responses`（Codex）。
- SSE 流式，15 秒 keep-alive。三种入口先归一成内部格式，再分发到账号池。
- 鉴权用 `Authorization: Bearer <网关 Key>`，与面板的 `X-AIC-Token` 分开。Key 分主 Key 与子 Key，子 Key 可设日请求配额和账号白名单。
- 默认与面板同端口、同监听地址（`127.0.0.1`），路径前缀 `/gateway/`。改绑非环回地址后必须启用 Key。
- 模型名可以带池前缀（如 `trae/<模型>`）指定走哪个池。Android 默认关闭。

**四个上游池**（host 与 path 取自 `TraeWorkAssistant` 源码；未真实联调）：

| 池 | 上游 | 转换要点 |
|---|---|---|
| Trae | `POST https://trae-api-cn.mchost.guru/api/agent/v3/llm_utils_chat` | content 转数组；工具声明里 `function` 改名 `function_call`、`parameters` 转成字符串；补 `config_name`、`model_name`、会话与设备 id；恒流式；响应是 `output` / `token_usage` / `done` / `error` 四种事件 |
| WorkBuddy | 国内 `https://copilot.tencent.com/v2/chat/completions`；国际 `https://www.workbuddy.ai/v2/chat/completions` | 请求体接近 OpenAI：合并同角色消息；`developer` 转 `system`；首条必须是 system；恒流式；必带 `origin`、`referer`、`X-User-Id`、`X-Domain` 与三个 `X-Conversation-*` 请求头 |
| Qoder | `POST https://gateway.qoder.com.cn/algo/api/v2/service/pro/sse/agent_chat_generation` | 请求体先编码，再按客户端算法签名（AES + RSA + MD5）；agent 信封体；响应外包一层 `{statusCodeValue, body}` |
| CodeArts | `POST https://snap-access.cn-north-4.myhuaweicloud.com/api/v2/chat/completions` | OpenAI 兼容；每请求 `SDK-HMAC-SHA256` 签名；先登记并发名额，单账号 3 个 |

**国际版的池**：WorkBuddy 国际版上游是 `https://www.workbuddy.ai/v2/chat/completions`，可以并进 WorkBuddy 池（`workbuddy2api-panel` 的分支有"国内 / 国际双域合池"的做法）。Qoder 国际版、Trae 国际版、千问办公的对话上游没有读到，P8 先不做。WorkBuddy 这一个池另有三个 MIT 的 Go 实现和一个 Python 实现（`workbuddy2api-hub`）可参照。

**选号**：默认"最早过期优先"（先用掉快过期的额度），可切换为"余额最多优先"或轮询。候选账号要满足：已启用、未冷却、余额高于保留阈值（默认 50）。单账号并发默认 1。每个请求最多换号 3 次；首字已经发给调用方之后不再换号。跨池默认顺序 WorkBuddy → Trae → Qoder → CodeArts，可按模型覆盖；同一会话在 5 分钟内粘在同一账号。

**错误处置**：

| 上游返回 | 处理 |
|---|---|
| 401 | 标记凭据失效，刷新后换号 |
| 429 | 冷却 60 秒（优先用 `Retry-After`），换号 |
| 5xx | 连续 3 次后熔断，30 分钟起翻倍，封顶 6 小时 |
| 余额耗尽 | 冷却到次日 04:00 |
| 403 / `11140` | 禁用该账号并告警（账号级限制） |
| `11128`（`request illegal`） | 停止本次请求，该池冷却 10 分钟，上游原话返回调用方，发告警。见下 |
| 其他 400 | 原样返回调用方 |

**`11128` 是网关绕不开的限制**：上游会按请求指纹拦截"不是它自己的客户端发出的请求"，换号、换模型都没用；另有 HTTP 200 但零内容的情况。aiControl 收到即停、冷却该池、告警，零内容按失败处理；不改写请求去绕过这个判定（§3.4）。按参考实现自己的文档，反复触发会导致账号被封，这一点要写进用户文档。

**用量与限流**：新表 `gateway_usage`（时间、池、模型、账号、Key、输入 / 输出 / 缓存 token、credits、耗时、首字耗时），保留 90 天。限流信息从 429 的 `Retry-After` 与上游文案里学，记为"账号 × 模型"的冷却。余额沿用 P4 的余额快照；Qoder 另有 `GET https://openapi.qoder.com.cn/sash/api/v2/me/usage`。网关请求本身就算账号活跃，不另发保活请求。

**可移植性**：路由、鉴权、SSE、选号、冷却、用量都可以用 Starlette 的 `StreamingResponse` 加 `httpx.AsyncClient` 实现；签名要用的 AES / RSA / MD5 / HMAC 由现有 `cryptography` 提供。工作量最大的是流式状态机（三种出口协议各自的事件序列、工具调用增量的合并），其次是四个非标准上游的适配。

### 3.11 国内版与国际版

**建模**：账号的维度从"平台"改为"客户端 × 版本"。`registry.py` 里每个客户端一个条目，下面分 `cn` 与 `intl` 两个版本，各自记录域名、接口地址、登录方式、登录态位置、是否有每日活动。两个版本的令牌互不通用（WorkBuddy、Qoder 均如此），账号库里分开存放。

**各客户端两个版本的情况**（Windows 路径；带 ✅ 的才有每日活动）：

| 客户端 | 国内版 | 国际版 |
|---|---|---|
| Trae | ✅ 每日签到。Trae CN / TRAE SOLO CN；接口 `api.trae.com.cn`、`api.trae.cn`；登录态 `%APPDATA%\Trae CN\User\globalStorage\storage.json` | 没有签到活动（官方定价页没有每日签到）。套餐 Free / Pro / Pro+ / Ultra。浏览器登录可用（授权码 + PKCE）；登录态位置未读到 |
| WorkBuddy / CodeBuddy | ✅ 每日签到。接口 `copilot.tencent.com`；凭据目录 `%LOCALAPPDATA%\CodeBuddyExtension\Data\Public\auth\`（macOS 在 `~/Library/Application Support/CodeBuddyExtension/…`） | 没有签到接口。`CreditDaddy` 试过"每天发一次对话保持活跃"的路径，因服务端收紧识别已下线。域名 `workbuddy.ai`、`codebuddy.ai`；设备授权登录（Google / GitHub / X）；auth 文件布局是另一种变体；按令牌签发域名区分版本 |
| Qoder | ✅ 每日 100 Credits。接口 `openapi.qoder.com.cn`；登录态 `%APPDATA%\com.qodercn.app*`；面向试用、专业版 / 高级版 / 旗舰版个人付费订阅和会员卡用户。是否强制设备标识各仓库说法不一（`CreditDaddy` 称国内版不受风控限制；`88lin`、`ziyouvip` 的国内版请求都带设备标识），实装时实测 | ✅ 每日 100 Credits。接口 `openapi.qoder.sh`；登录态 `%APPDATA%\com.qoder.app*`；面向 Pro 试用和 Lite / Pro / Pro+ / Ultra 个人付费订阅用户。服务端严格校验设备风控身份（`Cosy-MachineToken` / `Cosy-MachineCode` / `Cosy-MachineType`），**每台设备每日只能领一个国际版账号**；风控凭据由本机客户端组件生成，约 50 分钟刷新一次 |
| 豆包 | ✅ 豆包 / 豆包工作每日签到。登录态 `%LOCALAPPDATA%\Doubao\User Data` | 没有以"豆包"为名的国际版（海外的对应产品是 Cici），不涉及 |
| 千问办公 | 没有每日登录积分（官方：2026-11-01 18:00 起）。订阅 500 / 2,000 / 4,000 积分每月，每月 1 号另赠 100；新用户 300 积分，3 个月有效 | ✅ 每日登录送 200 积分（官网标注为限时奖励），注册送 500。Free $0、Plus $20/月、Pro $40/月。没有公开的开发者接口 |

Qoder 两个版本共用的规则（`88lin` 的工作助手 README 引官方活动页）：每天 10:00（UTC+8）刷新，每个窗口 100 Credits，领取后 30 天有效，不能补领，领取接口幂等；免费体验版自 2026-11-19 起不再开放领取，团队版和企业订阅不适用。

**因此各版本接入的范围**：

| 客户端 | 版本 | 签到 | 余额监控 | 登录态切换 | 网关池 |
|---|---|---|---|---|---|
| Trae | 国内版 | 做 | 做 | 做 | 做 |
| Trae | 国际版 | 平台没有 | 做 | 做 | 待调研上游 |
| WorkBuddy | 国内版 | 做 | 做 | 做 | 做 |
| WorkBuddy | 国际版 | 平台没有 | 做 | 做 | 做 |
| Qoder | 国内版 | 做 | 做 | 做 | 做 |
| Qoder | 国际版 | 做（每设备每日一个账号） | 做 | 做 | 待调研上游 |
| 豆包 | 国内版 | 做 | 做 | 做 | 不做 |
| 千问办公 | 国内版 | 平台没有 | 做 | 待调研 | 不做 |
| 千问办公 | 国际版 | 先调研再定 | 做 | 待调研 | 不做 |

**千问办公（QwenWork）**：阿里巴巴的 AI 办公产品，国内版 `qwenwork.cn`，国际版 `qwenwork.ai`，都有 Windows 和 macOS 客户端。它和通义千问聊天是两个产品。GitHub 上没有它的签到实现；`CreditDaddy` 把它列在支持的产品线里，但 README 没有说明具体做了什么。接入前要先做一次可行性调研：

1. 装国际版客户端并登录，找到它的数据目录与登录态文件（参照其他客户端，多半在 `%APPDATA%` 或 `%LOCALAPPDATA%` 下）。
2. 抓一次"每日登录奖励到账"和"查看积分余额"的请求，确定接口、鉴权头，以及奖励是登录即发还是要手动领取。
3. 国内版同样抓一次余额接口。
4. 调研有结论再写适配器，结论回填到上面两张表。

国际版的每日登录奖励是限时活动，随时可能结束，适配器要能返回 `inactive`。

**实施上的三点注意**：

- Qoder 的设备标识（两个版本）都取自本机已安装的客户端，不另外生成设备身份。国际版每台设备每天只领一个账号，命中限制时如实提示，不换设备标识重试。
- Qoder 适配器要把三种"没领到"分开：账号不符合资格（返回 `inactive`，面板写明原因）；活动未下发（按"未到窗口"处理，到点再查）；本窗口已领（`already`）。
- Trae 的 refreshToken 轮换会作废客户端自己手里的那一份。`CreditDaddy` 因此有意不做自动续期，这与 §3.9"续期只能有一方"是同一条规则。
- 适配器遇到"该版本没有活动"时返回 `inactive`，不计失败，面板显示"该版本无签到活动"。

---

## 4. 分期实施

每期可独立合并发版；P0 + P1 对应 v1.1.0，P2 + P3 对应 v1.2.0，P4 + P5 对应 v1.3.0，P6 对应 v1.4.0，P7 + P8 对应 v1.5.0，P9 + P10 对应 v1.6.0，P11 对应 v2.0.0。

依赖关系：P8 依赖 P1 的凭据体系；P9、P10 依赖 P7 的 CDP 客户端与密钥获取；P11 没有新增依赖，可以和 P7–P10 并行推进。

### P0 内核修正（前置，必须先做）

状态：已完成（2026-12-13）。与计划的出入：`verified` 保留为"有参考实现"（面板和测试在用），新增 `tier` 分级，"本版本是否已实装"由 `factory.REAL_ADAPTERS` 派生成 `real`；另外改了一条行为——没实装的平台不再用 Mock 伪造签到成功，演示凭据在已实装平台上必须显式写 `"mock": true`。

**目标**：让后端能承载真实适配器，并修掉现有缺陷。

后端：

- `services/checkin_service.py`：幂等判定只认终态成功（`ok` / `already` / `inactive`）；非终态记录原地更新并累加 `attempts`。
- `adapters/base.py`：`AdapterResult` 增加 `code`（平台错误码）、`attempts`、`retry_after`；状态集合按 §3.2 扩展。
- `adapters/http.py`、`adapters/credentials.py`（新）：见 §3.2。
- `adapters/factory.py`：改为注入 `ctx`；保留旧签名的兼容包装，`MockAdapter` 行为不变。
- `db.py`：新增 `migrate()`（`PRAGMA table_info` 判断后 `ALTER TABLE … ADD COLUMN`）；`checkin_records` 加 `attempts`、`code` 两列。
- `adapters/registry.py`：改分级，增加 `tier` / `auth` / `editions`（`cn` 与 `intl` 各自的域名、接口、登录方式、登录态位置、是否有活动，§3.11）/ `refs`；`verified` 保留为派生字段（`tier in (A, B)`），并新增"无签到机制"状态。

CI：`.github/workflows/build.yml` 增加 `test` job（pytest），android / desktop 依赖它。

**验收**：§1.2 的复现脚本变为 `failed → ok`（第二次重试成功）或 `failed → failed`（持续失败），不再出现 `already`；现有 27 项 + 新增用例全过；老库文件启动后自动补列。

工作量：M。

### P1 首批真实适配器 + 添加账号

状态：已完成（2026-12-13），未经真实账号联调。百度搭子从 B 级提前到这一期（两个 MIT 参考实现，接口最简单）。Trae 的签到适配器不带续期：参考实现的新版 `ExchangeToken` 要求设备签名（ECDSA P-256 + 设备密钥），旧端点会失败，所以 token 过期后要重新导入。

**目标**：A 级平台能真实签到：Trae CN、WorkBuddy 国内版、Qoder 国内版与国际版。

后端：

- `adapters/trae.py`、`workbuddy.py`、`qoder.py`：实现 `probe` / `checkin` / `balance`，链路见 §3.3。
- 每个适配器内按版本（`cn` / `intl`）分支出各自的接口地址、凭据格式与登录态位置（§3.11）。平台没有签到活动的版本，`checkin` 返回 `inactive`；Qoder 国际版另有"每台设备每日限领一个账号"的限制，命中时同样返回 `inactive` 并写明原因；不符合活动资格的账号也返回 `inactive`（§3.11）。
- `services/credential_service.py`：导入（手填、粘贴 token JSON）、`refresh_due()`、到期天数。
- API：`POST /api/accounts/{id}/probe`（测试连接，只读）、`POST /api/accounts/{id}/refresh`（手动续期）、`PUT /api/accounts/{id}/credential`（更新凭据）、`GET /api/accounts/{id}/credential`（只返回是否已设置、到期时间、`auth_mode`）。

前端：

- 账号页"添加账号"向导：选平台（A 级在前，标注凭据方式）→ 填别名与凭据（按平台渲染表单）→「测试连接」显示昵称/余额/凭证到期 → 保存。
- 账号卡片增加凭证到期标签；"通知与平台"页的平台胶囊按四级分组。

打包：`aicontrol-backend.spec` 的 `hiddenimports` 登记新模块；`tools/build_apk.py` 无需改（整目录同步）。

**验收**：Trae CN、WorkBuddy 国内版、Qoder 国内版、Qoder 国际版各用真实账号签到成功一次；对没有签到活动的版本（Trae 国际版、WorkBuddy 国际版）返回 `inactive` 且不计失败；重复运行返回 `already` 且不加积分；用假平台模拟 `9074` / `12153` / 429，分别落到 `device_rejected` / `no_session` / `cooldown`；Android 构建通过且 `verify()` 通过（真机运行仍属未验证项）。

工作量：L。

### P2 任务体系

状态：已完成（2026-12-13）。成长中心接口和 P1 一样没有用真实账号联调。两条验收都用本地回放测过（`tests/test_tasks.py`、`tests/test_growth.py`），面板流程用演示账号冒烟过。与计划的出入：

- 成长中心最初只接了 WorkBuddy 国内版的五项（任务领奖、Buddy 旅行、补登卡、连登兑换、开盲盒）；P13（2026-12-17）补齐剩余四项：小程序通道任务（`X-Client-Platform: miniprogram`，没开通道时记 inactive）、活动任务（`/portal/activity/tasks` 只领已完成未入账的，活动码从 banner 与默认值发现）、礼包与补偿（`/billing/meter/check-gift-claimed` / `compensation-status`）、Buddy 盲盒（`/buddy/quota` + `/buddy/open`，不可逆，默认只查不做，每轮最多开一个）。
- "只查不做"的查询结果不落 `action_records`：否则早上的只查会把当天记成已了结，之后再改成自动就不执行了。结果只在当次执行日志里出现，日志里记 `[DRY]`。
- 全局设置是上限：任务里只能比设置更保守（关闭 < 只查不做 < 自动执行），不能把"只查不做"升成自动；手动执行接口同理，对非自动子项带 `mode: auto` 返回 422。
- 补跑时间是 `now + max(阶梯间隔, 平台给的 retry_after)`，且要早于当天截止时间才排。补跑写在 `tasks.retry_at` / `retry_step`，重启后恢复，只跑当天还没了结的账号和动作。
- 渠道拦截（`channel_blocked`）和账号受限（`restricted`）算当天终态，不补跑；遇到就停，不改写请求去绕。写请求上限只管成长中心和领任务奖励，抽奖不计入。
- 动作目录（`GET /api/actions`）里 `platforms` 为 `null` 表示不看适配器：抽奖看该平台有没有启用的活动，过期检查是全局的。

**目标**：从"只会签到"扩展为可编排的自动化任务，并解决漏签。

后端：

- `services/runner.py`：`run_action(account_id, action, opts)` 统一入口，落地 §3.2 的状态机与 5 条纪律。
- 动作扩展：`checkin`、`claim`（任务奖励）、`growth`（成长中心，逐项开关）、`lottery`、`reconcile`（巡检补签）、`balance_sync`（只读刷新余额）、`expire_check`。
- 新表 `action_records`（`account_id` / `action` / `target` / `checkin_date` 唯一键），与 `checkin_records` 分开。
- 任务重试策略：`tasks` 加 `options_json`，默认 `{"stagger": [5, 15, 30, 60], "deadline": "22:00"}`；错过或失败后按阶梯补跑，当天截止。
- 成长中心默认开关：旅行、任务接单与领奖**开**；盲盒、连登兑换、补登卡**只查不做**；每账号每日写请求上限 20。

前端：任务新建/编辑弹窗（名称、cron 校验、动作勾选、重试策略）；任务详情显示各动作结果。

**验收**：配置"08:00 签到 + 22:00 前按阶梯补跑"，模拟首轮 `cooldown` 后在下一阶梯自动补成功；成长中心"只查不做"的动作在界面上不出现执行按钮且后端拒绝写请求。

工作量：L。

### P3 通知与告警

状态：已完成（2026-12-13）。各渠道的请求格式对照 `Sitoi/dailycheckin`（MIT）的 `dailycheckin/utils/message.py` 写，**没有向真实服务发过**：单元测试用本地回放校验请求体和对失败应答的判定，冒烟只走了自定义 Webhook（本机接收端）。三条验收都测过（`tests/test_notify.py`），"立即签到触发登录失效告警、再签一次不重复"在面板上用演示账号冒烟过。与计划的出入：

- 当日去重按"事件 + 账号 + 日期"，先占位再发送：发失败的记录不算数，下次还会再发。被限流、网络不通这类还会自动补跑的失败不当场报，等当天补跑结束仍没成才报 `checkin_failed`；渠道拦截、设备号被占这类不补跑的当场报。
- `no_session` / `restricted` 在发现的地方就报（签到、任务里的各个动作都会走到），同一个账号已经是这个状态的不再报，也不归到 `checkin_failed` 里重复报。
- `cred_expiring` 只提醒不能自动续期的凭证（凭据里没有续期令牌、且有到期时间的），按剩余天数分三档（1 天内 / 3 天内 / 更久）各提醒一次；能自动续期的不打扰。
- 日报默认 21:30。调度器每次重载 20 秒后补查一次，到点时没开机的在下次启动时补发（安卓端的定时唤醒也会顺带补发）；面板上的"立即发送"不受当天已发限制。日报里有"需要处理"的清单，全部正常时只有一句"一切正常"。
- 没配置任何渠道时也落一条记录（渠道 `none`、状态"已跳过"），面板里能看到"因为没配渠道所以没发出去"。
- 积分过期告警沿用原来按过期记录打标记的做法（每条记录每档只提醒一次），只是改走同一个 `emit`，不再单独走邮件、飞书两个函数。
- 安卓端除日报外的通知（含测试消息）同时发一条系统通知；桌面端没有。

**目标**：出问题能第一时间知道，正常时安静。

后端：

- `services/notifier.py` 重构为渠道插件：保留 `email` / `feishu`，新增 `wecom`（企业微信）、`pushplus`、`bark`、`serverchan`、`telegram`、`dingtalk`、`webhook`。全部纯 HTTP，无新依赖。
- 事件类型：`expire_critical` / `expire_warn`（现有）、`checkin_failed`、`no_session`、`restricted`、`cred_expiring`、`daily_report`。
- `notifications` 表加 `event`、`dedup_key` 两列，同账号同事件当日只发一次。
- 静默策略：全部成功且无异常时不发；日报默认开、可关。
- 设置项：各渠道密钥沿用现有的 Fernet 加密方式；`settings.py` 的 `TEXT_KEYS` / `SECRET_KEYS` 扩展。

前端：通知设置改为按渠道分组的表单，每个渠道独立"发送测试"；通知记录按渠道显示图标。

**验收**：每个渠道有 payload 构造单测；模拟 `no_session` 触发一条告警且同账号当日不重复；全部成功时只产生日报（或按设置不产生）。

工作量：M。

### P4 积分中心增强

状态：已完成（2026-12-13）。快照、趋势、待办、规则估算都用本地数据测过（`tests/test_credits.py` 27 项），面板在演示数据上冒烟过。与计划的出入：

- 快照表 `balance_snapshots` 一天一条（当天再取到余额就覆盖），带 `source`：`reported` 是平台回读到的真实值，`local` 是只有本地推算时的记录。dry_run 不写快照。
- 趋势 API 的余额是"该日及之前最近一次快照"，没有新快照的日子沿用上一次，图上用空心点区分，卡片上写清"N/M 天取到过平台余额"，不把"没有新数据"画成"余额没变"。窗口之前也读 120 天，免得窗口内前几天没有快照时无从沿用。
- 待办 `/api/dashboard/todos` 的"今天没跑"要有前提：存在启用中的签到 / 巡检任务，且它今天已经跑过或已过点，才把没有当天结论的账号列出来——否则刚过午夜会报一堆假待办。`count` 只数要处理的（critical / warn），"还没配通知渠道"这类提示不计。
- 连续天数：适配器上报值优先（`detail_json.streak_source = reported`），没有就按本机签到记录推算并标 `local`，面板写"本期 N"而不是"连续 N"。老记录里没有这个标记，按原来的口径当作上报值处理。
- 平台积分时效规则进 `registry.PLATFORMS[key].validity`（`daily` 当日窗口 / `rolling` 每笔 N 天 / `month_end` 月底清零），先登记 Qoder、MiniMax、WorkBuddy 三个。估算条目 `point_expiries.source = 'rule'`、`ref_id = rule:账号:过期日`，按（账号, 过期日）汇总当天进账原地重算，不会叠加；平台一旦上报过真实过期日，该账号的估算条目全部删掉。面板、邮件、飞书卡片、日报里都标"估算"。
- 凭证风险补了"续期令牌年龄"：能自动续期的账号，之前完全不提醒；现在会读 refreshToken 的 JWT `exp`，令牌自己快到期也报（`kind = refresh`，文案说"续期令牌"）。续期令牌是不透明字符串读不到寿命时仍然不猜。
- 日报的"当前余额合计"改用快照的真实余额，从没取到过余额的账号退回本地流水。

**目标**：看得见余额变化和凭证健康度。

后端：

- 新表 `balance_snapshots`；`balance_sync` 动作与每次签到后写入快照。
- API：`GET /api/credits/trend?account_id=&days=30`、`GET /api/dashboard/todos`。
- 凭证到期纳入预警（JWT `exp` 或刷新令牌年龄，提前 7 天）。
- 口径修正：适配器上报了连续天数就用上报值；没有就显示"本期累计"并标注。平台积分时效（`zaoba` 对照表：Qoder 当日窗口、MiniMax 30 天、WorkBuddy 月底/活动截止清零）作为过期预警的规则来源之一。

前端：总览增加"待办"卡片与余额趋势图（原生 SVG，保持零构建）；账号详情增加 7/14/30 日切换。

**验收**：连续 3 天有快照后趋势图出图；凭证剩余 5 天时出现待办与告警；适配器不上报 `expire_at` 时仍能按规则给出过期提示。

工作量：M。

### P5 本机导入与登录辅助

状态：桌面 / 浏览器模式已完成（2026-12-13），Android 登录页没做（需改 Java）。"从本机客户端导入"支持 Trae、WorkBuddy、Qoder（两个版本）、百度搭子；"浏览器登录"四个平台都接入，拿到的凭据自动写进账号（新建，或覆盖指定账号的凭据），接口是 `POST /api/login/start` → `GET /api/login/status` 轮询。WorkBuddy 新版客户端的 accessToken 是加密信封，导入时会如实报"暂不支持"，要等 P7 取到客户端内嵌的密钥；浏览器登录走的是平台自己的登录接口，拿到的就是明文令牌，不受这个问题影响。

**目标**：桌面端免手填；Android 端能在应用内完成授权。

桌面 / 浏览器模式（纯 Python，不改 Rust）：

- "从本机客户端导入"：扫描已知路径并让用户确认后导入。Trae：`storage.json`（取 token 与 `iCubeAuthInfo://icube-dc:<数字>` 设备号）；Qoder：国内版 `com.qodercn.app.*auth.v1.dat`、国际版 `com.qoder.app*`（DPAPI + AES-GCM）；WorkBuddy：凭据目录 `%LOCALAPPDATA%\CodeBuddyExtension\Data\Public\auth\`，两个版本的账号都在里面，按令牌签发域名区分，国际版桌面客户端的 auth 文件布局是另一种变体；5.6.2+ 走长效令牌通道，信封解密与 `wbipc` 代发在 P7 接入后并入。全程只读，不修改客户端文件。
- OAuth 登录辅助（已实现，`app/logins/`）：起一个临时本地回调端口、打开系统浏览器、轮询结果。实际落地的四条与原先的设想有出入，以实现为准——
  - Trae 国内版：SOLO 谱系的授权页 + 本机回调端口（`ChenLun-dev/Trae-Checkin`，MIT），回调带 `refreshToken` / `userJwt`；浏览器不在同一台机器时可以粘贴回跳链接。设备号必须是装过客户端的机器上注册过的真实号，浏览器登录不注册设备。**没做**：扫码后手动粘贴、国际版的授权码 + PKCE。
  - Qoder 国内版、国际版：设备授权（本地生成 PKCE 校验串 → `qoder.com` / `qoder.cn` 的设备授权页 → 轮询 `deviceToken/poll`），两个版本只差域名。参考实现里每次登录换一个新的 `machine_id`，这里改成用本机客户端的 `auth.machine-id`，没装客户端时用这份安装的固定标识。
  - WorkBuddy 国内版、国际版：同一条 state 轮询流程（`auth/state` → 浏览器登录 → `auth/token` → `login/account`），只差站点域名（`www.codebuddy.cn` / `www.workbuddy.ai`）。国际版**不是**设备授权 + Google / GitHub / X 登录。
  - 百度搭子：用系统里已装的 Chrome / Edge 开一个独立配置目录的窗口，登录后通过调试协议读 Cookie；调试端口只监听 127.0.0.1，读到就关窗口。
  - Qoder、WorkBuddy 两条的请求格式按 `CreditDaddy`（AGPL-3.0）的源码核对，代码为独立实现，没有复制。

Android（需改 Java）：

- `MainActivity` 增加登录 WebView，拦截回跳并把凭据交回 `bootstrap.py`。

**验收**：Windows 11 上 Trae CN、WorkBuddy 国内版、Qoder 国内版与国际版各完成一次"导入 → 签到"；Trae 国际版与 WorkBuddy 国际版各完成一次登录与余额查询；OAuth 辅助三个平台各成功一次；Android 登录页在真机上走通（当前无可用设备，列为未验证项）。

工作量：L。

### P6 扩展平台与自定义平台

状态：已完成（2026-12-13），但验收第一条没过——三个新适配器和 P1 一样**没有用真实账号联调过**，没有任何一条平台上的真实签到记录；接口按参考实现的源码写，测试用本地回放（`tests/test_b_tier.py` 43 项）。另外两条验收对着本机起的假平台（局域网 IP 上的 https 服务）实测过：自定义平台的成功 / 已签 / 失败判定（`tests/test_custom.py` 33 项），备份导进另一个空库后账号能签到。与计划的出入：

- B 级适配器实装了三个：豆包（Cookie）、有道 LobsterAI、智谱清言，都进了 `REAL_ADAPTERS`，"添加账号"表单按平台列出要填的字段。**没做**三个：MiniMax Code 和 AgentRouter——找得到的参考实现（`zaoba` 的 `minimax.js`、`jiang7f/checkin-agentrouter`）都是浏览器自动化，在页面里点击，没有可移植的 HTTP 接口，要等 P10 浏览器兜底；千问办公——§3.11 的可行性调研要先有客户端或登录态，手头两样都没有，也没有公开实现可读，调研没有进展。百度搭子已在 P1 实装；New API 中转站不单独写适配器，走自定义平台。
- 豆包多了"浏览器登录"（独立配置目录的浏览器窗口，登录后读 `sessionid` 类会话 Cookie），和 P5 百度搭子那条是同一个机制；**没有对着真实的豆包站点跑过**，只用假的启动器和假的 Cookie 测了接线。LobsterAI 多了"从本机客户端导入"（只读桌面端登录态库的 `auth_tokens`），本机没装客户端，实机只核对到"没找到"这条提示，读取逻辑靠单测。
- LobsterAI 没有余额接口（参考实现只做签到），所以只报签到结果和连续天数，不记余额。智谱清言的 token 约 24 小时过期，参考实现靠浏览器续，本版本不自动续期，过期后要重新填写，面板里写明了。三个平台都没有登记积分时效规则（参考实现没有说明），过期估算不覆盖它们。
- 自定义平台（`adapters/generic.py`）的地址限制比计划宽：回环、链路本地、组播、保留段照拒，**内网地址放行**（自建 New API 网关常常就在局域网里）。保存模板时校验一次、发请求前再拦一次，都是"检查时解析"，挡不住 DNS 重绑定，要绝对隔离得靠出站防火墙。判定是一小组条件（`eq / ne / in / gt / lt / exists / truthy / contains`）；接口通了但响应哪一组都不符合时记失败，原因里带上平台返回的内容。`points` 不写时按常见字段名（`quota`、`balance`、`points`、`credits`、`left_score`…）在响应里自动认余额，认错了就显式写取值路径盖掉。
- 备份是一个 JSON 文件：口令经 PBKDF2 派生密钥后整体加密，与本机 `.secret.key` 无关，可以跨机搬运；内容是账号凭据、通知等设置、自定义平台。导入前有预览（会新增多少、跳过多少、本机缺哪些平台），模式是合并（默认，只补本机没有的）或覆盖（先清空）。本机就解不开的凭据（数据目录换过机器）带不走，导出、预览、导入结果三处都提示要重新填写。
- 示例数据换了：豆包、智谱清言接了真实适配器之后不再放示例账号，现在只放 CodeArts 和 MiniMax 两个演示账号（2 任务 / 1 抽奖，抽奖挂到 MiniMax 上）。老库里早期种子写入、一直没动过的"豆包-演示""智谱清言-演示"，启动时补上显式的演示标记，照旧当演示跑。
- 新增 `THIRD-PARTY-NOTICES.md`（仓库根目录）：移植了逻辑的参考项目、版权声明与 MIT 全文，以及只核对格式、调研未采用两类清单。`Minatoxiaohu/agent-auto-signin` 的许可证仍然没有核实（三次克隆都没连上）。
- 写测试和冒烟的过程中修了几处既有问题：签过到的账号删不掉，接口报 500（删账号时没把该账号的流水记录一起清掉，撞外键约束）；页内导入备份、删除自定义平台之后，面板里的平台清单不刷新；`HttpAdapter.prepare()` 在续期之后又把旧令牌读回去，同一次运行会续期两次；续期成功后紧接着断网，轮换后的新令牌被丢掉；浏览器登录的配置目录遇到带中文的别名都落到同一个 `default` 目录。

**目标**：把 B 级平台和任意 New API 站接进来。

- B 级适配器：豆包（Cookie，`sessionid`）、LobsterAI（有道）、MiniMax Code（设备授权）、百度搭子、New API 中转站、AgentRouter、智谱清言。
- 千问办公（QwenWork）：先做 §3.11 的可行性调研。调研通过后，国际版做每日登录积分的领取或确认，国内版只做余额监控。
- LobsterAI 链路（`L0NE-6`）：`https://lobsterai-server.youdao.com`，`/api/client-activities/slot` → `/{code}/context` → `check_in` → context 回读，续期 `/api/auth/refresh`。
- 百度搭子链路（`Minatoxiaohu`）：`console.bce.baidu.com/api/dumate/points/{loginBonusInfo,loginBonus}`。
- `adapters/generic.py`：请求模板驱动的通用适配器（method / path / headers / body、成功判定、`points_path`；常见字段名自动识别）。仅允许 `https`，拒绝回环与链路本地地址。
- 加密备份导出 / 导入（账号凭据 + 设置，覆盖或合并两种模式）。

**验收**：每个新平台各有一条真实签到记录；用假平台服务器验证自定义平台的成功、已签、失败三种判定；备份文件导入另一空库后账号可签到。

工作量：L。

### P7 通道框架：CDP、GUI 与密钥获取

状态：已完成（2026-12-13）。验收里四条在本机对着真实程序实测过，其余仍是替身验证。实测到的：
wbipc 代发（对本机运行中的 WorkBuddy 5.12.3 握手成功，`broker/GetPipe` → `c:wb.request/http.fetch` 回 HTTP 200，
读到今日已签、连签 75 天、加油站积分 7500、资源额度接口的字段名）；CDP 接管同一个客户端，在页面里调
`window.wb.account.checkinStatus()` 读到同样的数，并落了一张 131 KB 的留证截图；页面级 CDP 在本机 Chrome 158 上
跑通执行 JS、等元素、按文字定位点击、界面变化回读、`Page.captureScreenshot`、浏览器级 `Storage.getCookies`；
界面点击用脚本自建的窗口跑通窗口枚举、客户区坐标、投递点击、PrintWindow 截图；信封格式对本机两份登录态核对为
suite=1、两份登录态共用同一个 keyId，密钥缓存经本机 DPAPI 实测可存可取。
**内存扫描已实测**（同日稍后）：本机 WorkBuddy 运行中，扫描 8 个进程约 76 秒命中密钥，keyId 与登录态信封一致，
经 DPAPI 加密缓存后「从本机客户端导入」两份登录态都成功（一个国内版、一个国际版），
HTTP 适配器的只读探测对两个账号都通过——这是本项目第一次用真实账号联调通过一个适配器。
**踩到的事实**：运行时进程名是 `WorkBuddy-app.exe`，与安装目录里的 `WorkBuddy.exe` 不同，
参考实现的进程名单漏了它（已补进 `keys.PROCS` 与定位配置）。
**仍未实测**：`checkin()` 写路径（当天已签，没有发写请求）、`--inspect` 取密钥（客户端在跑时不该走这条）、
CodeArts 的 DOM 阶梯（本机没装 CodeArts）、界面点击在真实客户端上的坐标、安卓宿主（没有真机）。
新增测试 93 项（`tests/test_channels.py`），全量 448 项。

与计划的出入：

- 通道顺序：计划写"HTTP → CDP → GUI"，实装是 HTTP 优先、备用通道按 `rpc → cdp` 顺位回退；GUI 这一期只交付底层能力和面板校准工具，没有客户端配置走它。回退只在三种结果下发生（登录失效、渠道拦截 11-128、账号没填凭据），冷却和普通失败不回退——那是网络或平台的问题，客户端走的是同一条网络，也不该把回退当成重试。
- 备用通道"现在用不了"（客户端没装 / 没运行 / 没开调试端口 / 拉起失败）时顺位换下一条；全都不行就保留 HTTP 那条结论，并把每条通道的失败原因记在 `fallback_failed`，面板能看到为什么没切过去。
- 客户端定位配置外置为 `app/channels/specs/<key>.json`（可执行文件位置、进程名、调试端口、选哪一页、就绪判据、每个动作在页面里调什么），支持在数据目录 `channel-clients/` 放同名文件覆盖：客户端改版时改配置即可，不用重新打包。配置里标明"来自公开实现、未核对"的项在面板上标橙色。
- 两种操作页面流程：`js`（在页面里调客户端自己的接口，WorkBuddy 用这个）和 `dom`（操作阶梯：等就绪 → 前置步骤 → 读状态 → 点领取 → 0 / 2 / 4 / 6 秒回读；读不到明确结果记"待确认"并留截图，CodeArts 用这个）。
- 密钥通道不自动执行：接口要求 `confirm: true`；来源顺序是 环境变量 → DPAPI 缓存 → 内存扫描 / `--inspect`（按客户端是否在运行自动选，也可指定）。缓存写在 `data/wb-atrest-key.dpapi`，换机器或换系统用户即失效；`keyId` 对不上就提示重新获取。内存扫描只用只读权限（`PROCESS_QUERY_INFORMATION | PROCESS_VM_READ`），不调用任何写内存接口；`--inspect` 先确认客户端已完全退出（只对首个实例生效），并且只结束自己拉起的那个进程。
- 本机导入 WorkBuddy 现在支持加密信封（P6 时如实报"暂不支持"）：扫描结果带 `needs_key` / `key_id`，面板据此给"获取密钥"入口；明文登录态照旧直接导入。
- `accounts` 新增 `channel` 列（`''` 自动 / http / rpc / cdp / gui），所有账号动作改经 `services/channel_service.build` 构造适配器（原先 5 处直接 `get_adapter` 全部收口，并加了一条静态检查防止再漏）；能力矩阵与通道开关在设置页新增的"桌面能力"卡片，账号详情可单独指定通道，签到记录里显示经了哪条通道并可看截图。
- 顺手修了几处既有问题：续期发生在签到那一步时，轮换后的 refreshToken 会被写进 `checkin_records.detail_json` 并经 `/api/checkins` 原样返回（"凭据只进不出"被破坏）；通道异常穿出时已经拉起的客户端会话没有释放（实测把一个 WorkBuddy 带着调试端口留在了后台）；wbipc 读帧原本用 `read(65536)`，在带缓冲的管道上会等满缓冲区导致调用线程挂死，改成按行读；高 DPI（本机 200%）下 `PostMessage` 的坐标要换算成目标窗口自己的坐标空间，否则会点偏一倍。
- 新增 `tools/verify_channels.py`：在本机用真浏览器 / 真窗口 / 真登录态文件跑四项自检（`cdp` / `gui` / `clients` / `keys`），不启动 AI 客户端、不读它们的内存。

**目标**：让后端具备 HTTP 之外的通道，并能读取 WorkBuddy 的加密登录态。

后端：

- `channels/cdp.py`（新）：纯 Python CDP 客户端（§3.5）。
- `channels/gui.py`（新）：Windows 窗口查找、置前、点击（`ctypes`）；UI Automation 文本定位作为可选依赖。
- `channels/keys.py`（新）：wbipc 代发、Inspect 取密钥、内存扫描三条通道（§3.6）；密钥缓存走 DPAPI。
- `services/host.py`（新）：宿主能力矩阵；`GET /api/capabilities`。
- `BaseAdapter` 增加按通道实现的入口；runner 按"HTTP → CDP → GUI"选择宿主可用的通道。
- 每次通道操作截图留证（`data/screenshots/`，保留 7 天），`detail_json` 记录所用通道。

前端：设置页新增"桌面能力"卡片，显示当前宿主支持哪些通道、各客户端是否检出、WorkBuddy 密钥是否就绪；账号详情显示每次签到用的通道，可查看截图。

**验收**：WorkBuddy 经 CDP 通道完成一次签到并读到连签天数；CodeArts、豆包工作各完成一次；Inspect 通道取出密钥并通过 `keyId` 校验；客户端运行时 wbipc 通道代发一次余额查询成功；窗口最小化时 CDP 通道仍能完成；不支持的能力在 Android 面板上不出现。

工作量：L。

### P8 OpenAI 兼容 API 网关

状态：已完成（2026-12-13），其中 **WorkBuddy 池已用真实账号联调通过**（同日稍后，拿到 P7 的内嵌密钥并导入登录态之后）：
非流式一次（正文 + 思考链 + usage 57/171，credits 0.07）、流式一次（121 帧、以 `data: [DONE]` 收尾，credits 0.12），
**没有触发 11128**——参考实现整理的那套请求头（Origin/Referer、X-No-* 占位、会话三头、CLI 身份头）原样发出就被上游认下。
模型名 `hy4` 可用；`hy4-preview` / `hy4-preview-f` 该账号回 11102（模型不可用，已按模型问题分类，不冷却账号）。
Trae / Qoder / CodeArts 三个池**仍未对真实服务发过请求**。
本机验证到的：转发链路用真 httpx（MockTransport）跑通流式与非流式、429 换号、11128 整池冷却、
空内容按失败、首字后断流下发明确错误事件；CodeArts 的签名与独立手算的期望值逐字节一致；
Qoder 的签名结构（信封键序、RSA 定长 128 字节、MD5 32 位、编码体只用自定义字母表）自洽；
面板「API 网关」页在真浏览器里 16 项冒烟通过（开关保存、Key 生成只显示一次且库里只有哈希、
带 Key 的 `/gateway/v1/models` 正常、错 Key 401、用量表与每日图有数据）。新增测试 66 项
（`tests/test_gateway.py` 44 + `tests/test_gateway_upstreams.py` 22），全量 514 项。

与计划的出入：

- 池的接入顺序与保留阈值按 §3.10 实现；选号策略做了三种（最早过期 / 余额最多 / 轮询），
  参考实现里的加权随机、P2C、公平轮转没做——那三套要按账号×模型的消耗与成功率记账，
  等网关真跑通联调、有消耗数据之后再补更有意义。
- 全部账号都在跑时不直接拒绝：取在途最少的一个降级顶上（参考实现的 busy_fallback），
  避免把"暂时忙"报成"没有可用账号"。
- 错误处置比计划更细：401 除了换号还把账号标成登录失效（与签到链路同一套状态口径，面板与待办能看到）；
  403 / 11140 标记账号受限；429 的 `Retry-After` 钳在 60 秒到 7 天之间；404 与其余 4xx 分别给 60 秒 / 10 分钟冷却；
  5xx 连续三次熔断，30 分钟起翻倍封顶 6 小时；一次成功即清零失败计数与熔断。
- 会话粘连默认 5 分钟（计划值），可配；参考实现默认 30 分钟并按显式 conversation_id 与消息指纹两种键工作，
  本项目只用调用方给的会话标识与首条用户消息哈希。
- Key 前缀用 `aic-gw-`（参考实现是 `ck_`），库里只存 SHA-256 哈希；主 Key 不限账号，子 Key 可设日请求数与账号白名单。
- 网关与面板同端口同地址（`/gateway` 前缀），不额外起监听；监听非环回且没有启用的 Key 时，
  接口会拒绝放行（能力矩阵与管理页都会提示）。
- 选号策略补全（P13，2026-12-17）：在最早过期 / 余额最多 / 轮询之外新增「加权随机（余额 × 成功率）」与「P2C（抽两个比成功率与延迟）」，权重来自 `gateway_usage` 近 7 天画像（`usage.account_quality`，请求数不足 3 次按成功率 1.0 冷启动）；用量统计补 P50 / P95 延迟（总览与按池 / 模型 / 账号 / Key 分组），面板「API 网关」页同步展示。
- 参考实现里的"身份句改写 / 指纹清洗"来躲上游内容审核的做法没有做（§3.4 红线）：
  收到 11128 即停、整池冷却 10 分钟、告警，并把上游原话返回调用方。
- Qoder 池有两处按用法还原的推断（AES 明文的具体形状、RSA 加密的对象是 AES 密钥），
  已在模块注释里标注；CodeArts 的 `max_tokens` 夹取需要模型目录，目录探测没做，未收录的模型不夹。
- 用量记录比计划少两项：没有按模型分位的 P50/P95 延迟，也没有把"换号途中的失败"与"最终失败"分开记账——
  现在每次上游调用各记一条，面板的最近失败列表据此显示。
- 真机联调补出来的三处修正：① 上游用量字段是 `credit`（单数）不是 `credits`，现在两个都读；
  ② 混元系模型会把输出预算全花在 `reasoning_content` 上、正文为空，原本被误判成「200 空内容」失败——
  改为按「是否收到过有效帧」判定，并把思考链贯通三种出口下发（OpenAI 的 `reasoning_content`、
  Anthropic 的 thinking 块、Codex 的 reasoning 摘要）；③ 模型名不被接受（11102 / 4001 / model not registered）
  归为模型问题，既不冷却账号也不换号，冷却它只会让整池空转；④ 余额耗尽冷却到「次日 04:00」
  在凌晨 0–4 点触发时会多算一天（27 小时而不是 3 小时），已改为「下一个 04:00」。


**目标**：把账号池里的额度以 OpenAI / Anthropic / Codex 三种兼容协议暴露给本机其他 AI 工具。

后端：

- `gateway/server.py`（新）：`/gateway/v1/models`、`/gateway/v1/chat/completions`、`/gateway/v1/messages`、`/gateway/v1/responses` 四条路由；SSE 透传，15 秒 keep-alive；三种入口先归一成内部格式再分发。
- `gateway/upstreams/{trae,workbuddy,qoder,codearts}.py`（新）：四个上游适配（§3.10）。
- `gateway/pool.py`（新）：选号策略、并发上限、冷却与熔断、换号次数。
- `gateway/keys.py`（新）：主 Key 与子 Key（日配额、账号白名单）；绑非环回地址时强制启用。
- 新表 `gateway_keys`、`gateway_usage`。
- 与签到共用 `CredentialStore` 与续期判定；网关请求计入账号活跃，不另发保活请求。

前端："API 网关"页：开关、监听地址与端口、Key 管理（生成、禁用、配额、白名单）、各池的选号策略与保留阈值、用量统计（按日 / 池 / 模型 / 账号）、最近请求与错误。

**验收**：用 OpenAI 兼容客户端对四个池各完成一次非流式与流式对话；模拟 429 / 5xx / 401 时按 §3.10 的规则冷却、熔断、换号；首字发出后上游断流时返回明确的截断错误而不是卡住；用量表记下 token 与 credits；未带 Key 访问非环回监听返回 401；收到 `11128` 后 10 分钟内不再向该池发请求，并产生一条告警。

工作量：L。

### P9 登录态切换

**目标**：在 aiControl 面板上把本机的 AI 客户端一键切换到指定账号的登录态，带备份与回滚。

状态：已完成（2026-12-14）。后端 `switcher/` 五个模块（profiles 快照库 / locator 定位配置 /
identity 身份探测 / flow 六步流程 / sync 快照同步与 token 回写）+ 9 份客户端定位配置 +
`account_profiles` 表 + 四个接口；前端「客户端账号」页，安卓宿主隐藏入口。
真机只读验证：本机 WorkBuddy 5.12.3 运行中、登录态是 `$wbEncrypted` 信封，探测仍读出明文
`account.uid`（`2d0e117c-…`，信封只影响 token 不影响 uid）；Trae CN / Trae 国际版 / Qoder
国内与国际 IDE 都检出并给出登录态目录；WorkBuddy 国际版与 CodeBuddy 的 auth 文件路径按参考
实现配置，本机没装未实测。**写路径（建档 / 切换 / 回滚）没有对真实客户端跑过**——会关闭并
重启用户正在用的客户端，只在假客户端目录 + 假钩子上测过六步流程、防误覆盖守卫、回滚链与
快照格式。

范围：Trae、WorkBuddy / CodeBuddy、Qoder、豆包，国内版和国际版一起做（豆包没有国际版）；千问办公视调研结果。Windows 先行。

后端：

- `switcher/profiles.py`（新）：快照库——建档、回写、两代备份、`last`，Fernet 加密。
- `switcher/clients/<客户端>_<版本>.json`（新）：每个"客户端 × 版本"一份定位配置——登录态文件清单、残留文件、当前登录账号的探测方式、切换后的校验方式与超时。
- `switcher/flow.py`（新）：§3.9 的六步流程，进度写入任务日志；关闭客户端前经面板确认。
- `switcher/sync.py`（新）：切换时把最新登录态补进快照；把 aiControl 续期得到的新 token 写回 Trae / Qoder 快照。
- 新表 `account_profiles`（账号 id、客户端、快照位置、设备标识、建档与更新时间）。

前端：

- "客户端账号"页：列出检出的客户端、每个客户端当前登录的账号、已建档的账号卡片；卡片上有「在客户端中切换到这个账号」「更新快照」。
- 建档向导：提示"在客户端登录账号 → 回来点建档"，读出并显示当前登录的账号身份。
- 切换进度（关闭 → 备份 → 还原 → 重启 → 校验）与失败原因；一键回滚到上一个账号。
- 没有客户端的宿主（Android、未装客户端的浏览器模式）不显示这一页。

**验收**：每个客户端至少在国内版上完成一次 A → B → A 的切换，Qoder 国际版另做一次，切换后客户端显示的是目标账号（豆包没有切换后校验，以人工核对为准）；模拟快照损坏时自动回滚到 `last`；客户端运行中发起切换，确认后能正常关闭并重启它；Trae 两个账号的设备号在切换前后各自保持不变；同一账号在客户端登录期间 aiControl 不发起续期；换一台机器导入的快照被拒绝并给出提示。

**与计划的出入**：

- 切换后校验对 Trae 用重读 `storage.json` 的 uid（计划里写的是读 `dynamicConfig.log`）：
  日志格式随版本变，重读登录态更稳；WorkBuddy 用 `account.uid`，`account-snapshot.json`
  的 `primary.uid` 留作后备。
- CodeBuddy 的身份探测按"读不出"处理（登录真源在客户端加密 vscdb 里），切换后以客户端
  界面为准；豆包的 Cookie 解密链路没做，只确认文件和进程，也没有做"先向服务端确认快照
  会话仍有效"这一步。
- 续期归属判定（`sync.renewal_owner`）已提供并按"客户端登录着的账号归客户端续期"实现，
  但签到/续期链路还没接它——现在没有对客户端在登录的账号强制跳过续期，接续期时补。
- 快照加密是整份一个 Fernet 容器（不是逐文件加密），meta 里记机器标识（主机名 + Windows
  用户哈希），换机器/换用户还原时直接拒绝。
- 客户端版本漂移：定位配置里的目录与进程名来自参考实现与本机实测，客户端改版后靠数据目录下的
  `switcher-clients/` 覆盖配置修，不用重新打包。
- 客户端关不掉（礼貌关闭 + 强杀都没退）时流程直接中止，不在运行中的客户端上写登录态文件；
  参考实现会继续跑完，这里收紧为一律中止并提示手动退出。

工作量：L。

### P10 浏览器兜底通道

**目标**：HTTP 走不通的站点，用系统浏览器补上。

状态：已完成（2026-12-14）。`channels/browser.py`（系统 Edge/Chrome，每账号独立 profile、
调试端口、会话复用与空闲自动关闭、页面内 fetch、质询识别与等待上限）；
`adapters/browser.py`（模板驱动的浏览器适配器：登录态在 profile 里，不依赖凭据，判条件与取值路径
与 HTTP 通道完全一致）；generic 模板的 `detect_browser_reason` 识别质询页 / HTML / 会话失效三类
触发条件（`AdapterResult.needs_browser` 标记）；`ChainedAdapter` 收到 needs_browser 后自动切到
浏览器备用通道；`/api/browser/login` 首次登录（开可见窗口 → 每 2 秒探一次登录态 → 成功自动关窗口，
需要人点的验证留在窗口并通知用户）、`/api/browser/close`、`/api/browser/status`；账号详情里
「需要浏览器登录」提示与浏览器登录 / 关闭按钮。
**真机实测**：本机 Edge 上跑通「启动会话 → 页面内 fetch 带 Cookie → 会话复用 → 关闭」四项；
假站点（http.server 模拟只认浏览器会话的接口）验证 Cookie 随页面内请求带出去。
**与计划的出入**：没有做「第二次起 headless 完成」的自动判定——浏览器适配器每次都以 headless
新开一个会话（冷启动 2–5 秒），会话空闲 5 分钟自动关闭，避免留后台进程；首次登录后用户再点
「再次检查」复用窗口。**MiniMax Code / AgentRouter / 豆包工作网页这几个目标平台没有真账号验证。**

后端：

- `channels/browser.py`（新）：启动系统 Edge / Chrome（`--remote-debugging-port` + 每账号独立 `--user-data-dir`），复用 P7 的 CDP 客户端。
- 适配器的 `needs_browser` 判定（§3.7 的三种条件）；runner 收到后给该账号排浏览器通道任务。
- 首次登录流程：弹可见窗口 → 用户登录 → 回读登录态是否有效。
- 质询处理：自动质询设次数与超时上限；需要人点时切回可见窗口并发通知。

前端：账号卡片显示"需要浏览器登录"，一键打开登录窗口。

**验收**：一个只认浏览器会话的 New API 站点完成首次登录和一次自动签到；第二次起 headless 完成；模拟质询页时在上限内等待或通知用户，不无限重试。

**与计划的出入**：

- 登录检测改用「页面内只读探一次接口」而不是「读 Cookie」：Cookie 可能被加密 / 同源校验拦，
  探接口的口径与签到判条件完全一致，结果更可信。
- 质询等待只做到「识别 + 等待上限 + 需要人点时通知用户」，没有自动点击验证控件——人工点，
  与计划里「不引入验证码识别」一致。
- 目标平台里的智谱清言网页（Zaoba 已实装 HTTP 接口，不需要浏览器兜底）、MiniMax Code、
  AgentRouter、豆包工作网页没有真账号验证。

工作量：M。

### P11 多用户与服务端形态

**目标**：面板可以部署在服务器或 NAS 上给多人用，同时本机单用户保持零门槛。

后端：

- `AICTRL_AUTH=single|multi` 开关；`users` / `sessions` / `audit_logs` 三张表；`owner_id` 迁移与回填（§3.8）。
- `services/auth.py`（新）：登录、登出、会话校验、失败限速、密码哈希。
- `web.py` 的 `TokenMiddleware` 扩展为同时接受 `X-AIC-Token` 与 `Bearer` 会话令牌。
- 各 service 的查询按 `owner_id` 过滤；管理员接口：用户管理、审计日志、全局设置。
- 通知渠道设置按用户隔离；网关 Key 与用量按 `owner_id` 归属。
- `Dockerfile`、`docker-compose.yml`；CI 增加镜像构建。

前端：登录页；管理员页（用户、审计日志、注册开关）；设置页按角色显示。

**验收**：`single` 模式下现有全部测试不变；`multi` 模式下用户 A 看不到用户 B 的账号与流水；会话过期后跳登录页；连续登录失败触发锁定；`docker compose up` 后可在浏览器完成初始化管理员并签到。

工作量：L。

**状态：已完成（2026-12-14）**。与计划的出入：

- 会话令牌只存 SHA-256 哈希（明文只在登录时返回一次）；密码哈希用 `hashlib.scrypt`，不支持的平台回退 pbkdf2，未引入 bcrypt。会话有效期默认 7 天，管理员可调；登录失败按「用户名 + IP」限速，默认 5 次失败锁定 5 分钟。
- owner 隔离不是在 60+ 个 service 里逐个加 `WHERE owner_id`，而是在 `db.py` 的数据访问层做透明 SQL 重写（`db_scope.py`）：multi 模式由请求上下文注入当前 owner，`db.all/one/scalar/insert/update/tx()` 自动给业务表加 `owner_id` 条件、给 INSERT 补 `owner_id`。识别不了的语句 fail-closed（抛错而不是放行）；owner 参数按 SQL 实际占位符位置插入，UPDATE 的 SET、JOIN 的 ON 里先出现 `?` 也不会错位；外连接用 `owner_id = ? OR owner_id IS NULL` 保持左连接语义。single 模式不进入作用域，SQL 原样执行，行为与 P10 一致。
- 后台任务不再绕过隔离：`run_task` 按任务自己的 `owner_id` 进入作用域（调度线程、手动运行都一样），`scheduler.reload` 显式切回全局读取，日报按 owner 逐个检查，网关 Key 按 owner 选号、用量按 owner 记录；管理员 `owner=None` 只影响读取，新建账号/任务仍归属管理员自己。宿主级接口（客户端账号、本机导入、浏览器登录、截图/界面点击）在 multi 模式下加了管理员保护，普通用户不会读到宿主机上的客户端文件。删除用户支持 keep / transfer / purge：保留业务数据、整体转给另一个用户（settings / custom_platforms 冲突时目标优先），或在同一事务里按外键顺序清空。保留数据会形成孤儿 owner；管理页新增孤儿数据列表，可再转给现有用户或清空。
- 管理员角色用 `owner=None`（不过滤）看全部数据；普通用户只看自己的。`settings` 表主键从 `key` 改为复合主键 `(owner_id, key)`，老库启动时自动重建迁移，通知 / 网关 / 成长中心等设置按用户隔离；`session_days` / `registration_enabled` 两项全局设置固定 `owner_id=0`。
- 开放注册默认关闭，管理员可在「用户与审计」页开启或手动建用户；开启后登录页出现注册入口，注册成功自动登录；用户可在顶栏自助修改密码（校验当前密码、至少 8 位、旧会话全部失效），忘记密码仍由管理员重置；审计日志支持按用户/动作筛选和分页。删除用户保留其业务数据（避免误删丢数据），只删会话。
- 前端零构建：`auth.js` 登录 / 初始化管理员页、`admin.js` 用户与审计页，`app.js` 启动时用 `/api/auth/config` 决定 single / multi 路径，401 清会话跳登录；single 模式下新增元素全部隐藏，行为不变。
- 部署：`Dockerfile` + `docker-compose.yml`（数据卷挂 `data/`，默认 single，`AICTRL_AUTH=multi` 开多用户）；CI 加独立 `docker` job 构建校验，不加入 release 依赖以免挡住发版；桌面 / APK 版本号升到 2.0.0（versionCode 20）。
- 验收：`tests/test_multiuser.py` 7 项覆盖初始化 / 登录登出 / owner 隔离（账号、通知设置、网关 Key）/ 会话过期 / 登录锁定 / 管理员接口 / 开放注册；`tests/test_db_scope.py` 9 项测 SQL 重写器。single 模式全量测试保持通过。**未验证**：本机没有 Docker，`docker build` / `docker compose up` 未在实机跑过，交由 CI 校验；多用户面板在真浏览器里的完整点流没有冒烟（页面逻辑用 DOM stub 测过）。

### P12 稳定性收尾（v2.1.0）

状态：进行中（2026-12-16）。不做新平台，把"未验证"逐条变成真实结果。

- 续期归属接线：`switcher.sync.account_is_client_managed()` + `HttpAdapter.allow_refresh`，客户端正在登录的账号不再被 aiControl 续期；续期后的新 token 回写 Trae / Qoder 快照；网关 401 续期同样受此约束。测试见 `tests/test_switcher.py`。
- `doctor` 自检：`app/services/doctor.py`、`GET /api/doctor`、`python -m app.cli doctor`，检查数据目录 / 密钥 / 数据库 / 凭据 / 宿主 / 通知 / 任务 / 网关 / 截图 / 时区；`probe --all` 支持批量只读探测。
- 真实环境：旧演示账号按凭据形状补 `mock` 标记，修复改名后被真实适配器误判；WorkBuddy 真实账号只读探测通过，另一个已过期账号标记 `no_session`；Docker 多用户 API + 面板冒烟通过；APK 2.1.0 构建与内容校验通过。
- 待办：WorkBuddy 真实签到写路径、其余 6 个适配器真实账号、Android 真机、网关 Trae / Qoder / CodeArts 真实对话。记录见 `docs/REAL-WORLD-VERIFICATION.md`、`docs/DOCKER-VERIFICATION.md`、`docs/ANDROID-VERIFICATION.md`。

### P13 功能补齐（2026-12-17，进行中）

已落地并提交：
- 网关选号策略补全（加权随机 / P2C）与 P50 / P95 延迟统计（`8b53cfd`）。
- WorkBuddy 成长中心剩余四项（小程序任务 / 活动任务 / 礼包补偿 / Buddy 盲盒，`2bb7502`）。
- WorkBuddy 国际版接入每日签到与成长中心（`dffcb24`，真实账号实测签到 +75）。
- MiniMax Code 接入签名 HTTP 适配器 + 本机 MiniMax Code 登录态导入（`42461d8` / `97e5f76`，真实探测 / 续期 / 幂等通过）。

### P14 产品化与运维（2026-12-17，首批）

- **流水 / 签到 CSV 导出**：`services/export_service.py`（UTF-8 BOM、RFC 4180 转义、可按账号与最近 N 天筛选，不含凭据）；`GET /api/credits/ledger.csv`、`GET /api/checkins.csv`；面板积分中心页两个导出按钮。
- **定时自动备份**：`backup_service` 新增 `auto_backup()`（本机 Fernet 密钥加密，落 `data/backups/auto-YYYYMMDD-HHMMSS.json`，按 `auto_backup_keep` 清理旧份）、`list_backups()` / `restore_auto()`；设置项 `auto_backup_time`（HH:MM，空=关闭）与 `auto_backup_keep`（1–60）；调度器每日作业 `auto_backup`；`GET/POST /api/backup/auto`、`POST /api/backup/auto/restore`；设置页「定时自动备份」区块；`doctor` 新增 `backup` 检查。
- **账号列表搜索与状态筛选**：账号详情页搜索框 + 状态 chip（今日未签到 / 有失败 / 登录失效 / 受限 / 已停用），纯前端过滤。
- 测试：`tests/test_p14.py` 11 项；全量 686 项通过。
- 未做：账号分组 / 批量操作、日志与指标页、Tauri 自动更新、Android 应用内更新、macOS 公证、多端同步。

### P15 运维安全与子 Key 增强（2026-12-17，P1 首批）

对应 `docs/FEATURE-BACKLOG.md` 的 P1 条目（F17 / F41 / F62 / F82 / F85 / F92 / F93）：

- **安全响应头（F93）**：`web.SecurityHeadersMiddleware` 给所有 HTTP 响应（面板静态页、API、网关、错误响应）加 `Content-Security-Policy`（`default-src 'self'`、`frame-ancestors 'none'`、`object-src 'none'`，内联主题脚本与 style 属性需保留 `'unsafe-inline'`）、`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: same-origin`、`Permissions-Policy`。
- **Host / Origin 校验与网关 IP 白名单（F92）**：`AICTRL_ALLOWED_HOSTS`（逗号分隔 host 或 host:port）限制 Host 头，环回地址与 `/healthz`、`/api/health` 始终放行；写请求（POST / PUT / DELETE / PATCH）带 `Origin` 时校验与 Host 同源，跨站返回 403；网关设置新增 `gateway_ip_allowlist`（IP 或 CIDR，空表示不限），`gateway.server.authorize` 先校验来源 IP 再验 Key（403 `ip_not_allowed`）。
- **`/healthz` 聚合健康快照（F85）**：无需登录，返回账号状态计数、网关各池可用 / 总数 / 冷却倒计时 / 待恢复原因 / 最近失败的错误码与时间、正在冷却账号数、在途请求数、调度器状态与下次运行时间；不包含别名、凭据、Key 或错误详情。
- **子 Key 增强（F41）**：`gateway_keys` 新增 `models`、`pool_scope`、`expires_at`、`total_limit` 列（老库自动补列）；校验时求交——日配额、总上限、到期时间、模型白名单（裸名或 `池/模型`，支持 `*` 通配）、池范围、账号白名单，任一为空表示该项不限；`/v1/models` 也按 Key 的池范围与模型白名单过滤，并列出 Key 显式配置的模型名；面板生成 Key 时可填总上限、到期时间、模型与池范围。
- **账号导出与任务日志导出（F82）**：`GET /api/accounts.csv`（状态 / 分组 / 标签 / 通道 / 今日结果，不含凭据）；`GET /api/tasks/runs.csv?task_id=&days=`（结果数 / 未完成数 / 积分合计与日志，可按任务与最近 N 天筛选）；账号页与任务页各加导出按钮。
- **一键发现本机账号（F62）**：`local.scan_all()` 扫描全部 `local.PLATFORMS`，`GET /api/import/scan-all` 汇总各平台可导入项；`POST /api/accounts/import-batch` 批量导入并按凭据内容自动跳过重复项；账号页「发现本机账号」弹窗勾选后一次导入。
- **多账号签到错峰（F17）**：设置项 `checkin_jitter_seconds`（0–60，0 默认关闭）；批量签到（`/api/accounts/batch`、`/api/checkins/run`）与任务调度执行签到 / 巡检补签时，相邻账号之间随机等 1–N 秒，最后一个账号之后不等。
- **测试与文档**：`tests/test_p1.py` 16 项；`tools/verify_p1.py` 用临时数据目录 + headless Edge/Chrome 实跑面板 19 项全过（安全响应头与 CSP 下首屏主题脚本、账号导出与发现本机账号弹窗、任务日志导出、网关 IP 白名单保存、子 Key 新字段落库、签到错峰设置保存）；`docs/FEATURE-BACKLOG.md` 同步状态。未验证：CSP 对 Tauri / Android WebView 的真机渲染（本机无真机，桌面端加载同源 `http://127.0.0.1`，实测浏览器无影响）。

### P16 百度搭子接入 API 网关（2026-12-17）

百度搭子此前只有签到 / 本机导入 / 浏览器登录适配器，网关的池列表里没有它（F107）。

- 新增 `gateway/upstreams/badazi.py`：复用 badazi 账号凭据（`local` Cookie 罐 / 手填或浏览器登录 Cookie / Electron cookies 数组）→ 用 Cookie 调 `console.bce.baidu.com/api/dumate/app/token/get`（容灾 `www.dumate.cn`）换 app token（进程内缓存 1 小时、提前 5 分钟刷新）→ `POST dumate-svc.baidu.com/gateway/apis/v1/chat/completions`，带 `X-Dumate-Client-Type: web` 与 `X-Dumate-Account-Id: global`；出站恒 `stream:true` + `stream_options.include_usage:true`，标准 OpenAI SSE 解析（reasoning_content / tool_calls / usage）。
- 网关接入：`KNOWN_POOLS` / `DEFAULT_POOL_ORDER` 加入 `badazi`（老库保存的池顺序自动追加新池到末尾）；`upstreams/__init__.py` 注册；`pool._has_token` 支持上游自定义 `has_credentials`（Cookie 类凭据不再被当成"没有 token"过滤掉）；`server._attempt` 支持上游 `prepare_async`（异步换票）与 `invalidate_token`（chat 401 时作废缓存并对同账号重试一次，不误标登录失效）；`/v1/models` 列出上游声明 `MODELS`（`badazi/model-text`、`badazi/glm-53`、`badazi/deepseek-v4-pro`、`badazi/kimi-k31` 等 7 个云端实测路由名）。
- 约束与错误映射：模型名不对（404 / model not found）按 `model_unregistered` 处理不冷却账号；401 标登录失效并换号；429 按 `Retry-After`；402 / 积分不足按余额耗尽冷却到次日 04:00；5xx 熔断。
- 真实联调：账号 #11 本机 Cookie 换 token 成功，云端 `/models` 200（47 个模型）；在真实库的临时副本上经网关完成非流式与流式各一次，`pool=badazi`、usage 落库、账号保持 `active`（详 `docs/REAL-WORLD-VERIFICATION.md` 第 15 条）。
- 测试：`tests/test_gateway_upstreams.py` 新增 8 项与五池注册断言；面板 `POOL_LABEL` 加「百度搭子」。
- 未验证：令牌被服务端提前作废时的真实 401 刷新（本地回放覆盖）；`/v1/models` 的 47 个云端模型里 `dm-auto-model/*` 自动档与视觉模型未逐个试调。

### P17 百度搭子客户端账号切换（2026-12-17）

- 客户端定位配置 `app/switcher/clients/badazi_cn.json`：`%APPDATA%\qianfan-desktop-app`、`%LOCALAPPDATA%\Programs\DuMate\DuMate.exe`、进程 `DuMate.exe` / `dumate-main-server.exe`；探测与校验都是 `dumate_auth`。
- 身份探测 `local.read_dumate_auth`：解密 `auth.json`（顶层 `cookies` 为当前账号，密钥 `.cookie-key`），从 `activeProfileId` 对应的 `accountProfiles` 档案取 `bceAccountId` 作 uid 与 `displayName` 昵称；`local.read_dumate_profiles` 列出客户端内所有档案（只读元数据）；`local.activate_dumate_profile` 在客户端关闭后只改 `activeProfileId` + 顶层 `cookies`（取目标档案自己的 `encryptedCookies`，原子替换），不合成凭据。
- 快照只收登录态文件：`profiles.save` / `backup_last` 支持 `snapshot_files` 白名单，百度搭子只快照 `auth.json` 与 `.cookie-key`（目录里还有约 2.3 GB 缓存与按账号分开的 `qianfan_desk_xdg` 数据，不进加密容器）。
- 切换流程：`flow.switch` 目标在客户端已保存档案里时直接切档案（`restore` 步骤），否则按原逻辑还原快照；回滚仍用 `last` 快照；`/api/switcher/clients` 返回 `profiles` 列表，面板「客户端账号」页新增「客户端已保存的账号档案」区块，一键切换。
- 只读实测：本机 DuMate 1.0.101 检出 2 个档案（我谁敌 / usecanwe777），当前 `usecanwe777`；**没有在真实客户端上执行切换**（会改变用户当前登录账号），切换 / 回滚流程用同样格式的假 `auth.json` 跑通。
- 测试：`tests/test_switcher.py` 新增 7 项；全量 750 项通过；`tools/verify_p1.py` 浏览器冒烟 19 项通过（含客户端账号页显示百度搭子与已保存账号档案）。

### P18 百度搭子真实积分（2026-12-17）

- `DumateAdapter._balance` 读 `quota_overview`：可用积分 = `totalPoints - usedPoints`；`incremental` / `subscription` 里 remaining > 0 的积分包进 detail（total / used / left / expire_at / package_type / product / status），最多 20 条 + 总数。
- 签到成功 / 今日已签返回前自动 `_with_balance` 回读一次，`points_after` 与 detail 的 `points_exact` / `packages` 一起带回；`balance_sync` 动作、测试连接也会走这条真实余额。
- 真实账号 #11：total 15690 / used 11160.63 → 4529 积分（精确 4529.37，14 个未用完包）；已在真实数据上执行一次 `balance_sync` 回填，账号详情显示 4529、`balance_source=snapshot`，并产生 `adjust` 校准流水（本地 500 → 平台 4529）。
- 测试：`tests/test_adapters.py` 新增 5 项；Qoder 国际版用例改为固定上午时间（原来在 23 点后会因当天活动收尾从 cooldown 变 inactive）。面板暂未单独渲染逐包明细（F31 仍是 🟡）。

### P19 真实积分详情页（2026-12-18）

- 后端：`DumateAdapter.points_detail(days, limit)` + `GET /api/accounts/{id}/points`；`quota_overview` 全量积分包、`records/usage`（消耗，含窗口总笔数与总消耗）、`records/charge`（发放）；`_quota()` 统一余额解析，`_balance` 的 detail 增 `expiries`（未用完包按到期日合并）。
- 过期清单：`register_expiry` 支持 `expiries` 列表，按 `ref_id=pkg:<日期>` 原地同步（保留 notified_flags，移除失效日期），积分中心过期卡片与通知开始使用百度搭子真实包到期日。
- 前端：积分中心新增「平台真实积分」卡（切换 7/30/90 天、刷新；可用/总额/已用/未用完包/近 N 天消耗与发放 KPI；积分包、消耗记录、发放记录三张表），本地流水改名「本地记账流水」并注明来源；账号「签到明细」弹窗增加同样的真实积分区块并优先显示平台实时余额；不支持真实明细的平台保持本地数据并明确说明。
- 真实数据（账号 #11，2026-12-18）：余额 5029.37（total 16090 / used 11060.63，15 个未用完包），8 个过期日共 5029 分；近 7 天 892 笔消耗 5499.06 分、19 笔发放；已重新 `balance_sync` 回填（adjust +500，过期清单写入 8 条真实包）。
- 测试：`test_adapters.py` +3、`test_p1.py` +2；`verify_p1.py` 20 项通过（真实积分区块）。

### P20 积分中心多账号重构与全平台统一入口（2026-12-18）

- `BaseAdapter.points_detail` 默认实现：调用 `balance()` 产出统一结构（余额 / 可选积分包 / 可选流水 / fetched_at）；无 `balance` 能力或余额失败时返回 `supported=true, ok=false` 与原因；MockAdapter 在接口层标为演示账号。
- `channel_service.http_adapter`：忽略账号的签到通道设置（rpc/cdp/gui/browser）直接用 HTTP 读平台积分，仍有客户端续期归属保护。
- Trae 余额详情补 total/used；Qoder / MiniMax / 有道 / WorkBuddy 等平台在各自能力范围内返回真实余额或明确说明无接口。
- 积分中心重设计：账号选择卡片网格（别名 + 平台 + #ID + 通道 + 来源 + 今日状态）→ 选中账号积分详情卡（身份横幅、7/30/90 天、刷新、平台真实积分、本地记录概览）；本地流水带账号列并支持仅当前 / 全部账号；15 秒详情缓存（刷新按钮清空）。
- 真实数据只读检查覆盖 14 个真实账号（见 REAL-WORLD-VERIFICATION 第 19 条）；浏览器冒烟 22 项通过。

### P21 积分中心多账号工作台重设计 + 清理演示数据（2026-12-18）

- 演示数据：`account_overview.demo`（mock 凭据判定）；`services/maintenance.purge_demo_accounts()` 删除演示账号及关联签到 / 流水 / 过期 / 快照 / 通知；真实库已备份后清理 4 个旧演示账号（剩 10 个真实账号），积分中心过滤演示账号与其记录。
- 页面按「平台通道标签 → 左侧账号列表（含搜索、账号名称、平台/#ID/通道/今日状态/积分来源）→ 右侧账号详情」重设计，参考 TraeWorkAssistant / CreditDaddy / NextAgentX 的多账号工作台。
- 详情内支持改账号名称与切换签到通道（调用现有账号更新接口），账号详情仍可打开「签到明细」。
- 浏览器冒烟 24 项通过。

### P22 平台用户名提取与展示（2026-12-18）

- `services/account_identity.username_of(platform, credential_text)`：WorkBuddy JWT preferred_username、Trae/Qoder 本机登录信息（新导入写进凭据）、百度搭子当前档案 displayName、豆包工作 Preferences username（按 uid_tt 匹配）、MiniMax agent config sharedUser.userName；`account_overview.username` 输出。
- 前端积分中心账号列表 / 详情、账号详情表格与签到明细弹窗显示 `@用户名`；搜索支持用户名。
- 真实库 10 个账号全部提取到用户名；全量 767 项测试、浏览器冒烟 25 项通过。

### P23 百度搭子积分抽奖接入（2026-12-18）

- `DumateAdapter.lottery_status()` / `lottery()`：draw/status 读取剩余次数、奖品池、中奖记录；draw 带 uuid `request_id` 幂等键，积分奖品回读真实余额；结果按 ok/already/cooldown/no_session/failed 处理。
- `seed.ensure_platform_lotteries()`：有百度搭子账号时自动补「百度搭子积分抽奖」配置（`real=true`，`cost_points=0`）；`GET /api/lottery/{id}/status?account_id=`；`run_lottery` 平台 managed 抽奖不扣本地积分；任务 lottery 动作映射 already/inactive 等结果。
- 抽奖面板重做：平台真实抽奖区（账号选择含 @用户名、剩余次数、奖品池、我的中奖记录、立即抽奖二次确认）；本地奖池活动保留在下方。
- 真实账号 #11 只读：剩余 1 次、8 个奖品、100 条中奖记录；真实抽奖未点击（保留机会）；全量 772 项测试、浏览器冒烟 27 项通过。

---

## 5. 横切事项

| 事项 | 做法 |
|---|---|
| 测试 | `backend/tests/fake_platform.py` 用 `httpx.MockTransport` 模拟各平台的状态码与响应体；适配器单测不打真实接口 |
| CI | 新增 `test` job；发版前必须绿 |
| 打包 | 新增模块同步登记 `aicontrol-backend.spec`；APK 由 `build_apk.py` 自动同步 |
| 版本号 | `desktop-tauri/src-tauri/tauri.conf.json` 与 `android/app/build.gradle` 两处同步；README 里的 APK 文件名跟着改 |
| 文档 | 新增 `THIRD-PARTY-NOTICES.md`；README 的"平台适配器"一节改为四级表；补一段"自动签到属于平台条款灰色地带，账号风险自负" |
| 隐私 | 日志、面板、通知只输出结论字段；凭据只在 `CredentialStore` 内流转 |
| 可选依赖 | 桌面端的无障碍树文本定位（`uiautomation`）是可选依赖，缺省时退回固定坐标；其余扩展能力只用标准库 |
| 体积 | 不引入 Playwright 和浏览器内核，桌面包体积基本不变 |
| 杀软与 SmartScreen | 读其他进程内存、模拟输入、带调试端口拉起客户端都可能触发启发式告警；相关能力默认关闭，文档给出加白名单指引 |
| 服务端形态 | P11 增加 Dockerfile 与镜像构建；镜像默认单用户，设 `AICTRL_AUTH=multi` 后启用登录 |
| 网关监听 | 默认与面板同端口、同监听地址（`127.0.0.1`），路径前缀 `/gateway/`；改绑非环回地址后必须启用网关 Key |

---

## 6. 风险

| 风险 | 说明 | 对策 |
|---|---|---|
| 接口随时变 | 全部是非公开接口，`88lin` 自己也写"腾讯改一版它就可能失效" | 接口常量集中；适配器标注核验日期与参考仓库；错误码原样透出到面板，方便定位 |
| 平台风控 | 多账号、高频、伪造设备号都会触发 | 默认低频；一设备一账号如实提示；账号间加随机间隔；不做设备号伪造 |
| 轮换链冲突 | 同一账号被多个工具同时续期会互相作废 | 文档提示；面板显示"最近续期时间"便于发现异常 |
| 许可证 | 非商业许可与无许可证仓库不能进 MIT 项目 | 按 §2.4 分四类处理 |
| Android 限制 | 没有桌面客户端，DPAPI 不可用 | Android 只走手填 / OAuth；本机导入标为桌面专属 |
| 真机未验证 | APK 目前就没有真机运行记录 | 新功能在 Android 上的验收单列为未验证项，不写成已通过 |
| 现有缺陷外溢 | §1.2 第 2 条不修，P1 的所有验收都会失真 | P0 强制先行 |
| 客户端版本漂移 | CDP 通道依赖页面内函数名、选择器与登录态文件格式，客户端升级后可能失效 | 每个客户端的定位配置外置为 JSON；操作失败时截图留证；`keyId` 不一致时提示重新取密钥 |
| 写坏客户端登录态 | 登录态切换要写客户端的认证文件 | 写前备份、临时文件加原子替换、切换后校验身份、失败自动回滚；客户端在运行时拒绝切换 |
| 桌面自动化被拦截 | 杀软对读进程内存、模拟输入、调试端口有启发式规则 | 相关能力默认关闭并逐次确认；文档说明 |
| 快照与账号库的 token 不一致 | 客户端登录着某个账号时 aiControl 也去续期，会互相作废轮换令牌 | §3.9 的"续期只能有一方"；切换时先把最新登录态补进快照 |
| 重启客户端丢失未保存内容 | 切换登录态必须关闭并重启客户端 | 关闭前经面板确认；先正常关闭并等待，仍不退才结束进程 |
| 网关流量触发风控 | 上游按请求指纹拦截非官方客户端（`11128`，换号换模型无效）；账号级限制（`11140`）；还有 HTTP 200 但零内容的情况 | `11128` 停止并冷却该池 10 分钟、告警；`11140` 禁用账号；零内容按失败处理并告警；用户文档说明反复触发可能导致封号 |
| 两个版本规则不同 | 同一客户端的国内版和国际版在活动、令牌、登录态位置上都不一样；Qoder 国际版每台设备每日只能领一个账号 | 账号按"客户端 × 版本"建模；没有活动的版本返回 `inactive`；Qoder 国际版命中限制时如实提示 |
| 限时活动结束 | 千问办公国际版的每日登录奖励标注为限时；千问办公国内版的每日登录积分已经结束 | 适配器把"没有活动"当作正常状态并在面板提示，不因活动结束报失败 |

---

## 7. 需要你拍板

1. **首批平台**：是否按 A 级三家（Trae CN / WorkBuddy 国内版 / Qoder CN）先行、B 级放 P6？如果想把某个 B 级平台提前，告诉我哪个。
2. **成长中心**：是否纳入 P2？默认开关按"旅行、任务领奖开；盲盒、连登兑换、补登卡只查不做"是否合适？
3. **本机导入**：P5 的"读取本机客户端登录态"（只读用户自己机器上的客户端凭据文件，用于免手填）是否纳入？
4. **通知渠道**：首期建议做 企业微信群机器人 + PushPlus + Bark + 自定义 Webhook 四个，Telegram / 钉钉 / Server酱放后面，是否同意？
5. **登录态切换的范围**：建议 Trae、WorkBuddy / CodeBuddy、Qoder、豆包都做，国内版和国际版一起（豆包没有国际版），Windows 先行。是否同意，或要先砍掉哪个？
6. **网关的协议范围**：OpenAI Chat Completions、Anthropic Messages、Codex Responses 三种都做，还是先只做 OpenAI 兼容一种？
7. **多用户的开启方式**：默认单用户，用环境变量开启多用户，随 P11 提供 Docker 镜像，是否同意？
8. **三项仍不纳入**（§3.4：生成或重置全新设备标识；人机验证自动破解与隐身浏览器内核；改写请求以绕过上游的客户端指纹判定）是否确认？
9. **千问办公的接入方式**：国内版没有每日登录积分，只做余额监控；国际版有每日登录 200 积分，但没有任何公开实现，先做一轮可行性调研再决定是否实装。是否同意？
10. **没有签到活动的版本**：Trae 国际版、WorkBuddy 国际版只做登录、余额监控、登录态切换和网关，不做签到。是否同意？

---

## 附：复现与验证 §1.2 第 2 条

在 `backend/` 目录下执行（数据写到系统临时目录，不碰仓库数据）。凭据里要带 `"mock": true`：`trae` 现在有真实适配器，演示数据必须显式声明才走 Mock。

- P0 修复前的输出：`failed → already → already`（失败被当成"今日已签到"）。
- P0 修复后（2026-12-13 实跑）：`failed → failed → failed`，三次是同一条记录，`attempts` 依次为 1、2、3。

```bash
TMPD="$(mktemp -d)" AICTRL_DATA_DIR="$(cygpath -w "$TMPD")" AICTRL_SEED=0 \
.venv/Scripts/python.exe - <<'EOF'
import json
from app import db, security
from app.services import checkin_service as cs
db.init_db()
acct = db.insert("accounts", {"platform": "trae", "alias": "repro", "status": "active",
                              "credential_ref": security.encrypt(json.dumps({"mock": True, "fail": True})), "created_at": db.now()})
for i in range(3):
    r = cs.run_checkin(acct)
    print(f"run #{i+1}: result={r['result']!r} message={r['message']!r} attempts={r['attempts']}")
EOF
rm -rf "$TMPD"
```
