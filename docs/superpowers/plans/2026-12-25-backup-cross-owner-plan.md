# 备份还原跨用户清库防护 — 实施计划

> **For agentic workers:** 逐任务执行，每步都是 2-5 分钟的动作；先红后绿。

**Goal:** multi 管理员 replace 还原不再跨 owner 清库，merge 去重按还原者 owner 判断。

**Architecture:** 在 `backup_service` 内引入「按 owner 收敛」的统一助手：清库、行数核对、merge 去重三处都改成
`owner_id = 还原者`（single 保持全表）。summary 增加 `scope` 审计块。

**Tech Stack:** Starlette + 标准库 sqlite3（无新依赖），pytest 本地回放。

## Global Constraints

- 只在隔离工作树 `.worktrees/feat-backup-cross-owner-20251225`（分支 `feat/backup-cross-owner-20251225`，基于 2b6f54d）改动。
- 禁止在主目录跑 pytest；`AICTRL_DATA_DIR` 指向工作树下 `backend/tests/.testdata`；不设 `AICTRL_ALLOW_DATA_RESET`。
- 只改 `backend/app/services/backup_service.py`；测试只新增 `backend/tests/test_backup_cross_owner_*.py`。
- 不动版本号 / CI / 依赖 / 对外接口形状，不 push，不自行登记 F 编号。

---

### Task 1: 复现管理员 replace 跨 owner 清库（红）

**Files:** Create `backend/tests/test_backup_cross_owner_replace.py`

- [ ] Step 1: 写 `_seed(owner)`（账号 / 设置 / 自定义平台 / 任务 / 签到 / 流水 / 抽奖记录）与 `_tally()`（按表按 owner 计数）
- [ ] Step 2: `test_admin_replace_restore_keeps_other_owners_data`：ADMIN+ALICE+BOB 各有数据 → 管理员导出自己的备份 → 管理员 replace 还原 → 断言 ALICE/BOB 行数不变，失败信息里带清理前后的行数与 owner 分布
- [ ] Step 3: 运行 `python -m pytest tests/test_backup_cross_owner_replace.py -q`，确认 FAIL 且失败信息显示 alice/bob 的行被清成 0
- [ ] Step 4: 记录该输出（复现证据）

### Task 2: 实现「只清还原者范围」

**Files:** Modify `backend/app/services/backup_service.py`（`_clear` / `_import_payload` / `_verify_restore`）

- [ ] Step 1: 加 `_owner_clause(target_owner)` 助手（multi → `WHERE owner_id = ?`，single → 空）
- [ ] Step 2: `_clear()` 返回 `(protected, cleared_counts)`，multi 下 DELETE / UPDATE 全部带 owner 条件
- [ ] Step 3: `_verify_restore()` 计数按 owner 收敛
- [ ] Step 4: summary 写 `scope` 块（mode / owner / cleared / preserved_owners）+ log.info
- [ ] Step 5: 运行 Task 1 的测试 → PASS；再补 `test_replace_restore_scope_audit`、抽奖引用、普通用户、single、旧格式五条
- [ ] Step 6: 跑 `tests/test_backup_scope_restore.py`、`tests/test_backup_owner_roundtrip_scope.py` 确认既有口径没被改坏

### Task 3: merge 去重按 owner（红 → 绿）

**Files:** Create `backend/tests/test_backup_cross_owner_merge.py`；Modify `backup_service._import_payload` / `_import_history`

- [ ] Step 1: 写 `test_admin_merge_keeps_both_same_named_accounts`（两用户同名 (platform, alias) → 管理员 merge 后两者都在且归属正确）→ 先 FAIL（管理员版缺项）
- [ ] Step 2: 写 `test_admin_merge_restores_same_key_settings_and_platforms`、`test_admin_merge_restores_same_named_proxy_without_cross_owner_link`、`test_admin_merge_keeps_history_of_both_owners` → 先 FAIL
- [ ] Step 3: 把 `known` / `existing_settings` / 自定义平台 key 查重 / `proxy_ids` / `_import_history` 的 `seen` 改成 owner 收敛查询
- [ ] Step 4: 四条全绿；补 `test_single_mode_merge_dedupe_unchanged`（single 不变）

### Task 4: 全量回归与合回

- [ ] Step 1: 工作树内 `python -m pytest tests -q`，只允许已知环境项 `test_deploy_template.py::test_install_script_syntax_and_wiring` 失败
- [ ] Step 2: `git rebase dev` → 主目录 `git merge --ff-only feat/backup-cross-owner-20251225`
- [ ] Step 3: 清掉临时探针与自建 `.testdata-*`，写汇报
