"""列表接口分页回归（2026-12-25）：/api/checkins 与 /api/credits/ledger 支持 limit/offset。"""
import json
import os
from datetime import date, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import db  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def _account(alias):
    return db.insert("accounts", {"platform": "doubao", "alias": alias, "status": "active",
                                  "credential_ref": "", "created_at": db.now()})


def _checkin(aid, gained, checkin_date="2026-12-25"):
    db.insert("checkin_records", {
        "account_id": aid, "checkin_date": checkin_date, "result": "ok", "gained_points": gained,
        "points_before": 0, "points_after": gained, "streak_days": 1, "detail_json": "{}",
        "started_at": checkin_date + "T08:00:00", "finished_at": checkin_date + "T08:01:00",
        "attempts": 1, "code": "", "channel": "http"})


def _ledger(aid, change):
    db.insert("point_ledgers", {"account_id": aid, "ts": "2026-12-25T10:00:00", "change": change,
                                "balance_after": change, "reason": "signin"})


def test_checkins_supports_limit_offset_and_filters(client):
    a = _account("分页甲")
    b = _account("分页乙")
    base_day = date(2026, 12, 25)
    for i in range(1, 506):
        _checkin(a, i, (base_day - timedelta(days=505 - i)).isoformat())
    _checkin(b, 88, "2026-12-25")
    _checkin(b, 77, "2026-12-24")

    default = client.get("/api/checkins").json()
    assert len(default) == 500                                   # 默认仍为最近 500 条
    assert default[0]["gained_points"] == 88                     # 同日期按 id 倒序，乙账号最后插入的在前
    first = client.get("/api/checkins", params={"limit": 5}).json()
    assert [x["gained_points"] for x in first] == [88, 505, 77, 504, 503]
    page = client.get("/api/checkins", params={"limit": 4, "offset": 4}).json()
    assert [x["gained_points"] for x in page] == [503, 502, 501, 500]
    by_account = client.get("/api/checkins", params={"account_id": b, "limit": 1}).json()
    assert [x["gained_points"] for x in by_account] == [88]
    by_date = client.get("/api/checkins", params={"date": "2026-12-24", "limit": 10}).json()
    assert [x["gained_points"] for x in by_date] == [77, 504]
    clamped = client.get("/api/checkins", params={"limit": 99999})
    assert clamped.status_code == 200 and len(clamped.json()) == 500
    for bad in ({"limit": "abc"}, {"offset": "abc"}, {"limit": 0}, {"limit": -1}, {"offset": -1}):
        r = client.get("/api/checkins", params=bad)
        assert r.status_code == 422, (bad, r.status_code, r.text[:120])


def test_credits_ledger_supports_limit_offset_and_filters(client):
    a = _account("流水分页甲")
    b = _account("流水分页乙")
    for i in range(1, 506):
        _ledger(a, i)
    _ledger(b, 77)
    _ledger(b, 88)

    default = client.get("/api/credits/ledger").json()
    assert len(default) == 500                                   # 默认仍为最近 500 条
    assert default[0]["change"] == 88
    first = client.get("/api/credits/ledger", params={"limit": 4}).json()
    assert [x["change"] for x in first] == [88, 77, 505, 504]
    page = client.get("/api/credits/ledger", params={"limit": 3, "offset": 4}).json()
    assert [x["change"] for x in page] == [503, 502, 501]
    by_account = client.get("/api/credits/ledger", params={"account_id": b, "limit": 10}).json()
    assert [x["change"] for x in by_account] == [88, 77]
    clamped = client.get("/api/credits/ledger", params={"limit": 99999})
    assert clamped.status_code == 200 and len(clamped.json()) == 500
    for bad in ({"limit": "abc"}, {"offset": "abc"}, {"limit": 0}, {"limit": -1}, {"offset": -1}):
        r = client.get("/api/credits/ledger", params=bad)
        assert r.status_code == 422, (bad, r.status_code, r.text[:120])
