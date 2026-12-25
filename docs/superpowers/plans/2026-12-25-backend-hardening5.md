# 后端健壮性加固批次五 实施计划（2026-12-25）

工作树 `.worktrees/feat-backend-hardening5-20261225` / 分支 `feat/backend-hardening5-20261225`（基于 dev 6ea9f68）。
TDD：先写失败测试看到 RED，再实现，最后全绿。

## 步骤

- [x] 1. 新建回归测试 `backend/tests/test_backend_hardening5.py`（F154 run+SSE / F155 / F156 / F157，共 5 用例）。
- [x] 2. 先跑新测试确认 RED（5 failed；实测各条根因与探针一致）。
- [x] 3. F154：`api/checkins.py` 的 `run_checkins` 与 `_stream_events` 兜底 message 套 `runlog.redact`（新增 import）。
- [x] 4. F155：`proxy_service.for_account` 的 `int(proxy_id)` 包 try/except，脏值返回 None。
- [x] 5. F156：`task_service.missed_tasks` 的 last_run 解析包 try/except，脏值当没跑过。
- [x] 6. F157：`credit_composition._fetch` 解析段抽 `_compose` 并 try/except，异常账号 ok=False。
- [x] 7. 跑新测试确认 GREEN（5 passed）；受影响主题 179 passed。
- [x] 8. 全量 `python -m pytest tests -q` → 2118 passed / 2 failed（`test_deploy_template` 已知 WSL bash；`test_codearts_officeace_cloud` 610≠660 在主目录未改动 HEAD 上同样失败，既有基线项，非本批引入）。
- [x] 9. 更新 `docs/FEATURE-BACKLOG.md`（F154–F157）与 `docs/ITERATION.md` 基线。
- [ ] 10. 本地 commit，fast-forward 合回 dev，不 push。

## 验收
- 4 条各带回归；全量仅已知环境失败 + 既有基线失败；受保护对象未触碰。
