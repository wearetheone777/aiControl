# 多用户隔离端到端演练（2026-12-27）

> 目的：拿到**可核对的证据**，而不是口头结论。演练脚本 `tools/verify_multiuser_isolation.py`（只用标准库，不加依赖）。
> 本文 = 只读盘点 + 演练方法 + 修复前后对照 + 复现步骤。演练全程不碰真实账号、不出网、不调宿主级功能、不读写 `backend/data/`。
> 它现在也是 pytest 里的一条自检，默认全量就带着，不依赖 Docker：`cd backend && python -m pytest tests -m isolation -q`（§7.1）。
> 记录按 AGENTS.md 文档约定：没做的验证写「未验证」（§8）。
> §9 是第二轮的 **owner 作用域接线审计**：把全部入口逐类判定，列出设计允许的全局读 / 写；那一轮没有确认新的跨用户读写漏洞，没有代码改动。

## 1. 结论

| 后端 | 被测代码 | HTTP 往返 | 检查项 | 通过 | 失败 | 错误 | 已知口径 |
|---|---|---|---|---|---|---|---|
| 本机 second instance | 修复前 `c55eb2a` | 455 | 450 | 434 | **12** | 0 | 4 |
| Docker（WSL 里的守护进程） | 修复前 `c55eb2a` | 455 | 450 | 434 | **12** | 0 | 4 |
| 本机 second instance | 修复后 `8d783b3` | 455 | 450 | **446** | 0 | 0 | 4 |
| Docker | 修复后 `8d783b3` | 455 | 450 | **446** | 0 | 0 | 4 |
| 本机（复跑一遍） | 修复后 `8d783b3` | 455 | 450 | **446** | 0 | 0 | 4 |

五轮用同一份脚本跑。修复前两轮的逐项结论完全相同，修复后三轮也完全相同；逐项对照，修复前后**恰好 12 项**由失败变通过，没有别的变化。

- 修复前的 12 项失败恰好是两个真实缺陷的全部表现，都已修复（提交 `8d783b3`，先红后绿，见 §4）：
  1. **【中危】全局搜索 `/api/search` 跨用户读**。A 搜 B 的任务名 / cron / 账号别名能拿到 B 的任务和通知；连搜「签到」「webhook」这种通用词，
     也会把 B 和管理员的日报、测试通知行返回来（A 搜「签到」得到通知 id `[7, 5, 2]` = 管理员的 + B 的 + A 的）。
     根因不在搜索本身，而在 `db_scope` 给 SQL 注入 owner 条件时没加括号（§4.1）。10 项失败（A→B、B→A 各 5 个搜索词）。
  2. **【低危】`/api/tasks/jobs/now` 泄露别人的任务作业**。普通用户看得到别人任务的 `task_<id>` 和下次执行时间（§4.2）。2 项失败。
- 修复后：A 搜「签到」只得自己的 `[2]`，B 只得 `[5]`；作业清单里只有自己的 `task_<id>` 和系统作业。
- 「已知口径」4 项不计入失败：抽奖活动配置 `lotteries` 是全平台共享的，代码里写明的设计（§6.1）。
- 其余全部通过，包括：
  - 认证：未登录 / 伪造令牌 / 外站 Origin 全部被挡；首位管理员只能初始化一次（409）；没开放注册时注册 403。
  - 角色：29 条带管理员守卫的路由，以 A、B 两个普通用户身份逐个方法探测，全部 403；40 条宿主级路由静态核对全部带守卫。
  - 交叉读：64 个读接口 × A、B 各调一遍，响应里没有对方的标记；拿对方账号 id 直接读 → 404。
  - 越权写：38 次拿 B 的 id 读 / 改 / 删 / 跑全部被挡，B 的数据前后逐字节一致（sha256 相同）。
  - 导出：5 个 CSV 只含自己的行；备份接口对普通用户 403。
  - 设置：用户级设置互不影响；普通用户夹带整台设备的键改不动。
  - 网关：无 Key / 伪造 Key 401；B 的 Key 列得出 `qoder/default`（池里有他的候选账号），A 的列不出；A 的 Key 请求该池被拒。
  - 生命周期：停用后旧会话立即失效；keep 删除 → 孤儿数据只有管理员看得到 → 转交给 A；purge 报告的逐表计数等于 B 删前自己看到的条数；
    注册出来的是普通用户；A 把自己改成管理员 → 403。
  - 数据库普查：已删除用户无残留行、无孤儿 owner、子表与父表归属一致、无跨用户标记污染（§5）。
- 本机 Docker 可用（转发到 WSL 的 `docker.cmd`），所以主证据是 Docker；用户指定的降级方案（本机 second instance + 独立 DATA_DIR）
  也完整跑通，两种后端结果逐项一致。

## 2. 只读盘点

数据来自脚本的盘点阶段（导入后端包，遍历 Starlette 路由表，读处理函数源码），完整路由表见证据目录里的 `inventory.json`。

### 2.1 隔离怎么生效

- multi 模式（`AICTRL_AUTH=multi`）下 `/api/*` 都过 `TokenMiddleware`（`backend/app/web.py:234`）。`@endpoint` 包装器（`web.py:326`）
  在每个请求外层进 `db.owner_scope(owner_id, write_owner=...)`（`web.py:343`）：普通用户的 owner 是自己的用户 id；管理员 owner 为 `None`，
  读全部，写进去的行归自己（`db.py:37`）。
- `db.OWNED_TABLES`（`backend/app/db.py:28`）里的业务表由 `db_scope.rewrite()`（`backend/app/db_scope.py:210`）自动加归属：
  SELECT / UPDATE / DELETE 注入 `owner_id = ?`，INSERT 自动补 `owner_id` 列；认不出来的语句抛 `ValueError`（fail-closed）。
- 管理员接口两种写法：`@endpoint(..., admin=True)` 由包装器先 `require_admin`（`web.py:308`）；或者在处理函数里自己判
  （`require_admin(request)` / `admin._guard(request)` / `_admin_only(request)` / `user["role"] != "admin"`）。

### 2.2 `require_owner_scope` 入口

定义：`backend/app/services/auth.py:356`。调用点共 7 处，全在「写」路径上——服务层在请求作用域之外被调用时（后台作业、内部流程）
不让写操作落到没有 owner 的状态：

| 位置 | 代码 | 所在函数 |
|---|---|---|
| `backend/app/gateway/model_rules.py:124` | `auth.require_owner_scope(db.write_owner())` | `_require_write_scope()`（117） |
| `backend/app/gateway/model_rules.py:139` | `_require_write_scope()` | `create()` |
| `backend/app/gateway/model_rules.py:150` | `_require_write_scope()` | `update()` |
| `backend/app/gateway/model_rules.py:161` | `_require_write_scope()` | `remove()` |
| `backend/app/gateway/model_rules.py:168` | `_require_write_scope()` | `apply()` |
| `backend/app/services/login_service.py:273` | `return _write_account(flow, result)` | 登录流程收尾 |
| `backend/app/services/login_service.py:281` | `auth.require_owner_scope(db.write_owner())` | `_write_account()`（276） |

