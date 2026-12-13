"""HTTP 之外的通道：接管桌面客户端（CDP）、界面点击（GUI）、进程密钥与本机 RPC。

各模块都能在没有任何客户端的宿主上导入和调用，只是如实返回"不支持 / 没装"；
宿主支持哪些通道见 services/host.py 的能力矩阵。只用标准库和已有的 cryptography，
不引入 Playwright，也不下载浏览器内核。
"""
from __future__ import annotations


class ChannelError(Exception):
    """通道走不下去。code 是稳定的英文标识，适配器据此决定要不要重试、面板据此给提示。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message
