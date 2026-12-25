# 实施计划：point_ledgers / checkin_records 可选回填

基线 dev `1c46fa3`，工作树 `.worktrees/feat-ledger-checkin-backfill-20251225`，
分支 `feat/ledger-checkin-backfill-20251225`。设计见
`docs/superpowers/specs/2026-12-25-ledger-checkin-backfill-design.md`。

## 步骤

1. **先红**：新增 `backend/tests/test_optional_ledger_checkin_backfill.py`，按设计第 10 节列出的用例写断言。
   跑 `python -m pytest tests/test_optional_ledger_checkin_backfill.py -q`，确认全部因缺少
   `db.run_optional_backfill` / CLI 子命令而失败（不是环境问题）。
2. **绿（db 层）**：在 `backend/app/db.py` 末尾（`_run_legacy_owner_backfill` 之后）新增：
   - `OPTIONAL_BACKFILL_TABLES`、两个审计动作常量；
   - `_optional_backfill_twin` / `_merge_optional_ledger` / `_merge_optional_checkin` / `_detail_richness`；
   - `_optional_backfill_rows(t, table, apply)`（dry-run 与 apply 共用判定）；
   - `run_optional_backfill(table, apply=False)`、`optional_backfill_plan()`。
   不改 `_BACKFILL_TABLES`、`_backfill_owner_rows`、`owner_zero_census()`。
3. **绿（CLI）**：`backend/app/cli.py` 新增 `backfill-legacy` 子命令（`--step` / `--apply` / `--json`），
   在 `main()` 里与 `preflight-multi` 一样跳过 `init_db()`，库文件不存在时 rc 2。
4. **绿（预检）**：`backend/app/services/multi_switch_preflight.py` 增加只读的
   `optional_backfill` 段与「跑完复核哪些数字」步骤；不改既有段的口径。
5. **验证**：工作树内 `AICTRL_DATA_DIR=backend/tests/.testdata` 跑新测试 → 受影响主题
   （`test_legacy_backfill_migrate.py`、`test_multi_switch_preflight_*.py`、`test_cli*`）→ 全量。
   全量只允许两项已知环境失败。
6. **提交**：一个可验收增量一个 commit（`feat(db)` / `feat(cli)` / `docs`），只提交本地。
7. **合回**：`git rebase dev` → 主目录 `git merge --ff-only`；不 push。
8. **收尾**：删除工作树内自建临时探针与 `.testdata-*`；主目录两个未跟踪目录不动。

## 明确不做

- 不动 `notifications`、`action_records`、`task_runs` 等其余表；
- 不改既有四表回填规则、`owner_zero_census()`、`owner_scope` / `write_owner` / SCHEMA；
- 不在服务启动链、`migrate()`、`init_db()` 里自动执行；
- 不在线上库执行回填（只在测试库副本上验证）。
