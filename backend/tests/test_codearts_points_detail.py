"""口径配套：CodeArts 平台积分详情回落（service 层 + /points 端点接入）。

CodeArts 适配器无 points_detail 重写，积分中心此前只显示本地流水。
新增 credit_service.codearts_points_detail()，经 balance() 读平台真实余额与
当日到期明细（points/total/used/expiring/expire_at），并在 /points 端点接入。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import config, db, security  # noqa: E402
from app.adapters.base import AdapterResult  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402
from app.services import channel_service, credit_service  # noqa: E402


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def _add_codearts(alias="CA"):
    return db.insert("accounts", {"platform": "codearts", "alias": alias, "status": "active",
                                 "credential_ref": security.encrypt(json.dumps(
                                     {"ak": "AK", "sk": "SK"})),
                                 "created_at": db.now()})


class _FakeBalanceAdapter:
    channel = "http"
    platform_key = "codearts"
    platform_name = "CodeArts"
    capabilities = ("probe", "checkin", "balance")

    def __init__(self, result):
        self._result = result

    def balance(self):
        return self._result


def _ok_balance(points=4462, total=13600, used=9137, expiring=50, expire_at="2026-12-26"):
    return AdapterResult(result="ok", points_before=points, points_after=points,
                         message="余额查询成功",
                         detail={"points": points, "total": total, "used": used,
                                 "expiring": expiring, "expire_at": expire_at})


def test_codearts_points_detail_returns_platform_balance_and_expiry(monkeypatch):
    aid = _add_codearts()
    monkeypatch.setattr(channel_service, "http_adapter",
                        lambda row, dry_run=False, transport=None: _FakeBalanceAdapter(_ok_balance()))
    out = credit_service.codearts_points_detail(aid, days=30, limit=30)
    assert out["ok"] is True
    assert out["supported"] is True
    bal = out["balance"]
    assert bal["points"] == 4462
    assert bal["total"] == 13600
    assert bal["used"] == 9137
    assert bal["expiring"] == 50
    assert bal["expire_at"] == "2026-12-26"


def test_codearts_points_detail_reports_failure_cleanly(monkeypatch):
    aid = _add_codearts()
    fail = AdapterResult(result="no_session", session_valid=False, code="401",
                         message="AK/SK 鉴权失败")
    monkeypatch.setattr(channel_service, "http_adapter",
                        lambda row, dry_run=False, transport=None: _FakeBalanceAdapter(fail))
    out = credit_service.codearts_points_detail(aid)
    assert out["ok"] is False
    assert out["supported"] is True
    assert out["balance"] is None
    assert "鉴权失败" in out["error"]


def test_points_endpoint_routes_codearts_to_service(monkeypatch, client):
    aid = _add_codearts("端点号")
    monkeypatch.setattr(channel_service, "http_adapter",
                        lambda row, dry_run=False, transport=None: _FakeBalanceAdapter(_ok_balance()))
    resp = client.get(f"/api/accounts/{aid}/points?days=7")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["supported"] is True
    assert body["balance"]["points"] == 4462
    assert body["balance"]["expiring"] == 50
    assert body["balance"]["expire_at"] == "2026-12-26"
