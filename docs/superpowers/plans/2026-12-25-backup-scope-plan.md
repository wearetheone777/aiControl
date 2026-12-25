# 备份范围扩展与还原完整性 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让备份负载携带签到 / 积分历史与任务定义，replace 还原只清携带表、恢复完整、校验在清表前拒绝坏负载，并控制体积与自动备份保留。

**Architecture:** 全部改动收敛在 `backend/app/services/backup_service.py`：声明式历史表清单驱动的导出 / 校验 / 还原 / 核对；信封 `VERSION = 2` + `zlib` 压缩；安全快照独立命名并从自动清理中排除。新增回归测试 `backend/tests/test_backup_scope_restore.py`。

**Tech Stack:** Python 3.12 标准库（json / zlib / logging / sqlite3 via app.db）、cryptography Fernet、pytest。

**F 编号登记（F201–F205）**：Task 1 备份负载扩展 v2（9 张历史表，含任务定义与 qoder_rotations）= F201；replace 只清本次 payload 携带表 + 受引用账号按 (platform, alias) 就地覆盖 = F202；Task 2 扩展负载结构校验 / 旧格式兼容提示 + Task 1 还原后逐表行数核对 = F203；Task 3 zlib 压缩 + safety 快照独立命名 + 自动备份总大小上限 = F204；Task 4（既有测试旧断言更新 + 受影响主题 + 全量 + 合回）及后续项（其余历史表是否纳入备份、API/前端展示 legacy_format/history_note/safety、ITERATION/README 基线更新）= F205。

## Global Constraints

- 只在隔离工作树 `.worktrees/feat-backup-scope-20251225` 内改、内跑测试；不碰主目录 `backend/data` 与 `.bak` / incident 留档。
- 只改 `backend/app/services/backup_service.py`；测试只新增 `backend/tests/test_backup_scope_*.py`；不动其它服务 / API / 适配器 / 网关 / 前端 / 文档登记。
- 测试 `AICTRL_DATA_DIR` 一律 `.testdata`；不设置 `AICTRL_ALLOW_DATA_RESET`。
- 不引入第三方依赖、不改对外 API 路由与既有字段语义、不 push、不发版、不改版本号 / CI。
- 既有测试仅更新被本设计推翻的旧行为断言（见 spec 第 8 节）。

---

### Task 1: 备份负载扩展（导出 / 校验 / 还原 / 核对）——测试先行

**Files:**
- Create: `backend/tests/test_backup_scope_restore.py`
- Modify: `backend/app/services/backup_service.py`

**Interfaces:**
- 常量：`HISTORY_TABLES`（9 张表声明：name / columns / account_fk / parent）、`HISTORY_TABLE_NAMES`、`VERSION = 2`、`SUPPORTED_VERSIONS = (1, 2)`、`COMPRESSION = "zlib"`。
- 内部函数：`_history_rows()`、`_carried_history(payload)`、`_validate_history(payload)`、`_import_history(payload, mode, id_map, summary)`、`_verify_restore(payload, mode, summary)`、`_clear(payload)`、`_protected_account_ids(carried)`。

- [ ] **Step 1: 写失败测试**（新建 `backend/tests/test_backup_scope_restore.py`，fixture 用 `tmp_path` + `config.DATA_DIR` / `SECRET_KEY_PATH` monkeypatch 同 `test_backup_restore_robustness.py`）
  - `test_export_payload_carries_history_tables`：seed 9 张表，`export()` 后 `_decrypt` 断言 9 个键存在且行数一致、`envelope["version"] == 2`、`envelope["compression"] == "zlib"`。
  - `test_replace_restore_into_empty_db_restores_history_with_remapped_ids`：`reset_data()` 后 replace 导入，逐表行数一致、task_runs.task_id 指向还原后的任务、checkin/ledger 的 account_id 指向还原后的账号、`summary["verify"]["ok"] is True`。
  - `test_replace_restore_overwrites_local_history_with_backup_rows`：导入前多写一条 ledger，replace 后行数回到 payload 行数。
  - `test_merge_restore_does_not_duplicate_history`：同包 merge 两次，行数不变、第二次 `history_skipped > 0`。
  - `test_old_format_backup_is_recognized_and_preserves_history`：构造 version=1、无历史键、无压缩字段的旧信封（账号 1 个）；本机 seed 历史（checkin/ledger/tasks/task_runs/qoder_rotations）；replace 还原后历史表行数与值完全不变、账号按备份更新、`summary["legacy_format"] is True`、`"旧格式" in summary["message"]`、`preview()["legacy_format"] is True` 且 `history_note` 非空。
  - `test_malformed_history_payload_rejected_before_clearing`：部分历史表缺失 / 历史表非数组 / 行缺必填字段 / 字段类型错（`account_id: "x"`）→ `BackupError`，清表前后库内账号与历史行数不变、未生成安全快照；API 层 422。
  - `test_verify_reports_row_count_mismatch`：payload 里 task_runs 引用不存在的 task → 该行跳过，`summary["verify"]["ok"] is False`、`verify_mismatches` 有 task_runs、`message` 含「核对不一致」，`caplog` 有 warning。
  - `test_export_compresses_large_history_payload`：写 400 条 ledger，`envelope["compression"] == "zlib"`，token 长度明显小于明文 JSON 长度，解包内容与 payload 等值；无压缩字段的旧信封仍可解。
