"""WorkBuddy 客户端的登录态加密（5.6.2 起）与本机 RPC（wbipc）。

三件事：
  一、信封    客户端把登录态里的 accessToken、refreshToken 等字段加密成
              {"$wbEncrypted": 1, "envelope": "<base64>"}。解开它要客户端编译期内嵌的静态密钥
              （所有安装相同，不是用户数据；磁盘上没有明文）。
  二、密钥    四个来源：环境变量 → 缓存（DPAPI 加密后存 data/）→ 运行中客户端的进程内存 →
              带 --inspect 启动客户端让它自己交出来。后两个要用户逐次确认才做（services 层把关）。
  三、wbipc   运行中的客户端在本机开的 RPC 服务：用它自己的登录态代发 HTTP 请求，完全不接触凭据。

事实来源（均为 MIT，版权声明见仓库根目录的 THIRD-PARTY-NOTICES.md）：
  gaoren7716-lab/gaoren-workbuddy-checkin 的 scripts/wb_crypto.py、wbipc_client.py、references/api-notes.md
  LiSeafood/AiCheckin 的 extract_wbkey.mjs
代码为独立实现。2026-12-13 在本机 WorkBuddy 5.12.3 上核对过登录态文件的形状（只看结构、不看值）：
auth.accessToken / refreshToken 和 account.nickname 都是 suite=1 的信封，共用同一个 keyId。

纪律：密钥只在内存里参与解密，不写日志、不进接口返回；需要缓存时经 Windows DPAPI 加密
（换机器或换系统用户即失效）。读进程内存只用 PROCESS_QUERY_INFORMATION | PROCESS_VM_READ，
不申请写权限，也不调用任何写内存的接口。
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .. import config
from . import cdp, procs

# ---- 信封 ----
MARK = "$wbEncrypted"
SUITE = 1
_AAD_DOMAIN = b"WB-AAD\x00"
_FORMAT = b"WBEV1"
_SUITE = b"sym-v1"
_FRAMING_FIELD = 2
# 环境变量里直接给密钥（不想走内存扫描 / inspect 的用户）
ENV_KEYS = ("AICTRL_WB_ATREST_KEY", "WORKBUDDY_ATREST_KEY")
# 客户端进程名（国内版 / 国际版 / 旧名）
# 实测：安装目录里的主程序叫 WorkBuddy.exe，运行时的进程名却是 WorkBuddy-app.exe（5.12.3 本机核对）
PROCS = ("WorkBuddy.exe", "WorkBuddy-app.exe", "WorkBuddyAI.exe", "WorkBuddyAI-app.exe", "CodeBuddy.exe")

# ---- 内存扫描 ----
SCAN_BUDGET_MB = 768
SCAN_TIMEOUT = 75
_CHUNK = 4 << 20
_OVERLAP = 64
_MEM_COMMIT, _PAGE_GUARD = 0x1000, 0x100
_READABLE = {0x02, 0x04, 0x08, 0x20, 0x40, 0x80}
_MAX_ADDR = 0x7FFFFFFF0000
_PROCESS_QUERY_INFORMATION, _PROCESS_VM_READ, _PROCESS_QUERY_LIMITED_INFORMATION = 0x0400, 0x0010, 0x1000

# ---- inspect ----
INSPECT_FLAG = "--inspect="
INSPECT_HOST = "127.0.0.1"      # 调试口只绑回环：显式写死，不留给 Node 的默认值
INSPECT_EXPR = "JSON.stringify(process._linkedBinding('electron_browser_workbuddy_storage').loggerGet())"
INSPECT_FIELD = "atRestSecretKey"
INSPECT_TIMEOUT = 90

# ---- wbipc ----
PROTOCOL = 1
PIPE_REQUEST = "wb.request"
MAX_FRAME = 4 << 20
WBIPC_DIR = ".workbuddy"
CLIENT_ID = "aiControl"


class EnvelopeError(ValueError):
    """信封解不开：密钥不对、格式变了。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class SourceError(Exception):
    """取不到密钥，或 wbipc 用不了。code 是稳定的英文标识。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class WbipcError(Exception):
    """wbipc 握手或调用失败。"""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


# ====================================================================== 一、信封
def derive(secret: str) -> tuple[bytes, str]:
    """44 字符的密钥串 → (AES-256 密钥, keyId)。keyId 是密钥的 SHA-256 前 16 位十六进制。"""
    key = hashlib.sha256(secret.encode("utf-8")).digest()
    return key, hashlib.sha256(key).hexdigest()[:16]


def key_of(candidate: str) -> str:
    return derive(candidate)[1]


def looks_encrypted(value) -> bool:
    return isinstance(value, dict) and bool(value.get("envelope")) and value.get(MARK) in (1, True)


def peek(value) -> dict | None:
    """不解密，只看信封外层：{"suite": …, "key_id": …}。不是信封返回 None。"""
    if not looks_encrypted(value):
        return None
    try:
        inner = json.loads(base64.b64decode(value["envelope"]))
        return {"suite": inner.get("suite"), "key_id": str(inner.get("keyId") or "")}
    except (ValueError, TypeError, KeyError):
        raise EnvelopeError("format", "登录态里的加密信封格式无法识别") from None


def field_aad(key_id_hex: str) -> bytes:
    """字段框架的 AAD（54 字节）：域标识 + 版本 + 长度前缀的格式名、套件名、keyId + 框架类型 + 两个占位。"""
    def lp(part: bytes) -> bytes:
        return struct.pack(">I", len(part)) + part

    return b"".join((_AAD_DOMAIN, bytes([1]), lp(_FORMAT), lp(_SUITE), struct.pack(">I", 1), lp(key_id_hex.encode("ascii")),
                     bytes([_FRAMING_FIELD]), b"\x00", b"\x00"))


def open_envelope(envelope_b64: str, secret: str) -> str:
    """解开一条信封，返回明文（通常是 JWT）。先比 keyId 再解密：对不上说明客户端更新换了密钥。"""
    key, expected = derive(secret)
    try:
        inner = json.loads(base64.b64decode(envelope_b64))
        key_id, nonce = inner["keyId"], base64.b64decode(inner["nonce"])
        tag, ciphertext = base64.b64decode(inner["authTag"]), base64.b64decode(inner["ciphertext"])
    except (ValueError, TypeError, KeyError) as e:
        raise EnvelopeError("format", f"信封格式无法识别（{type(e).__name__}）") from None
    if inner.get("suite") != SUITE:
        raise EnvelopeError("suite", f"暂不支持的加密套件：{inner.get('suite')!r}")
    if key_id != expected:
        raise EnvelopeError("mismatch", "keyId 对不上：客户端更新后换了密钥，需要重新获取")
    try:
        plain = AESGCM(key).decrypt(nonce, ciphertext + tag, field_aad(key_id))
    except Exception:
        raise EnvelopeError("mismatch", "信封校验不通过：密钥不对，或文件被改动过") from None
    return plain.decode("utf-8")


def open_field(value, secret: str) -> str:
    """登录态里的一个字段：明文原样返回，信封就解开，都不是返回空串。"""
    if isinstance(value, str):
        return value
    if looks_encrypted(value):
        return open_envelope(value["envelope"], secret)
    return ""


def seal(text: str, secret: str) -> dict:
    """按信封格式加密一段文本（生成测试数据、P9 写回登录态时用）。"""
    key, key_id = derive(secret)
    nonce = os.urandom(12)
    sealed = AESGCM(key).encrypt(nonce, text.encode("utf-8"), field_aad(key_id))
    inner = {"suite": SUITE, "keyId": key_id, "nonce": _b64(nonce), "authTag": _b64(sealed[-16:]),
             "ciphertext": _b64(sealed[:-16])}
    return {MARK: 1, "envelope": _b64(json.dumps(inner, separators=(",", ":")).encode("utf-8"))}


# ====================================================================== DPAPI 缓存
_CACHE_FILE = "wb-atrest-key.dpapi"
_memory_cache: dict | None = None     # 没有 DPAPI 的系统上只在本次进程内有效


def cache_path() -> Path:
    return config.DATA_DIR / _CACHE_FILE


def _dpapi(protect: bool, data: bytes) -> bytes:
    """Windows DPAPI（当前用户）。先用 ctypes 直调；被安全防护拦下时改走 PowerShell 的 ProtectedData。"""
    if sys.platform != "win32":
        raise OSError("DPAPI 只在 Windows 上可用")
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    try:
        crypt = ctypes.WinDLL("crypt32", use_last_error=True)
        func = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
        func.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
        func.restype = wintypes.BOOL
        buffer = ctypes.create_string_buffer(data, len(data))
        source = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
        target = _Blob()
        # CRYPTPROTECT_UI_FORBIDDEN：不弹任何窗口
        if func(ctypes.byref(source), None, None, None, None, 0x01, ctypes.byref(target)):
            try:
                return ctypes.string_at(target.pbData, target.cbData)
            finally:
                ctypes.windll.kernel32.LocalFree(ctypes.cast(target.pbData, ctypes.c_void_p))
    except OSError:
        pass                        # 系统调用失败：换 PowerShell 再试
    method = "Protect" if protect else "Unprotect"
    script = ("$ErrorActionPreference='Stop';$d=[Convert]::FromBase64String([Console]::In.ReadToEnd());"
              f"[Convert]::ToBase64String([Security.Cryptography.ProtectedData]::{method}($d,$null,'CurrentUser'))")
    try:
        proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], input=_b64(data),
                              capture_output=True, text=True, timeout=30, **procs.hidden_options())
    except (OSError, subprocess.SubprocessError) as e:
        raise OSError(f"DPAPI 不可用（{type(e).__name__}）") from None
    if proc.returncode != 0 or not proc.stdout.strip():
        raise OSError("DPAPI 调用被拒绝")
    return base64.b64decode(proc.stdout.strip())


def cache_save(secret: str, source: str) -> dict:
    """把密钥缓存到数据目录。JSON 包一层是为了连 keyId、来源、时间一起存，读的时候先核对再解密。"""
    global _memory_cache
    record = {"secret": secret, "key_id": key_of(secret), "source": source, "saved_at": config.now().isoformat()}
    try:
        cache_path().write_bytes(_dpapi(True, json.dumps(record).encode("utf-8")))
    except OSError as e:
        record["storage"] = f"memory（{e}）"     # 存不了盘：至少这次进程内还能用
    _memory_cache = record
    return record


def cache_load() -> dict | None:
    """读出缓存的密钥；没有、解不开（换了机器或系统用户）、内容对不上都返回 None。"""
    global _memory_cache
    try:
        blob = cache_path().read_bytes()
    except OSError:
        return _memory_cache
    try:
        record = json.loads(_dpapi(False, blob).decode("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or not isinstance(record.get("secret"), str) or key_of(record["secret"]) != record.get("key_id"):
        return None
    _memory_cache = record
    return record


def cache_clear() -> None:
    global _memory_cache
    _memory_cache = None
    try:
        cache_path().unlink()
    except OSError:
        pass


def cache_info() -> dict:
    """给面板看的缓存状态，不带密钥。"""
    try:
        exists = cache_path().is_file()
    except OSError:
        exists = False
    record = cache_load()
    return {"cached": record is not None, "on_disk": exists, "key_id": (record or {}).get("key_id") or "",
            "source": (record or {}).get("source") or "", "saved_at": (record or {}).get("saved_at"),
            "storage": "dpapi" if exists else ("memory" if record else "none")}


# ====================================================================== 二、密钥来源
def available_secret(key_id: str | None = None) -> tuple[str | None, str]:
    """不用用户确认就能用的来源：环境变量 → 缓存。返回 (密钥, 来源)；都没有返回 (None, "")。

    给了 key_id 时只认对得上的（客户端更新换了密钥后，旧的缓存不能再拿去解新信封）。
    """
    for name in ENV_KEYS:
        value = (os.environ.get(name) or "").strip()
        if len(value) == 44 and (not key_id or key_of(value) == key_id):
            return value, "环境变量"
    record = cache_load()
    if record and (not key_id or record["key_id"] == key_id):
        return record["secret"], "本机缓存"
    return None, ""


def client_running(names=PROCS) -> bool:
    return bool(procs.running(names))


def acquire(key_id: str | None, channel: str = "auto", progress=None, scanner=None, inspector=None) -> dict:
    """取密钥并写进缓存。channel：memory（客户端在运行）/ inspect（客户端没在运行）/ auto（按是否在运行选）。

    这是"读另一个进程的内存"或"临时把客户端带调试口启动一次"的动作，调用方必须先取得用户确认。
    返回的字典里没有密钥本身：{"ok", "source", "key_id", "message", "steps"}。
    """
    say = progress or (lambda text: None)
    running = client_running()
    if channel == "auto":
        channel = "memory" if running else "inspect"
    started, steps = time.monotonic(), []

    def note(text: str) -> None:
        steps.append(text)
        say(text)

    try:
        if channel == "memory":
            note("在运行中的客户端进程内存里找密钥（只读，不写客户端的任何数据）")
            if not running:
                raise SourceError("client_not_running", "WorkBuddy 没在运行：内存扫描读的是运行中的客户端，请先打开它")
            secret = (scanner or from_memory)(key_id, progress=note)
            if not secret:
                raise SourceError("not_found", "在客户端进程内存里没有找到匹配这个 keyId 的密钥")
            source = "内存扫描"
        elif channel == "inspect":
            note("带 --inspect 启动一次客户端，让它自己交出密钥（只读，用完结束这个进程）")
            if running:
                raise SourceError("client_running", "WorkBuddy 正在运行：--inspect 只对首个实例生效，请先完全退出（托盘图标右键退出）")
            secret = (inspector or from_inspect)(key_id, progress=note)
            source = "--inspect"
        else:
            raise SourceError("bad_channel", f"不认识的取密钥方式：{channel}")
    except SourceError as e:
        return {"ok": False, "source": "", "key_id": key_id or "", "code": e.code, "channel": channel,
                "message": e.message, "steps": steps}
    record = cache_save(secret, source)
    return {"ok": True, "source": source, "key_id": record["key_id"], "channel": channel,
            "message": f"已取得密钥（来自{source}），keyId 校验通过，已加密缓存",
            "storage": record.get("storage", "dpapi"), "elapsed": round(time.monotonic() - started, 1), "steps": steps}


# ---- 内存扫描（仅 Windows）----
_B64_KEY = re.compile(rb"[A-Za-z0-9+/]{43}=")


def find_key(data: bytes, key_id: str | None) -> str | None:
    """在一段内存里找 44 字符的 base64 候选，用 keyId 校验。keyId 是 64 位，对得上就一定是对的。"""
    if not key_id:
        return None
    for match in _B64_KEY.finditer(data):
        candidate = match.group().decode("ascii")
        if key_of(candidate) == key_id:
            return candidate
    return None


if sys.platform == "win32":
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.VirtualQueryEx.restype = ctypes.c_size_t
    _k32.VirtualQueryEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
    _k32.ReadProcessMemory.restype = wintypes.BOOL
    _k32.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                       ctypes.c_void_p]
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]

    class _MemoryInfo(ctypes.Structure):
        _fields_ = [("BaseAddress", ctypes.c_void_p), ("AllocationBase", ctypes.c_void_p),
                    ("AllocationProtect", wintypes.DWORD), ("PartitionId", wintypes.WORD),
                    ("RegionSize", ctypes.c_size_t), ("State", wintypes.DWORD), ("Protect", wintypes.DWORD),
                    ("Type", wintypes.DWORD)]

    def scan_process(pid: int, key_id: str | None, budget: int, deadline: float, stop: threading.Event) -> str | None:
        """在一个进程的可读内存里找密钥。只读：PROCESS_QUERY_INFORMATION | PROCESS_VM_READ，拿不到就放弃这个进程。"""
        handle = _k32.OpenProcess(_PROCESS_QUERY_INFORMATION | _PROCESS_VM_READ, False, pid) \
            or _k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION | _PROCESS_VM_READ, False, pid)
        if not handle:
            return None
        address, scanned, tail = 0, 0, b""
        info = _MemoryInfo()
        try:
            while address < _MAX_ADDR:
                if time.monotonic() > deadline or scanned >= budget or stop.is_set():
                    return None
                if not _k32.VirtualQueryEx(handle, address, ctypes.byref(info), ctypes.sizeof(info)):
                    break
                base, size = int(info.BaseAddress or 0), int(info.RegionSize or 0)
                readable = (info.State == _MEM_COMMIT and not info.Protect & _PAGE_GUARD
                            and info.Protect & 0xFF in _READABLE and base and size)
                if readable:
                    offset = 0
                    while offset < size and scanned < budget:
                        want = min(_CHUNK, size - offset)
                        buffer = ctypes.create_string_buffer(want)
                        got = wintypes.DWORD(0)
                        if not _k32.ReadProcessMemory(handle, base + offset, buffer, want, ctypes.byref(got)) or not got.value:
                            break
                        data = tail + buffer.raw[:got.value]
                        found = find_key(data, key_id)
                        if found:
                            return found
                        tail = data[-_OVERLAP:]      # 块边界上的候选可能被切断，留一段接到下一块前面
                        scanned += got.value
                        offset += want
                following = base + size
                if following <= address:
                    break
                address = following
        finally:
            _k32.CloseHandle(handle)
        return None
else:
    def scan_process(*_args, **_kwargs) -> str | None:
        return None


def _client_pids(names) -> list[int]:
    table = procs.image_names()
    return sorted({pid for name in names if name for pid in table.get(str(name).lower(), [])}, reverse=True)


def from_memory(key_id: str | None, names=PROCS, budget_mb: int = SCAN_BUDGET_MB, timeout_s: int = SCAN_TIMEOUT,
                progress=None) -> str | None:
    """从运行中的客户端进程内存里取密钥（仅 Windows，同一个系统用户）。多进程并行：ReadProcessMemory 会释放 GIL。"""
    say = progress or (lambda text: None)
    pids = _client_pids(names)
    if not pids or sys.platform != "win32":
        return None
    say(f"扫描 {len(pids)} 个客户端进程（pid {'、'.join(str(pid) for pid in pids)}），最多 {timeout_s} 秒")
    stop, found = threading.Event(), []
    budget, deadline = budget_mb << 20, time.monotonic() + timeout_s
    with ThreadPoolExecutor(max_workers=min(4, len(pids))) as pool:
        for secret in pool.map(lambda pid: scan_process(pid, key_id, budget, deadline, stop), pids):
            if secret:
                stop.set()
                found.append(secret)
                break
    say("已找到密钥" if found else "扫描结束，没有找到")
    return found[0] if found else None


# ---- inspect ----
def _default_exe() -> str | None:
    from . import clients
    spec = clients.get("workbuddy") or {}
    return clients.exe_path(spec) if spec else None


def from_inspect(key_id: str | None, exe: str | None = None, port: int | None = None, timeout: float = INSPECT_TIMEOUT,
                 names=PROCS, progress=None, launcher=None, sleeper=None) -> str:
    """客户端完全退出后，带 --inspect 启动它，在主进程里调客户端自己的存储接口读出密钥，然后结束这个进程。

    整个过程只读：不改客户端的任何文件。必须先确认客户端没有在运行 —— --inspect 和调试端口一样只对首个实例生效。
    """
    say = progress or (lambda text: None)
    pause = sleeper or time.sleep
    exe = exe or _default_exe()
    if not exe:
        raise SourceError("client_missing", "没找到 WorkBuddy 客户端")
    if procs.running(names):
        raise SourceError("client_running", "WorkBuddy 正在运行：--inspect 只对首个实例生效，请先完全退出（托盘图标右键退出）")
    port = port or cdp.free_port()
    env = {key: value for key, value in os.environ.items() if key not in ("ELECTRON_RUN_AS_NODE", "NODE_OPTIONS")}
    options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "env": env,
               **procs.hidden_options()}
    say(f"带 --inspect={INSPECT_HOST}:{port} 启动 {Path(exe).name}")
    try:
        proc = (launcher or subprocess.Popen)([exe, f"{INSPECT_FLAG}{INSPECT_HOST}:{port}"], **options)
    except OSError as e:
        raise SourceError("launch_failed", f"客户端启动失败（{type(e).__name__}）") from None
    try:
        payload = _ask_inspector(proc, port, timeout, pause, say)
    finally:
        _stop_own_process(proc, names)
    secret = _secret_from_payload(payload)
    if key_id and key_of(secret) != key_id:
        raise SourceError("mismatch", "客户端交出的密钥和登录态里的 keyId 对不上：请在客户端里重新登录一次后再试")
    return secret


def _ask_inspector(proc, port: int, timeout: float, pause, say):
    """等 inspector 就绪并读出 payload。进程提前退出、调试口一直不起各给一个明确的原因。

    主进程的上下文可能还没建好（这时调用会抛异常或连接被拒），所以每 0.25 秒重试一次，每次重连：
    调试连接读超时后状态就不可信了，不复用。轮询间隔短一点，读到就立刻结束进程，调试口开放窗口更短。
    """
    deadline = time.monotonic() + timeout
    said = False
    while time.monotonic() < deadline:
        if isinstance(proc.poll(), int):
            raise SourceError("client_exited", "WorkBuddy 进程提前退出：这个版本的客户端可能不允许带 --inspect 启动")
        try:
            listing = cdp.http_json(port, "/json/list", timeout=3)
        except cdp.CdpError:
            listing = []
        target = next((item for item in listing if isinstance(item, dict) and item.get("webSocketDebuggerUrl")), None)
        if target:
            if not said:
                say(f"已连上主进程 inspector（{target.get('title') or 'node'}）")
                said = True
            try:
                value = _evaluate_once(target["webSocketDebuggerUrl"])
            except cdp.CdpError:
                value = None
            if value:
                return value
        pause(0.25)
    raise SourceError("inspector_timeout", f"{int(timeout)} 秒内没能从客户端读到密钥（调试口没起来，或存储接口一直不可用）")


def _evaluate_once(url: str):
    ws = cdp.WebSocket(url, 5.0)
    try:
        return _evaluate(ws)
    finally:
        try:
            ws.close()
        except cdp.CdpError:
            pass


def _evaluate(ws: cdp.WebSocket):
    """调一次 loggerGet()。上下文还没就绪时它会抛异常，这时返回 None 等下一轮。"""
    ws.send_text(json.dumps({"id": 1, "method": "Runtime.evaluate",
                             "params": {"expression": INSPECT_EXPR, "returnByValue": True}}))
    while True:
        reply = json.loads(ws.recv_text())
        if reply.get("id") == 1:
            break
    if reply.get("error") or reply.get("result", {}).get("exceptionDetails"):
        return None
    return ((reply.get("result") or {}).get("result") or {}).get("value")


def _secret_from_payload(value) -> str:
    """loggerGet() 返回的可能是 JSON 文本、也可能被再包了一层字符串：循环解到对象为止。"""
    payload = value
    for _ in range(3):
        if isinstance(payload, dict):
            break
        try:
            payload = json.loads(payload)
        except (TypeError, ValueError):
            break
    secret = payload.get(INSPECT_FIELD) if isinstance(payload, dict) else None
    if not isinstance(secret, str) or len(secret) != 44 or not secret.endswith("="):
        raise SourceError("no_secret", "客户端没有交出密钥：这个版本的客户端可能换了存储方式")
    return secret


def _stop_own_process(proc, names) -> None:
    """只结束我们自己拉起的进程；它带着的子进程没跟着退时，再按进程名收一次。"""
    try:
        proc.kill()
        proc.wait(timeout=5)
    except (OSError, AttributeError, subprocess.SubprocessError):
        pass
    if procs.running(names):
        procs.quit(names, "")


# ====================================================================== 三、wbipc
def endpoint_file() -> Path:
    """通道描述文件：<配置目录>/wbipc/endpoint.json，配置目录默认 ~/.workbuddy。客户端运行时才有。"""
    base = os.environ.get("WORKBUDDY_CONFIG_DIR") or str(Path.home() / WBIPC_DIR)
    return Path(procs.expand_path_template(base)) / "wbipc" / "endpoint.json"


def load_endpoint(path: Path | None = None) -> tuple[str, str]:
    """读通道描述文件，返回 (endpoint, ticket)。ticket 是本次会话的握手密钥，不是账号凭据。"""
    try:
        data = json.loads(Path(path or endpoint_file()).read_text(encoding="utf-8"))
        return str(data["endpoint"]), str(data["ticket"])
    except (OSError, ValueError, KeyError, TypeError):
        raise SourceError("no_endpoint", "WorkBuddy 客户端没有在运行（没找到 wbipc/endpoint.json）") from None


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def ticket_id(ticket: str) -> str:
    return hashlib.sha256(ticket.encode("utf-8")).hexdigest()[:16]


def proof(ticket: str, label: str, endpoint: str, client_nonce: str, server_nonce: str) -> str:
    """握手证明：HMAC-SHA256(key=ticket, 逐个字段做长度前缀后拼接)，base64url。"""
    parts = ["wbipc-c" if label == "client" else "wbipc-s", str(PROTOCOL), endpoint, client_nonce, server_nonce]
    transcript = b"".join(struct.pack(">I", len(part.encode("utf-8"))) + part.encode("utf-8") for part in parts)
    return _b64u(hmac.new(ticket.encode("utf-8"), transcript, hashlib.sha256).digest())


def _open_pipe(endpoint: str, timeout: float):
    """打开命名管道 / unix socket，返回一个带缓冲的二进制流（用 readline 按行取帧）。

    Windows 上必须用带缓冲的 open：buffering=0 得到的是裸 FileIO，没有 readline，而 read(n) 会等满 n 字节。
    """
    if sys.platform == "win32":
        return open(endpoint, "r+b")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    sock.connect(endpoint)
    return sock.makefile("rwb")


class WbipcClient:
    """连客户端的 wbipc 服务。帧是换行分隔的 UTF-8 JSON（没有长度前缀；同一客户端里的浏览器桥用的是长度前缀，别混）。

    命名管道是同步句柄，读的时候没法设超时，所以每次收发都放到线程里等；超时就关掉这条连接。
    opener(endpoint, timeout) 给一个可读写的二进制流（Windows 是管道文件，POSIX 是 unix socket），测试里换成回环连接。
    """

    def __init__(self, endpoint: str, ticket: str, timeout: float = 20.0, opener=None,
                 client_id: str = CLIENT_ID, version: str = ""):
        self.endpoint, self.ticket, self.timeout = endpoint, ticket, timeout
        self.client_id, self.version = client_id, version
        self._open = opener or _open_pipe
        self._io = None
        self._next_id = 0
        self.epoch = ""

    def _write(self, obj: dict) -> None:
        if self._io is None:
            self._io = self._open(self.endpoint, self.timeout)
        self._io.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        if hasattr(self._io, "flush"):
            self._io.flush()

    def _read_line(self) -> bytes:
        """按行取一帧。readline 会等到换行或连接关闭，所以调用方把它放在线程里等超时。"""
        line = self._io.readline()
        if not line:
            raise WbipcError("E_EOF", "连接被客户端关闭")
        if len(line) > MAX_FRAME:
            raise WbipcError("E_PROTOCOL_MISMATCH", "单帧过大")
        return line

    def _exchange(self, send: dict | None) -> dict:
        """发一帧（send 为 None 时只读），等到下一条非空回复。"""
        outcome: dict = {}
        error: list = []

        def work() -> None:
            try:
                if send is not None:
                    self._write(send)
                while True:
                    line = self._read_line()
                    if line.strip():
                        outcome["reply"] = json.loads(line.decode("utf-8"))
                        return
            except BaseException as e:            # 任何异常都要带回调用线程
                error.append(e)

        worker = threading.Thread(target=work, name="wbipc-io", daemon=True)
        worker.start()
        worker.join(self.timeout)
        if error:
            self.close()
            raise error[0]
        if "reply" not in outcome:
            self.close()
            raise WbipcError("E_TIMEOUT", f"客户端 {int(self.timeout)} 秒内没有回应")
        return outcome["reply"]

    def close(self) -> None:
        io, self._io = self._io, None
        if io is None:
            return

        def drop() -> None:
            try:
                io.close()
            except OSError:
                pass

        # 客户端卡住时，读线程还堵在 readline 上，close 也可能一起卡住：放到线程里等一小会儿，
        # 不把调用方（面板的请求线程）拖死
        worker = threading.Thread(target=drop, daemon=True)
        worker.start()
        worker.join(1.0)

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- 握手：session_hello → session_challenge → session_prove → session_hello_ack --
    def handshake(self) -> dict:
        client_nonce = _b64u(secrets.token_bytes(16))
        challenge = self._exchange({
            "type": "session_hello", "protocol_min": PROTOCOL, "protocol_max": PROTOCOL,
            "client_nonce": client_nonce, "ticket_id": ticket_id(self.ticket),
            "client": {"kind": "cli", "id": self.client_id, "version": self.version}})
        if challenge.get("type") == "session_hello_error":
            raise WbipcError("E_TICKET_INVALID",
                             f"ticket 被拒绝（{challenge.get('code')}）：客户端可能重启过，重新读 endpoint.json")
        if challenge.get("type") != "session_challenge":
            raise WbipcError("E_PROTOCOL_MISMATCH", f"期望 session_challenge，收到 {challenge.get('type')!r}")
        server_nonce = str(challenge.get("server_nonce") or "")
        if not hmac.compare_digest(str(challenge.get("server_proof") or ""),
                                   proof(self.ticket, "server", self.endpoint, client_nonce, server_nonce)):
            raise WbipcError("E_TICKET_INVALID", "服务端证明校验失败：连上的不是这个 ticket 对应的客户端")
        ack = self._exchange({"type": "session_prove",
                              "client_proof": proof(self.ticket, "client", self.endpoint, client_nonce, server_nonce)})
        if ack.get("type") == "session_hello_error":
            raise WbipcError("E_TICKET_INVALID", f"客户端拒绝了握手证明（{ack.get('code')}）")
        if ack.get("type") != "session_hello_ack":
            raise WbipcError("E_PROTOCOL_MISMATCH", f"握手未确认：{ack.get('type')!r}")
        self.epoch = str(ack.get("connection_epoch") or "")
        return ack

    # -- 调用 --
    def call(self, method: str, params: dict | None = None, mode: str | None = None) -> dict:
        self._next_id += 1
        frame = {"id": self._next_id, "method": method, "params": params or {}}
        if mode:
            frame["mode"] = mode
        reply = self._exchange(frame)
        while reply.get("id") != self._next_id:
            reply = self._exchange(None)         # 心跳等无关帧
        if "error" in reply:
            err = reply["error"] or {}
            raise WbipcError(str(err.get("code") or "E_INTERNAL"), str(err.get("message") or ""))
        return reply.get("result") or {}

    def get_pipe(self, name: str = PIPE_REQUEST) -> str:
        return str(self.call("broker/GetPipe", {"pipe": name}).get("channel") or "")

    def http(self, method: str, path: str, body: dict | None = None, query: dict | None = None, channel: str = "") -> dict:
        """让客户端代发一个请求，返回 {status, headers, body_b64}。鉴权由客户端附加，这里不传也不该传。

        path 必须是以 / 开头的相对路径，不能带 ? # ..；查询参数走 query（值要是字符串）。
        """
        params = {"method": method.upper(), "path": path}
        if query:
            params["query"] = {str(k): str(v) for k, v in query.items()}
        if body is not None:
            params["headers"] = {"content-type": "application/json"}
            params["body_b64"] = _b64(json.dumps(body, ensure_ascii=False).encode("utf-8"))
        return self.call(f"{channel or self.get_pipe()}/http.fetch", params, mode="call")


def available() -> tuple[bool, str]:
    """通道能不能用（只做握手，不发业务请求）。"""
    try:
        endpoint, ticket = load_endpoint()
        with WbipcClient(endpoint, ticket, timeout=8) as client:
            client.handshake()
        return True, "可用"
    except (SourceError, WbipcError, OSError, ValueError) as e:
        return False, getattr(e, "message", str(e))
