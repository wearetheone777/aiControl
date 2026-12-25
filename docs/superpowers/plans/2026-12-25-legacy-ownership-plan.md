# 遗留归属收口 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 给「凭证巡视在调度线程下写 accounts」定出归属结论（有错配就修），并给 multi 下历史 `gateway_keys.owner_id = 0` 一个明确、幂等、可回退的口径，同时补一条「不再产生新无主行」的回归断言。

**Architecture:** 第 1 条实测无错配 → 不改代码，只补回归。第 2 条在 `db.migrate()` 末尾追加一段「无主 Key 归给 id 最小的启用管理员」的迁移（同事务写 audit_logs 迁徙日志、`applied` 打标、只改 `owner_id`）。第 3 条用一个 `orphan_total()` 断言口径把两条路径圈住。

**Tech Stack:** 纯 Python 3.12 + 标准库 sqlite3；pytest。后端不新增依赖。

## Global Constraints

- 只在工作树 `.worktrees/feat-legacy-ownership-20251225`（分支 `feat/legacy-ownership-20251225`）内跑 pytest；**禁止在主目录跑**。
- `AICTRL_DATA_DIR` 一律指向工作树下 `backend/tests/.testdata`；不得设置 `AICTRL_ALLOW_DATA_RESET`；不读生产库。
- 可改文件仅限：`backend/app/services/credential_service.py`（本批不改）、`backend/app/db.py`（仅 `migrate()`）、新增 `backend/tests/test_legacy_ownership_*.py`。
- 禁改：`db_scope.py`、`services/auth.py`、`services/notifier.py`、`gateway/**`、`service*/**` 其余模块、`api/**`、`frontend/**`、`adapters/**`。
- 迁移只 `UPDATE gateway_keys SET owner_id = ?`：不动 `key_hash`、不删行、不碰 `settings` / `custom_platforms` 的全局 0 行。
- 版本号 / CI / 依赖不动；只提交本地，不 push。
- 已知环境失败只有 `tests/test_deploy_template.py::test_install_script_syntax_and_wiring`。

---

### Task 1: 凭证巡视归属回归（条目 1）

**Files:**
- Create: `backend/tests/test_legacy_ownership_patrol.py`
- Modify: 无（实测无错配，不改 `credential_service.py`）

**Interfaces:**
- Consumes: `credential_service.patrol(age_days=15, do_refresh=True) -> dict`（键 `checked/renewed/failed/deferred/items`）；
  `credential_service._adapter(a)`（测试里替换成桩）；`db.OWNED_TABLES`。
- Produces: `_orphan_counts() -> dict[str, int]`、`_owners() -> dict[int, int]`（后续 Task 3 复用同口径）。

- [ ] **Step 1: 写失败测试**（文件内容见 Task 1 代码块）
- [ ] **Step 2: 跑测试确认红**：`python -m pytest tests/test_legacy_ownership_patrol.py -q`
      预期：`test_patrol_keeps_account_owner` 等因 import/桩路径问题失败——本批不改实现，此步真正的"红"是
      `test_patrol_under_user_scope_touches_only_that_owner` 在补测试前的空口断言（先跑，确认能跑通再进入 Task 2）。
- [ ] **Step 3: 跑测试确认绿**：同一命令 → 4 passed。
- [ ] **Step 4: 提交**：`git add backend/tests/test_legacy_ownership_patrol.py && git commit -m "test(ownership): 锁住凭据巡视不改账号归属、不产生无主行"`

**Task 1 代码（`backend/tests/test_legacy_ownership_patrol.py`）**

