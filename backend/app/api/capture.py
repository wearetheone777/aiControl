"""F02 补：本地抓包代理接口（仅管理员）。

`POST /api/capture/start` 起一个只绑 127.0.0.1 的 HTTP 代理，`GET /api/capture/ca.pem` 下载本机 CA；
抓到的请求只在内存里，`POST /api/capture/draft` 复用 F08 的 HAR 猜测（凭据换成占位符）给出自定义平台草稿。
"""
from __future__ import annotations

from starlette.responses import Response

from ..services import capture_proxy
from ..web import ApiError, endpoint, query_int


def _port(body: dict) -> int:
    value = body.get("port", 0)
    if value is None:
        return 0
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 65535:
        raise ApiError(422, "port 要是 0–65535 的整数（0 = 自动挑空闲端口）")
    return value


def _max_flows(body: dict) -> int:
    value = body.get("max_flows", capture_proxy.DEFAULT_MAX_FLOWS)
    if value is None:
        return capture_proxy.DEFAULT_MAX_FLOWS
    if (not isinstance(value, int) or isinstance(value, bool)
            or not 1 <= value <= capture_proxy.MAX_FLOWS_LIMIT):
        raise ApiError(422, f"max_flows 要是 1–{capture_proxy.MAX_FLOWS_LIMIT} 的整数")
    return value


@endpoint("/api/capture/status", methods=("GET",), admin=True)
def capture_status(request, body: dict):
    return capture_proxy.status()


@endpoint("/api/capture/start", methods=("POST",), admin=True)
def capture_start(request, body: dict):
    hosts = body.get("hosts")
    try:
        return capture_proxy.start(hosts=hosts, port=_port(body), max_flows=_max_flows(body))
    except capture_proxy.CaptureError as e:
        raise ApiError(422, str(e)) from None
    except OSError as e:
        raise ApiError(409, f"抓包代理起不来：{e.strerror or e}") from None


@endpoint("/api/capture/stop", methods=("POST",), admin=True)
def capture_stop(request, body: dict):
    return capture_proxy.stop()


@endpoint("/api/capture/clear", methods=("POST",), admin=True)
def capture_clear(request, body: dict):
    count = capture_proxy.clear()
    return {"ok": True, "message": f"已清空抓到的 {count} 条请求", "cleared": count, **capture_proxy.status()}


@endpoint("/api/capture/flows", methods=("GET",), admin=True)
def capture_flows(request, body: dict):
    limit = query_int(request, "limit", 100)
    if limit is None or limit < 1:
        limit = 100
    return capture_proxy.flows(min(limit, capture_proxy.MAX_FLOWS_LIMIT))


@endpoint("/api/capture/draft", methods=("POST",), admin=True)
def capture_draft(request, body: dict):
    try:
        return capture_proxy.draft()
    except capture_proxy.CaptureError as e:
        raise ApiError(422, str(e)) from None
    except ValueError as e:
        raise ApiError(422, str(e)) from None


@endpoint("/api/capture/ca.pem", methods=("GET",), admin=True)
def capture_ca(request, body: dict):
    return Response(capture_proxy.ca_pem(), media_type="application/x-pem-file",
                    headers={"Content-Disposition": 'attachment; filename="aicontrol-capture-ca.pem"'})
