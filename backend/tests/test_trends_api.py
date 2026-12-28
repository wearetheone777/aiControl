"""30 天趋势接口（GET /api/trends）：余额 / 签到成功率 / 到期积分三条线。

口径是本批的重点，也是这些用例盯的东西：
  · 未知 → value=null + known=false，绝不写 0（没数据的日期在图上是断开，不是 0 线）；
  · 成功率分母 0 → null（当天没有可判定的签到），无活动不进分母；
  · 窗口 7 / 14 / 30 天参数正确，超上限截断并在 notes 里说明；
  · 余额按账号（group_by=account）、成功率按平台（group_by=platform）都能分。
反向验证：把「没有任何快照的日子 → null」改回 0，② 必须变红（见文件末尾的说明）。
"""
import json
import os
from datetime import date, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import config, db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def day(offset):
    """offset 为正是过去第几天（0 = 今天）。"""
    return (config.today() - timedelta(days=offset)).isoformat()


def add(platform="trae", alias="小A", status="active", cred=None):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": status,
                                  "created_at": db.now(),
                                  "credential_ref": security.encrypt(json.dumps(cred or {"token": f"t-{alias}"}))})


def snap(account_id, offset, balance, source="reported"):
    return db.insert("balance_snapshots", {"account_id": account_id, "day": day(offset), "balance": balance,
                                           "source": source, "ts": db.now()})


def checkin(account_id, offset, result, code="", attempts=1, gained=0, detail=None):
    return db.insert("checkin_records", {"account_id": account_id, "checkin_date": day(offset), "result": result,
                                         "gained_points": gained, "points_before": 0, "points_after": 0,
                                         "streak_days": 0, "detail_json": json.dumps(detail or {}),
                                         "started_at": db.now(), "finished_at": db.now(), "attempts": attempts,
                                         "code": code, "channel": "http"})


def expiry(account_id, points, offset, status="pending"):
    return db.insert("point_expiries", {"account_id": account_id, "points": points, "expire_at": day(offset),
                                        "notified_flags": "{}", "status": status, "source": "reported"})


def trends(client, **params):
    query = "&".join(f"{k}={v}" for k, v in params.items() if v is not None)
    return client.get("/api/trends" + ("?" + query if query else ""))


def assert_dates_continuous(points, days):
    """① 点数与日期连续：最后一天是今天，往回逐日减一，不缺不漏。"""
    assert len(points) == days
    assert points[-1]["date"] == config.today().isoformat()
    for prev, cur in zip(points, points[1:]):
        assert (date.fromisoformat(cur["date"]) - date.fromisoformat(prev["date"])) == timedelta(days=1)


# ---------------------------------------------------------------- ①
@pytest.mark.parametrize("metric", ["balance", "checkin_rate", "expiry"])
def test_window_is_continuous_and_has_one_point_per_day(client, metric):
    acc = add()
    snap(acc, 0, 100)
    checkin(acc, 0, "ok", gained=10)
    expiry(acc, 50, 0)
    body = trends(client, days=30, metric=metric).json()
    assert (body["metric"], body["days"], body["days_requested"], body["days_clamped"]) == (metric, 30, 30, False)
    points = body["series"][0]["points"]
    assert_dates_continuous(points, 30)
    assert body["window"]["from"] == day(29) and body["window"]["to"] == day(0)


def test_all_three_metrics_have_unit_and_one_decimal_ratio(client):
    acc = add()
    snap(acc, 0, 100)
    checkin(acc, 0, "ok")
    assert trends(client, metric="balance").json()["unit"] == {"kind": "points", "suffix": "", "decimals": 0}
    assert trends(client, metric="expiry").json()["unit"] == {"kind": "points", "suffix": "", "decimals": 0}
    rate = trends(client, metric="checkin_rate").json()["unit"]
    assert rate == {"kind": "ratio", "suffix": "%", "decimals": 1}


