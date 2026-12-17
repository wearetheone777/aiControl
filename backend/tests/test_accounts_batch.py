"""P0：账号分组 / 标签、批量操作接口，以及账号列表的组筛选数据源。"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import db
from app.db import init_db, reset_data
from app.main import app


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def add(client, platform="doubao", alias="测试号", **extra):
    cred = json.dumps({"mock": True, "points": 100, "signin_points": 10})
    r = client.post("/api/accounts", json={"platform": platform, "alias": alias, "credential_ref": cred, **extra})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_create_and_update_group_and_tags(client):
    aid = add(client, alias="甲", group_name="  工作号  ", tags="主力, 常用，主力")
    acc = client.get(f"/api/accounts/{aid}").json()
    assert acc["group_name"] == "工作号" and acc["tags"] == ["主力", "常用"]
    r = client.put(f"/api/accounts/{aid}", json={"group_name": "备用", "tags": ["a", "b"]}).json()
    assert r["group_name"] == "备用" and r["tags"] == ["a", "b"]
    # 清空分组
    r = client.put(f"/api/accounts/{aid}", json={"group_name": ""}).json()
    assert r["group_name"] == "" and r["tags"] == ["a", "b"]
    # 非法类型
    assert client.put(f"/api/accounts/{aid}", json={"group_name": 123}).status_code == 422
    assert client.put(f"/api/accounts/{aid}", json={"tags": {"x": 1}}).status_code == 422


def test_groups_endpoint_lists_distinct_groups_and_tags(client):
    a = add(client, alias="甲", group_name="工作", tags=["主力", "付费"])
    b = add(client, alias="乙", group_name="工作", tags=["付费"])
    add(client, alias="丙")
    out = client.get("/api/accounts/groups").json()
    assert out["groups"] == [{"name": "工作", "count": 2}]
    assert out["tags"] == [{"name": "主力", "count": 1}, {"name": "付费", "count": 2}]
    assert a != b


def test_batch_group_and_tags_apply_to_all_selected(client):
    ids = [add(client, alias=f"号{i}") for i in range(3)]
    r = client.post("/api/accounts/batch", json={"ids": ids, "action": "group", "group_name": "批量组"}).json()
    assert r["ok"] and len(r["data"]) == 3
    assert all(client.get(f"/api/accounts/{i}").json()["group_name"] == "批量组" for i in ids)
    r = client.post("/api/accounts/batch", json={"ids": ids[:2], "action": "tags", "tags": "x,y"}).json()
    assert r["ok"]
    assert client.get(f"/api/accounts/{ids[0]}").json()["tags"] == ["x", "y"]
    assert client.get(f"/api/accounts/{ids[2]}").json()["tags"] == []


def test_batch_enable_disable_and_delete(client):
    ids = [add(client, alias=f"号{i}") for i in range(2)]
    r = client.post("/api/accounts/batch", json={"ids": ids, "action": "disable"}).json()
    assert r["ok"] and all(x["status"] == "disabled" for x in r["data"])
    assert all(client.get(f"/api/accounts/{i}").json()["status"] == "disabled" for i in ids)
    r = client.post("/api/accounts/batch", json={"ids": ids[:1], "action": "enable"}).json()
    assert client.get(f"/api/accounts/{ids[0]}").json()["status"] == "active"
    # 已停用账号的 dry-run 签到应被拒绝/跳过（mock 凭据下 run_checkin 对 disabled 的处理由 service 决定，这里只验证批量接口能处理）
    r = client.post("/api/accounts/batch", json={"ids": ids, "action": "delete"}).json()
    assert r["ok"] and len(r["data"]) == 2
    assert client.get(f"/api/accounts/{ids[0]}").status_code == 404


def test_batch_checkin_reports_each_account_and_skips_missing(client):
    ids = [add(client, alias="甲"), add(client, alias="乙")]
    r = client.post("/api/accounts/batch", json={"ids": ids + [99999], "action": "checkin"}).json()
    assert r["ok"] is False and len(r["data"]) == 3
    by_id = {x["id"]: x for x in r["data"]}
    assert by_id[99999]["ok"] is False and "不存在" in by_id[99999]["message"]
    for i in ids:
        assert by_id[i]["result"] in ("ok", "already") and by_id[i]["ok"] is True


def test_batch_validation_and_probe(client):
    aid = add(client, alias="甲")
    assert client.post("/api/accounts/batch", json={"ids": [], "action": "probe"}).status_code == 422
    assert client.post("/api/accounts/batch", json={"ids": ["x"], "action": "probe"}).status_code == 422
    assert client.post("/api/accounts/batch", json={"ids": [aid], "action": "nope"}).status_code == 422
    r = client.post("/api/accounts/batch", json={"ids": [aid], "action": "probe"}).json()
    assert r["ok"] and r["data"][0]["result"] == "ok"


def test_groups_listing_and_detail_routes_are_distinct(client):
    """静态路径 /api/accounts/groups 不能被 /api/accounts/{account_id} 吃掉。"""
    assert client.get("/api/accounts/groups").status_code == 200
    assert client.get("/api/accounts/99999").status_code == 404
