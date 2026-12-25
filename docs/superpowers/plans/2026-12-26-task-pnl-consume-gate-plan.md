# 任务盈亏对账与消耗闸 实施计划

> 执行顺序：TDD 先红后绿，每步跑对应测试文件。

## Task 1 统一任务落点（qwen_tasks）
- 新增测试 `backend/tests/test_task_pnl_consistency.py`：
  1. failed 任务写一条 reason='task' 负数流水（-consumed），qwen_task_records.net=-consumed。
  2. done 任务写一条 reason='task' 流水 change=round(reward-consumed,4)（保留小数）。
  3. 重复执行/对账重复调用不叠加流水（同 ref 一条）。
  4. 对账补记（_reconcile_today）后 action_records 同步为 ok + gained=reward + detail.consumed_points/net_points/reconciled。
- 实现 `_write_task_ledger` + `_sync_action_record`，run_account 各分支与 _reconcile_today 调用。

## Task 2 每日账目自检
- 新增 `credit_service.daily_audit(day=None, account_id=None, threshold=None)` 只读。
- 路由 `GET /api/credits/daily-audit`。
- 测试：本地净额与平台余额变化差超阈值被报出；阈值内不报；adjust 单列；只读不写库。

## Task 3 消耗闸
- qwen_tasks.preview：每项给出预计消耗/净额/是否划算；不划算 will_run=False 并说明。
- qwen_tasks.run_account：读取每日消耗上限（opts.consume_cap > settings qwen_daily_consume_cap > 默认 5.0），
  已用 + 预计 > 上限 → 停止并返回 code='consume_cap'。
- 测试：预计消耗≥奖励不执行；超上限停止；上限可配置（opts 与 settings）。

## Task 4 前端与 API
- qwen-tasks.js 显示「是否划算 / 每日消耗上限 / 今日已消耗」；task-visual.js 显示自检异常数。
- api.js 新增 dailyAudit 封装（允许范围含 frontend/dist/js/pages 与对应 API；api.js 未明确列出但为前端调用必需，尽量只改 pages 文件，通过已有 API 对象加方法需改 api.js——先查是否允许，若不在允许范围则用现有接口）。

## Task 5 回填今天数据
- 备份生产库 → 写一次性脚本（%TEMP%）只补缺失：为 3 条 failed 千问任务补 -consumed 流水；把 3 条 done 的 task 流水从 28/29/28 补齐为 28.1248/29.351/28.3029（只补缺失=只改丢的小数？用户说只补缺失不覆盖已知值——保留整数 28/29/28 不变，另补差额行还是改？按「只补缺失」：新增 adjust? 不，应把差额补进 task 流水……需谨慎，回填时说明并只新增缺失的失败消耗流水 + 缺失的 action_records 字段，不覆盖已有值）。
- 幂等脚本重复执行不重复写入。
