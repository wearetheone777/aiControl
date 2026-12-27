# ZCode：Start Plan 有额度，但聊天里选不到 / 显示未就绪（连接选择的 legacy 迁移是单向的）

> **上游 issue 文案草稿**。只在这里整理，没有真的去提。
>
> 证据来源：本机两次只读观测（2026-12-12 ~ 12-13、2026-12-27）+ 客户端 4.2.1 安装包内源码的阅读。
> 文中标「待确认」的是没有直接证据、需要上游核对的推断；其余都可以用随文的巡检工具在本机复跑出来。

## 建议标题

Provider family connection selection: legacy migration is one-way, Start Plan with remaining quota cannot be selected in chat

## 环境

- ZCode 桌面端 4.2.1，Windows（日志里 `billing/balance` 的请求地址带 `app_version=4.2.1`）。
- 账号有 Start Plan 额度：`billing/balance` 返回 `providerId = account:<家族>-start-plan`、`balances[].remaining_units > 0`。
- 数据目录 `~/.zcode/v2/`：`setting.json`、`provider_config.json`、`credentials.json`、`logs/YYYY-MM-DD.log`。

## 现象

服务端明明还有 Start Plan 额度，聊天窗口里却选不到 Start Plan 的 provider，或者显示「未就绪」；
本地的连接选择和默认模型停在个人编程套餐（`individual-coding-plan`）上。

本地文件呈现的错位形状（两次观测都一样）：

| 键 | 文件 | 值 |
|---|---|---|
| `modelProviderFamilySelectedKeys[家族]`（旧键） | `setting.json` | `coding-plan:builtin:<家族>-start-plan` |
| `providerFamilyConnectionSelections[家族].kind`（权威键） | `setting.json` | `individual-coding-plan` |

旧键说选的是 Start Plan，权威键说选的是个人编程套餐。连接列表是按权威键生成的，
所以 Start Plan 的 provider 不会成为当前连接。

## 两次复现

两次都是本机的真实发生，不是人为构造；每次都留下了备份文件或日志作证。

### 第一次：2026-12-12 ~ 12-13

手工修正前的备份（`~/.zcode/v2/` 下，文件名里的时间是备份时刻）：

- `provider_config.json.bak-20261212-031905`、`.bak-20261213-033041`：
  `defaultModelSelection = { providerId: "account:zai-individual-coding-plan", modelId: "glm-5.3-flash" }`
  —— 默认模型落在 zai 的**个人编程套餐**上。
- `setting.json.bak-family-20261213-033755`：
  - `providerFamilyDomain = "zai"`，`providerFamilyDomainUpdatedAt = 1797102818124`，`providerFamilyDomainMigrated = true`
  - `providerFamilyConnectionSelections = { zai: {kind: "individual-coding-plan"}, bigmodel: {kind: "individual-coding-plan"} }`
  - `modelProviderFamilySelectedKeys = { zai: "coding-plan:builtin:zai-start-plan", bigmodel: "coding-plan:builtin:bigmodel-coding-plan" }`

  zai 的旧键已经指向 Start Plan，权威键却还是个人编程套餐。

### 第二次：2026-12-27

日志 `logs/2026-12-27.log` 里的 `billing/balance` 响应（同一行里 `success: true` 的才计）：

| providerId | 时间段 | remaining_units |
|---|---|---|
| `account:zai-start-plan` | 00:03:26 → 14:48:07（41 次） | 95,610,083 → **0** |
| `account:bigmodel-start-plan` | 14:51:49 → 23:09:36（截至 23:09 共 99 次） | 100,000,000 → 62,736,433 |

zai 的 Start Plan 在 14:48 用完，三分钟后客户端已经在查 bigmodel 的 Start Plan（额度是满的）。
zai 用完之后发生了什么（自动切换还是人工操作）**待确认**。

同一时刻的本地文件：

- `setting.json`（修改于 22:58:59）：
  - `providerFamilyDomain = "bigmodel"`，`providerFamilyDomainUpdatedAt = 1798378244498`，`providerFamilyDomainMigrated = true`
  - `providerFamilyConnectionSelections = { zai: {kind: "individual-coding-plan"}, bigmodel: {kind: "individual-coding-plan"} }`
  - `modelProviderFamilySelectedKeys = { zai: "coding-plan:builtin:zai-start-plan", bigmodel: "coding-plan:builtin:bigmodel-coding-plan" }`
- `provider_config.json`（修改于 21:26:55）：
  `config.defaultModelSelection = { providerId: "account:bigmodel-start-plan", modelId: "GLM-5.4" }`
- `credentials.json`：有 `account-provider:account:zai-start-plan:identity`，没有任何 `account-provider:account:bigmodel-start-plan:*` 的键
  （但 bigmodel 的 Start Plan 余额请求一直是成功的，登录态应该存在别的前缀的键里）。

这一次错位在 bigmodel 上：额度在 `account:bigmodel-start-plan`，域名和默认模型也都是它，
只有权威键 `providerFamilyConnectionSelections.bigmodel.kind` 还是 `individual-coding-plan`。
zai 那边「旧键是 start-plan、权威键是个人编程套餐」的形状与 12-13 的备份完全相同，一直没变。

## 最小复现步骤

前两步和第四步的代码路径可以在源码里直接对照；第三步「只有旧键被更新」是**待确认**的环节（见下）。

1. 让 `setting.json` 处于迁移前的形状：没有 `providerFamilyConnectionSelections`，
   但有 `modelProviderFamilySelectedKeys[家族] = "coding-plan:builtin:<家族>-coding-plan"`，且该家族的模式不是 `apiKey`。
