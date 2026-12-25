# 后端自主迭代 批次六 设计稿（2026-12-25）

## 范围与红线
- 只改 `backend/app/services/**` 与 `backend/app/api/**`；测试只新增 `backend/tests/test_*.py` 文件，不改既有测试与 conftest。
- 不改 `backend/app/adapters/**`、`frontend/**`、`docs/**`（F 编号已收口）、`scripts/**`；只提交本地，不 push、不发版、不改版本号/CI/依赖。
- 全部 pytest 只在隔离工作树 `.worktrees/feat-backend-hardening6-20261225` 内跑，不碰主库。

## 条目 1：sync_claim_record 并发安全（真缺陷）
**复现证据**：`backend/app/services/checkin_service.py` 中 `sync_claim_record` 在事务外读取 `existing`
（第 494 行 `db.one("SELECT * FROM checkin_records ...")`），而写入发生在第 548 行的 `with db.tx()` 内。
两个线程同时对同一 (account_id, checkin_date) 调用时：A 读到 existing=None → 进入 tx INSERT；B 也读到
existing=None → 进入 tx INSERT → 撞 `checkin_records` 的 `UNIQUE(account_id, checkin_date)` 抛 IntegrityError。
生产路径 `xhx_tasks.run_account` 持 `account_lock` 串行化，所以正常流程不可达；但函数作为公共落库入口
（也直接被测试与未来调用方使用）没有自身防护。

**修法选择**：在函数内自带 per-account 锁（`from .locks import account_lock`，RLock，可重入，
生产路径已持同一把锁、再进一次无死锁），把「读 existing → 判定 → 写」整段放进锁内；同时在 docstring
写明并发契约：同一账号同一时刻只允许一个 sync_claim_record 落库，调用方若已持 account_lock 可直接调用
（RLock 可重入），跨进程场景由 SQLite 写事务兜底但本函数不保证跨进程互斥。
理由：锁内判定比「把读取移入 tx」更稳——tx 内判定仍依赖 BEGIN IMMEDIATE 拿写锁后重读，而锁在判定与
写入之间不留窗口，且与生产路径已有的串行化机制同一套语义，回归测试直接可证。

**回归测试**：新增 `backend/tests/test_sync_claim_concurrency.py`，多线程并发调用 sync_claim_record，
断言不抛 IntegrityError、checkin_records 只一条、point_ledgers 只一条 signin 流水、gained 不翻倍。

## 条目 2：officeace 余额口径（已过期赠分包）
**复现证据**：`backend/app/adapters/officeace.py::_cloud_summary`（第 350、370 行 `if not expired:` 分支）
把 `expired_time <= now` 的赠分包排除在 total/used/remaining 之外。既有测试
`tests/test_codearts_officeace_cloud.py::test_officeace_cloud_probe_balance_signature_headers` 的
SUB_BODY 里「每日签到有礼 50 分」的 `expired_time=2026-12-24T23:59:59Z` 在 2026-12-25 已过期，
实现给出 total=650 / remaining=610，而测试断言 700/660。

**平台真实语义**：`expired_time` 是平台对赠分包有效期的显式声明，已过期包的剩余点数平台侧不再可用，
应当从可用余额口径中剔除（否则面板会把不可用的 50 分计入余额，用户去用会被平台拒绝）。实现的
「剔除已过期」是正确的一方；测试的期望值（700/660）写于过期前，已随日期失效。

**修法**：统一到实现侧（不实现，只修测试）：更新该既有测试的期望值为 650/610，并在测试里写清理由
（已过期赠分包不计入可用余额口径）。此条目是任务明确授权修改的唯一既有测试文件。

## 条目 3：到账额度与平台读数一致的端到端护栏
**目标**：以 `sync_claim_record` 为入口，锁死四处余额口径不再漂移（F149/F167 的验收口径固化）：
1. `checkin_records.points_after`
2. `point_ledgers.balance_after`（当日 signin 流水链末尾）
3. 当日 `balance_snapshots.balance`（credit_service.snapshot 写入）
4. 最新 `balance_samples.balance`（credit_service.snapshot 写入）
四者必须相等，且等于传入的平台读数 `points_after`。

**修法**：只新增测试 `backend/tests/test_balance_reading_consistency.py`，无生产代码改动；若未来任何一处
口径被改坏，该测试即红。

## 条目 4：签到/巡视频道并发与重入（查证）
**查证对象**：`task_service.run_task`、`checkin_service.run_checkin`、`xhx_tasks.run_account`、
`runner.py` 对同一账号的并发触发路径。

**初步证据**：
- `checkin_service.py:191` `run_checkin` 全程持 `account_lock(account_id)`（RLock）。
- `xhx_tasks.py:185` `run_account` 全程持同一把 `account_lock(account_id)`。
- `runner.py:190` 动作执行（含 checkin/reconcile）持同一把 `account_lock`。
- `task_service` 的 `run_task` 以 `task_lock(task_id)` 保证同一任务不并发跑（TaskBusy 语义），
  任务内部再走上述账号锁。

即：同一账号被两个入口同时触发时，串行化由进程内 `account_lock`（RLock、按账号唯一）兜住，
重复领取/重复记账在当前代码结构下不可复现。条目 4 预期结论为「查证但不成立」，用代码行证据 +
并发探测测试（若可复现才修）收口；不可复现时不硬改，把证据写进汇报。

## 验证计划
1. 受影响主题测试：`test_sync_claim_concurrency.py`、`test_balance_reading_consistency.py`、
   `test_ledger_invariants.py`、`test_codearts_officeace_cloud.py`、`test_xhx_tasks.py`（若存在）、
   `test_checkin*.py`。
2. 全量 `python -m pytest tests -q`（工作树内），已知环境失败：`test_deploy_template::
   test_install_script_syntax_and_wiring`（WSL bash）、`test_autostart::test_windows_registry_run_entry_toggle`
   （沙箱注册表）、officeace 日期敏感项以本次修复后为准。
3. 收尾：工作树内提交，fast-forward 合回本地 dev，不 push。