读路径没有强制守卫，靠 `db_scope` 自动改写；这正是 §4.1 那个缺陷能长期存在的原因——注入条件写错时没有任何一道额外的检查。

### 2.3 裸路由（不经 `@endpoint`）

共 12 条，分四组：

| 路径 | 方法 | 登记位置 | 鉴权与归属 |
|---|---|---|---|
| `/gateway/v1/models` | GET | `backend/app/gateway/server.py:54` | 网关入口。`authorize()`（62）验 Key，`_owner_of()`（101）要求 Key 有明确归属；转发时在 `db.owner_scope(owner)` 里落库（341） |
| `/gateway/v1/chat/completions` | POST | `gateway/server.py:55` | 同上 |
| `/gateway/v1/messages` | POST | `gateway/server.py:56` | 同上 |
| `/gateway/v1/responses` | POST | `gateway/server.py:57` | 同上 |
| `/gateway/v1/messages/count_tokens` | POST | `gateway/server.py:58` | 同上 |
| `/app`、`/app/{rest:path}` | GET | `backend/app/services/official_lottery.py:338-339` | 官方抽奖页与同源代理，在 `db.owner_scope(owner_id, write_owner=…)` 里处理（111 / 293） |
| `/api/dumate/{rest:path}`、`/api/dumate-anonymous/{rest:path}` | 6 个方法 | `official_lottery.py:340-341` | 同上 |
| `/api/inbound/event` | POST | `backend/app/api/inbound.py:27` | 入站回调。不走面板令牌，由 `services.inbound` 做 HMAC 验签 / 时间窗 / 重放 / 限流；没有 owner 概念 |
| `/api/health`、`/healthz` | GET | `backend/app/main.py:89` | 公开。`/healthz` 不含账号别名与凭据 |

### 2.4 管理员接口的守卫

184 条路由里：经 `@endpoint` 172 条，裸路由 12 条。

- **声明 `admin=True`：52 条**（包装器统一 403）。分布：备份 6（`api/backup.py:22-99`）、一次性浏览器登录 6、抓包 7、自检 / 维护 / 诊断导出 4
  （`doctor`、`maintenance/storage`、`maintenance/cleanup`、`diagnostics/export`）、宿主 RPC / 界面点击 / 密钥 / 能力 / 截图 7、同步 5、
  登录态切换 5、运行日志 3、千问浏览器导入 2、网关客户端 4。
- **处理函数内自己判：17 条**，其中 3 条只管部分方法（读对普通用户开放、写只给管理员）：

| 路由 | 守卫 | 管哪些方法 | 位置 |
|---|---|---|---|
| `POST /api/accounts/import` | `require_admin` | POST | `api/accounts.py:126` |
| `GET /api/import/scan` | `require_admin` | GET | `api/accounts.py:180` |
| `GET /api/import/scan-all` | `require_admin` | GET | `api/accounts.py:189` |
| `POST /api/accounts/import-batch` | `require_admin` | POST | `api/accounts.py:285` |
| `GET,POST /api/admin/users` | `admin._guard` | 全部 | `api/admin.py:24` |
| `GET /api/admin/orphans` | `admin._guard` | GET | `api/admin.py:38` |
| `POST /api/admin/orphans/{owner_id}/transfer` | `admin._guard` | POST | `api/admin.py:58` |
| `POST /api/admin/orphans/{owner_id}/purge` | `admin._guard` | POST | `api/admin.py:75` |
| `DELETE,PUT /api/admin/users/{user_id}` | `admin._guard` | 全部 | `api/admin.py:88` |
| `GET /api/admin/audit` | `admin._guard` | GET | `api/admin.py:133` |
| `GET,PUT /api/admin/settings` | `admin._guard` | 全部 | `api/admin.py:144` |
| `GET,PUT /api/gateway` | 角色判断 | **只管 PUT** | `api/gateway.py:21` |
| `POST /api/gateway/privacy-headers` | 角色判断 | POST | `api/gateway.py:41` |
| `GET,POST /api/gateway/model-rules` | `_admin_only` | **只管 POST** | `api/gateway.py:204` |
| `DELETE,PUT /api/gateway/model-rules/{rule_id}` | `_admin_only` | 全部 | `api/gateway.py:217` |
| `POST /api/gateway/model-rules/{rule_id}/apply` | `_admin_only` | POST | `api/gateway.py:236` |
| `GET,PUT /api/gateway/pricing` | 角色判断 | **只管 PUT** | `api/gateway.py:273` |

- **动态探测：29 条** = 函数内守卫的 14 条（17 条里去掉 3 条本机导入）+ 15 条没有副作用的 `admin=True` 路由（备份的 plan / export / preview / auto、
  抓包的 status / flows / ca.pem、doctor、maintenance/storage / cleanup、screenshots、sync 的 config / list、runlog）。以 A、B 身份逐个受管方法
  发空请求体，期望 403。这些接口就算守卫失效，读写的也只是这个一次性实例自己的数据目录（截图库、抓包 CA 都在 `DATA_DIR` 下）。
  3 条只管写方法的路由，其 GET 另以 A 调一次，响应里不得出现 B 的标记。
- **只做静态核对：40 条宿主级路由**（37 条 `admin=True` + 3 条本机导入的函数内守卫）。守卫万一失效会有真实副作用（切客户端、开浏览器、抓包、
  本机导入、同步上传 / 还原、备份导入、打开目录），演练**不发请求**，只核对「带守卫」这一事实。
- **不调：1 条** `POST /api/accounts/nicknames/refresh`（会对真实平台发请求，演示账号没有意义）。

### 2.5 最可能串数据的 3 个面

1. **全局搜索 `/api/search`** —— 一条接口查五张表，查询条件是「多列 LIKE 用 OR 串起来」，完全依赖 `db_scope` 自动注入。
   **已证实会串**（§4.1）：`backend/app/api/search.py:66-82`。
2. **网关 Key → 账号池选号** —— 裸路由，不经过 `@endpoint`；候选账号的 owner 过滤是 `pool.candidates()` 里手写的
   `owner_id = ?`（`backend/app/gateway/pool.py:404-424`，owner 来自 `_key_owner()`，397），不走 `db_scope`。这里写错不会触发任何
   fail-closed 检查。**演练未发现串数据**（差分见 §1），但只验证到选号这一步，没有真的转发（§8）。
3. **管理员备份导出 / 还原** —— `admin=True`，导出是全库口径（`backend/app/services/backup_service.py:475`），含所有用户的凭据与设置；
   还原时有 `_scope_delete()`（723）按 owner 清理。普通用户 403（演练证实）；风险在「管理员拿得到全部数据」本身，多租户部署要知道（§6.2）。

