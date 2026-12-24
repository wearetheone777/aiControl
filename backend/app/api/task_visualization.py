"""任务可视化统一 API：三平台总览（只读聚合，写操作仍走各自平台已有的 run 接口）。"""
from __future__ import annotations

from ..services import task_visualization
from ..web import endpoint, query_int


@endpoint("/api/task-visualization")
def tasks_visualization(request, body: dict):
    days = query_int(request, "days") or 7
    refresh = request.query_params.get("refresh") == "1"
    platform = (request.query_params.get("platform") or "").strip() or None
    return task_visualization.overview(days=days, refresh=refresh, platform=platform)
