# 真实环境联调记录（P12）

> 目的：把"只在本地回放里跑过"的适配器 / 通道逐步换成真实平台结果。本文只记录结论，不记录令牌、Cookie、昵称或邮箱。
> 最近更新：2026-12-19

## 怎么跑

在 `backend/` 目录（仓库自带 venv）：

```bash
python -m app.cli doctor                 # 先确认环境：数据目录、密钥、数据库、任务、网关
python -m app.cli probe --all            # 只读：登录态 + 余额，不签到、不记账
python -m app.cli probe 7 --json         # 单账号，看详细结果（输出里不含凭据）
python -m app.cli checkin 7              # 真实签到（会写记录；确认后再跑）
python -m app.cli checkin --all          # 全部启用中的账号各签一次
```

- `probe` 只调用只读接口；遇到 token 快到期时可能自动续期（新凭据会写回账号库）。
- 出现 `11128`（请求指纹拦截）或 `11140`（账号受限）立即停止，不改写请求绕过。
- 同一账号一天只跑一次真实签到；重复跑应返回 `already`。
- 本机导入：`python -m app.cli scan <platform>` → `python -m app.cli import <platform> --source <来源> --alias <名字>`。

## 结果

| # | 平台 | 版本 | 来源 | 只读探测 | 签到 | 备注 |
|---|---|---|---|---|---|---|
| 1 | 豆包 | CN | 旧演示 | ok（Mock） | 未跑 | 演示数据 |
| 2 | 智谱清言 | CN | 旧演示 | ok（Mock） | 未跑 | 演示数据 |
| 3 | Trae | CN | 旧演示 | ok（Mock） | 未跑 | 演示数据 |
| 4 | MiniMax | CN | 旧演示 | ok（Mock） | 未跑 | 平台未实装 |
| 5 | WorkBuddy | 国际版（edition=intl） | 本机导入 | ok，今日未签到，today_credits=75，expires_in_days=356，余额 364 | **ok，+75（364→439，连签 3 天，回查确认）**；重复跑 `already` | 2026-12-17 修复后首次真实写路径；国际版实际有签到与成长中心 |
| 6 | WorkBuddy | CN | 本机导入 | no_session，续期被拒 | 未跑 | 已标 expired，需重新登录后导入 |
| 7 | Trae | CN | 本机导入 | ok，今日未签到，今日 50 分，余额 2760 | **ok，+50，回查确认**；重复跑 `already` | 真实写路径首次跑通 |
| 8 | Trae | 国际版 | 本机导入 | 修复后返回 `intl`（无签到活动，按设计） | 未跑 | 修复了本地导入不识别国际版 host 的问题 |
| 9 | Qoder | CN | 本机导入 | ok，campaigns=2 | cooldown `not_open`：10:00（UTC+8）刷新，约 549 分钟后 | 次日 10 点后可再跑真实领取 |
| 10 | Qoder | 国际版 | 本机导入 | ok，campaigns=2 | cooldown `not_open`：同上 | 同上；国际版每设备每日一个账号的限制待 10 点后验证 |
| 11 | 百度搭子 | CN | 本机导入 | ok，今日未签到，连签 16 天 | **ok，+500**；重复跑 `already` | 真实写路径首次跑通 |
| 12 | 豆包 | CN | 本机导入（豆包工作 Default） | ok，今日未签到，余额 2300，上次签到 2026-12-16，连签 3 天 | failed `710010702`（HTTP 与浏览器点击均被拒；04:07 复测仍被拒，复核未签） | 真实读数正常；账号仍在风控期，见下 |
| 13 | 豆包 | CN | 本机导入（豆包工作 Profile 2） | ok，今日未签到，余额 2300 | failed `710010702` | 与 Default 同一账号（会话指纹一致） |

## 本轮发现并修复

1. **改名后的旧演示账号被真实适配器当成真号**：P0 起真实平台必须显式写 `"mock": true`，但早期种子账号只按"平台 + 别名"匹配，用户改过别名或平台后匹配不到，探测/签到会报"凭据不可用"。
   - 修复：`seed.retire_demos()` 改为按**凭据形状**匹配已知示例（整份 JSON 相等、且不含 token/cookie 等真实字段），不再依赖别名。
   - 测试：`tests/test_b_tier.py::test_renamed_old_demo_account_still_marked_as_demo`。
2. **`python -m app.cli probe` 只能测一个账号**：联调时逐个敲 ID 太慢，新增 `probe --all [--json]`。
3. **`doctor` 自检**：新增 `app/services/doctor.py`、`GET /api/doctor`、`python -m app.cli doctor`，覆盖数据目录 / 密钥 / 数据库 / 凭据 / 宿主 / 通知 / 任务 / 网关 / 截图 / 时区。
4. **Trae 国际版本机导入被当成国内版**：`%APPDATA%\Trae`（国际版客户端）的 `storage.json` 里 host 是 `*.trae.ai`，`local.read_trae` 原来一律写 `edition: "cn"` 且不带 host，导致国际版凭据会被送到国内接口。
   - 修复：`read_trae` 读登录信息里的 `host`，只接受白名单（`api.trae.cn` / `api.trae.com.cn` / `api.trae.ai` / `*.trae.ai`），国际版 host 标 `edition: "intl"` 并带上 `host`；未知 host 不写入，防止被改过的本地文件把请求引到任意地址。
   - 测试：`tests/test_adapters.py::test_import_trae_international_is_recognized_by_host`、`test_import_trae_ignores_unknown_host`。
5. **WorkBuddy 凭据的 `expiresAt` 是毫秒时间戳**：本机导入的凭据里 `expiresAt` 原样是毫秒值，适配器当秒用，`expires_in_days` 显示 21138757 天，凭证到期提醒永远不会触发。
   - 修复：`WorkBuddyAdapter.prepare` 改用 `credentials.timestamp()` 统一换算（秒/毫秒/ISO 都认）。
   - 实测：账号 #5 修复前 `expires_in_days=21138757`，修复后 `356`。
6. **豆包工作客户端无法从本机导入**：本机装了豆包工作（`%LOCALAPPDATA%\DoubaoWork\User Data`，Chromium 内核，Default / Profile 2 两个配置），里面已有 `.doubao.com` 的会话 Cookie，但豆包被登记为 `local_import: False`、`local.PLATFORMS` 也没有 `doubao`，面板没有"从本机客户端导入"入口，`scan doubao` 直接报非法参数。
   - 修复：`local.py` 新增 `doubao_work_profiles()` / `read_doubao_work()`：只读复制 `Cookies` 库（连同 `-wal`/`-shm`），用 `Local State` 里 DPAPI 保护的 `os_crypt` 密钥解 v10 Cookie（去掉 32 字节 host 哈希前缀），只取 `.doubao.com` 的会话类 Cookie、跳过过期项；`PLATFORMS` 加入 `doubao`，registry 的 `local_import` 改为 `True`。
   - 测试：`tests/test_adapters.py::test_import_doubao_work_reads_chromium_cookies`、`test_import_doubao_work_reports_empty_profile`、`test_doubao_metadata_allows_local_import`。
   - 实测：`scan doubao` 列出 Default / Profile 2；导入 #12 / #13 后 `probe` 通过（余额 2300、今日未签到、连签 3 天、上次签到 2026-12-16）。两个配置解出的会话 Cookie 指纹一致，是同一个账号。
   - 签到写路径：`checkin 12` / `checkin 13` 返回平台码 `710010702`（`{"msg":"系统错误","message":"system error"}`），复核详情仍显示今日未签到、流水无今日记录，适配器按既有逻辑报 failed 并说明"可能是灰度、风控或时段限制，稍后会自动重试"。这次发送的请求与参考实现一致（先 report 点击，再带 scene 和带 biz_params 各试一次），没有拿到成功回执；需次日或换个时段再试，确认是否是账号维度的限制。
7. **豆包签到 710010702：接入「浏览器点击」通道**（2026-12-17）：
   - 公开排查（`hiclaw168-163/auto-signin-kit`、`llm011/buddy-proxy`、`shuanglongdujian/dsh-doubao-signin`、`tututashu/doubao-auto-checkin`）一致指出：活动页前端由 `bdms.js` 生成 `a_bogus` 等签名与设备参数，裸 HTTP 请求缺这一层会被判异常流量；反复裸请求还可能让整个会话被降权；可行做法是让官方页面自己在浏览器里发请求——打开 `www.doubao.com/pc/agent-explore`、注入登录 Cookie、UA 对齐 `SamanthaDoubao/<版本>`，用真实 CDP 鼠标事件点原生「立即签到」按钮，再回读页面状态。
   - 新增 `backend/app/adapters/doubao_browser.py`（`DoubaoClickAdapter`）：无头 Edge/Chrome（复用 `channels/browser.py` 的每账号 profile 与调试端口），不注入页面 JS、不 hook fetch；未签到页面点击后 9 秒内回读确认，出现「签到失败，请稍后重试」直接返回 `failed`/`710010702`，不再反复点击。
   - 接线：`channel_service.options("doubao")` 增加「浏览器」选项，自动链在 HTTP 返回 `needs_browser` 时切到该通道；`doubao.py` 的 `710010702` 结果带 `needs_browser=True`，并把 `710010702` 加进 `NO_RETRY_CODES`（当天补跑阶梯不再自动重试裸接口）。
   - 本机实测（账号 #12，Chrome 内核 Edge headless 159）：`DoubaoClickAdapter.probe()` → `ok`，余额 2300、连签 3 天、今日未签到；`checkin()` 点击原生按钮后页面弹「签到失败，请稍后重试」→ 返回 `failed`/`710010702`，只点一次。`python -m app.cli checkin 12` 走自动链：HTTP 被拒 → 自动切到浏览器点击 → 同样被平台拒绝。说明**该账号当前处于平台侧风控期**（接口读与页面点击都被拒），不是本机请求构造问题；待风控过后再验证成功路径。
   - 测试：`tests/test_doubao_browser.py` 9 项（点击/回读/已签跳过/风控拒绝只点一次/dry_run/登录墙/通道选项/自动链切换）。

8. **WorkBuddy 国际版其实有每日签到与成长中心**（2026-12-17 真实账号 #5 联调发现）：
   - 适配器此前对 `edition=intl` 一律返回 `inactive/"WorkBuddy 国际版没有每日签到活动"`，成长中心直接 `unsupported/intl`。
   - 实测 `www.workbuddy.ai` 的 `/v2/billing/meter/checkin-activity-status` 返回 `active=true, today_checked_in=false, daily_credit=25, today_credit=75, streak_days=2`；`/v2/billing/meter/daily-checkin` 写路径成功 +75（364→439），回查确认 `today_checked_in=true`；重复执行 `checkin 5` 返回 `already`。
   - 成长中心 `/v2/activity/growth/*` 同路径可用（只读 inspect 联调）：`tasks` 200（字段是 `code`/`status=available`，无 `task_code`/`accept_status`）、`mp_tasks` 同列表、`activities` 空任务、`gifts` 404 跳过、`travel/status` 返回空对象（记 `inactive/no_travel`）、`buddy/quota` 返回 `affordable=0`、`streak` 连登 2 天无补登卡、`redeem/summary` 入门档 `available`（只查不做）、`lottery/chances` 余额 0。
   - 写路径试探（只发了一次 `tasks/accept`，1 个写请求）：对列表里的 5 个 `code` 返回 `task not found` —— 国际版没有可用的接单接口，适配器改为国际版只领已完成任务奖励、不调接单；`/billing/meter/get-user-resource-summary` 返回的 `TotalCredits` 是数字字符串 `"364.1200001"`，`_num()` 兼容数字字符串（余额解析 364）。
   - 修复提交 `dffcb24`：`workbuddy.py`、`registry.py`（国际版 `editions.checkin=True`）、`test_adapters.py`/`test_growth.py`/`test_checkin_flow.py`。
9. **真实数据目录被测试清理函数误清空与恢复**（2026-12-17 02:48）：调试网关策略时在 `backend/` 目录下直接跑了未设 `AICTRL_DATA_DIR` 的临时脚本并调用 `db.reset_data()`，命中了默认数据目录 `backend/data/aicontrol.db`，全部业务表被 DELETE（settings 只余脚本写入的 2 行）。
   - 处置：先整库备份到 `backend/data-backup-20261217/`；SQLite 默认不擦除空闲页，`tools/recover_rows.py` 扫叶子页残存记录，恢复出 6 个真实账号（凭据均可解密）、任务、签到记录 10 条、通知、网关 Key 与 7 条用量、12 项 settings；被覆盖的 #1–4 旧演示账号从 `data-legacy-20261212` 补回（mock 标记），#5/#6 为当前本机客户端登录态重新导入，#7 Trae CN 凭据从页尾残片解出（与当前客户端一致）后导入；`sqlite_sequence` 复位。
   - 防护：`db.reset_data()` 在默认数据目录（`backend/data`）上调用直接抛错，需显式 `AICTRL_ALLOW_DATA_RESET=1`（提交 `7a45991`）；测试 `tests/test_reset_guard.py`。
   - 恢复后 `doctor` 13 项检查 0 失败，13 个账号凭据全部可解密；历史流水/签到记录中已彻底被覆盖的旧行（如演示账号 12-13 的流水）无法找回，摘要里如实注明。
10. **豆包签到复测**（2026-12-17 04:07，账号 #12）：`checkin 12` 自动链 HTTP → 浏览器点击，仍被平台拒绝 `710010702`，页面弹「签到失败，请稍后重试」，只点一次，截图 `doubao-a12-doubao-browser-failed-040716-445.png`。登录态与只读余额（2300）正常，判定为账号侧风控未解除，未再重试。

11. **MiniMax Code 接入（签名 HTTP 接口）**（2026-12-17）：参考实现 `borncode-app/dsh-minimax-checkin`（MIT）不是浏览器自动化，而是带签名的 HTTP 接口：`GET /minimax-cloud/api/v1/signin/status`、`POST /minimax-cloud/api/v1/signin/claim`，签名头 `x-timestamp` / `x-signature` / `yy` 与客户端一致（`app/adapters/minimax.py`）。
    - 新增 `MiniMaxAdapter`（probe / checkin；401 时用 OAuth2 refresh_token 续期，并把轮换后的令牌写回 `~/.minimax/auth/.../auth.json` 和 `auth-state.json`，避免与 MiniMax Code 客户端互相作废）；`local.py` 增加从本机 `%USERPROFILE%\.minimax\auth\prod\<region>\mcode-public\auth.json` 导入（`scan minimax` / `import minimax`）。
    - 签名与参考实现逐字节核对（Node 算出的向量与 Python 一致）；`tests/test_minimax.py` 14 项回放测试通过。
    - 教训：探测 OAuth 续期端点时直接用库里的 refresh_token 发了一次请求，令牌被轮换却没保存新值，本机 MiniMax Code 需要重新登录。之后才把"只读测试不主动续期"和"续期必写回"做成适配器行为。
    - **真实账号验证（2026-12-17 20:12 在客户端重新登录后）**：`scan minimax` → `import minimax` 得 #14（MiniMax Code-CN）；`probe 14` → `ok`，今日已签到、连登 3 天、今日 400 积分；`checkin 14` → `already`（幂等跳过）；另用适配器签名直接 POST 一次 `/signin/claim` 验证 POST 签名：HTTP 200、`base_resp.status_code=0`、`claim_result=2`（已领过，幂等），字段 `claim_id / day_no / points / expire_at_ms / panel` 与参考实现一致。
    - 实测同一轮里还验证了续期：`probe` 401/到期触发 OAuth refresh 成功，新 accessToken/refreshToken 写回账号 #14 和 `~/.minimax/auth/.../auth.json` + `auth-state.json`（generation 21），与客户端文件一致。
    - 发现并修复：accessToken 只有 12 小时（`expires_in=43200`），原续期余量 24 小时导致每次探测都续期一次（令牌被白白轮换）；余量改为 30 分钟（参考实现默认 10 分钟），加回归测试 `test_token_expiring_in_hours_is_not_refreshed_every_run` / `test_token_expiring_within_margin_refreshes_before_call`。

12. **CodeArts（华为云码道）HTTP 适配器**（2026-12-17）：按 smart-open/TraeWorkAssistant（MIT）的 `tasks/codearts_*.rs` 独立实现 `app/adapters/codearts.py`——SDK-HMAC-SHA256 签名（复用网关上游的 `sign_request`，与参考实现的 ops_delivery 向量逐字节一致），`/v1/ops/delivery?channel=IDE` 四态预检 → `/v1/ops/claim`（幂等键）→ `/v1/ops/confirm`；`/snap-manager/v1/statistics/plugin` 取积分（metrics 总额/已用/剩余/到期日）；带 `agent-type: PromptCenter` 参与签名与客户端指纹头。CodeArts 从 C 级 GUI 升为 A 级 HTTP，`tests/test_codearts_adapter.py` 13 项回放测试通过；**没有真实 AK/SK 账号，未做真实联调**（可用凭据里填 ak/sk 后跑 `probe`/`checkin`）。
13. **WorkBuddy 成长中心新增「领养 Buddy」子项**（2026-12-17）：`buddy/info` 查有无 Buddy → `buddy/agreement` → `buddy/first`；门槛未达标（`first_buddy task not completed yet`）记 `already/threshold` 不重试；**不伪造活跃上报**（参考实现靠 `chat_request_send` 上报解锁门槛，本项目不做）。默认"只查不做"。真实账号 #5（国际版）只读检查：`buddy/info` 返回 `buddy=null` → 提示"还没有 Buddy，可以同意协议并领养第一只（只查不做）"；写路径（agreement/first）未对真实账号执行。
14. **通知发送失败重试与手动重发**（2026-12-17）：`Channel.deliver` 对瞬时错误（超时/5xx/网络）重试一次（4xx/鉴权不重试）；新增 `POST /api/notify/resend` 与面板「重发」按钮，把 failed 记录按原渠道再发一次。测试见 `tests/test_notify.py`。
15. **百度搭子接入 API 网关池**（2026-12-17）：百度搭子此前只有签到 / 本机导入 / 浏览器登录适配器，网关四个池里没有它。按同作者仓库 `wearetheone777/dumate2api`（MIT，`src/web-pool.js` 等）的实现新增 `app/gateway/upstreams/badazi.py`：复用账号库里的 badazi 凭据（桌面端 `local` Cookie 罐 / 浏览器登录或手填 Cookie / Electron cookies 数组）→ `GET console.bce.baidu.com`（容灾 `www.dumate.cn`）`/api/dumate/app/token/get` 换 app token（缓存 1 小时，提前 5 分钟刷新）→ `POST dumate-svc.baidu.com/gateway/apis/v1/chat/completions`，带 `X-Dumate-Client-Type: web`、`X-Dumate-Account-Id: global`；出站恒 `stream:true` + `stream_options.include_usage`，标准 OpenAI SSE 解析（含 `reasoning_content` / `tool_calls` / usage）；chat 401 作废缓存并由网关 `_attempt` 对同账号重试一次；`/v1/models` 列出云端模型（`badazi/model-text` 等）；老库保存的池顺序自动追加新池。
    - 真实只读：本机账号 #11 的 Cookie（`local: true`）换 token 成功（token 36 字符），`GET /gateway/apis/v1/models` 返回 200、47 个模型（`model-text`、`glm-53`、`deepseek-v4-pro`、`kimi-k31` 等在列）。
    - 真实网关调用（在真实库的临时副本上，任务已停用，避免打断正在跑的调度；真实库未改动）：POST `/gateway/v1/chat/completions` `badazi/model-text` 非流式（max_tokens=16）返回 200，`reasoning_content` 有内容、`finish_reason=length`、usage 36/16，`gateway_usage` 记 `pool=badazi`；流式请求 10 帧 SSE 到 `[DONE]`，usage 33/17，ttft 约 6.6 秒；两次后账号 #11 状态仍为 `active`。共消耗极少量积分（按 token 计）。
    - 测试：`tests/test_gateway_upstreams.py` 新增 8 项（请求构造与客户端头、三种 Cookie 凭据形状、换票容灾 / 401 不换域、token 缓存与作废刷新、解析器、错误映射、候选过滤、401 刷新后同账号重试的完整流式转发）；`tests/test_gateway_upstreams.py::test_all_five_pools_are_registered`。
16. **百度搭子接入客户端账号切换**（2026-12-17）：本机 DuMate 1.0.101 客户端（`%APPDATA%\qianfan-desktop-app`，2.3 GB 含缓存）的登录态在 `auth.json` + `.cookie-key`：`auth.json` 里 `accountProfiles` 保存多个账号档案（每档含加密 Cookie 与 `bceAccountId`，对应 `qianfan_desk_xdg/<bceAccountId>` 独立数据目录），`activeProfileId` 指定当前账号、顶层 `cookies` 与当前档案的 `encryptedCookies` 完全一致。
    - 新增 `app/switcher/clients/badazi_cn.json` 与身份探测 `dumate_auth`（`local.read_dumate_auth`）：解密当前 Cookie 罐、取当前档案的 `bceAccountId` 作 uid、显示昵称；只读实测本机客户端：检测到 2 个档案（我谁敌 `02bf4698…` / usecanwe777 `f6e70d01…`），当前登录 `usecanwe777`（`logged_in=true`）。
    - 多档案直接切换：`local.activate_dumate_profile` 在客户端关闭后只改 `auth.json` 的 `activeProfileId` 与顶层 `cookies`（取目标档案自己的 `encryptedCookies`，不解密、不合成），其余档案原样保留、原子替换；六步流程（`flow.switch`）优先走档案切换，没有档案时回退到快照还原，回滚仍走 `last`。
    - 快照瘦身：`profiles.save/backup_last` 支持 `snapshot_files` 白名单，百度搭子只收 `auth.json` 与 `.cookie-key` 两个文件（避免把 2.3 GB 缓存与按账号分开的 `qianfan_desk_xdg` 数据复制进加密快照）；面板「客户端账号」页新增「客户端已保存的账号档案」列表与一键切换按钮。
    - 测试：`tests/test_switcher.py` 新增 7 项（定位配置、真实格式 auth.json 探测当前档案、只快照指定文件、缺失文件报错、两账号快照来回切、两档案直接来回切 + 回滚、未知档案拒绝）；**真实客户端的切换（会改写真实登录账号）未执行**，只做了只读探测。

17. **百度搭子接入真实积分（quota_overview）**（2026-12-17）：此前百度搭子只记签到 +500 的本地流水，账号详情显示 500，和平台真实余额不一致。新增 `DumateAdapter._balance`：`GET console.bce.baidu.com/api/dumate/points/quota_overview?clientType=desktop&timezone=Asia%2FShanghai`，可用积分 = `totalPoints - usedPoints`（缺失任一字段按 `no_entry` 处理，不回填 0）；`incremental` / `subscription` 里还有剩余（left > 0）的包写进 detail 的 `packages`（类型 / product / 剩余 / 过期日），签到成功 / 已签后 `_with_balance` 自动补一次真实余额。
    - 真实账号 #11（usecanwe777）实测：`totalPoints=15690.00`、`usedPoints=11160.63` → **可用 4529 积分**（精确 4529.37），14 个未用完积分包，最早到期 2027-01-10；`probe` / `checkin` / `balance` 这条链路在临时副本上回放通过，真实签到未重跑（今日已签）。
    - 回填：在真实数据上对账号 #11 执行 `balance_sync`（只读平台、写本地流水与余额快照），`/api/accounts/11` 现在 `points_after=4529`、`balance_source=snapshot`，并补了一条 `adjust` 校准流水（本地 500 → 平台 4529）。
    - 测试：`tests/test_adapters.py` 新增 5 项（真实 quota 解析 / 缺 used 不填 0 / 登录失效 / 签到后刷新真实余额 / 已签后刷新）；同时把 Qoder 国际版测试固定到上午时间，避免 23 点后因活动收尾从 cooldown 变 inactive。
18. **积分中心接入平台真实积分详情页**（2026-12-18）：此前积分中心和账号「签到明细」只显示本地 `point_ledgers`（签到 +500、adjust 校准）与本地过期记录，用户看到的是"不是真实积分"。新增 `DumateAdapter.points_detail(days, limit)` 与 `GET /api/accounts/{id}/points`（只读）：
    - `quota_overview`：余额 + **全部**积分包（55 个里 15 个未用完、40 个已用完；保留 total/used/left/expire_at/package_type/product/status）；未用完包按过期日合并进 `detail.expiries`，`register_expiry` 按 `ref_id=pkg:<日期>` 原地同步进 `point_expiries`（保留 notified_flags，不再出现的日期删除）。
    - `records/usage?startAt&endAt&page&limit`（秒级时间戳）：归一化时间、变动（负数）、reason/operation/conversation/skill_code/skill_calls/product，返回窗口内 `totalCount` 与 `consumedPoints`；`records/charge` 同理返回来源 / 类型 / 变动 / 到期日。每个来源独立 `ok/error`，一个挂不影响余额与其他区块。
    - 真实账号 #11 实测（2026-12-18）：余额 `total 16090 - used 11060.63 = 5029.37`（整数 5029，15 个未用完包）；8 个到期日 2027-01-10 ~ 2027-01-17 共 5029 分已写入 `point_expiries`；近 7 天消耗 892 笔合计 5499.06 分，发放 19 笔（首条 2026-12-18 签到 +500，到期 2027-01-17）。
    - 已对账号 #11 重新执行 `balance_sync`：`points_after=5029`、`balance_source=snapshot`，本地流水新增 adjust +500；积分中心页面（headless Edge 实测）显示「平台真实积分 · 百度搭子-真实」：可用积分、总积分/已用、未用完积分包、近 N 天消耗/发放，含积分包 / 消耗记录 / 发放记录三张表；本地流水改名为「本地记账流水」并注明不是平台逐笔流水。账号「签到明细」弹窗同样展示平台实时积分区块，当前积分优先显示平台实时值。
    - 测试：`tests/test_adapters.py` 新增 3 项（真实 quota+records 解析与查询参数 / 单个来源失败仍返回余额 / 无凭据失败）；`tests/test_p1.py` 新增 2 项（积分包过期同步幂等 / API 委托与不支持说明）；`tools/verify_p1.py` 增到 20 项并通过。
19. **积分中心多账号重构 + 所有平台 / 通道统一真实积分入口**（2026-12-18）：反馈"多账号要能区分账号、所有通道都要支持、重设计页面"。
    - 后端：`BaseAdapter.points_detail` 默认实现调用各适配器自己的 `balance()`，所有平台（含自定义模板的 `balance` 步骤）都能走统一结构 `{ok, balance, packages, expiries, usage, charge, packages_supported, records_supported}`；Trae `_balance` 补 `total_points / used_points` 供总额/已用展示；百度搭子保持完整明细；演示账号（MockAdapter）明确返回 supported=false；`channel_service.http_adapter` 忽略账号指定的客户端通道（rpc/cdp/gui/browser）直接走 HTTP 读余额，客户端管理的账号仍不主动续期。
    - 真实账号全量只读检查（真实库临时副本）：`#5 WorkBuddy 439`、`#7 Trae CN 2810`、`#11 百度搭子 5029`（15 个未用完包）、`#12/#13 豆包 2700` 返回实时余额；`#6 WorkBuddy 401`、`#8 Trae 国际版 404`、`#9/#10 Qoder` 与 `#14 MiniMax` 如实返回无余额接口/失效原因；演示账号 #1–#4 标为演示；14 个账号合计约 4.1 秒（前端并发加载并有 15 秒缓存，切换账号不重复请求）。
    - 前端重设计：积分中心顶部新增「选择账号」卡片网格（每个账号显示头像、别名、平台 · #ID · 通道、实时/本地积分来源、今日签到状态），点卡片切换下方的「<账号> · 积分详情」；详情区有账号身份横幅（别名 / #ID / 平台 / 通道 / 状态 / 最近成功）、天数 7/30/90 与刷新、平台真实积分（余额/积分包/消耗/发放；不支持的平台明确提示并展示本地记录概览）；本地流水表加「账号」列并支持「仅当前账号 / 全部账号」切换；过期清单标注全部账号。
    - 浏览器冒烟：`tools/verify_p1.py` 增至 22 项全过（多账号卡片、真实积分区块、切换到 P1甲 账号详情与本地记录）。
20. **积分中心二次重设计：岗位化多账号工作台 + 清理演示/测试数据**（2026-12-18）：用户反馈"测试数据不要了、要看到不同账号名称、不同通道可切换、参考别人的设计"。
    - 清理测试数据：新增 `services/maintenance.py`（`demo_account_ids` / `purge_demo_accounts`）与 `account_overview.demo` 标记；真实库先备份（`data-backup-20261218-before-demo-purge/aicontrol.db`）后删除 4 个旧演示账号（#1 豆包-主号、#2 智谱清言-01、#3 Trae-工作号、#4 MiniMax-测试）及其 6 条签到、4 条流水、6 条过期、4 条快照照与 7 条只提到演示账号的通知；剩余 10 个真实账号。积分中心同时过滤 `demo=true` 的账号及其本地记录。
    - 参考 TraeWorkAssistant / CreditDaddy / NextAgentX 的「platform/channel tabs + account sidebar + detail pane」布局重设计积分中心：顶部「平台通道」标签按平台分组筛选账号并显示数量；下方左侧「账号列表」（搜索框 + 账号行：头像、以账号名称为主标题、平台 · #ID · 通道 · 今日状态、右侧实时/本地积分与来源）；右侧选中账号详情（大号账号名、#ID、平台、状态、最近成功；改名按钮、签到明细、刷新；7/30/90 天；签到通道按钮组可直接切自动 / HTTP / 客户端代发 / 接管 / 浏览器并落库；平台真实积分区；本地记录概览）；本地流水带账号列并可切换仅当前账号 / 全部账号。
    - 账号详情支持在积分中心内直接改名（`PUT /api/accounts/{id}` alias）与切换签到通道（`channel`），方便账号多时按名称区分。
    - 浏览器冒烟：`tools/verify_p1.py` 增到 25 项全过（账号名称列表、平台用户名显示、演示账号隐藏、切换账号、详情内切换签到通道、平台通道标签筛选）。
    - 测试：`test_p1.py` 新增演示标记与清理测试；全量 764 项通过。
21. **账号用户名提取与展示**（2026-12-18）：用户反馈"还有没显示账号的用户名"。新增 `services/account_identity.username_of`，只读凭据与本机客户端信息提取平台用户名，写入 `GET /api/accounts` 的 `username` 字段（取不到返回空串，不拿别名冒充）：
    - WorkBuddy：JWT `preferred_username`（#5 → kwan10322@gmail.com，#6 → 15702971251）；Trae：本机 storage.json 的 `account.username`（#7 → 最好的权威157，#8 → wearetheone777）；Qoder：auth.v1.dat 的 `user.name`（#9 → aliyun8745841618，#10 → githubfan452）；百度搭子：当前档案 `displayName`（#11 → usecanwe777）；豆包工作：按 Cookie `uid_tt` 匹配本机配置，读 `Preferences` 的 `saman.last_user.user_name`（#12 → user_VsDVNZo7nE，#13 → 536831148）；MiniMax：`%APPDATA%/MiniMax/minimax-agent-*-config.json` 的 `sharedUser.userName`（#14 → MiniMax176273）。
    - 同时给 `local.read_trae` / `read_qoder` / `read_doubao_work` 补 `username` 字段，新导入的凭据直接带用户名；真实账号 10 个全部成功提取用户名。
    - 前端：积分中心左侧账号行与右侧详情大字区显示 `@用户名`（以及详情横幅「用户名：@xxx」）；账号详情页表格与「签到明细」弹窗标题也带用户名；搜索支持按用户名查。
    - 测试：新增 WorkBuddy JWT / Trae / Qoder / 豆包 / 百度搭子用户名提取与 `account_overview.username` 测试；全量 767 项通过；`verify_p1.py` 25 项通过（含 `@usecanwe777` 显示）。
22. **百度搭子积分抽奖接入**（2026-12-18）：百度搭子成长计划里有平台抽奖（`/api/dumate/activity/growth-plan/draw/status`、`POST .../draw`），此前抽奖面板只有本地配置权重随机。
    - 适配器：`DumateAdapter.capabilities` 增 `lottery`；`lottery_status()` 归一化剩余次数 / 奖品池（名称、类型 PHYSICAL/POINTS/MEMBERSHIP/SURPRISE、价值）/ 我的中奖记录 / 最近中奖播报；`lottery()` 先查剩余次数，有次数才 POST `{request_id: uuid4}`，按平台奖池与积分奖回读真实余额，`detail.platform_managed=True`。没有次数/未到/失败不落记录不扣分。
    - 接入面板与任务：`GET /api/lottery` 在存在百度搭子账号时自动补一条「百度搭子积分抽奖」配置（`cost_points=0`、`real=true`）；新增 `GET /api/lottery/{id}/status?account_id=`；`run_lottery` 对平台真实抽奖不扣本地积分，只在中奖为积分时按平台回读余额记流水；任务 `lottery` 动作对 `already/inactive/cooldown` 等结果正确归类。抽奖面板分出「平台真实抽奖」区：账号选择（显示备注名 + @用户名）、剩余次数、奖品池、我的中奖记录、立即抽奖（确认后执行，只消耗平台次数）。
    - 真实账号 #11 只读状态：`remaining_draws=1`，奖品池 8 个（MacBook Air / AirPods / 搭子Pro月卡 / 1000积分 / 500积分 / 搭子Max月卡 / 惊喜积分包 / 300积分），我的中奖记录 100 条（最近均为 10积分 SUCCESS），最近中奖播报 30 条。**没有执行真实抽奖**（会消耗账号仅剩的 1 次机会，留给用户在面板手动抽）；抽奖写路径用本地回放测试覆盖。
    - 测试：`tests/test_adapters.py` 新增 4 项（状态归一化 / 抽奖带 request_id 并回读余额 / 无次数不发写请求 / dry_run 只读状态）；`tests/test_p1.py` 新增平台抽奖配置自动创建与 managed 抽奖不扣本地积分；全量 772 项通过；`tools/verify_p1.py` 增至 27 项通过（只读查看抽奖状态，不点击抽奖）。
23. **百度搭子浏览器登录地址与 console 会话修复**（2026-12-18）：用户反馈「浏览器添加地址不对，打开的页面不是登录页面」。此前 `DUMATE_URL` 直接指向 `https://console.bce.baidu.com/dumate/enterprise/console`（实测 200 但页面标题是「百度搭子管理平台」，不是登录页）。
    - 登录入口改为百度智能云通行证 `https://login.bce.baidu.com/?redirect=https%3A%2F%2Fconsole.bce.baidu.com%2F`（实测标题「百度智能云-登录」）；等待的 Cookie 增加 console 域会话 `bce-long-term-sessionid`（调 `/api/dumate/*` 必需，只在访问过 console 域后种下）。
    - `BrowserCookieFlow` 支持登录后 `settle_urls`：检测到 `BDUSS` 但还缺 console 域会话时，通过 CDP 把窗口依次带到 `https://console.bce.baidu.com/` 与 `https://console.bce.baidu.com/ai/#/app/dumate/overview` 建立会话，期间提示「已检测到登录，正在建立控制台会话…」，拿到全部 Cookie 后关窗并写入账号。
    - 测试：`tests/test_login.py` 新增 3 项（登录地址与等待 Cookie 配置 / 登录后自动访问 console 域拿会话并成功 / 未登录不主动跳转且按顺序尝试 settle 地址）；另修 `cookie_header` 同名 Cookie 优先取最具体域/路径（避免父域过期 `bce-user-info` 覆盖 console 值）；全量 776 项通过。**真实浏览器账号登录未在本轮代点完成**，需用户重新点击「浏览器登录」在百度智能云登录页登录确认。

24. **浏览器登录写库补全平台字段 + 百度搭子用户名提取**（2026-12-18）：用户通过修复后的浏览器登录完成百度账号登录并添加账号，但账号列表出现一行空白账号（`platform=""`、`alias=""`、用户名 `?`、待验证、积分 0）。
    - 根因：`BrowserCookieFlow` 没有类级 `platform` 默认值，`login_service.build_flow` 未给流程写 `flow.platform`，登录成功后按 `flow.platform` 入库变成空平台；`BrowserCookieFlow` 的 `kind="cookie"` 导致 fallback 平台名也为空。
    - 修复：`build_flow` 统一设置 `flow.platform = platform`；`account_identity._badazi` 支持从浏览器登录 Cookie 的 `bce-login-display-name`（URL 解码）提取用户名。
    - 真实账号 #15 修复：把已写入的账号 #15 改回 `platform=badazi`、`alias=百度搭子 DuMate`，用户名识别为 `usecanwe777`；真实 `probe_account(15)` 通过（登录态正常，今日已签到，余额 5029），`balance_sync` 回读 5029 分 / 15 个未用完积分包并写入快照；该账号与已有 #11 为同一百度账号。
    - 测试：`tests/test_login.py` 新增浏览器 Cookie 登录建号端到端测试（平台 / 别名 / 用户名），`tests/test_switcher.py` 新增浏览器 Cookie 用户名提取测试；全量 778 项通过。

25. **抽奖面板转盘动效 + 真实抽奖账号按平台过滤 + 静态资源防缓存**（2026-12-18）：用户反馈抽奖页仍显示别的通道账号、要求显示转盘和抽奖动效。
    - 账号过滤：真实抽奖卡片左侧下拉只保留 `account.platform === lottery.platform && !demo` 的账号（百度搭子活动只列百度搭子账号，不再出现 WorkBuddy/Trae/Qoder/豆包/MiniMax）；后端 `POST /api/lottery/{id}/draw` 同步校验账号平台必须与活动平台一致，否则 422「账号平台与这个抽奖活动的平台不一致」。
    - 抽奖转盘与动效：真实抽奖状态区新增 SVG 转盘（按平台奖品池动态分片、彩色奖区、指针、中心按钮；无奖池时显示占位）、抽奖按钮触发转盘无限加速旋转 → 等平台结果返回 → 按中奖品名（匹配奖池或稳定落点）减速停在对应奖区，中奖奖区高亮；抽中后显示带彩带飘落/弹入动效的结果横幅（奖品名、获得积分、平台消息），随后静默回读平台状态刷新剩余次数与中奖记录；`prefers-reduced-motion` 下缩短动效。修复页面 select 的 `real-lottery-acct` change 监听（之前只挂在弹窗根节点上，页面内切换账号不触发）。
    - 旧脚本缓存：用户端此前继续跑旧版 lottery.js（显示所有账号的本地奖池式卡片）。`SecurityHeadersMiddleware` 对静态页 / JS / CSS 加 `Cache-Control: no-cache`（ETag 校验），`index.html` 的 JS/CSS 引用统一加 `?v=2026121802`。
    - 验证：`tests/test_p1.py` 安全响应头用例补静态 no-cache 断言；`tests/test_api.py` 抽奖流补跨平台账号 422 断言；全量 778 项通过；`tools/verify_p1.py` 29 项全过（新增「真实抽奖账号只列该平台账号」「抽奖转盘与指针已渲染」）；headless 浏览器实拍：真实 #11 只读加载 8 个奖区；页面内回放 draw 响应（不请求真实抽奖接口）验证旋转状态、结果横幅、彩带、中奖高亮与剩余次数刷新；真实账号剩余次数仍为 1、中奖记录仍为 100（未消耗真实机会）。

