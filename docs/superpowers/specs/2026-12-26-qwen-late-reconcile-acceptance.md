# 千问办公 #46 迟到奖励漏记：查证、修复与补记验收（2026-12-26）

## 结论

- 漏记不是「奖励字段未解析」，也不是「幂等键跳过」；是 **翻页截断（已在 a762f0d 修复）+ 缺少跨日迟到对账（本次修复）** 叠加。
- #46 在任务书所称「12-25」（平台 UTC 口径）三个任务在平台均 COMPLETED、每条奖励 30；本地只确认 1 条 done，另外 2 条被会话超时误判 failed，且第二天没有回扫路径。
- 已修复并提交：`32e28ae fix(qwen-tasks): 跨日迟到对账修复奖励漏记`。
- 已在线备份并幂等补记 #46 两条记录；本地 task 流水从 **+26.0732** 修正为 **+72.9034**（平台任务净额 **+72.3153**，残差 +0.5881 为另一条已完成任务的历史消耗少读，见第 7 节）。

## 1. 环境自检

- 执行机：本机 Windows，PowerShell 7.7.0。
- 工作树：`C:\code\zcode\aiControl\.worktrees\feat-auto-20261226-d1c4e1bb`，基于 `bedee6a`。
- 测试数据目录：`backend/tests/.testdata`（未设置 `AICTRL_ALLOW_DATA_RESET`，未跑主目录 pytest）。

## 2. 数据来源

- 本地库：`C:\code\zcode\aiControl\backend\data\aicontrol.db`，全程用 `sqlite3` 的 `mode=ro` URI 只读查询。
- 平台：把生产库 + `.secret.key` 复制到工作树临时目录后，用现有 `QwenWorkAdapter.task_center_tasks()` / `task_center_billing()` 做**只读 GET**；没有调用 `task_center_start` / `task_center_pending`，没有跑任何真实千问任务、未消耗积分。
- 临时目录 `backend/tests/.testdata-qwenprobe46` 已清理（送回收站）。

## 3. 日期口径

任务书写「12-25」；平台接口的原始时间戳是 UTC（例如 banner 的 `2026-12-17T16:00:00Z` 对应北京时间 12-18 00:00）。实际执行时间是北京时间 **2026-12-26 03:36–04:09**，对应平台 UTC 2026-12-25 19:36–20:09，所以本地 `run_date=2026-12-26`。本报告的逐任务表以本地 run_date 为准。

## 4. 修复前逐任务缺口

平台任务中心 `/api/marketing/v1/campaigns/task-center/tasks` 显示三个任务均 `status=COMPLETED`、`completion_rewards.points=30`。平台账单 `/user/billings/sessions/{sid}/turns/{tid}/details` 给出最终消耗。

| 任务 id | 平台奖励 | 平台最终消耗 | 平台净额（奖励−消耗） | 本地记录（补记前） | 缺口（平台净额−本地净额） |
|---|---:|---:|---:|---|---:|
| rw_45eec5cc-f9fb-4f63-ae83-740a24b46891 | 30 | 6.8449 | 23.1551 | failed；consumed 1.3819；net -1.3819 | 24.5370 |
| rw_bd996455-3c7d-4dd0-93c6-43d9b9971586 | 30 | 8.5546 | 21.4454 | failed；consumed 0.8478；net -0.8478 | 22.2932 |
| rw_f2eb01a2-2b73-472d-83cc-16bf07691265 | 30 | 2.2852 | 27.7148 | done；consumed 1.6971；net 28.3029 | -0.5881（本地多记） |
| **合计** | **90** | **17.6847** | **72.3153** | **26.0732** | **46.2421** |

- 用户口径「平台实际 +72」：12-25 21:13 平台余额 522 → 12-26 15:52 余额 594，差 +72（整数快照；实际 quota 593.9614）。本地 task 流水 26.0732，差 **45.9268**；按平台任务净额精确算是 **46.2421**（差 0.3153 来自余额快照取整/其他非任务消耗）。
- 12-25 本地 task 流水为 3 条 done 合计 +90，与平台 3 条 done ×30 对得上，无奖励缺口；不能把 12-25 的失败记录 rw_45eec5cc（session c89b2f59-…，与平台最新 session eaa1696e-… 不同）补成 done。

## 5. 定性证据（文件 + 行号）

### 5.1 翻页截断（已在 a762f0d 修复，本次不重做）

