# aiControl 导出与备份可靠性迭代 — 设计稿（2026-12-25）

> 任务来源：Bunny 派单。只改 `backend/app/services/export_service.py` 与 `backend/app/services/backup_service.py`；测试只新增 `backend/tests/test_export_backup_*.py`。只提交本地，不 push、不发版、不改版本号/CI/依赖。

## 背景与约束

- 仓库分支 `dev`，本地 HEAD `5506bc3`。8123 在跑主目录 dev 代码。
- 数据安全铁律：所有 pytest 只在隔离工作树 `.worktrees/feat-export-backup-20251225` 内跑；`AICTRL_DATA_DIR` 一律用 `.testdata`；不设 `AICTRL_ALLOW_DATA_RESET`；绝不碰主库 `backend/data/aicontrol.db` 及任何 .bak/留档。
- FK 已开启（`PRAGMA foreign_keys = ON`），子表先删后父表。
- 不动 `api/**`、其它 services、gateway、adapters、既有测试、conftest、frontend、docs、scripts。

## 四个条目

### 条目1：CSV 导出的注入与脏值

**现状**：`export_service._safe_cell` 已对以 `=` `+` `-` `@` 制表符 `\r` 开头的字符串前置单引号（CWE-1236），纯数字（含负数）保持原样以保护金额列。所有 5 个导出函数（`ledger_csv` / `checkins_csv` / `accounts_csv` / `task_runs_csv` / `gateway_requests_csv`）都经 `_csv` → `_safe_cell`。

**结论**：覆盖路径完整，无遗漏字段。以公式前缀开头的平台回读内容（别名、平台提示语、备注、错误信息）均会被转义。**修复**：无需改 `_safe_cell` 逻辑；补回归测试锁定行为（每个导出函数、每个公式前缀、平台回读类字段）。

### 条目2：导出口径一致性

逐字段比对面板接口（`/api/dashboard`、`/api/checkins/daily`、`/api/credits/ledger`、`serialize.py`）与 CSV 导出：

1. **连签天数**：CSV `checkins_csv` 列「连签天数」= `checkin_records.streak_days`，面板 `checkin_board._item.streak_days` 同源，均为平台「连续打卡天数」（`continuous_days`/`streakDays`），**不是累计**。口径一致。
2. **获得积分**：CSV `checkins_csv`「获得积分」= `gained_points`，面板 `dashboard.today.gained_points` 同源（`checkin_records.gained_points` 求和）。口径一致。
3. **余额**：CSV `ledger_csv`「变动后余额」= `point_ledgers.balance_after`（**本地流水累计水位**）；面板余额 = `balance_snapshots`（**平台回读快照**）。两者口径不同、用途不同。**统一动作**：把列名改为「变动后余额(本地流水累计)」并在表头注释标明，避免与面板平台余额混淆。
4. **今日结果/今日获得积分**：CSV `accounts_csv` 已用 `checkin_service.stale_failure`，与面板/看板/日报同口径。一致。
5. **当日到期额度**：CSV **无**此列，面板有 `/api/dashboard.expiring` 与 `/api/credits/expiry-board`。**统一动作**：`accounts_csv` 末尾追加「今日到期积分」列（`point_expiries` 中 `expire_at = 今天` 的 `points` 合计），对齐面板到期口径。

**修复**：改 `ACCOUNT_COLUMNS` / `LEDGER_COLUMNS` 列名，`accounts_csv` 追加到期列；补口径一致性测试。

### 条目3：导出边界与规模

- **空结果**：`_csv` 只写表头，可被标准解析器读回（0 行 + 表头）。
- **单条**：正常。
- **特殊字符**（逗号、引号、换行、中文、emoji）：`csv.writer` 按 RFC 4180 转义；换行在引号内。需回归测试用 `csv.reader` 读回验证列数与值一致。
- **规模**：`gateway_requests_csv` 有 `MAX_GATEWAY_EXPORT_ROWS=1000` 显式上限（最新在前，有文档）。`ledger_csv`/`checkins_csv`/`accounts_csv`/`task_runs_csv` **无上限、无截断、无静默丢数据**（全量导出）。结论：无静默丢数据；网关导出有明确上限。

**修复**：补回归测试覆盖空/单条/特殊字符/大行数，验证可被 `csv.reader` 正确读回、列数一致。

### 条目4：备份/还原的数据保全（只读分析 + 临时库复现，不碰生产库）

**备份内容范围**（`export()` / `_auto_envelope()`）：accounts、proxies、settings、custom_platforms、gateway_keys、gateway_settings。**不含** checkin_records、point_ledgers、point_expiries、balance_snapshots、balance_samples、action_records、qoder_rotations、**tasks**、task_runs。

**还原逻辑**（`_clear()` replace 模式）：删除 checkin_records、action_records、point_ledgers、point_expiries、balance_snapshots、balance_samples、qoder_rotations、accounts、proxies、settings、custom_platforms、gateway_keys；lottery_records.account_id 置空；gateway_usage.key_id 置空。**tasks / task_runs 不删**（同机保留，但备份不带，跨机丢失）。

**结论**：
- ① **会删除 payload 覆盖不到的历史数据**：replace 模式清空 checkin_records / point_ledgers / point_expiries / balance_snapshots / balance_samples / action_records / qoder_rotations，而备份从不携带这些表，**还原后永久丢失**（积分流水、签到历史、余额快照全清）。
- ② **备份不含 tasks（任务定义）**：跨机还原后任务定义丢失；同机因 `_clear()` 不删 tasks 而侥幸保留。
- ③ **还原前有结构校验**（`_check_payload_shape` 在 `_clear()` 前），但**无还原前快照**，还原失败/清空后无法回退。
- ④ 还原后 carried 表（accounts/settings/custom_platforms/gateway_keys）行数与 payload 一致；non-carried 历史表行数归零。

**最小修复（在 backup_service.py 内，不改 api/表结构）**：replace 模式在 `_clear()` 前调用 `auto_backup()` 写一份**还原前安全快照**到 `backups/`，并把快照文件名写入还原 summary，提供回退点。包裹 try/except，快照失败不阻断还原。

**需主控拍板**（不越界实现）：① 把 checkin_records / point_ledgers / point_expiries / balance_snapshots / balance_samples / action_records / tasks / task_runs 纳入备份负载并在还原时恢复（改变备份范围与体积、自动备份保留语义，属设计级变更）；② 跨机还原 tasks 的口径。

## 测试策略（TDD，先红后绿）

- 新测试文件：`backend/tests/test_export_backup_csv_injection.py`、`test_export_backup_consistency.py`、`test_export_backup_boundaries.py`、`test_export_backup_restore.py`（或合并为 `test_export_backup_*.py`）。
- 沿用 `test_backup_export.py` 的 fixture 模式：`AICTRL_DATA_DIR=.testdata`、`init_db()`、`reset_data()`。
- 每个条目：先写失败测试 → 跑红 → 最小实现 → 跑绿。

## 验收

- 4 条目回归测试全绿；受影响主题（导出/备份既有测试 + 新测试）+ 全量 pytest 在工作树内通过（仅已知 2 项环境失败）。
- 提交合回本地 dev（ff，未 push）；工作树路径与分支名写清。
