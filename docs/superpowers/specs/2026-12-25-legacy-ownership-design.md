# 遗留归属收口设计：凭证巡视归属 + 历史网关 Key 归属为 0

> 日期：2026-12-25　分支：`feat/legacy-ownership-20251225`（基于 `dev` HEAD `250219e`）
> 范围：`backend/app/services/credential_service.py`、`backend/app/db.py`（仅 `migrate()` 追加 gateway_keys 归属迁移）、
> 新增测试 `backend/tests/test_legacy_ownership_*.py`。`app/gateway/**`、`frontend/**`、`services/auth.py` 一律不改。

## 1. 背景与要解决的问题

前面两批（`fddbbfc` 管理员归属审计续批、`cb5e334` 通知归属口径批）把签到 / 千问任务 / 通知三条链路的归属修好了，
留下两条明确未收口：

1. `credential_service.patrol` 在调度线程（无 owner 作用域）下写 `accounts`（以及失败达阈值时的 `notifications`），
   归属口径一直没定。
2. 历史 `gateway_keys` 里 `owner_id = 0` 的行在 multi 模式下怎么处理：目前只在网关入口做了 403 守卫，数据没动，
   管理员和用户都不知道那些 Key 为什么突然不能用。

第 3 条要求：给一条「multi 下不再产生新的无主行」的回归断言，把本批修过的路径圈住。

## 2. 只读复现证据

### 2.1 凭证巡视的写落在哪（探针 `tmp_probe_patrol_owner.py`，已删除）

环境：`AUTH_MODE=multi`，两个 owner（11 / 22）各放续期到期账号，模拟调度线程（不进入任何 `owner_scope`），
拦截 `db.update / db.insert / db.execute` 记录每条写 SQL 与当时的 `current_owner() / current_write_owner()`。

结果（逐条写 SQL，括号内是 `(owner, write_owner)`）：

```
('UPDATE', 'accounts', 'credential_issued_at,credential_ref,last_checkin_at', None, None)
('UPDATE', 'accounts', 'status',                                              None, None)
('UPDATE', 'accounts', 'renew_fail_count,renew_retry_at',                     None, None)
... （每个候选账号各 3 条同形状 UPDATE）
```

- `accounts.owner_id` 前后完全一致：`{1: 11, 2: 22, 3: 22}` → `{1: 11, 2: 22, 3: 22}`；
- 10 张高频 owned 表（accounts / action_records / notifications / task_runs / gateway_keys / gateway_usage /
  point_ledgers / checkin_records / point_expiries / balance_snapshots）的 `owner_id = 0` 行数前后都是 0；
- **patrol 全程没有任何 INSERT**：写只有 `UPDATE accounts SET <状态/凭据/退避字段> WHERE id = ?`，`owner_id` 从不出现在 SET 里。

告警分支（探针 `tmp_probe_patrol_notify.py`，已删除）：把两个账号的 `renew_fail_count` 预置成 2、让续期失败，
patrol 触发第 3 次失败通知：

```
{'id': 1, 'owner_id': 11, 'event': 'cred_patrol_failed', 'title': '凭据续期连续失败：甲账号', 'status': 'skipped'}
{'id': 2, 'owner_id': 22, 'event': 'cred_patrol_failed', 'title': '凭据续期连续失败：乙账号', 'status': 'skipped'}
```

通知归属跟着账号走（`cb5e334` 的 `notifier` 从 `accounts.owner_id` 派生 owner），无主行数仍为 0。

**结论：patrol 的写不改归属、不产生无主行，不存在「与账号属主错配」的写。本批不改代码，只补回归锁住这个事实。**
（`task_service` 是 `patrol()` 的唯一调用点，调度线程没有作用域属设计：巡视是设备级维护作业，与签到一致。）

### 2.2 multi 下 owner_id=0 的网关 Key 有什么表现（探针 `tmp_probe_gateway_orphan.py`，已删除）

环境：`AUTH_MODE=multi`；用户 1 = admin（owner 1）、用户 2 = bob（owner 2）；Key 1 无主、Key 3 归 bob。

| 场景 | 实测表现 |
| --- | --- |
| 管理员看面板（无作用域 / `owner_scope(None)`） | 三条全可见；但 `keys.public()` 的字段里**没有 owner 信息**（id/label/kind/hint/enabled/limits/expires），管理员看不出哪条无主 |
| 普通用户看面板（`owner_scope(2)`） | 只看到自己的 Key 3；无主 Key 不可见 |
| 网关调用（无作用域） | `verify()` 通过（hash 对、enabled=1），但 `server._owner_of()` 在 multi 下抛 `Refused(403, missing_owner)`：「网关 Key 缺少有效的用户归属，拒绝访问」 |
| 网关调用（普通用户作用域） | 连 `verify()` 都过不了：`db.one(... WHERE key_hash = ?)` 被重写成再带 `owner_id = 2` → `KeyAuthError(401)`「网关 Key 不存在」，比 403 更难查 |
| 备份导出（管理员） | 无主 Key 与正常 Key 一起导出（3 条），导出字段不含 `owner_id`；还原时按还原者归位 |
| `initialize()` 回填 | 只在库里**一个用户都没有**时把 `owner_id = 0` 回填给第一位管理员；已有用户的库再启动不会回填 → 这就是遗留的来源 |
| `migrate()` | 当前对 gateway_keys 归属没有任何处理（`applied == []`，迁移后无主 Key 依旧无主） |

