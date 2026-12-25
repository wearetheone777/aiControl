# 任务调度可靠性（2026-12-25）

> 编号标注：本批四条对应 FEATURE-BACKLOG **F175–F178**——定时不重复排队→F175、脏任务数据不打断重载→F176、跨午夜宽限补跑→F177、调度边界（interval/cron/跨天跨月/next_run 重算/时区）→F178（2026-12-25 第九十四轮补登记）。
> 补充编号标注：另有 **F189**（`validate_cron` 对非字符串脏值 123 / None / 列表返回 422 而非 500，提交 d0c1472）并入本调度可靠性批的回归 `backend/tests/test_task_scheduler_boundaries.py`（2026-12-25 第九十五轮补登记）。

范围：仅改 `backend/app/services/task_service.py`（路由 `api/tasks.py` 已核实走同一 `run_task`，无需改）。测试新增 `backend/tests/test_task_scheduler_*.py`。

## 探针结论（复现证据）

| 条目 | 现象 | 结论 |
|---|---|---|
| 1 next_run 边界 | 手动 `run_task` 前后 `tasks.next_run` 与 APScheduler job 的 `next_run_time` 完全不变；跨天/跨月（12-31 23:58 → 23:59、1 月 1 日 00:00、2 月 29 日）由 `CronTrigger` 正确推算；时区统一用 `config.TIMEZONE`，库内为 naive 本地时间，未发现服务器本地时区混入 | 除既有 strict xfail「定时运行收尾不刷新 tasks.next_run」外无偏差，该 xfail 由既有测试锁定且本次不允许改既有测试，不修、记录 |
| 2 catch-up | 停机 3 天后 `missed_tasks` 每任务最多返回一次（`break`），无补跑风暴；但扫描起点是「当天 00:00」，每天 23:00 的任务在次日 00:30 恢复（仅错过 1.5h，远小于 20h 宽限）不会被补 | 修：扫描起点改为 `now - MISFIRE_GRACE`，跨午夜且在宽限期内的点可补；仍每任务最多一次。停用后再启用：会为当天已过的点补一次（只补最近一次、不补停用多天），且当天已跑过（last_run >= 触发点）不补，判定合理、不修 |
| 3 重复触发 | 手动 run 持锁 0.6s 期间调度 `_job` 调用 `run_task(wait=True)` 阻塞等锁，手动结束后立刻再执行一遍：`ran=['schedule','schedule']`、两条 task_runs | 修：`_job`/`_retry_job` 改为非阻塞，遇 `TaskBusy` 跳过并记运行日志，不再排队重跑 |
| 4 脏数据 | 库内 `retry_at` 为整数（12345）时 `reload()` 抛 `AttributeError: 'int' object has no attribute 'replace'`，整轮重载中断；脏 cron 字符串已被 ValueError 兜住；脏/空/过期 next_run 会在 reload 时按 cron 重算，不会 busy loop | 修：`_restore_retry` 仅接受字符串并捕获 TypeError/ValueError；`_reload_locked` 对单任务兜底异常，单条脏任务不打断整轮调度 |

## 设计（最小改动）

1. `missed_tasks`：起点 `now - timedelta(seconds=MISFIRE_GRACE)`（转为 trigger 时区），循环到 `now`，命中未跑过的点 append 一次后 break。
2. `Scheduler._job` / `_retry_job`：`run_task(task_id, wait=False)`，捕获 `TaskBusy` 写一条 `runlog.info("task", ...)` 跳过。
3. `_restore_retry`：非 str 或解析失败返回 None，不抛出。
4. `_reload_locked`：单任务处理包 try/except Exception，异常时 next_run=None、retry_at=None 并继续后续任务。

回归测试文件：
- `test_task_scheduler_boundaries.py`：手动触发不推后 next_run、跨天/跨月/最小间隔、时区一致（查证固化）。
- `test_task_scheduler_catchup.py`：多天停机只补一次、宽限期内跨午夜补一次、超宽限不补、停用/已跑过不补。
- `test_task_scheduler_duplicate.py`：手动与调度并发只执行一次、仅一条 task_runs。
- `test_task_scheduler_dirty.py`：脏 retry_at 不炸 reload、脏 cron 跳过且不影响健康任务、脏/过期 next_run 重算且不触发 busy loop。
