# 2026-12-25 代理池与渠道管理健壮性设计（proxy-channel）

## 范围与映射

| 条目 | 结论 | 落点 |
| --- | --- | --- |
| 1. 代理脏值与失效代理 | 成立，修 | `backend/app/services/proxy_service.py` |
| 2. 代理轮换公平性与并发安全 | 成立（部分），补共享标注 | `backend/app/services/proxy_service.py`、`channel_service.py` |
| 3. 渠道 key 的轮换与失效判定 | 查证不成立（不在限定范围） | 无对应实现；`gateway/keys.py` 属网关 Key，不在允许改动范围；`channel_service` 的通道回退已有 UNUSABLE_CODES 分流 |
| 4. 渠道与账号关联一致性 | 查证不成立（不在限定范围） | 无“渠道账号列表”配置；账号属主/状态过滤已在 `gateway/pool.py` |

## 条目 1：脏代理 URL 与连续失败摘除 · F194

### 现状证据（工作树探针）
- 空地址：`for_account` 返回 `None`（已回落直连）。
- 缺 scheme（`127.0.0.1:8080`）：`for_account` 返回原串，传入 `JsonClient.set_proxy` 抛 `ValueError: Unknown scheme for proxy URL`。
- 端口非数字（`http://127.0.0.1:abc`）：`for_account` 返回原串，`set_proxy` 抛 `InvalidURL: Invalid port: 'abc'`。
- 没有连续失败计数、运行时摘除、恢复机制；没有可用代理数量诊断函数；`proxies` 表只有建表时的字段，没有运行期健康列。

### 设计
- `for_account(a, skip_unhealthy=True)`：解密后对 URL 过 `clean_url` 校验；校验失败或为空 → 返回 `None`（直连），不抛错。
- 在 `proxy_service` 维护进程级运行期健康状态（不新增表，兼容不触表结构约定）：
  - `_health: dict[int, {fails:int, down_until:float, last_error:str, last_ok_at:float}]` + 锁。
  - 常量 `FAIL_THRESHOLD = 3`（连续失败次数）、`FAIL_COOLDOWN = 60.0`（秒，短冷却便于自动恢复）。
- `report_result(proxy_id, ok, error="")`：成功清空失败计数并恢复；失败累计，达到阈值后 `down_until = now + cooldown`；记录用 `runlog.redact`。
- `for_account` 在 `skip_unhealthy=True` 时如果 `_HEALTH[id]` 在冷却期（`down_until > now`）→ 返回 `None`（直连）；冷却过期后重新纳入（下一次成功或失败重新计）。
- `_apply_account_proxy` / 网关等调用方不用改签名就能享受到：`for_account` 默认跳过不健康代理。
- 诊断：新增 `available_proxies() -> dict` 返回 `{total, enabled, usable, down:[{id,label,until,fails,last_error}]}`；`proxy_service.available_count()`；`for_account` 在状态变化（首次进入摘除 / 恢复）时写一行 `runlog.info("proxy", ...)`，包含「可用 x/y，摘除 z」。
- 表结构不动，不写 `proxies` 行；运行期状态进程内有效（重启重置），测试用 `_reset_health()`。

### 错误语义
- 脏 URL → `None`（直连），与停用/过期一致；不抛异常、不把坏代理交给 `httpx`。
- 连续失败 → 摘除回直连 + 日志；恢复 → 重新纳入。

## 条目 2：并发安全与共享标注 · F195

### 现状证据
- 两个账号绑定同一个 proxy，`for_account` 都返回同一 URL，无共享提示，无并发占用语义。
- 代理池没有租约/保留 API；并发调用 `for_account` 可同时拿到同一代理。

### 设计（保持行为兼容、明确语义）
- 明确共享语义：**同一代理可以被多个账号共享（带会话 Cookie 的代理不做隐式独占）**，但在诊断和日志中标注共享。新增 `for_account(a, *, mark_shared=False)` 不改变 URL 选择；新增 `proxy_usage(proxy_id) -> {"accounts":[ids], "shared": bool, "count": int}` 与 `proxy_usage_map()`，`available_proxies()` 带 `shared_count`。`channel_service._apply_account_proxy` 对共享代理次数 `>1` 时写一行 `runlog.info("proxy", "代理 #id 被 N 个账号共享，按共享语义使用")`（只在状态变化时写一次，避免刷屏）。
- 并发安全：引入进程级并发租约 API `lease(proxy_id, account_id) / release(token)`（仅用于显式独占路径，默认 `for_account` 不调用，保持现有测试和网关行为不变）；`for_account` 用锁保护健康状态读写，保证并发下诊断一致。
- 公平性：现有系统是**按账号绑定**代理，不是轮换池；同账号永远拿到同代理是按号代理的设计语义（不是缺陷）。因此公平性条目的“轮换”不成立的部分记入查证不成立；并发共享语义按上一条明确标注并提供租约 API 供后续独占场景使用。
- 保留现有 `_cool_siblings` 行为不变（同出口兄弟账号关联冷却仍按 proxy_id 分组）。

## 条目 3 / 4：查证不成立说明
- 第 3 条：`channel_service.py` 的“通道”是 http/rpc/cdp/gui/browser 选择与回退，没有渠道 key 列表；`gateway/keys.py` 的网关 Key 校验是 401/403/429 分流，不存在“失效 key 被长期重试”的单点。限定改动范围不含 `gateway/**`，不越界改。
- 第 4 条：渠道配置没有账号列表字段；账号列表属主/状态过滤在 `gateway/pool.py` 已有（`status='active'`、`owner_id`），不在允许改动范围。

## 测试计划
新增 `backend/tests/test_proxy_channel_robustness.py`（不删改既有测试）：
1. 脏 URL（缺 scheme / 端口非数字 / 空）→ `for_account` 返回 None，`JsonClient.set_proxy` 不被喂脏串（用 DummyClient 记录调用即可）。
2. 连续失败达到阈值 → `for_account` 跳过（返回 None），`available_count` 下降并带日志；恢复 `report_result(ok=True)` 后重新纳入。
3. 冷却到期后自动重新纳入（monkeypatch 时间或 `down_until=0`）。
4. 共享代理诊断：两个账号绑定同代理 → `proxy_usage` shared=True，`available_proxies` 标注 shared；channel_service 应用代理不报错。
5. 租约并发：`lease` 同一 proxy 第二个租约返回 None，释放后可再租。
6. 多线程并发 `for_account` / `report_result` 不抛错，状态计数一致。

## 实现补充（落地时确认）

- `channel_service._apply_account_proxy` 在 `set_proxy` 成功后调用 `_wire_proxy_health`（给客户端 `request` 包一层，成功/失败回报 `proxy_service.report_result`，不改变返回值与异常形态）与 `proxy_service.note_shared_usage`（共享代理每个账号数档只写一次日志）。
- `available_proxies()` 返回 `{total, usable, usable_ids, down:[{id,label,fails,until,last_error}], shared_count}`；`available_count()` 返回可用数。
- `note_shared_usage(proxy_id)` 带进程内去重集合 `_shared_logged`，避免每次请求刷屏。
- `_decrypt_url` 校验通过返回原始字符串，不归一化改写地址与凭据编码。

## 兼容与约束
- 不改 `db.py` 表结构、不改 API/前端、不改其它服务。
- 保持现有 `for_account` 对停用/过期/绑定校验返回 None 的语义。
- 不写任何真实账号数据；测试在 `.testdata` 隔离目录。
