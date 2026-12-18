"""运行环境自检接口：GET /api/doctor。

multi 模式下只允许管理员，因为检查会读出本机客户端、数据目录和密钥状态。
single 模式与 CLI 共用 services/doctor.py，返回结构完全一致。
"""
from __future__ import annotations

from ..services import doctor
from ..web import endpoint


@endpoint("/api/doctor", admin=True)
def run(request, body: dict):
    return doctor.run()
