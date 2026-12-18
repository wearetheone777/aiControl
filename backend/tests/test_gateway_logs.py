"""F52/F35 网关请求日志与 token 用量：筛选、分页、别名、速率、LIKE 转义与 API 校验。"""
import os
from datetime import timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.gateway import keys, pool, usage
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


def account(alias="号", platform="workbuddy"):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt('{"mock": true}'), "created_at": db.now()})


def entry(pool_name="workbuddy", model="wb-pro", account_id=None, key_id=None, status="ok",
          code="", error="", usage_payload=None, ms=1000, ttft_ms=200, protocol="openai",
          stream=True, ts=None):
    usage.record(pool_name, model, account_id, key_id, protocol, stream, status, code=code, error=error,
                 usage=usage_payload, ms=ms, ttft_ms=ttft_ms)
    row = db.one("SELECT id FROM gateway_usage ORDER BY id DESC LIMIT 1")
    if ts:
        db.execute("UPDATE gateway_usage SET ts = ? WHERE id = ?", (ts, row["id"]))
    return int(row["id"])


def test_token_speed_prefers_decode_time_and_falls_back():
    assert usage.token_speed(500, 2000, 500) == 333.3      # 500 tokens / 首字后的 1.5 s
    assert usage.token_speed(500, 1000) == 500.0           # 没有 TTFT 记录：按总耗时
    assert usage.token_speed(500, 1000, 1000) == 500.0     # TTFT 不小于总耗时（异常值）：退回总耗时
    assert usage.token_speed(0, 1000, 100) == 0.0
    assert usage.token_speed(100, 0) == 0.0


def test_logs_item_has_ttft_tokens_and_speed():
    a = account("速率")
    entry("workbuddy", "wb-pro", a, usage_payload={"input": 120, "output": 500, "cached": 30, "credits": 1.5},
          ms=2000, ttft_ms=500)
    item = usage.logs()["items"][0]
    assert item["ttft_ms"] == 500 and item["ms"] == 2000
    assert item["input_tokens"] == 120 and item["output_tokens"] == 500 and item["cached_tokens"] == 30
    assert item["tps"] == 333.3 and item["credits"] == 1.5
    assert item["stream"] is True and item["protocol"] == "openai"


def test_logs_enrich_account_and_key_labels():
    a = account("主力号")
    key_id, _secret = keys.generate("Claude Code", "sub")
    entry("workbuddy", "wb-pro", a, key_id)
    entry("workbuddy", "wb-pro", 9999, None, status="failed", code="500", error="boom")
    items = usage.logs()["items"]
    # 最新在前：不存在的账号回落 #ID，没记 Key 留空
    assert items[0]["account_id"] == 9999 and items[0]["account"] == "#9999" and items[0]["key"] == ""
    assert items[1]["account_id"] == a and items[1]["account"] == "主力号"
    assert items[1]["key_id"] == key_id and items[1]["key"] == "Claude Code"


def test_logs_filter_by_status_pool_model_account_key_and_days():
    a, b = account("甲"), account("乙", platform="trae")
    key_id, _secret = keys.generate("测试 Key", "sub")
    entry("workbuddy", "wb-pro", a, key_id, status="ok", usage_payload={"input": 10, "output": 20})
    entry("trae", "solo", b, None, status="failed", code="429", error="rate limited", ms=300, ttft_ms=0)
    entry("trae", "trae-pro", b, None, status="ok", protocol="anthropic", stream=False)

    assert usage.logs()["total"] == 3
    assert [x["code"] for x in usage.logs(status="failed")["items"]] == ["429"]
    assert usage.logs(status="ok")["total"] == 2
    assert usage.logs(pool="trae")["total"] == 2
    assert usage.logs(model="solo")["total"] == 1
    assert usage.logs(account_id=a)["total"] == 1
    assert usage.logs(key_id=key_id)["total"] == 1
    # 多个条件求交
    both = usage.logs(pool="trae", status="ok", model="trae-pro")
    assert both["total"] == 1 and both["items"][0]["protocol"] == "anthropic"
    assert both["items"][0]["stream"] is False
    assert usage.logs(pool="trae", status="failed", q="wb-pro")["total"] == 0


def test_logs_filters_by_time_window():
    old_ts = (config.today() - timedelta(days=10)).isoformat() + "T10:00:00.000000"
    entry("workbuddy", "旧请求", ts=old_ts)
    entry("workbuddy", "新请求")
    assert usage.logs()["total"] == 2                   # 不传 days：不限时间
    assert usage.logs(days=1)["total"] == 1
    assert usage.logs(days=7)["total"] == 1
    assert usage.logs(days=30)["total"] == 2
    assert usage.logs(days=30, q="旧")["total"] == 1


def test_logs_keyword_escapes_like_wildcards():
    entry("workbuddy", "wb-pro", status="failed", code="500", error="progress 100%_done")
    entry("workbuddy", "wb-pro", status="failed", code="502", error="progress 100x done")
    assert usage.logs(q="100%")["total"] == 1
    assert usage.logs(q="%_")["total"] == 1
    assert usage.logs(q="100x")["total"] == 1
    assert usage.logs(q="not-found")["total"] == 0
    # 关键字也匹配池名 / 模型名 / 错误码
    assert usage.logs(q="WB-PRO")["total"] == 2
    assert usage.logs(q="502")["total"] == 1


