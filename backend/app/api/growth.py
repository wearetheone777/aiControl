"""成长任务中心与旅行巡检 API（F125 / F126）。

只读扫描不写库；写操作（领奖 / 接单 / 礼包 / 旅行）走 runner.run_action，和任务 / 手动执行共用
同一套每日幂等、成长中心逐项开关与每日写请求上限，不伪造任务进度。
"""
from ..services import action_preview, growth_center
from ..web import ApiError, endpoint, query_int


def _ids(body: dict):
    ids = body.get("account_ids")
    if ids is None:
        return None
    if not isinstance(ids, list) or any(isinstance(x, bool) or not isinstance(x, int) for x in ids):
        raise ApiError(422, "account_ids 要是账号 ID 数组")
    return ids


@endpoint("/api/growth/tasks")
def growth_tasks(request, body: dict):
    """全部 WorkBuddy 账号的成长任务清单（只读；?refresh=1 绕过 60 秒缓存；?days= 历史天数；?account_id= 过滤）。"""
    refresh = request.query_params.get("refresh") == "1"
    days = query_int(request, "days") or 7
    data = growth_center.tasks_overview(refresh=refresh, days=days)
    account_id = query_int(request, "account_id")
    if account_id:
        data = {**data, "accounts": [a for a in data["accounts"] if a["account_id"] == account_id]}
    return data


@endpoint("/api/growth/tasks/run", methods=("POST",))
def growth_tasks_run(request, body: dict):
    """对一批账号跑「领取已完成奖励 / 接待办任务 / 活动任务 / 礼包补偿」（受成长中心设置约束）。"""
    body = body or {}
    items = body.get("items")
    if items is not None and (not isinstance(items, list) or any(not isinstance(x, str) for x in items)):
        raise ApiError(422, "items 要是子项名数组")
    account_ids = _ids(body)
    try:
        dry_run = action_preview.parse_dry_run(body)
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    if dry_run:
        try:
            return action_preview.preview_growth_tasks(account_ids, items)
        except ValueError as e:
            raise ApiError(422, str(e)) from None
    try:
        out = growth_center.run_tasks(account_ids, items)
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    done = sum(1 for a in out["accounts"] if a.get("ok"))
    action_preview.audit_run(request, f"确认执行成长任务处理：{len(out['accounts'])} 个账号，完成 {done} 个")
    return {**out, "message": f"任务处理完成：{done}/{len(out['accounts'])} 个账号"}


@endpoint("/api/growth/travel")
def growth_travel(request, body: dict):
    """全部 WorkBuddy 账号的 Buddy / 猫猫旅行状态（只读；?refresh=1 绕过缓存）。"""
    refresh = request.query_params.get("refresh") == "1"
    data = growth_center.travel_overview(refresh=refresh)
    account_id = query_int(request, "account_id")
    if account_id:
        data = {**data, "accounts": [a for a in data["accounts"] if a["account_id"] == account_id]}
    return data


@endpoint("/api/growth/travel/run", methods=("POST",))
def growth_travel_run(request, body: dict):
    """旅行巡检：到站领奖 / 空闲派出 / 领养 Buddy（按成长中心「领养 Buddy」子项设置）。"""
    body = body or {}
    account_ids = _ids(body)
    try:
        dry_run = action_preview.parse_dry_run(body)
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    if dry_run:
        try:
            return action_preview.preview_growth_travel(account_ids)
        except ValueError as e:
            raise ApiError(422, str(e)) from None
    try:
        out = growth_center.run_travel(account_ids)
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    done = sum(1 for a in out["accounts"] if a.get("ok"))
    action_preview.audit_run(request, f"确认执行旅行巡检：{len(out['accounts'])} 个账号，完成 {done} 个")
    return {**out, "message": f"旅行巡检完成：{done}/{len(out['accounts'])} 个账号"}
