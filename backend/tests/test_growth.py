"""WorkBuddy 成长中心适配器的测试：用 httpx.MockTransport 回放，不联网。

接口路径、响应形状与判定规则取自 88lin/workbuddy-auto-signin（MIT）的 run_growth 及其 tests/test_growth.py；
错误分类（11140 / 11-128 / 企业号）取自 L0NE-6/WorkBuddy-Daily 的源码。
"""
import json
import os
import time

import pytest

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from helpers import Fake, jwt  # noqa: E402  放在设置环境变量之后导入

from app.adapters import workbuddy  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402

G = "/v2/activity/growth"
TASKS = ("GET", G + "/tasks")
ACCEPT = ("POST", G + "/tasks/accept")
LEVEL_TASKS = ("GET", "/activity/growth/tasks")
LEVEL_CLAIM = ("POST", "/activity/growth/tasks/level_2/claim")
TRAVEL_STATUS = ("GET", G + "/buddy/travel/status")
TRAVEL_CLAIM = ("POST", G + "/buddy/travel/claim")
TRAVEL_CONFIG = ("GET", G + "/buddy/travel/config")
TRAVEL_DEPART = ("POST", G + "/buddy/travel/depart")
STREAK = ("GET", G + "/streak")
HEATMAP = ("GET", G + "/heatmap")
MAKEUP_USE = ("POST", G + "/makeup-cards/use")
REDEEM_SUMMARY = ("GET", G + "/redeem/summary")
REDEEM = ("POST", G + "/redeem")
CHANCES = ("GET", G + "/lottery/chances")
DRAW = ("POST", G + "/lottery/draw")
BANNER = ("GET", "/v2/activity/workbuddy/banner")
PORTAL = "/portal/activity/tasks"
GIFT_STATUS = ("POST", "/billing/meter/check-gift-claimed")
GIFT_CLAIM = ("POST", "/billing/meter/claim-gift")
COMP_STATUS = ("POST", "/billing/meter/compensation-status")
COMP_CLAIM = ("POST", "/billing/meter/claim-compensation")
BUDDY_QUOTA = ("GET", G + "/buddy/quota")
BUDDY_INFO = ("GET", G + "/buddy/info")
BUDDY_AGREEMENT = ("POST", G + "/buddy/agreement")
BUDDY_FIRST = ("POST", G + "/buddy/first")
BUDDY_OPEN = ("POST", G + "/buddy/open")
RESOURCE = ("POST", "/billing/meter/get-user-resource-summary")
WB_STATUS = ("POST", "/v2/billing/meter/checkin-activity-status")
WB_CLAIM = ("POST", "/v2/billing/meter/daily-checkin")
WB_CRED = {"accessToken": jwt(exp=int(time.time()) + 10 * 86400), "refreshToken": "r1", "uid": "u1",
           "domain": "codebuddy.cn"}

DONE_CHAT = {"task_code": "daily_chat", "title": "每日对话", "accept_status": "completed", "reward_credit": 100,
             "reward_energy": 8}
LATE = {"task_code": "late", "title": "状态延迟", "accept_status": "accepted", "progress": {"current": 5, "target": 5},
        "reward_credit": 30}
FRESH = {"task_code": "first_buddy", "title": "首只 Buddy", "accept_status": "not_accepted"}
CLAIMED = {"task_code": "old", "title": "已领", "accept_status": "claimed"}
LOCKED = {"task_code": "vip", "title": "锁定", "locked": True, "accept_status": "completed"}
INCOMPLETE = {"task_code": "wip", "title": "进行中", "accept_status": "accepted", "progress": {"current": 1, "target": 5}}
STREAK_BODY = {"launch_date": "2026-06-17", "streak": {"days": 3, "makeup_dates": ["2026-12-10"]},
               "makeup_cards": {"balance": 2}}
HEATMAP_BODY = {"today": {"date": "2026-12-13"},
                "cells": [{"date": "2026-12-02", "score": 4}, {"date": "2026-12-10", "score": 0},
                          {"date": "2026-12-11", "score": 0}, {"date": "2026-12-12", "score": 12},
                          {"date": "2026-12-13", "score": 0}, {"date": "2026-12-01", "score": 0}]}
LEVEL_404 = (404, {"msg": "not found"})


def ok(data):
    return (200, {"code": 0, "data": data})


def wb(fake, **cred):
    return get_adapter("workbuddy", credential=json.dumps({**WB_CRED, **cred}), transport=fake)


def posts(fake):
    return [row[2] for row in fake.requests if row[0] == "POST"]


