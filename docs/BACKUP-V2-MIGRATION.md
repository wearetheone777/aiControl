# 备份 / 还原 v2 完整迁移格式说明（2026-12-26）

## 1. 结论与问题定位

磁盘上的 `backend/data/aicontrol.db.bak-*` 是整库拷贝（26 张表，约 1.4 MB），不走应用内「导出/还原」，本身不丢历史。真正会丢历史的是面板「设置 → 备份与迁移」里的「导出备份文件 / 导入还原」（以及对应的 `/api/backup/*`、WebDAV 云端同步调用的同一套 `backup_service.export/import_backup`）。

### 1.1 原始 v1（提交 `db5d143` 时期的 `backup_service.py`）为什么丢历史
行号基于 `git show 0018e87~1:backend/app/services/backup_service.py`：

- 第 31 行：`VERSION = 1`（有版本号，但没有表清单、没有逐表行数与 sha256 校验）。
- 第 180–196 行（`export`）：第 190–194 行组装的 `payload` 只有 `accounts`、`proxies`、`settings`、`custom_platforms`、`includes_credentials`、`gateway_keys`、`gateway_settings` 与 `counts`（只数 accounts/proxies）。`checkin_records`、`point_ledgers`、`point_expiries`、`balance_snapshots`、`balance_samples`、`action_records`、`tasks`、`task_runs` 等 8 张表**一个都没导出**。
- 第 334–348 行（`_clear`）：第 341–344 行硬编码元组 `("checkin_records", "action_records", "point_ledgers", "point_expiries", "balance_snapshots", "balance_samples", "qoder_rotations", "accounts", "proxies", "settings", "custom_platforms", "gateway_keys")` 逐个 `DELETE FROM`。**于是 v1 备份没带的 6 张签到/流水历史表在 replace 时被原样清空**（`tasks`/`task_runs` 虽未在这份清单里删掉，但也从未被备份恢复）。
- 第 350–356 行（`import_backup`）与第 195–196 行（未压缩直接 Fernet 加密 JSON）：没有压缩、没有还原前安全快照、清表与后续逐行 insert 不在同一事务。

### 1.2 本批开工前分支 HEAD（`aa1e9b6`）的半版 v2 现状
前序批次 `df08346` / `0018e87` 已把 `VERSION` 提到 2（`aa1e9b6:40`），payload 带了 9 张历史表（8 张既定表 + `qoder_rotations`），replace 只清携带表（`_clear` 第 620 行起），并已有压缩与保留策略（zlib、普通自动备份默认保留 7 份 `AUTO_KEEP_DEFAULT = 7`、上限 512 MB `AUTO_TOTAL_BYTES_MAX`）。但仍有 4 个缺口：
1. 没有信封表清单 `tables`、没有 `manifest`（每表行数 + sha256）；`legacy` 只看 payload 是否含历史键（`aa1e9b6:488,697`），版本号与内容是否一致不校验。
2. 安全快照写失败被吞掉仍继续还原（`aa1e9b6:647–651` 注释「快照写失败不阻断还原」）。
3. `_clear` 自己开 `db.tx()` 提交后，后续账号/历史插入各自自动提交，中途异常会留下半还原库，无法整体回滚。
4. CLI 没有备份导出/还原命令；前端「覆盖还原」提示仍写「先清空本机账号…」，未说明历史表与 v1 保留行为。

## 2. v2 格式定义

### 2.1 信封（外层 JSON）
- `format`: `"aictrl-backup"`
- `version`: `2`（只接受 1 / 2；其它整数、布尔、非数字一律 `BackupError` → API 422）
- `compression`: `"zlib"`（负载 UTF-8 JSON 先 `zlib.compress(..., 6)` 再 Fernet 加密）
- `cipher`: `"fernet"`，`kdf`: `{"name":"pbkdf2-sha256","iterations":200000,"salt":"<base64>"}`
- `tables`: 本次携带的数据库表名列表（14 张：`accounts, proxies, settings, custom_platforms, gateway_keys` + 9 张历史表）
- `manifest`: `{"algorithm":"sha256", "counts":{...}, "sha256":{...}}`（同时内嵌一份进 payload，导出时两处一致）
- `token`: Fernet 密文
- `summary`: 原有概览字段（含 `history`、`history_total`）