```python
"""条目 1 回归：凭据巡视（credential_service.patrol）在 multi 下的写不改归属、不产生无主行。

复现证据（探针 tmp_probe_patrol_owner.py，已删除）：调度线程无 owner 作用域时，patrol 的写只有
  UPDATE accounts SET credential_ref / credential_issued_at / last_checkin_at
  UPDATE accounts SET status
  UPDATE accounts SET renew_fail_count / renew_retry_at
三条，owner_id 从不出现在 SET 里，全程没有 INSERT；前后 accounts.owner_id 一致，
owned 表 owner_id = 0 行数不变。失败达阈值的通知由 notifier 按账号 owner 派生（cb5e334）。
结论：不存在"与账号属主错配"的写，本批不改 credential_service，只用回归锁住这个事实。
"""
import json
import os
from datetime import timedelta
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db, security
from app.adapters.base import AdapterResult
from app.db import OWNED_TABLES, init_db, reset_data
from app.services import credential_service as cds

OWNER_A, OWNER_B = 11, 22
TABLES = ("accounts", "action_records", "notifications", "task_runs", "gateway_keys", "gateway_usage",
          "point_ledgers", "checkin_records", "point_expiries", "balance_snapshots")


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    yield
    reset_data()


def _credential() -> str:
    payload = {"session_owner": "aiControl", "auth": {"accessToken": "a.b.c", "refreshToken": "r.e.f"}}
    return security.encrypt(json.dumps(payload))


def _add(owner: int, alias: str, fail_count: int = 0) -> int:
    issued = (config.now() - timedelta(days=20)).isoformat(timespec="seconds")
    account_id = db.insert("accounts", {"platform": "demo", "alias": alias, "status": "active",
                                        "credential_ref": _credential(), "created_at": db.now(),
                                        "credential_issued_at": issued, "channel": "",
                                        "renew_fail_count": fail_count})
    db.update("accounts", account_id, {"owner_id": owner})
    return account_id


class _Stub:
    """替掉真适配器：不发任何网络请求。"""

    platform_name = "demo"

    def __init__(self, ok: bool):
        self.ok = ok

    def refresh(self):
        if self.ok:
            return AdapterResult(result="ok", message="探针：续期成功",
                                 detail={"credential_update": {"auth": {"accessToken": "n", "refreshToken": "n"}}})
        return AdapterResult(result="no_session", session_valid=False, message="探针：登录态失效")


def _owners() -> dict[int, int]:
    return {int(r["id"]): int(r["owner_id"]) for r in db.all("SELECT id, owner_id FROM accounts ORDER BY id")}


def _orphan_counts() -> dict[str, int]:
    return {t: int(db.scalar(f"SELECT COUNT(*) FROM {t} WHERE owner_id = 0")) for t in TABLES}


def test_patrol_keeps_account_owner(monkeypatch):
    """续期成功 / 失败两条路径都会写 accounts 的状态与退避字段，但归属一个都不许动。"""
    a1 = _add(OWNER_A, "甲账号")
    a2 = _add(OWNER_B, "乙账号", fail_count=2)
    monkeypatch.setattr(cds, "_adapter", lambda a: _Stub(ok=int(a["id"]) == a1))
    before = _owners()
    assert before == {a1: OWNER_A, a2: OWNER_B}

    out = cds.patrol()

    assert out["checked"] == 2 and out["renewed"] == 1 and out["failed"] == 1
    assert _owners() == before                     # 归属未被改写
    row = db.one("SELECT status, renew_fail_count, credential_ref FROM accounts WHERE id = ?", (a2,))
    assert row["status"] == "expired"              # 状态写确实发生（不是空过）
    assert int(row["renew_fail_count"] or 0) == 3   # 2 → 3 退避计数
    success = db.one("SELECT status, renew_fail_count FROM accounts WHERE id = ?", (a1,))
    assert success["status"] == "active" and int(success["renew_fail_count"] or 0) == 0


def test_patrol_creates_no_orphan_rows(monkeypatch):
    """multi 无作用域下跑完整巡视，owned 表的 owner_id = 0 行数一条都不许涨。"""
    _add(OWNER_A, "甲账号")
    _add(OWNER_B, "乙账号", fail_count=2)
    monkeypatch.setattr(cds, "_adapter", lambda a: _Stub(ok=False))
    before = _orphan_counts()

    cds.patrol()

    assert _orphan_counts() == before
    assert sum(before.values()) == 0


def test_patrol_notification_follows_account_owner(monkeypatch):
    """连续第 3 次失败发的那条通知，归属必须是账号的 owner（不是 0、也不是触发者）。"""
    _add(OWNER_A, "甲账号", fail_count=2)
    _add(OWNER_B, "乙账号", fail_count=2)
    monkeypatch.setattr(cds, "_adapter", lambda a: _Stub(ok=False))

    cds.patrol()

    rows = db.all("SELECT owner_id, event FROM notifications ORDER BY id")
    assert [int(r["owner_id"]) for r in rows] == [OWNER_A, OWNER_B]
    assert {r["event"] for r in rows} == {"cred_patrol_failed"}


def test_patrol_under_user_scope_touches_only_that_owner(monkeypatch):
    """用户在作用域里触发巡视时，db 层按 owner 过滤：别人的账号一条都不许被续期。"""
    a1 = _add(OWNER_A, "甲账号")
    a2 = _add(OWNER_B, "乙账号", fail_count=2)
    monkeypatch.setattr(cds, "_adapter", lambda a: _Stub(ok=False))

    with db.owner_scope(OWNER_B):
        out = cds.patrol()

    assert out["checked"] == 1
    assert [item["id"] for item in out["items"]] == [a2]
    untouched = db.one("SELECT status, renew_fail_count FROM accounts WHERE id = ?", (a1,))
    assert untouched["status"] == "active" and int(untouched["renew_fail_count"] or 0) == 0
```

