# 多进程与跨实例一致性 · 设计稿（2026-12-25）

范围：3 个条目——(1) 动作幂等键跨实例持久化；(2) 多进程/多实例调度防重；(3) 测试隔离重置进程级节流状态。
约束：只改 `backend/app/api/actions.py`（幂等部分）、`backend/app/services/task_service.py`（调度服务）、`backend/tests/conftest.py`（只加一个 autouse fixture）、新增 `backend/tests/test_multiworker_consistency_*.py` 与 `docs/superpowers/{specs,plans}/2026-12-25-multiworker-consistency-*.md`；不动用户主库与其余模块。

## 已确认的现状与复现证据

- **幂等只在进程内**：`api/actions.py` 的 `_idem_results` / `_idem_inflight` 是模块级字典。面板重启或 uvicorn 多 worker 时，各进程各有一份；同一个 `request_id` 会在新进程里再次执行 `_execute`（重复扣积分 / 重复领取）。
- **调度无跨进程单例**：`main.py` 的 lifespan 在每个进程里执行 `scheduler.start() / reload() / catch_up()`；`task_service.Scheduler` 的 `_task_lock`、`_state_lock` 都是 `threading` 锁。两个进程（多 worker 或多实例指向同一数据目录）会各自挂同一批 cron 作业并同时触发 `run_task`，形成重复签到 / 重复扣积分。探针：两个 `Scheduler` 实例各自 `start() + reload()` 后同一次触发会跑两遍 `_run`。
- **测试顺序敏感**：`test_api.py` 末尾把 `checkins_api._expire_last` 留在当前时刻，随后 `test_notify.py::test_old_expire_fields_are_kept_in_expire_check_response` 调 `/api/credits/expire-check` 被 60 秒节流挡成 429（已在本工作树复现：`KeyError: 'message'`）。

## 方案选择

### 条目 1：SQLite 持久化（而不是磁盘 JSON 文件）

项目所有状态数据（账号、任务、流水、设置、审计）都在同一个 SQLite 库 `config.DB_PATH`，并用 `BEGIN IMMEDIATE` 在进程间串行化写事务。幂等记录是业务状态，落在同一个库里：
- 与现有存储口径一致，备份 / 多用户 owner 语义可延续；
- 不需要新增磁盘文件格式、原子写与清理逻辑；
- 直接用现有的 `db.tx()` 事务作为跨进程互斥与原子写工具（不自己造轮子）。

表结构（首次使用时惰性 `CREATE TABLE IF NOT EXISTS`，不改 `db.py` 的 SCHEMA，因为本批范围限定不改 `db.py`）：

```sql
CREATE TABLE IF NOT EXISTS action_idempotency (
    owner_id INTEGER NOT NULL DEFAULT 0,
    scope TEXT NOT NULL,              -- request_id / rapid
    idem_key TEXT NOT NULL,           -- 原始 key（含账号、动作、参数摘要）的规范化 SHA-256
    status TEXT NOT NULL,             -- running / done
    result_json TEXT NOT NULL DEFAULT '',
    expires_at REAL NOT NULL,         -- epoch 秒：done=结果 TTL 到期；running=租约到期
    updated_at REAL NOT NULL,
    PRIMARY KEY (owner_id, scope, idem_key)
)
```

