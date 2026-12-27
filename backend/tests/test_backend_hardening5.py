"""后端健壮性加固批次五（2026-12-25）：凭据泄露 / 代理脏值回退 / 任务补跑脏时间容错 / 适配器包数据隔离。

四个独立条目（每条先探针复现真实问题，再锁回归），全部使用临时数据目录，不碰真实 data/：
1) F154 批量签到（/api/checkins/run 与 /run-stream）失败项的 message 直出异常原文，可能带 access_token / Bearer；
2) F155 账号绑定代理字段被写成非整数（手工改库 / 异常写入）时 for_account 抛 ValueError，签到 / 网关请求 500，
   而不是按 docstring 承诺回落到直连；
3) F156 任务表 last_run 脏值时 missed_tasks 抛 ValueError，启动补跑 catch_up 在 lifespan 里未捕获，整个服务起不来；
4) F157 积分构成 overview 里某个 WorkBuddy 账号逐包字段非数字时，_fetch 的解析异常越过 try 冒泡，
   一个坏账号让 /api/credits/composition 整页 500（违背"单账号失败不影响其它"）。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.main import app

SECRET = "abcdEFGH1234567890abcdefXYZ"


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "data" / ".secret.key")
    from app import security as sec
    sec._fernet.cache_clear()
    init_db()
    reset_data()
    yield
    reset_data()
    sec._fernet.cache_clear()


def _acct(platform="workbuddy", alias="号", status="active", cred=""):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": status,
                                  "credential_ref": cred, "created_at": db.now()})


# ---------------------------------------------------------------- F154：批量签到失败项脱敏
def test_batch_checkin_failure_message_redacts_credentials(monkeypatch):
    from app.services import checkin_service as cs
    aid = _acct("trae", "泄漏号")
    monkeypatch.setattr(cs, "jitter", lambda *a, **k: None)

    def boom(account_id, **kw):
        raise RuntimeError(f"GET https://api.example/x?access_token={SECRET} 失败")

    monkeypatch.setattr(cs, "run_checkin", boom)
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.post("/api/checkins/run", json={})
        assert r.status_code == 200, r.text
        assert SECRET not in r.text, r.text
        assert "***" in r.text


def test_stream_checkin_failure_message_redacts_credentials(monkeypatch):
    from app.services import checkin_service as cs
    aid = _acct("trae", "泄漏号2")
    monkeypatch.setattr(cs, "jitter", lambda *a, **k: None)

    def boom(account_id, **kw):
        raise RuntimeError(f"Authorization: Bearer {SECRET}")

    monkeypatch.setattr(cs, "run_checkin", boom)
    with TestClient(app, raise_server_exceptions=False) as client:
        with client.stream("POST", "/api/checkins/run-stream", json={"ids": [aid]}) as resp:
            text = "".join(resp.iter_text())
    assert SECRET not in text, text
    assert "***" in text


# ---------------------------------------------------------------- F155：脏 proxy_id 回退直连
def test_for_account_tolerates_dirty_proxy_id():
    from app.services import proxy_service
    aid = _acct("trae", "脏代理号")
    with db.tx() as c:
        c.execute("UPDATE accounts SET proxy_id = ? WHERE id = ?", ("abc", aid))
    row = db.one("SELECT * FROM accounts WHERE id = ?", (aid,))
    # 脏值不能抛 ValueError，应按 docstring 回落到直连（None）
    assert proxy_service.for_account(row) is None


# ---------------------------------------------------------------- F156：脏 last_run 不阻断补跑
def test_missed_tasks_tolerates_dirty_last_run():
    from datetime import datetime
    from app.services import task_service as ts
    tid = db.insert("tasks", {"name": "脏任务", "cron": "0 8 * * *", "adapter_actions": "[]",
                              "options_json": "{}", "enabled": 1, "created_at": db.now(),
                              "owner_id": 0, "last_run": "不是时间"})
    due = ts.missed_tasks(datetime(2026, 12, 12, 9, 0))
    # 脏 last_run 当作"没跑过"，照常补跑，而不是抛 ValueError
    assert tid in due


# ---------------------------------------------------------------- F157：逐包数据单账号隔离
def test_credit_composition_isolates_malformed_package(monkeypatch):
    from app.services import channel_service, credit_composition
    good = _acct("workbuddy", "好号")
    bad = _acct("workbuddy", "坏号")

    class GoodAdapter:
        def package_detail(self):
            return {"ok": True, "packages": [{"name": "Free plan", "remain": 10,
                                              "end_date": "2026-12-30"}]}

    class BadAdapter:
        def package_detail(self):
            return {"ok": True, "packages": [{"name": "Free plan", "remain": "abc",
                                              "end_date": "2026-12-30"}]}

    def fake(row):
        return BadAdapter() if row["id"] == bad else GoodAdapter()

    monkeypatch.setattr(channel_service, "http_adapter", fake)
    credit_composition.clear_cache()
    with TestClient(app) as client:
        r = client.get("/api/credits/composition")
        assert r.status_code == 200, r.text
        by_id = {x["account_id"]: x for x in r.json()["accounts"]}
        assert by_id.get(good, {}).get("ok") is True
        assert by_id.get(bad, {}).get("ok") is False
