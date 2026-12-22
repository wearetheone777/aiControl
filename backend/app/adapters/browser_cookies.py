"""从本机浏览器配置目录只读读取站点登录 Cookie（Chrome / Edge / Chromium / Brave / Firefox）。

为什么需要它：千问办公网页端只认 qwenwork.cn 的 HttpOnly Cookie。此前只能靠浏览器扩展读，
本模块直接从本机浏览器配置里读（只读，不改浏览器文件），不装扩展也能导入。

各浏览器的存储：
  Chromium 系（Chrome / Edge / Chromium / Brave）
    <用户数据目录>/<配置>/Network/Cookies（SQLite；老版本在 <配置>/Cookies）。
    值加密：v10 / v11 = AES-256-GCM，密钥在 <用户数据目录>/Local State 的 os_crypt.encrypted_key
    （DPAPI 保护，仅 Windows 支持直接解）；v20 = App-Bound 加密（Chrome / Edge 127+），
    第三方解不开 —— 不复制配置，直接用该浏览器自己的配置目录无头跑一次目标站点，让它带着
    真实登录态发请求，用 NetLog 的请求头抓下它自己发出的 Cookie（临时 NetLog 读完即删）。
    注意：Chromium 运行期间 Cookie 库被独占锁定（Windows ERROR_SHARING_VIOLATION），
    读之前必须先完全退出浏览器；代码只读，不复制浏览器配置、不改浏览器文件，也不结束用户开着的浏览器。
  Firefox
    <配置目录>/cookies.sqlite，value 明文（moz_cookies 表）。

本模块不写日志、异常消息里不带 Cookie 值。
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .local import _CHROMIUM_EPOCH_OFFSET, _dpapi_unprotect, _read_json

BROWSER_NAMES = {"chrome": "Chrome", "edge": "Edge", "chromium": "Chromium", "brave": "Brave"}
SELF_READ_TIMEOUT = 45.0


class BrowserCookieError(Exception):
    """读不了 / 解不开某份浏览器登录态。

    code：browser_running（Cookie 库被运行中的浏览器锁着）/ app_bound（v20 加密且自解失败）/
          no_cookies（库里没有目标站点的 Cookie）/ error（其它）。
    """

    def __init__(self, message: str, code: str = "error"):
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass
class BrowserProfile:
    browser_id: str
    browser_name: str
    user_data: Path
    profile_dir: Path
    exe: str | None
    kind: str = "chromium"          # chromium | firefox

    @property
    def profile_name(self) -> str:
        if self.kind == "chromium":
            try:
                pref = _read_json(self.profile_dir / "Preferences")
                name = str(((pref.get("profile") or {}) if isinstance(pref, dict) else {}).get("name") or "").strip()
                if name:
                    return name
            except Exception:
                pass
        return self.profile_dir.name

    @property
    def id(self) -> str:
        """跨多次扫描稳定的标识（不暴露路径本身）。"""
        digest = hashlib.sha1(str(self.profile_dir).encode("utf-8")).hexdigest()[:8]
        return f"{self.browser_id}:{self.profile_dir.name}:{digest}"


# ---------------------------------------------------------------- 定位浏览器配置目录

def _chromium_roots(browser_id: str) -> list[Path]:
    home = Path.home()
    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
        mapping = {
            "chrome": [local / "Google" / "Chrome" / "User Data"],
            "edge": [local / "Microsoft" / "Edge" / "User Data"],
            "chromium": [local / "Chromium" / "User Data"],
            "brave": [local / "BraveSoftware" / "Brave-Browser" / "User Data"],
        }
    elif sys.platform == "darwin":
        support = home / "Library" / "Application Support"
        mapping = {
            "chrome": [support / "Google" / "Chrome"],
            "edge": [support / "Microsoft Edge"],
            "chromium": [support / "Chromium"],
            "brave": [support / "BraveSoftware" / "Brave-Browser"],
        }
    else:
        config = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
        mapping = {
            "chrome": [config / "google-chrome", config / "google-chrome-beta"],
            "edge": [config / "microsoft-edge", config / "microsoft-edge-beta"],
            "chromium": [config / "chromium"],
            "brave": [config / "BraveSoftware" / "Brave-Browser"],
        }
    return [path for path in mapping.get(browser_id, []) if path.is_dir()]


def _firefox_roots() -> list[Path]:
    home = Path.home()
    if sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
        roots = [appdata / "Mozilla" / "Firefox"]
    elif sys.platform == "darwin":
        roots = [home / "Library" / "Application Support" / "Firefox"]
    else:
        roots = [home / ".mozilla" / "firefox", home / "snap" / "firefox" / "common" / ".mozilla" / "firefox"]
    return [path for path in roots if path.is_dir()]


def _firefox_profiles(root: Path) -> list[Path]:
    container = root / "Profiles" if (root / "Profiles").is_dir() else root
    return sorted(p for p in container.iterdir() if p.is_dir() and (p / "cookies.sqlite").is_file())


def _chromium_profile_dirs(user_data: Path) -> list[Path]:
    out = []
    for profile in sorted(user_data.iterdir()):
        if not profile.is_dir():
            continue
        if (profile / "Network" / "Cookies").is_file() or (profile / "Cookies").is_file():
            out.append(profile)
    return out


def find_browser_exe(browser_id: str) -> str | None:
    """系统里这个浏览器的可执行文件（v20 自解时要用同一个浏览器无头启动）。"""
    candidates: list[str] = []
    if sys.platform == "win32":
        home = Path.home()
        local = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
        program = Path(os.environ.get("ProgramFiles") or r"C:\Program Files")
        program86 = Path(os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)")
        rel = {
            "chrome": ("Google/Chrome/Application/chrome.exe",),
            "edge": ("Microsoft/Edge/Application/msedge.exe",),
            "chromium": ("Chromium/Application/chrome.exe",),
            "brave": ("BraveSoftware/Brave-Browser/Application/brave.exe",),
        }.get(browser_id, ())
        for exe in rel:
            candidates += [str(program / exe), str(program86 / exe), str(local / exe)]
    elif sys.platform == "darwin":
        rel = {
            "chrome": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "edge": "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "chromium": "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "brave": "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        }.get(browser_id)
        candidates = [rel] if rel else []
    else:
        names = {
            "chrome": ("google-chrome", "google-chrome-stable"),
            "edge": ("microsoft-edge", "microsoft-edge-stable"),
            "chromium": ("chromium", "chromium-browser"),
            "brave": ("brave-browser", "brave"),
        }.get(browser_id, ())
        candidates = [shutil.which(name) or "" for name in names]
    return next((path for path in candidates if path and Path(path).is_file()), None)


def list_profiles() -> list[BrowserProfile]:
    """本机所有浏览器配置目录（Chromium 系 + Firefox）；不读取 Cookie 内容。"""
    out: list[BrowserProfile] = []
    for browser_id, name in BROWSER_NAMES.items():
        exe = find_browser_exe(browser_id)
        for user_data in _chromium_roots(browser_id):
            for profile in _chromium_profile_dirs(user_data):
                out.append(BrowserProfile(browser_id, name, user_data, profile, exe, "chromium"))
    for root in _firefox_roots():
        for profile in _firefox_profiles(root):
            out.append(BrowserProfile("firefox", "Firefox", root, profile, None, "firefox"))
    return out


# ---------------------------------------------------------------- Cookie 库读取

def cookies_db_path(profile_dir: Path) -> Path:
    new = profile_dir / "Network" / "Cookies"
    return new if new.is_file() else profile_dir / "Cookies"


def _is_locked(path: Path) -> bool:
    """Windows 上浏览器以独占共享模式打开 Cookie 库：别的进程连只读打开都失败。"""
    try:
        with open(path, "rb") as handle:
            handle.read(1)
        return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _site_matches(host: str, hosts) -> bool:
    name = str(host or "").lstrip(".").lower()
    return any(name == want.lower() or name.endswith("." + want.lower()) for want in hosts)


def _read_chromium_rows(profile: BrowserProfile) -> list[tuple]:
    """把 Cookies 库复制到临时目录再读（原库只读不动）；被浏览器锁着时抛 browser_running。"""
    src = cookies_db_path(profile.profile_dir)
    if _is_locked(src):
        raise BrowserCookieError(
            f"{profile.browser_name} 正在运行并独占 Cookie 数据库；请先完全关闭 {profile.browser_name} 再重试",
            "browser_running")
    tmp = Path(tempfile.mkdtemp(prefix="aic-browser-cookies-"))
    try:
        copy = tmp / "Cookies"
        try:
            shutil.copy2(src, copy)
        except PermissionError:
            raise BrowserCookieError(
                f"{profile.browser_name} 正在运行并独占 Cookie 数据库；请先完全关闭 {profile.browser_name} 再重试",
                "browser_running") from None
        except OSError as e:
            raise BrowserCookieError(f"读不到 {profile.browser_name} 的 Cookie 数据库（{type(e).__name__}）") from None
        for suffix in ("-wal", "-shm", "-journal"):
            side = src.with_name(src.name + suffix)
            if side.is_file():
                try:
                    shutil.copy2(side, tmp / ("Cookies" + suffix))
                except OSError:
                    pass
        try:
            conn = sqlite3.connect(str(copy))
            try:
                return conn.execute(
                    "SELECT host_key, name, value, encrypted_value, path, expires_utc FROM cookies").fetchall()
            finally:
                conn.close()
        except sqlite3.Error as e:
            raise BrowserCookieError(f"{profile.browser_name} 的 Cookie 数据库读不了（{type(e).__name__}）") from None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def chromium_key(user_data: Path, browser_name: str = "浏览器") -> bytes:
    """Chromium Cookie 的 os_crypt 密钥：Local State 里 encrypted_key 去掉 DPAPI 前缀后交给 DPAPI 解开。"""
    try:
        state = _read_json(user_data / "Local State")
    except Exception as e:
        raise BrowserCookieError(f"读不到 {browser_name} 的 Local State（{type(e).__name__}）") from None
    crypt = state.get("os_crypt") if isinstance(state, dict) else None
    try:
        blob = base64.b64decode((crypt or {}).get("encrypted_key") or "")
    except (TypeError, ValueError):
        blob = b""
    if blob[:5] != b"DPAPI":
        raise BrowserCookieError(
            f"{browser_name} 的 Local State 里没有可用的解密密钥（仅支持 Windows 上的 Chrome / Edge / Chromium / Brave）")
    try:
        return _dpapi_unprotect(blob[5:])
    except Exception as e:
        raise BrowserCookieError(f"解不开 {browser_name} 的 Cookie 密钥（{type(e).__name__}）") from None


def decrypt_v10(blob: bytes, key: bytes, host_key: str) -> str:
    """v10 / v11 Cookie：nonce(12) + AES-GCM 密文；新版浏览器在明文前加了 32 字节 host 哈希，要去掉。"""
    plain = AESGCM(key).decrypt(blob[3:15], blob[15:], None)
    digest = hashlib.sha256(host_key.encode("utf-8")).digest()
    if len(plain) > len(digest) and plain[:len(digest)] == digest:
        plain = plain[len(digest):]
    return plain.decode("utf-8", "replace")


def _expired_chromium(expires_utc, now: float) -> bool:
    if not expires_utc:
        return False
    try:
        expires_at = (int(expires_utc) - _CHROMIUM_EPOCH_OFFSET) / 1e6
    except (TypeError, ValueError):
        return False
    return bool(expires_at and expires_at < now)


def _base_host(host_key: str, hosts) -> str:
    """Cookie 的 host_key 归属到哪个站点（qwenwork.cn / qwenwork.ai …）。"""
    name = str(host_key or "").lstrip(".").lower()
    for want in hosts:
        if name == want.lower() or name.endswith("." + want.lower()):
            return want.lower()
    return ""


# 统计 / 风控类 Cookie：只有它们被 App-Bound 加密时不值得为这个站点启动浏览器
_TRACKING_COOKIE_NAMES = {"agl_user_id", "acw_tc", "cdn_sec_tc", "arms_uid", "cna", "isg", "tfstk", "xlly_s"}


def _looks_tracking(name: str) -> bool:
    low = str(name or "").lower()
    return (low.startswith("_") or low.startswith("hm_") or low.startswith("qs_")
            or low.startswith("ssxmod_") or low in _TRACKING_COOKIE_NAMES)


def _extract_cookie_headers(netlog: Path) -> list[str]:
    """从 NetLog 里把带 Cookie 的请求头捞出来（只在内存里用，内容不写日志）。"""
    try:
        text = netlog.read_text("utf-8", "ignore")
    except OSError:
        return []
    seen: list[str] = []
    for match in re.finditer(r'"Cookie: ([^"\\]+)', text):
        header = match.group(1)
        if header not in seen:
            seen.append(header)
    return seen


def _self_read_cookies(profile: BrowserProfile, base_host: str, domain_by_name: dict[str, str],
                       expected_names: set[str], timeout: float = SELF_READ_TIMEOUT) -> list[dict]:
    """App-Bound（v20）Cookie：不复制配置、不解密，直接用这个浏览器自己的配置无头跑一次目标站点，
    让它带着真实登录态发请求；NetLog 用可读 Cookie 的模式记下它自己发出的 Cookie 头，读完立刻删临时文件。"""
    if not profile.exe:
        raise BrowserCookieError(f"没找到 {profile.browser_name} 的可执行文件，读不了 App-Bound 加密的 Cookie", "app_bound")
    url = f"https://{base_host}/app/" if base_host == "qwenwork.cn" else f"https://{base_host}/"
    tmp = Path(tempfile.mkdtemp(prefix="aic-browser-netlog-"))
    netlog = tmp / "net.json"
    args = [profile.exe, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            "--disable-extensions", "--disable-background-networking",
            f"--user-data-dir={profile.user_data}", f"--profile-directory={profile.profile_dir.name}",
            f"--log-net-log={netlog}", "--net-log-capture-mode=Everything",
            "--virtual-time-budget=6000", "--dump-dom", url]
    if sys.platform.startswith("linux") and hasattr(os, "geteuid") and os.geteuid() == 0:
        args.insert(1, "--no-sandbox")
    options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        options["creationflags"] = 0x08000000        # CREATE_NO_WINDOW
    process = None
    try:
        process = subprocess.Popen(args, **options)
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        headers = _extract_cookie_headers(netlog)
    except OSError as e:
        raise BrowserCookieError(
            f"启动 {profile.browser_name} 读取 App-Bound Cookie 失败（{type(e).__name__}）", "app_bound") from None
    finally:
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except Exception:
                pass
        # NetLog 里有敏感 Cookie：读完立刻删掉，不保留
        shutil.rmtree(tmp, ignore_errors=True)
    best: list[dict] = []
    best_score = -1
    for header in headers:
        pairs: dict[str, str] = {}
        for part in header.split(";"):
            name, sep, value = part.strip().partition("=")
            name = name.strip()
            if not sep or not name or not value:
                continue
            if expected_names and name not in expected_names:
                continue
            pairs[name] = value
        if len(pairs) > best_score:
            best_score = len(pairs)
            best = [{"name": name, "value": value, "domain": domain_by_name.get(name, base_host), "path": "/"}
                    for name, value in pairs.items()]
    if not best:
        raise BrowserCookieError(
            f"{profile.browser_name} 的 Cookie 用了 App-Bound 加密（Chrome / Edge 127+），没能用浏览器自己读出登录态；"
            "请确认浏览器里已登录 qwenwork.cn，或改用「浏览器登录」窗口 / 扩展导入", "app_bound")
    return best


def _self_read_app_bound(profile: BrowserProfile, hosts, v20_rows: list[tuple[str, str]]) -> list[dict]:
    """v20 行按站点分组：只对带有登录类 Cookie 的站点启动浏览器自读（纯统计类不值得起浏览器）。"""
    groups: dict[str, dict] = {}
    for host, name in v20_rows:
        base = _base_host(host, hosts)
        if not base:
            continue
        entry = groups.setdefault(base, {"expected": set(), "domains": {}, "has_auth": False})
        entry["expected"].add(name)
        previous = entry["domains"].get(name)
        if previous is None or len(host) > len(previous):
            entry["domains"][name] = host
        if not _looks_tracking(name):
            entry["has_auth"] = True
    targets = [base for base, info in groups.items() if info["has_auth"]] or list(groups)
    out: list[dict] = []
    last_error: BrowserCookieError | None = None
    for base in targets:
        info = groups[base]
        try:
            out += _self_read_cookies(profile, base, info["domains"], info["expected"])
        except BrowserCookieError as e:
            last_error = e
    if not out and last_error is not None:
        raise last_error
    return out


def _chromium_site_cookies(profile: BrowserProfile, hosts, allow_self_read: bool = True) -> dict:
    rows = _read_chromium_rows(profile)
    now = time.time()
    cookies: list[dict] = []
    key: bytes | None = None
    app_bound = False
    v20_rows: list[tuple[str, str]] = []
    undecryptable = 0
    for host_key, name, value, encrypted, path, expires_utc in rows:
        host = str(host_key or "")
        if not _site_matches(host, hosts):
            continue
        if _expired_chromium(expires_utc, now):
            continue
        text = value or ""
        if not text and encrypted:
            raw = bytes(encrypted)
            if raw[:3] in (b"v10", b"v11"):
                if key is None:
                    key = chromium_key(profile.user_data, profile.browser_name)
                try:
                    text = decrypt_v10(raw, key, host)
                except Exception:
                    undecryptable += 1
                    continue
            elif raw[:3] == b"v20":
                app_bound = True
                v20_rows.append((host, str(name)))
                continue
            else:
                continue
        if text:
            cookies.append({"name": str(name), "value": text, "domain": host, "path": str(path or "/")})
    if app_bound:
        if not allow_self_read:
            raise BrowserCookieError(
                f"{profile.browser_name} 的 Cookie 用了 App-Bound 加密（Chrome / Edge 127+），无法直接解密", "app_bound")
        return {"cookies": _self_read_app_bound(profile, hosts, v20_rows), "via": "browser_netlog",
                "app_bound": True}
    if undecryptable and not cookies:
        raise BrowserCookieError(f"{profile.browser_name} 的 Cookie 解不开（密钥对不上，可能来自另一个 Windows 账号）")
    return {"cookies": cookies, "via": "v10", "app_bound": False}


def _firefox_site_cookies(profile: BrowserProfile, hosts) -> dict:
    src = profile.profile_dir / "cookies.sqlite"
    tmp = Path(tempfile.mkdtemp(prefix="aic-firefox-cookies-"))
    try:
        copy = tmp / "cookies.sqlite"
        try:
            shutil.copy2(src, copy)
        except OSError as e:
            raise BrowserCookieError(f"读不到 Firefox 的 Cookie 数据库（{type(e).__name__}）") from None
        for suffix in ("-wal", "-shm"):
            side = src.with_name(src.name + suffix)
            if side.is_file():
                try:
                    shutil.copy2(side, tmp / ("cookies.sqlite" + suffix))
                except OSError:
                    pass
        try:
            conn = sqlite3.connect(str(copy))
            try:
                rows = conn.execute("SELECT host, name, value, path, expiry FROM moz_cookies").fetchall()
            finally:
                conn.close()
        except sqlite3.Error as e:
            raise BrowserCookieError(f"Firefox 的 Cookie 数据库读不了（{type(e).__name__}）") from None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    now = time.time()
    cookies = []
    for host, name, value, path, expiry in rows:
        if not _site_matches(str(host or ""), hosts):
            continue
        if expiry and int(expiry) > 0 and int(expiry) < now:
            continue
        if value:
            cookies.append({"name": str(name), "value": str(value), "domain": str(host or ""),
                            "path": str(path or "/")})
    return {"cookies": cookies, "via": "firefox", "app_bound": False}


def read_site_cookies(profile: BrowserProfile, hosts, allow_self_read: bool = True) -> dict:
    """读这个配置里目标站点的 Cookie：{`cookies`: [{name, value, domain, path}], `via`, `app_bound`}。

    只读；值只在内存里返回。浏览器正在运行（库被锁定）→ BrowserCookieError(code="browser_running")。
    """
    hosts = tuple(hosts)
    if profile.kind == "firefox":
        result = _firefox_site_cookies(profile, hosts)
    else:
        result = _chromium_site_cookies(profile, hosts, allow_self_read)
    if not result["cookies"]:
        raise BrowserCookieError(f"{profile.browser_name} 里没有目标站点的登录 Cookie", "no_cookies")
    return result
