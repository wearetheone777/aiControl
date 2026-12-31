"""Qoder 国际版多账号按顺序轮换（F06 剩余项）：确定性轮换、按设备分组、失败顺延、面板/接口。"""
import json
import os
from datetime import date, timedelta

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters.base import AdapterResult
from app.db import init_db, reset_data
from app.main import app
from app.services import channel_service, qoder_rotation, result_state as rs
from app.services import checkin_service as cs

DAY = date(2026, 12, 24)


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


def add_qoder(alias, edition="intl", machine_id="M1", status="active"):
    cred = {"token": "t-" + alias, "edition": edition}
    if machine_id:
        cred["machine_id"] = machine_id
    return db.insert("accounts", {
        "platform": "qoder", "alias": alias, "status": status,
        "credential_ref": security.encrypt(json.dumps(cred)), "created_at": db.now()})


class FakeQoder:
    channel = "http"
    channel_key = "http"
    platform_key = "qoder"
    platform_name = "Qoder 国际版"
    capabilities = ("probe", "checkin", "balance")

    def __init__(self, outcome="ok"):
        self.outcome = outcome
        self.calls = []

    def probe(self):
        self.calls.append("probe")
        return AdapterResult(result="ok", message="登录态正常")

    def balance(self):
        self.calls.append("balance")
        return AdapterResult(result="ok", points_after=0, message="余额查询成功", detail={"points": 0})

    def checkin(self):
        self.calls.append("checkin")
        if self.outcome == "ok":
            # 真实适配器 _checkin 末尾会走 _with_balance 回填余额；替身照抄这一条，否则
            # 签到编排会再补一次余额（服务层对"平台没给余额"的兜底），调用序列就跟真实链路不一致了
            return AdapterResult(result="ok", gained_points=100, points_after=0,
                                 message="签到成功 +100 Credits", detail={"points": 0})
        if self.outcome == "cooldown":
            return AdapterResult(result="cooldown", code="not_open", retry_after=60, message="活动还没下发")
        if self.outcome == "skipped":
            return AdapterResult(result="skipped", code="free_plan", message="Qoder 免费套餐（Free）不适用每日签到，已跳过")
        return AdapterResult(result="failed", code="boom", message="平台拒绝")


def wire(monkeypatch, adapters):
    monkeypatch.setattr(channel_service, "build", lambda a, dry_run=False: adapters[a["id"]])


def test_plan_rotates_daily_in_account_order_and_groups_by_device():
    a = add_qoder("A", machine_id="M1")
    b = add_qoder("B", machine_id="M1")
    c = add_qoder("C", machine_id="M1")
    other = add_qoder("O", machine_id="M2")
    cn = add_qoder("CN", edition="cn", machine_id="M1")
    groups = {g["device"]: g for g in qoder_rotation.plan(DAY)}
    assert set(groups) == {"machine_id:M1", "machine_id:M2"}
    main = groups["machine_id:M1"]
    assert [x["id"] for x in main["accounts"]] == [a, b, c]
    order = [a, b, c]
    idx = DAY.toordinal() % 3
    assert main["today_account_id"] == order[idx]
    assert main["next_account_id"] == order[(idx + 1) % 3]
    nxt = qoder_rotation.plan(DAY + timedelta(days=1))[0 if qoder_rotation.plan(DAY + timedelta(days=1))[0]["device"] == "machine_id:M1" else 1]
    assert nxt["today_account_id"] == order[(idx + 1) % 3]
    assert qoder_rotation.plan(DAY + timedelta(days=3))[0 if qoder_rotation.plan(DAY + timedelta(days=3))[0]["device"] == "machine_id:M1" else 1]["today_account_id"] == order[idx]
    solo = groups["machine_id:M2"]
    assert solo["today_account_id"] == other and solo["next_account_id"] == other and cn not in [x["id"] for x in main["accounts"]]


def test_describe_tells_today_and_next_turn_date():
    ids = [add_qoder(x) for x in ("A", "B", "C")]
    idx = DAY.toordinal() % 3
    for pos, account_id in enumerate(ids):
        info = qoder_rotation.describe(account_id, DAY)
        assert info["applicable"] is True
        assert info["is_today"] == (pos == idx)
        expected = DAY + timedelta(days=((pos - idx) % 3 or 3))
        assert info["next_turn_date"] == expected.isoformat()
        assert info["note"] and len(info["accounts"]) == 3
    cn = add_qoder("国产", edition="cn")
    assert qoder_rotation.describe(cn, DAY) == {"applicable": False}


