# 前端面板第三轮：空态/错误态、长文本、口径一致与操作确认 · 设计稿（2026-12-25）

> 编号说明：本批 4 个条目尚未登记 F 编号（主控统一分配），以下称「待登记 1–4」。
> 范围：只改 `frontend/dist/js/pages/**`、`frontend/dist/js/app.js`、`frontend/dist/js/ui.js`（如必要）、`frontend/dist/css/app.css`；`backend/app/api/` 本轮**不需要改**（口径核对后后端已满足，见条目三）；不改 `services/**` / `adapters/**` / `gateway/**` / `backend/tests/**` 既有测试 / `conftest.py` / `docs/**` 既有文件 / `scripts/**`。测试新增 `backend/tests/test_frontend_pass3_*.py`（沿用 pass2 命名，pytest 从 backend 目录收集）。
> 工作树：`.worktrees/feat-frontend-pass3-20251225`（分支 `feat/frontend-pass3-20251225`，基于 dev 0b105a6）。

## 只读盘点证据（主目录 dev 代码 + 工作树同源）

### 待登记 1：空态 / 加载中 / 加载失败三态完整性

| # | 位置 | 现状（问题） |
|---|------|--------------|
| A1 | `pages/settings.js:864,869` `pageSettings` | `API.customPlatforms().catch(() => [])`、`API.proxies().catch(() => [])`：接口失败被当成空列表，代理池卡片显示「还没有代理」、自定义平台卡片显示「还没有自定义平台」——**失败伪装成空态**。 |
| A2 | `pages/settings.js:870-871` | `API.autoBackups().catch(() => null)`、`API.syncConfig().catch(() => null)`：失败后 `_autoBackups/_syncConfig` 为 null，`autoBackupBox()` 显示「还没有自动备份」，`syncBox()` 显示空表单且不提示——**备份页失败伪装成没有备份 / 未配置**。 |
| A3 | `pages/accounts.js:220-221` | `API.accountGroups().catch(() => ({groups:[],tags:[]}))`、`API.trashList().then(...).catch(() => 0)`：分组/标签读取失败时筛选下拉静默消失；回收站数量失败显示为 0——**失败被吞**。 |
| A4 | `pages/runlog.js:73-83 refreshRunlogList` | 刷新/改筛选/自动刷新失败只 `toast`，`#rl-body` 保持旧内容（首次为空时一片空白）；没有错误态，也没有在重试时给加载态。 |
| A5 | `pages/credits.js:733-736` | 今日余额采样 `API.creditsBalanceHistory` 失败被 `catch` 成 `{empty:true,total:[]}`，`creditsIntraday` 显示「还没有余额采样」——**失败伪装成空态**。 |
| A6 | `pages/gateway.js:595` | `API.gatewayModelRules().catch(() => ({rules:[],accounts:[]}))`：模型规则接口失败显示「还没有模型规则」——**失败伪装成空态**。 |
| A7 | 任务页（自动化编排） | 核对结论：`pageTasksAuto` 的 `API.tasks()`/`API.jobs()` 失败会冒泡到 `app.js render()` 的 catch，显示整页「加载失败：…」；`openTaskLogs` 已有加载态/错误态/空态（pass2 已做）。**无需改动**，记入「查证但不成立/无需改」。 |

**设计**：
- `settings.js` 新增模块级 `_settingsErrs = { proxies: '', custom: '', autoBackup: '', sync: '' }`。
  - `pageSettings` 用 `.catch(err => { …; return 默认值 })` 把 `err.message` 记进 `_settingsErrs`（成功则清空）。
  - `proxyCard(list, cooldownMinutes, err)`：`err` 非空时卡片主体渲染 `emptyBlock('代理池加载失败：' + err, 'alert')` + 重试按钮 `data-act="go" data-arg="settings"`，不再显示「还没有代理」；成功且空时保留原文案。
  - `platformCard(list, err)`：`err` 非空渲染 `emptyBlock('自定义平台加载失败：' + err, 'alert')` + 重试按钮；成功且空保留「还没有自定义平台」。
  - `autoBackupBox()`：`_settingsErrs.autoBackup` 非空时页脚提示改为 `自动备份列表加载失败：…`（「立即备份」仍可用），不再写「还没有自动备份」。
  - `syncBox()`：`_settingsErrs.sync` 非空时卡片顶部显示 `云端同步配置加载失败：…` 提示。
  - 保留 `${AUTH.mode === 'multi' && !isAdmin() ? '' : autoBackupBox()}` 与 `syncBox()` 原调用形态（既有多用户测试断言原样保留）。
