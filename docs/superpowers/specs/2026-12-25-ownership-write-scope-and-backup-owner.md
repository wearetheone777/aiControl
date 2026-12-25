# 归属写入的隐形失效：write_owner 空操作 + 备份还原归属口径（设计稿，2026-12-25）

配套计划：`docs/superpowers/plans/2026-12-25-ownership-write-scope-and-backup-owner.md`。
工作树：`.worktrees/feat-ownership-write-scope-20251225`，分支 `feat/ownership-write-scope-20251225`，基于 dev `98bf8c2`。

本批只修「管理员归属审计续批」（fddbbfc）盘点时发现的两个后续问题，不重做盘点。

## 1. 缺陷形状（已确认，不再复述盘点过程）

### 缺陷 A：`db.owner_scope(None, write_owner=X)` 对原生 SQL INSERT 是空操作

- 作用域变量两个：`_owner_var`（读过滤 / 写归属的统一 owner）与 `_write_owner_var`（管理员读全部时的写入归属）。
- `db_scope.rewrite()` 的第一道闸门是 `_scope_active() = AUTH_MODE == "multi" and _owner_var.get() is not None`。
  管理员作用域是 `owner_scope(None, write_owner=管理员id)` → `_owner_var` 为 None → **整条重写链路不激活**。
- 于是 `db.insert()` 按 `write_owner()` 写行（它自己在 `insert()` 里补 owner_id 列），
  而 `db.execute("INSERT INTO ...")` 这类原生 SQL 落到表默认值 `owner_id DEFAULT 0`。
- 后果：调用方以为「我显式指定了归属」，实际行落到 0；multi 下 owner=0 的行谁都读不到（require_owner_scope 拒绝 0），
  是**隐形失效**，而且没有日志、没有异常，最容易被下一个人再踩一次。
- 触发面不止一处：`web.py` 的 `@endpoint` 对管理员会话就是 `owner_scope(None, write_owner=管理员id)`
  （`request_owner()` 返回 `(None, session_owner_id)`），所以**所有管理员调用的接口**都在这个作用域里。

### 缺陷 B：备份还原的归属口径不一致

同一份备份、同一次还原，三张表的归属规则各不相同（multi 管理员还原时）：

| 表 | 还原写法 | 实际 owner |
|---|---|---|
| accounts | `db.insert()` → `write_owner()` | 还原者（管理员） |
| settings | 原生 INSERT，参数里显式 `db.write_owner() or 0` | 还原者（管理员） |
| custom_platforms | 原生 `INSERT OR REPLACE`，**没有 owner_id 列** | 表默认值 0 |
| 历史表 | `db.insert()` | 还原者（管理员） |

另外：备份文件里**完全不留原 owner_id**（`_account_rows` / `_custom_rows` / `_proxy_rows` / `_history_rows` 都不导），
所以「这份备份是谁的数据」这个事实在导出那一刻就永久丢了。

## 2. 条目 1：让 write_owner 真的生效，还是让它报错

### 方案对比

**方案 (a)：原生 INSERT 也吃 write_owner**（在写事务的 SQL 重写里补 owner 列）

- 语义：`write_owner` 显式给出时（含显式 0），原生 `INSERT INTO <owned_table>` 自动补 `owner_id` 列并用该值；
  SELECT / UPDATE / DELETE 仍然按管理员口径「读全部」，不加 owner 条件。
- 影响面：
  - 管理员会话下所有原生 INSERT 的落库归属从 0 变成管理员自己（notifications / account_profiles /
    custom_platforms / balance_* 等）。0 在 multi 下是孤儿行，变成管理员是**唯一可能的正确方向**，
    也不会覆盖任何真实数据（owner=0 的行没有主人，改不改都不影响别人）。
  - **显式写全局行的地方不受影响**：网关设置 / 网关池 / 认证初始化都把 owner_id 写成字面量或显式参数
    （`INSERT INTO settings (owner_id, ...) VALUES (0, ...)`、`INSERT ... VALUES (?,?,0,?)`），
    重写跳过「列清单里已有 owner_id」的语句，这些仍然是 owner 0。
  - single 模式不受影响：`owner_scope` 在 single 下 write_owner 恒为 None，闸门不触发。
  - 风险点：`INSERT ... VALUES (...),(...)` 多行与「VALUES 之后还有占位符」的形态无法安全插入参数，
    必须 fail-closed 报错。全仓 grep 过所有原生 INSERT：全部是单行、显式列清单、无尾随占位符
    （`auth._transfer_data` 的 `INSERT OR IGNORE ... SELECT` 形状不同，不进这条路径）。
- 代价：行为面变宽，需要跑全量测试当证据。

**方案 (b)：保持空操作但改成显式报错 / 断言**

- 语义：管理员作用域下，「原生 INSERT 进 owned 表且没有 owner_id 列」→ 抛 ValueError（500）。
- 影响面：所有管理员接口里这类 INSERT 立刻 500（notifier 落通知、switcher 落 account_profiles、
  备份还原落 custom_platforms 等）。等于**把静默的数据错误换成线上的功能故障**，范围比 (a) 更大且更难收。
- 只加「运行时断言 + 注释」的软 (b)：误用依旧不会被发现（生产不开断言），缺陷等于没修。

### 选择：(a)，但只对「显式给出 write_owner」的作用域生效

理由：
1. 只有显式声明了归属、却没生效的那批调用被改变，这正是缺陷本身；没声明 write_owner 的作用域（如
   `owner_scope(None)` 的管理内务、后台调度线程）保持原样落 0，不制造新的语义。
