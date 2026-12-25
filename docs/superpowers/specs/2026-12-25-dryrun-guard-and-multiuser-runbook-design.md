# 2026-12-25 dry-run 副作用修复 + 切多用户操作手册（设计）

## 1. 背景

前几批已交付四件切多用户工具：`preflight-multi`（只读预检）、`assign-owner`（账号 + 12 张归属表
一次改齐，默认 dry-run）、`backfill-legacy`（可选回填两表，默认 dry-run）、`doctor` 的迁移项。
本批补齐三处缺口：

| # | 问题 | 证据 |
|---|---|---|
| 1 | `db.run_optional_backfill(apply=False)` 在库文件不存在时**新建空库** | 探针实测 before exists: False → after created file: True（`backend/tests/.testdata-dryrun-probe/aicontrol.db` 共 3 个文件，含 -wal/-shm） |
| 2 | 四件工具没有可照着做的操作手册 | 只有各子命令 `--help` 与散落在 ITERATION / specs 里的口径段落 |
| 3 | 预检把 settings 全局键算进「首个管理员会收走」，且切换成功后仍判 blocked | 真库副本实测：预检 `adoption.rows = 1022`，`auth.initialize()` 实际转移 1021 行；转完后 settings 残留 1 行 → `mode = blocked`，risks 打出「严重：**0** 个账号自身 owner_id=0，而 initialize() 已不能执行」 |

## 2. 条目 1：dry-run 建空库（missing_db 守卫）

### 2.1 根因

`db.conn()` 是懒创建的 `sqlite3.connect(config.DB_PATH)`，**文件不存在时 SQLite 会顺手建库**，随后
`PRAGMA journal_mode = WAL` 再建 `-wal` / `-shm`。只读诊断函数只要走到 `conn()` 就产生副作用。
`assign_account_owner` 早已有这个守卫（`if not Path(config.DB_PATH).exists(): skipped = "missing_db"`），
同族函数漏了。

### 2.2 决策

- **守卫位置**：判在**打开连接之前**（`conn()` / `tx()` 之前的第一行逻辑），不只判某个表存不存在。
- **判据**：`Path(config.DB_PATH).exists()`，与 `assign_account_owner` 完全一致（同一份 config，同一套 TOCTOU 风险）。
- **不做**：不建父目录、不建文件、不写 runlog、不写 migration-state.json。

### 2.3 逐函数口径（缺库时的返回）

| 函数 | 返回类型 | 缺库返回 | 理由 |
|---|---|---|---|
| `run_optional_backfill` | dict | `skipped="missing_db"`，其余键保持 `_optional_backfill_result` 的骨架 | 调用方（CLI / `--json`）本就按 `skipped` 分支；返回 None 会打断 `result["changed"]` 等既有取值 |
| `assign_account_owner` | dict | `skipped="missing_db"` | **已存在**，作为口径基准，不动 |
| `legacy_backfill_pending` | dict \| None | `None` | None 在本函数里的既有语义就是「读不到」，doctor 已有「读不到归属表」分支 |
| `legacy_backfill_collectable` | dict \| None | `None` | 透传 `legacy_backfill_pending()`，不重复判 |
| `owner_zero_census` | dict \| None | `None` | 同上，doctor 用 `or {...}` 兜底 |
| `optional_backfill_pending` | dict \| None | `None` | 同上 |
| `find_accounts` | list | `[]` | 空列表 = 解析不到账号，与本函数「不猜」的契约一致 |

`run_optional_backfill` 的 `--apply` 分支同样先判：缺库时不存在「有库可写」的可能，同一守卫覆盖两种模式。

### 2.4 契约测试（先红后绿）

新建 `backend/tests/test_dryrun_missing_db_guard.py`：把 `config.DB_PATH` 指到一个**尚不存在**的
`tmp_path/aicontrol.db`，逐个调用上表函数，断言：

1. **库文件仍不存在**；
2. **目录内容（文件名集合）与调用前完全一致**（覆盖 -wal / -shm / 日志 / 状态文件）；
3. 返回结构符合上表（`skipped == "missing_db"` / `None` / `[]`）。

要点：这条测试必须在「文件根本不存在」的前提下跑，所以不能依赖 conftest 的建库 fixture；
同时因为 `conn()` 会缓存到线程局部，测试收尾要把缓存的连接关掉并复位，否则后续用例会用到指向临时路径的连接。

