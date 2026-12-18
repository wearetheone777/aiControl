"""运行环境自检接口：GET /api/doctor 与 F88 诊断包导出 GET /api/diagnostics/export。

multi 模式下只允许管理员，因为检查会读出本机客户端、数据目录和密钥状态。
single 模式与 CLI 共用 services/doctor.py，返回结构完全一致。
"""
from __future__ import annotations

from starlette.responses import Response

from ..services import diagnostics, doctor
from ..web import endpoint


@endpoint("/api/doctor", admin=True)
def run(request, body: dict):
    return doctor.run()


@endpoint("/api/diagnostics/export", admin=True)
def export_diagnostics(request, body: dict):
    """F88：把自检报告、脱敏配置快照、数据统计与健康快照打成一个 zip 下载。"""
    data, filename = diagnostics.build_bundle()
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})
