# 实施计划：签到与千问链路无主行收口

设计稿：`docs/superpowers/specs/2026-12-25-orphan-owner-checkin-qwen-design.md`
分支：`feat/orphan-owner-checkin-20251225`（基于 c23fdc5）　工作树：`.worktrees/feat-orphan-owner-checkin-20251225`

## 条目 1：逐条定性（已完成，证据在 §2）

- [x] 探针实测 5 处写路径在无作用域线程下的 owner_id
- [x] 补管理员代操作（`owner=None, write_owner=admin`）的归属取证
- [x] 结论：条目 3、4 是真实缺口；1、2、5 已被调用方 / 自身覆盖；无一条属于设备级全局

## 条目 2：按定性修（TDD）

### 2.1 `register_expiry` 自包含作用域（checkin_service.py:429）

1. 先写测试 `tests/test_orphan_owner_checkin_ledger.py::test_register_expiry_in_bare_thread_writes_to_account_owner`
   在无 owner 作用域的线程里调 `register_expiry`，断言 `point_expiries.owner_id == 账号属主`。
2. 跑该测试 → 必须红（探针 C 已证 owner_id=0）。
3. 改 `register_expiry`：函数体内 `with account_write_scope(account_id):` 包住读旧条目 + 写/删条目的整段。
4. 再跑 → 绿。

### 2.2 `run_lottery` 写阶段绑定账号属主（checkin_service.py:754）

1. 先写测试 `test_run_lottery_in_scheduler_thread_writes_to_account_owner`（无线程作用域）与
   `test_run_lottery_under_admin_scope_writes_to_account_owner`（`owner=None, write_owner=admin`）。
2. 跑 → 必须红（owner_id=0 / owner_id=admin）。
3. 改 `run_lottery`：`with db.tx() as c:` 外层加 `with account_write_scope(a):`。
4. 再跑 → 绿。

### 2.3 条目 1 / 2 / 5 现状锁死（不改实现）

- `test_run_checkin_in_scheduler_thread_keeps_account_owner`（条目 1）
- `test_sync_claim_record_in_scheduler_thread_keeps_account_owner`（条目 2）
- `test_qwen_write_ledger_in_scheduler_thread_keeps_account_owner`（条目 5）
- `test_qwen_save_record_in_scheduler_thread_keeps_account_owner`（条目 5）

### 2.4 single 模式零回归

- `test_single_mode_register_expiry_and_lottery_keep_owner_zero`：single 下 owner_id 仍是 0。

## 条目 3：守门断言扩展

- 新增 `tests/test_orphan_owner_qwen_ledger.py::test_checkin_and_qwen_cycle_creates_no_orphan_rows`：
  multi 下跑一遍「签到 + 抽奖 + 到期登记 + 千问任务」，断言 `orphan_total() == 0` 且各表明细为 0。
- 不改 `test_legacy_ownership_no_new_orphans.py` 的任何断言（口径不削弱）。

## 验证

1. `python -m pytest tests/test_orphan_owner_checkin_ledger.py tests/test_orphan_owner_qwen_ledger.py -q`
2. 重跑写入次数探针，与基线 27 对比
3. 全量 `python -m pytest tests -q`（只允许已知环境失败）
4. `git rebase dev` → 主目录 `git merge --ff-only`
5. 删除 `tmp_probe_*.py` 与 `.testdata`
