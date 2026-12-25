# 单模式 → 多用户切换操作手册（runbook）

适用范围：aiControl 已长期以 `AUTH_MODE=single` 运行（账号与全部子表的 `owner_id` 都是 0），
现在要切到 `AUTH_MODE=multi`（多用户 + 登录页）。

本文把四件已有工具串成一条可以照着执行的路径：

| 工具 | 干什么 | 默认 | 会不会写库 |
|---|---|---|---|
| `python -m app.cli preflight-multi` | 只读预检：切 multi 后这批 0 号行归谁、有没有孤儿行、切换前该做什么 | — | **不写**（`mode=ro` 开库，跳过 `init_db()`） |
| `python -m app.cli assign-owner --account <账号> --owner <用户 id>` | 把账号自身 + 它在 12 张归属表里的行**一次改齐** | dry-run | 加 `--apply` 才写（一个事务 + 一条审计） |
| `python -m app.cli backfill-legacy [--step all\|point_ledgers\|checkin_records]` | 把 `point_ledgers`（仅 `ref_id != ''`）/ `checkin_records` 的存量 0 号行按账号属主归位，同天然键的合并 | dry-run | 加 `--apply` 才写（一个事务 + 一条审计） |
| `python -m app.cli doctor` | 环境自检，`数据迁移` 一项会报「全部归属表合计还有多少 0 号行」 | — | 只读检查（但会跑 `init_db()` 补齐老库缺列） |

> 两个写命令（`assign-owner` / `backfill-legacy`）的退出码是脚本契约——`0` 完成 / `1` 有该处理却没处理的行 /
> `2` 缺库 / `3` 整批失败 / `4` `assign-owner` 参数错——口径见第 10 节，`--help` 的 epilog 里也是同一份文案。
>
> 本文所有数字都来自 **2026-12-25 线上库的只读副本**（`aicontrol.db` 1,036,288 字节 + `-wal` 3,485,552 字节）
> 在隔离目录里实跑，**线上库一行未动**。你的库数字会不同，但「该看到什么形状」是同一套。

---

## 1. 先跑前置检查：这三个数字决定能不能往下走

```bash
python -m app.cli preflight-multi
```

**必须看到**：

1. `一、账号`：`N 个账号（含回收站 M 个），其中 X 个 owner_id=0（无主）`——`X` 就是还要定归属的账号数。
2. `二、切到 multi 后这批数据归谁`：`预判` 只有三种取值，含义完全不同（见下表）。
3. `四、孤儿行`：两个数都必须是 **0**。

**阻断项（出现就必须先处理，不要继续）**：

| 预判 | 意思是 | 能不能直接切 |
|---|---|---|
| `首个管理员创建时一次性收走` | `users` 表是空的，切 multi 后做首次初始化，那个管理员会把**全部** `owner_id=0` 的业务行归自己 | 能，但**必须先想清楚谁是首个管理员**（见第 5 节） |
| `不会被自动收走（users 表非空…）` | 库里已经有用户，`initialize()` 只认空 `users` 表（再调会 409），这批行**不会**被自动收走 | 先把归属改齐（第 2 节的 `assign-owner`），否则切完普通用户谁都看不见 |
| `全部已有归属` | 没有待处理的 0 号行 | 能 |

两个**硬阻断**（不是提示，是必须先清）：

- `account_id 指向已删账号：> 0 行` —— 这批子表行永远认领不到人；
- `owner_id 指向已删用户：> 0 行` —— 孤儿行，指向的用户已经不存在。

> 副本实测（2026-12-25 快照）：
> 34 个账号（回收站 1 个）全部 `owner_id=0`；全库 0 号行 **1022** 行，其中 `settings` 有 **1 行是全局键**
> （`gateway_*` / 全局共享键，正式归属就是 0，`initialize()` 不会收走），所以「会被收走」的是 **1021** 行；
> `四、孤儿行` 两项都是 0。

### 1.1 为什么 `settings` 那 1 行不算「待归属」

