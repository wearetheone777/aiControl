"""签到积分「未知」口径：平台没在签到响应里给余额时，不能显示成 0 与巨大负数。

用户 2026-12-26 报的真实缺陷：MiniMax #48 显示 `15,470 → 0` 与红色 `-15,470`（真实 15,470 → 15,869.83），
#38 显示 `5,841 → 0`；千问办公两行显示 `538 → 0`。

根因链：签到响应不带余额 → AdapterResult.points_after 默认 0（"没给"与"真是 0"同一个值）
→ run_checkin 把 0 当真值落库 → checkin_board 用 `int(x or 0)` + `after - before` 算负数 → 前端渲染 0。
"""
import json
import os
from datetime import datetime

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters.base import AdapterResult
from app.db import init_db, reset_data
from app.main import app
from app.services import channel_service
from app.services import checkin_board
from app.services import checkin_service as cs


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def clock(monkeypatch):
    now = {"t": datetime(2026, 12, 26, 9, 0)}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(config, "today", lambda: now["t"].date())
    return now


def add(platform="minimax", alias="157minimaxcode"):
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": "active", "created_at": db.now(),
        "credential_ref": security.encrypt(json.dumps({"accessToken": "t", "edition": "cn"}))})


def record(account_id, result, *, gained=0, before=0, after=0, detail=None, channel="http"):
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": config.today().isoformat(), "result": result,
        "gained_points": gained, "points_before": before, "points_after": after, "streak_days": 5,
        "detail_json": json.dumps(detail or {"channel": channel}, ensure_ascii=False),
        "started_at": "2026-12-26T00:30:00", "finished_at": "2026-12-26T00:31:00",
        "attempts": 1, "code": "", "channel": channel})


def item_of(account_id):
    board = checkin_board.board(None)
    return next(x for x in board["items"] if x["account_id"] == account_id)


class FakeAdapter:
    """签到响应里不给余额的适配器替身：balance() 依次吐读数，用完即失败。"""

    platform_name = "MiniMax"
    channel_key = "http"

    def __init__(self, balances=None, checkin=None):
        self.balances = list(balances or [])
        self.checkin_result = checkin or AdapterResult(
            result="ok", gained_points=400, writes=1, message="签到成功 +400 积分")

    def probe(self):
        return AdapterResult(result="ok", message="登录态正常")

    def balance(self):
        if not self.balances:
            return AdapterResult(result="failed", code="no_balance", message="余额接口暂时不可用")
        value = self.balances.pop(0)
        return AdapterResult(result="ok", points_before=value, points_after=value,
                             message=f"余额查询成功：{value} 积分", detail={"points": value})

    def checkin(self):
        return self.checkin_result


def route(monkeypatch, fake):
    monkeypatch.setattr(channel_service, "build", lambda a, dry_run=False: fake)


# ---------------------------------------------------------------- 契约
def test_adapter_result_points_after_defaults_to_unknown():
    """"平台没给余额"必须是 None：0 是真实余额，不能拿来当默认值。"""
    res = AdapterResult(result="ok", gained_points=400)
    assert res.points_after is None


# ---------------------------------------------------------------- 看板：老脏记录
def test_board_legacy_ok_row_with_zero_after_is_unknown(clock):
    """#48 那条：before=15470、after=0、result=ok —— 0 是占位，不是真余额。"""
    aid = add()
    record(aid, "ok", gained=400, before=15470, after=0,
           detail={"message": "签到成功 +400 积分", "channel": "http"})
    item = item_of(aid)
    assert item["points_before"] == 15470
    assert item["points_after"] is None
    assert item["delta"] is None                       # 不再算 -15,470
    assert item["points_known"] is False
    assert item["points_after_basis"] == "unknown"
    assert item["points_note"] and "余额" in item["points_note"]
    assert item["gained_points"] == 400                # 得分照旧来自平台响应


def test_board_legacy_already_row_with_zero_after_is_unknown(clock):
    aid = add(alias="MiniMax176273")
    record(aid, "already", gained=0, before=5841, after=0,
           detail={"message": "今日已签到", "channel": "http"})
    item = item_of(aid)
    assert (item["points_after"], item["delta"], item["points_known"]) == (None, None, False)


def test_board_legacy_no_write_row_shows_unchanged(clock):
    """千问办公那条：result=unsupported，本次没有成功的写请求 → 余额未变，不是 0。"""
    aid = add("qwenwork", "千问办公")
    record(aid, "unsupported", gained=0, before=538, after=0,
           detail={"message": "千问办公（QwenWork）的积分按套餐发放，没有每日签到接口", "channel": "http"})
    item = item_of(aid)
    assert (item["points_before"], item["points_after"], item["delta"]) == (538, 538, 0)
    assert item["points_known"] is True and item["points_after_basis"] == "unchanged"
    assert item["points_note"] == ""


def test_board_keeps_known_values_and_zero_delta(clock):
    """回归：正常记录（100→150 / 500→500 / 0→0）口径不变。"""
    a = add(alias="正常")
    b = add(alias="已签")
    c = add(alias="真零")
    record(a, "ok", gained=50, before=100, after=150)
    record(b, "already", gained=0, before=500, after=500)
    record(c, "failed", gained=0, before=0, after=0)
    ok_item, signed, zero = item_of(a), item_of(b), item_of(c)
    assert (ok_item["points_before"], ok_item["points_after"], ok_item["delta"]) == (100, 150, 50)
    assert ok_item["points_known"] is True
    assert (signed["points_after"], signed["delta"]) == (500, 0)
    assert (zero["points_after"], zero["delta"], zero["points_known"]) == (0, 0, True)