- `accounts.js` `pageAccounts`：分别记录 `groupsErr` / `trashErr`；分组标签失败时筛选条后追加 `<span class="hint">分组 / 标签读取失败：…</span>`；回收站数量失败时按钮示意为 `回收站 (?)` 且 title 带失败原因。
- `runlog.js`：`refreshRunlogList` 开头若 `#rl-body` 里没有 `.rl-list`（首次/上一次错误态）先显示加载态 `正在读取运行日志…`（spinner）；失败时把 `#rl-body` 换成 `emptyBlock('运行日志加载失败：' + err.message, 'alert')` 并 toast `刷新运行日志失败：…`（不再保留陈旧内容）；成功仍走原 `runlogListHtml`（含空态）。
- `credits.js`：`pageCredits` 捕获 `intradayErr` 传给 `creditsIntraday(intraday, scopeLabel, err)`；`err` 非空时渲染 `emptyBlock('今日余额采样加载失败：' + err, 'alert')`，不再显示「还没有余额采样」。
- `gateway.js`：`pageGateway` 捕获 `modelRulesErr` 并入 `merged.modelRulesErr`；`gatewayModelRules(state)` 在 `state.modelRulesErr` 非空时表格位置渲染 `emptyBlock('模型规则加载失败：' + err, 'alert')`。

### 待登记 2：长列表与长文本可用性

| # | 位置 | 问题 |
|---|------|------|
| B1 | `pages/runlog.js:22-26 runlogLine` + `css .rl-msg` | 运行日志消息 `white-space:pre-wrap;word-break:break-word` 全量展开：一条 5KB 的堆栈会把列表撑成巨长，关键行被淹没；长消息没有折叠/展开，也没有 `title` 悬浮全文。 |
| B2 | `pages/tasks.js:450 resultsTable` | 任务结果「说明」列 `<td class="wrap">` 无 `title`、无行数限制，平台返回的长错误/长 URL 把表格行撑高并把表格拉宽（横向滚动条）。 |
| B3 | `pages/accounts.js:65 checkinResultSection` | 最近 14 天原因列 `.ck-reason` 无截断无 `title`，长失败原因撑破列宽。 |
| B4 | `pages/credits.js:889 流水说明列` | 本地流水 `note` 原文 `${esc(crNoteText(x))}` 无上限、无 `title`，长备注（如带 URL 的签到 note）撑宽整张表。 |
| B5 | `pages/accounts.js:241-242 分组/标签 chip` | `.chip` 为 `white-space:nowrap` 且无最大宽度，40 字分组名在账号列里溢出；`title` 只写「分组/标签」看不到全名。 |
| B6 | `pages/gateway.js:242` 账号池健康「最近失败」 | `last_failure.error` 长文本 `wrap` 无 `title`，长错误撑高行。 |
| B7 | `css .log` | 任务执行日志 `white-space:pre-wrap` 但无 `overflow-wrap:anywhere`，长无空格串（URL / trace / 路径）在日志框内产生横向滚动条。 |
| B8 | 1024 / 768 横向滚动条 | 静态审查：表格均包在 `.table-wrap{overflow-x:auto}` 内、卡片头 1180 换行、侧栏 860 收 64px；用工作树临时服务 + 浏览器在 1024×768 实测 `scrollWidth <= innerWidth`（见验收）。若发现溢出再按实际元素补规则。 |

**设计**：
- `runlog.js`：新增 `const RL_MSG_CLIP = 220` 与 `runlogMsg(m)`：长度 ≤ 阈值直接 `<span class="rl-msg">esc</span>`；超长渲染 `<span class="rl-msg" title="全文">`，内含 `.rl-clip`（前 220 字 + …，CSS 3 行截断）+ `.rl-full[hidden]` 全文 + 按钮 `data-act="rl-toggle"`（展开全文/收起）；`runlogLine` 改用 `runlogMsg`；`app.js` 的 ACT 增加 `rl-toggle` 切换 clip/full 的 hidden 与按钮文字（`.rl-msg` 内用 `closest` 定位）。
- CSS 新增：`.clamp2,.clamp3{display:-webkit-box;-webkit-box-orient:vertical;overflow:hidden;overflow-wrap:anywhere;word-break:break-word}`（2/3 行），`.rl-clip` 复用 3 行截断，`.rl-full{white-space:pre-wrap;overflow-wrap:anywhere}`，`.rl-more` 小号 chip；`.log{overflow-wrap:anywhere;word-break:break-word}`；`.cr-note{max-width:360px;white-space:normal;overflow-wrap:anywhere;line-height:1.5}`；`.acct-meta .chip{max-width:100%;overflow:hidden;text-overflow:ellipsis}`；`.rl-src` 保留省略号（已有 title）。
- `tasks.js resultsTable`：说明列改 `<td class="wrap"><span class="clamp3" title="${esc(msg)}">${esc(msg)}</span></td>`（空消息保持 '—'）。
- `accounts.js checkinResultSection`：行内原因 `<span class="clamp2" title="${esc(rmsg)}">`；`ck-msg` 详情里的完整原因保留（可读全文）。
- `accounts.js` 分组/标签 chip 的 `title` 改为「分组：全名」「标签：全名」。
- `credits.js` 流水说明列：`<td class="cr-note" title="全量说明"><span class="clamp2">说明</span></td>`（`—` 时不加 title）。
- `gateway.js` 最近失败列：`error` 用 `<span class="clamp2" title="${esc(err)}">` 包裹。
- 窄屏：实测 1024 / 768 后按结果补 CSS（如无溢出则在汇报中写实测证据）。