def test_gate_only_allows_todays_account_and_skips_without_requests(monkeypatch):
    day = {"d": DAY}
    monkeypatch.setattr(config, "today", lambda: day["d"])
    ids = [add_qoder(x) for x in ("A", "B", "C")]
    owner_id = qoder_rotation.gate(ids[0])["owner_id"]
    adapters = {i: FakeQoder("ok") for i in ids}
    wire(monkeypatch, adapters)
    assert owner_id in ids
    assert qoder_rotation.gate(owner_id)["allowed"] is True
    other = next(i for i in ids if i != owner_id)
    decision = qoder_rotation.gate(other)
    assert decision["allowed"] is False and decision["owner_id"] == owner_id
    assert "每台设备每天限领一个账号" in decision["message"] and decision["retry_after"] > 0
    assert adapters[other].calls == []                     # 没轮到：不发任何请求
    res = cs.run_checkin(owner_id)
    assert res["result"] == "ok" and adapters[owner_id].calls == ["probe", "balance", "checkin"]
    row = db.one("SELECT * FROM qoder_rotations WHERE run_date = ?", (DAY.isoformat(),))
    assert row["status"] == "claimed" and row["result"] == "ok" and row["account_id"] == owner_id
    other_res = cs.run_checkin(other)
    assert other_res["result"] == "cooldown" and other_res["code"] == "rotation"
    assert "今日已由" in other_res["message"] and adapters[other].calls == []
    assert db.one("SELECT 1 FROM checkin_records WHERE account_id = ? AND checkin_date = ?",
                  (other, DAY.isoformat())) is None     # 轮换跳过不写签到记录
    # 同组再跑一次当天账号：幂等跳过，仍记为已领
    again = cs.run_checkin(owner_id)
    assert again["result"] == "already"
    assert db.one("SELECT status FROM qoder_rotations WHERE run_date = ?", (DAY.isoformat(),))["status"] == "claimed"


def test_failed_owner_advances_in_order_until_one_claims(monkeypatch):
    day = {"d": DAY}
    monkeypatch.setattr(config, "today", lambda: day["d"])
    ids = [add_qoder(x) for x in ("A", "B", "C")]
    idx = DAY.toordinal() % 3
    first, second = ids[idx], ids[(idx + 1) % 3]
    third = ids[(idx + 2) % 3]
    adapters = {first: FakeQoder("failed"), second: FakeQoder("ok"), third: FakeQoder("ok")}
    wire(monkeypatch, adapters)
    r1 = cs.run_checkin(first)
    assert r1["result"] == "failed" and adapters[first].calls[-1] == "checkin"
    row = db.one("SELECT * FROM qoder_rotations WHERE run_date = ?", (DAY.isoformat(),))
    assert row["status"] == "failed" and row["account_id"] == first
    # 第二个账号：顺延成今天的执行账号并领成
    r2 = cs.run_checkin(second)
    assert r2["result"] == "ok"
    row = db.one("SELECT * FROM qoder_rotations WHERE run_date = ?", (DAY.isoformat(),))
    assert row["account_id"] == second and row["status"] == "claimed" and row["attempts"] == 2
    # 第三个账号：今天已由第二个领了，不再发请求
    r3 = cs.run_checkin(third)
    assert r3["result"] == "cooldown" and r3["code"] == "rotation"
    assert "今日已由" in r3["message"] and adapters[third].calls == []
    # 第二天按顺序从下一位开始（确定性轮换）
    day["d"] = DAY + timedelta(days=1)
    plan = qoder_rotation.plan(day["d"])[0]
    assert plan["today_account_id"] == ids[(idx + 1) % 3]


