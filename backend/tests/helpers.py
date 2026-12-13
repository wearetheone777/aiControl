"""测试公用的小工具：平台响应回放器、假 JWT、base64。"""
import base64
import json
import urllib.parse

import httpx


def demo(cred: dict) -> dict:
    """给演示数据补上显式标记。豆包、智谱清言这类平台已经实装真实签到，凭据里不带 "mock": true 不会走演示适配器。"""
    if isinstance(cred, dict) and "points" in cred and "mock" not in cred:
        return {**cred, "mock": True}
    return cred


class Fake:
    """按 (方法, 路径) 依次回放预设响应，并记下实际发出的请求。队列只剩最后一个时反复用它。

    每个预设是 (HTTP 状态码, 响应体)：dict 回 JSON，str 回纯文本，Exception 直接抛出（模拟断网）。
    请求记成 (方法, 主机, 路径, 请求头, 请求体, 查询串)。
    """

    def __init__(self, routes: dict):
        self.routes = {key: list(value) for key, value in routes.items()}
        self.requests = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.host, request.url.path,
                              {k.lower(): v for k, v in request.headers.items()}, request.content,
                              request.url.query.decode("latin-1")))
        queue = self.routes.get((request.method, request.url.path))
        assert queue is not None, f"未预设的请求：{request.method} {request.url}"
        status, body = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(body, Exception):
            raise body
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)

    def paths(self):
        return [row[2] for row in self.requests]

    def headers(self, index=0):
        return self.requests[index][3]

    def query(self, index=0) -> dict:
        """第 index 个请求的查询串，已解成字典。"""
        return dict(urllib.parse.parse_qsl(self.requests[index][5]))


def jwt(**payload):
    """一个只有 payload 段有效的假 JWT，够适配器读 exp / uid 用。"""
    segment = lambda obj: base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")
    return f"{segment({'alg': 'none'})}.{segment(payload)}.sig"


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()