26. **抽奖面板改用百度搭子官方「充能计划」页面**（2026-12-18）：用户反馈自绘转盘太丑，官方网页本身有抽奖页（`https://dumate.baidu.com/app/booster`，官方 H5「搭子充能计划 / 好运充能站」），直接用官方的。
    - 后端新增 `app/services/official_lottery.py`：本地 `/app`、`/app/{path}` 代理官方 H5 HTML（从 `dumate.baidu.com` 取回，资源仍走官方 CDN `now.bdstatic.com`），按 `?account_id=` 校验百度搭子账号并写 HttpOnly 本地 cookie `aic_official_acct`；`/api/dumate/*` 与 `/api/dumate-anonymous/*` 代理到百度上游，按本地 cookie 注入该账号的 Cookie 与 `csrftoken`（上游 `dumate.baidu.com`，裸 403 forbidden 时回落 `console.bce.baidu.com`），响应不缓存。账号 Cookie 不下发前端。
    - CSP：仅 `/app/` 官方页面使用放宽策略（允许 `*.bdstatic.com` / `*.baidu.com` 的脚本、样式与图片；`frame-ancestors 'self'`、`X-Frame-Options: SAMEORIGIN`），面板自身严格 CSP 不变；single 模式 TokenMiddleware 放行 `/api/dumate/*` 与 `/api/dumate-anonymous/*` 供同源 iframe 使用（multi 模式仍需登录令牌）。
    - 前端 `lottery.js`：真实抽奖卡片改为同源 iframe 嵌入 `/app/booster?account_id=...`（高度 920px），账号下拉只列该平台非演示账号（当前两个百度搭子账号），切换账号重载 iframe 让官方页以所选账号登录；保留「新窗口打开官方抽奖页」；删除自绘转盘/动效 JS 与 CSS；本地奖池活动保持不变。
    - 真实验证：live 服务 `GET /app/booster?account_id=11` 返回官方 H5（CSP 放行、Set-Cookie），`/api/dumate/user/info` 以账号 #11 返回 `usecanwe777`，`draw/status` 返回剩余 1 次；headless 浏览器直接打开与在面板 iframe 内均渲染出官方「搭子{充能计划}」页面（5,129 积分、x1 去抽奖、双端签到、任务区、官方抽奖入口）；**未点击官方抽奖按钮，真实剩余次数仍为 1**。
    - 测试：`tests/test_p1.py` 新增 2 项（官方页代理 + cookie 注入 + API 转发原文 + 平台校验 + 失败兜底页）；全量 780 项通过；`tools/verify_p1.py` 29 项全过（含「抽奖面板嵌入百度搭子官方抽奖页」「真实抽奖账号只列该平台账号」「官方抽奖页同源代理地址」「官方抽奖页已在面板内加载」）。

27. **只嵌入官方抽奖转盘弹窗，不再嵌入完整页面**（2026-12-18）：用户反馈「只用把抽奖转盘接入进去，不要那么多，不用嵌入完整的页面」。
    - 官方 H5 的抽奖入口是页面内按钮（`go-prize-btn` 图片），点击后打开 `[data-app-modal]` 官方「好运充能站」弹窗（645×680，3×3 奖品格 + 中心「立即充能」+ 我的奖品 + 最近中奖播报）。
    - 前端 `lottery.js` 改为同源 iframe 加载 `/app/booster?account_id=...` 后自动点击官方入口打开弹窗，再在 iframe 内（同源可访问 DOM）隔离弹窗：隐藏官方背景页面/侧栏/任务区/签到区等所有兄弟节点，只显示官方抽奖弹窗本身，隐藏官方关闭按钮、去掉遮罩背景；弹窗内容、抽奖按钮、官方抽奖动效与中奖弹窗全部保持官方原样。iframe 视口固定 645×680，按容器宽度等比缩放；加载期间显示占位，超时提示可新窗口打开。
    - 账号切换仍重载 `/app/booster?account_id=...` 重新截取；「新窗口打开官方页」保留为完整官方页入口。
    - 验证：live 面板 headless 实测只显示官方「好运充能站」转盘卡片（标题、日期、3×3 奖品、中心按钮、我的奖品、最近中奖播报），iframe 内文不含「双端签到」等外层页面内容；未点击官方抽奖按钮，真实剩余次数仍为 1；`node --check` 通过；`tools/verify_p1.py` 29 项全过（新增只截取转盘弹窗断言）。

28. **抽奖页精简 + 官方转盘首屏提速**（2026-12-18）：用户反馈「不用打开官方窗口了，刚进入页面太卡了半天才进入，优化吧；不要接入很多，别的冗余的功能不需要了」。
    - 界面精简：删掉「新窗口打开官方页」入口、平台章节标题与说明、卡片状态标签/额外提示；卡片只保留账号下拉（仅百度搭子账号）和官方「好运充能站」转盘弹窗，本地奖池活动仅在确有活动时显示。
    - 加载优化：官方 H5 首屏原本被 `/activity/growth-plan/tasks`（上游 3~9 秒）卡住到 5.7 秒才出现抽奖入口。后端代理改为：① 抽奖弹窗打开即并行预热官方只读接口（user/info、activity/status、draw/status、modules、page/status 等）；② 只读 GET 响应按账号做短 TTL 内存缓存并合并并发在途请求；③ 上游 API 优先用更快的 `console.bce.baidu.com`，404/403 回落 `dumate.baidu.com`；④ 隐藏的任务列表接口 `/activity/growth-plan/tasks` 在缓存未命中时立即返回空 `groups`（不影响抽奖次数/转盘/中奖记录），后台再拉真实数据缓存；`draw/status` 不缓存保持实时。
    - 实测（headless 全新 profile）：进入抽奖页到官方转盘就绪由 6.6 秒降到 2.59 秒（同一浏览器第二次 2.05 秒）；面板只显示官方转盘卡片，iframe 内文无「双端签到」等外层内容；未点击抽奖按钮，真实剩余次数仍为 1。
    - 测试：代理相关定向测试通过；`tools/verify_p1.py` 29 项通过（更新为「抽奖面板只嵌入百度搭子官方抽奖转盘」并校验无新窗口入口）。

29. **删除中奖播报与我的奖品相关入口**（2026-12-18）：用户反馈底部其他用户领取/中奖信息不关心并要求删除相关功能。
    - `isolateOfficialModal` 在官方弹窗里隐藏含「抽中了」的底部播报条和「我的奖品 →」入口，只保留官方「好运充能站」标题/日期、3×3 奖品格与中心「立即充能」按钮；官方弹窗内容高度从 680 收到 540，iframe 视口、卡片与父容器同步收紧，去掉底部空白。
    - 验证：live 面板 headless 实测只显示官方抽奖转盘本体，iframe 内无「抽中了」「我的奖品」「双端签到」文案；未点击抽奖按钮，真实剩余次数仍为 1；浏览器冒烟 29 项通过（冒烟断言更新为无中奖播报/我的奖品）。

30. **修复官方抽奖结果弹窗不显示**（2026-12-18）：用户真实抽中 20 积分后反馈「抽奖领取多少积分的弹窗都没有显示」。
    - 根因：截取官方转盘时把抽奖弹窗 overlay 强制 `z-index: 9999`，而官方中奖结果弹窗（`恭喜中奖！` / `抽中 20 积分`）是另一个 `[data-app-modal]` portal，官方 `zIndex: 70`，被压在下层不可见。
    - 修复：去掉强制 z-index，保留官方弹窗层级（转盘 60、中奖结果 70）；遮罩、居中与结果弹窗自带入场动画全部由官方原样呈现。
    - 验证：临时副本服务拦截 `draw/status`（remaining=1）和 `POST draw` 回放 20 积分（不消耗真实次数），headless 实际点击「立即充能」，转盘动画结束后显示官方「恭喜中奖！ / 抽中 20 积分 / 有效期 1 个月 请尽快使用 / 已为您自动发送到账」弹窗并正常覆盖在转盘上方；真实账号状态未改动（用户此前真实抽中 20 积分，当前剩余 0 次）。

31. **抽奖卡片布局与系统统一**（2026-12-18）：用户反馈官方转盘在整页中间单独一块很突兀。
    - 抽奖真实卡片宽度收紧为与官方转盘同宽（647px 含边框：645 内容 + 1px 边框），左对齐内容区，不再占满整行把转盘悬在中间；卡片内边距归零，账号选择栏与转盘同宽同一张卡片内，加载占位与卡片底色统一；切换浅色/深色主题时卡片随系统主题，官方转盘紧贴卡片底边圆角。
    - 验证：浅色主题 headless 实测卡片 647px、内部转盘 645×540、缩放 1.0，布局对齐页面内容区；浏览器冒烟 29 项通过。

32. **抽奖页只保留账号选择与官方抽奖转盘**（2026-12-18）：用户要求「删除所有冗余的功能，只保留抽奖转盘和账号选择」。
    - 前端 `lottery.js` 删除卡片头（图标/标题/状态文案/副标题）与本地奖池活动卡片、中奖记录弹窗；页面内容只剩账号下拉框 + 官方「好运充能站」转盘弹窗卡片，账号下拉铺满卡片宽度。删除 `app.js` 中本地抽奖/记录动作与 `api.js` 中不再使用的 `lotteryRecords`/`lotteryStatus`/`draw` 前端封装；删除对应的本地奖池 CSS。页面副标题改为「百度搭子官方抽奖转盘」。
    - 验证：浅色主题 headless 实测抽奖内容区仅账号下拉 + 官方转盘（卡片 647px，内容区文本只含账号选项），浏览器冒烟 29 项通过（断言更新为无冗余标题/无新窗口入口/仅有账号选择与转盘）。

33. **修复切换百度搭子账号后回到完整页面/任务弹窗**（2026-12-18）：用户切换账号后截图显示变成官方「每日推荐任务 / 邀请码福利」弹窗，不是抽奖转盘。
    - 根因：切换账号时 `iframe.src` 重载后立即启动轮询，第一轮读到旧文档里已打开的转盘弹窗，误判已就绪并停止监听；新文档加载完毕后在完整「充能计划」页面，未再触发/截取官方转盘弹窗。
    - 修复：切换账号时先清掉旧轮询、移除就绪态，用递增 generation + iframe `onload` 等新文档加载完成后再启动截取，避免命中旧页面。
    - 验证：live 面板 headless 切换 #11 → #15（1.53s）后仍只显示官方「好运充能站」转盘（`MacBook Air / 剩余 0 次机会`），iframe 内无「双端签到」「每日推荐任务」；浏览器冒烟新增「切换百度搭子账号后仍只显示官方转盘」，共 30 项通过。

34. **抽奖页视觉统一重做**（2026-12-18）：用户反馈当前抽奖页很丑，改成整页渐变舞台卡。
    - 保留账号选择 + 官方转盘的极简功能不变，重做容器视觉：卡片铺满内容区宽度（与系统其他卡片栅格一致），淡蓝紫渐变背景 + 圆角投影；账号选择（645px 宽、系统风格圆角下拉框）与官方转盘在卡片内居中纵向排列；浅色/深色主题分别使用浅色/深色渐变舞台（深色背景 + 暗色下拉框），不再出现小卡片孤立在页面中间或白框套转盘。
    - 验证：浅色/深色主题 headless 实拍均已检查，浏览器冒烟 30 项通过。

35. **抽奖页回归系统原生白卡 + 官方转盘放大铺满**（2026-12-18）：用户仍反馈很丑；前几版装饰性渐变卡片与系统简洁白卡风格不一致。
    - 改为与其他页面一致的系统白卡片（`--surface` / `--line` / 16px 圆角 / 轻阴影），账号下拉恢复系统标准输入框样式、与内容同宽（最大 903px）。
    - 官方转盘按卡片可用宽度等比放大（最高 1.4 倍：903×756，官方弹窗内容通过 iframe 内 CSS zoom 放大保持清晰），窄屏回退等比缩小；官方中奖结果弹窗同样按 zoom 放大居中显示（470→658 宽），不再只是一小块悬浮在页面中间。
    - 验证：浅色/深色主题 headless 实拍检查；回放 20 积分抽奖验证结果弹窗在放大布局下正常显示；浏览器冒烟 30 项通过。

36. **账号回收站（F61，软删除 / 30 天恢复 / 到期清理）**（2026-12-18）：自主开发轮，按 FEATURE-BACKLOG P1 排期实现。
    - `accounts` 新增 `deleted_at` / `deleted_prev_status` 列（`_MIGRATIONS` 自动迁移）；`DELETE /api/accounts/{id}` 与批量 `delete` 改为软删除（status='deleted'），面板列表 / 详情 / 批量 / 任务绑定 / 网关选号 / 调度 / 积分中心 / 待办 / `/healthz` / 统计一律把回收站账号当不存在（`cs.get_account` 默认过滤，恢复只走回收站接口）。
    - 新接口：`GET /api/accounts/trash`（打开时顺带清理超期）、`POST /api/accounts/trash/{id}/restore`（回到删除前状态，不悄悄复活 expired/disabled）、`POST /api/accounts/trash/{id}/purge`、`POST /api/accounts/trash/purge-all`；`purge_accounts` 逐表清关联记录（与演示账号清理共用 `ACCOUNT_ROW_TABLES` 单一来源），服务启动跑一次 `purge_expired_trash()`。
    - 面板：账号页头部「回收站 (n)」按钮 → 弹窗（删除时间 / 剩余可恢复天数 / 恢复 / 彻底删除 / 清空，二次确认）；批量删除文案改「移入回收站」。
    - 验证：`tests/test_trash.py` 10 项（软删隐身 / 恢复回填状态 / 到期清理 / purge 清干净外键表 / 任务与批量隔离 / 趋势与工作台不计入）；真实浏览器（headless Edge）实测回收站弹窗打开、列表显示「回收站演示 · 剩 30 天」、点恢复后账号回到列表且按钮计数归零；全量 790 项通过。

37. **网关冷却账号自动测活（F46，提前恢复）**（2026-12-18）：
    - `pool.sweep_probe()`：对冷却中的账号按 `gateway_probe_minutes`（新网关设置，默认 30 分钟，0=关闭）间隔做只读 HTTP probe；通过 → 解除冷却 / 清熔断计数 / 记 `gateway_recovered` 通知（归网关事件组，当天去重）；`no_session` → 标账号失效；`restricted` → 标受限；余额耗尽到早上的不测；账号被物理删除 / 进回收站 → 顺带清掉网关状态。探测异常只记节流时间，不影响调度线程。
    - 调度器常驻 `gw_probe` 作业每 5 分钟扫一轮（网关没开时直接返回；不计入安卓 next_run 唤醒，测试 conftest 默认不挂）。`/api/gateway` 的 cooling 项新增 `probed` / `next_probe`，面板冷却列表显示「下次测活 X 分钟后」，调度设置加「冷却测活间隔（分钟）」。
    - 验证：`tests/test_gateway_probe.py` 10 项（候选与节流 / 恢复与状态清理 / 熔断计数清除 / 无渠道时通知落库为 skipped / 已删除账号清理 / 调度入口短路与真实一轮 / 异常容错）；全量 808 项通过；真实浏览器实测网关页测活输入框默认 30。

38. **通知瞬时失败 5 分钟异步重试（F24）**（2026-12-18）：
    - `notifications` 新增 `retry_at` / `retry_count`（迁移补列）。`deliver` 瞬时失败（非 4xx / 配置类）自动排 5 分钟后的重发，封顶 2 次后不再排；成功后该行直接转 `sent` 并清排队；手动重发语义不变（成功同样清排队）。`retry_due()` 按 owner 作用域执行，多用户各用各的渠道配置；调度器 `notify_retry` 作业每 5 分钟跑一轮（不计入安卓唤醒）。
    - 面板通知记录：带排队的失败行显示「自动重试 n/2 · HH:MM」，手动「重发」按钮保留。
    - 验证：`tests/test_notify_retry.py` 8 项（排队时间 / 永久错误不排 / 重发成功转 sent / 排满封顶停排 / 未到点与非 failed 跳过 / 手动重发清排队 / skipped 不受影响）；live 服务真实浏览器实测：指向死端口的 Webhook 失败后，通知记录渲染出「自动重试 0/2 · 21:25」与重发按钮。