`services/auth.py::initialize()` 对 `settings` 只收「非 `gateway_*`、非全局共享键」的键，其余归属表
一律 `UPDATE ... SET owner_id = <管理员> WHERE owner_id = 0`。全局键（网关设置、定时备份、云端同步、
会话天数等）按 0 号**全库读取**，切 multi 后仍然所有人可读——所以它不属于「数据无主」。

预检从本批起把这一行单独列出来（`另有 N 行全局设置键…`），不再把它算进「首个管理员会收走 N 行」，
也不再因为它把已经切好的库判成 `blocked`。

---

## 2. 正确顺序

下面是**主线**（库里已经有用户 = 预检说 `blocked` 的那条路）。每步都写了「跑完应当看到什么」。

> 顺序上有一处刻意调整：`assign-owner` 的 **dry-run 在备份前**跑（它只读），`--apply` 放到备份**之后**。
> 先写库后备份等于没有备份，这条不走样。

### 步骤 1 · `assign-owner` dry-run（只读，先看清会改哪些行）

```bash
python -m app.cli assign-owner --account <id1> --account <id2> ... --owner <目标用户 id>
```

`--account` 可重复，一次给多个账号定同一归属；也接受别名或别名前缀（前缀命中多个会以
`ambiguous_account` 拒绝并列出候选，写全 ID 重跑）。

**应当看到**（副本实测，34 个账号 → 用户 15）：

- 每个账号一行 `[#67 如约而至] owner 0 → 15（alice）`；
- 逐表 `共 N 行：将改 X / 已是目标 Y`；
- `将改` 合计 **939**；
- 回收站账号会被跳过：`[#42 OfficeAce（桌面客户端）] 跳过：deleted_account`（要连它一起归，加 `--include-deleted`）；
- 结尾提示 `不涉及（与账号无关，不随账号改归属）：custom_platforms、gateway_keys、gateway_model_rules、notifications、proxies、settings、task_runs、tasks`。

**判断依据**：

- `已是目标 Y` 应该很小或 0；如果一大半是 `已是目标`，说明这批账号已经归过，别重复跑；
- `冲突跳过` 只在 `qoder_rotations` 出现（同一天同一台设备在目标名下已有一条）：这些行**留在 0 号**、
  不删不并，需要人工决定留哪条；既然只是轮换状态，通常可以直接接受它留在 0 号；
- 有 `跳过：no_user` ⇒ **目标用户不存在**（多半是 `users` 还是空的），转第 4 节。

> 空用户表实测：`[#30 Trae（Trae CN）] 跳过：no_user`（退出码 1）。这就是「users 为空时
> assign-owner 一定用不了」的证据——**必须先有目标用户**。

### 步骤 2 · 停服务 + 备份三件套

```powershell
# 1) 先停服务（面板 / 桌面壳 / 命令行起的进程都停）
# 2) 备份：db 必须连 -wal / -shm 一起拷，否则 WAL 里未落盘的改动会丢
Copy-Item .\backend\data\aicontrol.db* D:\backup\aicontrol-20261225\
Copy-Item .\backend\data\.secret.key  D:\backup\aicontrol-20261225\
Copy-Item .\backend\data\migration-state.json D:\backup\aicontrol-20261225\
```

**应当看到**：备份目录里至少有 `aicontrol.db`、`.secret.key`、`migration-state.json`。

- `.secret.key` 丢了 = 库里所有账号凭据解不开，**不可逆**，必须与 db 同一份备份带走；
- dd 拷之前停服务，是为了避免 WAL 还没 checkpoint 就拷出一个「少一截」的库；
- 不停服务也能拷（`aicontrol.db*` 三个文件一起拷基本可用），但恢复时要接受少量丢失。

### 步骤 3 · `assign-owner --apply`（真正的第一次写库）

```bash
python -m app.cli assign-owner --account <id1> --account <id2> ... --owner <目标用户 id> --apply
```

**应当看到**：每张真改过的表后面 `审计已写入：account_owner_assign（共 N 行）`，且合计与步骤 1 的 `将改` 一致。

副本实测（34 账号 → 用户 15，回收站账号跳过）：