def test_board_explicit_flag_wins_over_legacy_guess(clock):
    """新记录显式声明"已知 0"时不被老记录推断改写成未知。"""
    aid = add(alias="花光")
    record(aid, "ok", gained=0, before=300, after=0,
           detail={"message": "签到成功", "points_after_known": True, "points_after_basis": "balance_api"})
    item = item_of(aid)
    assert (item["points_after"], item["delta"], item["points_known"]) == (0, -300, True)


def test_api_serializes_unknown_as_null(clock):
    """接口要能表达未知：JSON 里是 null，不是 0。"""
    aid = add()
    record(aid, "ok", gained=400, before=15470, after=0,
           detail={"message": "签到成功 +400 积分", "channel": "http"})
    with TestClient(app) as client:
        items = client.get("/api/checkins/daily").json()["items"]
    row = next(x for x in items if x["account_id"] == aid)
    assert row["points_after"] is None and row["delta"] is None and row["points_known"] is False


# ---------------------------------------------------------------- 签到落库
def test_run_checkin_fills_after_from_balance_api(monkeypatch, clock):
    """签到响应里没有余额：按取数优先级调平台实时余额接口，落库真实值。"""
    aid = add()
    fake = FakeAdapter(balances=[15470, 15869.83])
    route(monkeypatch, fake)
    out = cs.run_checkin(aid)
    assert out["result"] == "ok" and out["gained_points"] == 400
    assert out["points_after"] == 15870
    row = db.one("SELECT * FROM checkin_records WHERE account_id = ?", (aid,))
    detail = json.loads(row["detail_json"])
    assert row["points_before"] == 15470 and row["points_after"] == 15870
    assert detail["points_after_known"] is True and detail["points_after_basis"] == "balance_api"
    item = item_of(aid)
    assert (item["points_after"], item["delta"]) == (15870, 400)


def test_run_checkin_unknown_after_is_not_written_as_zero(monkeypatch, clock):
    """余额接口也取不到：记成未知，不写快照、账本按本地累计，不拿 gained 冒充余额。"""
    aid = add()
    # 上一天留下的本地流水：证明未知时流水链仍按「本地累计」往前走，而不是断到 0
    db.insert("point_ledgers", {"account_id": aid, "ts": "2026-12-25T08:00:00", "change": 0,
                                "balance_after": 15000, "reason": "adjust"})
    fake = FakeAdapter(balances=[15000])           # 签到前能读到，签到后余额接口不可用
    route(monkeypatch, fake)
    out = cs.run_checkin(aid)
    assert out["result"] == "ok" and out["gained_points"] == 400
    assert out["points_after"] is None
    row = db.one("SELECT * FROM checkin_records WHERE account_id = ?", (aid,))
    detail = json.loads(row["detail_json"])
    assert row["points_before"] == 15000
    assert detail["points_after_known"] is False and detail["points_after_basis"] == "unknown"
    assert detail["points_unknown_reason"]
    led = db.one("SELECT * FROM point_ledgers WHERE account_id = ? AND reason = 'signin'", (aid,))
    assert led["balance_after"] == 15400          # 本地累计口径，不是 0
    snap = db.all("SELECT balance FROM balance_samples WHERE account_id = ?", (aid,))
    assert [r["balance"] for r in snap] == []       # 未知时不写快照：不能拿 0 冒充当天余额
    item = item_of(aid)
    assert (item["points_after"], item["delta"]) == (None, None)


def test_run_checkin_already_reuses_pre_balance_without_extra_call(monkeypatch, clock):
    """已签到时余额没变：直接用签到前读到的平台余额，不为了好看再发一次请求。"""
    aid = add()
    fake = FakeAdapter(balances=[5841], checkin=AdapterResult(result="already", message="今日已签到"))
    route(monkeypatch, fake)
    out = cs.run_checkin(aid)
    assert (out["result"], out["points_before"], out["points_after"]) == ("already", 5841, 5841)
    assert fake.balances == []            # 只读了签到前那一次
    item = item_of(aid)
    assert (item["points_after"], item["delta"], item["points_after_basis"]) == (5841, 0, "unchanged")


# ---------------------------------------------------------------- 适配器证据
def test_minimax_checkin_response_carries_no_balance():
    """MiniMax 的 claim 响应只有 claim_result / points，没有签到后余额（回放真实形状）。"""
    from helpers import Fake
    from app.adapters.factory import get_adapter

    status = ("GET", "/minimax-cloud/api/v1/signin/status")
    claim = ("POST", "/minimax-cloud/api/v1/signin/claim")
    fake = Fake({
        status: [(200, {"base_resp": {"status_code": 0, "status_msg": ""},
                        "data": {"days": [{"day_no": 1, "points": 400, "bonus_points": 0,
                                           "status": 2, "is_today": True}]}})],
        claim: [(200, {"base_resp": {"status_code": 0, "status_msg": ""},
                       "data": {"claim_id": "c1", "claim_result": 1, "day_no": 1, "points": 400}})],
    })
    cred = {"accessToken": "mm-access-1", "refreshToken": "mm-refresh-1",
            "expiresAtMs": 4102444800000, "edition": "cn"}
    res = get_adapter("minimax", credential=json.dumps(cred), transport=fake).checkin()
    assert (res.result, res.gained_points, res.writes) == ("ok", 400, 1)
    assert res.points_after is None       # 平台没给 → 契约里是未知，不是 0