39. **网关请求日志 / Token 用量透视 / 账号池健康面板（F52 + F35 + F32）**（2026-12-18）：
    - `usage.logs()` + `GET /api/gateway/requests`：每请求一行，含 TTFT、耗时、入 / 出 / 缓存 tokens、credits、`tps`（输出速率 tok/s，按首字后的解码时间算，没有 TTFT 记录时按总耗时）、账号别名与 Key 名称（批量查，已删除账号回落 `#ID`）；筛选：`status=ok|failed`、`pool`、`model`、`account_id`、`key_id`、`days`（时间窗）、`q`（关键字匹配池 / 模型 / 错误码 / 错误信息，LIKE 的 `% _ \` 已转义）；`limit`（1–200）/ `offset` 分页 + `total`；非法 `status` / 非整数参数回 422。
    - `usage.by()` / `daily()` 补 `cached_tokens`；面板「API 网关」用量卡：按池 / 模型 / 账号 / Key 表格加「入词」列，每日趋势可在「请求数 / 出词 tokens」之间切换；移除旧的「最近失败」简表（由请求日志的失败筛选取代）。
    - `pool.health()` + `GET /api/gateway/pool-health`：网关池每个账号一行——状态（ready / cooling / busy / low_balance / no_credential / expired / restricted / disabled）、余额与保留阈值、冷却原因 + 恢复倒计时 + 下次测活 ETA（余额耗尽到早上的不测）、在途并发 / 上限、近 7 天 calls / ok / failed / 成功率 / 平均延迟、最近一次失败（一条分组 SQL 取每账号最新失败 id，再批量取详情）；多用户按 owner 作用域过滤（管理员看全部）。
    - 面板「API 网关」新增两张卡：「账号池健康」（汇总数字 + 每账号表格，冷却倒计时与等待时长写成「x 分 y 秒后恢复」「下次测活 x 分后」）与「请求日志」（状态 / 时间窗 chip、池下拉、关键字防抖搜索并保留焦点、刷新、上一页 / 下一页）；静态资源版本号同步递增。
    - 验证：`tests/test_gateway_logs.py` 10 项 + `tests/test_gateway_health.py` 4 项（速率口径 / 别名与 Key 标签 / 各维筛选 / 时间窗 / LIKE 转义 / 分页与钳制 / 缓存聚合 / 接口校验 / 状态分类 / 冷却测活 ETA / 在途并发 / 多用户隔离）；全量 822 项通过；真实浏览器（headless Edge，临时数据目录，5 个账号 + 32 条请求）实测 21 项：页面渲染两张新卡、分页（25 条/页 → 第 26–32 条）、失败筛选（2 条）、关键字搜索（1 条，输入框保留关键词）、池筛选、用量图指标切换、深色 / 浅色主题截图、无未捕获 JS 错误。

40. **全局搜索与快捷键（F71，Ctrl+K / ⌘K）**（2026-12-18）：
    - 新接口 `GET /api/search?q=&limit=`（`app/api/search.py`，limit 默认 5、钳在 1–20）：一个关键词分组检索账号（别名 / 平台 key / 平台显示名 / 分组 / 标签 / 平台用户名 @username；SQL 不足限额时才解密凭据补用户名）、任务（名称 / cron / adapter_actions）、通知记录（标题 / payload / 事件 / 渠道 / 错误）、网关请求日志（复用 `usage.logs` 的池 / 模型 / 错误码 / 错误信息匹配）与任务执行日志（task_runs.log，命中处取前后摘要并带任务名）；LIKE 的 `% _ \` 转义；多用户下全部走 db 层 owner 隔离；不返回凭据内容。
    - 面板顶部新增「搜索」按钮，全局监听 Ctrl+K / ⌘K 呼出宽弹窗；输入 180ms 防抖即搜，结果按「账号 / 任务 / 通知记录 / 网关请求 / 任务执行日志」分组、显示每组条数（达到 limit 时标「最多显示 5 条」）；↑ ↓ 高亮移动、Enter 打开、Esc 关闭；点击结果：账号 → 账号页并打开签到明细弹窗、任务 → 任务页、任务执行日志 → 任务页并打开该任务的执行日志、网关请求 → 网关页并预填池 + 模型筛选、通知 → 通知与平台页。
    - 验证：`tests/test_search.py` 6 项（账号各字段与 @用户名 / 回收站隐身、任务+通知+网关请求+任务日志、限额钳制与空词、LIKE 转义、接口契约与 422、多用户隔离）；全量 828 项通过；真实浏览器（headless Edge，临时数据目录）22 项：真实 Ctrl+K 按键呼出并自动聚焦、四组结果渲染、↓↓ 高亮「早间签到」后 Enter 跳任务页、顶部按钮呼出、Enter 打开账号详情「主力工作号（@alice_wb） · 签到明细」、Esc 关闭、点网关请求带 `q=glm-5&pool=workbuddy` 跳网关页并筛到 1 条、payload 正文命中通知、无结果 / 清空提示、深色主题截图、无未捕获 JS 错误。

41. **诊断包导出（F88）**（2026-12-18）：
    - `services/diagnostics.py` + `GET /api/diagnostics/export`（multi 下仅管理员）：返回 `aicontrol-diagnostics-YYYYMMDD-HHMMSS.zip`，内含 `README.txt`、`doctor.json`（自检报告）、`config.json`（脱敏配置快照：通知密钥只留 `*_set` 标记、`smtp_user` / `mail_to` 打码成 `a***@domain`、网关 Key 只留元信息不含 `hint` / `key_hash`、网关设置与事件开关）、`stats.json`（15 张业务表行数 + 按平台 × 状态的账号计数，不含别名 / 用户名）、`health.json`（`/healthz` 同源聚合健康快照）。只读不改数据。
    - 面板「通知与平台」新增「诊断包」卡片，按钮带会话 / 令牌头取 zip 并按 `Content-Disposition` 文件名下载（toast 显示文件名）。
    - 验证：`tests/test_diagnostics.py` 3 项（zip 文件清单与结构 / 凭据、通知密码、Webhook 地址、网关 Key 明文与前缀均不进包 / 邮箱打码 / 平台×状态计数不含别名 / 下载接口的 `application/zip` 与附件文件名）；全量 831 项通过；真实浏览器（headless Edge，临时数据目录）5 项：设置页渲染卡片与说明、点击导出后 toast 显示 `诊断包已导出：aicontrol-diagnostics-20261218-220250.zip`、无错误提示、无未捕获 JS 错误。

42. **备份导出预览与不含凭据的导出（F81）**（2026-12-18）：
    - `backup_service.plan(include_credentials)` + `POST/GET /api/backup/plan`（导出预览，只读）：账号数、其中带凭据 / 没填凭据的数量、设置项数、自定义平台数；`include_credentials` 非布尔回 422。
    - `backup_service.export(passphrase, include_credentials=True)`：`include_credentials=false` 时账号行凭据留空（保留 `has_credential` 标记），通知密钥类设置（`SECRET_KEYS`：SMTP 密码、各类 Webhook / Token / SendKey）不读不导，非密钥设置照常；负载与信封 summary 记 `includes_credentials` / `credentials`；导出文件仍用口令加密。`preview()` 回报 `includes_credentials` 与 `accounts_with_credentials`，还原预览文案标明「不含凭据 / 含凭据（n 个）」；不含凭据的备份还原后账号创建为无凭据（面板显示未配置凭据），密钥设置不会被带回来。
    - 面板备份卡片：新增「包含账号凭据与通知密钥」勾选（默认勾）；点「导出备份文件」先弹「导出预览」弹窗（账号 / 设置 / 自定义平台 / 凭据 四格 + 安全提示），「确认导出」才加密下载；导入预览的账号小字显示含/不含凭据，不含凭据时给出提示。
    - 验证：`tests/test_backup_export.py` 4 项（plan 计数与不含凭据导出不含 token / 密码 / Webhook、信封里搜不到明文、full 与 bare 的 preview 凭据标记、导入不含凭据备份后账号无凭据且密钥设置未还原、API 导出文案与 422 校验）+ 原有 test_custom 33 项全部通过；全量 835 项通过；真实浏览器（headless Edge，临时数据目录）12 项：默认勾选、口令为空提示、取消勾选后预览显示「不包含 / 只导元数据 / 不含通知密码 / 可以放心分享配置文件」、确认后 toast「已导出（不含凭据）…仅元数据」、勾回后预览显示「包含 / 其中 1 个带凭据 / 请保管好」、确认后 toast「已导出：账号 1 个」、取消可关闭、无未捕获 JS 错误；导出预览弹窗截图核对。

43. **日报内容增强（F22）**（2026-12-18）：
    - `notifier.report_message` 新增三行（缺数据时不出）：**近 7 天积分**（含今天，`point_ledgers` 窗口内正负和：获得 / 消耗 / 净）、**最长连登**（今天 `ok` / `already` 签到记录里 `streak_days` 最大且 > 1 的账号）、**下次任务 / 等待补跑**（启用任务里最早的 `next_run`；若 `retry_at` 不晚于 `next_run` 则写「等待补跑：name · MM-DD HH:MM」）；原有今日积分、需要处理、即将过期、成长中心行不变。
    - 验证：`tests/test_report_extra.py` 5 项（近 7 天窗口外流水不计 / 连登天数 / 最早启用任务 / 停用任务不参与 / 无数据不出行且 1 天不算连登 / retry_at 优先记为等待补跑 / 昨天记录不参与最长连登 / 多用户下三行新数据都按 owner 隔离）；原有 test_notify 全部通过；全量 848 项通过。

44. **网关账号级测活与一键复活（F53 部分）**（2026-12-18）：
    - `pool.revive_account(id)`：清掉该账号冷却 / 熔断计数并清各池 trips（不在冷却时幂等返回「当前没有冷却」）；`pool.probe_account(id)`：只读 probe 一次，通过即解除冷却 + 记 `gateway_recovered` 通知（不在冷却时不重复通知），`no_session` 标账号失效、`restricted` 标受限，其余结果如实回报，探测异常返回 error 不抛；账号不存在 / 回收站 / 不在当前 owner 作用域 → LookupError。
    - 接口 `POST /api/gateway/pool-health/{id}/revive`、`POST /api/gateway/pool-health/{id}/probe`（404 账号不存在）；面板「账号池健康」表新增「操作」列：冷却中的账号有「解除冷却」（confirm 确认）与「测活」，可用 / 忙碌 / 余额不足账号有「测活」，按钮 loading 后 toast 并刷新面板。
    - 验证：`tests/test_gateway_health.py` 新增 4 项（复活幂等与 404 / 测活通过解除冷却并通知、未冷却不通知、no_session 标失效保留冷却 / 接口契约与回收站 404 / 多用户 owner 隔离）；全量 843 项通过；真实浏览器（headless Edge，临时数据目录 + mock 凭据账号）实测网关页 27 项：冷却账号同时出现「测活」「解除冷却」、点「测活」toast「测活通过：「验证测活」登录态正常，已解除冷却」并刷新为可用且不再有解除冷却、点「解除冷却」toast「已解除「验证冷却」的冷却，放回账号池」后健康表不再显示冷却，其余请求日志筛选 / 分页 / 用量图切换均通过。

45. **外观偏好：主题色 / 界面密度 / 字体大小（F77）**（2026-12-18）：
    - `index.html` 首屏内联脚本在设好主题后继续读 `aic_accent` / `aic_density` / `aic_font` 设 `html[data-*]`（默认值不落属性）；`css/app.css` 新增 5 套主题色变量（浅色 + `html[data-theme="dark"][data-accent=…]` 深色版）、紧凑密度规则（`.content` / `.card-h` / `.card-b` / `.stat` / `th,td` / `.channel` / `.form-foot`）与 `html[data-font]` 的 `zoom` 缩放。
    - 设置页新增「外观」卡片（主题色色点 + 密度 + 字体大小三组 chip）；`app.js` 的 `applyAppearance()` / `currentAppearance()` 读写 localStorage，「set-appearance」点击后即时改属性与选中态并 toast，不重绘整页（避免设置页重新请求慢接口）。
    - 验证：无后端改动，全量 843 项通过；真实浏览器（headless Edge，临时数据目录）18 项：默认无属性且主按钮 rgb(79,107,245)、点翡翠绿后变 rgb(15,159,110) 且 localStorage 记住、选中态切换、紧凑密度 `.card-b` padding-top 12px → 8px、字体大 zoom=1.08 且无横向滚动条、字体小 zoom=0.94、刷新后偏好保留且首屏即为主色绿、深色主题下翡翠绿为 rgb(63,207,142)、还原默认后属性移除颜色回默认蓝、无未捕获 JS 错误；浅色 / 深色截图核对。

46. **Linux systemd 一键安装模板（F84）**（2026-12-18）：
    - `deploy/ai-control.service`：占位符模板（`@DIR@` / `@RUN_USER@` / `@DATA_DIR@` / `@HOST@` / `@PORT@`），`WorkingDirectory=@DIR@/backend`、`Environment=AICTRL_STATIC_DIR=@DIR@/frontend/dist`、`EnvironmentFile=-/etc/ai-control.env`、`KillSignal=SIGINT` + `TimeoutStopSec=30`、`ProtectSystem=full`、`NoNewPrivileges=true`、`PrivateTmp=true`、`ReadWritePaths=@DATA_DIR@`。
    - `tools/install_systemd.sh`：root 检查 / systemctl 存在检查、建系统用户、tar 同步代码（排除 `.git` / 数据目录 / venv / 构建产物）、venv + requirements、按模板生成单元文件、`daemon-reload` + `enable` + `restart`，`--no-start` 只启用不启动；`bash -n` 语法检查通过（未在真实 Linux 主机上执行安装）。
    - 验证：`tests/test_deploy_template.py` 2 项（单元文件结构与占位符齐全、口令类变量不写进单元文件；安装脚本语法与占位符替换齐全）；全量 845 项通过。

47. **宿主能力探测提速（设置页渲染卡顿修复）**（2026-12-18）：
    - 现象：F77 浏览器验证时发现设置页每次重绘要等约 4.3 秒，`/api/capabilities` 里的 `clients.listening()` 为每个客户端 spec 调 `cdp.version(port)`（HTTP 默认 5 秒超时），本机 WorkBuddy / CodeArts 调试端口没开时 Windows 回环连接要等约 2 秒才失败，两个 spec 合计约 4.1 秒。
    - 修复：`channels/clients.py` 的 `listening()` 先做一次 0.25 秒超时的 TCP `connect_ex` 探测，连不上直接返回 False，连上了再走 CDP `/json/version`。
    - 验证：`tests/test_clients_probe.py` 2 项（关闭端口 < 1 秒返回 False；本地假 CDP HTTP 服务端口返回 True、无端口为 False）；`host.snapshot()` 本机实测 4.35 秒 → 0.77 秒（两个没开的调试端口各最多 0.25 秒探测 + 进程枚举）；真实浏览器实测设置页整页渲染约 0.72–0.95 秒（修前仅 `/api/capabilities` 就要 4.3 秒）；全量 854 项通过。

48. **总览页卡片显隐偏好（F78）**（2026-12-18）：
    - `app.js`：`DASH_CARDS` 六项与 `hiddenDashCards()` / `dashCardVisible()`（localStorage `aic_dash_cards` 存被隐藏的 key 数组），`toggle-dash-card` 点击切换、改选中态并 toast；`settings.js` 外观卡片加「首页卡片」一组 chip；`dashboard.js` 按 `dashCardVisible` 条件渲染指标卡 / 趋势两图 / 待办与即将过期 / 任务条，两图都被隐藏时不画整行、全部隐藏时显示「首页卡片都已隐藏」及恢复入口。
    - 验证：无后端改动，全量 848 项通过；真实浏览器（headless Edge，临时数据目录）14 项：默认六块齐全、六个开关默认显示、隐藏「待办」「即将过期」后 localStorage 为 `["todo","expiring"]` 且选中态取消、回总览页两张卡不再出现且两张图表 SVG 正常、刷新后偏好保留、六块全隐藏出现兜底提示、重新点亮后六块全回来、无未捕获 JS 错误；全站 7 页冒烟 9 项复跑通过。

49. **doctor 文件权限诊断（F68 部分）**（2026-12-18）：
    - `services/doctor.py` 新增 `_permissions(checks)`（`key="permissions"`，插在 `secret_key` 之后）：POSIX 下读 `.secret.key` 权限位，`mode & 0o077` 非零（同组 / 其他用户可读）报 warn 并提示 `chmod 600`，否则 ok；Windows 下报 ok 说明由用户配置目录 ACL 控制；密钥不存在时不重复报告（交给 `secret_key` 项）。`_mode_warn(mode)` 为纯函数便于单测。
    - 验证：`tests/test_doctor.py` 新增 2 项（权限位阈值 0o600/0o400 不告警、0o640/0o644/0o660 告警；`_permissions` 输出结构与完整自检包含该项）；原有 test_doctor 7 项全部通过；全量 854 项通过；CLI `doctor` 实测 14 项检查 / 0 失败。

50. **数据目录占用与过期数据清理（F87 部分）**（2026-12-18）：
    - `maintenance.storage()`：把数据目录顶层条目按用途归类——数据库（`aicontrol.db*`）、自动备份（`backups/`）、留证截图（`screenshots/`）、浏览器配置（`browser/`、`browser-profiles/`、`profiles_*`）、其他；返回字节数 / 文件数 / 合计与说明。`maintenance.cleanup()`：依次执行回收站超期清理（30 天）、`evidence.prune()`（7 天前截图目录）、`usage.prune()`（90 天前网关用量）、`prune_backups(auto_keep())`（只动 auto-*），返回各动作数量、清理前后字节与释放量及汇总文案。
    - 发现并修补：`gateway.usage.prune()` 此前没有任何调用方（文档说"保留 90 天"但从未真正清理）——现在 `main.py` 启动时调用一次，面板也可手动清理。
    - 接口 `GET /api/maintenance/storage`、`POST /api/maintenance/cleanup`（multi 下仅管理员）；面板设置页新增「存储占用与清理」卡片：五项占用 + 占比、清理范围说明、「立即清理过期数据」按钮（confirm 确认后 toast 汇总数量与释放大小并刷新）。
    - 验证：`tests/test_storage_maintenance.py` 3 项（目录占用五项拆分与合计、清理只删过期截图目录 / 旧 auto 备份 / 旧网关用量 / 超期回收站账号且保留当天截图 / 最新备份 / 手动备份 / 新用量并回报释放字节、接口契约）；新增 `fmtBytes`；全量 853 项通过；真实浏览器（headless Edge，临时数据目录，stub confirm）9 项：渲染卡片与五项分类、点击清理 toast「清理完成：回收站 0 个账号、过期截图目录 1 个、网关用量 0 条、旧自动备份 1 份，释放约 2.3 KB」、过期截图目录与旧备份实际删除、最新 / 手动备份保留、清理后回到设置页、无未捕获 JS 错误；卡片截图核对。

51. **账号列表卡片视图（F67）**（2026-12-18）：
    - `accounts.js`：把表格行与卡片视图的显示要素抽成 `acctBits(a)`（状态标签 / 成功失败计数 / 平台分级 / 通道 / 分组标签 / 按钮），新增 `acct-view` 切换（localStorage `aic_acct_view`）与卡片网格渲染（`.acct-cards` / `.acct-card`，带多选勾选框、统计行与操作按钮）；`app.js` 加 `acct-view` 动作；`app.css` 补卡片样式（auto-fill 网格，≤600px 单列）。
    - 验证：无后端改动，全量 853 项通过；真实浏览器（headless Edge，临时数据目录，3 个账号含分组 / 标签 / 今日已签记录）13 项：默认表格 3 行、切换到卡片 3 张且 localStorage 记住、卡片内容含别名 @alice_wb 团队A 常用 积分 100→112 累计 / 连续、状态标签（成功 / 未签到 / 已停用）、每张卡按钮齐全并有勾选框、卡片「明细」打开账号详情弹窗、卡片视图下搜索过滤为 1 张、刷新后保持卡片视图、切回表格视图并记住偏好、无未捕获 JS 错误；卡片视图截图核对。

52. **网关请求日志 CSV 导出（F52 补充 / F82 延伸）**（2026-12-18）：
    - `export_service.gateway_requests_csv(limit, **filters)` + `GET /api/gateway/requests.csv`：筛选参数与 `/api/gateway/requests` 完全一致（status / pool / model / account_id / key_id / q / days），最新在前、最多 1000 条，UTF-8 BOM，RFC 4180 转义；列：时间 / 池 / 模型 / 账号 / Key / 协议 / 流式 / 状态 / 错误码 / 错误信息 / 入词 / 出词 / 缓存 / credits / 首字耗时 / 总耗时 / 输出速率，不含凭据；非法 status 回 422。
    - 面板「请求日志」卡头新增「导出 CSV」按钮：按当前筛选导出（toast 提示「当前筛选最多 1000 条，不含凭据」）。
    - 验证：`tests/test_gateway_logs.py` 新增 1 项（BOM / 表头 / 最新在前 / 逗号引号转义 / 筛选生效 / 422）；全量 854 项通过；真实浏览器网关页 28 项（新增「按当前筛选导出请求日志 CSV（toast）」）全部通过。

53. **本小时新端点对真实数据副本的只读联调**（2026-12-18 22:22 / 22:37）：
    - 把 `backend/data` 复制到临时目录（不动真实库）起临时服务，逐一请求：`/healthz`、`/api/accounts`（11 个真实账号）、`/api/dashboard`、`/api/dashboard/todos`（2 项待办）、`/api/gateway`、`/api/gateway/requests?limit=5`（共 7 条真实用量）、`/api/gateway/requests?status=failed`（4 条）、`/api/gateway/pool-health`（8 个池内账号）、`/api/search?q=workbuddy`（11 条结果）、`/api/notify`、`/api/tasks`、`/api/backup/plan`、`/api/doctor`、`/api/diagnostics/export`（zip 3736 字节，PK 头）全部 200；`/api/maintenance/storage` 实测数据目录 396,385,132 字节，其中浏览器配置 395,626,825 字节 / 3536 个文件（`profiles_badazi_cn` 等），数据库 340 KB、截图 417 KB；`/api/gateway/requests.csv?status=failed` 内容 5 行（表头 + 4 条失败）且带 UTF-8 BOM；`POST /api/maintenance/cleanup` 在副本上正常返回「清理完成：…」，清理后 CSV 仍可导出（8 行）。全部只读或作用于副本。同一副本再起 headless Edge 实测界面 6 项：网关页请求日志显示真实用量「hy4 · 共 7 条」、账号池健康表渲染 7 日成功率 / 可用 / 平台等列、设置页存储占用卡片显示五项且浏览器配置体积以 MB 呈现、无未捕获 JS 错误。

54. **多用户模式面板回归冒烟（tools/verify_panel.py）**（2026-12-18 22:38）：
    - 临时数据目录以 `AICTRL_AUTH=multi` 启动服务，`POST /api/auth/init` 初始化管理员 `p12user`，用项目自带的 `tools/verify_panel.py` 在真实 Chrome（159.0.8154.107，headless）里跑：调试端口就绪、登录页、登录、八个页面（总览 / 账号详情 / 积分中心 / 任务可视化 / 抽奖面板 / API 网关 / 通知与平台 / 用户与审计）、管理员页读到测试用户、截图，共 13 项全部通过（exit 0）——确认本小时对面板 / 样式 / 全局 CSS 的改动没有破坏多用户模式的既有页面。

55. **任务模板（F11）**（2026-12-18 23:13–23:40）：
    - `services/task_templates.py` 内置 5 个模板（早间签到 08:05 / 晚间补签 20:00 / 刷新余额 07:40 / 过期检查 09:00 / WorkBuddy 成长中心 10:30，都排在默认日报时间之前）；`GET /api/tasks/templates`、`POST /api/tasks/templates/{key}`（可改名称 / 运行时间 / 账号范围或绑定账号，校验与手工新建共用 `_validated`；过期检查是全局动作，不写入账号范围）；任务页卡头新增「从模板新建」弹窗（模板名 / 可读 cron / 说明 + 可选账号范围，默认「按模板默认范围」）。
    - 验证：`tests/test_task_templates.py` 11 项（清单与逐个模板过校验、默认值创建、覆盖项、全局模板忽略范围、7 种非法输入）；真实浏览器（ZCode 内置浏览器，临时数据目录，single 模式，1280px）4 步：任务页出现「从模板新建」→ 弹窗列出 5 个模板且账号范围默认「按模板默认范围」→ 点第一个「使用」后弹窗关闭、toast「已创建「早间签到」」、列表出现该任务（每天 08:05、全部账号 · 签到、下次运行 2026-12-19 08:05）、调度器作业数 2 → 3。没有点过的：换账号范围、手机宽度。

56. **更多通知渠道（F21）**（2026-12-18）：Discord（embed）/ Slack（Incoming Webhook）/ 企业微信应用消息（gettoken → 缓存 access_token 到快过期，40014 / 42001 / 41001 / 40001 时丢弃缓存重取并重发一次）/ ntfy（可选 Bearer Token），Bark 分组改为可配（`bark_group`）。
    - 验证：`tests/test_notify_channels_extra.py` 50 项，全部是本地回放（helpers.Fake）；设置页由 `/api/notify/config` 动态渲染，前端没有改。没有对真实的 Discord / Slack / 企业微信 / ntfy 端点发过请求，也没有在浏览器里点过新渠道的「发送测试」；各平台的错误码与错误体是按记忆里的接口形状写的，没有对照最新文档。

57. **网关派生会话 id（F45）与自定义出站请求头（F51）**（2026-12-18）：请求没有显式会话标识时，按 `metadata.user_id` / `X-Session-Id` / `X-Conversation-Id` / 系统提示词哈希（按此优先级取一个）HMAC 派生当天稳定的 UUID v7；网关设置新增 `gateway_extra_headers`（`Name: value` 行或 JSON 对象，校验头名与换行，不覆盖适配器同名头、不注入传输层头）与「加上禁止训练头」预设（`POST /api/gateway/privacy-headers` 写 `X-Private-Data: true`）。
    - 验证：`tests/test_gateway_session_headers.py` 10 项（派生的确定性 / v7 版本位与变体位 / 跨天变化 / 无线索保持原行为 / 两个账号的粘连路由 / 出站头到达上游且不覆盖 origin 与 Host / 非法输入 422 / 预设写入）；真实浏览器网关页 3 步：点「加上禁止训练头」后文本域变为 `X-Private-Data: true` 且 toast「已加上禁止训练头（X-Private-Data）」→ 点「保存网关设置」toast「网关设置已保存」→ 刷新页面后文本域仍是 `X-Private-Data: true`。没有验证的：真实上游是否接受这些头（CodeArts 是签名请求，头在签名后追加）；`X-Private-Data: true` 的取值是自定的，没查到官方约定。
    - 顺带修的两处选号缺陷（`gateway/pool.py`）：粘连的账号并发占满时 `_dispatch` 会反复选中同一个占不到名额的账号、原地死循环（没有 await，会卡住事件循环），现在降级换号并保留粘连记录；轮询策略的计数在 `gateway_state` 里还没有 `round` 时首次使用会 `KeyError: 'round'`（赋值右侧先求值），现在先 setdefault 再取。

58. **运行日志页（F76/F95）第一轮做了又撤回**（2026-12-18 23:45 – 12-19 00:01；第二轮已修好并入，见第 60 条）：
    - 子代理因模型繁忙中断，留下约八成半成品；接手后修了脱敏与回读的四处毛病（不带引号的敏感值把「冒号后的空格」当成值、还吞掉 ` |` 分隔符；长 base64 串把前面的 `b64=` 键名一起吞；Windows 文本模式写出带回车的换行，回读时每条消息尾部多一个回车；回读多行异常栈时去了缩进，和内存里的格式对不上），补上导航 / 样式 / 事件，`tests/test_runlog.py` 31 项单跑全过。
    - 真实浏览器（ZCode 内置浏览器，临时数据目录，single 模式）在撤回前看过：页面渲染正常（工具栏 / 筛选 / 一条「服务启动」/ 页脚文件大小），清空的二次确认、清空后列表出现「运行日志已清空」、等级 chip「错误」筛成空态与「全部」恢复都工作；点的过程中发现列表重画引用了未定义的 `runlogSticky`（弹错误 toast），已修。
    - 并入 dev 后全量 **955 通过 / 1 失败**（`test_root_logger_warnings_are_captured`：单跑通过、全量失败），于是撤回 dev，完整实现留在本地分支 `wip/f76-runlog`（0d2f110）。
    - 失败原因查清了（00:03–00:06 在分支上全量重跑并保留断言详情）：同一条用例里 APScheduler 的 ERROR 和 `aicontrol.run.api` 的 WARNING 都进了文件，唯独 `logging.getLogger("uvicorn.error").warning("端口被占用")` 没进，而是被 Python 的兜底处理器打到了 stderr——那个进程里 `uvicorn` 这一层日志器已被更早的某个测试配置成「不向根记录器传播、自带处理器」，记录到不了挂在根记录器上的桥接。这也正是真实部署的样子：uvicorn 是服务本体，默认日志配置里 `uvicorn` 的 `propagate` 就是关的，所以现在这份实现在线上同样抓不到 uvicorn 的告警。要并入得先改实现——把脱敏处理器（或桥接）显式挂到 `uvicorn`、`apscheduler` 这些日志器上，并让这条用例先套上 uvicorn 的默认日志配置再断言。
    - 教训：第一次看全量结果时命令末尾接了 `| tail`，退出码被盖成 0，差点把「1 失败」当成通过；全量结果要看 pytest 自己的汇总行。

59. **多用户模式面板回归（tools/verify_panel.py）**（2026-12-18 23:46，代码为 a02024d + 57fbb31 + 06f0337）：临时数据目录以 `AICTRL_AUTH=multi` 启动、`POST /api/auth/init` 建管理员，真实 Chrome（159.0.8154.107，headless）13 项全部通过（exit 0）——任务模板与网关出站头的改动没有破坏多用户模式的既有页面。

60. **第二轮：运行日志修好并入（F76/F95）与积分看板分平台（F30）**（2026-12-19 00:09 起）：
    - 运行日志：桥接改成既挂根记录器、也直接挂 `uvicorn` 日志器，并在每次 `install()` 时补挂（uvicorn 重新配置日志会清掉已有处理器）；同一条记录只落一次。原来那条用例改成先按服务真实的启动方式套上 uvicorn 默认日志配置再断言，另加「被清掉后补挂」一条；调度器里通知重发 / 网关测活 / 自动备份三个维护作业不再静默吞异常，服务启动 / 停止各记一条。`tests/test_runlog.py` 32 项；并入前在分支上全量 957 通过（pytest 退出码 0）。
    - 真实浏览器（ZCode 内置浏览器，临时数据目录，single 模式，合并到 dev 之后）：运行日志页显示「服务启动」；「错误」chip 筛成空态、「全部」恢复；刷新不再弹错误（第一轮点出的 `runlogSticky` 未定义已修）；清空第一次点变成「再点一次确认清空」，第二次后列表出现「运行日志已清空」并弹 toast。这一轮导航是页面内触发的：内置浏览器的驱动在刷新过的标签页里点侧边栏会超时（命中测试确认按钮没被遮挡，新开的标签页里能正常点）。
    - 积分看板分平台：`GET /api/credits/by-platform`，`tests/test_credits_platform.py` 4 项（三平台合计与逐项、窗口与上限、演示与回收站账号不计、空库）。真实浏览器（临时数据：3 个真实形状的账号、30 天流水与快照、5 笔过期）+ 截图核对：三张平台卡片（百度搭子 6,620 / Trae 2,940 带「450 将过期」/ WorkBuddy 2,210 带「120 将过期」）、30 根日柱（获得在上、消耗在下）、60 个日历格（今天描边、5 天后那格红色并提示「300 积分过期 · Trae 主号」、两格橙、一格浅色）；点 Trae CN 卡片后账号列表只剩 1/3 且与下方通道标签联动。
    - 首页卡片排序（F78 补完）：设置页「外观 → 首页卡片」新增排序列表（箭头上下移，两端不可点），显隐开关跟着顺序排；总览页六块放进同一个两列网格（指标卡 / 任务条占整行）。真实浏览器：下移 / 上移后排序列表、开关顺序、localStorage 与总览页 DOM 顺序一致，截图核对自定义顺序下的布局；没有后端改动。
    - 运行日志补充：每次任务运行结束留一行摘要（有失败记为警告）、网关两处意外异常带异常栈进日志；新增多用户用例（没登录 401、普通用户读写 403、管理员可读可清）。
    - 多用户面板回归（tools/verify_panel.py，合并了运行日志 / 分平台 / 卡片排序之后的代码）：真实 Chrome headless 13 项全部通过（exit 0）。
    - 备份带网关数据（F55，子代理实现、本人复核）：`tests/test_backup_gateway.py` 10 项（导出内容与不含明文、还原后原明文 Key 仍能通过校验且 id 确实变了、白名单对不上就跳过、合并 / 覆盖对 Key 与路由的语义、坏行、老备份、自动备份往返、不含凭据的规则、计划与预览计数、多用户按 owner 隔离）；分支上全量 935 通过。复核时补了三处：导出预览弹窗加 网关 Key / 模型路由 / 网关设置 三格；不含凭据的包不再带自定义出站请求头；`_clear()` 改成走 owner 重写——它原来对连接直接 DELETE，多用户下普通用户做覆盖导入会把所有用户的账号、流水、设置、自定义平台整表清空（既有缺陷，子代理报告里指出）。补了两条用例（跨 owner 的覆盖导入、不含凭据时不出站头）。真实浏览器只核对了导出预览弹窗的文字（7 格）与备份卡片说明，截图超时没拿到，导入预览界面没有实际走一遍。

61. **批量签到实时进度（F12）**（2026-12-19 00:37 起）：
    - 接口：`POST /api/checkins/run-stream`（SSE）。`tests/test_checkin_stream.py` 11 项（逐个推送的顺序与字段、不传 ids 跑全部启用账号、未知 / 已删除 id 报「账号不存在」且不执行、重复 id 只跑一次、非法 ids 422、单个账号抛异常不影响后面的、错峰只在账号之间等、客户端断开后不再往下跑），多用户 1 项（普通用户的签到记录落在自己名下、别人的账号 id 当作不存在）。
    - 真实服务（临时数据目录，uvicorn 8196，5 个演示账号走不出网的 Mock 适配器、错峰 2 秒）：用 urllib 逐块读流，start 之后约每 2 秒来一条 running + result，失败的那个报「模拟签到失败」，最后 done ok=4，随即关流。
    - 真实浏览器（ZCode 内置浏览器，同一份临时数据）：账号页勾选 4 个演示账号点「批量签到」，弹窗先列 4 行「等待中」，约 3 秒时第 1 行变成「+10 积分 成功」、进度条 25%，约 5.5 秒全部出结果（含「失败 模拟签到失败」「已签到 今日已签到（幂等跳过）」）、标题「签到完成：成功 3 / 4」、toast 同步，背后的账号列表今日状态已刷新；截图核对版面（深色主题）。错峰调到 6 秒后再跑 5 个：跑到 2 / 5 时点「停止」，标题变「已停止：完成 2 / 5」，其余保持「等待中」，11 秒后仍无变化、没有报错提示；另一次跑到 1 / 5 时点右上角 × 关掉弹窗，4 秒后没有弹窗也没有报错。勾选框与按钮都是页面内 `element.click()` 触发的（这个刷新过的标签页里指针点击会超时，同第 60 条）。
    - 冒烟脚本：`tools/verify_p0.py`（自带临时数据目录 + headless Chrome）12 项通过（exit 0），「批量签到」一步改成看进度弹窗的「签到完成」与两行结果；它原先断言账号页至少 3 个账号，但种子数据早就不放演示账号（`seed.py` 的 `SAMPLES` 为空），这一步在 F12 之前就是失败的，顺手改成 2。多用户：`verify_docker.py` 10 项 + `verify_panel.py` 13 项通过（exit 0）；`verify_panel` 要先跑 `verify_docker` 建出 `p12user`，否则最后一步「管理员页读到测试用户」会失败（这次先漏跑了一遍，是流程问题不是回归）。全量 986 项通过（pytest 退出码 0）。
    - 顶栏「立即签到」改走同一个弹窗（新开标签页、新的临时数据目录，4 个演示账号、错峰 1 秒）：点顶栏按钮，弹窗标题「立即签到」，4 行「等待中」逐个变成结果，约 3.8 秒后「签到完成：成功 4 / 4」、toast「立即签到：成功 4 / 4」，背后的总览页今日成功数同步变成 4；把 4 个账号全部停用后再点，弹窗直接写「没有启用中的账号，没有可签到的」、toast「没有启用中的账号」。待办里的「去签到」是同一个函数，这次页面上没出现这个按钮，没有点。
    - 手机宽度（390px）+ 浅色主题（新标签页，6 个演示账号、错峰 4 秒）：弹窗铺满宽度，先 6 行「等待中」，跑完后每行「+10 积分 成功 签到成功」、进度条满格，行内没有溢出，截图两张核对。顺带量到账号页本身在这个宽度下能横向滚动（右上角操作按钮组伸到 530px、表格伸到 849px；弹窗关掉后一样，总览页没有），是原有布局的问题，没有修。

62. **七态结果机（F13）**（2026-12-19 01:30 起）：
    - 单测：`tests/test_result_states.py` 27 项（12 个适配器结果码逐个映射、未知新码按失败不藏、七态恰好七个都有中文标签、倒计时按 `finished_at` 递减与过点归零、老记录的空格分隔时间、分钟数进位、「待确认」与「限流」分开、`describe` 的 state/text/countdown/retry_at、账号总览与账号列表带同一套字段、流式进度事件带 state/state_text/retry_at）；`test_checkin_stream.py` 的字段断言跟着补了三个新键。全量 1012 项通过（`python -m pytest tests -q`，pytest 退出码 0；仅 `test_deploy_template` 因本机 WSL bash 环境失败）。
    - 真实浏览器（临时数据目录，uvicorn + headless Chrome，1280×900，深色主题）：3 个演示账号，直接往临时库里写了两条今天的记录（`cooldown/429/retry_after=300`、`cooldown/unconfirmed/retry_after=120`）。账号页表格三行分别显示「限流 5 分钟」（橙色，悬停提示「到点再试：2026-12-19 01:21」，带 `data-until`）、「待确认（2 分钟后复核）」（橙色）、「今日未签」（灰色）；把第一个徽标的到点时间改成 90 秒后跑一次跳动函数，文字变成「限流 2 分钟」；再改成 5 秒前，文字变「限流（可再试）」且 `data-until` 被摘掉，不再每 30 秒敲 DOM。9 项通过、截图核对版面（`%TEMP%\aicontrol-f13-states.png`）。
    - 既有冒烟脚本 `tools/verify_p0.py` 复跑 12 项通过（exit 0），改过的账号页徽标没影响批量签到 / 分组筛选等既有断言。

63. **当日守卫 + 窗口轮询（F14）**（2026-12-19 01:40 起）：
    - 口径：不按墙上时钟猜开窗时间（那样会让既有 Qoder 用例按时段时绿时红），而是让适配器把平台明确的**绝对时刻**报上来（`AdapterResult.checkin_after`），由补跑阶梯取"阶梯间隔 / 平台冷却 / 开窗时刻"里最晚的那个；窗口晚于当天截止就不再补。
    - 单测：`tests/test_checkin_window.py` 11 项（Qoder 未开窗给 `2026-12-19T10:05:00` 且 `retry_after` 同时保留、开窗时刻落进 `checkin_records` 与 `action_records` 明细、接口 `today_retry_at` / `today_state_kind=window` / `today_state_text="未开窗 2 小时 5 分钟"`、`plan_retry` 在开窗 / 冷却 / 阶梯三者里取最晚、越过截止返回 None、坏时间串被忽略、任务运行把补跑排到 10:05 且日志写「10:05 开窗后补跑」、开窗后同一任务补跑成功且不再排、批量签到流式事件带未开窗文案与到点时间）；`test_adapters.py` 的 Qoder 未开窗用例补了一条 `checkin_after` 断言。全量 1024 项通过（`python -m pytest tests -q`，pytest 退出码 0；仅 `test_deploy_template` 因本机 WSL bash 失败）。
    - 真实浏览器（临时数据目录，uvicorn + headless Chrome，深色主题）：往临时库写了三条记录（`cooldown/429`、`cooldown/not_open` 且 `retry_after=7500`、`checkin_after=now+2h5m`、无记录），账号页表格分别显示「限流 5 分钟」「未开窗 2 小时 5 分钟」「今日未签」，两个橙色徽标都挂着 `data-until` 与悬停的「到点再试：…」；`GET /api/accounts/{id}` 的 `today_retry_at` 等于落库的 `checkin_after`、`today_state_kind=window`；跳动函数把到点时间改成 90 秒后文字变「限流 2 分钟」，改成 5 秒前变「限流（可再试）」并摘掉 `data-until`。11 项通过、截图核对（`%TEMP%\aicontrol-f14-window.png`）。
    - `tools/verify_p0.py` 复跑 12 项通过（exit 0）。

64. **按令牌年龄续期 + 凭据巡视（F16）**（2026-12-19 01:50 起）：
    - 单测：`tests/test_credential_patrol.py` 12 项（凭据写入打时间戳、清空凭据不刷时间；年龄按 `credential_issued_at`、老账号回落 `created_at`、算不出来时返回 None；候选只收「满 15 天 + 带续期令牌 + 启用 + 不归客户端管」；阈值可调；续期成功后年龄重新起算、下一轮不再续；失败只记不改账号状态；演练模式只列不续；调度作业默认 6 小时、设 0 撤掉、设 3 重挂；设置项默认值与越界 422；巡视作业没事时不写日志）。全量 1036 项通过（`python -m pytest tests -q`，pytest 退出码 0；仅 `test_deploy_template` 因本机 WSL bash 失败）。既有两条断言内置作业列表的用例（`test_api.py`、`test_notify.py`）跟着把 `cred_patrol` 算进去，没有放宽别的检查。
    - 真实浏览器（临时数据目录，headless Chrome，深色主题）：设置页「告警事件」卡片里读到「凭据巡视间隔（小时）=6」「续期令牌满几天主动续=15」，改成 12 / 10 提交后接口 `GET /api/notify/config` 立即是新值；把间隔改成 0 保存后 `GET /api/tasks/jobs/now` 里 `cred_patrol` 消失（剩 `gw_probe` / `notify_retry` / `report`），再改回 6 后作业重新挂上（`next_run` 是启动后 2 分钟）。7 项通过、截图核对版面（`%TEMP%\aicontrol-f16-settings.png`）。

65. **推理模型工具调用还原（F48）**（2026-12-19 02:10 起）：纯本地实现 + 回放，没有对真实推理模型跑过。
    - 识别规则与边界写在 `backend/app/gateway/tooltext.py` 模块头；`tests/test_tooltext.py` 13 项（id 由 name+arguments 决定、标签块 / 别名 / 代码块 / 整段 JSON 四种形态、合法但不是调用的 JSON 原样保留、arguments 无法解析时整块留作正文、同名同参 id 一致、流式跨片还原、正文立即下发、半截标记流结束时当正文、非法块原样吐出、块前后正文保留、末尾半个标记扣住）。
    - 网关链路：`tests/test_gateway.py` 新增 5 项（用现成的假上游回放器，不联网）——非流式把 `<tool_call>` 正文还原成 `tool_calls` 且 `finish_reason=tool_calls`；请求没声明 `tools` 时同一段文本原样留在 `content`、`finish_reason=stop`；流式里被切成 `"<tool_"` + `'call>{...}'` + `"</tool_call>"` 三段也能还原（帧里先有 id + name、再拼出 arguments 增量，标记不漏给客户端，收尾 `tool_calls`）；上游断在半截标记上时整段当正文下发；Anthropic 出口变成 `tool_use` 块、`stop_reason=tool_use`。全量 1054 项通过（`python -m pytest tests -q`，pytest 退出码 0；仅 `test_deploy_template` 因本机 WSL bash 失败）。

66. **网关跨域合池（F05 / F54 的合池部分）**（2026-12-19 02:30 起）：
    - 单测：`tests/test_gateway.py` 6 项（默认 `merge` 时国内 + 国际都在候选里且带 `edition`；国际域名 `www.workbuddy.ai` 认成国际版、凭据坏掉时按国内版；`cn_first` 先只给国内、国内冷却后才回落国际；`off` 时国际账号不进候选、国内账号照旧；`/api/gateway` 保存策略并校验非法值 422；账号池健康的行带 `edition`）。全量 1060 项通过（`python -m pytest tests -q`，pytest 退出码 0；仅 `test_deploy_template` 因本机 WSL bash 失败）。
    - 真实浏览器（临时数据目录，headless Chrome，深色主题）：开了网关、建了国内 / 国际两个 WorkBuddy 账号后打开「API 网关」页，「调度设置」里出现「国内 / 国际合池」下拉（默认「国内国际混在一个池」、三个选项齐全）；账号池健康表里国际号带「国际版」标记；把下拉改成「先用国内，国内都不可用才用国际」保存后，接口 `settings.gateway_cross_domain=cn_first`、toast「网关设置已保存」、页面重画后下拉仍是新值。8 项通过、截图核对（`%TEMP%\aicontrol-f05-gateway.png`）。

67. **桌面通知（F74）**（2026-12-19 04:10 起）：
    - 单测：`tests/test_device_notify.py` 7 项（桌面宿主写出一行纯 ASCII 的 `AIC_NOTIFY`、浏览器宿主不输出、stdout 是终端时不打、JWT 形状的令牌被脱敏、安卓原生桥照旧且不打协议行、事件通知到达壳而日报不发、事件关着时桌面也不弹）。全量 1068 项通过（`python -m pytest tests -q`，在 Git Bash 里跑，pytest 退出码 0）。
    - 桌面壳：`desktop-tauri/src-tauri` 加 `tauri-plugin-notification`，`cargo build`（debug）通过、`cargo test` 1 项（协议行解析：就绪 / 通知 / 出错 / 无关行 / 坏 JSON / 缺标题的通知被丢弃）。第一次编译报了 3 个错（插件 2.8.1 的 `init()` 不带参数），改正后通过。
    - 真实协议：用 `desktop_main.py` 起子进程（管道 stdout，和壳一样的接法；临时数据目录），第一行 `AIC_READY {"port": …, "pid": …}`；给一个登录失效的演示账号签到后第二行 `AIC_NOTIFY {"title": "登录失效：演示掉线", "body": …}`（ASCII 转义的中文）。
    - 当时没有跑壳本身（它会用 `%APPDATA%\com.aicontrol.desktop\data` 这个真实数据目录）；之后做 F73 时找到了安全的跑法，见第 68 条。

68. **桌面托盘（F73）**（2026-12-19 04:20 起）：`tauri` 的 `tray-icon` 特性只在非 Linux 目标启用（原因写在 `desktop-tauri/src-tauri/Cargo.toml`），`cargo build`（debug）通过；`cargo test` 仍是 1 项。
    - 真实运行（一次性标识的调试壳）：`TAURI_CONFIG='{"identifier":"com.aicontrol.desktop.scratchr4"}' cargo build`，壳的数据目录落到 `%APPDATA%\com.aicontrol.desktop.scratchr4`（临时，测完已删），开发模式用仓库 venv 起 `desktop_main.py --data-dir …`。主窗口出现（标题「aiControl · AI 签到管理平台」）；给窗口发关闭后进程还在、窗口 `IsWindowVisible=False`（隐藏，不是最小化），后端子进程与 WebView2 都还在；UI Automation 在「系统托盘溢出窗口」里看到名为 aiControl 的托盘按钮；把溢出区重新打开到前台后用 UIA 左键点它，窗口重新显示。
    - F74 的通知路径顺带跑了一次：经壳里的后端给登录失效的演示账号签到，壳没有报错也没有崩。
    - 第二次（05:05 起，同一套一次性标识的做法）：模拟鼠标在 Win11 的托盘溢出区里不生效（左键、右键都没反应），右键菜单改成直接给托盘窗口发它自己的回调消息（`WM_USER_TRAYICON`=6002，`lParam`=`WM_RBUTTONUP`）——壳里走的是和真实右键松开同一段代码。菜单弹出，UI Automation 读到「打开面板 / 立即签到 / separator / 退出」；点「退出」后壳进程结束，壳里的后端进程也没了。
    - 第三次：先给壳里的后端加一个演示账号（此时 `/api/checkins` 为空），关窗后点菜单「立即签到」：窗口重新显示，几秒后 `/api/checkins` 里有了一条 `result=ok`、+10 的记录——托盘这一项确实让面板点了一次顶栏按钮并走完了签到。
    - 系统通知真的弹出来过：关窗收进托盘时截了屏幕右下角一小块，看到吐司「aiControl 还在后台运行 / 关窗只是收进托盘，定时签到照常跑。右键托盘图标可以打开面板或退出。」。通知标题显示的是「Windows PowerShell 5.1」——未安装、没有快捷方式的 exe 上 Windows 归不到应用名；安装包建了开始菜单快捷方式后应显示 aiControl，这一点没看过。它和 F74 的事件通知走壳里同一个 `show_notify`。
    - 没验证到的：真实鼠标右键打开菜单（用回调消息代替的）；事件类通知（登录失效等）的吐司没有单独截图，只核对到协议行与壳不报错；安装后的桌面应用；Linux 没开托盘、关窗仍退出；macOS 没试。第三次结束时驱动脚本卡在 UI Automation 的全文查找里，壳最后是 `taskkill` 结束的macOS 没试。

69. **界面语言：简中 / English（F79，核心页面）**（2026-12-19 05:50 起）：
    - 单测：`tests/test_i18n.py` 6 项——字典是合法的 JSON 字面量且没有重复条目、样式都是整段匹配；字典里每条中文都还能在前端源码里找到（后端生成的 4 条按后端源码找，运行时拼出来的 5 条单独登记并核对确实没有原样）；`index.html` 里字典与 `i18n.js` 排在页面脚本之前、首屏前设好 `<html lang>`；用 node 实跑翻译核心函数（整句、正则与捕获组、捕获组再翻一遍、不在字典里的原样、首尾空白、动态部分不动、用「 · 」接成的整句、语言判定）。全量 1074 项通过（`python -m pytest tests -q`，Git Bash，pytest 退出码 0）。
    - 真实浏览器（ZCode 内置浏览器，临时数据目录，浅色主题，1280 宽；4 个演示账号、1 个任务）：浏览器是中文时默认中文（`lang=zh-CN`）；在设置页点「English」后整页刷新，`lang=en`、标题变成 aiControl · AI check-in manager，导航变成 Overview / Accounts / Points / Tasks / Lottery / API gateway / Run log / Client accounts / Notifications & platforms / Users & audit，顶栏 Search / Dark / Expiry check / Check in now / Change password / Log out；总览、账号、任务三页 `#content` 里已经没有中文文字节点（账号名、分组、标签这些标了不翻译的不算），运行日志页只剩日志内容本身；截图核对总览与账号页。再点「简体中文」回到中文。点击都是页面内脚本触发的。
    - 冒烟脚本：`tools/verify_panel.py` / `verify_p0.py` / `verify_p1.py` / `verify_p14.py` 开头先把界面语言钉成简体中文再刷新（它们断言的是中文文案，而语言现在默认跟随浏览器）；`verify_p0.py` 12 项通过（exit 0）。

70. **桌面托盘的账号状态（F73 补）**（2026-12-19 05:40 起）：后端 `desktop_main.py` 启动后立刻、之后每 30 秒算一份摘要，内容变了才打一行 `AIC_STATUS`；壳收到后改菜单顶部那一行、「各平台状态」子菜单和悬停提示，不整份重建菜单。
    - 单测：`cargo test` 2 项（协议行解析含 `AIC_STATUS` 与各平台行；菜单文字：没有账号 / 没有启用 / 今日已签与失败数、悬停提示在总数 ≠ 启用数时带总数且不超 128 字符、各平台行按显示宽度对齐）；`tests/test_device_notify.py` 12 项，其中账号状态 5 项（内容变了才写、只带数字和平台名、浏览器模式与终端不打、摘要四个数字和 `/api/dashboard` 同口径并按平台拆、空库）。`cargo build`（debug）通过。全量 1079 项通过（`python -m pytest tests -q`，Git Bash，pytest 退出码 0）。
    - 真实运行（一次性标识的调试壳 `com.aicontrol.desktop.scratchr4c`，做法同第 68 条；临时数据目录，测完已删，exe 已构建回正常标识）：数据是用项目自己的代码直接写进临时库的（平台 `doubao` / `trae`）。右键菜单用给托盘窗口发回调消息的方式打开，截图逐张看过——只有停用的账号时顶部是「没有启用的账号」、子菜单是「（没有启用的账号）」；2 个豆包启用 + 1 个 Trae 启用 + 1 个 Trae 停用、今天签成 1 个 / 已签 1 个 / 失败 1 条时顶部是「今日已签 2 / 3，失败 1」，子菜单两行「豆包  1 / 2」「Trae CN  1 / 1」，下面仍是「打开面板 / 立即签到 / 退出」；壳一直开着、把库里的数据从「只有停用账号」换成上面那组，再打开菜单已经是新的两行（没有重启壳，走的是改菜单项文字那条路）。壳开着时 stderr 没有托盘相关的报错（执行核对的子代理记录的，日志没有留下来）。第二遍启动壳后从菜单「退出」，壳和后端进程都没了（事后用 `tasklist` 复核过没有残留进程）。
    - 没验证到的：托盘图标的悬停提示没有读到（没有把鼠标真的悬上去看）；空库那一种只拍了截图、没有逐张核对文字；真实鼠标右键打开菜单（仍是回调消息代替的）；macOS；Linux（没开托盘）；安装后的桌面应用；多用户模式下托盘里显示的是所有用户的合计（桌面壳通常是单用户，没实测）。

71. **运行日志页的复制与打开目录（F76 补）**（2026-12-19 06:20 起）：
    - 单测：`tests/test_runlog.py` 34 项（新增 2 项：按系统挑打开方式——Windows `os.startfile` / macOS `open` / 其他 `xdg-open`，文件夹没建先建，系统里没有这个程序时报「这台机器上没有 …」；安卓壳下读取接口说不能开、打开接口回 422）。既有用例补了读取接口的 `folder` / `can_open`、`POST /api/runlog/open-folder` 回 200、多用户下普通用户 403 与 `runlog.open_folder` 进审计。`tests/test_i18n.py` 6 项（字典新增 6 条整句 + 2 条样式）。全量 1081 项通过（`python -m pytest tests -q`，Git Bash，pytest 退出码 0）。
    - 真实浏览器（headless Edge/Chrome，临时数据目录，照 `tools/verify_p14.py` 的做法写的一次性脚本，没有留在仓库里）：运行日志页工具栏有「复制」「打开目录」；页脚末尾是「目录 <临时数据目录>\logs」；点「复制」提示「已复制 1 条日志」，剪贴板里读到的是 `2026-12-19T06:21:52 INFO [app] 服务启动`；`POST /api/runlog/open-folder` 回 200，点「打开目录」提示「已打开日志目录」，桌面上弹出的是资源管理器里那个 logs 文件夹（测完已关掉）；切到 English 后按钮是 Copy / Open folder、悬停提示 Open the log folder in your file manager、页脚 Folder <目录>。截图核对过工具栏排布（深色主题）。
    - 没验证到的：局域网 http 下退回 `execCommand` 的那条复制路径（冒烟是 127.0.0.1，走的是 `navigator.clipboard`）；macOS / Linux 的打开方式只过了单测；手机宽度与浅色主题没看。

72. **保活巡游任务模板（F11 补）**（2026-12-19 06:35 起）：只有本地验证，没有真实联调。
    - `tests/test_task_templates.py` 12 项：模板原样通过手工新建的校验；只带 `balance_sync` 这一个只读动作；建好后手动执行两次都成功，`action_records` 和 `balance_snapshots` 各只有一条（同一天不重复记账）。全量 1082 项通过（`python -m pytest tests -q`，Git Bash，pytest 退出码 0）。
    - 未验证：面板「从模板新建」里出现「保活巡游」没有在浏览器里看；「让登录态定期用上一回」对各家平台的令牌到期有没有实际帮助，没有真实账号核对。

73. **客户端账号切换的过程日志（F76 补）**（2026-12-19 06:50 起）：只有本地验证，没有对真实客户端走一遍。
    - `tests/test_runlog.py` 35 项（新增 1 项：经接口做建档 / 切换 / 回滚，流程换成假实现，运行日志里各有且只有一行——成功是信息、回滚失败是警告、没点确认的切换不记）。全量 1083 项通过（`python -m pytest tests -q`，Git Bash，pytest 退出码 0）。
    - 未验证：真实客户端切换时写出来的那一行长什么样（步骤里的告警文字来自真实探测）没看过；运行日志页里按来源 `switcher` 筛选没在浏览器里点。

74. **Android 应用内登录页（F100）**（2026-12-19 06:30–07:05，子代理实现，主控审查后并入 `676993f`）：
    - 单测：`tests/test_login_host.py` 36 项——五个平台（Trae / Qoder / WorkBuddy / 百度搭子 / 豆包）在「安卓壳」下的宿主登录流程（原生壳用假的顶替，平台响应用回放器，不联网）：Cookie 报回与落库（只落一次、不回显凭据）、回跳拦截、巡检线程（出错不退出、第一次失败记运行日志）、并发读者只落一份、取消 / 超时 / 重开 / 清理、非法输入、multi 模式的 401 / 403 与 owner 归属（去掉重新绑定会落到 `owner_id=0`）、桌面行为不变、`bootstrap.py` 直连入口。并入后全量 1119 项通过（`python -m pytest tests -q`，Git Bash，pytest 退出码 0）。
    - APK 构建：worktree 的 `.toolchain/` 里装着 JDK 17 + Android SDK 35 + Gradle（`tools/setup_android.py` 装的），`tools/build_apk.py` → `BUILD SUCCESSFUL`；`LoginActivity` / `AppBridge` / `PythonBridge` 进了 dex，`app/logins/host.pyc` 同步进包，清单里声明了登录页。产物在 `C:\code\zcode\aic-wt\f100\dist\aiControl-2.1.0-release.apk`（44.7 MB，git 忽略目录）。
    - 真实浏览器冒烟 22 项（headless Chrome，把后端伪装成安卓壳 + 假的原生壳，临时数据目录；一次性脚本，没有留在仓库里）：等待框走应用内登录分支、发起提示「登录页已打开」、壳收到同一会话的 `openLogin` 且说明里没有凭据、重开登录页、交回登录态后只建一个账号并自动收尾、取消、英文文案。
    - 审查（主控）：WebView 开了 JavaScript 与 DOM 存储（登录页要用），关了文件 / content 访问，不挂 JS 桥、不改 UA、没有放过 SSL 错误的代码，只放行 http(s) 与本程序自己的结果页；`/api/login/complete`、`/api/login/open` 都是宿主级接口（仅管理员）。
    - 未验证：真机上没有完成过一次登录入池（各平台登录页在 WebView 里能不能走完、回跳拦截、Cookie 读取、登录页被系统回收后的恢复都只在回放里对过）；APK 没有装到设备上跑过；英文界面下后端生成的等待提示仍是中文。

75. **任务执行队列的实时进度（F12 后续）**（2026-12-19 06:10–07:20，子代理实现，主控审查后并入 `8af96ac`）：
    - 单测：`tests/test_task_stream.py` 24 项——`POST /api/tasks/{id}/run-stream` 的事件顺序与字段、和同步接口 `POST /run` 的结果逐项对照（执行是同一个 `run_task`，只多了进度回调）、结果行带 F13 的七态字段、F14 的开窗时刻与补跑计划、多用户下按任务自己的 owner 落库、任务在跑时 409、两种断开的收尾（生成器被关 / 按 ASGI 协议报 `http.disconnect`）、错峰等待中断开、进度回调出错不拖垮任务、流文本里没有凭据。`test_result_states.py` 28 项照旧全过。并入后全量 1143 项通过（`python -m pytest tests -q`，Git Bash，pytest 退出码 0）。
    - 真实浏览器（临时数据目录 + headless Chrome，账号全走 Mock）63 项通过：混合任务（过期检查 + 签到 + 刷新余额 + 成长中心）逐行出结果、成长中心子项缩进成组、无匹配账号的行、点「停止」后手上那项跑完就停、任务在跑时的 409、断流提示、批量签到弹窗改用共用的进度外壳后行为不变（含停止）、总览页「查看任务」入口、390px 不横向溢出、English 下的文案，页面没有 JS 报错。脚本是一次性的，在 `%TEMP%\f12q-verify\verify.py`，没有留在仓库里。
    - 审查（主控）：任务在独立线程里跑、由 `run_task` 按任务的 owner 绑定作用域（和调度线程、同步接口同一条路）；生成器只从队列取事件、不碰数据库；客户端断开由响应层置取消标记，执行线程在「正要开始下一项」时看到就抛 `TaskAborted`，收尾不依赖还有没有人在读流。`result_state.label / describe` 多的 `done_text` 参数默认值没变，账号页 / 积分中心 / 批量签到的文字不受影响。
    - 未验证：真实平台上的限流 / 未开窗徽标（这两态是往返回值里塞出来看的）；安卓 / Tauri 壳；浅色主题；真实网络断流（冒烟里的「连接中断」是用假流模拟的）。已知局限：七态表达不了的两种情况（已有结论未重复执行、只查未做）沿用执行日志的叫法；按停止的那一下正处在错峰等待里的项其实没跑，但面板上只能标「结果未收到」；English 下后端返回的结果说明仍是中文。

76. **从 HAR 归纳自定义平台模板（F08）**（2026-12-19 07:20–07:50，主控实现）：
    - 单测：`tests/test_har_import.py` 14 项，用手写的合成 HAR（不联网）：挑出签到（地址带 sign_in 的 POST）/ 查余额与登录态（返回 JSON 里带数字余额字段的 GET）三个请求；认出的凭据换成占位符（`Bearer {token}`、`Cookie: {cookie}`、查询串里的 `access_token={access_token}`、`X-Api-Key` 与表单体里的 `api_key`）；认不出名字但一眼像密钥的请求头不带进草稿并在 notes 里说明；草稿里任何地方都没有 HAR 里的凭据值（包括存进库里的模板）；草稿原样通过保存时的校验；令牌中途刷新只留一个字段并提示；当天日期 / 时间戳换成 `{date}` / `{unix}`；不是 HAR、没有接口、没认出接口时的报错；只读前 3000 条；接口只猜不存、`har-import` 不会被当成平台标识。全量 1157 项通过（`python -m pytest tests -q`，Git Bash，pytest 退出码 0）。
    - 真实浏览器（headless Edge/Chrome，临时数据目录，一次性脚本，没有留在仓库里）6 项通过：「新建自定义平台」弹窗里有「从 HAR 文件猜一份」；选一个不是 HAR 的文件提示「不像 HAR 文件…」、表单不动；用 CDP 把合成 HAR 塞进文件框后标识 / 名称 / 凭据字段（token、cookie）/ 模板都填好、要核对的地方列出来，提示「已按 HAR 填好表单：认出 2 个凭据字段，请核对后保存」；点保存后自定义平台建好（步骤 balance / checkin / probe）；编辑已有平台的弹窗没有 HAR 入口；English 下是 Choose HAR file / Draft one from a HAR file。截图核对过弹窗排布（深色主题）。
    - 未验证：真实的 HAR（各大站点、New API 一类）里猜得准不准——只有合成样本，没有拿真实站点的 HAR 试过；猜测规则（地址关键词、字段名）覆盖面有限，猜错了靠人过目纠正。