- `backend/app/adapters/qwenwork.py:301` `task_center_events(... max_pages=25, max_events=5000)`：a762f0d 按 `total` 合并后续分页，修复完成信号落在第 200 条之后被误判超时。
- 本批两个误判失败发生在 03:36–03:52，a762f0d 提交时间为 04:16；记录 message 均为「等待会话结束超时（300 秒）」，与 `_wait_session` 依赖事件流 result 的路径吻合。

### 5.2 缺迟到对账（本次残留主因）

修复前 `bedee6a` 的 `backend/app/services/qwen_tasks.py`：

- `REWARD_WAIT = 45.0`（:36）；`_wait_task_done`（:412）最多等 45 秒，未 COMPLETED 返回空。
- `run_account` 在 :593 调 `_wait_task_done`；未确认时 :594–606 写 `status=pending`、净额 `-consumed`（当前代码对应 :670 起）。
- `_reconcile_today`（:428）查询条件固定为 `run_date = ? AND status != 'done'`（:430）；只在 `run_account` 开头调用一次（:482），没有定时/跨日回扫。
- 因此：平台在当天最后一次运行之后才把任务标成 COMPLETED 时，次日 `_reconcile_today` 按新日期查不到昨日记录，负净额永久保留。

### 5.3 排除项

- **奖励字段未解析不成立**：`_reward_of`（当前 :412）先读 `completion_rewards.points`，再回退 `task_points`；平台实测返回 `{"points": 30}`，解析正常。
- **幂等键跳过不成立**：`_write_ledger`（:168）的 ref 为 `qwen_tasks:{account}:{date}:{task_id}`（:176）；同 ref 已存在且金额不同时走 UPDATE 分支（:186 起）。问题是根本没人用正确净额再调用它，而不是唯一键阻止补记。生产补记时同一 ref 原地成功更新，验证了这一点。
- 附加事实：`_consumed`（修复前在会话结束即读账单）读到的是**部分账单**——本次两条失败任务本地 1.3819 / 0.8478，平台最终 6.8449 / 8.5546；所以对账必须重读最终账单，否则净额会高估。

## 6. 修复内容

提交 `32e28ae`（基于 `bedee6a`，只改 `backend/app/services/qwen_tasks.py` + 新增测试）：

- `RECONCILE_DAYS = 7`（:38）。
- `_reconcile_recent(account_id, tasks, days=RECONCILE_DAYS, adapter=None)`（:439）：回扫最近 7 天 `status IN ('failed','pending')` 的记录；平台任务必须 `COMPLETED`，跨日必须 `session_id` 与平台一致（防止同一 task_id 每天重跑时把旧失败误补成完成）；补记时用 `_consumed()` 重读最终账单。
- `run_account` 开头改为调用 `_reconcile_recent`（:559），即使当天额度已满也会先对账。
- `reconcile_account(account_id, days=None)`（:494）：手工补记入口，只读平台任务列表，不建会话、不消耗积分。
- `_write_ledger`（:168）：更新非链尾流水时保持原 `balance_after`，且不再改写原 `ts`，避免用当前余额/补记时刻污染历史流水。

## 7. TDD 先红后绿

测试文件：`backend/tests/test_qwen_late_reconcile.py`（5 条）。

- 第一版先红：`2 failed, 1 passed`（`test_late_completed_pending_record_is_reconciled_to_reward_minus_consumed`、`test_late_completed_failed_session_timeout_is_reconciled` 失败，守门用例通过）。
- 加入「对账必须重读最终账单」后先红：`2 failed, 3 passed`。
- 加入「非链尾 balance_after / ts 不变」后先红：`1 failed`。
- 最终绿：`python -m pytest tests/test_qwen_late_reconcile.py -q` → **5 passed**；千问/任务盈亏相关回归 `test_qwen_tasks.py + test_task_pnl_consistency.py + test_qwen_late_reconcile.py` → **32 passed**。
- 工作树全量：`python -m pytest tests -q` → **2979 passed, 1 failed, 5 xfailed**（348.53s）。唯一失败为已知环境项 `test_deploy_template.py::test_install_script_syntax_and_wiring`（WSL bash 不认 `C:\...` 路径），与本修复无关。

## 8. 生产库补记（只改目标行）

- 在线备份：`C:\code\zcode\aiControl\backend\data\aicontrol.db.bak-qwen46-late-20261226-160116`
  - `PRAGMA integrity_check` = ok；大小 1,413,120 bytes；accounts 34 / qwen_task_records 26 / point_ledgers 203。
