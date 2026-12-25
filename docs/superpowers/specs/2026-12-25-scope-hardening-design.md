# 作用域高风险入口收口设计（2026-12-25）

## 背景

上一批「作用域与归属一致性」交出了 29 项作用域路径清单，并点名了下面 4 个待修的高风险入口。本批只处理这 4 条，不改 db.py / db_scope.py / auth.py / api/** / adapters/** / 前端 / 既有测试。

## 条目 1：official_lottery 裸路由鉴权与归属绑定（P1）

### 现状与根因
- `backend/app/services/official_lottery.py` 直接挂 `Route("/app", ...)`、`Route("/app/{rest:path}", ...)`、`Route("/api/dumate/{rest:path}", ...)`、`Route("/api/dumate-anonymous/{rest:path}", ...)`，不走 `@endpoint`。
- `TokenMiddleware`（`backend/app/web.py`）只处理 `/api/` 开头的路径：`/app/booster` 在 multi 模式下完全绕过鉴权；`/api/dumate/*` 在 multi 下过登录，但 handler 没有绑定 owner 作用域。
- `_account_by_id` / `_default_account` 用无作用域的 `SELECT * FROM accounts ...`，普通用户 A 可以：
  - 用 B 的账号 id 请求 `/app/booster?account_id=<B>` 或 `/api/dumate/...?account_id=<B>`；
  - 不传 account_id 时，默认拿到「第一个百度搭子账号」（可能是别人的）。
- `_fetch_cached` 在后台线程里再次 `SELECT * FROM accounts WHERE id = ?`，若不加处理也会无作用域读账号。

### 设计口径
1. `TokenMiddleware` 在 multi 模式下把 `/app` 与 `/app/*` 也纳入会话鉴权（与 `/api/` 同一套 Bearer 会话解析、同样写 `request.state.user / owner_id / session_owner_id / session_token`）。single 模式保持原样，`/app` 不要求 `X-AIC-Token`，`/api/dumate/*` 继续是单用户代理豁免，既有 `test_p1` 行为不变。
2. `official_page` 与 `official_api` 在 multi 模式下：若 `request.state` 里没有已认证用户，直接返回 401（防御性兜底：即使未来 middleware 顺序变化也不会裸奔）；否则用 `web.request_owner(request)` 拿到 `(owner_id, write_owner)` 并在 `db.owner_scope(...)` 内做账号解析与后续查询：
   - 普通用户：读作用域 = 自己的 owner，`_account_by_id(B)` 查不到 → 页面 404 / API 401；cookie 里残留别人的账号 id 也会被忽略，回落到自己的默认百度搭子账号（没有则为空 → API 401）；
   - 管理员：按既有角色口径 `owner_id=None`（读全部），但必须先通过会话鉴权。
3. `_fetch_cached` 增加可选 `account` 参数，页面预热 / API 代理 / 任务缓存都直接传入已经在作用域内取到的账号行，后台线程不再无作用域重新查 accounts。
4. 单用户模式（桌面 / APK）行为不变：仍可不带账号 cookie 默认回落第一个百度搭子账号。

### 验收
- 两个普通用户 A、B 各有自己的百度搭子账号；A 用 B 的 id 请求页面 → 404、请求 API → 401，且 `_forward` 一次都没拿到 B 的 Cookie/代理。
- A 带 B 的 `aic_official_acct` cookie 请求 API → 只用 A 自己的账号。
- multi 未登录访问 `/app/booster` → 401。
- single 模式既有官方抽奖代理测试保持通过。

## 条目 2：custom_service 无作用域回落

### 现状与根因
`get()` 与 `_visible_rows()` 在 `owner == 0 and current_write_owner() is None` 时走无 `owner_id` 条件的查询，`template_for()` 永远 `WHERE key = ?`。multi 模式下无请求作用域（后台线程 / 服务层直调）会读到任意 owner 的同名自定义平台，甚至把别人的模板拿给适配器工厂。

### 设计口径
统一口径：无活动用户作用域时只允许看到全局 `owner_id = 0` 的行（与 settings 全局键同一归属），绝不跨 owner。实现上删除无作用域分支：
- `_owner()` 保持「`db.write_owner()` 有值用该值，否则 0」；
- `get(key)`：`WHERE key = ? AND owner_id = ?`；
- `template_for(key)`：`WHERE key = ? AND owner_id = ?`；
- `_visible_rows()`：`WHERE owner_id = ?`。

single 模式所有行 `owner_id = 0`，行为不变；multi 下用户平台 `owner_id > 0`，无作用域时返回 None / 空列表（fail-closed）。后台任务在任务属主作用域内运行，仍能拿到自己的模板。

### 验收
- multi 下同一 key 分别属于 alice / bob（以及一条 owner_id=0 全局行）：无作用域 `get` / `template_for` 只返回全局行（没有全局行则 None），`_visible_rows` 不含 alice / bob；alice 作用域只返回 alice 的行；bob 只返回 bob 的；single 模式保持原行为。

## 条目 3：credit_service 管理员写他人数据的归属

### 现状与根因
`sync_expiries()` 在入口捕获一次 `owner, write_owner = db.current_owner(), db.write_owner()`，然后在每个账号的 `one(row)` 里统一用这个作用域：
- 管理员触发时 `owner = None`、`write_owner = 管理员 id`；
- 遍历到别人的账号时，`apply_expiry_rules` 用 `db.insert` 写出的 `point_expiries` 被落成管理员的 owner_id；直接用 `tx().execute` 的 `sync_package_expiries` / `snapshot` 在管理员作用域下（`_scope_active()` 为假）甚至不带 owner_id，落成 0。

### 设计口径
子表归属一律跟随「该账号的 owner」：
- `sync_expiries.one(row)` 在 multi 模式下按 `int(row["owner_id"])` 逐账号 `db.owner_scope(account_owner, write_owner=account_owner)`；single 模式沿用原有调用方作用域（原本就是 None/0，无隔离）。
- 增加 `_account_owner(account_id)` 小助手：multi 下从 accounts 行取 owner_id；`sync_package_expiries` 与 `snapshot` 也各自在账号属主作用域内执行子表写入，覆盖非 `sync_expiries` 路径的直接调用（如积分构成页直接调 `sync_package_expiries`）。
- 账号属主缺失（0）时按 0 写入/只读 0，不会变成管理员或跨 owner。

### 验收
- multi 下 alice 建 codearts 与 workbuddy 账号，管理员通过接口/服务触发 `sync_expiries()`：新写出的 `point_expiries`（reported 逐包与平台到期）、`balance_snapshots`、`balance_samples` 行的 `owner_id` 都等于 alice 的用户 id，不等于管理员 id、也不是 0。
- 原有 single 模式到期同步测试保持通过。

## 条目 4：缺失归属的入口显式守卫

### 现状与根因
- `login_service.start()` 在应用内登录分支把 `(db.current_owner(), db.current_write_owner())` 原样捕获进 `HostedLogin` 的 scope lambda。multi 下若没有活动作用域，捕获到 `(None, None)`，巡检线程落库时账号被写成 `owner_id=0`。`_write_account` 落库前也没有校验写归属。
- `gateway/server._owner_of(key)` 在 key 为空或缺少 `owner_id` 时返回 `None`：multi 下会退化成「不按 owner 写用量 / 查全部」或把用量写成 owner 0。

### 设计口径
遵循既有「multi 缺归属即拒绝，single 回落 owner 0」口径：
- `login_service.start()` 应用内登录分支：multi 模式下先校验 `db.write_owner()` 有效（非 None / 非 0），缺失则抛 `LoginError` 拒绝发起，不创建 HostedLogin（不捕获空作用域）。
- `login_service._write_account()` 落库入口：multi 模式下调用 `auth.require_owner_scope(db.write_owner())`，缺失抛 `AuthError(403)`，保证即使 HostedLogin 被直接构造且未给 scope，也不会写出 `owner_id=0` 的账号。
- `gateway/server._owner_of(key)`：single 模式 key 缺失 / 缺 `owner_id` 明确回落 `0`；multi 模式 key 缺失或 `owner_id` 缺失 / 0 抛 `Refused(403, ..., code="missing_owner")`；`authorize()` 在 `keys.verify()` 后立即调用 `_owner_of(key)` 完成校验，使所有网关入口（models / chat / messages / responses / count_tokens）在发往上游前就拒绝缺归属 Key；合法 Key 返回整数 owner_id，后续用量记录 / 告警写入都拿到确定归属。

### 验收
- multi 下无作用域调用 `login_service.start()`（应用内登录）→ `LoginError`，不产生会话 / 账号；
- multi 下直接构造 `HostedLogin` 且 scope 缺失，poll 落库 → `AuthError(403)`，accounts 没有 owner_id=0 新行；
- multi 下 `_owner_of(None)`、`_owner_of({"owner_id": None})`、`_owner_of({"owner_id": 0})` 抛 403 `missing_owner`，正常归 Key 返回整数 id；single 下回落 0；
- multi 下用缺归属 Key 请求 `/gateway/v1/models` → 403 JSON `missing_owner`（不是 500）。

## 测试与文档范围

- 新增测试：`backend/tests/test_scope_hardening_official_lottery.py`、`test_scope_hardening_custom.py`、`test_scope_hardening_credit.py`、`test_scope_hardening_login_gateway.py`。
- 不改任何既有测试文件；不改 db.py / db_scope.py / auth.py / api/** / adapters/** / 前端 / 既有 docs。
- 本设计稿与配套计划为本批唯一新增文档。