附带一条演练新发现的：**调度器全局快照** `/api/tasks/jobs/now`（§4.2）。调度器必须看到所有 owner 的任务（`task_service.py` 的 `reload()`
注释说明了原因），它把这份全局视图原样给了普通用户。

## 3. 演练方法

- **实例**：Docker —— 镜像只由 `Dockerfile` + `backend/requirements.txt` + `backend/app` + `frontend/dist` 现场构建成临时 tag
  `aicontrol:drill-<时间戳>`（不动已有的 `aicontrol:local`），容器 `aic-drill-<时间戳>`，端口只发布到 `127.0.0.1` 的临时端口；
  跑完 `docker cp` 取出 `/data`，再删容器、匿名卷和镜像。本机 second instance —— `backend/.venv` 里的 uvicorn 子进程，
  `AICTRL_DATA_DIR` 是证据目录下的 `data/`，临时端口。两种都是 `AICTRL_AUTH=multi`、`AICTRL_SEED=0`。
- **被测代码**：`--git-ref <提交>` 用 `git archive` 把那个提交导到临时目录来跑，不受工作区未提交改动影响；修复前后用同一份脚本对照。
- **用户**：A（alice）、B（bob）普通用户互相交叉验证；C（carol）走生命周期；D（admin）管理员，兼对照组。
  每人一个唯一标记 `q<名字首字母><随机串>`，出现在他建的所有名字里（账号别名、任务名、平台名、代理、Key、抽奖活动、通知正文）。
  任务的 cron 落在 3 / 6 / 12 / 18 小时之后，演练期间调度器不会去跑。
- **不出网、不动宿主**：账号全是演示凭据（`"mock": true`，适配器离线）；40 条宿主级路由不调用（§2.4）。
  唯一放在真实平台上的账号是网关差分用的（qoder 池 + 假令牌），只为了让我们能看到「B 的 Key 有候选、A 的没有」；它从不被选中转发，
  用完立刻删除并清出回收站。A 的 Key 请求的是「只有 B 有账号的池」，选不到号直接被拒，不会打到上游。
- **标记怎么判「串了」**：读接口按文本——响应里不得出现对方的标记；搜索额外按行 id 比对——账号 / 任务 / 通知三个分组各比各的，
  结果里不能有对方的行（通知正文不随搜索结果返回，只看文本会漏掉「把对方的通知行给了出来」）。这两个比对方式是在演练中校正出来的：
  第一版只比全文，既会被响应里回显的查询词误伤，也会漏掉按 id 才看得出来的通知行。校正后修复前的失败项从 8 变成 12（多出来的 4 项是通用词搜索），
  修复后稳定为 0——这也是为什么修复前后必须用**同一份脚本**对照。
- **证据目录**（`runs/multiuser-isolation-e2e/<名字>/`，`runs/` 不入库，复现命令见 §7）：
  `report.md` / `report.json`（逐项检查：期望、实际、结论）、`summary.json`（计数与逐项结论，拿来对比两次演练）、
  `transcripts.jsonl`（全部 HTTP 往返，敏感字段打码，响应体带 sha256）、`inventory.json`（路由表 + 每条路由是否被调到）、
  `db-census.json`（归属普查）、`db/aicontrol.db`（停机后合并 WAL 的库副本，带 sha256）、`server.out.log`、`build-manifest.json`。

## 4. 缺陷与修复（提交 `8d783b3`）

### 4.1 【中危】`db_scope` 注入的 owner 条件没加括号 → `/api/search` 跨用户读

- **现象**（修复前证据，本机与 Docker 一致）：A 搜 `<B 的 cron>` 得到 B 的任务 `{"id": 2, "name": "task-<B 的标记>", "cron": "53 7 * * *", ...}`；
  A 搜 B 的任务名 / 账号别名得到 B 的日报通知行；A、B 搜通用词「签到」都得到通知 id `[7, 5, 2]`（管理员的、B 的、A 的日报），
  搜「webhook」得到对方的测试通知行。账号那一组没漏，因为 `search.py:40` 自己写了括号。
- **根因**：`_rewrite_select / _rewrite_update / _rewrite_delete` 把条件直接拼在 WHERE 后面：
  `WHERE <owner 条件> AND a LIKE ? OR b LIKE ?`。AND 比 OR 优先，等价于 `(owner AND a) OR b` —— `b` 这一分支完全不看 owner。
  任何带顶层 OR 的 WHERE 都中招，UPDATE / DELETE 同理（本次没有找到这样的写入口，但机制上一样）。
- **修复**：`backend/app/db_scope.py:262` 新增 `_wrap_where()`，注入写成 `WHERE (<owner 条件>) AND (<原条件>)`。
  原条件的结尾在「只抹注释、保留字符串字面量」的文本上找（`GROUP BY / HAVING / ORDER BY / LIMIT / OFFSET / WINDOW / RETURNING` 之前），
  所以条件末尾的 `'active'` 不会被当空白切掉，行尾 `-- 备注` 也不会把右括号吃掉。`_strip_literals()` 为此加了 `keep_literals` 参数（43）。
  影响面：multi 模式下所有带 WHERE 的业务查询的 SQL 文本（语义不变，只是多了括号）；全量测试覆盖了这些查询。
- **没有改 `search.py`**：根因在注入器，在那里修一次覆盖所有现在和将来的调用方。

### 4.2 【低危】`/api/tasks/jobs/now` 把全局调度器快照给了普通用户

- **现象**（修复前证据）：A 的作业清单里有 `task_2`、`task_3`（B 和 D 的任务），带下次执行时间。
- **修复**：`backend/app/services/task_service.py:723` 新增 `Scheduler.panel_snapshot()`，带 owner 作用域时只保留自己的任务作业和系统作业
  （`cred_patrol`、`credential_watch`、`report` …）；管理员和后台线程不受影响。`backend/app/api/tasks.py:107` 改调它。

### 4.3 先红后绿

| | 结果 |
|---|---|
| 新增用例（修复前写的） | `backend/tests/test_db_scope.py` +7：SELECT / UPDATE / DELETE 的括号与参数顺序；内存库真跑一遍证明 OR 分支绕不过 owner（修复前查出 owner 8 的行）；`GROUP BY / HAVING / ORDER BY / LIMIT` 留在括号外；行尾 `--` 注释；注释后换行接 ORDER BY；条件以字符串字面量结尾。`backend/tests/test_multiuser_isolation_read.py` +2：`/api/search` 搜不到对方的任务 / 通知（自己与管理员的对照在内）；`/api/tasks/jobs/now` 只列自己的任务作业（管理员对照在内） |
| 修复前 | `7 failed / 12 passed`（当时新增的 5 + 2 条全红，旧用例全绿） |
| 修复后 | 两文件 `21 passed` |
| 相关主题 | 隔离 / 作用域 / 备份跨 owner / API 共 11 个文件 `83 passed` |
| 全量 | `cd backend && python -m pytest tests -q` → **3025 passed / 5 xfailed / 0 failed**（退出码 0，共 3030 项；修复那轮 +9，接进 pytest 这轮 +2） |
| 端到端演练 | 修复前 `c55eb2a`：434 通过 / 12 失败；修复后 `8d783b3`：446 通过 / 0 失败（本机与 Docker 各一遍，见 §1） |

