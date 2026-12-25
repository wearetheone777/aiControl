# 归属语义错配修复 — 实施计划（2026-12-25）

基于设计稿 `docs/superpowers/specs/2026-12-25-ownership-semantics-design.md`。

## 工作树
- `.worktrees/feat-ownership-semantics-20251225`，分支 `feat/ownership-semantics-20251225`，基于 dev HEAD 5176222。
- 所有改动与测试在该工作树内进行；收尾 rebase 到最新 dev 后 fast-forward 合回 dev，只提交本地。

## 步骤

### 1. 条目 1 — lotteries 归属语义修正（TDD）
1. 新增 `backend/tests/test_ownership_semantics_lotteries.py`，先写红：multi 模式下普通用户看不到 owner=0 平台抽奖配置；A 配的 B 看不到。确认失败。
2. `db.py`：从 `OWNED_TABLES` 移除 `"lotteries"`。
3. `db.py` `migrate()`：追加 lotteries owner 统一迁移（`UPDATE lotteries SET owner_id=0 WHERE owner_id!=0`，按 count 判定幂等，tx() 包裹）。
4. `api/lottery.py`、`services/seed.py`、`services/runner.py`：补全局口径注释（功能随 db.py 自动生效）。
5. 跑新测试转绿；跑受影响主题（lottery / db_scope / 多用户）。

### 2. 条目 2 — qoder_rotations 唯一键与 owner 隔离冲突（TDD，选项 B）
1. 新增 `backend/tests/test_ownership_semantics_qoder.py`，先写红：两个 owner 同日同设备写入触发 IntegrityError。确认失败。
2. `db.py` SCHEMA：`UNIQUE (run_date, device_key)` → `UNIQUE (run_date, device_key, owner_id)`。
3. `db.py` `migrate()`：追加 qoder_rotations 唯一键重建迁移（rename→recreate 带新唯一键→copy，按「新唯一键是否已存在」判定幂等，tx() 包裹，数据不丢）。
4. `services/qoder_rotation.py`：补口径注释（唯一键含 owner_id，表仍 owner 隔离；逻辑不变）。
5. 跑新测试转绿；跑受影响主题（qoder 轮换 / db_scope / 多用户 / scope_consistency）。

### 3. 条目 3 — 只读盘点
- 对剩余 20 张 owned 表逐张核对语义，产出清单（每张表 → 实际语义 → 当前口径 → 是否错配），查证不了的进「查证但不成立」。只看不改。

### 4. 验证与合回
1. 全量 `python -m pytest tests -q`（工作树内，AICTRL_DATA_DIR 指向工作树的 backend/tests/.testdata）。已知失败：test_deploy_template::test_install_script_syntax_and_wiring（WSL bash）、test_autostart::test_windows_registry_run_entry_toggle（沙箱）。
2. `git add -A` 提交 → `git rebase dev`（dev 为 5176222）→ 主目录 `git merge --ff-only` 合回。
3. 清理工作树内临时探针脚本与 .testdata-* 目录。
4. 本地 commit，不 push。

## 验收
- 两个错配修复 + 回归测试绿；全量 pytest 仅已知环境失败；盘点清单完整；提交合回本地 dev（未 push）。
