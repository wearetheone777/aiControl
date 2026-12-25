# 审计字段补齐 + doctor 可执行下一步（2026-12-26 批）设计

范围：三个条目，全部只动 `backend/app/services/doctor.py`、`backend/app/cli.py`、
`backend/app/db.py`、`backend/app/services/multi_switch_preflight.py`、`docs/MULTI-SWITCH-RUNBOOK.md`
与新增测试。不碰 SCHEMA、不改任何写入 / 合并逻辑、不跑 `--apply`、不动线上库。

背景约束（上一批已落地，本批不重做）：
`backfill-legacy` / `assign-owner` 的四值退出码契约（0/1/2/3，文案在 `cli.EXIT_CODES_HELP`，
同时喂 `--help` 与 runbook 第 10 节），`--json` 已带 `exit_code`；`merged` 已拆出
`same_batch_dup` / `same_batch_dup_ids` 两个子集字段（`merged` 语义与数字不变）。

## 条目 1：审计 detail 补齐（纯加法）

### 现状
`legacy_ledger_backfill` / `legacy_checkin_backfill` 的 detail 里只有 `backfilled` / `merged` /
`merged_ids` / 各类跳过计数；`account_owner_assign` 的 detail 里只有逐表 `changed` / `total` /
`already` / `conflicts`。读审计的人看不到「合并里有多少是同批互并」，也看不到这次调用自己判定的退出码
——只能回头去翻 CLI 输出，或者自己重算一遍。

### 设计
1. 三个成功审计（`legacy_ledger_backfill` / `legacy_checkin_backfill` / `account_owner_assign`）
   的 detail 各加三个键：
   - `same_batch_dup`（整数）：本步 / 本次里「同批互并」的行数，是 `merged` 的子集；
   - `same_batch_dup_ids`（数组）：这些 0 号行的 id；
   - `exit_code`（整数）：**按这一次调用自己的结果**算出的退出码（与 `cli.EXIT_*` 同一套码）。
   `account_owner_assign` 不做合并（只改 owner_id、不删行），所以这两个字段对它恒为 `0` / `[]`；
   加它的理由只有一个：**同一套读取方不必按 action 分支**。
2. 两条失败审计（`legacy_*_backfill_failed` / `account_owner_assign_failed`）同样加这三个键：
   计数恒 0，`exit_code` 恒 `3`（整批失败）。这样「审计里写没写 3」直接对应「这批是不是回滚了」。
3. **既有字段一个不改**：字段名、类型、取值口径、写入时机全部保持原样。测试反向锁住
   「旧键仍存在且值不变」（对同一份结果逐键比对，而不是只断言新键）。
4. 退出码单一事实源：把四个码值与两个纯函数移到 `db`（`db.EXIT_*` / `db.backfill_exit_code` /
   `db.owner_assign_exit_code`），`cli` 改为引用 `db` 的常量与函数（`cli.EXIT_OK` 等名字保留，
   值与 `EXIT_CODES_HELP` 不变）。理由：审计在 `db` 里写，若 `cli` 再手抄一份判定就是两处漂移
   （上一批已经把「常量手抄副本漂移」列为待登记风险）。
5. 语义边界（必须写进 runbook）：审计里的 `exit_code` 是**这一步 / 这个账号**的码；
   `backfill-legacy --step all` 与多账号 `assign-owner` 的命令级退出码取各步最严重值
   （3 > 2 > 1 > 0）。所以单步审计里写 0、整条命令返回 1 是正常且可解释的。

## 条目 2：doctor 给出可执行的下一步

### 现状
`_migration` 能报「现在可被回填收掉 N 行」「账号仍无主 M 行现在收不掉」，但只会给
`<id>` / `<user_id>` 这种占位符，而且把「四张回填表」的 N 也说成「跑 backfill-legacy 看清逐表明细」
——runbook 9.3 明确写着 `backfill-legacy` **看不到**那四张表（它们由启动时 `migrate()` 收）。
结果是：读完还得自己想「到底敲哪条、填哪个 id、跑完算不算成功」。

### 设计
1. `doctor.run()` 追加两个**纯加法**的顶层键（不改 `checks` 里任何一条）：
   - `next_steps`: 有序数组，元素 `{key, title, command, expect_exit_code, expect, note}`；
   - `next_steps_note`: 一句话说明「这些命令 doctor 一条都没执行」以及为什么只给 dry-run。
