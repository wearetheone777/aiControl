# 前端面板第四轮：空态/加载态/错误态补齐、长列表与长文本、i18n 补键 · 设计稿（2026-12-25）

> 编号说明：本批 3 个条目尚未登记 F 编号（主控统一分配），以下称「待登记 1–3」。
> 范围：只改 `frontend/dist/js/**`（含 `i18n-en.js`）与 `frontend/dist/css/app.css`；测试**只新增** `backend/tests/test_frontend_pass4_*.py`；`backend/app/**`、既有测试、`conftest.py`、`docs/**` 既有文件、`scripts/**` 一律不动。
> 工作树：`.worktrees/feat-frontend-pass4-20251225`（分支 `feat/frontend-pass4-20251225`，基于 dev `336ecc0`，第三轮 `8174de1` 已在其中）。

## 只读盘点证据（工作树前端源码）

### 待登记 1：空态 / 加载态 / 错误态补齐（第三轮待续①）

| # | 位置 | 现状（问题） |
|---|------|--------------|
| A1 | `pages/settings.js:864,869` `pageSettings` | `API.customPlatforms().catch(() => [])`、`API.proxies().catch(() => [])`：失败被吞成空数组，代理池卡片显示「还没有代理」、自定义平台卡片「还没有自定义平台」——**失败伪装成空态**。 |
| A2 | `pages/settings.js:870-871` | `API.autoBackups()...catch(() => null)`、`API.syncConfig()...catch(() => null)`：失败后 `_autoBackups/_syncConfig` 为 null，`autoBackupBox()` 显示「还没有自动备份」、`syncBox()` 显示空表单不提示——**失败伪装成未配置**。 |
| A3 | `pages/accounts.js:225-226` | `API.accountGroups().catch(() => ({groups:[],tags:[]}))`、`API.trashList().then(...).catch(() => 0)`：分组/标签失败时筛选下拉静默消失；回收站数量失败显示为 0——**失败被吞**。 |
| A4 | `pages/runlog.js:70-77 refreshRunlogList` | 刷新失败只 `toast(err.message,'err')`，`#rl-body` 保留旧内容（首次为空时一片空白）；没有错误态，也没有重试按钮；重试前没有加载态。 |
| A5 | `pages/credits.js:752-755` `pageCredits` | `API.creditsBalanceHistory` 失败被 `catch` 成 `{empty:true,total:[]}`，`creditsIntraday` 显示「还没有余额采样」——**失败伪装成空态**。 |
| A6 | `pages/gateway.js:598` `pageGateway` | `API.gatewayModelRules().catch(() => ({rules:[],accounts:[]}))`：失败显示「还没有模型规则」——**失败伪装成空态**。 |

**设计**：
- `settings.js`：模块级 `_settingsErrs = { proxies: '', custom: '', autoBackup: '', sync: '' }`。`pageSettings` 捕获后写入 `err.message`，成功清空。
  - `proxyCard(list, cooldownMinutes, err)`：`err` 非空时主体渲染 `emptyBlock('代理池加载失败：' + err, 'alert')` + 重试按钮 `data-act="go" data-arg="settings"`（不再显示「还没有代理」）；成功且空保留原文案。
  - `platformCard(list, err)`：`err` 非空渲染 `emptyBlock('自定义平台加载失败：' + err, 'alert')` + 重试按钮；成功且空保留「还没有自定义平台」。
  - `autoBackupBox()`：`_settingsErrs.autoBackup` 非空时页脚提示改为 `自动备份列表加载失败：…`（页面顶部已给重试按钮，「立即备份」仍可用），不再写「还没有自动备份」。
  - `syncBox()`：`_settingsErrs.sync` 非空时卡片顶部显示 `云端同步配置加载失败：…` 提示。
  - `backupCard()` 末尾保留 `backupRetry()`：`_settingsErrs.autoBackup || _settingsErrs.sync` 非空时显示一行 `emptyBlock(..., 'alert')` + 重试按钮。
  - 保留 `${AUTH.mode === 'multi' && !isAdmin() ? '' : autoBackupBox()}` 与 `syncBox()` 原调用形态（既有多用户测试断言原样保留）。
- `accounts.js` `pageAccounts`：分别捕获 `groupsErr` / `trashErr`；分组标签失败时筛选条后追加 `<span class="hint">分组 / 标签读取失败：…</span>`（仍保留「全部分组」默认选项）；回收站数量失败时按钮示意为 `回收站 (?)` 且 title 带失败原因。
- `runlog.js`：`refreshRunlogList` 开头若 `#rl-body` 里没有 `.rl-list`（首次/上一次错误态）先写加载态 `正在读取运行日志…`（spinner）；失败时把 `#rl-body` 换成 `emptyBlock('运行日志加载失败：' + err.message, 'alert')` + 重试按钮 `data-act="rl-refresh"`，并 toast `刷新运行日志失败：…`（不再保留陈旧内容）；成功仍走 `runlogListHtml`（含空态）。
- `credits.js`：`pageCredits` 捕获 `intradayErr = err.message || '加载失败'` 传给 `creditsIntraday(intraday, scopeLabel, intradayErr)`；`err` 非空时渲染 `emptyBlock('今日余额采样加载失败：' + err, 'alert')`，不再显示「还没有余额采样」。
- `gateway.js`：`pageGateway` 捕获 `modelRulesErr` 并入 `merged.modelRulesErr`；`gatewayModelRules(state)` 在 `state.modelRulesErr` 非空时表格位置渲染 `emptyBlock('模型规则加载失败：' + state.modelRulesErr, 'alert')`。