### 待登记 3：前端时间与数字口径

| # | 位置 | 现状（问题） |
|---|------|--------------|
| C1 | `app.js:375-380 export-ledger-csv` | `API.ledgerCsv()` 不带 `account_id` / `days`：页面当前选的是「仅某账号 / 近 7 天」时，导出的 CSV 却是全部账号全部时间，**展示口径与导出口径不一致**（后端 `/api/credits/ledger.csv` 已支持 `account_id` 与 `days` 0..3650）。 |
| C2 | `pages/credits.js:960 本地流水表头` | 列名只写「余额」，值为本地流水累计 `balance_after`，不是平台实时余额；今日导出批统一 CSV 列名为「变动后余额(本地流水累计)」，界面与导出口径对不上。 |
| C3 | `pages/gateway.js:240 账号池健康成功率` | `Math.round(a.ok_rate * 100)%` 取整（1/3 → 33%），而同页用量表用 `pct()` / `fmtPct` 保留 1 位小数（33.3%）；后端 `ok_rate` 为 4 位小数比例，同一指标两套小数位。 |
| C4 | `pages/gateway.js:11 fmtCost` | 固定拼 `$`：后端 `pricing.currency()` 可配置（默认 USD），若为 CNY 仍显示 `$`，单位与后端口径不一致。 |
| C5 | 时间范围越界 422 | 核对结论：`RL_HOURS` 1/24/168（后端 1..8760）、`gatewayUsage` 7/14/30（后端 1..90）、`_reqFilter.days` 0/1/7/30（后端 0..90）、`_creditsDays` 7/30/90（后端 1..365）、`_creditsTrendDays`/`_creditsFlowDays`/`_tvDays`/`_growthDays`/`_qtDays`/`_xhxDays` 7/14/30（后端 1..90 / 2..365）、`days:1` 采样与 `days:30` 趋势均在范围内，末导出 `days` 只会传 7/30/90（0..3650）——**不会发出越界值**，无需改。 |
| C6 | 数字小数位核对 | 签到天数整数、积分余额整数（`balance_after` INTEGER）、千问消耗 `round(...,4)` 与 `qtNum(4)`、成功率比例 `round(...,4)` 与 `fmtPct(1)`、平台实时余额 `rpFmt` 两位小数（`checkinBalanceSummary` 同口径）一致；仅 C3/C4 两处需修。 |

**设计**：
- `credits.js` 新增 `creditsLedgerCsvParams()`：`_creditsLedgerAll` 为 false 且 `_creditsSel` 存在时带 `account_id`；`_creditsLedgerTime` 为数字时带 `days`（`all` 不带）；新增 `creditsLedgerCsvHint()` 生成导出按钮 title（当前范围 + 时间窗 + 「按流水表全量导出，不受页面最近 500 条限制」）。
- `app.js` `export-ledger-csv`：`const p = creditsLedgerCsvParams(); API.ledgerCsv(p.account_id, p.days)`；toast 写明范围。
- `credits.js` 流水表头改为 `<th title="本地流水累计的余额（不是平台实时余额）；导出 CSV 列名：变动后余额(本地流水累计)">变动后余额(本地流水累计)</th>`。
- `gateway.js`：健康表成功率改 `fmtPct(a.ok_rate * 100, 1)`；`fmtCost(v, cur)` 增加币种参数（CNY → ¥，其余 → $），所有调用点传 `currency` / `merged.currency`。
- 后端 API 无需改动：`/api/credits/ledger.csv` 已接收 `account_id`/`days` 且 `@endpoint` 公共校验 0..3650。

### 待登记 4：破坏性操作的确认、影响条数与进行中禁用态

