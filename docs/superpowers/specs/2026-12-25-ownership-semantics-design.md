# 归属语义错配修复 — 设计稿（2026-12-25）

## 背景与目标

作用域一致性批已确认 `lotteries` 与 `qoder_rotations` 两张表存在**归属语义错配**（探针已复现），本批修复并补回归测试，另对其余 20 张 owned 表做只读盘点。

- 作用域：`db.OWNED_TABLES` 决定哪些业务表在 multi 模式下按 `owner_id` 隔离。
- 隔离机制：`db_scope.rewrite()` 给 SELECT/UPDATE/DELETE 自动补 `owner_id` 条件；`db.insert()` 给 INSERT 自动补 `owner_id`。
- 错配类型：**表的语义是全局/设备级共享，却被放进 OWNED_TABLES 按 owner 隔离**。
- 关键约束：`auth.py` 的 `_OWNED_TABLES/_TRANSFER_TABLES/_ORPHAN_TABLES` 全部由 `db.OWNED_TABLES` 派生（非硬编码），故改 OWNED_TABLES 不会破集合一致性测试。但 `test_scope_consistency_ownership.py::test_initialize_backfills_all_owned_tables_and_keeps_global_settings` 断言 `qoder_rotations` 被 initialize() 回填——即它必须在 OWNED_TABLES 内。该既有测试禁改，故条目 2 不能把表移出 OWNED_TABLES。

## 条目 1：lotteries 平台抽奖配置归属语义修正

### 现状（缺陷）
- `lotteries` 表语义 = **全平台共享的抽奖活动配置**：`seed.ensure_platform_lotteries()` 启动时为有真实账号的平台建 owner=0 的行；`runner._lottery` 按平台查启用中的活动给账号抽奖。
- 但它被登记在 `OWNED_TABLES`，multi 模式下所有查询被强制加 `owner_id = 当前用户`。
- 后果：普通用户看不到启动时建的 owner=0 平台抽奖配置；A 配的抽奖配置 B 也看不到；`runner` 定时抽奖按账号 owner 过滤后查不到平台配置，抽奖动作空转。
- 既有测试对 lotteries 的引用均为单模式功能测试，无 multi 模式隔离断言，移除不会破既有测试。

### 决策：改为全平台共享
- **从 `OWNED_TABLES` 移除 `lotteries`**。此后 `db_scope` 不再对它加 owner 条件，`db.insert` 不再补 owner_id，所有用户共享同一份抽奖配置。
- 表结构保留 `owner_id` 列（迁移已补），但语义上恒为 0（全局标记），不再参与隔离。
- **数据迁移**：库中可能并存 owner=0（平台/种子）与 owner≠0（multi 模式下用户经 POST 创建）的行。迁移把**所有行 owner_id 统一置 0**，保留用户已配的抽奖活动（不丢配置），只是统一为全局口径。幂等：按「是否存在 owner_id≠0 的行」判定，tx() 包裹。
- `lottery_records`（抽奖记录，谁抽了什么）**保持 owner 隔离**——它是用户私有的抽奖历史，与配置表的全局语义不同，不在本条改动。

### 受影响文件
- `db.py`：OWNED_TABLES 移除 lotteries；migrate() 追加 owner 统一迁移。
- `api/lottery.py`、`services/seed.py`、`services/runner.py`：移除后查询自动变全局，行为即正确；补口径注释。

## 条目 2：qoder_rotations 唯一键与 owner 隔离冲突

### 现状（缺陷）
- 表结构：`UNIQUE(run_date, device_key)`（db.py:437）是**设备全局口径**（每台设备每天一条）。
- 但 `qoder_rotations` 在 `OWNED_TABLES` 中，行按 owner 隔离。
- 后果：multi 模式下，A 先写 (run_date, device_key) 的行；B 同日同设备再写时，`_row` 查询按 B 的 owner 过滤看不到 A 的行 → 走 INSERT → 命中 `UNIQUE(run_date, device_key)` → `IntegrityError`（探针已复现）。
- 约束：`test_scope_consistency_ownership.py::test_initialize_backfills_all_owned_tables_and_keeps_global_settings` 断言 `qoder_rotations` 被 initialize() 回填（必须在 OWNED_TABLES 内），该既有测试禁改，故不能把表移出 OWNED_TABLES 做设备全局表。

### 决策：唯一键带上 owner_id（任务明确允许的另一口径），表仍按 owner 隔离
- **口径**：`qoder_rotations` 行按 owner 隔离，唯一键改为 `UNIQUE(run_date, device_key, owner_id)`——每用户每设备每天一条轮换记录。
- **为什么选这个口径**：平台限制是「每台设备每天限领一个账号」，但 aiControl 多用户部署下每个用户是独立租户，轮换协调在本用户账号组内进行；跨用户同设备竞争由平台自身的一设备一账号限制兜底（第二个领取者得到 already/拒绝，不崩溃）。唯一键带 owner_id 直接消除 IntegrityError，且与 initialize() 回填、既有隔离测试完全兼容。
- **改动**：`db.py` SCHEMA 中 `UNIQUE (run_date, device_key)` → `UNIQUE (run_date, device_key, owner_id)`；migrate() 追加表重建迁移（对老库把唯一键改掉，保留 id/owner_id/全部数据）。
- **数据迁移**：老库唯一键 `UNIQUE(run_date, device_key)` 保证每 (run_date, device_key) 至多一行，故重建时加 owner_id 进唯一键不会引入冲突；按「新唯一键是否已存在」判定幂等，重建用 rename→recreate→copy 模式（同 point_expiries 迁移），数据不丢。
- `qoder_rotation.py`：表仍 owner 隔离，`_row/_ensure_row/_update_owner/record/plan/describe` 逻辑不变；补口径注释说明唯一键含 owner_id。

## 条目 3：其余 20 张 owned 表归属语义只读盘点（只看不改）

对移除 lotteries 后剩余的 20 张 owned 表（qoder_rotations 仍在内）逐张核对「实际语义（全局/私有）→ 代码当前口径 → 是否错配」。结论见汇报清单。

## 测试策略（TDD 先红后绿）
- 新增 `backend/tests/test_ownership_semantics_lotteries.py`：
  - multi 模式下，普通用户 GET /api/lottery 能看到平台抽奖配置（owner=0）。
  - A 创建的抽奖配置 B 也能看到。
  - 用户之间不再互相隔离（查询跨 owner 可见）。
  - 迁移：owner≠0 的既有行被统一为 0，配置不丢。
- 新增 `backend/tests/test_ownership_semantics_qoder.py`：
  - 两个 owner 同日同设备都能正常写入（不再 IntegrityError）。
  - 迁移：老唯一键重建为含 owner_id，数据不丢、不冲突。
- 复用现有 multi 模式 / db_scope fixture，AICTRL_DATA_DIR 一律用 `.testdata` 目录。

## 约束
- 只改 `db.py`、`services/qoder_rotation.py`、`services/seed.py`、`api/lottery.py`、`services/runner.py`；测试只新增 `test_ownership_semantics_*.py`。
- 不动 `db_scope.py`、`web.py`、`auth.py`、`task_service.py`、`official_lottery.py`、`custom_service.py`、`credit_service.py`、`login_service.py`、其它 api、adapters、gateway、既有测试、conftest、frontend、既有 docs。
- 隔离工作树内改动，只提交本地不 push，不改版本号/CI/依赖。