# ---------------------------------------------------------------- ②
def test_days_without_snapshot_are_null_not_zero(client):
    """只有最近两天有快照：更早的日期必须 value=null / known=false，不是 0。"""
    acc = add()
    snap(acc, 1, 300)
    snap(acc, 0, 320)
    body = trends(client, days=30, metric="balance").json()
    points = body["series"][0]["points"]
    early = [p for p in points if p["date"] < day(1)]
    assert early and all(p["value"] is None and p["known"] is False for p in early)
    # 快照那天起就有值，且沿用（observed 只在那两天为真）
    assert points[-1]["value"] == 320 and points[-1]["known"] is True and points[-1]["observed"] is True
    assert points[-2]["value"] == 300 and points[-2]["observed"] is True
    # 第一张快照之前的那天（比 day(1) 还早）：未知，不是 0
    assert points[-3]["value"] is None and points[-3]["known"] is False
    assert body["coverage"] == {"days": 30, "known_days": 2, "unknown_days": 28}
    assert any("不画成 0" in note for note in body["notes"])


def test_balance_carries_forward_between_snapshots(client):
    """快照之间没有新数据：沿用上一次快照（known=true / observed=false），不是未知也不是 0。"""
    acc = add()
    snap(acc, 3, 300)
    snap(acc, 0, 320)
    points = trends(client, days=5, metric="balance").json()["series"][0]["points"]
    carried = points[-2]                      # day(1)：没有当天快照
    assert (carried["value"], carried["known"], carried["observed"]) == (300, True, False)
    assert (points[0]["value"], points[0]["known"]) == (None, False)     # day(4)：更早，未知


def test_balance_total_counts_only_known_accounts_and_flags_partial(client):
    """两个账号，只有一个有快照：合计只加已知的那个，并标 partial，不把未知账号当 0。"""
    a, b = add(alias="有快照"), add(alias="没快照")
    snap(a, 0, 500)
    body = trends(client, days=7, metric="balance").json()
    series = body["series"][0]
    last = series["points"][-1]
    assert (last["value"], last["accounts_known"], last["accounts_total"], last["partial"]) == (500, 1, 2, True)
    first = series["points"][0]                                  # 早于唯一一张快照：未知，不是 0
    assert (first["value"], first["known"]) == (None, False)


def test_no_accounts_means_unknown_not_zero(client):
    body = trends(client, days=7, metric="balance").json()
    assert body["empty"] is True
    assert all(p["value"] is None and p["known"] is False for p in body["series"][0]["points"])


# ---------------------------------------------------------------- ③
def test_success_rate_is_null_when_denominator_is_zero(client):
    ok_acc, bad_acc, idle_acc = add(alias="签成"), add(alias="失败"), add(alias="无活动")
    checkin(ok_acc, 1, "ok")
    checkin(bad_acc, 1, "failed", code="500")
    checkin(idle_acc, 0, "inactive")             # 无活动：不进分母
    body = trends(client, days=3, metric="checkin_rate").json()
    points = body["series"][0]["points"]
    assert (points[-1]["value"], points[-1]["known"], points[-1]["samples"]) == (None, False, 0)
    assert (points[-2]["value"], points[-2]["known"], points[-2]["samples"]) == (50.0, True, 2)
    assert points[-2]["signed"] == 1 and points[-2]["failed"] == 1
    # 分母 0 的日期既不是 0% 也不是 100%
    assert points[-1]["value"] is not 0


def test_success_rate_counts_already_and_retrying_in_denominator(client):
    a, b, other = add(alias="签成"), add(alias="已签"), add(alias="等补跑")
    checkin(a, 0, "ok")
    checkin(b, 0, "already")
    checkin(other, 0, "cooldown", code="cooldown")
    body = trends(client, days=1, metric="checkin_rate").json()
    point = body["series"][0]["points"][-1]
    assert (point["samples"], point["signed"], point["retrying"], point["value"]) == (3, 2, 1, 66.7)


