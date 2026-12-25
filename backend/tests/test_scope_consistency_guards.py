"""条目 3：作用域写入路径守卫回归。

require_owner_scope 在上一批加入但零调用方。本文件锁定 gateway/model_rules.py 写入口的守卫：
- multi 模式下没有用户作用域就写规则 → AuthError(403)，不落 owner_id=0 的行；
- 带 owner 作用域写成功并归属该 owner；
- 读路径不强制守卫：网关转发在无作用域事件循环里要能读规则；
- single 模式保持原行为。
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db
from app.db import init_db, reset_data
from app.gateway import model_rules
from app.services import auth


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    yield
    reset_data()


def test_unscoped_model_rule_write_rejected_in_multi():
    with pytest.raises(auth.AuthError) as ei:
        model_rules.create({"name": "no-owner", "mode": "deny", "models": ["hy4"]})
    assert ei.value.status == 403
    with db.owner_scope(None):
        assert db.one("SELECT COUNT(*) AS n FROM gateway_model_rules")["n"] == 0


def test_scoped_model_rule_write_stores_owner():
    with db.owner_scope(5, write_owner=5):
        rule = model_rules.create({"name": "ok", "mode": "deny", "models": ["hy4"]})
    with db.owner_scope(None):
        row = db.one("SELECT owner_id FROM gateway_model_rules WHERE id = ?", (rule["id"],))
        assert int(row["owner_id"]) == 5
    # 读路径无作用域（网关转发的形态）仍能读到规则
    assert [r["id"] for r in model_rules.list_rules()] == [rule["id"]]
    assert model_rules.blocked_rule(1, "workbuddy", "hy4") is None


def test_unscoped_update_apply_remove_rejected():
    with db.owner_scope(5, write_owner=5):
        rule = model_rules.create({"name": "ok", "mode": "deny", "models": ["hy4"]})
    for call in (lambda: model_rules.update(rule["id"], {"name": "x"}),
                 lambda: model_rules.apply(rule["id"], [], "attach"),
                 lambda: model_rules.remove(rule["id"])):
        with pytest.raises(auth.AuthError) as ei:
            call()
        assert ei.value.status == 403


def test_single_mode_model_rule_write_not_blocked(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "single")
    rule = model_rules.create({"name": "single", "mode": "deny", "models": ["hy4"]})
    assert rule["name"] == "single"
    model_rules.update(rule["id"], {"name": "single2"})
    model_rules.remove(rule["id"])
