"""F40 补：/v1/models 的能力字段（上下文窗口 / 最大输出 / 是否推理模型）。

能力写在模型路由条目上（纯新增字段），/v1/models 的对应条目原样带出；不参与选号、不改写请求、
不计费。老写法（值是字符串的池名、只填 pool/model 的对象）行为不变。全部本地回放，不打真实接口。
"""
import json
import os
import time
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = str(Path(__file__).resolve().parent / ".testdata-caps")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import db, security
from app.db import init_db, reset_data
from app.gateway import config as gw
from app.gateway import pool
from app.main import app

WB_CRED = {"accessToken": "at-1", "refreshToken": "rt-1", "uid": "u-10002000", "domain": "www.codebuddy.cn",
           "expiresAt": time.time() + 3600}


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    pool._reset()
    yield


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        pool._reset()
        yield c


def account(platform="workbuddy", alias="号"):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(WB_CRED)),
                                  "created_at": db.now()})


def test_clean_route_caps_parses_declared_fields():
    assert gw.clean_route_caps("ctx=128k reasoning out=8k") == {
        "context_length": 128000, "max_output_tokens": 8000, "reasoning": True}
    assert gw.clean_route_caps("context=200000") == {"context_length": 200000}
    assert gw.clean_route_caps("out=4096") == {"max_output_tokens": 4096}
    assert gw.clean_route_caps("REASONING") == {"reasoning": True}
    assert gw.clean_route_caps(None) == {} and gw.clean_route_caps("") == {}
    # 已经是归一化 dict 的（备份 / API 直接传）：只认三个能力键，其它键（pool / model）跳过
    assert gw.clean_route_caps({"context_length": 8192, "reasoning": True, "pool": "workbuddy"}) == {
        "context_length": 8192, "reasoning": True}
    assert gw.clean_route_caps({"context_length": 8192, "reasoning": False}) == {"context_length": 8192}
    assert gw.clean_route_caps({"pool": "workbuddy"}) == {}      # 旧对象里没有能力


def test_clean_route_caps_rejects_bad_input():
    for bad in ("ctx=abc", "ctx=0", "ctx=-5", "ctx=99999999999", "reasoning=yes", "foo=1", "ctx=1.5k", 123, ["ctx=1k"]):
        with pytest.raises(ValueError):
            gw.clean_route_caps(bad)


def test_model_routes_round_trip_caps(client):
    account("workbuddy", alias="甲")
    saved = gw.update({"gateway_model_routes": {
        "big-ctx": {"pool": "workbuddy", "model": "wb-real", "caps": "ctx=128k out=8k reasoning"},
        "plain": "workbuddy",
        "only-caps": {"caps": "ctx=32k"},
    }})
    routes = saved["gateway_model_routes"]
    assert routes["big-ctx"] == {"pool": "workbuddy", "model": "wb-real",
                                 "context_length": 128000, "max_output_tokens": 8000, "reasoning": True}
    assert routes["plain"] == "workbuddy"                       # 老写法不变
    assert routes["only-caps"] == {"context_length": 32000}     # 只声明能力也收
    assert gw.route_caps("big-ctx") == {"context_length": 128000, "max_output_tokens": 8000, "reasoning": True}
    assert gw.route_caps("plain") == {} and gw.route_caps("unknown") == {}
    assert gw.route_for("big-ctx") == {"pool": "workbuddy", "model": "wb-real"}   # 选号改写不受能力字段影响


def test_models_endpoint_carries_caps(client):
    account("workbuddy", alias="甲")
    gw.update({"gateway_enabled": True})
    gw.update({"gateway_model_routes": {"my-alias": {"pool": "workbuddy", "caps": "ctx=128k reasoning"}}})
    data = client.get("/gateway/v1/models").json()["data"]
    entry = next(m for m in data if m["id"] == "my-alias")
    assert entry["context_length"] == 128000 and entry["reasoning"] is True
    assert entry["object"] == "model" and entry["owned_by"] == "workbuddy" and "created" in entry  # 既有字段原样
    assert "max_output_tokens" not in entry                 # 没声明的键不出现
    plain = next(m for m in data if m["id"] == "workbuddy")
    assert set(plain) == {"id", "object", "created", "owned_by"}   # 没有能力的条目不多出键


def test_models_endpoint_bad_caps_is_422(client):
    """面板走接口层时，能力解析失败回 422（不是 500）。"""
    r = client.put("/api/gateway", json={"gateway_model_routes": {"x": {"pool": "workbuddy", "caps": "ctx=abc"}}})
    assert r.status_code == 422 and "能力" in r.text


def test_existing_route_shapes_unchanged(client):
    """既有形状与路由解析不受影响：字符串、只 model、备份里的老条目都能原样保存。"""
    gw.update({"gateway_model_routes": {"a": "workbuddy", "b": {"model": "x-1"}}})
    routes = gw.get("gateway_model_routes")
    assert routes["a"] == "workbuddy" and routes["b"] == {"model": "x-1"}
    assert gw.route_for("a") == {"pool": "workbuddy", "model": ""}
    assert gw.route_for("b") == {"pool": "", "model": "x-1"}


def test_flat_caps_survive_reimport(client):
    """备份导入带的是归一化平铺形状（能力键直接在条目上、没有 caps）：重新保存不能把能力弄丢。"""
    saved = gw.update({"gateway_model_routes": {"r": {"pool": "workbuddy", "context_length": 128000, "reasoning": True}}})
    assert saved["gateway_model_routes"]["r"] == {"pool": "workbuddy", "context_length": 128000, "reasoning": True}
    again = gw.update({"gateway_model_routes": saved["gateway_model_routes"]})   # 导出再导入：幂等
    assert again["gateway_model_routes"]["r"] == {"pool": "workbuddy", "context_length": 128000, "reasoning": True}
    assert gw.route_caps("r") == {"context_length": 128000, "reasoning": True}
    # caps 声明串与平铺同时存在时以 caps 为准（面板保存走 caps）
    both = gw.update({"gateway_model_routes": {"r": {"pool": "workbuddy", "context_length": 999, "caps": "ctx=64k"}}})
    assert both["gateway_model_routes"]["r"]["context_length"] == 64000