def test_logs_pagination_and_total():
    for i in range(5):
        entry(model=f"m-{i}")
    page1 = usage.logs(limit=2, offset=0)
    assert page1["total"] == 5 and page1["limit"] == 2 and page1["offset"] == 0
    assert [x["model"] for x in page1["items"]] == ["m-4", "m-3"]
    page2 = usage.logs(limit=2, offset=2)
    assert [x["model"] for x in page2["items"]] == ["m-2", "m-1"] and page2["total"] == 5
    page3 = usage.logs(limit=2, offset=4)
    assert [x["model"] for x in page3["items"]] == ["m-0"]
    beyond = usage.logs(limit=2, offset=99)
    assert beyond["items"] == [] and beyond["total"] == 5
    # limit 钳制在 1..200
    assert usage.logs(limit=999)["limit"] == 200
    assert usage.logs(limit=0)["limit"] == 50
    assert usage.logs(limit=-3)["limit"] == 1
    assert usage.logs(offset=-5)["offset"] == 0


def test_aggregates_carry_cached_tokens():
    a = account("聚合")
    entry("workbuddy", "wb-pro", a, usage_payload={"input": 100, "output": 50, "cached": 40})
    entry("workbuddy", "wb-pro", a, usage_payload={"input": 10, "output": 5, "cached": 5})
    assert usage.totals(7)["cached_tokens"] == 45
    pool_row = usage.by(7, "pool")[0]
    assert pool_row["cached_tokens"] == 45 and pool_row["input_tokens"] == 110 and pool_row["output_tokens"] == 55
    assert usage.by(7, "model")[0]["cached_tokens"] == 45
    assert usage.daily(7)[0]["cached_tokens"] == 45 and usage.daily(7)[0]["output_tokens"] == 55


def test_recent_keeps_shape_and_adds_labels():
    a = account("最近失败号")
    entry("workbuddy", "wb-pro", a, status="failed", code="429", error="slow down")
    failed = usage.recent(10, status="failed")
    assert len(failed) == 1 and failed[0]["account"] == "最近失败号"
    assert failed[0]["tps"] == 0 and failed[0]["code"] == "429"


def test_requests_endpoint_filters_paginates_and_validates(client):
    a, b = account("接口甲"), account("接口乙", platform="trae")
    entry("workbuddy", "wb-pro", a, status="ok", usage_payload={"input": 5, "output": 10}, ms=900, ttft_ms=100)
    entry("trae", "solo", b, status="failed", code="429", error="rate limited", ms=300, ttft_ms=0)
    entry("trae", "trae-pro", b, status="ok", usage_payload={"input": 7, "output": 70}, ms=1500, ttft_ms=500)

    r = client.get("/api/gateway/requests")
    data = r.json()
    assert r.status_code == 200 and data["total"] == 3 and len(data["items"]) == 3
    # 最新在前 + 别名 + 速率
    assert data["items"][0]["model"] == "trae-pro" and data["items"][0]["account"] == "接口乙"
    assert data["items"][0]["tps"] == 70.0
    assert data["items"][1]["account"] == "接口乙" and data["items"][0]["key"] == ""

    failed = client.get("/api/gateway/requests?status=failed&pool=trae").json()
    assert failed["total"] == 1 and failed["items"][0]["code"] == "429"
    assert client.get("/api/gateway/requests?q=rate%20limited").json()["total"] == 1
    assert client.get(f"/api/gateway/requests?account_id={a}").json()["total"] == 1
    paged = client.get("/api/gateway/requests?limit=1&offset=1").json()
    assert paged["total"] == 3 and paged["offset"] == 1 and len(paged["items"]) == 1
    assert paged["items"][0]["model"] == "solo"
    assert client.get("/api/gateway/requests?days=1").json()["total"] == 3

    assert client.get("/api/gateway/requests?status=weird").status_code == 422
    assert client.get("/api/gateway/requests?account_id=abc").status_code == 422
    assert client.get("/api/gateway/requests?limit=abc").status_code == 422


def test_requests_csv_export_follows_filters_and_escapes(client):
    a, b = account("CSV甲"), account("CSV乙", platform="trae")
    entry("workbuddy", "wb-pro", a, status="ok", usage_payload={"input": 5, "output": 10}, ms=900, ttft_ms=100)
    entry("trae", "solo", b, status="failed", code="429", error="rate, \"limited\"", ms=300, ttft_ms=0)
    r = client.get("/api/gateway/requests.csv")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert r.headers["content-disposition"].startswith('attachment; filename="aicontrol-gateway-requests-')
    assert r.headers["content-disposition"].endswith('.csv"')
    text = r.text
    assert text.startswith("﻿")                      # UTF-8 BOM
    lines = text.lstrip("﻿").strip().splitlines()
    assert lines[0].split(",")[:4] == ["时间", "池", "模型", "账号"]
    assert len(lines) == 3                                # 表头 + 2 条，最新在前
    assert "失败" in lines[1] and "CSV乙" in lines[1]
    assert 'rate, ""limited""' in lines[1]               # 逗号 / 引号按 RFC 4180 转义
    assert "成功" in lines[2] and "CSV甲" in lines[2]

    failed = client.get("/api/gateway/requests.csv?status=failed&pool=trae")
    body = failed.text.lstrip("﻿").strip().splitlines()
    assert len(body) == 2 and "CSV甲" not in failed.text and "CSV乙" in body[1] and "失败" in body[1]
    assert client.get("/api/gateway/requests.csv?status=bogus").status_code == 422
    assert client.get("/api/gateway/requests.csv?q=limited").text.count("CSV乙") == 1
