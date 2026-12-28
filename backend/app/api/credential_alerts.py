"""凭据告警未读台账接口（首页告警条的唯一数据源）。

GET  /api/credential-alerts        首页告警条：未读条数 + 未读清单（每次都先把当前状态同步进台账）
POST /api/credential-alerts/read   标记已读：{"all": true} 清全部，或 {"ids": [..]} 只清指定几条

为什么要有这组接口：没有配通知渠道时，凭据告警一律按 skipped 落库，界面上没有出口（2026-12-29
千问 #39 就这么静默过期）。判定与原因全部复用 credential_watch，本组接口只负责「看得见、可点掉」。
只回传结论与类型：不回传任何令牌 / Cookie / 密钥 / 凭据路径 / credential_ref。
"""
from __future__ import annotations

from ..services import cred_alert_center
from ..web import ApiError, endpoint


def _flag(request, name: str) -> bool:
    return (request.query_params.get(name) or "").strip().lower() in ("1", "true", "yes", "on")


@endpoint("/api/credential-alerts")
def credential_alerts(request, body: dict):
    """需处理的凭据告警（只读聚合 + 未读台账）。?sync=false 只读台账、不再重新判定。"""
    return cred_alert_center.summary(sync=not _flag(request, "no_sync"))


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
    return cred_alert_center.mark_read(ids=raw, all_rows=all_rows)