| 表 | 减少的 0 号行 |
|---|---|
| point_expiries | 233 |
| balance_samples | 222 |
| point_ledgers | 136 |
| checkin_records | 95 |
| balance_snapshots | 93 |
| action_records | 70 |
| accounts | 33 |
| xhx_task_records | 24 |
| qwen_task_records | 20 |
| account_profiles | 6 |
| lottery_records | 5 |
| qoder_rotations | 2 |
| **合计** | **939** |

全库 0 号行：**1022 → 83**。剩下的 83 行是：回收站账号 `#42` 的 14 行（`accounts` 1 + 子表 13）、
`notifications` 25、`task_runs` 41、`tasks` 3、`settings` 1（全局键）。

**判断依据**：

- 合计对不上 → 中途有人/任务在建行，或者有 `qoder_rotations` 冲突；看 `--json` 的 `tables` 逐表核对；
- `accounts` 的减少数 = 被处理账号数（34 − 1 个回收站 = 33）；若少更多，说明有账号被前缀歧义跳过。

### 步骤 4 · `backfill-legacy` dry-run（记 candidates）

```bash
python -m app.cli backfill-legacy            # 默认 dry-run，只报数
```

**应当看到**（副本实测，步骤 3 之后）：

```
== point_ledgers（dry-run）==
  扫描 0 号行 1 行：可转移 0 / 合并 0（其中同批互并 0） / 无天然键跳过 0 / 账号已删 0 / 账号仍无主 1
== checkin_records（dry-run）==
  扫描 0 号行 3 行：可转移 0 / 合并 0（其中同批互并 0） / 无天然键跳过 0 / 账号已删 0 / 账号仍无主 3

结论：有该处理却没处理的行（账号仍无主 / 账号已删 / 处于 owner 作用域）（退出码 1）
```

**为什么是 0**：`assign-owner` 已经把这两张表里属于现有账号的行一次改齐了，剩下这 4 行都属于
**回收站账号 `#42`**（它自己 `owner_id=0`，所以按 `no_owner` 跳过）。

**退出码在这里是 1，这是预期**：还有 4 行「该处理却没处理」（无主账号）。判据仍然是逐表数字；
`1` 只说明「没做完」，`3` 才说明「整批失败、数据一行没动」。

**判断依据（这条最重要）**：

- **`可转移 = 0` 是正常结果**，说明没有遗漏；
- 只要 `可转移 > 0`，就必须先弄清这行是谁的：`账号已删 > 0` ⇒ `account_id` 指向已不存在的账号（先清或先还原账号）；
  `账号仍无主 > 0` ⇒ 那个账号自己还没定归属（回步骤 1 给它 `assign-owner`）；
- `无天然键跳过 > 0` ⇒ `point_ledgers` 里 `ref_id = ''` 的历史行，**设计上不动**（没有可靠天然键，合并就会真丢流水），留人工。

### 步骤 5 · `backfill-legacy --apply`

```bash
python -m app.cli backfill-legacy --apply
```

**应当看到**：上一步 `可转移 > 0` 才有 `审计已写入：legacy_ledger_backfill / legacy_checkin_backfill`；
`可转移 = 0` 时每步显示 `（无改动）`，**不写审计**（幂等）。副本实测就是 `（无改动）`。

**判断依据**：`--apply` 之后再跑一次 dry-run，`可转移` 必须变成 0；否则说明库里有并发写入或有异常行。
这一步的退出码同样是 `1`（那 4 行仍无主）——只有 `3` 才代表「整批失败、数据一行没动」，
那时去看审计 `legacy_ledger_backfill_failed` / `legacy_checkin_backfill_failed` 里的 `error`。

### 步骤 6 · `preflight-multi` 复核

```bash
python -m app.cli preflight-multi
```

**应当看到**（副本实测，走完 1–5 步外加回收站账号 `--include-deleted` 一起归之后）：