语义：
- TTL 保持原值：`request_id` 300 秒、带选项的 rapid 去重 3 秒。过期行在下次 claim 时顺手删除，允许同 key 再执行。
- **owner 隔离**：`owner_id` 取当前请求作用域 `db.current_write_owner()`（缺省回落 `db.current_owner()`，single 模式恒为 0）；管理员 / 普通用户 / 不同用户不会互相命中。`idem_key` 仍包含 account_id 与 action（同 request_id 用于不同账号/动作不串）。
- **跨进程并发**：`_claim()` 在 `BEGIN IMMEDIATE` 事务里查行并插入 `status=running`（`expires_at = now + 120s` 租约）；
  - 后到者看到 `done` 且未过期 → 直接返回首次结果并标 `idempotent:true`；
  - 后到者看到 `running` 且租约未过期 → 轮询等待（50ms 间隔）直到 `done` / 行被删 / 租约过期；租约过期可接管（防前任进程崩溃卡死）；
  - 持有者执行完成：`cache=True` 时写 `done` + result_json + TTL；`cache=False` 时 `done` 行 `expires_at = now` 立即过期——新请求的 `_claim` 先删过期行再重跑，保持"无参动作顺序重提再执行一遍"的旧契约；正在轮询的并发等待者直接读 `done` 行拿结果（不看 `expires_at`），所以并发合并仍然成立；
  - 持有者抛异常：删除 running 行，等待者可接管重试。
- 响应标记保持：命中首次结果时返回 `{**result, "idempotent": True}`；首次结果原样返回（与改动前一致）。
- 结果落库前已经是 `redact_payload` 脱敏后的字典，不会再存凭据。
- 事务实现：`action_idempotency` 不在 `db.OWNED_TABLES` 里（本批不改 `db.py`），因此用一个小的 `_idem_tx()` 直接走 `db.conn()` 的 `BEGIN IMMEDIATE / commit / rollback`（与 `db.tx` 同一个串行化口径），SQL 全部显式带 `owner_id` 条件，multi 模式下不会被 db_scope 的 owner 重写误伤。
- `clear_idempotency()` 清空表（测试 / 数据重置用）；表不存在时安静跳过。

### 条目 2：调度器跨进程主实例选举（文件锁）

- 在 `config.DATA_DIR` 下用 `.scheduler-leader.lock` 做 OS 级排他文件锁（POSIX `fcntl.flock(LOCK_EX|LOCK_NB)`，Windows `msvcrt.locking(LK_NBLCK, 1)`），进程存活期间持有，进程退出由 OS 自动释放（不会因崩溃留下死锁）。
- 每个进程仍照常 `start()` / `reload()` 构建作业（面板 `jobs/now` 在任何 worker 上都能看到完整排期），但**触发入口** `_job` / `_retry_job` 与启动补跑 `catch_up` 先尝试成为主实例：拿不到锁说明别的实例已持有，跳过本次触发并记一条运行日志；主实例消失后，下一次触发由最先抢到锁的进程接管。
- `run_task` 再加一层**按任务跨进程执行锁**（`config.DATA_DIR/task-{id}.lock`）：即便两个进程各自手动/定时触发同一任务，拿不到跨进程锁的一方按 `TaskBusy` 跳过（和现有进程内 `_task_lock` 语义一致），不会同时跑两遍。
- 不动调度语义：不重复排队、跨午夜宽限补跑、脏 retry_at 跳过等既有行为保持不变。

### 条目 3：conftest 单个 autouse fixture

在 `backend/tests/conftest.py` 只新增一个 autouse fixture `_reset_process_level_throttle_state`：每个用例前后把 `checkins_api._expire_last` 归 0，并调用 `actions.clear_idempotency()` 清掉持久化幂等记录（避免上一个用例的 request_id 污染下一个）。不改既有测试文件任何断言；`test_api.py` 里原有的手动重置保留不动。

## 风险与边界

- 惰性建表用按 `config.DB_PATH` 缓存标记，测试切换库路径会重新建表。
- `action_idempotency` 不在 `db.TABLES` 里，`reset_data()` 不清它；由 conftest 的 autouse fixture 负责清空，生产上加 TTL 清理与按 key 覆盖。
- 多 worker 下维护类常驻作业（日报 / 备份 / 巡视）不在本批"调度任务防重"范围内，仍由各进程调度器挂着；日报有当日去重，备份写文件名带时间戳。本条只承诺任务执行（签到 / 积分动作）不跨进程重复执行。
- 真实多进程验证用子进程 TestClient + 同一 `.testdata` 库完成；不使用真实账号、不连外网。
