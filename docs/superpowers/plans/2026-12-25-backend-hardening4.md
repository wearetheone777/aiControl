# 后端健壮性加固批次四 实施计划（2026-12-25）

工作树 `.worktrees/feat-backend-hardening4-20261225` / 分支 `feat/backend-hardening4-20261225`（基于 dev 8215cff）。
TDD：先写失败测试看到 RED，再实现，最后全绿。

## 步骤

- [ ] 1. 新建回归测试 `backend/tests/test_backend_hardening4.py`（4 项：F150/F151/F152/F153）。
- [ ] 2. 先跑新测试确认 RED（4 failed）。
- [ ] 3. F152：`checkin_service.account_overview` 解析 `latest["checkin_date"]` 包 try/except。
- [ ] 4. F151：`api/checkins.py run_checkins` 逐账号 try/except 隔离。
- [ ] 5. F150：`task_service._run` 增加 `except Exception`，收尾 `_write_back(failed)` 再上抛。
- [ ] 6. F153：`api/accounts.py` 四个只读接口错误体套 `runlog.redact`（新增 import）。
- [ ] 7. 跑新测试确认 GREEN；跑受影响主题（test_backend_hardening3 / test_tasks / test_checkin* / test_task_stream）。
- [ ] 8. 全量 `python -m pytest tests -q`（预期仅 `test_deploy_template::test_install_script_syntax_and_wiring` 环境失败）。
- [ ] 9. 更新 `docs/FEATURE-BACKLOG.md`（F150–F153）与 `docs/ITERATION.md` 基线。
- [ ] 10. 本地 commit，fast-forward 合回 dev，不 push。

## 验收
- 4 条各带回归；全量仅已知环境失败；受保护对象未触碰。