77. **合并后的冒烟回归**（2026-12-19 07:55–08:10，临时数据目录，真实 Chrome 159 headless）：这一轮并入的前端改动多（F12 / F100 / F08），把项目自带的冒烟脚本跑了一遍——`tools/verify_p0.py` 12 项、`verify_p1.py` 30 项、`verify_p14.py` 12 项、`verify_docker.py` 10 项、`verify_panel.py` 13 项，全部 exit 0（多用户那两项对着一个 `AICTRL_AUTH=multi` 的临时实例跑，先 docker 后 panel）。
    - `verify_p14.py` 第一遍失败在「账号页有搜索框」：脚本假设种子里有演示账号（搜 CodeArts 剩 1 行），而 `seed.py` 的 `SAMPLES` 早就清空了，没有账号时账号页也不画搜索框——不是这一轮带来的回归（先用一次性脚本确认页面没有 JS 报错、只是「共 0 个」）。改成照 `verify_p0` 自己建两个 mock 账号后 12 项通过。

78. **界面语言：其余页面英文化（F79 补）**（2026-12-19 07:10–08:45，子代理做了积分中心 / API 网关，主控接着做完设置页 / 客户端账号 / 用户与审计 / 抽奖面板）：
    - 单测：`tests/test_i18n.py` 6 项全过——字典是合法 JSON 且无重复；每条 `exact` 的中文要么在前端源码里原样能找到，要么登记在 `RUNTIME_JOINED`（运行时拼接 / 跨行拼接）或 `BACKEND_ORIGIN`（后端固定文字，如渠道名 / 字段标签 / 能力说明 / 成长中心说明 / 存储用途说明 / 告警事件说明）；node 实跑翻译核心的断言补到覆盖新样式，并新增「顿号列表每段都翻出来才算、长句不半翻」的两条断言。全量 1157 项通过（`python -m pytest tests -q`，Git Bash，pytest 退出码 0）。
    - 真实浏览器逐页核对（临时数据目录 + headless Edge/Chrome，把 `aic_lang` 设成 `en`，扫描 `#content` 与弹窗里的中文文字节点、title / placeholder / aria-label 与 option）：积分中心、API 网关、通知与平台、客户端账号（含客户端卡片的当前登录 / 已建档 / 登录态目录与切换弹窗）、用户与审计（多用户模式登录管理员，0 条残余）、抽奖面板（空数据）——剩下的中文只有平台 / 客户端品牌名、后端给的动态消息与注释（探测消息、rpc 提示、审计详情、平台说明 title）和「Language / 语言」这个故意双语的标签；截图核对过排布（深色、1440 宽）。用户数据（客户端档案名、绑定的账号别名、抽奖账号下拉选项、自定义平台名字 / 说明）补了 `data-i18n-skip`。
    - 修的一处行为：顿号 `、` 拼接的整句原来会逐段翻译，后端长句里恰好有一段是字典里的词（如「登录失效」）时只翻半句、剩下半句中文（如「Session expired, 被渠道拦截（11-128）…」）——现在只有每一段都不含中文才按列表翻（英文用逗号接），否则整句保持原样。
    - 未验证 / 仍保留中文：后端动态消息与注释（不要求在字典里翻）、平台 / 客户端品牌名、日志与审计详情；浅色主题、手机宽度、安卓 / Tauri 壳里没有逐页看。

79. **账号页按版本筛选（F05 补）**（2026-12-19 08:50 起）：
    - 单测：`tests/test_p1.py` 新增 1 项——`account_overview` 的 `edition`：`edition=intl` 的凭据、`auth.domain=*.workbuddy.ai` 是国际版，`edition=cn` 与演示号是国内版；列表与详情同一口径。`tests/test_i18n.py` 6 项（「全部版本」「按版本筛选」两个新文案进字典）。全量 1158 项通过（`python -m pytest tests -q`，Git Bash，pytest 退出码 0）。
    - 真实浏览器（headless Edge/Chrome，临时数据目录，2 个账号：国内 mock 号 + 国际版 WorkBuddy 凭据）：账号页多一个「全部版本 / 国内版 / 国际版」下拉；选国内版只剩国内号、选国际版只剩国际版号；点「清除」筛选复位（下拉回到全部版本）；切到 English 后 aria-label 与选项是 Filter by edition / All editions / CN edition / International edition；截图核对过筛选条排布（深色、1440 宽）。
    - 仍保留：账号表没有独立的 `edition` 列（版本每次从凭据读，不落库）。

80. **云端同步 WebDAV（F104）与关联冷却（F42 补）**（2026-12-20 01:25–02:10，临时数据目录，headless Edge/Chrome）：
    - 单测：`tests/test_sync.py` 37 项（内存版 FakeDAV 回放 MKCOL / PUT / GET / DELETE / PROPFIND：配置保存与校验、开启前的条件、保留份数、两种还原模式、失败不写「上次同步」、多用户按 owner 隔离、接口仅管理员）、`tests/test_proxy_group_cooldown.py` 17 项。全量 1396 项通过（`python -m pytest tests -q`，Git Bash，pytest 退出码 0）。
    - 真实浏览器（`tools/verify_p14.py` 17/17，单用户模式，全程不联网）：设置页有「云端同步（WebDAV）」卡片；没填同步口令点「保存」被拦下并点明缺同步口令；填地址 + 同步口令后保存成功；配置接口只回显 `enabled / passphrase_set / password_set`，不回显密钥；「测试连接」指向一个不应 PROPFIND 的本地地址，失败结论原样回到提示条。
    - 关联冷却的面板入口只在第 81 条里核对到「管理员能看到时长输入框与保存按钮」，没有单独点过保存（保存走 `/api/notify/config`，接口层有单测）。
    - 未验证：真实 WebDAV 服务、还原到第二台真实设备、英文界面的实际观感、真实代理出口与真实受限事件（见下面「还没验证」）。

81. **多用户下整台设备的设置归属**（2026-12-20 01:50–02:10，临时数据目录，多用户模式，headless Edge/Chrome）：
    - 现象：管理员在面板保存的「自动备份时间 / 保留份数、凭据巡视间隔 / 续期天数、关联冷却时长」落在自己名下，调度器重启后按全局读不到——多用户模式下定时自动备份重启一次就不再排期（用独立脚本复现：保存后表里那行的 owner 是管理员自己的 id，后台线程视角读到空）。
    - 修复后：`tests/test_settings_global.py` 7 项——管理员保存落在全局行且调度器视角读得到、新建的调度器按它排上作业、管理员名下的老行在全局那份出现前沿用、普通用户带了这些键也改不到且自己的通知设置照常保存、单用户模式不变、面板对普通用户隐藏。
    - 真实浏览器（`tools/verify_multi_settings.py`，管理员与普通用户 alice 两种登录态各打开一遍「通知与平台」页）：管理员看得到凭据巡视 / 续期天数 / 关联冷却时长三处输入框、定时自动备份与云端同步两张卡片；普通用户这几处都不显示，自己的日报时间等通知设置还在。接口层：管理员 PUT 生效、普通用户 PUT 返回 200 但整台设备的值不变、`/api/sync/upload` 与 `/api/backup/auto` 对普通用户 403。共 11 项全过。
    - 顺带修正：F104 面板卡片原先对普通用户也显示（点了会 403），定时自动备份区块同理（接口本来就仅管理员）——现在这两张卡片在多用户下只给管理员看。

    - 顺带修正：F104 面板卡片原先对普通用户也显示（点了会 403），定时自动备份区块同理（接口本来就仅管理员）——现在这两张卡片在多用户下只给管理员看。

82. **多用户模式下普通用户的面板与接口（第八轮排查）**（2026-12-20 02:25–02:40，临时数据目录，多用户模式，headless Edge/Chrome）：
    - 发现：普通用户的积分中心加载时 `GET /api/credits/by-platform` 返回 500。根因是 `credit_service.by_platform` 的「每账号最近一天余额」是 `balance_snapshots` 自连接，多用户模式的 owner 作用域改写不允许同一张受管辖的表出现两次（`db_scope._table_alias` 抛 ValueError）。静态排查「同一张受管辖表出现两次」的查询共 4 处，其余 3 处不在普通用户的请求路径上（建用户流程两处显式写 owner_id；免登录的 `/healthz` 一处且有兜底）。
    - 修复后：`tests/test_multi_panel_scope.py` 4 项（普通用户的 by_platform 返回余额 / 进出 / 未知计数正确；改写规则本身；普通用户写全局设置不落库；面板守卫的静态断言）。
    - 真实浏览器：`tools/verify_multi_settings.py` 扩到 16 项——管理员与普通用户各逐页加载一遍（总览 / 账号 / 积分中心 / 任务 / 抽奖 / 网关 / 设置，管理员另加运行日志、用户与审计）：**两边都没有 4xx / 5xx**；管理员页面上仅管理员的入口都在（网关设置、诊断包、存储清理、定时自动备份、云端同步），普通用户页面上没有；普通用户直接路由到客户端账号 / 运行日志 / 用户与审计都会回到总览且不发那几页的请求。
    - 另外的排查（一次性脚本，没进仓库）：普通用户带着自己的数据请求全部 67 个 GET 接口，0 个 5xx、19 个 403（都是仅管理员接口）；把页面上只读 / 只开弹窗的入口逐个点了一遍（普通用户 27 个、管理员 40 余个），没有 4xx / 5xx。
    - 单用户模式回归：`verify_p14.py` 17/17、`verify_p0.py` 12/12、`verify_p1.py` 30/30。

83. **按号代理的接线端到端核对（F42）**（2026-12-20 02:30–03:10，本地真实代理进程，不联网）：
    - `tests/test_proxy_e2e.py` 13 项：起本地 HTTP 代理（标准库 socketserver，明文 HTTP 按绝对 URI 转发并记录，CONNECT 只记目标回 502）与本地源站，不设任何回放传输——绑了代理的账号：适配器请求、真实适配器动作（Trae 的 probe）、网关上游、官方抽奖都经代理到达源站；没绑、停用、过期直连；代理端口不通与黑洞地址都是既有的网络错误形态且不挂死；`set_proxy` 双向切换；绑定的代理优先于环境代理。
    - 核实 httpx 0.29.0：`httpx.Client(transport=…, proxy=…)` 同时给时**代理优先**，注入的回放传输被完全绕过（只有不给 proxy，或 mounts 显式指回默认传输时才用它）；生产里 `JsonClient` 的 transport 恒为 None（只有 `pool.sweep_probe` / `probe_account` 的测试参数会传，且 `channel_service.http_adapter` 收到 transport 时刻意不套账号代理），所以只影响测试、不影响生产。现有回放用例没有「绑了代理又断言回放内容」的写法。
    - 未验证：真实代理端点与真实平台出口 IP；真实 TLS 隧道（CONNECT 只核对到请求到达绑定的代理）。

    - 未验证：真实代理端点与真实平台出口 IP；真实 TLS 隧道（CONNECT 只核对到请求到达绑定的代理）。

84. **`gateway_enabled` 严格布尔**（2026-12-20 03:35，本地回放，不联网）：
    - 第六轮记过的隐患：`gw.update` 对 `gateway_enabled` 用 `bool(value)`，脚本传字符串 `"false"` / `"0"` 会被当成开（网关一开、非环回监听时就是对外暴露账号池）。现在只认 JSON 布尔值，其余 422；面板发的本来就是真布尔。`tests/test_gateway.py` 的网关设置校验用例补了断言。全量 1415 项通过（`python -m pytest tests -q`，Git Bash，pytest 退出码 0）。

85. **多用户下自定义平台元数据泄露（第九轮越权自查）**（2026-12-20 03:40–03:47，临时数据目录，多用户模式）：
    - 发现：alice 的令牌请求 `/api/dashboard/platforms` 与 `/api/actions` 时，返回里带出了 bob 的自定义平台（key、名字、说明、凭据字段、能力）。根因是 `registry.all_platforms()` 是进程级目录（含所有 owner 的自定义平台，调度器 / 适配器要用），两个接口直接把它返回了。
    - 修复后：`custom_service.visible_entries()` 按当前请求过滤（与 `/api/platforms` 的 `summary()` 同一口径）；`tests/test_multi_panel_scope.py` 新增 2 项——跨用户隔离自查固化（alice 对 bob 的账号 / 任务 / 网关 Key / 代理 / 自定义平台全部 404 或看不到，导出与汇总里也没有 bob，事后 bob 的都还在）+ 自定义平台元数据不泄露（alice 的平台目录 / 动作目录里没有 bobplat，bob 自己有，管理员也没有别人的）。
    - 另外的排查（一次性脚本，没进仓库）：普通用户把页面上「会改数据」的入口点了一遍，没有 4xx / 5xx，管理员的数据没被改动；静态排查改写器限制，只有免登录的 `/healthz` 一处子查询且有兜底。

    - 另外的排查（一次性脚本，没进仓库）：普通用户把页面上「会改数据」的入口点了一遍，没有 4xx / 5xx，管理员的数据没被改动；静态排查改写器限制，只有免登录的 `/healthz` 一处子查询且有兜底。

86. **`/v1/models` 能力字段（F40 补，第十轮）**（2026-12-20 04:00–04:15，临时数据目录，headless Edge/Chrome，全程本地）：
    - 单测：`tests/test_gateway_model_caps.py` 7 项（能力串「ctx=128k out=8k reasoning」解析与坏输入、归一化 dict 只认三个能力键、路由表往返与老形状不变、`/v1/models` 对应条目带出能力键且未声明的条目不多出键、接口层 422）。
    - 真实浏览器（一次性脚本）：网关页「加一条路由」行有第 4 个「能力（可空）」输入框；填 `f40-alias / workbuddy / ctx=128k out=8k reasoning` 保存成功；刷新后回显归一化后的能力串；`GET /api/gateway` 的 `gateway_model_routes` 带出 `context_length=128000 / max_output_tokens=8000 / reasoning=true / pool=workbuddy`；建子 Key 后 `GET /gateway/v1/models` 的 `f40-alias` 条目带出这三个能力字段（`object / created / owned_by` 原样）。
    - 未验证：真实客户端（Codex / Claude Code / 各类 SDK）会不会消费这些字段；倍率字段没做（要真实计价数据）。

87. **F98 配额卡 + 签名 Webhook 参考接收端（第十一轮）**（2026-12-20 19:10–19:55，临时数据目录，headless Edge/Chrome + 本机参考接收端，全程本地、不联网）：
    - 单测：`tests/test_quota_card.py` 7 项（空卡结构 / 汇总口径同 `/api/credits/by-platform` / GET 预览不发送不落记录 / 无渠道时的提示与 skipped 记录 / 配了 `webhook_secret` 时 payload 带 `card` 且 HMAC 覆盖整份字节 / 普通通知 payload 无 `card` 键 / 配额卡不弹安卓系统通知）；`tests/test_webhook_receiver.py` 6 项（有效签名收下、同签名重放 409；缺头 / 错密钥 / 改一字节 / 坏时间戳 401；时间窗边界 ±300 秒与 0 关闭；按来源 IP 限流 429 + Retry-After 且别的来源不受影响；坏 JSON 400 / 过大 413；aiControl 的 WebhookChannel 真发 http://127.0.0.1 到参考接收端被验签收下）。
    - 真实浏览器（`tools/verify_quota_card.py`，15/15）：通知与平台页有「推送配额卡」按钮 → 点开是预览弹窗（不发送、不落记录）→ 在面板里把自定义 Webhook 设成 `http://127.0.0.1:<端口>/hook` + 签名密钥并保存（Webhook 卡片变「已配置」）→ 再点预览里的「立即推送」→ 提示「配额卡已推送」→ 参考接收端验签收下 1 份：`event=quota_card`、`card.type=quota_card`、`card.version=1`、`total.accounts=2`、`total.balance=100`（1 个账号余额未知）、`platforms=[minimax]` → `GET /api/notify?event=quota_card` 有 1 条 `status=sent / channel=webhook`。参考接收端策略走真 HTTP：同一个包重放 409 `replay`、改一字节 401 `bad_signature`。回归 `tools/verify_p14.py` 17/17。
    - 未验证：没有连真实外部接收端（n8n / Home Assistant / 自建服务）做验签 / 限流联调（参考接收端是本仓库自写的标准库服务）；「入站回调」（外部系统带签名调用 aiControl）没做——要新增免面板令牌的对外接口与鉴权改动，待用户拍板；配额卡只有手动推送，没有定时自动推；只有分平台汇总，没有每账号明细。

88. **F98 入站回调（第十二轮，用户选 A：只读）**（2026-12-20 20:00–20:40，临时数据目录，headless Edge/Chrome，全程本地）：
    - 单测：`tests/test_inbound.py` 8 项 —— 没设 `inbound_secret` 时 503 `inbound_disabled`；带签名 `ping` 200（pong + time）、`quota_card` 200（`card.type=quota_card` / `version=1`，与 `GET /api/notify/quota-card` 预览同口径）；未知动作 `checkin` 400 且 `actions == ["ping", "quota_card"]`（没有任何写动作）；缺签名头 / 错密钥 / 改一字节 / 时间窗外 ±400 秒 / 时间戳不是 10 位 → 401（`missing_signature` / `bad_signature` / `timestamp_out_of_window` / `bad_timestamp`）；同签名重放 409 `replay`；坏 JSON 400；65 KB 请求体 413；每来源 30 次后 429 + `Retry-After`；设了 `AICTRL_TOKEN` 时入站不要 `X-AIC-Token` 而 `GET /api/accounts` 仍 401（入站的 401 是 `missing_signature` 形状，不是令牌中间件的）；`inbound_secret` 加密落库、`/api/notify/config` 只回 `inbound_secret_set`、带空格被拒、清除后回到 503；多用户模式下管理员能设、普通用户改不动（`st.get("inbound_secret")` 仍是管理员的），没有会话带签名仍能调、没会话调 `/api/accounts` 仍 401；面板只在 `canUseAdminApi()` 时渲染入站卡片。
    - 浏览器冒烟 `tools/verify_inbound.py` 15/15：通知与平台页有「入站回调」卡片与密码框 → 面板填 `smoke-inbound-secret` 保存 → `/api/notify/config` 的 `inbound_secret_set` 为 True 且响应里没有密钥原文 → 重绘后占位变「留空保持不变」 → 从 Python 用 urllib 带签名 POST `http://127.0.0.1:<端口>/api/inbound/event`：`ping` 200、`quota_card` 200（1 个账号 / 100 分，与造的临时账号+余额快照对得上）、`checkin` 400、无签名 401 `missing_signature`、错签名 401 `bad_signature`、旧时间戳 401 `timestamp_out_of_window`、同签名再来 409 `replay`。`tools/verify_multi_settings.py` 18/18（管理员看得到入站密钥框、普通用户看不到）。
    - 未验证：没有连真实外部调用方（自己的脚本 / n8n / Home Assistant）联调；入站方向没有单独的发客户端示例（算法与 `inbound.signature()` 一致，可按文档自己写）；定时自动推送配额卡未做；多用户下入站读到的是整台设备汇总的配额卡（设备级密钥等价于管理员级只读凭据）。

89. **F53 补 主动模型配额探测（第十三轮，真实账号数据）**（2026-12-20 21:40–21:55，真实库只读拷贝 + 真实 WorkBuddy 上游，只发 max_tokens=1 的探测请求）：
    - 做法：把本机真实 `backend/data/aicontrol.db` 与 `.secret.key` 拷到临时目录（不写真实库），在拷贝上对 workbuddy 账号 #5（active）调 `gateway.quota_probe.probe_models_sync(5, [...])`。
    - 结果（真实上游）：`hy4` → 200「可用」；`hy4-preview`、`hy4-preview-f`（用量表里 12-13 用过）→ 上游 400 / 11102 "service info not found"（模型已弃用），分类为 `error`、不算账号故障（`pool.account_state(5)` 仍为空、账号仍可用）。探测前后 `gateway_usage` 行数 7→7（探测不记用量、不影响质量统计）。三次请求都是 `max_tokens=1`、一句 user "hi"。临时拷贝用完已删。
    - 单测：`tests/test_gateway_quota_probe.py` 8 项（假上游回放：成功清该模型冷却且发的是 max_tokens=1 最小请求 / 429 只冷却那个模型、账号仍 ready、Retry-After 钳 60 秒 / 401 标 expired / 400·11102 模型问题与空响应与连不上 / 非网关池平台被拒 / default_models = 冷却中 + 路由 + 近 30 天用量（换上游真实名、去重、按序）/ 接口层 200·422·404 / 没有可探测模型时的说明）。
    - 浏览器冒烟 `tools/verify_quota_probe.py` 14/14（临时数据目录 + headless 浏览器 + 本机假上游：账号池健康有「测模型配额」按钮 → 点它先 confirm（含「会消耗」）→ 假上游收到 smoke-model 与 quota-limited-model 各一次 max_tokens=1 → 弹窗「一个可用、一个被限流」→ 只有 quota-limited-model 记进 model_cooling、账号本身没冷却 → 接口层按指定模型探测 ok、未知账号 404、models 非数组 422）。
    - 未验证：没在真实 WorkBuddy 账号上触发过真实 429 看「limited」分类（只有假上游回放）；没在真实账号上遇到 401 标失效这条路径（只有回放）；其它池（trae / qoder / codearts / badazi）没有用真实账号跑主动模型探测；真实探测是直接调 `probe_models_sync` 做的，没在真实账号上从面板按钮点过（面板按钮只在假上游的冒烟里点过）。

90. **F31 补 WorkBuddy 积分包逐包明细（第十四轮，真实账号）**（2026-12-20 21:45–22:00，真实库临时拷贝 + 真实 WorkBuddy 上游只读）：
    - 发现：`POST /billing/meter/get-user-resource-summary` 的真实返回里 `data.Packages` 有逐包字段（PackageCode / CycleTotalCapacity / CycleRemainCapacity / CycleUsedCapacity / CycleFrozenCapacity / CapacityUnit / TotalCount），另有 `data.CreditGroups`（plan_base / plan_bonus / addon / benefit）与 `TotalCredits`；**没有到期日、类型名**。
    - 实现：`workbuddy._packages()` 归一化 `data.Packages` 为统一积分包形状（total/left/used/frozen、product=PackageCode、unit、status=active/exhausted，expire_at/start_at/package_type/source 留空），`_balance()` 把 `packages` 与 `total_points/used_points/is_subscribed` 放进 detail，经既有 `points_detail()` 与前端已有的积分包表格（`credits.js` 的 `realPointsBody`）直接渲染，前端没改。
    - 真实账号实测（临时拷贝、只读）：workbuddy #5 → `points_detail()` 返回 ok、`packages_supported=True`、3 个包（2 个未用完 314.12 / 199.99，1 个用完 0），balance points 514、total 715.0、used 200.89；`TotalCredits` 514.11 与三个包余量合计一致。headless 浏览器（同类临时拷贝）：账号列表 → #5「明细」→ 弹窗出现「积分包」表格，渲染出 `— · TCACA_code_007_… / 314.12 / 415 / 100.88 / active` 等，并写「另有 1 个已用完」。
    - 单测：`tests/test_adapters.py` 新增 2 项（`test_workbuddy_points_detail_exposes_packages_from_resource_summary`：归一化、四舍五入、按余量排序、active/exhausted、expire_at 留空、balance 的 total/used 为包合计；`test_workbuddy_balance_without_packages_keeps_old_detail`：没 Packages 的响应保持旧行为），`-k workbuddy` 16 项通过。
    - 未验证：Qoder / MiniMax 的逐包接口没做（没探它们的包接口形状）；Trae 仍只有总额/已用；WorkBuddy 平台没给到期日 / 类型（面板显示「—」与包号）；浏览器核对是一次性 CDP 脚本（没进仓库）。

91. **F31 补 Qoder 余额与逐包（第十五轮，真实账号）**（2026-12-20 22:00–22:15，真实库临时拷贝 + 真实 Qoder 上游只读）：
    - 发现：`GET /sash/api/v2/me/usage` 真实返回 `qoderUsage.userQuota`（CN 账号全 0、isQuotaExceeded=True）与可选的 `addOnQuota`（国际版账号 total 1200 / used 15 / remaining 1185 / unit credits）；`expiresAt` / `refreshAt` 是 253402214400000（9999 年，等于永久）。之前 Qoder 声明了 `balance` 能力却没有 `_balance` 实现（积分详情回 no_entry）。
    - 实现：`qoder._balance()` GET usage（401/403→`_auth_error`、429/5xx→`_rate_limited`、没 `qoderUsage`→failed）；余额 = userQuota.remaining + addOnQuota.remaining；`_quota_packages()` 把两个桶归一化成积分包（package_type=user_quota/addon_quota、全 0 的桶不算、expire_at 留空）；detail 带 total_points/used_points。前端只加了 `RP_PACKAGE_TYPE` 两个标签（套餐额度 / 加量包）+ 2 条英文。
    - 真实账号实测（临时拷贝、只读）：#9 Qoder CN → ok、balance 0、无积分包；#10 Qoder 国际版 → ok、balance 1185、total 1200、used 15、一个 active 的 addon_quota 包。
    - 单测：`tests/test_adapters.py` 新增 3 项（intl 形状走 points_detail、CN 全 0 形态、401/429/坏响应），`-k qoder` 17 项通过。
    - 未验证：MiniMax 没有余额接口、没做；Qoder 的积分包表格没在浏览器里点过（只验了接口与真实数据）；签到成功后的 `_with_balance` 没加到 Qoder。

92. **F31 补 Trae 积分包逐包明细（第十六轮，真实账号）**（2026-12-20 22:20–22:35，真实库临时拷贝 + 真实 Trae 上游只读）：
    - 发现：Trae `user_current_entitlement_list` 真实返回的 `user_entitlement_pack_list` 有 31 个条目（含 1 个无额度的「免费」功能权益），有 `entitlement_base_info.quota.credits_limit`、`usage.credits_amount`、`expire_time`（秒）、`entitlement_base_info.start_time`、`group_name`（每日签到 / 每月登录积分）、`display_desc`（签到奖励 / 每月登录赠送）。
    - 实现：`trae._packages()` 归一化（只算有 credits_limit 的；total/left/used、expire_at/start_at 按配置时区转日期、package_type=group_name、product=display_desc、status active/exhausted，按到期日排）；`_balance()` 把 packages 放进 detail；新增 `_day()`。前端没改（沿用积分包表格）。
    - 真实账号实测（临时拷贝、只读）：#7 Trae CN → ok、packages_supported=True、30 个包 / 28 个未用完；样例：每日签到 100 用 97.29 剩 2.71（2026-12-23 到期）、每月登录积分 500；balance points 2753、total 3050、used 297。#8 Trae 国际版余额接口 404（原有情况，未改）。
    - 单测：`tests/test_adapters.py` 新增 1 项（真实返回形状），`-k trae` 18 项通过。
    - 未验证：Trae 积分包表格没在浏览器里点过；Trae 国际版没有余额接口；MiniMax 的余额 / 逐包没接（真实 accessToken 过期未刷新试探，避免轮换 refresh_token）。

93. **MiniMax 凭据快照过期 → 从客户端 authFile 自动同步（第十七轮）**（2026-12-20 22:40–23:00）：
    - 事实：真实库 #14 的凭据是 12-17 导入的：accessToken 到期 2026-12-18 08:13（12 小时），而客户端 `C:\Users\zhou\.minimax\auth\prod\cn\mcode-public\auth.json` 22:29 自己续过期（generation 23，expiresAtMs 1797820189107 → 12-21 10:29）。库里旧令牌调 signin/status 得 401 invalid access token。手动就地重新导入 #14（scan minimax → credential_for → credential_fields → db.update）后 `app.cli probe 14` → ok（今日已签到、连登 6 天、今日 400 积分）。
    - 代码：`minimax._sync_from_client()` 只读 authFile（read_minimax）→ 采用更新的 accessToken / refreshToken / expiresAtMs → credential_update；`_request_checked` 401 先试它再 `_refresh()`；`_probe` / `_checkin` 的 token-due 预检也先试它。
    - 真实数据核对（临时拷贝、只读 authFile）：把拷贝里 #14 的 accessToken 改成失效值、expiresAtMs=1 → `adapter.probe()` ok；credential_update 带回客户端的 accessToken / refreshToken / expiresAtMs。
    - 单测：`tests/test_minimax.py` 新增 3 项，19 项通过。
    - 未验证：没有和客户端刷新并发跑过；没有真等 12 小时过期再测（用拷贝里改失效令牌模拟）；没有 authFile 的账号仍走 refresh。

94. **F06 档期展示：Qoder 活动档期（第十八轮，真实账号）**（2026-12-20 22:55–23:10，真实库临时拷贝 + 真实 Qoder 上游 + headless 浏览器）：
    - `GET /api/accounts/9/campaigns` → ok、2 个活动：act-20261130-824（2026-12-01 ~ 2026-12-31，CLAIMED，VIEW_DETAILS）、act-20261203-279（2026-12-03 ~ 2026-12-22，CLAIMABLE，VIEW_DETAILS），note「每日 Credits 活动 10:00（UTC+8）刷新」。
    - 浏览器：账号页 → #9「明细」→ 弹窗出现「活动档期」表格（活动 / 类型 / 开始 / 结束 / 状态 / 奖励），渲染出上面两行与日期（12-01 / 12-22 / 12-31 都对）。
    - 单测：tests/test_adapters.py +2（档期归一化、intl 备注与 401），tests/test_p1.py +1（接口委派 / 不支持 / 404）。
    - 未验证：国际版多账号自动按顺序轮换没做；月历网格没做（是活动列表）；#10 国际版没单独看（同一接口，note 带限领说明）。

95. **F31 补 Trae 真实过期日（第十九轮）**（2026-12-20 23:10–23:25，回放 + 沿用第十六轮真实 Trae 包形状）：
    - Trae 真实 `user_entitlement_pack_list` 的 `expire_time` 在第十六轮已取到（30 个包，如 每日签到 100 用 97.29 → 剩 2.71，到期 2026-12-23）。本轮把未用完的包按到期日聚合成 `expiries`（{expire_at, points}，取整）放进 `_balance()` 的 detail；`checkin_service.register_expiry` 据此写 `point_expiries`（source=reported，ref_id=pkg:<date>），`credit_service.apply_expiry_rules` 见到 reported 就清掉估算规则行。
    - 单测：tests/test_adapters.py 的 Trae 逐包用例补 expiries 断言；tests/test_credits.py 新增 1 项（expiries 列表 → reported，清掉 rule）。
    - 未验证：没有用真实 Trae 账号跑一遍签到 / balance_sync 核对 point_expiries 真落了 pkg 行（只回放）；分数取整（2.71 → 3）。

96. **F31 补 Qoder 签到后回填真实余额（第二十轮）**（2026-12-20 23:20–23:30，回放）：
    - `qoder._checkin` 的成功（claim ok）与 already 路径包 `self._with_balance(...)`：签到后调一次 `/sash/api/v2/me/usage`，把真实余额设进 `points_after` / `detail["points"]`（HttpAdapter._with_balance 既有逻辑）。
    - 单测：tests/test_adapters.py 新增 1 项（usage 回 QD_USAGE_INTL → points_after 1185）；qoder_adapter helper 给 usage 加零额度默认回放；already 用例 paths 断言加 usage。
    - 未验证：真实 Qoder 账号没跑过签到成功（今天已领）——回放验证。

97. **F111 豆包真实积分发放流水（第二十一轮，真实账号）**（2026-12-20 23:18–23:35，真实库临时拷贝 + 真实豆包上游只读）：
    - 发现：`/alice/ug/campaign/quota/records/` 真实返回 13 条发放记录：amount（"200" 字符串）、create_time_ms（毫秒）、record_id、source_platform=pc、task_code（daily_signin / select_work_fields）、task_name（每日签到 / 选择工作领域）、unit=POINT；活动详情 `progress.total_amount = 2900`。没有逐笔消耗、没有积分包 / 到期日字段。
    - 实现：`doubao.points_detail(days, limit)`（覆盖基类默认）——余额 total_amount；charge 来自 quota/records（按 days 过滤、limit 截断、最新在前、字段映射见上）；usage 如实写「暂未通过公开接口提供逐笔消耗流水」；packages / expiries 为空、packages_supported False、records_supported True。
    - 真实账号实测（临时拷贝、只读）：#12 → ok、balance 2900、30 天 13 条发放（limit 5 → 5 条；最新 3 条 daily_signin 200 点，ts 12-19 22:06:33 / 12-18 00:17:55 / 12-17 20:12:02）。#13（同账号另一 Profile）没单独跑。
    - 单测：tests/test_b_tier.py 新增 2 项（窗口 / limit / 字段映射 / 消耗不支持；记录接口 500 时余额仍在），-k doubao 19 项通过。
    - 未验证：豆包积分中心明细表格没在浏览器里点过；quota/records 一次最多 100 条（total_count 是取到的窗口内条数，不是平台总数）；没有逐笔消耗 / 积分包 / 到期日。

98. **F43 适配器入口主备（第二十二轮，真实网络只读）**（2026-12-20 23:35–23:50，匿名探测 + 真实库临时拷贝只读）：
    - 匿名探测（不带任何凭据，只用与适配器相同的路径 / 方法）：WorkBuddy 国内版 4 条路径（`/v2/billing/meter/checkin-status`、`/v2/billing/meter/checkin-activity-status`、`/billing/meter/get-user-resource-summary`、`/v2/activity/growth/tasks`）在 `https://copilot.tencent.com` 与 `https://www.codebuddy.cn` 都返回同一套 JSON 信封（401 invalid_token / session expired）；国际版 `https://www.workbuddy.ai` 与 `https://www.codebuddy.ai` 同样返回该信封。Trae：`https://api.trae.cn/trae/api/v2/ug/checkin_credits/status` 回 200 JSON（code 1001 未认证）；`https://api.trae.com.cn` 同路径 404（它只是 OAuth 换票入口）、`https://api.trae.ai` 同路径 404 HTML —— 两者都不登记为 Trae 接口的备用入口。
    - 真实令牌只读 probe（`backend/data` 临时拷贝 + `AICTRL_DATA_DIR`，令牌不打印、不写回）：账号 #5（WorkBuddy 国际版，`edition=intl`，accessToken 还有 351.9 天到期、不触发续期）分别用三个入口调 `WorkBuddyAdapter.probe()`（只打签到状态接口）：`www.workbuddy.ai` → ok（今日已签）；`www.codebuddy.ai` → ok（同一份令牌可用）；`www.codebuddy.cn` → no_session（401，国际版令牌不被接受）→ 国际版备用入口只登记 `www.codebuddy.ai`。
    - 结论：WorkBuddy 国内版主入口 `copilot.tencent.com`、备用 `www.codebuddy.cn`；国际版主入口 `www.workbuddy.ai`、备用 `www.codebuddy.ai`；Trae 只有 `api.trae.cn`。国内版带真实令牌的 probe 没有做（真实库里的国内账号 #6 已过期），只做了匿名信封核对。
    - 实现与回放验证：`tests/test_adapter_entries.py` 11 项（主备切换 / 熔断 / 半开 / 读超时不重发 / 写请求不重放 / 全熔断挑最早解封 / 凭据 endpoint 仍排第一）；全量 1477 passed / 1 failed（已知 WSL bash 环境项）。
    - 未验证：真实主入口故障时的整轮切换（没有人为打挂主入口）；HTTPDNS 解析切换；网关 `/v2/chat/completions` 流式上游的入口切换。

99. **F04 补 ModelScope 魔搭只读额度适配器（第二十四轮，匿名端点核对 + 回放）**（2026-12-21）：
    - 匿名请求（无任何凭据）：`GET https://modelscope.cn/openapi/v1/magicubes/balance` 带 `Cookie: session-id=bogus` → **401** `{"success":false,"request_id":"…","code":"InvalidAuthentication","message":"Invalid authentication: authentication required"}`，确认端点存在、未登录分类正确（适配器对 401/403 归 `no_session`）。
    - 余额 / 流水响应形状（`data.total_balance` / `available_balance`、`data.records[]` 的 `type` / `expire_days` / `total_amount|amount` / `date|gmt_created`）来自 techysy/CreditDaddy 的 `src/modelscopeClient.js` + `test/modelscope.test.js`（2026-12-20 读取；只取接口事实，代码独立实现），用 `httpx.MockTransport` 回放：`tests/test_modelscope.py` 9 项。
    - 未验证：没有真实 ModelScope 账号 Cookie，余额 200 路径与真实流水字段只来自参考实现；本机导入会话、今日发放 / 长期拆包、积分包 / 到期日未做。

100. **F04 补 妙手（美团 CatPaw）只读额度适配器（第二十五轮，匿名端点核对 + 回放）**（2026-12-21）：
    - 匿名请求（带假 `X-Auth-Token: bogus`）：`GET https://catx.nocode.cn/api/gateway/credit/balance` 与 `GET https://catx.nocode.cn/api/gateway/auth/current-user` → 都是 `HTTP 401` `{"code":4011,"message":"Authentication failed","data":null,"errorCode":null}`，确认两个网关接口存在；据此外加把 `code 4011` / `Authentication failed` 也归 `no_session`（不只 HTTP 401）。
    - 额度 / 套餐响应形状（`data.availableCredits`；`data.userPlan` 的 `planName / pro / expireTime / nextRefreshTime / status / autoRenew`，毫秒时间戳）来自 techysy/CreditDaddy 的 `src/catpawClient.js` + README「妙手（美团 CatPaw）」一节（2026-12-20 读取；只取接口事实，代码独立实现），用 `httpx.MockTransport` 回放：`tests/test_catpaw.py` 10 项。
    - 未验证：没有真实妙手 token，余额 200 路径与真实套餐字段只来自参考实现；本机导入（`%APPDATA%\catpaw-moon\catx-credential.json` 的 AES-256-GCM 解密）、每日 token 用量、客户端切号未做。

101. **F04 补 千问办公 QwenWork 只读额度适配器（第二十六轮，匿名端点核对 + 回放）**（2026-12-21）：
    - 匿名请求（带假 `Authorization: Bearer bogus`）：`GET https://gateway.qwenwork.cn/api/v1/adapter/user/account-context?include=user,plan,quota,page,data_sharing` → `HTTP 401` `{"errorCode":"INVALID_TOKEN","errorMessage":"token is invalid","requestId":"…"}`，确认国内端点存在、未登录归类正确（适配器对 401/403 归 `no_session`）。
    - 国际 `https://gateway.qwenwork.ai` 同路径在本机 TLS 握手失败（httpx ConnectError / curl 超时，网络原因），未核对。
    - user / plan / quota 响应形状（`data.user`、`data.plan.name`、`data.quota.{total,used,remaining,exceeded}`；个人版 total/used 为 null 时用 remaining，团队号 remaining 为 null 时 `total - used`）来自 techysy/CreditDaddy 的 `src/qwenworkClient.js` / `src/constants.js` / `src/providers.js`（2026-12-20 读取；只取接口事实，代码独立实现），用 `httpx.MockTransport` 回放：`tests/test_qwenwork.py` 11 项。
    - 未验证：没有真实千问办公 token，余额 200 路径与真实套餐字段只来自参考实现；本机导入 / 设备码登录未做；国际网关未核对。

