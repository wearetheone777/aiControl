# 计划：计数口径对齐与多账号提示（2026-12-26）

工作树 `.worktrees/feat-count-align-20251226`（分支 `feat-count-align-20251226`，基于 dev `91b0ef4`）。
测试纪律：只在工作树内跑 pytest；`AICTRL_DATA_DIR` 指向工作树 `backend/tests/.testdata`；不设 `AICTRL_ALLOW_DATA_RESET`。

## 步骤

1. **先红**：新增 `backend/tests/test_count_align_and_hints.py`
   - `test_pending_splits_three_ways_and_matches_dry_run`：四形态同库（A/B/C/D），断言
     `pending["tables"]["point_ledgers"]` 的 `backfilled / merged_into_owner / same_batch_dup` 与
     真跑 dry-run 的 `backfilled / merged-same_batch_dup / same_batch_dup` 逐项相等，
     `conflicts == merged`（=7）、`collectable == 9`。
   - `test_pending_keeps_conflicts_as_total`：`conflicts == merged_into_owner + same_batch_dup`
     且 `collectable == backfilled + merge 两项之和`（合计与逐表都查）。
   - `test_pending_matches_preflight_optional_third_way`：同库上 `preflight.report()["optional_backfill"]`
     的 `conflicts / same_batch_dup` 与 `db.optional_backfill_pending()` 的
     `merged_into_owner / same_batch_dup` 相等。
   - `test_doctor_migration_message_splits_optional_merges`：`doctor.run(include_host=False)` 的
     `migration` 项同时含「可被回填收掉」「并入已有属主行」「同批互并」。
   - `test_doctor_next_step_optional_no_longer_defers_to_preflight`：`next_steps` 的
     `backfill_optional.expect` 含「并入已有属主行」「同批互并」，且不再含「第五节」。
   - `test_assign_owner_multi_account_prints_code_split`：两个账号（一个正常、一个不存在），
     `cli.main([...])` 返回 1，stdout 含「本次共 2 个账号」「码 1 的 1 个」「审计」。
   - `test_assign_owner_single_account_has_no_split_line`：单账号输出不含「本次共」。
   - `test_assign_owner_json_structure_unchanged`：多账号 `--json` 顶层键集合与单账号摊平规则不变，
     且结果串里没有新增键。
   - `test_doctor_notify_read_failure_is_one_item_and_not_none_configured`：把一个渠道的
     `configured()` 改成抛异常，断言 `notify` 项只有一条、说的是「读取失败」、**不含**
     「没有配置任何通知渠道」。
   首跑应红（`KeyError: 'merged_into_owner'`、无提示行、两条 notify）。
2. **实现**（只动允许的文件）：
   - `app/db.py::optional_backfill_pending`：补 `backfilled / merged_into_owner / same_batch_dup`
     （逐表 + 合计 + 骨架默认值），判定顺序「先同批载体、后已有属主行」，`conflicts` 保持合计。
   - `app/services/doctor.py`：`_migration` 追加三分分解（仅当有合并行）；`_next_steps` 的
     `backfill_optional` 用新字段，删掉「第五节」的转述；`_notify` 逐渠道捕获 + 单条报错。
   - `app/cli.py::cmd_assign_owner`：非 `--json` 且多账号时，末尾加一行码分布与审计口径提示。
   - `docs/MULTI-SWITCH-RUNBOOK.md` 第 10 节：补一句 CLI 文本已给码分布，审计按账号记；
     第 9 节可选回填：三分字段名写清。
3. **再绿**：`python -m pytest tests/test_count_align_and_hints.py -q`。
4. **全量**：`python -m pytest tests -q`（预期 2848 + 新增项，仅已知环境失败 1 项）。
5. **提交**：`feat(cli): …` / `docs: …` 本地提交（不 push）。
6. **合回**：`git rebase dev` → 主目录 `git merge --ff-only feat/count-align-20251226`。
7. **收尾**：删一次性探针 `backend/tests/_probe_counts.py`、清工作树 `backend/tests/.testdata`；
   不碰主目录两个未跟踪 `.testdata-*`、不碰 8123 进程、不改主库。
