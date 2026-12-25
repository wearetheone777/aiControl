# API 接口契约与响应安全审计 · 实施计划（2026-12-25）

**F 编号登记（F196–F200）**：条目 1 响应体凭据出口脱敏 = F196；条目 2 错误响应统一 JSON = F197；条目 3 分页上限与 days/hours 校验 = F198；条目 4 账号动作重复提交幂等与抽奖并发互斥 = F199；查证固化（任务并发 409 / 签到幂等 / 导入判重回归锁定）= F200。

## 步骤
1. 建隔离工作树（已建：`.worktrees/feat-api-contract-20251225`，分支 `feat/api-contract-20251225`，基于 1622943）。
2. 写探针脚本（临时，收尾删除）复现：
   - P1：`GET /api/notify/config` 中若某字段名不在 SECRET_KEYS 但仍属凭据（如 `feishu_webhook`）→ 观察 secret 标志。
   - P2：未知异常 → 500 响应体是纯文本非 JSON。
   - P3：`/api/runlog?hours=abc`、`/api/runlog?limit=-5`、`/api/checkins?limit=999999` 行为。
   - P4：连续两次 `POST /api/accounts/{id}/actions/run` 同 action 重复执行。
3. TDD：先写 `backend/tests/test_api_contract_*.py`，确认红灯（失败/暴露缺口）。
4. 实现（只改 `backend/app/api/` 接口文件 + 允许新增的测试文件）：
   - `web.py`：`@endpoint` 未捕获异常改回 JSON 500（统一错误结构）；新增 `query_limit` / 分页参数辅助（如需要）。
   - `api/tasks.py`：`run_now` 捕获 `LookupError` → 404；`list_runs` 支持 limit/offset 上限。
   - `api/checkins.py` **不改**（已合回），所以列表分页调整落在其他列表接口（notify/tasks runs/accounts actions/runlog）。
   - `api/notify.py`：`_config()` 对 channel_settings 再做一次敏感字段兜底过滤；`/api/notify` 支持 limit/offset（上限 200 默认 200）。
   - `api/runlog.py`：hours 范围校验 1..8760。
   - `api/actions.py`：`run_account_action` 支持 `request_id` 幂等键（进程内 TTL 缓存）。
   - `api/checkins.py` 禁止改 → 签到幂等只写测试固化。
5. 跑受影响主题 + 全量 pytest（工作树内）。
6. 更新工作树内 docs/superpowers/specs|plans 两个文件（已写），整理提交。
7. fast-forward 合回本地 dev（若 dev 推进则 rebase），只提交本地不 push。
8. 清理临时探针脚本与 .testdata 临时目录（仅自己造的）。
