# 后端健壮性加固批次四 设计（2026-12-25）

> 路线：沿用「后端自主盘点 + 探针复现，先写失败测试再改」的做法。历史批次 F144–F149 已覆盖
> API 入参边界、备份还原、设置读写、积分读路径；本批专门打**尚未被覆盖**的四类路径：
> 状态机与并发、写路径部分失败、时间/脏数据读健壮性、错误可诊断性（凭据泄露）。

## 探针复现证据（临时库，改前实测）

| 探针 | 场景 | 改前实测 |
|---|---|---|
| 1 | 某账号 `checkin_records.checkin_date='2026-13-40'`，GET `/api/accounts` 与 `/api/accounts/{id}` | 500（`ValueError: month must be in 1..12`，`date.fromisoformat` 抛出） |
| 2 | `POST /api/checkins/run`，第 2 个账号的 `run_checkin` 抛异常 | 500（整批中止，第 1 个账号已执行的副作用对应结果丢失，调用方拿不到任何明细） |
| 3 | `run_task` 的 `expire_check` 步骤 `check_expiries` 抛非预期异常 | 异常上抛后 `task_runs.status='running'`、`finished_at=NULL`，运行记录永久停在"运行中" |
| 4 | 只读接口 `/api/accounts/{id}/campaigns` 适配器抛含 `access_token=…` 的异常 | 502 错误体原样回显该令牌（未脱敏） |

## 条目与修复

### F150 run_task 非预期异常必须收尾（状态机）
- 现象/根因：`_run` 里 `run_id` 先按 `status='running'` 插库，正常结束才调 `_write_back` 收尾；
  但 `_run` 只 `except TaskAborted`，其它非预期异常（如 `cs.check_expiries` 抛错）直接上抛，
  `_write_back` 永不执行，`task_runs` 永远 `running`（进程重启才被 `recover_interrupted_runs` 纠正）。
- 修复：`_run` 增加 `except Exception` 分支——先记 `[ERROR]` 脱敏日志，用已执行的 `units`
  调 `_write_back(status='failed', retry_at=None)` 收尾，再 `raise`（对外错误面不变）。不改正常路径。

### F151 批量签到逐账号隔离（写路径部分失败）
- 现象/根因：`run_checkins`（`POST /api/checkins/run`）循环里直接 `results.append(cs.run_checkin(id))`，
  单个账号抛异常会中断整批，前面已执行的账号结果随之丢掉、调用方只收到 500。
  与之对比，SSE 版 `_stream_events`、`accounts_batch` 都是逐账号 try/except 隔离。
- 修复：`run_checkins` 里对每个账号 try/except，异常时落一条 `result='failed'` 的结果项（带 alias/platform，
  便于定位），继续后面的账号；汇总改用 `r.get("result")`。

### F152 account_overview 脏日期容错（读路径时间格式）
- 现象/根因：`account_overview` 里 `(todays - date.fromisoformat(latest["checkin_date"])).days`，
  某条脏 `checkin_date`（历史 / 导入 / 手工改库）会让 `GET /api/accounts` 整列 500。
- 修复：解析包 try/except，脏日期当作"无法据以采用上报连签"，回落到本地 `_calc_streak`。
  与 F149（积分读路径遇非数字余额按未知跳过）同一思路：单条脏数据不放大成整页 500。

### F153 只读平台接口错误体脱敏（错误可诊断性 / 凭据泄露）
- 现象/根因：`account_campaigns / account_invites / account_community / account_points` 用
  `f"…{type(e).__name__}: {e}"` 拼 502 错误体，`e` 里可能带请求 URL 的 `access_token=…` 或
  `Authorization: Bearer …`。其余出口（运行日志 / 任务日志 / action/checkin 记录 / 通知 / 网关日志）
  都过 `runlog.redact`，唯独这几处漏了。
- 修复：这几处把 `{e}` 换成 `{runlog.redact(str(e))}`，保留"类型 + 文字"便于定位，但抹掉令牌。

## 已查证不成立 / 不在本批
- `import_batch` 的 created/skipped/failed 计数与"单项失败不影响其它项"已正确，无部分成功语义缺陷。
- `runner._save` 流水 ref 带 `attempts`，但同一天已 `ok` 的动作在 `run_action` 会被 skipped（非 force）；
  force 路径"适配器先查状态"，gained 多为 0。未复现稳定的重复记账，不做改动。
- `hourly` 的 `substr(ts,12,2)` 对空格 / `T` 两种分隔都能取到小时位（都差 1 个字符位），不成立。
