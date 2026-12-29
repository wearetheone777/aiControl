"""凭据告警未读台账接口（首页告警条的唯一数据源）。

GET  /api/credential-alerts        首页告警条：未读条数 + 未读清单（每次都先把当前状态同步进台账）
POST /api/credential-alerts/read   标记已读：{"all": true} 清全部，或 {"ids": [..]} 只清指定几条
POST /api/credential-alerts/act    一键处理的一条：{"id": 12, "action": "relogin"} —— 登记动作 + 只读重查，
                                   已解决就归档（标已读并写下用哪个动作解决的），没解决就保留并把本次结果与时间写进去

为什么要有这组接口：没有配通知渠道时，凭据告警一律按 skipped 落库，界面上没有出口（2026-12-29
千问 #39 就这么静默过期）。判定与原因全部复用 credential_watch，本组接口只负责「看得见、可点掉」。
只回传结论与类型：不回传任何令牌 / Cookie / 密钥 / 凭据路径 / credential_ref。

2026-12-29 增补（告警条目一键处理）：每条未读告警带 ``actions``（主 + 次，映射只在
``services/alert_actions.ACTION_PLANS`` 写一处）。动作本身**只导航**——重登、改凭据、签到、跑演练
一概不做，落点由面板解释；``/act`` 只把「试过什么、结果如何」写回告警行（登记 + 只读核验）。
"""
from __future__ import annotations

from ..services import alert_actions, cred_alert_center
from ..web import ApiError, endpoint


def _flag(request, name: str) -> bool:
    return (request.query_params.get(name) or "").strip().lower() in ("1", "true", "yes", "on")


@endpoint("/api/credential-alerts")
def credential_alerts(request, body: dict):
    """需处理的凭据告警（只读聚合 + 未读台账）。?no_sync=true 只读台账、不再重新判定。

    每条额外带 ``actions``（这个类型该给的主 / 次动作，含落点）与 ``attempt``（上次尝试的结果）。
    """
    out = cred_alert_center.summary(sync=not _flag(request, "no_sync"))
    return alert_actions.decorate(out)


@endpoint("/api/credential-alerts/read", methods=("POST",))
def credential_alerts_read(request, body: dict):
    """标记已读。body: {"all": true} 或 {"ids": [1, 2]}；都没有返回 422（不静默当成清全部）。"""
    all_rows = bool(body.get("all"))
    raw = body.get("ids")
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise ApiError(422, "ids 要是数组")
    if not all_rows and not raw:
        raise ApiError(422, "要么给 all=true，要么给 ids 数组")
    return alert_actions.decorate(cred_alert_center.mark_read(ids=raw, all_rows=all_rows))


@endpoint("/api/credential-alerts/act", methods=("POST",))
def credential_alerts_act(request, body: dict):
    """一键处理：登记本次动作 + 只读重查，已解决则归档、未解决则保留并写下结果与时间。

    body: {"id": 12, "action": "relogin"}。动作必须属于这个类型允许的那两个（见 alert_actions），
    否则 422——错点一次不该悄悄改掉别人的尝试记录。告警不存在（已归档 / 已清理）给 404。
    """
    try:
        alert_id = int(body.get("id"))
    except (TypeError, ValueError):
        raise ApiError(422, "id 要是整数")
    action = str(body.get("action") or "").strip()
    if not action:
        raise ApiError(422, "action 不能为空")
    try:
        return alert_actions.act(alert_id, action)
    except LookupError as err:
        raise ApiError(404, str(err))
    except ValueError as err:
        raise ApiError(422, str(err))
