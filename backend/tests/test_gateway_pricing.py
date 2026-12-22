"""P0-1 网关成本核算：价格目录合并/覆盖、费用口径、用量派生成本、trace 诊断与接口。"""
import os
from datetime import timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.gateway import keys, pool, pricing, usage
from app.main import app


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    init_db()
    reset_data()
    pool._reset()
    monkeypatch.setattr(pricing, "override_path", lambda: tmp_path / "gateway_pricing.json")
    yield
    reset_data()
    pool._reset()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        pool._reset()
        yield c


def entry(model="claude-sonnet-4-5", pool_name="workbuddy", input_tokens=0, output_tokens=0,
          cached_tokens=0, account_id=None, key_id=None, status="ok", code="", error="",
          trace_id="", ts=None):
    usage.record(pool_name, model, account_id, key_id, "openai", False, status, code=code, error=error,
                 usage={"input": input_tokens, "output": output_tokens, "cached": cached_tokens},
                 trace_id=trace_id)
    row = db.one("SELECT id FROM gateway_usage ORDER BY id DESC LIMIT 1")
    if ts:
        db.execute("UPDATE gateway_usage SET ts = ? WHERE id = ?", (ts, row["id"]))
    return int(row["id"])


def test_builtin_catalog_has_metadata_and_models():
    cat = pricing.catalog()
    assert cat["currency"] == "USD" and cat["unit_tokens"] == 1_000_000
    assert cat["builtin_count"] >= 10 and "claude-sonnet-4-5" in cat["prices"]
    assert cat["override_count"] == 0 and cat["override_models"] == []
    assert pricing.currency() == "USD"


def test_lookup_exact_prefix_case_and_wildcard(tmp_path):
    name, one = pricing.lookup("claude-sonnet-4-5")
    assert name == "claude-sonnet-4-5" and one["input"] == 3
    # 网关模型名可以带池前缀：workbuddy/claude-sonnet-4-5 也认
    assert pricing.lookup("workbuddy/claude-sonnet-4-5")[0] == "claude-sonnet-4-5"
    assert pricing.lookup("Claude-Sonnet-4-5")[0] == "claude-sonnet-4-5"
    assert pricing.lookup("no-such-model") == (None, None)
    pricing.save_overrides({"prices": {"my-*": {"input": 1, "output": 2}}})
    assert pricing.lookup("my-custom-model")[0] == "my-*"
    assert pricing.lookup("workbuddy/my-custom-model")[0] == "my-*"


def test_cost_formula_with_cache_and_unknown_model():
    assert pricing.cost("claude-sonnet-4-5", 1_000_000, 0) == {"cost": 3.0, "priced": True}
    one = pricing.cost("claude-sonnet-4-5", input_tokens=1_000_000, output_tokens=200_000, cached_tokens=400_000)
    assert one == {"cost": 4.92, "priced": True}
    # 缓存命中数超过输入数时按输入数封顶；没写 cached 的模型按 input 价算缓存
    over = pricing.cost("my-flat", 100_000, 0, 999_999, table={"my-flat": {"input": 10, "output": 20}})
    assert over == {"cost": 1.0, "priced": True}
    assert pricing.cost("no-such-model", 1_000_000, 1_000_000) == {"cost": 0.0, "priced": False}
    # 推理 tokens 是预留字段：单独传入时才计费
    assert pricing.cost("claude-sonnet-4-5", 0, 0, 0, reasoning_tokens=1_000_000)["cost"] == 15.0


def test_overrides_priority_and_validation(tmp_path):
    saved = pricing.save_overrides({"prices": {"claude-sonnet-4-5": {"input": 1, "output": 2},
                                             "local-model": {"input": 0, "output": 0}}})
    assert saved["override_count"] == 2 and "local-model" in saved["override_models"]
    # 覆盖项优先于内置
    assert pricing.cost("claude-sonnet-4-5", 1_000_000, 1_000_000)["cost"] == 3.0
    assert (tmp_path / "gateway_pricing.json").exists()
    saved = pricing.save_overrides({})                       # 传空对象 = 清空覆盖
    assert saved["override_count"] == 0
    assert pricing.cost("claude-sonnet-4-5", 1_000_000, 0)["cost"] == 3.0
    for bad in ({"prices": {"": {"input": 1}}}, {"prices": {"m": {"input": True}}},
                {"prices": {"m": {"input": -1}}}, {"prices": {"m": {"input": "3"}}},
                {"prices": {"m": {}}}, {"prices": {"m": 3}}, {"prices": []}):
        with pytest.raises(ValueError):
            pricing.save_overrides(bad)


def test_broken_override_file_is_ignored(tmp_path):
    (tmp_path / "gateway_pricing.json").write_text("{not json", "utf-8")
    assert pricing.overrides() == {} and pricing.catalog()["override_count"] == 0
    (tmp_path / "gateway_pricing.json").write_text('{"prices": {"bad": {"input": -5}, "good": {"output": 2}}}', "utf-8")
    over = pricing.overrides()
    assert over == {"good": {"output": 2.0}}                # 坏条目跳过，好的照用