---

### Task 2: 历史无主网关 Key 的迁移（条目 2）

**Files:**
- Modify: `backend/app/db.py`（`migrate()` 末尾、`tables` 集合算出之后、索引创建之前追加一段）
- Test: `backend/tests/test_legacy_ownership_gateway_keys.py`（新建）

**Interfaces:**
- Consumes: `db.migrate() -> list[str]`；`gateway.keys.generate(label, kind="sub", ...) -> (id, 明文)`；
  `gateway.keys.verify("Bearer <key>") -> dict`（行，含 `owner_id`）；`gateway.server._owner_of(key) -> int | None`（multi 下 `owner_id <= 0` 抛 `Refused(403, ..., "missing_owner")`）。
- Produces: `migrate()` 新增 applied 标记 `gateway_keys.owner_adopt_admin:<n>`；
  `audit_logs.action = 'gateway_keys_owner_adopt_admin'`，detail = `{"to_owner": int, "ids": [int], "count": int}`。

- [ ] **Step 1: 写失败测试**（Task 2 代码块）
- [ ] **Step 2: 跑测试确认红**：`python -m pytest tests/test_legacy_ownership_gateway_keys.py -q`
      预期：`test_migrate_adopts_orphan_keys_to_admin_in_multi` 失败——`applied` 里没有 adopt 标记、`owner_id` 还是 0。
- [ ] **Step 3: 实现迁移**（Task 2 实现代码）
- [ ] **Step 4: 跑测试确认绿**：同一命令 → 10 passed。
- [ ] **Step 5: 提交**：`git add backend/app/db.py backend/tests/test_legacy_ownership_gateway_keys.py && git commit -m "fix(db): multi 下把历史无主 gateway_keys 归给启用管理员并记迁移日志"`

**Task 2 实现（`db.py` 的 `migrate()`，插在 `if "lotteries" in tables ...` 之后、`if "notifications" in tables:` 之前）**

```python
    # 遗留归属收口：multi 下 owner_id = 0 的 gateway_keys 既没有属主也没有出路——面板看不出归属缺失
    # （public() 不带 owner 字段），网关入口 server._owner_of() 一律 403 missing_owner，用户重试也永远
    # 好不了；而 owner_id = 0 本身不带任何属主线索（表里没有 created_by / 账号外键，导出也不带 owner）。
    # 口径：归给「id 最小的启用管理员」——与 initialize() 把老数据回填给第一位管理员的既有口径同构，
    # 这些 Key 立刻恢复可用，管理员能在面板看到并接管。只改 owner_id：不碰 key_hash、不删行。
    # 幂等：迁移后该表 owner_id = 0 归零，下次进来直接 no-op。
    # 可回退：同一事务里写一条 audit_logs（detail 带被迁移的 id 列表与目标 owner），
    # 回退即 UPDATE gateway_keys SET owner_id = 0 WHERE id IN (detail.ids)。
    # 跳过条件：single 模式（0 是唯一合法归属）、库里没有启用管理员（不能把无主 Key 塞给普通用户）、
    # 以及调用时正处于 owner 作用域内（tx() 的连接代理会给 UPDATE 补 owner 条件，可能静默改 0 行）。
    if ("users" in tables and "gateway_keys" in tables and config.AUTH_MODE == "multi"
            and not _scope_active()):
        admin = c.execute("SELECT id, username FROM users WHERE role = 'admin' AND disabled = 0 "
                          "ORDER BY id LIMIT 1").fetchone()
        orphan_ids = [int(row["id"]) for row in
                      c.execute("SELECT id FROM gateway_keys WHERE owner_id = 0 ORDER BY id")]
        if admin and orphan_ids:
            target = int(admin["id"])
            with tx() as t:
                t.execute("UPDATE gateway_keys SET owner_id = ? WHERE owner_id = 0", (target,))
                t.execute("INSERT INTO audit_logs (ts, user_id, username, action, detail, ip) "
                          "VALUES (?, ?, ?, ?, ?, ?)",
                          (now(), target, str(admin["username"] or ""),
                           "gateway_keys_owner_adopt_admin",
                           json.dumps({"to_owner": target, "ids": orphan_ids, "count": len(orphan_ids)}), ""))
            applied.append(f"gateway_keys.owner_adopt_admin:{len(orphan_ids)}")
```

