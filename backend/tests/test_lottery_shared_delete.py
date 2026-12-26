"""共享抽奖配置的删除：别人还有记录时保留配置，只删调用者自己的记录。

lotteries 是全平台共享配置（不在 OWNED_TABLES），抽奖记录 lottery_records 各归各的（在 OWNED_TABLES 里）。
修复前 delete_lottery 在请求作用域里先删 lottery_records——multi 下被改写成只删调用者自己的行——再硬删 lotteries：
别的用户还有这个活动的记录时，后一句撞外键报 500（owner 作用域接线审计 §9.6 第 1 条）。

修复后的语义取最安全的一种：只删调用者自己的记录；还有别的用户的记录引用这个活动时，共享的活动配置保留，
返回体里写明删了几条、配置留没留。谁都不经由这个接口硬删别人的数据，管理员也一样。
single 模式没有「别人」，行为不变：删活动及其全部记录。
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.main import build_app
from app.services import auth


@pytest.fixture()
def multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    monkeypatch.setattr(config, "LOGIN_FAIL_THRESHOLD", 3)
    monkeypatch.setattr(config, "LOGIN_LOCKOUT_SECONDS", 60)


@pytest.fixture()
def client():
    auth._failed.clear()
    auth._locked.clear()
    init_db()
    with TestClient(build_app()) as c:
        reset_data()
        yield c


@pytest.fixture()
def multi_client(multi, client):
    """先切 multi 再建应用：TokenMiddleware 是建应用时按 AUTH_MODE 挂上的。"""
    return client


def _init(c, username="admin", password="Admin@123"):
    r = c.post("/api/auth/init", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _login(c, username, password):
    return c.post("/api/auth/login", json={"username": username, "password": password})


def _hdr(token):
    return None if token is None else {"Authorization": "Bearer " + token}   # single 模式不需要令牌


def _make_user(c, admin, username, password):
    r = c.post("/api/admin/users", json={"username": username, "password": password, "role": "user"},
               headers=_hdr(admin))
    assert r.status_code == 200, r.text
    return r.json()


def _add_records(owner_id, lottery_id, count):
    """在某个用户的 owner 作用域里写 count 条抽奖记录（和线上落库的归属方式一致）。"""
    with db.owner_scope(owner_id, write_owner=owner_id):
        for _ in range(count):
            db.insert("lottery_records", {"lottery_id": lottery_id, "ts": db.now(),
                                          "cost_points": 0, "won_points": 1, "prize": "测试奖品"})


def _unscoped(sql, params=()):
    """不带 owner 作用域查库，核对全局事实（谁还引用、配置在不在）。"""
    with db.owner_scope(None):
        return db.all(sql, params)


def _shared_lottery(c, token):
    r = c.post("/api/lottery", json={"platform": "doubao", "name": "共享活动", "prizes": [{"name": "奖品"}]},
               headers=_hdr(token))
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _two_users_with_records(c):
    """alice、bob 各自登录；alice 建活动，alice 2 条记录、bob 3 条。"""
    admin = _init(c)
    alice = _make_user(c, admin, "alice", "Alice@123")
    bob = _make_user(c, admin, "bob", "Bob@123")
    ta = _login(c, "alice", "Alice@123").json()["token"]
    tb = _login(c, "bob", "Bob@123").json()["token"]
    lottery_id = _shared_lottery(c, ta)
    _add_records(alice["id"], lottery_id, 2)
    _add_records(bob["id"], lottery_id, 3)
    return alice, bob, ta, tb, lottery_id


def test_user_delete_keeps_shared_config_while_another_user_still_has_records(multi_client):
    """A 删共享活动：不 500；A 自己的记录清掉，B 的记录还在，配置保留，返回体和事实一致。"""
    c = multi_client
    alice, bob, ta, tb, lottery_id = _two_users_with_records(c)

    r = c.delete(f"/api/lottery/{lottery_id}", headers=_hdr(ta))

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["deleted_records"] == 2, body
    assert body["kept_shared"] is True, body
    assert "保留" in body["message"] and "2" in body["message"], body
    # 库里的事实
    mine = _unscoped("SELECT COUNT(*) FROM lottery_records WHERE lottery_id = ? AND owner_id = ?", (lottery_id, alice["id"]))[0][0]
    theirs = _unscoped("SELECT COUNT(*) FROM lottery_records WHERE lottery_id = ? AND owner_id = ?", (lottery_id, bob["id"]))[0][0]
    assert mine == 0 and theirs == 3
    assert _unscoped("SELECT COUNT(*) FROM lotteries WHERE id = ?", (lottery_id,))[0][0] == 1
    # 接口上看到的一致：A 的记录空了，B 的记录和活动都还在
    assert c.get(f"/api/lottery/{lottery_id}/records", headers=_hdr(ta)).json() == []
    assert len(c.get(f"/api/lottery/{lottery_id}/records", headers=_hdr(tb)).json()) == 3
    assert lottery_id in [x["id"] for x in c.get("/api/lottery", headers=_hdr(tb)).json()]


def test_config_is_removed_once_nobody_else_references_it(multi_client):
    """最后一个还有记录的用户来删：记录清掉后没人引用了，共享配置才跟着删。"""
    c = multi_client
    alice, bob, ta, tb, lottery_id = _two_users_with_records(c)
    assert c.delete(f"/api/lottery/{lottery_id}", headers=_hdr(ta)).status_code == 200

    r = c.delete(f"/api/lottery/{lottery_id}", headers=_hdr(tb))

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["deleted_records"] == 3, body
    assert body["kept_shared"] is False, body
    assert "保留" not in body["message"], body
    assert _unscoped("SELECT COUNT(*) FROM lottery_records WHERE lottery_id = ?", (lottery_id,))[0][0] == 0
    assert _unscoped("SELECT COUNT(*) FROM lotteries WHERE id = ?", (lottery_id,))[0][0] == 0
    assert lottery_id not in [x["id"] for x in c.get("/api/lottery", headers=_hdr(ta)).json()]
    assert c.delete(f"/api/lottery/{lottery_id}", headers=_hdr(ta)).status_code == 404


def test_admin_delete_removes_only_own_records_and_keeps_config(multi_client):
    """管理员也一样：删活动只清自己的记录，别人的记录和被引用的共享配置都保留，不静默硬删。"""
    c = multi_client
    admin = _init(c)
    admin_id = _login(c, "admin", "Admin@123").json()["user"]["id"]
    alice = _make_user(c, admin, "alice", "Alice@123")
    lottery_id = _shared_lottery(c, admin)
    _add_records(admin_id, lottery_id, 1)
    _add_records(alice["id"], lottery_id, 2)

    r = c.delete(f"/api/lottery/{lottery_id}", headers=_hdr(admin))

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["deleted_records"] == 1, body
    assert body["kept_shared"] is True, body
    assert _unscoped("SELECT COUNT(*) FROM lottery_records WHERE lottery_id = ? AND owner_id = ?", (lottery_id, admin_id))[0][0] == 0
    assert _unscoped("SELECT COUNT(*) FROM lottery_records WHERE lottery_id = ? AND owner_id = ?", (lottery_id, alice["id"]))[0][0] == 2
    assert _unscoped("SELECT COUNT(*) FROM lotteries WHERE id = ?", (lottery_id,))[0][0] == 1


def test_single_mode_delete_removes_config_and_all_records(client):
    """single 模式没有「别人」：删活动连带删掉它的全部记录，和以前一样；返回体写明删了几条。"""
    c = client
    lottery_id = _shared_lottery(c, None)
    _add_records(0, lottery_id, 2)

    r = c.delete(f"/api/lottery/{lottery_id}")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["deleted_records"] == 2, body
    assert body["kept_shared"] is False, body
    assert _unscoped("SELECT COUNT(*) FROM lottery_records WHERE lottery_id = ?", (lottery_id,))[0][0] == 0
    assert _unscoped("SELECT COUNT(*) FROM lotteries WHERE id = ?", (lottery_id,))[0][0] == 0
