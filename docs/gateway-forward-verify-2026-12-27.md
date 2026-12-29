# 网关真实转发验证（2026-12-27）

工作树 `.worktrees/gateway-forward-verify`／分支 `feat/gateway-forward-verify`，基线 `366dc7a`。
只提交本地、未 push；未触碰 `backend/data/**`、主目录三个未提交 docs、主目录两个 `.testdata-*`、版本号/依赖/CI/表结构/前端。

## 结论

**网关真实转发是通的**：真 socket 端到端（uvicorn 真端口 + 本地假上游）验证了
「请求真的到上游 → 上游回包真的回给客户端 → 用量按 Key 归属落库 → 无归属 403 → 越权拿不到别人的账号 → 5xx/超时按既有错误表处置」。

过程中发现并修掉一个**真实缺陷**：网关原先**每个上游尝试都新建一个 httpx 客户端**，而 httpx 每次构造都会
新建 SSLContext 并从 certifi 解析整份 CA 包；本机实测每次 1.8–5.3 秒（`httpx.Client()` 5.5 秒、裸 socket 0.00 秒可对照）。
结果是每个请求在**还没把请求发出去之前**就先白等几秒：端到端实测“上游毫秒级回包，网关侧 5.3 秒才发出、落库 5625ms”，
配置的单请求墙钟超时（`gateway_request_timeout_s`）也被这段开销拖成 7.9 秒才收尾。
修法只有一处：进程内复用一份 CA 上下文（校验口径与 httpx 默认完全相同）。修后同样场景落库 ~30ms、超时按配置 2 秒收尾。

## 一、链路盘点（`366dc7a`）

| 环节 | 位置 | 关键分支 |
| --- | --- | --- |
| 路由入口 | `backend/app/gateway/server.py:53` `routes()` | `/gateway/v1/models`、`/chat/completions`、`/messages`、`/responses`、`/messages/count_tokens` |
| 鉴权 / 开关 | `server.py:62` `authorize()` | 网关未开启 404；IP 黑/白名单 403；无 Key 401（single 环回且无 Key 时匿名放行）；`keys.verify()` 401/403/429 |
| Key 归属 | `server.py:101` `_owner_of()`；`keys.py:258` `verify()` | multi 下 owner 缺失 / =0 → `Refused(403, missing_owner)`；single 回落 owner 0 |
| 选号与隔离 | `pool.py:404` `candidates()`、`pool.py:397` `_key_owner()`、`pool.py:569` `pick()`、`pool.py:609` `_usable()` | multi 下按 Key 的 owner 过滤 `accounts.owner_id`；粘连会话同样校验 owner |
| 主流程 | `server.py:250/266` `_dispatch` / `_dispatch_traced` | 归一 → 模型/池白名单 → `owner = _owner_of(key)` → 按池顺序换号；`gateway_max_switches` 限次数 |
| 一次上游尝试 | `server.py:424` `_attempt()` | 读凭据 → `prepare()` → 建客户端 → `client.stream("POST", …)` → 401 换令牌重试一次 → ≥400 转 `UpstreamError` |
| 非流式 | `server.py:424` 内 `if not req.stream:` | 从队列聚合 chunk；`gateway_request_timeout_s` 到点 → 504 `code=timeout` |
| 流式 | `server.py:732` `_stream_out()` | 首字后不再换号；空闲按 `gateway_keepalive_seconds` 发注释帧；出错下发明确错误事件 |
| 错误处置 | `server.py:606` `_fail()` → `pool.py:329` `on_upstream_error()` | 401 失效换号；429 冷却；5xx 冷却+熔断；403/11140 标受限；11128 整池冷却 |
| 用量落库 | `usage.py:35` `record()`；调用点 `server.py:606/619/637/908/917` | 每次上游尝试一条；`owner_id=_owner_of(key)` 显式写入（multi 下不会退化成无归属） |
| 入站中间件 | `web.py:186` `HostOriginMiddleware`、`web.py:62` `SecurityHeadersMiddleware`、`web.py:234` `TokenMiddleware` | `/gateway/*` 不走面板令牌（`web.py:255` 只拦 `/api/` 与 `/app`），所以网关**必须**自己把 owner 约束住 |

