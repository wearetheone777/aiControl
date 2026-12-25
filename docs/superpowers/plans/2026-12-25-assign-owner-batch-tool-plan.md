# 实施计划：assign-owner / doctor 回填口径 / 预检脏值（2026-12-25）

工作树：`.worktrees/feat-assign-owner-20251225`，分支 `feat/assign-owner-20251225`，基于 dev `45079dd`。
所有 pytest 只在本工作树内跑，`AICTRL_DATA_DIR` 一律指向 `backend/tests/.testdata`。

## 步骤 1：先红 —— 三个测试文件先写，确认失败

- [ ] `backend/tests/test_assign_owner_batch_tool.py`
  - 红：`db.assign_account_owner` 不存在（AttributeError）；
  - 用例：dry-run 不写库 / 逐表行数正确 / apply 一次改齐 12 张子表 + accounts / 幂等 /
    回收站账号默认跳过 / `--include-deleted` 才处理 / 目标 user 不存在跳过 / owner=0 跳过 /
    别名前缀歧义跳过 / 审计 detail 含逐表行数 / 失败写 `_failed` 审计并整批回滚 /
    全局表（settings、custom_platforms、notifications、tasks）不动 / CLI 子命令存在且默认 dry-run。
- [ ] `backend/tests/test_doctor_backfill_collectable.py`
  - 红：`db.optional_backfill_pending` 不存在；doctor 消息里没有「可被回填收掉」字样。
  - 用例：四表清零 + 可选表有可回填行 → `warn`（不得 ok）；账号未落定时消息明说「先给账号定归属」；
    全部清零 → ok；`point_ledgers` 的 `ref_id=''` 行计入「无天然键跳过」而不计入可回填。
- [ ] `backend/tests/test_preflight_dirty_owner.py`
  - 红：`preflight.report()` 抛 ValueError。
  - 用例：`accounts.owner_id` 为文本 / `owner_id` 为 NULL / 子表 `account_id` 脏 → 报告仍能生成且计数稳定。

## 步骤 2：实现 db 层

- [ ] `db._ACCOUNT_OWNED_TABLES` 常量 + `db.OWNED_ACCOUNT_EXCLUDED` 说明表（给报告用）。
- [ ] `db.find_accounts(ref)`：id → 精确 alias → 别名前缀，返回候选列表。
- [ ] `db.assign_account_owner(account_id, owner_id, apply=False, include_deleted=False)`：
      单事务、逐表 UPDATE、`qoder_rotations` 冲突跳过、审计 `account_owner_assign` / `_failed`。
- [ ] `db.legacy_backfill_collectable()`（复用 `legacy_backfill_pending()`）。
- [ ] `db.optional_backfill_pending()`（只读，判定与 `_optional_backfill_rows` 同口径）。

## 步骤 3：CLI

- [ ] `assign-owner` 子命令：`--account`（append）/ `--owner` / `--include-deleted` / `--apply` / `--json`。
- [ ] `main()` 的纯读白名单加上 `assign-owner`（dry-run 不跑 `init_db()`）；库文件不存在返回 2。
- [ ] 文本输出：逐表行数、跳过原因、下一步提示。

## 步骤 4：doctor

- [ ] `_migration()` 追加「可被回填收掉 X 行」+「账号未落定 → 先 assign-owner」+「账号已删 → 永远跳过」。
- [ ] 等级规则：任何 0 号行都 warn；只有全清零才 ok。
- [ ] 不改 `owner_zero_census()`、不跑迁移、不改 `migrate()`。

## 步骤 5：修 preflight 脏值

- [ ] `multi_switch_preflight` 内部统一容错取整；坏 `account_id` → 当「账号不存在」。

## 步骤 6：验证

- [ ] `python -m pytest tests/test_assign_owner_batch_tool.py tests/test_doctor_backfill_collectable.py tests/test_preflight_dirty_owner.py -q` 全绿
- [ ] 受影响的既有主题：`test_multi_switch_preflight_*.py`、`test_doctor.py`、`test_optional_ledger_checkin_backfill.py`、
      `test_legacy_backfill_*.py`、`test_multiuser_isolation_ownership.py` 全绿
- [ ] 全量 `python -m pytest tests -q` → 只允许两项已知环境失败
- [ ] 库副本演练：`preflight-multi` → `assign-owner` dry-run → `--apply` → 回填 dry-run → 复核数字
- [ ] 清理临时探针 `tmp_probe_item3.py` 与自建 `.testdata-probe*`、`.testdata-assign-*`

## 步骤 7：合回

- [ ] 工作树内 `git rebase dev`；主目录 `git merge --ff-only feat/assign-owner-20251225`（只本地，不 push）
- [ ] 更新 `docs/ITERATION.md` 基线与本轮记录（先确认无并发写同一文件）

## 验收标准

见 `docs/superpowers/specs/2026-12-25-assign-owner-batch-tool-design.md` 与派单完成标准：
dry-run 默认、`--apply` 才写、一次改齐全部归属表、幂等、审计、跳过并解释、先红后绿；
doctor 能说明可回填行数且账号未落定时不生效；全量仅已知环境失败；只提交本地。
