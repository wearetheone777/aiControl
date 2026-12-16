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

## 实测覆盖到的平台（真实）

| 平台 | 版本 | 只读探测 | 签到写入 | 幂等（重复跑 already） |
|---|---|---|---|---|
| Trae | CN | ✅ | ✅ | ✅ |
| Trae | 国际版 | ✅（识别 `intl`，无签到活动） | 未跑 | — |
| Qoder | CN | ✅ | ✅ 返回 `cooldown/not_open`（窗口未开） | — |
| Qoder | 国际版 | ✅ | ✅ 返回 `cooldown/not_open` | — |
| 百度搭子 | CN | ✅ | ✅ | ✅ |
| WorkBuddy | 国际版 | ✅ | 未跑（需用户确认） | — |
| WorkBuddy | CN | ✅（no_session，续期被拒） | 未跑 | — |

## 还没验证

- WorkBuddy 真实账号的**自动签到写路径**（账号 #5）：只读探测显示"今日未签到"，但自动模式执行 `checkin` 被环境权限拦下，等用户手动确认或放行后跑一次。
- 豆包、LobsterAI、智谱清言的真实账号：当前库里只有演示账号，本机也没有已登录的客户端；需要手填凭据或浏览器登录后跑。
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
