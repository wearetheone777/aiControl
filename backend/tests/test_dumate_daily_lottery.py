"""百度搭子每日免费抽奖并入签到流程：幂等 / 不阻断 / 真实记账 / 面板可见。

签到（run_checkin）在签成之后要顺手把平台给的每日免费抽奖抽掉；抽奖与签到各自记账、
互相不阻断，且同一账号同一天只真抽一次。平台响应全部本地回放，不联网。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import demo
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters.base import AdapterResult
from app.db import init_db, reset_data
from app.main import app
from app.services import channel_service, checkin_service as cs

BEFORE = 5713          # 抽奖前余额（签到到账前的平台读数）
SIGNIN = 500           # 签到每天给的积分
WON = 10               # 今天抽到的积分


class Stub:
    """百度搭子：probe / balance / checkin / lottery_status / lottery 五步都在本地回放。"""

    capabilities = ("probe", "checkin", "balance", "lottery")
    platform_name = "百度搭子"

    def __init__(self, remaining=1, won=WON, extra=0, draw_result=None, draw_error=None):
        self.remaining = remaining
        self.won = won
        self.extra = extra                      # 抽奖之外平台另外加上的余额（如每日登录积分）
        self.draw_result = draw_result          # 自定义抽奖返回（失败场景）
        self.draw_error = draw_error            # 自定义抛错（异常场景）
        self.draws = []                         # 真正发出的抽奖请求
        self.points = BEFORE

    def probe(self):
        return AdapterResult(result="ok", message="登录态有效")

    def balance(self):
        return AdapterResult(result="ok", points_after=self.points, detail={"points": self.points})

    def checkin(self):
        self.points += SIGNIN
        return AdapterResult(result="ok", gained_points=SIGNIN, points_after=self.points,
                             message=f"签到成功 +{SIGNIN} 积分")

    def lottery_status(self):
        return {"ok": True, "supported": True, "remaining_draws": self.remaining}

    def lottery(self, lottery=None):
        self.draws.append(lottery)
        if self.draw_error:
            raise self.draw_error
        if self.draw_result is not None:
            return self.draw_result
        self.points += self.won + self.extra
        self.remaining = 0
        return AdapterResult(result="ok", gained_points=self.won, points_after=self.points, writes=1,
                             message=f"抽奖成功：{self.won}积分，剩余 0 次抽奖机会",
                             detail={"prize": f"{self.won}积分", "remaining_draws": 0})


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


def add_account(platform="badazi", alias="百度搭子", cred=None):
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": "active",
        "credential_ref": security.encrypt(json.dumps(demo(cred or {"cookie": "c=1", "csrf": "x"}))),
        "created_at": db.now()})


def add_lottery(platform="badazi", cost=0, name="百度搭子积分抽奖"):
    return db.insert("lotteries", {"platform": platform, "name": name, "cost_points": cost, "enabled": 1,
                                   "prizes": "[]", "created_at": db.now()})


def ledger():
    return [(r["change"], r["reason"], r["balance_after"])
            for r in db.all("SELECT * FROM point_ledgers ORDER BY id")]


def checkin_detail():
    return db.loads(db.scalar("SELECT detail_json FROM checkin_records"), {}) or {}


def route(monkeypatch, stub):
    monkeypatch.setattr(channel_service, "build", lambda a, dry_run=False: stub)


def test_checkin_draws_daily_lottery_and_books_the_win(monkeypatch):
    """签成之后真抽一次：动作记录 / 中奖记录 / 积分流水 / 签到明细四处都要对上。"""
    stub = Stub()
    route(monkeypatch, stub)
    account_id = add_account()
    lottery_id = add_lottery()

    out = cs.run_checkin(account_id)

    assert (out["result"], out["gained_points"]) == ("ok", SIGNIN)
    assert len(stub.draws) == 1                                   # 签到之后抽了一次
    assert out["lottery"]["result"] == "ok" and out["lottery"]["won_points"] == WON
    # 动作记录：与任务里的 lottery 动作同一条口径（target = 活动 id）
    actions = [(r["action"], r["target"], r["result"], r["gained_points"])
               for r in db.all("SELECT * FROM action_records ORDER BY id")]
    assert actions == [("lottery", str(lottery_id), "ok", WON)]
    # 中奖记录 + 积分流水（签到一笔、抽奖一笔，各自 balance_after 都对）
    assert db.scalar("SELECT COUNT(*) FROM lottery_records") == 1
    assert ledger() == [(SIGNIN, "signin", BEFORE + SIGNIN), (WON, "lottery", BEFORE + SIGNIN + WON)]
    # 签到明细里多一条抽奖明细；抽奖结果不往签到的失败清单里塞
    detail = checkin_detail()
    assert detail["lottery"]["won_points"] == WON and detail["lottery"]["prize"] == f"{WON}积分"
    assert detail["failed"] == []


def test_lottery_ledger_does_not_absorb_unrelated_balance_change(monkeypatch):
    """余额里与抽奖无关的变化（平台当天另发的每日积分）不算成抽奖收益。

    实跑 2026-12-26 #36 就撞到过：中奖 20 分，但平台同时在当天另发了 100 分每日积分，
    按余额差记账会把这条「抽奖」记成 +120。抽奖那一条只记中奖分，其余走 adjust。
    """
    stub = Stub(extra=100)
    route(monkeypatch, stub)
    account_id = add_account()
    add_lottery()

    out = cs.run_checkin(account_id)

    assert out["lottery"]["won_points"] == WON
    assert ledger() == [(SIGNIN, "signin", BEFORE + SIGNIN),
                        (WON, "lottery", BEFORE + SIGNIN + WON),
                        (100, "adjust", BEFORE + SIGNIN + WON + 100)]
    assert db.one("SELECT won_points FROM lottery_records")["won_points"] == WON


def test_second_checkin_same_day_does_not_draw_or_book_again(monkeypatch):
    """幂等：同一天再签到一次，不再抽、不再计分（免费次数与流水都不动）。"""
    stub = Stub()
    route(monkeypatch, stub)
    account_id = add_account()
    add_lottery()

    cs.run_checkin(account_id)
    again = cs.run_checkin(account_id)

    assert again["result"] == "already"
    assert len(stub.draws) == 1                                   # 没有第二次抽奖请求
    assert again["lottery"]["result"] == "skipped"
    assert db.scalar("SELECT COUNT(*) FROM action_records WHERE action = 'lottery'") == 1
    assert db.scalar("SELECT COUNT(*) FROM lottery_records") == 1
    assert len([1 for _c, reason, _b in ledger() if reason == "lottery"]) == 1


def test_lottery_failure_keeps_checkin_successful(monkeypatch):
    """抽奖失败（返回失败 / 直接抛错）都不许把签到结论改掉。"""
    for kwargs in ({"draw_result": AdapterResult(result="failed", message="抽奖活动维护中")},
                   {"draw_error": RuntimeError("boom")}):
        reset_data()
        stub = Stub(**kwargs)
        route(monkeypatch, stub)
        account_id = add_account()
        add_lottery()

        out = cs.run_checkin(account_id)

        assert (out["result"], out["gained_points"]) == ("ok", SIGNIN)   # 签到照样成功
        assert out["lottery"]["result"] == "failed"
        assert len(stub.draws) == 1
        # 抽奖失败只落自己那条动作记录，签到记录与失败清单都不受影响
        assert db.loads(db.scalar("SELECT detail_json FROM checkin_records"), {})["failed"] == []
        assert ledger() == [(SIGNIN, "signin", BEFORE + SIGNIN)]
        rows = [(r["action"], r["result"]) for r in db.all("SELECT * FROM action_records")]
        assert rows == [("lottery", "failed")]


def test_already_signed_today_still_draws_the_pending_lottery(monkeypatch):
    """今天早些时候已经签过（例如手动签到）但还没抽：这次签到要把抽奖补上。"""
    stub = Stub()
    route(monkeypatch, stub)
    account_id = add_account()
    add_lottery()
    db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": config.today().isoformat(),
        "result": "ok", "gained_points": SIGNIN, "points_before": BEFORE, "points_after": BEFORE + SIGNIN,
        "streak_days": 1, "detail_json": json.dumps({"message": "今天已签到（手动）"}), "code": "",
        "attempts": 1, "started_at": db.now(), "finished_at": db.now(), "channel": "http"})

    out = cs.run_checkin(account_id)

    assert out["result"] == "already"
    assert len(stub.draws) == 1                                   # 补抽一次
    assert out["lottery"]["won_points"] == WON
    assert db.loads(db.scalar("SELECT detail_json FROM checkin_records"), {})["lottery"]["won_points"] == WON


def test_local_pool_lottery_is_not_drawn_automatically(monkeypatch):
    """扣本地积分的奖池不跟着签到自动抽（那是替用户花钱）。"""
    account_id = add_account("doubao", alias="豆包号", cred={"points": 100, "signin_points": 10})
    add_lottery("doubao", cost=10, name="本地奖池")

    out = cs.run_checkin(account_id)

    assert out["result"] == "ok" and "lottery" not in out
    assert db.scalar("SELECT COUNT(*) FROM lottery_records") == 0
    assert db.scalar("SELECT COUNT(*) FROM action_records WHERE action = 'lottery'") == 0
    assert [reason for _c, reason, _b in ledger()] == ["signin"]


def test_write_result_unknown_is_not_retried_same_day(monkeypatch):
    """抽奖写请求结果未知（可能已经抽掉了）：当天签到不再重发，免得把免费次数耗在重试上。"""
    stub = Stub()
    route(monkeypatch, stub)
    account_id = add_account()
    lottery_id = add_lottery()
    db.insert("action_records", {
        "account_id": account_id, "checkin_date": config.today().isoformat(),
        "action": "lottery", "target": str(lottery_id), "started_at": db.now(), "finished_at": db.now(),
        "result": "failed", "gained_points": 0, "writes": 1, "attempts": 1,
        "code": "write_result_unknown", "detail_json": json.dumps({"message": "写请求结果未知"})})

    out = cs.run_checkin(account_id)

    assert out["result"] == "ok"
    assert stub.draws == []                                       # 没有再发抽奖请求
    assert out["lottery"]["result"] == "failed"                   # 如实保留"结果未知"
    assert db.scalar("SELECT COUNT(*) FROM action_records WHERE action = 'lottery'") == 1


def test_daily_board_exposes_the_lottery_detail(monkeypatch):
    """面板：签到看板的逐账号明细里能直接看到抽奖结果。"""
    stub = Stub()
    route(monkeypatch, stub)
    account_id = add_account()
    add_lottery()
    cs.run_checkin(account_id)

    with TestClient(app) as client:
        board = client.get("/api/checkins/daily").json()

    item = next(i for i in board["items"] if i["account_id"] == account_id)
    assert item["detail"]["lottery"]["won_points"] == WON
    assert item["result"] == "ok"
