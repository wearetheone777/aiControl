# 单模式 → 多用户切换预检 + 剩余 owned 表归属口径（设计）

日期：2026-12-25　分支：`feat/multi-switch-preflight-20251225`（基于 dev `77484ad`）
状态：待实现（本文件是 brainstorming 的结论，实施计划见 `docs/superpowers/plans/2026-12-25-multi-switch-preflight-plan.md`）

## 1. 问题与真实数据（只读盘点，真库副本实测）

线上库 `AUTH_MODE=single`、`users` 表 0 行、34 个账号 `owner_id` 全为 0。逐表统计 `owner_id = 0`：

| 表 | 行数 | owner_id=0 | account_id 孤儿 |
|---|---:|---:|---:|
| accounts | 34 | 34 | — |
| point_expiries | 233 | 233 | 0 |
| balance_samples | 226 | 226 | 0 |
| point_ledgers | 137 | 137 | 0 |
| checkin_records | 98 | 98 | 0 |
| balance_snapshots | 96 | 96 | 0 |
| action_records | 71 | 71 | 0 |
| task_runs | 41 | 41 | — |
| notifications | 25 | 25 | 账号列可为空，未见孤儿 |
| xhx_task_records | 24 | 24 | 0 |
| qwen_task_records | 20 | 20 | 0 |
| account_profiles | 6 | 6 | 0 |
| lottery_records | 5 | 5 | 0 |
| tasks | 3 | 3 | — |
| qoder_rotations | 2 | 2 | 0 |
| settings | 1 | 1 | — |

合计 **1022 行** `owner_id = 0`（其中四张「已回填表」561 行；其余 461 行分布在另外 11 张归属表）。

关键事实（决定切换语义的只有两条）：

1. **`services/auth.py::initialize()` 是唯一会把存量 0 号行收走的地方**：创建首位管理员后，
   对 `db.OWNED_TABLES` 里每张有 `owner_id` 列的表执行 `UPDATE ... SET owner_id = 新管理员 id WHERE owner_id = 0`
   （`settings` 只搬非全局键）。所以「切 multi 后谁都看不见」只对普通用户成立，管理员（`owner=None` 读全部）
   一直看得见，而首位管理员创建那一刻，**全部 1022 行都会变成他的**。
2. **这个回填只在「库里还没有任何用户」时能发生**：`initialize()` 先查 `SELECT 1 FROM users LIMIT 1`，
   非空直接 409。若 `users` 非空而账号仍是 0 号（试过一次 multi 又退回 single、或先注册了普通用户再初始化别人），
   0 号账号与子表行**永久无主**：普通用户按自己的 owner 过滤看不到，`require_owner_scope` 对 owner 0 直接 403，
   只有管理员能看/能操作。

## 2. 条目 1：预检形态选择

候选两种（任务书要求二选一）：

- doctor 的一个检查项：结构现成，但只能输出单行 message + hint，装不下「34 个账号归谁 / 逐表孤儿 / 必做步骤」；
- **CLI 子命令 `python -m app.cli preflight-multi [--json]`：选这个。** 报告是多段式（账号、逐表、步骤、风险），
  而且可以强制**不跑 `init_db()`**——现有 `cli.main()` 无条件 `db.init_db()`，那会跑 `migrate()`（写库、
  可能触发回填），与「纯读」要求冲突。

只读保证（三层）：

1. CLI 分派对 `preflight-multi` **跳过 `db.init_db()`**；
2. 模块自己用 `sqlite3.connect("file:...?mode=ro", uri=True)` 打开 `config.DB_PATH`（实测运行中的 WAL 库可读）；
3. 只发 `SELECT` / `PRAGMA table_info`，不写 `migration-state.json`、不写审计。

报告必须回答的四个问题：切 multi 后 34 个账号归谁、561 行（以及另外 461 行）会变成什么、
哪些表还有孤儿行、切换前必须先做哪几步。

## 3. 条目 2：notifications / point_ledgers / checkin_records 的归属口径

### 3.1 新写入（逐表只读核实 + 测试锁定）

写入点穷举（`INSERT INTO` 全仓 grep 只有这几处）：

- `notifications`：`services/notifier.py::_insert`（唯一写入点），调用者是 `_record` 与 `_emit_one`，
  两者都在 `db.tx()` 里；归属由 `notifier._write_owners()` 决定：带 `account_id` → 账号属主；
  有作用域 → 当前写入 owner；都没有（multi 后台线程）→ 按 `users` 逐 owner 扇出。
