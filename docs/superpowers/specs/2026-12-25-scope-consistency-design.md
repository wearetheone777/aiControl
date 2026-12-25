# 作用域与归属一致性收尾 — 设计稿

日期：2026-12-25
任务：aiControl 作用域与归属一致性收尾（3 条目）
分支 / 工作树：`feat/scope-consistency-20251225` / `.worktrees/feat-scope-consistency-20251225`
基线：dev HEAD `4787384`

## 背景

上一批（`4787384`）补齐了 5 张归属表（proxies、gateway_model_rules、qwen_task_records、
xhx_task_records、qoder_rotations）的转移 / 清空 / 孤儿扫描，并新增 `auth.require_owner_scope`
守卫；但留下三处需要收尾的问题：

1. `db_scope._unrecognized` 用「全文扫受管辖表名」检查无法识别的表引用，
   `gateway_model_rules` 的列名 `accounts` 与表名 `accounts` 撞车 → owner 作用域内写该表直接
   fail-closed 抛 `ValueError`（`db_scope.py` 当轮禁改）。
2. 归属表集合与 `db.OWNED_TABLES` 需要再核：是否还有表漏进集合、是否每张表真有 `owner_id`、
   是否有「有 owner_id 但语义上是全局共享」的表被按用户隔离。
3. `require_owner_scope` 定义了但没有任何调用方；需要只读盘点 API / services 中所有
   `db_scope` / `owner_scope` 入口，找出「owner 缺失就放行」的路径。

## 探针复现（隔离工作树 `.testdata`，不碰真实库）

- `db_scope`：`with db.owner_scope(11, write_owner=11): db.insert("gateway_model_rules", {... "accounts": "[]"})`
  → `ValueError: owner 作用域下无法识别的业务表引用：accounts`；`UPDATE ... SET accounts = ?` 同样报错。
- `OWNED_TABLES` 22 张表逐张 `PRAGMA table_info`：全部有 `owner_id` 列；
  `set(_TRANSFER_TABLES) | {"settings", "custom_platforms"} == set(OWNED_TABLES)`；
  `_ORPHAN_TABLES` 与 `OWNED_TABLES` 相等；`_purge_data` 覆盖 22 张（由既有测试锁定）。
- `auth.initialize()` 老数据回填：只遍历 17 张表（手写清单），漏掉 5 张归属表；
  预置 owner_id=0 的 `proxies / gateway_model_rules / qwen_task_records / xhx_task_records / qoder_rotations`
  在初始化后仍是 owner_id=0。同一轮回填把 `settings` 里 owner_id=0 的全部行划给管理员，
  `gateway_enabled / auto_backup_time / sync_* / inbound_secret / httpdns_* / gateway_state` 这类
  整台设备 / 网关共享配置被挪到管理员名下 → 全局读取（owner 0）读不到、普通用户也看不到。
- `lotteries`（平台抽奖配置）：启动时 `seed.ensure_platform_lotteries()` 在无作用域下创建 owner_id=0 行；
  owner11 作用域里 `SELECT * FROM lotteries` 返回 `[]`（看不到平台配置）；A 建的抽奖活动 B 也看不到。
- `qoder_rotations`：表有全局唯一 `UNIQUE (run_date, device_key)`，但行按 owner 隔离；
  owner11 写入 `(2026-12-25, "default")` 后，owner22 同日同设备插入报
  `IntegrityError: UNIQUE constraint failed`。

## 条目 1：db_scope 列名 / 表名歧义

**目标**：既正确识别受管辖表，又正确处理列名与表名同名；不靠白名单绕过。

**方案**：把 `_unrecognized` 从「全文扫单词」改成「按 SQL 位置判定表名 / 列名」：

- `_table_refs(sql)`：在 `_strip_literals` 后的等长掩码文本上跑 `FROM/JOIN` 正则，返回
  `(表名, 别名, 起止位置)`；`_table_alias` 复用它（同时修掉字面量里出现 "FROM accounts" 的误判）。
- `_unrecognized(sql, tables)` 的判定：
  - 表位置 = `_HEAD`（INSERT/UPDATE/DELETE 目标表）或 `_table_refs` 捕获的表名；命中即放行。
  - 引号 / 方括号 / 反引号包起来的受管辖表名：一律拒绝（保持 fail-closed）。
  - 词法扫描（单词 + 括号 / 点 / 逗号 / 等号），按关键字切换子句
    （SELECT / FROM / JOIN / INTO / SET / WHERE / ON / GROUP / ORDER / HAVING / VALUES / RETURNING / CONFLICT）；
  - 非表位置出现受管辖表名时，只有以下「列上下文」放行：
    * `别名.列名`（点前是已识别的表名 / 别名）；
    * `表名.列名`（点前是已识别的表名 / 别名，且表名在 FROM/head 里出现过）；
    * 子句属于列表达式上下文：SELECT / SET / WHERE / ON / GROUP / ORDER / HAVING / RETURNING；
    * INSERT 的列清单括号内（INTO 之后、括号深度大于 INTO 时的深度）；
    * ON CONFLICT 列清单括号内。
  - `主键/模式` 限定（`main.accounts`）、逗号连接（`FROM accounts a, tasks t`）等仍 fail-closed。
- 表名出现在 FROM 子句里但不是已识别表位置（如逗号连接、`FROM users, accounts`）：拒绝。

