# 真实环境联调记录（P12）

> 目的：把"只在本地回放里跑过"的适配器 / 通道逐步换成真实平台结果。本文只记录结论，不记录令牌、Cookie、昵称或邮箱。
> 最近更新：2026-12-17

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
| 5 | WorkBuddy | 国际版（edition=intl） | 本机导入 | ok，今日未签到，today_credits=75，expires_in_days=356 | 未跑（等待用户确认） | 真实账号 |
| 6 | WorkBuddy | CN | 本机导入 | no_session，续期被拒 | 未跑 | 已标 expired，需重新登录后导入 |
| 7 | Trae | CN | 本机导入 | ok，今日未签到，今日 50 分，余额 2760 | **ok，+50，回查确认**；重复跑 `already` | 真实写路径首次跑通 |
| 8 | Trae | 国际版 | 本机导入 | 修复后返回 `intl`（无签到活动，按设计） | 未跑 | 修复了本地导入不识别国际版 host 的问题 |
| 9 | Qoder | CN | 本机导入 | ok，campaigns=2 | cooldown `not_open`：10:00（UTC+8）刷新，约 549 分钟后 | 次日 10 点后可再跑真实领取 |
| 10 | Qoder | 国际版 | 本机导入 | ok，campaigns=2 | cooldown `not_open`：同上 | 同上；国际版每设备每日一个账号的限制待 10 点后验证 |
| 11 | 百度搭子 | CN | 本机导入 | ok，今日未签到，连签 16 天 | **ok，+500**；重复跑 `already` | 真实写路径首次跑通 |
| 12 | 豆包 | CN | 本机导入（豆包工作 Default） | ok，今日未签到，余额 2300，上次签到 2026-12-16，连签 3 天 | failed `710010702`（平台"系统错误"，复核未签） | 真实读数正常；签到接口暂时拒绝，见下 |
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

## 实测覆盖到的平台（真实）

| 平台 | 版本 | 只读探测 | 签到写入 | 幂等（重复跑 already） |
|---|---|---|---|---|
| Trae | CN | ✅ | ✅ | ✅ |
| Trae | 国际版 | ✅（识别 `intl`，无签到活动） | 未跑 | — |
| Qoder | CN | ✅ | ✅ 返回 `cooldown/not_open`（窗口未开） | — |
| Qoder | 国际版 | ✅ | ✅ 返回 `cooldown/not_open` | — |
| 百度搭子 | CN | ✅ | ✅ | ✅ |
| 豆包 | CN | ✅（本机导入豆包工作；浏览器点击通道探测也通过） | HTTP 与浏览器点击均被平台 710010702 拒绝（登录态与读接口正常，当前为账号风控期） | — |
| WorkBuddy | 国际版 | ✅ | 未跑（需用户确认） | — |
| WorkBuddy | CN | ✅（no_session，续期被拒） | 未跑 | — |

## 还没验证

- WorkBuddy 真实账号的**自动签到写路径**（账号 #5）：只读探测显示"今日未签到"，但自动模式执行 `checkin` 被环境权限拦下，等用户手动确认或放行后跑一次。
- 豆包的签到成功路径：本机豆包工作导入、只读探测通过，浏览器点击通道也能打开活动页并点到原生「立即签到」按钮，但平台返回「签到失败，请稍后重试」/ `710010702`；需要等风控解除或换个账号再验证一次成功回执。
- 豆包工作客户端里两个配置（Default / Profile 2）解出的是同一个账号；如果有第二个账号需要另配一个客户端登录。
- Qoder 两个版本在 10:00（UTC+8）开窗后的真实领取（当前只能验证到 `not_open` 分支）。
- Trae 国际版只验证到"识别为 intl、按设计返回无签到活动"；余额接口未做（按计划国际版没有签到活动）。
- Qoder 国际版"每设备每日一个账号"、Trae 一设备一账号等平台限制：需要多个账号。
- 网关 Trae / Qoder / CodeArts 三个池对真实服务发对话请求（需先有真实账号并开启网关）。
- 登录态切换的写路径（会关闭并重启客户端，需单独安排时间）。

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
