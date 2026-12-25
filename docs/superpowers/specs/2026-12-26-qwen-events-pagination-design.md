# 千问办公会话事件分页漏读修复设计

## 根因（2026-12-26 只读实测取证）
- `GET /api/chat-sessions/{sid}/events` 是分页接口，返回 `{items, limit, offset, total}`。
- 适配器 `task_center_events` 写死 `offset=0, limit=200`；`_session_finished` 只在这 200 条里找 `type=result & method=prompt_response`（或 `method=''`）与 `type=error`。
- 只读实测：
  - session 4f6ad102… total=247，第 1 页 200 条中 199 条为 `session/update`、0 条信号；完成信号在第 246 条。
  - session a42c6761… total=203，第 1 页 199 条 `session/update`、0 条信号；完成信号在第 203 条。
- 找不到信号就每 3 秒重读同一个第 1 页，直到 300 秒超时判 failed。

## 方案对比
1. 只读更多单页（limit=1000）：依赖服务端最大 limit，若服务端封顶 200 仍漏，且无总条数保护。不选。
2. 适配器内按 `total` 合并翻页，并加 `max_pages` / `max_events` / 墙钟 `deadline_seconds` 预算上限（选定）：
   - 对 `_session_finished` 透明（仍读 `events.dict['items']`，判定条件一行不改，绝不把超时放宽为成功）。
   - 多重上限保证即使事件上万条或接口异常也不会把一次轮询拖成几十秒或死循环。
3. 让服务端按类型过滤：接口未核实支持按 type/method 过滤，不臆造参数。不选。

## 接口与行为
- `task_center_events(session_id, limit=200, *, max_pages=25, max_events=5000, deadline_seconds=8.0)`：
  - `limit` 收敛到 `[1, 200]`；首页请求 `offset=0, limit=limit`。
  - 非 2xx（含 401/403）立即原样返回该 Reply。
  - 合并各页 `items` 到首页响应字典副本里返回；`total` 取观测到的最大值。
  - 终止条件（满足其一即停）：
    1. 返回 `items` 为空；
    2. 已知 `total` 时 `offset + len(page_items) >= total`；未知 `total` 时 `len(page_items) < limit`；
    3. 已抓取页数 >= `max_pages` 或累计条数 >= `max_events`（截断到 `max_events`）；
    4. 下一页请求前，`time.monotonic() - started >= deadline_seconds`。
  - 每次 `offset += len(page_items)`（按实际返回条数推进，防重复页死循环）。

## 测试（先红后绿）
新文件 `backend/tests/test_qwenwork_events_pagination.py`，不改既有断言：
- 完成信号在第 246 条（>200）时 `_session_finished` 判完成；
- 分页边界 total=200（仅 1 次请求）与 total=201（2 次请求、第 201 条信号可见）；
- 第 2 页 `type=error` 事件仍判失败（`_wait_session` 返回 ok=False）；
- 翻页上限（超大 `total` / 服务端忽略 offset 重复返回同页时请求数不超过 `max_pages`、总条数不超过 `max_events`）、墙钟预算到期即停、后续页非 2xx 不死循环。