一句话：**这些 Key 既没有属主也没有出路——面板看不出问题，调用一律 403，用户重试也永远好不了。**

## 3. 候选口径与取舍

### 条目 2：历史 `gateway_keys` 无主行

| 方案 | 做法 | 取舍 |
| --- | --- | --- |
| A（选用） | `migrate()` 在 multi 且存在启用管理员时，把 `owner_id = 0` 的 Key 归给 **id 最小的启用管理员**，同时写一条 `audit_logs` 迁移日志（含被迁移的 key id 列表与目标 owner），`applied` 追加 `gateway_keys.owner_adopt_admin:<n>` | 与既有 `initialize()`「老数据归第一位管理员」口径一致；Key 立刻恢复可用；只改 `owner_id`，`key_hash` 不动、行不丢；幂等；按日志里的 id 列表可精确回退 |
| B | 保留 `owner_id = 0`，面板显示「归属缺失，需重新分配」并给分配入口 | 不猜属主，但**本批做不了**：要改 `frontend/**`、`api/gateway.py`、`gateway/keys.py` 的 `public()`（全部在禁改清单里）；而且分配之前 Key 仍然 100% 403 不可用。列为待登记条目 |
| C | 迁移时把无主 Key `enabled = 0` 让人工重建 | 等于让用户丢配置（红线：不删用户数据），且没解决问题只隐藏了问题 |

选 A 的判据：`owner_id = 0` 本身不携带任何属主线索（`gateway_keys` 没有 created_by、没有账号外键），
而 multi 下它又必然不可用；这台设备的所有者就是管理员，归给启用管理员是唯一「既保留数据又恢复可用」的解释，
并且与 `initialize()` 对老数据的既有口径同构。可回退性由 audit 日志里的 id 列表保证。

**迁移规则（写进实现，逐条可测）**

1. 只处理 `gateway_keys`，`WHERE owner_id = 0`；`settings` / `custom_platforms` 的 `owner_id = 0` 是合法全局归属，不动。
2. 只在 `config.AUTH_MODE == "multi"` 时执行；single 模式 `owner_id = 0` 是唯一归属，逐字节不变。
3. 目标 owner = `SELECT id FROM users WHERE role = 'admin' AND disabled = 0 ORDER BY id LIMIT 1`；
   没有启用管理员（含「一个用户都没有」）就整段跳过，不写日志（把「无主 Key 塞给普通用户」变成越权）。
4. 只更新 `owner_id`：不碰 `key_hash` / `key_hint` / `enabled` / 任何限制字段，不删除任何行。
5. 幂等：迁移后该表 `owner_id = 0` 归零，下次调用直接 no-op，`applied` 不重复追加。
6. 可回退：`audit_logs` 记 `action = 'gateway_keys_owner_adopt_admin'`，`detail` 是
   `{"to_owner": N, "ids": [...], "count": n}`；回退即 `UPDATE gateway_keys SET owner_id = 0 WHERE id IN (...)`。
7. `owner_id` 指向不存在用户的孤儿行（如 99）不动：那是 `auth.transfer_owner_data / purge_owner_data` 的口径，本批不越界。
8. 若调用时正处于 owner 作用域内（`_scope_active()`），整段跳过：`tx()` 的连接代理会给 UPDATE 补 `owner_id = ?` 条件，
   可能静默改 0 行；启动路径没有作用域，实际不会触发，跳过比半途报错安全。

### 条目 1：patrol 归属

无错配 → 不改代码（证据见 2.1）。回归测试锁两件事：patrol 不改 `accounts.owner_id`、不产生 `owner_id = 0` 行。

### 条目 3：只读扫出的「仍会产生无主行」的路径清单

判据：原生 `INSERT INTO <owned 表>` 且列清单里**没有** `owner_id`，归属完全依赖 `db_scope.rewrite`——
只有在 multi + 有 owner 作用域时才补 owner，在调度线程 / 无作用域写入就落表默认值 0。

