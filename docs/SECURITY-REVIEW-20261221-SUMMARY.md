# aiControl 后端代码审查报告 — 整理版

> 生成时间：2026-12-22　|　模型：DeepSeek V4.1 Flash（`codearts/deepseek-v4.1-flash-1017`）

> 原始逐文件审查记录见 `SECURITY-REVIEW-20261221.md`（24282 行 / 1105 条目）；本文档为去重、分级后的 executive summary。

## 执行摘要

本次审查覆盖后端核心模块 **113 个 Python 文件**，从安全鉴权、并发一致性、健壮性三个维度交叉审查，共识别 **65 处高危级问题**，去重后 **65 处**。问题集中在：

- **API 鉴权与权限边界**（40 条）：多条端点缺失 `admin=True`、CSRF/Origin 校验、路径穿越与凭据外泄通道。
- **适配器凭据与并发**（19 条）：token 未净化、refresh_token 无互斥、成功判定把空响应当成功。
- **通道层 / 登录态切换**（6 条）：spec 不可信输入直接决定可执行命令、CDP 端口抢占、档案文件并发写。

审查由 AI 生成，**部分条目标注 `[存疑]` / «待源码确认»（见文末清单），落地前需人工复核**，不应直接当作已确认事实。

## 分级统计

| 严重度 | 条目数 |
|---|---|
| 严重 | 8 |
| P0 | 38 |
| 高危 | 0 |
| 高 | 19 |

> 说明：P0/严重 ≈ 需立即修复；高/高危 ≈ 本迭代内修复。中/低危共约 700+ 条，见原始报告。

## 一、API 与鉴权

### [严重] `backend/app/api/host.py` — `keys.acquire()` 的返回值被整包外泄

- **问题点**：`workbuddy_key` 返回 `{**result, "state": ...}`，函数 docstring 与文件头注释都声称「返回里没有密钥本身」，但代码里没有任何字段白名单——安全性完全依赖 `keys.acquire` 的实现约定。`rpc_test` 里对 `_STATUS_FIELDS` 做了 allowlist，这里没有，说明作者知道该怎么做但漏了。
- **风险**：`keys.acquire` 一旦改版（加个 `raw`、`dpapi_blob`、`debug` 字段，或异常路径下把解密中间态塞进 dict），密钥就直接落到 HTTP 响应、浏览器缓存、前端日志、代理日志里。属于「改一行上游代码就变成凭据泄露」的延时炸弹。
- **修复**：出口做显式白名单，默认丢弃： ```python _ACQUIRE_FIELDS = ("ok", "message", "channel", "key_id", "elapsed") safe = {k: result[k] for k in _ACQUIRE_FIELDS if k in result} return {"ok": bool(result.get("ok")), "message": result.get("message", ""), "data": {**safe, "state": host.key_state()}} ``` 并把 `keys.acquire` 的返回契约写成 dataclass，禁止 `**` 展开。
- 完整讨论见原始报告对应文件章节。

### [严重] `backend/app/api/host.py` — `channel="inspect"` 会开调试端口——这是 RCE 原语，不是「读密钥的一种方式」

- **问题点**：注释写「临时带 `--inspect` 把客户端启动一次」。Electron/Chromium 的 `--inspect` 起的是 Node 调试器，不是只读观察口。
- **风险**：调试端口存活期间，**本机任意用户**（不止本进程）连上就是主进程任意代码执行，且继承客户端权限；如果绑定 `0.0.0.0`（Node 旧版本或写死 `--inspect=0.0.0.0:9229`）则同网段可达。这条把「一个 key 泄露」升级成「整机代码执行」。
- 完整讨论见原始报告对应文件章节。

### [严重] `backend/app/api/host.py` — 「读进程内存拿密钥」没有任何 step-up 鉴权

- **问题点**：`body.get("confirm") is not True` 是防误触设计，攻击者（或 CSRF 页面、或持有泄露令牌者）构造 `{"confirm": true}` 零成本。`admin=True` 之后没有任何再认证。
- **风险**：一个 XSS 或一次令牌泄露（前端 localStorage/日志/代理）＝一键凭据 dump 器，且无审计痕迹。这是整套 API 里权限最高、最该被单独保护的操作，现在和其它只读接口同一个门。
- **修复**：对 `workbuddy-key` POST 与 `gui/test` 引入 step-up：要求请求头带一次性短时令牌（TOTP 或重新输入口令换取，TTL ≤60s、单次有效），路由层强制校验；落审计日志（who/when/channel/key_id 前缀，不记密钥）。长期方案：改用 DPAPI / Credential Manager 读取，去掉内存扫描。
- 完整讨论见原始报告对应文件章节。

### [严重] `backend/app/api/host.py` — `/api/screenshots` 的 `path` 参数——任意文件读 + 原样回显（待源码确认）

- **问题点**：`relative` 直接从 query 取，未做任何本地校验就交给 `evidence.resolve()`，随后 `path.read_bytes()` 整文件读入并 base64 输出；响应体还把**未校验的 `relative` 原样回显**。
- **风险**：全部安全性押在 `evidence.resolve` 一个函数上。若它只做 `os.path.join(root, relative)` 而无 `realpath` + 前缀校验，`?path=../../../../Users/x/.ssh/id_rsa` 即任意文件读取，且被包装成 `data:image/png;base64,...` 合法返回。另外：符号链接未 `realpath` 会穿透；`resolve` 与 `read_bytes` 之间存在 TOCTOU。
- **修复**：见下方「验证方法」，并在端点内二次校验 + 限大小： ```python p = evidence.resolve(relative) # 保留 if p is None: raise ApiError(404, "...") real = p.resolve(strict=True) # 消符号链接 root = evidence.ROOT.resolve() if not real.is_relative_to(root): # Py3.9+ raise ApiError(404, "截图不存在") # 不区分 404/403，避免枚举 if real.suffix.lower() != ".png" or real.stat().st_size > 8 << 20: raise ApiError(404, "截图不存在") return {"path": real.relative_to(root).as_posix(),
- 完整讨论见原始报告对应文件章节。

### [严重] `backend/app/api/host.py` — `/api/screenshots` 任意文件读取

- **问题点**：`evidence.resolve(relative)` 的返回值直接 `read_bytes()` 且内容 base64 内联回响应；本函数自身没有根目录约束、没有后缀白名单、没有拒绝绝对路径。是否可穿越完全取决于 `evidence.resolve` 的实现 —— 若它只是 `base / relative`，则 `../../`、Windows 绝对路径 `C:\...`、UNC `\\?\...`、`..%5c` 编码均可读任意文件。 - **风险**：admin token 泄露 = 全盘读 + 数据外带（响应体本身就是 exfil 通道）；`read_bytes()` 无大小上限，读 GB 级文件直接打爆内存并撑爆响应体。 - **修复**：`resolve` 内 `base = Path(root).resolve()`，`target = (base / relative).resolve()`，强制 `targ
- **风险**：admin token 泄露 = 全盘读 + 数据外带（响应体本身就是 exfil 通道）；`read_bytes()` 无大小上限，读 GB 级文件直接打爆内存并撑爆响应体。 - **修复**：`resolve` 内 `base = Path(root).resolve()`，`target = (base / relative).resolve()`，强制 `target.is_relative_to(base)` 且 `target.suffix in {".png"}`，绝对路径/UNC/`..` 一律拒；失败统一 404 不回显输入；读前 `stat().st_size` 设上限（如 10MB），超限 413。
- **修复**：`resolve` 内 `base = Path(root).resolve()`，`target = (base / relative).resolve()`，强制 `target.is_relative_to(base)` 且 `target.suffix in {".png"}`，绝对路径/UNC/`..` 一律拒；失败统一 404 不回显输入；读前 `stat().st_size` 设上限（如 10MB），超限 413。
- 完整讨论见原始报告对应文件章节。

### [严重] `backend/app/api/host.py` — `gui_test` 接受任意 hwnd，无目标窗口白名单

- **问题点**：`int(body.get("hwnd"))` 只转整数，不校验归属；`activate=true` 会置前并真实点击。等于对本机任意窗口发真实鼠标事件。 - **风险**：比读密钥更强的原语 —— 点掉安全/UAC 对话框、支付与安装确认、其他程序的「删除/覆盖」确认；配合 `activate` 可抢焦点做 UI 欺骗。这是本文件最危险的能力，且没有确认标记。 - **修复**：hwnd 必须来自 `gui_windows` 的返回集合，或用 `GetWindowThreadProcessId` 校验属于本产品进程；不属于 → 403。UAC/安全桌面窗口显式拒绝。`activate` 单独加二次挑战（见第 6 条）。
- **风险**：比读密钥更强的原语 —— 点掉安全/UAC 对话框、支付与安装确认、其他程序的「删除/覆盖」确认；配合 `activate` 可抢焦点做 UI 欺骗。这是本文件最危险的能力，且没有确认标记。 - **修复**：hwnd 必须来自 `gui_windows` 的返回集合，或用 `GetWindowThreadProcessId` 校验属于本产品进程；不属于 → 403。UAC/安全桌面窗口显式拒绝。`activate` 单独加二次挑战（见第 6 条）。
- **修复**：hwnd 必须来自 `gui_windows` 的返回集合，或用 `GetWindowThreadProcessId` 校验属于本产品进程；不属于 → 403。UAC/安全桌面窗口显式拒绝。`activate` 单独加二次挑战（见第 6 条）。
- 完整讨论见原始报告对应文件章节。