# ---------------------------------------------------------------- 任务领奖
def test_task_rewards_claims_completed_then_accepts_fresh():
    fake = Fake({TASKS: [ok({"tasks": [DONE_CHAT, FRESH, CLAIMED, LOCKED, INCOMPLETE, LATE]})],
                 LEVEL_TASKS: [LEVEL_404],
                 ("POST", G + "/tasks/daily_chat/claim"): [ok({"credit": 100, "energy": 8})],
                 ("POST", G + "/tasks/late/claim"): [ok({"credit": 30})], RESOURCE: [ok({"TotalCredits": 1500})],
                 ACCEPT: [ok({"results": [{"task_code": "first_buddy", "status": "ok"}]})]})
    res = wb(fake).growth({"tasks": "auto"})["tasks"]
    assert (res.result, res.gained_points, res.writes) == ("ok", 130, 3)
    assert "「每日对话」+100 积分" in res.message and "接下任务 「首只 Buddy」" in res.message
    # 先领奖（纯收益），再接单；已领、锁定、没做完的都不发请求。有到账时最后回读一次余额
    assert fake.paths() == [TASKS[1], "/v2/activity/growth/tasks/daily_chat/claim",
                            "/v2/activity/growth/tasks/late/claim", LEVEL_TASKS[1], ACCEPT[1], RESOURCE[1]]
    assert json.loads(fake.requests[4][4]) == {"task_codes": ["first_buddy"]}
    assert fake.headers()["x-user-id"] == "u1" and fake.headers()["x-domain"] == "codebuddy.cn"


def test_claim_only_takes_rewards_and_never_accepts():
    fake = Fake({TASKS: [ok({"tasks": [DONE_CHAT, FRESH]})], LEVEL_TASKS: [LEVEL_404],
                 ("POST", G + "/tasks/daily_chat/claim"): [ok({})], RESOURCE: [ok({"TotalCredits": 1500})]})
    res = wb(fake).claim()
    assert (res.result, res.gained_points) == ("ok", 100)     # 响应没带数额时用任务配置里的
    assert ACCEPT[1] not in fake.paths()


def test_task_reward_already_claimed_and_failures():
    fake = Fake({TASKS: [ok({"tasks": [DONE_CHAT, LATE]})], LEVEL_TASKS: [LEVEL_404],
                 ("POST", G + "/tasks/daily_chat/claim"): [ok({"already_claimed": True})],
                 ("POST", G + "/tasks/late/claim"): [(409, {"code": 40901, "msg": "任务暂不可领取"})]})
    res = wb(fake).growth({"tasks": "auto"})["tasks"]
    assert (res.result, res.gained_points) == ("ok", 0)
    assert "「每日对话」已领过" in res.message and "「状态延迟」" in res.message and "1 项没成功" in res.message


def test_task_rewards_with_nothing_to_do_is_already():
    fake = Fake({TASKS: [ok({"tasks": [CLAIMED, LOCKED, INCOMPLETE]})], LEVEL_TASKS: [LEVEL_404]})
    res = wb(fake).growth({"tasks": "auto"})["tasks"]
    assert (res.result, res.writes) == ("already", 0) and posts(fake) == []


def test_task_claims_on_rate_limited_server_are_retried_later():
    fake = Fake({TASKS: [ok({"tasks": [DONE_CHAT, LATE]})], LEVEL_TASKS: [LEVEL_404],
                 ("POST", G + "/tasks/daily_chat/claim"): [(429, {"msg": "too many requests"})]})
    res = wb(fake).growth({"tasks": "auto"})["tasks"]
    assert (res.result, res.retry_after, res.writes) == ("cooldown", 60, 1)
    assert ("/v2/activity/growth/tasks/late/claim") not in fake.paths()     # 被限流后不再往下发写请求


def test_level_tasks_are_claimed_from_the_legacy_endpoint():
    fake = Fake({TASKS: [ok({"tasks": []})],
                 LEVEL_TASKS: [ok({"tasks": [{"code": "level_2", "title": "升到 2 级", "status": "completed",
                                              "reward_credit": 200}]})],
                 LEVEL_CLAIM: [ok({"credit": 200})], RESOURCE: [ok({"TotalCredits": 1500})]})
    res = wb(fake).growth({"tasks": "auto"})["tasks"]
    assert (res.result, res.gained_points, res.writes) == ("ok", 200, 1)
    assert fake.paths() == [TASKS[1], LEVEL_TASKS[1], LEVEL_CLAIM[1], RESOURCE[1]]


