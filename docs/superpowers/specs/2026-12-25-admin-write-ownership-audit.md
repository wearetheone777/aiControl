# 管理员 / 后台 / 无归属触发写子表的归属审计（2026-12-25）

范围：`backend/app/services/` 下的 `checkin_service.py`、`notifier.py`、`proxy_service.py`、`sync_service.py`、`task_service.py`、`backup_service.py`、`qwen_tasks.py`。
口径沿用「作用域高风险入口收口批」（8a91e16）：写出的子表行归属跟着**账号属主**，即逐账号 `db.owner_scope(account_owner, write_owner=account_owner)`。

## 0. 机制（为什么管理员代操作会错）

- `web.py` TokenMiddleware：管理员 `state["owner_id"] = None`（读全部），`session_owner_id` = 管理员自己的 owner。
- `web.endpoint` → `db.owner_scope(owner_id, write_owner=write_owner)` → `_owner_var = None`、`_write_owner_var = 管理员`。
- `db._scope_active()`（db.py:68）要求 `AUTH_MODE == "multi"` **且** `_owner_var` 非 None。管理员作用域下它是 **False**，于是：
  - `db_scope.rewrite()` 原样返回 SQL → `tx()` 里/`db.execute` 的原生 `INSERT` 不带 `owner_id` 列 → 落 **`owner_id=0`**；
  - `db.insert()` 走另一条路：`write_owner()` 返回管理员 id → 行记到 **管理员名下**。

结果：同一个业务动作写两张表，一张记在管理员、一张记在 0，用户按自己的 owner 过滤时都看不到。后台线程 / 网关转发（完全没有作用域）同理，只有「落 0」这一种结果。

## 1. 盘点清单

「实际写成谁」= multi 模式下**管理员（owner=None）触发**时落库的 owner_id；普通用户自己触发或调度器按 owner 绑定时均为正确值。

### checkin_service.py

| # | 入口（行号） | 写哪张表 | owner 来源 | 管理员触发实际写成 | 错配 | 依据 |
|---|---|---|---|---|---|---|
| 1 | `run_checkin`（212）→ `_run_checkin`（230） | `checkin_records`（`_write_record` 480：`db.insert` 492 / `db.execute` 489） | `db.write_owner()` = 管理员 | **管理员 1**（探针：`assert [1] == [2]`） | **是（已修）** | 红测 `test_admin_triggered_checkin_writes_child_rows_to_account_owner` |
| 2 | 同上 | `point_ledgers`（`_LEDGER_SQL`，40；执行 340/345/348） | 原生 SQL，无 owner 列 | **0** | **是（已修，同一作用域）** | 同上测试的 ledger 断言 |
| 3 | 同上 | `point_expiries`（`register_expiry` 429 的原生 `INSERT`） | 原生 SQL | **0** | **是（已修，同一作用域）** | 同 #2：作用域激活后 `rewrite` 补 owner |
| 4 | 同上 | `accounts`（`mark_status` 115、`save_credential` 95 的 UPDATE） | 按 id 更新，不改 owner | 不变 | 否 | UPDATE 只改状态字段 |
| 5 | `sync_claim_record`（496）→ `_sync_claim_record_locked`（532） | `checkin_records`（原生 `INSERT` 632）、`point_ledgers`（640/644）、`point_expiries`（`register_expiry`） | 原生 SQL / `db.insert` | `checkin_records` **0**（探针：`assert [0] == [2]`） | **是（已修）** | 红测 `test_admin_triggered_claim_sync_writes_to_account_owner` |
| 6 | `check_expiries`（705） | `point_expiries.status / notified_flags` | 按 id 更新 | 不变（行归属照旧） | 否 | 705-730 只 `db.update` 状态字段；全局巡检本来就该跨 owner 扫 |
| 7 | `run_lottery`（754） | `point_ledgers`（786）、`lottery_records`（789） | 原生 SQL | **0** | **是（本批不改 → 后续 #1）** | 755-790 两个原生 `INSERT`，无作用域 |
| 8 | `account_overview`（796）/`expiry_list`（669） | 只读 | — | — | 否 | 无写语句 |

### notifier.py

