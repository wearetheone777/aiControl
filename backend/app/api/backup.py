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