### [严重] `backend/app/api/host.py` — `workbuddy_key` 把 `keys.acquire` 的 result 整体回传

- **问题点**：`"data": {**result, ...}`，无字段白名单，只有注释声称「返回里没有密钥本身」。同文件的 `rpc_test` 用了 `_STATUS_FIELDS` 白名单，这里是裸展开 —— 注释不是强制约束。 - **风险**：一旦 `acquire` 的返回里带 raw/hex/调试片段/内存 dump 路径（很可能为排障加过），密钥或密钥材料直接外泄，且是**静默的**：调用方无需任何特殊参数就能拿到。 - **修复**：改成显式白名单（`ok / message / channel / cached_at / key_id_masked`），禁止 `**result`；在 `keys.acquire` 侧用 dataclass/TypedDict 固定 schema，并在测试里断言响应 JSON 不含明文密钥子串。
- **风险**：一旦 `acquire` 的返回里带 raw/hex/调试片段/内存 dump 路径（很可能为排障加过），密钥或密钥材料直接外泄，且是**静默的**：调用方无需任何特殊参数就能拿到。 - **修复**：改成显式白名单（`ok / message / channel / cached_at / key_id_masked`），禁止 `**result`；在 `keys.acquire` 侧用 dataclass/TypedDict 固定 schema，并在测试里断言响应 JSON 不含明文密钥子串。
- **修复**：改成显式白名单（`ok / message / channel / cached_at / key_id_masked`），禁止 `**result`；在 `keys.acquire` 侧用 dataclass/TypedDict 固定 schema，并在测试里断言响应 JSON 不含明文密钥子串。
- 完整讨论见原始报告对应文件章节。

### [严重] `backend/app/api/host.py` — `key_id` 未校验直接进入密钥采集链路

- **问题点**：`str(body.get("key_id") or "")` 只转字符串，无字符集、无长度上限。该值会进 pipe 请求，inspect 通道还会拉起子进程。 - **风险**：若底层把它拼进 `--inspect` 命令行或注册表/管道路径，就是注入面；任意长度可做日志与内存膨胀。 - **修复**：`^[A-Za-z0-9_-]{1,64}$` 强校验，不匹配 422；禁止字符串拼命令行，一律参数数组传参。 ---
- **风险**：若底层把它拼进 `--inspect` 命令行或注册表/管道路径，就是注入面；任意长度可做日志与内存膨胀。 - **修复**：`^[A-Za-z0-9_-]{1,64}$` 强校验，不匹配 422；禁止字符串拼命令行，一律参数数组传参。 ---
- **修复**：`^[A-Za-z0-9_-]{1,64}$` 强校验，不匹配 422；禁止字符串拼命令行，一律参数数组传参。 ---
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/actions.py` — `force=True` 绕过幂等，且幂等判定本身是 check-then-act

- **问题点**：`run_action(..., force=True)` 先在应用层判「今天是否已执行」再写；`force` 又进一步削弱这道检查 [存疑：`force` 是否连唯一约束/日额度一起绕过]。 - **风险**：两个并发 POST，或客户端超时重试，都读到「未执行」→ 双写。成长中心子项多为领取类非幂等写，直接产生重复收益与上游风控。 - **修复**：删掉应用层预检。`action_records` 加 `UNIQUE(account_id, action, sub_item, checkin_date)`（force 单独用 `force_seq` 列或独立表参与唯一键），写入用 `INSERT ... ON CONFLICT DO NOTHING`，以 `rowcount` 判定是否真的执行。**force 只允许绕过「计划未到期」，不得绕过日额度与唯一约束。**
- **风险**：两个并发 POST，或客户端超时重试，都读到「未执行」→ 双写。成长中心子项多为领取类非幂等写，直接产生重复收益与上游风控。 - **修复**：删掉应用层预检。`action_records` 加 `UNIQUE(account_id, action, sub_item, checkin_date)`（force 单独用 `force_seq` 列或独立表参与唯一键），写入用 `INSERT ... ON CONFLICT DO NOTHING`，以 `rowcount` 判定是否真的执行。**force 只允许绕过「计划未到期」，不得绕过日额度与唯一约束。**
- **修复**：删掉应用层预检。`action_records` 加 `UNIQUE(account_id, action, sub_item, checkin_date)`（force 单独用 `force_seq` 列或独立表参与唯一键），写入用 `INSERT ... ON CONFLICT DO NOTHING`，以 `rowcount` 判定是否真的执行。**force 只允许绕过「计划未到期」，不得绕过日额度与唯一约束。**
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/actions.py` — 账号状态校验与执行之间没有一致性快照（TOCTOU）

- **问题点**：`cs.get_account` → 判 `status != "active"` → 策略解析 → 才 `run_action`，中间隔着若干次 IO；`run_action` 内部大概率会再读一次账号，两次读到的状态不必相同。 - **风险**：期间账号被禁用/凭据过期/软删，仍然执行写请求；上游报错或产生脏数据。 - **修复**：取账号、状态校验、执行收进同一把账号锁 + 同一事务；`run_action` 内部必须在持锁期间重读状态并判定。SQLite 用 `BEGIN IMMEDIATE`（`SELECT ... FOR UPDATE` 在 SQLite 上无效），删除走软删并在事务内校验。
- **风险**：期间账号被禁用/凭据过期/软删，仍然执行写请求；上游报错或产生脏数据。 - **修复**：取账号、状态校验、执行收进同一把账号锁 + 同一事务；`run_action` 内部必须在持锁期间重读状态并判定。SQLite 用 `BEGIN IMMEDIATE`（`SELECT ... FOR UPDATE` 在 SQLite 上无效），删除走软删并在事务内校验。
- **修复**：取账号、状态校验、执行收进同一把账号锁 + 同一事务；`run_action` 内部必须在持锁期间重读状态并判定。SQLite 用 `BEGIN IMMEDIATE`（`SELECT ... FOR UPDATE` 在 SQLite 上无效），删除走软删并在事务内校验。
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/actions.py` — 每日写额度是读-改-写，非原子

- **问题点**：`growth_policy.request_modes` 读设置，`run_action` 里累加计数，两段不在同一临界区。 - **风险**：N 个并发请求同时读到 `used = k < limit`，全部放行，超配额；超额请求打到上游 → 限流/封号。 - **修复**：额度改单条原子扣减： ```sql UPDATE quota SET used = used + 1 WHERE account_id = ? AND checkin_date = ? AND used < [LIMIT]; ``` `rowcount == 0` 即 429。禁止「先 `SELECT COUNT(*)` 再 `INSERT`」的分离写法。
- **风险**：N 个并发请求同时读到 `used = k < limit`，全部放行，超配额；超额请求打到上游 → 限流/封号。 - **修复**：额度改单条原子扣减： ```sql UPDATE quota SET used = used + 1 WHERE account_id = ? AND checkin_date = ? AND used < [LIMIT]; ``` `rowcount == 0` 即 429。禁止「先 `SELECT COUNT(*)` 再 `INSERT`」的分离写法。
- **修复**：额度改单条原子扣减： ```sql UPDATE quota SET used = used + 1 WHERE account_id = ? AND checkin_date = ? AND used < [LIMIT]; ``` `rowcount == 0` 即 429。禁止「先 `SELECT COUNT(*)` 再 `INSERT`」的分离写法。
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/actions.py` — 缺跨进程的账号级互斥，锁粒度隐式依赖 `runner` ⚠️存疑

- **问题点**：本模块零串行化。若 `runner` 用 `threading.Lock` 按 `account_id` 加锁，在多 worker / 多进程下完全不生效 [存疑]。 - **风险**：同账号并发动作交错，登录态、cookie、额度计数、幂等判断全部失去一致性；并发度无上限时还会被上游识别为异常。 - **修复**：锁下沉到 DB 或外部：`BEGIN IMMEDIATE` + 行锁 / `pg_advisory_xact_lock(account_id)` / Redis `SET lock:acct:{id} NX PX 30000` 并续期。粒度为「单账号串行、跨账号并行」；另加每账号信号量（如并发 ≤ [N]）护住上游会话。 ---
- **风险**：同账号并发动作交错，登录态、cookie、额度计数、幂等判断全部失去一致性；并发度无上限时还会被上游识别为异常。 - **修复**：锁下沉到 DB 或外部：`BEGIN IMMEDIATE` + 行锁 / `pg_advisory_xact_lock(account_id)` / Redis `SET lock:acct:{id} NX PX 30000` 并续期。粒度为「单账号串行、跨账号并行」；另加每账号信号量（如并发 ≤ [N]）护住上游会话。 ---
- **修复**：锁下沉到 DB 或外部：`BEGIN IMMEDIATE` + 行锁 / `pg_advisory_xact_lock(account_id)` / Redis `SET lock:acct:{id} NX PX 30000` 并续期。粒度为「单账号串行、跨账号并行」；另加每账号信号量（如并发 ≤ [N]）护住上游会话。 ---
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/backup.py` — 四个备份端点完全没有 `admin=True`（权限模型失效）

- **修复**：四个端点全部 `admin=True`；并在 `endpoint` 层显式 `admin=False` 默认值 + 单测覆盖「非 admin 调用返回 403」。 ```python @endpoint("/api/backup/export", methods=("POST",), admin=True) ```
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/backup.py` — `restore_auto` 的 `filename` 用户可控，存在路径穿越