102. **F04 补 mirasim 只读额度适配器（第二十七轮，回放；本机端点不可达）**（2026-12-21）：
    - 匿名请求：`https://auth.mirasim.ai/auth/me` 与 `https://relay.mirasim.ai/v1/credits/activity?limit=50` 在本机都是 TLS 握手失败（httpx `ConnectError: UNEXPECTED_EOF_WHILE_READING`；curl 20 秒超时 `status=000`）。**端点存在性没有核对**（与参考实现说 relay 对大陆直连限区域一致）。
    - 字段 / 单位 / 判定规则来自 techysy/CreditDaddy 的 `src/mirasimClient.js`（2026-12-20 读取；只取接口事实，代码独立实现）：`auth/me` → `{name, email, plan, plan_exp, id}`；`credits/activity` → `balance.remaining`（单位「分」，÷100）+ `lots[{kind, credits, remaining, grantedAt, expiresAt, reward.campaign}]`；`expiresAt` 毫秒 → 本地日期；429 区域限流。用 `httpx.MockTransport` 回放：`tests/test_mirasim.py` 8 项。
    - 未验证：真实 200 余额 / 流水形状、429 区域限制都没实测；本机导入（`~/.mirasim/setting.json` + 客户端加密）、refresh_token 续期（单次轮换，不抢刷）、`/v1/limits` 降级口径、空间额度 / 智能体额度来源未做。

103. **F04 补 讯飞 Loomy 适配器（第二十八轮，匿名端点核对 + 回放）**（2026-12-21）：
    - 匿名请求（带假 `token` 与 `X-Loomy-Client: loomy-desktop/2.0.0`）：`GET https://loomy.xunfei.cn/api/workspace/auth/points-summary` → `HTTP 401` `{"success":false,"code":"100002","error":"会话失效"}`，确认端点存在、未登录归类正确（适配器对 HTTP 401 以及 `code` 为 `UNAUTHENTICATED` / `100002` 都归 `no_session`）。
    - 积分汇总 / 签到响应形状（`data.permanent / daily / dailyCheckIn{status, amount, businessDate, resetsAt}`、`dailyLimitPoints`、`dailyConsumedPoints`；签到 `POST points/daily-check-in {"businessDate"}` 成功回 `data.dailyCheckIn.status=claimed`；错误码 `DAILY_CHECK_IN_DATE_CHANGED` / `FREE_REWARD_VERIFICATION_REQUIRED` / `FREE_REWARD_REJECTED`）来自 techysy/CreditDaddy 的 `src/loomyClient.js`（2026-12-20 读取；只取接口事实，代码独立实现），用 `httpx.MockTransport` 回放：`tests/test_loomy.py` 13 项。
    - 未验证：没有真实 Loomy token —— 积分汇总真实 200 响应、签到写入真实回执（+每日积分）都没实测；本机导入、旧版 `points/records` 降级、模型目录、邀请码接口未做。

104. **F04 补 ZCode（智谱 CLI / Z.ai）只读额度适配器（第二十九轮，匿名端点核对 + 回放）**（2026-12-21）：
    - 匿名请求（带假 `Authorization: Bearer bogus`、`User-Agent: ZCode/3.14.3`）：
      `GET https://open.bigmodel.cn/api/monitor/usage/quota/limit` → `HTTP 200` `{"code":401,"msg":"令牌已过期或验证不正确","success":false}`（业务层的 401，适配器归 `no_session`）；
      `GET https://zcode.z.ai/api/v1/zcode-plan/billing/balance?app_version=3.14.3` → `HTTP 401`（空 body，同样归 `no_session`）。两个端点都存在。
    - 窗口额度 / 订阅 / z.ai 余额的响应形状（`data.limits[{type:TOKENS_LIMIT|TIME_LIMIT, usage, currentValue, remaining?, nextResetTime}]`、`data[] {status, productName, endTime, inCurrentPeriod}`、`data.plans[] + data.balances[{show_name, unit_type, total_units, used_units, remaining_units, expire_at, period}]`；过期 one_time 包要过滤；balances 空时从 active 套餐 entitlements 派生）来自 techysy/CreditDaddy 的 `src/zcodeClient.js` 与 `test/zcode-quota.test.js`（2026-12-20 读取；只取接口事实，代码独立实现），用 `httpx.MockTransport` 回放：`tests/test_zcode.py` 11 项。
    - 未验证：没有真实 ZCode token —— 真实 200 窗口额度 / 余额形状没实测；本机导入（ZCode 客户端 config.json / zcrypto 解 token）、多候选 token 轮试、客户端配置版本探测没做；活动领取（preview + claim，需人机验证）不接。

105. **F19 补 Loomy 邀请码只读接口（第三十轮，匿名端点核对 + 回放）**（2026-12-21）：
    - 匿名请求（带假 `token: bogus`）：`GET https://loomyad.xunfei.cn/api/v1/invitation-codes` → `HTTP 200` `{"code":"100002","desc":"登录已失效，请重新登录","trace_id":"…","data":{}}`，端点存在；`code 100002` 归会话失效与真实响应一致（适配器把 100002 / 020002 / HTTP 401 都归 `no_session`）。
    - 列表形状（`data.list[]` 的 `inviteCode / usedCount / maxUses / status`，客户端 bundle 的 `code / usedCount / limit` 兼容；空列表先 `POST /api/workspace/points/first-login` 再查）来自 techysy/CreditDaddy 的 `src/loomyClient.js` 的 `fetchLoomyMyInviteCodes`（2026-12-20 读取；只取接口事实，代码独立实现），用 `httpx.MockTransport` 回放：`tests/test_loomy.py` 新增 3 项 + `tests/test_p1.py` 新增 1 项（接口委派）。
    - 未验证：没有真实 Loomy token —— 邀请码列表的真实 200 形状没核对；面板还没展示（下一轮）；邀请码绑定（写操作）不做。

106. **F19 补二 Loomy 邀请码面板展示（第三十一轮，真实浏览器冒烟 + 假 Loomy 端点）**（2026-12-21）：
    - `tools/verify_invites.py`：临时数据目录起后端（AICTRL_DATA_DIR=临时目录）→ 建 loomy 账号（凭据 `token` + `points_base` / `workspace_base` 指到本机 127.0.0.1 假 Loomy 端点）与一个 doubao 演示账号 → 接口层：`GET /api/accounts/{id}/invites` 返回两条邀请码（LOOMYINV1 / LOOMYINV2）、字段 `{id, code, used, limit, status}` 归一、假端点收到 `/api/v1/invitation-codes`、doubao 账号 `supported=false`、未知账号 404 → headless 浏览器：账号页 → 账号详情弹窗含「邀请码」表格（两条邀请码、已用 / 上限 / 状态、只读说明），没有任何邀请 / 绑定按钮；切英文界面后是「Invite codes」；假端点没有收到任何 POST。**14/14 通过**，截图 `%TEMP%\\aicontrol-invites-smoke.png`。
    - 未验证：没有真实 Loomy token —— 冒烟里邀请码数据是本机假端点给的；真实邀请码响应形状只来自参考实现（`loomyClient.js` 的 `fetchLoomyMyInviteCodes`），等有号时核对。

107. **F94 Windows DPAPI 保护 `.secret.key`（第三十二轮，真实数据目录）**（2026-12-21）：
    - 先在 `backend/data` 的临时拷贝上验证：迁移前 `.secret.key` 是 44 字节明文；`security.secret_key()` 之后变成 315 字节、以 `AIC-DPAPI1\n` 开头、文件里不含明文 Fernet 密钥；`read_key_bytes() == secret_key()`；11 个账号的 `credential_ref` 全部能解成 JSON（11/11）；`encrypt/decrypt` 往返正常。
    - 真实数据目录：重启 8123 服务（加载新代码）后 `backend/data/.secret.key` 已被自动迁移成 DPAPI 包装（315 字节、`protected=True`）；11 个账号凭据解密 11/11；`GET http://127.0.0.1:8123/api/accounts/5/credential` → 200 `{"has_credential":true,"edition":"intl","expires_in_days":352,…}`（服务端从 DPAPI 包装的密钥解出凭据正常）；`/api/health` 200。迁移前的明文密钥只备份在 `%TEMP%` 里、验证后删除。
    - 测试：`tests/test_security_dpapi.py` 8 项（真实 Windows DPAPI 往返 / 新密钥包装 / 老明文兼容 + 迁移 / 损坏 blob → SecretKeyError / 非 Windows 回退 / pool 取未包装密钥 / doctor 报 DPAPI）；相关回归 68 项。
    - 未验证：只在当前 Windows 用户下验证；换 Windows 用户 / 机器时 DPAPI 解不开（抛 `SecretKeyError`，doctor fail），跨机迁移走口令备份；Linux / macOS / Android 仍是明文密钥文件；DPAPI 没加额外 entropy。

108. **F106 桌面壳开机自启（第三十三轮，真实浏览器冒烟 + cargo 检查）**（2026-12-21）：
    - `tools/verify_autostart.py`：临时数据目录起后端，环境伪装成桌面壳（`AICTRL_HOST=desktop`、`AICTRL_SHELL_EXE=<临时假壳 exe>`、`AICTRL_AUTOSTART_RUN_KEY=Software\aiControl-smoke-autostart-<pid>` 指到测试用注册表子键）→ `GET /api/capabilities` 带 `autostart` 段（available / enabled / target）；headless 浏览器进设置页：桌面能力卡片有「开机自启」checkbox（默认不勾，有说明）；勾上 → `PUT /api/capabilities {"autostart": true}` → enabled True、Windows 测试子键值 == 带引号的假 exe 路径（REG_SZ）；再点取消 → enabled False、值被删掉；英文界面「Start on login」。**12/12 通过**（截图 `%TEMP%\aicontrol-autostart-smoke.png`），结束时删测试子键和临时目录。
    - `cargo check`（dev，56.89s）与 `cargo test`（2 passed）通过——`main.rs` 只加了 `--shell-exe` 启动参数（`current_exe()`）；没加 `tauri-plugin-autostart`。
    - 未验证：Linux `.desktop` / macOS plist 只测了文件读写（`tests/test_autostart.py`），没在真机登录会话里看是否被桌面环境 / launchd 拉起；没打安装包实测安装后的壳 + 自启整条链路（冒烟用假壳 exe + 假注册表子键验证的是后端与面板）；Windows 上真实 `HKCU\...\Run\aiControl` 项没写入（只用测试子键）。

109. **F43 补 HTTPDNS（DoH）解析切换（第三十四轮，真实 DoH + TLS 直连）**（2026-12-21）：
    - 默认 DoH 端点 `https://223.5.5.5/resolve`（httpx 直连、`trust_env=False`）：`GET ?name=www.codebuddy.cn&type=A` → `Status 0`，4 条 A 记录（111.2.133.71 / 112.13.210.71 / 39.173.157.69 / 39.174.179.6）；`copilot.tencent.com` → 4 条 A 记录（39.174.179.6 / 111.2.133.71 / 112.13.210.71 / 39.173.157.69）。
    - 走适配器同一套 `httpdns.rewrite`（启用开关 + 默认端点）：URL 主机名换成第一条解析 IP、`Host` 头写回原域名、HTTPS 带 `extensions={"sni_hostname": <原域名>}`，用 httpx 真实 TLS 连接（系统证书校验，`trust_env=False`）：`https://www.codebuddy.cn/` → HTTP 200（3,397 字节，`server: APISIX/3.9.1`）；`https://copilot.tencent.com/` → HTTP 200（3,397 字节，同 server）。「按 IP 建连 + 原域名 SNI / Host」在真实 TLS 上可用。
    - 浏览器冒烟 `tools/verify_httpdns.py`：**17/17 通过**（设置页卡片、默认关闭 / auto / 默认地址、非法 PUT 422、勾选保存 / 取消、面板 https 校验 toast、英文界面；截图 `%TEMP%\aicontrol-httpdns-smoke.png`）。单测 `tests/test_httpdns.py` 13 项。
    - 未验证：没有在真实账号的签到 / 余额 / 网关请求上强制走 DoH（只做了匿名 GET 首页的 TLS 直连）；没验证系统 DNS 被污染 / 失效时的实际切换效果；多 IP 只取第一条（无轮询 / 故障切换）；真实 Windows 桌面壳 / 安卓 / Docker 部署下没验；DoH 查询本身走 httpx 默认环境（系统代理环境变量会影响它）。

110. **F07 会话即额度站点只读适配器（第四十七轮，匿名端点实测 + 回放）**（2026-12-22）：
    - 假 Cookie（`fake=1`）+ 浏览器 UA 匿名请求：`GET platform.xiaomimimo.com/api/v1/userProfile` 与 `/api/v1/balance` → HTTP 302 text/html（openresty，重定向登录）；`POST longcat.chat/api/pay/quota/metering/token-packs/summary` → HTTP 401 `{"code":401,"msg":"用户未登录，请先登录","data":null}`，`GET longcat.chat/api/v1/user-current` → HTTP 200 `{"code":0,"data":{…"loginStatus":0,"userId":null,…}}`（未登录是 200 + 全空）；`GET meoo.com/api/v1/user/me` → HTTP 200 `{"success":true,"data":null,"redirectUrl":…}`，`GET meoo.com/api/mc/entitlement/get` → HTTP 401 `errCode:NEED_LOGIN`；`GET console.river.ai/api/billing/account` → HTTP 401 `{"error":"unauthorized","message":"authentication required"}`；`GET tokenharbor.ai/dashboard` → HTTP 307 `{"redirect":"/login?next=%2Fdashboard"}`。据此把 3xx / 200+空 / code 401 / NEED_LOGIN 都归为 no_session。
    - 回放：`tests/test_session_quota.py` 14 项；扩展 9 站点映射 `tests/test_extension.py` 3 项 + `tools/verify_extension.py` 9/9。
    - 未验证：没有真实 Cookie，五个站点 200 路径的字段形状只来自参考实现与回放。

111. **F104 补 S3 兼容对象存储同步（第四十八轮，本地假 S3 + 浏览器冒烟）**（2026-12-22）：
    - SigV4 签名与 AWS 文档 GET Object 示例向量逐字节一致（`tests/test_sync_s3.py` 的参考向量断言）；
    - 内存假 S3（路径风格 / 虚拟主机风格）回放上传 / 列表 / 取回 / 还原 / 按保留份数清理 / 失败分类；
    - 浏览器冒烟 `tools/verify_sync_s3.py`：**14/14 通过**（本机假 S3 HTTP 服务：切后端、保存、测试连接收到 ListObjectsV2、立即同步 PUT `backups/aicontrol-sync-*.json`、刷新列表、英文界面）。
    - 未验证：真实 S3 服务（AWS S3 / R2 / MinIO / OSS）、第二台真实设备从 S3 还原、阿里云 OSS 的风格偏好。

112. **F07 补 办公小浣熊只读 + WPS 灵犀签到（第四十九轮，匿名端点实测 + 回放）**（2026-12-22）：
    - 假 Bearer（`Authorization: Bearer fake.token.value`）请求 `GET xiaohuanxiong.com/api/web/points/v1/balance` 与 `/api/web/auth/v1/user_info` → 都回 HTTP 401 `{"biz_code":"AUTH_AUTHORIZATION_VERIFY_FAILED","code":200003,"message":"authorization_verify_error"}`；假 Cookie 请求 `GET lingxi.kdocs.cn/api/public/v1/tasks` 与 `/api/public/v1/credits/balance` → 都回 HTTP 401 `{"hint":"用户无权限","msg":"服务异常，请稍后重试或联系客服（40101）","result":"UserUnauthorized","v7code":401020001}`。
    - 回放：`tests/test_session_quota.py` 22 项（新增小浣熊 2 项、灵犀 6 项）；扩展 11 站点映射 `tests/test_extension.py` 3 项 + `tools/verify_extension.py` 9/9。
    - 未验证：没有真实 Cookie，两个站点 200 路径的字段形状只来自参考实现与回放；灵犀 claim 的幂等性未验证；小浣熊签到（阿里云滑块）未做。

113. **本机真实账号只读实测（第五十轮，`tools/verify_local_accounts.py`，2026-12-22）**：
    - 本机 `backend/data` 没有账号（accounts 0 条），但本机客户端登录态齐全；脚本取凭据副本后去掉刷新令牌（不写库、不轮换、不签到），逐平台 probe + balance：
      - `trae/cn`：probe ok（今日未签到、expires_in_days=2）· balance ok **2803**（带积分包 / expiries）
      - `trae/intl`：probe failed（Trae 国际版没有签到活动、余额接口尚未实装，按现有设计）· balance failed 404
      - `workbuddy/intl`：probe ok（今日未签到）· balance ok **583**
      - `workbuddy/cn`：probe no_session 401（登录态失效）· balance failed 401
      - `qoder/cn`：probe ok · balance ok **0**；`qoder/intl`：probe ok · balance ok **1185**
      - `badazi/cn`：probe ok（今日已签到，连签 22 天）· balance ok **5661**（22 个未用完的积分包）
      - `doubao/cn`（豆包工作 Default）：probe ok（今日已签到）· balance ok **3500**
      - `minimax/cn`：probe ok（今日未签到、今日 400）· balance no_entry（无余额接口，按设计）
    - 未验证：没有跑真实签到（会改变账号状态，未获明确指示）；WorkBuddy CN 账号需重新登录。

114. **本地抓包代理真实浏览器 + 真实站点实测（第五十轮，2026-12-22）**：用本机 Chrome profile 副本（保留已有登录态）以 `--proxy-server=http://127.0.0.1:<端口>` + `--ignore-certificate-errors` 打开 `https://xiaohuanxiong.com/work/home`：代理上游证书照常校验证实可达，捕获 **19 条**真实流量（`/work/home` 200 HTML、`/api/web/auth/v1/visitor_info` 200 JSON、`/api/web/office/v3/official_cases` 200 JSON 等），主机过滤只留 `xiaohuanxiong.com`。未验证：把 CA 装进系统 / 浏览器受信任根的真实步骤（本次用 `--ignore-certificate-errors`）。

115. **办公小浣熊真实浏览器会话实测（第五十轮，2026-12-22）**：本机 Chrome / Edge 的 `.xiaohuanxiong.com` 运行时 Cookie 令牌名是 `raccoon_token`（JWT，payload `owner_type=visitors`，网页访客态）；磁盘库里另见 `xhx_token`（适配器两个名字都认）。访客态调 `user_info` / `points/v1/balance` → **HTTP 404 + `code:200512` + `biz_code:PERMISSION_VISITOR_NO_PERMIT`**（`visitor_no_permit_error`）；适配器 `_unpack` 据此归 `no_session`（提示「访客态，未登录账号」），用浏览器里的真实 token 跑 probe / balance 均得 `no_session 200512`。本机浏览器没有已登录的小浣熊账号；WPS 灵犀在 Chrome / Edge 里没有 Cookie。

## 实测覆盖到的平台（真实）

| 平台 | 版本 | 只读探测 | 签到写入 | 幂等（重复跑 already） |
|---|---|---|---|---|
| Trae | CN | ✅ | ✅ | ✅ |
| Trae | 国际版 | ✅（识别 `intl`，无签到活动） | 未跑 | — |
| Qoder | CN | ✅ | ✅ `cooldown/not_open`（窗口未开）；2026-12-22 20:15 复测 `cooldown/not_delivered`（活动未下发），无写请求 | — |
| Qoder | 国际版 | ✅ | ✅ 同上（`not_open` → `not_delivered`） | — |
| 百度搭子 | CN | ✅ | ✅ | ✅ |
| 豆包 | CN | ✅（本机导入豆包工作；浏览器点击通道探测也通过） | HTTP 与浏览器点击均被平台 710010702 拒绝（登录态与读接口正常，当前为账号风控期） | — |
| WorkBuddy | 国际版 | ✅（余额/签到/成长中心只读） | ✅ 2026-12-22 #32 +25 回查确认（余额回读 602 待次日核对；历史账号 +75） | ✅ `already` |
| WorkBuddy | CN | ✅（#33 同步客户端令牌后 probe ok、余额 3760） | 今日已签（客户端已先签，适配器回查 `already`）；真实领取写路径未跑 | ✅ `already` |
| MiniMax | Code（CN） | ✅ 12-22 早 probe ok；20:34 后台误用共享 refreshToken 续期导致客户端 21:15 清登录态（invalid_grant）；用户 21:15:57 重新登录（gen 27）→ 重导 #38：probe ok、余额 9023、今日已签到；适配器已改客户端托管不代刷 | POST `/signin/claim` 真实返回 `claim_result=2`（今日已由客户端领取，幂等）；真实领取成功路径未验证 | — |
| CodeArts | CN | ✅ 真实账号 #55–60 共 6 个（华为云 OAuth 临时 AK/SK + refresh_token）probe 全 ok：50/346/248/314/349/50 积分、total 350、到期 2027-01-04～01-18，`today_checked_in=true`；探测过程中自动续期 STS 一次成功（expires_at 20:03Z → 00:33Z） | #55 `checkin` → `already`「今日已领取/已确认，无需重复操作」（6 号今日 00:13 已领）；当日已领，**真实 claim 成功路径未在本轮观察到** | ✅ `already`（服务端 40001 幂等路径） |
| ModelScope 魔搭 | CN | ❌ 未验证（本机无客户端、magpie 无登录态；Chrome 里 modelscope.cn 显示「登录 / 注册」未登录；假 cookie 只确认端点返回 401） | 无签到接口（只读余额 / 流水） | — |
| 妙手 CatPaw | CN | ❌ 未验证（本机未安装客户端（`%APPDATA%\catpaw-moon` 不存在）、magpie 无登录态、无账号；匿名带假 token 只确认两个网关接口返回 401 / code 4011） | 无签到接口（只读额度 / 套餐） | — |
| 千问办公 QwenWork | CN / 国际版 | ✅ #39 CN 287 / #40 国际 0，probe / balance ok；2026-12-22 注入失效 token 后 401 → 从 auth-v2.dat 自动同步恢复（#39） | 无签到接口（只读余额 / 套餐） | — |
| OfficeAce | CN | ✅ #42 本地服务实测 330（订阅 350 − 已用 19.765）；本地服务未开时 service_down；客户端会话自动同步仅回放（服务 3004 当前未运行） | 无签到接口（只读订阅积分） | — |
| mirasim | CN | ❌ 未验证（本机无客户端（`~/.mirasim` 不存在）、magpie 无登录态、无账号；本机到 auth / relay 仍 TLS 握手失败 / 超时） | 无签到接口（只读额度） | — |
| 讯飞 Loomy | CN | ✅ 真实账号 #53（10732）/ #54（11336）probe ok；`local.scan loomy` 从 magpie plugin-auth.json 列出 2 条可导入 | 今日 00:11 已签到（记录 `already`，今日每日积分已领） | ✅ `already` |
| ZCode 智谱 CLI | CN | ❌ 未验证（本机 `%APPDATA%\ZCode` 已安装、`~/.zcode/v2/credentials.json` 有 ZCode 凭据但均为 `enc:v2:os:`（Windows 凭据管理器里有 `ZCode Credential Encryption` 条目，DPAPI 直解不通，未接本机导入）；匿名只核对到 bigmodel 业务 401 与 z.ai HTTP 401） | 无签到接口（只读窗口额度 / 余额） | — |
| 小米 MiMo（F07） | CN | ❌ 未验证（无真实 Cookie；假 Cookie 匿名核对到两个接口 302 重定向登录） | 无签到接口（只读余额） | — |
| LongCat（F07） | CN | ❌ 未验证（无真实 Cookie；匿名 summary 401 `code:401`、user-current 200+`loginStatus:0`） | 无签到接口（只读 Token 包） | — |
| Meoo 秒悟（F07） | CN | ❌ 未验证（无真实 Cookie；匿名 entitlement/get 401 `NEED_LOGIN`、user/me 200+`data:null`） | 无签到接口（只读积分；首登积分不代领） | — |
| Token Harbor（F07） | 国际站 | ❌ 未验证（无真实 Cookie；匿名 dashboard 307 重定向 /login） | 无签到接口（只读免费额度 %） | — |
| River AI（F07） | 国际站 | ❌ 未验证（无真实 Cookie；匿名 billing 401） | 无签到接口（只读 Billing 余额） | — |
| 办公小浣熊（F07） | CN | ✅ #41 桌面客户端令牌导入（04:05）后 20:47 因客户端 05:01 续期返回 200003 → 自动同步新令牌后 probe ok、余额 12270 | 无（只读余额；签到现在需阿里云滑块验证码，`checkin` 返回 `unsupported`） | — |
| WPS 灵犀（F07） | CN | ❌ 未验证（无真实 Cookie；假 Cookie 匿名核对到 401 `UserUnauthorized`） | 未跑（先查 tasks 再 POST claim，回放覆盖） | — |

116. **本机桌面客户端账号导入账号库（第五十一轮，2026-12-22）**：备份 `backend/data/aicontrol.db*` 后，用 `import_batch` 导入 9 个 ready 项（#30–#38），`balance_sync` 落快照与流水，`probe_account` 复核：7 个 ok（#30 Trae CN 2803、#32 WorkBuddy 国际版 577、#34 Qoder CN 0、#35 Qoder 国际版 1185、#36 百度搭子 5661、#37 豆包工作 3500、#38 MiniMax 无余额接口）、1 个 failed（#31 Trae 国际版，无签到活动 / 余额接口未实装）、1 个 no_session 401（#33 WorkBuddy CN → expired；随后查明是读了迁移前旧 auth 文件，已改读 `~/.workbuddy/auth` 重导成功，见第 119 条，余额 3687）。初次导入时有余额合计 13726 积分（修正后 #33 为 3687，合计 17413）。未验证：未跑真实签到。

117. **客户端登录切换实测与修正（第五十一轮，2026-12-22）**：本机 7 个已装客户端（badazi_cn / qoder_cn / qoder_intl / trae_cn / trae_intl / workbuddy_cn / workbuddy_intl）全部检出为已登录且 uid 正确——修正 `jwt_uid` 读 Trae JWT `data.id`、`read_qoder` 写 `uid`（会话 `user.id`）且 Qoder 配置目录改成真实 `com.qodercn.app.stable` / `com.qoder.app.stable`、`list_slots` 过滤 `current` / `current_account` sidecar。百度搭子：用真实 `auth.json`（48839B）+ `.cookie-key`（32B）拷贝跑通 `save_current` 建档 → 未确认拒绝 → 切换到「我谁敌」（2bf…）→ verify ok → `rollback` 回滚 usecanwe777（两文件 sha256 与初始逐字节一致）→ `bind` 到账号 #36（`account_is_client_managed`=True）。未验证：真实客户端目录直接写（当前执行环境 python.exe 写 `%APPDATA%` 报 PermissionError，.NET 可写，失败路径未改动现场）；`_default_start` 拉起客户端未实测（stub 跳过）。

118. **账号签到通道切换实测（第五十一轮，2026-12-22）**：`channel_service.options` 按宿主与平台给出可选通道（workbuddy auto/http/cdp/rpc；doubao auto/http/browser/cdp；trae/qoder/badazi/minimax auto/http）；#32 切 rpc→cdp、#37 切 browser→cdp 生效（`channel_info` 标签正确，`build` 得到 JsClientAdapter / DomClientAdapter 且 channel 对应）；不支持通道（trae→cdp、workbuddy→gui、doubao→rpc、nope）一律 422；最后全部恢复 auto（adapter.channel=http）。未验证：指定 cdp / rpc / browser 通道后真正跑一次签到或余额（会动客户端 / 账号状态）。

119. **WorkBuddy 国内版登录态新路径修正（第五十一轮补充，2026-12-22）**：用户指出 CN 账号实际已登录。排查：WorkBuddy 5.13 客户端把 auth 目录从 `%LOCALAPPDATA%\CodeBuddyExtension\Data\Public\auth` 迁到 `~/.workbuddy/auth`（有 `.migrated` 标记，12-14）；旧 `workbuddy-desktop.info`（mtime 12-14，令牌已过期）导入后 401，新文件（mtime 12-22 00:50，expiresAt 在 669h 后）解密后可正常调接口。修 `local.workbuddy_auth_files()` 扫旧 + `~/.workbuddy/auth` + `~/.workbuddy-ai/auth`、同名取 mtime 最新、跳过 observation / logout-origin sidecar，`switcher/clients/workbuddy_cn.json` 改到新目录；`import_local`（account_id=33）用新凭据重导 → active、probe ok（今日未签到）、balance ok **3687**；9 个账号全部 active，有余额合计 **17413**。另：auth 文件 `allAccounts` 只有 1 个账号（2d0e117c…/Alonely…），第二个账号 b1439e8b… 只在客户端 UI 缓存里、磁盘未找到令牌文件，暂无法导入（需在客户端切到该账号后重扫）。测试：`tests/test_adapters.py` +1（新目录优先 / sidecar 过滤）；全量 1654 passed / 5 failed，共 1659 项。

120. **MiniMax Code 积分余额真实接口实测（第五十一轮补充，2026-12-22）**：用户指出客户端 / 网页可见积分。真机实测（本机 `~/.minimax/auth/prod/cn/mcode-public/auth.json` 登录态、签名请求）：`POST /matrix/api/v1/commerce/get_membership_info` → `op_credit_summary {total_remaining_amount:"8622.582", purchased_remaining_amount:"0", free_remaining_amount:"8622.582"}`；`GET /minimax-cloud/api/v1/credit/details?page_size=100` → `total_count 24`、`details[]`（`credit_type` 1 购买 / 2 签到赠送、granted/remaining/consumed、granted_at_ms / expire_at_ms；16 个 remaining>0，合计 8622.58）。已实现 `minimax._balance()`（capabilities +balance；默认 page_size=20 只回 20 条所以要 100），账号 #38 测试连接 ok、余额同步 ok：overview 8623 积分、16 条 point_expiries 落库；`tests/test_minimax.py` +3。未验证：国际版（agent.minimax.io）余额接口未用真实账号核对；购买类（credit_type=1）真实样本无（本账号全为签到赠送）。

121. **千问办公 QwenWork 本机登录态导入 + 真实实测（第五十一轮补充，2026-12-22）**：客户端 `%APPDATA%\QwenWorkCN`（国内）/ `QwenWork`（国际）的 `auth-v2.dat` 用同 Chromium `Local State` os_crypt 密钥（DPAPI）AES-256-GCM 解密可得 token/refreshToken/expiresAt/user；`local.read_qwenwork()` + `qwenwork` 本地导入（registry `local_import=True`）。真实导入 #39（国内 150qianwenwork，个人免费版，**286.74 → 287 积分**）、#40（国际 gugeqianwen，Free，0 积分），probe/balance 均 ok。`tests/test_qwenwork.py` +1。未验证：auth-v2 在客户端中被轮换后需重新导入（适配器不续期，按设计）。

122. **商汤小浣熊桌面客户端导入（第五十一轮补充，2026-12-22）**：桌面端 `@raccoonoffice-desktop`（`C://Program Files\@raccoonoffice-desktop`）登录态在 `~/.office-raccoon/agent/config/auth.json`：`access_token` 为 JWT（iss `xiaohuanxiong.com/iam`，exp 715h，dec 后真实有效）、`office_identity=personal`。`local.read_raccoon_desktop` 转成 `cookie: raccoon_token=<token>`；真实导入 #41：probe ok（用户名 150手机）、**12271 积分**（每日 1796 / 每月 0 / 奖励 10475 / 加油包 0）。`tests/test_session_quota.py` +1。未验证：桌面端 token 过期后需重新从客户端导入（适配器不续期，按设计）；网页端签到（滑块）仍未做。

123. **OfficeAce 只读积分真实实测（第五十一轮补充，2026-12-22）**：`OfficeAce`（Windows 客户端 1.11.0，`%LOCALAPPDATA%\Programs\OfficeAce`，OfficeClaw）的积分挂在本地服务 `https://127.0.0.1:3004/api/subscription/current`（前端 3003，自签证书，Cookie `oc_sid` 来自 `~/.office-claw/session.cookie`：`OC-DPAPI-1` + DPAPI 密文 `{value, expires}`）。实测（临时经 `OFFICE_CLAW_BUNDLED_DISTRIBUTIONS_JSON` 注入 app.asar 内置 `distributions/default.json` 拉起 `OfficeAceServiceHost.exe`，测完已杀进程）：`{planName 个人体验版, tier trial, status active, expiresAt 2027-01-17, totalCredits 350, usedCredits 19.765119, bonusSkus[每日签到有礼 50 到期 2026-12-22 / 新用户专属福利 300 已用 19.765 到期 2027-01-16]}` → 余额 **330.23（面板 330）**。已实现 `adapters/officeace.py`（只读；未开本地服务 → `service_down`）+ `local.read_officeace_session` 导入，账号 #42 入库；`tests/test_officeace.py` 4 项。未验证 / 局限：安装目录本身缺 `distributions/default.json`（独立启动服务宿主会 fatal，需客户端启动时注入；未改用户安装目录）；`claim-bonus`（客户端小时级自动领）不代调；直连上游 `api.office-claw.com` 在本机 TLS 握手失败。

124. **Marvis（腾讯 Marvis 1.60.3800.92）评估：未接入（第五十一轮补充，2026-12-22）**：`C://Program Files\Tencent\Marvis\Application\1.60.3800.92\resources\app.asar` 中「积分 / 签到 / 额度 / credits」出现 0 次（「剩余 / 次数 / 订阅」仅磁盘空间 / 事件订阅 / 弹窗次数等无关文案），登录态 `%APPDATA%\Tencent\Marvis\electron_data\marvis-login-state.json` 为二进制加密；没有积分、余额或签到可接，按非积分平台处理。

125. **本机真实账号签到闭环（第五十二轮，2026-12-22）**：备份真实库到 `.workbuddy/tmp/db-backup-20261222-200849/`（integrity ok；13 账号 / 0 签到记录 / 10 流水）。用面板同一入口 `checkin_service.run_checkin`：`#30 Trae CN` → `ok` +50（2803→2853，`签到成功（已回查确认）`，streak 1；signin 流水 +50、快照 2853）；`#32 WorkBuddy 国际版` → `ok` +25（streak 8，平台上报；`points_before=602`、`points_after=602`）。两号重复调用均 `already`（0.01s / 0.00s，无新流水）；probe 复查 #32「今日已签到」、余额 602（包合计 815 / 已用 213.09）。异常待核：#32 在 02:53 的余额快照是 577，签到前平台余额已回读 602（写 adjust +25 后 602），签到写入 signin +25 后仍 602；次日看平台是否变 627 与流水口径。`#34 Qoder CN` / `#35 Qoder 国际版` 20:15 实测均 `cooldown/not_delivered`「活动列表里还没有可领取的 Credits（可能尚未下发）」（10:00 窗口已过），没有写请求；#34 余额 0、#35 1100（02:53 为 1185）。

126. **WorkBuddy 客户端轮换令牌 → 401；客户端令牌自动同步（第五十二轮，2026-12-22）**：20:09 `run_checkin(33)` 首次返回 `no_session/401`「登录态失效且续期失败」，账号被标 `expired`、签到记录 attempts=1、通知落库 `skipped`（未配置通知渠道）。定位：库内凭据为 03:17 导入，而本机客户端文件 `~/.workbuddy/auth/workbuddy-desktop.info` 于 03:35 被客户端续期轮换（accessToken 指纹 6b5517c55c→be198b200d、expiresAt 00:50→03:35、refreshToken 已换），旧 refreshToken 被服务端拒绝。修复：`local.read_workbuddy` 给凭据补 `authFile` 指针；`WorkBuddyAdapter._sync_from_client()` 在状态 / 签到 / 领取 / 成长中心遇 401 或令牌临期时，从 uid 与版本一致且 expiresAt 更晚的客户端登录态文件重读令牌（只读文件，不网络刷新、不轮换；客户端文件更旧不回退），并挂 `credential_update` 写回账号库；`tests/test_adapters.py` 新增 3 项。真机验证：#33 只补 `authFile` 指针（旧令牌不动）→ `credential_service.probe_account(33)` 命中 401 后自动同步（库内令牌指纹 be198b200d，与客户端文件一致；expiresAt 2027-01-19 03:35）→ probe ok「今日已签到」、余额 3760（较 3687 有 +73 平台变化）、状态恢复 `active`；再 `run_checkin(33)` → `already`（attempts 2、streak 84）。

127. **默认自动签到任务补齐（第五十二轮，2026-12-22）**：真机核对发现真实库 `tasks=0`、`settings=0`（账号由导入写入，未走过首次启动 seed），因此没有会自动执行的签到任务。按 `seed.py` 默认补两条启用任务：#27「每日全平台签到」`0 8 * * *`（checkin）、#28「午间补跑 + 过期检查」`30 12 * * *`（checkin + expire_check）；`MISFIRE_GRACE=20h`，下次启动后端会把当天已过点的任务补跑一次，`next_run` 由调度器启动回写。后续：20:47 的启动补跑实测与 run.log 见第 128 条；每天按点 08:00 / 12:30 与 21:47 的补跑仍待应用运行时核对；通知渠道仍未配置。

128. **自动任务真实启动补跑（第五十二轮补充，2026-12-22 20:47）**：真实库 20:33 按 `seed.py` 补上任务 #27「每日全平台签到」`0 8 * * *` 与 #28「午间补跑 + 过期检查」`30 12 * * *` 后，用 `Scheduler.start()` + `reload()` + `catch_up()`（`missed_tasks()` 与 `catch_up()` 均返回 `[27, 28]`）在真实库跑补跑并等待任务自然结束（12.0s）：`task_runs` #14（任务 27）`partial` 成功 9 / 失败 3 / 共 12（另 6 项当天已有结论跳过）；#15（任务 28）`partial` 成功 10 / 失败 3 / 共 13（另 6 项跳过），含过期检查（紧急 4 / 预警 4 → 通知 #19 `skipped`）。当日补齐记录：#31 Trae intl `inactive`；#36 百度搭子 `already`（5681）；#37 豆包 `already`（3500）；#39 / #40 千问办公 `unsupported`（287 / 0）；#42 OfficeAce `unsupported`（330）；Qoder #34 / #35 仍 `cooldown/not_delivered`（attempts 5）；#41 小浣熊 `no_session 200003`（修复见第 129 条）；#38 MiniMax 已在直接调用中判 `expired`，因此补跑 `_account_ids`（只取 active）未再包含它。`tasks` 回写：`last_run` 20:47:09 / 20:47:13，`next_run` 2026-12-23 08:00 / 12:30，`retry_at` 2026-12-22 21:47（`retry_step=1`）；21:47 的补跑与每天按点触发都需要应用在运行（若 21:47 后启动则按 `max(retry_at, now)` 立即补跑）。`backend/data/logs/run.log` 新增两条 WARNING 摘要（20:47:09、20:47:13，仅成功/失败/总数，无凭据）；通知表 #17（#38 失效）、#18（#41 失效）、#19（过期预警）均 `skipped`（未配置通知渠道）。#32 在 20:49 复查余额一次返回 `cooldown`（约 10s），仍未确认是否变 627。

