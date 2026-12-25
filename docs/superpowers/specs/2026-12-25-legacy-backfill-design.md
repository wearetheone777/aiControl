# 存量无主行迁移回填设计：point_expiries / balance_snapshots / balance_samples / account_profiles

> 日期：2026-12-25　分支：`feat/legacy-backfill-20251225`（基于 `dev` HEAD `e725477`）
> 范围：`backend/app/db.py`（**只在 `migrate()` 末尾追加回填**，不动 SCHEMA、不动 `owner_scope` / `write_owner` / `_write_owner_insert` 的实现）；
> 新增测试 `backend/tests/test_legacy_backfill_*.py`。不碰 `db_scope.py`、`services/**`、`gateway/**`、`frontend/**`、`api/**`、`adapters/**`。
> 不登记新 F 编号（按批次口径只在汇报里给待登记清单）。

## 1. 背景与范围

前两批只堵住了**新写入**：签到千问归属收口批（`f7666a9`）与积分同步种子归属收口批（`a9e45f5`）之后，
新增行的归属跟随账号属主，守门断言 `orphan_total() == 0` 成立、写入量零放大。
但**存量没迁移**：`point_expiries`、`balance_snapshots`、`balance_samples`、`account_profiles` 里此前写进去的
`owner_id = 0` 行还在原处。

本批只做三件事：

1. 用测试把「0 号行 + 属主行并存」的症状复现并锁成证据；
2. 在 `migrate()` 里把这些存量行按 `account_id` 反查 `accounts.owner_id` 归给账号属主（含同键合并、幂等、审计、跳过条件）；
3. 迁移后跑守门口径 `orphan_total() == 0`，并验证「有过 0 号历史的库」用户能读到自己那份、且没有重复行。

**不在本批范围**：其余 owned 表的存量无主行（`notifications`、`gateway_keys` 已在其他批处理或待登记）、
`accounts` 自身无主的语义、把 `owner_id` 加进这些表的唯一键、面板上的「无主行」提示文案。

## 2. 只读复现证据

### 2.1 四张表并存时的真实症状（`backend/tests/test_legacy_backfill_repro.py`，3 passed）

环境：`AUTH_MODE=multi`，属主 `owner_id = 7` 的账号一条；每张表各插一条 `owner_id = 0` 的存量行 + 一条属主行
（真实历史形态：到期日不同、余额日不同、采样桶不同、客户端不同）。构造完**不调用** `migrate()` 直接读，得到：

| 观测 | 结果 |
| --- | --- |
| owner 分布（四张表） | 每张表都是 `{0: 1, 7: 1}`，总量 8 行 |
| 用户视角 `checkin_service.expiry_list()` | 只有 `[(60, '新包')]`，到期合计 **60**（真实 160，0 号那条 100 分读不到） |
| 用户视角 `balance_snapshots`（按 account_id 查） | 只有今天一条，昨天的 500 分水位**看不见** |
| 用户视角 `credit_service.balance_history(days=2)` | 只有 `T11:00:00` 一个点，`T10:00:00` 那个采样丢掉 |
| 用户视角 `account_profiles` | 只有 `xhx`，`wb` 客户端绑定丢（`switcher/sync.py` 的 `bindings()` 同样读不到） |
| 后台 / 调度线程（无作用域，`current_owner() is None`） | `expiry_list()` 返回 **2 条、合计 160** —— 同一账号同一到期口径出现两份 |

一句话：**0 号那份用户读不到，后台 / 无作用域口径又把两份都算进去**，所以「用户面板 60、后台合计 160」这种
对不上的账是必然结果，不是偶然的脏数据。

### 2.2 唯一键口径（探针 `tmp_probe_backfill_schema.py`，已删除）

`PRAGMA index_list` 实测：

```
point_expiries     ix_point_expiries_ref        unique=1 partial=1 ['account_id','ref_id']
balance_snapshots  sqlite_autoindex_...          unique=1          ['account_id','day']
                   ix_balance_snapshots_day      unique=0          ['day']
balance_samples    sqlite_autoindex_...          unique=1          ['account_id','bucket']
                   ix_balance_samples_acc_ts     unique=0          ['account_id','ts']
account_profiles   sqlite_autoindex_...          unique=1          ['account_id','client_key']
```

