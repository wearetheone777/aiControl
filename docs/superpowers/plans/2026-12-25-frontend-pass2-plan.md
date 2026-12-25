# 前端面板第二轮 · 实施计划（2026-12-25）

> 编号标注：本批五条对应 FEATURE-BACKLOG **F184–F188**——F184 待办/余额趋势失败态与空态区分、F185 账号详情/任务执行日志弹窗加载态与失败态、F186 长文本截断与可读性、F187 窄屏 1024/768 适配、F188 到期页重新扫描失败原因透传（2026-12-25 第九十五轮补登记，提交 1f14190）。

工作树：`.worktrees/feat-frontend-pass2-20251225`，分支 `feat/frontend-pass2-20251225`。
测试：`backend/tests/test_frontend_pass2_states.py`（条目一）、`test_frontend_pass2_layout.py`（条目二 + 条目三）、`test_frontend_pass2_feedback.py`（条目四）。
运行方式（仅工作树内）：`AICTRL_DATA_DIR=<worktree>/backend/tests/.testdata python -m pytest backend/tests/test_frontend_pass2_*.py -q`。

## TDD 步骤

1. **RED**：先写三份测试（node + vm 加载真实 `ui.js` / `pages/*.js`，stub DOM 与 `API`），断言：
   - 条目一：dashboard 在 todos/trend 拒绝时输出「待办加载失败 / 余额趋势加载失败」且不出现「一切正常 / 还没有余额快照」；空数据时仍显示原空态；`openAccountDetail` / `openTaskLogs` 在请求挂起时出现加载文案，失败时出现错误态与带原因 toast。
   - 条目二：`app.css` 含 `.cell-person b` 省略号、`.modal-h h3` 换行、`.modal-h .icon-btn{flex:none}`、`.empty`/`.toast` `overflow-wrap:anywhere`、`.task-name` 换行、`.row-main small` 换行；dashboard/accounts 渲染的长别名带 `title`。
   - 条目三：解析媒体查询块，1180 块含 `.cr-hero` 两列、`.card-h` 换行、`.card-hint{white-space:normal`、`.card-h-actions` 换行；860 块含 `.topbar` 换行与标题省略号、`.actions` 换行。
   - 条目四：`expRescan` 在 `{ok:false,message}` 与抛错两种失败下 toast 都含「扫描失败：」+ 原因；detail/logs 失败 toast 含动作名 + 原因；源码不再出现裸 `toast('扫描失败', 'err')`。
2. 跑新增测试确认 RED（失败原因与预期一致，不是脚本错误）。
3. **GREEN**：
   - `pages/dashboard.js`：拆分 todos/trend 错误态；长别名加 title。
   - `pages/accounts.js`：`openAccountDetail` 加载态 + 失败态 + 统一 toast；别名 title。
   - `pages/tasks.js`：`openTaskLogs` 加载态 + 失败态 + 统一 toast。
   - `pages/expiry.js`：`expRescan` 失败原因透传。
   - `css/app.css`：条目二/三的 CSS 规则（追加/扩展媒体查询，不重排既有规则）。
4. `node --check` 所有改动 JS；重跑新增测试 → 全绿。
5. 工作树内跑全量 `python -m pytest tests -q`（`cd backend`，`AICTRL_DATA_DIR` 指向工作树 `backend/tests/.testdata`）；允许已知环境失败两项。
6. 清理工作树内临时探针脚本 / 临时目录；`git status` 确认只含范围内文件；本地 commit（`feat(frontend): …`）。
7. 合回：工作树 rebase 到最新本地 dev（若已推进）后 fast-forward 合回本地 dev；不 push。

## 风险与边界

- 不改 `app.js` / `ui.js` / `i18n*.js`；加载态与错误态全部收敛在页面脚本内。
- 不改后端、版本号、CI、docs 既有文件；spec/plan 为 docs/superpowers/ 下新增文件。
- 不改主目录任何文件与两个未跟踪 `.testdata-*` 目录。
