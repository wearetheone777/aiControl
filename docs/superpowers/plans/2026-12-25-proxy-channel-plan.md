# 2026-12-25 代理池与渠道管理实现计划

## 前置
- 工作树：`.worktrees/feat-proxy-channel-20251225`，分支 `feat/proxy-channel-20251225`
- 只改：`backend/app/services/proxy_service.py`、`backend/app/services/channel_service.py`（仅加日志）
- 只新增测试：`backend/tests/test_proxy_channel_robustness.py`
- 新文档：本设计与本计划

**F 编号登记（F194–F195）**：条目 1（代理脏值回退直连 + 连续失败摘除 + 可用性诊断）= F194；条目 2（代理共享语义标注与显式独占租约）= F195。

## 步骤（TDD：先写红测试再实现）

### Step 1 红测：脏 URL 不被使用
- 新增测试文件，手工 `db.insert("proxies", ...)` 写入三种脏值（空串、缺 scheme、端口非数字）并绑定账号。
- 断言 `proxy_service.for_account(row) is None`；断言 `channel_service.build(row)` 的 DummyClient 不收到 `set_proxy` 脏串。
- 先跑该测试：确认缺 scheme / 端口非数字两例失败（红）。

### Step 2 绿：`proxy_service.for_account` 增加 URL 校验
- `for_account` 在解密后调用 `clean_url`，`ValueError`/空 → `None`；不抛异常。
- 保持 `proxy_id` 脏值（非整数）仍返回 `None`。

### Step 3 红测：连续失败摘除 + 恢复 + 可用诊断
- 新增测试：调用 `proxy_service.report_result(pid, False, "boom")` 连续 `FAIL_THRESHOLD` 次；断言 `for_account(row) is None`、`available_count()` 减少、`available_proxies()["down"]` 含该 pid、日志有记录。
- 再 `report_result(pid, True)` 后断言重新纳入。
- 冷却期自动到期（把 `down_until=0` 后）断言重新纳入。
- 先跑：红（函数不存在）。

### Step 4 绿：实现健康状态与诊断
- 新增 `FAIL_THRESHOLD=3`、`FAIL_COOLDOWN=60.0`、`_health`（线程锁 `_lock`）、`report_result(proxy_id, ok, error="")`、`available_count()`、`available_proxies()`、`_reset_health()`。
- `for_account` 检查 `_is_down(proxy_id)` → 返回 None；URL 先在 `_decrypt_url` 里过 `clean_url`。
- `report_result` 达阈值摘除并 `runlog.info("proxy", ...)`；恢复时同样日志；日志在锁外写。
- 全部测试变绿。

### Step 5 红测：共享语义与租约并发
- 两账号绑定同一 proxy：`proxy_usage(pid)["shared"] is True`，`proxy_usage_map()` 带计数，`available_proxies()["shared_count"]` 正确。
- `lease(pid, aid1)` 成功，`lease(pid, aid2)` 返回 None；`release` 后再 `lease` 成功。
- 多线程并发 `for_account` + `report_result` 不抛异常且最终状态一致。
- 先跑：红。

### Step 6 绿：实现 `proxy_usage` / `proxy_usage_map` / `lease` / `release` 与 `channel_service` 共享日志
- 用线程锁 `_lock` 保护 `_leases` 与健康状态；`note_shared_usage(proxy_id)` 按 (proxy_id, count) 去重写日志。
- `channel_service._apply_account_proxy`：`set_proxy` 后接 `_wire_proxy_health(client, proxy_id)`（给客户端 `request` 包一层，成败回报 `report_result`，不改返回/异常）+ `note_shared_usage`。

### Step 7 全量验证
- `cd .worktrees/feat-proxy-channel-20251225/backend`
- `python -m pytest tests/test_proxies.py tests/test_proxy_group_cooldown.py tests/test_proxy_e2e.py tests/test_channels.py tests/test_proxy_channel_robustness.py -q` 全绿
- `python -m pytest tests -q` 全量：预期仅 2 个已知环境失败。
- 清理 `backend/tests/_probe_proxy_channel*.py` 与临时 `.testdata`（若由本次探针创建）。

### Step 8 提交与合回
- 提交 spec/plan（只新增）+ 代码 + 新测试，一个 commit。
- 若 dev 已推进：在分支上 `git rebase dev` 后 `git checkout dev && git merge --ff-only feat/proxy-channel-20251225`。
- 不 push。

## 验收
- 4 个条目中 1、2 已修并有测试；3、4 有查证结论（范围外不改）。
- 新测试 + 受影响主题 + 全量测试（除已知环境项）全绿。