- `一、账号`：`34 个账号（含回收站 1 个），其中 0 个 owner_id=0`；
- `二、…`：`预判：不会被自动收走…` + `owner_id=0 的行：69 行（notifications 25、task_runs 41、tasks 3）`；
- `另有 1 行全局设置键…固定归属 owner 0`；
- `四、孤儿行` 两项 0；
- `五、可选回填`：两张表 `0 号行 0`。

**这 69 行是什么、为什么可以接受**：`notifications` / `tasks` / `task_runs` 三张表**没有 `account_id` 列**，
归属不跟账号走，`assign-owner` 按设计不动它们（`--json` 的 `excluded` 里写着原因）。它们是
「按用户扇出的通知 / 用户建的任务 / 任务执行记录」，处理方式见第 6 节。

---

## 3. 每步数字对照表（副本实测一次跑完）

| 步骤 | 动作 | 全库 0 号行 | 关键观察点 |
|---|---|---|---|
| 起始 | — | 1022 | 其中 `settings` 全局键 1 行 |
| 1 | `assign-owner` dry-run | 1022（未写） | `将改 939`、`跳过 deleted_account 1` |
| 2 | 停服务 + 备份 | 1022 | 三件套齐全 |
| 3 | `assign-owner --apply` | **83** | 审计 33 条 `account_owner_assign`、合计 939 |
| 4 | `backfill-legacy` dry-run | 83 | `可转移 0`；剩下 4 行属回收站账号 |
| 5 | `backfill-legacy --apply` | 83 | `（无改动）`，不写审计 |
| 6 | `preflight-multi` | 83 | `rows 82` + 全局设置键 1；`accounts.unowned 1`（回收站账号 42） |
| 收尾（可选） | `assign-owner 42 --include-deleted --apply` | **70** | 13 行落地 |
| 最终 | `preflight-multi` | 70 | `rows 69`、`accounts unowned 0`、`mode blocked`（只剩无 account_id 的三张表） |

---

## 4. 另一条路：`users` 还是空的（首次切 multi）

如果预检说 `首个管理员创建时一次性收走`，**不要**先跑 `assign-owner`（它一定 `no_user`，因为目标用户不存在）。
正确顺序是反过来的：

1. 备份（同步骤 2）；
2. 设 `AUTH_MODE=multi` 启动服务，完成首次管理员初始化（对外监听时先设 `AICTRL_SETUP_TOKEN` 兜住，
   免得被别人抢先初始化）；
3. 再进面板新建其他用户；
4. 再用 `assign-owner` 把**具体账号**从首个管理员名下分给这些用户（`accounts` + 12 张子表一次改齐）。

**副本实测**：

- 切换前：`mode first_admin`、`rows 1021`、`global_settings 1`、`users 0`、34 个账号全无主；
- `initialize("root", …)` 之后：`mode none`、`rows 0`、`accounts` owner 分布 `{15: 34}`、`risks` 为空；
- 唯一没动的是 `settings` 里那 1 行全局键（正常）。

**这一步的代价**：首个管理员会一次性拿走**全部**历史数据（含 34 个账号）。之后要给别的用户，只能靠
`assign-owner` 一个个账号改；通知 / 任务 / 任务执行记录这三张表没有工具可用（见第 6 节）。
**所以先决定谁是首个管理员**——他就是这批历史数据的初始属主。

---

## 5. 「首个管理员会一次性收走剩余 0 号行」这条语义

要点（`services/auth.py::initialize()` 的实现）：

1. 只在 `users` 表为空时可执行（同一事务内二次校验，并发初始化只有一个成功）；
2. 对 `db.OWNED_TABLES` 里**除 `settings` 外**的每张表执行 `UPDATE ... SET owner_id = <新管理员> WHERE owner_id = 0`；
3. `settings` 只收「非 `gateway_*`、非全局共享键」的行。

后果：

- **切的瞬间没有「先分给谁」这回事**：数据库里当时所有 0 号行都会归第一个管理员；
- 首个管理员必须是**你希望继承全部历史数据的那个人**（通常就是你自己）；
- `users` 一旦非空，这条路就永久关闭（`initialize()` 返回 409），剩下的 0 号行只能靠 `assign-owner`
  或手工 SQL 处理。所以**先建用户再切**和**先切再分用户**是两种完全不同的代价，别切错。