### 2.2 负载（payload）
保留原有全部键（`accounts/proxies/settings/custom_platforms/includes_credentials/gateway_keys/gateway_settings/counts` 与各历史表数组），新增：
- `version: 2`、`tables: [...]`、`history_included: true`
- `manifest`：覆盖 `tables` 全部 14 张表 + 字典形态的 `gateway_settings`（共 15 个段）。
  - `counts[k]`：列表段取 `len(list)`，字典段取键数。
  - `sha256[k]`：对 `json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")` 计算 SHA-256 hex。
  - `tasks` 列在 `task_runs` 前（父表先恢复，`task_runs.task_id` 经 `task_map` 改写；账号外键经 `id_map` 改写）。

### 2.3 必含 8 表与兼容第 9 表
`REQUIRED_V2_TABLES` 为既定口径 8 表：
`checkin_records`、`point_ledgers`、`point_expiries`、`balance_snapshots`、`balance_samples`、`action_records`、`tasks`、`task_runs`。
为兼容仓库既有 F201 行为与测试，正式导出与 manifest 还包含第 9 张 `qoder_rotations`（包含关系满足“v2 含 8 表”）。

## 3. 还原流程与安全机制

固定顺序（由 `import_backup` / `restore_auto` 执行）：

1. **解密与整份校验（不写任何表、不写快照）**
   - 信封格式与版本检查（1 或 2）；`payload.version`（若有）必须与信封一致。
   - 信封带顶层 `manifest`（正式导出/自动备份必带）：强校验内嵌/信封 `manifest` 与 `tables` 交叉一致、清单键集合齐全、必需 8 表全在、各段行数与 SHA-256 全部匹配。
   - 结构校验 `_check_payload_shape`：`accounts` 等为对象数组、历史表缺表（携带任一历史表则要求 9 表齐全）/ 非数组 / 缺必填 / 类型错都在此拒绝。
   - 校验失败不写安全快照、不碰原库，直接抛 `BackupError`（API 422）。
2. **安全快照（仅 replace）**
   - 在开启写事务之前调用 `_write_safety_snapshot()`，生成 `backups/auto-safety-YYYYMMDD-HHMMSS[-n].json`（本机密钥加密、zlib 压缩、v2 完整格式）。
   - 快照写失败直接抛 `BackupError` 中止还原，原库不变。
   - merge 是非破坏追加，不写快照（沿用既有测试锁定约定）。
3. **单事务执行（`_restore_tx`）**
   - 在当前线程 SQLite 连接上 `BEGIN IMMEDIATE`。
   - `replace` 调 `_clear(..., in_tx=True)`：只 DELETE payload 实际携带且在 `CLEAR_ORDER` 内的表；multi 模式限定 `owner_id = 还原者`；未携带表外键引用的账号保留原 id 就地更新（`_protected_account_ids`）。
   - 后续账号/代理/自定义平台/设置/网关 Key 与设置/历史表导入全部在同一事务内完成（网关设置改为纯校验 `_clean_gw_setting` + 同事务 UPSERT，避免 `gw.update` 内嵌 `db.tx()` 造成嵌套事务）。
   - 任何未预期异常 → `rollback()` 整单回滚，抛 `BackupError`；成功才 `commit()` 并跑还原后逐表行数核对 `verify`。

## 4. v1 兼容矩阵（v1 还原绝不清空未携带表）

| 备份类型 | 识别方式 | replace 行为 | merge 行为 | 安全快照 |
| --- | --- | --- | --- | --- |
| v1（version=1，不含历史键） | `envelope.version == 1` → `legacy_format=True` | 只清 `accounts/proxies/settings/custom_platforms/gateway_keys` 等实际携带表；签到/流水/到期/余额/动作/任务/task_runs/qoder_rotations/notifications 等未携带表**一行不动**；被历史引用的账号原 id 保留并更新字段 | 只补缺失 | 写 auto-safety |
| 早期/手工 v2 裸封包（version=2，无顶层 manifest） | 结构校验；无历史键时 `legacy_format=True`（兼容既有测试封包） | 按实际携带表覆盖，未携带表不动 | 按携带表补缺失 | replace 写 auto-safety |
| 正式 v2（version=2，带 manifest + tables） | manifest 强校验 + 结构校验，8 张必需表缺一不可 | 覆盖全部携带表，行数核对相等 | 按签名去重补齐 | replace 写 auto-safety |
| version 非 1/2 或损坏/篡改 | 直接拒绝（422） | 原库不变、不写快照 | 原库不变 | 不写 |

## 5. 体积与保留语义