# ---------------------------------------------------------------- Buddy 旅行
def test_travel_claims_arrived_gift_then_departs():
    fake = Fake({TRAVEL_STATUS: [(200, {"code": 0, "data": {"state": "arrived", "record_id": 7}}),
                                 (200, {"code": 0, "data": {"state": "idle", "daily_limit_reached": False}})],
                 TRAVEL_CLAIM: [ok({"reward_credit": 50})],
                 TRAVEL_CONFIG: [ok({"locations": [{"id": 1, "name": "咖啡馆", "duration_hours": 1}]})],
                 TRAVEL_DEPART: [ok({"location": {"name": "咖啡馆"}, "duration_hours": 2})], RESOURCE: [ok({"TotalCredits": 1500})]})
    res = wb(fake).growth({"travel": "auto"})["travel"]
    assert (res.result, res.gained_points, res.writes) == ("ok", 50, 2)
    assert fake.paths() == [TRAVEL_STATUS[1], TRAVEL_CLAIM[1], TRAVEL_CONFIG[1], TRAVEL_DEPART[1], RESOURCE[1]]
    assert json.loads(fake.requests[1][4]) == {"record_id": 7} and json.loads(fake.requests[3][4]) == {"location_id": 1}
    assert "领旅行礼物 +50 积分" in res.message and "派 Buddy 去咖啡馆（2 小时后回）" in res.message


def test_travel_keeps_unclaimed_gift_when_claim_fails():
    fake = Fake({TRAVEL_STATUS: [ok({"state": "arrived", "record_id": 7})], TRAVEL_CLAIM: [(500, {"msg": "busy"})]})
    res = wb(fake).growth({"travel": "auto"})["travel"]
    assert res.result == "cooldown" and TRAVEL_DEPART[1] not in fake.paths()
    assert TRAVEL_CONFIG[1] not in fake.paths()


def test_travel_without_buddy_is_inactive_not_a_failure():
    fake = Fake({TRAVEL_STATUS: [ok({"state": "idle", "daily_limit_reached": False})],
                 TRAVEL_CONFIG: [ok({"locations": [{"id": 1}]})],
                 TRAVEL_DEPART: [(403, {"msg": "No Active Buddy "})]})
    res = wb(fake).growth({"travel": "auto"})["travel"]
    assert (res.result, res.code) == ("inactive", "no_buddy")


def test_travel_reports_in_progress_and_daily_limit_without_writing():
    fake = Fake({TRAVEL_STATUS: [ok({"state": "traveling", "location": {"name": "咖啡馆"}, "arrive_at": 7200,
                                     "server_now": 0})]})
    res = wb(fake).growth({"travel": "auto"})["travel"]
    assert (res.result, res.writes) == ("already", 0) and "约 2.0 小时后回" in res.message
    fake = Fake({TRAVEL_STATUS: [ok({"state": "idle", "daily_limit_reached": True})]})
    res = wb(fake).growth({"travel": "auto"})["travel"]
    assert res.result == "already" and "今日旅行名额已用完" in res.message and len(fake.requests) == 1


def test_travel_unknown_state_never_touches_buddy():
    fake = Fake({TRAVEL_STATUS: [ok({"state": "unexpected"})]})
    res = wb(fake).growth({"travel": "auto"})["travel"]
    assert (res.result, res.code) == ("failed", "travel_state") and len(fake.requests) == 1


# ---------------------------------------------------------------- 补登卡
def test_makeup_candidates_follows_the_official_calendar_rules():
    pick = workbuddy.makeup_candidates
    # 可补：当月、今天之前、活跃分为 0、还没补过；最近的在前。12-10 已经补过，12-13 是今天
    assert pick(STREAK_BODY, HEATMAP_BODY) == ["2026-12-11", "2026-12-01"]
    assert pick({**STREAK_BODY, "streak": {"days": 3}}, HEATMAP_BODY) == ["2026-12-11", "2026-12-10", "2026-12-01"]
    # 月份切换后只看新的当月；上线日之后的才算
    assert pick(STREAK_BODY, {**HEATMAP_BODY, "today": {"date": "2026-11-30"}}) == []
    with_start = {**STREAK_BODY, "launch_date": "2026-12-11"}
    assert pick(with_start, HEATMAP_BODY) == ["2026-12-11"]
    # 结构对不上就报错，不猜
    for broken in ({**HEATMAP_BODY, "today": None}, {**HEATMAP_BODY, "cells": [{"date": "2026-12-10"}]},
                   {**HEATMAP_BODY, "cells": [{"date": "bad", "score": 0}]},
                   {**HEATMAP_BODY, "cells": [{"date": "2026-12-10", "score": 1}, {"date": "2026-12-10", "score": 0}]}):
        with pytest.raises(ValueError):
            pick(STREAK_BODY, broken)
    with pytest.raises(ValueError):
        pick({"streak": {"days": 1}}, HEATMAP_BODY)        # 缺活动上线日


