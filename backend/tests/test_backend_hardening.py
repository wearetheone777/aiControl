"""后端健壮性加固批次（2026-12-25）：边界校验 / 账本一致性 / 导出安全 / 适配器健壮性。

覆盖五个独立条目：
1) POST /api/lottery 的 cost_points 边界校验（非数字 / 负数 / 布尔 → 422）；
2) checkin_service.run_lottery 负成本钳制（历史脏数据不得凭空铸积分）；
3) POST /api/accounts/import 的 account_id 非整数 → 422（原为 500）；
4) CSV 导出公式注入防护（危险起始字符中和，负数保持原样）；
5) 自定义模板 status 选择器健壮性（单个 int 不抛 TypeError，非法值在校验期被拒）。
全部使用临时数据目录，不碰真实 data/。
"""
import csv
import io
import json
import os

# 与其它测试模块一致：先把数据目录指到测试目录，再 import app，避免被别处按真实 data/ 缓存
os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.main import app
from app.services import checkin_service as cs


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


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def _mock_account(client, points=100):
    cred = json.dumps({"mock": True, "points": points, "signin_points": 10})
    r = client.post("/api/accounts", json={"platform": "doubao", "alias": "测试号", "credential_ref": cred})
    assert r.status_code == 200, r.text
    return r.json()["id"]


# ---------------------------------------------------------------- 条目 1：抽奖 cost_points 边界
def test_lottery_create_rejects_bad_cost_points(client):
    base = {"platform": "doubao", "name": "抽奖"}
    for bad in ("abc", -5, 1.5, True, [1]):
        r = client.post("/api/lottery", json={**base, "cost_points": bad})
        assert r.status_code == 422, f"cost_points={bad!r} 应 422，实际 {r.status_code}: {r.text}"
    ok = client.post("/api/lottery", json={**base, "cost_points": 10})
    assert ok.status_code == 200, ok.text
    assert ok.json()["cost_points"] == 10


# ---------------------------------------------------------------- 条目 2：run_lottery 负成本钳制
def test_run_lottery_negative_cost_does_not_mint(client):
    aid = _mock_account(client, points=100)
    # 先种一条余额 100 的流水，让 last_known_points 读到 100
    db.insert("point_ledgers", {"account_id": aid, "ts": db.now(), "change": 100, "balance_after": 100,
                                "reason": "signin", "ref_id": "seed", "note": ""})
    # 直接插一条负成本的抽奖活动（模拟历史/脏数据），奖品名不含数字 → 中奖积分为 0
    lid = db.insert("lotteries", {"platform": "doubao", "name": "负成本抽奖", "cost_points": -100,
                                  "enabled": 1, "prizes": json.dumps([{"name": "谢谢参与", "weight": 100}]),
                                  "created_at": db.now()})
    lottery = db.one("SELECT * FROM lotteries WHERE id = ?", (lid,))
    out = cs.run_lottery(aid, lottery)
    assert out["ok"] is True
    assert out["cost_points"] == 0        # 负成本被钳成 0
    assert out["points_after"] == 100     # 没有凭空 +100
    # 账本不能出现「白送」的进账
    last = db.one("SELECT change FROM point_ledgers WHERE account_id = ? ORDER BY id DESC LIMIT 1", (aid,))
    assert int(last["change"]) == 0


# ---------------------------------------------------------------- 条目 3：导入 account_id 边界
def test_account_import_rejects_non_integer_account_id(client):
    r = client.post("/api/accounts/import",
                    json={"platform": "trae", "source": "whatever", "account_id": "abc"})
    assert r.status_code == 422, f"非整数 account_id 应 422，实际 {r.status_code}: {r.text}"


# ---------------------------------------------------------------- 条目 4：CSV 公式注入防护
def test_csv_export_neutralizes_formula_injection(client):
    aid = _mock_account(client)
    db.insert("point_ledgers", {"account_id": aid, "ts": "2026-12-20 10:00:00", "change": -5,
                                "balance_after": 95, "reason": "=cmd|' /C calc'!A0",
                                "ref_id": "x", "note": "@SUM(1+1)"})
    text = client.get("/api/credits/ledger.csv").content.decode("utf-8")
    rows = list(csv.reader(io.StringIO(text[1:])))
    assert len(rows) == 2, rows
    # 列：0 时间 1 账号 2 平台 3 类型 4 变动 5 变动后 6 关联单号 7 说明
    reason, change, note = rows[1][3], rows[1][4], rows[1][7]
    assert reason.startswith("'=") and "cmd" in reason, reason
    assert note.startswith("'@") and "@SUM" in note, note
    assert change == "-5", change       # 负数（数字）不被转义


# ---------------------------------------------------------------- 条目 5：自定义模板 status 健壮性
def test_generic_status_selector_accepts_single_int():
    import httpx
    from app.adapters.generic import GenericAdapter, validate_template

    tmpl = {"base_url": "https://10.0.0.8",
            "steps": {"probe": {"method": "GET", "path": "/u", "points": "data.quota", "status": 200}}}
    problems = validate_template(tmpl)
    assert not any("status" in p for p in problems), problems

    def handler(request):
        return httpx.Response(200, json={"data": {"quota": 7}})

    adapter = GenericAdapter(credential=json.dumps({"token": "t"}), transport=handler,
                             template=tmpl, platform_key="newapi", platform_name="自建网关")
    res = adapter.probe()          # 修复前：status 是单个 int → TypeError
    assert res.result == "ok"
    assert res.points_after == 7


def test_validate_template_rejects_bad_status():
    from app.adapters.generic import validate_template

    tmpl = {"base_url": "https://10.0.0.8",
            "steps": {"probe": {"method": "GET", "path": "/u", "status": "abc"}}}
    problems = validate_template(tmpl)
    assert any("status" in p for p in problems), problems

    good = {"base_url": "https://10.0.0.8",
            "steps": {"probe": {"method": "GET", "path": "/u", "status": [200, "201"]}}}
    assert not any("status" in p for p in validate_template(good)), validate_template(good)