> **2026-12-29 复测**（dev `dbf8bfd`）：全量 `cd backend && python -m pytest tests -q` → **3 failed / 3679 passed / 1 skipped**（共 3683 项，615 秒）。表里的 3025 / 5 xfailed 是当轮快照：此后新增了用例，且 2026-12-28 把 `test_e2e_contracts.py` 里 5 条 strict xfail（四条口径差）修成普通回归，所以今天看到的是 0 xfailed——都不是隔离回归。那 3 条红与本主题无关，见 README「当前已知红」。

### 4.4 永久回归 + pytest 里的自检

把 owner 注入改坏的后果现在有两道永久的闸，都用「换回修复前的 `db_scope.py`」验证过会红（验完从 git 还原，`git diff` 为空）：

| 闸 | 做什么 | 换回修复前的 `db_scope.py` |
|---|---|---|
| `backend/tests/test_multiuser_isolation_read.py::test_top_level_or_never_bypasses_owner_filter_through_db_layer` | 不走接口，直接经真实 db 层在 alice 的作用域里执行带顶层 OR 的 SELECT / UPDATE / DELETE（每个分支都同时命中两个人的行），断言只能看到 / 改到 / 删到自己的。只认行为不认 SQL 文本 | **红**：SELECT 多出 `bob-other` 等行 |
| `backend/tests/test_isolation_drill.py`（标记 `isolation`） | 把演练脚本跑成一条测试（§7.1） | **红**：436 通过 / 10 失败，10 项全是全局搜索 |

纯函数层的 7 条（`test_db_scope.py`）和接口层的搜索用例是 `8d783b3` 里一起加的，见 §4.3。

单独入口：`cd backend && python -m pytest tests -m isolation -q` → `1 passed, 3682 deselected`（2026-12-29 在 dev `dbf8bfd` 上复测，约 18 秒；此前的 3029 是当轮快照）。环境不支持的路径也验过：
用一个导入即报错的假 `uvicorn` 模块模拟 → `1 skipped in 4.24s`，skip 的原因里带实例日志的最后几行。

## 5. 数据库归属普查

演练收尾时停掉实例，把库复制出来合并 WAL（副本带 sha256），只读这份副本逐表统计。演练结束时用户只剩管理员 D（owner 1）和 A（owner 2）：
B 被 purge，C 先 keep 删除再把数据转交给 A，注册用户被 purge。

| 表 | 行数 | 按 owner |
|---|---|---|
| `accounts`、`checkin_records`、`point_ledgers`、`point_expiries`、`balance_samples`、`balance_snapshots`、`notifications` | 各 7 | 1: 1，2: 6（A 自己的 3 个账号 + 转交来的 C 的 3 个账号及其子表行） |
| `tasks` | 3 | 1: 1，2: 2 |
| `task_runs`、`proxies`、`gateway_keys`、`lottery_records` | 各 2 | 2: 2 |
| `custom_platforms` | 3 | 2: 3 |
| `settings` | 6 | 0: 3（整台设备的键），2: 3（A 的用户级键） |
| `sessions` | 3 | 1: 2，2: 1 |
| `users` | 2 | 1: 1，2: 1 |
| `lotteries`（共享表，不在 `OWNED_TABLES`） | 3 | 0: 3（A、B、C 建的活动配置；B、C 已删除，配置还在，见 §6.1） |

- 已删除的用户（B、C、注册用户）在带 `owner_id` 的表里**没有残留行**；没有孤儿 owner（`owner_id` 指向不存在的用户）。
- 子表与父表归属一致：带 `account_id` 的表 vs `accounts`、`task_runs.task_id` vs `tasks`、`gateway_usage.key_id` vs `gateway_keys`、
  `sessions.user_id` vs `users`，0 处不一致。
- 跨用户标记污染 0 行（转交给 A 的 C 数据、管理员自己的日报本来就会列出所有人的账号，这两类按口径放行）。
- `owner=0` 的行只有两类：整台设备的设置键，和共享的抽奖活动配置。
- 库副本 sha256（前 16 位）：修复前 本机 `8e7391c8372c6565` / Docker `b0bb0f18a80ac9f8`；修复后 本机 `3dcad496767cc3ff` / Docker `0cbcfde68d23f87f` /
  复跑 `d728a9430835bf43`。Docker 构建上下文 sha256（前 16 位）：修复前 `9b94e89107b7b564`，修复后 `167945e3dbe54f82`（文件内容变了，上下文哈希跟着变）。
  每轮的用户名标记、时间戳都不同，所以库哈希逐轮不同；可比对的是逐项结论（§1）。

## 6. 已知口径与观察（本轮未改）

1. **抽奖活动配置全平台共享**。`lotteries` 已移出 `OWNED_TABLES`，`backend/app/api/lottery.py:44` 的注释写明「所有用户看到同一份抽奖活动」。
   演练里 A 的 `/api/lottery` 看得到 B 建的活动（记为已知口径）；用户被删除后他建的活动配置仍留在表里。任何用户都能改 / 删共享的活动配置。
   **删活动的语义**（第三轮修复，回归 `backend/tests/test_lottery_shared_delete.py`）：抽奖记录 `lottery_records` 各归各的（在 `OWNED_TABLES` 里），
   删除只清调用者自己的记录；还有别的用户的记录引用这个活动时，共享配置保留，返回体写明 `deleted_records` / `kept_shared` / `message`；
   没人引用了才连配置一起删。管理员也一样，不连带删别人的记录；single 模式没有「别人」，删活动及其全部记录，行为不变。
   修复前是先删记录再硬删配置：普通用户那一步被作用域改写成只删自己的，别人还有记录时删配置撞外键 500（§9.6 第 1 条）。
   非管理员能不能增删共享配置，仍然可以再定（产品决策）；本文第一版写的「连带删掉所有人的抽奖记录」对普通用户不成立，已更正。
2. **管理员的备份导出是整台设备的**。演练里 D 导出再预览，账号数等于全库（7 个），含所有用户的凭据与设置。宿主级备份只有管理员能做，
   多租户部署时要清楚管理员拿得到所有用户的数据。
