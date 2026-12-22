# 第三方声明 / Third-Party Notices

aiControl 的平台适配器是照着下面这些开源项目**独立实现**的（Python），没有复制它们的源码文件；
接口路径、请求格式、状态判定这些事实来自对它们源码的阅读。各项目的著作权归原作者所有，
按原许可证（多为 MIT）的要求，在这里保留版权声明与许可说明。

本文件分三类，区别在于我们实际用了什么：

1. **移植了逻辑**：接口链路、请求格式、结果判定按该项目实现，对应代码见表一。
2. **只核对了请求格式 / 只提炼设计**：读了源码或文档，只采用事实与设计思路，对应代码见表二。
3. **调研时阅读、没有采用**：见表三。

---

## 表一：移植了逻辑的项目

| 本仓库代码 | 参考项目 | 许可证 | 用到的内容 |
|---|---|---|---|
| `backend/app/adapters/doubao.py`、`backend/app/services/login_service.py`（豆包登录） | [best2207/doubao-checkin](https://github.com/best2207/doubao-checkin)（`eb43215`） | MIT | 活动接口的客户端信封参数、额度流水 → 上报点击 → 签到 → 复核的链路、`710010702` 的处理、任务奖励的领取条件、会话类 Cookie 清单 |
| `backend/app/adapters/doubao_browser.py`（豆包浏览器点击通道） | [shuanglongdujian/dsh-doubao-signin](https://github.com/shuanglongdujian/dsh-doubao-signin)、[tututashu/doubao-auto-checkin](https://github.com/tututashu/doubao-auto-checkin)、[hiclaw168-163/auto-signin-kit](https://github.com/hiclaw168-163/auto-signin-kit)、[llm011/buddy-proxy](https://github.com/llm011/buddy-proxy) 的调研记录 | MIT（四个仓库） | 活动页 `pc/agent-explore` 的签到卡片 `[data-reward-code="daily_signin"]` 与原生「立即签到」按钮、`SamanthaDoubao/<版本>` UA 与 Client Hints 对齐、注入会话 Cookie 后用真实鼠标轨迹与 CDP 事件点击、`710010702` 的成因判断（裸接口缺签名 / 会话被风控）与"每日不反复重试"的原则；代码为独立实现，未复制源码 |
| `backend/app/adapters/lobsterai.py`、`backend/app/adapters/local.py`（有道 LobsterAI 部分） | [L0NE-6/LobsterAI-AutoCheckin](https://github.com/L0NE-6/LobsterAI-AutoCheckin)（`2a39d3a`） | MIT，另有 `NOTICE.md` | 投放位 → 活动上下文 → `check_in` → 回读确认的链路、客户端版本号的取法、refreshToken 续期请求、桌面端登录态库的位置与表结构 |
| `backend/app/adapters/zhipu.py` | [BorisSun0424-boop/zaoba](https://github.com/BorisSun0424-boop/zaoba)（`307517b`）的 `src/adapters/zhipu.js` | MIT | `daily_login_score` / `member_info` 两个接口、`X-Sign` 的本地签名算法（含时间戳校验位）、业务码含义、积分的 1/100 精度 |
| `backend/app/adapters/trae.py` | [L0NE-6/Trae-AutoCheckin](https://github.com/L0NE-6/Trae-AutoCheckin)、[ChenLun-dev/Trae-Checkin](https://github.com/ChenLun-dev/Trae-Checkin) | MIT（按各仓库声明） | 签到链路与结果码；第五十七轮补：4014 未认证判定、鉴权失败先同步本机客户端同账号（JWT data.id 一致）令牌的做法（只读 storage.json） |
| `backend/app/logins/trae.py` | ChenLun-dev/Trae-Checkin | MIT（按仓库声明） | 浏览器登录的授权页与本机回调流程 |
| `backend/app/adapters/workbuddy.py` | [Maquer/workbuddy-checkin](https://github.com/Maquer/workbuddy-checkin)、[88lin/workbuddy-auto-signin](https://github.com/88lin/workbuddy-auto-signin) | MIT（按各仓库声明） | 签到链路、成长中心各项的接口与"先查再做"的判定 |
| `backend/app/adapters/qoder.py` | 88lin/workbuddy-auto-signin（`qoder_signin.py`）、[wallechfox/qoder-checkin](https://github.com/wallechfox/qoder-checkin) | MIT（按各仓库声明） | 活动列表 → 逐个领取的链路、活动窗口与结果码 |
| `backend/app/channels/keys.py`（WorkBuddy 信封与 wbipc） | [gaoren7716-lab/gaoren-workbuddy-checkin](https://github.com/gaoren7716-lab/gaoren-workbuddy-checkin)（`main`，2026-10-07） | MIT | AtRestEncryption 信封的字段布局、密钥派生（SHA-256 取前 32 字节）与 keyId 算法、field 框架的 AAD 构造（54 字节）、GCM 计数器起点、wbipc 的帧格式与四步握手、证明值的 HMAC 构造、`broker/GetPipe` 与 `http.fetch` 的参数约束、进程内存扫描的读取顺序与用 keyId 校验候选密钥的思路 |
| `backend/app/channels/keys.py`（`--inspect` 取密钥） | [LiSeafood/AiCheckin](https://github.com/LiSeafood/AiCheckin)（`main`，2026-10-11）的 `extract_wbkey.mjs` | MIT | 用 `--inspect` 让客户端自己交出密钥的做法、`loggerGet()` 的绑定名与 `atRestSecretKey` 字段、"客户端已在运行时 --inspect 不生效"这条约束、DPAPI 被拦时改走 PowerShell `ProtectedData` 的退路 |
| `backend/app/channels/cdp.py`、`backend/app/channels/takeover.py`、`backend/app/channels/specs/*.json` | [l-da-da/credit-board](https://github.com/l-da-da/credit-board)（`main`，2026-11-15）的 `auto-checkin/cdp.mjs`、`checkin.mjs`；[BorisSun0424-boop/zaoba](https://github.com/BorisSun0424-boop/zaoba)（`307517b`）的 `src/adapters/clientApp.js` | MIT | CDP 的 target 选择、`Runtime.evaluate` 参数、按元素中心发 `Input.dispatchMouseEvent`、用 `Emulation.setDeviceMetricsOverride` 固定视口、`window.wb.account.checkinStatus()` / `checkin()` 的接口名与返回字段、接管客户端的完整流程（端口已开就接管、单实例锁的重试、等页面与等就绪、用完按配置退出）、CodeArts 的界面阶梯与选择器 |
| `backend/app/gateway/`（四个上游、选号与冷却、Key 与用量） | [smart-open/TraeWorkAssistant](https://github.com/smart-open/TraeWorkAssistant)（`main`，2026-12-13）的 `src-tauri/src/api_server/`、`src-tauri/src/tasks/` | MIT | 四个上游的端点与请求头集合、WorkBuddy 的请求体改写规则（流式强制、role 归一、同角色合并、tool_choice 归一、会话三头缺一即 11128）、Trae 的 `llm_utils_chat` 字段与 `event:output/token_usage/done/error` 事件、Qoder 的编码-签名流程（三段轮转 + 自定义字母表 + AES/RSA/MD5 + `Bearer COSY.<payload>.<sig>`）、CodeArts 的 `SDK-HMAC-SHA256` 正则请求构造、错误分类与冷却/熔断口径 |
| `backend/app/switcher/`（快照库、六步流程、定位配置） | [smart-open/TraeWorkAssistant](https://github.com/smart-open/TraeWorkAssistant)（`main`，2026-12-13）的 `src-tauri/src/switcher/`（mod / icube / authfile / chromium / electron_root / locate）与 [LiSeafood/AiCheckin](https://github.com/LiSeafood/AiCheckin)（`main`，2026-10-11）的 `checkin.py` | MIT | 六步切换流程（关闭→备份→清残留→还原→重启→校验→回滚）、防误覆盖守卫与"当前登录标记"、两代快照轮转与 last、各客户端登录态位置与残留文件清单、切换后身份校验口径；Trae `tc` 信封的重新加密算法（`encrypt_trae_blob`，往返验证） |
| `backend/app/channels/browser.py`、`backend/app/adapters/browser.py`（浏览器兜底） | [BingLi37/checkin-panel](https://github.com/BingLi37/checkin-panel)（`main`，2026-12 读取） | MIT | HTTP 优先 / 浏览器兜底的触发条件（只认浏览器会话、质询页、接口返回 HTML）、质询等待的上限与需要人点时的切回通知思路、每账号独立 `--user-data-dir` 的做法（不引入 `cloakbrowser` 这类内核、不下载浏览器） |
| `backend/app/adapters/badazi.py`、`backend/app/adapters/local.py`（百度搭子部分） | [baidang201/agent-checkin-automation](https://github.com/baidang201/agent-checkin-automation)、[Minatoxiaohu/agent-auto-signin](https://github.com/Minatoxiaohu/agent-auto-signin)、[wearetheone777/dumate2api](https://github.com/wearetheone777/dumate2api)（`src/dumate-web.js`、`test/probe-dumate-checkin-30.js`，MIT）、[AIcivilization/dsh-checkin-all](https://github.com/AIcivilization/dsh-checkin-all)（`lib/providers/dumate.js`，MIT） | 前者 MIT；Minatoxiaohu **未核实**（见下）；后两者 MIT | 登录积分的状态查询与领取链路、桌面端加密 Cookie 罐的格式；第五十七轮补：活动读写端点按端带客户端形状头（`X-Dumate-Client-Type` + `dumate-version` + `qianfan-desktop-app` UA）、双端（web / desktop）各读一次状态与回查 `hasIssued`、设备号 / 分发渠道从客户端数据目录读取（只取协议事实，未复制 JS 源码；网页端 410105 版本闸门与整套桌面头 A/B 结论来自 dumate2api issue #30） |

关于 `Minatoxiaohu/agent-auto-signin` 的许可证：调研文档（`docs/PLAN-github-fusion.md`）把它记为
“NOASSERTION，未读 LICENSE 原文”，P6 期间三次尝试克隆该仓库都没能连上，所以这里不替它声明许可证。
只采用接口路径、请求格式这类事实，不复制它的代码。

### 版权声明

上面标注 MIT 的项目，其 LICENSE 开头的版权行如下（P6 期间克隆核对过的四个仓库按 LICENSE 原文记录，
其余按各仓库声明）：

```
best2207/doubao-checkin                 Copyright (c) 2026 yuw868349-commits
L0NE-6/LobsterAI-AutoCheckin            Copyright (c) 2026 L0NE-6
BorisSun0424-boop/zaoba                Copyright (c) 2026 Boris
gaoren7716-lab/gaoren-workbuddy-checkin Copyright (c) 2026 gaoren
LiSeafood/AiCheckin                     Copyright (c) 2026 LiSeafood
smart-open/TraeWorkAssistant            Copyright (c) 2026 朱天伟
```

`l-da-da/credit-board` 的 LICENSE 为标准 MIT（版权行按仓库原文），本项目只取其 CDP 用法与接口事实，代码为独立实现。

`L0NE-6/LobsterAI-AutoCheckin` 另有 `NOTICE.md`（使用边界与转载声明）：该项目由 L0NE-6 维护，
不得删除署名、不得冒充作者或其官方渠道、不得用于凭据滥用与恶意分发；遵守 LICENSE 并保留版权与许可的前提下，
允许正常使用、修改和分享。aiControl 与该项目及其作者没有任何关联，这里的实现独立维护。

### MIT 许可证全文

```
MIT License

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## 表二：只核对了请求格式 / 只提炼了设计

| 本仓库代码 | 参考项目 | 用到的内容 |
|---|---|---|
| `backend/app/logins/qoder.py`、`backend/app/logins/workbuddy.py` | [techysy/CreditDaddy](https://github.com/techysy/CreditDaddy)（`authDevice.js`、`workbuddyAuth.js`） | 设备授权与 state 轮询登录的请求格式；代码为独立实现 |
| `backend/app/logins/dumate_qr.py`（百度搭子扫码登录） | [techysy/CreditDaddy](https://github.com/techysy/CreditDaddy)（`src/dumateQr.js`、`src/dumateClient.js`，许可证 NOASSERTION） | 百度 Passport 二维码流程（getqrcode / unicast / qrbdusslogin / 回跳 / quickLogin 快捷登录 / bce-user-info 修补）的端点、参数、Cookie 规则；只取协议事实、不复制代码，Python 实现为独立编写 |
| `backend/app/adapters/qoder.py`（PAT 兑换） | [techysy/CreditDaddy](https://github.com/techysy/CreditDaddy)（`src/qoderClient.js`、`src/constants.js`，许可证 NOASSERTION） | PAT（`pt-`）→ job token 兑换的路径、请求头（qodercli 身份头）、请求体字段与响应字段；只取协议事实、不复制代码，实现为独立编写 |
| `backend/app/channels/specs/doubao.json`、`astudio.json`、`autoclaw.json`（2026-12-21 补） | [l-da-da/credit-board](https://github.com/l-da-da/credit-board)（`auto-checkin/checkin.mjs`、`collect.mjs`、`run-checkin.ps1`，MIT）；[techysy/CreditDaddy](https://github.com/techysy/CreditDaddy)（`src/doubaoLocal.js`、`src/autoclawLocal.js`，许可证 NOASSERTION） | 豆包 / AS Studio / AutoClaw 的界面文案、页面路径、调试端口、积分读数规则与 Windows 安装路径事实；CreditDaddy 只取路径事实、不复制代码，配置与脚本为独立编写 |
| `backend/app/adapters/session_quota.py`（办公小浣熊每日积分，2026-12-23 补） | [AIcivilization/dsh-checkin-all](https://github.com/AIcivilization/dsh-checkin-all)（`lib/providers/xiaohuanxiong.js`，MIT）；[techysy/10router](https://github.com/techysy/10router)（`open-sse/services/usage/xiaohuanxiong.js`、`src/sse/services/xiaohuanxiongCheckin.js`，许可证 NOASSERTION） | 每日积分的客户端那条路：`office/v3/setting_info` 的 `daily_point_claim` 判今日状态 → `desktop/v1/login/points/grant`（空 body，`X-Client-Platform` / `X-Client-Version` / `X-Client-Device-ID`）→ `data.granted` 幂等；网页端 `points/v2/daily-claim` 强制非空阿里云滑块 `captcha_param`（10router 真账号实测，所以不做、不绕过）。只取协议事实，不复制源码 |
| `backend/app/adapters/registry.py` 的积分时效规则 | zaoba 的 `docs/CREDITS.md`（AI 积分活动与时效对照表，2026-10-31 核验） | Qoder 当日窗口、MiniMax 30 天、WorkBuddy 月底清零；没有向平台核实，面板和通知里都标“估算” |
| `backend/app/adapters/generic.py`（自定义平台模板） | [qd-today/qd](https://github.com/qd-today/qd)、[luoyechenfei/ai-checkin](https://github.com/luoyechenfei/ai-checkin) | “用请求模板描述一个签到站”的设计、常见积分字段名；没有采用它们的模板格式 |
| `backend/app/services/backup_service.py` | [Ginkgoooo/newapi-auto-checkin](https://github.com/Ginkgoooo/newapi-auto-checkin) | 配置导入导出分“覆盖 / 合并”两种模式的设计 |
| `backend/app/services/notifier.py`、`backend/app/adapters/workbuddy.py`（成长中心的开关） | [Sitoi/dailycheckin](https://github.com/Sitoi/dailycheckin)、[qingzhu-ai-public/workbuddy-account-manager-public](https://github.com/qingzhu-ai-public/workbuddy-account-manager-public) | 多通知渠道的统一抽象；“不可逆动作只查不做”、写请求日上限的设计 |
| `backend/app/adapters/base.py` 的结果状态机 | [3338320742zh-collab/wb-trae-checkin](https://github.com/3338320742zh-collab/wb-trae-checkin)、[l-da-da/credit-board](https://github.com/l-da-da/credit-board) | probe → checkin → balance 的分层、结果码与“失败不盲目重试”的约定 |
| `backend/app/gateway/pricing.py`、`pricing.json`、`usage.py`（成本核算与失败诊断，P0-1） | [cpamp-hq/cpamp](https://github.com/cpamp-hq/cpamp)、[Willxup/cpa-usage-keeper](https://github.com/Willxup/cpa-usage-keeper)（均 MIT） | 产品设计：按输入 / 输出 / 缓存 / 推理分项计价的本地价格目录（离线、可覆盖）、用量聚合派生货币成本、按 trace / Key / 账号检索的脱敏失败诊断与「不存 prompt 正文」口径；价格为公开参考值自行整理，代码为独立 Python 实现，未复制 Go 源码、价格数据或文案 |
| `backend/app/services/client_config.py`（客户端配置一键接入，P0-2） | [farion1231/cc-switch](https://github.com/farion1231/cc-switch)（MIT） | 产品设计：只替换连接字段（base_url / api key / model）不动插件、hooks 与其它设置；改写前自动备份、可一键恢复；写前展示将改写的文件与字段；未复制其预设数据与源码，配置格式取自各客户端公开文档，代码为独立 Python 实现 |

这些仓库里有的许可证不是标准的商业友好许可证，或没有许可证文件，所以**只采用事实与设计思路，不复制代码**；
完整的调研记录见 `docs/PLAN-github-fusion.md` §2。

---

## 表三：P6 调研时阅读、没有采用

| 项目 | 许可证 | 结论 |
|---|---|---|
| [jiang7f/checkin-agentrouter](https://github.com/jiang7f/checkin-agentrouter)（`b5b552f`） | MIT | 整条链路是浏览器自动化（GitHub OAuth 登录后在页面里操作），没有可移植的 HTTP 签到接口，所以 P6 没有实装 AgentRouter |
| `GitOfUser/workbuddy-checkin` | 无许可证 | 界面点击的另一种做法（固定坐标表）；本项目的 GUI 通道优先用无障碍树里的文字定位、其次才是比例坐标，没有采用它的坐标表 |
| zaoba 的 `src/adapters/minimax.js` | MIT | 同样是浏览器点击流程，没有 HTTP 接口可移植，P6 没有实装 MiniMax Code |