| # | 入口（行号） | 写哪张表 | owner 来源 | 管理员触发实际写成 | 错配 | 依据 |
|---|---|---|---|---|---|---|
| 9 | `emit`（834）→ `_insert`（175） | `notifications`（原生 `INSERT`，在 `db.tx()` 内 849-857） | 原生 SQL | **0** | **是（本批不改 → 后续 #5，已有待登记条目①）** | scope 未激活时 `rewrite` 不补 `owner_id`；普通用户作用域内则正确 |
| 10 | `account_event`（865）/`failed_event`（880） | `notifications`（经 `emit`） | 同上 | **0**（管理员请求内触发时） | 是，同 #9 | 同上 |
| 11 | `retry_due`（230） | `notifications`（`retry_at`/`retry_count`，246/249） | 按 id 更新 | 不变 | 否 | 只改状态；随后按行 owner 重绑（251-253）再发 |
| 12 | `daily_report`（1067）/`report_if_due`（1094，逐 owner 1104） | `notifications` | 激活的 `owner_scope(owner)` | 该 owner（正确） | 否 | multi 调度逐 owner 重绑 |

### proxy_service.py

| # | 入口（行号） | 写哪张表 | owner 来源 | 管理员触发实际写成 | 错配 | 依据 |
|---|---|---|---|---|---|---|
| 13 | `create`（202）/`import_many`（213） | `proxies`（`db.insert` 207） | `db.write_owner()` | 管理员自己 | 否 | 管理员建的是自己的代理 |
| 14 | `update`（248）/`probe`（496） | `proxies` 健康字段 | 按 id 更新 | 不变 | 否 | 不改 owner |
| 15 | `delete`（266） | `proxies` + `accounts.proxy_id`（269-270） | 按 id / proxy_id | 不变 | 否（但跨 owner 解绑，记后续 #6） | 268-270 的原生 UPDATE/DELETE |
| 16 | `on_restricted`（432） | `accounts` 冷却标记（经 gateway pool） | **按触发账号行 owner 重绑**（456，`_owner_scope_of` 427） | 账号属主 | **否（正确，本批对照样板）** | 432-460 已显式 `owner_scope(_owner_scope_of(row))` |
| 17 | `report_result`（73） | 进程内健康表（不落库） | — | — | 否 | 无 SQL |

### sync_service.py

| # | 入口（行号） | 写哪张表 | owner 来源 | 管理员触发实际写成 | 错配 | 依据 |
|---|---|---|---|---|---|---|
| 18 | `_global`（145）→ `save_config`（342）/`upload`（746）/`restore`（710） | `settings`（同步配置） | `owner_scope(None, write_owner=0)` + settings 显式 `owner_id` | 0（全局设备配置，符合设计） | 否 | 145-147；但 `write_owner=0` 对原生 INSERT 是空操作（后续 #6） |
| 19 | `restore`（710） | 经 `backup_service.import_backup` | 见 #23 | 见 #23 | 见 #23 | 710-717 |

### task_service.py

| # | 入口（行号） | 写哪张表 | owner 来源 | 管理员触发实际写成 | 错配 | 依据 |
|---|---|---|---|---|---|---|
| 20 | `run_task`（437） | `task_runs`（477）/`tasks`（764，经 `_write_back` 612） | **任务行 owner**（458 `owner_scope(int(task["owner_id"] or 0))`） | 任务属主 | **否（正确）** | 458 显式重绑 |
| 21 | `_reload_locked`（738）/`recover_interrupted_runs`（158）/`cancel_retry` | `tasks`/`task_runs` 状态 | `owner_scope(None)` + 按 id | 不变 | 否 | 只改调度字段；全局调度器必须见全表 |
| 22 | `_credential_patrol_job`（787） | `accounts`/`action_records`（经 credential_service） | `owner_scope(None)` | 待定 | 待定（后续 #3） | 787-791；credential_service 不在本批文件清单 |
| 23 | `_auto_backup_job`（881） | 备份文件（无业务行） | — | — | 否 | 881-893 |

### backup_service.py

| # | 入口（行号） | 写哪张表 | owner 来源 | 管理员触发实际写成 | 错配 | 依据 |
|---|---|---|---|---|---|---|
| 24 | `_clear`（536） | 全表 `DELETE`（546-557） | `owner_scope(None)` | 清全库 | 否（语义=整机还原，跨 owner 需确认 → 后续 #4） | 546-557 |
| 25 | `_import_payload`（584） | `proxies`（630 `db.insert`）、`accounts`（676 `db.insert`）、`custom_platforms`（691 **原生** `INSERT OR REPLACE`，无 owner 列）、`settings`（716 显式 `owner_id=db.write_owner()`） | 混合 | proxies/accounts/settings = 管理员；**custom_platforms = 0** | **是（口径不一致 → 后续 #2）** | 691 与 716 的写法差异 |
| 26 | `_import_history`（758） | 各历史表（818 `db.insert`） | `db.write_owner()` | 管理员 | 待定（备份里没存 owner → 后续 #2） | 758-830 |
| 27 | `auto_backup`（994） | 备份文件 | — | — | 否 | 994-1000 |

