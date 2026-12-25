"""网关 Key 归属可见性 · 条目 1：keys.public() 输出 owner 与「归属缺失」标记。

盘点（只读，工作树内 .testdata）：
- multi 下管理员能看到全部 gateway_keys（db 层不过滤），但 public() 只给 id/label/hint… 不给 owner；
- 于是「这条 Key 是谁的」「哪条 Key 没有可用属主」在面板上都看不出来；
- 网关侧 `server._owner_of()` 对 owner_id = 0 / 指向已删用户的行一律 403 missing_owner，
  面板与网关对同一行给出完全不同的信息。

口径：只在 multi 追加 owner_id / owner_name / owner_missing 三个字段；single 模式的字段集合
必须与改动前逐键相等（既有前端不能受影响）。
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db
from app.db import init_db, reset_data
from app.gateway import keys as gkeys

# 改动前 public() 的字段集合：single 模式必须一字不差地保持
BASE_FIELDS = {"id", "label", "kind", "hint", "enabled", "daily_limit", "allow_accounts", "models",
               "pool_scope", "expires_at", "expired", "total_limit", "created_at", "last_used", "master"}
OWNER_FIELDS = {"owner_id", "owner_name", "owner_missing"}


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
    db.execute("INSERT INTO users (username, password_hash, salt, role, owner_id, disabled, created_at) "
               "VALUES (?, ?, ?, ?, 0, ?, ?)", (username, "x", "y", role, disabled, db.now()))
    user_id = int(db.scalar("SELECT id FROM users WHERE username = ?", (username,)))
    db.execute("UPDATE users SET owner_id = ? WHERE id = ?", (user_id, user_id))
    return user_id


def _key(label: str, owner: int | None = None) -> int:
    key_id, _token = gkeys.generate(label)
    if owner is not None:
        db.update("gateway_keys", key_id, {"owner_id": owner})
    return key_id


def _by_id(items: list[dict], key_id: int) -> dict:
    return next(item for item in items if item["id"] == key_id)


def test_multi_exposes_owner_id_and_name():
    """管理员能看到每条 Key 属于谁：owner_id 是行上的值，owner_name 是解析出的用户名。"""
    admin = _user("admin")
    key_id = _key("管理员的 Key", owner=admin)

    listed = _by_id(gkeys.list_keys(), key_id)

    assert listed["owner_id"] == admin
    assert listed["owner_name"] == "admin"
    assert listed["owner_missing"] is False
    assert OWNER_FIELDS <= set(listed)
    assert gkeys.get(key_id)["owner_name"] == "admin"      # 详情 / 生成后回包走同一条口径


def test_multi_flags_key_without_owner():
    """owner_id = 0 的历史无主 Key 必须有明确标记：面板能一眼分出无主 Key。"""
    _user("admin")
    key_id = _key("历史无主 Key")            # 不给作用域 → 落表默认 owner_id = 0

    listed = _by_id(gkeys.list_keys(), key_id)

    assert listed["owner_id"] == 0
    assert listed["owner_name"] is None
    assert listed["owner_missing"] is True


def test_multi_flags_key_pointing_to_deleted_user():
    """owner_id 指向已删用户的孤儿行同样算归属缺失（名字解析不到就不能装成正常）。"""
    _user("admin")
    key_id = _key("孤儿 Key", owner=999)

    listed = _by_id(gkeys.list_keys(), key_id)

    assert listed["owner_id"] == 999
    assert listed["owner_name"] is None
    assert listed["owner_missing"] is True


def test_multi_normal_user_sees_only_own_keys_with_own_name():
    """归属字段不能顺手把别人的 Key 漏给普通用户：作用域过滤照旧，名字是自己。"""
    _user("admin")
    bob = _user("bob", "user")
    mine, other = _key("bob 的 Key", owner=bob), _key("管理员的 Key", owner=1)

    with db.owner_scope(bob):
        listed = gkeys.list_keys()

    assert [item["id"] for item in listed] == [mine]
    assert listed[0]["owner_name"] == "bob"
    assert all(item["id"] != other for item in listed)


def test_single_mode_public_fields_unchanged(monkeypatch):
    """single 模式一个字段都不加：既有前端与既有用例读到的键集合与改动前完全一致。"""
    _mode(monkeypatch, "single")
    key_id = _key("单用户 Key")

    listed = gkeys.get(key_id)

    assert set(listed) == BASE_FIELDS
    assert set(gkeys.list_keys()[0]) == BASE_FIELDS
    assert not (OWNER_FIELDS & set(listed))

    reset_data()
    _mode(monkeypatch, "multi")
