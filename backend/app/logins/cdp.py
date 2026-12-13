"""兼容层：调试协议客户端在 P7 移到了 app/channels/cdp.py（通道层不只给登录用），这里保留原来的导入路径。"""
from ..channels.cdp import Cdp, CdpError, WebSocket, _GUID  # noqa: F401