---

## 6. 工具覆盖不到的行（决策项，不是 bug）

| 表 | 副本实测剩余 | 为什么不在工具里 | 处理建议 |
|---|---|---|---|
| `notifications` | 25 | 按用户扇出（系统广播 / 日报是每人一份），行里没有 `account_id` | **不要**批量塞给某个用户（会把别人的账号事件放到他眼前）。切换前导出留档即可；或接受它只对管理员可见 |
| `task_runs` | 41 | 执行记录随任务，行里没有 `account_id` | 随 `tasks` 一起处理 |
| `tasks` | 3 | 任务编排按用户归属，行里没有 `account_id` | 由管理员在面板重建或手工改 `owner_id`（见下） |
| `settings` | 1 | 全局键的正式归属就是 0 | **不要动** |
| `proxies` / `custom_platforms` / `gateway_keys` / `gateway_model_rules` | 0 | 设备级 / 全局配置，改它等于改别人的可用池 | 按需在面板里重新分配，不要批量改 |

真要手工改这三张表（`notifications` / `tasks` / `task_runs`），**必须在备份之后**、并自己写一条审计说明，例如：

```sql
-- 先看清有多少、属于哪段时期
SELECT COUNT(*), MIN(created_at), MAX(created_at) FROM tasks WHERE owner_id = 0;
-- 确认后一次性归属（示例：全部给用户 15）
UPDATE tasks     SET owner_id = 15 WHERE owner_id = 0;
UPDATE task_runs SET owner_id = 15 WHERE owner_id = 0;
-- 通知记录通常保持 0 号 + 导出留档，不要改
```

---

## 7. 出问题怎么退

### 7.1 先看审计（还原的唯一依据）

```sql
SELECT id, ts, action, detail FROM audit_logs
 WHERE action IN ('account_owner_assign','account_owner_assign_failed',
                  'legacy_ledger_backfill','legacy_checkin_backfill',
                  'legacy_orphan_backfill')
 ORDER BY id DESC LIMIT 20;
```

三种审计的字段口径：

- **`account_owner_assign`**：`account_id` / `alias` / `from_owner` / `to_owner` / `include_deleted` /
  `tables: {表名: 改了几行}` / `total` / `already` / `conflicts`；
- **`legacy_ledger_backfill` / `legacy_checkin_backfill`**：`table` / `backfilled` / `merged` /
  `merged_ids`（被合并掉的 0 号行 id）/ `no_account` + `no_account_ids` / `no_owner` + `no_owner_ids` /
  `skipped_no_ref`；
- **`legacy_orphan_backfill`**（启动时 migrate 的四表回填）：`tables: {表名: {backfilled, merged, merged_ids, no_account_ids, …}}`。

### 7.2 能还原的部分

`assign-owner` 的**转移**（只改 `owner_id`、没删行）：

```sql
-- 把某次归属按账号整笔退回（示例：账号 67 从 15 退回 0）
UPDATE accounts         SET owner_id = 0 WHERE id = 67 AND owner_id = 15;
UPDATE checkin_records  SET owner_id = 0 WHERE account_id = 67 AND owner_id = 15;
UPDATE point_ledgers    SET owner_id = 0 WHERE account_id = 67 AND owner_id = 15;
-- …detail.tables 里出现过的表都按同一句式来一遍
```

⚠️ **注意**：这条 SQL 也会命中该账号**切换之后新产生**的行（审计只记了逐表条数，没记 id 列表）。
所以要么用备份还原，要么在变更前自己 `SELECT id` 存一份清单，只退回清单里的 id。

### 7.3 **不可无损还原**的部分（只能靠备份）

