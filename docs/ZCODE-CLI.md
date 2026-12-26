# ZCode CLI 接入说明（zcode.cjs）

> 结论先行：**当前这台机器上 ZCode CLI 的 `-p` 跑不通**，不是额度问题，是它走的是
> `zai-api`（API Key 那条路），不认图形界面正在用的 `account:zai-start-plan`（OAuth 那份额度）。
> 请求在本地签名阶段就失败，**零 token 消耗**。想让 CLI 干活，得先解决下面的 N1。

> 关键词提示：图形界面要「完全退出」再让 CLI 独占；不要在 GUI 有任务在跑时用 CLI，
> 两条链路会抢同一个 `~/.zcode` 会话库。

## 1. 环境事实

| 项 | 值 |
| --- | --- |
| 安装根 | `C:\Users\zhou\AppData\Local\Programs\ZCode` |
| CLI 本体 | `resources\glm\zcode.cjs`（`zcode 0.18.4`，16 MB node bundle） |
| 解释器 | 任意 ≥ Node 22（实测 `v26.13.1`）；PATH 上没有 `zcode` 命令，必须 `node <cjs>` |
| 内置 provider 配置 | `resources\config\provider\zcode-builtin.json`（**注意不在 `resources\glm\provider\`**） |
| 个人 provider 配置 | `~/.zcode/v2/provider_config.json` |
| 凭据 | `~/.zcode/v2/credentials.json` + OS 密钥库（`credential-source: os`） |
| 运行日志 | `~/.zcode/cli/log/zcode-YYYY-MM-DD.jsonl`（**单数 `log`，不是 `logs`**） |
| 模型 IO | `~/.zcode/cli/rollout/model-io-<sessionId>.jsonl` |
| 会话库 | `~/.zcode/cli/db/db.sqlite`；任务索引 `~/.zcode/v2/tasks-index.sqlite` |

`--help` 里没有任何 `usage` / `quota` / `status` 子命令；额度只能在图形界面里看。

## 2. 可直接复制的命令（当前会被 N1 挡住）

```powershell
$ZC      = "C:\Users\zhou\AppData\Local\Programs\ZCode\resources\glm\zcode.cjs"
$BUILTIN = "C:\Users\zhou\AppData\Local\Programs\ZCode\resources\config\provider\zcode-builtin.json"
$PERSONAL= "C:\Users\zhou\.zcode\v2\provider_config.json"

# 两个变量必须成对提供，缺一个就抛「路径必须同时提供」
$env:ZCODE_BUILTIN_PROVIDER_CONFIG_FILE  = $BUILTIN
$env:ZCODE_PERSONAL_PROVIDER_CONFIG_FILE = $PERSONAL

node $ZC -p "你的任务描述" `
  --cwd "C:\code\zcode\aiControl" `
  --mode build `
  --json
```

- 建议超时：单轮小任务 **10 分钟**；带跑测试的开发任务 **30–60 分钟**（CLI 不会自己退出，卡住要手动杀）。
- `--mode`：`build`/`edit` 可写文件，`plan` 只读，`yolo`（`-p` 的默认值）自动批准全部工具——**默认值最危险，务必显式写**。
- 只想让它回话、不碰仓库时，再加 `--disallowed-tools "Bash Edit Write"`，并把 `--cwd` 指到一个空目录。
- 续跑上一轮：`--resume <sessionId>` 或 `-c`（同目录最近一次）。
- 机器可读：加 `--json`。

**为什么需要那两个环境变量**：节点 bundle 用
`join(dirname(zcode.cjs), "provider/zcode-builtin.json")` 和
`resolve(dirname(zcode.cjs), "../../../../../config/provider/zcode-builtin.json")`
两个候选去找配置，分别落到 `resources\glm\provider\` 和 `C:\Users\zhou\AppData\config\provider\`，
**两处都不存在**；真实文件在 `resources\config\provider\`。这是打包目录层级错位，
用官方内置的 `ZCODE_BUILTIN_PROVIDER_CONFIG_FILE` / `ZCODE_PERSONAL_PROVIDER_CONFIG_FILE`
成对覆盖即可绕过，**不需要改任何配置文件**。

不带这两个变量时，CLI 直接退出码 1：

```
无法定位 CLI ZCode Built-in Provider Config：
C:\Users\zhou\AppData\Local\Programs\ZCode\resources\glm\provider\zcode-builtin.json,
C:\Users\zhou\AppData\config\provider\zcode-builtin.json
```

## 3. N1：CLI 只走 `zai-api`，不认图形界面的 OAuth 额度（当前拦路石）

带上第 2 节的两个变量后，CLI 能正常启动，但真正发请求时报：

```
AiSdkModelAdapterError: Model provider is missing an API key, or the API key format is invalid.
  code: 'provider_not_configured'
  cause: ClientRequestSigningV4Error: Client signing requires an API Key or Project Access Token.
    reason: 'invalid_credential'
  context: { providerId: 'zai-api', source: 'runtime', retryable: false }
