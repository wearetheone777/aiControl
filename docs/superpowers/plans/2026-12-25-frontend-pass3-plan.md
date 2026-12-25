# 前端面板第三轮 · 实施计划（2026-12-25）

> 待登记 1–4（F 编号由主控登记）。工作树：`.worktrees/feat-frontend-pass3-20251225`，分支 `feat/frontend-pass3-20251225`，基于 dev `0b105a6`。

## 改动文件

- `frontend/dist/js/pages/settings.js`：`_settingsErrs` + `pageSettings` 错误采集 + `proxyCard`/`platformCard`/`autoBackupBox`/`syncBox` 错误态。
- `frontend/dist/js/pages/accounts.js`：分组/回收站错误态；长文本 `clamp2`+title；分组/标签 chip title；凭据覆盖/本机导入/浏览器导入覆盖二次确认；`_batchStreamActive` 守卫。
- `frontend/dist/js/pages/runlog.js`：`RL_MSG_CLIP` + `runlogMsg` 折叠/展开；`refreshRunlogList` 加载态 + 错误态。
- `frontend/dist/js/pages/credits.js`：`intradayErr` 错误态；`creditsLedgerCsvParams`/`creditsLedgerCsvHint`；流水表头「变动后余额(本地流水累计)」+ `cr-note` clamp2/title。
- `frontend/dist/js/pages/tasks.js`：`resultsTable` 说明列 `clamp3`+title；`_taskStreamActive` 守卫。
- `frontend/dist/js/pages/gateway.js`：`modelRulesErr` 错误态；成功率 `fmtPct` 1 位小数；`fmtCost(v, cur)` 币种；最近失败 error `clamp2`+title。
- `frontend/dist/js/app.js`：ACT `rl-toggle`；`export-ledger-csv` 带筛选参数；`del-platform`/`gw-del-key`/`gw-rule-del` 包 `withLoading`；`runBatch` 互斥 + 禁用批量按钮；`batch-enable/disable` confirm 条数；`batch-group/tags` 说明带条数；`preview-confirm` 守卫；`trash-purge-all`/`import-backup`/`restore-auto-backup`/`restore-sync` confirm 文案补安全快照/条数。
- `frontend/dist/css/app.css`：`.clamp2/.clamp3`、`.rl-clip/.rl-full/.rl-more`、`.log` 长串折行、`.cr-note`、`.acct-meta .chip` 截断；必要时窄屏补充规则。
- 新增测试：`backend/tests/test_frontend_pass3_states.py`、`test_frontend_pass3_layout.py`、`test_frontend_pass3_contract.py`、`test_frontend_pass3_confirm.py`。
- 新增文档：本设计稿与计划（`docs/superpowers/specs|plans/2026-12-25-frontend-pass3-*.md`）。
- 不改：`backend/app/api/**`、`backend/app/services/**`、`adapters/**`、`gateway/**`、`web.py`、既有测试、`conftest.py`、`docs/**` 既有文件、`scripts/**`。

## TDD 步骤

1. **RED**：先写 4 个测试文件，断言新行为（见设计稿各条「设计」）：
   - states：`pageSettings` 在 proxies/custom/autoBackups/syncConfig 拒绝时输出「代理池加载失败 / 自定义平台加载失败 / 自动备份列表加载失败 / 云端同步配置加载失败」且不出现对应空态文案；成功空数据时仍显示原占位文案；`pageAccounts` 在 groups/trash 拒绝时给出错误提示；`refreshRunlogList` 失败把 `#rl-body` 换成错误态并给重试按钮，挂起时先给加载态；`pageCredits` 采样失败显示「今日余额采样加载失败」不显示「还没有余额采样」；`gatewayModelRules` 带 err 显示「模型规则加载失败」。
   - layout：CSS 含 `.log` 折行、`.rl-clip` 截断、`.clamp2/.clamp3`、`.cr-note`、`.acct-meta .chip` 截断；`runlogLine` 超长消息有 `title` + `.rl-clip` + `.rl-full[hidden]` + `rl-toggle` 按钮，短消息不变；`resultsTable` 说明带 `clamp3` 与 title；`checkinResultSection` 原因带 `clamp2` 与 title；流水说明带 title；账号 chip title 含全名。
   - contract：`creditsLedgerCsvParams()` 各种 `_creditsLedgerAll/_creditsSel/_creditsLedgerTime` 组合；`app.js` 导出调用带参数；流水表头为「变动后余额(本地流水累计)」；`fmtCost(1.234,'CNY')` 以 ¥ 开头、USD 以 $ 开头；健康表成功率用 `fmtPct` 1 位小数；`runlogQuery` 各 hours 选项在 1..8760。
   - confirm：`saveCredential` 在 confirm=false 时不调用 `API.updateAccount`、confirm=true 时才调用且文案含「覆盖」；`importLocal`/`importBrowserAccount` 带 target 需 confirm；源码断言 `del-platform`/`gw-del-key`/`gw-rule-del` 用 `withLoading`；`batch-disable`/`batch-enable` confirm 含 `_acctSel.size`；`runBatch` 含 `_batchBusy` 与按钮禁用；`batchCheckinStream`/`runTaskStream` 含进行中守卫；`import-backup`/`restore-auto-backup`/`restore-sync` confirm 含「安全快照」，`trash-purge-all` 含条数；`preview-confirm` 有 `_confirmBusy`。
2. 跑新增测试确认 RED（失败原因是断言而非脚本错误）。
3. **GREEN**：按文件逐个实现；每改完一个 JS 跑 `node --check`。
4. 重跑新增测试全绿；再跑受影响主题：`tests/test_frontend_pass2_*.py`、`tests/test_frontend_robustness_*.py`、`tests/test_fe_docs_display_alignment.py`、`tests/test_i18n.py`、`tests/test_settings_global.py`。
5. 工作树内启动临时服务（`AICTRL_DATA_DIR` 指向工作树内独立临时目录），用 in-app Browser 在 1024×768 与 768×768 检查 `document.documentElement.scrollWidth <= innerWidth` 并截图；有溢出则修真因后复测；无法起浏览器/服务则如实记录原因。
6. 工作树内跑全量：`cd backend; $env:AICTRL_DATA_DIR='<worktree>\backend\tests\.testdata'; python -m pytest tests -q`（允许已知两项环境失败）。
7. 清理工作树内探针脚本（`.probe-pass3-*.js`）与临时数据目录（`.testdata-fecontract` 等）；`git status` 确认只有范围内文件。
8. 本地提交（`feat(frontend): …`），rebase 到最新本地 dev 后 fast-forward 合回；不 push。每完成一个条目读一次 `magpie quota --json` 的 WorkBuddy 如约而至余量。

## 风险与边界

- 不碰 `services/**`、`adapters/**`、`gateway/**`、`web.py`、既有测试、`conftest.py`、`docs/**` 既有文件、`scripts/**`。
- 新增中文文案暂不登记 `i18n-en.js`（沿用已有待办：i18n 覆盖另批补键）。
- 既有测试断言过的调用形态（`autoBackupBox()`/`syncBox()`/`pageSettings` 加载块）保持不变。
