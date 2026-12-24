"""F127 积分构成（逐包构成 + 套餐类型分类）测试。

适配器 package_detail 的解析在 test_growth_center.py；这里覆盖服务层 / API / 分类 / 缓存。全部本地回放。
"""
import json
import os
from datetime import timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import credit_composition

WB_CRED = {"accessToken": "at-1", "refreshToken": "rt-1", "uid": "u-1", "domain": "www.workbuddy.cn"}


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    credit_composition.clear_cache()
    yield
    credit_composition.clear_cache()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        credit_composition.clear_cache()
        yield c


def add_account(alias="WB 号", platform="workbuddy", status="active", cred=None):
    data = cred if cred is not None else (WB_CRED if platform == "workbuddy" else {"points": 10, "signin_points": 1, "mock": True})
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": status,
                                  "credential_ref": security.encrypt(json.dumps(data)), "created_at": db.now()})


# ---------------------------------------------------------------- 套餐分类
def test_classify_plan_matches_reference_semantics():
    assert classify_names(["Buddy AI个人国内运营裂变包"]) == ("activity", "全部为活动/赠送包")
    assert classify_names(["CodeBuddy 个人体验版", "Buddy AI个人国内运营裂变包"])[0] == "trial"
    assert classify_names(["Free Plan"])[0] == "free"
    assert classify_names(["专业版订阅包", "裂变包"])[0] == "standard"      # 强信号先判
    assert classify_names(["奇怪名字的包"]) == ("unknown", "")             # 判不出来不猜
    assert classify_names([]) == ("unknown", "")
    assert classify_names(["拉新权益包", "新人赠送包"])[0] == "activity"
    # 有一个不是活动包就不敢下结论
    assert classify_names(["拉新权益包", "奇怪名字的包"]) == ("unknown", "")


def classify_names(names):
    return credit_composition.classify_plan(names)


# ---------------------------------------------------------------- 服务层
class FakeAdapter:
    def __init__(self, data, calls=None):
        self.data, self.calls = data, calls

    def package_detail(self):
        if self.calls is not None:
            self.calls.append(1)
        return self.data


def _packages_payload():
    from datetime import date
    today = config.today()
    d3 = (today + timedelta(days=3)).isoformat()
    d20 = (today + timedelta(days=20)).isoformat()
    return {"ok": True, "remain": 640.0, "size": 700.0, "active_count": 3, "packages_total": 4,
            "is_subscribed": False, "fetched_at": "2026-12-23T03:40:00",
            "packages": [
                {"name": "Buddy AI个人国内运营裂变包", "package_code": "C1", "remain": 62.0, "used": 38.0,
                 "size": 100.0, "unit": "credits", "cycle": True, "end_date": d3, "status": "active"},
                {"name": "Buddy AI个人国内运营裂变包", "package_code": "C2", "remain": 78.0, "used": 22.0,
                 "size": 100.0, "unit": "credits", "cycle": True, "end_date": d20, "status": "active"},
                {"name": "CodeBuddy 个人体验版", "package_code": "T1", "remain": 500.0, "used": 0.0,
                 "size": 500.0, "unit": "credits", "cycle": True, "end_date": "", "status": "active"},
                {"name": "Buddy AI个人国内运营裂变包", "package_code": "C3", "remain": 0.0, "used": 9.0,
                 "size": 9.0, "unit": "credits", "cycle": True, "end_date": d3, "status": "exhausted"},
            ]}


