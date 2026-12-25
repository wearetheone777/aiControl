# 备份范围扩展与还原完整性设计（2026-12-25）

## 背景与已复现问题

上一批（0018e87 及同链 7151677 / f29a4b8 / c32d96d）查实：

1. **replace 还原清空未携带的历史表**：`_clear()` 无条件 `DELETE` `checkin_records` / `point_ledgers` / `point_expiries` / `balance_snapshots` / `balance_samples` / `action_records` / `qoder_rotations`，而备份 payload 从不携带这些表 → 还原后积分流水、签到历史、余额快照全部丢失。
2. **备份不含 tasks / task_runs**：同机因 `_clear()` 不删 tasks 而侥幸保留，跨机还原丢失任务定义与运行记录。
3. 上一批只加了「replace 前写安全快照」的回退点，没有扩展备份范围；且该快照与普通自动备份同前缀 `auto-<时间戳>.json`，会被 `prune_backups()` 当普通自动备份按份数删掉。
4. 扩展后备份体积明显增大：单文件 JSON 无压缩，自动备份默认保留 7 份、最多 60 份，没有总大小上限。

## 目标

1. 备份负载扩展：`checkin_records`、`point_ledgers`、`point_expiries`、`balance_snapshots`、`balance_samples`、`action_records`、`tasks`、`task_runs`、`qoder_rotations`（`_clear()` 会删它，必须随包走）。
2. replace 还原只清空本次 payload 实际携带的表；旧格式备份（不含历史表）还原时本机历史表原样保留。
3. 还原前做完整结构校验（扩展后的表与类型），非法负载在清表之前拒绝；还原后逐表核对行数并写日志 / 汇总字段。
4. 备份体积与保留策略：zlib 压缩负载 + 自动备份总大小上限；安全快照独立命名且不被自动清理删除。

## 非目标 / 不动范围

- 只改 `backend/app/services/backup_service.py`；新增测试 `backend/tests/test_backup_scope_*.py`；既有测试仅更新被本设计推翻的旧行为断言（见「既有测试影响」）。
- 不改 API / 前端 / 文档登记（`FEATURE-BACKLOG.md`、`ITERATION.md` 由主控维护）。
- 不把 `qwen_task_records` / `xhx_task_records` / `account_profiles` / `lottery_records` / `gateway_usage` 纳入备份（不在本批 4 条目内）。但 `_clear()` 删除账号时若这些未携带表仍引用账号，通过「保留被引用的账号」避免 FOREIGN KEY 失败（见下）。
- 不引入新依赖：`zlib` 属标准库。

## 设计

### 1. 格式版本与旧格式兼容 · F201

- `VERSION = 2`，`SUPPORTED_VERSIONS = (1, 2)`；`_decrypt` / `_auto_payload` 接受 v1 与 v2，其他版本报 `BackupError`。
- 新 payload 顶层直接在 `accounts` / `proxies` / `settings` / `custom_platforms` / `gateway_keys` / `gateway_settings` 之外携带 9 张历史表的列表（键名 = 表名），并带 `history_included: True`；`counts` 增加每张历史表行数。
- **旧格式判定按 payload 键是否存在**（不依赖信封 version）：9 张历史表一个键都没有 → `legacy_format = True`。部分存在（缺表）→ `BackupError`（视为结构损坏，清表前拒绝）。
- 提示文案：
  - `preview()` 返回 `legacy_format`、`history_tables`（各表行数）、`history_note`；
  - `import_backup()` 的 `summary.message` 在旧格式时追加「这是旧格式备份，不含历史表（签到 / 积分流水 / 任务等），本机历史数据已原样保留」；`summary.legacy_format` 同步置位。
- 版本 1 备份（无 `compression` 字段，明文 JSON token）与新版本 2 备份（`compression: "zlib"`）都能被新代码解开；`_decrypt` / `_auto_payload` 既兼容「有压缩字段」也兼容「手工重封的无压缩信封」（既有测试 `_seal()` 帮助函数）。

