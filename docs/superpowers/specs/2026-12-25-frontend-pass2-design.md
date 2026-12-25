# 前端面板第二轮体验与健壮性迭代 · 设计稿（2026-12-25）

> 编号标注：本批五条对应 FEATURE-BACKLOG **F184–F188**——待办/余额趋势失败态与空态区分→F184、账号详情/任务执行日志弹窗加载态与失败态→F185、长文本截断与可读性→F186、窄屏 1024/768 适配→F187、到期页重新扫描失败原因透传→F188（2026-12-25 第九十五轮补登记，提交 1f14190）。

范围：只改 `frontend/dist/js/pages/**` 与 `frontend/dist/css/app.css`；不改 `ui.js` / `i18n*.js` / `app.js` / 后端 / 既有测试与文档；测试只新增 `backend/tests/test_frontend_pass2_*.py`。
工作树：`.worktrees/feat-frontend-pass2-20251225`（分支 `feat/frontend-pass2-20251225`，基于 dev `b59d148`）。

## 只读盘点证据（主目录 dev 代码 + 工作树同源）

### 条目一：三态（加载中 / 空 / 失败）完整性

| # | 位置 | 现状（问题） |
|---|------|--------------|
| A1 | `pages/dashboard.js:7-8` | `API.todos().catch(() => ({items:[],count:0,issues:0}))`、`API.creditTrend(null,14).catch(() => null)`：接口失败被当成「空数据」渲染，待办卡片显示「一切正常，没有要处理的事」、指标卡显示「待处理 0 · 一切正常」，余额卡显示「还没有余额快照」。**失败伪装成健康**，误导用户。 |
| A2 | `pages/accounts.js:334-340`（由 `app.js:327 detail:` 调用） | 打开账号详情前先 `Promise.all` 拉 8 个接口，期间**没有任何加载态**（点击后界面无反应）；失败时无 `catch` → 未处理的 Promise 拒绝，弹窗不打开、无提示、无错误态。 |
| A3 | `pages/tasks.js:407 openTaskLogs`（由 `app.js:328 logs:` 调用） | 同上：点击「日志」后无加载态；`API.taskRuns/API.tasks` 失败无 `catch`，静默无反应。 |

页面级骨架屏与首屏失败态已由 `app.js render()` 的 `skeleton()` + `catch`（`加载失败：…`）覆盖；`checkins.js` / `credits.js` 首屏也有空态与失败态，本轮不重复改。

**设计**：
- A1：分别 `.then/.catch` 记录 `todosErr` / `trendErr`；待办卡失败时渲染 `emptyBlock('待办加载失败：' + msg, 'alert')`，指标卡「待处理」失败时值显示 `—`、副标题「待办读取失败」且加 `warn/danger` 强调；余额卡失败时渲染 `emptyBlock('余额趋势加载失败：' + msg, 'alert')`。真实空数据时保持原文案「一切正常」「还没有余额快照」。
- A2：`openAccountDetail` 先 `openModal` 打开加载态（spinner + 「正在读取账号详情…」），拉数据成功再重绘弹窗；失败时把弹窗替换为 `emptyBlock('账号详情加载失败：' + err.message, 'alert')` 并 `toast('打开账号详情失败：' + msg, 'err')`；账号不存在保持既有 toast。
- A3：`openTaskLogs` 先开加载态弹窗（spinner + 「正在读取执行日志…」），成功渲染列表（含空态「暂无执行日志」），失败弹窗显示 `emptyBlock('执行日志加载失败：' + err.message, 'alert')` 并 `toast('打开执行日志失败：' + msg, 'err')`。

### 条目二：长文本与极端内容

| # | 字段 / 位置 | 问题 |
|---|-------------|------|
| B1 | 账号表格 `.cell-person b` / `.cell-person small`（`accounts.js:249`） | 没有任何截断规则：超长别名（含 emoji / 无空格长串）把「账号」列撑到巨宽；`.row-main b` / `.cell-inline b` 虽已有省略号，但没有 `title`，截断后看不到完整内容。 |
| B2 | 账号详情弹窗标题 `.modal-h h3`（`accounts.js openModal(alias + ' · 签到明细')`） | `h3` 无 `min-width:0` / `overflow-wrap`，关闭按钮 `.icon-btn` 未 `flex:none`；超长无空格别名会把标题撑出弹窗、把关闭按钮挤出可视区。 |
| B3 | 任务名 `.task-name`（`tasks.js:38`） | 行内 flex（名称 + 状态徽标 + 补跑 chip）无 `flex-wrap` / 子项 `min-width:0`，长任务名（含长英文/emoji）撑破任务行或把右侧操作区挤走。 |
| B4 | `.empty` 提示与 `.toast` 提示 | 失败原因里常带长 URL / trace / 路径（无空格长串），`.empty` 与 `.toast` 均无 `overflow-wrap`，文字横向溢出卡片 / 提示条；`.toast` 图标未 `flex:none`。 |
| B5 | 列表行说明 `.row-main small` | 只有 `font-size/color`，无溢出换行策略，长无空格串溢出列表行。 |

