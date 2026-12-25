# 三处小口径收口设计（千问 unchanged / doctor 今日签到 / assign-owner 参数错退出码 4）

日期：2026-12-26
工作树：`.worktrees/feat-auto-20261226-13b89d82`（分支 `feat/auto-20261226-13b89d82`，基线 `a762f0d`）
说明：本批不登记 F 编号，不改 `FEATURE-BACKLOG.md` / `ITERATION.md` / README，不 push、不重启 8123。

## 条目 1：无签到接口 / 无成功写请求的行显示 unchanged（余额未变）

### 现状证据
- 生产库只读查询（`mode=ro`）：`#39/#46 qwenwork` 今日（2026-12-26）记录为 `result='unsupported', points_before=538/522, points_after=0`，`detail_json` 无 `points_after_known`。
- `cs.points_after_of(detail, before, after, result)` 对老记录中 `before == 0` 或 `after != 0` 的非 ok/already 行返回 `(after_v, "")`——`points_after_basis` 是空串而非 `"unchanged"`；新记录若 `points_after_known=False`（例如签到前余额也没读到）一律返回 `(None, "unknown")`。
- `checkin_board._item` 直接 `delta = after_value - before`，前端 `checkins.js` 用 `ckSigned(delta)` 显示 `±0` 与 `538 → 538`，没有任何字段或文案说明这是「余额未变（本次无成功写请求）」，和其它数值 0 变化混在一起；账号详情页（`accounts.js` + `/api/checkins`）直接拿原始 `points_after=0` 算出 `538 → 0` 的 `-538`（后端 `serialize.checkin` 原样输出占位 0）。
- 其它返回 `unsupported` 的平台（只读代码核实）：妙手 CatPaw、Mirasim、ModelScope、ZCode、OfficeAce 非 cloud 模式、`session_quota.py` 五个只读站点、只读客户端通道（`client.py` 的 `read_only`），以及 `trae` 国际版（`code="intl"`）。它们的共同点是：`checkin()` 不发任何写请求，余额不会因本次签到动作改变。

### 方案
1. 在 `checkin_service.points_after_of`（读取口径唯一入口，不能改 `checkin_service.py`——本批文件范围禁止改它）**外层封装**：在 `checkin_board.py` 内新增 `points_after_of(detail, before, after, result, code="")`（或直接辅助函数 `_points_after_of(...)` 调用 `cs.points_after_of`），规则：
   - 先调 `cs.points_after_of`；若返回 `basis == "unchanged"` 或 `"reported"`/`"balance_api"` 且值可信，保持；
   - 若结果为 `"unsupported"`（无论 `before` 是否为 0、`points_after_known` 是否为 False），只要 `detail` 未声明 `writes > 0`（无成功写请求），一律判 `(before, "unchanged")`；
   - 老记录无 `points_after_known` 且 `result` 属于无写请求结果（`inactive / no_entry / cooldown / device_rejected / restricted / channel_blocked` 且 `code != "write_result_unknown"`）且返回了 `basis == ""` 时，补 `basis = "unchanged"`。
   - 注：`cs.points_after_of` 在 `backend/app/services/checkin_service.py` 中，本批文件范围未列该文件，故只在允许修改的 `checkin_board.py` 内做看板层收口，并在模块 docstring 写清。签到编排落库路径（`run_checkin`）本来已对非 ok/already 写 `points_after=before, basis="unchanged"`，无需改落库。
2. `checkin_board._item` 序列化增加两个纯加法字段：
   - `points_change_kind`：`"unchanged"`（本次无成功写请求、余额沿用签到前读数）/ `"delta"`（正常前后差值）/ `"unknown"`（余额未知）。
   - `points_change_label`：对应中文标签 `"余额未变"` / `"积分变动"` / `"余额未知"`。
   既有字段（`points_after`、`delta`、`points_after_basis`、`points_known`）语义与类型完全不变（unchanged 行仍是 `delta=0`、`points_after=basis=unchanged`），保证既有契约与测试不破，同时给前端/调用方明确的「余额未变」标识。
3. `/api/checkins` 的原始记录序列化 `checkin_json` 在 `serialize.py`（不在本批允许文件范围内），故账号详情原始列表不在本批改；本批锁 `checkin_board.board()`（即 `/api/checkins/daily` 与签到看板）与 doctor 无冲突。

## 条目 2：doctor「今日签到」分子分母同一人群