### 待登记 2：长列表与长文本可用性（第三轮待续②）

| # | 位置 | 问题 |
|---|------|------|
| B1 | `pages/runlog.js:21-25 runlogLine` + `css .rl-msg` | 运行日志消息全量展开：一条 5KB 的堆栈把列表撑成巨长；无折叠/展开，无 `title` 悬浮全文。 |
| B2 | `pages/tasks.js:456 resultsTable` | 说明列已有 `clamp3` + title，但 **CSS 里 `.clamp2/.clamp3` 根本没有定义**，截断无效，长错误/长 URL 仍把表格行撑高、表格拉宽。 |
| B3 | `pages/accounts.js:62 checkinResultSection` | 原因列已有 `clamp2` + title，同样因 CSS 缺失无效。 |
| B4 | `pages/credits.js:909 流水说明列` | `td.cr-note` 与 `.clamp2` 均无 CSS 规则，长备注撑宽整张表。 |
| B5 | `pages/accounts.js:243-244 分组/标签 chip` | `.chip` 为 `white-space:nowrap` 且 `.acct-meta .chip` 无最大宽度，40 字分组名溢出账号列（已有 title 写全名）。 |
| B6 | `pages/gateway.js:245 最近失败` | 已有 `clamp2` + title，因 CSS 缺失无效。 |
| B7 | `css .log` | 任务执行日志 `white-space:pre-wrap` 但无 `overflow-wrap:anywhere`，长无空格串（URL / trace / 路径）在日志框内产生横向滚动条。 |
| B8 | 1024 / 768 横向滚动条 | 第三轮只做静态审查、**未实测**。本批需在 1024×768 与 768×768 下用真浏览器实测 `document.documentElement.scrollWidth <= innerWidth` 并记录证据。 |

**设计**：
- `runlog.js`：新增 `const RL_MSG_CLIP = 220` 与 `runlogMsg(m)`：长度 ≤ 阈值直接 `<span class="rl-msg">esc</span>`；超长渲染 `<span class="rl-msg" title="全文">`，内含 `.rl-clip`（前 220 字 + …，CSS 3 行截断）+ `.rl-full[hidden]` 全文 + 按钮 `data-act="rl-toggle"`（展开全文/收起）；`runlogLine` 改用 `runlogMsg`；`app.js` 的 ACT 增加 `rl-toggle` 切换 clip/full 的 `hidden` 与按钮文字（`.rl-msg` 内用 `closest` 定位）。
- CSS 新增：`.clamp2,.clamp3{display:-webkit-box;-webkit-box-orient:vertical;overflow:hidden;overflow-wrap:anywhere;word-break:break-word}`（2/3 行），`.rl-clip` 复用 3 行截断，`.rl-full{white-space:pre-wrap;overflow-wrap:anywhere}`，`.rl-more` 小号 chip；`.log{overflow-wrap:anywhere;word-break:break-word}`；`.cr-note{max-width:360px;white-space:normal;overflow-wrap:anywhere;line-height:1.5}`；`.acct-meta .chip{max-width:100%;overflow:hidden;text-overflow:ellipsis}`。
- `.rl-msg` 增加 `overflow-wrap:anywhere` 兜底。
- `tasks.js resultsTable` / `accounts.js checkinResultSection` / `credits.js 流水说明` / `gateway.js 最近失败` 已带 `clamp*` + title，本批只需补 CSS 生效（回归测试锁 CSS 规则存在）。
- 窄屏：实测 1024 / 768 后按结果补 CSS（如无溢出则在汇报中写实测证据）。

### 待登记 3：i18n 补键（今天前几批新增中文失败文案与提示）

用 node 加载 `i18n-en.js + i18n.js` 的 `t()` 对「今天 `5d75e3e..8174de1` 前端改动里新增的中文字符串」逐个探测，未命中字典（漏翻）的键：

