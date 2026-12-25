"""小浣熊社区多步写（同意规则 → 补签 → 累计奖励 → 转盘）网络/5xx 未知语义回归。"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx  # noqa: E402
import pytest  # noqa: E402

from helpers import Fake  # noqa: E402

from app.adapters import base  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402

XHX_COMMUNITY = "/api/web/community/v1"
XHX_CONSENT = ("GET", XHX_COMMUNITY + "/winter/consent")
XHX_CONSENT_POST = ("POST", XHX_COMMUNITY + "/winter/consent")
XHX_CALENDAR = ("GET", XHX_COMMUNITY + "/activities/2026-winter/checkin/calendar")
XHX_MAKEUP = ("POST", XHX_COMMUNITY + "/activities/2026-winter/checkin/makeup")
XHX_ASSETS = ("GET", XHX_COMMUNITY + "/activities/2026-winter/me/assets")
XHX_REWARDS = ("GET", XHX_COMMUNITY + "/winter/checkin/rewards")
XHX_CLAIM = ("POST", XHX_COMMUNITY + "/winter/checkin/rewards/7/claim")
XHX_DRAW = ("POST", XHX_COMMUNITY + "/activities/2026-winter/lottery/draw")
XHX_TODAY = "2026-12-25"


def _calendar(today_status="checked_auto"):
    return {"biz_code": "success", "data": {
        "activity_status": "active",
        "cycles": [{"cycle_index": 2, "cycle_start": "2026-12-21", "cycle_end": "2026-12-27",
                    "consecutive_days": 1, "makeup_used": 0, "makeup_limit": 2,
                    "days": [{"date": "2026-12-21", "status": "checked_auto"},
                             {"date": "2026-12-22", "status": "missed"},
                             {"date": XHX_TODAY, "status": today_status},
                             {"date": "2026-12-26", "status": "future"}]}]}}


def _community(fake):
    adapter = get_adapter("xiaohuanxiong", credential=json.dumps({"cookie": "raccoon_token=x"}),
                          transport=fake)
    adapter._winter_today = lambda: XHX_TODAY
    return adapter


def _accepting_routes(overrides=None):
    routes = {
        XHX_CONSENT: [(200, {"biz_code": "success", "data": {"accepted": True}})],
        XHX_CALENDAR: [(200, _calendar())],
        XHX_ASSETS: [(200, {"biz_code": "success", "data": {
            "draw_count": 0, "nut_balance": 0, "remaining_makeup_quota": 0}})],
        XHX_REWARDS: [(200, {"biz_code": "success", "data": []})],
    }
    routes.update(overrides or {})
    return routes


# ---------------------------------------------------------------- 同意规则步骤未知

@pytest.mark.parametrize("body", [
    (503, {"biz_code": "internal_server_error", "message": "busy"}),
    (0, httpx.ReadTimeout("read timed out")),
])
def test_community_consent_unknown_stops_before_calendar(body):
    fake = Fake({
        XHX_CONSENT: [(200, {"biz_code": "success", "data": {"accepted": False}})],
        XHX_CONSENT_POST: [body],
    })
    res = _community(fake).community_checkin()
    assert (res.result, res.code) == ("failed", base.WRITE_UNKNOWN_CODE)
    assert res.detail.get("write_result") == "unknown" and res.detail.get("confirm_required") is True
    assert res.detail.get("step") == "同意规则"
    assert res.detail.get("writes") == 1 and res.writes == 1
    assert "结果未知" in res.message and "平台确认" in res.message and "停止后续步骤" in res.message
    assert base.retryable(res.result, res.code) is False
    posts = [r for r in fake.requests if r[0] == "POST" and r[2] == XHX_CONSENT_POST[1]]
    assert len(posts) == 1
    assert XHX_CALENDAR[1] not in fake.paths()


# ---------------------------------------------------------------- 补签步骤未知

def test_community_makeup_timeout_stops_before_rewards_and_draw():
    fake = Fake(_accepting_routes({
        XHX_ASSETS: [(200, {"biz_code": "success", "data": {
            "draw_count": 2, "nut_balance": 0, "remaining_makeup_quota": 1}})],
        XHX_MAKEUP: [(0, httpx.ReadTimeout("read timed out"))],
        XHX_REWARDS: [(200, {"biz_code": "success", "data": [
            {"id": 7, "prize_name": "坚果 ×40", "available": True, "claimed": False}]})],
        XHX_DRAW: [(200, {"biz_code": "success", "data": {"prize_name": "坚果 ×8"}})],
    }))
    res = _community(fake).community_checkin()
    assert (res.result, res.code) == ("failed", base.WRITE_UNKNOWN_CODE)
    assert res.detail.get("step") == "补签 2026-12-22"
    assert res.detail.get("writes") == 1 and res.writes == 1
    assert res.detail.get("notes")
    assert XHX_REWARDS[1] not in fake.paths() and XHX_CLAIM[1] not in fake.paths()
    assert XHX_DRAW[1] not in fake.paths()
    assert len([r for r in fake.requests if r[0] == "POST" and r[2] == XHX_MAKEUP[1]]) == 1


# ---------------------------------------------------------------- 累计奖励步骤未知

def test_community_reward_claim_500_stops_before_draw():
    fake = Fake(_accepting_routes({
        XHX_ASSETS: [(200, {"biz_code": "success", "data": {
            "draw_count": 1, "nut_balance": 0, "remaining_makeup_quota": 0}})],
        XHX_REWARDS: [(200, {"biz_code": "success", "data": [
            {"id": 7, "prize_name": "坚果 ×40", "available": True, "claimed": False}]})],
        XHX_CLAIM: [(500, {"biz_code": "internal_server_error", "message": "busy"})],
        XHX_DRAW: [(200, {"biz_code": "success", "data": {"prize_name": "坚果 ×8"}})],
    }))
    res = _community(fake).community_checkin()
    assert (res.result, res.code) == ("failed", base.WRITE_UNKNOWN_CODE)
    assert "累计奖励" in res.detail.get("step", "")
    assert res.detail.get("writes") == 1 and res.writes == 1
    assert XHX_DRAW[1] not in fake.paths()
    assert len([r for r in fake.requests if r[0] == "POST" and r[2] == XHX_CLAIM[1]]) == 1
    assert "已领取累计奖励" not in "；".join(res.detail.get("notes") or [])


# ---------------------------------------------------------------- 转盘中途未知

def test_community_draw_timeout_stops_remaining_draws_and_keeps_done_draws():
    fake = Fake(_accepting_routes({
        XHX_ASSETS: [(200, {"biz_code": "success", "data": {
            "draw_count": 3, "nut_balance": 0, "remaining_makeup_quota": 0}})],
        XHX_DRAW: [(200, {"biz_code": "success", "data": {
                       "prize_name": "坚果 ×8", "prize_type": "nut", "sector_code": "nut_8",
                       "draw_count": 2, "nut_balance": 8}}),
                   (0, httpx.ReadTimeout("read timed out"))],
    }))
    res = _community(fake).community_checkin()
    assert (res.result, res.code) == ("failed", base.WRITE_UNKNOWN_CODE)
    assert res.detail.get("step") == "转盘抽奖"
    assert res.detail.get("writes") == 2 and res.writes == 2
    assert [d["prize"] for d in res.detail.get("draws") or []] == ["坚果 ×8"]
    assert res.detail.get("draw_count") == 2
    assert base.retryable(res.result, res.code) is False
    draw_reqs = [r for r in fake.requests if r[0] == "POST" and r[2] == XHX_DRAW[1]]
    assert len(draw_reqs) == 2                      # 第一抽成功 + 第二抽未知，不再发第三抽
    assert fake.paths().count(XHX_CALENDAR[1]) == 1  # 未知后早退，不再回读日历


def test_community_business_draw_error_keeps_existing_draw_failed_semantics():
    fake = Fake(_accepting_routes({
        XHX_ASSETS: [(200, {"biz_code": "success", "data": {
            "draw_count": 1, "nut_balance": 0, "remaining_makeup_quota": 0}})],
        XHX_DRAW: [(200, {"biz_code": "lottery_limit", "message": "抽奖过于频繁，请稍后再试"})],
    }))
    res = _community(fake).community_checkin()
    assert (res.result, res.code) == ("failed", "draw_failed")
    assert res.detail.get("actionable") is True and res.detail.get("draw_count") == 1
    assert "转盘抽奖未完成" in res.message and "抽奖过于频繁" in res.message


# ---------------------------------------------------------------- 重试按平台最新资产，不重复抽

def test_community_retry_after_unknown_uses_latest_assets():
    first = Fake({
        XHX_CONSENT: [(200, {"biz_code": "success", "data": {"accepted": True}})],
        XHX_CALENDAR: [(200, _calendar())],
        XHX_ASSETS: [(200, {"biz_code": "success", "data": {
            "draw_count": 1, "nut_balance": 0, "remaining_makeup_quota": 0}})],
        XHX_REWARDS: [(200, {"biz_code": "success", "data": []})],
        XHX_DRAW: [(0, httpx.ReadTimeout("read timed out"))],
    })
    res1 = _community(first).community_checkin()
    assert (res1.result, res1.code) == ("failed", base.WRITE_UNKNOWN_CODE)
    # 平台侧其实已经扣掉抽奖次数：重试时资产回读 draw_count=0，直接按已打卡结束，不再抽
    second = Fake({
        XHX_CONSENT: [(200, {"biz_code": "success", "data": {"accepted": True}})],
        XHX_CALENDAR: [(200, _calendar())],
        XHX_ASSETS: [(200, {"biz_code": "success", "data": {
            "draw_count": 0, "nut_balance": 8, "remaining_makeup_quota": 0}})],
        XHX_REWARDS: [(200, {"biz_code": "success", "data": []})],
    })
    res2 = _community(second).community_checkin()
    assert res2.result == "already" and res2.writes == 0
    assert XHX_DRAW[1] not in second.paths()