### 现状证据（已在隔离环境复现）
1. `doctor.py` 第 261–271 行 `done` SQL 用了 `AND account_id IN (SELECT id FROM accounts WHERE status = 'active')`。而 `db_scope.rewrite` 对任何含子查询的 SELECT 直接 `raise ValueError("owner 作用域下不支持子查询")`；外层 `except Exception: active = done = 0` 把异常吞掉，导致 multi 模式普通用户在 `owner_scope` 下跑 `doctor.run()` 时 **「今日签到」检查项直接消失**（实测 `today item in owner_scope(7): []`）。面板 `/api/doctor` 管理员 `owner=None` 不触发改写，所以面板与 CLI（无 owner_scope）看不到、普通用户调用时表现不一致。
2. 分子结果码写死 `('ok', 'already', 'inactive')`：漏掉 `unsupported`（千问等无签到平台已出结论）和 `no_entry`，也没排除「换过凭据后的过期失败」（看板用 `cs.stale_failure` 排除）。当库里有 2 个 active 账号今天签过（其中含 1 个已删除/失效状态切换）时，分子与分母的「账号集合」和「有效状态口径」不一致；历史版本（`91b0ef4` 之前）更是直接 `COUNT(DISTINCT account_id)` 不限账号状态，打出 `2/1`。

### 方案
- 在 `services/doctor.py::_tasks` 中：
  1. 一次查出分母账号集合：`db.all("SELECT id, credential_issued_at FROM accounts WHERE status = 'active'")`（单表无子查询，`db_scope` 可安全改写）；分母 `active = len(accounts)`。
  2. 一次查出当天记录：`db.all("SELECT account_id, result, finished_at, detail_json, code FROM checkin_records WHERE checkin_date = ?") `（单表无子查询），只保留 `account_id` 在上述分母账号 ID 集合内的行，且排除 `cs.stale_failure(acct, rec)`（换凭据前留下的旧失败，与看板同口径）。
  3. 「有效结论」口径：该账号当天有未被 stale 排除的记录（包括 `ok / already / inactive / unsupported / no_entry / failed / cooldown / no_session / device_rejected / restricted / channel_blocked` 等真实跑出的结果；只有 `stale_failure` 的过期失败不算结论）。分子 `done = len(matched_account_ids)`，天然满足 `0 <= done <= active` 且人群严格相同。
  4. 查询异常时 `except Exception as exc` 输出一条 `warn` 检查项说明读取失败原因，而不是静默把计数清零还吞掉检查项。
  5. 文案：`f"{done}/{active} 个活跃账号今天已有结论"`（保持既有断言子串），`hint` 里写明口径：分子分母都是 `status='active'` 账号；结论含成功/已签/无活动/不支持签到/失败冷却等当天真实跑出的结果，不含换凭据前的过期失败。同时用纯加法结构化字段？doctor 的 `_item` 结构被测试锁 `key/level/title/message/hint`（部分测试只取字段），保持五键不变，信息写进 `message/hint`。
- 面板 vs doctor 差异说明：`/api/doctor`（面板自检）与 CLI `python -m app.cli doctor` 调用同一个 `services/doctor.py::run()`，在 single 模式与管理员视角下口径完全一致（multi 普通用户因 `@endpoint(admin=True)` 不能访问 `/api/doctor`，只可能 CLI 或诊断包导出时带 `owner_scope`，本修复使那条路径也不再丢项）。`/api/dashboard` 的 `today` 块是另一套指标（按结果类型分桶的 `success/already/failed`，且不过滤 `accounts.status`），不与 doctor 的「活跃账号结论覆盖率」混用，本批不改 dashboard。

## 条目 3：assign-owner 参数错单独退出码 4

### 现状证据
- `--owner abc`（非数字）：argparse `type=int` 直接 `SystemExit(2)`，与「库文件不存在（退出码 2）」撞码；`cli.main()` 抛 `SystemExit` 而不是返回 int。
- `--owner 0`（`global_owner`）、`--account 不存在的号`（`no_account`）、账号别名前缀歧义（`ambiguous_account`）、`--owner 999999` 目标用户不存在（`no_user`）全部返回 1，与业务性跳过 `deleted_account`（回收站账号没带 `--include-deleted`）和 `owner_scope`（处于归属作用域）混在同一个码里。用户原话点名「比如 `--owner` 非数字、账号引用写错」属于参数错。

### 参数错（退出码 4）vs 业务跳过（退出码 1）边界
- **4（参数错 / 用法错）**：
  - CLI 解析层：缺必需参数（`--account` / `--owner` 未给）、未知参数、`--owner` 非整数（覆盖 argparse 默认的 SystemExit(2)）；
  - `--owner <= 0`（`global_owner` 等非法属主 ID，users.id 恒为正整数）；
  - `--account` 为空串/纯空白；
  - `no_account`（账号引用不存在，含写错 ID/别名/前缀）；
  - `ambiguous_account`（账号引用前缀命中多个，需要写全 ID）；
  - `no_user`（`--owner` 指定的目标用户 ID 在 users 表中不存在）。
