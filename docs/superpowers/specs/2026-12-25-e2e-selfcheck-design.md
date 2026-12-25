# aiControl 跨接口口径自检与契约回归设计（2026-12-25）

> 编号：F158（只读自检脚本 `scripts/selfcheck.py`）/ F159（契约回归 `backend/tests/test_e2e_contracts.py`）。

## 1. 目标

在不修改既有实现、不重启 8123 服务的前提下，新增：

1. `scripts/selfcheck.py`：只读跨接口口径自检。对同一批账号 / 同一日期，同时读取签到看板、账号概览、账号 CSV、小浣熊任务中心、积分趋势 / 分平台 / 流水、任务列表与调度器快照，逐字段交叉比对，以 Markdown 表格输出不一致项。
2. `backend/tests/test_e2e_contracts.py`：把可自动判定的口径写成 pytest 回归护栏，并把当前实现仍存在的缺陷用 `xfail(strict=True)` 固化（不修实现，等待后续批次）。
3. 设计稿与本计划两份新文档。

## 2. 硬约束

- 只新增文件：`scripts/selfcheck.py`、`backend/tests/test_e2e_contracts.py`、本设计稿、实施计划。禁止修改任何既有文件。
- 自检脚本只发 HTTP GET，不触发签到 / 领取 / 导入 / 删除 / 过期检查；不读写本地数据库。
- 默认 `--base-url http://127.0.0.1:8123`，支持 `--date YYYY-MM-DD`、`--token`（`X-AIC-Token`）、`--timeout`。
- 服务不可用 / 超时 / HTTP 错误 / JSON 解析失败时输出单行清晰提示并以退出码 2 结束，不打印堆栈。
- 退出码：0 无不一致；1 发现不一致；2 环境或接口不可用。
- 测试只用临时数据目录（`tmp_path` + monkeypatch `DATA_DIR` / `SECRET_KEY_PATH` + `reset_data()`），不碰真实 `backend/data/`。

## 3. 自检脚本数据源

| 键 | 接口 | 用途 |
| --- | --- | --- |
| daily | `GET /api/checkins/daily?date=DATE` | 逐账号今日五态、result、gained_points、points_after、streak_days、streak_source |
| accounts | `GET /api/accounts` | 逐账号 today_result、today_gained、points_after、streak_days、streak_source、balance_source |
| accounts_csv | `GET /api/accounts.csv` | ID、今日结果、今日获得积分 |
| xhx | `GET /api/xiaohuanxiong/task-center?days=7` | 小浣熊 today_points、balance、streak_days、streak_source、checkin_days、daily_points_streak |
| ledger | `GET /api/credits/ledger` | 指定日期流水变动合计、每账号最新 balance_after（接口最多 500 条，按最早一条日期判断该日是否完整） |
| trend | `GET /api/credits/trend?days=30` | 指定日期余额 / 获得 / 消耗、逐账号 current / today_gained / today_spent |
| by_platform | `GET /api/credits/by-platform?days=30`（今日另取 `days=1`） | 分平台 / 合计余额与当日进出 |
| tasks | `GET /api/tasks` | enabled、last_run、next_run、retry_at |
| jobs | `GET /api/tasks/jobs/now` | 调度器真实 `task_<id>` / `retry_<id>` 下次运行时间 |
| dashboard | `GET /api/dashboard`（今日） | 汇总 success / already / failed / gained_points / ledger_points、任务计数 |

## 4. 比对口径

### 4.1 日期作用域

- `--date` 缺省取服务端 `/api/checkins/daily` 返回的 `date`（与服务器时区一致）。
- `accounts` / `accounts_csv` / `xhx` / `dashboard` / trend 逐账号 current 都只代表服务端「今天」。当目标日期不等于服务端今天时，脚本明确标注并跳过这些今日作用域比对，只做 daily 内部、ledger、trend 当日点与 by_platform 余额范围检查。

### 4.2 账号逐字段比对（目标日为今天时）

账号集合以 `/api/accounts` 为主（排除回收站），并检查每个账号在 daily 与 accounts_csv 中均存在：

- **今日是否参与 / 签到结果**：daily 的 `result`（无记录为 None）↔ accounts 的 `today_result` ↔ CSV 的「今日结果」（空串视为 None），两两比对。
- **今日增量**：daily 的 `gained_points`（无记录按 0）↔ accounts 的 `today_gained` ↔ CSV 的「今日获得积分」（空串按 0）。
- **余额**：accounts 的 `points_after` ↔ daily 的 `points_after`（仅当 daily 有记录）、↔ ledger 中该账号最新 `balance_after`、↔ trend 逐账号 `current`、↔ xhx 的 `balance`（小浣熊账号）。
- **连签 / 累计天数**：daily 有记录时 `streak_days` ↔ accounts 的 `streak_days`；`streak_source` 原始值比对（空串与 `local` / `reported` 的差异原样列出，备注旧记录未写 detail 的情况）。对 xhx 账号额外检查：
  - 有平台累计天数 `checkin_days` 时，`streak_days` 必须等于 `checkin_days` 且 `streak_source == platform_checkin`；
  - 无平台累计天数时，`streak_source == local_daily_points` 且 `streak_days == daily_points_streak`；
  - `streak_days` 与 daily / accounts 的展示值比对。