## 3. 条目 3：预检的 settings 口径（唯一一处稳健性缺陷）

### 3.1 事实链

`services/auth.py::initialize()`：

1. `users` 为空才可执行（同事务内二次校验）；
2. 对 `db.OWNED_TABLES` 里**除 settings 外**的每张表 `UPDATE ... SET owner_id = uid WHERE owner_id = 0`；
3. settings 只收「非 `gateway_*`、非 `_global_setting_keys()`」的键——全局键的正式归属就是 0。

`multi_switch_preflight.report()` 却把 settings 的 0 号行算进 `adoption.rows` / `adoption.tables`，
并用 `total_zero != 0` 判 `blocked`。后果两条：

- 切换前**多报**（真库 1022 vs 实际 1021）；
- 切换后 settings 残留 1 行 → 一个已经切好的库被判 `blocked`，并打出「严重：0 个账号自身 owner_id=0」这种自相矛盾的结论。

### 3.2 决策

- 新增 `_settings_global_zero(c, tables)`：按 `initialize()` 的口径数出「留在 0 号的全局键行数」
  （`key LIKE 'gateway_%'` 或 `key IN auth._global_setting_keys()`），全局键集合从 auth 借用，不复制一份。
- `adoption` 结构（**向后兼容地扩字段**）：
  - `rows`：**真正会被首个管理员收走**的行数（= 全部 0 号行 − 全局键行）；
  - `tables["settings"]`：只算可转移的 settings 行；
  - 新增 `global_settings`：留在 0 号的全局键行数（解释差额用）；
- `mode`：用「会遗留的 0 号行」（= rows）判断，`blocked` 只在真有业务行无主时出现；
- `render()` 与 `_risks()` 同步：说清「另有 N 行全局设置键固定留在 0 号（正常，全局可读）」，不再打伪「严重」。

### 3.3 契约测试

在既有 `backend/tests/test_multi_switch_preflight_report.py` 追加：

```
插 2 个账号 + 子表行 + settings 两行（一个 gateway_state 全局键、一个普通键）
   → report["adoption"]["rows"] == 全部 0 号行数 - 1，global_settings == 1
   → 真的执行 auth.initialize()，数它实际改掉的行数
   → assert 预检显示的 rows == initialize() 实际转移行数   ← 契约：预检说多少就真收多少
再断言：转完后（只剩全局 settings 在 0 号）report["adoption"]["mode"] == "none"，risks 里没有「严重」
```

**不改既有断言**：`test_report_predicts_first_admin_adoption` 的 `rows == census["total"]` 在无 settings 行的库里仍然成立。

### 3.4 查证但不成立（记录，避免下批重复挖）

- `db._optional_backfill_rows` 里「同批同天然键的第二条 dry-run 计 merged、apply 实际既不合并也不删」——确属口径不一致，
  但该方法本批明令禁止改（可选回填合并口径），写进待登记。
- `doctor._secret_key` 首行 `db.scalar(...)` 在库不存在时同样会建空库——与条目 1 同族，但 doctor 的作用是「检查这个库」，
  启动链本身就要求库存在（`init_db()` 在前），本批只记录不改。
- `preflight.BACKFILL_TABLES` 是 `db._BACKFILL_TABLES` 的手抄副本，有漂移风险；当前两者一致，不构成缺陷，记录备查。

## 4. 条目 2：runbook

`docs/MULTI-SWITCH-RUNBOOK.md`（新增，UPPER-CASE + 短横线与既有 `ONBOARDING.md` / `DOCKER-VERIFICATION.md` 同风格）。
必须写清：前置检查要看哪些数字、正确顺序、每步「跑完应当看到什么」、首个管理员的收走语义、
回退与不可无损还原的边界、库副本演练清单。数字全部来自真库副本实跑（见计划里的演练记录表）。

## 5. 边界

不动 `_backfill_owner_rows` / `_BACKFILL_TABLES` / `owner_zero_census()` 的统计口径 / 可选回填与 assign-owner 的
合并与审计；不动 8123 进程、`frontend/**`、`gateway/**`、`adapters/**`、`api/backup.py`、`seed.py`、`switcher/**`、SCHEMA；
不在线上库执行任何写操作。
