"""条目 2：custom_service 无活跃用户作用域时不得跨 owner 取行回归。

口径：无活动用户作用域时只允许看到全局 owner_id=0 的行，绝不跨 owner。
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db
from app.db import init_db, reset_data
from app.services import custom_service

FIELDS = [{"key": "token", "label": "accessToken", "secret": True, "required": True}]
TEMPLATE = {
    "base_url": "https://10.0.0.8",
    "steps": {"probe": {"method": "GET", "path": "/api/user", "points": "data.quota"}},
}


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    yield
    reset_data()


def _save_scoped(owner_id, key, name):
    with db.owner_scope(owner_id, write_owner=owner_id):
        return custom_service.save({"key": key, "name": name, "fields": FIELDS, "template": TEMPLATE})


def _save_global(key, name):
    with db.owner_scope(None, write_owner=0):
        return custom_service.save({"key": key, "name": name, "fields": FIELDS, "template": TEMPLATE})


def test_unscoped_lookup_only_sees_global_owner_zero_rows():
    _save_scoped(11, "aliceplat", "Alice 平台")
    _save_scoped(22, "bobplat", "Bob 平台")
    _save_global("globalplat", "全局平台")

    # 无作用域：只看到全局 owner=0 的行，看不到 alice / bob 的
    assert custom_service.get("aliceplat") is None
    assert custom_service.get("bobplat") is None
    assert custom_service.template_for("aliceplat") is None
    assert custom_service.template_for("bobplat") is None
    glob = custom_service.get("globalplat")
    assert glob and glob["name"] == "全局平台"
    assert custom_service.template_for("globalplat") == TEMPLATE
    assert set(custom_service.visible_entries()) == {"globalplat"}

    # 各自作用域只看到自己的行（同名冲突也不会串）
    with db.owner_scope(11, write_owner=11):
        assert custom_service.get("aliceplat")["name"] == "Alice 平台"
        assert custom_service.get("bobplat") is None
        assert custom_service.template_for("aliceplat") == TEMPLATE
        assert list(custom_service.visible_entries()) == ["aliceplat"]
    with db.owner_scope(22, write_owner=22):
        assert custom_service.get("bobplat")["name"] == "Bob 平台"
        assert custom_service.template_for("bobplat") == TEMPLATE
        assert list(custom_service.visible_entries()) == ["bobplat"]


def test_unscoped_same_key_does_not_return_another_owners_template():
    """两个 owner 用同名 key 时，无作用域取模板不能任意命中其中一个人的。"""
    _save_scoped(11, "shared", "Alice 同名")
    _save_scoped(22, "shared", "Bob 同名")
    assert custom_service.get("shared") is None
    assert custom_service.template_for("shared") is None
    with db.owner_scope(11, write_owner=11):
        assert custom_service.get("shared")["name"] == "Alice 同名"
    with db.owner_scope(22, write_owner=22):
        assert custom_service.get("shared")["name"] == "Bob 同名"


def test_single_mode_keeps_working(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "single")
    custom_service.save({"key": "singleplat", "name": "单用户平台", "fields": FIELDS, "template": TEMPLATE})
    assert custom_service.get("singleplat")["name"] == "单用户平台"
    assert custom_service.template_for("singleplat") == TEMPLATE
    assert custom_service.visible_entries()["singleplat"]["name"] == "单用户平台"
