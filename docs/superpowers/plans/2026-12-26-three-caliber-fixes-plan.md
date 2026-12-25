# 三处小口径收口实施计划

> **For agentic workers:** 单会话内联执行（不派子 Agent），按 TDD 先红后绿逐步执行并勾选。

**Goal:** 让无签到接口/无写请求的行在签到看板明确呈现 unchanged（余额未变），doctor 今日签到分子分母严格同一人群且不受 owner_scope 子查询限制，assign-owner 参数错独立返回退出码 4。

**Architecture:** 只在允许文件 `backend/app/services/checkin_board.py`、`backend/app/services/doctor.py`、`backend/app/cli.py` 与 runbook/帮助文案内修改；不改 `db.py`、`checkin_service.py`、`serialize.py`、`frontend/**` 与并行批占用文件。

**Tech Stack:** Python 3.12、Starlette、标准库 sqlite3、pytest。

## Global Constraints
- 只在隔离工作树 `C:\code\zcode\aiControl\.worktrees\feat-auto-20261226-13b89d82` 跑 pytest；`AICTRL_DATA_DIR` = 工作树下 `backend/tests\.testdata`；不设 `AICTRL_ALLOW_DATA_RESET`。
- 不重启 8123；不碰生产库写操作；不 push、不改版本号/依赖/CI；不占 F 编号。
- 临时探针脚本不留在仓库；工作树收尾无 `.testdata-*` 垃圾目录。

### Task 1: 千问 / unsupported 无写请求行 unchanged（看板口径）
**Files:**
- Modify: `backend/app/services/checkin_board.py`
- Test: 新增 `backend/tests/test_board_unchanged_qwen.py`

- [ ] Step 1: 写红测
  - `qwenwork` 老记录 `before=0, after=0, result=unsupported`（无 `points_after_known`）→ 当前 `points_after_basis == ""`，断言 `== "unchanged"`、`points_change_kind == "unchanged"`、`points_change_label == "余额未变"`（红）。
  - `qwenwork` 新记录 `points_after_known=False`、`result="unsupported"`（签到前也没读到余额、`before=538`）→ 当前返回 `(None, "unknown")`，断言 `points_after == 538, basis == "unchanged"`（红）。
  - 参数化覆盖其它 `unsupported` 平台（`catpaw / mirasim / modelscope / zcode / officeace`）及 `trae` `code="intl"` 同样 unchanged。
  - 护栏：`ok` 且前后正常不同 → `points_change_kind == "delta"`；`ok` 且 `points_after=None` → `unknown`；`detail.writes > 0` 且 unknown → 不强行 unchanged；已有 `test_checkin_points_unknown.py` 断言 `delta == 0` 全部继续通过。
- [ ] Step 2: 跑红（确认失败原因是 basis="" / unknown / 缺字段）
- [ ] Step 3: 在 `checkin_board.py` 实现 `_points_after_of` 与 `_item` 新字段 `points_change_kind / points_change_label`（无记录 not_run 行也给默认字段，保证 schema 一致），更新模块 docstring。
- [ ] Step 4: 跑绿 + 复跑 `test_checkin_points_unknown.py` / `test_checkin_board.py`。

### Task 2: doctor 今日签到同一人群 + 无子查询 + owner_scope 正常
**Files:**
- Modify: `backend/app/services/doctor.py`
- Test: 新增 `backend/tests/test_doctor_today_population.py`

- [ ] Step 1: 写红测
  - `owner_scope(7)` 下跑 `doctor.run(include_host=False)`，断言存在 `key == "today"` 且是 `1/1`（当前红：`today` 项消失）。
  - 活跃账号 A 有 `unsupported` 记录、活跃账号 B 无记录、回收站账号 C 有 `ok` 记录 → `done=1, active=2`，断言 `"1/2"` 且不含 `"2/1"`（当前红：unsupported 不算结论、A 之外还错算）。
  - 活跃账号 D 有「换凭据前旧失败」（`credential_issued_at > finished_at`，`result=failed`）+ 活跃账号 E 有当天 `ok` → `1/2`（当前红：旧失败虽不在分子，但换一个 `result='unsupported'` 已签新凭据对照；构造一个「旧失败记录 + 新凭据 + 同账号还有另一天记录」场景验证 `stale_failure` 过滤，以及 `done <= active` 恒成立）。
  - 多账号混合结果（`ok`、`already`、`inactive`、`unsupported`、`failed`、`cooldown`）分子 ≤ 分母且只数分母内账号。