**回归测试**（`tests/test_scope_consistency_db_scope.py`）：
- `rewrite`：INSERT / UPDATE / SELECT 带 `accounts` 列不再抛错且 owner 条件 / 参数正确；
- 仍拒绝：引号表名、逗号连接、子查询、schema 限定；
- 集成：multi 模式 owner A 下 `model_rules.create/update/apply` 成功、该行 owner_id=A；
  owner B 读不到（`list_rules() == []`、`get()` 抛 `LookupError`）。

## 条目 2：归属表集合与 OWNED_TABLES 一致性

**核对结论**：
- 22 张受管辖表全部有 `owner_id` 列（schema 自带或 `_MIGRATIONS` 补列），无「进了 OWNED_TABLES 却没列」。
- `_TRANSFER_TABLES` + settings/custom_platforms、`_ORPHAN_TABLES`、`_purge_data` 已覆盖 22 张，
  但都是手写清单；`initialize()` 老数据回填还停在 17 张旧清单 → 漏 5 张归属表。
- `initialize()` 回填把 settings 的全局配置键一起划给管理员 → 共享设备配置在被按用户归属后
  全局读取读不到（网关设置、自动备份、同步、HTTPDNS、入站密钥等失效）。

**修复**（`services/auth.py`）：
- 新增 `_OWNED_TABLES = tuple(sorted(db.OWNED_TABLES))` 作为唯一口径；
  `_TRANSFER_TABLES` 由它派生（排除 settings / custom_platforms 特殊处理），`_ORPHAN_TABLES = _OWNED_TABLES`；
  `initialize()` 回填遍历 `_OWNED_TABLES`（settings 单列）。
- settings 回填保留全局键在 owner_id=0：`gateway_*` 前缀（网关配置 / gateway_state）、
  `settings.GLOBAL_KEYS`、`settings.SYNC_KEYS`、`registration_enabled`、`session_days`；
  其余用户级设置回填给首位管理员。

**识别但本批不改（需动禁改文件，写入待登记条目）**：
- `lotteries`（平台抽奖配置）：语义上是全平台共享配置，却进 `OWNED_TABLES` 按用户隔离；
  启动 seed 的 owner_id=0 行普通用户看不到，A 配的 B 看不到。修复需动
  `db.py` / `api/lottery.py` / `seed.py` / `runner.py`，不在本批允许文件内。
- `qoder_rotations`：`UNIQUE (run_date, device_key)` 是设备全局口径，却按 owner 隔离 →
  多用户同日同设备第二个 owner 插入 `IntegrityError`。修复需动 `db.py` 迁移 / `qoder_rotation.py`。

## 条目 3：作用域内写入路径是否经过守卫

**盘点范围**：`backend/app` 里所有显式 `db_scope` / `owner_scope` / `require_owner_scope` 调用点，
以及不走 `@endpoint` 的裸路由与后台线程入口（完整清单见`plans`文档与最终汇报）。

**结论要点**：
- `require_owner_scope` 在 app 内零调用方（仅上一批单测直接测过它）。
- `@endpoint` 从 `request.state` 取 owner（`getattr` 默认 None）——在 multi 下如果路由是公开接口
  或 state 缺失，`owner_scope(None, None)` 会退化成不过滤；公开接口（auth init/login/register、
  inbound）按设计走无作用域，但其余非 `@endpoint` 入口没有这层兜底。
- 裸路由 `services/official_lottery.py`（`/app/booster`、`/api/dumate/*`）不走 `@endpoint`，
  查询 `accounts` 时没有任何作用域：multi 下 `/app/booster` 甚至不经 TokenMiddleware（非 /api/），
  `/api/dumate/*` 过了登录但不绑 owner → 可按 account_id / 默认第一个账号跨 owner 使用百度搭子凭据。
  本批只读盘点列出（文件禁改），写入待登记条目。
- `services/gateway/model_rules.py` 写入路径（create/update/remove/apply）没有归属守卫：
  multi 下若在无作用域时被调用，`db.insert` 不补 owner_id，会落成 owner_id=0 的行。
  **本批修复**：写入口调用 `auth.require_owner_scope(db.write_owner())`（single 放行；multi 缺失抛 403）；
  读路径不加强制守卫（网关转发在无作用域事件循环里调用 `blocked_rule`，要读全部规则）。
- 其余服务入口（gateway pool / config、auth 孤儿操作、notifier 跨 owner 扫描、task_service 全局巡视、
  settings / sync 设备作用域、proxy_service 按账号 owner、credit_service 按请求 owner、
  login_service 捕获发起人 owner、custom_service 无作用域回落、checkins 流式重绑）逐条判断见报告；
  其中 `credit_service.sync_expiries` 管理员调用时用写 owner（管理员 id）给别人的账号写子表行、
  `custom_service.get/template_for` 无作用域时按 key 跨 owner 取行、`login_service` 无作用域启动时
  捕获 (None, None) 等归为遗留风险清单。

## 约束

- 只改 `backend/app/db_scope.py`、`backend/app/services/auth.py`、`backend/app/gateway/model_rules.py`；
  只新增 `backend/tests/test_scope_consistency_*.py` 与两份 superpowers 文档。
- 不改其它 services / api / adapters / 既有测试 / conftest / frontend / docs 既有文件 / scripts。
- 只在隔离工作树内跑 pytest；`AICTRL_DATA_DIR` 用 `.testdata`；不设 `AICTRL_ALLOW_DATA_RESET`；
  不 push、不改版本号 / CI / 依赖 / 对外 API 形状。
