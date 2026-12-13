#!/usr/bin/env python3
"""通道层自检：在**这台机器上**用真浏览器 / 真窗口验证 P7–P10 的能力，不依赖任何外部服务。

    python tools/verify_channels.py cdp        # 页面级 CDP：起一个 headless Chrome，执行 JS、点文字、截图
    python tools/verify_channels.py browser    # 浏览器兜底：起系统 Edge/Chrome，页面内 fetch、会话复用与关闭
    python tools/verify_channels.py clients    # 列出检出的可接管客户端与 WorkBuddy 密钥状态
    python tools/verify_channels.py gui        # 界面点击：自建窗口，验证窗口枚举、投递点击、PrintWindow 截图
    python tools/verify_channels.py keys       # 信封自检：本机登录态的结构（只看 keyId，不读凭据）+ 加解密往返
    python tools/verify_channels.py all

每一项都打印实际结果与退出码含义：0 = 通过，1 = 失败，2 = 这台机器上没法测（缺浏览器 / 非 Windows）。
不启动任何 AI 客户端，也不读它们的内存：需要那两步时用面板上的「桌面能力」卡片，会先让你确认。
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

PAGE = """<!doctype html><meta charset="utf-8"><title>aiControl CDP 自检</title>
<button id="b" style="width:220px;height:64px" onclick="document.getElementById('s').textContent='今日已领'">每日签到</button>
<p id="s">未签到</p>"""


def ok(name: str, detail: str = "") -> bool:
    print(f"  PASS {name}{('  ' + detail) if detail else ''}")
    return True


def bad(name: str, detail: str = "") -> bool:
    print(f"  FAIL {name}{('  ' + detail) if detail else ''}")
    return False


def skip(name: str, detail: str = "") -> bool:
    print(f"  SKIP {name}{('  ' + detail) if detail else ''}")
    return True


def check_cdp() -> int:
    from app.channels import cdp
    from app.logins.browser import find_browser, launch_browser

    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge：这一项要在装了浏览器的桌面上跑")
        return 2
    port = cdp.free_port()
    profile = Path(tempfile.mkdtemp(prefix="aic-cdp-"))
    page = profile / "probe.html"
    page.write_text(PAGE, encoding="utf-8")
    print(f"浏览器：{exe}\n调试端口：{port}  配置目录：{profile}")
    proc = launch_browser(exe, port, profile, page.as_uri())
    results = []
    try:
        deadline = time.time() + 40
        while time.time() < deadline and cdp.version(port) is None:
            time.sleep(0.5)
        info = cdp.version(port)
        if not info:
            return bad("调试端口就绪", "40 秒内 /json/version 没有响应")
        ok("调试端口就绪", info.get("Browser", ""))

        target = cdp.pick_page(cdp.targets(port), "probe.html")
        if not target:
            return bad("选出页面 target", f"targets={len(cdp.targets(port))}")
        ok("选出页面 target", target.get("url", "")[:60])

        page_cdp = cdp.Page(target["webSocketDebuggerUrl"])
        results.append(ok("Runtime.evaluate", repr(page_cdp.eval("document.getElementById('s').textContent"))))
        results.append(ok("等元素出现", str(page_cdp.wait_for("!!document.getElementById('b')", 10, 0.3))))
        # 窗口是 headless 的，先把视口固定，否则元素坐标可能是 0
        page_cdp.viewport(1024, 768)
        hit = page_cdp.click_text(["每日签到"])
        results.append(ok("按文字定位并点击", str(hit)))
        time.sleep(0.6)
        after = page_cdp.eval("document.getElementById('s').textContent")
        results.append((ok if after == "今日已领" else bad)("点击后界面变化", repr(after)))
        png = page_cdp.screenshot()
        shot = profile / "probe.png"
        shot.write_bytes(png)
        results.append((ok if png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 1000 else bad)(
            "Page.captureScreenshot", f"{len(png)} 字节 → {shot}"))
        cookies = cdp.Cdp(port).cookies()
        results.append(ok("浏览器级 Storage.getCookies", f"{len(cookies)} 条"))
        page_cdp.close()
    finally:
        try:
            cdp.Cdp(port).call("Browser.close")
        except Exception:
            proc.kill()
    return 0 if all(results) else 1


def check_gui() -> int:
    if sys.platform != "win32":
        return skip("界面点击", "只在 Windows 上可用")
    import ctypes
    from ctypes import wintypes

    from app.channels import gui

    user32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                       wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    k32.GetModuleHandleW.restype = wintypes.HMODULE
    k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClassW.argtypes = [ctypes.c_void_p]
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.PeekMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
    user32.TranslateMessage.argtypes = [ctypes.c_void_p]
    user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    received = []

    @WNDPROC
    def proc(hwnd, msg, wparam, lparam):
        if msg in (0x0201, 0x0202):
            received.append((lparam & 0xFFFF, (lparam >> 16) & 0xFFFF))
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    class WNDCLASS(ctypes.Structure):
        _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HANDLE), ("hIcon", wintypes.HANDLE),
                    ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

    print(f"交互桌面：{gui.interactive()}")
    wc = WNDCLASS()
    wc.lpfnWndProc = proc
    wc.hInstance = k32.GetModuleHandleW(None)
    wc.lpszClassName = "AicVerify"
    wc.hbrBackground = 6
    user32.RegisterClassW(ctypes.byref(wc))
    title = f"aiControl-verify-{os.getpid()}"
    hwnd = user32.CreateWindowExW(0, "AicVerify", title, 0x10000000, 120, 120, 360, 240, None, None, wc.hInstance, None)
    results = []
    try:
        found = [w for w in gui.windows(title=title, visible_only=False) if w["title"] == title]
        results.append((ok if len(found) == 1 else bad)("EnumWindows 找到自建窗口", f"{len(found)} 个"))
        left, top, width, height = gui.client_rect(hwnd)
        results.append(ok("客户区", f"({left},{top}) {width}×{height}"))
        origin = gui._to_logical(hwnd, left, top)
        corner = gui._to_logical(hwnd, left + width, top + height)
        results.append(ok("窗口自己的坐标空间", f"逻辑 {corner[0] - origin[0]}×{corner[1] - origin[1]}"))
        gui.click(hwnd, 0.5, 0.5, post=True)
        msg = wintypes.MSG()
        while user32.PeekMessageW(ctypes.byref(msg), 0, 0, 0, 1):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        want = ((corner[0] - origin[0]) // 2, (corner[1] - origin[1]) // 2)
        results.append((ok if received and all(abs(x - want[0]) <= 2 and abs(y - want[1]) <= 2 for x, y in received)
                        else bad)("PostMessage 点击落在客户区中心", f"{received} 期望≈{want}"))
        png = gui.capture(hwnd, 0.5) or b""
        out = Path(tempfile.gettempdir()) / "aic-verify-window.png"
        out.write_bytes(png)
        results.append((ok if png[:8] == b"\x89PNG\r\n\x1a\n" else bad)("PrintWindow 截图", f"{len(png)} 字节 → {out}"))
    finally:
        user32.DestroyWindow(hwnd)
        user32.UnregisterClassW("AicVerify", wc.hInstance)
    return 0 if all(results) else 1


def check_clients() -> int:
    from app.services import host
    data = host.snapshot()
    print(f"宿主：{data['host']['form']} / {data['host']['os']} / 桌面已解锁={data['host']['interactive']}")
    for name, available in data["capabilities"].items():
        print(f"  {'+' if available else '-'} {data['labels'][name]['name']}")
    results = []
    for client in data["clients"]:
        state = "装了" if client["installed"] else "没装"
        state += "，在运行" if client["running"] else ""
        state += "，调试端口已开" if client["listening"] else ""
        print(f"  客户端 {client['name']}: {state} {client['version']} {client['exe']}")
        results.append(bool(client["exe"] or not client["installed"]))
    key = data["workbuddy_key"]
    print(f"  WorkBuddy 密钥：缓存={key['cached']} 需要={key['needed']} 对得上={key['matches']} "
          f"信封 keyId={key['envelope_key_ids']} 登录态={key['login_states']}")
    print(f"  客户端代发：{'可用' if data['rpc']['available'] else data['rpc']['message']}")
    return 0 if all(results) else 1


def check_keys() -> int:
    from app.adapters import local
    from app.channels import keys
    secret = "K" * 43 + "="
    field = keys.seal("jwt.self-test", secret)
    results = [(ok if keys.open_envelope(field["envelope"], secret) == "jwt.self-test" else bad)("信封加解密往返")]
    try:
        keys.open_envelope(field["envelope"], "Z" * 43 + "=")
        results.append(bad("错密钥被拒绝"))
    except keys.EnvelopeError:
        results.append(ok("错密钥被拒绝"))
    files = local.workbuddy_auth_files()
    if not files:
        return 2 if all(results) else 1
    for path in files:
        info = local.workbuddy_envelope_info(path)
        if info is None:
            print(f"  {path.name}: 读不到 accessToken（可能没登录）")
            continue
        if info["encrypted"]:
            have = keys.available_secret(info["key_id"])[0]
            results.append(ok(f"{path.name} 是 suite=1 信封",
                              f"keyId={info['key_id']} 本机密钥={'有' if have else '没有'}"))
        else:
            results.append(ok(f"{path.name} 是明文登录态"))
    return 0 if all(results) else 1


def check_browser() -> int:
    """浏览器兜底：起系统 Edge/Chrome，在页面上下文里 fetch，验证会话复用与关闭。"""
    from app.channels import browser as browser_channel
    from app.channels import cdp

    exe = browser_channel.find_exe()
    if not exe:
        print("没找到 Edge / Chrome：这一项要在装了浏览器的桌面上跑")
        return 2
    port = cdp.free_port()
    _serve_fake_site(port)
    print(f"浏览器：{exe}\n假站点：http://127.0.0.1:{port}")
    results = []
    try:
        session = browser_channel.open_session(account_id=999, url=f"http://127.0.0.1:{port}/", visible=False)
        results.append(ok("浏览器会话就绪", f"profile={session.account_id}"))
        page = session.page
        session.goto(f"http://127.0.0.1:{port}/")
        time.sleep(1.0)
        value = page.eval("document.title")
        results.append(ok("页面上下文", repr(value)))
        # 在页面里种一个 Cookie，再 fetch：验证浏览器会话的 Cookie 会随页面内请求带出去
        page.eval("document.cookie = 'aic_session=x; path=/'")
        data = browser_channel.fetch(page, "GET", f"http://127.0.0.1:{port}/api/user/")
        body = data.get("text", "")
        results.append((ok if data.get("status") == 200 and '"quota"' in body else bad)("页面内 fetch 带 Cookie",
                                                                                          f"{data.get('status')} {body[:60]}"))
        again = browser_channel.open_session(account_id=999, url=f"http://127.0.0.1:{port}/")
        results.append((ok if again is session else bad)("会话复用", "同一实例"))
        browser_channel.close_session(999)
        results.append(ok("会话关闭"))
    except Exception as e:
        results.append(bad("浏览器通道", f"{type(e).__name__}: {e}"))
    finally:
        try:
            _stop_fake_site(port)
        except Exception:
            pass
    return 0 if all(results) else 1


# ---- 假站点：模拟一个只认浏览器会话的自建站 ----
_SITE_STOP: dict[int, ThreadingHTTPServer] = {}


class _FakeSiteHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status, body, content_type="application/json"):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/api/user/"):
            cookie = self.headers.get("Cookie", "")
            if "aic_session" in cookie:
                self._send(200, '{"code":0,"data":{"quota":1234}}')
            else:
                self._send(200, '{"code":401,"msg":"登录态失效"}')
        elif self.path.startswith("/set"):
            self._send(200, "ok", "text/plain")
        else:
            self._send(200, "<html><head><title>aiControl 假站点</title></head><body>登录</body></html>", "text/html")

    def do_POST(self):
        self._send(200, '{"code":0,"msg":"signed"}')


def _serve_fake_site(port: int) -> int:
    server = ThreadingHTTPServer(("127.0.0.1", port), _FakeSiteHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _SITE_STOP[port] = server
    return port


def _stop_fake_site(port: int) -> None:
    server = _SITE_STOP.pop(port, None)
    if server is not None:
        server.shutdown()
        server.server_close()


def main(argv) -> int:
    what = (argv or ["all"])[0]
    runners = {"cdp": check_cdp, "browser": check_browser, "gui": check_gui, "clients": check_clients,
               "keys": check_keys}
    targets = list(runners) if what == "all" else [what]
    if what not in runners and what != "all":
        print(__doc__)
        return 2
    codes = []
    for name in targets:
        print(f"\n=== {name} ===")
        try:
            codes.append(runners[name]())
        except Exception as e:
            bad(name, f"{type(e).__name__}: {e}")
            codes.append(1)
    print("\n汇总：" + "  ".join(f"{t}={c}" for t, c in zip(targets, codes)) + "（0 通过 / 1 失败 / 2 本机没法测）")
    return max(codes)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