3. **管理员批量签到会跑所有人的账号**。管理员读全部，`POST /api/checkins/run` 不带 `account_id` 就是全库；演练里管理员必须显式限定自己的账号。
4. **自定义平台管理员也只看自己的**。`backend/app/services/custom_service.py:172-178`（`_visible_rows`）：「管理员看自己的，普通用户看自己的，
   single 看全部」。与对照组里其他接口「管理员读全部」不同，演练对照组按这个口径核对。
5. **别人的 id 被当「不存在」处理**。`POST /api/checkins/run?account_id=<别人的>` 回 200 `成功0/0`；`POST /api/accounts/batch` 带别人的 id 回 200、
   逐项 `账号不存在`。隔离上没问题（对方数据逐字节未变），只是状态码不是 403 / 404，演练按「200 且不带对方数据」判定。

## 7. 复现

### 7.1 作为自检跑（pytest）

演练不是一次性的：`backend/tests/test_isolation_drill.py` 把脚本跑成一条测试，默认全量（`cd backend && python -m pytest tests -q`）里就带着它，
CI 跑 `python -m pytest -q` 时同样会跑。

```powershell
cd C:\code\zcode\aiControl\backend
python -m pytest tests -m isolation -q        # 只跑这一条，约 10–20 秒
```

- 标记 `isolation` 在 `backend/tests/conftest.py` 里注册；`-m "not isolation"` 可以把它摘出去。
- 固定 `--backend local`，不依赖 Docker。双 DATA_DIR 双实例：pytest 自己的测试库在 `backend/tests/.testdata`；对撞实例每次在
  `backend/tests/.testdata-isolation/` 下新建一个目录当 DATA_DIR（不入库），另起一个 uvicorn 进程、随机回环端口，和别的测试、
  和 8123 上的真实实例互不影响。不用系统临时目录：实例进程是 `backend/.venv` 的解释器起的，受控环境里它未必写得了那里。
- **环境不支持 → skip，不算失败**：没装 uvicorn、绑不了回环端口、实例启动即退出或没就绪（脚本退出码 2）。实例一退出包装立刻拿到结果，
  不会等到超时；skip 的原因里直接带实例日志的最后几行。
- **对撞出了问题 → fail**：断言信息里列出全部未通过项，证据目录留在 `backend/tests/.testdata-isolation/run-*/`（跑通或 skip 时自动清掉）。
- 包装只读脚本写出的 `summary.json` 判断，不解析文字输出；脚本自己超时（300 秒）时按 `instance.json` 里记的 pid 把实例进程收掉。

### 7.2 作为独立脚本跑

```powershell
cd C:\code\zcode\aiControl
python tools/verify_multiuser_isolation.py                                      # auto：有 Docker 走 Docker，否则退回本机
python tools/verify_multiuser_isolation.py --backend local                      # 降级方案：本机 second instance
python tools/verify_multiuser_isolation.py --git-ref c55eb2a --backend docker   # 修复前的代码：应报 12 项失败，退出码 1
python tools/verify_multiuser_isolation.py --git-ref 8d783b3 --backend docker   # 修复后的代码：0 失败，退出码 0
```

证据目录默认 `runs/multiuser-isolation-e2e/<后端>-<时间戳>/`，用 `--out` 指定（本文的五轮分别叫 `before-local`、`before-docker`、
`after-local`、`after-docker`、`after-local-2`）。退出码：0 全部通过；1 有失败项或演练自身出错；2 环境不满足（例如指定了 docker 但 Docker 不可用）。
耗时：本机每轮约 10–15 秒；Docker 约 20 秒（镜像依赖层有缓存时；冷构建要几分钟）。
本机 Windows 上 Docker 是 `C:\Users\zhou\bin\docker.cmd`（转发到 WSL）；脚本用 `shutil.which` 找它，Windows 路径不进 Docker
（构建上下文从 stdin 喂 tar，数据用 `docker cp NAME:/data -` 取回）。跑完容器、匿名卷、临时镜像和 `git archive` 的临时目录都会清掉，
已有的 `aicontrol:local` 镜像不动。

## 8. 未验证与局限

- **未验证：40 条宿主级路由的动态 403**。按纪律不调用，只有「带守卫」的静态证据。
- **未验证：网关真实转发路径上的 owner 作用域**（`gateway/server.py:341`）。只验证了选号差分和拒绝，没有请求打到上游。
- **未验证：备份还原**（`/api/backup/import`、`/api/backup/auto/restore`）。会覆盖数据，演练只验证了普通用户 403 和管理员的导出 / 预览。
- **未验证：入站回调与官方抽奖代理的隔离**（`/api/inbound/event`、`/api/dumate/*`）。前者没有 owner 概念（HMAC 验签），后者没纳入演练。
  第二轮对这两组做了静态核对（§9.1），仍然没有动态验证。
- **未验证：桌面端 / Android 壳**。演练只覆盖后端 HTTP 接口。
- **未回写：`docs/ITERATION.md` 基线、`docs/FEATURE-BACKLOG.md` 条目**。这两个文件当时有别人未提交的改动，按约定没有碰。
  README「开发」一节的测试数和隔离自检的跑法已同步；`docs/ITERATION.md` 的基线请一并回写（本轮实际数字见 §4.3）。

## 9. owner 作用域接线审计（第二轮，2026-12-27）

回答一个问题：后端所有对外读写入口，在 multi 模式下是不是每一个都带着 owner 约束。先说口径：

- `db.owner_scope(None)` 不过滤（查全部）。`@endpoint` 包装器只在处理函数执行期间绑定作用域（`web.py:343`）；离开这个范围继续干活的地方——
  裸路由、流式响应的生成器、处理函数起的线程、调度器作业——默认**没有**作用域，必须自己重新绑定。
- **接线**：入口带着下列之一——`@endpoint` 的中心作用域；裸路由里 `request_owner(request)` + `db.owner_scope(...)`；等价的手写 owner 条件
  （网关选号、幂等表）。**设计允许的全局**：不按 owner 过滤是有意的，逐条写明原因（§9.3）。**不适用**：入口不碰带 owner 的表。
- 证据分三档：演练动态打到（§1）、本轮探针动态打到（§9.4）、只有静态核对（读了代码，没发请求）。

**结论：HTTP 路由 184 条逐条计入，脱离请求作用域的入口按 14 类计入，共 198 项——接线 187、设计允许的全局 6、仅管理员可达 2、
不碰用户数据 3、未接线且有风险 0。没有确认任何一条跨用户读 / 写，所以这一轮没有改代码、没有新增测试。**
另外查出一个不属于越权的缺陷（普通用户删共享抽奖报 500，§9.6）。