def test_overview_aggregates_groups_plan_and_expiries(monkeypatch):
    acc = add_account("WB 甲")
    add_account("停用号", status="disabled")
    add_account("演示号", platform="doubao")
    calls = []
    monkeypatch.setattr(credit_composition.channel_service, "http_adapter",
                        lambda row, **kw: FakeAdapter(_packages_payload(), calls))
    data = credit_composition.overview()
    assert [a["account_id"] for a in data["accounts"]] == [acc]      # 停用 / 演示号不出现
    item = data["accounts"][0]
    assert item["ok"] is True and item["supported"] is True
    assert item["plan"] == "trial" and item["plan_label"] == "体验版" and item["plan_evidence"] == "体验版"
    assert item["remain"] == 640.0 and item["size"] == 700.0 and item["active_count"] == 3
    groups = item["groups"]
    assert [g["name"] for g in groups] == ["CodeBuddy 个人体验版", "Buddy AI个人国内运营裂变包"]
    assert groups[1]["remain"] == 140.0 and groups[1]["count"] == 2 and groups[1]["next_expire"] == _packages_payload()["packages"][0]["end_date"]
    assert item["expiring_7d"] == 62.0 and item["expiring_30d"] == 140.0
    # 缓存：60 秒内不再请求上游；refresh=True 重查
    credit_composition.overview()
    assert len(calls) == 1
    credit_composition.overview(refresh=True)
    assert len(calls) == 2


def test_overview_keeps_other_accounts_when_one_fails(monkeypatch):
    good, bad = add_account("好号"), add_account("坏号")

    def factory(row, **kw):
        if int(row["id"]) == bad:
            return FakeAdapter({"ok": False, "code": "401", "error": "HTTP 401"})
        return FakeAdapter(_packages_payload())

    monkeypatch.setattr(credit_composition.channel_service, "http_adapter", factory)
    data = credit_composition.overview()
    items = {a["account_id"]: a for a in data["accounts"]}
    assert items[good]["ok"] is True
    assert items[bad]["ok"] is False and items[bad]["supported"] is True and "401" in items[bad]["error"]


def test_overview_skips_adapters_without_package_detail(monkeypatch):
    row_id = add_account("无接口号", platform="doubao", cred={"points": 1, "mock": False, "accessToken": "x"})
    monkeypatch.setattr(credit_composition.channel_service, "http_adapter", lambda row, **kw: object())
    data = credit_composition.overview()
    assert data["accounts"] == []                        # 没实现逐包接口的平台不出现在积分构成卡里
    row = db.one("SELECT * FROM accounts WHERE id = ?", (row_id,))
    direct = credit_composition._fetch(row, object())
    assert direct["supported"] is False and "没有逐包积分构成接口" in direct["error"]


def test_composition_api(client, monkeypatch):
    acc = add_account("WB 甲")
    calls = []
    monkeypatch.setattr(credit_composition.channel_service, "http_adapter",
                        lambda row, **kw: FakeAdapter(_packages_payload(), calls))
    out = client.get("/api/credits/composition").json()
    assert out["accounts"][0]["account_id"] == acc and out["accounts"][0]["plan"] == "trial"
    assert "cache_seconds" in out and "只读" in out["note"]
    client.get("/api/credits/composition")
    assert len(calls) == 1
    client.get("/api/credits/composition?refresh=1")
    assert len(calls) == 2
    assert client.get("/api/credits/composition?platform=doubao").json()["accounts"] == []


# ---------------------------------------------------------------- 逐包到期同步（WorkBuddy 平台奖励积分）
def _reward_payload():
    from datetime import timedelta
    from app import config
    now = config.now()
    soon = (now + timedelta(hours=5)).replace(microsecond=0)
    later = (now + timedelta(days=2)).replace(microsecond=0)
    return {"ok": True, "remain": 119.0, "size": 119.0, "active_count": 3, "packages_total": 3,
            "packages": [
                {"name": "Buddy AI个人国内运营裂变包", "package_code": "C1", "deal_name": "D1",
                 "remain": 100.0, "used": 0.0, "size": 100.0, "unit": "credits", "cycle": True,
                 "end_time": soon.strftime("%Y-%m-%d %H:%M:%S"), "end_date": soon.strftime("%Y-%m-%d"),
                 "source": "Buddy 加油站签到", "status": "active"},
                {"name": "Buddy AI个人国内运营裂变包", "package_code": "C2", "deal_name": "D2",
                 "remain": 9.0, "used": 0.0, "size": 9.0, "unit": "credits", "cycle": True,
                 "end_time": later.strftime("%Y-%m-%d %H:%M:%S"), "end_date": later.strftime("%Y-%m-%d"),
                 "source": "成长计划奖励", "status": "active"},
                {"name": "Buddy AI个人国内运营裂变包", "package_code": "C3", "deal_name": "D3",
                 "remain": 10.0, "used": 0.0, "size": 10.0, "unit": "credits", "cycle": True,
                 "end_time": "", "end_date": "", "source": "成长计划奖励", "status": "active"},
            ]}