# ---------------------------------------------------------------- ④
@pytest.mark.parametrize("days", [7, 14, 30])
def test_window_parameter_matches_days(client, days):
    acc = add()
    snap(acc, 0, 10)
    body = trends(client, days=days, metric="balance").json()
    assert (body["days"], len(body["series"][0]["points"]), body["window"]["days"]) == (days, days, days)
    assert body["windows"] == [7, 14, 30]
    assert body["window"]["from"] == day(days - 1)


def test_days_defaults_to_30_and_is_clamped(client):
    assert trends(client, metric="balance").json()["days"] == 30
    body = trends(client, days=500, metric="balance").json()
    assert (body["days"], body["days_requested"], body["days_clamped"]) == (90, 500, True)
    assert len(body["series"][0]["points"]) == 90
    assert any("上限 90 天" in note for note in body["notes"])


def test_bad_metric_and_group_are_422(client):
    assert trends(client, metric="nope").status_code == 422
    assert trends(client, group_by="team").status_code == 422
    assert trends(client, days="abc").status_code == 422


# ---------------------------------------------------------------- 分组
def test_balance_by_account(client):
    a, b = add(alias="甲"), add(alias="乙")
    snap(a, 0, 100)
    snap(b, 0, 40)
    body = trends(client, days=3, metric="balance", group_by="account").json()
    assert body["group_by"] == "account"
    assert [s["label"] for s in body["series"]] == ["甲", "乙"]            # 按最近值从多到少
    assert [s["points"][-1]["value"] for s in body["series"]] == [100, 40]
    assert all(s["points"][0]["known"] is False for s in body["series"])   # 早于第一张快照：未知


def test_checkin_rate_by_platform(client):
    wb, tr = add("workbuddy", "W1"), add("trae", "T1")
    checkin(wb, 0, "ok")
    checkin(tr, 0, "failed", code="500")
    body = trends(client, days=1, metric="checkin_rate", group_by="platform").json()
    by_key = {s["key"]: s for s in body["series"]}
    assert by_key["workbuddy"]["points"][-1]["value"] == 100.0
    assert by_key["trae"]["points"][-1]["value"] == 0.0                     # 真 0% 照实显示 0
    assert by_key["workbuddy"]["label"]


# ---------------------------------------------------------------- 到期
def test_expiry_sums_known_and_flags_unknown_amounts(client):
    acc = add()
    expiry(acc, 60, 2)
    expiry(acc, 40, 2)
    expiry(acc, 0, 2)                            # 占位 0 = 金额未知，不按 0 计
    body = trends(client, days=7, metric="expiry").json()
    point = body["series"][0]["points"][-3]      # day(2)
    assert (point["value"], point["known"], point["count"], point["unknown_count"], point["partial"]) \
        == (100, True, 3, 1, True)
    # 没有到期条目的日期是「真的 0 分到期」，不是未知
    assert (body["series"][0]["points"][-1]["value"], body["series"][0]["points"][-1]["known"]) == (0, True)


def test_expiry_without_any_records_is_unknown(client):
    add()
    body = trends(client, days=7, metric="expiry").json()
    assert body["empty"] is True
    assert all(p["value"] is None and p["known"] is False for p in body["series"][0]["points"])
    assert any("整段按未知" in note for note in body["notes"])


# ---------------------------------------------------------------- 口径一致性
def test_demo_and_trashed_accounts_are_left_out(client):
    real = add(alias="真号")
    demo = add("doubao", "演示号", cred={"points": 100, "signin_points": 10, "mock": True})
    gone = add(alias="已删", status="deleted")
    for acc in (real, demo, gone):
        snap(acc, 0, 500)
        checkin(acc, 0, "ok")
    body = trends(client, days=1, metric="balance").json()
    assert body["series"][0]["points"][-1]["value"] == 500
    assert body["series"][0]["points"][-1]["accounts_total"] == 1
    rate = trends(client, days=1, metric="checkin_rate").json()
    assert rate["series"][0]["points"][-1]["samples"] == 1
