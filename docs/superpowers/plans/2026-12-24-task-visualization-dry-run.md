# 任务可视化 dry-run 预览 + 显式确认执行 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:test-driven-development; steps use checkbox syntax.

**Goal:** 自动化动作先 dry-run 预览、再显式确认执行，执行状态 / 结果 / 失败原因回写任务可视化页。

**Architecture:** 新增只读预览服务 `services/action_preview.py` 与 `qwen_tasks.preview` / `xhx_tasks.preview`；
各执行端点按 `dry_run` 分流，实际执行写审计；前端在按钮点击时先请求预览弹窗，确认按钮才发真实执行请求，再用统一结果弹窗展示并把结果刷新回页面。

**Tech Stack:** Python 3 / Starlette / sqlite3 / 原生 JS（零构建）/ pytest 回放。

## Global Constraints

- 纯 Python 依赖，不加第三方包。
- 不传 `dry_run` 时对外行为不变（直接执行）。
- dry-run 绝不发写请求、不写记录 / 流水 / 审计、不改账号状态 / 凭据。
- 不改 backup / 登录态 / 凭据 / magpie 配置；不拿真实账号做写操作实验。
- 所有新界面中文文案同步补 `frontend/dist/js/i18n-en.js`。

### Task 1: 预览服务与实现测试

**Files:**
- Create: `backend/app/services/action_preview.py`
- Modify: `backend/app/services/qwen_tasks.py`, `backend/app/services/xhx_tasks.py`
- Test: `backend/tests/test_task_dry_run.py`（新建，使用 `.testdata-dryrun` 临时库）

- [x] 写失败测试：qwen / xhx / growth 预览字段、预览不写 action_records / qwen_task_records / xhx_task_records / audit_logs。
- [x] 运行确认失败。
- [x] 实现 `qwen_tasks.preview`、`xhx_tasks.preview`、`action_preview` 各预览函数。
- [x] 运行测试通过。

### Task 2: API 接入 dry_run 与确认执行审计

**Files:**
- Modify: `backend/app/api/actions.py`, `backend/app/api/qwen_tasks.py`, `backend/app/api/xhx_tasks.py`, `backend/app/api/growth.py`
- Test: `backend/tests/test_task_dry_run.py`

- [x] 写失败测试：各端点 `dry_run: true` 返回 `dry_run: true` 预览；非布尔 422；确认执行写 `audit_logs`（`automation.run`）；
  预览不写审计；同一天重复确认执行记录不重复（幂等）。
- [x] 实现端点分流 + 审计。
- [x] 运行测试通过；回归 `test_task_visualization.py`、`test_qwen_tasks.py`、`test_xhx_tasks.py`、`test_tasks.py`、`test_growth_center.py`。

### Task 3: 可视化执行结果回写（最近执行状态）

**Files:**
- Modify: `backend/app/services/task_visualization.py`
- Test: `backend/tests/test_task_dry_run.py` / `test_task_visualization.py`

- [x] 写失败测试：三平台账号预览 / 总览的 `last_run` 含 status / status_label / message / time。
- [x] 实现 `last_run` 归一化。
- [x] 运行测试通过。

### Task 4: 前端预览弹窗 + 确认执行 + 结果弹窗 + i18n

**Files:**
- Modify: `frontend/dist/js/api.js`, `frontend/dist/js/app.js`, `frontend/dist/js/pages/growth.js`,
  `frontend/dist/js/pages/qwen-tasks.js`, `frontend/dist/js/pages/xhx-tasks.js`,
  `frontend/dist/js/pages/task-visual.js`, `frontend/dist/js/pages/accounts.js`,
  `frontend/dist/js/i18n-en.js`, `frontend/dist/index.html`（资源版本号）
- Test: `backend/tests/test_i18n.py` + 新增静态断言测试（预览接口 / 按钮接线）

- [x] 写失败测试（静态检查 api.js / app.js 接线与 i18n 条目）。
- [x] 实现预览 / 结果弹窗与按钮链路；补英文键。
- [x] 运行 test_i18n 与新增测试通过。

### Task 5: 文档与全量验证

**Files:**
- Modify: `docs/ITERATION.md`, `docs/FEATURE-BACKLOG.md`, `docs/REAL-WORLD-VERIFICATION.md`, `README.md`, `.gitignore`

- [x] 更新功能清单 / 迭代记录 / README 测试数量与功能说明 / REAL-WORLD 未验证说明。
- [x] 跑新增与相关测试、全量 `pytest tests -q`，按汇总行记录结果。
- [x] 本地 commit（不 push）。
