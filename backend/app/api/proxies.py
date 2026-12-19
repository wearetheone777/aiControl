"""出站代理池 API（F42）：增删改查、启停、显式出口检测。"""
from __future__ import annotations

from ..services import proxy_service
from ..web import ApiError, endpoint


def _id(request) -> int:
    try:
        return int(request.path_params.get("proxy_id"))
    except (TypeError, ValueError):
        raise ApiError(404, "代理不存在") from None


@endpoint("/api/proxies", methods=("GET", "POST"))
def proxies(request, body: dict):
    if request.method == "GET":
        return proxy_service.list_proxies()
    try:
        return proxy_service.create(body)
    except ValueError as e:
        raise ApiError(422, str(e)) from None


@endpoint("/api/proxies/import", methods=("POST",))
def proxy_import(request, body: dict):
    try:
        return proxy_service.import_many(body)
    except ValueError as e:
        raise ApiError(422, str(e)) from None


@endpoint("/api/proxies/{proxy_id}", methods=("PUT", "DELETE"))
def proxy_item(request, body: dict):
    proxy_id = _id(request)
    try:
        if request.method == "DELETE":
            return proxy_service.delete(proxy_id)
        return proxy_service.update(proxy_id, body)
    except LookupError as e:
        raise ApiError(404, str(e)) from None
    except ValueError as e:
        raise ApiError(422, str(e)) from None


@endpoint("/api/proxies/{proxy_id}/test", methods=("POST",))
def proxy_test(request, body: dict):
    try:
        return proxy_service.probe(_id(request))
    except LookupError as e:
        raise ApiError(404, str(e)) from None
    except ValueError as e:
        raise ApiError(422, str(e)) from None