**Task 2 测试（`backend/tests/test_legacy_ownership_gateway_keys.py`）**

```python
"""条目 2 回归：multi 下历史 gateway_keys 的 owner_id = 0 必须有明确出口。

盘点（探针 tmp_probe_gateway_orphan.py，已删除）：
- 管理员面板看得到这些 Key，但 keys.public() 不带 owner 字段 → 看不出归属缺失；
- 普通用户面板看不到（db 层按 owner 过滤）；
- 网关调用 verify() 能过（Key 有效、hash 对），但 server._owner_of() 在 multi 下抛
  Refused(403, "网关 Key 缺少有效的用户归属")；
- 普通用户作用域下调 verify() 直接 KeyAuthError(401)「网关 Key 不存在」；
- 备份导出含这些行（导出字段不带 owner），还原时归还原者；
- initialize() 只在「一个用户都没有」时回填 → 已有用户的库永远修不好。
口径（本批定）：migrate() 在 multi 且存在启用管理员时，把 owner_id = 0 的 Key 归给 id 最小的
启用管理员，同事务写 audit_logs（detail 带 ids 与 to_owner）作为迁移日志与回退依据。
"""
import json
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db
from app.db import init_db, reset_data
from app.gateway import keys as gkeys
from app.gateway.server import Refused, _owner_of

ADMIN, BOB = 1, 2


def _mode(monkeypatch, mode: str):
    monkeypatch.setattr(config, "AUTH_MODE", mode)
    init_db()
    reset_data()


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    _mode(monkeypatch, "multi")
    yield
    reset_data()


def _user(username: str, role: str, owner: int, disabled: int = 0) -> int:
    db.execute("INSERT INTO users (username, password_hash, salt, role, owner_id, disabled, created_at) "
               "VALUES (?, ?, ?, ?, ?, ?, ?)", (username, "x", "y", role, owner, disabled, db.now()))
    return int(db.scalar("SELECT id FROM users WHERE username = ?", (username,)))


def _orphan_key(label: str = "历史无主 Key") -> tuple[int, str]:
    """库里造一条 owner_id = 0 的 Key（不给作用域 → 落表默认 0），返回 (id, 明文)。"""
    key_id, token = gkeys.generate(label)
    db.update("gateway_keys", key_id, {"owner_id": 0})
    return key_id, token


def _row(key_id: int):
    return db.one("SELECT * FROM gateway_keys WHERE id = ?", (key_id,))


def _adopt_logs() -> list:
    return db.all("SELECT * FROM audit_logs WHERE action = 'gateway_keys_owner_adopt_admin' ORDER BY id")


def test_migrate_adopts_orphan_keys_to_admin_in_multi():
    """multi + 启用管理员：无主 Key 归给管理员，key_hash 与行数一个字节都不许变。"""
    _user("admin", "admin", ADMIN)
    key_id, token = _orphan_key()
    before_hash, before_count = _row(key_id)["key_hash"], int(db.scalar("SELECT COUNT(*) FROM gateway_keys"))

    applied = db.migrate()

    assert f"gateway_keys.owner_adopt_admin:1" in applied
    assert int(_row(key_id)["owner_id"]) == ADMIN
    assert _row(key_id)["key_hash"] == before_hash
    assert int(db.scalar("SELECT COUNT(*) FROM gateway_keys")) == before_count
    assert gkeys.verify("Bearer " + token)["owner_id"] == ADMIN      # 同一把明文 Key 仍然有效
    assert _owner_of(gkeys.verify("Bearer " + token)) == ADMIN       # 403 missing_owner 消失


def test_migrate_adoption_is_idempotent():
    """第二次 migrate() 什么都不做：不重复打 applied、不重复写日志、不改归属。"""
    _user("admin", "admin", ADMIN)
    _orphan_key()
    db.migrate()

    applied = db.migrate()

    assert not [item for item in applied if item.startswith("gateway_keys.owner_adopt_admin")]
    assert int(db.scalar("SELECT COUNT(*) FROM gateway_keys WHERE owner_id = 0")) == 0
    assert len(_adopt_logs()) == 1


def test_adoption_log_carries_ids_and_supports_rollback():
    """迁移日志必须记下被迁移的 key id 与目标 owner：这就是可回退的依据。"""
    _user("admin", "admin", ADMIN)
    key_id, _token = _orphan_key()
    db.migrate()

    log = _adopt_logs()[0]
    detail = json.loads(log["detail"])
    assert detail == {"to_owner": ADMIN, "ids": [key_id], "count": 1}
    assert log["username"] == "admin" and int(log["user_id"]) == ADMIN

    # 按日志回退：只把这几条复位回 0，别的行不受影响
    db.execute("UPDATE gateway_keys SET owner_id = 0 WHERE id IN (%s)"
               % ",".join("?" * len(detail["ids"])), tuple(detail["ids"]))
    assert int(_row(key_id)["owner_id"]) == 0


def test_migrate_does_not_adopt_in_single_mode(monkeypatch):
    """single 模式下 owner_id = 0 是唯一合法归属：一个字节都不许动，也不写迁移日志。"""
    _mode(monkeypatch, "single")
    _user("admin", "admin", 0)
    key_id, _token = _orphan_key()

    applied = db.migrate()

    assert not [item for item in applied if item.startswith("gateway_keys.owner_adopt_admin")]
    assert int(_row(key_id)["owner_id"]) == 0
    assert _adopt_logs() == []
    reset_data()
    _mode(monkeypatch, "multi")


def test_migrate_skips_adoption_without_admin():
    """只有普通用户时不许回填：把无主 Key 塞给普通用户就是越权。"""
    _user("bob", "user", BOB)
    key_id, _token = _orphan_key()

    applied = db.migrate()

    assert not [item for item in applied if item.startswith("gateway_keys.owner_adopt_admin")]
    assert int(_row(key_id)["owner_id"]) == 0


def test_migrate_skips_adoption_when_admin_is_disabled():
    """管理员被停用（disabled = 1）不算可用属主，保持无主等人工处理。"""
    _user("admin", "admin", ADMIN, disabled=1)
    key_id, _token = _orphan_key()

    db.migrate()

    assert int(_row(key_id)["owner_id"]) == 0


def test_migrate_skips_adoption_without_users():
    """一个用户都没有（还没 initialize）时不回填：这一段归 initialize() 的老库口径。"""
    key_id, _token = _orphan_key()

    applied = db.migrate()

    assert not [item for item in applied if item.startswith("gateway_keys.owner_adopt_admin")]
    assert int(_row(key_id)["owner_id"]) == 0


def test_orphan_key_is_unusable_before_adoption():
    """先复现问题：无主 Key 走网关必 403 missing_owner；普通用户作用域下连 Key 都查不到。"""
    _user("admin", "admin", ADMIN)
    _user("bob", "user", BOB)
    _key_id, token = _orphan_key()

    row = gkeys.verify("Bearer " + token)          # Key 本身有效
    with pytest.raises(Refused) as excinfo:
        _owner_of(row)
    assert excinfo.value.status == 403 and excinfo.value.code == "missing_owner"

    with db.owner_scope(BOB):
        with pytest.raises(gkeys.KeyAuthError) as key_exc:
            gkeys.verify("Bearer " + token)
    assert key_exc.value.status == 401


def test_migrate_leaves_global_rows_alone():
    """settings / custom_platforms 的 owner_id = 0 是合法全局归属，迁移只认 gateway_keys。"""
    _user("admin", "admin", ADMIN)
    _orphan_key()
    db.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (0, ?, ?, ?)",
               ("registration_enabled", "1", db.now()))
    db.execute("INSERT INTO custom_platforms (owner_id, key, name, note, fields, template, created_at, updated_at) "
               "VALUES (0, ?, ?, '', '[]', '{}', ?, ?)", ("global-p", "全局平台", db.now(), db.now()))

    db.migrate()

    assert int(db.scalar("SELECT COUNT(*) FROM settings WHERE owner_id = 0 AND key = ?",
                         ("registration_enabled",))) == 1
    assert int(db.scalar("SELECT COUNT(*) FROM custom_platforms WHERE owner_id = 0")) == 1


def test_migrate_leaves_orphan_rows_of_missing_users_alone():
    """owner_id = 99 指向不存在用户的 Key 不动：那是 auth 的 transfer / purge 口径，本批不越界。"""
    _user("admin", "admin", ADMIN)
    key_id, _token = _orphan_key()
    db.update("gateway_keys", key_id, {"owner_id": 99})

    db.migrate()

    assert int(_row(key_id)["owner_id"]) == 99
```

