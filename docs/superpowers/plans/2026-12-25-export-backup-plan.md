# aiControl 导出与备份可靠性迭代 — 实现计划（2026-12-25）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在隔离工作树内完成导出与备份 4 个条目的修复与回归测试，提交合回本地 dev（不 push）。

**Architecture:** 只改 `export_service.py`（CSV 转义确认 + 列名口径 + 到期列）与 `backup_service.py`（replace 还原前安全快照）；测试只新增 `backend/tests/test_export_backup_*.py`。

**Tech Stack:** Python 3 + 标准库 csv/sqlite3 + pytest；后端 Starlette。

## Global Constraints

- 工作树：`C:/code/zcode/aiControl/.worktrees/feat-export-backup-20251225`，分支 `feat/export-backup-20251225`，基于 `5506bc3`。
- 测试只在工作树内跑；`AICTRL_DATA_DIR` 用 `.testdata`；不设 `AICTRL_ALLOW_DATA_RESET`；不碰主库。
- 只改 `backend/app/services/export_service.py` 与 `backend/app/services/backup_service.py`；测试只新增文件。
- 不 push、不发版、不改版本号/CI/依赖、不动 api/其它 services/gateway/adapters/既有测试/conftest/frontend/docs/scripts。
- 提交信息：`feat(export-backup): …` / `test(export-backup): …`，中文描述。

---

### Task 1：CSV 注入与脏值回归测试

**Files:**
- Modify: `backend/app/services/export_service.py`（仅确认，预期不改逻辑）
- Test: `backend/tests/test_export_backup_csv_injection.py`

**Interfaces:**
- Consumes: `export_service._safe_cell`、`ledger_csv`/`checkins_csv`/`accounts_csv`/`task_runs_csv`/`gateway_requests_csv`
- Produces: 锁定转义行为的回归测试

- [ ] **Step 1: 写失败测试**（公式前缀字段必须被转义为 `'` 前缀，纯数字/负数不变）
- [ ] **Step 2: 跑测试验证红**（若实现已正确则直接绿，记录为「覆盖已完整、补锁」）
- [ ] **Step 3: 如探针发现漏网路径则最小修复**
- [ ] **Step 4: 跑测试验证绿**
- [ ] **Step 5: Commit**

### Task 2：导出口径一致性

**Files:**
- Modify: `backend/app/services/export_service.py`（`LEDGER_COLUMNS` 列名改「变动后余额(本地流水累计)」；`ACCOUNT_COLUMNS` 追加「今日到期积分」；`accounts_csv` 计算到期列）
- Test: `backend/tests/test_export_backup_consistency.py`

**Interfaces:**
- Consumes: `checkin_service.stale_failure`、`point_expiries` 表
- Produces: 口径一致的导出列

- [ ] **Step 1: 写失败测试**（ledger 列名含口径注释；accounts 含今日到期积分且与 `point_expiries` 一致）
- [ ] **Step 2: 跑测试验证红**
- [ ] **Step 3: 改列名 + 追加到期列**
- [ ] **Step 4: 跑测试验证绿**
- [ ] **Step 5: Commit**

### Task 3：导出边界与规模

**Files:**
- Modify: `backend/app/services/export_service.py`（预期不改，确认行为）
- Test: `backend/tests/test_export_backup_boundaries.py`

**Interfaces:**
- Consumes: 各 `*_csv` 函数、`csv.reader`
- Produces: 边界回归测试

- [ ] **Step 1: 写失败测试**（空结果可读回 0 行；单条；特殊字符逗号/引号/换行/中文/emoji 用 `csv.reader` 读回列数与值一致；网关导出上限 1000）
- [ ] **Step 2: 跑测试验证红/绿**
- [ ] **Step 3: 如探针发现解析问题则最小修复**
- [ ] **Step 4: 跑测试验证绿**
- [ ] **Step 5: Commit**

### Task 4：备份/还原数据保全（最小修复 + 临时库复现）

**Files:**
- Modify: `backend/app/services/backup_service.py`（`_import_payload` replace 模式在 `_clear()` 前调 `auto_backup()` 写安全快照，写入 summary）
- Test: `backend/tests/test_export_backup_restore.py`

**Interfaces:**
- Consumes: `auto_backup()`、`_clear()`、`import_backup`、`_import_payload`
- Produces: 还原前快照、summary 带快照文件名

- [ ] **Step 1: 写失败测试**（replace 还原前生成 `auto-*.json` 快照；summary 含快照文件名；还原后 carried 表行数与 payload 一致、历史表归零的结论性断言）
- [ ] **Step 2: 跑测试验证红**
- [ ] **Step 3: 实现还原前安全快照**
- [ ] **Step 4: 跑测试验证绿**
- [ ] **Step 5: Commit**

### Task 5：全量验证与合回

- [ ] **Step 1: 跑受影响主题**（`test_backup_export.py` + 新 `test_export_backup_*.py`）
- [ ] **Step 2: 跑全量 pytest**（工作树内；已知 2 项环境失败）
- [ ] **Step 3: ff 合回本地 dev**（dev 若推进则 rebase；不 push）
- [ ] **Step 4: 清理工作树内临时探针与 .testdata**
- [ ] **Step 5: 查 Loomy 额度并汇报**

## Self-Review

- 条目1→Task1、条目2→Task2、条目3→Task3、条目4→Task4、收尾→Task5。覆盖完整。
- 无占位符；类型/列名在 Task2 内一致。