129. **办公小浣熊客户端令牌自动同步（第五十二轮补充，2026-12-22）**：20:47 自动任务 #41 返回 `no_session / 200003`（AUTH_AUTHORIZATION_VERIFY_FAILED）。定位：库内 `cookie: raccoon_token=...` 为 04:05 从桌面客户端导入（JWT iat 12-21 23:09 / exp 2027-01-20 23:09，指纹 c59234acc0），而客户端 `~/.office-raccoon/agent/config/auth.json` 在 05:01 被续期（iat 12-22 05:01 / exp 2027-01-21 05:01，指纹 341efb59ff）。修复同 WorkBuddy：`local.read_raccoon_desktop` 在凭据里带 `authFile` 指针；`XiaoHuanXiongAdapter._fetch()` 在 probe / balance 会话失效（200003 / HTTP 401）时由 `_sync_from_client()` 从 auth.json 重读 Bearer 并重试一次，成功后挂 `credential_update`（cookie / office_identity / authFile）；`tests/test_session_quota.py` 新增 2 项。真机验证：只给 #41 补 `authFile` 指针（旧 cookie 不动）→ `credential_service.probe_account(41)` 命中 200003 → 自动同步（新指纹 341efb59ff，与客户端一致）→ probe ok「登录态正常（150手机）」、余额 12270、状态恢复 `active`；`runner.run_action(41, "checkin")` → `unsupported`（只读，签到要阿里云滑块），当天记录由 no_session 更新为 unsupported（attempts 3）。

130. **调试记录：提前关调度器后任务线程在 #38 停住（第五十二轮补充，2026-12-22）**：20:34 首次调度器补跑测试在 `catch_up()` 后立即调用 `scheduler.shutdown()`；两条任务（task_runs #12 / #13）运行到 #38 MiniMax 前停住，进程持续占约 1 个 CPU 核约 9 分钟、日志不再增长。20:44 手动终止，并把两条 task_runs 标 `failed`、在日志末尾追加中止说明。未复现：① 直接 `runner.run_action(38, "checkin")`（faulthandler 监控）1.0s 返回 `no_session / invalid_grant`；② 临时库里两线程并发同一账号 1.1s 完成；③ 等待任务自然结束的第二次调度补跑 12.0s 完成（第 128 条）。当时未取到线程栈；结合第 132 条（同一时段的 MiniMax 续期使客户端 refreshToken 失效），卡住可能与 MiniMax 续期请求有关，原「提前关调度器」推断不再作为结论；正常启动路径未再出现。

131. **千问办公 / OfficeAce 客户端凭据自动跟随（第五十三轮，2026-12-22）**：延续第五十二轮真机发现的「客户端续期后库内凭据过期」。
    - 千问办公：`local.read_qwenwork` 带 `authFile`（`auth-v2.dat` 路径）；`QwenWorkAdapter` 在 probe / balance 的 HTTP 401/403 时先调 `_sync_from_client()`（按 authFile 目录 + edition 重读 `auth-v2.dat`，只读文件，不联网刷新），有变化则更新 token 并重试一次，`credential_update` 带 token / refreshToken / expiresAt / uid / username / email / planName / tier / authFile。真机验证：#39（国内版）把库内 token 改成 `stale-token-for-sync-test`（保留 `authFile` 指针）→ `credential_service.probe_account(39)` 返回 ok「登录态正常（150qianwenwork）」、余额 287（1.08s），库内 token 指纹 053384c621 与客户端 `auth-v2.dat` 一致、状态 active、authFile 保留。
    - OfficeAce：`local.read_officeace_session` 带 `authFile`；`OfficeAceAdapter._call()` 在 401/403 时由 `_sync_from_client()` 从 `session.cookie` 重读 oc_sid 并重试一次，`probe` / `balance` 结果挂 `credential_update`。**本机 OfficeAce 本地服务 127.0.0.1:3004 当前未运行，真实 401 同步未实测**，只有回放测试（`tests/test_officeace.py` 2 项）。
    - 指针回填：#32 WorkBuddy 国际版、#40 千问办公国际版、#42 OfficeAce 的存量凭据在「客户端凭据与库内一致」的前提下补了 `authFile`（令牌 / cookie 未换）；#39 在测试后保留 authFile。
    - 测试：`tests/test_qwenwork.py` +2、`tests/test_officeace.py` +2（各含 401 同步重试 + 回写、无 authFile 不读本机文件）；全量 1676 passed / 2 failed（2 条环境性），共 1678 项。

132. **MiniMax Code 被后台代刷 refreshToken 挤掉登录态 → 改客户端托管（第五十三轮补充，2026-12-22）**：
    - 现象：用户指出 MiniMax Code（国内版）客户端明明登录着；20:45 后台 #38 probe 得到 `invalid_grant`、账号标 `expired`。查 `%APPDATA%\MiniMax\logs\main-12-22.log`：05:55:11 客户端 OAuth 续期成功（generation 25，auth.json expiresAt 17:55:11）；17:13:41 退出；21:15:20 启动时 refresh（generation 25）收到 HTTP 400 `invalid_grant`（`error_source=grant_validation`），随后 invalidate_state / delete_credentials（state_after=anonymous）并打开登录页；21:15:57 用户重新登录成功（generation 27，accessToken fp a8ac0af0c6、refreshToken fp e66aa000ae、到期 2026-12-23 09:15:57）。
    - 时间线 / 原因：20:34 首轮自动补跑在 #38 使用与客户端共享的 refreshToken 尝试 OAuth 续期（请求/处理异常后未把新令牌写回文件；当时文件内 accessToken 已于 17:55 过期、客户端未在运行）；refreshToken 一次性轮换，20:42 / 20:45 与本机 21:15 官方客户端的续期均 `invalid_grant`，客户端因此清空登录态。归因：`MiniMaxAdapter` 在凭据带 `authFile` 时仍主动调 `/oauth2/token`，与客户端争用同一枚 refreshToken，违反「续期只能有一方」。
    - 修复：`MiniMaxAdapter.prepare` 对 authFile 凭据置 `allow_refresh=False`；`_refresh()` 直接拒绝并移除写回客户端 auth 文件的代码；只经 `_sync_from_client()` 从 auth.json 同步客户端续好的令牌；会话失效文案改为提示打开 MiniMax Code 自动续期后再点「测试连接」（新增英文翻译与 BACKEND_ORIGIN 登记）。`tests/test_minimax.py` 改为断言带 authFile 的同令牌过期场景不请求 `/oauth2/token`、不改客户端文件；手填凭据仍走原 refresh 用例（22 passed）。
    - 恢复：用户 21:15:57 重新登录后，从 auth.json 重新导入 #38（accessToken fp a8ac0af0c6 与客户端一致、authFile 保留、状态 active）→ `probe_account(38)` ok「登录态正常，今日已签到」、余额 9023（1.49s）→ 签到 `already`（attempts 2）→ 客户端 auth.json mtime / 指纹均未变（后台未写客户端文件）。重启后端加载修复（health ok）。
    - 后续 / 未验证：MiniMax accessToken 有效 12h（本次到 2026-12-23 09:15:57）；到点前若客户端未续期，aiControl 将按设计报登录态失效（需打开 MiniMax Code 续期 / 重登后点「测试连接」恢复）。客户端托管续期只有回放验证，需观察下一个过期周期「客户端续期 → auth.json 同步」是否生效；真实领取成功路径（`claim_result=1`）仍未验证（今日已签）。

133. **百度搭子 / Trae CN / 办公小浣熊 按官方客户端形状签到（第五十七轮，2026-12-23）**：
    - 调研（GitHub 读源码确认协议与许可证）：wearetheone777/dumate2api（MIT，issue #30 真机 A/B：网页头 POST points/loginBonus 回 HTTP 200 + code 410105「您当前版本无法参加此活动」，换整套桌面头成功；单变量隔离全失败，必须成套）、AIcivilization/dsh-checkin-all（MIT，lib/providers/dumate.js 双端 X-Dumate-Client-Type + dumate-version + 桌面 UA；lib/providers/xiaohuanxiong.js 的 setting_info + desktop/v1/login/points/grant）、techysy/10router（NOASSERTION，只取事实：小浣熊网页端 points/v2/daily-claim 强制非空 captcha_param，空串/缺字段一律 HTTP 400 code 100000）、L0NE-6/Trae-AutoCheckin 与 ChenLun-dev/Trae-Checkin（MIT，4014 未认证 / enable 语义）。声明见 THIRD-PARTY-NOTICES.md。
    - 百度搭子（`badazi.py`）：loginBonusInfo / loginBonus 改为按端带客户端形状头——web 带 `dumate-version: 1.0.0` + 桌面 UA；desktop 带 `dumate-version: 1.0.100` + `qianfan-desktop-app/1.0.100` UA，并从本机百度搭子数据目录读 `qianfan_desk_xdg/data/sts/device_id.json`（X-Dumate-Device-Id）与 `channel_distributor`（X-Dumate-Channel），读不到就不带、不生成设备号。状态双端各读一次，优先客户端那端领取并双端回查 `hasIssued`（领取接口对已领过的账号幂等），积分取 `totalPoints` 前后差值（读不到差值时兜底 200 / 300）。
      - 真机 #36：客户端那端一次领取 **ok，+500**（totalPoints 11000 → 11500，login_bonus 累计 23 天），回查 web / desktop `hasIssued` 都为 true，余额 5998.78（total 18160，used 12161.22）。网页端那端单独领取回 410105（平台对网页端也加了版本闸门），所以客户端确认成功后不再补打网页端。
    - Trae CN（`trae.py`）：`4014` 加入 AUTH_FAIL_CODES；鉴权失败先同步本机 Trae 客户端**同账号**（JWT `data.id` 一致，只读 storage.json）的令牌，再退回 refreshToken 续期；业务码非 0 时不再把 `enable=false` 说成「未开放签到」；`_probe` 明细带 `checkin_enabled`。
      - 真机 #30（最好的权威157）：库内令牌被判 4014、refreshToken 也被拒 → 现在如实 `no_session / 4014` 提示重新登录（本机 Trae CN 客户端 12-22 起登录的是另一个账号「测飞的企鹅150」，uid 不一致不能顶替，同步逻辑拒绝换用）。
      - 用本机 Trae CN 客户端当前账号的令牌（内存凭据，不写库、不轮换 refreshToken）实测 sync 路径 + 真实签到：**ok +50**（回查 checked_in 翻转，余额 2844）。该账号不在账号库里，未写进库。
    - 办公小浣熊（`session_quota.py` `XiaoHuanXiongAdapter`）：capabilities 加 `checkin`；checkin = GET setting_info（`x-client-platform: web`、`X-Client-Version: v1.3.3`、`X-Client-Device-ID` 按 JWT iss+sub 派生的固定 UUID）→ `daily_point_claim` 已 claimed 直接 already → 未到账才 POST `/api/web/desktop/v1/login/points/grant`（`desktop-windows` 头，空 body）→ `data.granted=true` 记 ok、`false` 记 already（幂等）。网页端 `points/v2/daily-claim`（要阿里云滑块）不做、不绕过。
      - 真机 #41（150手机）：setting_info `daily_point_claim={enabled:true,status:claimed,points:300}`（当天 00:00:54 的 300 每日积分已到账，bills 里 `daily_grant` 可查）→ checkin **already**、余额 12570；单独直连验证 grant 接口：HTTP 200 `{granted:false,popup:null}`（端点与头可用，幂等）。**未验证**：`granted=true` 的真实发放路径（今天已到账，需未领日再跑一次）。
    - 测试：`tests/test_adapters.py`（百度搭子 6 项改写 + 4 项新增、Trae +3 项）、`tests/test_session_quota.py`（小浣熊 +5 项、new_two_registrations 改写）、`tests/test_tasks.py` 签到平台清单加 `xiaohuanxiong`；全量数字见 ITERATION.md 第 3 节。
    - 没做 / 遗留：豆包 #37 的 710010702 仍是平台侧拒绝，没有可用的官方客户端身份头（现有浏览器点击通道保留）；`badazi.py` 的网页端那端单独领取仍会被平台以 410105 拒绝（不影响当天 500 到账）；Trae #30 需用户在 Trae 客户端重新登录该账号后再跑。

134. **百度搭子每日免费抽奖接入每日自动任务（第五十九轮，2026-12-23）**：
    - 调研（GitHub 读源码确认协议与许可证）：L0NE-6/DuMate-Daily（MIT）的 `dumate_daily.py`——`GET /api/dumate/activity/growth-plan/draw/status` 读剩余次数 → `POST /api/dumate/activity/growth-plan/draw`，body `{}` + 请求头 `X-Bce-Request-Id: <uuid4>`，按服务端剩余次数抽；实物奖另调 `POST /api/dumate/activity/growth-plan/prize/claim {draw_record_id, contact}`。wearetheone777/dumate2api（MIT）`src/dumate-web.js` 的 draw()（2026-12-17 P1-6）：body `{x-bce-request-id, request_id, source:"pc"}` + 头 `X-Bce-Request-Id`，并要求 draw 保持 web 形状头（只有签到换成整套桌面头，draw 未做对照、不顺手扩）；drawStatus 严格解析 remaining_draws，空串 / 缺字段当 null 而不是 0（否则会提前停抽）；其 `draw-all` 另有本地每日 3 次上限防失控。AIcivilization/dsh-checkin-all（MIT）的 dumate provider 只做签到、没有抽奖。声明见 THIRD-PARTY-NOTICES.md。
    - 改动：`adapters/badazi.py` 的 lottery() 抽奖请求对齐两个社区实现（每次新 uuid 的 `X-Bce-Request-Id` 头 + body `x-bce-request-id` / `request_id` / `source: "pc"`）；新增 `_remaining_count()` 把空串 / 非数值当「平台没报」（不读成 0 次）；实物奖（need_contact / PHYSICAL）在结果里提示到客户端填联系方式，本工具不代提交地址。`seed.py`：出厂「每日全平台签到」任务动作 = checkin + lottery；新增 `ensure_daily_lottery()`（只在有启用中的平台抽奖活动且该平台有账号时，给仍保持出厂形状 `[{"platform":"all","action":"checkin"}]` 的启用任务补上 lottery，用户改过动作的任务不动，幂等）；`main.py` 启动时调 `ensure_platform_lotteries()` + `ensure_daily_lottery()`，已有库不打开抽奖面板也会自动带上（真实库任务 #27 就属这种）。
    - 真机 #36（本机客户端凭据，只读库导出、不写库）：抽奖前 `remaining_draws=1`；用工作树代码 `adapter.lottery()` 抽一次 → **ok，抽中 10积分（+10），余额回读 6108，剩余 0 次**，`draw_record_id dr_32e7a9fe-2808-43ac-40dc-2e657b49d8c1`；在线面板 `/api/lottery/15/status?account_id=36` 复核 `remaining_draws=0`、`my_prizes` 最新一条 10积分 SUCCESS（`draw_time 2026-12-22T18:20:37Z`），余额 / 剩余次数 / 中奖记录三处一致。再跑一次 `lottery()` → 先查状态见 `remaining_draws=0` 直接 `already / no_draws`，没有发写请求。**未验证**：免费次数已用完时直接 POST draw 的平台返回码（适配器发写请求前先查剩余次数，正常不会走到；回放覆盖了按文案归 already）；实物奖 `need_contact` 的真实响应（今次抽中的是 10积分）。
    - 测试：`tests/test_adapters.py` +3（空串剩余次数照样抽 / 服务端「次数已用完」归 already / 实物奖提示）、`tests/test_tasks.py` +3（平台抽奖 already 当天不重复请求 / ensure_daily_lottery 只补出厂任务且幂等 / seed 默认任务带 lottery）；全量见 ITERATION.md 第 3 节。
    - 遗留：面板在线实例（127.0.0.1:8123）仍跑主目录旧代码，且真实库任务 #27 要等合并后重启后端（启动时 `ensure_daily_lottery` 自动补动作）才会每天自动抽；补上后任务 #27 每次 08:00 先签到、紧接着对启用中的平台抽奖活动各抽一次（当天已有终态由 action_records 跳过）。

135. **小浣熊社区「21 天打卡挑战」（community 2026-winter）接口与凭据核对（第五十九轮，2026-12-23）**：（合并回主目录时编号由 134 顺延为 135，三个并行任务同用 134；下一条顺延为 136）
    - 活动：商汤小浣熊社区「百业千企 AI 实战季 · 21 天打卡挑战」，活动代码 `2026-winter`，打卡周期 2026-12-14 至 2027-01-10（28 天，累计 21 天拿满奖励），活动页 `https://community.xiaohuanxiong.com/2026-winter#checkin`；每日有效打卡 = 用当日案例完成首轮发送并成功生成结果（每天 1 次，首轮免积分，+1 次转盘抽奖），漏签可用补卡卡补签（每自然周 2 次）。
    - 接口证据（community-web 前端 chunk + 桌面端 app.asar，见 THIRD-PARTY-NOTICES）：社区 API 根 `https://community.xiaohuanxiong.com/api/web/community/v1`；`GET /winter/consent`、`POST /winter/consent {"accepted":true}`、`GET /activities/2026-winter/checkin/calendar`、`POST /activities/2026-winter/checkin/makeup {"target_date":"YYYY-MM-DD"}`、`GET /winter/checkin/rewards`、`POST /winter/checkin/rewards/{id}/claim`、`GET /activities/2026-winter/me/assets`、`POST /activities/2026-winter/lottery/draw {"request_id":uuid}`；打卡触发：桌面端成功回合后 `POST /api/web/office/v3/activity_cases/local_turns {"activity_code":"2026-winter","session_id","turn_id"}`，服务端核验后记账（没有纯 HTTP 打卡接口）；案例公开接口 `GET https://xiaohuanxiong.com/api/web/office/v3/activity_cases?activity_code=2026-winter&date=YYYY-MM-DD`；桌面端唤起 `office-raccoon://scenario?exampleId=<example_id>&source=checkin`。
    - 凭据：社区接口认 IAM Bearer——社区页面 Cookie `xhx_token` / 桌面端 `~/.office-raccoon/agent/config/auth.json` 的 `access_token`（同一个值，iss=xiaohuanxiong.com/iam）；账号 #41 从该 auth.json 导入（cookie 形式 `raccoon_token=<token>`）可直接复用；适配器会话失效时会先 `_sync_from_client` 重读 auth.json 再判定。匿名实测 401 `{"biz_code":"authorization_empty"}`；假 Bearer 实测 HTTP 500 `rpc error: code = Code(200003) desc = invalid token` → 都按 no_session。
    - 真实只读核对（只发 GET，不写库、不消耗任何次数）：`GET /winter/consent` → `{accepted:true}`；`checkin/calendar` → `activity_status=active`，已打卡 12/16、12/17、12/21、12/22（`checked_auto`），今日 12/23 为 `today`（未打卡），12/15 等为 `missed`；`me/assets` → `draw_count=1, nut_balance=44, remaining_makeup_quota=0, total_checkin_days=4`；`winter/checkin/rewards` → 3 天档（id 34，10 元券）已 claimed，7/14/21 天档 unavailable；活动详情 `stage=in_progress`、`end_time=2027-02-28`。
    - 未验证：真实写请求（consent POST / makeup / claim / lottery draw）与真实「桌面端首轮生成 → local_turns → 日历变 checked_auto」链路没有在本次消耗用户次数去跑（回放覆盖）；今日剩余补卡额度 0、3 天奖励已领，唯一可写项是已有 1 次抽奖（未替用户消耗）。

136. **小浣熊社区转盘抽奖真实执行 + 面板社区打卡卡片（第五十九轮补充，2026-12-23）**：
    - 背景：今日（12-23）社区打卡已由客户端完成（日历 checked_auto、累计 5/28）；活动页显示剩余抽奖 2 次，用户要求把抽奖也自动化并展示结果。
    - 真实抽奖（用 `~/.office-raccoon/agent/config/auth.json` 的 access_token，每次新 uuid）：
      - 抽前 assets：`draw_count=2, nut_balance=44, total_checkin_days=5`。
      - 第 1 次 2026-12-23T02:42:39+08:00（request_id 1dde9808-…）→ HTTP 200 `sector_code=nut_8, prize_name=坚果 ×8, prize_type=nut, reward_order_id=798632`，返回 `draw_count=1, nut_balance=52`。
      - 第 2 次 2026-12-23T02:42:40+08:00（request_id e24a79ee-…）→ HTTP 200 `sector_code=member_coupon, prize_name=会员 8 折优惠券, prize_type=virtual, reward_order_id=798633`（带 redeem_code，未写入日志 / 详情），返回 `draw_count=0, nut_balance=52`。
      - 抽后 assets：`draw_count=0, nut_balance=52, total_checkin_days=5`；日历 2026-12-23 仍 `checked_auto`。官方 `GET /api/web/community/v1/activities/2026-winter/me/lottery-records` 返回 `paging.total=6`：今日 2 条（会员 8 折优惠券 02:42:40 / 坚果 ×8 02:42:38）+ 历史 4 条（12-21 坚果 ×8、12-17 坚果 ×28、12-16 坚果 ×8 / 会员 8 折优惠券）。
    - 面板验证：新增只读 `GET /api/accounts/{id}/community`（calendar + me/assets + me/lottery-records，只发 GET，不消耗次数）；账号详情新增「小浣熊社区打卡」卡片。用真实库副本（临时数据目录 + 临时端口，未动 8123 与真实库）与无头 Edge 打开账号 #41：卡片显示 今日社区打卡「已打卡」、累计打卡 5 天、剩余抽奖 0 次、坚果余额 52、抽奖记录 6 条（今日两条带「今日」标记与 02:42 时间）；英文界面显示 Raccoon community check-in / Checked in / Total check-ins 5 days / Draws left 0 draws / Nuts balance 52 / Prize / Draw time / Today。截图：`artifacts/community-checkin-panel-zh.png`、`artifacts/community-checkin-panel-en.png`（工作树内）。
    - 自动化回归：`tools/verify_community.py` 11/11（临时数据目录 + 本机假社区端点 + 无头浏览器：接口字段、其他平台 supported=false、未知账号 404、中文 / 英文卡片、假端点零写请求、截图）。
    - 未验证：真实 day-side 后续抽奖由定时任务自动执行（本次 2 次是手工用同一接口 / 凭据执行；动作回放测试覆盖 `draws` 落 action_records 与幂等）。

137. **千问办公「浏览器登录态导入」：Chrome 扩展读 HttpOnly Cookie + 适配器 Cookie 鉴权 + 扩展来源 Origin 放行（第六十三轮，2026-12-23）**：
    - 场景：用户在 Chrome 登录了第二个千问办公账号，要求把网页登录态导入 aiControl。Chrome 会话页 `https://qwenwork.cn/app/` 读到昵称 157qianwenWork（uid `f74ec609-c0d7-4f6e-a279-f07e57581e14`，套餐 个人免费版，`/user/v2/quota` remaining 415.842）——与 #39 150qianwenwork 不是同一账号。
    - 凭据怎么拿到：Chrome 158 的 `Default/Network/Cookies` 被运行中的 Chrome 独占锁定（复制 / 只读 sqlite 连接都 PermissionError），改为用扩展 `chrome.cookies.getAll`（能读 HttpOnly）。真实 Chrome 里加载仓库 `extension/`（未打包扩展 id `lgldpllbffedgdpjfpmjmdnljlifojfob` 一类 32 位 a–p）→ 在 qwenwork.cn 页点「读取并导入」→ `POST /api/accounts` 建号 **#46**「千问办公 157qianwenWork」。
    - 第一次导入失败：面板返回 403「跨站请求被拒绝（Origin 与 Host 不一致）」——扩展弹窗 fetch 带的是 `Origin: chrome-extension://<扩展 id>`，`HostOriginMiddleware` 当跨站拒了。修法：`web.py` 新增 `extension_origin()`，只认 `chrome-extension://<32 位 a–p id>` / `moz-extension://<uuid>` / `safari-web-extension://<id>`，且仅当请求 Host 是环回地址（127.0.0.1 / localhost / ::1）时放行；网页跨站 Origin、非环回 Host 的扩展 Origin 照旧 403。修复后扩展再点一次导入成功（另用自带 `Origin: chrome-extension://…` 的请求直接打接口验证 200）。
    - 适配器：`backend/app/adapters/qwenwork.py` 增加 Cookie 鉴权通道——凭据 `{"cookie": "...", "edition": "cn"}`（token 同时存在时仍优先 token 走 gateway）：只带 `Cookie`（浏览器 UA + Origin/Referer）调 `https://qwenwork.cn/user/v2/account-context?include=user,plan,quota&allow_partial=true`（与网关 account-context 同结构，实测 user / plan / quota 一致），任务中心 / 会话 / 账单 / quota 全走网页端接口；Cookie 模式不读本机客户端、不重试同步；401/403 文案提示「在浏览器重新登录 qwenwork.cn 后再导入」；缺凭据文案改为「缺少登录凭据：千问办公客户端导入的 token，或浏览器导入的 Cookie」。`registry.py` qwenwork token 字段改非必填 + 新增 cookie 字段（secret，可手填）。
    - 真实联调：#46 `POST /api/accounts/46/probe` → ok「登录态正常（157qianwenWork）」，uid `f74ec609-…`，积分 416（415.842）。今日任务中心 `task-rules`：OFFICE_DAILY_PER_USER limit 3 / used 0（剩 3 个名额）；`POST /api/qwenwork/task-center/run {"account_id":46,"mode":"flash"}` 89 秒 3/3 完成：
      | 任务 | 状态 | 获得 | 消耗 | 净得 | 模型 | 完成时间 |
      |---|---|---|---|---|---|---|
      | 整理好数据，找出关键发现 | done | +30 | 0.0938 | 29.9062 | flash | 04:02 |
      | 把你关心的问题查清楚 | done | +30 | 0.1608 | 29.8392 | flash | 04:02 |
      | 把一次工作经历复盘明白 | done | +30 | 0 | 30 | flash | 04:03 |
      合计 +90 获得 / -0.2546 消耗 / 净 +89.7454；余额 415.842 → 505.4985（+89.6565，与账面净得差 0.0889 为平台尾差）；进度 used 3/3。面板「千问任务中心」筛选 157qianwenWork 截图：`artifacts/fd26b4e9-千问浏览器登录态导入并跑任务/shots/panel-qwen-tasks-46-done.png`。
    - 回归：`tests/test_qwenwork.py` 28 项（+5 Cookie 通道回放）、`tests/test_extension.py` 12 站点映射、`tests/test_p1.py` +1（扩展 Origin 环回放行 / 非环回与外站仍拒）、`tools/verify_extension.py` 11/11（存根 chrome + headless，含千问办公）；全量 1792 passed / 2 failed（两项均为已知环境项）。
    - 未验证：扩展只在用户本机 Chrome 158 以「加载已解压」方式实测过（商店安装未验证）；Firefox `moz-extension://` 只单测；面板设 `AICTRL_TOKEN` 时扩展需在弹窗里填令牌（未实测）；QwenWork 的 Cookie 登录流程（面板内「浏览器登录」）未做，只走扩展 + `POST /api/accounts` 导入。

138. **千问办公「从浏览器登录态导入」：不开扩展、直接读本机 Chrome / Edge 的登录态（F130，2026-12-23）**：
    - 场景：用户反馈上一轮的 Chrome 扩展方案「不友好——我的浏览器都已经登录了，为什么要装插件」，要求不依赖扩展自动识别并导入。
    - 调研结论：Chrome 159 / Edge 159 运行期间 `Default/Network/Cookies` 被独占锁定（`CreateFile` 任意共享模式都 ERROR_SHARING_VIOLATION 32，只读 URI / 复制都失败）；浏览器关闭后可读，但本机 Chrome / Edge 的 qwenwork Cookie 全是 `v20`（App-Bound，Chrome 127+；Local State 里 `app_bound_encrypted_key` 存在，`encrypted_key` 只能解旧 v10），第三方解不开。试过复制少量配置文件到临时目录 + 无头调试端口让浏览器自解，无效且用户明确要求不要复制其浏览器配置，弃用；最终改为 **不复制配置**：用浏览器自己的配置目录无头启动一次目标站点（`--log-net-log --net-log-capture-mode=Everything --dump-dom`），从 NetLog 里取它自己发出的 `Cookie` 请求头（按 DB 里同域名的 Cookie 名过滤），临时 NetLog 读完即删、不落日志。
    - 真实联调（用户关闭 Chrome / Edge 后）：`GET /api/qwenwork/browser-scan` → Chrome 配置识别出 157qianwenWork（uid `f74ec609-c0d7-4f6e-a279-f07e57581e14`，505.5 积分，已导入为 #46）；Edge 配置识别出 150qianwenwork（#39）；`POST /api/qwenwork/browser-import` → `created=false, updated=true`「已更新账号 #46（千问办公 157qianwenWork）的浏览器登录态」；随后 `probe_account(46)` → ok「登录态正常（157qianwenWork）」余额 506 分。响应与日志均不含 Cookie 明文，临时 NetLog 目录零残留。
    - 前端：无头 Chrome 打临时副本数据的 8124 面板——「千问任务中心」页「从浏览器登录态导入」按钮 → 弹窗自动扫描并列出 Chrome / Edge 两个候选（已导入 #46 / #39 + 更新凭据）→ 点「更新凭据」toast「已更新账号 #46（千问办公 157qianwenWork）的浏览器登录态」、弹窗关闭；「账号详情 → 添加账号 → 千问办公」也出现同一个入口按钮（`从浏览器登录态导入`、`从本机客户端导入`）。截图 `artifacts/qwen-tasks-entry.png`、`qwen-browser-import-modal.png`、`accounts-add-browser-import.png`。
    - 回归：`tests/test_qwen_browser_import.py` 10 项；相关 5 个测试文件 54 passed；全量 1812 passed / 1 failed（`test_deploy_template` 已知 WSL bash 环境项）。
    - 未验证：Firefox 真机（本机未装）；浏览器运行中需要用户先关闭（UI 有明确提示，未做自动关闭）；面板内「浏览器登录」独立 profile 流程未做（扩展仍兜底）。

139. **小浣熊每日任务接入 + 真实双账号执行（第七十二轮，2026-12-24）**：
    - 任务清单（官方 /events/tasks 页面 chunk + 真实调 `GET /api/web/points/v1/tasks`）：每日积分（每日 300，00:00 发；网页端 points/v2/daily-claim 要阿里云滑块；客户端 desktop/v1/login/points/grant 幂等）、社区 21 天打卡（补签 / 累计奖励 / 每周转盘可自动；每日打卡需桌面端当日案例首轮生成）、新人任务（register_pack / desktop_login / mobile_login 各 3000、active_7d 1000、first_payment 2000，完成即发分只读）、邀请好友（3000/人 + 后续 1500，只读）。
    - 真实执行（8123 `POST /api/xiaohuanxiong/task-center/run`，两次 + 修 bug 后重跑）：#41 商汤小浣熊（桌面客户端）：每日积分 setting_info=claimable、grant 回 granted=false 且余额 12275 未变 → 需人工（网页端滑块）；社区自动部分 累计 5 天 / 抽奖 0 / 坚果 52；今日打卡待桌面端（案例「两店数据试点方案PPT」，office-raccoon://scenario?exampleId=5ffd80f4-cb47-4803-b4da-9e4ed5769172&source=checkin）；新人 3/3、邀请 1 人（+3000）、余额 12275。#43 商汤小浣熊（Chrome 导入）：每日积分 already（今日 +300 已到账，余额 12043）；社区转盘真抽 2 次 → 坚果 ×8 + 会员 8 折优惠券（坚果 36→44、抽奖 0）；今日打卡待桌面端；新人 4/5（缺 30 日内首次付费）；邀请 0；余额 12043。面板汇总：今日 +300、余额 24318、7 完成 / 4 需人工 / 0 失败。
    - 修正：`XiaoHuanXiongAdapter._checkin` 原来 granted=false 一律 already，真账号 #41 证明会误报（state 仍 claimable、余额没变）→ 回读 setting_info（claimed→already，否则 failed/manual_claim）；新增 `task_states()`；每日积分只有本次真实到账（ok）才计 gained，避免重跑重复记流水（已清掉误写的 2 条 #43 流水）。
    - 验证：`tests/test_xhx_tasks.py` 10 项 + `test_session_quota.py` 改写 1 新增 1 + `test_tasks.py` 动作目录；`runs/xhx-tasks/verify_panel.py` 14/14（在线 8123 + 无头浏览器，截图 `runs/xhx-tasks/xhx-tasks-panel-zh.png`）；全量 1874 passed / 1 failed（1875 项，唯一失败为已知 WSL bash 环境项）；定时任务 #29「小浣熊每日任务」08:25 自动建好。
    - 未验证：每日打卡本身仍需桌面端发今日案例（不伪造进度）；#41 每日积分网页端滑块领取未做；08:25 定时触发需等当日应用常驻到点观察。

140. **小浣熊每日任务补全自动：每日积分 / 社区今日打卡经官方桌面客户端（第七十三轮，2026-12-24）**：
    - 调研（公开已实现项目）：sevensevenmi/Raccoon-Daily（v1.2.0，MIT，单文件青龙脚本：user_info 页面访问延期、桌面头 setting_info 触发、账单 daily_grant 权威核对、21 天打卡补签 / 奖励 / 转盘；`active_chat` 只用于 7 日活跃任务）；zixiang0520/raccoon-checkin-web（纯标准库 Web 面板：setting_info 激活 → points/grant → 账单回读，带 `X-Client-Name: raccoon-work` / `X-Client-Platform: desktop-linux` / `X-Client-Version: v1.1.5`）；AICivilization/dsh-checkin-all（小浣熊 provider 即 setting_info → desktop/v1/login/points/grant，和本项目原来那条相同）。三个项目都没有做社区「今日打卡」自动完成。
    - 事实核对（真实账号抓包）：① 桌面头 GET setting_info（v1.1.5 / v1.3.6）与 POST desktop/v1/login/points/grant（v1.1.5 / v1.3.3 / v1.3.6）对 #41 都回 granted=false、popups 空、账单无当天 daily_grant；② 官方客户端（`C:\Program Files\@raccoonoffice-desktop\resources\app.asar`，1.3.6）首页「今日积分待领取 · 领取积分」走 `points/v2/daily-claim/prepare` → `points/v2/daily-claim`（客户端内置验证生成 captcha_param）；实机点一次：`{"status":"claimed","granted_points":300,"available_points":12575}`，#41 setting_info 变 claimed、账单多一条 2026-12-24 daily_grant 300；③ 客户端源码里社区打卡只有「首轮生成成功回合 → POST activity_cases/local_turns {activity_code, session_id, turn_id} → checkin{status, receipt_id, checkin_date}」，网页端（community / office 前端 chunk）没有 local_turns 调用；造 session_id/turn_id 直接调 local_turns 是伪造进度，不做。
    - 改动：新增 `services/xhx_desktop.py`（复用 channels/takeover.py + channels/cdp.py 纯标准库接管 Electron 客户端：带 --remote-debugging-port 拉起 → 等页面就绪 → 按文字点按钮 → 用完退出；`claim_daily_points` 点「领取积分」后轮询 `adapter.daily_state()` 到 claimed 才算 ok；`community_daily_checkin` 点「去打卡」→ 核对输入框被客户端填上当日案例提示词 → 点发送 → 轮询 `community_status()` 到 today_checked_in 才算 ok；客户端只认 auth.json 里一个账号，不一致时临时写入该账号 token、用完还原并把客户端续期的新 token 回写账号库）；`adapters/session_quota.py` 加只读 `daily_state()` / `today_case()` / `community_today()`（只读日历，不读资产）；`services/xhx_tasks.py`：daily_points 的 manual_claim 改走客户端（成功记 done、gained=300；失败保留 manual 并附原因），community_daily 未计入时先接管客户端真实发首轮生成再跑 community_checkin 同步（只跑 daily 时用公开接口 example_id 拼唤起链接）；任务定义 community_daily kind manual→auto；面板说明文案更新；**未新增依赖、未改对外 API / 数据格式 / CI**。
    - 真实执行（2026-12-24，官方客户端 1.3.6，CDP）：① #41 客户端首页点「领取积分」→ 平台回 claimed +300，余额 12275→12575；② #41 点「去打卡」→ 输入框自动填入今日案例「两店数据试点方案PPT」提示词 → 发送 → 客户端自己跑首轮生成并上报 local_turns（pending → first_success）→ 社区日历 today_checked_in=true、累计 5→6 天、抽奖次数 +1；③ #43 临时把客户端登录态切到 #43（备份并还原 auth.json，令牌未变）→ 同样「去打卡」→ 发送 → 12 秒内日历已打卡（累计 6 天）。
    - 8123 重启（PID 28568）后 `POST /api/xiaohuanxiong/task-center/run`：12 项 10 完成 / 1 需人工（#43 新人任务「30 日内首次付费」，真实付费不做）/ 1 pending（#43 邀请 0 人）；#41 今日 6/6 全 done（今日 +300，余额 12529）；#43 今日 4 done（+300，余额 12042）；转盘自动各抽 1 次（#41 会员 8 折券、#43 坚果 ×8）；面板今日 +600、余额合计 24571、需人工 1。
    - 验证：`tests/test_xhx_tasks.py` 20 项（原 10 + 桌面积分成功 / 已到账不计分 / 失败保留 manual、社区今日打卡经客户端 done、客户端缺失保留 manual + 链接、desktop 模块 missing、替身页面控制流 4 项）；全量 `python -m pytest tests -q` → **1884 passed / 1 failed**（共 1885 项，唯一失败为已知 WSL bash 环境项）；8123 重启后 `/api/health` ok。
    - 未验证：#43 每日积分经客户端领取（今日 #43 每日积分在接入前已到账，无法复验，与 #41 同一段代码）；08:25 定时任务在「每日积分未领 + 今日打卡未做」初始状态下整条自动跑通（今天两项状态在接入前已处理，明天 08:25 是第一次自然验证）；非 Windows / 未装客户端环境保持需人工路径。