def test_usage_totals_by_and_daily_derive_cost():
    entry("claude-sonnet-4-5", "workbuddy", 1_000_000, 100_000, 200_000)
    entry("unpriced-model", "workbuddy", 50, 10)
    totals = usage.totals(7)
    assert totals["cost"] == 3.96 and totals["unpriced_calls"] == 1
    by_model = {r["name"]: r for r in usage.by(7, "model")}
    assert by_model["claude-sonnet-4-5"]["cost"] == 3.96 and by_model["claude-sonnet-4-5"]["unpriced_calls"] == 0
    assert by_model["unpriced-model"]["cost"] == 0.0 and by_model["unpriced-model"]["unpriced_calls"] == 1
    by_pool = usage.by(7, "pool")[0]
    assert by_pool["cost"] == 3.96 and by_pool["unpriced_calls"] == 1
    for dimension in ("account", "key", "day"):
        rows = usage.by(7, dimension)
        assert any(r["cost"] == 3.96 for r in rows), dimension
    day = usage.daily(7)[0]
    assert day["cost"] == 3.96 and day["unpriced_calls"] == 1
    # 时间窗外的不计入
    old = (config.today() - timedelta(days=10)).isoformat() + "T10:00:00.000000"
    entry("claude-sonnet-4-5", input_tokens=1_000_000, ts=old)
    assert usage.totals(7)["cost"] == 3.96 and usage.by(7, "day")[0]["cost"] == 3.96
    assert usage.totals(30)["cost"] == 6.96


def test_log_item_cost_and_trace_filter():
    key_id, _secret = keys.generate("本机", "sub")
    a = db.insert("accounts", {"platform": "workbuddy", "alias": "号", "status": "active",
                              "credential_ref": "", "created_at": db.now()})
    entry("claude-sonnet-4-5", input_tokens=1_000_000, account_id=a, key_id=key_id, trace_id="abcd1234")
    entry("unpriced-model", status="failed", code="429", error="rate limited", trace_id="ffff0000")
    item = usage.logs()["items"][0]
    assert item["cost"] == 0.0 and item["priced"] is False and item["trace"] == "ffff0000"
    ok = usage.logs(status="ok")["items"][0]
    assert ok["cost"] == 3.0 and ok["priced"] is True and ok["trace"] == "abcd1234"
    # 失败诊断：按 Key / 账号 / trace 过滤
    assert usage.logs(status="failed", trace="ffff0000")["total"] == 1
    assert usage.logs(trace="abcd1234")["total"] == 1
    assert usage.logs(key_id=key_id, account_id=a)["total"] == 1
    assert usage.logs(q="abcd1234")["total"] == 1                # 关键字也能搜 trace
    assert usage.logs(trace="not-there")["total"] == 0


def test_usage_api_reports_currency_and_cost(client):
    entry("claude-sonnet-4-5", input_tokens=1_000_000)
    data = client.get("/api/gateway/usage?days=7").json()
    assert data["currency"] == "USD"
    assert data["totals"]["cost"] == 3.0 and data["totals"]["unpriced_calls"] == 0
    assert data["by_model"][0]["cost"] == 3.0 and data["daily"][0]["cost"] == 3.0
    assert data["recent"][0]["cost"] == 3.0 and data["recent"][0]["trace"] == ""


def test_pricing_api_get_and_put(client):
    data = client.get("/api/gateway/pricing").json()
    assert data["currency"] == "USD" and "claude-sonnet-4-5" in data["prices"]
    out = client.put("/api/gateway/pricing", json={"prices": {"demo-model": {"input": 2, "output": 4}}})
    assert out.status_code == 200 and out.json()["override_count"] == 1
    assert client.get("/api/gateway/pricing").json()["prices"]["demo-model"]["input"] == 2
    assert client.put("/api/gateway/pricing", json={"prices": {"demo": {"input": -1}}}).status_code == 422
    assert client.put("/api/gateway/pricing", json={"prices": {"": {"input": 1}}}).status_code == 422
    assert client.put("/api/gateway/pricing", json={"prices": []}).status_code == 422
    assert client.put("/api/gateway/pricing", json={"prices": {}}).json()["override_count"] == 0


def test_requests_api_filters_by_trace(client):
    a = db.insert("accounts", {"platform": "workbuddy", "alias": "甲", "status": "active",
                              "credential_ref": "", "created_at": db.now()})
    key_id, _secret = keys.generate("诊断 Key", "sub")
    entry("m1", account_id=a, key_id=key_id, trace_id="aaaa1111")
    entry("m2", status="failed", code="502", error="upstream boom", trace_id="bbbb2222")
    r = client.get("/api/gateway/requests?status=failed&trace=bbbb2222")
    assert r.status_code == 200 and r.json()["total"] == 1
    item = r.json()["items"][0]
    assert item["trace"] == "bbbb2222" and item["code"] == "502" and item["error"] == "upstream boom"
    assert client.get(f"/api/gateway/requests?key_id={key_id}&account_id={a}").json()["total"] == 1
    assert client.get("/api/gateway/requests?trace=aaaa1111").json()["total"] == 1
    # CSV 导出同样按 trace 过滤
    csv = client.get("/api/gateway/requests.csv?trace=bbbb2222")
    assert csv.status_code == 200 and "m2" in csv.text and "m1" not in csv.text


def test_gateway_base_url_uses_request_host_when_listen_port_unset(monkeypatch):
    """run.py 直接起 uvicorn 时 LISTEN_PORT 是 0：面板与客户端接入要退回请求的 Host 头（127.0.0.1:端口）。"""
    monkeypatch.setattr(config, "LISTEN_PORT", 0)
    with TestClient(app, base_url="http://127.0.0.1:8137") as c:
        reset_data()
        pool._reset()
        assert c.get("/api/gateway").json()["base_url"] == "http://127.0.0.1:8137/gateway"
        assert c.get("/api/gateway/clients").json()["base_url"] == "http://127.0.0.1:8137/gateway"


def test_trace_column_is_in_schema_and_migration():
    columns = {r["name"] for r in db.all("PRAGMA table_info(gateway_usage)")}
    assert "trace_id" in columns
    assert any(t == "gateway_usage" and c == "trace_id" for t, c, _ddl in db._MIGRATIONS)
    assert "gateway_usage.trace_id" not in db.pending_columns()
