"""动作目录、成长中心设置、按账号执行动作的接口。

按账号执行走和任务同一个入口（runner.run_action），所以每日幂等、写请求额度、只查不做这些规则在这里同样生效；
面板上"执行"一个只查不做的子项会被拒绝。
"""
from __future__ import annotations

from .. import db
from ..adapters.base import GROWTH_ITEMS
from ..serialize import action_record as action_record_json
from ..services import action_preview, checkin_service as cs, growth_policy, runner
from ..web import ApiError, endpoint, path_int

_INACTIVE = {"expired": "登录态已失效：先更新凭据或点「测试」，再执行",
             "restricted": "账号受限：先到 WorkBuddy 客户端里确认账号状态",
             "disabled": "账号已停用：先在账号详情里启用"}


@endpoint("/api/actions")
def catalog(request, body: dict):
    """动作目录 + 成长中心设置。任务编辑器和成长中心设置页据此渲染。"""
    return runner.catalog()


@endpoint("/api/actions/growth", methods=("PUT",))
def save_growth(request, body: dict):
    """保存成长中心的逐项开关和每日写请求上限。"""
    try:
        return growth_policy.update(body)
    except ValueError as e:
        raise ApiError(422, str(e))


@endpoint("/api/accounts/{account_id}/actions")
def account_actions(request, body: dict):
    """一个账号最近的动作记录（不含签到，签到在 /api/checkins）。"""
    account_id = path_int(request, "account_id")
    if not cs.get_account(account_id):
        raise ApiError(404, "账号不存在")
    rows = db.all("SELECT * FROM action_records WHERE account_id = ? ORDER BY checkin_date DESC, id DESC LIMIT 200",
                  (account_id,))
    return [action_record_json(r) for r in rows]


@endpoint("/api/accounts/{account_id}/actions/run", methods=("POST",))
def run_account_action(request, body: dict):
    """给一个账号立即执行一个动作。

    成长中心可以带 {"items": [子项], "mode": "inspect" | "auto"}：inspect 一律只查；
    auto 只对设置里本来就是"自动执行"的子项有效，其余的拒绝。
    """
    account_id = path_int(request, "account_id")
    a = cs.get_account(account_id)
    if not a:
        raise ApiError(404, "账号不存在")
    action = body.get("action")
    if action not in runner.ACCOUNT_ACTIONS:
        raise ApiError(422, f"action 必须是：{' / '.join(runner.ACCOUNT_ACTIONS)}")
    if a["status"] != "active":
        raise ApiError(409, _INACTIVE.get(a["status"], "账号未启用"))
    opts = {}
    if action == "growth":
        try:
            opts["items"] = growth_policy.request_modes(body.get("items") or [*GROWTH_ITEMS], body.get("mode", "policy"))
        except ValueError as e:
            raise ApiError(422, str(e))
        if not opts["items"]:
            raise ApiError(422, "这些成长中心子项都已关闭")
    try:
        dry_run = action_preview.parse_dry_run(body)
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    if dry_run:
        return action_preview.preview_account_action(a, action, opts)
    results = runner.run_action(account_id, action, opts, force=True)
    done = sum(1 for r in results if r["result"] in runner.DONE_RESULTS)
    action_preview.audit_run(request, f"确认执行「{runner.ACTION_NAMES[action]}」：账号 #{account_id}，"
                                      f"{done}/{len(results)} 项了结")
    return {"ok": done == len(results), "message": f"执行完成：{done}/{len(results)} 项了结", "data": results}