2. (b) 的影响面是「管理员接口批量 500」，比 (a) 的「孤儿行改归管理员」严重得多。
3. `db_scope.py` 本批在禁改清单里，实现放在 `db.py` 的 `_scope_sql()`（`_exec` 与 `_ScopedConnection.execute`
   的共同入口）——只在 draft 一侧补一处，不动 `db_scope` 的既有行为。
4. fail-closed：解析不了的 INSERT 形态（多行 VALUES、尾随占位符）直接抛 ValueError，不静默退回 0，
   与 `db_scope` 既有口径一致。

### 确定的语义表

| 作用域 | 原生 INSERT（owned 表，列清单无 owner_id） |
|---|---|
| single 模式（任意写法） | 不接管，落表默认值 0（与改动前逐字节一致） |
| `owner_scope(5, write_owner=5)` | `db_scope` 既有路径补 owner_id=5（不变） |
| `owner_scope(None, write_owner=7)` | **本批修复**：补 owner_id=7 |
| `owner_scope(None, write_owner=0)` | 补 owner_id=0（显式全局行，与默认值同值；`test_scope_hardening_custom` 依赖这条） |
| `owner_scope(None)`（未声明归属） | 不接管，落 0（读全部、不接管写归属，docstring 写明） |
| 语句列清单已含 owner_id | 一律不动（全局行 / 显式归属由调用方负责） |
| 多行 VALUES / VALUES 后仍有占位符 | 抛 ValueError（不静默落 0） |

## 3. 条目 2：备份还原归属口径统一

### 三种方案与影响面

**方案 1：统一到 owner 0（三张表都落 0）**

- 改动最小（把 accounts / settings 改成写 0）。
- 但 multi 下 owner=0 谁都读不到：管理员还原完自己的账号变成孤儿行，面板上「还原成功 0 个账号可见」。
  **等于丢数据**（行在库里，用户用不了）。否决。

**方案 2：统一到「执行还原的人」（accounts/settings 现在已经是这个口径）**

- 改动：只把 `custom_platforms` 那一句补上 owner_id，规则写成「`db.write_owner() or 0`」，与紧邻的 settings 写法逐字一致。
- 兼容：single 模式 write_owner 恒 None → 0，与旧行为完全一致；旧格式备份（无 owner 字段）照常还原，不需要分支。
- 数据：不丢。还原者拿到的行自己看得见、能继续用；不会写到别人（原 owner）名下。
- 语义：跨机器/跨人搬运时按「搬到谁那儿就归谁」，这本来就是备份的用途（迁移设备、迁移实例）。

**方案 3：备份带 owner_id 精确还原**

- 需要在每张表还原时把源 owner 写进去，且 `_clear` / merge 去重 / 行数核对都要按 (owner, key) 复合口径重算。
- 风险：管理员 B 还原 A 的备份时，会往 A 的命名空间里塞行——B 看不见自己刚还原的数据（面板表现为什么都没发生），
  且 merge 去重键（平台+别名 / key）是 per-owner 的，同 key 会在两个 owner 下并存，产生**同一份备份两份配置**。
  多用户隔离口径（require_owner_scope 只认当前 owner）直接失效。
- 结论：**改动最大、风险最高、还会制造看不见的数据**。否决作为还原口径。

### 选择：方案 2 + 备份里「记录但不改写」原 owner

- 还原口径：统一走 `db.write_owner() or 0`（= 还原者本人；single / 无作用域=0）。
- 备份格式：`accounts` / `custom_platforms` / `proxies` / 历史表行**新增可选字段 `owner_id`**（导出时的源 owner）。
  - 只读不写：还原时不拿它决定归属（方案 3 的坑都在这儿），只在 summary 里给出 `source_owners` 与
    `owner_note`（「备份原属 owner 0，本次按还原者 1 归属」），让「这份备份是谁的」不再永久丢失。
  - 格式兼容：**VERSION 保持 2**。新增字段是可选增量：旧代码读到多余的 key 会忽略；新代码遇到没有该字段的
    旧备份（v1 / v2 早期）按 `None` 处理，不报错、不校验、不影响还原。不改 `SUPPORTED_VERSIONS`。
  - 历史表校验不改：`_validate_history_payload` 只看 schema 列（不含 owner_id），多余字段自动忽略。

## 4. 不变量（本批不得破坏）

- single 模式逐字节不变：所有改动都在「multi 且显式 write_owner」或「备份字段增量」上。
- 管理员「读全部」不变：不激活的 SELECT / UPDATE / DELETE 仍然不加 owner 条件。
- `db.py` 的 SCHEMA 与 `migrate()` 一行不动；`db_scope.py` / `auth.py` / `web.py` / `gateway/**` / `adapters/**` 不动。
- 主库与任何 `.bak` / incident 留档不读不写；还原实验一律用测试构造的备份。
- 不改版本号 / CI / 依赖 / 对外 API 形状（只有 summary 增字段）。

## 5. 本批明确不做

- 不给已有 owner=0 的存量行做数据迁移（改归属语义要迁移，但那是独立条目，需要主控拍板口径与范围）。
- 不动 `_protected_account_ids` / `_clear` 的既有行为（除 custom_platforms 的归属列）。
- 不把 write_owner 推广到 UPDATE / DELETE（管理员改别人的行本来就是故意行为，加约束会破既有功能）。
