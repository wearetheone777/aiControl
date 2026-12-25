"""条目 1 回归：multi 下 `owner_scope(None, write_owner=X)` 的 write_owner 必须对原生 INSERT 生效。

缺陷形状（本批修）：管理员会话的作用域是 `owner_scope(None, write_owner=管理员id)`（见 web.request_owner）。
`_owner_var` 为 None 时 db_scope 的 owner 重写整体不激活，于是 `db.insert` 按 write_owner 写行，
原生 `db.execute("INSERT INTO ...")` 却落到表默认值 `owner_id = 0`——调用方以为指定了归属，其实没有。
multi 下 owner=0 的行谁都读不到（require_owner_scope 拒绝 0），是彻底的隐形失效。

口径（本批定）：write_owner 显式给出时（含显式 0）原生 INSERT 也按它写归属；
没给 write_owner 的作用域保持原样（管理员「读全部、不接管写归属」）；single 模式逐字节不变。
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db
from app.db import init_db, reset_data

ADMIN = 7

CUSTOM_SQL = ("INSERT INTO custom_platforms (key, name, note, fields, template, created_at, updated_at) "
              "VALUES (?, ?, ?, ?, ?, ?, ?)")
CUSTOM_REPLACE_SQL = ("INSERT OR REPLACE INTO custom_platforms "
                      "(key, name, note, fields, template, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)")
LOTTERY_SQL = "INSERT INTO lotteries (platform, name, cost_points, enabled, prizes, created_at) VALUES (?, ?, ?, ?, ?, ?)"


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    yield
    reset_data()


def _custom(key="p1", name="平台一"):
    return (key, name, "", "[]", "{}", db.now(), db.now())


def _owners(table: str, where: str = "1 = 1", params: tuple = ()) -> list[int]:
    with db.owner_scope(None):
        return [int(r["owner_id"]) for r in db.all(f"SELECT owner_id FROM {table} WHERE {where} ORDER BY rowid", params)]


# ---------------------------------------------------------------- 主回归：db.execute
def test_native_insert_honours_explicit_write_owner():
    """管理员作用域（owner=None + write_owner=管理员）下原生 INSERT 必须归管理员，不能落 0。"""
    with db.owner_scope(None, write_owner=ADMIN):
        db.execute(CUSTOM_SQL, _custom())
    assert _owners("custom_platforms") == [ADMIN]


def test_native_insert_in_tx_honours_explicit_write_owner():
    """tx() 里的连接代理是另一条入口（_ScopedConnection.execute），同样要吃 write_owner。"""
    with db.owner_scope(None, write_owner=ADMIN), db.tx() as c:
        c.execute(CUSTOM_SQL, _custom("p2", "平台二"))
    assert _owners("custom_platforms") == [ADMIN]


def test_native_insert_keeps_explicit_zero_write_owner():
    """显式 write_owner=0 是「写全局行」的合法写法，不能被改成管理员。"""
    with db.owner_scope(None, write_owner=0):
        db.execute(CUSTOM_SQL, _custom())
    assert _owners("custom_platforms") == [0]


def test_native_insert_without_write_owner_is_untouched():
    """没声明 write_owner（owner_scope(None)）时不接管归属：保持表默认值 0，行为与改动前一致。"""
    with db.owner_scope(None):
        db.execute(CUSTOM_SQL, _custom())
    assert _owners("custom_platforms") == [0]


def test_db_insert_and_native_insert_agree_under_admin_scope():
    """两条写入口在同一作用域下必须给出同一个归属（修的就是这条一致性）。"""
    with db.owner_scope(None, write_owner=ADMIN):
        db.insert("custom_platforms", {"key": "via-insert", "name": "A", "note": "", "fields": "[]",
                                       "template": "{}", "created_at": db.now(), "updated_at": db.now()})
        db.execute(CUSTOM_SQL, _custom("via-exec", "B"))
    assert _owners("custom_platforms") == [ADMIN, ADMIN]


def test_insert_or_replace_keeps_replace_semantics_with_write_owner():
    """INSERT OR REPLACE 补 owner 列时不能把 OR REPLACE 吃掉：同 key 第二次要覆盖，且仍然归管理员。"""
    with db.owner_scope(None, write_owner=ADMIN):
        db.execute(CUSTOM_REPLACE_SQL, _custom("dup", "旧名"))
        db.execute(CUSTOM_REPLACE_SQL, _custom("dup", "新名"))
    assert _owners("custom_platforms") == [ADMIN]
    with db.owner_scope(None):
        assert [r["name"] for r in db.all("SELECT name FROM custom_platforms")] == ["新名"]


def test_explicit_owner_column_is_never_rewritten():
    """语句自己写了 owner_id 列（全局设置 / 显式归属）时一律不动。"""
    with db.owner_scope(None, write_owner=ADMIN):
        db.execute("INSERT INTO custom_platforms (owner_id, key, name, note, fields, template, created_at, updated_at) "
                   "VALUES (0, ?, '全局平台', '', '[]', '{}', ?, ?)", ("global", db.now(), db.now()))
    assert _owners("custom_platforms") == [0]


def test_insert_into_shared_table_is_untouched():
    """不受管辖的共享表（lotteries）保持原样：不加列、不报错。"""
    with db.owner_scope(None, write_owner=ADMIN):
        db.execute(LOTTERY_SQL, ("trae", "积分抽奖", 10, 1, "[]", db.now()))
    with db.owner_scope(None):
        assert int(db.scalar("SELECT COUNT(*) FROM lotteries") or 0) == 1


def test_unparseable_insert_is_loud_instead_of_silently_writing_zero():
    """解析不了的 INSERT（函数调用 / 多行 VALUES）在写作用域里必须报错：不允许再静默落 0。"""
    with db.owner_scope(None, write_owner=ADMIN):
        with pytest.raises(ValueError):
            db.execute("INSERT INTO custom_platforms (key, name, note, fields, template, created_at, updated_at) "
                       "VALUES (?, ?, ?, ?, ?, datetime('now'), datetime('now'))", ("fn", "函数", "", "[]", "{}"))
        with pytest.raises(ValueError):
            db.execute(CUSTOM_SQL + ", (?, ?, ?, ?, ?, ?, ?)",
                       _custom("m1", "多行一") + _custom("m2", "多行二"))
    assert _owners("custom_platforms") == []


def test_single_mode_native_insert_is_unchanged(monkeypatch):
    """single 模式下 write_owner 恒为 None：原生 INSERT 仍落 owner_id=0（改动前行为）。"""
    monkeypatch.setattr(config, "AUTH_MODE", "single")
    with db.owner_scope(None):
        db.execute(CUSTOM_SQL, _custom())
    with db.owner_scope(None):
        assert int(db.scalar("SELECT COUNT(*) FROM custom_platforms WHERE owner_id = 0") or 0) == 1