- **修复**：正则白名单 + realpath 兜底校验（两道都要，正则可被 Unicode 绕过）。 ```python import re, os _NAME = re.compile(r"^auto-[A-Za-z0-9._-]{1,64}\.json$") def _safe_backup_name(name: str) -> str: if not _NAME.fullmatch(name): raise ApiError(422, "备份文件名非法") return name # service 侧： # p = os.path.realpath(os.path.join(base, name)) # if os.path.dirname(p) != os.path.realpath(base): raise BackupError("非法路径") ```
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/backup.py` — `passphrase` 无任何校验，空口令可直接导出全量凭据

- **修复**：长度 ≥ 12 且非全同类字符；导出要求 `passphrase_confirm` 一致；拒绝空串与常见弱口令。 ```python def _passphrase(body: dict, confirm: bool = False) -> str: pw = body.get("passphrase") if not isinstance(pw, str) or len(pw) < 12: raise ApiError(422, "口令至少 12 个字符") if confirm and body.get("passphrase_confirm") != pw: raise ApiError(422, "两次口令不一致") return pw ```
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/backup.py` — `include_credentials` 默认 `True`

- **修复**：默认改 `False`，且导出含凭据时在响应 `message` 里高亮提示（现有文案只在不含凭据时提示，方向反了）。 ---
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/checkins.py` — owner 作用域两套机制并存，漏一处即跨租户读写

- （该条为审查器的总体判断，详细论证见原始报告对应文件章节。）
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/checkins.py` — `expire_check` 默认发通知、无速率限制、无 CSRF/幂等

- （该条为审查器的总体判断，详细论证见原始报告对应文件章节。）
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/checkins.py` — 异常原文回传前端

- （该条为审查器的总体判断，详细论证见原始报告对应文件章节。）
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/checkins.py` — `ids` 无长度上限 + 无幂等/并发互斥

- （该条为审查器的总体判断，详细论证见原始报告对应文件章节。）
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/host.py` — `/api/screenshots` 的 `path` 参数 → 路径穿越 / 任意文件读取外带

- **问题点**：`relative` 直接取自 query，交给 `evidence.resolve(relative)`，代码里没有可见的根目录约束、规范化、`is_relative_to` 校验；读取后用 base64 全量塞进 `image_url` 返回。
- **风险**：若 `resolve` 只做拼接或只挡 `..`，就是任意文件读取，且返回值直接把内容外带——`.ssh/id_rsa`、浏览器 Cookie/Login Data、`*.env`、WorkBuddy 登录态信封全都能读。base64 保证二进制也能完整取出。
- **修复**：```python ROOT = evidence.root().resolve() rel = request.query_params.get("path") or "" p = (ROOT / rel).resolve() if not p.is_relative_to(ROOT) or not p.is_file() or p.is_symlink(): raise ApiError(404, "截图不存在") ``` 外加：拒绝绝对路径、盘符、UNC、`..` 段；`resolve()` 之后再判（防符号链接逃逸）；响应里 `path` 只回规范化后的相对名，别回显原始输入。
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/host.py` — `/api/host/workbuddy-key` 把 `keys.acquire` 的结果整体展开返回

- **问题点**：`data` 用 `{**result, "state": ...}` 展开，没有任何字段白名单；而 `rpc_test` 那边是做了 `_STATUS_FIELDS` 白名单的。文档说“返回里没有密钥本身”，但代码靠的是 `acquire` 的实现自觉。
- **风险**：`acquire` 日后加个 `debug`/`raw`/`envelope`/`detail` 字段，或 message 里拼“密钥前 6 位：a1b2c3”，明文密钥/可爆破片段直接进 HTTP 响应，并且会进前端状态管理、日志、浏览器 devtools、可能的遥测链路。
- **修复**：出口白名单，和 `rpc_test` 一致： ```python SAFE = ("ok", "message", "channel", "source", "state") data = {k: result[k] for k in SAFE if k in result} ``` `message` 过一遍脱敏（长度 ≥16 的 hex/base64 段一律替换为 `***`）。`host.key_state()` 单独确认只含布尔/时间戳/掩码，不含可离线爆破的哈希。
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/host.py` — 鉴权仅靠 `admin=True`，无 Host/Origin/CSRF 校验，`confirm` 不构成安全边界

- **问题点**：所有端点只有装饰器上的 `admin=True`，看不到来源校验；`confirm: true` 是请求体里调用方自己填的布尔，任何调用方都能填 true。文档把 `confirm` 描述成安全控制，实际只是防误触。
- **风险**：本地 HTTP 服务若监听回环且不校验 `Host`/`Origin`，浏览器里的恶意页面可发起跨站请求（含 DNS rebinding 到 `127.0.0.1`），直接触发：读客户端进程内存取密钥、临时带 `--inspect` 重启客户端、对任意窗口注入鼠标点击、取任意截图。等于把“本机高权限操作”暴露给任意网页。`admin=True` 若只是“要求已登录”而非“要求管理员 + 请求来自本机”，越权面更大 [存疑，需看装饰器实现]。
- **修复**：- 校验 `Host` 头必须是白名单（`127.0.0.1:PORT`/`localhost:PORT`），否则 403；拒绝带 `Origin` 或 `Sec-Fetch-Site` 非 `same-origin` 的写请求。 - 写端点强制自定义头（如 `X-Requested-With`）或一次性 nonce，前者浏览器跨站无法伪造。 - 若基于 Cookie 鉴权，加 `SameSite=Strict`；更稳的是改用 Bearer token + 请求头，不吃 Cookie。 - 把 `confirm` 的语义在代码注释里改成“防误触”，不要当安全机制写进文档。 ---
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/login.py` — `_lookup` 捕获内建 `LookupError`，把代码 bug 伪装成 404

- （该条为审查器的总体判断，详细论证见原始报告对应文件章节。）
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/login.py` — `cookies` 只校验了类型是 list，内容零校验

- （该条为审查器的总体判断，详细论证见原始报告对应文件章节。）
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/login.py` — 会话状态机无并发保护

- （该条为审查器的总体判断，详细论证见原始报告对应文件章节。）
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/login.py` — `session_id` 是能力凭据，但没有绑定发起者，且走了 query string

- （该条为审查器的总体判断，详细论证见原始报告对应文件章节。）
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/tasks.py` — `jobs_now` 无锁直读 `scheduler._running`

- **问题点**：把调度器的私有可变容器原样塞进响应。若它是 `set`，`json.dumps` 直接抛 `TypeError`；若是 `dict/list`，序列化遍历期间调度线程增删 → `RuntimeError: changed size during iteration`。且与 `list_jobs()` 是两次独立读取，返回的 jobs 与 running 可能来自不同时刻。 - **风险**：并发一上来这个接口就是 500 源；两个字段自相矛盾，前端据此判断"是否在跑"会误判。 - **修复**：调度器提供 `snapshot()`，在自有锁内浅拷贝 `running` 与 jobs，一次性返回同一时刻的一致视图；接口层不再触碰下划线成员。
- **风险**：并发一上来这个接口就是 500 源；两个字段自相矛盾，前端据此判断"是否在跑"会误判。 - **修复**：调度器提供 `snapshot()`，在自有锁内浅拷贝 `running` 与 jobs，一次性返回同一时刻的一致视图；接口层不再触碰下划线成员。
- **修复**：调度器提供 `snapshot()`，在自有锁内浅拷贝 `running` 与 jobs，一次性返回同一时刻的一致视图；接口层不再触碰下划线成员。
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/tasks.py` — SSE 执行线程是 `daemon=True`，收尾却依赖该线程自己写库

- **问题点**：进程退出/服务重载时 daemon 线程被直接杀掉，`run_task` 的收尾（落状态、排补跑、释放任务锁）不会执行。取消路径的语义（"手上那项跑完再收尾"）同样依赖线程活着。 - **风险**：DB 里留下永久 `running` 的 task_run；若任务锁是 DB 行标记，该任务此后永久 `TaskBusy`，只能人工改库。重启后无对账机制自愈。 - **修复**：改用可等待的线程任务（anyio `to_thread` + 结构化并发生命周期）或非 daemon + 停机时 join；同时在启动时做一次僵尸清理（未结束的 run 标为 `interrupted`、清锁），把"进程死掉"作为一等状态处理。
- **风险**：DB 里留下永久 `running` 的 task_run；若任务锁是 DB 行标记，该任务此后永久 `TaskBusy`，只能人工改库。重启后无对账机制自愈。 - **修复**：改用可等待的线程任务（anyio `to_thread` + 结构化并发生命周期）或非 daemon + 停机时 join；同时在启动时做一次僵尸清理（未结束的 run 标为 `interrupted`、清锁），把"进程死掉"作为一等状态处理。
- **修复**：改用可等待的线程任务（anyio `to_thread` + 结构化并发生命周期）或非 daemon + 停机时 join；同时在启动时做一次僵尸清理（未结束的 run 标为 `interrupted`、清锁），把"进程死掉"作为一等状态处理。
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/tasks.py` — 删除/修改任务与正在执行的 run 之间没有互斥，事务边界只包住了两条 SQL

