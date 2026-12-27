"""多用户模式下「整台设备的设置」归属。

调度器 / 网关线程没有 owner 作用域，按全局（owner 0）读设置；而 settings 表按 owner 隔离，管理员在面板保存时
这几个键曾被写到自己名下——多用户模式下定时自动备份重启一次就不再排期，凭据巡视间隔、关联冷却时长同理。
现在它们固定读写 owner 0，普通用户改不到。全部用临时数据目录。
"""
import os
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = str(Path(__file__).resolve().parent / ".testdata-global")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import build_app
from app.services import proxy_service
from app.services import settings as st
from app.services.task_service import Scheduler

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"

# 整台设备的设置：每个都由没有 owner 作用域的后台线程读
DEVICE_KEYS = {"auto_backup_time": "03:30", "auto_backup_keep": 5, "credential_patrol_hours": 4,
               "credential_renew_age_days": 20, "proxy_group_cooldown_minutes": 45}


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "data" / ".secret.key")
    security._fernet.cache_clear()
    init_db()
    reset_data()
    yield
    reset_data()
    security._fernet.cache_clear()


@pytest.fixture()
def admin():
    with TestClient(build_app()) as c:
        c.post("/api/auth/init", json={"username": "admin", "password": "Admin@123"})
        token = c.post("/api/auth/login", json={"username": "admin", "password": "Admin@123"}).json()["token"]
        c.headers["Authorization"] = "Bearer " + token
        yield c


def _background(fn):
    """调度器 / 网关线程的视角：没有 owner 作用域。"""
    with db.owner_scope(None):
        return fn()


def _rows(key):
    with db.owner_scope(None):
        return [(r["owner_id"], r["value"]) for r in
                db.all("SELECT owner_id, value FROM settings WHERE key = ?", (key,))]


def _user_headers(c, name="alice"):
    r = c.post("/api/admin/users", json={"username": name, "password": "Alice@123", "role": "user"})
    assert r.status_code == 200, r.text
    token = c.post("/api/auth/login", json={"username": name, "password": "Alice@123"}).json()["token"]
    return {"Authorization": "Bearer " + token}


def test_admin_saved_device_settings_land_on_the_global_row(admin):
    r = admin.put("/api/notify/config", json=DEVICE_KEYS)
    assert r.status_code == 200, r.text
    for key in DEVICE_KEYS:
        assert [owner for owner, _ in _rows(key)] == [0], key
    # 调度器线程（没有 owner 作用域）读得到：定时自动备份才排得上期
    assert _background(st.auto_backup_time) == (3, 30)
    assert _background(lambda: int(st.get("auto_backup_keep"))) == 5
    assert _background(lambda: int(st.get("credential_patrol_hours"))) == 4
    assert _background(lambda: int(st.get("credential_renew_age_days"))) == 20
    assert _background(proxy_service.cooldown_minutes) == 45
    # 面板（管理员请求）读回的还是刚保存的值
    cfg = admin.get("/api/notify/config").json()
    assert cfg["auto_backup_time"] == "03:30" and cfg["credential_patrol_hours"] == 4
    assert cfg["proxy_group_cooldown_minutes"] == 45


def test_scheduler_sees_admin_saved_time_after_restart(admin):
    sched = Scheduler()
    sched.start()
    try:
        st.update({"auto_backup_time": ""})                  # P15：默认每天 03:30，先显式关掉才是「没设置」
        assert sched._restore_auto_backup() is None          # 没设置：不挂作业
        assert admin.put("/api/notify/config", json={"auto_backup_time": "03:30"}).status_code == 200
        nxt = sched._restore_auto_backup()                   # 重启后的排期读的是同一条全局行
        assert nxt and "T03:30" in nxt, nxt
    finally:
        sched.shutdown()


