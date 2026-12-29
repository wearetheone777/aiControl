"""凭据健康周报的只读接口（GET /api/credentials/weekly 与 .../weekly/history）。

  ?week=this|last    本周（周一到今天）/ 上周（完整周一到周日）—— **实时预览**（现算）
  ?archived=ISO日期   某一历史周 —— **读存档**（该周任意一天都归到那一周；没存档过 404，不重算）
  ?at=ISO 时刻        复盘 / 对数用（留空 = 现在）；错的时间 422，不静默当默认

回答与 python -m app.tools.weekly_credential 同一份结论：Markdown（中英各一份）+ 一句话结论 +
四块结构化数据（本周 vs 上周 / 已修复 / 即将到期 / Top3，另有未知单列）。取数与判定全在
services/credential_weekly，摆形状在 services/credential_weekly_view，本文件只做参数校验。

「实时预览」与「已存档」用同一个响应形状，靠 source 字段区分（live / archive）：面板据此标明这一份是
现算的还是当时存下来的——历史周有意不重算，否则今天库里又坏了两张凭据，上周的周报就跟着变样了。

只读：不写库、不发通知、不联网；只回传账号别名 / 平台 / 状态码 / 日期，不回传任何令牌与凭据路径。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from ..services import credential_weekly_job, credential_weekly_view
from ..web import ApiError, endpoint


def _week_start(raw: str) -> str:
    """archived 参数 → 该周**周一**的 ISO 日期（给周内任意一天都归到那一周）。"""
    text = str(raw or "").strip()
    try:
        day = date.fromisoformat(text[:10])
    except ValueError:
        raise ApiError(422, "archived 应为 ISO 日期（该周任意一天，例如 2026-12-24），收到的是 "
                            + repr(text)) from None
    return (day - timedelta(days=day.weekday())).isoformat()


@endpoint("/api/credentials/weekly")
def credentials_weekly(request, body: dict):
    """凭据健康周报：{source, markdown, markdown_en, headline, blocks, ...}。"""
    raw_archived = (request.query_params.get("archived") or "").strip()
    if raw_archived:
        start = _week_start(raw_archived)
        entry = credential_weekly_job.archived(start)
        if entry is None:
            raise ApiError(404, f"没有 {start} 这一周的周报存档：每周一由定时作业生成，"
                                f"可在作业区看「凭据健康周报存档」")
        return credential_weekly_view.archived_view(entry)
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


@endpoint("/api/credentials/weekly/history")
def credentials_weekly_history(request, body: dict):
    """最近 N 周（默认 12）的周报存档清单：面板历史周下拉取这里。只读、只回摘要。"""
    raw = (request.query_params.get("limit") or "").strip()
    limit = credential_weekly_job.KEEP_DEFAULT
    if raw:
        try:
            limit = int(raw)
        except ValueError:
            raise ApiError(422, "limit 应为整数，收到的是 " + repr(raw)) from None
    return credential_weekly_job.history(limit)
