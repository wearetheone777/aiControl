# test_session_quota.py 补充用例草稿（小浣熊 + 灵犀）

> 来源：2026-12-23 小浣熊积分消耗任务（原文件名 `out-06-test-draft-xiaohuanxiong-lingxi.py`），AI 生成。
> 状态：**草稿，未放进 `backend/tests/`，未运行**。文件名虽带 `.py`（原产出），这里以 Markdown 保存，pytest 不会收集 `docs/`；粘进 `backend/tests/test_session_quota.py` 前请先核对当前 fixture（`Fake` / `_lx` / `_community` / `_lingxi_tasks` / `_winter_calendar` 与 `LX_TASKS` / `XHX_*` 路由常量）是否仍与草稿一致，并跑单文件确认。

```python
def test_lingxi_probe_without_daily_task_and_non_numeric_uid():
    # 没有 daily_check_in 任务时探针仍应 ok；uid 只认 Cookie 里的纯数字，非数字 uid 返回空串。
    fake = Fake({LX_TASKS: [(200, {"result": "ok", "data": {"tasks": [{"task_key": "other_task"}]}})]})
    res = _lx("lingxi", fake, cookie="wps_sid=s1; uid=abc").probe()
    assert res.result == "ok"
    assert "没有每日签到任务" in res.message
    assert res.detail == {"uid": "", "checked_in": False, "streak_days": 0}


def test_lingxi_checkin_camelcase_without_status_uses_reward_amount():
    # 兼容 taskKey / rewardAmount / checkInDays；status 缺省视为可领，claim 只带当天 date。
    tasks = {"result": "ok", "data": {"tasks": [
        {"taskKey": "daily_check_in", "rewardAmount": 150,
         "extra": {"checkInDays": [{"reward": 150}]}},
        {"taskKey": "other_task"}]}}
    fake = Fake({LX_TASKS: [(200, tasks)],
                 LX_CLAIM: [(200, {"result": "ok", "data": {"total_claimed_credits": 999}})],
                 LX_BAL: [(200, {"data": {"total_balance": 90}})]})
    res = _lx("lingxi", fake).checkin()
    assert res.result == "ok" and res.gained_points == 150 and res.points_after == 90
    # 当天奖励取任务奖励链，不把周期累计 total_claimed_credits 当当天额。
    assert "+150 灵点" in res.message and "999" not in res.message
    claim = [r for r in fake.requests if r[0] == "POST"][0]
    assert claim[5].startswith("date=") and claim[5].endswith(config.today().isoformat())


def test_lingxi_checkin_claim_reply_already_and_code_zero_are_success():
    # POST claim 后上游回 already：按已签到处理，并用余额回填 points_after。
    fake = Fake({LX_TASKS: [(200, _lingxi_tasks("available"))],
                 LX_CLAIM: [(200, {"result": "already"})],
                 LX_BAL: [(200, {"data": {"total_balance": 80}})]})
    res = _lx("lingxi", fake).checkin()
    assert (res.result, res.points_after) == ("already", 80)
    assert "今日已签到" in res.message and "+100 灵点" in res.message

    # result 缺省但 code == "0" 也是成功形态。
    fake = Fake({LX_TASKS: [(200, _lingxi_tasks("available"))],
                 LX_CLAIM: [(200, {"code": "0"})],
                 LX_BAL: [(200, {"data": {"total_balance": 90}})]})
    res = _lx("lingxi", fake).checkin()
    assert res.result == "ok" and res.gained_points == 100 and res.points_after == 90
    assert "签到成功" in res.message and "+100 灵点" in res.message


def test_lingxi_balance_uses_sku_label_and_used_derived_from_balance():
    # 未知 sku 原样展示；无 sku 的购买包显示“购买”；consumed 缺失时用 value-balance 兜底。
    body = {"data": {
        "total_balance": 100,
        "bonus_credits": [{"balance": 70, "value": 100, "sku_key": "mystery_bonus"}],
        "purchased_credits": [{"balance": 30, "value": 50, "sku_key": ""}]}}
    fake = Fake({LX_BAL: [(200, body)]})
    res = _lx("lingxi", fake).balance()
    assert res.result == "ok" and (res.points_before, res.points_after) == (100, 100)
    assert [(p["package_type"], p["left"], p["total"], p["used"]) for p in res.detail["packages"]] == [
        ("mystery_bonus", 70.0, 100.0, 30.0),
        ("购买", 30.0, 50.0, 20.0)]


def test_lingxi_balance_http_500_and_non_json_failures():
    # 余额接口的 HTTP 失败与非 JSON 响应都要如实报 failed，不伪造 0 余额。
    fake = Fake({LX_BAL: [(500, "boom")]})
    res = _lx("lingxi", fake).balance()
    assert res.result == "failed" and res.code == "500"
    assert "HTTP 500" in res.message

    fake = Fake({LX_BAL: [(200, "<html>oops</html>")]})
    res = _lx("lingxi", fake).balance()
    assert res.result == "failed" and res.code == "200"
    assert "不是 JSON 对象" in res.message


def test_xiaohuanxiong_community_status_falls_back_to_calendar_days_and_ignores_records_error():
    # assets 没有 total_checkin_days 时用日历统计兜底；draw_count 非数字置 None。
    # 抽奖记录接口非会话失效错误时只影响 draws，不让整个状态读取失败。
    fake = Fake({
        XHX_CALENDAR: [(200, _winter_calendar(today_status="checked_auto"))],
        XHX_ASSETS: [(200, {"biz_code": "success", "data": {
            "draw_count": "bad", "nut_balance": 0, "remaining_makeup_quota": 0}})],
        XHX_RECORDS: [(500, "boom")],
    })
    st = _community(fake).community_status()
    assert st["ok"] is True and st["supported"] is True
    assert st["today_checked_in"] is True and st["total_checkin_days"] == 2
    assert st["draw_count"] is None and st["nut_balance"] == 0
    assert st["draws"] == []
    assert all(r[0] == "GET" for r in fake.requests)


def test_xiaohuanxiong_community_pending_without_case_has_no_launch_url():
    # 今日待打卡但没有匹配案例：仍然 actionable，但 today_case / launch_url 为空，不拼假唤起链接。
    fake = Fake({
        XHX_CONSENT: [(200, {"biz_code": "success", "data": {"accepted": True}})],
        XHX_CALENDAR: [(200, _winter_calendar())],
        XHX_ASSETS: [(200, {"biz_code": "success", "data": {
            "draw_count": 0, "nut_balance": 10, "remaining_makeup_quota": 0}})],
        XHX_REWARDS: [(200, {"biz_code": "success", "data": []})],
        XHX_CASES: [(200, {"code": 0, "data": {"activity_code": "2026-winter", "cases": []}})],
    })
    res = _community(fake).community_checkin()
    assert res.result == "failed" and res.code == "desktop_required" and res.writes == 0
    assert res.detail["actionable"] is True and res.detail["today_checked_in"] is False
    assert res.detail["today_case"] == "" and res.detail["launch_url"] == ""
    assert "office-raccoon://" not in res.message and "需在小浣熊桌面端" in res.message
    assert XHX_MAKEUP[1] not in fake.paths() and XHX_CLAIM[1] not in fake.paths() and XHX_DRAW[1] not in fake.paths()


def test_xiaohuanxiong_community_status_assets_session_lost():
    # calendar 成功但 assets 已失效：状态面板应返回 session_valid=False，而不是空成功。
    fake = Fake({
        XHX_CALENDAR: [(200, _winter_calendar(today_status="checked_auto"))],
        XHX_ASSETS: [(401, {"biz_code": "authorization_empty", "details": "authorization empty"})],
    })
    st = _community(fake).community_status()
    assert st["ok"] is False and st["supported"] is True
    assert st["session_valid"] is False and st["code"] == "401"
    assert "失效" in st["error"]
```