- `point_ledgers`：`checkin_service._LEDGER_SQL`（`run_checkin` / `sync_claim_record`）、
  `qwen_tasks._LEDGER_SQL`、`runner._LEDGER_SQL`，三处的调用方都套了 `cs.account_write_scope(...)`。
- `checkin_records`：`checkin_service._write_record`（`db.insert`）与 `_sync_claim_record_locked`（原生 INSERT），
  调用方同样在 `account_write_scope` / 用户请求作用域内。

结论：三条链路的新写入**已按账号属主归属**（`account_write_scope` 把 owner 设成账号 owner，db_scope 给
原生 INSERT 补 `owner_id`；管理员请求走 `_write_owner_insert` 补管理员）。本批不新增修复，只补**聚合锁死**：
在一次 multi 会话里跑完三条主写路径后，断言三张表**没有 owner_id = 0 的新行**。

### 3.2 存量 0 号行要不要回填

- **checkin_records / point_ledgers：要，但不属于本批、也不该塞进 `_backfill_owner_rows` 的合并规则。**
  理由：这两张表是「用户能不能看到自己历史」与「余额链起点」的依据——`last_known_points()` 取
  `point_ledgers` 最后一条 `balance_after` 作为本地基准，若历史流水无主（用户看不到），
  切 multi 后第一次记账会拿空基准写 `adjust`，把差额记成「凭空增减」。checkin_records 有天然键
  `(account_id, checkin_date)`，合并键明确；point_ledgers 的 `ref_id` 非空行可作为天然键，但
  `ref_id = ''` 的行没有任何可靠天然键（`ts+change+balance_after+reason` 也可能重复），合并会真的丢一条流水。
  因此：**只搬不同天然键、不合并**（`UPDATE owner_id`）不好判定；要做必须写成显式、可开关的独立步骤，
  先只处理 `ref_id != ''` 的行，`ref_id = ''` 的单独列出人工复核。本批不动。
- **notifications：不要回填，也不要合并。** 理由：`notifications` 里既有账号告警，也有日报 / 测试 /
  系统广播，多用户下**每条消息每个 owner 各一行**（`_emit_one` 扇出）。把 0 号行塞给某个用户，
  等于把「系统日志」当成「某人的通知」，还会让该用户在「通知记录」里看到别人的账号事件。
  single 模式下 0 就是唯一合法归属，切 multi 后这批行只在管理员视图里出现（`owner=None` 读全部），
  这恰好是正确的处置；要留档可以在切换前导出通知记录。

### 3.3 为什么不改 `_backfill_owner_rows` 的合并规则

它的合并语义按四张表的天然键写死（`_backfill_twin` / `_merge_backfill_row`），并且已经在 dev 上带着
审计与幂等保证。扩表就要为每张新表重新定义天然键与「保留哪一份」，属独立决策；
任务书也明确要求「扩表要写成显式的、可开关的独立步骤」。

## 4. 条目 3：稳健性缺陷（一处）

**缺陷：`doctor` 的「数据迁移」项把一个四表子集的计数说成全库计数。**
`db.legacy_backfill_pending()` 只统计 `_BACKFILL_TABLES`（point_expiries / balance_snapshots /
balance_samples / account_profiles），doctor 却把它写成「库里仍有 {total} 行 owner_id=0 待归属」。
真库副本实测：这句话说 561 行，实际全库归属表 1022 行（另 461 行在 notifications / point_ledgers /
checkin_records / action_records / task_runs / xhx / qwen / lottery_records / qoder_rotations / tasks / settings / accounts）。
后果有两面：① 运维按 561 估工作量，漏掉 43% 的 0 号行；② 四张回填表清空后该项会变成 **ok
「没有待归属的存量行」**，而库里仍有 461 行 0 号——**误判成「已经收口」**。

修法：新增只读 `db.owner_zero_census()`（全部 `OWNED_TABLES` 里 `owner_id = 0` 的行数），
doctor 的 message 同时给出「四张回填表 + 其余归属表」两个数，并且只要全库还有 0 号行就保持 `warn`；
hint 补上「`initialize()` 只在首位管理员创建那一刻把 0 号行归给该管理员」。不改 `legacy_backfill_pending()`
的既有口径（既有测试与 doctor 的分解说明都依赖它），也不动任何写路径。

## 5. 不做的事

- 不动 `_backfill_owner_rows` / `owner_scope` / `write_owner` / SCHEMA / `AUTH_MODE`；
- 不写库、不迁移数据、不改 8123 进程；
- 不登记 F 编号（交给主控）。
