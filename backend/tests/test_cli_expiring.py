"""CLI expiring 命令：列出即将过期的积分（口径同 /api/credits/expiries）。

全静态：直接往临时库写 point_expiries，不起服务、不联网。
"""
import json
import os
from datetime import date, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import cli, db, security
from app.db import init_db, reset_data


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


def account(alias="号A"):
    return db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(json.dumps({})),
                                  "created_at": db.now()})


def expiry(account_id, days, points, status="pending"):
    return db.insert("point_expiries", {
        "account_id": account_id, "points": points,
        "expire_at": (date.today() + timedelta(days=days)).isoformat(), "status": status})


def test_expiring_json_lists_pending_sorted_with_days_left(capsys):
    a = account("号A")
    expiry(a, 10, 50)
    expiry(a, 2, 120)
    expiry(a, 1, 9, status="expired")          # 已标记过期的不该出现
    rc = cli.main(["expiring", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert [x["points"] for x in out] == [120, 50]
    assert [x["days_left"] for x in out] == [2, 10]
    assert out[0]["alias"] == "号A" and out[0]["platform_name"]


def test_expiring_days_filter(capsys):
    a = account()
    expiry(a, 2, 120)
    expiry(a, 10, 50)
    rc = cli.main(["expiring", "--days", "3", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and [x["points"] for x in out] == [120]


def test_expiring_text_output_and_empty(capsys):
    rc = cli.main(["expiring"])
    assert rc == 0
    assert "没有即将过期的积分" in capsys.readouterr().out

    a = account("号B")
    expiry(a, 0, 30)
    rc = cli.main(["expiring"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "号B" in out and "30 积分" in out and "今天" in out
