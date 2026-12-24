"""F125 成长任务清单 / F126 旅行巡检（含 WorkBuddy 适配器只读接口）。

全部本地回放（Fake 假上游 + monkeypatch 适配器工厂），不联网、不碰真实账号库。
"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import Fake, jwt
from starlette.testclient import TestClient

from app import db, security
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.main import app
from app.services import growth_center, growth_policy, runner

NOW = time.time()
WB_CRED = {"accessToken": jwt(exp=int(NOW) + 10 * 86400), "refreshToken": "r1", "uid": "u1", "domain": "codebuddy.cn"}
TASKS_PATH = "/v2/activity/growth/tasks"
LEVEL_PATH = "/activity/growth/tasks"
BUDDY_INFO = "/v2/activity/growth/buddy/info"
TRAVEL_STATUS = "/v2/activity/growth/buddy/travel/status"


def wb_adapter(fake, **cred):
    return get_adapter("workbuddy", credential=json.dumps({**WB_CRED, **cred}), transport=fake)


def task(code, title="任务", status="not_accepted", cur=0, tgt=1, credit=100, **extra):
    row = {"task_code": code, "title": title, "accept_status": status, "reward_credit": credit,
           "progress": {"current": cur, "target": tgt}}
    row.update(extra)
    return row


def tasks_body(*items):
    return {"code": 0, "data": {"tasks": list(items)}}


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    growth_center.clear_cache()
    yield
    growth_center.clear_cache()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        growth_center.clear_cache()
        yield c


def add_account(alias="WB 号", platform="workbuddy", status="active"):
    cred = WB_CRED if platform == "workbuddy" else {"points": 100, "signin_points": 1, "mock": True}
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": status,
                                  "credential_ref": security.encrypt(json.dumps(cred)),
                                  "created_at": db.now()})


# ---------------------------------------------------------------- 适配器：任务清单
def test_growth_tasks_merges_default_mp_and_level_lists():
    fake = Fake({
        ("GET", TASKS_PATH): [
            (200, tasks_body(
                task("first_buddy", "领养第一只 Buddy", cur=1, tgt=1),
                task("chat_5", "对话 5 次", status="accepted", cur=2, tgt=5, credit=100),
                task("claimed_one", "已领", status="claimed"))),
            (200, tasks_body(
                task("first_buddy", "领养第一只 Buddy", cur=1, tgt=1),
                task("mp_only", "小程序专属", status="not_accepted", cur=0, tgt=1, credit=50))),
        ],
        ("GET", LEVEL_PATH): [(200, tasks_body(task("lvl_1", "等级任务", cur=3, tgt=3)))],
    })
    data = wb_adapter(fake).growth_tasks()
    assert data["ok"] is True
    codes = [t["code"] for t in data["tasks"]]
    assert codes == ["first_buddy", "chat_5", "claimed_one", "mp_only", "lvl_1"]      # 按 code 去重、保序
    by = {t["code"]: t for t in data["tasks"]}
    assert by["first_buddy"]["state"] == "claimable" and by["first_buddy"]["claimable"] is True
    assert by["chat_5"]["state"] == "in_progress" and by["chat_5"]["current"] == 2 and by["chat_5"]["target"] == 5
    assert by["claimed_one"]["state"] == "claimed"
    assert by["mp_only"]["source"] == "mp" and by["lvl_1"]["source"] == "level"
    assert by["chat_5"]["guidance"].startswith("需要在客户端")
    assert data["summary"] == {"total": 5, "claimable": 2, "to_accept": 1, "in_progress": 1, "claimed": 1, "locked": 0}


def test_growth_tasks_marks_to_accept_and_locked():
    fake = Fake({
        ("GET", TASKS_PATH): [(200, tasks_body(task("later", "待接任务", status="not_accepted", cur=0, tgt=2, credit=50),
                                                     task("locked_task", "未解锁", locked=True, cur=0, tgt=1)))],
        ("GET", LEVEL_PATH): [(404, "not found")],
    })
    data = wb_adapter(fake).growth_tasks()
    by = {t["code"]: t for t in data["tasks"]}
    assert by["later"]["state"] == "to_accept" and by["later"]["to_accept"] is True
    assert by["locked_task"]["state"] == "locked" and by["locked_task"]["guidance"].startswith("上游还没解锁")


def test_growth_tasks_reports_no_credential_cleanly():
    adapter = get_adapter("workbuddy", credential=json.dumps({"uid": "u1"}), transport=Fake({}))
    data = adapter.growth_tasks()
    assert data["ok"] is False and data["code"] == "no_credential" and data["tasks"] == []


# ---------------------------------------------------------------- 适配器：积分构成
def _pkg(name, code, remain, size, unit="credits", ms=0, expired="", cycle_end="", created=0, reason=""):
    return {"PackageName": name, "PackageCode": code, "CapacityUnit": unit,
            "CycleCapacitySize": size, "CycleCapacityRemain": remain, "CycleCapacityUsed": max(0, size - remain),
            "CapacitySize": size, "CapacityRemain": remain, "CapacityUsed": max(0, size - remain),
            "DeductionEndTime": ms, "ExpiredTime": expired, "CycleEndTime": cycle_end, "CreateTime": created,
            "DealName": f"deal-{code}",
            "AccountAttributes": [{"Key": "grantReason", "Value": reason, "Type": 0}]}


PACKAGES_BODY = {"code": 0, "msg": "OK", "data": {"Response": {"Data": {"Accounts": [
    _pkg("Buddy AI个人国内运营裂变包", "TCACA_code_007_a", 62, 100, ms=1798128653000, created=1795536654000,
         reason="Buddy 加油站签到"),
    _pkg("CodeBuddy 个人体验版", "TCACA_code_001_b", 500, 500, ms=2042659200000),
    _pkg("Buddy AI个人国内运营裂变包", "TCACA_code_007_c", 0, 9, expired="2026-12-22 20:49:01"),
    {"PackageName": "资源点包", "PackageCode": "RES_1", "CapacityUnit": "resources", "CapacitySize": 5,
     "CapacityRemain": 5},
]}}}}


def test_package_detail_parses_names_expiry_and_filters_units():
    fake = Fake({("POST", "/v2/billing/meter/get-user-resource"): [(200, PACKAGES_BODY)]})
    data = wb_adapter(fake).package_detail()
    assert data["ok"] is True and data["packages_total"] == 3 and data["active_count"] == 2
    assert data["remain"] == 562.0 and data["size"] == 609.0
    pk = data["packages"]
    assert all(p["unit"] in ("credits", "credit") for p in pk)          # 非积分单位被过滤
    active = [p for p in pk if p["remain"] > 0]
    names = {p["name"] for p in active}
    assert names == {"Buddy AI个人国内运营裂变包", "CodeBuddy 个人体验版"}
    trial = next(p for p in active if p["name"] == "CodeBuddy 个人体验版")
    assert trial["end_date"] == "2034-09-24" and trial["cycle"] is True and trial["end_estimated"] is False
    assert trial["created_at"] == ""                                      # CreateTime=0 不伪造 1970
    assert trial["source"] == "" and trial["deal_name"] == "deal-TCACA_code_001_b"
    reward = next(p for p in active if p["package_code"] == "TCACA_code_007_a")
    assert reward["source"] == "Buddy 加油站签到" and reward["deal_name"] == "deal-TCACA_code_007_a"
    assert reward["end_time"] == "2026-12-25 00:10:53"                         # 固定 +08:00，不随机器时区漂
    body = fake.requests[0][4]
    assert b'"ProductCode":"p_tcaca"' in body and b'"PageSize":100' in body


def test_package_detail_reports_gateway_rejection_without_inventing():
    fake = Fake({("POST", "/v2/billing/meter/get-user-resource"): [(401, "<html>401 Authorization Required</html>")],
                 ("POST", "/billing/meter/get-user-resource"): [(401, "<html>401 Authorization Required</html>")]})
    data = wb_adapter(fake).package_detail()
    assert data["ok"] is False and data["packages"] == [] and "401" in data["error"]


# ---------------------------------------------------------------- 适配器：旅行状态
def test_travel_info_states_and_intl():
    idle = {"code": 0, "data": {"buddy": {"id": 1, "name": "咪咪"}}}
    fake = Fake({("GET", BUDDY_INFO): [(200, idle)],
                 ("GET", TRAVEL_STATUS): [(200, {"code": 0, "data": {"state": "idle", "daily_limit_reached": False}})]})
    data = wb_adapter(fake).travel_info()
    assert data["ok"] is True and data["has_buddy"] is True and data["buddy_name"] == "咪咪"
    assert data["state"] == "idle" and data["state_text"] == "空闲，可派出"

    arrived = Fake({("GET", BUDDY_INFO): [(200, idle)],
                    ("GET", TRAVEL_STATUS): [(200, {"code": 0, "data": {
                        "state": "arrived", "record_id": 77, "reward_credit": 30}})]})
    data = wb_adapter(arrived).travel_info()
    assert data["state"] == "arrived" and data["record_id"] == 77 and data["reward_credit"] == 30

    no_buddy = Fake({("GET", BUDDY_INFO): [(200, {"code": 0, "data": {"buddy": None}})]})
    data = wb_adapter(no_buddy).travel_info()
    assert data["has_buddy"] is False and data["state"] == "no_buddy" and "领养" in data["state_text"]

    intl = Fake({("GET", BUDDY_INFO): [(200, {"code": 0, "data": {"buddy": None}})]})
    data = wb_adapter(intl, domain="www.workbuddy.ai").travel_info()
    assert data["ok"] is True and data["supported"] is False and "国际版" in data["state_text"]


# ---------------------------------------------------------------- 服务 + API
def test_growth_tasks_overview_api_and_run(client, monkeypatch):
    good = add_account("WB 甲")
    add_account("WB 停用", status="disabled")
    calls = []

    class FakeAdapter:
        def growth_tasks(self):
            calls.append(1)
            return {"ok": True, "tasks": [{"code": "first_buddy", "title": "领养", "state": "claimable",
                                                  "claimable": True, "to_accept": False, "current": 1, "target": 1}],
                    "summary": {"total": 1, "claimable": 1}, "errors": [], "intl": False, "fetched_at": "t"}

    monkeypatch.setattr(growth_center.channel_service, "http_adapter", lambda row, **kw: FakeAdapter())
    data = client.get("/api/growth/tasks").json()
    items = {a["account_id"]: a for a in data["accounts"]}
    assert items[good]["ok"] is True and items[good]["tasks"][0]["claimable"] is True
    disabled = [a for a in data["accounts"] if a["account_id"] != good][0]
    assert disabled["ok"] is False and disabled["skipped"] is True
    # 60 秒缓存：第二次不再问上游；refresh=1 重新扫描
    client.get("/api/growth/tasks")
    assert len(calls) == 1
    client.get("/api/growth/tasks?refresh=1")
    assert len(calls) == 2

    # 执行：走 runner.run_action，按成长中心设置（默认四项）且不伪造进度子项
    seen = []

    def fake_run(account_id, action, opts, force=False):
        seen.append((account_id, action, opts, force))
        return [{"action": "growth", "target": "tasks", "result": "ok", "gained_points": 100}]

    monkeypatch.setattr(runner, "run_action", fake_run)
    out = client.post("/api/growth/tasks/run", json={"account_ids": [good]}).json()
    assert out["ok"] is True and out["accounts"][0]["ok"] is True
    assert seen[0][0] == good and seen[0][1] == "growth" and seen[0][3] is True
    assert set(seen[0][2]["items"]) == {"tasks", "mp_tasks", "activities", "gifts"}
    assert client.post("/api/growth/tasks/run", json={"account_ids": ["x"]}).status_code == 422
    assert client.post("/api/growth/tasks/run", json={"items": ["hack"]}).status_code == 422


def test_travel_overview_and_run_api(client, monkeypatch):
    acc = add_account("WB 乙")

    class FakeAdapter:
        def travel_info(self):
            return {"ok": True, "supported": True, "has_buddy": True, "buddy_name": "咪咪", "state": "idle",
                    "state_text": "空闲，可派出", "daily_limit_reached": False, "record_id": 0,
                    "reward_credit": 0, "eta": "", "intl": False}

    monkeypatch.setattr(growth_center.channel_service, "http_adapter", lambda row, **kw: FakeAdapter())
    data = client.get("/api/growth/travel").json()
    item = [a for a in data["accounts"] if a["account_id"] == acc][0]
    assert item["state"] == "idle" and item["buddy_name"] == "咪咪"

    sent = []

    def fake_run(account_id, action, opts, force=False):
        sent.append((account_id, opts, force))
        return [{"action": "growth", "target": "travel", "result": "ok"}]

    monkeypatch.setattr(runner, "run_action", fake_run)
    out = client.post("/api/growth/travel/run", json={}).json()
    assert out["ok"] is True and out["accounts"][0]["ok"] is True
    # 旅行默认自动；领养 Buddy 默认只查不做（不越过成长中心策略）
    assert sent[0][1]["items"] == {"travel": "auto", "buddy_adopt": "inspect"}
    assert sent[0][2] is True


def test_run_tasks_rejects_unknown_items():
    add_account()
    with pytest.raises(ValueError):
        growth_center.run_tasks(None, ["nope"])


def test_policy_off_blocks_run(client, monkeypatch):
    acc = add_account()
    growth_policy.update({"items": {"tasks": "off", "mp_tasks": "off", "activities": "off", "gifts": "off"}})
    called = []
    monkeypatch.setattr(runner, "run_action", lambda *a, **k: called.append(1) or [])
    out = client.post("/api/growth/tasks/run", json={"account_ids": [acc]}).json()
    assert out["ok"] is False and "关闭" in out["accounts"][0]["message"] and called == []
