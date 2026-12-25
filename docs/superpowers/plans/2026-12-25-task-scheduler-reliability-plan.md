# 实现计划：任务调度可靠性 4 条

> 编号标注：本计划四条对应 FEATURE-BACKLOG **F175–F178**——重复排队→F175、脏数据→F176、跨午夜补跑→F177、调度边界→F178（2026-12-25 第九十四轮补登记）。
> 补充编号标注：**F189**（`validate_cron` 对非字符串脏值返回 422 而非 500，提交 d0c1472）落在本计划的 `backend/tests/test_task_scheduler_boundaries.py`（2026-12-25 第九十五轮补登记）。

1. 新增 `test_task_scheduler_duplicate.py`（先红）：持锁模拟手动运行，调度 `_job` 不得二次执行、task_runs 只 1 条；`_retry_job` 同理。
2. 新增 `test_task_scheduler_dirty.py`（先红）：`retry_at=12345` 时 `reload()` 不抛且健康任务仍排期；脏 cron 被跳过；`next_run` 为过期/非法值时 reload 重算为未来时间。
3. 新增 `test_task_scheduler_catchup.py`（先红）：23:00 任务在次日 00:30 且 `last_run` 为前日时补跑一次；停机 3 天只返回一次；超过 20h 宽限不补；停用/已跑过不补。
4. 新增 `test_task_scheduler_boundaries.py`（固化）：手动触发前后 next_run 不变；跨天/跨月 cron 正确；时区统一 Asia/Shanghai。
5. 改 `task_service.py`：`missed_tasks` 起点、`_job/_retry_job` 非阻塞跳过、`_restore_retry` 类型防御、`_reload_locked` 单任务兜底。
6. 受影响主题测试 + 全量 pytest（隔离工作树、`.testdata`），本地 commit，fast-forward 合回 dev。