| # | 位置 | 现状（问题） |
|---|------|--------------|
| D1 | `pages/accounts.js:1100 saveCredential` | 保存新凭据直接 `PUT /api/accounts/{id}` 覆盖旧凭据，**没有二次确认**（覆盖后无法找回）；按钮只带 `data-id/data-platform`，没带账号别名。 |
| D2 | `pages/accounts.js:797 importLocal`、`:848 importBrowserAccount` | 带 `target`（更新已有账号凭据）时无二次确认，直接覆盖。 |
| D3 | `app.js:360 del-platform`、`:913 gw-del-key`、`:890 gw-rule-del` | 有 `confirm` 但请求没有包 `withLoading`：删除按钮不进入禁用/进行中态，连点会重复发 DELETE（第二次 404 报错）。 |
| D4 | `app.js:522 runBatch`、`:479 batch-enable`/`batch-disable` | 批量启用/停用点一下直接执行，不显示影响条数；`runBatch` 运行中只禁用被点的那一个按钮，其它批量按钮仍可点，重复触发批处理。 |
| D5 | `pages/accounts.js:191 batchCheckinStream`、`pages/tasks.js:341 runTaskStream` | 双击入口会再次调用 `openProgress`（`openProgress` 检测到已有弹窗会 `closeModal()` 中止上一条流并重新开跑）：没有「进行中」拦截。 |
| D6 | `app.js:628 import-backup`、`:537 restore-auto-backup`、`:565 restore-sync`、`:505 trash-purge-all` | confirm 文案没说明「replace 前会自动生成安全快照」（df08346 新增能力）、清空回收站没带条数；用户不知道有回退点。 |

**设计**：
- `accounts.js`：`saveCredential` 发起请求前 `confirm('用新填写的凭据覆盖「<别名>」已保存的凭据？原凭据会被替换且无法找回，保存后会立即测试新凭据。')`（`openCredentialEditor` 按钮加 `data-alias`）；`importLocal` / `importBrowserAccount` 带 `target` 时分别 confirm 覆盖提示。
- `app.js`：`del-platform` / `gw-del-key` / `gw-rule-del` 改为 `withLoading(el, async () => { try { … } catch (err) { toast(err.message, 'err'); } })`。
- 批量：`batch-enable` / `batch-disable` 先 confirm 并写明「选中的 N 个账号」；`batch-group` / `batch-tags` 的弹窗说明带上 `_acctSel.size`；`runBatch` 增加 `_batchBusy` 互斥 + 运行中禁用 `.batch-actions button`，`finally` 恢复；`batchCheckinStream` 增加 `_batchStreamActive` 守卫（`finally` 复位）；`runTaskStream` 增加 `_taskStreamActive` 守卫（`finally` 复位）；`preview-confirm` 增加 `_confirmBusy` 守卫。
- 文案：`trash-purge-all` 按钮带 `data-count`，confirm 含「（共 N 个账号）」；`import-backup` replace 的 confirm 写明「还原前会自动生成一份安全快照（auto-safety-…），仍建议先导出备份」；`restore-auto-backup` / `restore-sync` 的 confirm 补一句「还原前会自动生成一份安全快照」。

## 验收

1. 新增 4 个测试文件（每条目一个），node + vm 加载真实前端脚本 / 解析 CSS + 假 DOM 驱动 ACT，先红后绿。
2. 改动 JS 全部 `node --check` 通过；既有前端主题测试（pass2 ×3、robustness ×4、fe_docs_display_alignment、i18n、settings_global）全绿。
3. 工作树内跑受影响主题 + 全量 pytest（仅两项已知环境失败）。
4. 1024×768 / 768×768 浏览器实测无横向滚动条（工作树临时服务 + 独立临时数据目录，不动 8123 与主库）；失败则记录原因不硬卡。
5. 只本地提交，rebase 到最新 dev 后 fast-forward 合回，不 push；清理工作树内探针与临时数据目录。

## 查证但不成立 / 无需改

- 任务页（自动化编排）：`API.tasks()`/`API.jobs()` 失败冒泡到 `app.js render()` 的整页错误态，`openTaskLogs` 已有三态（pass2）；不成立。
- 时间参数越界 422：现有所有时间控件选项都在后端校验区间内（见 C5），不成立；导出 `days` 只传 7/30/90，也不越界。
- 账号没有独立「备注」字段（`accounts` 表仅 alias / group_name / tags；`account_overview` 无 note）；长文本来自别名、分组/标签、签到 detail.message、流水 note、任务结果 message，均已按 B2–B5 处理。
- 后端 `accounts`/`runlog` 相关 API 无契约缺口：`/api/credits/ledger.csv` 已支持 `account_id`/`days`；`/api/runlog` hours 1..8760 与前端选项一致。本轮不动 `backend/app/api/`。