- [ ] Step 2: 跑红
- [ ] Step 3: 改 `_tasks`：两次单表 `db.all` 查询（无子查询），内存按同一活跃账号集合交集过滤并排除 `cs.stale_failure`；异常时输出 `today` warn 项不静默丢项；`hint` 写明口径；`_next_steps` 的 assign-owner note 补码 4 说明。
- [ ] Step 4: 跑绿 + 复跑 `test_doctor_today_active_only.py`、`test_doctor.py`、`test_doctor_next_steps.py`、`test_count_align_and_hints.py`。

### Task 3: assign-owner 参数错退出码 4
**Files:**
- Modify: `backend/app/cli.py`
- Modify: `docs/MULTI-SWITCH-RUNBOOK.md`（第 10 节与顶部退出码引言）
- Test: 新增 `backend/tests/test_assign_owner_exit_code4.py`
- Update（既有断言调整，汇报单列）: `backend/tests/test_assign_owner_batch_tool.py`、`backend/tests/test_count_align_and_hints.py`

- [ ] Step 1: 写红测
  - `cli.main(["assign-owner", "--account", str(aid), "--owner", "abc"])` 返回 4 而不抛 SystemExit(2)；带 `--json` 时输出 JSON `{"exit_code": 4, "error_kind": "invalid_argument", ...}`（或统一 exit_codes 结构）。
  - `subprocess` 真起子进程跑 `--owner abc` 与 `--account 不存在的号 --json`，`returncode == 4` 且 stdout 为合法 JSON、`exit_code == 4`。
  - `--owner 0`（`global_owner`）、`--account ""`、账号引用不存在（`no_account`）、前缀歧义（`ambiguous_account`）、`--owner` 指向不存在用户（`no_user`）均返回 4。
  - 护栏：正常 dry-run/apply 返回 0；`deleted_account`（不加 `--include-deleted`）返回 1；缺库返回 2；异常回滚（`failed`）返回 3；`backfill-legacy` 四码不变。
  - `EXIT_CODES_HELP` 与 `assign-owner --help`、`--json` 里都出现退出码 4 说明，且写明 0/1/2/3 语义未变。
- [ ] Step 2: 跑红
- [ ] Step 3: 改 `cli.py`：
  - 新增 `EXIT_INVALID_ARG = 4` 与 `_EXIT_TEXT[4]`；`EXIT_CODES_HELP` 注明「`backfill-legacy` 用 0/1/2/3；`assign-owner` 另用 4 表示参数错」。
  - 自定义 `argparse.ArgumentParser` 子类（仅 assign-owner 或全局 CLI parser 的 `error()` 拦截：当 `prog` 含 `assign-owner` 时返回 4，若 argv 带 `--json` 则 `emit({"apply": False, "exit_code": 4, "error": message, "exit_codes": ...})`；其余子命令沿用原 SystemExit(2) 不影响 probe/checkin 现有退出码 2 的测试）。
  - `--owner` 改用字符串接收后自行 `int()` 校验（避免 argparse 提前 SystemExit），或保留自定义 `type=` 抛 `ArgumentTypeError` 由 error() 转 4；选择后者配合自定义 parser error 最干净，另外捕获 `int<=0` 返回 4。
  - `_assign_item_exit_code(item)`：`skipped in ("no_account", "ambiguous_account", "no_user", "global_owner", "invalid_account_ref")` → 4；`owner_scope`/`deleted_account` → 1；`missing_db` → 2；`failed` → 3。命令级 `_assign_owner_exit_code` 取 `max(...)`（4 > 3 > 2 > 1 > 0）。
  - `--json` 输出新增 `"exit_codes"` 字典（0/1/2/3/4 含义），顶层 `exit_code` 同步为 4；文本输出 `_assign_owner_code_hint` 更新为按 `(4, 3, 2, 1, 0)` 展开并注明审计 `detail.exit_code` 是 `db.owner_assign_exit_code` 的逐账号 0–3 码。
- [ ] Step 4: 调整三处锁定旧断言的测试并跑绿全部相关测试文件。

### Task 4: 全量验证、清理与提交
- [ ] 全量 `python -m pytest tests -q`（无管道截断，核对 `N passed` 汇总行与已知环境性失败项）。
- [ ] `git status --short` 核对只改允许文件与新增测试文件；确认无 `.testdata-*` 残留、无探针脚本。
- [ ] 本地 `git commit`（不 push、不合回主目录 dev 以免干扰并行批与 8123 基线——按用户指令「只提交本地、不 push」，工作树提交即可）。
