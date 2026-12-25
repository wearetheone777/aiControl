# 2026-12-26 CLI 退出码可判 + 可选回填「同批互并」计数口径（设计）

## 1. 背景与上批登记

上一批（`2026-12-25-dryrun-guard-and-multiuser-runbook-design.md`）明确登记了两条「未修」：

1. `cli.cmd_backfill_legacy` **任何结果都 `return 0`**（包括 `skipped="failed"`），脚本无法从退出码发现失败；
   而 `assign-owner` 已经是「有 `skipped` 就 `return 1`」，两者风格不一致。
2. `db._optional_backfill_rows` 的 dry-run 把「同一批里同天然键的第二条」计成 `merged`，
   而 `--apply` 对这类行**既不合并也不删**（留在 0 号），导致 dry-run 报数与 apply 结果不一致。

本批逐条复现后分成三个条目（条目 1 = 退出码，条目 2 = 条目 2 原登记项的查证与口径修正，
条目 3 = 复现过程中查实的另一处真实报数错）。

## 2. 条目 1：backfill-legacy 的退出码

### 2.1 现状（证据）

`backend/app/cli.py::cmd_backfill_legacy` 三条出口都是常量：

| 情形 | 现在返回 | 应当反映 |
|---|---|---|
| `--json` 分支 | `return 0` | 同下 |
| 文本分支（含 `skipped="failed"`） | `return 0` | 失败必须非 0 |
| 库文件不存在 | `return 2`（已正确） | — |

### 2.2 决策：一套四值退出码，两个子命令共用

| 码 | 名字（cli 常量） | 含义 | backfill-legacy 触发条件 | assign-owner 触发条件 |
|---|---|---|---|---|
| 0 | `EXIT_OK` | 该做的都做了，或压根没有候选行 | 无 `failed`，且没有「阻断型」行 | 没有 `skipped` |
| 1 | `EXIT_SKIPPED` | 有「该处理却没处理」的行 | 行级 `no_owner` / `no_account` > 0，或步骤级 `skipped="owner_scope"` | 任一结果带 `skipped`（`failed` 除外） |
| 2 | `EXIT_MISSING_DB` | 库文件不存在（**不建空库**） | 开头 `Path(config.DB_PATH).exists()` 为假 | 同左 |
| 3 | `EXIT_FAILED` | 至少一步整批失败（异常回滚） | 任一结果 `skipped="failed"` | 任一结果 `skipped="failed"` |

**为什么 `skipped_no_ref` 不算阻断**：`point_ledgers` 里 `ref_id=''` 的历史行**设计上永不动**
（没有可靠天然键，合并就是真丢流水）。如果把它算成非 0，则线上库每一次合法运行都会返回 1，
脚本反而失去判据。它照常报数，只是不影响退出码。
**为什么 `missing_table` 不算阻断**：表不存在 = 这张表还没有可回填的东西（新库常态），无事可做。

**与 assign-owner 对齐**：assign-owner 的历史口径是「任何 `skipped` → 1」，本批保留（既有测试
`test_cli_json_shape_and_ambiguity_exit_code` 锁的就是歧义 → 1），只补一个区分：`skipped="failed"`
（异常回滚）从 1 改为 **3**，与 backfill-legacy 的「失败」同码。两边共用 `_EXIT_TEXT` 文案表，
`--help` 的 epilog 由同一个常量 `EXIT_CODES_HELP` 生成，跑 runbook 的人只看 `--help` 就能对上。

**`--json` 同步**：payload 增加 `exit_code` 字段，与进程退出码同值（脚本二选一都能判）。

### 2.3 先红后绿的测试

- 逐情形取真实返回值：`cli.main([...])` 的 int 返回值 + 一个 `subprocess` 用例证明
  `sys.exit(main())` 在真实进程里就是这个码（`python -m app.cli backfill-legacy` → 1）。
- `--help` 必须出现「退出码」字样，且详细文案来自 `cli.EXIT_CODES_HELP`（防止文档与实现漂移）。

## 3. 条目 2：同批互并的计数口径（原登记项的查证）

### 3.1 复现尝试（结论：原登记描述不成立）

探针（工作树内 `tmp_probe_dup.py`，跑完即删）在临时库上造 `point_ledgers` 两条同
`(account_id, ref_id)` 的 0 号行，分别 dry-run 与 apply：

```
DRY1   {'candidates': 2, 'backfilled': 1, 'merged': 1, 'merged_ids': [2]}
APPLY1 {'candidates': 2, 'backfilled': 1, 'merged': 1, 'merged_ids': [2]}
ROWS1  [(1, 7)]                       # 第二条被并进第一条并删除，第一条归给 owner 7
```

原因在代码里很清楚：`--apply` 对第一条执行 `UPDATE ... SET owner_id = owner`；第二条的
`_optional_backfill_twin` 按 `(account_id, ref_id, owner_id=owner)` 查询**就在同一事务里命中刚被
转走的第一条**，于是走真正的合并 + `DELETE`。dry-run 用 `seen` 复现同一效果。
即「apply 既不合并也不删」在可达数据上不成立（`duplicate_in_batch` 且 `twin is None` 才不写，
而这条分支在 apply 里要求属主行按天然键查不到，只有天然键为 NULL 这类脏键才可能触发，
而 `ref_id` / `checkin_date` 在 SCHEMA 里都是 `NOT NULL`）。

### 3.2 仍然要修的那一半：`merged` 混了两种完全不同的合并

`merged` 现在同时表示：

- **A 并进已有属主行**：0 号行的数值被丢弃，属主行留 `change / balance_after / reason`；
- **B 同批互并**：0 号行并进「本批刚被转走的另一条 0 号行」，那条随后成了属主行。