2. 启动客户端。`needsLegacyAccountConnectionMigration` 为真，`migrateLegacyAccountConnectionSettings`
   写入 `providerFamilyConnectionSelections[家族] = {kind: "individual-coding-plan"}`。从此权威键存在。
3. 给这个账号开通 Start Plan，使 `billing/balance` 返回 `providerId = account:<家族>-start-plan` 且有余额，
   同时 `modelProviderFamilySelectedKeys[家族]` 变成 `coding-plan:builtin:<家族>-start-plan`
   （本机两次都是这个状态）。**待确认**：是哪条路径只更新了旧键——候选有设置同步、旧版本客户端、Start Plan 推荐流程。
4. 重启客户端。迁移函数看到 `providerFamilyConnectionSelections` 已存在，直接原样返回；权威键仍是个人编程套餐。
5. 打开聊天窗口的模型 / 连接选择：连接列表由权威键生成，Start Plan 的 provider 不是当前连接。

## 源码位置

均在 4.2.1 安装包的 `resources/app.asar` 内。

### `out/host/chunk-V5Y4MGRO.js:1127` —— legacy 迁移没有反迁移

```js
// needsLegacyAccountConnectionMigration
function zr(t){ let e=Te(t);
  return !Object.hasOwn(e,"providerFamilyConnectionSelections")
       && (Object.hasOwn(e,"modelProviderFamilySelectedKeys") || Object.hasOwn(e,"modelProviderFamilyModes")) }

// migrateLegacyAccountConnectionSettings：只在上面为真时跑一次
function si(t){ if(!zr(t)) return t; …
  for (let i of ["zai","bigmodel"]) { …
    if (a===`coding-plan:builtin:${i}-start-plan`)      o[i]={kind:"start-plan"};
    else if (a===`coding-plan:builtin:${i}-coding-plan`) o[i]={kind:"individual-coding-plan"};
    else { /* team-plan:builtin:<家族>-coding-plan:<product>:<org>:<project> → team-coding-plan */ } }
  return {...e, providerFamilyConnectionSelections:o} }
```

- 触发条件只看「权威键不存在」。权威键一旦落盘，旧键再怎么变都不会被采纳，也没有任何路径把旧键的值合回去。
- 同一行的 `settingService.update`：带 `providerFamilyConnectionSelections` 的更新必须附 `providerFamilyDomainUpdatedAt` 做 CAS
  （`"Account connection CAS required"`），冲突时抛 `"Account connection settings changed"`。

### `out/renderer/assets/styles-7PG7NJkP.js:531` —— 聊天窗口切换连接时的写入

```js
async function Usn({family:e, selection:t, read:n, update:r, synchronize:i}){
  let a={...await n()},
      o=Math.max(Date.now(),(a.providerFamilyDomainUpdatedAt??0)+1);
  await r({ providerFamilyDomain:e, providerFamilyDomainUpdatedAt:o, providerFamilyDomainMigrated:!0,
            providerFamilyConnectionSelections:{...a.providerFamilyConnectionSelections,[e]:t} },
          { providerFamilyDomain:a.providerFamilyDomain, providerFamilyConnectionSelections:a.providerFamilyConnectionSelections,
            providerFamilyDomainUpdatedAt:a.providerFamilyDomainUpdatedAt??0 });   // CAS 期望值
  try { return await i() }
  catch(s) { /* 同步失败则回滚到旧选择，并用新的时间戳再写一次 */ } }
```

之后同一行里，composer 从该 provider 的可用模型里挑一个写 `defaultModelSelection = {providerId, modelId}`
（没有可用模型时抛 `"Selected connection has no available models"`）。旧键 `modelProviderFamilySelectedKeys` 不在这条路径上被写。

> 更正一个常见说法：531 并不是唯一的写入点。同一文件 **733 行**（设置页切换连接）写同样五个键，
> 时间戳用的是 `Date.now()`；**767 行**的 `opr`（Root 组件里的「纠正 provider family」：当前域名下既没有连接选择、
> 也不在家族列表里时，把域名改指到别的家族）只改 `providerFamilyDomain` 和时间戳。
> 三处都经过 `settingService.update` + CAS。问题不在写入路径，在于旧键与权威键之间没有反向迁移。

## 期望行为

1. **旧键与权威键不一致时要有裁决**：要么把旧键的值合回权威键（反向迁移），要么迁移完成后停止读写旧键，
   保证两者不会各说各话。
2. **有额度却选不到时要给出口**：`billing/balance` 显示某家族的 Start Plan 有余量、而该家族的连接选择是个人编程套餐时，
   聊天窗口应提供「切换到 Start Plan」的入口或明确提示，而不是显示「未就绪」。
3. **保留现有的并发保护**：CAS 与单调递增的 `providerFamilyDomainUpdatedAt` 是对的，修复时不要去掉。

## 临时规避

在聊天窗口里手动把该家族的连接切到 Start Plan 一次即可：这会走 531 行的 `Usn`，把权威键写成 `{kind: "start-plan"}`。
或者用本仓库的只读巡检工具先看、再改（默认只报告；`--apply` 先打 dry-run 预览、先备份原文件，建议先退出 ZCode）：

```powershell
python tools/check_zcode_provider_alignment.py          # dry-run，退出码 0 一致 / 2 错位 / 3 无额度或未登录
python tools/check_zcode_provider_alignment.py --json   # 机器可读
python tools/check_zcode_provider_alignment.py --apply  # 备份后写入（只在确认预览无误后使用）
```

这只是本地的临时办法，不替代上游修复：下次旧键再被单独更新，错位还会出现。

## 附：核对命令

```powershell
# 今天日志里各 provider 的 billing/balance 成功响应（只看结论字段）
python tools/check_zcode_provider_alignment.py --json
```
