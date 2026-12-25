# 系统级通知归属口径修复实现计划

> **For agentic workers:** 按任务顺序执行，每一步都要看到失败 / 通过的真实输出。

**Goal:** 让 notifier 的每条通知写到「该看到它的人」名下：账号类落账号 owner，系统级广播扇出到每个用户，重试不改归属。

**Architecture:** 在 `notifier.emit()` 外层解析投递作用域（账号 owner → 当前 write owner → 全用户扇出），逐作用域复用原逻辑；`expire_*` 按目标账号分组。

**Tech Stack:** Starlette + 标准库 sqlite3（`app.db.owner_scope`），pytest + TestClient。

## Global Constraints

- 只改 `backend/app/services/notifier.py`；测试只新增 `backend/tests/test_notifier_ownership_*.py`；不改 `db.py`、不改 CI / 版本号 / 依赖。
- 测试只在隔离工作树内跑，`AICTRL_DATA_DIR` 指向 `backend/tests/.testdata`，不设 `AICTRL_ALLOW_DATA_RESET`，不碰主库与 .bak。
- single 模式行为必须逐字节保持（`owner_id=0`、不扇出）。
- 只提交本地，不 push、不合 main。

---

### Task 1: 复现矩阵（先红）

**Files:**
- Create: `backend/tests/test_notifier_ownership_write.py`
- Create: `backend/tests/test_notifier_ownership_isolation.py`

**Interfaces:**
- Consumes: `app.services.notifier.emit / message / expire_message / retry_due`、`app.db.owner_scope`、`TestClient(build_app())`。
- Produces: 12 个用例名称，后续任务只需让它们变绿。

- [ ] **Step 1:** 写 `test_notifier_ownership_write.py`：`_force_multi`（monkeypatch `config.AUTH_MODE="multi"`）+ `client` 夹具（`init_db` / `TestClient` / `reset_data`），`FakeChannel(notifier.Channel)` 恒成功、`BoomChannel` 抛 `SendError`；5 条矩阵用例（后台账号事件→账号 owner、管理员跨 owner→账号 owner、任务内→账号 owner、系统广播→每用户一行、管理员广播→管理员）；1 条过期预警拆分；1 条 single 模式不变。
- [ ] **Step 2:** 写 `test_notifier_ownership_isolation.py`：A 读不到 B（`GET /api/notify`）、A 读得到自己、管理员读全部；重试保持 owner；系统行重试仍 0。
- [ ] **Step 3:** 运行 `python -m pytest tests/test_notifier_ownership_write.py tests/test_notifier_ownership_isolation.py -q`（工作树内，`AICTRL_DATA_DIR=backend/tests/.testdata`）→ 预期 7 条失败（owner=0 / owner=admin），其余先绿。

### Task 2: emit 作用域解析

**Files:**
- Modify: `backend/app/services/notifier.py`（`emit` 附近，新增 `_account_owner` / `_all_owners` / `_write_owners` / `_emit_one`）

**Interfaces:**
- Produces: `_write_owners(account_id) -> list[int | None]`；`_emit_one(event, msg, key, always) -> dict`（原 `emit` 主体）。
- `emit(event, msg, *, account_id=None, dedup_key=None, always=False)` 签名与返回形状不变，新增 `owners` 键。

- [ ] **Step 1:** 加辅助函数：multi 下 `owner_scope(None)` 内读 `accounts.owner_id` / `users.owner_id`。
- [ ] **Step 2:** `emit` 改为：`msg["event"]=event` → 计算 key → `[(owner, msg)]` 计划 → 逐作用域 `with db.owner_scope(owner): _emit_one(...)`（owner 为 None 时不进作用域，保持 single 原样）。
- [ ] **Step 3:** 聚合 `status / sent / channels / owners`；`device.notify` 只在至少一个作用域真的尝试发送时发一次。
- [ ] **Step 4:** 运行 Task 1 的 write 测试 → 除过期预警外应全绿。

### Task 3: 过期预警按账号 owner 拆分

**Files:**
- Modify: `backend/app/services/notifier.py`（`expire_message` 带上 `targets`；`emit` 分组）

**Interfaces:**
- Consumes: `expire_message(targets, level)` 的 `targets` 每项含 `account_id`。
- Produces: `emit("expire_critical", expire_message(...))` 在 multi 下按 owner 拆多条。

- [ ] **Step 1:** `expire_message` 的 `message(...)` 加 `targets=targets`。
- [ ] **Step 2:** `emit` 内：`event.startswith("expire_")` 且 `msg.get("targets")` 且允许扇出时，按 `_account_owner` 分组，逐组 `expire_message(subset, msg["level"])`；只有一组时用原消息。
- [ ] **Step 3:** 跑 write 测试 → 全绿。

### Task 4: 重试不改归属 + 隔离断言

**Files:**
- Modify: `backend/app/services/notifier.py`（仅在 `retry_due` / `resend_failed` 补注释说明「只 UPDATE 状态，不改 owner_id」；无行为改动则不加代码）

- [ ] **Step 1:** 跑 isolation 测试 → 全绿（若「系统行重试仍 0」失败，说明 `retry_due` 把 0 行改成了别人，按行 owner 修正 `scope` 计算）。
- [ ] **Step 2:** 两条测试文件合计 12 条全绿。

### Task 5: 全量回归 + 提交

- [ ] **Step 1:** `cd backend; $env:AICTRL_DATA_DIR="...\backend\tests\.testdata"; python -m pytest tests -q` → 除 `test_deploy_template::test_install_script_syntax_and_wiring` 外全绿，记录数字。
- [ ] **Step 2:** 删除 `tmp_probe_owners.py` 与 `.testdata*` 临时目录。
- [ ] **Step 3:** `git add backend/app/services/notifier.py backend/tests/test_notifier_ownership_*.py docs/superpowers/...` → `git commit -m "fix(notify): 通知归属按账号 owner / 系统广播扇出，重试不改归属"`。
- [ ] **Step 4:** `git rebase dev` → 主目录 `git merge --ff-only feat/notifier-ownership-20251225`，`git log --oneline -2` 核对；不 push。