要点：全局没有 `db.owner_scope` 包裹网关请求（TokenMiddleware 跳过 `/gateway/`），隔离完全靠
「Key 归属 → `_owner_of` 拒绝 → `pool.candidates` 按 owner 过滤 → `usage.record` 显式 owner_id」这条链，
本轮的用例就是逐环把它钉住。

## 二、实验设计

- **谁打谁**：pytest 进程内起 uvicorn（`127.0.0.1:0`，系统分配端口）跑真正的 `app.main.app`；上游是 stdlib
  `ThreadingHTTPServer` 起的假服务（同样 `127.0.0.1:0`）。客户端用一个复用的 `httpx.Client` 打真 TCP。
- **怎么把上游指到本机**：workbuddy 上游 `prepare()` 读凭据里的 `endpoint` 字段（`upstreams/workbuddy.py` `entry_plan/prepare`），
  所以账号凭据写成 `{"accessToken": "at-forward", "endpoint": "http://127.0.0.1:<port>"}` 即可，**不改任何生产代码**。
- **不打真实接口、不用真实 Key**：Key 由 `keys.generate()` 现生成；账号 token 是字面量假值；上游只会是本机假服务。
- **数据目录**：`backend/tests/.testdata`（本工作树内独立一份，不动主目录与 `backend/data`）。
- 假上游三种模式：`ok`（SSE 三帧，含 usage）、`500`（`{"code":"500","msg":"上游炸了"}`）、
  `stall`（先发一帧再挂住不结束，用来触发墙钟超时）。

## 三、红 → 绿证据

用例文件：`backend/tests/test_gateway_forward_e2e.py`（13 项）。

| 用例 | 钉住的点 | 修前 | 修后 |
| --- | --- | --- | --- |
| `test_real_forward_roundtrip_records_usage` | 上游真收到（路径 `/v2/chat/completions`、`stream:true`）、回包回客户端、用量 ok/11/7、上游只看到账号 token 不是网关 Key | 通过 | 通过 |
| `test_real_forward_stream_passthrough` | SSE 帧透传 + `[DONE]` + 流式用量 | 通过 | 通过 |
| `test_usage_stays_with_key_owner_in_multi[a/b]` | 两个 owner 交叉：A 的请求只打到 A 的上游、只记 A 名下（`owner_id/account_id/key_id` 三项都对） | 通过 | 通过 |
| `test_key_without_owner_is_refused_before_upstream[None/0]` | multi 下无归属 Key：403 `missing_owner`，上游零请求、零用量 | 通过 | 通过 |
| `test_key_cannot_use_another_owners_account` | 池里只有 B 的账号时 A 的 Key → 503 `no_available_account`，B 的上游零请求 | 通过 | 通过 |
| `test_upstream_5xx_cools_account_and_records_failure` | 500 → 换号/冷却、不重发同一账号、用量 failed/`code=500`、池里没号回 503；冷却期内再打不再碰上游 | 通过 | 通过 |
| `test_upstream_timeout_non_stream_returns_504_without_cooldown` | 非流式超时：504 `code=timeout`、落库 `failed/timeout`、账号**不**冷却（F141 口径） | 落库 ms **7983**（配置 2 秒）→ 断言失败 | 落库 ms ≈ 2000，客户端 ~2 秒拿到 504 |
| `test_upstream_timeout_stream_emits_error_event` | 流式超时：下发错误事件、不追加正常收尾、落库 `failed/timeout` | 通过 | 通过 |
| `test_verify_context_is_built_once` | CA 上下文只建一次 | `AttributeError`（修复不存在） | 通过 |
| `test_make_client_passes_cached_verify_and_respects_override` | 默认带缓存上下文、显式 `verify=` 不被覆盖 | `AttributeError` | 通过 |
| `test_forwarding_has_no_multi_second_client_setup` | 一次成功转发的服务端耗时不能是“几秒” | 落库 **5625–5640ms**（上游毫秒级回包）→ 断言失败 | 落库 ≈ 30ms |

红证据（把 `backend/app/gateway/server.py` 临时 stash 回 `366dc7a` 后跑）：

```
FAILED test_upstream_timeout_non_stream_returns_504_without_cooldown   实际落库 7983ms
FAILED test_verify_context_is_built_once                               AttributeError: no attribute '_verify_ctx'
FAILED test_make_client_passes_cached_verify_and_respects_override     AttributeError
FAILED test_forwarding_has_no_multi_second_client_setup                上游毫秒级回包，网关侧却用了 5625ms
4 failed, 9 deselected in 20.33s
```