def test_makeup_uses_one_card_on_the_latest_broken_day():
    fake = Fake({STREAK: [ok(STREAK_BODY)], HEATMAP: [ok(HEATMAP_BODY)],
                 MAKEUP_USE: [ok({"makeup_cards": {"balance": 1}})]})
    res = wb(fake).growth({"makeup_card": "auto"})["makeup_card"]
    assert (res.result, res.writes) == ("ok", 1)
    assert json.loads(fake.requests[2][4]) == {"target_date": "2026-12-11"}      # 一轮只用一张，最近的断点优先
    assert "补登 2026-12-11（剩 1 张卡），另有 1 天可补" in res.message


def test_makeup_without_cards_or_without_broken_days_does_nothing():
    fake = Fake({STREAK: [ok({**STREAK_BODY, "makeup_cards": 0})]})
    assert wb(fake).growth({"makeup_card": "auto"})["makeup_card"].result == "already" and len(fake.requests) == 1
    fake = Fake({STREAK: [ok(STREAK_BODY)], HEATMAP: [ok({**HEATMAP_BODY, "cells": [{"date": "2026-12-12", "score": 3}]})]})
    res = wb(fake).growth({"makeup_card": "auto"})["makeup_card"]
    assert (res.result, res.writes) == ("already", 0) and "没有需要补登的日子" in res.message


def test_makeup_does_not_spend_a_card_on_unreadable_calendar():
    fake = Fake({STREAK: [ok(STREAK_BODY)], HEATMAP: [ok({"today": {"date": "2026-12-13"}})]})
    res = wb(fake).growth({"makeup_card": "auto"})["makeup_card"]
    assert (res.result, res.code, res.writes) == ("failed", "makeup_data", 0)


def test_makeup_treats_already_made_up_as_no_op():
    fake = Fake({STREAK: [ok(STREAK_BODY)], HEATMAP: [ok(HEATMAP_BODY)],
                 MAKEUP_USE: [(400, {"msg": "date is not broken, no makeup needed"})]})
    res = wb(fake).growth({"makeup_card": "auto"})["makeup_card"]
    assert (res.result, res.gained_points) == ("already", 0)


# ---------------------------------------------------------------- 连登兑换
def test_redeem_only_submits_open_tiers():
    fake = Fake({REDEEM_SUMMARY: [ok({"starter_status": "claimed", "advanced_status": "available",
                                      "legendary_status": "locked"})],
                 REDEEM: [ok({"credit_granted": 50, "energy_granted": 3, "cards_granted": 1, "chances_granted": 1})],
                 RESOURCE: [ok({"TotalCredits": 1500})]})
    res = wb(fake).growth({"streak_exchange": "auto"})["streak_exchange"]
    assert (res.result, res.gained_points, res.writes) == ("ok", 50, 1)
    body = json.loads(fake.requests[1][4])
    assert body["tier"] == "14d" and body["client_token"].startswith("u-")     # tier 是档位标识字符串
    assert "连登兑换「进阶」（+50 积分 +3 能量 +1 补登卡 +1 次抽奖）" in res.message
    assert "「入门」已兑换" in res.message and "「巅峰」未解锁" in res.message


def test_redeem_locked_tier_is_not_a_failure_and_does_not_stop_other_items():
    fake = Fake({REDEEM_SUMMARY: [ok({"starter_status": "available"})],
                 REDEEM: [(403, {"msg": "连续登录天数不足"})],
                 CHANCES: [ok({"balance": 0})]})
    out = wb(fake).growth({"streak_exchange": "auto", "blind_box": "auto"})
    assert out["streak_exchange"].result == "already" and "连登天数不足" in out["streak_exchange"].message
    assert out["blind_box"].result == "already" and CHANCES[1] in fake.paths()


def test_redeem_retries_with_days_when_tier_id_is_unknown():
    fake = Fake({REDEEM_SUMMARY: [ok({"starter_status": "available"})],
                 REDEEM: [(400, {"msg": "unknown tier"}), ok({"credit_granted": 0})]})
    res = wb(fake).growth({"streak_exchange": "auto"})["streak_exchange"]
    assert res.result == "ok" and [json.loads(r[4])["tier"] for r in fake.requests[1:]] == ["7d", 7]