| 类别 | 条数 |
|---|---|
| HTTP 路由：普通用户可用，靠 `@endpoint` 中心作用域 | 103 |
| HTTP 路由：管理员守卫（52 条 `admin=True` + 17 条函数内守卫，§2.4） | 69 |
| HTTP 裸路由：自己绑定作用域或等价条件（网关 5 + 官方抽奖 4） | 9 |
| HTTP 裸路由：不碰用户数据（入站回调 1 + 健康检查 2） | 3 |
| 脱离请求作用域的入口：接线 | 6 |
| 脱离请求作用域的入口：设计允许的全局 | 6 |
| 脱离请求作用域的入口：仅管理员可达 | 2 |
| 其中：接线 / 未接线 | **187 / 11**（未接线的 11 项 = 不碰用户数据 3 + 设计允许的全局 6 + 仅管理员 2；有风险的 0） |

### 9.1 HTTP 路由（184 条）

路由清单来自演练脚本的 `route_inventory()`（遍历 Starlette 路由表），行号是处理函数的登记行。

| 入口 | 条数 | 入口文件：行号 | 是否接线 | 判定依据（代码片断） | 风险 |
|---|---|---|---|---|---|
| 普通用户可用的业务路由 | 103 | `api/accounts.py:39-623`（19）、`api/checkins.py:37-294`（17）、`api/gateway.py:55-250`（10）、`api/tasks.py:96-317`（10）、`api/notify.py:12-102`（8）、`api/auth.py:19-92`（7）、`api/lottery.py:42-128`（5）、`api/actions.py:222-251`（4）、`api/growth.py:19-68`（4）、`api/platforms.py:12-66`（4）、`api/proxies.py:15-46`（4）、`api/qwen_tasks.py:9-65`（4）、`api/dashboard.py:15-72`（3）、`api/xhx_tasks.py:9-16`（2）、`api/search.py:132`（1）、`api/task_visualization.py:8`（1）（均以 `backend/app/` 为前缀） | 接线（中心） | `web.py:343` `owner_id, write_owner = request_owner(request); with db.owner_scope(owner_id, write_owner=write_owner):`；db 层所有 `execute` 再过一遍 `_scope_sql`（`db.py:1697`），`db.insert` 给 21 张 `OWNED_TABLES` 补 `owner_id`（`db.py:1748-1751`）。按 id 取不到别人的行 → 404 或空操作 | 低 |
| `admin=True` 路由 | 52 | 备份 6、一次性浏览器登录 6、抓包 7、自检 / 维护 4、宿主 RPC / 通道 7、同步 5、登录态切换 5、运行日志 3、千问浏览器导入 2、网关客户端 4（分布见 §2.4） | 接线（管理员读全部是设计，§9.5） | 包装器先 `require_admin`（`web.py:308`），非管理员 403 | 低 |
| 函数内守卫路由 | 17 | 见 §2.4 表（`api/accounts.py` 4、`api/admin.py` 8、`api/gateway.py` 5） | 接线 | `admin._guard` / `_admin_only` / `require_admin` / 角色判断；3 条只管写方法，读方法仍走中心作用域 | 低 |
| 网关入口 `/gateway/v1/*` | 5 | `gateway/server.py:54-58` | 接线（等价条件） | `owner = _owner_of(key)`（294；multi 下 Key 没有归属直接 403 `missing_owner`）；选号 `pool.candidates()` 手写 `owner_id = ?`（`pool.py:404-462`）；告警 `with db.owner_scope(owner): _alert(...)`（341）；用量 `usage.record(..., owner_id=_owner_of(key))`（580、593、611、882、891 五处） | **中**：选号的 owner 条件是手写的，没有 fail-closed 兜底；演练只验证到选号，没打上游（§8） |
| 官方抽奖页与同源代理 | 4 | `services/official_lottery.py:104`（`/app`、`/app/{rest:path}`）、`:286`（`/api/dumate/{rest:path}`、`/api/dumate-anonymous/{rest:path}`） | 接线 | multi 下先要 `request.state.user`（没有 → 401），再 `request_owner(request)` + `db.owner_scope(owner_id, write_owner=write_owner)`（110 / 292），账号用 `_pick_account` 在作用域内按 id 取；预取线程只用这个已校验的账号行 | 低（仅静态核对） |
| 入站回调 | 1 | `api/inbound.py:17` | 不适用 | `services/inbound.py` 全文没有 `db.` 调用：验签 / 时间窗 / 重放 / 限流，动作白名单只有 `ping` / `quota_card` | 无 |
| 健康检查 | 2 | `main.py:77`（`/api/health`）、`:81`（`/healthz`） | 不适用 | 公开；`/healthz` 不含账号别名与凭据 | 无 |

免登录白名单 `_PUBLIC_API`（`web.py:228`）只有 `/api/auth/config`、`/api/auth/init`、`/api/auth/login`、`/api/auth/register`、`/api/health` 五条，
加入站回调路径；没有业务路径。这一点要紧：免登录请求没有 owner，一旦进了 `@endpoint` 就等于查全部。

### 9.2 脱离请求作用域的入口（14 类）