- [ ] **Step 2: 跑测试确认先红**
  `cd .worktrees/feat-backup-scope-20251225/backend; python -m pytest tests/test_backup_scope_restore.py -q`
  Expected: 大部分 FAIL（KeyError / 缺字段 / BackupError 等）。
- [ ] **Step 3: 实现** `backup_service.py`：表声明、导出、结构校验、`_clear(payload)` + 受保护账号 + replace 就地更新、历史表还原（id 映射 / 去重 / FK 顺序）、`_verify_restore`、`_pre_restore_snapshot` 文案更新、`_check_payload_shape` 扩展、`VERSION = 2` + `SUPPORTED_VERSIONS`、zlib 压缩与兼容解码。
- [ ] **Step 4: 跑新测试确认全绿**，再跑受影响主题（见 Task 4）。
- [ ] **Step 5: 本地 commit**：`feat(backup-scope): 备份携带历史表与任务，replace 只清携带表并做完整性核对`。

### Task 2: 旧格式提示与 payload 校验补齐（并入 Task 1 实现，单独验证）

**Files:**
- Modify: `backend/app/services/backup_service.py`（`preview` / `_check_payload_shape` / `_import_payload` message）
- Test: `backend/tests/test_backup_scope_restore.py`（`test_old_format_backup_is_recognized_and_preserves_history`、`test_malformed_history_payload_rejected_before_clearing`）

- [ ] **Step 1:** 先写 / 已有测试覆盖：`preview()["legacy_format"]` + `history_note`、旧格式 replace 保留历史、坏负载 422 且不清表。
- [ ] **Step 2:** 实现 `preview` 新字段（`legacy_format` / `history_tables` / `history_note`）与 `_check_payload_shape` 全量校验（proxies / gateway_keys / gateway_settings / 历史表列类型与 NOT NULL）。
- [ ] **Step 3:** 验证失败先红后绿；旧格式 summary.message 含「这是旧格式备份，不含历史表」。
- [ ] **Step 4:** commit：`feat(backup-scope): 识别旧格式备份并提示，补齐扩展负载结构校验`。

### Task 3: 体积与保留策略（压缩 + safety 快照 + 总大小上限）

**Files:**
- Modify: `backend/app/services/backup_service.py`
- Test: `backend/tests/test_backup_scope_restore.py`

**Interfaces:**
- `SAFETY_PREFIX = "auto-safety-"`、`AUTO_TOTAL_BYTES_MAX = 512 * 1024 * 1024`、`_is_safety_name(name: str) -> bool`、`prune_backups(keep: int, max_bytes: int | None = None) -> list[str]`、`_write_safety_snapshot(now=None) -> dict`。
- `list_backups()` 条目新增 `safety: bool`。

- [ ] **Step 1: 写失败测试**
  - `test_safety_snapshot_survives_auto_backup_pruning`：`_seed_full()` 后 replace 还原生成 `auto-safety-*.json`；再连续 `auto_backup(不同时间)` 超过 `auto_keep` 份并 `prune_backups(1)`，safety 文件仍在、`list_backups()` 中 `safety is True`、`restore_auto(safety_name, "merge")` 可用。
  - `test_prune_backups_enforces_total_size_cap`：写几份普通 auto 文件并设 `monkeypatch.setattr(backup_service, "AUTO_TOTAL_BYTES_MAX", 小值)`，`prune_backups(10)` 后总量 <= 上限且最新 1 份保留、safety 不删。
  - `test_safety_snapshot_name_and_compression`：replace 后快照信封 `compression == "zlib"`、文件名以 `auto-safety-` 开头、可被 `_auto_payload` 解开。
- [ ] **Step 2:** 跑测试确认先红。
- [ ] **Step 3:** 实现 safety 命名 / 排除清理 / 大小上限 / `prune_backups` 新签名（保持 `prune_backups(0)` 旧调用行为：删全部普通 auto、不删 safety）。
- [ ] **Step 4:** 验证绿后 commit：`fix(backup-scope): 安全快照独立命名不被清理，自动备份加总大小上限`。

### Task 4: 既有测试旧断言更新 + 受影响主题 + 全量验证 + 合回

**Files:**
- Modify（仅旧行为断言）：`backend/tests/test_export_backup_restore.py`、`backend/tests/test_backup_gateway.py`

- [ ] **Step 1:** 更新 `test_export_backup_restore.py` 的两个旧断言与 `test_backup_gateway.py::test_replace_import_only_clears_the_importing_owners_rows` 的流水断言（bob 流水还原为 7，alice 仍 5）。
- [ ] **Step 2:** 受影响主题：
  `python -m pytest tests/test_backup_scope_restore.py tests/test_backup_export.py tests/test_backup_gateway.py tests/test_backup_restore_robustness.py tests/test_export_backup_restore.py tests/test_p14.py tests/test_sync.py tests/test_sync_s3.py tests/test_custom.py tests/test_proxies.py -q`
- [ ] **Step 3:** 全量：`python -m pytest tests -q`（工作树内），只允许已知环境失败 `test_deploy_template.py::test_install_script_syntax_and_wiring` 与 `test_autostart.py::test_windows_registry_run_entry_toggle`。
- [ ] **Step 4:** 清理工作树临时文件（`.testdata` 等），`git fetch` 后 `git rebase dev`，回主目录 `git merge --ff-only feat/backup-scope-20251225`；只本地提交不 push。
- [ ] **Step 5:** 收尾复核主目录 `git status`（主库 / 留档 / 两个未跟踪 `.testdata-*` 未动）。

