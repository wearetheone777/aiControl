# 多进程与跨实例一致性 · 实施计划（2026-12-25）

工作树：`.worktrees/feat-multiworker-consistency-20251225`（分支 `feat/multiworker-consistency-20251225`，基于 dev 4787384）。
测试数据目录一律 `backend/tests/.testdata`，不设 `AICTRL_ALLOW_DATA_RESET`，不在主目录跑 pytest。

## 任务清单（TDD：先红后绿）

- [x] T1 设计稿 / 计划落盘（本文件与 specs 设计稿）。
- [x] T2 新增 `tests/test_multiworker_consistency_idempotency.py`（先红）：
  - `test_request_id_is_reused_by_second_process`：父进程 POST 一次，子进程（新 Python 进程 + TestClient 同数据目录）同 request_id 再 POST，断言子进程不执行 `_execute`、返回首次结果且 `idempotent:true`；
  - `test_same_request_id_expires_after_ttl`：把时钟推过 300 秒后再请求会重新执行；
  - `test_same_request_id_scopes_to_owner`：不同 owner 作用域同 key 各自执行一次、互不命中；
  - `test_same_request_id_scopes_to_account`：同 request_id 对不同账号分别执行。
- [x] T3 新增 `tests/test_multiworker_consistency_scheduler.py`（先红）：
  - `test_second_scheduler_instance_does_not_run_same_due_task`：两个 `Scheduler` 实例同时触发同一任务，只执行一次；
  - `test_task_run_keeps_other_process_out`：模拟另一实例持有任务文件锁时 `run_task` 抛 `TaskBusy`；
  - `test_catch_up_only_in_leader_instance`：非主实例启动不补跑。
- [x] T4 新增 `tests/test_multiworker_consistency_test_isolation.py`（先红）：
  - 第一条用例触发 `/api/credits/expire-check` 留下节流状态；第二条用例断言 `checkins_api._expire_last == 0.0` 且同一接口返回 200 而非 429。
- [x] T5 实现条目 1：`api/actions.py` 用 SQLite `action_idempotency` 表替换进程内幂等缓存，保持 300 秒 TTL、`idempotent:true`、owner/账号/动作隔离与跨进程并发等待/接管。
- [x] T6 实现条目 2：`services/task_service.py` 加 OS 文件锁主实例选举（`_job` / `_retry_job` / `catch_up`）+ `run_task` 跨进程任务执行锁。
- [x] T7 实现条目 3：`tests/conftest.py` 新增单个 autouse fixture 重置 `_expire_last` 与幂等存储。
- [x] T8 跑受影响主题测试：`test_api_contract_idempotency.py`、`test_task_scheduler_*.py`、`test_tasks.py`、`test_notify.py`、`test_api.py`、`test_p14.py`、`test_settings_global.py` + 三个新测试文件；确认先红后绿。
- [x] T9 跑全量 `python -m pytest tests -q`（工作树内），只允许已知环境失败 `test_deploy_template::test_install_script_syntax_and_wiring` 与 `test_autostart::test_windows_registry_run_entry_toggle`。
- [x] T10 自查 diff 范围与红线（不动主库 / 禁改文件 / 临时文件清理），本地提交，rebase 最新 dev 后 fast-forward 合回 dev（不 push），汇报待登记条目清单与额度读数。

## 验证记录（工作树内）

- 新回归测试：`test_multiworker_consistency_idempotency.py`（5）、`test_multiworker_consistency_scheduler.py`（4）、`test_multiworker_consistency_test_isolation.py`（2），先红后绿，共 11 passed。
- 受影响主题：`test_api_contract_idempotency / test_task_scheduler_boundaries / catchup / dirty / duplicate / test_tasks / test_notify / test_api / test_p14 / test_settings_global / test_e2e_contracts` → 158 passed, 5 xfailed；修复 cache=False 交接窗口回归后 `test_task_dry_run::test_write_records_are_idempotent_per_account_day_and_target` + 幂等主题 98 passed。
- 全量：`python -m pytest tests -q` → `2546 passed, 5 xfailed, 1 failed`，唯一失败为已知环境项 `test_deploy_template::test_install_script_syntax_and_wiring`（WSL bash 不认 Windows 路径）；沙箱项 `test_autostart::test_windows_registry_run_entry_toggle` 本轮通过。