| 来源文件 | 缺失键 / 形态 |
|---------|---------------|
| `app.js` | `上一批操作还在进行中，请稍候`、`正在执行，请稍候`、`先勾选要启用的账号`、`先勾选要停用的账号`、`启用选中的 N 个账号？…`（pattern）、`停用选中的 N 个账号？…`（pattern）、`清空回收站（共 N 个账号）？…`（pattern）、`设分组（选中的 N 个账号）`、`设标签（选中的 N 个账号）`、`用自动备份 X 覆盖还原？…`（pattern）、`覆盖模式还原前会自动生成一份安全快照（auto-safety-…）作为回退点。`、`（还原前会自动生成一份安全快照 auto-safety-… 作为回退点，仍建议先导出备份）`、`流水已导出（…）`（pattern） |
| `pages/accounts.js` | `批量签到正在进行中，请等这一批跑完`、`账号详情加载失败：`、`打开账号详情失败：`、`正在读取账号详情…`、`用本机客户端当前登录态覆盖账号 #N 已保存的凭据？…`（pattern）、`用本机浏览器登录态覆盖账号 #N …`（pattern）、`用新填写的凭据覆盖X已保存的凭据？…`（pattern）、`分组：`、`标签：` |
| `pages/dashboard.js` | `待办加载失败：`、`待办读取失败：`、`余额趋势加载失败：`、`请求失败` |
| `pages/expiry.js` | `后端未返回失败原因`、`扫描失败：`、`请求异常` |
| `pages/tasks.js` | `任务正在执行中，请等在跑的这一次结束`、`执行日志加载失败：`、`打开执行日志失败：`、`正在读取执行日志…` |

**设计**：
- 在 `i18n-en.js` 的 `exact` 增加固定文案（含带冒號前缀 `…加载失败：`、`…失败：`：参照既有 `"加载失败："`/`"孤儿数据加载失败："`/`"趋势数据加载失败："` 的写法，用 `exact` 前缀条目；但 `t()` 是整段匹配，**前缀不会自动生效**，因此对 `X加载失败：reason` 这类动态句走 `pattern`：`^(…加载失败|…失败)：(.+)$` 或逐条 `^(账号详情加载失败|打开账号详情失败)：(.+)$`），`pattern` 增加带捕获组的整段正则（`^…$` 锚定，与既有 333 条一致）。
- 对 `流水已导出（…）`、`设分组（选中的 N 个账号）` 等带插值句按既有命名方式写 pattern（$1 捕获组），不新增自造前缀体系。
- 不改 `i18n.js` 的匹配核心逻辑；不改 `test_i18n.py`（既有测试会校验字典里每条中文键都能在前端源码找到——新增键必须是源码里真实出现的文字，或登记进 `RUNTIME_JOINED`/`BACKEND_ORIGIN`；本批只改 `i18n-en.js`，不碰 `test_i18n.py`，因此**只登记源码里原样出现的键**，对插值句使用 `pattern`，其字面内容由新回归测试锁住）。
- 新增回归测试 `backend/tests/test_frontend_pass4_i18n.py`：枚举本批补键的「今日新增文案样本」，用 node 真实 `t()` 断言返回英文（不含中文）；并断言 `i18n-en.js` 无重复键、每条 pattern 以 `^`/`$` 锚定。

## 验收

1. 新增 3 个测试文件（每条目一个：`test_frontend_pass4_states.py`、`test_frontend_pass4_layout.py`、`test_frontend_pass4_i18n.py`），node + vm 加载真实前端脚本 / 解析 CSS + 假 DOM 驱动，先红后绿。
2. 改动 JS 全部 `node --check` 通过；既有前端主题测试（pass2 ×3、pass3 ×2、robustness ×4、`test_i18n.py`、`test_fe_docs_display_alignment.py`、`test_settings_global.py`）全绿。
3. 工作树内跑受影响主题 + 全量 pytest（仅已知两项环境失败：`test_deploy_template.py::test_install_script_syntax_and_wiring`、`test_autostart.py::test_windows_registry_run_entry_toggle`）。
4. 1024×768 与 768×768 浏览器实测无横向滚动条（工作树临时服务 + 独立临时数据目录 `.testdata`，不动 8123 与主库）。
5. 只本地提交，rebase 到最新本地 dev 后 fast-forward 合回，不 push；清理工作树内探针与临时数据目录。
6. 每完成一个条目读一次 `magpie quota --json` 的 WorkBuddy 如约而至余量；< 60 即停并如实汇报。

## 查证但不成立 / 无需改

- 任务页（自动化编排）的 `API.tasks()`/`API.jobs()` 失败冒泡到 `app.js render()` 的整页错误态，`openTaskLogs` 已有加载/错误/空态（pass2）；不成立。
- `credits.js` 的 `API.creditsHourly` 失败为 null → `creditsHourlyBars(null)` 是否伪装空态：读代码 `creditsHourlyBars` 以 `hourly` 为 null 时输出空态提示，属第三轮未列入的同类项；本批不做（范围限定在第三轮明确列出的 5 处），记入待续。
- 账号页「回收站」弹窗本身 `openTrash` 已有 `toast(err.message,'err')` 失败反馈（不伪装空态）；仅首页按钮上的数量失败被吞，已按 A3 处理。
- 运行日志 `runlogClear` / `runlogOpen` / `runlogCopy` 失败均有 toast 带原因，无伪装空态。
- 既有 `test_i18n.py` 的 stale 检查：新增键必须能在前端源码找到原样文本（exact）或由 pattern 覆盖（pattern 不参与 stale 检查）。
