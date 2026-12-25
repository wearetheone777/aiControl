# 前端面板第四轮 · 实施计划（2026-12-25）

> 待登记 1–3（F 编号由主控登记）。工作树：`.worktrees/feat-frontend-pass4-20251225`，分支 `feat/frontend-pass4-20251225`，基于 dev `336ecc0`（第三轮 `8174de1` 已在链上）。

## 改动文件

- `frontend/dist/js/pages/settings.js`：`_settingsErrs` + `pageSettings` 错误采集 + `proxyCard`/`platformCard`/`autoBackupBox`/`syncBox`/`backupCard` 错误态。
- `frontend/dist/js/pages/accounts.js`：分组/回收站错误态（`groupsErr`/`trashErr`）。
- `frontend/dist/js/pages/runlog.js`：`RL_MSG_CLIP` + `runlogMsg` 折叠/展开；`refreshRunlogList` 加载态 + 错误态 + 重试按钮。
- `frontend/dist/js/pages/credits.js`：`intradayErr` 错误态。
- `frontend/dist/js/pages/gateway.js`：`modelRulesErr` 错误态。
- `frontend/dist/js/app.js`：ACT 增加 `rl-toggle`。
- `frontend/dist/css/app.css`：`.clamp2/.clamp3`、`.rl-clip/.rl-full/.rl-more`、`.rl-msg` 折行、`.log` 长串折行、`.cr-note`、`.acct-meta .chip` 截断；必要时窄屏补充规则。
- `frontend/dist/js/i18n-en.js`：补今日新增中文文案的 exact / pattern 条目。
- 新增测试：`backend/tests/test_frontend_pass4_states.py`、`test_frontend_pass4_layout.py`、`test_frontend_pass4_i18n.py`。
- 新增文档：本设计稿与计划（`docs/superpowers/specs|plans/2026-12-25-frontend-pass4-*.md`）。
- 不改：`backend/app/**`、既有测试、`conftest.py`、`docs/**` 既有文件、`scripts/**`。

## TDD 步骤

1. **RED**：先写 3 个测试文件，断言新行为（见设计稿各条「设计」）：
   - states：`pageSettings` 在 proxies/custom/autoBackups/syncConfig 拒绝时输出「代理池加载失败 / 自定义平台加载失败 / 自动备份列表加载失败 / 云端同步配置加载失败」且不出现对应空态文案；成功空数据时仍显示原占位文案；`pageAccounts` 在 groups/trash 拒绝时给出错误提示；`refreshRunlogList` 失败把 `#rl-body` 换成错误态并给重试按钮，挂起时先给加载态；`pageCredits` 采样失败显示「今日余额采样加载失败」不显示「还没有余额采样」；`gatewayModelRules` 带 err 显示「模型规则加载失败」。
   - layout：CSS 含 `.log` 折行、`.rl-clip` 截断、`.clamp2/.clamp3`、`.cr-note`、`.acct-meta .chip` 截断；`runlogLine` 超长消息有 `title` + `.rl-clip` + `.rl-full` + `rl-toggle` 按钮，短消息不变；`resultsTable`/`checkinResultSection`/`cr-note`/`gateway` 仍带 clamp + title；`rl-toggle` ACT 存在。
   - i18n：用 `t()` 断言本批补键的中文样本返回英文（不含中文）；字典无重复键；pattern 锚定；`i18n.js` 核心未改坏。
2. 跑新增测试确认 RED（失败原因是断言而非脚本错误）。
3. **GREEN**：按文件逐个实现；每改完一个 JS 跑 `node --check`。
4. 重跑新增测试全绿；再跑受影响主题：`tests/test_frontend_pass2_*.py`、`tests/test_frontend_pass3_*.py`、`tests/test_frontend_robustness_*.py`、`tests/test_i18n.py`、`tests/test_fe_docs_display_alignment.py`、`tests/test_settings_global.py`。
5. 工作树内启动临时服务（`AICTRL_DATA_DIR` 指向工作树内 `.testdata`，独立临时端口），用 headless 浏览器在 1024×768 与 768×768 检查 `document.documentElement.scrollWidth <= innerWidth` 并截图；有溢出则修真因后复测；无法起浏览器/服务则如实记录原因。
6. 工作树内跑全量：`cd backend; $env:AICTRL_DATA_DIR='<worktree>\backend\tests\.testdata'; python -m pytest tests -q`（允许已知两项环境失败）。
7. 清理工作树内探针脚本（`.probe-pass4-*.js`）与临时数据目录；`git status` 确认只有范围内文件。
8. 本地提交（`feat(frontend): …`），rebase 到最新本地 dev 后 fast-forward 合回；不 push。每完成一个条目读一次 `magpie quota --json` 的 WorkBuddy 如约而至余量。

## 风险与边界

- 不碰 `backend/app/**`、既有测试、`conftest.py`、`docs/**` 既有文件、`scripts/**`。
- 既有测试断言过的调用形态（`autoBackupBox()`/`syncBox()`/`pageSettings` 加载块）保留；`test_i18n.py` 的 stale 检查要求新增 exact 键在前端源码里原样出现。
- 额度：WorkBuddy 如约而至约 82，每完成一条读一次，< 60 立即停手汇报。