| # | 位置 | 表 | 说明 |
| --- | --- | --- | --- |
| 1 | `seed.py:129` | accounts | 启动播种账号，无作用域 |
| 2 | `seed.py:138` | tasks | 启动播种任务，无作用域 |
| 3 | `switcher/sync.py:418` | account_profiles | 快照绑定，取决于调用方作用域 |
| 4 | `services/credit_service.py:67` | balance_snapshots | 余额快照，调度线程无作用域 |
| 5 | `services/credit_service.py:88` | balance_samples | 余额采样，同上 |
| 6 | `services/credit_service.py:720` | point_expiries | 规则估算的过期包，同上 |
| 7 | `services/checkin_service.py:40` | point_ledgers | 流水，同上 |
| 8 | `services/checkin_service.py:469` | point_expiries | 同上 |
| 9 | `services/checkin_service.py:633` | checkin_records | 同上 |
| 10 | `services/checkin_service.py:789` | lottery_records | 同上 |
| 11 | `services/qwen_tasks.py:40` | point_ledgers | 同上 |
| 12 | `services/runner.py:63` | point_ledgers | 同上 |
| 13 | `services/notifier.py:179` | notifications | 由 `cb5e334` 显式按账号 / 用户派生 owner，实测不产生 0（本批只锁回归） |

合法全局行（`owner_id = 0` 是正式归属，不算无主）：`settings`（`_GLOBAL_SETTING_KEYS`、`gateway/config.py:276`、
`gateway/pool.py:77`、`services/host.py:141`、`services/growth_policy.py:108`、`auth.py:593`）、
`custom_platforms`（全局平台）、`lotteries`（已在 OWNED_TABLES 之外）。

本批**只**把「本批修过的路径」纳入硬断言（迁移回填、管理员作用域下 `keys.generate`、patrol 全链路），
第 1–12 条留给后续批次（多数属于禁改模块），清单写进测试文件头，避免下次重新扫。

### 条目 3 的断言口径

`orphan_total()` = 除豁免表（`settings` / `custom_platforms`）外，`OWNED_TABLES` 中 `owner_id = 0` 的行数总和。
回归断言：在 multi + 管理员 + 普通用户的环境里跑完本批修过的写路径，`orphan_total()` 前后相等（增量为 0），
且逐表核对 `accounts` / `notifications` / `gateway_keys` 无新增 0 行。

## 4. 组件与数据流

- `db.migrate()`：在既有迁移序列末尾追加一段「gateway_keys 归属回填」。读取 `users` 找启用管理员 → 在一个
  `tx()` 里 `UPDATE gateway_keys SET owner_id = ? WHERE owner_id = 0` + `INSERT INTO audit_logs(...)`。
  返回的 `applied` 追加 `gateway_keys.owner_adopt_admin:<n>`（只有真改了行才追加）。
- `credential_service.patrol()`：不改代码。
- 网关入口 `server._owner_of()`：不改。迁移后无主 Key 的 `owner_id > 0`，403 自然消失。

## 5. 错误处理

- 迁移里找不到管理员 / 无用户 / single 模式 → 静默跳过（不改数据、不写日志），下一次启动再判断。
- `users` 表不存在（极老库）→ 跳过（`PRAGMA table_info` 已有先例，直接查表名集合）。
- audit 写入与 UPDATE 同事务：写日志失败即整体回滚，不会出现「改了归属但查不到回退依据」。

## 6. 测试计划（TDD 先红后绿）

`backend/tests/test_legacy_ownership_patrol.py`
1. patrol 不改 `accounts.owner_id`（两个 owner 各一账号，成功 / 失败各一路）；
2. patrol 在 multi 无作用域下不产生任何 `owner_id = 0` 行（owned 表逐表）；
3. 连续第 3 次失败的通知 `owner_id` 等于账号 owner；
4. 用户作用域内跑 patrol 只处理该 owner 的账号。

`backend/tests/test_legacy_ownership_gateway_keys.py`
1. multi + 管理员：无主 Key 被归给管理员，`key_hash` 与行数不变；
2. 幂等：第二次 `migrate()` 不重复追加 applied、不改归属；
3. audit 日志含 `ids` 与 `to_owner`，按 ids 可复位回 0；
4. single 模式不动；
5. multi 无管理员不动；
6. multi 无用户不动；
7. 无主 Key 迁移前 403 `missing_owner`、迁移后 `_owner_of` 返回管理员；
8. 同一明文 Key 迁移后仍能 `verify` 成功（key_hash 未变的端到端证据）；
9. `settings` / `custom_platforms` 的全局 0 行不受影响；
10. `owner_id` 指向不存在用户的孤儿 Key 不动。

`backend/tests/test_legacy_ownership_no_new_orphans.py`
1. 综合回归：migrate 回填 + 管理员作用域下生成 Key + patrol 全链路跑完，`orphan_total()` 增量为 0；
2. 显式声明豁免表与「仍会产生无主行的路径清单」在测试文件头，作为断言口径的可读依据。

## 7. 非目标

- 不做「面板显示归属缺失 + 分配入口」（需改 `gateway/**` 与 `frontend/**`）。
- 不处理 `owner_id` 指向已删用户的孤儿 Key（属 auth transfer / purge 口径）。
- 不改 `settings` / `custom_platforms` / `lotteries` 的全局行语义。
- 不碰第 3 节清单里第 1–12 条路径（多数文件在本批禁改清单内）。
