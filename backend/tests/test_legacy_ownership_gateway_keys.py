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

def _mode(monkeypatch, mode: str):
    monkeypatch.setattr(config, "AUTH_MODE", mode)
    init_db()
    reset_data()


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    _mode(monkeypatch, "multi")
    yield
    reset_data()


def _user(username: str, role: str = "admin", disabled: int = 0) -> int:
    """建一个用户并把 owner_id 设成自己的 id（与 auth.create_user 的口径一致），返回 user id。

    reset_data() 不重置 sqlite_sequence，user id 会随用例递增，所以这里不写死 1 / 2。
    """
    db.execute("INSERT INTO users (username, password_hash, salt, role, owner_id, disabled, created_at) "
               "VALUES (?, ?, ?, ?, 0, ?, ?)", (username, "x", "y", role, disabled, db.now()))
    user_id = int(db.scalar("SELECT id FROM users WHERE username = ?", (username,)))
    db.execute("UPDATE users SET owner_id = ? WHERE id = ?", (user_id, user_id))
    return user_id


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
    admin = _user("admin")
    key_id, token = _orphan_key()
    before_hash, before_count = _row(key_id)["key_hash"], int(db.scalar("SELECT COUNT(*) FROM gateway_keys"))

    applied = db.migrate()

    assert "gateway_keys.owner_adopt_admin:1" in applied
    assert int(_row(key_id)["owner_id"]) == admin
    assert _row(key_id)["key_hash"] == before_hash
    assert int(db.scalar("SELECT COUNT(*) FROM gateway_keys")) == before_count
    assert int(gkeys.verify("Bearer " + token)["owner_id"]) == admin      # 同一把明文 Key 仍然有效
    assert _owner_of(gkeys.verify("Bearer " + token)) == admin           # 403 missing_owner 消失


def test_migrate_adoption_is_idempotent():
    """第二次 migrate() 什么都不做：不重复打 applied、不重复写日志、不改归属。"""
    _user("admin")
    _orphan_key()
    db.migrate()

    applied = db.migrate()

    assert not [item for item in applied if item.startswith("gateway_keys.owner_adopt_admin")]
    assert int(db.scalar("SELECT COUNT(*) FROM gateway_keys WHERE owner_id = 0")) == 0
    assert len(_adopt_logs()) == 1


def test_adoption_log_carries_ids_and_supports_rollback():
    """迁移日志必须记下被迁移的 key id 与目标 owner：这就是可回退的依据。"""
    admin = _user("admin")
    key_id, _token = _orphan_key()
    db.migrate()

    log = _adopt_logs()[0]
    detail = json.loads(log["detail"])
    assert detail == {"to_owner": admin, "ids": [key_id], "count": 1}
    assert log["username"] == "admin" and int(log["user_id"]) == admin

    # 按日志回退：只把这几条复位回 0，别的行不受影响
    db.execute("UPDATE gateway_keys SET owner_id = 0 WHERE id IN (%s)"
               % ",".join("?" * len(detail["ids"])), tuple(detail["ids"]))
    assert int(_row(key_id)["owner_id"]) == 0


def test_migrate_does_not_adopt_in_single_mode(monkeypatch):
    """single 模式下 owner_id = 0 是唯一合法归属：一个字节都不许动，也不写迁移日志。"""
    _mode(monkeypatch, "single")
    _user("admin")
    key_id, _token = _orphan_key()

    applied = db.migrate()

    assert not [item for item in applied if item.startswith("gateway_keys.owner_adopt_admin")]
    assert int(_row(key_id)["owner_id"]) == 0
    assert _adopt_logs() == []
    reset_data()
    _mode(monkeypatch, "multi")


def test_migrate_skips_adoption_without_admin():
    """只有普通用户时不许回填：把无主 Key 塞给普通用户就是越权。"""
    _user("bob", "user")
    key_id, _token = _orphan_key()

    applied = db.migrate()

    assert not [item for item in applied if item.startswith("gateway_keys.owner_adopt_admin")]
    assert int(_row(key_id)["owner_id"]) == 0


def test_migrate_skips_adoption_when_admin_is_disabled():
    """管理员被停用（disabled = 1）不算可用属主，保持无主等人工处理。"""
    _user("admin", disabled=1)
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
    _admin = _user("admin")
    bob = _user("bob", "user")
    _key_id, token = _orphan_key()

    row = gkeys.verify("Bearer " + token)          # Key 本身有效
    with pytest.raises(Refused) as excinfo:
        _owner_of(row)
    assert excinfo.value.status == 403 and excinfo.value.code == "missing_owner"

    with db.owner_scope(bob):
        with pytest.raises(gkeys.KeyAuthError) as key_exc:
            gkeys.verify("Bearer " + token)
    assert key_exc.value.status == 401


def test_migrate_leaves_global_rows_alone():
    """settings / custom_platforms 的 owner_id = 0 是合法全局归属，迁移只认 gateway_keys。"""
    _user("admin")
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
    _user("admin")
    key_id, _token = _orphan_key()
    db.update("gateway_keys", key_id, {"owner_id": 99})

    db.migrate()

    assert int(_row(key_id)["owner_id"]) == 99
