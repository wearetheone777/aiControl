# 剩余无主存量的可选回填：point_ledgers / checkin_records

日期：2026-12-25　批次：`feat/ledger-checkin-backfill-20251225`　基线：dev `1c46fa3`

## 1. 问题

上一批把 34 个账号与四张表（point_expiries / balance_snapshots / balance_samples / account_profiles）
的 `owner_id = 0` 存量行按账号属主回填掉了。全库仍有 1022 行 0 号行，其中两张表是**真会出问题**的：

| 表 | 0 号行 | 风险 |
| --- | --- | --- |
| point_ledgers | 137 | 切 multi 后余额基准断：首次记账按空基准补 `adjust`，差额被记成凭空增减 |
| checkin_records | 98 | 面板签到历史 / 连续天数 / 今日状态读不到历史，用户看到「今天没签过」 |

其余表的具体取舍上一批已定，本批**不改口径**，也不再动它们：

- `notifications` **不回填**：系统广播 / 日报是「每个用户一行」，塞给某个人等于把别人的账号事件放到他眼前；
- `action_records` / `task_runs` / `tasks` / `xhx_task_records` / `qwen_task_records` / `lottery_records` /
  `settings` / `qoder_rotations` 等：低级或全局配置，本批不碰。

## 2. 为什么不放进 `migrate()`

四表回填是「改归属本身不改变可见数据含义」的操作，放进迁移可以接受。这两张表不一样：

- `point_ledgers` 的合并是**删行**（同 ref 的 0 号行并进属主行后删除），删掉的流水 id 只能靠审计追溯；
- `checkin_records` 的 `detail_json` / `attempts` / `gained_points` 有取舍规则，不同库形态下结论可能不同；
- 一旦迁移写错，用户余额基准与签到历史就当场变样，且没有「先看一眼再决定」的机会。

因此做成**显式开关的独立步骤**：默认 dry-run 只报数，`--apply` 才写库；不挂到 `migrate()`、
`init_db()` 或服务启动链上。

## 3. 接口

```python
# backend/app/db.py
OPTIONAL_BACKFILL_TABLES = ("point_ledgers", "checkin_records")

def run_optional_backfill(table: str, apply: bool = False) -> dict
```

`apply` 默认 `False`（dry-run）。返回值（两步同构）：

```json
{
  "table": "point_ledgers", "apply": false, "changed": false, "skipped": "",
  "candidates": 137, "backfilled": 0, "merged": 0, "merged_ids": [],
  "no_account": 0, "no_account_ids": [], "no_owner": 0, "no_owner_ids": [],
  "skipped_no_ref": 12, "audit_action": "legacy_ledger_backfill"
}
```

- dry-run 与 apply **共用同一段判定代码**，写操作全部包在 `if apply:` 里，dry-run 不写一行、不写审计；
- apply 走 `tx()`（BEGIN IMMEDIATE），数据改动与审计同事务提交，异常整批回滚；
- `_scope_active()`（multi 且处于 owner 作用域内）时整步跳过，`skipped = "owner_scope"`，
  理由与四表回填一致：作用域连接会给 UPDATE 补 owner 条件，可能静默改 0 行。

## 4. 判定与跳过规则（与四表回填同口径）

逐行看 `owner_id = 0` 的记录：

| 情况 | 处理 | 计数 |
| --- | --- | --- |
| 账号不存在 | 原地保留，不猜归属 | `no_account` + id |
| 账号自身 `owner_id = 0` | 原地保留（不把行归给 0 冒充收口） | `no_owner` + id |
| 天然键上已有属主行 | 合并进属主行，删 0 号行 | `merged` + id |
| 天然键上没有属主行 | 只改 `owner_id`，行 id 不变 | `backfilled` |
| `point_ledgers.ref_id = ''` | 一行不动 | `skipped_no_ref` |

## 5. 天然键

- **point_ledgers**：`(account_id, ref_id)`，且只处理 `ref_id != ''`。
  实测 ref 由写入口生成：`signin:{account_id}:{day}`、`adjust:{account_id}:{day}:{rec_id}:{attempts}`
  （`checkin_service` / `runner` / `qwen_tasks`），天然含账号，全局唯一；
  且现有写入口就是 `SELECT 1 FROM point_ledgers WHERE ref_id = ?` 判重，口径一致。
  `ref_id = ''` 的行没有可靠天然键——两条不同时刻的同类流水会被误判成同一条，合并就是真丢流水，所以整类不动。
- **checkin_records**：`(account_id, checkin_date)`。
  标准 DDL 上是**全局** `UNIQUE (account_id, checkin_date)`，正常情况下同键不可能并存两份；
  但老库 / 手工改过的库可能没有这条唯一约束，所以合并分支必须存在，不能靠「UNIQUE 会挡住」省略。

## 6. 合并口径

### point_ledgers（同 `(account_id, ref_id)`）

属主行当基底（id / owner_id / change / balance_after / reason 全保留——它是当前写路径维护的那份）：

- `ts`：取更早的非空值（同一笔流水的最早发生时间不该被推后）；
- `note`：属主行非空就保留属主行，为空才用 0 号行的非空值；
- 0 号行删除，id 记进审计 `merged_ids`。

### checkin_records（同 `(account_id, checkin_date)`）

- `gained_points`：**属主行优先**（用户当前看到、写路径在更新的那份）；
- `attempts`：两边取较大者（重试次数不该被合并掉）；
- `detail_json`：取更完整的一份。判定：两边都能解析成 JSON 时比较规范化后的长度，长者胜；
  只有一边能解析时用能解析的那份；两边都解析不了就保留属主行原样，**不抛错**；
