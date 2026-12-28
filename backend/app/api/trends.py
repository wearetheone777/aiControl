"""趋势 API：近 N 天三条线（余额 / 签到成功率 / 到期积分），只读聚合。

GET /api/trends?days=7|14|30&metric=balance|checkin_rate|expiry&group_by=account|platform
  · days 缺省 30、上限 90（超限截断，响应里 days_clamped=true，notes 说明）；
  · metric 不认识 / group_by 不认识 / days 不是整数 → 422，不悄悄退回默认值；
  · 未知日期一律 value=null + known=false（口径与计算见 services/trends.py）。
"""
from __future__ import annotations

from ..services import trends as trends_service
from ..web import ApiError, endpoint


@endpoint("/api/trends")
def trends(request, body: dict):
    try:
        return trends_service.report(
            days=request.query_params.get("days"),
            metric=request.query_params.get("metric"),
            group_by=request.query_params.get("group_by"),
        )
    except ValueError as e:
        raise ApiError(422, str(e)) from None