# ---------------------------------------------------------------- 开盲盒
def test_blind_box_draws_once_per_run():
    fake = Fake({CHANCES: [ok({"balance": 3})], DRAW: [ok({"prize_name": "冰箱贴", "need_address": True})]})
    res = wb(fake).growth({"blind_box": "auto"})["blind_box"]
    assert (res.result, res.writes) == ("ok", 1) and posts(fake) == [DRAW[1]]
    assert "开盲盒获得：冰箱贴（实物奖" in res.message and "还剩 2 次" in res.message


def test_blind_box_without_chances_does_not_draw():
    fake = Fake({CHANCES: [ok({"balance": 0})]})
    assert wb(fake).growth({"blind_box": "auto"})["blind_box"].result == "already" and posts(fake) == []


def test_blind_box_treats_no_chance_reply_as_no_op():
    fake = Fake({CHANCES: [ok({"balance": 1})], DRAW: [(400, {"msg": "insufficient lottery chance balance"})]})
    assert wb(fake).growth({"blind_box": "auto"})["blind_box"].result == "already"


# ---------------------------------------------------------------- 只查不做、额度、异常
def test_inspect_mode_only_sends_queries():
    routes = {TASKS: [ok({"tasks": [DONE_CHAT, FRESH]})], LEVEL_TASKS: [LEVEL_404],
              TRAVEL_STATUS: [ok({"state": "arrived", "record_id": 7})], STREAK: [ok(STREAK_BODY)],
              HEATMAP: [ok(HEATMAP_BODY)], REDEEM_SUMMARY: [ok({"starter_status": "available"})],
              CHANCES: [ok({"balance": 2})],
              BANNER: [ok({"activity_id": "campaign_reporter_2026"})],
              ("GET", PORTAL): [ok({"tasks": [{"task_code": "t1", "title": "活动任务", "target_count": 1}],
                                    "progress": [{"task_code": "t1", "progress": 1}]})],
              GIFT_STATUS: [ok({"active": True, "claimed": False, "credit_num": 100})],
              COMP_STATUS: [ok({"active": False, "claimed": True})],
              BUDDY_QUOTA: [ok({"affordable": 1, "max_open_count": 1})],
              BUDDY_INFO: [ok({"buddy": None})]}
    fake = Fake(routes)
    out = wb(fake).growth({key: "inspect" for key in workbuddy.GROWTH_ITEMS})
    assert set(out) == set(workbuddy.GROWTH_ITEMS)
    assert all(res.result == "already" and res.writes == 0 and res.detail["actionable"] for res in out.values())
    assert all("只查不做" in res.message for res in out.values())
    assert posts(fake) == [GIFT_STATUS[1], COMP_STATUS[1]] and all(
        row[0] == "GET" or row[2] in (GIFT_STATUS[1], COMP_STATUS[1]) for row in fake.requests)


def test_off_items_are_skipped_entirely():
    fake = Fake({TASKS: [ok({"tasks": []})], LEVEL_TASKS: [LEVEL_404]})
    assert wb(fake).growth({"tasks": "off"}) == {} and fake.requests == []


def test_write_cap_stops_writing_and_reports_it():
    fake = Fake({TASKS: [ok({"tasks": [DONE_CHAT, LATE]})], LEVEL_TASKS: [LEVEL_404],
                 ("POST", G + "/tasks/daily_chat/claim"): [ok({"credit": 100})],
                 TRAVEL_STATUS: [ok({"state": "arrived", "record_id": 7})], RESOURCE: [ok({"TotalCredits": 1500})]})
    out = wb(fake).growth({"tasks": "auto", "travel": "auto"}, max_writes=1)
    # 额度用完后不再发写请求（最后的余额回读是只读的，不算写请求）
    assert posts(fake) == ["/v2/activity/growth/tasks/daily_chat/claim", RESOURCE[1]]
    assert (out["tasks"].result, out["tasks"].code, out["tasks"].gained_points) == ("cooldown", "write_cap", 100)
    assert (out["travel"].result, out["travel"].writes) == ("cooldown", 0)


def test_channel_block_stops_every_remaining_item():
    fake = Fake({TASKS: [(403, {"code": "11-128", "msg": "illegal api invocation from an unapproved channel"})]})
    out = wb(fake).growth({"tasks": "auto", "travel": "auto", "blind_box": "auto"})
    assert {res.result for res in out.values()} == {"channel_blocked"} and len(fake.requests) == 1


def test_restricted_account_is_marked_and_not_confused_with_rate_limit():
    fake = Fake({TASKS: [(403, {"code": 11140, "msg": "Account has been restricted"})]})
    out = wb(fake).growth({"tasks": "auto", "travel": "auto"})
    assert {res.result for res in out.values()} == {"restricted"} and out["tasks"].code == "11140"
    assert len(fake.requests) == 1
    # 11140 也承载模型级限流：带限流文案的不算账号受限
    fake = Fake({TASKS: [(429, {"code": 11140, "msg": "rate limit exceeded, try later"})]})
    assert wb(fake).growth({"tasks": "auto"})["tasks"].result == "cooldown"