```

### 为什么

- 图形界面用的是 **OAuth + `account:zai-start-plan`**：
  `~/.zcode/v2/setting.json` 里
  `modelProviderFamilyModes.zai = "oauth"`、
  `providerFamilyConnectionSelections.zai.kind = "start-plan"`。
  日志里每条请求都带 `providerId: "account:zai-start-plan"`、`modelId: "GLM-5.4"`。
- CLI 的 `-p` 解析出的是 **`zai-api`**：由 `~/.zcode/v2/provider_config.json` 的
  `providerOrder: ["zai-api"]` 决定，该 provider 的 access 类型是
  `zhipu-coding-plan-api-key`，即**必须给 API Key**。
- 那个字段里存的 32 位纯 hex、不含 `.`、仅 14 种字符，
  **不是真实智谱 key 的形态**（真实格式是 `{32hex}.{16}`），是密文/引用；
  CLI 在 Electron 之外解不开，于是当成「没有 key」。
- 已验证 **改 `defaultModelSelection` 无效**：把个人配置的 `defaultModelSelection`
  改成 `account:zai-start-plan / GLM-5.4` 后再跑，仍然 `providerId: 'zai-api'`。
  也就是说 provider 由 `providerOrder` 决定，不能靠默认选择绕过去。
- CLI 自身**没有** `--model` / `--provider` 参数（`parseArgs` 选项表里只有
  `prompt/resume/target/mode/cwd/locale/surface/...`），无法在命令行上指定走哪套账号。

### 三条出路（都需要人决定，不能自动做）

1. **给 `zai-api` 配一个真 API Key**（推荐先问：这会把 CLI 的消耗切到 API 计费，不再是那份 OAuth 额度）。
   在图形界面「Provider 设置」里填，或在 `ZCODE_CREDENTIAL_SECRET` / OS 密钥库可用的环境下让它能解密。
   填完用第 2 节命令验证：应看到 `"providerId": "zai-api"` 且正常出文。
2. **只用图形界面**：额度、登录态、会话都在 GUI 里，CLI 这条路暂时不通。
3. **把 `zai-api` 从 `providerOrder` 里摘掉**，让默认选择生效到 OAuth 账号——**未验证**，
   改的是 `provider_config.json`，会影响图形界面本身的取号，动之前务必先备份并与用户确认。

> 不要把账号密码 / 验证码 / 私钥贴进对话或写进脚本。需要重新登录时让用户自己跑
> `node "$ZC" login zai`（`--no-browser` 只打印 OAuth URL）。

## 4. 怎么自己核对「本次调用到底花没花额度」

调用前后各拍一次快照，比对这三个地方：

```powershell
# 1) 日志新增行里有没有 usage*Tokens（有才是真发出去并计费）
$log = "C:\Users\zhou\.zcode\cli\log\zcode-$(Get-Date -Format yyyy-MM-dd).jsonl"
(Get-Content $log | Measure-Object -Line).Lines
Select-String -Path $log -Pattern "usageTotalTokens|usageInputTokens" | Select-Object -Last 3

# 2) 每次调用都会新建一个 rollout 文件（请求体落盘，不代表计费）
Get-ChildItem "C:\Users\zhou\.zcode\cli\rollout" | Sort-Object LastWriteTime -Descending | Select-Object -First 3 Name,Length,LastWriteTime

# 3) 会话库 / 任务索引有没有新记录
Get-ChildItem "C:\Users\zhou\.zcode\cli\db" | Select-Object Name,Length,LastWriteTime
```

关键事件链（成功 vs 失败一眼可分）：

- 成功：`model.request.started` → `model.request.completed`（带 `usageTotalTokens`）→ `turn.completed`
- 本次失败：`model.request.started` → `model.client_signing.request_failed_closed` → `model.request.failed` → `turn.failed`

字段名：`usageInputTokens` / `usageOutputTokens` / `usageTotalTokens` / `usageCacheReadTokens`，
会话累计在 `model.request.completed` 的 `context.totalTokens`。

## 5. 开工前先确认图形界面空闲

CLI 和 GUI 共用 `~/.zcode` 会话库，**两边同时动同一个仓库会打架**。

```powershell
# 任务索引里有没有非终态任务（completed/stopped/failed/error/interrupted 之外的都算在跑）
node -e "const{DatabaseSync}=require('node:sqlite');const db=new DatabaseSync(process.env.USERPROFILE+'/.zcode/v2/tasks-index.sqlite',{readOnly:true});console.table(db.prepare("SELECT task_id,task_status,datetime(updated_at/1000,'unixepoch','localtime') updated FROM tasks ORDER BY updated_at DESC LIMIT 5").all())"
```

再看 `~/.zcode/cli/log/zcode-*.jsonl` 的 mtime 是否还在往前走；
隔 30 秒看一次，连续两次不变才算空闲。

## 6. 实测记录（2026-12-27 02:36–02:40）

| 尝试 | 命令要点 | 结果 |
| --- | --- | --- |
| 1 | `-p`，无环境变量 | 退出码 1，找不到 `zcode-builtin.json` |
| 2 | `-p` + 两个 provider 环境变量 | 退出码 1，`providerId: zai-api`，`invalid_credential` |
| 3 | 同上 + 个人配置副本把 `defaultModelSelection` 改成 `account:zai-start-plan` | 退出码 1，仍是 `providerId: zai-api` |

三次都**没有**产生任何 `usage*Tokens` 行：请求没出本机。
但每次都新建了一个 `~/.zcode/cli/db` 会话记录与 `rollout/model-io-sess_*.jsonl`——
这是"落盘了请求体"，**不等于计费**，别把它当额度消耗证据。
