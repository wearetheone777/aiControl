# 多用户隔离端到端演练（2026-12-27）

> 目的：拿到**可核对的证据**，而不是口头结论。演练脚本 `tools/verify_multiuser_isolation.py`（只用标准库，不加依赖）。
> 本文 = 只读盘点 + 演练方法 + 修复前后对照 + 复现步骤。演练全程不碰真实账号、不出网、不调宿主级功能、不读写 `backend/data/`。
> 它现在也是 pytest 里的一条自检，默认全量就带着，不依赖 Docker：`cd backend && python -m pytest tests -m isolation -q`（§7.1）。
> 记录按 AGENTS.md 文档约定：没做的验证写「未验证」（§8）。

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

### 4.4 永久回归 + pytest 里的自检

把 owner 注入改坏的后果现在有两道永久的闸，都用「换回修复前的 `db_scope.py`」验证过会红（验完从 git 还原，`git diff` 为空）：

| 闸 | 做什么 | 换回修复前的 `db_scope.py` |
|---|---|---|
| `backend/tests/test_multiuser_isolation_read.py::test_top_level_or_never_bypasses_owner_filter_through_db_layer` | 不走接口，直接经真实 db 层在 alice 的作用域里执行带顶层 OR 的 SELECT / UPDATE / DELETE（每个分支都同时命中两个人的行），断言只能看到 / 改到 / 删到自己的。只认行为不认 SQL 文本 | **红**：SELECT 多出 `bob-other` 等行 |
| `backend/tests/test_isolation_drill.py`（标记 `isolation`） | 把演练脚本跑成一条测试（§7.1） | **红**：436 通过 / 10 失败，10 项全是全局搜索 |

纯函数层的 7 条（`test_db_scope.py`）和接口层的搜索用例是 `8d783b3` 里一起加的，见 §4.3。

单独入口：`cd backend && python -m pytest tests -m isolation -q` → `1 passed, 3029 deselected`，约 13 秒。环境不支持的路径也验过：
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
   演练里 A 的 `/api/lottery` 看得到 B 建的活动（记为已知口径）；用户被删除后他建的活动配置仍留在表里。任何用户都能改 / 删共享的活动配置，
   删活动会连带删掉所有人的抽奖记录（`api/lottery.py:76`）。如果这是不想要的，需要产品层面决定归属模型——会改数据格式，按约定先问再动。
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
- **未验证：桌面端 / Android 壳**。演练只覆盖后端 HTTP 接口。
- **未回写：`docs/ITERATION.md` 基线、`docs/FEATURE-BACKLOG.md` 条目**。这两个文件当时有别人未提交的改动，按约定没有碰。
  README「开发」一节的测试数和隔离自检的跑法已同步；`docs/ITERATION.md` 的基线请一并回写（本轮实际数字见 §4.3）。