| 情形 | 为什么不可逆 |
|---|---|
| `backfill-legacy --apply` 里 `merged` 的行 | 0 号行被 `DELETE`，内容按「保留属主行当基底、把 0 号行更新/更完整的信息并进去」合并；审计只留 `merged_ids`，**没留被删行的字段值**。其中「同批互并」那部分其实是同一笔、内容并进了载体（CLI 的 `same_batch_dup_ids` 会列出这些 id），但审计里与「并入属主行」的 id 混在 `merged_ids` 里 |
| 四表回填（`legacy_orphan_backfill`）里的 `merged` 行 | 同上（`point_expiries` 合并提醒状态与状态档位、`balance_*` 取较新的 `ts`、`account_profiles` 取较新 `updated_at` + 更早 `created_at`） |
| `Skipped` 的 `no_owner` / `no_account` 行 | 行没动，可重跑；但如果你为了「看起来收口」而手工改它们，就没有工具口径可依了 |
| `.secret.key` 丢失 | 库内凭据全部解不开，只能重新填写全部账号凭据与通知密钥 |
| `migration-state.json` 丢失 | 只影响 doctor 的「最近一次迁移」显示，**不影响数据**，可删 |

结论：**动手前那份备份是唯一的无损回退**。审计能告诉你「改了什么、改了几行、哪些 id 被删掉」，
但还原不回被删掉的字段值。

---

## 8. 库副本演练清单（上线前必做一遍）

在**副本**上走一遍，全程不碰线上数据目录：

```powershell
# 0) 造副本（-wal / -shm 一起拷，否则 WAL 里的改动丢了）
$src = "C:\code\zcode\aiControl\backend\data"
$dst = "D:\rehearsal\aicontrol"
New-Item -ItemType Directory -Force -Path $dst | Out-Null
Copy-Item "$src\aicontrol.db*" $dst -Force
Copy-Item "$src\.secret.key" $dst -Force
Copy-Item "$src\migration-state.json" $dst -Force

# 以下每条命令都先设数据目录，指向副本
$env:AICTRL_DATA_DIR = $dst
python -m app.cli preflight-multi                    # ① 记下 rows / accounts / 孤儿行
python -m app.cli assign-owner --account <id> --owner <user>   # ② dry-run，记 将改 合计
python -m app.cli assign-owner --account <id> --owner <user> --apply  # ③ 记审计行数
python -m app.cli backfill-legacy                    # ④ 记 可转移
python -m app.cli backfill-legacy --apply            # ⑤ 应显示 无改动
python -m app.cli preflight-multi                    # ⑥ 与 ① 对比，写清每张表降了多少
python -m app.cli doctor                             # ⑦ 看「数据迁移」一项是否还提 0 号行
```

演练验收清单：

- [ ] ① 的 `rows` 与 ③ 之后 `⑥` 的 `rows` 差额，等于 ② 的 `将改` 合计（副本实测 1021 − 82 = 939，两者都已扣掉全局设置键那一行）；
- [ ] ③ 的审计条数 = 被处理账号数，且 `total` 合计一致；
- [ ] ④ 的 `可转移` 在 ③ 之后应为 0（不为 0 就按第 4 步的判据逐类解释）；
- [ ] ⑥ 的 `accounts.unowned` 变成 0（或只剩你明确决定不处理的回收站账号）；
- [ ] ⑥ 的 `五、可选回填` 两张表 `0 号行 0`；
- [ ] ⑥ 剩下的 0 号行**全部**属于第 6 节的三张表 + 全局设置键，没有一个是「本该归却没归」；
- [ ] `doctor` 的「数据迁移」不再报「四张回填表仍有 … 待归属」；
- [ ] 副本上的 `aicontrol.db` 与你备份的原始副本可以用 `PRAGMA quick_check` 各自校验（不要求逐字节相同）。

---

## 9. 已知边界

1. `assign-owner` **不会**改 `notifications` / `tasks` / `task_runs` / `proxies` / `settings` /
   `custom_platforms` / `gateway_keys` / `gateway_model_rules`（`--json` 的 `excluded` 里有逐条原因）；
2. 回收站账号默认跳过，要一起归必须显式 `--include-deleted`（副本实测：账号 42 连子表共 13 行）；
3. `backfill-legacy` 只处理 `point_ledgers`（`ref_id != ''`）与 `checkin_records`；四张回填表
   （`point_expiries` / `balance_snapshots` / `balance_samples` / `account_profiles`）由启动时的 `migrate()`
   自动收，`backfill-legacy` **看不到**也不会动它们，逐表明细看 `preflight-multi` 第三节；