- **问题点**：`DELETE` 用 `db.tx()` 只覆盖 `task_runs` + `tasks` 两行删除，`scheduler.reload()` 在事务外；运行中的执行线程不被告知、不被取消。同理 PUT 修改 `adapter_actions`/`options` 时，正在跑的 run 用的是启动时的旧快照，新配置写进 DB 但运行结果无版本标记。 - **风险**：删除后执行线程收尾写 `task_runs` → 外键报错或留下孤儿记录；提交与 reload 之间的窗口调度器仍能取出已删任务；前端看到"新配置 + 旧结果"，无法区分哪次运行用的哪份配置。 - **修复**：删除走"先置删除中/取消（含 `cancel_retry` + 置中止标记）、等运行结束、再事务删行、最后 reload"的顺序，并把调度器对任务的取用纳入同一临界区；PUT 增加 `version` 列做乐观并发，run 记录写入执行时的配置版本号（或配
- **风险**：删除后执行线程收尾写 `task_runs` → 外键报错或留下孤儿记录；提交与 reload 之间的窗口调度器仍能取出已删任务；前端看到"新配置 + 旧结果"，无法区分哪次运行用的哪份配置。 - **修复**：删除走"先置删除中/取消（含 `cancel_retry` + 置中止标记）、等运行结束、再事务删行、最后 reload"的顺序，并把调度器对任务的取用纳入同一临界区；PUT 增加 `version` 列做乐观并发，run 记录写入执行时的配置版本号（或配置快照哈希）。
- **修复**：删除走"先置删除中/取消（含 `cancel_retry` + 置中止标记）、等运行结束、再事务删行、最后 reload"的顺序，并把调度器对任务的取用纳入同一临界区；PUT 增加 `version` 列做乐观并发，run 记录写入执行时的配置版本号（或配置快照哈希）。
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/tasks.py` — `scheduler.reload()` 与执行线程回写 `next_run`/`last_run` 的 lost update

- **问题点**：GET 之外的每个写接口都触发全量 `reload()`，其内部是"读全表 → 重算 → 批量 UPDATE"；与此同时运行线程在写同一行的 `last_run`/`next_run`。两处都是无条件覆盖写。 - **风险**：后写者覆盖前者——重算出来的 `next_run` 被运行线程的旧值冲掉（或反之），调度时间漂移/重复触发；PUT 改 cron 后立刻被一次并发 reload 覆盖回旧值。 - **修复**：字段级条件更新（`WHERE next_run IS ?` 或 `WHERE version = ?`），`last_run` 与 `next_run` 由单一写者负责（调度器持有 next_run，执行器只写 last_run），不要两边都全行 UPDATE。
- **风险**：后写者覆盖前者——重算出来的 `next_run` 被运行线程的旧值冲掉（或反之），调度时间漂移/重复触发；PUT 改 cron 后立刻被一次并发 reload 覆盖回旧值。 - **修复**：字段级条件更新（`WHERE next_run IS ?` 或 `WHERE version = ?`），`last_run` 与 `next_run` 由单一写者负责（调度器持有 next_run，执行器只写 last_run），不要两边都全行 UPDATE。
- **修复**：字段级条件更新（`WHERE next_run IS ?` 或 `WHERE version = ?`），`last_run` 与 `next_run` 由单一写者负责（调度器持有 next_run，执行器只写 last_run），不要两边都全行 UPDATE。
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/api/tasks.py` — 全文件的"写后重读"不是原子的，响应与实际副作用可能矛盾

- **问题点**：`cancel_retry`、PUT、POST 创建、模板创建都是"写 → `scheduler.reload()` → `_get_task()` 重读"。中间若被并发 DELETE，`_get_task` 抛 404，但写已经生效。创建路径同理：`db.insert` 成功后 `reload()` 抛异常 → 500，而任务已落库，客户端重试建出重复任务（无幂等键）。 - **风险**：调用方拿到 404 却产生了副作用，或重试造成重复任务；这类不一致无法从前端区分，只能靠人去库里比对。 - **修复**：写+读放进同一事务并 `RETURNING` 一次取回，不要二次查询；创建接口接收客户端生成的幂等键（唯一索引），重复请求返回同一条。
- **风险**：调用方拿到 404 却产生了副作用，或重试造成重复任务；这类不一致无法从前端区分，只能靠人去库里比对。 - **修复**：写+读放进同一事务并 `RETURNING` 一次取回，不要二次查询；创建接口接收客户端生成的幂等键（唯一索引），重复请求返回同一条。
- **修复**：写+读放进同一事务并 `RETURNING` 一次取回，不要二次查询；创建接口接收客户端生成的幂等键（唯一索引），重复请求返回同一条。
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/api/host.py` — `rpc-test` 存在命名管道抢占（pipe squatting）风险

- **问题点**：`keys.load_endpoint()` 拿到 endpoint/ticket 后直接 `WbipcClient` 连接，代码里看不到对端身份校验（pipe 的 owner SID / PID）。
- **风险**：低权限本地进程抢在客户端之前创建同名管道，API 连上去后把 ticket 交出去 → 本地提权/凭据窃取。这是 Windows IPC 的经典面。
- **修复**：连接后 `GetNamedPipeServerProcessId` 校验对端 PID 属于预期的 WorkBuddy 进程且签名一致；或服务端用 `PIPE_REJECT_REMOTE_CLIENTS` + 显式 DACL 创建。ticket 单次有效、短 TTL、用后即焚。
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/api/host.py` — `gui/test` 接受任意 `hwnd`，无归属白名单

- **问题点**：只校验类型和 `0..1` 范围（这部分做对了，NaN/Inf 会被范围判断挡掉），但不校验该窗口是否属于 WorkBuddy / 是否在 `gui_windows` 返回集合内。
- **风险**：拿到令牌即可向**任意**顶层窗口投递鼠标消息，`activate=true` 还能抢占前台。可被用来点掉确认框、在别的应用里触发操作；配合无频率限制可做自动化点击。UIPI 只挡住更高完整性级别，同级别窗口全开。
- **修复**：维护「可操作窗口」白名单（枚举时签发一个短时 token 代替裸 hwnd），或落库校验 `hwnd` 的 `GetWindowThreadProcessId` → 进程路径/签名属于 WorkBuddy；`activate=True` 额外要求 step-up。
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/api/host.py` — 状态变更端点无 CSRF / Origin 校验

- **问题点**：`PUT /api/capabilities`、`DELETE /api/host/workbuddy-key` 是纯 cookie 鉴权的典型受害者面；`DELETE` 尤其危险（简单请求可跨站发起）。
- **风险**：跨站页面静默关闭通道开关、开 `autostart`（持久化）、清缓存（DoS）。
- **修复**：统一要求 `Origin`/`Sec-Fetch-Site` 同源校验 + 自定义头（`X-Requested-With`）强制预检；`DELETE` 改为 POST 或强制 CSRF token；`autostart` 变更单独要求 step-up 并写审计。 ---
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/api/host.py` — 写端点无 CSRF / Origin 防护（取决于 `endpoint` 装饰器，[存疑]） ⚠️存疑

