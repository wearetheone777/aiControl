"""这份安装的固定标识：只在登录链接里代表"这台设备"。

第一次用到时生成一个 UUID，存进数据目录，之后一直用它——登录链接里的 machine_id 不随每次登录换新号。
本机装了对应客户端时优先用客户端自己的设备号（见 adapters.local），这里只是兜底。
"""
from __future__ import annotations

import os
import uuid

from .. import config

_cached = ""


def install_id() -> str:
    global _cached
    if _cached:
        return _cached
    path = config.DATA_DIR / "install-id"
    try:
        _cached = str(uuid.UUID(path.read_text(encoding="utf-8").strip()))
    except (OSError, ValueError):
        _cached = str(uuid.uuid4())
        try:
            # 先写临时文件再改名：别的过程读到半截内容时，上面会当成无效值重新生成
            tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            tmp.write_text(_cached, encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            pass                # 数据目录写不进去：退化为本次进程内固定
    return _cached