4. 所有 dry-run 在库文件不存在时直接报 `missing_db` / 返回「读不到」，**不会**顺手建一个空库；
5. 切换后 `owner_id = 0` 的行在 multi 模式下任何普通用户都读不到（`require_owner_scope` 直接 403），
   只有管理员（`owner=None`）看得见——所以第 6 节那批行「留着」等于「只有管理员看得到」，这是接受还是清理，必须自己决定。

---

## 10. 退出码与计数口径（脚本可判）

### 10.1 退出码

`backfill-legacy` 与 `assign-owner` 共用 `0/1/2/3` 四个码；**`assign-owner` 另用 `4` 表示参数错 / 用法错**
（`backfill-legacy` 不使用 `4`）。`--help` 的 epilog 是同一份文案；改这一节之前先改实现里的
`cli.EXIT_CODES_HELP`，两边是同一份契约：

| 码 | 含义 | `backfill-legacy` 何时出现 | `assign-owner` 何时出现 |
|---|---|---|---|
| `0` | 没有需要处理的行，或全部处理完成 | 无失败，且没有 `no_owner` / `no_account` 行、没有 `owner_scope` | 没有任何 `skipped` |
| `1` | 有「该处理却没处理」的行 | 有 `no_owner` / `no_account`（账号仍无主 / 账号已删），或整步 `owner_scope`；**部分成功也算 1** | 业务性跳过：回收站账号未带 `--include-deleted`（`deleted_account`）、处于 owner 作用域（`owner_scope`） |
| `2` | 库文件不存在 | `AICTRL_DATA_DIR` 指错、库还没建；**不会顺手建空库** | 同左 |
| `3` | 有步骤整批失败（异常回滚，数据一行没动） | 任一表 `skipped="failed"`（`--json` 里带 `error`，审计里是 `legacy_*_backfill_failed`） | 任一账号 `skipped="failed"`（审计 `account_owner_assign_failed`） |
| `4` | **参数错 / 用法错**（仅 `assign-owner`） | 不适用 | `--owner` 非整数或 `<=0`（`global_owner`）、缺必需参数、未知参数、`--account` 为空（`invalid_account_ref`）、账号引用不存在（`no_account`）或前缀歧义（`ambiguous_account`）、目标用户 ID 不存在（`no_user`）。`--json` 时参数解析失败也输出合法 JSON（`error_kind="invalid_argument"`、`exit_code=4`、`exit_codes` 全表） |

多账号混合时命令级退出码取最严重值：`4 > 3 > 2 > 1 > 0`（有参数错先报 4，提示先修正命令；
其它可解析账号照常输出结果）。审计里逐账号 `detail.exit_code` 仍是 `db.owner_assign_exit_code` 的 `0-3`
（库层单一事实源不变），所以多账号文本末尾的「码 N 的 X 个」与审计码分布按 4/3/2/1/0 展开、
并注明审计侧为 0-3。`--json` 顶层自本批起带 `exit_code_meaning` 与 `exit_codes`（0-4 含义表）两个纯加法键。

两条**不算阻断**、只报数的情形（否则线上库每次合法运行都会返回 1，脚本反而失去判据）：

- `point_ledgers` 里 `ref_id = ''` 的行（`无天然键跳过`）——设计上永不动，合并就会真丢流水；
- `missing_table`——这张表还没有可回填的东西（新库常态），无事可做。

`--json` 里同时给出 `exit_code` 字段（与进程退出码同值），脚本二选一都能判。

### 10.2 「合并」里的两种情形：并入属主行 vs 同批互并

`合并 N` 里其实混了两种合并，处置完全不同：