- **问题点**：`capabilities` PUT、`workbuddy_key` POST/DELETE、`gui_test` 全是状态变更，`admin=True` 只解决「是不是 admin」，不解决「这个请求是不是本人发的」。 - **风险**：若鉴权接受 cookie 或装饰器不校验 Origin，跨站页面可让 admin 浏览器触发 `confirm:true` 的取密钥、`activate:true` 的点击、开启 autostart。`confirm` 是请求体字段，CSRF 同样能带。 - **修复**：只接受 `Authorization: Bearer`，绝不从 cookie 取；校验 `Origin`/`Sec-Fetch-Site`；非 `application/json` 拒绝；高敏端点要求自定义头。
- **风险**：若鉴权接受 cookie 或装饰器不校验 Origin，跨站页面可让 admin 浏览器触发 `confirm:true` 的取密钥、`activate:true` 的点击、开启 autostart。`confirm` 是请求体字段，CSRF 同样能带。 - **修复**：只接受 `Authorization: Bearer`，绝不从 cookie 取；校验 `Origin`/`Sec-Fetch-Site`；非 `application/json` 拒绝；高敏端点要求自定义头。
- **修复**：只接受 `Authorization: Bearer`，绝不从 cookie 取；校验 `Origin`/`Sec-Fetch-Site`；非 `application/json` 拒绝；高敏端点要求自定义头。
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/api/host.py` — `confirm` 是 body 里的布尔，等于没有确认

- **问题点**：防误触不防攻击，任何持有 token 的调用方一行 JSON 即可通过；`DELETE` 分支甚至没有 confirm 就清空缓存。 - **风险**：注释把「确认标记」当成安全控制，实际只是 UI 契约。 - **修复**：改为服务端下发的 nonce（短 TTL、一次性）+ 本机交互令牌；DELETE 同样加门槛。
- **风险**：注释把「确认标记」当成安全控制，实际只是 UI 契约。 - **修复**：改为服务端下发的 nonce（短 TTL、一次性）+ 本机交互令牌；DELETE 同样加门槛。
- **修复**：改为服务端下发的 nonce（短 TTL、一次性）+ 本机交互令牌；DELETE 同样加门槛。
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/api/host.py` — `gui_windows` 的 `title` 直接下传（取决于 `channel_service`，[存疑]） ⚠️存疑

- **问题点**：`request.query_params.get("title")` 原样传入 `channel_service.gui_windows`，无长度上限。若底层用 PowerShell / wmic 做窗口枚举，就是命令注入。 - **修复**：底层只用 Win32 `EnumWindows`，禁止拼命令行；`title` 限长（≤256），UI 侧转义。
- **修复**：底层只用 Win32 `EnumWindows`，禁止拼命令行；`title` 限长（≤256），UI 侧转义。
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/api/host.py` — `rpc_test` 把底层异常文本回传给调用方

- **问题点**：`getattr(e, "message", str(e))` 直接进响应。 - **风险**：可能带 pipe 路径、endpoint 名、Wbipc 错误上下文，泄露本机管道与客户端内部结构。 - **修复**：外部只回固定文案 + 错误码，详细文本脱敏后落本地日志。
- **风险**：可能带 pipe 路径、endpoint 名、Wbipc 错误上下文，泄露本机管道与客户端内部结构。 - **修复**：外部只回固定文案 + 错误码，详细文本脱敏后落本地日志。
- **修复**：外部只回固定文案 + 错误码，详细文本脱敏后落本地日志。
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/api/host.py` — 无速率限制、无审计

- **问题点**：`workbuddy_key` 可无限触发进程内存读取与客户端重启；`gui_test` 可无限点击。 - **风险**：反复拉起客户端/读内存会触发 AV/EDR 告警并拖垮客户端，也被用作探测；模拟点击与任意文件读取无任何留痕。 - **修复**：令牌桶（如 5 次/分钟）+ 失败退避；对「读内存 / 模拟点击 / 任意文件读取」写审计日志（who / when / what / target，不含密钥内容）。 ---
- **风险**：反复拉起客户端/读内存会触发 AV/EDR 告警并拖垮客户端，也被用作探测；模拟点击与任意文件读取无任何留痕。 - **修复**：令牌桶（如 5 次/分钟）+ 失败退避；对「读内存 / 模拟点击 / 任意文件读取」写审计日志（who / when / what / target，不含密钥内容）。 ---
- **修复**：令牌桶（如 5 次/分钟）+ 失败退避；对「读内存 / 模拟点击 / 任意文件读取」写审计日志（who / when / what / target，不含密钥内容）。 ---
- 完整讨论见原始报告对应文件章节。

## 二、平台适配器

### [P0] `backend/app/adapters/minimax.py` — `_refresh()` 无互斥，refresh_token 轮换互杀

- **问题点**：`_probe` / `_checkin` / `_refresh_manual` 三条路径都能触发 `_refresh()`，`_request_checked()` 的 401 分支也会触发。OAuth2 refresh_token 是**单次性轮换**（代码自己在 `save_minimax_auth(old_refresh, ...)` 里承认了这一点），但整个调用链没有任何互斥——无实例锁、无账号级锁、无跨进程锁。
- **风险**：同一账号两个线程/进程/设备同时过期，各自拿同一个 refresh_token 去换。第一个成功并轮换，第二个收到 `invalid_grant` → `self._session_dead = True` → 用户被提示"请在 MiniMax Code 里重新登录"。更糟的是部分实现会对 token family 做撤销，第一个刚拿到的新令牌也一并失效。这是"并发把好账号打成死号"的最短路径。
- **修复**：账号级锁 + double-check，键选 `authFile` 或账号 ID，不用实例地址： ```python import threading _locks: dict[str, threading.Lock] = {} _guard = threading.Lock() def _acct_lock(self) -> threading.Lock: key = pick(self.cred, "authFile") or self.access[:12] with _guard: return _locks.setdefault(key, threading.Lock()) def _ensure_token(self) -> None: if not self._token_due(): return with self._acct_lock(): if not self._token_due(): # 别人已刷完 
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/adapters/minimax.py` — auth 文件写入非原子 + `except Exception: pass` 吞掉失败

- **问题点**：`_refresh()` 里 `local.save_minimax_auth(...)` 包在 `except Exception: pass` 里，`_sync_from_client()` 的读文件同样。
- **风险**：令牌**已经轮换到服务端**，本地写盘失败被静默吞掉——旧 refresh_token 在服务端已作废，新令牌只存在于内存，进程一退就永久丢会话，且日志里一个字都不留。若 `save_minimax_auth` 是直接 `write_text` 覆盖，客户端并发读还会拿到截断 JSON。
- **修复**：写盘失败必须上升为结果状态（`result="failed", code="credential_persist_failed"`），绝不 `pass`；写入走 tmp + fsync + `os.replace`；`PermissionError`（客户端持句柄）单独重试 2~3 次再报错。 ```python tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp") with open(tmp, "w", encoding="utf-8") as f: json.dump(payload, f); f.flush(); os.fsync(f.fileno()) os.replace(tmp, path) # 同卷原子替换 ``` 顺序上先落盘成功后，再把 `self.access` 切到新值——write-ahead，不是 memory-first。 ---
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/adapters/minimax.py` — `credential_update` 最后写入者赢，无 CAS

- **问题点**：`self.credential_update` 在 `_refresh()` 与 `_sync_from_client()` 中被整体重新赋值，写回账号库时没有基线比对。文件侧写回做了 `old_refresh` 比较，账号库侧没有——CAS 只做了一半。
- **风险**：线程 A 用旧快照 `_sync_from_client()` 读文件（此时客户端还没续期）→ 线程 B 的 `_refresh()` 轮换出新 token 并挂上 update → A 后写入，把自己的旧快照盖上去 → 账号库里 refreshToken 回退成已失效值。下次续期直接 `invalid_grant`，且现象诡异到无法复现。
- **修复**：写回接口带前置条件，库层做条件更新： ```python UPDATE accounts SET access=:a, refresh=:r, expires=:e WHERE id=:id AND refresh_token=:old_refresh ``` 影响 0 行 → 判定冲突，重新读库/读文件合并后重试一次，仍冲突则放弃并标记 `result="conflict"`。同时 `credential_update` 结构里带上 `prevRefreshToken`，别让调用方猜。 ---
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/adapters/minimax.py` — `_session_dead` 粘滞标志，误判后永久生效

- **问题点**：`_session_dead` 一旦置 True 永不复位，且判定条件极宽——`400` 一律置位，`invalid_grant` 置位。而并发竞争（问题 1）与时钟漂移（问题 10）都会产生 400/401。
- **风险**：一次并发误杀后，同一实例上后续所有 `_probe` / `_checkin` / `_refresh_manual` 全部走 `no_session` 分支，即使 `_sync_from_client()` 已经拿到客户端的新令牌也不恢复。上层看到的是"账号失效"而非"重试即可"——错误分类污染了状态机。
- **修复**：三处改。(a) `_sync_from_client()` 成功时 `self._session_dead = False`；(b) 400/`invalid_grant` 置位前，先重读一次 auth 文件确认 refresh_token 确实没被别人换过，变了就重试而非置位；(c) 该状态只对本次调用有效，改为返回值而非实例属性，或在 `prepare()` 之外显式 `reset()`。 ---
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/adapters/zhipu.py` — 成功判定包含空串，WAF 拦截页或空响应被判成「签到成功」

- **问题点**：`STATUS_OK` 含 `""`，而 `_status()` 在 `status`/`code` 都缺失时恰好返回 `""`；`code: 0` 经 `or ""` 也变成 `""`。`_checkin` 的判定是 `reply.status == 200 and status in STATUS_OK`。 - **风险**：HTTP 200 + HTML 错误页 / 被网关改写 / `dict` 解析失败 → `reply.dict` 为空 → 上报 `result="ok"`、`writes=1`、`gained_points=0`。用户与调度层都认为今天已签到，实际未领，且当天不可补救（`already` 与真失败无法区分）。 - **修复**：`""` 移出成功码集合；成功需同时满足「status 显式落在成功码」且「`_result(reply)` 为 dict 且含 `score`/合法业务字段」；HTTP 20
- **风险**：HTTP 200 + HTML 错误页 / 被网关改写 / `dict` 解析失败 → `reply.dict` 为空 → 上报 `result="ok"`、`writes=1`、`gained_points=0`。用户与调度层都认为今天已签到，实际未领，且当天不可补救（`already` 与真失败无法区分）。 - **修复**：`""` 移出成功码集合；成功需同时满足「status 显式落在成功码」且「`_result(reply)` 为 dict 且含 `score`/合法业务字段」；HTTP 200 但响应非 JSON 时单独返回 `result="failed"`，code 记 `bad_response`。
- **修复**：`""` 移出成功码集合；成功需同时满足「status 显式落在成功码」且「`_result(reply)` 为 dict 且含 `score`/合法业务字段」；HTTP 200 但响应非 JSON 时单独返回 `result="failed"`，code 记 `bad_response`。
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/adapters/zhipu.py` — `_gained` / `_points` 对 NaN、Inf 的异常未兜住，直接抛出到调度层