- `created_at`：表里没有 `created_at` 列（DDL 只有 `started_at` / `finished_at`），
  口径落到 `started_at`——取更早的非空值（记录开始时间取更早），`finished_at` 同样取更早的非空值；
- `code` / `channel`：属主行为空串时用 0 号行的非空值补；
- `result` / `points_before` / `points_after` / `streak_days`：保留属主行（当前写路径口径）；
- 0 号行删除，id 记进审计 `merged_ids`。

## 7. 审计

沿用既有命名风格（`legacy_orphan_backfill` / `legacy_orphan_backfill_failed`）：

| 步骤 | 成功 | 失败 |
| --- | --- | --- |
| point_ledgers | `legacy_ledger_backfill` | `legacy_ledger_backfill_failed` |
| checkin_records | `legacy_checkin_backfill` | `legacy_checkin_backfill_failed` |

一次 apply 只在**真有改动**时写一条审计（`user_id = NULL`、`username = "system"`），
detail 带逐项计数、被合并 id 列表、`auth_mode` 与 `applied: true`。
没有改动（含第二次运行）不写审计——这是幂等的可验证信号。失败时整批回滚，只写一条 `_failed` 审计
（detail 带 error），与四表回填的处理一致。

## 8. 幂等

候选集就是 `owner_id = 0` 的行。apply 之后能处理的都处理掉了，剩下的只有跳过类
（账号已删 / 账号仍无主 / `ref_id = ''`），第二次进入 `backfilled = merged = 0` → 不写数据、不写审计。

## 8.1 dry-run 也模拟「0 号行内部重复」

同一账号同一天然键在 0 号行内部就重复（真库 point_ledgers 有 16 对）时，apply 的处理顺序是：
第一条只改归属 → 后面的行再查时它已是属主行 → 合并。

dry-run 必须复现同一结果，否则报「137 行可转移」而实际是「121 转移 + 16 合并」，运维会对不上数。
实现上用一个 `seen` 集合记本轮已处理过的天然键：命中的后续行按合并计。实测 dry-run 与 apply
的 `backfilled / merged` 逐项相同（见第 11 节）。

## 9. 入口与操作顺序

```powershell
cd backend

# 1) 看会做什么（只读，默认就是 dry-run）
python -m app.cli backfill-legacy

# 2) 只看某一步
python -m app.cli backfill-legacy --step point_ledgers

# 3) 真执行（显式开关）
python -m app.cli backfill-legacy --step all --apply

# 4) 复核：owner_zero_census 里 point_ledgers / checkin_records 的 0 号行应下降，
#    point_ledgers 里 ref_id = '' 的行应原样保留
python -m app.cli preflight-multi
```

操作顺序（写进 CLI 帮助与 `preflight-multi` 的步骤里）：

1. **先备份**：停服务后复制 `aicontrol.db`、`.secret-key`、`migration-state.json`（WAL 未落盘时尤其重要）；
2. dry-run 记下两个数字：`candidates` / `skipped_no_ref`；
3. `--apply` 执行，确认返回的 `backfilled + merged` 与 dry-run 的 `candidates - 跳过类` 对得上；
4. 跑 `preflight-multi` 复核：`point_ledgers` 与 `checkin_records` 的 `owner_zero` 应按回填数下降，
   `ref_id = ''` 的行仍在（预期不为 0），`notifications` 的数字**不应变化**。

CLI 对这两个命令**跳过 `db.init_db()`**（与 `preflight-multi` 同样的理由：init_db 会跑 migrate 并可能写库），
数据库文件不存在时直接报错退出（rc 2），不顺手建一个空库。

## 10. 实测（线上库副本演练）

只在**工作树内的一次性副本**上执行；原库用 `mode=ro` + SQLite backup API 取一致快照，未写、未 checkpoint。

原库原样（单模式，34 个账号自身 `owner_id = 0`）：

| 指标 | 数值 |
| --- | --- |
| point_ledgers `owner_id=0` | 137（`ref_id=''` 0） |
| checkin_records `owner_id=0` | 98 |
| notifications `owner_id=0` | 25 |
| dry-run 结果 | 137 / 98 全部落 `no_owner`，0 行可回填 |

**所以顺序必须是「先定账号归属，再回填」**：账号自己还是 0 时，跳过规则不允许把行归给 0，跑了也是空转。

在副本里把 34 个账号的 `owner_id` 置为 1（模拟归属落定）后再跑：

| 阶段 | point_ledgers | checkin_records | notifications |
| --- | --- | --- | --- |
| 跑前 `owner_id=0` | 137 | 98 | 25 |
| dry-run | 121 转移 + 16 合并 | 98 转移 | — |
| apply 实际 | 121 转移 + 16 合并（id 130…162） | 98 转移 | — |
| 跑后 `owner_id=0` | 0 | 0 | 25（未回填） |

point_ledgers 总行数 137 → 121（16 行被合并，不是丢：被合并 id 全部写进审计 detail）；
checkin_records 仍 98 行；notifications 一行未动。本批**没有在线上库执行回填**。

## 11. 验收

- 先红后绿：新测试文件覆盖 dry-run 不写、只处理非空 ref、同键合并、跳过规则、幂等、作用域内跳过、脏 JSON 不抛错；
- 跑前 / 跑后 `owner_zero_census()` 数字对比由测试断言（point_ledgers 下降、`ref_id = ''` 仍在、notifications 不变）；
- 全量 pytest 只允许两项已知环境失败；
- 只提交本地，`rebase dev` 后 `merge --ff-only` 回主目录。