### qwen_tasks.py

| # | 入口（行号） | 写哪张表 | owner 来源 | 管理员触发实际写成 | 错配 | 依据 |
|---|---|---|---|---|---|---|
| 28 | `save_record`（138） | `qwen_task_records`（`db.insert` 152） | `db.write_owner()` | **管理员 1**（探针：`assert [1] == [2]`） | **是（已修）** | 红测 `test_admin_triggered_qwen_task_writes_to_account_owner` |
| 29 | `_write_ledger`（157） | `point_ledgers`（原生 `_LEDGER_SQL` 164） | 原生 SQL | **0** | **是（已修）** | 同上测试的 ledger 断言 |
| 30 | `_reconcile_today`（329）/`run_account`（347） | 经 #28/#29 | 同上 | 同上 | 是（随 #28/#29 一起修好） | 329-345 |
| 31 | `overview`（597） | 只读 | — | — | 否 | 聚合查询 |

## 2. 本批修的两处

### 缺陷 A：签到链路（checkin_service）

- 入口：`run_checkin`（212）与 `sync_claim_record`（496）——管理员在面板上「代跑签到」/ 任务链同步结果时都走这两条。
- 症状：`checkin_records` 记在管理员名下、`point_ledgers`/`point_expiries` 记在 0 号；用户详情页的流水与到期条目看不到这些行。
- 修法：新增 `account_write_scope(account)`（61），按账号行/账号 id 取 `owner_id`，绑定 `db.owner_scope(owner, write_owner=owner)`；在 `run_checkin` 的 `account_lock` 内、`sync_claim_record` 的锁内包住写阶段。取不到归属时**原样沿用当前作用域**（不能把作用域切丢，否则写会从「用户本人」退回 0）。
- 兼容：single 模式返回 `owner_scope(current, current_write)`，`_scope_active()` 仍为 False → 行为与改动前完全一致（有单模式回归测试）。

### 缺陷 B：千问任务链路（qwen_tasks）

- 入口：`save_record`（138）、`_write_ledger`（157）。
- 症状：`qwen_task_records` 记在管理员名下，任务积分流水落 0。
- 修法：两处写函数各包一层 `cs.account_write_scope(account_id)`（qwen_tasks 已 import checkin_service as cs，不新增依赖）。放在写函数而不是 `run_account`，任何调用方（含 `_reconcile_today`）都受保护。

## 3. 没修的（后续条目清单，交主控分配）

| # | 条目 | 位置 | 为什么本批不改 |
|---|---|---|---|
| 1 | `run_lottery` 的中奖记录与抽奖流水归属（管理员触发落 0） | `checkin_service.py` 754-790 | 同类问题，但要连 lottery 适配器回放一起验证；本批只留两处，避免铺开 |
| 2 | 备份还原的归属口径不一致（custom_platforms=0、accounts/settings=管理员） | `backup_service.py` 691 / 716 / 818 | 要先定「还原进管理员私有空间还是保持全局」，并决定备份是否存 owner_id；会改还原语义，需产品拍板 |
| 3 | 凭据巡检在调度线程 `owner_scope(None)` 下写 accounts/action_records | `task_service.py` 787 → `credential_service.patrol` | credential_service 不在本批文件清单，且「系统巡检产出归谁」口径未定 |
| 4 | replace 模式还原跨 owner 清库 | `backup_service.py` 536-557 | 语义上等于整机还原，但 multi 下管理员可清空所有用户数据，需显式确认 + 审计日志 |
| 5 | 系统级通知落 `owner_id=0`（用户收不到） | `notifier.py` 834 / 175 | 已有待登记条目①；需要「这条通知该归谁」的产品口径（全局广播 vs 账号属主） |
| 6 | `owner_scope(None, write_owner=0)` 对原生 INSERT 是空操作（易误用） | `sync_service.py` 145、`db.py` 43-46 | `db.py` 属并行批次范围；建议在 db 层让 write_owner 对原生 INSERT 生效，或加断言/注释 |
| 7 | `proxies` 删除时跨 owner 解绑账号 | `proxy_service.py` 266-270 | 不改 owner、不是新行归属问题；是否限制为「只能删自己的代理」需产品确认 |