- **问题点**：`_gained` 的 `try` 只包住 `float(value)`，`int(round(nan))` 抛 `ValueError`、`int(round(inf))`（如 `"1e400"`）抛 `OverflowError`；`_points` 的 `except (TypeError, ValueError)` 漏了 `OverflowError`。 - **风险**：服务端或中间层返回 `"score": "NaN"` / 极大指数串时，适配器整体抛出未捕获异常，日更任务中断，且 `_checkin` 已发出 POST —— 此时既没记账也看不出写没写。 - **修复**：算术与转换一起放进 `try`，`except (TypeError, ValueError, OverflowError)`；先 `math.isfinite(number)` 再取整；非法值按「读不出来」处理并在 `detail` 里留脱敏原
- **风险**：服务端或中间层返回 `"score": "NaN"` / 极大指数串时，适配器整体抛出未捕获异常，日更任务中断，且 `_checkin` 已发出 POST —— 此时既没记账也看不出写没写。 - **修复**：算术与转换一起放进 `try`，`except (TypeError, ValueError, OverflowError)`；先 `math.isfinite(number)` 再取整；非法值按「读不出来」处理并在 `detail` 里留脱敏原文。
- **修复**：算术与转换一起放进 `try`，`except (TypeError, ValueError, OverflowError)`；先 `math.isfinite(number)` 再取整；非法值按「读不出来」处理并在 `detail` 里留脱敏原文。
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/adapters/zhipu.py` — 失败路径 `writes=1`，写操作记账与实际不符

- **问题点**：`_checkin` 兜底失败分支无条件 `writes=1`。 - **风险**：连接超时 / 读超时 / 连接重置时，请求可能已到服务端并已发分，也可能完全没发出；统一记 1 会让统计虚高，记 0 又会漏。更关键的是**无法区分「服务端明确拒绝」与「结果未知」**，上游拿不到可重试信号。 - **修复**：确认成功才 `writes=1`；失败分支 `writes=0`，并对超时/连接类错误返回独立结果（如 `result="unknown"`），随后用 `_member()` 拉一次 `left_score` 对账、或标记待下次核对，而不是直接终态。
- **风险**：连接超时 / 读超时 / 连接重置时，请求可能已到服务端并已发分，也可能完全没发出；统一记 1 会让统计虚高，记 0 又会漏。更关键的是**无法区分「服务端明确拒绝」与「结果未知」**，上游拿不到可重试信号。 - **修复**：确认成功才 `writes=1`；失败分支 `writes=0`，并对超时/连接类错误返回独立结果（如 `result="unknown"`），随后用 `_member()` 拉一次 `left_score` 对账、或标记待下次核对，而不是直接终态。
- **修复**：确认成功才 `writes=1`；失败分支 `writes=0`，并对超时/连接类错误返回独立结果（如 `result="unknown"`），随后用 `_member()` 拉一次 `left_score` 对账、或标记待下次核对，而不是直接终态。
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/adapters/zhipu.py` — 全链路无超时约束

