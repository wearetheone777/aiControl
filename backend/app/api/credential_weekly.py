"""凭据健康周报的只读接口（GET /api/credentials/weekly）。

  ?week=this|last    本周（周一到今天）/ 上周（完整周一到周日）；只认这两个，别的 422
  ?at=ISO 时刻        复盘 / 对数用（留空 = 现在）；错的时间 422，不静默当默认

回答与 python -m app.tools.weekly_credential 同一份结论：Markdown（中英各一份）+ 一句话结论 +
四块结构化数据（本周 vs 上周 / 已修复 / 即将到期 / Top3，另有未知单列）。取数与判定全在
services/credential_weekly，摆形状在 services/credential_weekly_view，本文件只做参数校验。

只读：不写库、不发通知、不联网；只回传账号别名 / 平台 / 状态码 / 日期，不回传任何令牌与凭据路径。
"""
from __future__ import annotations

from datetime import datetime

from ..services import credential_weekly_view
from ..web import ApiError, endpoint


@endpoint("/api/credentials/weekly")
def credentials_weekly(request, body: dict):
    """凭据健康周报（只读聚合）：{markdown, markdown_en, headline, headline_en, blocks, ...}。"""
    week = (request.query_params.get("week") or "this").strip().lower() or "this"
    if week not in credential_weekly_view.WEEKS:
        raise ApiError(422, "week 只支持 " + " / ".join(credential_weekly_view.WEEKS))
    raw_at = (request.query_params.get("at") or "").strip()
    moment = None
    if raw_at:
        try:
            moment = datetime.fromisoformat(raw_at)
        except ValueError:
            raise ApiError(422, "at 应为 ISO 时间（例如 2026-12-31T10:00:00），收到的是 " + repr(raw_at)) from None
    return credential_weekly_view.view(week=week, at=moment)