| 入口 | 入口文件：行号 | 是否接线 | 判定依据（代码片断） | 风险 |
|---|---|---|---|---|
| 调度器作业（任务 reload、凭据巡检、凭据到期前瞻、网关探测、自动备份） | `services/task_service.py:745、800、858、919、964、971` | 设计允许的全局 | 这些是整台设备的作业，显式 `owner_scope(None)`；调度器必须看到所有 owner 的任务；真跑某个任务时 `run_task` 按 `int(task["owner_id"])` 重新绑定（458）。面板用的快照已按 owner 过滤（§4.2） | 低 |
| 流式响应：签到流、任务流 | `api/checkins.py:162`、`api/tasks.py:239` | 接线 | 签到流在请求作用域内解析队列，流式段用 `scoped(fn)` 按请求的 owner 逐段重绑；任务流线程调 `run_task`，按任务属主重绑，任务行是在请求作用域内取到的 | 低 |
| 通知：重试、日报扇出、过期预警拆分、按账号定收件人 | `services/notifier.py:240/255、1181/1196、872/894` | 设计允许的全局 | 先跨 owner 扫表（240），逐行 `with db.owner_scope(scope): resend_failed(...)`（255）；带 account_id 的告警落账号属主（872；跨 owner 查属主只为定收件人） | 低 |
| 网关池状态与探测循环 | `gateway/pool.py:58、752` | 设计允许的全局 | 冷却 / 熔断是按账号 id 记的设备级运行态，`_load()` 读 owner 0 的那一行；探测循环逐 owner `owner_scope(owner)`（752） | 低 |
| 子表写入归属：积分、签到、受限关联冷却 | `services/credit_service.py:41、51-67、974-976`；`services/checkin_service.py:218-241`；`services/proxy_service.py:450-456` | 接线 | 写子表前按「账号属主」绑定，管理员代操作也不会把行写成管理员的。属主查询 `SELECT owner_id FROM accounts WHERE id = ?` 本身在调用方作用域内：普通用户查不到别人的账号，于是沿用当前作用域，**拿别人的账号 id 切不到别人的作用域** | 低 |
| 写路径守卫 `require_owner_scope` | 7 处，见 §2.2 | 接线 | 全在管理员专属流程里（模型规则写、浏览器登录落库）；登录落库按发起人的作用域重绑（`services/login_service.py:243-245`） | 低 |
| 幂等记录 | `api/actions.py:75、135、193`（裸连接） | 接线（等价条件） | 表不在 `OWNED_TABLES`，每条语句自带 `WHERE owner_id = ? AND scope = ? AND idem_key = ?`，`owner_id = _owner_key()` 取当前写入者 | 低 |
| 整台设备的设置 | `services/settings.py:60-63`；`services/sync_service.py:145-147` | 设计允许的全局 | `owner_scope(None, write_owner=0)`：这些键和当前请求是谁无关。普通用户经 `/api/notify/config` 提交时，服务层先把设备键剔掉（`services/settings.py:308-310`），同步设置只认管理员接口（`settings.py:305-306`）；演练「设置」族实测普通用户夹带设备键改不动 | 低 |
| 网关全局设置 | `gateway/config.py:155-158、289、303` | 设计允许的全局 | owner 0 的明文 JSON，注释写明「不按当前用户隔离」；`PUT /api/gateway` 只给管理员，GET 对普通用户开放但不含别人的 Key / 账号（演练动态核对） | 低 |
| 自定义平台注册表 | `services/custom_service.py:56-65` | 设计允许的全局 | 注册表是进程级的（调度器、适配器都要用），必须装载所有 owner 的平台；对外 `/api/platforms` 按 owner 过滤（§6.4） | 低 |
| 用户、会话、孤儿数据 | `services/auth.py:251、271、286、294、318`；裸连接 `154、379-396、565` | 设计允许的全局 | 认证表不属于任何 owner；孤儿数据的转移 / 清空 / 删用户走 `/api/admin/*`（`admin._guard`，演练 403 实测） | 低 |
| 浏览器登录、抓包、通道、密钥里的线程 | `channels/keys.py:665/689`、`logins/*.py`、`capture_proxy.py:339/430`、`official_lottery.py:275/283/318` | 仅管理员 | 所在路由全部 `admin=True`（§2.4）；官方抽奖的预取线程只用已校验的账号 | 低 |
| 备份、体检、切换预检的裸连接 | `services/backup_service.py:427`、`services/doctor.py:87/578`、`services/multi_switch_preflight.py:35` | 仅管理员 | 路由 `admin=True`；427 只是 `PRAGMA table_info`。备份是全库口径（§6.2） | 低 |
| 导出与批处理 | `api/tasks.py:110`（运行日志 CSV）、`api/gateway.py:124`（网关请求 CSV）等 5 个 CSV；`api/accounts.py:395`（清空回收站）、`:623`（批量）；`api/qwen_tasks.py:65`（run-all） | 接线 | 都是 `@endpoint`：5 个 CSV 只含自己的行（演练「导出」族）；清空回收站、run-all 见 §9.4 的 C1、C6；本机导入 4 条是管理员守卫（§2.4） | 低 |

### 9.3 设计允许的全局读 / 写（为什么）

1. **管理员读全部**。`request_owner()` 对管理员返回 `(None, 管理员 id)`（`web.py:317-323`）：管理员要代操作、看全局；写入归管理员自己，新行不会落到 owner 0。
2. **整台设备的设置**：`settings` 表里 owner 0 的键（备份、同步、告警阈值等），和当前请求是谁无关（§9.2）。
3. **网关全局设置与池状态**：owner 0 的 `settings` 行 + 按账号 id 记的冷却 / 熔断运行态。设置只有管理员能改，池状态不对外。
4. **自定义平台注册表**：进程级，装载所有 owner 的平台；对外按 owner 过滤。
5. **共享的抽奖活动配置** `lotteries`：不在 `OWNED_TABLES`，代码注释写明「所有用户看到同一份抽奖活动」（`api/lottery.py:44`）；抽奖记录 `lottery_records` 各归各的。
6. **认证表**（`users`、`sessions`、审计）：不属于任何 owner；能改到别人数据的管理操作全部有管理员守卫。
7. **后台作业的系统级扫描**：调度器、通知重试 / 日报、过期预警拆分——先跨 owner 扫，落到业务行时逐 owner 重新绑定（§9.2）。
8. **管理员备份是全库口径**（§6.2）：多租户部署要知道管理员拿得到所有用户的数据。

### 9.4 本轮补的行为证据：演练没打到的 28 条路由

演练把 114 条路由归为「可以普通用户身份去打」（含裸路由），实际打到 86 条。剩下 28 条里，17 条本轮用一次性探针动态打到：pytest 里建管理员 + alice + bob，
各建演示账号（`"mock": true`，豆包平台键，不出网），alice 拿着 bob 的账号 id 或自己的设置去调，再用不带作用域的查询核对 bob 的行。
探针文件按纪律跑完即删，没有留在仓库里；要复现按下表的「alice 的操作」重放即可。

| 检查 | alice 的操作 | 结果 |
|---|---|---|
| C1 | `POST /api/accounts/trash/purge-all` | 200，`purged: 1`（自己的）；bob 回收站里的账号还在 |
| C2 | `DELETE /api/lottery/{id}`，bob 有这个活动的抽奖记录 | 审计时是 **500**：删记录被作用域限定为 alice 自己的，bob 的记录还在引用，删配置那一步撞外键（`api/lottery.py:78`）。管理员删 → 200。第三轮已修复，语义见 §6.1 |
| C3 | `POST /api/tasks/templates/{key}` | 200；新任务 `owner_id` = alice；bob 的任务列表里没有 |
| C4 | `POST /api/checkins/run-stream?account_id=<bob>` | 200，流内容 `total: 0, queue: []`；bob 账号 0 条签到记录 |
| C5 | `POST /api/gateway/pool-health/<bob>/probe`、`/probe-models` | 都 404「账号不存在」 |
| C6 | `/api/qwenwork/task-center/run`（dry_run 与真跑）、`/reconcile`、`/run-all` | 真跑 `no_account`、对账「账号不存在」、run-all 空操作；`qwen_task_records` 0 行 |
| C7 | `POST /api/xiaohuanxiong/task-center/run` | 404「小浣熊账号不存在」 |
| C8 | `POST /api/growth/tasks/run`、`/travel/run`（dry_run 与真跑） | `accounts: []`；bob 账号的动作记录数不变 |
| C9 | `POST /api/credits/expiry-sync?account_id=<bob>` | 200 `accounts: []`；bob 的 `point_expiries` 0 行 |
| C10 | `PUT /api/actions/growth {"daily_write_cap": 7}` | 200；bob 的 `/api/actions` 前后一致 |
| C11 | `PUT /api/auth/password` | 200；bob 旧密码仍能登录，alice 旧密码不行 |
| C12 | `POST /api/auth/logout` | 200；alice 的会话 401，bob 的会话仍 200 |
| C13 | `POST /api/notify/test-email`、`/test-feishu` | bob 的通知列表前后一致 |