- **问题点**：`self.send(...)` 未传任何 timeout，代码内也无默认值兜底。 - **风险**：若基类未强制设置，`requests` 默认无超时会永久挂起，占住调度线程；`_checkin` 发送阶段挂死还会卡住整个平台的串行队列。 - **修复**：显式传 `timeout=(5, 15)`（连接/读分离）；`_member` 这类 GET 允许有限重试，POST 领取不做自动重试（靠 `10001` 幂等 + 对账）。 ---
- **风险**：若基类未强制设置，`requests` 默认无超时会永久挂起，占住调度线程；`_checkin` 发送阶段挂死还会卡住整个平台的串行队列。 - **修复**：显式传 `timeout=(5, 15)`（连接/读分离）；`_member` 这类 GET 允许有限重试，POST 领取不做自动重试（靠 `10001` 幂等 + 对账）。 ---
- **修复**：显式传 `timeout=(5, 15)`（连接/读分离）；`_member` 这类 GET 允许有限重试，POST 领取不做自动重试（靠 `10001` 幂等 + 对账）。 ---
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/adapters/badazi.py` — `resolve_cookie` 对 `auth_dir` 无任何约束，凭据 JSON 中的任意路径都会被读取

- **问题点**：`cred["auth_dir"]` 被 `pick()` 取出后原样传入 `read_dumate_cookies()`，没有做绝对化、规范化、根目录包含性校验，也没有拒绝 UNC、设备路径和 reparse point。而凭据 JSON 的来源包括“手填、导入、网关上游共用这一份解析”三种。 - **风险**： - 能写这条凭据记录的人就等于获得了**按当前用户身份读取任意文件**的能力。Windows 上 DPAPI 只绑定当前用户，所以 `auth_dir` 指向同用户下其它 Chromium 系应用（Chrome、Edge、其它 Electron 客户端）的 Cookie 罐时，可以解密成功，结果就是一条配置写入换取本机**全量浏览器会话**。 - `auth_dir` 为 `\\attacker\share\x` 时，会触发向攻击者主机的 SMB/NTLM 认证，抓到 NetNTLM 后可离线破解或中继。 - 目录内
- **风险**：- 能写这条凭据记录的人就等于获得了**按当前用户身份读取任意文件**的能力。Windows 上 DPAPI 只绑定当前用户，所以 `auth_dir` 指向同用户下其它 Chromium 系应用（Chrome、Edge、其它 Electron 客户端）的 Cookie 罐时，可以解密成功，结果就是一条配置写入换取本机**全量浏览器会话**。 - `auth_dir` 为 `\\attacker\share\x` 时，会触发向攻击者主机的 SMB/NTLM 认证，抓到 NetNTLM 后可离线破解或中继。 - 目录内放 junction/symlink 指向外部，即可绕过“看起来在 APPDATA 下”的形态。 - **修复**： ```python import os, stat ROOT = os.path.realpath(os.path.join(os.environ["APPDATA"], "qianfan-deskt
- **修复**：```python import os, stat ROOT = os.path.realpath(os.path.join(os.environ["APPDATA"], "qianfan-desktop-app")) def safe_auth_dir(raw): p = os.path.realpath(os.path.abspath(raw)) if p.startswith(("\\\\", "//")) or not os.path.isdir(p): raise CredentialError("auth_dir 不允许网络路径 / 不存在") if os.path.commonpath([ROOT, p]) != ROOT: raise CredentialError("auth_dir 越界") if os.stat(p).st_file_attributes & stat.FILE_ATTRIBUTE_REPA
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/adapters/browser.py` — `_run` 的 `finally` 直接调用 `_release()`，关闭失败会覆盖返回值与原始异常

- **问题点**：`_release()` → `browser_channel.close_session()` 无任何保护，而它跑在 `finally` 里（浏览器已崩、管道断开、目标窗口被用户手动关掉都会抛）。
- **风险**：三选一的坏结果——动作成功的结果被异常顶掉；`BrowserError` 被关闭异常顶掉，真因彻底丢失；`close_session` 抛异常后 `self._page = None` 不执行，实例残留一个已死的 page，下次 `send` 拿着死页面继续用。
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/adapters/browser.py` — 页面内 fetch 无超时，挂起时 `finally` 永不执行

- **问题点**：`browser_channel.fetch(...)` 未传 timeout，`_run` 也没有 wall-clock 兜底。SPA 端 fetch 打到黑洞地址、Cloudflare 质询页挂住、page 已 close 但 evaluate 不返回，都会让调用永久阻塞。
- **风险**：`self._release()` 永远不执行 → headless 进程与 profile 目录锁泄漏，累积到磁盘/进程数爆掉；上层线程池被占满，整条通道拖死（比普通失败严重，因为它不可恢复）。
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/adapters/browser.py` — `browser_channel.fetch` 返回值未校验类型，`AttributeError` 会穿透 `_run`

- **问题点**：`send` 直接 `data.get("error")`，`_run` 只捕 `BrowserError`。fetch 因页面上下文销毁返回 `None`、因序列化问题返回 list，都会抛 `AttributeError` / `TypeError`。
- **风险**：这不是"失败"，是穿透到上层的未捕获异常——通道语义被破坏，HTTP 回落逻辑（依赖 `AdapterResult`）完全失效，重试/切通道/告警全部走不到。
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/adapters/browser.py` — 异常消息内联响应体前 160 字符，日志侧敏感数据泄露

- **问题点**：`NetworkError(f"页面内请求失败：{data.get('text','')[:160]}")`。浏览器通道带的是 profile 真实登录态，失败响应常是登录页 HTML、鉴权错误 JSON、带 `token`/`session`/手机号/姓名的业务报错。
- **风险**：异常必然进日志/上报/工单，等于把会话凭据与用户数据写进明文日志，且这条链路很难事后清理。
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/adapters/browser.py` — `BrowserError` 只转成 `failed`，不记 traceback、不保留异常链

- **问题点**：`except browser_channel.BrowserError as e: return AdapterResult(..., message=e.message)`，异常对象被丢弃。
- **风险**：`browser_launch_failed` 的真实原因（profile 被占用、浏览器版本不匹配、下载缺失）在日志里全部不可见，只能靠"重启试试"排障；同一 code 下的多种根因无法区分。
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/adapters/modelscope.py` — `self.cookie` 是可写实例状态，`prepare()` 非幂等 ⚠️存疑

- **问题点**：`prepare()` 把凭据写进实例属性，`points_detail()` 内部又主动调用一次 `prepare()`。适配器若是长生命周期对象（注册表单例、连接池/线程池里被复用），同一实例被多任务并发调用时，凭据字段被反复覆盖。基类 `HttpAdapter.prepare()` 里若有会话/连接池初始化，二次调用是否幂等未验证 [存疑]。 - **风险**：跨账号凭据串号——A 线程读到 B 的 Cookie 去查余额，返回的是别人的数据，且不报错。这类故障静默、难复现、审计上是严重事件。 - **修复**：`prepare()` 加 `self._prepared` 标志做成幂等；凭据不落实例属性，改为方法内局部变量传递（`_headers(cookie)`）；或明确契约「适配器实例不可跨线程共享」，在基类加 `threading.local` / 每次调用新建实例。
- **风险**：跨账号凭据串号——A 线程读到 B 的 Cookie 去查余额，返回的是别人的数据，且不报错。这类故障静默、难复现、审计上是严重事件。 - **修复**：`prepare()` 加 `self._prepared` 标志做成幂等；凭据不落实例属性，改为方法内局部变量传递（`_headers(cookie)`）；或明确契约「适配器实例不可跨线程共享」，在基类加 `threading.local` / 每次调用新建实例。
- **修复**：`prepare()` 加 `self._prepared` 标志做成幂等；凭据不落实例属性，改为方法内局部变量传递（`_headers(cookie)`）；或明确契约「适配器实例不可跨线程共享」，在基类加 `threading.local` / 每次调用新建实例。
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/adapters/modelscope.py` — 余额与流水是两次独立 HTTP 请求，没有事务边界

- **问题点**：先查 balance，再查 transactions，两次往返之间存在时间窗口；返回结构把两个时间点的数据拼成一个对象，`fetched_at` 只在调用前取一次，不反映两个响应的实际时刻。 - **风险**：窗口内发生发放/消耗时，`balance.points` 与 `charge/usage` 求和永远对不上；下游若用这套数据做对账或展示，会出现“余额 95，流水净额 100”的矛盾且无法归因。 - **修复**：不假装有快照——分别在两次响应后各记时间戳（`balance_at` / `records_at`）并暴露给上层；或先取流水、再取余额，用「最新一笔流水 + 余额」做交叉校验，不一致时打 `stale: true` 而不是静默返回 `ok=True`。
- **风险**：窗口内发生发放/消耗时，`balance.points` 与 `charge/usage` 求和永远对不上；下游若用这套数据做对账或展示，会出现“余额 95，流水净额 100”的矛盾且无法归因。 - **修复**：不假装有快照——分别在两次响应后各记时间戳（`balance_at` / `records_at`）并暴露给上层；或先取流水、再取余额，用「最新一笔流水 + 余额」做交叉校验，不一致时打 `stale: true` 而不是静默返回 `ok=True`。
- **修复**：不假装有快照——分别在两次响应后各记时间戳（`balance_at` / `records_at`）并暴露给上层；或先取流水、再取余额，用「最新一笔流水 + 余额」做交叉校验，不一致时打 `stale: true` 而不是静默返回 `ok=True`。
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/adapters/modelscope.py` — 只取第 1 页 50 条，却把 `total_count` 当真实总量并标 `ok=True`

- **问题点**：`page=1&page_size=50` 固定不分页；`total_count` 是**本地过滤后的条数**，不是服务端总量。`days` 上限 365 时，50 条覆盖不了窗口。 - **风险**：数据一致性谎报——上游认为拿到了完整流水，实际被静默截断；按此做的“过期提醒/消耗统计”全部偏低。 - **修复**：循环翻页直到 `stamp[:10] < cutoff` 或页空为止（带最大页数硬上限防死循环）；返回里加 `truncated: bool` + `fetched_pages`，或者把字段名从 `total_count` 改成 `returned_count`，别让它冒充总量。 ---
- **风险**：数据一致性谎报——上游认为拿到了完整流水，实际被静默截断；按此做的“过期提醒/消耗统计”全部偏低。 - **修复**：循环翻页直到 `stamp[:10] < cutoff` 或页空为止（带最大页数硬上限防死循环）；返回里加 `truncated: bool` + `fetched_pages`，或者把字段名从 `total_count` 改成 `returned_count`，别让它冒充总量。 ---
- **修复**：循环翻页直到 `stamp[:10] < cutoff` 或页空为止（带最大页数硬上限防死循环）；返回里加 `truncated: bool` + `fetched_pages`，或者把字段名从 `total_count` 改成 `returned_count`，别让它冒充总量。 ---
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/adapters/qwenwork.py` — token 未净化直接拼进 `Authorization` 头，存在 CRLF / 头注入

- **问题点**：`prepare()` 只做 `str().strip()` 就存入 `self.token`，`_headers()` 用 f-string 拼进头值。`strip()` 只裁两端，中间残留的 `\r`、`\n`、`\x00`、非 ASCII 全部透传给 `HttpAdapter.send()`。 - **风险**：若底层不是 urllib3/requests（本仓库是自研 `HttpAdapter`，未见校验），token 中的 CRLF 可注入额外请求头甚至拆分出第二个请求（请求走私）；若底层会校验，则表现为偶发异常，难以定位。 - **修复**：`prepare()` 里加白名单校验，不匹配直接 `CredentialError`： ```python import re if not re.fullmatch(r"[A-Za-z0-9\-._~+/=]{8,8192}", self.token): raise Cred
- **风险**：若底层不是 urllib3/requests（本仓库是自研 `HttpAdapter`，未见校验），token 中的 CRLF 可注入额外请求头甚至拆分出第二个请求（请求走私）；若底层会校验，则表现为偶发异常，难以定位。 - **修复**：`prepare()` 里加白名单校验，不匹配直接 `CredentialError`： ```python import re if not re.fullmatch(r"[A-Za-z0-9\-._~+/=]{8,8192}", self.token): raise CredentialError("token 含非法字符") ```
- **修复**：`prepare()` 里加白名单校验，不匹配直接 `CredentialError`： ```python import re if not re.fullmatch(r"[A-Za-z0-9\-._~+/=]{8,8192}", self.token): raise CredentialError("token 含非法字符") ```
- 完整讨论见原始报告对应文件章节。

### [高] `backend/app/adapters/qwenwork.py` — 凭据无脱敏边界：token 常驻实例、逐请求下发、错误路径无脱敏契约

- **问题点**：`self.token` 长驻适配器实例；`_headers()` 每请求新建 dict 并携带明文 Bearer；`AdapterResult` 与 `message` 无任何脱敏处理。本文件未定义 `__repr__`，也未约束 `HttpAdapter` 记录请求头的规则。 - **风险**：任何一处把 `headers`、`self.__dict__`、或 `reply` 对象打进 debug 日志 / 异常上报，token 就整串写入磁盘或外发；这是此类适配器最常见的凭据泄露途径（日志、崩溃转储、`traceback.format_exc()` 中的局部变量）。 - **修复**：① 本类加 `def __repr__(self): return f"QwenWorkAdapter(edition={self.edition}, token=***)"`；② 明确要求 `HttpAdapter` 对 `Authoriz
- **风险**：任何一处把 `headers`、`self.__dict__`、或 `reply` 对象打进 debug 日志 / 异常上报，token 就整串写入磁盘或外发；这是此类适配器最常见的凭据泄露途径（日志、崩溃转储、`traceback.format_exc()` 中的局部变量）。 - **修复**：① 本类加 `def __repr__(self): return f"QwenWorkAdapter(edition={self.edition}, token=***)"`；② 明确要求 `HttpAdapter` 对 `Authorization`/`X-Api-Key` 做 `***` 替换后再入日志，并在 `.http` 单测里加一条断言；③ `_lost()` 与所有 `message` 不携带 token（当前已满足，作为约束固化下来）。
- **修复**：① 本类加 `def __repr__(self): return f"QwenWorkAdapter(edition={self.edition}, token=***)"`；② 明确要求 `HttpAdapter` 对 `Authorization`/`X-Api-Key` 做 `***` 替换后再入日志，并在 `.http` 单测里加一条断言；③ `_lost()` 与所有 `message` 不携带 token（当前已满足，作为约束固化下来）。
- 完整讨论见原始报告对应文件章节。

## 五、登录态切换

### [P0] `backend/app/switcher/identity.py` — `switch_to_profile` 与客户端对同一档案文件并发写，无锁且不校验进程存活

- **问题点**：`activate_dumate_profile` 的 read-modify-write 全程没有任何互斥。文档里写「需先关闭客户端」，但代码不校验进程状态，也没有文件锁。调用方「先判断进程是否退出，再调用切换」本身就是典型 TOCTOU。
- **风险**：客户端后台进程（托盘常驻、自动重启、更新器）在切换期间写回同一文件，最后写的人获胜：目标档案被回滚，或 `accountProfiles` 被截断成非法 JSON，客户端启动直接进未登录态。这类损坏在 `verify` 里只表现为「20 秒超时」，问题定位不到根因。
- **修复**：进程内 `threading.Lock` + 跨进程文件锁（Windows `msvcrt.locking` 或 `portalocker`）；锁内**重新**确认目标进程不在运行，然后才读-改-写；写入用临时文件 + `os.replace` 原子替换。 ```python _LOCK = threading.Lock() def switch_to_profile(spec, uid): with _LOCK, _file_lock(dumate_lock_path(spec)): if procs.is_running(spec): # 锁内复查,不是锁外 raise RuntimeError("客户端仍在运行") return local.activate_dumate_profile(str(_live_dir(spec)), uid) ```
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/switcher/identity.py` — `has_profile` → `switch_to_profile` 两步 TOCTOU

- **问题点**：存在性检查和切换是两次独立读盘，中间没有任何一致性保证。
- **风险**：检查通过后档案被客户端删除/改写，`activate` 抛错或切到错误目标；多线程调用时两个 uid 的切换可交错执行。
- **修复**：合并成一次原子操作 `activate_if_present(spec, uid) -> bool`，在同一把锁、同一份文件快照上完成「读列表 → 校验 → 写入」，不存在中间窗口；`has_profile` 仅保留给只读展示用途。
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/switcher/identity.py` — `_live_dir` 在 `try` 之外，违反「任何读取失败都不抛异常」的契约

- **问题点**：`probe` 里 `root = _live_dir(spec)` 位于 `try` 之上，`procs.expand` 对非法 `data_dir` / 缺失环境变量会直接抛。
- **风险**：`verify` 的轮询循环没有兜底，一次异常直接终止整条切换校验链，与函数文档承诺相反；调用方按 fail-open 写代码会拿到未捕获异常。
- **修复**：把 `root` 计算移入 `try`；`profiles_of` 已用 `(spec.get("probe") or {})` 做防御，`probe`/`verify` 的 `spec.get("probe", {})` 在键存在但值为 `None` 时同样会崩，统一改成 `or {}`。
- 完整讨论见原始报告对应文件章节。

## 四、通道层

### [P0] `backend/app/channels/takeover.py` — spec 是不可信输入，却直接决定 exe / launch_args / ready_js / process

- **问题点**：`_exe_of(spec)`、`spec["launch_args"]`、`spec["ready_js"]`、`spec["process"]` 全部原样进入 `Popen`、`procs.quit` 和页面求值，没有任何 schema 校验或白名单。从上下文看，这个 spec 是上层（模型/远程配置）生成的。
- **风险**：等价于任意可执行文件启动 + 任意进程终止 + 在已登录客户端内执行任意 JS（可读 localStorage / cookie / token 并外带）。`ready_js` 就是代码注入点，作用域包含用户全部会话凭据。
- **修复**：spec 只能是**客户端键名**，其余字段从内置常量表查： ```python KNOWN = {"vscode": Spec(exe=..., args=(...), process=(...), ready_js=...)} spec = KNOWN.get(key) # 未命中直接拒绝，不透传任何字段 ``` 若必须支持自定义，对 `launch_args`/`ready_js` 做签名或只允许来自本地受信配置目录，并拒绝来自请求体的值。
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/channels/takeover.py` — 调试端口与 websocket URL 无来路校验（CDP 端口抢占）

- **问题点**：`cdp.free_port()` 先探测空闲端口，再由被拉起的进程去监听 —— 这是 TOCTOU。中间任何本地进程都能先占住该端口，伪造 `/json/version` 与 `webSocketDebuggerUrl`，`cdp.Page(target["webSocketDebuggerUrl"])` 会毫不犹豫地连过去。代码也从不校验该 URL 的 host/port 是否就是 `self.port` 上的 loopback。
- **风险**：攻击者伪装的 CDP 端点接管后续所有「操作」，用户在此页面提交的凭据、剪贴板、表单内容全部落入对方。等同于一次本地钓鱼中间人。
- **修复**：不再预选端口，让 Chromium 自己选并回读： ```python command.append("--remote-debugging-port=0") command.append(f"--user-data-dir={dedicated_dir}") # 必须独立 profile，避免复用用户日常 profile # 启动后读 <dedicated_dir>/DevToolsActivePort 第一行拿真实端口（无竞态） ``` 同时强制校验： ```python u = urlparse(target["webSocketDebuggerUrl"]) if u.scheme != "ws" or u.hostname not in ("127.0.0.1", "::1") or u.port != self.port: raise ChannelError("cdp_untrusted", "调试端口返回了非本机地
- 完整讨论见原始报告对应文件章节。

### [P0] `backend/app/channels/takeover.py` — 按进程名杀进程，且丢弃了 PID

- **问题点**：`_launch_once` 里拿到了 `proc` 却没保存；`close()` 和 `_launch_until_ready` 都走 `procs.quit(names, exe)`，靠名字匹配。进程名可伪造（任何叫 `code.exe` / `app.exe` 的二进制都会被命中）。
- **风险**：杀掉用户正在使用的、并非本次拉起的实例 —— 未保存工作丢失；也可被用来定向终止他人进程（越权操作）。反过来，真正的目标进程可能因名字不匹配而漏杀，端口长期残留（见 7）。
- **修复**：保存 `self.proc = proc`，终止时用 PID + 会话/进程组，并在杀之前复核： ```python p = psutil.Process(self.proc.pid) if p.is_running() and Path(p.exe()).resolve() == Path(self.exe).resolve(): p.terminate() ``` `procs.quit(names, exe)` 只保留给「用户已手动开启 restart_running」这一条路径，且必须先 `psutil` 校验 exe 路径等于预期值。 ---
- 完整讨论见原始报告对应文件章节。

## 需人工复核的存疑项

以下条目审查器自行标注了不确定性，修复前务必打开源码确认：

1. `backend/app/api/actions.py` — 缺跨进程的账号级互斥，锁粒度隐式依赖 `runner`
2. `backend/app/adapters/modelscope.py` — `self.cookie` 是可写实例状态，`prepare()` 非幂等
3. `backend/app/api/host.py` — 写端点无 CSRF / Origin 防护（取决于 `endpoint` 装饰器，[存疑]）
4. `backend/app/api/host.py` — `gui_windows` 的 `title` 直接下传（取决于 `channel_service`，[存疑]）

## 修复优先级路线图

**P0 — 立即处理（安全边界破损 / 凭据外泄）**

1. `api/host.py`：任意文件读、密钥采集结果外泄、调试端口= RCE 原语、无 step-up 鉴权。
2. `api/backup.py`：四个端点无 `admin=True`、路径穿越、空口令导出全量凭据。
3. `adapters/qwenwork.py`、`adapters/badazi.py`：token/凭据未净化、任意路径读取。
4. `channels/takeover.py`：spec 不可信输入决定 exe / launch_args，CDP 端口抢占。

**P1 — 本迭代内（一致性 / 正确性）**

- `api/tasks.py`、`api/actions.py`、`api/login.py`：TOCTOU、无锁直读、幂等可绕过、会话状态机无并发保护。
- `adapters/minimax.py`、`switcher/identity.py`：refresh_token 轮换互杀、档案文件并发写。
- `api/checkins.py`：owner 作用域两套机制并存，跨租户风险。

**P2 — 后续迭代（健壮性 / 可观测性）**

- `adapters/browser.py`、`adapters/modelscope.py`、`adapters/zhipu.py`：异常吞掉、无超时、分页当全量、空响应判成功。

## 使用说明

- 本整理版用于快速定位；**落地修复请以原始报告 `SECURITY-REVIEW-20261221.md` 的完整上下文为准**。
- 审查结果为 AI 生成，存在误报可能；标记为存疑或涉及安全边界改动的，需人工复核后再动手。
