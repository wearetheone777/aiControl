# 备份还原与配置读写健壮性批次 Implementation Plan（F145）

> **For agentic workers:** 内联按 TDD 执行（先 RED 再 GREEN）。

**Goal:** 修复 4 条可独立验证的还原/配置健壮性缺陷，各带回归测试，合回本地 dev、不 push。

**Architecture:** 局部最小改动——备份服务的负载结构/设置值校验、自动还原的损坏文件判断、设置读取的数值容错；不改 schema / 接口结构。

**Tech Stack:** Python 3.12、Starlette、pytest（临时数据目录 + Starlette TestClient + Fernet 造合法信封）。

### Task 1: H1 备份导入/预览结构校验
- [ ] `backup_service._check_payload_shape(payload)`：accounts 元素须 dict、settings 须 dict、custom_platforms 元素须 dict，否则 `BackupError`。
- [ ] `preview` 与 `_import_payload` 开头各调用一次。
- [ ] 测试：`preview(accounts:[null])` → 422；`import(custom_platforms:[null])` / `settings:[...]` → 422。

### Task 2: H2 自动备份还原损坏文件
- [ ] `restore_auto`：`json.loads` 后非 dict → `BackupError`。
- [ ] 测试：写 `[1,2,3]` 的 auto 文件 → `POST /api/backup/auto/restore` 422。

### Task 3: H3 导入设置值校验
- [ ] `backup_service._valid_setting_value(key, value)`：类型/范围/时间格式校验，返回 (ok, coerced)。
- [ ] `_import_payload` 设置循环改用之，非法跳过计数。
- [ ] 测试：坏 `smtp_port`/`expire_warn_days` 被跳过、合法 `cred_warn_days=5` 保留、config 仍 200。

### Task 4: H4 设置读取数值容错
- [ ] `settings._safe_int(value, key)` + 各处 int() 改走它。
- [ ] 测试：坏 settings 行 → config 200、数值回落默认。

### Task 5: 收尾
- [ ] RED → GREEN；相关主题回归；全量 `python -m pytest tests -q`（预期仅 1 已知环境失败）。
- [ ] 文档：FEATURE-BACKLOG（F145）/ ITERATION 基线 / README 测试数。
- [ ] 本地 commit（worktree 分支），fast-forward 合回 dev，不 push。