### 5.1 压缩与实测体积
- 压缩：`zlib level 6`；加密：PBKDF2-SHA256(200k) + Fernet（密文膨胀约 33% + IV/HMAC，再 base64 编码约 4/3）。
- 本地实测（临时库，不含生产数据）：
  - 1 账号无历史的小包：信封 JSON **3,556 B**。
  - 1 账号、30 天代表性历史（30 签到 + 60 流水 + 15 到期 + 30 快照 + 120 采样 + 30 动作 + 1 任务 + 30 运行 = 316 行历史/任务）：未压缩 payload **65,306 B**，zlib 压缩后 **6,455 B**，加密后完整信封 JSON **11,210 B**（信封/明文 ≈ 17.2%，压缩本身约 10:1）；对应自动备份落盘文件 **14,015 B**。
  - 同样历史量加 10 个账号：未压缩 payload 67,938 B，信封 11,404 B（manifest 体积固定约 2.5 KB 开销，行数增加后占比进一步下降）。

### 5.2 保留策略
- **普通自动备份**（`auto-YYYYMMDD-HHMMSS.json`）：按设置 `auto_backup_keep` 保留最近 N 份（默认 **7** 份，范围 1–60），并设 **512 MB** 总大小上限；超出时从最旧的普通自动备份开始删，至少留最新 1 份。
- **安全快照**（`auto-safety-*.json`）：不占普通自动备份的份数与 512 MB 额度，不会被 `prune_backups` / 一键清理删掉；为防止无限覆盖还原撑爆磁盘，新增 `SAFETY_KEEP_MAX = 20` 上限，每次写新安全快照后仅清理最旧的、超出 20 份的部分。

## 6. 接口 / CLI 向后兼容说明

### 6.1 REST API（请求参数零变化，响应只增不改）
- `POST /api/backup/plan`、`/export`、`/preview`、`/import`、`/auto`、`/auto/restore` 的请求体字段完全不变（`passphrase`、`include_credentials`、`file`、`mode`、`filename`）。
- 响应新增字段（老前端忽略即可）：
  - `/export`：`data.file` 新增 `tables`、`manifest`（v2 正式格式）；message 追加历史与任务总条数。
  - `/preview`：`data` 新增 `tables`、`manifest_verified`，并补齐 `backup_version`（`preview` 原有 `version` 与 `import` 返回的 `backup_version` 在数值上**完全相同**，均等于信封版本号 1 或 2；保留 `version` 不破坏既有调用方，新增 `backup_version` 让前端和脚本无需按接口区分字段名）。
  - `/import` 与 `/auto/restore`：返回体新增 `backup_version`、`manifest_verified`（原有 `ok`、`message`、`pre_restore_snapshot`、`verify`、`history` 等保持不变）。
- 错误行为：坏包/坏口令/校验失败统一 422（`BackupError`），还原中途异常整体回滚后也返回 422 而非 500。

### 6.2 CLI（新增子命令，不影响既有子命令）
```powershell
# 导出（口令也可放环境变量 AICTRL_BACKUP_PASSPHRASE）
python -m app.cli backup-export --output D:\backup\aicontrol-v2.json --passphrase "你的口令" --json
# 可选 --no-credentials：不带账号凭据与通知密钥（历史表仍带）

# 还原（merge 默认只补缺失；replace 覆盖备份携带表并自动先写安全快照）
python -m app.cli backup-import --file D:\backup\aicontrol-v2.json --passphrase "你的口令" --mode replace --json
```
退出码：0 成功；1 校验失败 / 口令错误 / 读写失败（不会抛未捕获栈）。

### 6.3 前端与重启说明
- 前端只改零构建静态文件（`frontend/dist/js/pages/settings.js`），浏览器刷新页面即可拿到新文案与 v2 预览卡片。
- 后端 `backup_service.py`、`api/backup.py`、`cli.py` 属于运行中的 Python 进程已加载模块：**正在运行的 8123 服务进程需要重启一次才能在 Web 面板/接口上生效**（本批按纪律未重启 8123）。CLI 是每次新起进程，无需重启。

## 7. 测试与 F 编号

