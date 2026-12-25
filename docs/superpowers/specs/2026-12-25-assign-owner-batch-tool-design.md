# 账号归属批量工具 + doctor 回填口径统一（2026-12-25）

## 背景

切 multi 前的既有链路是两段，中间少了一环：

1. `python -m app.cli preflight-multi`（只读）说明切 multi 后数据归谁、还差什么；
2. `python -m app.cli backfill-legacy [--apply]`（默认 dry-run）把 `point_ledgers`（仅 `ref_id != ''`）与
   `checkin_records` 的存量 0 号行按账号属主归位。

缺的是第 0 步：**账号自己的归属**。回填对每行的判定是「按 `account_id` 找账号，账号 `owner_id` 是多少就归多少；
账号 `owner_id = 0` 记 `no_owner` 并跳过」（`db._backfill_owner_rows` / `db._optional_backfill_rows` 同一口径）。
线上库 `users` 为空、34 个账号 `owner_id` 全为 0，所以现在跑回填是空转：能收 0 行。

而手工只改 `accounts.owner_id` 同样不行：**归属表里的行不会跟着走**。`OWNED_TABLES` 里有 12 张表带
`account_id`，它们各自存一份 `owner_id`；`owner_scope` 按表的 `owner_id` 过滤，账号改了而子表没改，
用户仍然看不到自己的历史（或将看到别人的）。

## 目标（三条）

1. `assign-owner`：把**一个账号在全部归属表里的行**一次性改到目标用户名下，默认 dry-run。
2. doctor 的迁移项说清「全库 0 号行里有多少现在就能被回填收掉、有多少因为账号未落定而收不掉」。
3. 修一处仍会误判 / 崩掉的真实问题：`multi_switch_preflight` 对脏 `owner_id` 的处理。

## 设计一：assign-owner

### 命令

```
python -m app.cli assign-owner --account <id|alias|别名前缀> [--account ...] --owner <user_id> [--include-deleted] [--apply] [--json]
```

- `--account` 可重复，便于一次给多个账号定同一归属；每个值先按整数 ID 解析，再按 `accounts.alias` 精确匹配，
  最后按别名前缀匹配（前缀命中多个即报歧义并列出候选，不猜）。
- `--owner` 必须是 `users` 表里存在的 id，且不能是 0（0 = 无主/全局，写 0 没有业务含义）。
- `--include-deleted`：默认跳过回收站账号（`status = 'deleted'`），带上才处理。
- `--apply` 才写库；不加是 dry-run，**一行不写、不写审计、不建库文件**。
- 与 `preflight-multi` / `backfill-legacy` 一致：`cli.main()` 对这个子命令**跳过 `db.init_db()`**
  （`init_db()` 是写入口，会跑 `migrate()` 与回填），库文件不存在时直接报错返回 2。

### 涉及的表（口径：`OWNED_TABLES` ∩ 有 `account_id` 列的实体表）

`accounts` 自身 + 12 张子表：
`checkin_records`、`point_ledgers`、`point_expiries`、`balance_snapshots`、`balance_samples`、
`action_records`、`lottery_records`、`gateway_usage`、`account_profiles`、`qwen_task_records`、
`xhx_task_records`、`qoder_rotations`。

**不在其中**（并在 dry-run 报告里明确列出原因）：

- `settings`、`custom_platforms`：全局 / 用户级配置表，行没有 `account_id`，跟账号无关；
- `notifications`：按用户扇出的通知（含系统广播与日报），没有 `account_id`，不是账号的附属行；
- `tasks` / `task_runs`：任务编排与执行记录，按用户而非账号归属；
- `proxies` / `gateway_model_rules`：设备级 / 规则级配置，没有 `account_id`；
- `gateway_keys` 的 `pool_scope` / `gateway_model_rules` 的 `accounts`：JSON 里存账号 id 数组，
  改归属会悄悄改变别人的 Key 可用池，属于配置决策而不是数据归属，本命令不动（报告里点名提示）。

表集合以常量写死并配守卫测试（每个名字必须同时满足：在 `OWNED_TABLES` 里、DDL 里有 `account_id`、
除 `accounts` 外都在库里存在），避免以后新增归属表时漏登记。

### 写入口径

- 单事务：`with db.tx() as t`，逐表 `UPDATE <table> SET owner_id = ? WHERE account_id = ? AND owner_id != ?`。
- 只改 `owner_id`：这些表的现值唯一键是 `(account_id, …)`、不含 `owner_id`（`qoder_rotations` 之外），
  所以改归属本身不会撞键，**不需要也不做合并**（合并规则属于 `migrate` 的回填，本批不改）。
- `qoder_rotations` 的唯一键含 `owner_id`（`UNIQUE (run_date, device_key, owner_id)`）：
  dry-run 就用 `EXISTS` 探同 `(run_date, device_key)` 在目标 owner 下是否已有行，
  有则记 `conflicts` 并**跳过这些行**（保留在 0 号），不拿整批事务去撞约束。
- 任一步抛 `sqlite3.Error`：整批回滚（一行不改），只写一条 `account_owner_assign_failed` 审计。

### 跳过与解释（dry-run 也要给结论）