### 2. 负载结构与外键顺序 · F201

历史表清单（导出、还原、校验共用一份声明 `HISTORY_TABLES`，按插入顺序排列）：

| 表 | 账号外键 | 父表外键 |
| --- | --- | --- |
| `tasks` | — | —（带源 `id` 供 task_runs 映射） |
| `checkin_records` | account_id | — |
| `point_ledgers` | account_id | — |
| `point_expiries` | account_id | — |
| `balance_snapshots` | account_id | — |
| `balance_samples` | account_id | — |
| `action_records` | account_id | — |
| `task_runs` | — | task_id → tasks.id |
| `qoder_rotations` | account_id | — |

- 每行导出时带源 `id`（元数据）与显式列（排除 `id` / `owner_id`；还原时由本机自增与当前 owner 决定）。
- 还原顺序：账号 / 代理 / 设置 / 自定义平台 / 网关（原有）→ tasks（建 `task_map: 源 id → 本机 id`）→ 账号外键历史表（建/复用 `id_map: 源账号 id → 本机账号 id`，逐行改写 `account_id`）→ task_runs（`task_id` 经 `task_map` 改写）→ qoder_rotations。找不到父行的行跳过并计入 `history_skipped`。
- 历史表行在 SQLite 里都是纯文本 / 整数 / NULL，导出原样 JSON 化，不丢字段、不改格式。
- merge 模式：按「列值签名」与现有行（及本次已插入行）比对去重，相同则跳过并计入 `history_skipped`；unique 冲突（如 `checkin_records` 的 `(account_id, checkin_date)`）捕获后跳过。replace 模式：清空携带表后直接插入，冲突同样跳过计数。

### 3. 校验（清表之前拒绝）· F203

`_check_payload_shape(payload)` 在原有 accounts / settings / custom_platforms 校验上补齐：

- `proxies`、`gateway_keys` 若存在必须是对象数组；`gateway_settings` 若存在必须是对象。
- 历史表：存在键必须是对象数组；只部分存在 → 报缺表；用 `PRAGMA table_info` 得到每张表的列类型与 NOT NULL 约束，逐行校验：
  - NOT NULL 且无默认值的列必须出现；
  - 整型列必须是 int（排除 bool），文本 / 日期列必须是 str（可空列允许 None）；
  - tasks 行需带整型 `id`，task_runs 行需带整型 `task_id`。
- 所有校验都在 `_import_payload` 的 `_pre_restore_snapshot` / `_clear` 之前执行；错误统一 `BackupError`（API 回 422）。

### 4. `_clear(payload)` 只清携带表 + 受保护账号 · F202

- `_clear(payload)` 先算 `carried = 本次 payload 携带的表键`（accounts / proxies / settings / custom_platforms / gateway_keys 与携带的历史表）。
- 删除顺序：携带的历史表（子表在前）→ tasks（若携带）→ accounts（若携带）→ proxies / settings / custom_platforms / gateway_keys。未携带的表一条不删。
- 删除 accounts 前，用 `PRAGMA foreign_key_list` 找出所有**未携带**且外键指向 `accounts(id)` 的表（旧格式时的历史表、`qwen_task_records`、`xhx_task_records`、`account_profiles` 等），收集其引用的账号 id 作为「受保护账号」，`DELETE FROM accounts WHERE id NOT IN (...)` 跳过它们（多用户下 owner 重写照常生效）。
- `_import_payload` 在 replace 模式遇到与受保护账号同 `(platform, alias)` 的备份账号时，就地 `UPDATE` 该账号（备份字段覆盖、id 保留），使历史引用不悬空且备份内容仍替换生效；其余账号照旧跳过（merge）或新建（replace）。这样旧格式 replace 也能在 `PRAGMA foreign_keys = ON` 下成功且历史表行数不变。
- `lottery_records.account_id` 置空、`gateway_usage.key_id` 置空保持原逻辑（只清引用，不删行）。

### 5. 还原后完整性核对 · F203