def test_enterprise_account_has_no_growth_center():
    fake = Fake({TASKS: [(403, {"msg": "growth system is only available for personal users"})]})
    out = wb(fake).growth({"tasks": "auto", "travel": "auto"})
    assert {res.result for res in out.values()} == {"inactive"} and out["tasks"].code == "enterprise"


def test_dead_session_midway_marks_the_remaining_items():
    fake = Fake({TASKS: [ok({"tasks": []})], LEVEL_TASKS: [LEVEL_404],
                 TRAVEL_STATUS: [(401, {"code": 401})]})
    out = wb(fake, refreshToken="").growth({"tasks": "auto", "travel": "auto", "blind_box": "auto"})
    assert out["tasks"].result == "already"
    assert {out["travel"].result, out["blind_box"].result} == {"no_session"}
    assert out["travel"].session_valid is False and len(fake.requests) == 3


def test_growth_renews_token_on_401_and_reports_new_credential():
    refreshed = {"accessToken": "new-access", "refreshToken": "new-refresh", "expiresIn": 3600, "domain": "codebuddy.cn"}
    fake = Fake({TASKS: [(401, {"code": 401}), ok({"tasks": []})], LEVEL_TASKS: [LEVEL_404],
                 ("POST", "/v2/plugin/auth/token/refresh"): [(200, refreshed)]})
    res = wb(fake).growth({"tasks": "auto"})["tasks"]
    assert res.result == "already"
    assert res.detail["credential_update"]["accessToken"] == "new-access"
    assert fake.headers(2)["authorization"] == "Bearer new-access"
    assert res.attempts == 4      # 被拒的那次和续期都算实际发出的请求


def test_growth_reads_balance_back_after_credits_arrive():
    fake = Fake({TASKS: [ok({"tasks": [DONE_CHAT]})], LEVEL_TASKS: [LEVEL_404],
                 ("POST", G + "/tasks/daily_chat/claim"): [ok({"credit": 100})],
                 RESOURCE: [ok({"TotalCredits": 1500})]})
    res = wb(fake).growth({"tasks": "auto"})["tasks"]
    assert (res.gained_points, res.points_after) == (100, 1500) and fake.paths()[-1] == RESOURCE[1]


def test_network_failure_is_retried_later_without_partial_writes():
    import httpx
    fake = Fake({TASKS: [(0, httpx.ConnectError("boom"))], LEVEL_TASKS: [LEVEL_404]})
    out = wb(fake).growth({"tasks": "auto", "travel": "auto"})
    assert {res.result for res in out.values()} == {"cooldown"} and posts(fake) == []


def test_dry_run_growth_only_queries():
    fake = Fake({TASKS: [ok({"tasks": [DONE_CHAT, FRESH]})], LEVEL_TASKS: [LEVEL_404]})
    res = get_adapter("workbuddy", credential=json.dumps(WB_CRED), transport=fake, dry_run=True).growth({"tasks": "auto"})["tasks"]
    assert (res.result, res.writes) == ("dry_run", 0) and posts(fake) == [] and "未发起写请求" in res.message


def test_international_edition_growth_uses_code_status_and_skips_accept():
    """国际版（www.workbuddy.ai）共用 /v2/activity/growth/*：任务字段是 code/status（available/completed），
    没有接单接口，只领已完成奖励；Buddy 旅行接口返回空对象，记 inactive。"""
    intl_task = {"task_id": 1, "code": "first_chat", "title": "完成一次对话", "status": "available"}
    intl_done = {"task_id": 2, "code": "daily_chat", "title": "每日对话", "status": "completed"}
    fake = Fake({TASKS: [ok({"tasks": [intl_task, intl_done]})],
                 ("POST", G + "/tasks/daily_chat/claim"): [ok({"credit": 25})],
                 RESOURCE: [ok({"TotalCredits": 75})],
                 TRAVEL_STATUS: [ok({})],
                 LEVEL_TASKS: [LEVEL_404]})
    out = wb(fake, domain="workbuddy.ai").growth({"tasks": "auto", "travel": "auto"})
    assert (out["tasks"].result, out["tasks"].gained_points, out["tasks"].writes) == ("ok", 25, 1)
    assert ACCEPT[1] not in fake.paths()                       # 国际版不调接单接口
    assert fake.paths()[:2] == [TASKS[1], "/v2/activity/growth/tasks/daily_chat/claim"]
    assert (out["travel"].result, out["travel"].code) == ("inactive", "no_travel")