- 补记方式：`qwen_tasks.reconcile_account(46)`；补记脚本临时屏蔽 `credit_service.apply_expiry_rules`，避免动到期规则表。
- 精确改动（与备份逐行 diff 验证，未新增/删除任何行）：

| 表 | id | 补记前 | 补记后 |
|---|---:|---|---|
| qwen_task_records | 24 | failed / consumed 1.3819 / net -1.3819 / 等待会话结束超时（300 秒） | done / consumed 6.8449 / net 23.1551 / 平台已确认完成（迟到对账补齐） |
| qwen_task_records | 26 | failed / consumed 0.8478 / net -0.8478 / 等待会话结束超时（300 秒） | done / consumed 8.5546 / net 21.4454 / 平台已确认完成（迟到对账补齐） |
| point_ledgers | 222 | change -1.3819 / balance_after 26.6181 / ts 03:41:55 | change 23.1551 / balance_after 26.6181 / ts 03:41:55（note 追加「迟到对账补齐：平台 COMPLETED，最终账单 -6.8449，原记 -1.3819」） |
| point_ledgers | 223 | change -0.8478 / balance_after 25.7703 / ts 03:52:24 | change 21.4454 / balance_after 25.7703 / ts 03:52:24（note 追加「迟到对账补齐：平台 COMPLETED，最终账单 -8.5546，原记 -0.8478」） |
| action_records | 91 | failed / gained 0 / session_failed | ok / gained 30 / code 空 / detail 含 reconciled=true、consumed 6.8449、net 23.1551 |
| action_records | 93 | failed / gained 0 / session_failed | ok / gained 30 / code 空 / detail 含 reconciled=true、consumed 8.5546、net 21.4454 |

- 行数不变：qwen_task_records 26、point_ledgers 203、action_records 96；#46 12-26 task 流水行数 7 不变。
- 本地 task 流水合计：**26.0732 → 72.9034**（多出的 46.8302 全部落在两条失败任务；其中 0.5881 是 rw_f2eb 旧记录消耗少读，见下）。

## 9. daily-audit 前后对比

用 `credit_service.daily_audit(..., account_id=46)`（生产库只读）：

| 日期 | 时点 | local_net | local_net_ex_adjust | adjust_net | platform_delta | diff | anomaly |
|---|---|---:|---:|---:|---:|---:|---|
| 2026-12-25 | 补记前/后 | -1188.0 | 90.0 | -1278.0 | -595 | -593.0 | true |
| 2026-12-26 | 补记前 | 594.0732 | 26.0732 | 568.0 | 17 | 577.0732 | true |
| 2026-12-26 | 补记后 | 640.9034 | 72.9034 | 568.0 | 17 | 623.9034 | true |

说明：
- daily-audit 的 `local_net` 含 adjust，所以补记后仍因 568 的余额校准被标 anomaly；这不是奖励漏记未修好。
- `platform_delta=17` 的基线来自 12-25 的 `reported=0` 快照回落到 12:30 的 577 采样，不是 21:13 的 522；daily-audit 的该字段在本段不可作为「平台 +72」的严格验证。任务口径的 `local_net_ex_adjust` 从 **26.0732 → 72.9034**，与平台任务净额 **72.3153** 只差 **+0.5881**（rw_f2eb 旧 done 记录消耗 1.6971 vs 平台最终 2.2852，属历史部分账单少读，不是本次两条失败任务的奖励缺口；本次未动该 done 行）。
- 若把 12-25 快照按 21:13 的实际 522 计，平台余额变化为 +72；本地 task 净额 72.9034，剩差 0.9034（其中 0.5881 同上，0.3153 为余额取整/其他非任务口径）。

## 10. 未完成 / 未验证

- 按约束**未重启 8123**：当前运行中的服务仍是旧代码；本次修复需合回主线并重启后，后续定时任务才会自动走新的 `_reconcile_recent`。
- 未跑真实千问任务（不消耗积分）；平台清单与账单均为只读 GET。
- 未改 `qwenwork.py`：翻页截断已由 `a762f0d` 修复，本次只确认同源，未重做。
- 12-25 历史失败记录 `rw_45eec5cc`（record id 18，session c89b2f59-…）本身没有消耗流水（-1.5482）；这是历史版本失败分支未写流水的遗留成本，不属于本次奖励漏记，未动。若需要，可另批按同一口径补成本。
- 未改文档/README 的测试数量（不在本任务文件范围；全量基线见第 7 节）。
