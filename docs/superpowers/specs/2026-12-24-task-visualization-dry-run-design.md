# 任务可视化 / 自动化动作 dry-run 与确认执行设计（2026-12-24）

## 目标

任务可视化页（`/api/task-visualization`，五个页签）里的自动化动作目前点击后直接真实执行（部分甚至没有二次确认），
用户看不到将影响哪些账号 / 任务、预计积分与写请求、风险，也看不到统一的结果回写。本设计给所有会真实写入的
自动化动作加上「先 dry-run 预览、再显式确认执行」的闭环，保持默认对外行为不变（不传 dry_run 仍直接执行）。

## 范围

会真实写入 / 触发平台动作的入口：

- `POST /api/accounts/{account_id}/actions/run`（checkin / reconcile / balance_sync / claim / community_checkin / growth / lottery / qwen_tasks / xhx_tasks）
- `POST /api/qwenwork/task-center/run` 与 `/run-all`
- `POST /api/xiaohuanxiong/task-center/run`
- `POST /api/growth/tasks/run` 与 `POST /api/growth/travel/run`

只读聚合 `GET /api/task-visualization` 不改写库；其账号条目补 `last_run` 供页面回写最近执行状态与失败原因。

## 接口约定

所有会执行的端点接受可选布尔字段 `dry_run`：

- `dry_run: true`：只读预览，不发写请求、不写 action_records / qwen_task_records / xhx_task_records / point_ledgers、
  不改账号状态与凭据；返回统一预览壳：
  `{dry_run, ok, action, action_name, platform, accounts:[{account_id, alias, platform, status, supported,
  will_run, skip_reason, items:[{key,name,mode,will_run,expected_points,expected_writes,expected_consumption,risk,message}],
  expected_points, expected_writes, warnings, highlights, last_run}], summary:{accounts,runnable,skipped,items,will_run,
  expected_points,expected_writes}, expected_consumption, impact, risks, note, message}`
- 不传或 `dry_run: false`：沿用现有行为直接执行；新增每次确认执行写一条 `audit_logs`（action=`automation.run`），
  预览不写审计。写操作继续靠既有按（账号, 日期, 动作, 目标）唯一记录保证幂等。
- `dry_run` 不是布尔值 → 422「dry_run 必须是布尔值」。

## 实现模块

- 新增 `backend/app/services/action_preview.py`：统一预览壳、通用动作预览、成长任务 / 旅行 / 千问 / 小浣熊的批量预览组装。
- `qwen_tasks.preview(account_id, opts)`：只读读任务清单 + 每日规则，按成本选任务，给出预计奖励与写请求（2 次/任务）。
- `xhx_tasks.preview(account_id, opts)`：按任务定义 + 今日记录给出将执行项、预计积分与写请求上限、风险说明。
- 成长任务 / 旅行：按 growth_policy 逐项模式 + 今日 action_records + 写请求额度；可选复用只读任务清单给预计积分。
- 前端：`api.js` 支持 dryRun 参数；`app.js` 新增通用 `previewAndRun` / 预览弹窗 / 结果弹窗；所有平台执行按钮改为
  「点击 → dry_run 预览 → 确认执行 → 结果回写 + 刷新」。
- 可视化页账号头部展示 `last_run`（状态、时间、失败原因）。
- i18n：新界面文案补进 `i18n-en.js`；后端新固定文案若进字典登记 `BACKEND_ORIGIN`。

## 验证

- 新增 `backend/tests/test_task_dry_run.py`（独立临时库 `.testdata-dryrun`，全部本地回放 / monkeypatch）：
  预览不写库不写审计、实际执行写审计且幂等、参数校验 422、三平台预览字段完整性。
- 相关测试 + 全量 `pytest tests -q`（除 2 个已知环境性失败）。
- 真实账号写操作不做（按约定）；在 REAL-WORLD-VERIFICATION 标「未验证：真实写操作由用户在场确认后触发」。