绿证据（恢复修复后）：`13 passed in 16.72s`；网关相关全量 `471 passed`。

### 根因（实测，不是推断）

`httpx` 每次构造客户端都会 `ssl` 新建上下文并 `load_verify_locations(certifi)`：

```
ssl.create_default_context()                  0.02s
load_verify_locations(certifi) once           0.78s
httpx.AsyncClient() #1                        2.38s
httpx.AsyncClient() #2                        4.64s
httpx.Client()                                5.09s
httpx.Client(verify=<复用 ctx>)               0.01s
http.client / 裸 socket 打到同一个服务       0.00s
```

分段计时（修复前的一次成功转发）：`upstream.load/prepare/entry_urls` 都是 0.00s，**`make_client` 5.33s**，
之后 `__aenter__` 0.08s、上游立刻回包。即网关在“准备发请求”这一步白等了几秒。

## 四、改动清单

1. `backend/app/gateway/server.py`：新增 `_verify_context()`（进程内只建一次 CA 上下文）、`make_client()` 默认带上它，
   调用方显式传 `verify=` 时按调用方的。10 余行，不改变 TLS 校验口径（同一份 httpx 默认实现 / certifi 根证书）。
2. `backend/tests/test_gateway_forward_e2e.py`（新增，13 项）：真 socket 端到端 + 上面两项构造开销回归。
3. `docs/gateway-forward-verify-2026-12-27.md`（本文）。

未改：表结构、前端、依赖（`certifi` 是 httpx 的既有依赖，未新增）、CI、版本号、任何登录态/凭据逻辑。

## 五、仍存疑 / 未验证

1. **`write_result_unknown` 不是网关的口径**：它是适配器（签到写请求）的约定（`adapters/base.py:31/68`）。
   网关自己的既定约定是 F141：非流式超时 504 `code=timeout`、流式发错误事件并落 `failed/timeout`、**不冷却账号**，
   本次按文档断言并通过；没有把适配器口径硬套到网关上。
2. 上游 5xx 时网关池里还有别的账号会**换号重试**（`on_upstream_error` 返回 `switch`），全部换完才回
   503 `no_available_account`——这是既有约定，本次只验证了单账号场景与“冷却期内不再碰上游”。
3. 真实第三方上游（WorkBuddy / Trae / Qoder / CodeArts / 百度搭子）**没有**真实联调：本轮上游一律是本机假服务。
   真平台的头校验、风控码（11128）等仍是未验证项。
4. **全量回归没拿到“全绿”的干净证据**，原因是本机当时被其它任务占到 CPU 100%，以及任务类用例本身存在时序抖动：
   `test_task_stream` / `test_task_templates` 里会撞 “任务正在运行，等上一次跑完再试”（409），而且**每次失败的成员都不一样**
   （单独跑两个文件：3 项；我的模块排在前：2 项且换了成员；之前一次全量：4 项）。本轮改动只碰 `make_client`
   （构造 httpx 客户端时复用 CA 上下文），不涉及任务锁 / TaskBusy，所以不认为是本改动引起，但**未在干净基线上逐一对照复现**。
   另外 1 项是已知环境性失败：`test_deploy_template::test_install_script_syntax_and_wiring`（WSL bash 不认 `C:\` 路径）。
   已做过的对照：`python -m pytest tests -q -k "gateway"` → **471 passed**；端到端文件 → **13 passed**。（2026-12-29 在 dev `dbf8bfd` 上复测：`-k "gateway"` → **473 passed / 3210 deselected**、端到端文件仍 **13 passed**；+2 是此后新增的网关用例。）
5. 并发/长流场景未压测（单账号并发默认 1，本轮都是串行请求）。

## 六、复跑

```powershell
cd C:\code\zcode\aiControl\.worktrees\gateway-forward-verify\backend
python -m pytest tests/test_gateway_forward_e2e.py -q
```

只看网关相关：`python -m pytest tests -q -k "gateway"`（2026-12-27 471 passed；2026-12-29 在 dev `dbf8bfd` 复测 473 passed）。
