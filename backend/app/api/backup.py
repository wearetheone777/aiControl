"""备份 API：导出口令加密的备份文件、导入前先看内容、导入还原。"""
from __future__ import annotations

from ..services import backup_service
from ..web import ApiError, endpoint


def _error(e: Exception) -> ApiError:
    return ApiError(422 if isinstance(e, backup_service.BackupError) else 500, str(e))


@endpoint("/api/backup/export", methods=("POST",))
def export_backup(request, body: dict):
    """{"passphrase": "..."} → 备份信封（面板存成 .json 文件下载）。"""
    passphrase = str(body.get("passphrase") or "")
    try:
        envelope = backup_service.export(passphrase)
    except backup_service.BackupError as e:
        raise _error(e) from None
    unreadable = envelope["summary"]["unreadable"]
    return {"ok": True, "message": f"已导出：账号 {envelope['summary']['accounts']} 个、"
                                   f"设置 {envelope['summary']['settings']} 项、"
                                   f"自定义平台 {envelope['summary']['custom_platforms']} 个"
                                   + (f"；{unreadable} 个账号的凭据在本机解不开（数据目录换过机器？），"
                                      "还原后要重新填写" if unreadable else ""),
            "data": {"file": envelope, "filename": backup_service.filename()}}


@endpoint("/api/backup/preview", methods=("POST",))
def preview_backup(request, body: dict):
    """导入前先看这份备份里有什么、和当前库差多少，不写任何表。"""
    try:
        info = backup_service.preview(body.get("file") or {}, str(body.get("passphrase") or ""))
    except backup_service.BackupError as e:
        raise _error(e) from None
    return {"ok": True, "message": f"备份里有账号 {info['accounts']} 个", "data": info}


@endpoint("/api/backup/import", methods=("POST",))
def import_backup(request, body: dict):
    """{"file": 备份信封, "passphrase": "...", "mode": "merge|replace"} → 还原结果。"""
    mode = str(body.get("mode") or "merge")
    try:
        summary = backup_service.import_backup(body.get("file") or {}, str(body.get("passphrase") or ""), mode)
    except backup_service.BackupError as e:
        raise _error(e) from None
    return summary


@endpoint("/api/backup/auto", methods=("GET", "POST"), admin=True)
def auto_backups(request, body: dict):
    """GET 列出 backups/ 下的自动备份；POST 立即做一份自动备份。"""
    if request.method == "POST":
        try:
            out = backup_service.auto_backup()
        except OSError as e:
            raise ApiError(500, f"自动备份写入失败：{e}") from None
        return {"ok": True, "message": f"已生成自动备份 {out['filename']}（账号 {out['accounts']} 个"
                                       + (f"，清理旧备份 {len(out['removed'])} 份" if out["removed"] else "") + "）",
                "data": out}
    from ..services import settings as st
    return {"ok": True, "data": {"files": backup_service.list_backups(),
                                 "keep": backup_service.auto_keep(),
                                 "time": st.get("auto_backup_time") or ""}}


@endpoint("/api/backup/auto/restore", methods=("POST",), admin=True)
def restore_auto_backup(request, body: dict):
    """{"filename": "auto-....json", "mode": "replace|merge"} 从自动备份还原。"""
    filename = str(body.get("filename") or "")
    mode = str(body.get("mode") or "replace")
    try:
        summary = backup_service.restore_auto(filename, mode)
    except backup_service.BackupError as e:
        raise _error(e) from None
    return summary
