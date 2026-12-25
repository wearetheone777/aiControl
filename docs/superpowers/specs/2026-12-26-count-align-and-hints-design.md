# 计数口径对齐与多账号提示（2026-12-26 批）

本批三个条目：① `optional_backfill_pending.conflicts` 与回填侧三分口径对齐；② 多账号 `assign-owner`
的命令级退出码与逐账号码差异在 CLI 文本里说清；③ 一处稳健性缺陷（`doctor._notify` 读失败被当成「没配置」）。

设计参考：`docs/superpowers/specs/2026-12-26-cli-exit-and-count-design.md`（四值退出码与
`same_batch_dup` 拆出）、`2026-12-25-assign-owner-batch-tool-design.md`（assign-owner 批量工具）。

## 一、只读实测：conflicts 现在到底数了什么

在工作树 `backend/tests/.testdata` 上造了四种形态（一次性探针，跑完删除），同一次读取里同时看
`db.optional_backfill_pending()` 与 `db.run_optional_backfill("point_ledgers")`：

| 形态 | 0 号行 | 属主行 | 真跑：backfilled / merged / same_batch_dup | pending：collectable / conflicts |
|---|---|---|---|---|
| A 并入已有属主行 | 1 | 有同键 | 0 / 1 / 0 | 1 / 1 |
| B 同批两条互并 | 2 | 无 | 1 / 1 / 1 | 2 / 1 |
| C 同批三条同键 | 3 | 无 | 1 / 2 / 2 | 3 / 2 |
| D 三条同键 + 属主行 | 3 | 有同键 | 0 / 3 / 0 | 3 / 3 |
| **合计** | **9** | — | **2 / 7 / 3** | **9 / 7** |

结论（实测，不是推断）：
- `conflicts` **总数与真跑的 `merged` 逐项相等**（7 = 7），这部分本来是对的；
- 但它把两种合并挤成一个数：**7 = 并入已有属主行 4（A + D）+ 同批互并 3（B 的第二条 + C 的两条）**，
  而 `same_batch_dup` 的真值是 3 — 读 `conflicts` 的人无法判断「这 7 行里有没有同一笔被算了两次」；
- 预检 `multi_switch_preflight._optional_backfill()` 早已按三分报数（`conflicts` = 并入已有属主行、
  `same_batch_dup` = 同批互并），**db 这是唯一一处没对齐的地方**。

## 二、条目 1 的选法：按三分补只读字段（纯加法）

`db.optional_backfill_pending()` 的每张表与合计各补三个字段，`conflicts` 保留且语义不变：

| 字段 | 语义 | 与真跑结果的关系 |
|---|---|---|
| `backfilled`（新） | 本批会被「转走」的 0 号行 | = 真跑 `backfilled` |
| `merged_into_owner`（新） | 并进**库里已有**属主行（0 号行内容不保留） | = 真跑 `merged - same_batch_dup` |
| `same_batch_dup`（新） | 同批同天然键的第二条及以后，并进本批先被转走的那条 | = 真跑 `same_batch_dup` |
| `conflicts`（既有） | **合计** = merged_into_owner + same_batch_dup | = 真跑 `merged` |
| `collectable`（既有） | 全部能处理的 0 号行 | = `backfilled + conflicts` |

不变量（测试锁定）：`collectable == backfilled + merged_into_owner + same_batch_dup`、
`conflicts == merged_into_owner + same_batch_dup`、以及三个新字段与同库真跑 dry-run 逐项相等。

判定顺序必须与写入侧一致：**先看「本批是否已转走同键载体」，再看「库里是否已有属主行」**。
写入侧 `_optional_backfill_rows()` 的 `carriers` 只记真正转走的行，且 `same_batch` 优先于 `twin`；
若把「有 twin 的行」也记进载体集合，形态 D 的三条会被错记成同批互并（实测应为 0）。

字段名不叫 `merged`：真跑结果里的 `merged` 是**合计**（含同批互并），沿用会造成同名不同义。

### 文本展示
- `doctor` 的 `migration` 项：在既有「可被回填收掉 N 行」之后**追加**一句三分分解（仅当可选两表有合并行时），
  既有子串（「可被回填收掉」「2 行」「backfill-legacy」）一律不动。
- `doctor` 的 `backfill_optional` 下一步：`可转移 X / 合并 Y` 保留（既有测试按它锁定），有合并时追加
  `（并入已有属主行 A / 同批互并 B）`；删掉「同批互并的条数由 preflight-multi 第五节给出」这句
  ——现在本命令自己就给出，不必跨命令凑数。

## 三、条目 2：多账号 assign-owner 的码差异提示

命令级退出码 = 各账号码的 max（3 > 2 > 1 > 0），审计里却是逐账号的 `detail.exit_code`。
`--account` 给多个时，在**非 `--json`** 文本末尾加一行（`--json` 结构一个键都不改）：

> 本次共 N 个账号：码 0 的 a 个 / 码 1 的 b 个 / 码 3 的 c 个；命令级退出码取最严重值，所以是 X。
> 审计按账号分开记：改动过的账号各一条 account_owner_assign，每条 detail.exit_code 是它自己的码
> （apply 时才写；dry-run 不写审计）。不要用命令级 X 反推每个账号都成功。

单账号不打印这行（没有差异可讲，也不给既有输出添噪音）；`--json` 分支完全不进这段。

## 四、条目 3：`doctor._notify` 读失败被当成「没配置」

现状（`services/doctor.py::_notify`）：渠道列表用一次列表推导读完，任何一个渠道的 `configured()`
抛异常就整体落空，随后按 `configured = []` 继续走，于是**同一次报告里出现两条 key 都是 `notify` 的检查项**：
一条说「渠道配置读取失败」，紧接着一条说「没有配置任何通知渠道」并建议「去配一个」——结论自相矛盾，
且把「读不出来」误判成「没配置」。`_host` / `_backups` / `_gateway` 的同类分支都是「记一条并 return」，
只有这里继续往下走。

修法：逐渠道捕获，把失败的渠道名与异常类型收进 `broken`；
- 有失败 → 只出一条 `notify` warn：「N 个渠道配置读取失败：<名字>（异常类型）；其余 M 个已配置」，
  并明说「读不到的渠道不代表没配置」；
- 没有失败且确实一个都没配 → 仍出既有的「没有配置任何通知渠道」（该字面量被 `test_i18n` 按源码检查，保留）；
- 全部正常 → 原有 ok 条目不变。
渠道列表本身都读不出来时，也只报一条「读取失败」，不再补「没有配置」。

## 五、不做什么

- 不改 `_backfill_owner_rows` / `assign_account_owner` / `_optional_backfill_rows` 的写入与合并逻辑；
- 不改任何既有审计键与取值；不给 `optional_backfill_pending` 加 id 列表（只读计数，够用）；
- 不改 `--json` 结构（items 1/2/3 都只动文本或只读字段）；
- 不登记 F 编号，不做版本号 / CI / 依赖改动。

## 六、验证

1. 新增 `backend/tests/test_count_align_and_hints.py`：三分不变量 + 与真跑 dry-run 逐项相等 +
   与 `preflight-multi` 第五节同口径 + 多账号提示行（含 `--json` 无该行、结构不变）+ `_notify` 回归。
2. 工作树内全量 `python -m pytest tests -q`（`AICTRL_DATA_DIR=backend/tests/.testdata`），
   基线 2848 项，仅 `test_deploy_template::test_install_script_syntax_and_wiring` 环境性失败。
3. 既有测试断言不改（新字段/新文本一律追加，或在有合并时才追加）。
