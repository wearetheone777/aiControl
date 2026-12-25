# 存量无主行迁移回填实施计划

> 对应设计：`docs/superpowers/specs/2026-12-25-legacy-backfill-design.md`
> 工作树：`.worktrees/feat-legacy-backfill-20251225`（分支 `feat/legacy-backfill-20251225`，基于 `dev` HEAD `e725477`）
> 铁律：只在工作树内跑 pytest；`AICTRL_DATA_DIR` 指向工作树 `backend/tests/.testdata`；不设 `AICTRL_ALLOW_DATA_RESET`；
> 主库与 `.bak` / incident 留档不动；收工前删临时探针与自建 `.testdata-*`。

## 第 0 步：环境与现场（已完成）

- `git worktree add .worktrees/feat-legacy-backfill-20251225 -b feat/legacy-backfill-20251225 e725477`
- 探针 `tmp_probe_backfill_schema.py`（已删除）实测四张表唯一索引与同键并存可行性，结论写进设计稿 §2.2。

## 第 1 步：先红 —— 复现测试（已完成）

文件：`backend/tests/test_legacy_backfill_repro.py`

是否达成：`3 passed`（这三个用例描述的是「迁移之前」的历史库状态，回填上线后依旧成立）。

## 第 2 步：先红 —— 回填行为测试

文件：`backend/tests/test_legacy_backfill_migrate.py`

用例（均应在实现前 **FAIL**）：

1. `test_backfill_moves_orphans_to_account_owner` —— 四张表 0 号行全部转属主，属主行不动。
2. `test_backfill_merges_empty_ref_duplicate_expiry` —— 空 ref 同 (account, expire_at, points) 的两条 → 一条；
   `notified_flags` 并集、`status` 取更靠后的、`points` 取属主行的、被删 id 进审计。
3. `test_backfill_merges_legacy_unique_shape_without_crash` —— 老库形态（唯一键含 `owner_id`，0 号行与属主行同天然键可并存）下
   不抛 `IntegrityError`；`ts` / `updated_at` 较新者胜（两个方向各测一次）。
4. `test_backfill_skips_missing_account_and_unowned_account` —— 账号不存在 / 账号仍无主的行原地保留，审计有计数与 id。
5. `test_backfill_skipped_inside_owner_scope` —— 作用域内 `migrate()` 整批跳过，行不变（防 `db_scope` 静默改 0 行）。
6. `test_backfill_is_idempotent` —— 第二次 `migrate()` 不再改动：`applied` 无回填标记、审计仍一条、行 id 与总量不变。
7. `test_backfill_writes_audit_log` —— 一条 `legacy_orphan_backfill`，`username='system'`，`user_id IS NULL`，`detail.tables` 逐表计数。

文件：`backend/tests/test_legacy_backfill_guard.py`

8. `test_orphan_total_zero_after_backfill` —— 复用既有 `orphan_total()` 口径（豁免 `settings` / `custom_platforms`）。
9. `test_owner_sees_own_rows_without_duplicates_after_backfill` —— 迁移后 owner 作用域：到期 2 条合计 160、余额 2 天、
   采样 2 点、绑定 2 个，且无同天然键重复行。
10. `test_other_owned_tables_untouched` —— 本批四张表以外的 owned 表（如 `point_ledgers`、`notifications`）行数与 owner 分布不变。

运行：`python -m pytest tests/test_legacy_backfill_migrate.py tests/test_legacy_backfill_guard.py -q`（预期红，贴出失败摘要）。

## 第 3 步：实现（只在 `db.migrate()` 末尾追加）

`backend/app/db.py` 追加内容：

1. 模块级常量 `_BACKFILL_TABLES` 与 `_BACKFILL_STATUS_RANK`；
2. `_backfill_owner_rows(c)` —— 读 `accounts` 属主快照 → 逐表逐行「找同键属主行 → 合并或转移」→ 返回逐表统计；
3. `_backfill_twin(c, table, row, owner)` / `_merge_backfill_row(c, table, twin, row)` 两张小表；
4. `migrate()` 末尾（索引创建之前）一段：守卫 `tables` 齐全 + `not _scope_active()` → `with tx()` 单事务 →
   有改动才写审计并 `applied.append(...)`；`IntegrityError` → 回滚 + 写失败审计（不挂启动）。