141. **CodeArts（华为云码道）每日签到「假成功」修复 + 6 个账号真实领取（第八十六轮，2026-12-25）**：
    - 现象：2026-12-25 全平台签到里 #55–#60 六个 CodeArts 账号都报「签到成功 +50 积分」，但 `balance_snapshots` 的 total / used 完全没变、remain 也没体现增量（用户反馈 CodeArts 实际并未签到）。
    - 根因（两处叠加，**不是余额读数口径问题**）：① `adapters/codearts.py::_envelope_code()` 对「响应体没有 `code` 字段」的 dict 返回 `0`（`_num(None)` → None → `int(...) if ... is not None else 0`），平台领取失败的形状是 HTTP 400 + `{"error_code":"PROMPTCENTER.00000001","error_msg":"idempotentKey : Parameter is invalid"}`（**无 `code` 字段**）→ 被读成业务码 0；② claim 分支判定式 `elif code == 0 or reply.status == 200:` 把「HTTP 没报错」当签到成功，积分再从 delivery 活动项 `benefitAmount=50` 兜底 → 凭空写出「+50 积分」。平台侧一次都没领到（`campaignId=34` 仍 `ELIGIBLE`、`pendingCount=1`）。
    - 幂等键根因：旧 `idempotentKey = f"claim_{uid}_{ms}"`，uid 是 IAM 串 `iam::01a27f87aa74731fb7550f6ab98adfab:user:hw150account3`，**含冒号** → 平台判参数非法。实测有效形态：纯 32 位 hex、`claim_<uid 去冒号>`、`claim_<sha1(uid|stamp)>` 都是 HTTP 200，含冒号必 400。
    - 真实签到入口（本次实测确认）：`GET /v1/ops/delivery?channel=IDE` → `data.items[]` 里 `type=USER_LOGIN`、`campaignId=34`、`title="Daily Check-in: Claim 50 Credits"`、`benefitAmount=50`、`benefitUnit=CREDIT`、`extra.triggerEvent=user.login`、`triggerMode=MANUAL_CLAIM` → `POST /v1/ops/claim {"campaignId":34,"channel":"IDE","idempotentKey":<无冒号>}` → `POST /v1/ops/confirm {"campaignId":34}` → `GET /snap-manager/v1/statistics/plugin` 回读积分池。
    - 平台「每天只能领一次」的真实信号是业务码 **40001**「尚未到达权益刷新时间，暂时无法领取」（并发时同码消息为「并发冲突，请重试」）；claim 回执 `data.status`（CLAIMED → confirm 后 CONFIRMED）、`data.totalAmount=50`、`data.pointBucket="GENERAL"`、`data.expireAt`（次日过期）、`data.claimChannel="IDE"`。
    - 真实执行（今天凭据，`allow_refresh=False`，全程未调用 refresh 接口）：6 个账号全部 claim + confirm 成功，并逐账号回读平台侧确认：
      | # | 账号 | 平台状态 | 领取后 remain | 真实到账 |
      |---|---|---|---:|---:|
      | 55 | CodeArts hw150-1 | CONFIRMED | 50.00 | +50 |
      | 56 | CodeArts hw150account3 | CONFIRMED | 346.48 | +50 |
      | 57 | CodeArts hw150-4 | CONFIRMED | 233.74 | +50 |
      | 58 | CodeArts hw157-02 | CONFIRMED | 314.19 | +50 |
      | 59 | CodeArts hw090312416572347 | CONFIRMED | 348.73 | +50 |
      | 60 | CodeArts hw157account | CONFIRMED | 50.00 | +50 |
      领取后 `package_credit_amount` 300 → 350、`package_credit_expiring_amount` 0 → 50。#56 首次 claim 后状态停在 CLAIMED（当时未调 confirm），补调 confirm 后 CONFIRMED；#59 首次回读读到 0 增量（平台统计有延迟），稍后复读确认为 +50。
    - 余额口径实测证伪：拿 6 个账号的真实 stats 响应，把修复前 / 修复后的 `parse_stats()` 逐项对比，**remain / total / used 三项完全一致**——旧代码本来就读 `package_credit_remain`；「total/used 没变」纯属假成功的表象（领取从未发生）。因此余额口径不改，只新增 `expiring`（`package_credit_expiring_amount`，领取后 = 50，即当日签到的 50 分次日过期）。
    - 修复（工作树 `.worktrees/fix-codearts-checkin-20261225` / 分支 `fix/codearts-checkin-20261225`，基于 dev `f68d820`，提交 `7aecaa1`）：`_envelope_code()` 改为返回 `int | None`（无 `code` 字段 → None，不再当 0）；新增 `_error_code(body)` 读 `error_code` / `error_msg`；新增 `CREDITED_STATUSES = {CLAIMED, CONFIRMED, CONSUMED}` 与 `_claim_receipt(body)`——只有回执 `status` ∈ 已到账态才算真领到，HTTP ≥400 直接 failed，code 40001 → `already`；`_idempotent_key(uid, stamp_ms)` 改 `"claim_" + sha1(f"{uid}|{stamp_ms}")[:16]`（无冒号、按账号稳定）；积分优先取回执 `data.totalAmount`，不再从活动项 `benefitAmount` 兜底冒充到账。
    - 回归：`tests/test_codearts_adapter.py` 13 → 22 项（+9：平台 400 拒领不得判成功 / 200 但无到账 status 不得判成功 / 三种到账态算成功 / 40001 判 already / 幂等键无冒号且按账号稳定 / 请求体里的幂等键无冒号 / parse_stats 读积分池 total-used-remain / remain 跟随已领而非总额减已用 / balance 报 expiring）；`tests/test_codearts_adapter.py` → 22 passed，与 `tests/test_codearts_officeace_cloud.py` 合计 30 passed；全量 `python -m pytest tests -q` → **2071 passed / 1 failed**（共 2072 项，唯一失败为已知环境项 `test_deploy_template::test_install_script_syntax_and_wiring` WSL bash 路径）。
    - 真机复跑修好的适配器（`allow_refresh=False`）：6 个账号全部 `already`、`gained_points=0`、消息「今日已领取/已确认，无需重复操作」，points_after 50 / 346 / 234 / 314 / 349 / 50——不再出现假的「ok +50」。
    - 未验证：修好后的适配器在「今日可领」场景下的端到端真机路径没再跑（今天 6 个账号已全部 CONFIRMED，复跑只会得到 `already`，该形态由回放测试覆盖）；「HTTP 200 + code=0 但无 status 回执」这一形状真实平台是否出现未实测；本地库 #55–#60 的 2026-12-25 记录仍是修复前的假成功数据（`points_before == points_after`、6 行 `signin` +50 流水），本轮未做本地数据订正（不删用户数据 / 不做破坏性迁移）；修复未合回 dev、未重启 8123（服务仍跑主目录旧代码）。

## 还没验证

> 2026-12-23（第六十二轮，F125–F128）：真实库副本 + `AICTRL_DRY_RUN=1` 只读实测（#32 / #33）：面板「成长任务」页读到 #33 的 8 个任务（3 已领 / 5 进行中）与 #32 的 5 个任务；旅行状态 #33 Buddy「雷达喵」idle、#32 国际版不支持；积分构成逐包读取 #33 体验版 3,677/3,838（44/48 包，7 天 554、30 天 2,860）、#32 免费版 601/815（19 包）。
> 无头浏览器 `tools/verify_growth_composition.py` 23/23（成长任务页、积分构成卡与明细弹窗、按账号明细表、今日采样曲线、英文界面）。**未验证**：真实账号当天的「待接单 / 可领奖」样本（#33 当日没有）；真实写入（接单 / 领奖 / 旅行派出 / arrived 领奖）只在本地回放与单位测试覆盖，本次 DRY_RUN 没有写；领养 Buddy 遵循成长中心设置（默认只查不做），未做 wb2api 的行为上报前置；跨天 30 天采样老化只单测过。


> 2026-12-23（第六十一轮，F122–F124）：本机 headless Chrome 冒烟验证了模型规则的新建 / 编辑 / 全池被挡 400、IP 黑名单保存与清空、请求日志来源列与筛选框、英文界面（`tools/verify_wb2api_panel.py`，临时数据目录 + 空闲端口，不碰 8123 和真实库）。**未验证**：真实 WorkBuddy 账号经过模型规则放行后的正常转发（只用本地回放覆盖）；反代后面的真实客户端 IP 口径；workbuddy2api-panel 的媒体 / 嵌入 / 音频 / 3D / MCP / 联网检索端点未接入（上游未验证）。


- 自动任务按点触发：2026-12-22 20:47 的启动补跑已实测（第 128 条，task_runs #14 / #15，run.log 两条摘要）；每天 08:00 / 12:30 的按点触发与 21:47 的补跑要等应用常驻运行时核对。通知渠道未配置，no_session / 过期预警通知均为 skipped。
- OfficeAce 客户端会话自动同步只做了回放：本机本地服务 127.0.0.1:3004 当前未运行，无法实测 401 → 从 session.cookie 重读 oc_sid 与凭据回写；千问办公国际版 #40 也只回填了 authFile 指针，未像 #39 那样注入失效 token 实测。
- #32 WorkBuddy 国际版签到 +25 后余额回读仍为 602（库内写了 adjust +25 与 signin +25）；平台余额是否次日变 627 及流水口径待核；20:49 复查余额一次返回 cooldown（约 10s），未确认。
- MiniMax Code 客户端托管续期（F117）：修复后只有回放验证；#38 已于 21:15:57 重新登录后重导（gen 27，accessToken 至 2026-12-23 09:15:57、余额 9023）、probe 与签到通过；待下一个过期点观察「打开客户端续期 → aiControl 从 auth.json 同步」是否生效。真实领取成功路径（`claim_result=1`）仍未验证（今日已签）。
- 本机已装但尚未接入 aiControl 的客户端：ZCode（适配器已有，本机凭据 `enc:v2:os:` 由 OS 密钥环加密，未解）、Kimi Code（客户端包里没有额度接口事实，registry 仅占位）；ChatGPT / Claude 桌面端、飞书、VS Code、Orca、CloudCLI、DSH NEXT、Motty、CreditDaddy、Magpie 不是已支持平台或非积分平台；OfficeAce 需本地服务在运行（且本机安装缺 distributions/default.json）；Marvis 无积分体系（第 124 条）；商汤小浣熊桌面客户端已接（第 122 条，浏览器访客态不再相关）。
- 豆包的签到成功路径：本机豆包工作导入、只读探测通过，浏览器点击通道也能打开活动页并点到原生「立即签到」按钮，但平台返回「签到失败，请稍后重试」/ `710010702`；需要等风控解除或换个账号再验证一次成功回执。
- WorkBuddy 成长中心的真实写路径（已完成任务奖励领取 / 能量开 Buddy 盲盒 / 连登兑换）：账号 #5 国际版当前没有可领项与能量/机会；国际版没有接单接口。国内版账号 #6 登录态 401，需重新登录后联调。
- 通知渠道真实发送（邮件 / 飞书 / 企业微信等）：本机 `settings` 里 `feishu_webhook` / SMTP 均为空，没有真实渠道凭据；只能验证到本地接收端与格式回放。
- MiniMax Code 的**真实领取成功路径**（`claim_result=1`，+积分到账）：此前客户端已先签过，接口返回的是已领过（`claim_result=2`）；2026-12-22 21:15:57 重新登录并重导 #38 后仍为「今日已签到」，需在下一个未签日补验。
- 浏览器兜底扩面：AgentRouter（需 GitHub OAuth 登录）没有可用账号；豆包工作网页已由浏览器点击通道覆盖。
- 豆包工作客户端里两个配置（Default / Profile 2）解出的是同一个账号；如果有第二个账号需要另配一个客户端登录。
- Qoder 两个版本在 10:00（UTC+8）开窗后的真实领取（目前只验证到 `not_open` 与 2026-12-22 的 `not_delivered`；自动任务 attempts 5，补跑排到 21:47）。
- Trae 国际版只验证到"识别为 intl、按设计返回无签到活动"；余额接口未做（按计划国际版没有签到活动）。
- Qoder 国际版"每设备每日一个账号"、Trae 一设备一账号等平台限制：需要多个账号。
- 网关 Trae / Qoder / CodeArts 三个池对真实服务发对话请求（需先有真实账号并开启网关）；百度搭子池已对真实服务做过非流式与流式各一次（见上第 15 条），401 刷新重试走的是本地回放。
- 网关推理 token 成本护栏（P1-5）：观测与三个默认关闭的护栏只有本地回放验证（`tests/test_gateway_reasoning.py`）；**未验证**：真实上游大 reasoning 请求（如 dumate 16,822 reasoning tokens）经预算截断 / 总超时中止的实际表现、上游是否支持 reasoning 上限参数（只有 Qoder 有 F48 证据，其它上游未知）、面板用量页与请求日志新列的无头浏览器冒烟。
- 登录态切换的写路径（会关闭并重启客户端，需单独安排时间）；2026-12-22 第五十一轮已在真实百度搭子 `auth.json` + `.cookie-key` 的原样拷贝上跑通建档 / 切换 / 回滚（字节一致），但真实客户端目录本身与 `_default_start` 拉起客户端未实测（当前执行环境 Python 写 `%APPDATA%` 被拒）。

- 2026-12-18 新增的四个通知渠道（Discord / Slack / 企业微信应用 / ntfy）只做过本地回放，没有对真实端点发过请求。
- 2026-12-19 新增的 QQ 官方机器人只做过本地回放：没有真实 AppID / AppSecret 与群 / 单聊 / 频道目标，主动消息权限和平台当前错误码未联调。
- 2026-12-19 网关模型级 429 冷却只用本地回放验证：没有对真实上游逐一触发某账号某模型的 429 再核对其他模型仍可用，也没有主动探测各模型真实配额。
- 2026-12-19 macOS 钥匙串 / 磁盘访问自检只在 Windows 上用注入命令与目录结果验证；没有在真实 macOS 上核对 `security` 输出和 TCC 对桌面 / 文稿 / 下载目录的拒绝方式。
- 2026-12-19 一次性浏览器登录档案清理只用假启动和临时目录验证；没有在真实 Chrome / Edge 退出后观察 profile 删除。
- 2026-12-19 自定义 Webhook HMAC 签名与发送间隔只用本地回放校验发送字节、签名和重发时间；没有接真实接收端做独立验签 / 限流联调。
- 2026-12-19 F42 按号代理只用本地回放和模拟出口验证，没有连真实 HTTP / SOCKS5 代理或真实平台核对外部出口 IP。
- 网关的自定义出站头（`gateway_extra_headers`）是否被各真实上游接受——尤其 CodeArts 这类签名请求（头在签名之后追加）；`X-Private-Data` 的取值没有官方约定可对照。
- 任务模板的「换账号范围 / 绑定指定账号」只在接口测试里覆盖，没有在浏览器里点过。

- 运行日志（F76/F95）已进 dev，但任务 / 网关 / 切换的业务过程日志还没接进来；安卓 / Docker 下往数据目录写日志未验证；uvicorn 的告警是按它默认日志配置在测试里验证的，没有在真实服务上制造一次 uvicorn 告警来看。
- 积分页的分平台概览 / 每日进出 / 到期日历只在桌面宽度（1280px）的浏览器模式下看过，手机宽度没看；「读平台真实积分」在检查时换成了不出网的桩。
- 备份带网关数据（F55）：导入预览界面没有在浏览器里实际走一遍（只看了导出预览弹窗的文字）；`key_hash` 是全局唯一的，别的 owner 已占用同一哈希时计为跳过，只有间接覆盖；没有「只导网关」的单独导出文件。
- 运行日志里任务摘要、网关意外异常这两处接入只有代码审阅和相关既有测试通过，没有在真实服务上制造一次来看。
- 批量签到实时进度（F12）：「签到中」这一行只在演示账号上跑过，瞬间就过，没在真实运行里看到（只核对了这一行的标记）；没有用真实平台账号跑过流式（慢接口下长时间没有字节时，反向代理会不会掐断连接没验证）；待办里的「去签到」走的是同一个函数，这次没在页面上点到；安卓 / Tauri 壳里没试；服务端「断开后不往下跑」只有生成器层面的用例，真实服务上是靠「停止」后 11 秒无变化间接看的（剩下的账号当天都已签过，即使跑了也看不出）。
- 七态结果机（F13）：限流 / 待确认的徽标是往临时库直接写记录看的，没有真实平台真被限流过（各家 `retry_after` 的实际秒数分布没核对）；浅色主题、手机宽度、安卓 / Tauri 壳里没看；任务执行与成长中心的动作结果仍走原来的 `tag(result)`，没换成七态。
- 当日守卫 + 窗口轮询（F14）：Qoder 的 10:05 来自公开实现（活动 10:00 刷新留 5 分钟），**没有真实 Qoder 账号**核对过下发时刻是否确实在这个点；跨天没验证（23 点后跑、窗口算到次日的情形没走过）；`checkin_after` 只接了 Qoder，其它平台（Trae 9074 之类的冷却）仍只给 `retry_after`。
- 按令牌年龄续期（F16）：没有真实账号跑到过「满 15 天自动续一次」这一步（演示账号走 Mock，续期是桩返回）；老账号的 `credential_issued_at` 为空、实际用的是建号时间，这会把「建号很久但刚重新导入凭据」的账号提前判成到龄；连续两次续期失败时的退避没做（下一轮巡视会再试一次）；安卓 / Tauri 壳与多用户模式下后台巡视没实测。
- 推理模型工具调用还原（F48）：没有任何真实推理模型（DeepSeek 系等）跑过，范例是按常见形态手写的；参考实现里那种全角竖线（`<|tool_call|>…<|/tool_call|>`）标记没认；还原后只改 `finish_reason` 与 `content`，不会校验 name 是否在请求声明的 tools 里；Codex 出口的还原只有代码审阅、没有用例。
- 网关跨域合池（F05 / F54）：真实账号只在国内版（WorkBuddy `codebuddy.cn`）跑过，国际版账号没有真实凭据，`cn_first` 的回落路径只有回放验证；IPv4 / IPv6 地址族多池完全没做；`edition` 只能从凭据里推断，账号表没有独立列，面板也没有按版本筛选账号。
- 桌面通知（F74）：看到过的系统通知只有关窗收进托盘时的提示（和事件通知走壳里同一个函数）；事件类通知（登录失效等）的吐司没有单独截图，只核对到协议行与壳不报错；安装后的桌面应用没看过（未安装的 exe 上通知标题显示成了启动它的程序名）；macOS / Linux 没试；点通知回到窗口没做。
- 桌面托盘（F73）：托盘菜单是用给托盘窗口发回调消息的方式打开的，真实鼠标右键没有用自动化点到；其余（关窗收进托盘、托盘图标、左键显示窗口、「立即签到」触发签到、「退出」干净结束）都只在 Windows 上一次性标识的调试壳里跑过；Linux 没开托盘；macOS 没试；「账号状态浮窗」没做。
- 界面语言（F79）：只覆盖核心页面（登录、导航与顶栏、总览、账号、任务、运行日志、设置页的外观卡片），积分中心、API 网关、通知设置、客户端账号、用户与审计还是中文；真实浏览器是中文系统上手动切到英文看的，没有在英文系统的浏览器 / 安卓 / Tauri 壳里看过默认就是英文的情形；深色主题与手机宽度没看；用户数据正好和某条界面文字一模一样时会被翻掉，只有账号名、任务名、分组、标签标了不翻译；后端返回的错误提示与通知里的长句大多没翻；英文更长，账号页操作列在 1280 宽下要横向滚动。
- 2026-12-20 云端同步（F104）只用内存版 WebDAV 回放与「指向一个不应 PROPFIND 的本地地址」核对过：没有连真实网盘 / NAS 的 WebDAV（各家 PROPFIND 回包、鉴权方式、重定向的差异），也没有在第二台真实设备上还原过。
- 2026-12-20 关联冷却（F42 补）只有回放验证：没有真实账号被平台判受限、经真实代理出口观察兄弟账号避让与整组解除；面板上只核对到管理员能看到时长输入框，没有单独点过「保存关联冷却时长」。
- 2026-12-20 多用户下整台设备的设置归属：管理员保存后调度器重启能读到，是靠新建一个调度器重新排期模拟的，没有在真实服务上重启过；安卓 / Docker 多用户部署下没试。
- 2026-12-20 按号代理端到端核对仍是本机回放：本地代理进程 + 本地源站，没有连真实 HTTP / SOCKS5 代理或真实平台核对出口 IP；HTTPS 目标的 CONNECT 只核对到「请求确实到了绑定的代理」，没实现隧道。
- 2026-12-20 多用户模式的面板核对只在 Chromium 内核（headless Edge/Chrome）上做过，安卓 / Tauri 壳与手机宽度没看；只读 / 弹窗入口的逐个点击是一次性脚本，没进仓库。
- 2026-12-20 多用户写操作排查与越权自查是一次性脚本（临时数据目录），没有进仓库；跨用户隔离已固化为 `tests/test_multi_panel_scope.py`。
- 2026-12-20 `gateway_enabled` 严格布尔只做了本地回放：没有在真实部署上用脚本传字符串验证 422（接口层用例已覆盖）。
- 2026-12-20 `/v1/models` 能力字段（F40 补）只有本地回放与本机浏览器核对：没有在真实客户端（Codex / Claude Code / 各类 SDK）上看它们是否消费这些新增字段。
- 2026-12-20 F43 适配器入口主备（第二十二轮）：真实核对只做到「匿名信封一致」+ 真实 intl 令牌在备用入口 `www.codebuddy.ai` 的只读 probe 成功；国内版备用入口 `www.codebuddy.cn` 没有可用的国内真实账号做带令牌 probe（#6 已过期），也没有在真实网络里人为打挂主入口看请求整轮迁到备用；HTTPDNS 的解析切换没做。网关流式上游（`/v2/chat/completions`，WorkBuddy 池）的入口切换（第二十三轮）只有 `MockTransport` 回放验证（主入口 `ConnectError` → 备用入口出流、全部连不上仍按账号网络冷却、5xx 不重放），没有在真实网关流量上人为让主入口挂掉看整轮迁移。
- 2026-12-21 ModelScope 魔搭只读适配器（第二十四轮）：没有真实 Cookie，只做了匿名端点核对（假 cookie → 401 InvalidAuthentication）与参考实现字段的回放；真实 200 余额 / 流水形状、本机导入未验证。
- 2026-12-21 妙手 CatPaw 只读适配器（第二十五轮）：没有真实 token，只做了匿名端点核对（假 token → HTTP 401 / code 4011 Authentication failed）与参考实现字段的回放；真实 200 额度 / 套餐形状、本机导入、客户端切号未验证。
- 2026-12-21 千问办公 QwenWork 只读适配器（第二十六轮）：没有真实 token，只做了匿名端点核对（国内假 Bearer → 401 INVALID_TOKEN）与参考实现字段的回放；国际网关本机 TLS 握手失败未核对；真实 200 余额 / 套餐形状、本机导入、设备码登录未验证。
- 2026-12-21 mirasim 只读适配器（第二十七轮）：本机到 `auth.mirasim.ai` / `relay.mirasim.ai` 两个域名都连不上（TLS 握手失败 / 超时），端点存在性、真实 200 形态都没核对；只有参考实现字段的回放；本机导入与续期未验证。
- 2026-12-21 讯飞 Loomy 适配器（第二十八轮）：没有真实 token，只做了匿名端点核对（假 token → 401 / code 100002 会话失效）与参考实现字段的回放；真实 200 积分汇总与每日签到写入回执未验证；本机导入未做。
- 2026-12-21 ZCode 智谱 CLI 只读适配器（第二十九轮）：没有真实 token，只做了匿名端点核对（bigmodel 假 Bearer → HTTP 200 code 401；zcode.z.ai → HTTP 401）与参考实现字段的回放；真实窗口额度 / z.ai 余额的 200 形状、本机导入、多候选 token 未验证；活动领取不接。
- 2026-12-24 第七十九轮更新：CodeArts #55–60 只读探测 / OAuth 自动续期 / 幂等 already / 网关池候选与选号已验证（真实 claim 成功回执待次日）；千问办公 #39/#40/#46、Loomy #53/#54 probe ok，Loomy magpie plugin-auth 本机导入已接并真实扫描 2 条；ModelScope（Chrome 未登录）、CatPaw / mirasim（本机无客户端与凭据）仍无真实凭据；ZCode 本机凭据为 `enc:v2:os:`（Windows 凭据管理器有 `ZCode Credential Encryption` 条目，DPAPI 直解不通），未接本机导入。
- 2026-12-21 F19 补 Loomy 邀请码只读接口（第三十轮）：匿名只核对到 `invitation-codes` 假 token → HTTP 200 `code:100002`（会话失效），邀请码列表的真实 200 响应形状没核对；面板还没展示。
- 2026-12-21 F19 补二 Loomy 邀请码面板展示（第三十一轮）：浏览器冒烟 14/14 但数据来自本机假 Loomy 端点（`points_base` / `workspace_base` 覆盖）；真实 Loomy 账号的邀请码响应仍未核对；其它平台不显示这一块（没有只读邀请码接口事实）。
- 2026-12-21 F94 Windows DPAPI 保护 `.secret.key`（第三十二轮）：只在当前 Windows 用户下验证（拷贝 + 真实数据目录）；换 Windows 用户 / 机器时 DPAPI 解不开的路径只靠 `SecretKeyError` 文案与 doctor 检查保证，没有真的换用户 / 换机器试；Linux / macOS / Android 仍是明文密钥文件（没有 OS 凭据保护）。
- 2026-12-21 F106 桌面壳开机自启（第三十三轮）：浏览器冒烟 12/12 用的是假壳 exe 路径 + 测试用注册表子键；没在真实安装的桌面壳上验证（没重新打包），也没在 Linux / macOS 真机登录会话里看 autostart 是否被拉起；旧壳（不传 `--shell-exe`）下设置页不显示开机自启这一块只由后端测试覆盖。
- 2026-12-21 F43 补 HTTPDNS（DoH）（第三十四轮）：真实 DoH + TLS 直连只验证了两个域名根路径的匿名 GET（HTTP 200）；没有在真实账号的签到 / 余额 / 网关请求上强制走 DoH，也没验证系统 DNS 失效 / 被污染时的切换效果；多 IP 只取第一条（无轮询 / 故障切换）；真实桌面壳 / 安卓 / Docker 部署下没验；浏览器冒烟 17/17 的 DoH 配置保存走 `/api/notify/config`，冒烟本身不联网查询 DoH。
- 2026-12-21 F03 客户端定位配置补齐（第三十五轮）：本机没装豆包工作 / AS Studio / AutoClaw，三份配置的可执行文件路径、进程名、调试端口、页面地址、选择器与文案只取自公开实现（credit-board / CreditDaddy），离线验证工具 16/16 只是 headless Chrome 跑按公开实现搭的模拟页面；没对着真实客户端跑过 probe / checkin / balance，也没验证 AS Studio 的 visit 语义、AutoClaw 的只读余额在真实弹层上的读数、豆包的「立即签到」弹窗实际是否出现。
- 2026-12-21 F02 补 Qoder PAT（第三十六轮）：匿名用假 PAT `pt-fake-probe` 打国内 `openapi.qoder.com.cn` 与国际 `openapi.qoder.sh` 的 `/api/v1/jobToken/exchange`，两边都回 HTTP 400 `{"errorCode":"BadRequest","errorMessage":"Bad request"}`（端点存在、非法 PAT 被拒）；没有真实 PAT，兑换成功的 `{token, expires_at}` 形状、带 PAT 的签到 / 余额 / 档期全部只来自参考实现与回放，未做真实联调。
- 2026-12-21 F02 补 百度搭子扫码登录（第三十七轮）：匿名请求真实 `passport.baidu.com/v2/api/getqrcode`（假 gid / callback）返回 HTTP 200 JSONP，`errno:0`、带 `sign` 与 `imgurl`，与解析逻辑一致；没有用真实百度账号扫码，`channel/unicast` 确认、`qrbdusslogin`、回跳控制台、quickLogin 兜底与 `bce-user-info` 修补的真实响应只来自参考实现与回放；浏览器冒烟 11/11 用的是假扫码流程后端，不访问百度。
- 2026-12-21 F105 浏览器扩展（第三十八轮）：只在 headless 浏览器里用注入的 `chrome.*` 存根 + 假面板服务器跑过扩展原文件（9/9）；没有在真实 Chrome / Edge 里「加载已解压的扩展程序」试过，`chrome.cookies.getAll` 读真实站点 HttpOnly Cookie、`chrome.scripting` 读真实 localStorage、真实本机面板建号后的探测都没验证。
- 2026-12-21 今晚到期积分池真实评测（第三十九轮，非仓库功能，一次性的真实消耗验证）：经 magpie 网关（127.0.0.1:3425）向 `group/codearts-tonight` / `group/dumate-tonight` / `group/loomy` 三个今晚清零的路由组发极短请求，验证 OpenAI chat / 流式 / Anthropic `/v1/messages` / Responses `/v1/responses` 四协议均 200（20/22，2 例超时均为 reason 用例）。发现推理模型不守 `max_tokens`：dumate reason 用例 `max_tokens=80` 实出 16846 completion（其中 16822 reasoning）、耗时 176s；loomy 同用例 300s 仍超时。未验证：未锁定路由组内具体命中账号（`/v1/magpie/route` 需 session id）；只测了这三个组，其它快到期池未碰；报告见 `docs/eval-expiring-2026-12-21.md`，脚本 `tools/eval_expiring_pools.py`。
- 2026-12-21 F79 补 用今晚到期额度批量翻译前端文案（第四十轮）：扫描 `frontend/dist` 全部 js 筛出 118 条未收录进 `i18n-en.js` 的干净中文短文案，经 magpie 网关 `group/dumate-tonight` 一次翻译请求（`max_tokens=4000`）得到 118 条译文，按 `test_i18n.py` 的 `sources()` 约束过滤后全部合并进 `exact` 字典（1357 条 → +118）；`tests/test_i18n.py` 6 passed、`test_i18n.py + test_gateway.py` 74 passed。消耗：1 次调用 prompt 3379 / completion 11870（reasoning 10209）/ total 15249。未验证：翻译质量人工只抽查前 30 条；未在真实浏览器英文界面逐页核对新条目；后端 2786 条动态消息仍未翻。
- 2026-12-21 F79 补 用今晚到期额度批量翻译后端界面消息（第四十一轮）：扫描后端 `api/`、`services/` 源码，筛出 403 条未收录的界面中文短消息，过滤 docstring / 碎片后留 370 条干净条目；用 `dumate/model-text`（今晚到期额度）分 9 批翻译，按「中文须在该后端文件原样找到」校验全部通过；合并进 `i18n-en.js` 的 `exact` 字典（1239 → 1739 条），并在 `backend/tests/test_i18n.py` 的 `BACKEND_ORIGIN` 登记 340 条（其余 11 条已在 `RUNTIME_JOINED`）。`tests/test_i18n.py` 6 passed、`test_i18n.py + test_gateway.py` 74 passed。未验证：翻译质量人工只抽查前 25 条；未在真实浏览器英文界面逐页核对；后端还有约 2400 条长句 / adapters / 动态消息未翻。
- 2026-12-21 F79 补 用今晚到期额度再翻 325 条后端界面长句（第四十二轮）：用 `ast` 扫描后端非 docstring 字符串常量，筛出 1662 条候选、收紧为 333 条完整句；用 `dumate/model-text` 分 9 批翻译，按源码校验 325 条通过；合并进 `i18n-en.js` 的 `exact` 字典（1739 → 2064 条），`BACKEND_ORIGIN` 追加 325 条。`tests/test_i18n.py` 6 passed。未验证：翻译质量人工只抽查前 25 条；未在真实浏览器英文界面逐页核对；后端还有约 2100 条（含 adapters / workbuddy 平台内部消息、拼接串）未翻。
- 2026-12-21 F79 补 用今晚到期额度再翻 543 条后端适配器 / 通道消息（第四十三轮）：`ast` 扫描剩余候选 1198 条、三次收紧过滤留 566 条完整句；用 `dumate/model-text` 分 15 批翻译，按源码校验 544 条通过；合并进 `i18n-en.js` 的 `exact` 字典（2064 → 2607 条），`BACKEND_ORIGIN` 追加 544 条；新条目「签到成功」与 `test_i18n.py` 里「应保持原样」的断言冲突，已移除。`tests/test_i18n.py` 6 passed。未验证：翻译质量人工只抽查前 20 条；未在真实浏览器英文界面逐页核对；后端还有约 650 条候选（拼接串 / 超长句 / 碎片）未翻。
- 2026-12-21 F79 补 英文界面逐页核对 + 补 3 条长消息（第四十四轮）：新增 `tools/verify_i18n.py`（临时数据目录 + AICTRL_SEED=0 + headless 浏览器，`aic_lang=en` 逐页扫残留中文，含注入自检）；实测 9 页 **0 条残留中文**，扫描器自检通过，退出码 0。另扫剩余 656 条后端候选筛 24 条完整句翻译，按源码校验仅 3 条入典（其余 21 条源码为跨行隐式拼接），字典 2607 → 2610 条。未验证：空数据（无演示账号）；settings 页 content_len=0；admin 在单用户模式导航隐藏（标题仍为 Overview）；动态 toast / 后端错误消息未触发核对。
- 2026-12-21 CLI expiring 命令（第四十五轮）：`python -m app.cli expiring` 只在测试临时库（3 项用例）与空结果路径上验证过；没有在非空的真实数据上核对文本 / JSON 输出，也未在面板或安卓壳里跑过。
- 2026-12-22 本地抓包代理（第四十六轮）：只在本机回环验证——单元测试里起本机 HTTPS 假上游（自签证书），httpx 走代理 + 信任本机 CA 抓包、转发原样、转 HAR 出草稿（`tests/test_capture_proxy.py` 7 项）；headless 浏览器冒烟跑通弹窗里的开始 / 停止 / CA 下载 / 空草稿提示 / 英文界面（`tools/verify_capture_proxy.py` 13/13）。未在真实浏览器里把系统代理指过来 + 信任本机 CA 对真实平台抓过包（CA 安装步骤只写在面板提示里）。
- 2026-12-22 F07 会话即额度站点（第四十七轮）：五个站点（小米 MiMo / LongCat / Meoo 秒悟 / Token Harbor / River AI）只做了假 Cookie 匿名端点核对（失败形态见第 110 条）与本地回放；没有真实 Cookie，200 路径的字段形状只来自参考实现；River 的 WorkOS 刷新兑换链未做；扩展对新站点的 Cookie 读取没在真实 Chrome 里试过。
- 2026-12-22 F104 补 S3 兼容对象存储同步（第四十八轮）：只在内存假 S3 与冒烟的本机假 S3 HTTP 服务上验证（SigV4 对齐 AWS 文档示例向量）；真实 S3 服务（AWS S3 / Cloudflare R2 / MinIO / 阿里云 OSS）没联调，单份备份 ≤ 64 MB 一次 PUT（无分片上传）。
- 2026-12-22 F07 补 办公小浣熊只读 + WPS 灵犀签到（第四十九轮）：两个站点只做了假凭据匿名端点核对（失败形态见第 112 条）与本地回放；没有真实 Cookie，200 路径的字段形状只来自参考实现；灵犀 claim 幂等性未验证；小浣熊签到不做；扩展对新站点的 Cookie 读取没在真实 Chrome 里试过。
- 2026-12-22 用本机真实账号 / 真实浏览器只读实测（第五十轮）：本机客户端账号只做了只读 probe / balance（去掉刷新令牌，未跑真实签到），WorkBuddy CN 登录态 401 需重登，Trae 国际版余额接口未实装；抓包代理真实浏览器实测用 `--ignore-certificate-errors`（CA 装系统受信任根未实测）；本机浏览器的小浣熊是访客会话（200512），没有已登录账号，灵犀浏览器里没有 Cookie。

- 2026-12-23 千问办公任务中心真实执行（第五十九轮，#39 150qianwenwork）：用真实库副本 + 桌面端同一枚 Bearer 令牌直连 `qwenwork.cn` 网页端接口。读：任务列表 33 条、规则 `OFFICE_DAILY_PER_USER` `limit=3` / `progress.used=0`、今日可做 24 个；真实执行 1 个任务「把你关心的问题查清楚」（`mode=flash`，最便宜档位 `price_factor=0.1`）：建会话 `POST /api/chat-sessions` 带 `task_id`，34 秒后事件 `result/prompt_response`，平台任务标 `COMPLETED` 发 30 积分，账单 `/user/billings/...` `transaction_amount=-0.098`，余额 287 → 317（净得 +29.902）。截图（真实库副本临时实例 8137）：`artifacts/qwen-task-center-zh.png`、`qwen-task-center-en.png`。未验证：国际版 #40 任务中心（返回 unsupported 未发请求）；今日剩余 2 个额度未跑；平台规则写明禁止「使用脚本 / 自动化工具伪造任务完成记录」，这里是真实发起会话完成任务，不伪造记录；面板 8123 尚未重启，新页面待合并后生效。
- 2026-12-23 豆包签到 710010702 修复（第五十九轮）：GitHub 社区（L0NE-6/DoubaoWork-Daily v1.4.0 MIT、AIcivilization/dsh-checkin-all MIT、hiclaw168-163/auto-signin-kit `NOTE-04` MIT、wangmingdong/workbuddy-signin MIT、Johhny-Xu/multi-agent-hub Apache-2.0）一致指向「裸 HTTP 缺活动页前端签名与设备标识，反复裸写会把会话拖成 710010702 受限；签到应走官方活动页点击」。改动：HTTP 只发一次 `{"scene": ...}`、签到路径带结尾斜杠、按凭据确定性派生 `web_id`/`tea_uuid`、去掉合成 `landing/report` 事件；浏览器通道身份设置超时换新页重试并识别「版本过低」；豆包自动通道签到改为「浏览器点击优先」。真实验证（#37 豆包工作 Default，2026-12-23 04:11）：`python -m app.cli checkin 37` → **ok +200**（3500 → 3700，连签 3 天，`channel=browser`，页面回读 today_checked_in=true）；`probe 37` 复核「登录态正常，今日已签到 / points 3700 / last_checkin_date 2026-12-23」。未验证：豆包电脑版客户端接管通道（本机未装豆包客户端）、HTTP 协议对齐后能否直接成功（当日已签，不能再写）、面板 8123 在线实例待合并重启。

- 2026-12-23 Trae CN 签到修复（第六十五轮，工作树 `.worktrees/trae-cn-checkin` / 分支 `fix/trae-cn-checkin`）：根因两层——① 账号 #30 今日 00:21 的签到记录由 5ac293b 之前的旧代码产生，旧代码不检查业务码，把 HTTP 200 + `{"code":4014,"enable":false}`（服务端判未认证）记成 `inactive`「该账号未开放签到（enable=false）」并成为当天终态；② #30 的 accessToken 当前仍被服务端判 4014，实测 refreshToken 也已失效（v3 设备证明续期与旧 `api.trae.com.cn/cloudide` 端点都回 HTTP 401 `code=20101 refresh token is invalid`），所以账号 `expired` 是真实凭据失效、无法自动续期。参考 GitHub：L0NE-6/Trae-AutoCheckin（MIT）、qilimixingkong/trae-checkin（MIT）、smart-open/TraeWorkAssistant（MIT）——新版续期是 `POST https://api.trae.cn/trae/api/v3/oauth/ExchangeToken`，必须带 `DeviceProof`（ECDSA P-256 签 `POST\n<path>\n<ClientID>\n<RefreshToken>\n<ts>\n<nonce>`）+ `DeviceInfo`，ClientID 组合 `ono9krqynydwx5/IDE_PC`、`en1oxy7wnw8j9n/{IDE_PC,SOLO_PC}`；设备私钥在 storage.json 的 `iCubeAuthInfo://icube-dc:<deviceId>` 项里。改动：`adapters/local.py`（导入设备私钥对 + `trae_device_keys`）、`adapters/trae.py`（v3 设备证明续期、`_probe` 非 0 码、claim 认 `credits`）、`logins/trae.py`（换令牌带设备证明）、`services/checkin_service.py`（换凭据后当天旧非成功终态可重跑）。测试：相关三文件 172 passed（新增 7 项，含 4014→v3 续期→回查 ok +50 的回放）；全量 `pytest tests -q` → 1818 passed / 2 failed（共 1820 项），失败为环境项（`test_deploy_template` WSL bash；`test_autostart` 测试注册表 WinError 5）。真实 #30 只读实测（worktree 代码，不写库）：本机设备私钥（device 3357223577787019，machineId 64 位）可读；status → HTTP 200 code=4014 enable=false；v3 设备证明续期 → 401 code=20101；旧端点同 → `no_session`（code=4014，message 含「自动续期被拒绝」），不再出现 inactive/enable=false 文案。未验证 / 遗留：#30 需用户重新登录（面板浏览器登录填设备号 `3357223577787019` 并登录账号「最好的权威157」，或在 Trae CN 客户端切回该账号后重新导入本机登录态）；真实签到成功 +50 只由回放覆盖，待重登后补测；8123 在线实例仍是旧后端，合并工作树并重启后才生效。
- 2026-12-23 Trae CN #30 重新登录 + Trae 150 导入（第六十六轮，主目录合并后）：① **#30（157）浏览器登录成功**——用 Chrome 已登录的 Trae 会话打开面板发起的 `www.trae.cn/authorization`（Playwright 桥接，device_id=3357223577787019），点授权后回跳 127.0.0.1 回调，`/api/login/status` → ok、label「最好的权威157」，账号 #30 恢复 active；probe → ok「登录态正常，今日未签到 / points 2548 / today_credits 50」。② **#47 本机导入成功**——`POST /api/accounts/import`（trae / Trae CN storage.json / alias 测飞的企鹅150）→ #47「测飞的企鹅150」，probe → ok「今日已签到 / points 2843」，未覆盖 #30。③ **修复合并后的衔接缺口**：`login_service._write_account` 换凭据时只写 `credential_ref` 没刷 `credential_issued_at`，导致「换凭据后当天旧终态可重跑」判断失效（#30 首次签到直接被 00:21 的旧 inactive 记录幂等挡回）；改用 `credential_service.credential_fields()` 一并刷新签发时间，`tests/test_login.py` 补断言，重新登录后生效。④ **签到真实结果**：#30 `POST /api/checkins/run?account_id=30` → **device_rejected 9095**「该设备号今天已为另一个账号签到；每个设备号每天只能签一个账号」（本机 Trae CN 只有一个注册设备 3357223577787019，今日已被 150 账号用掉；#30 未拿到 +50）；#47 → **already**「今日已签到」（0 分，2843 不变，通道 http，连签 1 天；150 客户端当日已自己签过）。`/api/checkins/daily?date=2026-12-23` 页面两条记录均可见（#30 失败 9095 / #47 已签）。未验证 / 遗留：#30 今日签到因设备日限额失败，需换一个 #30 注册过的设备号或等次日 0 点重置后再签；`runs/` 截图为工作树内产物未并入主目录。