- **小浣熊积分**：`xhx.today_points` ↔ daily `gained_points` ↔ accounts `today_gained`；`xhx.balance` ↔ accounts `points_after`（已在余额项列出）。

### 4.3 汇总与积分接口比对

- daily 内部：各态计数之和 = `accounts_total`；`gained_points` = 逐账号有记录 gained 之和；`ledger_points` = 当日流水 change 合计（ledger 完整时）。
- daily `ledger_points` ↔ trend 当日 `gained - spent`；trend 当日 `gained` / `spent` ↔ ledger 当日正 / 负变动合计（ledger 完整时）。
- 今日：sum(accounts.today_gained) ↔ daily `gained_points`；dashboard `success` / `already` / `failed` / `gained_points` / `ledger_points` ↔ daily 对应值。
- trend `current`（最近观测日合计）↔ by_platform `total.balance`；trend 当日 gained/spent ↔ `by-platform?days=1` 的 `total.gained` / `total.spent`。
- 分平台余额：by_platform 每平台 `balance` ↔ trend 逐账号 `current` 按平台求和；by-platform days=1 每平台 gained/spent ↔ trend 逐账号 today_gained/today_spent 按平台求和（今日）。

### 4.4 任务调度比对

- 每个任务：`enabled` 为真时必须有 `task_<id>` 作业且 `next_run` 与作业 `next_run` 相等（统一解析后去掉时区 / 微秒比较到秒）；停用时不应有该作业。
- `retry_at` 与 `retry_<id>` 作业存在性及时间一致。
- 任务总数 / 启用数 ↔ dashboard `tasks`；同时检查 `next_run` 是否早于服务器当前时间（早于当前时间且无补跑作业视为过期提示，仅以 sources 对比为准）。

### 4.5 输出格式

先输出服务、日期、数据源条数；再输出 Markdown 表格：

`| # | 类别 | 账号 | 字段 | 来源 A | 取值 A | 来源 B | 取值 B | 说明 |`

类别包括：账号缺行、今日结果、今日增量、余额、连签、小浣熊任务、汇总、积分接口、任务调度。最后输出总数与退出码。

## 5. 回归测试（test_e2e_contracts.py）

夹具：沿用 `test_backend_hardening3.py` 的临时数据目录 + `reset_data()` + `TestClient` 模式。

必过的正向护栏：

1. `test_relogin_after_morning_failure_is_consistent_across_dashboard_daily_csv`
   - 构造账号上午失败记录（finished 早于重新登录写入的 credential_issued_at）与正常成功账号；
   - 断言 daily 该账号 `state=not_run`、accounts `today_result=None`、CSV 今日结果为空、dashboard `today.failed=0`，三处今日状态 / 增量一致（F147 同源口径）。
2. `test_xhx_streak_prefers_platform_cumulative_over_local_streak`
   - 小浣熊账号本地 daily_points 连续 2 天 done，另有一条社区记录 `detail.total_checkin_days=7`；
   - 断言 task-center `streak_days=7`、`streak_source=platform_checkin`、`checkin_days=7` 且不等于 `daily_points_streak=2`；另一账号无社区记录时回落 `local_daily_points`。
3. `test_tasks_next_run_matches_scheduler_snapshot_in_clean_state`
   - 创建任务并 `scheduler.reload()` 后，GET `/api/tasks` 的 `next_run` 与 GET `/api/tasks/jobs/now` 的 `task_<id>` 一致。

用 `xfail(strict=True)` 固化的「发现但未修」缺陷（每项附最小复现，不修改实现）：

1. 演示账号（mock 凭据）有余额快照时：`/api/credits/by-platform` 合计余额排除演示账号，而 `/api/credits/trend` 的 `current` 计入演示账号 → 100 vs 1099。
2. 回收站账号当日有积分流水时：`/api/credits/by-platform?days=1` 排除该账号，而 `/api/credits/trend` 当日 gained 与 `/api/checkins/daily` 的 `ledger_points` 计入 → 0 vs 50。
3. 结果码 `no_entry`：`/api/dashboard` 计入 `today.failed`，`/api/checkins/daily` 归 `no_activity` 且 `failed=0`。
4. 当天签到记录 `detail_json` 无 `streak_source` 时：daily 返回空串，accounts 回落为 `reported`（或 `local`），同一账号来源标注不一致。
5. 任务运行收尾后 `tasks.next_run` 未刷新：`GET /api/tasks` 仍为过去时间，而 `GET /api/tasks/jobs/now` 的 `task_<id>` 已滚动到下次（测试里通过 `scheduler.sched.get_job(...).modify(next_run_time=+1天)` 模拟定时触发后执行 `run_task` 复现）；实测 task 27：`2026-12-25T08:00:00` vs `2026-12-26T08:00:00+08:00`。

## 6. 验证方式

- `python scripts/selfcheck.py`（默认 8123，只读）应输出不一致表并以 1 退出；
- `python scripts/selfcheck.py --base-url http://127.0.0.1:1` 应输出清晰提示并以 2 退出，无堆栈；
- `python scripts/selfcheck.py --date 2026-12-24` 验证历史日期作用域提示；
- `cd backend && python -m pytest tests/test_e2e_contracts.py -q` 全绿（xfailed 属于已知缺陷）；
- 全量 `python -m pytest tests -q` 仅剩已知环境失败；
- `git status` 确认只新增允许的 4 个文件；本地 commit 后 ff 合回 dev，不 push。