---

### Task 3: 「multi 下不再产生新的无主行」综合回归（条目 3）

**Files:**
- Create: `backend/tests/test_legacy_ownership_no_new_orphans.py`

**Interfaces:**
- Consumes: Task 1 的 `_orphan_counts()` 口径（复制到本文件，避免测试间互相 import）、Task 2 的迁移标记与 audit 动作名。
- Produces: 无（终态断言文件）。

- [ ] **Step 1: 写失败测试**（Task 3 代码块）
- [ ] **Step 2: 跑测试确认红**：`python -m pytest tests/test_legacy_ownership_no_new_orphans.py -q`（Task 2 未实现时红）
- [ ] **Step 3: 跑测试确认绿**：同一命令 → 2 passed（依赖 Task 2 已落地）
- [ ] **Step 4: 提交**：`git add backend/tests/test_legacy_ownership_no_new_orphans.py && git commit -m "test(ownership): multi 下不再产生无主行的综合回归"`

**Task 3 代码（`backend/tests/test_legacy_ownership_no_new_orphans.py`）**

文件头必须保留「仍会产生无主行的路径清单」与豁免表说明——这是断言口径的可读依据，
下一次要动这些模块时照单收口，不用重新扫一遍。

```python
"""条目 3：multi 下「不再产生新的无主行」的综合回归。

断言口径：orphan_total() = OWNED_TABLES 里 owner_id = 0 的行数总和，扣除两类合法全局行：
  - settings：设备 / 网关共享配置（_GLOBAL_SETTING_KEYS、gateway/config.py、host / growth_policy 都写 0）；
  - custom_platforms：全局自定义平台（owner 0 = 所有人可见）。
lotteries 已不在 OWNED_TABLES（全局抽奖活动配置）。

只读扫出的「仍会产生无主行」的路径（原生 INSERT INTO <owned 表> 且列清单没有 owner_id，
归属全靠 db_scope.rewrite，调度线程无作用域写入就落 0）：
  1  seed.py:129 accounts              2  seed.py:138 tasks
  3  switcher/sync.py:418 account_profiles        4  credit_service.py:67 balance_snapshots
  5  credit_service.py:88 balance_samples         6  credit_service.py:720 point_expiries
  7  checkin_service.py:40 point_ledgers          8  checkin_service.py:469 point_expiries
  9  checkin_service.py:633 checkin_records      10  checkin_service.py:789 lottery_records
 11  qwen_tasks.py:40 point_ledgers              12  runner.py:63 point_ledgers
 13  notifier.py:179 notifications（cb5e334 已改为按账号 / 用户派生 owner，实测不产生 0）
第 1–12 条属于本批禁改模块，留给后续批次；本文件只把「本批修过的路径」纳入硬断言。
"""
import json
import os
from datetime import timedelta
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db, security
from app.adapters.base import AdapterResult
from app.db import OWNED_TABLES, init_db, reset_data
from app.gateway import keys as gkeys
from app.services import credential_service as cds

ADMIN, BOB = 1, 2
EXEMPT = {"settings", "custom_platforms"}          # owner 0 是合法全局归属


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    yield
    reset_data()


def _user(username: str, role: str, owner: int) -> None:
    db.execute("INSERT INTO users (username, password_hash, salt, role, owner_id, disabled, created_at) "
               "VALUES (?, ?, ?, ?, ?, 0, ?)", (username, "x", "y", role, owner, db.now()))


def orphan_total() -> int:
    return sum(int(db.scalar(f"SELECT COUNT(*) FROM {table} WHERE owner_id = 0"))
               for table in OWNED_TABLES if table not in EXEMPT)


def orphans_by_table() -> dict[str, int]:
    return {table: int(db.scalar(f"SELECT COUNT(*) FROM {table} WHERE owner_id = 0"))
            for table in sorted(OWNED_TABLES) if table not in EXEMPT}


def _patrol_account(owner: int, alias: str, fail_count: int = 2) -> int:
    issued = (config.now() - timedelta(days=20)).isoformat(timespec="seconds")
    cred = security.encrypt(json.dumps({"session_owner": "aiControl",
                                        "auth": {"accessToken": "a.b.c", "refreshToken": "r.e.f"}}))
    account_id = db.insert("accounts", {"platform": "demo", "alias": alias, "status": "active",
                                        "credential_ref": cred, "created_at": db.now(),
                                        "credential_issued_at": issued, "channel": "",
                                        "renew_fail_count": fail_count})
    db.update("accounts", account_id, {"owner_id": owner})
    return account_id


class _Stub:
    platform_name = "demo"

    def refresh(self):
        return AdapterResult(result="no_session", session_valid=False, message="回归：登录态失效")


def test_this_batch_paths_create_no_orphan_rows(monkeypatch):
    """本批三条路径（迁移回填 / 管理员作用域下生成 Key / 巡视全链路）跑完，无主行增量为 0。"""
    _user("admin", "admin", ADMIN)
    _user("bob", "user", BOB)
    monkeypatch.setattr(cds, "_adapter", lambda a: _Stub())

    # 造历史现场：一条 owner=0 的 Key（迁移前）+ 两个 owner 的待续期账号
    _key_id, _token = gkeys.generate("历史无主 Key")
    db.update("gateway_keys", _key_id, {"owner_id": 0})
    _patrol_account(ADMIN, "管理员账号")
    _patrol_account(BOB, "Bob 账号")
    before = orphans_by_table()

    db.migrate()                                    # 路径 1：迁移回填
    with db.owner_scope(None, write_owner=ADMIN):   # 路径 2：管理员会话下新建 Key
        gkeys.generate("管理员新建 Key")
    cds.patrol()                                    # 路径 3：调度线程口径的巡视

    after = orphans_by_table()
    assert after == before
    assert orphan_total() == 0
    assert int(db.scalar("SELECT COUNT(*) FROM gateway_keys WHERE owner_id = 0")) == 0
    assert int(db.scalar("SELECT COUNT(*) FROM notifications WHERE owner_id = 0")) == 0
    assert int(db.scalar("SELECT COUNT(*) FROM accounts WHERE owner_id = 0")) == 0
    assert int(db.scalar("SELECT COUNT(*) FROM gateway_keys")) == 3


def test_exempt_tables_are_documented_globals():
    """豁免表必须真的是「0 = 全局归属」的那两张，不是随手放过。"""
    assert EXEMPT == {"settings", "custom_platforms"}
    assert EXEMPT <= set(OWNED_TABLES)
    assert "lotteries" not in OWNED_TABLES        # 全局抽奖配置已移出隔离范围
```

---

### Task 4: 全量验证与合回

- [ ] **Step 1: 跑本批新增文件**：`python -m pytest tests/test_legacy_ownership_patrol.py tests/test_legacy_ownership_gateway_keys.py tests/test_legacy_ownership_no_new_orphans.py -q` → 16 passed
- [ ] **Step 2: 跑受影响主题**：`python -m pytest tests/test_multiuser_isolation_ownership.py tests/test_settings_global.py tests/test_backup_gateway.py tests/test_gateway.py tests/test_credential_patrol.py tests/test_auth_ownership_sets.py -q`（按实际文件名调整）
- [ ] **Step 3: 跑全量**：`python -m pytest tests -q` → 除已知环境项 `test_deploy_template.py::test_install_script_syntax_and_wiring` 全绿
- [ ] **Step 4: 清临时物**：删除 `tmp_probe_*.py` 与自建 `.testdata-*` 目录（主目录那两个未跟踪目录不动）
- [ ] **Step 5: rebase 并合回**：`git rebase dev` → 主目录 `git merge --ff-only feat/legacy-ownership-20251225`（只本地，不 push）