def test_free_plan_owner_is_marked_skipped_and_advances_to_next_account(monkeypatch):
    """轮到免费套餐账号：记 skipped（不是失败），顺延下一个账号照常领。"""
    day = {"d": DAY}
    monkeypatch.setattr(config, "today", lambda: day["d"])
    ids = [add_qoder(x) for x in ("A", "B", "C")]
    idx = DAY.toordinal() % 3
    first, second = ids[idx], ids[(idx + 1) % 3]
    adapters = {first: FakeQoder("skipped"), second: FakeQoder("ok")}
    wire(monkeypatch, adapters)
    r1 = cs.run_checkin(first)
    assert (r1["result"], r1["code"]) == ("skipped", "free_plan")
    row = db.one("SELECT * FROM qoder_rotations WHERE run_date = ?", (DAY.isoformat(),))
    assert (row["status"], row["result"], row["code"], row["account_id"]) == ("skipped", "skipped", "free_plan", first)
    assert qoder_rotation.gate(second)["allowed"] is True     # 免费账号跳过，不顺带挡住下一个
    r2 = cs.run_checkin(second)
    assert r2["result"] == "ok"
    row = db.one("SELECT * FROM qoder_rotations WHERE run_date = ?", (DAY.isoformat(),))
    assert (row["account_id"], row["status"], row["attempts"]) == (second, "claimed", 2)


def test_cooldown_keeps_the_owner_and_cn_accounts_are_unaffected(monkeypatch):
    day = {"d": DAY}
    monkeypatch.setattr(config, "today", lambda: day["d"])
    ids = [add_qoder(x) for x in ("A", "B")]
    idx = DAY.toordinal() % 2
    owner, other = ids[idx], ids[(idx + 1) % 2]
    adapters = {owner: FakeQoder("cooldown"), other: FakeQoder("ok")}
    wire(monkeypatch, adapters)
    res = cs.run_checkin(owner)
    assert res["result"] == "cooldown" and res["code"] == "not_open"
    assert db.one("SELECT status FROM qoder_rotations WHERE run_date = ?", (DAY.isoformat(),))["status"] == "pending"
    blocked = qoder_rotation.gate(other)
    assert blocked["allowed"] is False and "正在等待重试" in blocked["message"]
    assert qoder_rotation.gate(owner)["allowed"] is True    # 冷却中的账号自己到点重试
    # 国内版账号不进轮换：照常执行
    cn = add_qoder("国产号", edition="cn", machine_id="M1")
    adapters[cn] = FakeQoder("ok")
    assert qoder_rotation.gate(cn)["applicable"] is False
    cn_res = cs.run_checkin(cn)
    assert cn_res["result"] == "ok" and adapters[cn].calls == ["probe", "balance", "checkin"]


def test_disabled_intl_accounts_do_not_take_turns(monkeypatch):
    a = add_qoder("A", machine_id="M9")
    b = add_qoder("B", machine_id="M9")
    c = add_qoder("C", machine_id="M9", status="expired")
    plan = qoder_rotation.plan(DAY)[0]
    assert [x["id"] for x in plan["accounts"]] == [a, b]
    assert c not in [x["id"] for x in plan["accounts"]]


def test_rotation_result_state_label_and_kind():
    text = rs.label("limited", 7500, "rotation")
    assert text == "轮换待命（明天再领）"
    assert rs.label("limited", 0, "rotation") == "轮换待命（可再试）"
    out = rs.describe("cooldown", "rotation", 3600)
    assert out["state"] == "limited" and out["kind"] == "rotation" and out["text"].startswith("轮换待命")
    assert list(rs.STATES) == ["ok", "todo", "none", "limited", "unconfirmed", "failed", "no_session"]


def test_api_exposes_rotation_plan_and_account_campaign_rotation(monkeypatch):
    ids = [add_qoder(x) for x in ("A", "B")]
    day = {"d": DAY}
    monkeypatch.setattr(config, "today", lambda: day["d"])
    with TestClient(app) as client:
        reset_data()
        ids = [add_qoder(x) for x in ("A", "B")]
        r = client.get("/api/qoder/rotation")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True and body["day"] == DAY.isoformat() and len(body["groups"]) == 1
        group = body["groups"][0]
        assert group["today_account_id"] in ids and group["note"]

        class StubCampaigns:
            def campaigns(self):
                return {"ok": True, "supported": True, "edition": "intl", "campaigns": [], "note": "每日 Credits"}

        monkeypatch.setattr(channel_service, "http_adapter", lambda row: StubCampaigns())
        r2 = client.get(f"/api/accounts/{ids[0]}/campaigns")
        assert r2.status_code == 200, r2.text
        out = r2.json()
        assert out["supported"] is True and out["rotation"]["applicable"] is True
        assert out["rotation"]["account_id"] == ids[0] and len(out["rotation"]["accounts"]) == 2