另外 11 条只做了静态核对：`POST /api/accounts/nicknames/refresh`（`services/nickname_service.py:42` / `69` 都在作用域内取账号；
会对真实平台发请求，不调），以及 §9.1 里的 10 条裸路由（网关 5、官方抽奖 4、入站回调 1）。

### 9.5 查证但不成立

审计里怀疑过、读完代码或打完探针后排除的：

1. `db.tx()` / `db.conn()` 拿到的是原生连接，手写 SQL 能绕过注入 → `tx()` 产出的是 `_ScopedConnection`，`execute` 同样过 `_scope_sql`（`db.py:1697`）。C2 的 500 正是注入生效的反证。
2. 幂等记录能被跨用户重放 → 每条语句自带 `owner_id = _owner_key()`（`api/actions.py:75/135/193`）。
3. 网关是裸路由，用量落库丢归属、选号会串 → `usage.record(..., owner_id=_owner_of(key))` 五处；multi 下 `_owner_of` 缺归属直接 403；候选账号手写 `owner_id = ?`。
4. 拿别人的账号 id 调「切到账号属主作用域」的辅助函数就能切到别人的作用域 → 属主查询在调用方作用域内，查不到就沿用当前作用域（§9.2）。
5. 流式响应的生成器 / 线程离开请求作用域 → 逐段按请求的 owner 重绑、按任务属主重绑（§9.2）。C4。
6. 池健康探测、千问 / 小浣熊 / 成长中心的 run、到期同步，传别人的账号 id 会跑别人的账号 → 都先在作用域内取账号（`pool.py:936-940`、`gateway/quota_probe.py:178`、`services/runner.py:191`、`services/qwen_tasks.py:625`、`api/xhx_tasks.py:36`、`services/growth_center.py:48`、`services/credit_service.py:936`）→ 404 或空操作，不发上游请求。C5–C9。
7. 清空回收站、从模板建任务、改成长中心设置、改密码、登出、测试通知会波及别人 → C1、C3、C10–C13。
8. 普通用户删共享抽奖会删掉所有人的抽奖记录 → `lottery_records` 在 `OWNED_TABLES` 里，只删自己的；实际表现是 500（§9.6）。C2。
9. 入站回调不要令牌，能读 / 写数据 → `services/inbound.py` 不碰数据库。
10. 免登录白名单里混进业务路径 → `_PUBLIC_API` 只有 5 条认证 / 健康路径（§9.1）。

### 9.6 待续清单（本轮未改）

1. **普通用户删共享抽奖报 500**（`api/lottery.py:72-79`）。别人还有这个活动的抽奖记录时，非管理员删除必然 500，自己的记录已删、配置还在。
   **第三轮已修复**（回归 `backend/tests/test_lottery_shared_delete.py`，先红后绿）：删除只清调用者自己的记录，别人还在引用时共享配置保留，
   返回体写明。它不是跨用户读写，所以审计那一轮没有修；修的是 500 和「删别人的数据」这一点。非管理员能不能增删共享配置仍是产品决策。
2. **宿主级凭据来源**：`adapters/browser_cookies.py:241/480`、`adapters/local.py:885/1047` 直接读本机浏览器的 Cookie 库 / 本地文件。桌面多用户部署下
   这是整台机器的登录态，不按 owner 隔离；Docker 里没有宿主浏览器。本轮只登记了位置，没有核实哪些普通用户路由能走到这里。 **2026-12-30 已核实（第一百轮）**：普通用户可达路由都直接走不到宿主凭据读取——本机导入 4 条（`/api/accounts/import`、`/api/import/scan`、`/api/import/scan-all`、`/api/accounts/import-batch`）由 `require_admin` 守卫，`/api/qwenwork/browser-scan` 声明 `admin=True`，普通用户实测 403（`backend/tests/test_isolation_c_routes.py::test_host_credential_import_routes_are_admin_only`）；其余读本机客户端文件的是管理员守卫路由，或适配器对「本人名下账号」的客户端跟随（需要凭据里的 `authFile` / 本地标记）。桌面多用户下管理员共享本机凭据来源仍是既有口径，未收紧。
3. **网关真实转发路径**：仍是 §8 的未验证项，审计只确认了静态接线（§9.1）。
4. ~~可选：把 §9.4 的 13 组检查固化成 pytest 用例~~ **2026-12-30 已完成（第一百轮，提交 `080782d`）**：C1–C13 与宿主级凭据入口 403 守卫共 14 条固化为 `backend/tests/test_isolation_c_routes.py`，进程内 TestClient + 临时数据目录，不打真实平台。

### 9.7 本轮改动

只改了本文：新增 §9，更正 §6.1 里「删活动会连带删掉所有人的抽奖记录」的说法（见 §9.4 的 C2）。没有改代码、没有新增测试，
全量测试数不变。README「开发」一节原本就有 `-m isolation` 的跑法（第 345 行），没有重复添加。

验证：`cd backend && python -m pytest tests -q`，用全新的数据目录跑 → **3025 passed / 5 xfailed / 0 failed**（退出码 0）。
用长期没删的 `backend/tests/.testdata` 跑则是 1 failed / 3024 passed / 5 xfailed，失败的是
`test_multiuser.py::test_admin_user_errors_are_status_codes`，和隔离无关：`reset_data()` 只 `DELETE` 各表、不重置 `sqlite_sequence`，
`users.id` 是 `AUTOINCREMENT`，这个库里管理员的 id 一路涨到恰好 9999，用例里写死的「删 9999 → 404」撞上「不能删除自己」的 422。
该用例单跑通过、全新库全绿，序列已经越过 9999，本地不会再撞。**第三轮已根治**（回归 `backend/tests/test_reset_data_sequence.py`，先红后绿）：
`reset_data()` 现在把 `sqlite_sequence` 里 `users` 的自增计数一起清，清库后新用户和全新库一样从 1 开始编号；那条用例的断言没有动。
**只归零 `users`，别的表保留**（ZCode 冷切换这一轮修正）：一开始是所有业务表一起清，结果全量里 `test_task_templates` /
`test_task_stream` 偶发挂 3–7 条 `TaskBusy`。任务是按 id 加锁的（进程内 `_task_locks` + `DATA_DIR/.task-<id>.lock`），上一个用例
收尾时调度器的补跑 / 定时作业线程可能还在跑（`shutdown(wait=False)` 不等它）；id 从头复用后，新用例的任务一启动就撞上旧线程
握着的锁。`users` 没有按 id 建立的进程内状态，归零是安全的；任务 / 账号这类有后台线程和按 id 的锁的表不能归零
（同一对模块连跑 6 次：全清时每次都挂，只清 users 时 6 次全过）。
