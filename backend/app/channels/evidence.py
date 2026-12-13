"""通道操作的截图留证：data/screenshots/<日期>/<名字>-<时分秒>.png，保留 7 天。

每次经客户端通道执行的动作用完都截一张图：操作失败时（找不到入口、点了没反应、被弹窗挡住）
先看图再判断是客户端改版还是账号问题。按日期分目录，清理时只看目录名，不用逐个读文件时间。
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from .. import config

RETENTION_DAYS = 7
_SAFE = re.compile(r"^[A-Za-z0-9._-]{1,60}$")


def root() -> Path:
    return config.DATA_DIR / "screenshots"


def save(png: bytes, label: str) -> str | None:
    """存一张截图，返回相对 root() 的路径（正斜杠）。名字不合法或写不进去时返回 None：留证失败不影响动作本身。"""
    if not png or not _SAFE.match(label or ""):
        return None
    folder = root() / config.today().isoformat()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        name = f"{label}-{time.strftime('%H%M%S')}-{int(time.time() * 1000) % 1000:03d}.png"
        (folder / name).write_bytes(png)
    except OSError:
        return None
    prune()
    return f"{config.today().isoformat()}/{name}"


def resolve(relative: str) -> Path | None:
    """把 save() 给的路径还原成文件路径；不是这个目录下的文件返回 None（接口用它防目录穿越）。"""
    if not isinstance(relative, str) or "\\" in relative or ".." in relative.split("/") or not relative.endswith(".png"):
        return None
    try:
        path = (root() / relative).resolve()
        path.relative_to(root().resolve())
    except (OSError, ValueError):
        return None
    return path if path.is_file() else None


def prune(days: int = RETENTION_DAYS) -> int:
    """删掉 days 天前的截图目录，返回删了几个目录。"""
    removed = 0
    cutoff = time.mktime((time.localtime(time.time() - days * 86400))[:9])
    try:
        folders = [p for p in root().iterdir() if p.is_dir() and re.match(r"^\d{4}-\d{2}-\d{2}$", p.name)]
    except OSError:
        return 0
    for folder in folders:
        try:
            if folder.stat().st_mtime < cutoff:
                for item in folder.iterdir():
                    item.unlink()
                folder.rmdir()
                removed += 1
        except OSError:
            continue               # 被占用或正在写：下次再清
    return removed


def public_url(relative: str) -> str:
    return f"/api/screenshots?path={relative}"
