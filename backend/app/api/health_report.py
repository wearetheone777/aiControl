"""一键体检报告接口（GET /api/health/report）：返回与命令行同一份 Markdown。

  ?days=1..30（默认 7）
  ?at=ISO 时刻（复盘 / 对数用；留空 = 现在）

聚合与排版在 services/health_report，这里只做参数校验。只读：不发请求、不改库、不发通知；
响应里的文本已经过 runlog.redact 与凭据路径抹除，不含令牌 / Cookie / 完整凭据路径。
"""
from __future__ import annotations

from datetime import datetime

from ..services import health_report
from ..web import ApiError, endpoint, query_int


@endpoint("/api/health/report")
def health_report_view(request, body: dict):
    """一键体检（只读聚合）：{markdown, chars, generated_at, days, version, counts, report}。"""
    raw = (request.query_params.get("at") or "").strip()
    moment = None
    if raw:
        try:
            moment = datetime.fromisoformat(raw)
        except ValueError:
            raise ApiError(422, f"at 应为 ISO 时间（例如 2026-12-28T09:00:00），收到的是 {raw!r}") from None
    return health_report.collect(days=query_int(request, "days"), now=moment)
