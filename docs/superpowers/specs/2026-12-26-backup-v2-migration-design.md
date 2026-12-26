# 备份/还原 v2 完整迁移格式设计（2026-12-26）

## 背景与目标
应用内「导出/还原」原始 v1（commit db5d143）只打包账号/代理/设置/自定义平台（F55 后加网关），replace 时 DELETE 全表（含历史表）导致丢历史。分支上前序提交（df08346 等）已补到半版 v2（version=2 + 9 张历史表 + zlib + 按携带表清库），但缺：
1. 信封/负载级表清单 tables、manifest（每表行数 + sha256）与版本-负载一致性校验；
2. 还原前安全快照失败被吞掉仍继续还原；清表与后续插入不在同一事务，中途失败留下半还原库；
3. legacy 判定未结合版本号；CLI 无备份导出/还原子命令；前端未展示历史表/v1 保留/安全快照说明。

## 既定口径（不重新讨论）
- v2 必含 8 表：checkin_records、point_ledgers、point_expiries、balance_snapshots、balance_samples、action_records、tasks、task_runs。
- 兼容既有 9 表实现，额外继续携带 qoder_rotations（既有测试锁定，不删既有能力）。
- v1 可识别；v1 还原不得清空未携带的表。
- 还原流程：校验（解密 HMAC + 结构 + 版本/manifest 行数与 sha256）→ 安全快照（replace 必须写成功，失败即中止不动库）→ 单事务执行（BEGIN IMMEDIATE，异常整体 rollback）→ 提交后刷新自定义平台注册表。

## v2 格式（在既有信封上增量扩展，向后兼容）
信封：
- format = "aictrl-backup"，version = 2
- compression = "zlib"（负载 JSON 先 zlib level 6 压缩再 Fernet 加密）
- tables：本次携带的真实数据库表名列表（14 张：accounts/proxies/settings/custom_platforms/gateway_keys + 9 张历史表）
- manifest：{"algorithm": "sha256", "counts": {段名: 行数}, "sha256": {段名: hex}}
  - 覆盖 tables 中各表及 gateway_settings（行数取数组长度或对象键数）
  - sha256 计算：json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) 的 UTF-8 字节
负载 payload 同步写入 version=2、tables、manifest、history_included=True、counts（沿用旧键，兼容旧读取方）。

## 版本判定与兼容矩阵
- version=1：legacy_format=True；只清 payload 实际携带的表（accounts/settings/custom_platforms 等），未携带的历史表/任务表一行不动；被未携带表外键引用的账号保留原 id 就地更新。v1 若有 manifest 则校验，没有则按 v1 结构校验。
- version=2：
  - 带 manifest 的正式导出：严格校验 manifest（algorithm=sha256、counts 与 sha256 键集合一致且覆盖全部必需表、行数一致、每段 sha256 匹配、信封 tables 与 manifest 一致）；9 张历史表必须全部在 payload 中，缺一即拒绝。
  - 不带 manifest 的手工/早期 v2 负载：保留既有结构校验路径（一旦携带任一历史表则要求 9 张历史表齐全），兼容仓库内既有 _seal_plain 测试封包；legacy_format 仍按是否携带历史表判定。
- version 非 1/2（含 bool、非数字、3 等）：直接拒绝。
- payload.version 若存在，必须与信封 version 一致。

## 事务实现约束
- 不改 db.py（db.tx 不可嵌套）。backup_service 内部实现 _restore_tx()：基于 db.conn() 直接 BEGIN IMMEDIATE / commit / rollback。
- _clear 增加 in_tx 参数：处于 _restore_tx 内时不再开 db.tx，直接 db.execute。
- 网关设置落库不再调用内部带 db.tx 的 gw.update，改在 backup_service 内按 gw.KEYS / 同套规则纯校验后 db.execute UPSERT，保证在同一事务内可回滚且保留逐项跳过语义。
- import 阶段任何未预期异常：rollback → 刷新 custom_service → 抛 BackupError（API 返回 422，非 500）。
- merge 非破坏性（只追加不存在的行且有事务回滚保护），沿用既有测试约定不写安全快照；replace 强制先写 auto-safety-*.json。

## 体积与保留语义
- 压缩：zlib level 6；口令加密 PBKDF2-SHA256(200k) + Fernet。
- 普通自动备份：保留最近 auto_backup_keep 份（默认 7，1..60），总大小上限 512 MB（超限时删最旧普通备份，至少留 1 份）。
- 安全快照 auto-safety-*.json：独立于普通自动备份计数与总大小上限；为避免反复覆盖还原无限堆积，设 SAFETY_KEEP_MAX = 20 份上限（超出仅删最旧安全快照，永不自动删除最近 20 份内的回退点）。

## 接口 / CLI 向后兼容
- API 请求字段不变：POST /api/backup/export {passphrase, include_credentials}、/preview {file, passphrase}、/import {file, passphrase, mode}、/auto、/auto/restore。
- API 响应只新增字段（preview: tables, manifest_verified；import summary: backup_version, tables），不删改既有键；错误仍 422。
- CLI 新增：backup-export（--output、--passphrase 或环境变量 AICTRL_BACKUP_PASSPHRASE、--no-credentials）、backup-import（--file、--passphrase、--mode merge|replace），退出码 0 成功 / 1 备份错误。