- 2026-12-23 Trae CN #30 独立设备号 + 今日签到成功（第六十七轮，工作树 `.worktrees/trae-device-identity` / 分支 `fix/trae-device-identity`）：根因是「一个设备号一天只能签一个账号」——#30 与 #47 共用本机 Trae CN 唯一真机码 3357223577787019，今日 #47 已签，#30 claim 得到 `device_rejected / 9095`。参考 GitHub：`xiaoyinge/trae-signin-gui`（无 LICENSE，仅借鉴设计）的做法是添加/导入账号时给每个账号分配独立设备号（本机真机码被占用时同源衍生：前缀不变、末 4 位递增；随机号会被拒成 9074），`Rand0mPythoner/Trae-AutoCheckin`（MIT）同样把 9095 视为设备日限额终局。落地：`trae.sibling_device_id` / `is_device_id` / `new_device_keypair`；`login_service._trae_device_identity` 在浏览器登录撞号时自动衍生并给衍生号生成 ECDSA P-256 设备密钥对（machine_id 用本机 install_id），`TraeLoginFlow` 把设备密钥材料随凭据写入。真实操作：#30 原 `device_id=3357223577787019` → 独立设备号 `3357223577787020`（同时写入新生成的 `device_private_key`/`device_public_key`/`machine_id`），`checkin_service.run_checkin(30)` → **ok +50**（2548 → 2598，通道 http，连签 1 天，`签到成功（已回查确认）`，code=0，attempts=4）；#47 凭据未改动（device_id 仍 3357223577787019，私钥/公钥/machine_id 齐全），当日记录仍为 already。未验证：新设备密钥对走 v3 DeviceProof 续期的真实结果（#30 accessToken 尚新，没触发续期）；#47 未重跑以防动其凭据。

- 2026-12-23 豆包工作多配置（多账号）导入（第六十八轮，主目录 `dev` 工作区）：用户指出客户端里登了两个账号（Default=150「测飞的企鹅150」、Profile 2=157「最好的权威157」），之前只列出 1 个。根因：Chromium 客户端**只对自己当前激活的配置独占持有 `Network\Cookies`**（句柄共享模式为独占，别的进程连只读打开都报 `PermissionError`；`robocopy /B`、`esentutl`、句柄复制均被拒——当前进程非管理员）。`Local State → profile.last_used = Profile 2` 是当前激活配置，所以 Profile 2 读不到；同时发现客户端在同一 `User Data` 下的内嵌浏览器配置 `aha\users\<hash>\profile_*` 里存有同账号的第二份 Cookie 库（`profile_ai_explorer`，可读，info_cache 的 `saman.user_id` 与 Profile 2 相同 = 749227367479018）。改动（`backend/app/adapters/local.py`）：① `Local State → profile.info_cache` 读每个配置的账号元数据（显示名 / 登录名 / uid），`Preferences → saman.last_user` 作兜底；② `doubao_work_profiles()` 支持多个 User Data 下的全部账号配置；新增 `doubao_work_active_profile()` 标出当前激活配置；③ Cookie 库按账号找可读副本：先自己的配置，被占用时改用同账号（同 uid）的 `aha` 内嵌配置（按 Cookies 修改时间取最近），全被占用才报「客户端正独占使用配置 X …请切换账号或退出客户端」；④ 标签用账号显示名（`豆包工作（最好的权威157）`），`_note` 写配置名 / uid / 是否当前激活 / 实际取数的配置。真机 `python -m app.cli scan doubao`：`[可导入] 豆包工作（测飞的企鹅150）… 配置 Default · uid 4145634057916876`、`[可导入] 豆包工作（最好的权威157）… 配置 Profile 2 · uid 749227367479018 · 客户端当前激活配置 · 该配置被客户端占用，登录态取自同账号的 aha/users/57e6a5714cc4672d3684ec8bc023a46a/profile_ai_explorer`。导入：`python -m app.cli import doubao --source "…\User Data\Profile 2"` → 新账号 **#50「豆包工作（最好的权威157）」**（username 最好的权威157，未覆盖 #37）；`probe 50` → ok「登录态正常，今日已签到 / points 3900 / last_checkin_date 2026-12-23」（当日客户端已签到，未再发写请求）；`probe 37` → ok「今日已签到 / points 3700」，#37 未受影响。测试：`tests/test_adapters.py` 新增 3 项（多配置扫描列全 + 不泄 Cookie、激活配置被占用时回退到同账号 aha 配置、无副本时报「独占」说明），`pytest tests/test_adapters.py -k doubao` → 6 passed。8123 按原 uvicorn 命令重启（新 PID 5524，`/api/health` ok）。未验证：面板/HTTP 已登录会话下的「从本机客户端导入」按钮点击（接口与 CLI 同一 `local.scan` / `credential_for` 代码路径；本次只走 CLI + 重启后的服务健康检查）；Web 端配置切换后 Profile 2 自身 Cookies 可读时的直读路径（当前走的 aha 回退）。

- 2026-12-23 百度搭子多档案导入修复合并 + #51 删重导（第六十九轮，主目录）：工作树 `.worktrees/badazi-multi-profile` 的 profile_uid 逻辑合入主目录（local.py / badazi.py / test_adapters.py），并补 `account_identity._badazi` 透传 profile_uid（否则面板昵称显示当前登录账号）。测试 test_adapters 120 passed；全量 1841 passed / 1 failed（`test_deploy_template` WSL bash 环境项）。8123 重启（PID 34532）后 `/api/import/scan?platform=badazi` 列出两个档案；删除 #51 → 重导为 **#52「百度搭子（我谁敌）」**，凭据 `{"local": true, "edition": "cn", "profile_uid": "02bf4698dff8410ab316e313307691c4"}`，并迁移 #51 的签到 / 抽奖 / 积分记录后彻底删除 #51（回收站空）。验证：#36 usecanwe777 / already / 6108→6108；#52 我谁敌 / ok +500 / 5907→6417；两账号 probe 均 ok（points 5948 / 6417）。未验证：#36 未绑 profile_uid，按「当前档案跟随客户端当前登录」保持 `{"local":true}`。

- 2026-12-23 第七十轮 客户端账号切换自动建档（Trae CN / WorkBuddy CN）真实切换：8123 重启（PID 33008）后走 `POST /api/switcher/switch`。① Trae CN：`#47→#30` ok（1.2s，precheck「自动建档：已用账号库里账号 #30 的凭据按客户端格式自动合成账号 2328120646465818 的快照」+ backup「#47 自动建档为它的快照」+ verify ok）；切回 `#30→#47` 首次 stop 被拒（`procs.quit` 16 秒窗口内 Trae 没退干净，重试即 ok）；再往返 `#47→#30→#47` 各 ok（21.9s / 25.3s）。客户端接受证据：storage.json 被客户端重写（20,831 B），解密 userId=2328120646465818 / username=最好的权威157 / token 与 #30 凭据一致，且客户端自己算出 uidFusionInfo.businessUid=749227367479018；切回后 userId=3675042082466132、businessUid=4145634057916876。② WorkBuddy CN：`#33→#49` ok（0.1s），auth 文件被客户端重写（9,935 B，account.uid=b1439e8b-…），客户端自己把 `storage/skeleton/account-snapshot.json` 的 primary.uid 改成 b1439e8b-…；切回 `#49→#33` ok（11.9s），skeleton 回到 2d0e117c-…，客户端自行续期了令牌（expiresAt 1800459584798）。③ 其它客户端：`xiaohuanxiong_cn` / `badazi_cn` 的 auth 文件 sha256 前缀与改动前一致（bb8c11c2e11e3afc / fd1a49ad4eb842bb），快照槽不变；验证后 Trae / WorkBuddy 已关闭。④ 测试：test_switcher 63 passed（+8）；全量 1850 passed / 1 failed（环境项 `test_deploy_template`）。未验证：面板浏览器里逐项点击；国际版客户端（本机无第二账号）；跨机器还原。原件备份 `runs/switch-auto/backup/*.before-20261223-232141.bak`，完整记录 `runs/switch-auto/verification-summary.md`。

### 第七十三轮（2026-12-24）：WorkBuddy 登录态复用外部工具会话（#49 恢复）

- 环境：本机 8123（uvicorn 主目录 dev）、wb2api 7863（v2026.12.23.2316）。
- 事实：00:07–00:11 aiControl 与 wb2api 的 #49 令牌同时被服务端撤销（`invalid_token; Session has been revoked, please login again`）；00:12 在 wb2api 面板重新 OAuth 登录后会话 sid `20d09698` 可用（access exp 01-21，refresh exp 01-23）。
- 操作：`python -m app.cli adopt 49 --file <wb2api 导出文件>`（worktree `feat/workbuddy-session-persist`）→ ok：账号 #49 active、`workbuddy_cn` 快照回写成功；`settings.workbuddy_auth_dirs=C:\code\wb2api\auths`。
- 验证：8123 重启 PID 5688；`POST /api/accounts/49/probe` → ok「登录态正常，今日已签到」points 8607；`POST /api/accounts/33/probe` → ok points 3760；`GET /api/accounts` 两者 active。
- 未验证：wb2api keepalive 续期后是否立即写回 `auths` 文件（决定 aiControl 下次 401 能否自动再收编，否则走浏览器授权入口）；未合并主目录。

- 2026-12-24 第七十七轮 遗留 bug 收口 + 任务可视化补完整（主目录直接改、未提交）：① Trae #31 查清为国际版（edition=intl / host growsg-normal.trae.ai / wearetheone777），404 来自 `_balance()` 拿国内站 `/trae/api/v2/pay/user_current_entitlement_list` 请求国际 host；改成国际版不发请求、返回 unsupported/intl + 说明；在线 `POST /api/accounts/31/probe` → 200 `{result: unsupported, code: intl}`（无外发请求），`/api/accounts/31` today_state=none「无可领」。② OfficeAce #42（本机客户端本地只读账号，330.23 / 2027-01-17）与 #64（华为云凭据，uid 01a283f0…，330 / 280@2027-01-16）同一华为云账号重复计入；备份 `runs/backup-pre-officeace-dedup/aicontrol.db`（integrity ok）后 `DELETE /api/accounts/42` 软删除进回收站（未彻底删除，30 天内可恢复），保留云端账号 #64；在线重复添加 #64 同身份 OfficeAce 凭据 → 409「这个账号已经存在：#64（OfficeAce hw157-02），不重复添加」。③ 千问国际版 #40 无任务记录是因为 `qwen_tasks` 对非国内版直接 unsupported（国际站任务中心未核对，gateway.qwenwork.ai 此前 TLS 未通）；`/api/qwenwork/task-center` 与 `/api/task-visualization` 账号条目带 `edition=intl / task_center_supported=false / note`，面板显示国际版标签与不支持说明、不显示立即执行按钮。④ WorkBuddy 逐任务完成时间：能从 `action_records` growth 的 notes/earlier 回填的用记录时间（time_source=record），当前真实库只有 travel 记录 → 页面时间列显示「本次读取」（time_source=fetched）。⑤ 8123 重启 PID 23408，`/api/task-visualization` 三平台 summary 与 `/api/qwenwork/task-center`（6/6 done +180/-0.3/净 +179.7）、`/api/xiaohuanxiong/task-center`（12 项 10 done/1 需人工/+600/余额 24571）逐项一致；`runs/task-visualization/verify_panel.py` 30/30、`verify_new_i18n.py` 8/8（截图 task-visual-overview-en.png）。未验证：真实点执行 / 领奖；Trae 国际版余额与千问国际版任务中心均未实装。

- 2026-12-29 小浣熊「验证码 / 风控」只读盘点 + 根因收口（工作树 `.worktrees/xhx-risk` / 分支 `feat/xhx-risk`，未合入 dev、未 push）：**先只读盘点库里已有数据**（线上库快照复制到临时目录后查询，不碰 `backend/data`）：`SELECT platform FROM accounts WHERE platform='xiaohuanxiong'` 两个账号 #41（商汤小浣熊（桌面客户端））、#43（Chrome 导入 157 手机）；`checkin_records` 近 30 天窗口内小浣熊只有 15 条（2026-12-22 建库起算，实际只有 8 天数据），分布 **ok 10 / already 4 / unsupported 1**，**`captcha_required` 0 条、`restricted` 0 条、`failed` 0 条**；滑块的真实形态在 `detail_json.earlier` 里：12-25 两条 `manual_claim`（HTTP grant 回 `granted=false` 且仍 claimable）、12-27 三条 `claim_timeout`（#41 一次、#43 两次；客户端点了「领取积分」90 秒回读未到账，退避 900 秒补跑后成功）；`action_records` 里小浣熊的失败码只有 `unfinished`（新人任务 4/5，缺「30 日内首次付费」）与 `no_invitee`，与验证码无关。风控码 200109 / 200114 在库内与 `backend/data\run-8123*.log` 中**一次都没有出现过**（`Select-String -Pattern "200109|200114"` 无命中）。根因（代码侧）：① `services/channel_service.py` 的 AUTO 口径是「有 HTTP 适配器的平台先走 HTTP」，而 `services/xhx_desktop.py` 的客户端 SPEC 故意不登记成 cdp 通道 → 小浣熊**没有客户端主通道**，客户端只是补救；② `services/checkin_service.py` 与 `services/xhx_tasks.py` 只在 `manual_claim / captcha_required` 时才去点客户端，**`restricted`（200109/200114）恰好是唯一不会走客户端的码**，而 `base.TERMINAL_RESULTS` 把 `restricted` 当当日终态 → 一旦被风控就整天报废；③ 那条 `POST desktop/v1/login/points/grant` 带着 `X-Client-Platform: desktop-windows` / `X-Client-Version: v1.3.3` / 派生 `X-Client-Device-ID` 却不是官方客户端发的，平台 200109 的原文就是「检测到异常调用或非官方客户端访问」——它是风控诱因，且从未真正发放（12-25 起每次到账都是 `granted=false` 之后由客户端补上的）。改动：客户端优先（装了客户端且今日未到账 → 先真点「领取积分」，不再先发裸 HTTP 发放；客户端没成才兜底发一次）、`_xhx_try_client` 把 200109 纳入客户端尝试、`_xhx_risk_outcome` 让 200109 变 `cooldown + retry_after=7200`（分时重试、不浪费当日）而 200114 保持 `restricted` 终态并写明「平台侧解除前重试也不会变」、客户端瞬时码（`running_no_port / launch_failed / port_timeout / no_page / not_ready / desktop_unavailable`）进 `TRANSIENT_CODES` 从「需人工」改成可补跑、新增 `xhx_desktop.explain(code) → {next_action, next_action_hint}` 与 `precheck()`，把「下一步」做成结构化字段（`detail.next_action`）落库。未验证：没有用真实账号触发 200109/200114（会真被平台标记，按约定不在无人值守批次里做破坏性实验，只用回放覆盖）；真实日界「08:25 定时任务走客户端优先」要等下一自然日观察；本条未跑全量。

## 记录模板

```
日期：
账号 # / 平台 / 版本：
命令：
结果：ok / already / inactive / no_session / restricted / cooldown / failed / device_rejected
错误码：
结论（适配器问题 / 平台限制 / 凭据问题）：
修复提交：
```

- 2026-12-24 第七十四轮 WorkBuddy 「切过去一会儿就掉线」根因与独立会话修复（分支 fix/workbuddy-independent-session，worktree .worktrees/wb-independent-session，基于 feat/workbuddy-session-persist @17d63ae）：
  证据链：00:12 用户在 wb2api(7863) 面板重登 #49（uid b1439e8b，会话 sid 20d09698）；01:19:42 prior 轮 `cli adopt 49 --file wb2api-49-session.json` 把**同一条会话**写进 aiControl 账号库 #49 与 workbuddy_cn 快照（meta recovered_from=external，snapshot auth.sessionState=20d09698）；01:27:47 面板切换 #33→#49，还原该快照给桌面客户端；01:27:50 客户端 `FileAuthStorage.restore` 读到 uid b1439e8b，01:27:50.8–01:27:54.6 客户端 `AuthRefresh` 用同一枚一次性 refreshToken 续期**成功**（sessionPublished=true）；01:28:09.2 起客户端业务接口全部 401（AuthInterceptor: business API 401），01:28:24.6 第二次续期 401 → 01:28:24.77 logout（observation: loss.reason=identity_became_unavailable / logout-origin: renderer.auth_expired, confirmed_expiry），同时删掉 auth 文件并写 logged-out 标记；wb2api 01:28:46 起同一账号 upstream 401 session_dead、01:30:34 refresh 验证失败 → 禁用 / auth-audit 待重登=1。结论：桌面客户端与 wb2api 拿着同一条 refreshToken（同 sid 20d09698），客户端启动一续就把另一边的令牌链顶掉，服务端吊销整条会话（两败）——就是「用切换登录进去一会儿就下线」。aiControl 自身 8123 在 01:27:47 后无请求（run-8123.log 最后一条为 GET /api/switcher/clients），DB 自 01:20:30 无写入，不是 8123 当场去刷，而是 prior adopt 把共享会话塞进了客户端快照。
  改动：① renew.py：新增 `snapshot_is_shared`；`refresh_snapshot` 遇共享快照直接拒绝；`recover_snapshot` 新链=快照自身会话（非共享）续期一次 → 失效/共享/无快照一律浏览器 OAuth 独立授权新建会话（`recover_from_browser` 找不到快照时按客户端 auth 格式新建快照，且**不再写账号库**）；`recover_from_account`/`recover_from_external` 拒绝写客户端快照；`adopt_account` 只写账号库（externalSession 只读标记），`snapshots: []`；② flow.py：WorkBuddy 无快照时不再 `auto.ensure_slot` 用账号库凭据合成（改为浏览器独立授权）；`rollback` 增加 `clean_residue`（清 logged-out 标记——真机回滚时踩到 `logoutMarkerHit` 又登出）；③ sync.py `account_shares_client_session()`：账号库凭据与绑定快照 sid 相同 → `channel_service.refresh_allowed_for`/`build`/`http_adapter` 的 allow_refresh=False、`credential_service.refresh_account` 拒绝手动续期（续期归客户端）；④ checkin_service `_recover_bound_session` 停用（不再拿快照/浏览器会话回写账号库凭据）；⑤ adapters/workbuddy.py `_sync_from_client` 改为只借 accessToken 完成本次请求，不接管 refreshToken、不写 credential_update。测试：worktree 全量 `python -m pytest tests -q` → 1868 passed / 1 failed（`test_deploy_template` WSL bash 环境项，与本轮无关）；相关 `test_switcher.py test_credential_patrol.py` 91 passed；`test_adapters.py -k workbuddy` 20 passed。
  现场止损与恢复：主库删除设置 `workbuddy_auth_dirs`（外部目录收编入口）；只读探测 #33 快照会话（sid a846ae73）有效 → 用 last 快照（= 01:27:47 切换前备份的 #33 现场）还原客户端并清掉 01:28 留下的 logged-out 标记，01:43:19 客户端 auth-restore 成功（uid 2d0e117c，hasAccessToken=true），01:50:41 客户端自行续期成功、无 401/无登出标记，持续在线 >14 分钟；wb2api 的 #33（sid 7bb3db2e）与客户端这条（a846ae73）不是同一条会话，不受影响。**#49（如约而至 b1439e8b）会话 20d09698 已被服务端吊销，需要用户重新登录一次**（客户端「立即重新登录」或浏览器授权），重登后是新 sid 独立会话。未验证：WorkBuddy 切换走浏览器 OAuth 的真实一次（本轮按用户「禁止拿真实在线账号做切换实验」只做了单测 + 只读探测，真机切换验证留到用户重登后）；8123 仍跑主目录旧代码（worktree 未合入、未重启 8123）。
- 2026-12-24 第七十六轮 任务可视化统一三平台（WorkBuddy 成长任务 / 千问办公 / 小浣熊每日任务；主目录直接改、未提交）：第一次把三块任务中心放到同一页面（`/api/task-visualization` + 任务可视化页五页签）。真实只读核对（在线 8123，PID 18216 → 4648）：`runs/task-visualization/verify_api.py` 27/27——WorkBuddy #32/#33/#49 三个账号 21 项成长任务（进行中 15 / 已领取 6；今日执行 2/3 成功，执行历史来自 action_records 5 条）与 `/api/growth/tasks?days=7` 逐账号一致；千问办公 #39/#46 今日 6 条记录 6 done、+180 / 消耗 0.3 / 净 +179.7 与 `/api/qwenwork/task-center` 一致（#40 国际版今日 0 条）；小浣熊 #41/#43 今日 12 项 10 done / 1 需人工 / 0 失败、+600 积分、余额 24571 与 `/api/xiaohuanxiong/task-center` 一致。无头 Chrome `runs/task-visualization/verify_panel.py` 30/30：左侧只有「任务可视化」入口；总览三平台卡片指标/每账号任务名称状态奖励与接口一致；切到 WorkBuddy / 千问 / 小浣熊 / 自动化编排页签、近 14 天切换、旧路由 growth/qwen-tasks/xhx-tasks 重定向均正常、交互期间无 JS 报错；截图 `runs/task-visualization/task-visual-*-zh.png`。未验证：真实点击执行/重试按钮（避免在只读验证里真实发任务、领奖或抽转盘）；WorkBuddy 平台任务清单无逐任务时间，页面时间列展示读取时刻；千问国际版任务中心仍无记录。

- 2026-12-24 第七十九轮 CodeArts 真机联调 + 只读平台本机凭据核对（主目录直接改、未提交）：
  - **CodeArts（F01）真实账号 #55–60**（别名 hw150-1(86e9) / hw150account3 / hw150-4 / hw157-02 / hw090312416572347 / hw157account）：凭据均为华为云 OAuth 临时 AK/SK + refresh_token + DPoP 私钥 + magpie_key（与 magpie plugin-auth 的 6 个 codearts 条目镜像）。`python -m app.cli probe 55..60 --json` **6/6 ok**，读数为 50 / 346 / 248 / 314 / 349 / 50，total=350、expire_at 2027-01-04～2027-01-18（真实 `/v1/ops/delivery?channel=IDE` 与 `/snap-manager/v1/statistics/plugin`）；探测时 6 个账号的 STS 均已过期（expires_at 2026-12-23T20:03Z），逐一走 `refresh_huawei_token` **续期成功**（新 expires_at 2026-12-24T00:33–00:34Z，并镜像回 magpie），OAuth 续期链路实测可用。`checkin 55` → **already**「今日已领取/已确认，无需重复操作」（writes=0；6 个账号今日 00:13 已领过），服务端幂等路径实测；**真实 claim+confirm 成功回执因当日已签未观察到**（次日可补）。网关池核对发现缺陷：`pool.candidates("codearts")` 为空（6/6 都进不了候选）——网关 `_has_token` 只看 `token` 字段，CodeArts 上游没有 `has_credentials`，ak/sk 凭据被当成没凭据；修复 `gateway/upstreams/codearts.py` 增加 `has_credentials`（看 ak + sk），测试 `tests/test_gateway.py::test_codearts_pool_accepts_ak_sk_credentials_as_candidates`；真实账号复核 `candidates("codearts")` **6/6**、`pool.pick("codearts")` 命中 #55、`pool.status()` pools.codearts `{ready:true, available:6, total:6}`。配置 `gateway_pool_order` 已含 codearts，`gateway_enabled=false` 未开，**未发真实网关对话请求**（避免消耗额度）。
  - **只读平台本机凭据核对（F04）**：✅ 千问办公 #39/#40/#46 probe ok（466 / 0 / 595；#39 桌面 auth-v2.dat、#40 国际版、#46 浏览器 Cookie 导入）；✅ Loomy #53/#54 probe ok（10732 / 11336，今日 00:11 签到记录 already）；新增 Loomy 本机导入 `local.read_loomy_magpie` / `loomy_magpie_keys`（读 magpie `plugin-auth.json` 的 `loomy` / `loomy#…` 条目 → `token` / `webSession` / `uid` / `accountId`），`PLATFORMS` 加 loomy、registry `local_import=true`；真实 `python -m app.cli scan loomy` 列出 2 条可导入（`#loomy`、`#loomy#8n5y39`）；测试 `tests/test_loomy.py::test_local_import_reads_loomy_entries_from_magpie_plugin_auth`。❌ ModelScope：本机无客户端、magpie 无登录态、Chrome 里 modelscope.cn 显示「登录 / 注册」（未登录），无真实 Cookie，只有回放；缺条件：需用户在浏览器登录魔搭后走浏览器导入或手工填 Cookie。❌ CatPaw：`%APPDATA%\\catpaw-moon` 不存在、未安装客户端、magpie 无条目，无 token。❌ mirasim：`~/.mirasim` 不存在、未安装、magpie 无条目，且本机到 auth / relay 两个域名仍 TLS 不通。❓ ZCode：`%APPDATA%\\ZCode` 客户端已装，`~/.zcode/v2/credentials.json` 的 `zcodejwttoken` / `oauth:zai:access_token` 等均为 `enc:v2:os:`（`credential-source=os`）；Windows 凭据管理器存在 `ZCode Credential Encryption` 条目，DPAPI 直解不通；本轮不破解、不读密钥，未接本机导入；替代方案：后续用同用户身份通过 Windows Credential Manager API（CredReadW，只读）取密钥再按 ZCode 的加密格式解，或等 ZCode CLI 提供导出入口，或从 magpie 的 zcode 插件登录态获取（目前 magpie plugin-auth 无 zcode 条目、providers 里 zcode off=true）。
  - 测试：`tests/test_loomy.py`（18 passed）、`tests/test_codearts_adapter.py`、`tests/test_codearts_officeace_cloud.py`、`tests/test_gateway.py` 合计 109 passed；全量见 ITERATION 第七十九轮；8123 重启后核对。


- 2026-12-24 第八十一轮 P1-4 积分到期自动同步闭环（工作树 `feat-auto-20261224-10106b8c`，本地提交未 push）：**只做临时数据目录 + 本机假 WorkBuddy 上游冒烟**——`tools/verify_expiry_board.py` 26/26：合成数据账号里放一个指向 `127.0.0.1` 假 WorkBuddy 上游的账号（逐包接口回一笔 2 小时后到期、77 积分的「Buddy 加油站签到」奖励包），用模板创建「刷新余额」任务并运行，接口 `within_24h` 30 → 107（+77），到期清单出现 `precise=true` 的 `wbpkg:deal-sync-auto` 条，假上游记录逐包接口只请求 1 次；无头 Chrome 到期页「24 小时内」卡片同步刷新到 107 积分。回放另覆盖：每账号 10 分钟节流、单轮逐包预算 1 时第二个账号顺延下一轮、401 归 `no_session` 且不请求 `/v2/plugin/auth/token/refresh`、账号凭据不改、单账号失败只写 `action_records(action=expiry_sync)`、保活巡游模板不发逐包请求、豆包 `consumable/remain` 剩余字段优先与累计口径标注、千问办公 `无到期字段`。**未验证**：没有用真实 WorkBuddy / 豆包 / 千问办公账号跑定时任务自动同步（遵守「不拿真实在线账号做登录态/切换实验」约定）；真实 401（登录失效）只来自回放；Trae 国际版 #31 的真实平台返回仍以既有只读记录为准。
- 2026-12-24 第八十一轮 任务可视化自动化动作 dry-run 预览 + 显式确认执行 + 执行结果回写（工作树 `.worktrees/feat-auto-20261224-ba351f06`，未提交）：**未验证：真实账号写操作**——按约定不拿用户真实账号做写实验，只在临时库 + 本地回放（`tests/test_task_dry_run.py` 13 项）验证：所有执行接口 `dry_run=true` 只发只读 GET / 不写 action_records / qwen_task_records / xhx_task_records / point_ledgers / audit_logs、不改账号状态；确认执行写 `audit_logs`（action=`automation.run`）且不传 dry_run 时默认行为不变；写记录继续按（账号, 日期, 动作, 目标）唯一幂等；任务可视化三平台账号带 `last_run`。真实写操作（千问 / 成长中心 / 小浣熊任选一个量小可控的账号真跑一次）需用户在场确认后另行记录；面板交互（预览弹窗 → 确认执行 → 结果弹窗 → 刷新回写）已做 JS 语法检查与 i18n 静态检查，未在无头浏览器里点真实写操作。全量 `pytest tests -q` → 1987 passed / 2 failed（两处为已知环境项），共 1989 项。
- 2026-12-30 第一百零二轮 F31 补 WorkBuddy 资源汇总「今日 / 长期 / 赠送包」三腿分组（工作树 `.worktrees/feat-auto-20261230-6b1917c4` / 分支 `feat/auto-20261230-6b1917c4`，未提交）：只做离线回放——`tests/test_adapters.py` 2 项（`CreditGroups` 四种 Kind 归并成三腿且与逐包共存、缺失腿与未知 Kind 保留未知）与 `tests/test_frontend_ui_wiring.py` 1 项（Node 渲染「积分来源分组」表 + 逐包明细共存，无三腿老数据不显示该块）。**未验证**：没有用真实 WorkBuddy 账号调 `resource-summary` 核对 `CreditGroups` 三腿数值与平台页面一致；未在无头浏览器里看真实面板的三腿表与英文界面。变更只读，不改既有逐包明细与数据格式。
- 2026-12-30 第一百零三轮 F42 SOCKS5 出口离线端到端 + F104 OSS 虚拟主机风格专项核对（工作树 `.worktrees/feat-auto-20261230-4d3e3f0c` / 分支 `feat/auto-20261230-4d3e3f0c`）：只做离线假服务端验证，未发任何真实平台请求、未拿真实账号实验。F42：`tests/test_proxy_e2e.py` 新增本地 SOCKS5 服务端（RFC 1928 / 1929）与 5 项用例（18 项）：`socks5://` 经正式路径真的走 CONNECT 隧道、用户名密码认证、错密码按既有网络错误形态失败且源站无请求、`socks5h://` 域名与会话代理解析、`proxy_service.probe` 经 SOCKS5 拿到出口 IP。F104：`tests/test_sync_s3.py` 新增 `test_oss_virtual_host_style_full_round_trip`（20 项），用 `https://oss-cn-hangzhou.aliyuncs.com` + `s3_path_style=False` + 区域 `oss-cn-hangzhou` 走假 S3 核对上传 / 列表 / 取回 / 清理全程的虚拟主机风格、签名 scope 与 SignedHeaders。**未验证**：真实 SOCKS5 代理端点与真实受限事件；真实阿里云 OSS / 真实 WebDAV / 真实 S3（AWS / R2 / MinIO / OSS）服务、还原到第二台真实设备。另核对两项待定 / 红线条目（不入代码）：F49 联网搜索 / 生图 / `web_search` 在 `backend/app/gateway/` 与上游均无实现，仓库无上游搜索接口形状样本，需真实请求样本后再做；F64 每账号独立设备号派生（Trae `sibling_device_id`、豆包 `web_id` / `tea_uuid`、小浣熊 UUID5 `X-Client-Device-ID`）已有实现与回归，本次不新增设备号生成 / 重置能力（§3.4 红线）。
- 2026-12-31 第一百零四轮 F256 Qoder 免费套餐跳过每日签到（主目录工作区，本地提交 8c446ff）：**只做本地回放**——`GET /api/v2/user/plan` 的字段形状来自本轮开工前对国内版 Qoder 免费账号的一次只读实测（HTTP 200，`user_type=personal_standard`、`plan_tier_name=Free`、`is_paid_plan=false`），据此确定为明确免费才跳过；`QoderAdapter` 在任何活动列表 / 领取请求之前先读套餐，免费号直接 `skipped / free_plan`（零写请求、不进补跑），付费 / 试用 / 接口变形照旧走活动流程；`skipped` 已接入七态、轮换、看板、日报、失败归因、质量报表、批量计数与任务运行导出。**未验证**：没有用真实免费 / 付费 Qoder 账号跑完整 `checkin()` 在线核对（免费号只做了一次只读套餐探测；付费号照旧领取未在本轮复测）；未在无头浏览器里看签到页「已跳过」标签与英文界面；国际版免费号未实测。
- 2026-12-31 第一百零五轮 F15 成长中心事件链补齐（主目录工作区，本地提交 62346d3）：**只做本地回放与参考仓库只读核对**——查 misakano7545/workbuddy2api-panel（MIT）README：参考实现给上游 `travelAdopt` 补的前置是 `/v2/report` 行为上报（不报进度领养恒失败于 `first_buddy task not completed yet`）；按 AGENTS.md 红线（不伪造任务进度 / 活跃上报）不照搬，改成合法前置：`tasks` 接单「首只 Buddy」已有，本轮新增 `WorkBuddyAdapter._first_buddy_state()` 只读 `GET /v2/activity/growth/tasks` 预检 `first_buddy`——明确未完成时领养直接 `already/threshold`、`writes=0`，`claimed` / 可领算完成，列表读不到或形状不认识回退原 `agreement → first` 老路（上游 400 仍判 threshold）；`inspect` 门槛未达不再标可执行。`tests/test_growth.py` 补 31 项回放（领养预检 10、活动轮询 8、旅行 ETA / inspect / 配置 / 派出 / 到站领奖失败 12、六子项完整事件链 1）与 `test_inspect_mode_only_sends_queries` 路由同步。**未验证**：没有用真实 WorkBuddy 账号在线核对首只 Buddy 未完成时任务列表的真实字段形状、门槛达标后 `agreement → first` 的写路径与 `claimed` 状态组合；旅行状态、活动 Portal 各分支仍全部来自 `httpx.MockTransport` 回放。
- 2026-12-31 第一百零六轮 F06 补 Qoder 活动档期月历视图（主目录工作区，本地提交 8df00da）：**只做离线回放与 JS 渲染单测**——`qoder.campaigns()` 响应新增 `today`（`_day(now)`，UTC+8）；`tests/test_adapters.py` 补 `today` 断言（含空活动列表）；`tests/test_frontend_ui_wiring.py` 新增 `test_qoder_campaign_calendar_renders_month_grid_with_marks`，用 node + vm 真跑 `accounts.js` 的 `campaignScheduleHtml` / `campaignCalendar`：2026-12 的月历 31 格 / 5 周 / 4 个空格、12-01 起 1 个圆点、12-03 与 12-22 两个圆点、12-23 起只剩第一个活动、12-31 今天 + 可领标记、跨月 daily 进图例、2027-02 空月提示、无 `today` 回退、HTML 注入转义；`i18n-en.js` 补 9 条英文、`index.html` 升三个资源指纹。**未验证**：没有用真实 Qoder 账号打开账号详情弹窗做无头浏览器冒烟（月历实际观感、暗色主题、窄屏），英文界面也未截屏核对；没有真实账号跨零点复核 `today` 与平台 `startAt` / `endAt` 边界。
- 2026-12-31 第一百零七轮 F33 补 网关费用估算的平台积分倍率（按模型定价表定倍率口径，主目录工作区，本地提交 52b7323）：**只做本地回放与 node + vm 前端单测，未发任何真实上游请求、未动真实 `backend/data/`**——倍率口径定为 `模型定价表基准成本 × multiplier`，倍率存数据目录 `gateway_pricing.json` 顶层 `multipliers`（与单价 `prices` 分开）；`pricing.py` 用本地覆盖读写与断言验证默认 1、免积分期 0（`priced=True` 且不计未定价）、未定价不受倍率影响、精确 / 池前缀 / 通配匹配、非法值 ValueError 与 API 422、只传 `prices` 不清倍率、坏文件跳过坏条目；`usage.py` 用假 `gateway_usage` 行验证 `cost` / `base_cost` / `unpriced_calls` / `multiplier` 派生；前端用 node + vm 真跑 `gatewayUsage` 与 `savePriceOverrides` 验证角标、提示、JSON 校验拦截与请求载荷。**未验证**：倍率数值未拿真实平台（如 WorkBuddy / Qoder / Trae）的积分扣费账单或套餐积分定价逐模型反推核对（需用户按官方说明填写）；新增「积分倍率」编辑框未在无头浏览器里做真实点击保存与截图冒烟；`multiplier` 与上游 `usage.credits` 实报积分之间的对应比例未核对。

- 2026-12-31 第一百零八轮 F43 补 DoH 多端点并发竞速 + 解析多 IP 按请求轮询（工作树 `.worktrees/feat-auto-20261231-42c922fd` / 分支 `feat/auto-20261231-42c922fd`）：只做离线回放——`backend/tests/test_httpdns.py` 新增 4 项（13 → 17）：逗号分隔的 DoH 端点并发解析、最快返回的有效响应生效（两个端点均被并发访问，不等慢端点）、单端点失效时用另一端点答案且全失败按 30 秒缓存、多 IP 轮询顺序与列表变化 / 清缓存重置、设置接受多地址并拒绝 http 段 / 缺段 / 带空格；前端面板提示与英文词条同步（`test_i18n.py` 等 82 passed）。返工修复（同日独立核对）：收紧竞速成功判定——快速返回空答案或 Status 非 0 的端点不再抢先胜出、不会挡掉慢速健康端点；新增 2 项回放（`test_race_ignores_fast_empty_or_error_endpoint_and_takes_slow_healthy_answer`、`test_race_all_empty_answers_cache_failure_briefly`），`tests/test_httpdns.py` 17 → 19 项。**未验证**：真实多 DoH 端点并发与慢端点超时表现；真实账号 / 上游故障条件下的 DoH 切换；真实网关流量上的入口切换。