B 的真实结果不是「数据被丢弃」，而是「这两条其实是同一笔」。审计与 runbook 只写 `merged` /
`merged_ids` 时，回退清单会被读成「这些行内容丢了」——实际没有。而且 operator 看到 `merged=1`
无法判断是「撞上已有属主行」还是「0 号行内部重复」，两者处置完全不同。

### 3.3 决策：只改报表口径，不动写入行为（按任务首选）

- `_optional_backfill_result` 与 `_optional_backfill_rows` 的骨架新增
  `same_batch_dup` / `same_batch_dup_ids`，是 `merged` / `merged_ids` 的**子集**
  （`merged` 语义与数字不变 → 既有断言 `merged == 1` 不动）。
- 判定：本批已把某条 0 号行转走（成为「载体」）时记下 `carriers[(account_id, 天然键)] = id`；
  之后同键的行 `key in carriers` → 记 `same_batch_dup`（dry-run 与 apply 用同一条件，
  因为 dry-run 里载体仍是 0 号、apply 里载体已归位，但「本批是否已有载体」两边一致）。
- `--apply` 的写入代码与顺序**一行不改**（合并进 twin + DELETE）。
- CLI 文本、`--json` 与预检报告都给出这个子计数，不再把这类行说成「与属主行重复」。
- **审计 payload 本批不动**（`legacy_ledger_backfill` / `legacy_checkin_backfill` 的既有键与语义保持原样，
  `merged_ids` 仍是「被合并掉的 0 号行 id」）：审计是回退依据、也是既有解析口径，新增字段属于改数据格式，
  按项目红线要先问用户。所以只在 runbook 第 7.3 节写清「`merged_ids` 里属于同批互并的那些 id 内容并没丢，
  它们并进了载体」，并用测试锁住审计 payload 没有多出字段。
- 文档（runbook + `--help`）写清：**这类行最终落在属主名下，不会留在 0 号**。

### 3.4 契约测试（锁定「计数 ↔ 真跑结果」）

- 两条同键 0 号行：dry-run 与 apply 的 `backfilled / merged / same_batch_dup / merged_ids /
  same_batch_dup_ids` 五项逐项相等；`candidates == backfilled + merged + skipped_no_ref +
  no_account + no_owner`（计数不漏行）；真跑后表里只剩载体、`owner_id = OWNER`、
  `same_batch_dup_ids` 里的 id 已不存在于 0 号；审计 detail 同数字。
- 一条属主行 + 一条同键 0 号行：`merged = 1` 但 `same_batch_dup = 0`（口径区分）。
- 跳过态（`missing_db`）也要有这两个键且为 0（返回结构稳定，调用方不必分支）。

## 4. 条目 3：预检把同批同键的两条都算成「转移」（真实报数错）

### 4.1 缺陷

`services/multi_switch_preflight.py::_optional_backfill()` 是**第二份手写的 dry-run 判定**
（为保持 `mode=ro` 纯只读，不复用 `db`）。它对每条 0 号行各自查一次属主行：

```
info["backfillable"] += 1
twin = SELECT 1 ... WHERE account_id=? AND 天然键=? AND owner_id=owner
if twin: info["conflicts"] += 1
```

同批两条 0 号行同天然键时，两边查 `twin` 都是 `None`（预检一行都不写），于是
`backfillable = 2, conflicts = 0` → `render()` 打出 **「转移 2」**；而同一份库上真跑
`backfill-legacy --apply` 的结果是 **1 转移 + 1 合并**。runbook 第 4 步让 operator 照预检的
「转移 / 合并」判读，这条数字是错的（也是本批唯一复现成功的「dry-run 报数 ≠ apply 结果」）。

### 4.2 修法（同样只改报表口径）

- 按 `(account_id, 天然键)` 记本批已出现的键：第一次出现算「转移候选」，之后同键的算
  `same_batch_dup`（与 `db` 条目 2 的口径一致）。
- `info` 新增 `same_batch_dup`；`backfillable` 语义保持「可处理行数」（含互并行），
  `conflicts` 语义保持「并进已有属主行」——向后兼容，既有断言
  （`test_preflight_reports_optional_backfill_opportunities` 的 `backfillable == 1`）不动。
- `render()` 的第五节改成三分：`转移 X / 并入已有属主行 Y / 同批互并 Z`（Z 为 0 时不显示），
  并加一句「同批互并的行会并进本批先转走的那条，最终同样落在属主名下」。

### 4.3 契约测试

同一份库上：预检 `backfillable - conflicts - same_batch_dup` == `db` dry-run 的 `backfilled`，
`conflicts + same_batch_dup` == `merged`；真跑 apply 后逐项相等，且只剩一条归位行。
再加一条「有属主行 twin」的用例，锁住 `conflicts` 没有被误算成 `same_batch_dup`。

## 5. 边界（本批不做）

- 不改 `_backfill_owner_rows` / `_BACKFILL_TABLES` / `owner_zero_census()` / assign-owner 与可选回填的
  **写入与审计口径**（只加报表字段）；不改 `--apply` 的写入顺序与合并函数。
- 不修上一批登记的另两项：`preflight.BACKFILL_TABLES` / `OPTIONAL_TABLES` 手抄常量（当前与 `db` 一致，
  有漂移风险但不是现存缺陷）、`doctor._secret_key` 在缺库时建空库（doctor 的语义是「检查这个库」，
  `cmd_doctor` 之前已经跑过 `init_db()`）。两条继续留在待登记清单。
- 不动 8123 进程、`frontend/**`、`gateway/**`、`adapters/**`、`api/backup.py`、`seed.py`、`switcher/**`、SCHEMA；
  不在线上库执行任何写操作。
