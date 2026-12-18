"""登录会话登记表：进行中的浏览器登录都登记在这里，前端拿 session_id 来问进度。

只存内存：登录是一次性动作，进程重启后重做即可。
"""
from __future__ import annotations

import secrets
import threading

_LOCK = threading.Lock()
_FLOWS: dict[str, object] = {}


def register(flow) -> str:
    session_id = secrets.token_urlsafe(16)
    with _LOCK:
        _FLOWS[session_id] = flow
    return session_id


def get(session_id: str):
    with _LOCK:
        return _FLOWS.get(session_id)


def entries() -> list[tuple[str, object]]:
    """当前登记的全部会话（快照）。宿主登录的结论会留到面板来读，login_service 靠它清理没人读的。"""
    with _LOCK:
        return list(_FLOWS.items())


def drop(session_id: str) -> None:
    with _LOCK:
        flow = _FLOWS.pop(session_id, None)
    if flow is not None:
        flow.close()
