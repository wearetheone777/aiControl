"""F76 运行日志 API：读最近的运行日志（内存缓冲优先）、清空。F95：内容在写盘前已经脱敏。

多用户模式下运行日志是宿主级数据（不分 owner），读取和清空都只给管理员；single 模式不限制。
"""
from __future__ import annotations

from .. import config
from ..services import auth, runlog
from ..web import ApiError, endpoint, query_int

LEVELS = ("", "all", "info", "warn", "error")


@endpoint("/api/runlog", admin=True)
def get_runlog(request, body: dict):
    """?q=关键词&level=info|warn|error&hours=最近 N 小时&limit=条数。level 是「至少这个级别」：warn 含 error。"""
    level = (request.query_params.get("level") or "").strip().lower()
    level = "warn" if level == "warning" else level
    if level not in LEVELS:
        raise ApiError(422, "level 只能是 info / warn / error")
    hours = query_int(request, "hours")
    limit = max(1, min(query_int(request, "limit", 200), 1000))
    return runlog.read(q=request.query_params.get("q") or "", level=level, hours=hours or None, limit=limit)


@endpoint("/api/runlog", methods=("DELETE",), admin=True)
def clear_runlog(request, body: dict):
    """清空内存缓冲、截断当前日志文件、删除轮转备份。"""
    removed = runlog.clear()
    runlog.info("runlog", f"运行日志已清空（删除轮转备份 {removed} 份）")
    if config.AUTH_MODE == "multi":
        auth.audit("runlog.clear", f"清空运行日志，删除轮转备份 {removed} 份",
                   user=getattr(request.state, "user", None), ip=auth.ip_of(request))
    return {"ok": True, "removed": removed, "message": f"运行日志已清空（删除轮转备份 {removed} 份）"}