def test_overview_syncs_precise_reward_expiries_into_point_expiries(monkeypatch):
    from app.services import credit_service
    acc = add_account("WB 奖励号")
    monkeypatch.setattr(credit_composition.channel_service, "http_adapter",
                        lambda row, **kw: FakeAdapter(_reward_payload()))
    data = credit_composition.overview()
    item = data["accounts"][0]
    assert [s["label"] for s in item["sources"]] == ["Buddy 加油站签到", "成长计划奖励"]
    rows = db.all("SELECT * FROM point_expiries WHERE account_id = ? ORDER BY expire_at", (acc,))
    assert [(r["points"], r["label"], r["source"], r["ref_id"]) for r in rows] == [
        (100, "Buddy 加油站签到", "reported", "wbpkg:D1"),
        (9, "成长计划奖励", "reported", "wbpkg:D2")]               # 没带精确 end_time 的包不同步
    assert len(rows[0]["expire_at"]) == 19 and rows[0]["expire_at"][10] == " "
    # 再同步一次：原地更新不重复，包用完后对应条目删掉
    updated = [{"name": "Buddy AI个人国内运营裂变包", "package_code": "C1", "deal_name": "D1", "remain": 60.0,
                "end_time": "2027-01-05 10:00:00", "source": "Buddy 加油站签到", "status": "active"}]
    res = credit_service.sync_package_expiries(acc, updated)
    assert (res["synced"], res["updated"], res["inserted"], res["removed"]) == (1, 1, 0, 1)
    rows = db.all("SELECT * FROM point_expiries WHERE account_id = ?", (acc,))
    assert [(r["points"], r["expire_at"], r["label"]) for r in rows] == [
        (60, "2027-01-05 10:00:00", "Buddy 加油站签到")]
    # 其它来源（rule / 其它平台 reported 的 pkg:）不受影响
    other = db.insert("point_expiries", {"account_id": acc, "points": 5, "expire_at": "2027-02-01",
                                         "notified_flags": "{}", "status": "pending", "source": "rule",
                                         "ref_id": f"rule:{acc}:2027-02-01"})
    credit_service.sync_package_expiries(acc, [])
    left = db.all("SELECT id, ref_id FROM point_expiries WHERE account_id = ?", (acc,))
    assert [(r["id"], r["ref_id"]) for r in left] == [(other, f"rule:{acc}:2027-02-01")]


def test_expiry_sync_api_syncs_workbuddy_rewards(client, monkeypatch):
    from app.services import channel_service
    acc = add_account("WB 奖励号")
    monkeypatch.setattr(channel_service, "http_adapter",
                        lambda row, **kw: FakeAdapter(_reward_payload()))
    out = client.post("/api/credits/expiry-sync").json()
    assert out["ok"] is True and out["synced"] == 2 and out["ok_accounts"] == 1
    assert out["accounts"][0]["account_id"] == acc and out["accounts"][0]["ok"] is True
    board = client.get("/api/credits/expiry-board").json()
    mine = [x for x in board["items"] if x["account_id"] == acc]
    assert {x["label"] for x in mine} == {"Buddy 加油站签到", "成长计划奖励"}
    assert all(x["precise"] is True and x["bucket"] in ("today", "d3") for x in mine)
    assert all(" " in x["expire_at"] and len(x["expire_at"]) == 19 for x in mine)
    assert board["buckets"]["within_3d"]["points"] >= 109 and board["buckets"]["within_24h"]["points"] >= 100
