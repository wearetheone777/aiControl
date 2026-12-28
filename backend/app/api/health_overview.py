"""账号健康总览接口（GET /api/health/accounts）。

一张表看每个账号的健康度：凭据状态 / 最后成功鉴权 / 近 N 天签到成功率 / 最近余额与来源 /
近 N 天到期额度 / 是否需要处理与一句话原因。聚合与判定在 services/account_health。

  ?sort=severity（默认，问题最重的排最前）| last_auth | name | platform
  ?days=1..90（默认 7；越界钳到范围内）

只回传结论与类型：绝不回传令牌、Cookie、密钥、凭据路径或 credential_ref。
"""
from __future__ import annotations

from ..services import account_health
from ..web import ApiError, endpoint, query_int


@endpoint("/api/health/accounts")
def health_accounts(request, body: dict):
    """账号健康总览（只读聚合，不联网、不改库）。"""
    raw = (request.query_params.get("sort") or "").strip() or None
    if raw is not None and raw.lower() not in account_health.SORTS:
        raise ApiError(422, f"sort 只支持 {' / '.join(account_health.SORTS)}")
    return account_health.overview(sort=raw, days=query_int(request, "days"))
