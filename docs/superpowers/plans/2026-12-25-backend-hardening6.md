# 后端自主迭代 批次六 计划稿（2026-12-25）

工作树：`.worktrees/feat-backend-hardening6-20261225`（分支 `feat/backend-hardening6-20261225`，基于 dev HEAD f46dad4）
执行顺序按 TDD 先红后绿，逐条提交。

## 步骤 1（条目 1）：sync_claim_record 并发安全
- [ ] 新增 `backend/tests/test_sync_claim_concurrency.py`：多线程（如 8 线程 + 屏障同步）并发调用
      `sync_claim_record(a, day, result="ok", gained=10, points_before=100, points_after=110)`。
      红：当前实现下应能复现 IntegrityError（或出现多条记录/流水）。
- [ ] 修 `backend/app/services/checkin_service.py::sync_claim_record`：函数体外包 `with account_lock(account_id):`
      （RLock，生产路径已持锁、可重入），docstring 补并发契约。
- [ ] 跑 `test_sync_claim_concurrency.py` + `test_ledger_invariants.py` 转绿。

## 步骤 2（条目 2）：officeace 余额口径
- [ ] 修 `backend/tests/test_codearts_officeace_cloud.py::test_officeace_cloud_probe_balance_signature_headers`：
      期望值 700/660 → 650/610，注释写清理由（已过期赠分包不计入可用余额；expired_time 已过）。
- [ ] 跑该文件全绿，确认其余断言（签名头、plan、packages 条数）不受影响。

## 步骤 3（条目 3）：四处余额一致护栏
- [ ] 新增 `backend/tests/test_balance_reading_consistency.py`：调 `sync_claim_record` 后断言
      checkin_records.points_after == point_ledgers.balance_after == 当日 balance_snapshots.balance
      == 最新 balance_samples.balance == 传入平台读数。
- [ ] 跑绿；再验证一处被改坏时会红（抽查即可，不真的改生产代码）。

## 步骤 4（条目 4）：签到/巡视频道并发重入查证
- [ ] 写并发探测测试（同一账号同时从 run_checkin 与 run_account 入口触发的等价形态：直接并发调
      `sync_claim_record` 已在步骤 1 覆盖；此处聚焦 `account_lock` 串行化证据）。
- [ ] 若可复现 → 最小修复 + 回归测试；若不可复现 → 结论与证据（代码行号）写入汇报「查证但不成立」清单，不硬改。

## 步骤 5：收尾
- [ ] 受影响主题测试全绿。
- [ ] 全量 pytest（工作树内），核对仅已知环境失败。
- [ ] `magpie quota loomy --json` 复查余量。
- [ ] 工作树提交（按条目分 commit），`git checkout dev && git merge --ff-only feat/backend-hardening6-20261225`，
      不 push。