| 情形 | CLI 字段 | 预检第五节 | 真实结果 |
|---|---|---|---|
| 并进**库里已有的属主行** | `merged`（不计入 `same_batch_dup`） | `并入已有属主行` | 0 号行的数值被丢弃（属主行才是当前写路径维护的那份） |
| **同批互并**：0 号行彼此同天然键 | `same_batch_dup`（`merged` 的子集） | `同批互并` | 后一条并进本批先被转走的那条，**最终同样落在属主名下，不会留在 0 号**；两条其实是同一笔，数据没丢 |

`same_batch_dup_ids` 列出这些 id。**dry-run 与 `--apply` 的 `backfilled` / `merged` / `same_batch_dup`
三项必须完全相等**（契约测试：`backend/tests/test_cli_exit_codes_and_counts.py`），所以第 4 步看到的分解
就是第 5 步真跑的结果；预检第五节的「转移 / 并入已有属主行 / 同批互并」与同一份库上真跑的数字也一致。

只读的 `db.optional_backfill_pending()`（`doctor` 的只读重算用它）自 2026-12-26 起也按这三项报数：
`backfilled` / `merged_into_owner` / `same_batch_dup`，而 `conflicts` **保留为两种合并的合计**
（= 真跑的 `merged`，语义不变，旧读取方不用改）。`doctor` 的 `数据迁移` 项在可选两表有合并时会把这三分
写进结论，`next_steps` 的 `backfill-legacy` 一步也直接给「并入已有属主行 A / 同批互并 B」——
不必再跳到预检第五节凑数。

### 10.3 审计 detail 的新增字段（纯加法，2026-12-26）

`legacy_ledger_backfill` / `legacy_checkin_backfill` / `account_owner_assign` 三条成功审计的 `detail`
新增 `same_batch_dup`（同批互并的行数，是 `merged` 的子集，见 10.2）、`same_batch_dup_ids`（这些 0 号行的 id）
与 `exit_code`（**这次调用按自己的结果算出的退出码**，与 10.1 同一套码）；两条 `*_failed` 审计同样带这三个键，
计数恒 `0` / `[]`，`exit_code` 恒 `3`（整批回滚，数据一行没动）。`account_owner_assign` 只改 `owner_id`、
从不合并也不删行，所以它的 `same_batch_dup` 恒为 `0`——字段在，是为了让读审计的一方不必按 action 分支。

**既有键名与取值口径一个都没改**（旧读取方按 `backfilled` / `merged` / `merged_ids` / `no_owner` /
`tables` 取数照旧）。`exit_code` 记的是**这一步 / 这个账号**的码：`backfill-legacy --step all` 与多账号
`assign-owner` 的命令级退出码取各步最严重值（`3 > 2 > 1 > 0`），所以单步审计里写 `0`、整条命令返回
`1` 是正常可解释的（例如另一张表还有账号仍无主的行）。

多账号 `assign-owner` 时，文本输出（非 `--json`）末尾会再打一行，把这件事说在命令旁边：
`本次共 N 个账号：码 0 的 a 个 / 码 1 的 b 个 …；命令级退出码取最严重值（3 > 2 > 1 > 0），所以是 X。`
`审计按账号分开记：改动过的账号各一条 account_owner_assign，每条 detail.exit_code 是它自己的码`
（dry-run 时这句写「加 `--apply` 后」，因为 dry-run 不写审计）。**`--json` 的结构一个键都没加**：
顶层仍是 `apply` / `exit_code` / `results`，只有单账号时才把结论摊平到顶层。

### 10.4 doctor 给出的下一步

`python -m app.cli doctor` 末尾（`--json` 里的 `next_steps`）会按当前库的真实状态给出「跑哪条命令 →
预期退出码 → 跑完应看到什么」：`assign-owner`（`--account` / `--owner` 用库里查到的真实 id）、
`backfill-legacy`（默认 dry-run）、`preflight-multi`（四张回填表与不在回填范围的 0 号行只看它，
`backfill-legacy` 看不到这四张表）。这些命令 doctor **一条都没执行**，全是 dry-run 形态；库文件不存在时
退出码是 `2`，整批失败是 `3`（见 10.1）。`--apply` 与重启服务仍按本手册第 5 节人工执行。

