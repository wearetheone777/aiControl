# 定时作业总览（job-overview）设计

日期：2026-12-28　分支：`feat/job-overview`　范围：纯后端 + API（前端接线在另一批）

## 问题

面板此前只看得到「跑了什么」（运行日志 / `task_runs`），看不到「什么时候跑、上次成不成、连续失败几次」。
更麻烦的是作业清单有两套过滤口径：面板 `/api/tasks/jobs/now` 与调度器 `reload` 各写一份，
内部一次性触发（`catchup_<id>`、`retry_<id>`、`credential_watch_resume`）会漏进清单，
其中 `catchup_<id>` / `retry_<id>` 不带 `task_` 前缀，普通用户能看到别人的任务编号。

## 口径

1. **作业集合**：只认调度器里真正挂着的作业（`Scheduler._visible_jobs_locked`），
   排除内部一次性触发（`is_internal_job`），并按当前用户作用域过滤 `task_<id>`。
   面板与总览共用这一份函数——不再各写一套。
2. **下次运行时间**：取 APScheduler 的 `next_run_time`；只有调度器还没 start 时才按触发器算一次。
   暂停的作业、算不出来的触发器一律 `null`，不编占位时间。
3. **上一次结果**：
   - 用户任务作业（`task_<id>`）读 `task_runs`（落库的才是真的）：开始 / 结束 / 耗时 / 状态 / 失败摘要；
   - 常驻作业（日报、凭据巡视、凭据到期前瞻、定时自动备份、网关冷却测活、通知失败重发）不写 `task_runs`，
     由 `job_overview.JobLedger` 在作业入口包一层记录。
4. **从未运行**：`last_run = null`、`never_run = true`、`last_error = null`，接口不报错。
5. **失败判定**：作业入口抛异常 = 失败（原样再抛出，调度线程行为不变）；作业自己 try/except 兜底并记日志的
   不升级为失败（要更细就得改那些作业的内部返回，属下一批）。
6. **跳过**：作业入口在决定「这一轮什么都不做」时调 `job_overview.note_skip(原因)`（线程局部备注），
   不靠猜、也不改这些作业的返回值（现有用例把返回值钉成 `None`）。
7. **连续失败**：按最近 50 次运行倒数（任务作业按 `task_runs` 的 `failed`，常驻作业按账本），
   达到阈值（默认 3，`AICTRL_JOB_ATTENTION_FAILURES` 可覆盖 1–100）→ `needs_attention=true` + 原因。
8. **时间格式**：所有时间字段 ISO 8601 且带时区偏移（`+08:00`）。

## 实现

- 新增 `backend/app/services/job_overview.py`：`JobLedger` / `track()` / `note_skip()` /
  `describe_trigger()` / `overview()`。
- `Scheduler` 新增 `job_snapshots()`、`_visible_jobs_locked()`、`is_internal_job()`、`job_next_run_iso()`；
  `_jobs_locked` / `panel_snapshot` / `next_run` 统一走这套口径。
- 常驻作业入口加 `@job_overview.track(<id>)`（只加装饰器与 `note_skip`，业务逻辑不动）。
- 新增 `backend/app/api/jobs.py`：`GET /api/jobs/overview`（在 `main.py` 导入注册，入口与
  `/api/tasks/jobs/now` 同级、同样是「当前用户可见」）。
- `backend/aicontrol-backend.spec` 登记新模块（桌面端打包）。

## 不做什么

- 不改表结构（不加表、不加列），账本只在进程内：重启后常驻作业从「从未运行」重新开始，
  比拿运行日志文本反推更诚实；要跨重启就等下一批加表。
- 不改前端、不改 `switcher`、不改签到 / 备份 / 审计的业务逻辑。
- 不改 `GET /api/tasks/jobs/now` 的响应字段与格式（只修掉内部触发外漏和 `next_run` 落成字符串 `"None"` 两个 bug）。

## 测试

`backend/tests/test_job_overview.py`（6 条，先红后绿）：五个作业齐全且带下次运行时间 / 跑过一次后
`last_run` 四项齐全 / 从未运行 → `last_run=null` 且不报错 / 连续失败 3 次 → `needs_attention` /
作业清单与调度注册集合一致（含内部触发不外漏、暂停作业 `next_run=null`）/ 时间字段 ISO 带时区。
反向验证：把连续失败计数写死成 0 → 第 4 条变红。
