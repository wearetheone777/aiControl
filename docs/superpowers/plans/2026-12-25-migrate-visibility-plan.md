# 迁移结果可见性 —— 实施计划

- 设计稿：`docs/superpowers/specs/2026-12-25-migrate-visibility-design.md`
- 工作树：`.worktrees/feat-migrate-visibility-20251225`，分支 `feat/migrate-visibility-20251225`（基于 dev `e766603`）
- 测试纪律：只在工作树内跑；`AICTRL_DATA_DIR=backend/tests/.testdata`；不设 `AICTRL_ALLOW_DATA_RESET`；主库与 `.bak` / incident 留档一律不碰

## 步骤

### 1. 先红（不写实现，只写测试）

新增 `backend/tests/test_migrate_visibility_state.py`：

- `test_init_db_exposes_legacy_backfill_skip_mark`：造 1 个账号（`owner_id=0`）+ 2 行 `point_expiries(owner_id=0)`，调 `db.init_db()`，断言 `db.last_migration_state()["applied"]` 里含 `legacy_owner_backfill:skipped=2`。
  理由：`init_db` 现在丢弃返回值，也没有 `last_migration_state`——本条在改前必须失败。
- `test_init_db_writes_skip_mark_to_startup_log`：给 `aicontrol.run` 记录器挂临时 handler（INFO），调 `init_db()`，断言日志文本含同一标记。
- `test_migration_state_roundtrip_and_corrupt_file`（绿后才有意义，先一起写）：状态文件存在且可回读；把文件写成坏 JSON 时 `last_migration_state()` 返回 `None` 而不抛。
- `test_legacy_backfill_pending_is_read_only`：`legacy_backfill_pending()` 报出分表行数与 `no_owner` 计数，调用前后四张表行数 / `owner_id` 不变。
- `test_empty_migration_does_not_pollute_startup_log`（全量首次跑出回归后补的护栏）：没有可补的东西时不写迁移日志，`init_db()` 返回空列表、运行日志里不出现「迁移完成」。

新增 `backend/tests/test_migrate_visibility_doctor.py`：

- `test_doctor_reports_legacy_backfill_mark`：`init_db()` 后跑 `doctor.run(include_host=False)`，`checks` 里存在 `key="migration"` 且 message 含 `legacy_owner_backfill:skipped=2`，级别 `warn`。
- `test_doctor_does_not_trigger_migration`：monkeypatch `db.migrate` 为「被调用即失败」，跑 `doctor.run()` 必须正常返回。
- `test_doctor_migration_check_without_state`：删除状态文件并清空内存记事后，doctor 仍能用只读重算报出待归属行数。

跑一次确认红：`python -m pytest tests/test_migrate_visibility_state.py tests/test_migrate_visibility_doctor.py -q` → 预期 `AttributeError: module 'app.db' has no attribute 'last_migration_state'` / `migration` 项缺失。

### 2. 绿：db 侧

- `init_db()` 改为收下 `applied = migrate()`，调 `_publish_migration(applied)`，返回 `applied`。
- 新增 `_MIGRATION_STATE_FILE = "migration-state.json"`、模块级 `_LAST_MIGRATION`、`_publish_migration`（内存 + 原子落盘 + `runlog` 日志，懒导入避免循环）、`last_migration_state()`、`_read_migration_state_file()`、`legacy_backfill_pending()`。
- 不改 `migrate()` / `_backfill_owner_rows` / `_run_legacy_owner_backfill` / SCHEMA / `owner_scope` / `write_owner`。

### 3. 绿：doctor 侧

- 新增 `_migration(checks)`，在 `run()` 里接在 `_database` 之后（数据库结构检查的同一主题）。
- 只读：只调 `db.last_migration_state()` 与 `db.legacy_backfill_pending()`，不碰 `migrate()`。

### 4. 验证

- 主题：`python -m pytest tests/test_migrate_visibility_state.py tests/test_migrate_visibility_doctor.py tests/test_doctor.py -q`
- 相关：`tests/test_legacy_owner_backfill*.py`、`tests/test_db*.py`（如存在）
- 全量：`python -m pytest tests -q`，记录真实数字作为文档基线。
- 单模式口径：`_probe_single_mode_parity.py`（临时，收尾删除）读数已记录在设计稿第 6 节。

### 5. 文档

- `docs/FEATURE-BACKLOG.md`：登记本批与最近两批已完成条目，编号处写「待主控分配」。
- `docs/ITERATION.md`：基线数字改实测值 + 本轮记录。
- `README.md`：测试数量（`# N 项测试` 与「开发」一节的 `python -m pytest tests -q` 说明）。
- 跑 `scripts/check_feature_ids.py`（退出码 0）。

### 6. 收尾

- 删除临时探针 `_probe_single_mode_parity.py` 与 `backend/tests/.testdata-measure`。
- 本地提交（不 push）→ `git rebase dev` → 主目录 `git merge --ff-only`。