- 新增测试：`backend/tests/test_backup_v2_format.py`（8 项，覆盖①v2 含 8 表+清单 sha 校验、②备份后新增记录再 replace 完整还原且安全快照可回滚新增记录 + merge 不丢本地新增、③v1 replace 不动全部未携带表、④篡改 manifest/sha/行数/缺表/坏 token/错口令拒绝且原库不动与 API 422，外加快照写失败中止、导入中途崩溃整体回滚、CLI 导出/还原往返）。
- 先红证据：实现前 `7 failed, 1 passed`；实现后 `8 passed`。
- **既有断言改动（1 处，待用户认可）**：`backend/tests/test_backup_scope_restore.py::test_include_credentials_false_still_carries_history_without_credentials` 原断言对整个信封 JSON（含随机 Fernet base64 密文）做 `"t-1" not in json.dumps(envelope)`，在全量跑时因随机密文恰好包含子串 `"t-1"` 出现约 1% 概率的假阳性失败。改为在已解密 payload 上校验账号凭据与设置字符串值不含 `"t-1"`（防泄凭据约束不变，只去掉随机密文子串误报）。
- **待登记 F 条目清单（编号由主控分配，本批不自行编号）**：
  1. 备份 v2 信封表清单与 manifest（每表行数 + SHA-256）及内嵌交叉一致性校验。
  2. 还原前强校验 + 安全快照失败阻断 + 单事务原子还原（异常整体回滚、网关设置去嵌套事务）。
  3. 备份 v2 CLI 子命令（backup-export / backup-import）与面板 v2 预览/历史保留说明。


## 8. INTEGER 亲和性与小数积分校验口径（2026-12-26 补丁）

### 8.1 为什么不是「四舍五入成整数」
生产库中 `point_ledgers.change` / `balance_after` 的 DDL 声明类型是 `INTEGER`，但 SQLite 的 INTEGER 类型亲和性允许写入 REAL，历史记账真实落库了浮点小数（实测 203 行中各 6 行 REAL：`-1.04`、`-1.3819`、`-0.8478`、`0.1248`、`0.351`、`0.3029`；余额 `55.96`、`26.6181` 等）。原 `_validate_history_payload` 见到 INTEGER 列强制 `isinstance(value, int)`，导致真实导出信封 `preview` 直接 422，而且即便绕过校验也绝不能四舍五入（改账）。

### 8.2 逐列白名单口径
- **数值类 INTEGER 列**（接受 `int` 或有限 `float`，包含 `6.0` 整值浮点与真实小数；拒绝 `bool`、`NaN`、`±Inf`、字符串；`None` 按列是否必填决定，必填列拒绝 `None`）：
  - `point_ledgers`: `change`、`balance_after`
  - `checkin_records`: `gained_points`、`points_before`、`points_after`
  - `point_expiries`: `points`
  - `balance_snapshots`: `balance`
  - `balance_samples`: `balance`
  - `action_records`: `gained_points`
- **严格整数白名单 `STRICT_INT_COLUMNS`**（必须 `int` 且非 `bool`，连整值浮点 `6.0` 也不放行——外键列若传浮点会匹配不到 `id_map` 键）：
  - 外键：`account_id`（7 张引用表）、`task_runs.task_id`（以及 `tasks.id` 主键校验）
  - 计数/状态/步号/重试/开关：`tasks.enabled`、`tasks.retry_step`、`checkin_records.streak_days`、`checkin_records.attempts`、`action_records.writes`、`action_records.attempts`、`task_runs.step`、`qoder_rotations.attempts`
- 生产库只读逐列核对（`typeof(col)`）：上述 10 个数值列中仅 `point_ledgers.change`（6/203 REAL）与 `point_ledgers.balance_after`（6/203 REAL）出现浮点，其余 8 个数值列当前全为 integer；白名单外 16 个严格整数列全部全为 integer。

### 8.3 生产信封改前/改后实测（同一份导出文件，只读临时副本）
- 用生产库只读 immutable 副本导出（`include_credentials=False`，避免触碰生产 `.secret.key` 解密 token）的同一份 `prod_envelope.json`：
  - 改前 `POST /api/backup/preview`：**422**，`{"detail":"备份内容不完整：point_ledgers 第 196 行的 change 不是整数"}`。
  - 改后 `POST /api/backup/preview`：**200**，`version=2, backup_version=2, manifest_verified=True, legacy_format=False`。
  - 改后在临时副本执行 `replace`：**200**、`verify.ok=True`，还原后 6 行浮点与源库 `SELECT` 值逐位 `==` 相等、`type is float`（`EXACT_EQUAL = True`）。生产主库全程只读（`mode=ro&immutable=1`），未做任何还原。