def test_international_edition_growth_nothing_to_claim_sends_no_writes():
    intl_task = {"task_id": 1, "code": "first_chat", "title": "完成一次对话", "status": "available"}
    fake = Fake({TASKS: [ok({"tasks": [intl_task]})], LEVEL_TASKS: [LEVEL_404],
                 BUDDY_QUOTA: [ok({"affordable": 0, "balance": 0, "cost_per_open": 10, "max_open_count": 5})],
                 CHANCES: [ok({"balance": 0})]})
    out = wb(fake, domain="workbuddy.ai").growth({"tasks": "auto", "mp_tasks": "auto", "buddy_box": "inspect",
                                                   "blind_box": "inspect"}, max_writes=0)
    assert all(res.writes == 0 for res in out.values()) and posts(fake) == []
    assert out["tasks"].result == "already" and out["mp_tasks"].result == "already"


def test_missing_credential_is_a_configuration_problem():
    res = get_adapter("workbuddy", credential='{"uid": "u1"}').growth({"tasks": "auto"})["tasks"]
    assert (res.result, res.code) == ("failed", "no_credential")


# ---------------------------------------------------------------- 签到接口上的同一套判定
WB_OPEN = {"code": 0, "data": {"active": True, "today_checked_in": False, "daily_credit": 100}}


@pytest.mark.parametrize("reply,result,code", [
    ((403, {"code": 11140, "msg": "account restricted"}), "restricted", "11140"),
    ((200, {"code": "11-128"}), "channel_blocked", "11-128"),
    ((400, {"code": 10001, "msg": "企业账号不支持该操作"}), "inactive", "10001"),
])
def test_checkin_claim_refusals(reply, result, code):
    fake = Fake({WB_STATUS: [(200, WB_OPEN)], WB_CLAIM: [reply]})
    res = wb(fake).checkin()
    assert (res.result, res.code) == (result, code)


def test_status_query_refusal_is_reported_before_auth_failure():
    fake = Fake({WB_STATUS: [(403, {"code": 11140, "msg": "账号受限"})]})
    res = wb(fake).probe()
    assert (res.result, res.session_valid) == ("restricted", True)
    assert ("/v2/plugin/auth/token/refresh") not in fake.paths()


# ---------------------------------------------------------------- 小程序任务 / 活动任务 / 礼包补偿 / Buddy 盲盒
def test_mp_tasks_uses_miniprogram_channel_and_claims():
    fake = Fake({TASKS: [ok({"tasks": [DONE_CHAT]})],
                 ("POST", G + "/tasks/daily_chat/claim"): [ok({"credit": 100})],
                 ACCEPT: [ok({"results": []})], RESOURCE: [ok({"TotalCredits": 1500})]})
    res = wb(fake).growth({"mp_tasks": "auto"})["mp_tasks"]
    assert (res.result, res.gained_points) == ("ok", 100)
    assert fake.headers(0)["x-client-platform"] == "miniprogram"
    assert fake.paths()[0] == TASKS[1] and fake.paths()[1] == "/v2/activity/growth/tasks/daily_chat/claim"


def test_mp_tasks_unavailable_channel_is_inactive():
    fake = Fake({TASKS: [(403, {"msg": "forbidden"})]})
    res = wb(fake).growth({"mp_tasks": "auto"})["mp_tasks"]
    assert (res.result, res.code) == ("inactive", "mp_unavailable")


def test_activities_claims_only_completed_portal_tasks():
    fake = Fake({BANNER: [ok({"activity_id": "campaign_x", "action": {"url": "https://x/?activity_code=campaign_y"}})],
                 ("GET", PORTAL): [ok({"tasks": [
                     {"task_code": "done_one", "title": "已完成", "target_count": 1, "reward_credit": 50},
                     {"task_code": "wip", "title": "进行中", "target_count": 3, "reward_credit": 10}],
                     "progress": [{"task_code": "done_one", "progress": 1},
                                  {"task_code": "wip", "progress": 1}]}),
                     ok({"tasks": [], "progress": []})],
                 ("POST", f"{PORTAL}/done_one/claim"): [ok({"credit": 50})],
                 RESOURCE: [ok({"TotalCredits": 1550})]})
    res = wb(fake).growth({"activities": "auto"})["activities"]
    assert (res.result, res.gained_points, res.writes) == ("ok", 50, 1)
    assert "领活动「已完成」+50 积分" in res.message
    assert all(row[3].get("x-client-platform") == "miniprogram" for row in fake.requests if row[2].startswith(PORTAL))


