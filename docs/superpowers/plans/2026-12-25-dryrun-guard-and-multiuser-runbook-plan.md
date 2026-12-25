# 2026-12-25 dry-run 守卫 + 切多用户手册（实施计划）

设计：`docs/superpowers/specs/2026-12-25-dryrun-guard-and-multiuser-runbook-design.md`
工作树：`.worktrees/feat-dryrun-runbook-20251225`（分支 `feat/dryrun-runbook-20251225`，基于 dev `9039283`）

## 步骤

### S0 基线与环境
- [x] 在工作树内跑全量基线（`AICTRL_DATA_DIR=<工作树>/backend/tests/.testdata`），确认开工前数字。
- [x] 把线上库快照（`aicontrol.db` + `-wal` + `-shm`，只复制）拷到 `backend/tests/.testdata-runbook`，全部实测数字出自这份副本。

### S1 条目 1（TDD）
- [ ] **先红**：新增 `backend/tests/test_dryrun_missing_db_guard.py`，覆盖 7 个函数的「缺库不建文件」契约；
      在 `run_optional_backfill` 上必须先看到 `created == True` 的失败（红）。
- [ ] **后绿**：`db.py` 在 `conn()` 之前加 `missing_db` 守卫（`run_optional_backfill` / `legacy_backfill_pending` /
      `legacy_backfill_collectable` 透传 / `owner_zero_census` / `optional_backfill_pending` / `find_accounts`）。
- [ ] 复跑该文件全绿；确认 `assign_account_owner` 的既有用例仍绿（口径基准没被改）。

### S2 条目 3（TDD）
- [ ] **先红**：在 `test_multi_switch_preflight_report.py` 追加「预检显示的 rows == initialize() 实际转移行数」与
      「只剩全局 settings 时 mode == none」两条；未改实现时应失败（rows 多 1、mode 为 blocked）。
- [ ] **后绿**：`multi_switch_preflight` 加 `_settings_global_zero()`，`adoption` 扩 `global_settings`，
      `mode` / `_steps` / `_risks` / `render` 同步口径。
- [ ] 复跑 `test_multi_switch_preflight_report.py` 与 `test_doctor_backfill_collectable.py`。

### S3 条目 2（runbook）
- [ ] 在库副本上按手册顺序实跑一遍，记录每步数字（前置预检 / assign-owner dry-run 与 apply / backfill-legacy /
      复核），把「应当看到什么」写进手册；跑完后副本留作证据链，收尾删除。
- [ ] 新增 `docs/MULTI-SWITCH-RUNBOOK.md`。

### S4 收尾
- [ ] 工作树内跑全量：`python -m pytest tests -q`，只允许既有环境失败
      （`test_deploy_template::test_install_script_syntax_and_wiring`，`test_autostart` 偶发）。
- [ ] 删掉临时探针（`tmp_probe_*.py`）与自建 `.testdata-*` 副本目录。
- [ ] 本地提交（不 push），`git rebase dev` 后主目录 `git merge --ff-only`；新增文件模式 644。
- [ ] 汇报：条目 1 修前/修后证据、7 个函数逐个确认、条目 3 缺陷与修法、测试数字、提交 SHA、查证但不成立清单、
      待登记清单（预检 settings 口径本身属于本轮已修，不登记；`_optional_backfill_rows` 的 dry-run/apply 合并口径不一致要登记）。

## 风险与回退
- 守卫只在 `Path(config.DB_PATH).exists()` 为假时生效，正常库路径零行为变化。
- 预检 `adoption` 只**新增** `global_settings` 字段并修正 `rows` 的语义，不删字段；`--json` 消费方看到的是更准的数字。
- 任一测试红且 15 分钟内定位不到根因 → 记录「查证但不成立」，不硬凑。
