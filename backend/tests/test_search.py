"""F71 全局搜索：账号 / 任务 / 通知记录 / 网关请求日志 / 任务执行日志 + 限额、转义与多用户隔离。"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.api import search as search_api
from app.db import init_db, reset_data
from app.gateway import pool, usage
from app.main import app


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    pool._reset()
    yield
    reset_data()
    pool._reset()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        pool._reset()
        yield c


def account(alias, platform="workbuddy", status="active", group="", tags=None, cred=None, owner_id=None):
    cred = cred if cred is not None else {"accessToken": "at-1", "username": "alice_wb"}
    data = {"platform": platform, "alias": alias, "status": status,
            "credential_ref": security.encrypt(json.dumps(cred)), "created_at": db.now(),
            "group_name": group, "tags": json.dumps(tags or [], ensure_ascii=False)}
    if owner_id is not None:
        data["owner_id"] = owner_id
    return db.insert("accounts", data)


def test_search_accounts_by_alias_platform_group_tags_and_username():
    a = account("主力工作号", group="团队A", tags=["常用", "付费"])
    b = account("百度号", platform="badazi", cred={"cookie": "x", "username": "baidu_user"})
    deleted = account("已删除主力")
    db.update("accounts", deleted, {"status": "deleted", "deleted_at": db.now()})

    def ids(q):
        return [item["id"] for item in search_api.find(q)["accounts"]]

    assert ids("主力") == [a]                      # 别名；回收站账号不出现
    assert ids("团队A") == [a]                     # 分组
    assert ids("付费") == [a]                      # 标签（JSON 文本）
    assert ids("alice_wb") == [a]                  # 平台用户名 @username
    assert ids("百度") == [b]                      # 平台显示名（百度搭子）
    assert ids("百度搭子") == [b]
    item = search_api.find("主力")["accounts"][0]
    assert item["alias"] == "主力工作号" and item["platform_name"] == "WorkBuddy"
    assert item["username"] == "alice_wb" and item["group_name"] == "团队A"
    assert item["tags"] == ["常用", "付费"] and item["status"] == "active"
    assert "credential" not in json.dumps(item)


def test_search_tasks_notifications_requests_and_task_logs():
    t_id = db.insert("tasks", {"name": "早间签到", "cron": "0 8 * * *", "enabled": 1,
                               "adapter_actions": json.dumps([{"action": "checkin"}]), "created_at": db.now()})
    db.insert("notifications", {"channel": "feishu", "level": "warn", "title": "积分即将过期",
                                "payload": "3 天后到期 100 积分", "status": "sent", "event": "expire_warn",
                                "sent_at": db.now()})
    db.insert("task_runs", {"task_id": t_id, "status": "ok", "kind": "schedule",
                            "log": "账号 #1 签到成功 +10", "started_at": db.now()})
    usage.record("workbuddy", "glm-5", 7, None, "openai", True, "failed", code="429", error="rate limited upstream")

    out = search_api.find("签到")
    assert [t["id"] for t in out["tasks"]] == [t_id] and out["tasks"][0]["enabled"] is True
    assert out["task_logs"] and out["task_logs"][0]["task_id"] == t_id
    assert out["task_logs"][0]["task_name"] == "早间签到" and "签到成功" in out["task_logs"][0]["snippet"]

    # 通知：标题与正文（payload）都能搜
    assert [n["title"] for n in search_api.find("过期")["notifications"]] == ["积分即将过期"]
    assert [n["event"] for n in search_api.find("3 天后")["notifications"]] == ["expire_warn"]

    # 网关请求日志：错误信息 / 模型 / 状态
    req = search_api.find("rate limited")["requests"][0]
    assert req["pool"] == "workbuddy" and req["model"] == "glm-5" and req["code"] == "429"
    assert search_api.find("glm-5")["requests"][0]["status"] == "failed"

    # 计数与 total 对齐
    assert out["counts"]["tasks"] == len(out["tasks"])
    assert out["total"] == sum(out["counts"].values())


def test_search_limit_clamps_and_empty_query():
    for i in range(7):
        account(f"批量号{i}")
    default = search_api.find("批量号")
    assert len(default["accounts"]) == 5 and default["limit"] == 5 and default["counts"]["accounts"] == 5
    three = search_api.find("批量号", 3)
    assert len(three["accounts"]) == 3 and three["limit"] == 3
    assert search_api.find("批量号", 999)["limit"] == 20
    assert search_api.find("批量号", 0)["limit"] == 5
    empty = search_api.find("   ")
    assert empty["q"] == "" and empty["total"] == 0 and empty["accounts"] == []
    none = search_api.find("绝对不存在的关键词xyz")
    assert none["total"] == 0 and none["counts"] == {k: 0 for k in none["counts"]}


def test_search_escapes_like_wildcards():
    a = account("折扣100%_专用")
    b = account("折扣100x专用")
    db.insert("tasks", {"name": "进度 50% 任务", "cron": "0 8 * * *", "enabled": 1,
                        "adapter_actions": "[]", "created_at": db.now()})
    db.insert("tasks", {"name": "进度 50x 任务", "cron": "0 8 * * *", "enabled": 1,
                        "adapter_actions": "[]", "created_at": db.now()})
    hit = [item["id"] for item in search_api.find("100%")["accounts"]]
    assert hit == [a] and b not in hit
    assert [item["id"] for item in search_api.find("%_")["accounts"]] == [a]
    assert [t["name"] for t in search_api.find("50%")["tasks"]] == ["进度 50% 任务"]
    assert len(search_api.find("50x")["tasks"]) == 1


def test_search_endpoint_contract_and_validation(client):
    a = account("接口搜索号")
    db.insert("tasks", {"name": "接口搜索任务", "cron": "30 12 * * *", "enabled": 0,
                        "adapter_actions": "[]", "created_at": db.now()})
    r = client.get("/api/search?q=接口搜索")
    assert r.status_code == 200
    data = r.json()
    assert data["q"] == "接口搜索" and data["limit"] == 5
    assert data["accounts"][0]["id"] == a and data["tasks"][0]["name"] == "接口搜索任务"
    assert set(data["counts"]) == {"accounts", "tasks", "notifications", "requests", "task_logs"}
    assert data["total"] == data["counts"]["accounts"] + data["counts"]["tasks"]
    assert client.get("/api/search").json()["total"] == 0
    assert client.get("/api/search?q=接口搜索&limit=1").json()["limit"] == 1
    assert client.get("/api/search?q=接口搜索&limit=abc").status_code == 422


def test_search_is_owner_scoped_in_multi_mode(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    mine = account("甲的账号", owner_id=1)
    theirs = account("甲的账号·别人", owner_id=2)
    db.insert("tasks", {"name": "甲的账号任务", "cron": "0 8 * * *", "enabled": 1,
                        "adapter_actions": "[]", "created_at": db.now(), "owner_id": 2})
    usage.record("workbuddy", "glm-5", 1, None, "openai", True, "failed", code="500", error="mine-boom",
                 owner_id=1)
    usage.record("workbuddy", "glm-5", 2, None, "openai", True, "failed", code="500", error="theirs-boom",
                 owner_id=2)
    with db.owner_scope(1):
        out = search_api.find("甲的账号")
        assert [item["id"] for item in out["accounts"]] == [mine]
        assert out["tasks"] == []
        boom = search_api.find("boom")["requests"]
        assert len(boom) == 1 and boom[0]["error"] == "mine-boom"
    with db.owner_scope(None):
        assert {item["id"] for item in search_api.find("甲的账号")["accounts"]} == {mine, theirs}