| 情形 | `skipped` 值 | 说明 |
| --- | --- | --- |
| 库文件不存在 | `missing_db` | CLI 层直接报路径并返回 2，不建空库 |
| 账号解析不到 | `no_account` | 写明传入的原始值 |
| 别名前缀命中多个 | `ambiguous_account` | 列出候选 id / alias，不猜 |
| 账号在回收站且没带 `--include-deleted` | `deleted_account` | 提示加开关 |
| `users` 表为空 / 目标 user 不存在 | `no_user` | 先建用户再定归属 |
| `--owner 0` | `global_owner` | 0 是「无主」，不是可赋值的目标 |
| 处于 owner 作用域内 | `owner_scope` | 作用域连接会给 UPDATE 补 owner 条件，可能静默改 0 行 |
| 名字类全局表（settings 等） | 不参与 | 报告里 `excluded` 段落说明原因 |

### 幂等

候选集 = 「该账号在该表里 `owner_id != 目标 owner` 的行」。第二次跑同一个命令：全部为 0，
`changed = false`、不写审计、返回码 0。这在测试里锁定。

### 审计

成功：`account_owner_assign`，detail 含
`{"account_id", "alias", "from_owner", "to_owner", "auth_mode", "tables": {表: 行数}, "total", "already", "conflicts": {表: [id]}, "include_deleted"}`。
失败：`account_owner_assign_failed`，detail 含 `{"account_id", "to_owner", "error"}`。
dry-run 不写审计（与 `backfill-legacy` 一致）。

### 返回结构与展示

`db.assign_account_owner(...)` 返回固定键的 dict（无论 dry-run / apply / 跳过都同构）：

```json
{"apply": false, "skipped": "", "error": "", "changed": false,
 "account": {"id": 1, "alias": "…", "platform": "…", "status": "…", "owner_id": 0},
 "owner": {"id": 2, "username": "…"},
 "tables": {"accounts": {"candidates": 1, "changed": 1, "conflicts": 0}},
 "total_candidates": 13, "total_changed": 0, "already": 12,
 "conflicts": {}, "excluded": {"settings": "全局配置…"}, "audit_action": "account_owner_assign"}
```

CLI 文本输出逐表一行「表名 候选 N / 将改 N / 已是目标 N / 冲突跳过 N」，末尾给出
「下一步：… --apply」或「已写库，审计已写入」。

## 设计二：doctor 迁移项口径统一

新增两个**只读**函数（不改 `owner_zero_census()` / `_BACKFILL_TABLES` / 合并规则）：

- `db.legacy_backfill_collectable()`：在 `legacy_backfill_pending()` 基础上算「现在就能被 `migrate` 收掉」的行数
  = `total - no_account - no_owner`；
- `db.optional_backfill_pending()`：按 `_optional_backfill_rows` 的同一判定（`point_ledgers` 仅 `ref_id != ''`、
  `checkin_records` 按 `(account_id, checkin_date)`）只发 SELECT，逐表给
  `candidates / collectable / conflicts / skipped_no_ref / no_account / no_owner`。

doctor 的 `migration` 项在既有消息后追加一段「回填可收掉多少、为什么现在收不掉」：

- `可被回填收掉 X 行（四表 a + 可选 point_ledgers b / checkin_records c）`；
- 账号仍无主 `z` 行 → 明说「**先给账号定归属**（`assign-owner`），否则回填一律按 `no_owner` 跳过、等于空转」；
- 账号已删 `c` 行 → 明说回填永远跳过，只能手工处理。

等级判定：**只要还剩任何 0 号行就 warn**（含「四表已清零、可选表还有可回填行」这种必须 warn 的情形），
全部清零才 ok。这条在测试里锁定。

## 设计三：修 multi_switch_preflight 的脏 `owner_id` 崩溃

复现（工作树探针）：`accounts.owner_id` 存成文本 `'oops'`（手工改库 / 旧备份导入留下的非数字值，
该列没有外键与 CHECK，SQLite 整数亲和存不下就原样存文本），`preflight.report()` 在
`_accounts()` 的 `int(row["owner_id"] or 0)` 上抛 `ValueError`，**整份只读预检直接崩掉**；
同一份库上 `doctor.run()` 正常出报告（它走 db 层的 `_int_or` 与 SQL 计数）。

修法：预检内部统一改用容错取整（非数字当 0，构造不出 0 时按「未知」处理而不是崩），
覆盖 `_users` / `_accounts` / `_owned_tables` / `_backfill` / `_optional_backfill` 里所有
`int(row[...] or 0)`；`account_id` 脏值按「找不到账号」处理（与 db 回填的 `no_account` 同口径）。
只读保证不变：仍然只用 `mode=ro` 连接、只发 SELECT。

## YAGNI / 明确不做

- 不做「按平台 / 全库一键改归属」：批量语义容易造成大面积误归属，先只做显式账号清单。
- 不做回滚命令：审计里已记逐表行数与 `from_owner`，反向执行同一条命令即可（新目标 = 旧归属）。
- 不动 `auth.py` 的转移 / purge 表集合（已由 `OWNED_TABLES` 派生）。
- 不在线上库执行任何写操作：本批验证一律在工作树测试数据与库副本上进行。

## 测试计划（先红后绿）

孤儿测试文件（不与既有文件撞名）：`backend/tests/test_assign_owner_batch_tool.py`、
`backend/tests/test_doctor_backfill_collectable.py`、`backend/tests/test_preflight_dirty_owner.py`。

1. 先写测试并确认失败（`ImportError` / `AttributeError` / 断言不符）；
2. 再写实现，确认转绿；
3. 跑受影响主题 + 全量；全量只允许两项已知环境失败。
