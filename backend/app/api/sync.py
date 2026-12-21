"""F104 云端同步（WebDAV / S3 兼容对象存储）API：配置、测试连接、立即同步、列出云端备份、从云端还原。

多用户模式下只有管理员能用（同步设置是这台设备的配置，同步的是整库）；每次改动、上传、还原都进审计。
同步口令、WebDAV 密码和 S3 Secret Key 只写不读：GET 配置时只返回「是否已设置」。
"""
from __future__ import annotations

from ..services import auth, sync_service
from ..web import ApiError, endpoint


def _ip(request):
    return auth.ip_of(request)


def _fail(e: Exception) -> ApiError:
    if isinstance(e, sync_service.SyncError):
        return ApiError(502 if e.remote else 422, str(e))
    return ApiError(500, str(e))


@endpoint("/api/sync/config", methods=("GET", "PUT"), admin=True)
def sync_config(request, body: dict):
    """GET 读配置（密钥只给是否已设置）；PUT 保存。PUT 的 body 可以只带要改的键。"""
    if request.method == "GET":
        return {"ok": True, "data": sync_service.public_config()}
    try:
        data = sync_service.save_config(body)
    except sync_service.SyncError as e:
        raise _fail(e) from None
    auth.audit("sync.config", "修改云端同步配置", user=getattr(request.state, "user", None), ip=_ip(request))
    return {"ok": True, "message": "云端同步配置已保存", "data": data}


@endpoint("/api/sync/test", methods=("POST",), admin=True)
def sync_test(request, body: dict):
    """测试连接：body 里可以带还没保存的配置（密钥留空沿用已保存的）；WebDAV 目录不在就建，S3 列一下桶。"""
    out = sync_service.check(conf=sync_service.config_with(body))
    auth.audit("sync.test", "测试同步连接：" + ("成功" if out["ok"] else "失败"),
               user=getattr(request.state, "user", None), ip=_ip(request))
    return {**out, "data": out}


@endpoint("/api/sync/upload", methods=("POST",), admin=True)
def sync_upload(request, body: dict):
    """立即做一份口令加密的备份并上传（和定时作业走同一个函数）。"""
    out = sync_service.upload()
    auth.audit("sync.upload", "立即同步：" + ("成功 " if out["ok"] else "没有上传 ") + out["message"],
               user=getattr(request.state, "user", None), ip=_ip(request))
    return {**out, "data": out}


@endpoint("/api/sync/list", methods=("GET",), admin=True)
def sync_list(request, body: dict):
    try:
        files = sync_service.list_remote()
    except sync_service.SyncError as e:
        raise _fail(e) from None
    return {"ok": True, "data": {"files": files, "keep": sync_service.public_config()["keep"]}}


@endpoint("/api/sync/restore", methods=("POST",), admin=True)
def sync_restore(request, body: dict):
    """{"filename": "aicontrol-sync-….json", "mode": "merge|replace"}：取回云端备份并还原。"""
    filename = str(body.get("filename") or "")
    mode = str(body.get("mode") or "merge")
    if mode not in ("merge", "replace"):
        raise ApiError(422, "mode 只能是 merge 或 replace")
    try:
        summary = sync_service.restore(filename, mode)
    except sync_service.SyncError as e:
        raise _fail(e) from None
    except Exception as e:                  # backup_service.BackupError 等还原过程中的问题
        raise ApiError(422, str(e)) from None
    auth.audit("sync.restore", f"从云端备份还原（{mode}）：{filename}", user=getattr(request.state, "user", None),
               ip=_ip(request))
    return summary