- 还原结束、`custom_service.refresh()` 后调用 `_verify_restore(payload, mode, summary)`：对 `accounts` 与本次携带的每张历史表，取 payload 期望行数与库内 `COUNT(*)`：
  - replace：`ok = actual == expected`；
  - merge：`ok = actual >= expected`（本机原有的行保留）。
- 结果写 `summary["verify"] = {"ok": bool, "mode": ..., "tables": {表: {"expected", "actual", "ok"}}}` 与 `summary["verify_mismatches"]`；不一致用 `logging.getLogger(__name__).warning` 记一行，并在 `summary["message"]` 末尾追加「；行数核对不一致：表 expected/actual …」，正常时 `log.info` 记核对通过。

### 6. 体积：zlib 压缩 · F204

- `zlib.compress(json, 6)` 后加密：
  - 口令信封：`Fernet(token = encrypt(compressed_bytes))`，信封加 `"compression": "zlib"`；
  - 自动备份（本机密钥）：`security.encrypt(base64(zlib(json)))`，信封加 `"compression": "zlib"`。
- 解包时 `compression` 缺省按明文 JSON（兼容 v1 与既有测试手工信封）；未知压缩名报 `BackupError`；解压失败按损坏处理（`BackupError`）。
- 摘要 `summary` / `payload.counts` 增加历史表行数；`plan()` 返回历史表行数预览（新增 `history` 字段），不改既有字段。

### 7. 自动备份保留与安全快照 · F204

- 还原前安全快照改名为 `auto-safety-<YYYYMMDD-HHMMSS>.json`（仍以 `auto-` 开头，`restore_auto()` 与 `list_backups()` 都能继续识别 / 还原）。
- `list_backups()` 增加 `safety: bool`；`created_at` 用正则同时解析普通与 safety 文件名。
- `prune_backups(keep, max_bytes=None)`：
  - 只统计 / 删除**非 safety** 的 `auto-*.json`；safety 快照永远不删（含 `keep=0` 的显式清理）；
  - 按份数保留最近 `keep` 份后，若剩余总量超过 `max_bytes`（默认模块常量 `AUTO_TOTAL_BYTES_MAX = 512 MB`，调用时读取便于测试覆盖），从最旧的普通自动备份开始删，至少保留最新 1 份（`keep >= 1` 时）；
  - safety 快照不计入可删集合，其体积在报告中如实说明（「保留策略只约束普通自动备份」）。
- `auto_backup()` 写入后调用 `prune_backups(auto_keep(), AUTO_TOTAL_BYTES_MAX)`；`_pre_restore_snapshot` 写 safety 快照后同样只清理普通自动备份。

### 8. 既有测试影响（必须同步更新）

本设计直接推翻上一批回归测试锁定的旧行为断言，仅更新这些断言（不改其它既有测试）：

- `backend/tests/test_export_backup_restore.py`：`test_backup_payload_excludes_tasks_and_history`（现在 payload 含 tasks / 历史表）；`test_replace_restore_clears_history_not_carried_by_backup`（现在 replace 后历史完整保留 / 还原）。
- `backend/tests/test_backup_gateway.py`：`test_replace_import_only_clears_the_importing_owners_rows` 中「备份里没有流水」前提已不成立（bob 自己的流水现在随备份携带并还原；alice 的流水仍保留）。

## 待主控拍板 · F205

1. **备份格式版本**：本批取 `VERSION = 2`（v1 仍可读并提示旧格式）；是否需要为「无历史表」单独出 v3 或不升版本，请确认。
2. **体积策略**：zlib 压缩 + 普通自动备份总大小上限 512 MB（safety 快照不自动删）；上限取值与「safety 快照是否需要独立份数上限」待定。
3. **未纳入备份的表**：`qwen_task_records` / `xhx_task_records` / `account_profiles` / `lottery_records` / `gateway_usage` 仍不随备份搬运（本批仅通过受保护账号避免 FK 失败），是否另开条目纳入。
