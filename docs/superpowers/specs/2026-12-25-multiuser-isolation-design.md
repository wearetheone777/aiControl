# 多用户隔离与权限边界审计 — 设计稿

日期：2026-12-25
任务：aiControl 多用户隔离与权限边界审计（4 条目）
改动文件：`backend/app/services/auth.py`（P11 多用户/权限服务，84 处 owner_id 引用，不在禁改清单）
测试文件：`backend/tests/test_multiuser_isolation_*.py`（只新增）

## 1. 背景与现状

aiControl 的多用户隔离由三层协作实现：

- `backend/app/db.py`：`owner_scope(owner_id, write_owner)` 用 contextvar 绑定当前 owner；
  `OWNED_TABLES` 列出需隔离的业务表；`_scope_active()` 仅当 `AUTH_MODE == "multi"` 且 owner 非 None 时才激活。
- `backend/app/db_scope.py`：`rewrite(sql, params)` 给业务 SQL 自动加 `owner_id` 条件，识别不了就抛
  ValueError（fail-closed）。INSERT 自动补 owner_id，UPDATE/DELETE 加 WHERE 条件。
- `backend/app/web.py`：`TokenMiddleware` 解析会话后把 `request.state.owner_id`（管理员=None 读全部，
  普通用户=自己的 owner_id）、`session_owner_id`、`user` 写入 state；`@endpoint` 装饰器把每个 API 调用
  包进 `db.owner_scope(owner_id, write_owner=write_owner)`，db 层据此自动隔离。

`backend/app/services/auth.py` 是多用户/权限的核心服务：用户与角色、会话令牌、登录限速、审计、
管理员初始化、owner 数据整体转移/清空、全局设置。

## 2. 四个条目的设计

### 条目 1：跨用户数据越权读取（最优先）

**目标**：用户 A 建账号/凭据/签到记录/积分流水/任务运行日志后，用户 B 无法通过接口或服务层读到。

**探针**：建 admin + 用户 A + 用户 B；A 创建账号（含 credential_ref）、触发签到（生成
checkin_records / point_ledgers）、建任务并产生 task_runs。B 依次尝试：
- GET /api/accounts、GET /api/accounts/{A的id}
- GET 签到记录、积分流水、任务运行日志相关接口
- 服务层直调（绕过 HTTP）

**修复**：核对所有按 owner_id 取数的查询都带用户过滤。若发现 auth.py 自身存在不带 scope 的
业务表读取，补 owner 过滤；补全回归测试，覆盖账号/凭据/签到/积分/任务日志五类数据。

### 条目 2：共享资源与管理员边界（归属判定错配）

**目标**：逐项核对归属判定，找出「该私有的被共享了」或「该共享的被当私有了」的错配。

**审计发现**：`db.OWNED_TABLES` 含 22 张表，但 `auth.py` 的 `_TRANSFER_TABLES`、`_ORPHAN_TABLES`、
`_purge_data()` 只覆盖其中 17 张。**proxies、qwen_task_records、gateway_model_rules、
xhx_task_records、qoder_rotations** 这 5 张表被 owner_scope 隔离（私有），却在用户删除
（purge/transfer）时不被转移/清空，留下 owner_id 指向已删用户的孤儿数据；且 `orphan_owners()`
不扫描它们，连检测都检测不到。这是「该私有的被当不存在了」的错配。

**修复**：在 `auth.py` 内把 `_TRANSFER_TABLES`、`_ORPHAN_TABLES`、`_purge_data()` 的表集合
补齐到与 `db.OWNED_TABLES` 完全一致，确保用户删除/转移时所有私有数据都被正确处理。补回归测试：
建用户并在全部私有表写入数据，purge 后断言零孤儿行。

### 条目 3：用户身份在请求链路上的传递（缺归属即拒绝/空，不返回全部）

**目标**：检查依赖归属过滤的函数在参数缺失时的默认行为，避免「缺 owner 退化成查全部」。

**审计发现**：`db_scope.rewrite()` 在 `_scope_active()` 为 False（owner 为 None）时原样返回 SQL，
即「不过滤 = 查全部」。`@endpoint` 包装器从 `request_owner()` 取 owner 并绑 scope，但任何
`request.state.owner_id` 未被设置或为 None 的非管理员路径，都会退化成查全部。

**修复**：在 `auth.py` 增加归属守卫 `require_owner_scope(owner_id)`，在 multi 模式下 owner 为
None/0 时抛 `AuthError(403)`（fail-closed），供需要用户作用域的读取前置校验；并修正
`resolve_session` 对会话 owner_id 的校验，确保普通用户会话的 owner_id 有效（非 0、非 None），
无效则拒绝。补回归测试：在无 owner 作用域下调用应被拒绝/返回空，而非返回全部。

### 条目 4：越权写操作

**目标**：用户 A 不能修改/删除用户 B 的账号、任务或记录；失败返回 403/404，不返回 500 或静默成功。

**探针**：A 建数据，B 尝试 PUT/DELETE A 的账号、任务、记录（含服务层直调）。

**修复**：依赖 db_scope 的 UPDATE/DELETE 已自动加 owner 条件（带不上 owner 的语句 fail-closed 抛错，
被 @endpoint 兜成 500）。核对 auth.py 的写路径，确保跨用户写被挡在 owner 过滤之外、返回 404/403；
补回归测试：B 改/删 A 的资源得到 404，不产生 500 或静默成功。

## 3. 约束

- 只改 `backend/app/services/auth.py`；只新增 `backend/tests/test_multiuser_isolation_*.py`。
- 不改其它 services、api/**、adapters/**、gateway/**、既有测试、conftest.py、frontend/**、docs/**（既有）、scripts/**。
- 所有 pytest 只在隔离工作树内跑；测试 `AICTRL_DATA_DIR` 用 `.testdata`；不设 `AICTRL_ALLOW_DATA_RESET`。
- 不 push、不改版本号/CI/依赖、不删主目录文件。