同天然键并存实测：`balance_snapshots`、`account_profiles` 在同一 `(account_id, day)` / `(account_id, client_key)`
上插第二条直接 `UNIQUE constraint failed`。

**结论 1**：四张表现有唯一键**都不含 `owner_id`**，只改 `owner_id` 的 `UPDATE` 在当前 SCHEMA 上不会撞键。
**结论 2**：所以「撞键」不会来自现值 DDL，而是来自两种真实存在的库形态：

- **老库 / 手工改过的库**把唯一键写成含 `owner_id`（或干脆没有唯一键），于是同一天然键可以先有 0 号行、后有属主行；
- **`point_expiries` 的 `ref_id = ''` 行不受部分唯一索引管**（`WHERE ref_id != ''`），旧版本写下的空 ref 行与新版属主行完全可以在同账号、
  同到期日、同分数上并存 —— 回填后用户就会看到同一天两条同分到期，合计翻倍。

这就是本批必须做「同键合并」而不是裸 `UPDATE` 的原因：不是防现值报错，而是防回填**造出重复计**。

## 3. 候选口径与取舍

### 方案 A：裸 UPDATE（`UPDATE <t> SET owner_id = (SELECT owner_id FROM accounts WHERE id = account_id) WHERE owner_id = 0`）

最省事，一行 SQL 一张表。**否决**：① 无法处理同键并存，回填后重复行留着，等于把「用户看不到」换成「用户看到两份」；
② 撞键时会整批失败（`IntegrityError`），迁移把启动链搞挂；③ 没有跳过条件，账号已删 / 账号仍无主的行会被瞎猜着改写。

### 方案 B：先删 0 号行再重建（DELETE 后按属主 INSERT）

**否决**：违反「不能丢数据」——`notified_flags`、`status`、`files`、`created_at` 这些列只有 0 号行上有；
而且删了再插会换 `id`，`point_expiries` 的幂等键、外键引用都会失联。

### 方案 C（采用）：逐行「找同键属主行 → 有则合并、无则转移」，单事务 + 审计 + 跳过条件

- 保留属主行当基底（`id` / `owner_id` 不变，用户已经能看到它）；把 0 号行里属主行缺的 / 更新的信息合并进去，再删 0 号行；
- 被删行的 `id` 与关键字段写进审计日志，回退可依据日志里的 id 复算；
- 每张表一个事务，一张表出异常不影响其余表；异常整表回滚（不丢数据）并记一条失败审计。

## 4. 设计细节

### 4.1 同键判定（每表一条天然键，显式写死，不做 DDL 反射）

| 表 | 同键 | 说明 |
| --- | --- | --- |
| `point_expiries` | `ref_id != ''`：`(account_id, ref_id)`；`ref_id == ''`：`(account_id, expire_at, points)` | 非空 ref 是幂等键（`pkg:` / `wbpkg:` / `rule:`）；空 ref 是旧版本行，同账号同到期日同分数才视为同一笔 |
| `balance_snapshots` | `(account_id, day)` | 与 `UNIQUE (account_id, day)` 一致 |
| `balance_samples` | `(account_id, bucket)` | 与 `UNIQUE (account_id, bucket)` 一致 |
| `account_profiles` | `(account_id, client_key)` | 与 `UNIQUE (account_id, client_key)` 一致 |

**为什么不反射 DDL**：探针已证明现值 DDL 不含 `owner_id`，反射出来对「老库形态」反而失效；显式写死天然键既能覆盖现值，
也能覆盖老库（老库没有唯一约束时同样按天然键找同键行），并且和面板 / 写路径的口径一一对得上。

### 4.2 合并规则（保留有效值 / 较新者，不丢信息）

- `point_expiries`：
  - `notified_flags` 取两边 JSON 对象的**并集**（`true` 优先）——已经提醒过的不再重发；
  - `status` 取**更靠后**的一个：`pending < notified < expired`（`checkin_service.check_expiries` 的实际流转），
    避免把已提醒 / 已过期的行退回 `pending` 再发一遍；
  - `points`：属主行 `> 0` 就用属主行（它是当前写路径在更新的那份），否则用 0 号行的；
  - `label`：属主行为空则用 0 号行的；`source` / `expire_at` / `ref_id` 不动（天然键已一致）。