- **0 / 1 / 2 / 3 保持不变**：
  - 0：全部处理完成或无事可做；
  - 1：业务性「该处理却没处理」——回收站账号未加 `--include-deleted`（`deleted_account`）、处于 owner 作用域（`owner_scope`），以及 `backfill-legacy` 的全部 1 场景（`backfill-legacy` 不拆 4，保持原四值契约）；
  - 2：库文件不存在（`missing_db`）。注意：库不存在与参数错同时存在时先查库文件（现状就是开头先查 DB_PATH），保持 `EXIT_MISSING_DB=2` 不被参数预检掩盖；
  - 3：整批异常失败（`skipped="failed"`，事务回滚一行未动）。

### 优先级与数据结构
- 单条判定：`db.owner_assign_exit_code(item)` 无法改（在 `db.py`，不在本批文件范围，且既有测试断言它对 `ambiguous_account` 返回 1）——**保留 `db.owner_assign_exit_code` 不动**，在 `cli.py` 的 `_assign_owner_exit_code(results)` 与 `_assign_item_exit_code(item)` 做命令层判定（只给 `assign-owner` CLI 命令用），并明确区分「审计里逐账号 detail.exit_code（沿用 db.owner_assign_exit_code 0/1/2/3）」与「命令级退出码（含 4）」。
- 多账号命令级优先级：`4 > 3 > 2 > 1 > 0`（只要有一个账号引用/目标参数错，命令级返回 4 提示先修命令；其它可解析账号仍照常输出结果）。
- 参数预检在循环解析时同步做：对每个 `ref` 判空 → `find_accounts` 无命中 `no_account` → 多命中 `ambiguous_account`；若 `args.owner <= 0` 直接构造 `skipped="invalid_owner"` 的参数错结果（不进入 db 写入）；若 `args.owner > 0` 但正常结果返回 `no_user`，把该条命令层码映射为 4（`skipped` 字段值仍保留 `no_user` / `global_owner` 不变，只改退出码映射，保证 `skipped` 语义字符串契约不破坏！）。`--owner` 非数字或 `<=0` 统一在 argparse 之后、业务循环之前处理？`<=0` 保留 `skipped="global_owner"` 并在循环里短路（不查账号写库，全部账号都报参数错 4），非数字用自定义 argparse type 或捕获 SystemExit。
- `--json` 输出：
  - `exit_code` 字段与进程退出码一致（4）；
  - 顶层**纯加法**增加 `"exit_code_meaning": "..."`（一句话说明本次退出码含义）与 `"exit_codes": {"0": ..., "1": ..., "2": ..., "3": ..., "4": ...}` 帮助映射（至少加 `exit_code_meaning`；为减少冗余用 `exit_codes_help` 字符串？选 `exit_codes` 字典 + `exit_code`，清晰自描述）。
  - 参数错的 `--json` 在参数解析失败（如 `--owner abc`）时也输出合法 JSON 再返回 4（当传了 `--json` 时），方便脚本解析。

### 需要改动的既有测试断言（汇报单列）
1. `test_assign_owner_batch_tool.py::test_cli_json_shape_and_ambiguity_exit_code`：`assert code == 1`（前缀歧义）→ `== cli.EXIT_INVALID_ARG (4)`。
2. `test_count_align_and_hints.py`：
   - `test_assign_owner_multi_account_prints_code_split` / `_apply_wording`：把「不存在」账号引用仍当 1 的断言改为新的码分布（或用回收站账号制造真正的业务码 1 来继续锁码分布文案 + 另用新测试锁码 4）。
   - `test_assign_owner_json_structure_unchanged`：顶层 `set(payload)` 增加 `exit_codes` 键（按任务要求「在 --json 输出与文档里标注」）。
3. `test_audit_detail_additive.py::test_exit_code_helpers_rank_severity` 断言 `db.owner_assign_exit_code({"skipped": "ambiguous_account"}) == 1`：因为不改 `db.py`，这条**不需要改**（db 审计逐账号码保持原口径），在 runbook 里写清区别即可。

## 文档同步
- `docs/MULTI-SWITCH-RUNBOOK.md`（允许的帮助/文档）第 10 节：更新表格加码 4、标明 `backfill-legacy` 只有 0/1/2/3、说明 `--json` 新增 `exit_codes` 与参数解析失败也输出 JSON、审计 `detail.exit_code` 与命令级 4 的关系，以及顶部引言。
- `doctor._next_steps` 中 assign-owner note 补一句参数错退出码 4。

## 8123 重启判断
本批改了后端 Python（`checkin_board.py`、`doctor.py`、`cli.py`）。正在运行的 8123（PID 29164，加载 `a762f0d`）进程内已缓存旧模块，**若要让面板签到看板（`/api/checkins/daily`）和 `/api/doctor` 立即用上新口径，需要重启 8123**；本批按约束**不自行重启**，在汇报中明确说明。`assign-owner` 是独立 CLI 进程，下次命令行运行即生效，无需重启 8123。