def test_legacy_row_under_admin_is_used_until_global_exists(admin):
    # 修复前保存的那一行还在管理员名下：全局那一份还没有时沿用最近改过的那条，升级后不用重新填
    admin_id = db.one("SELECT id FROM users WHERE username = 'admin'")["id"]
    with db.tx() as c:
        c.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (?, 'auto_backup_time', ?, ?)",
                  (admin_id, '"02:15"', db.now()))
    assert _background(st.auto_backup_time) == (2, 15)
    assert admin.get("/api/notify/config").json()["auto_backup_time"] == "02:15"
    assert admin.put("/api/notify/config", json={"auto_backup_time": "03:30"}).status_code == 200
    assert _background(st.auto_backup_time) == (3, 30)
    assert sorted(owner for owner, _ in _rows("auto_backup_time")) == [0, admin_id]     # 老行不动


def test_user_cannot_change_device_settings(admin):
    alice = _user_headers(admin)
    r = admin.put("/api/notify/config", headers=alice, json={
        "daily_report_time": "08:00", "auto_backup_time": "01:00", "auto_backup_keep": 1,
        "credential_patrol_hours": 0, "credential_renew_age_days": 1, "proxy_group_cooldown_minutes": 0})
    assert r.status_code == 200, r.text        # 他自己的通知设置照常保存，不因为带了改不到的键而报错
    out = r.json()
    assert out["daily_report_time"] == "08:00"
    assert out["auto_backup_time"] == "03:30" and out["auto_backup_keep"] == 14   # P15 默认值：每天 03:30、留 14 份
    assert out["credential_patrol_hours"] == 6 and out["credential_renew_age_days"] == 15
    assert out["proxy_group_cooldown_minutes"] == 30
    for key in DEVICE_KEYS:
        assert _rows(key) == [], key           # 一行都没落库


def test_user_sees_the_device_values_set_by_admin(admin):
    alice = _user_headers(admin)
    assert admin.put("/api/notify/config", json={"auto_backup_time": "03:30"}).status_code == 200
    assert admin.get("/api/notify/config", headers=alice).json()["auto_backup_time"] == "03:30"
    assert admin.put("/api/notify/config", headers=alice,
                     json={"daily_report_time": "08:00"}).status_code == 200
    alice_id = next(u["id"] for u in admin.get("/api/admin/users").json() if u["username"] == "alice")
    with db.owner_scope(alice_id, write_owner=alice_id):
        assert st.get("auto_backup_time") == "03:30"
        assert st.get("daily_report_time") == "08:00"   # 各自的设置还是各读各的
    assert _background(lambda: st.get("daily_report_time")) == "21:30"   # 没碰全局那一份


def test_single_mode_keeps_one_global_row(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "single")
    with TestClient(build_app()) as c:
        r = c.put("/api/notify/config", json={"auto_backup_time": "03:30", "proxy_group_cooldown_minutes": 20})
        assert r.status_code == 200, r.text
        assert st.auto_backup_time() == (3, 30)
        assert proxy_service.cooldown_minutes() == 20
        assert [owner for owner, _ in _rows("auto_backup_time")] == [0]


def test_panel_hides_device_inputs_from_non_admins():
    src = (DIST / "js" / "pages" / "settings.js").read_text(encoding="utf-8")
    cond = "${AUTH.mode === 'multi' && !isAdmin() ? '' : `"
    blocks, rest = [], src
    while cond in rest:                               # 收集所有「多用户下只给管理员看」的片段
        start = rest.index(cond)
        blocks.append(rest[start:rest.index("`}", start)])
        rest = rest[rest.index("`}", start):]
    text = "\n".join(blocks)
    assert "credential_patrol_hours" in text and "credential_renew_age_days" in text
    assert 'id="proxy-group-cooldown"' in text and "save-proxy-cooldown" in text
    assert "daily_report_time" not in text            # 各自的通知设置不在这些条件里
    # 定时自动备份、云端同步两张卡片（列表 / 立即备份 / 同步接口都是仅管理员）整块不显示
    assert "${AUTH.mode === 'multi' && !isAdmin() ? '' : autoBackupBox()}" in src
    assert "${AUTH.mode === 'multi' && !isAdmin() ? '' : syncBox()}" in src