2. 生成规则（按「先做哪条才有效」排序，最多 4 条）：
   | 触发条件（当前库真实状态） | command | 预期退出码 | 跑完应看到 |
   |---|---|---|---|
   | 有 owner_id=0 的非回收站账号，且有启用的管理员 | `python -m app.cli assign-owner --account <真实 id>… --owner <真实管理员 id>` | 0（某账号歧义/不存在时为 1） | 逐表「将改 X 行」、accounts 显示 `owner 0 → <id>`；一行都不写 |
   | 同上但没有可用管理员 | 空（不是命令） | 无 | 先建管理员：`AUTH_MODE=multi` 启动完成首次初始化，再重跑 doctor |
   | `point_ledgers` / `checkin_records` 有可收行 | `python -m app.cli backfill-legacy`（默认 dry-run） | 有 `no_owner`/`no_account` → 1，否则 0 | 两张表各自「可转移 X / 合并 Y」、无天然键跳过数不变 |
   | 四张回填表有可收行，或存在不在回填范围的 0 号行 | `python -m app.cli preflight-multi` | 0（库文件不存在时 2） | 第三节 / 第五节分解；四表那批由启动时 `migrate()` 收 |
   | 什么都不剩 | 空数组 | — | — |
   四表与「不在回填范围」合并成一条 `preflight-multi`，避免同一命令给两遍。
3. 硬要求：
   - **只读**：所有数字来自既有的只读查询（`_migration` 已算出的那份），新增的只有一条
     `SELECT id, alias, status FROM accounts WHERE owner_id = 0` 与一条 users 查询；
     不写库、不写审计、不建库、不改 AUTH_MODE，也不执行任何一条建议命令。
   - **真实 id**：`--account` / `--owner` 只用库里查到的 id；查不到就说「先建管理员」，绝不填占位符。
   - **不给 `--apply`**：所有 command 都是 dry-run 形态（`assign-owner` / `backfill-legacy` 默认即 dry-run）。
     真执行按 runbook 第 5 节人工走；`next_steps_note` 与每条 `note` 里都写明。
   - 参数按库状态**收敛**：账号超过 5 个时只列前 5 个并注明「其余再加 `--account`」，避免超长命令行。
4. CLI 文本模式打印这段（`python -m app.cli doctor` 直接可读可复制）；`--json` / `/api/doctor` /
   诊断包里的 `doctor.json` 自动带上结构化字段（都是新增键，旧读取方不受影响）。
5. 顺手修掉「四表也让你跑 backfill-legacy」的错话：`_migration` 的 message 仍保留既有子串
   （测试锁着），但把四表那部分改指向 `preflight-multi` 第三节 + 启动时 `migrate()`。

## 条目 3：doctor「今日签到」分母/分子口径错（只修这一处）

`_tasks` 里 `done` 是 `COUNT(DISTINCT account_id) FROM checkin_records WHERE checkin_date=今天 …`，
完全不管账号状态；`active` 却是 `accounts.status='active'`。软删除（回收站）账号当天签过到，
分子就会大于分母，doctor 打出「12/10 个活跃账号今天已有结论」这种自相矛盾的读数，也会把
「已删除账号的历史结论」算成今天的覆盖率。

修法：`done` 只统计 `account_id IN (SELECT id FROM accounts WHERE status='active')` 的记录
（用 IN 子查询而不是 JOIN：单外表，作用域改写不会因为多表列名歧义出问题），并补回归测试
（一个活跃 + 一个回收站账号当天各一条 `ok`，断言读数是 `1/1` 且不是 `2/1`）。

**查证但不成立**（本批记录、不改）：
- `preflight._backfill` 对缺 `owner_id` 列的老表会抛 `sqlite3.OperationalError`——需要 P11 之前、
  从未跑过 `migrate()` 的库才会命中，属于构造出来的形态，不作条目。
- `cmd_assign_owner` 的 `missing_db` 只在「判存在之后库文件被删」的 TOCTOU 窗口里出现，
  无法在正常路径复现；本批只让 `db.*_exit_code` 认这个码（顺带收口），不单列条目。
- `db.optional_backfill_pending()` 的 `conflicts` 与 `run_optional_backfill` 的
  `merged` 逐例比对（twin 命中 / 同批同键 / 三条同键）均相等，无漏计。

## 测试计划
1. `backend/tests/test_audit_detail_additive.py`：新键存在且取值正确；旧键逐键不变；
   失败审计带 `exit_code=3`；有 `no_owner` 时成功审计写 `exit_code=1`；`assign-owner` 恒 0。
2. `backend/tests/test_doctor_next_steps.py`：结构稳定（缺库/空库也有该键）；真实 id 填充；
   无管理员时说「先建管理员」；预期退出码随 `no_owner` 变化；四表指向 `preflight-multi` 而不是
   `backfill-legacy`；任何 command 都不含 `--apply`；生成过程零写入（审计行数/数据目录文件数不变）；
   CLI 文本模式打印；无待办时为空数组。
3. `backend/tests/test_doctor_today_active_only.py`：条目 3 的回归。
4. 既有断言改动（单列）：`test_cli_exit_codes_and_counts.py::test_same_batch_dup_is_split_from_owner_merge`
   里 `"same_batch_dup" not in detail` 这条**锁的是本批要改的旧口径**，改为断言新键（并在新文件里
   补旧键不变的反向锁）。

## 不做
- 不改 `_backfill_owner_rows` / `assign_account_owner` / `_optional_backfill_rows` 的写入与合并逻辑；
- 不改 `EXIT_CODES_HELP` 的四值口径（只补「审计里也写」这一层说明）；
- 不登记 F 号；不改 SCHEMA、版本号、CI、依赖、前端。