- `balance_snapshots` / `balance_samples`：`ts` **较新者胜**（空值按最早算），胜出方提供 `balance` / `source` / `ts`；
  完全相等时保留属主行（确定性：同一输入永远同一结果）。
- `account_profiles`：`updated_at` **较新者胜**，胜出方一起提供 `uid` / `snapshot_dir` / `files` / `updated_at`；
  `created_at` 取两者中较早的非空值（绑定首次建立时间不该被推后）。

不同键的 0 号行一律**只转移归属，不合并、不删除**：它们是账号历史的不同日期 / 桶 / 客户端，都是用户该看到的那份。

**空 ref 且分数不同的到期行**：不合并，两条都转属主。理由：逐包积分允许同账号同日多笔不同分数，没有「哪条过时」的证据，
宁可让用户看到两条可分辨的分数，也不静默删掉一笔可能的真实积分。这类行会出现在审计 `detail` 里供人工复核。

### 4.3 跳过条件（不猜）

| 条件 | 处理 |
| --- | --- |
| `accounts` 里查不到该 `account_id` | 不动，计入 `no_account`（+ id 列表）写进审计 —— 账号已删的孤儿行归属无可判定 |
| 账号存在但 `accounts.owner_id == 0`（账号自己还是无主） | 不动，计入 `no_owner`（+ id 列表）写进审计 —— 不能把行归给「0」冒充已收口 |
| 当前正处于 owner 作用域（`_scope_active()`） | 整批跳过：`tx()` 的连接代理会给 `UPDATE` 补 `owner_id` 条件，可能静默改 0 行（与 `gateway_keys` 迁移同一守卫口径） |
| 表不存在 | 跳过该表（`tables` 集合判定，老库可能还没建表） |

### 4.4 幂等

回填完成后，这四张表里已不存在「账号属主非 0 且行 owner_id = 0」的行 → 第二次 `migrate()` 候选集为空，
`applied` 不再追加、审计不再写新行、行 id 全部不变。测试 `test_backfill_is_idempotent` 锁这条。

### 4.5 审计

有实际改动时写**一条** `audit_logs`：`action = 'legacy_orphan_backfill'`，`username = 'system'`，`user_id = NULL`（无自然人触发），
`detail = {"tables": {表: {backfilled, merged, merged_ids, no_account, no_account_ids, no_owner, no_owner_ids}}, "auth_mode": …}`。
一个事务内的失败则写 `action = 'legacy_orphan_backfill_failed'` + `error` 与失败表名，整表已回滚（数据不动）。
`applied` 追加 `legacy_owner_backfill:<表>=<转移>+<合并>m` 便于 `doctor` 直接看到本次启动做了什么。

### 4.6 守门口径（不削弱）

沿用 `test_legacy_ownership_no_new_orphans.py` 的 `orphan_total()`：`OWNED_TABLES` 里 `owner_id = 0` 行数总和，
豁免仍是 `settings` / `custom_platforms` 两张合法全局表。本批不改口径、不改既有断言，只在新测试里复用同一算法并校验它。

## 5. 测试矩阵（新增 3 个文件）

| 文件 | 覆盖 |
| --- | --- |
| `test_legacy_backfill_repro.py` | 症状复现：owner 分布 1/1、用户视角读不到（到期 / 余额日 / 采样 / 绑定）、无作用域两份合计 160 |
| `test_legacy_backfill_migrate.py` | 回填转移、同键合并（空 ref 到期行）、老库含 owner 唯一键形态合并、跳过（账号不存在 / 账号仍无主）、owner 作用域内跳过、幂等、审计 |
| `test_legacy_backfill_guard.py` | 迁移后 `orphan_total() == 0`；用户视角读到自己那份且无重复行；既有四张表外的 owned 表不受影响 |

## 6. 风险与回退

- 风险：合并规则误判（把两笔真实积分当重复删掉）→ 只用「天然键完全一致」判重，空 ref 行还要求分数一致；被删行 id 全在审计里。
- 风险：迁移在启动链上耗时 → 候选集是 `owner_id = 0` 子集，四张表都有索引可用，行数有限；单事务短。
- 回退：审计 `detail` 里有被合并行的 id；`UPDATE … SET owner_id = 0 WHERE id IN (…)` 即可回退归属（被合并行需按 detail 重建）。
- 不影响：single 模式下账号属主都是 0 → 候选集为空，行为与迁移前完全一致。