def test_activities_nothing_ready_is_already():
    fake = Fake({BANNER: [ok({"activity_id": "campaign_x"})],
                 ("GET", PORTAL): [ok({"tasks": [{"task_code": "wip", "title": "进行中", "target_count": 3}],
                                       "progress": [{"task_code": "wip", "progress": 1}]})]})
    res = wb(fake).growth({"activities": "auto"})["activities"]
    assert (res.result, res.writes) == ("already", 0)


def test_gifts_claims_active_unclaimed_items():
    fake = Fake({GIFT_STATUS: [ok({"active": True, "claimed": False, "credit_num": 100})],
                 GIFT_CLAIM: [ok({"credit": 100})],
                 COMP_STATUS: [ok({"active": True, "claimed": False, "credit_num": 50})],
                 COMP_CLAIM: [ok({"credit": 50})], RESOURCE: [ok({"TotalCredits": 1650})]})
    res = wb(fake).growth({"gifts": "auto"})["gifts"]
    assert (res.result, res.gained_points, res.writes) == ("ok", 150, 2)
    assert "领新手礼包 +100 积分" in res.message and "领补偿积分 +50 积分" in res.message


def test_gifts_nothing_to_claim_is_already():
    fake = Fake({GIFT_STATUS: [ok({"active": True, "claimed": True})],
                 COMP_STATUS: [ok({"active": False, "claimed": False})]})
    res = wb(fake).growth({"gifts": "auto"})["gifts"]
    assert (res.result, res.writes) == ("already", 0) and posts(fake) == [GIFT_STATUS[1], COMP_STATUS[1]]


def test_buddy_box_opens_once_when_energy_enough():
    fake = Fake({BUDDY_QUOTA: [ok({"affordable": 2, "max_open_count": 2})],
                 BUDDY_OPEN: [ok({"buddy": "小新"})]})
    res = wb(fake).growth({"buddy_box": "auto"})["buddy_box"]
    assert (res.result, res.writes) == ("ok", 1)
    assert json.loads(fake.requests[1][4]) == {"count": 1, "client_token": fake.requests[1][4].decode().split('"client_token":"')[1].split('"')[0]}
    assert "开 Buddy 盲盒获得：小新" in res.message


def test_buddy_box_skips_when_not_enough_energy():
    fake = Fake({BUDDY_QUOTA: [ok({"affordable": 0, "max_open_count": 1})]})
    res = wb(fake).growth({"buddy_box": "auto"})["buddy_box"]
    assert res.result == "already" and posts(fake) == []


# ---------------------------------------------------------------- 领养 Buddy
def test_buddy_adopt_skips_when_already_has_buddy():
    fake = Fake({BUDDY_INFO: [ok({"buddy": {"id": 1, "name": "小橘"}})]})
    res = wb(fake).growth({"buddy_adopt": "inspect"})["buddy_adopt"]
    assert res.result == "already" and "小橘" in res.message and posts(fake) == []


def test_buddy_adopt_inspect_only_queries():
    fake = Fake({BUDDY_INFO: [ok({"buddy": None})]})
    res = wb(fake).growth({"buddy_adopt": "inspect"})["buddy_adopt"]
    assert res.result == "already" and res.detail.get("actionable") and res.writes == 0 and posts(fake) == []


def test_buddy_adopt_agrees_then_adopts():
    fake = Fake({BUDDY_INFO: [ok({"buddy": None})],
                 BUDDY_AGREEMENT: [ok({})],
                 BUDDY_FIRST: [ok({"credit": 300, "energy": 8})],
                 RESOURCE: [ok({"TotalCredits": 1300})]})
    res = wb(fake).growth({"buddy_adopt": "auto"})["buddy_adopt"]
    assert (res.result, res.gained_points, res.writes) == ("ok", 300, 2)
    assert json.loads(fake.requests[1][4]) == {"agree": True}
    assert json.loads(fake.requests[2][4]) == {}
    assert "领养 Buddy 成功" in res.message and res.points_after == 1300


def test_buddy_adopt_threshold_not_met_is_skipped():
    fake = Fake({BUDDY_INFO: [ok({"buddy": None})],
                 BUDDY_AGREEMENT: [ok({})],
                 BUDDY_FIRST: [(400, {"code": 40001, "msg": "first_buddy task not completed yet"})]})
    res = wb(fake).growth({"buddy_adopt": "auto"})["buddy_adopt"]
    assert (res.result, res.code) == ("already", "threshold") and "门槛" in res.message
