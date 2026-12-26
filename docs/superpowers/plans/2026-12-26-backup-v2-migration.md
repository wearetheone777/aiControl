# Backup v2 Complete Migration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (inline execution in this session) with TDD red-green per task.

**Goal:** 让应用内导出/还原升级为带表清单、行数与 SHA-256 清单校验、还原前安全快照与单事务回滚的完整 v2 格式，且 v1 备份还原不清空未携带表。

**Architecture:** 在 backend/app/services/backup_service.py 内增量扩展 v2 信封/manifest 与严格校验；自建非嵌套 _restore_tx 将清表与导入收敛到单一 SQLite 事务，安全快照在事务前强制落盘。同步补充 API 返回字段、CLI 子命令与前端说明。

**Tech Stack:** Python 3.12、Starlette、cryptography(Fernet/PBKDF2)、zlib、hashlib、标准库 sqlite3、pytest。

## Global Constraints
- 测试只在隔离工作树跑，AICTRL_DATA_DIR 指向 backend/tests/.testdata，绝不设 AICTRL_ALLOW_DATA_RESET。
- 不改 qwen_tasks.py / adapters/qwenwork.py / credential_watch.py / credential_service.py / checkin_service.py / credit_service.py / task_service.py / labels.js / i18n-en.js。
- 不 push、不改版本号/依赖/CI、不重启 8123、不动 backend/data/** 既有 .bak。
- 不自行登记 F 编号，只给待登记清单；前端 settings.js 中已在 i18n-en.js 的原句不删改（只追加新文案，避免 test_i18n stale）。

### Task 1: 四类核心场景与事务/快照 TDD 先红
- [x] 写 backend/tests/test_backup_v2_format.py（v2 清单/sha256、备份后新增再还原、v1 不动未携带表、损坏/缺表拒绝且原库不动，另加事务回滚、快照失败中止、CLI 往返）
- [x] 在工作树内以 AICTRL_DATA_DIR=<worktree>/backend/tests/.testdata 运行 pytest，确认按预期失败（RED）

### Task 2: 实现 v2 manifest、严格校验、安全快照与单事务还原
- [x] backup_service.py 实现 manifest 生成/校验、版本判定、_restore_tx、_clear(in_tx=True)、事务内网关设置校验落库、快照失败中止、SAFETY_KEEP_MAX
- [x] 运行 Task 1 测试与既有 *backup* 测试确认 GREEN

### Task 3: API / CLI / 前端接线与测试
- [x] api/backup.py 响应补充 version 等信息（只增不改）
- [x] cli.py 增加 backup-export / backup-import 子命令并测试
- [x] frontend/dist/js/pages/settings.js 纯追加 v2 历史表、v1 保留与安全快照说明，preview 展示 legacy_format / history_tables，跑 test_i18n.py

### Task 4: 文档、体积测量与全量回归
- [x] 实测 v2 备份体积（小样本与 400+ 行历史压缩比），写 docs/BACKUP-V2-MIGRATION.md（含 v1 行号证据、兼容矩阵、待登记 F 清单）
- [x] 同步 README 测试数、跑 scripts/check_feature_ids.py
- [x] 全量 pytest（8 分钟超时上限，优先给出相关测试数字与全量汇总）
