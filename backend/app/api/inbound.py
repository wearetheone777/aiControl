"""F98 入站回调的路由：POST /api/inbound/event（外部系统带 HMAC 签名调用，只读）。

不用 @endpoint 装饰器：签名要按收到的原始字节验，而 @endpoint 会先把 body 解析成 dict；
这里自己拿 request.body() 再交给 services.inbound.handle()。
这一条也不走面板令牌：web.TokenMiddleware 对 web.INBOUND_PATH 放行（single 的 X-AIC-Token、
multi 的会话令牌都不要求），改由 services.inbound 的验签把关。验签、时间窗、重放、限流与
动作白名单（ping / quota_card）都在 services/inbound.py。
"""
from __future__ import annotations

from starlette.responses import JSONResponse
from starlette.routing import Route

from ..services import inbound as inbound_service


async def inbound_event(request):
    raw = await request.body()
    source = request.client.host if request.client else "-"
    headers = {"x-aicontrol-timestamp": request.headers.get("x-aicontrol-timestamp", ""),
               "x-aicontrol-signature": request.headers.get("x-aicontrol-signature", "")}
    status, payload, extra = inbound_service.handle(headers, raw, source=source)
    return JSONResponse(payload, status_code=status, headers=extra or None)


def routes():
    return [Route("/api/inbound/event", inbound_event, methods=["POST"])]