**设计（CSS 为主 + 必要 title）**：
- `.cell-person b,.cell-person small{display:block;max-width:220px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}`（与 `.cell-inline` 一致），并在 `accounts.js` 表格行/卡片视图的别名上加 `title="alias"`（转义）；`dashboard.js` 即将过期的别名 `<b>` 加 `title`（已有省略号）。
- `.modal-h{gap:12px}`、`.modal-h h3{min-width:0;overflow-wrap:anywhere}`、`.modal-h .icon-btn{flex:none}`。
- `.task-name{flex-wrap:wrap;min-width:0}`、`.task-name>:first-child{min-width:0;overflow-wrap:anywhere}`。
- `.empty{overflow-wrap:anywhere}`；`.toast{overflow-wrap:anywhere}`、`.toast .icon{flex:none}`。
- `.row-main small{display:block;overflow-wrap:anywhere}`。

### 条目三：窄屏 / 小窗口（1024 / 768）

现状：断点 1180（stats/grid-2/channels/dash-grid/exp-stats）、1000（cr-*）、860（侧栏收成 64px 图标栏、form-grid、exp-top…）、600（手机底栏）。
1024 宽时侧栏仍占 236px、内容可用宽约 724px；768 宽时侧栏 64px、内容约 668px。

| # | 问题 |
|---|------|
| C1 | `.cr-hero`（4 列指标卡）与 `.cr-main-grid` / `.cr-two` 直到 **1000** 才降列：1024 宽时每张卡仅约 170px，积分中心指标卡被挤成多行错位。`.cr-hero` 应提前到 1180 降两列（与其它网格一致）。 |
| C2 | 卡片头 `.card-h` 直到 600 才允许换行：768–1024 下「标题 + 提示文案 + 操作按钮组（如任务页 3 个按钮 + 调度器提示）」一行放不下时，`.card-hint` 的 `white-space:nowrap` 会把按钮组挤出卡片；`.card-h-actions` 也不换行。 |
| C3 | 顶栏 `.topbar` 在 861–1180 保持不换行：标题无 `min-width:0`/`text-overflow`，`.actions` 无 `flex-wrap`，长页面标题 + 多按钮时挤压或溢出（600 以下才处理）。 |

**设计（纯 CSS，扩展媒体查询）**：
- 在 `@media (max-width:1180px)` 追加：`.cr-hero{grid-template-columns:repeat(2,minmax(0,1fr))}`、`.card-h{flex-wrap:wrap}`、`.card-hint{white-space:normal;min-width:0;line-height:1.45}`、`.card-h-actions{flex-wrap:wrap}`。
- 在 `@media (max-width:860px)` 追加：`.topbar{flex-wrap:wrap}`、`.topbar>div:first-child{min-width:0}`、`.topbar h1{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}`、`.actions{flex-wrap:wrap}`。
- 既有 `.table-wrap{overflow-x:auto}` 与 860 侧栏收窄保持不变（已覆盖表格横向滚动与导航可用性）。

验证方式：用 node 解析 `app.css` 的媒体查询块，断言上述规则出现在目标断点内（不依赖截图）。

### 条目四：操作反馈一致性

| # | 位置 | 现状（问题） |
|---|------|--------------|
| D1 | `pages/expiry.js:528-531 expRescan` | `r.ok === false` 时只 `toast('扫描失败', 'err')`，**丢掉后端给的原因**；请求异常时 `toast(err.message)` 没有「扫描失败」前缀，失败语义不统一。 |
| D2 | `pages/accounts.js openAccountDetail` | 见 A2：失败既无 toast 也无错误态，完全静默（未处理拒绝）。 |
| D3 | `pages/tasks.js openTaskLogs` | 见 A3：失败完全静默，无 toast 无错误态。 |

**设计**：
- D1：`const why = (r && (r.message || r.error)) || '后端未返回失败原因'; toast('扫描失败：' + why, 'err')`；catch 里 `toast('扫描失败：' + (err.message || '请求异常'), 'err')`，失败后不再 refresh 掩盖。
- D2：`toast('打开账号详情失败：' + (err.message || '未知错误'), 'err')` + 弹窗错误态（A2）。
- D3：`toast('打开执行日志失败：' + (err.message || '未知错误'), 'err')` + 弹窗错误态（A3）。
- 统一口径：失败提示统一「动作名：可读原因」，不静默、不出空理由。

## 验收

1. 每个条目有对应 node 回归测试（新增 `backend/tests/test_frontend_pass2_*.py`），先红后绿。
2. 所有改动 JS 过 `node --check`；全量 pytest 在工作树内通过（仅已知环境项失败）。
3. 主库与主目录未被触碰；只提交本地，不合并不 push 前先 fast-forward 回 dev。
