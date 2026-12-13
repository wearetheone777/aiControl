"""登录辅助的公共约定。

一次"打开浏览器登录"是一个 LoginFlow：start() 准备好并给出要在浏览器打开的地址，
之后前端按 session_id 轮询 poll()，直到拿到凭据（ok）或失败。登录只负责拿到凭据，
写进哪个账号由 services/login_service 决定。
"""
from __future__ import annotations

import threading
import time

PENDING, OK, FAILED = "pending", "ok", "failed"
WAIT_SECONDS = 300


class LoginError(Exception):
    """登录流程走不下去：参数不对、浏览器起不来、平台拒绝。"""


class LoginFlow:
    platform = ""
    kind = ""            # oauth：本机回调；device：设备码轮询；cookie：登录窗口读 Cookie

    def __init__(self, wait: int = WAIT_SECONDS):
        self.url = ""
        self.hint = "在浏览器里完成登录"
        self.deadline = time.time() + wait
        self.account_id = None      # 写进哪个账号（None = 新建）；由 services/login_service 填
        self.alias = ""
        self._lock = threading.Lock()
        self._outcome = None         # 已经收到的回调 / 平台答复
        self._cancelled = False
        self._closed = False

    def start(self) -> None:
        """准备就绪（起回调监听、申请设备码、开登录窗口）。完成后 self.url 是要在浏览器打开的地址。"""
        raise NotImplementedError

    def poll(self) -> dict:
        """{"status": pending|ok|failed, "message": ..., "credential": {...}|None, "label": 显示名|None}"""
        if self._cancelled:
            return {"status": FAILED, "message": "已取消"}
        with self._lock:
            outcome = self._outcome
        if outcome is None:
            if time.time() > self.deadline:
                self.close()
                return {"status": FAILED, "message": "等待登录超时，请重新发起"}
            return {"status": PENDING, "message": self.hint}
        try:
            return self.finish(outcome)
        except LoginError as e:
            self.close()
            return {"status": FAILED, "message": str(e)}

    def finish(self, outcome) -> dict:
        """把回调 / 平台答复换成凭据。"""
        raise NotImplementedError

    def deliver(self, outcome) -> None:
        """回调线程把结果交进来。"""
        with self._lock:
            if self._outcome is None:      # 只认第一次
                self._outcome = outcome

    def submit(self, value: str) -> None:
        """浏览器和本程序不在同一台机器时，把地址栏里的回调链接粘回来。"""
        raise LoginError(f"{self.platform} 的浏览器登录不支持粘贴回调链接")

    def cancel(self) -> None:
        self._cancelled = True
        self.close()

    def close(self) -> None:
        """释放端口、进程等资源。幂等。"""
        self._closed = True

    def open_browser(self) -> None:
        import webbrowser
        webbrowser.open(self.url)