**不改**：`SCHEMA`、`OWNED_TABLES`、`owner_scope` / `write_owner` / `_write_owner_insert` / `_ScopedConnection`、既有迁移分支。

## 第 4 步：转绿与回归

```powershell
cd .worktrees/feat-legacy-backfill-20251225/backend
$env:AICTRL_DATA_DIR='<worktree>\backend\tests\.testdata'
python -m pytest tests/test_legacy_backfill_repro.py tests/test_legacy_backfill_migrate.py tests/test_legacy_backfill_guard.py -q
python -m pytest tests/test_legacy_ownership_no_new_orphans.py tests/test_legacy_ownership_patrol.py tests/test_legacy_ownership_gateway_keys.py -q
python -m pytest tests -q      # 全量；预期 1 项环境性失败 test_deploy_template.py::test_install_script_syntax_and_wiring
```

收工前：`git status` 确无 `tmp_probe_*` / `.testdata-*` 残留；主目录两个 `.testdata-*` 不动。

## 第 5 步：交付

- 本地提交（不 push）：实现 1 个 commit + 文档 1 个 commit（设计稿 / 计划 / 本文件如分两次写）。
- `git rebase dev` → 主目录 `git merge --ff-only feat/legacy-backfill-20251225`。
- 汇报：复现证据、迁移设计与合并规则、幂等 / 审计 / 跳过条件、守门结果、测试数字（新增 / 受影响主题 / 全量）、
  提交 SHA 与合回方式、工作树路径、「查证但不成立」清单、待登记条目清单。


## 实施记录（2026-12-25）

- **先红**：`test_legacy_backfill_migrate.py` + `test_legacy_backfill_guard.py` → **9 failed / 1 passed**
  （唯一通过的是「四张表以外的 owned 表不动」，它本来就该通过）。
- **转绿**：13 passed；加固后 **14 passed**（多一条「较新行是脏值」用例）。
- **踩坑 1（已修）**：`test_backfill_merges_legacy_unique_shape_without_crash` 一开始把共享测试库的三张表换成老库形态后没还原，
  全量里 `test_switcher` 等 14 项连带挂掉（`bind_account` 的 `ON CONFLICT(account_id, client_key)` 对不上老库唯一键）。
  现在用例在 `finally` 里调 `_restore_canonical()`（DROP 后按 `db.SCHEMA` 重建），全量复跑通过。
- **踩坑 2（已修）**：`db.py` 自己定义了 `all()`（通用查询），迁移里写内置 `all(name in tables ...)` 会调到它 → `TypeError: expected string or bytes-like object, got 'generator'`。
  改用 `set(_BACKFILL_TABLES) <= tables`。
- **加固**：`point_expiries.status` 两档相等时保留属主行原值（未知状态值不被改写）；余额 / 文件数 / 分数走 `_int_or` 回落，
  脏值既不覆盖有效值也不让迁移抛 `ValueError`；异常兜底从 `IntegrityError` 放宽到 `(sqlite3.Error, ValueError)`（整批回滚 + 失败审计）。
- **重构**：migrate() 里整块抽成 `_run_legacy_owner_backfill(applied)`（migrate 只留表存在性判断 + 一行调用），行为不变，全量复跑一致。
- **全量（工作树内）**：`2714 passed, 1 failed, 5 xfailed`；失败项就是已知环境失败
  `tests/test_deploy_template.py::test_install_script_syntax_and_wiring`。

## 验收标准

- [x] 四张表 0 号与属主并存的症状有测试证据
- [ ] `migrate()` 按 `account_id` 回填，同键合并，幂等、审计、跳过条件齐备
- [ ] 守门 `orphan_total() == 0`，全量 pytest 只留已知环境失败
- [ ] 合回本地 `dev`（未 push）
