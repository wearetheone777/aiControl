"""从本机已登录的客户端读取登录态，生成适配器用的凭据。全部只读：不修改、不移动客户端的任何文件。

各客户端的凭据格式（参考实现的许可证见仓库根目录的 THIRD-PARTY-NOTICES.md）：
  Trae       L0NE-6/Trae-AutoCheckin          storage.json 的 icubeAuth（AES-128-CBC，盐值常量取自该实现）
  WorkBuddy  Maquer/workbuddy-checkin、88lin/workbuddy-auto-signin   auth 目录下的明文 JSON 凭据；
             客户端 5.6.2 起 token 是 AES-256-GCM 信封，要先拿到客户端内嵌的密钥（见 channels/keys.py）
  Qoder      88lin/workbuddy-auto-signin      auth.v1.dat（v10 + AES-256-GCM，密钥由 DPAPI 保护）
  百度搭子    Minatoxiaohu/agent-auto-signin    auth.json + .cookie-key（AES-256-GCM）
  豆包工作    Chromium 内核桌面端              Cookies 库里的 v10 Cookie；密钥在 Local State（DPAPI 保护）
  有道 LobsterAI  L0NE-6/LobsterAI-AutoCheckin  lobsterai.sqlite 的 kv 表（明文 JSON）
  MiniMax Code  borncode-app/dsh-minimax-auth  客户端 auth.json（OAuth 授权）——仅在兜底开关打开时读取：
             MiniMax 现在默认走自己的设备授权（logins/minimax.py），客户端那枚 refreshToken 是一次性的，
             两边各自续期会互相踢下线（见 registry.local_import_opt_in）
只在桌面端有意义：安卓端没有这些目录，scan 会如实返回"未安装"。
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import platform as _platform
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .. import config
from ..channels import keys
from .credentials import jwt_uid, pick


class LocalImportError(Exception):
    """本机没有可用的登录态，或者格式读不了。

    needs_key / key_id：登录态是加密信封、而本机还没有对应密钥时带上，面板据此显示"获取密钥"的入口。
    """

    def __init__(self, message: str, needs_key: bool = False, key_id: str = ""):
        super().__init__(message)
        self.needs_key = needs_key
        self.key_id = key_id


PLATFORMS = ("trae", "workbuddy", "qoder", "badazi", "doubao", "youdao", "minimax", "qwenwork", "xiaohuanxiong",
             "officeace", "loomy")
DUMATE_COOKIE_HOST = "console.bce.baidu.com"
DUMATE_CSRF_COOKIE = "bce-user-info"


def _env_dir(name: str, *tail: str) -> Path:
    value = os.environ.get(name)
    return Path(value) if value else Path.home().joinpath(*tail)


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise LocalImportError(f"文件不存在：{path}") from None
    except (OSError, ValueError) as e:
        raise LocalImportError(f"读取 {path.name} 失败（{type(e).__name__}）") from None


# ---------------------------------------------------------------- Trae
# 客户端把登录信息加密后放在 storage.json 的这个键下；头部 6 字节区分两套盐值
_TRAE_STORAGE_KEY = "iCubeAuthInfo://icube.cloudide"
_TRAE_DEVICE_KEY = "iCubeAuthInfo://icube-dc:"
_TRAE_HEADER = bytes([0x74, 0x63, 0x05, 0x10, 0x00, 0x00])
_TRAE_HEADER_PRIVATE = bytes([18, 57, 32, 32, 2, 3])
_SALT_A = bytes([82, 9, 106, 213, 48, 54, 165, 56, 191, 64, 163, 158, 129, 243, 215, 251,
                 124, 227, 57, 130, 155, 47, 255, 135, 52, 142, 67, 68, 196, 222, 233, 203,
                 84, 123, 148, 50, 166, 194, 35, 61, 238, 76, 149, 11, 66, 250, 195, 78,
                 8, 46, 161, 102, 40, 217, 36, 178, 118, 91, 162, 73, 109, 139, 209, 37])
_SALT_B = bytes([31, 221, 168, 51, 136, 7, 199, 49, 177, 18, 16, 89, 39, 128, 236, 95,
                 96, 81, 127, 169, 25, 181, 74, 13, 45, 229, 122, 159, 147, 201, 156, 239,
                 160, 224, 59, 77, 174, 42, 245, 176, 200, 235, 187, 60, 131, 83, 153, 97,
                 23, 43, 4, 126, 186, 119, 214, 38, 225, 105, 20, 99, 85, 33, 12, 125])
_SALT_C = bytes([191, 192, 216, 250, 122, 246, 220, 97, 31, 254, 98, 27, 8, 72, 71, 176,
                 135, 99, 96, 18, 127, 101, 203, 104, 211, 102, 191, 125, 37, 72, 150, 156,
                 51, 229, 121, 35, 17, 153, 141, 177, 110, 131, 150, 128, 172, 255, 254, 6,
                 18, 140, 55, 62, 236, 249, 135, 64, 135, 12, 117, 4, 89, 149, 168, 209])
_SALT_D = bytes([246, 204, 26, 232, 232, 70, 129, 109, 223, 146, 169, 242, 23, 241, 105, 145,
                 50, 196, 165, 42, 254, 120, 3, 54, 244, 207, 209, 85, 53, 6, 138, 106,
                 175, 148, 31, 204, 186, 186, 165, 182, 87, 142, 49, 10, 39, 110, 26, 154,
                 86, 56, 173, 125, 18, 64, 198, 225, 99, 99, 83, 82, 191, 134, 76, 170])
_SALTS = {_TRAE_HEADER: bytes(a ^ b for a, b in zip(_SALT_A, _SALT_B)),
          _TRAE_HEADER_PRIVATE: bytes(a ^ b for a, b in zip(_SALT_C, _SALT_D))}
_TRAE_APP_DIRS = ("Trae CN", "TRAE SOLO CN", "TRAE SOLO", "Trae")
# 登录信息里带的 host 决定走哪个服务端；只认这几个，防止被改过的本地文件把请求引到别处
_TRAE_HOSTS = ("api.trae.cn", "api.trae.com.cn", "api.trae.ai")
_TRAE_HOST_SUFFIX = ".trae.ai"
_DEVICE_ID = re.compile(r"^\d{12,20}$")


def _decrypt_icube(value: str) -> str:
    """布局：6 字节头 + 32 字节随机数 + AES-128-CBC(64 字节 SHA-512 + 明文)。"""
    try:
        buf = base64.b64decode(value)
    except (ValueError, TypeError):
        raise LocalImportError("登录信息不是合法的 base64") from None
    salt = _SALTS.get(buf[:6])
    if salt is None:
        raise LocalImportError("登录信息的加密类型无法识别（客户端可能更新了格式）")
    key_iv = hashlib.sha512(hashlib.sha512(buf[6:38]).digest() + salt).digest()
    decryptor = Cipher(algorithms.AES(key_iv[:16]), modes.CBC(key_iv[16:32])).decryptor()
    decrypted = decryptor.update(buf[38:]) + decryptor.finalize()
    stored_hash, plaintext = decrypted[:64], decrypted[64:]
    pad = plaintext[-1] if plaintext else 0
    if 1 <= pad <= 16:
        plaintext = plaintext[:-pad]
    else:
        plaintext = plaintext.rstrip(b"\x00").rstrip()
    if stored_hash != hashlib.sha512(plaintext).digest():
        raise LocalImportError("登录信息解密后校验不通过")
    return plaintext.decode("utf-8")


def trae_storage_files() -> list[Path]:
    """本机 Trae 客户端（国内版 / SOLO / 国际版）的 storage.json 候选路径（存在才列出）。"""
    return _trae_storage_files()


def _trae_storage_files() -> list[Path]:
    base = _env_dir("APPDATA", "AppData", "Roaming")
    return [p for p in (base.joinpath(name, "User", "globalStorage", "storage.json") for name in _TRAE_APP_DIRS)
            if p.is_file()]


def _trae_device_entry(storage: dict, device_id: str) -> dict:
    """设备私钥对（键名 iCubeAuthInfo://icube-dc:<device_id> 的值）：新版 v3 续期要用它签 DeviceProof。

    客户端把设备密钥和设备号绑在一起；解不开就当没有（旧格式 / 非本机设备），不影响导入与签到。
    """
    if not device_id:
        return {}
    raw = str(storage.get(_TRAE_DEVICE_KEY + device_id) or "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw) if raw.startswith("{") else json.loads(_decrypt_icube(raw))
    except (ValueError, LocalImportError):
        return {}
    if not isinstance(data, dict):
        return {}
    private = str(data.get("privateKeyPEM") or "").strip()
    public = str(data.get("publicKeyPEM") or "").strip()
    if not (private and public):
        return {}
    out = {"device_private_key": private, "device_public_key": public}
    machine = str(storage.get("telemetry.machineId") or "").strip()
    if machine:
        out["machine_id"] = machine
    return out


def trae_device_keys(device_id: str) -> dict:
    """按设备号在本机 Trae 客户端的 storage.json 里找设备私钥对（只读，不联网）。

    给旧导入凭据没有随账号存私钥时续期兜底；找不到返回 {}。
    """
    device_id = (device_id or "").strip()
    if not _DEVICE_ID.match(device_id):
        return {}
    for path in _trae_storage_files():
        try:
            storage = _read_json(path)
        except LocalImportError:
            continue
        found = _trae_device_entry(storage, device_id)
        if found:
            found["device_id"] = device_id
            return found
    return {}


def read_trae(path: Path) -> dict:
    storage = _read_json(path)
    value = str(storage.get(_TRAE_STORAGE_KEY) or "").strip()
    if not value:
        raise LocalImportError("storage.json 里没有登录信息，请先在 Trae 客户端登录")
    try:
        data = json.loads(value) if value.startswith("{") else json.loads(_decrypt_icube(value))
    except ValueError:
        raise LocalImportError("登录信息解密后不是合法 JSON") from None
    token = pick(data, "accessToken", "token", "access_token")
    if not token:
        raise LocalImportError("登录信息里没有 accessToken")
    device_id = ""
    for key, stored in storage.items():
        # 设备号写在键名里（iCubeAuthInfo://icube-dc:<数字>），也兼容写在值里的写法
        candidate = key[len(_TRAE_DEVICE_KEY):].strip() if key.startswith(_TRAE_DEVICE_KEY) else ""
        if not _DEVICE_ID.match(candidate) and key.rstrip(":") == _TRAE_DEVICE_KEY.rstrip(":"):
            candidate = str(stored or "").strip()
        if _DEVICE_ID.match(candidate):
            device_id = candidate
            break
    host = _trae_host(data)
    hostname = host.removeprefix("https://") if host else ""
    edition = "intl" if hostname and hostname not in ("api.trae.cn", "api.trae.com.cn") else "cn"
    cred = {"token": token, "device_id": device_id, "edition": edition,
            "refresh_token": pick(data, "refreshToken", "refresh_token")}
    # 设备私钥对随账号一起存进加密凭据：以后 accessToken 被拒时能用它签 DeviceProof 走 v3 续期
    cred.update(_trae_device_entry(storage, device_id))
    account = data.get("account") if isinstance(data.get("account"), dict) else {}
    username = pick(account, "username", "userName", "email") or pick(data, "username", "userName", "email")
    if username:
        cred["username"] = username
    if host:
        cred["host"] = host
    if not device_id:
        cred["_note"] = "没在 storage.json 里找到设备号，签到可能被限流（9074）"
    return cred


def _trae_host(data: dict) -> str:
    """从登录信息里的 host 推出接口地址。国际版客户端写的是 *.trae.ai（如 growsg-normal.trae.ai），
    国内版是 api.trae.cn / api.trae.com.cn。空或认不出时返回空串（按国内版默认处理）。"""
    raw = str(data.get("host") or "").strip().lower().rstrip("/")
    if not raw:
        return ""
    host = raw.split("://", 1)[-1].split("/", 1)[0]
    if host in _TRAE_HOSTS or host.endswith(_TRAE_HOST_SUFFIX):
        return "https://" + host
    return ""


# ---------------------------------------------------------------- WorkBuddy
_WB_AUTH_DIR = ("CodeBuddyExtension", "Data", "Public", "auth")
# 5.13 起桌面端把 auth 目录迁到 ~/.workbuddy/auth（国内版）/ ~/.workbuddy-ai/auth（国际版），
# 旧目录里留的是迁移前不再刷新的旧令牌（2026-12-22 本机实测：旧文件 401，新文件正常）。
_WB_HOME_AUTH_DIRS = ((".workbuddy", "auth"), (".workbuddy-ai", "auth"))
_WB_AUTH_FILES = ("workbuddy-desktop.info", "workbuddy-desktop-ai.info", "Tencent-Cloud.coding-copilot.info")


def _workbuddy_auth_dirs() -> list[Path]:
    dirs = [_env_dir("LOCALAPPDATA", "AppData", "Local").joinpath(*_WB_AUTH_DIR)]
    dirs += [Path.home().joinpath(*parts) for parts in _WB_HOME_AUTH_DIRS]
    return [d for d in dirs if d.is_dir()]


def workbuddy_auth_files() -> list[Path]:
    """所有 WorkBuddy / CodeBuddy 登录态文件；同名文件（国内版 / 国际版各一份）取最近修改的那份。

    新目录（~/.workbuddy/auth）比旧目录（%LOCALAPPDATA%/CodeBuddyExtension/.../auth）新时以新目录为准，
    免得把迁移前的过期令牌当有效登录态导入。
    """
    chosen: dict[str, Path] = {}
    for folder in _workbuddy_auth_dirs():
        names = {p.name for p in folder.glob("workbuddy*.json")} | set(_WB_AUTH_FILES)
        for name in names:
            # 观测 / 退出记录之类 sidecar 不是登录态
            if name.endswith((".observation.json", ".logout-origin.json")):
                continue
            path = folder / name
            if not path.is_file():
                continue
            old = chosen.get(name)
            if old is None or path.stat().st_mtime > old.stat().st_mtime:
                chosen[name] = path
    return sorted(chosen.values())


def _wb_auth_of(data) -> dict:
    if not isinstance(data, dict):
        return {}
    auth = data.get("auth") if isinstance(data.get("auth"), dict) else data
    return auth if isinstance(auth, dict) else {}


def workbuddy_envelope_info(path: Path) -> dict | None:
    """只看结构：这份登录态里的 accessToken 是不是加密信封。返回 {"encrypted", "key_id"}；
    文件读不了、或里面根本没有 accessToken（可能还没登录）返回 None。不解密任何内容。"""
    try:
        auth = _wb_auth_of(_read_json(path))
    except LocalImportError:
        return None
    token = auth.get("accessToken")
    if isinstance(token, str) and token:
        return {"encrypted": False, "key_id": ""}
    if not keys.looks_encrypted(token):
        return None
    try:
        return {"encrypted": True, "key_id": keys.peek(token)["key_id"]}
    except keys.EnvelopeError:
        return {"encrypted": True, "key_id": ""}


def _wb_open(field, secret: str | None) -> str:
    """登录态里的一个字段：明文原样返回；信封就用已有的密钥解开（读和扫描都只 env / 缓存这两个来源，
    不在这里触发内存扫描或 --inspect —— 那两个要用户在面板上逐次确认）。"""
    if isinstance(field, str):
        return field
    if not keys.looks_encrypted(field):
        return ""
    try:
        key_id = keys.peek(field)["key_id"]
    except keys.EnvelopeError:
        raise LocalImportError("登录态里的加密信封格式无法识别") from None
    secret = secret or keys.available_secret(key_id)[0]
    if not secret:
        raise LocalImportError(
            "登录态是加密信封（客户端 5.6.2 起），要先取得客户端内嵌的密钥："
            "在「通知与平台 → 桌面能力」里点「获取密钥」，或用环境变量 AICTRL_WB_ATREST_KEY 提供",
            needs_key=True, key_id=key_id)
    try:
        return keys.open_envelope(field["envelope"], secret)
    except keys.EnvelopeError as e:
        raise LocalImportError(f"登录态解不开：{e.message}", needs_key=True, key_id=key_id) from None


def read_workbuddy(path: Path, secret: str | None = None) -> dict:
    data = _read_json(path)
    if not isinstance(data, dict):
        raise LocalImportError("凭据文件不是 JSON 对象")
    auth = _wb_auth_of(data)
    account = data.get("account") if isinstance(data.get("account"), dict) else data
    token = _wb_open(auth.get("accessToken", auth.get("token")), secret)
    if not token:
        raise LocalImportError("凭据文件里没有 accessToken，可能尚未登录")
    domain = pick(auth, "domain")
    intl = domain.lower() == "workbuddy.ai" or domain.lower().endswith(".workbuddy.ai")
    # 昵称也可能是信封；解不开不影响导入，只是没有显示名
    try:
        nickname = _wb_open(account.get("nickname"), secret) if isinstance(account, dict) else ""
    except LocalImportError:
        nickname = ""
    uid = pick(account, "uid", "userId") if isinstance(account, dict) else ""
    cred = {"accessToken": token, "refreshToken": _wb_open(auth.get("refreshToken", auth.get("refresh_token")), secret),
            "domain": domain, "uid": uid, "enterpriseId": pick(account, "enterpriseId"),
            "nickname": nickname, "edition": "intl" if intl else "cn"}
    # 客户端自己续期并轮换令牌后，适配器据此回读同一份文件（只读，不刷新、不轮换）
    cred["authFile"] = str(path)
    expires = auth.get("expiresAt")
    if isinstance(expires, (int, float)) and not isinstance(expires, bool) and expires > 0:
        cred["expiresAt"] = expires
    cred["_label"] = nickname or f"WorkBuddy {uid or path.name}"
    return cred


# ---------------------------------------------------------------- Qoder
_QODER_GLOBS = {"cn": "com.qodercn.app*", "intl": "com.qoder.app*"}
_QODER_AUTH_FILE = "auth.v1.dat"
_QODER_STATE_FILE = "Local State"
_UMID_RELATIVE = ("resources", "umid", "runtime-info.exe")


def _qoder_auth_dirs(edition: str) -> list[Path]:
    import glob
    base = _env_dir("APPDATA", "AppData", "Roaming")
    try:
        return sorted((Path(p) for p in glob.glob(str(base / _QODER_GLOBS[edition])) if Path(p).is_dir()),
                      key=os.path.getmtime, reverse=True)
    except OSError:
        return []


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi_unprotect(data: bytes) -> bytes:
    """DPAPI 解密：只有"加密时的那个 Windows 用户、且已登录桌面"才解得开。"""
    if sys.platform != "win32":
        raise LocalImportError("客户端登录态由 Windows DPAPI 保护，只能在 Windows 上读取")
    buffer = ctypes.create_string_buffer(data, len(data))
    source = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = _DataBlob()
    if not ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(source), None, None, None, None, 0x01, ctypes.byref(target)):
        raise LocalImportError(f"DPAPI 解不开密钥（{ctypes.WinError()}）：需要在登录过该客户端的同一个 Windows 用户下运行")
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(target.pbData)


def read_qoder(root: Path, edition: str) -> dict:
    """auth.v1.dat = "v10" + 12 字节 nonce + AES-256-GCM(密文 + 16 字节 tag)；密钥在 Local State 里，由 DPAPI 保护。"""
    auth_file, state_file = root / _QODER_AUTH_FILE, root / _QODER_STATE_FILE
    if not auth_file.is_file():
        raise LocalImportError(f"目录里没有 {_QODER_AUTH_FILE}")
    try:
        raw = auth_file.read_bytes()
    except OSError as e:
        raise LocalImportError(f"读取 {_QODER_AUTH_FILE} 失败（{type(e).__name__}）") from None
    if raw[:3] != b"v10":
        raise LocalImportError(f"{_QODER_AUTH_FILE} 格式无法识别")
    if len(raw) < 3 + 12 + 16:
        raise LocalImportError(f"{_QODER_AUTH_FILE} 过短，可能正被客户端改写，请稍后重试")
    crypt = _read_json(state_file).get("os_crypt")
    if not isinstance(crypt, dict):
        raise LocalImportError(f"{_QODER_STATE_FILE} 里缺少 os_crypt 配置")
    try:
        key_blob = base64.b64decode(crypt.get("encrypted_key") or "")
    except (ValueError, TypeError):
        key_blob = b""
    if key_blob[:5] != b"DPAPI":
        raise LocalImportError(f"{_QODER_STATE_FILE} 的 os_crypt 结构变了")
    try:
        key = _dpapi_unprotect(key_blob[5:])
        session = json.loads(AESGCM(key).decrypt(raw[3:15], raw[15:], None).decode("utf-8"))
    except LocalImportError:
        raise
    except Exception as e:
        raise LocalImportError(f"解密登录态失败（{type(e).__name__}），请打开 Qoder 重新登录一次") from None
    token = pick(session, "token", "accessToken", "access_token")
    if not token:
        raise LocalImportError("解密成功，但会话里没有 token")
    cred = {"token": token, "edition": edition, "refresh_token": pick(session, "refreshToken", "refresh_token")}
    user = session.get("user") if isinstance(session.get("user"), dict) else {}
    # Qoder 的 token 是不透明短串（27 位，不是 JWT），当前登录账号的稳定标识在会话 user.id 里（2026-12 本机实测）
    if uid := pick(user, "id", "uid"):
        cred["uid"] = uid
    username = pick(user, "name", "username", "email", "phone")
    if username:
        cred["username"] = username
    if pick(user, "email"):
        cred["email"] = pick(user, "email")
    machine_id_file = root / "auth.machine-id"
    try:
        if machine_id := machine_id_file.read_text(encoding="utf-8").strip():
            cred["machine_id"] = machine_id
    except OSError:
        pass
    cred["_label"] = f"Qoder {'国际版' if edition == 'intl' else '国内版'} {jwt_uid(token) or root.name}".strip()
    return cred


def qoder_machine_id(edition: str) -> str:
    """本机 Qoder 客户端写在 auth.machine-id 里的设备号；没装或没登录过返回空串。只读。"""
    for root in _qoder_auth_dirs(edition):
        try:
            value = (root / "auth.machine-id").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if value:
            return value
    return ""


def _umid_candidates(edition: str) -> list[Path]:
    products = ("Qoder",) if edition == "intl" else ("Qoder CN", "Qoder")
    bases = (_env_dir("LOCALAPPDATA", "AppData", "Local") / "Programs",
             Path(os.environ.get("ProgramFiles") or r"C:\Program Files"),
             Path(os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)"))
    return [base.joinpath(product, *_UMID_RELATIVE) for product in products for base in bases]


def _umid_identity(edition: str) -> dict:
    """设备风控标识由本机客户端自带的组件生成：运行它取结果，不自己造。组件找不到就返回空。"""
    exe = next((p for p in _umid_candidates(edition) if p.is_file()), None)
    identity: dict = {}
    if exe is None:
        return identity
    try:
        manifest = json.loads((exe.parent.parent / "build-manifest.json").read_text(encoding="utf-8"))
        if isinstance(manifest, dict) and manifest.get("productVersion"):
            identity["version"] = str(manifest["productVersion"])
    except (OSError, ValueError):
        pass
    try:
        proc = subprocess.run([str(exe), "--account-stdin"], input=b"", capture_output=True, timeout=15,
                              cwd=str(exe.parent), creationflags=0x08000000 if sys.platform == "win32" else 0)
    except (OSError, subprocess.SubprocessError):
        return identity
    # 组件把结果打成多行，取最后一行非空的 JSON
    for line in reversed(proc.stdout.decode("utf-8", "replace").splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict):
            for source, target in (("machineToken", "machine_token"), ("machineCode", "machine_code"),
                                   ("machineType", "machine_type")):
                if data.get(source):
                    identity[target] = str(data[source])
        break
    return identity


# ---------------------------------------------------------------- 百度搭子
def dumate_dir(auth_dir: str | None = None) -> Path:
    """百度搭子客户端数据目录；给了 auth_dir 时只接受本机绝对路径，挡掉 UNC / 设备路径 / 相对路径。"""
    root = _env_dir("APPDATA", "AppData", "Roaming") / "qianfan-desktop-app"
    if auth_dir is None or auth_dir == "":
        return root
    if not isinstance(auth_dir, str):
        raise LocalImportError("auth_dir 必须是目录路径字符串")
    text = auth_dir.strip()
    if text.startswith(("\\", "//")):
        raise LocalImportError("auth_dir 只能是本机目录，不能是网络共享（UNC）或设备路径")
    candidate = Path(text)
    if not candidate.is_absolute():
        raise LocalImportError("auth_dir 必须是绝对路径")
    return candidate


def confined_dumate_dir(auth_dir: str | None = None) -> Path:
    """账号凭据里的 auth_dir：解析符号链接后必须仍在百度搭子客户端数据目录内。

    凭据是用户可以填的：不限制的话能按当前用户身份读任意目录里的 auth.json / .cookie-key，
    或者用 UNC 路径触发对外 SMB 连接。默认客户端目录本身放行，目录外的、重解析点外逃的一律拒绝。
    """
    root = dumate_dir()
    if auth_dir is None or auth_dir == "":
        return root
    candidate = dumate_dir(auth_dir)
    try:
        resolved, base = candidate.resolve(), root.resolve()
    except OSError:
        raise LocalImportError("auth_dir 路径无法解析") from None
    if resolved != base and base not in resolved.parents:
        raise LocalImportError("auth_dir 只能指向百度搭子客户端的数据目录（%APPDATA%\\qianfan-desktop-app）")
    return resolved


def cookie_header(cookies: list, host: str = DUMATE_COOKIE_HOST, csrf_name: str = DUMATE_CSRF_COOKIE) -> tuple[str, str]:
    """挑出能发给 host 的 Cookie 拼成请求头，并取出 csrftoken（去掉包着的引号）。

    浏览器导出的 Cookie 里同名 Cookie 可能同时存在于 .baidu.com 和 console.bce.baidu.com
    （路径也不同）；按浏览器规则只取域/路径最具体的那一条，避免把过期或父域的值拼进去。"""
    chosen: dict[str, tuple[tuple[int, int], dict]] = {}
    for item in cookies:
        if not isinstance(item, dict) or not item.get("value"):
            continue
        domain = str(item.get("domain") or "").lstrip(".")
        if domain and not (host == domain or host.endswith("." + domain)):
            continue
        name = str(item.get("name") or "")
        if not name:
            continue
        score = (len(domain), len(str(item.get("path") or "/")))
        previous = chosen.get(name)
        if previous is None or score >= previous[0]:
            chosen[name] = (score, item)
    parts = [f"{item['name']}={item['value']}" for _, item in chosen.values()]
    csrf_item = chosen.get(csrf_name)
    csrf = str(csrf_item[1]["value"]).strip("\"'") if csrf_item else ""
    return "; ".join(parts), csrf


def read_dumate_auth(auth_dir: str | None = None, *, confined: bool = False,
                     profile_uid: str | None = None) -> dict:
    """读取桌面端登录态：解密账号的 Cookie 罐，并从账号档案里取登录身份。

    auth.json 结构（2026-12-17 本机客户端核对）：
      {"cookies": "<base64(iv12 + tag16 + AES-GCM 密文)>",   # 当前登录账号的 Cookie（与 activeProfileId 对应）
       "activeProfileId": "<profileId>",
       "accountProfiles": [{"profileId","bceAccountId","bceUserId","displayName","encryptedCookies",...}]}
    密钥在同目录 .cookie-key。uid 取账号档案的 bceAccountId（它同时也是 qianfan_desk_xdg 下的账号目录名），
    缺失时回落 bceUserId / profileId；display_name 是客户端里显示的昵称，只用于提示，不作为标识。

    profile_uid 指定客户端里保存的某个账号档案（accountProfiles 里的 uid）：不传时读当前登录账号，
    传了就解密那个档案自己的 encryptedCookies —— 同一份 auth.json 里保存的第二个账号也能单独导入。
    """
    base = confined_dumate_dir(auth_dir) if confined else dumate_dir(auth_dir)
    auth_file, key_file = base / "auth.json", base / ".cookie-key"
    if not (auth_file.is_file() and key_file.is_file()):
        raise LocalImportError(f"未找到百度搭子登录凭据（查找目录：{base}）。请先登录桌面端，或用 auth_dir 指定数据目录")
    auth = _read_json(auth_file)
    if not isinstance(auth, dict):
        raise LocalImportError("auth.json 格式无法识别，请重新登录百度搭子桌面端")
    profiles = [p for p in (auth.get("accountProfiles") or []) if isinstance(p, dict)]
    active_id = str(auth.get("activeProfileId") or "")
    active = next((p for p in profiles if str(p.get("profileId") or "") == active_id), None)
    if active is None and len(profiles) == 1:
        active = profiles[0]
    if profile_uid:
        def _uid_of(profile: dict) -> str:
            return str(profile.get("bceAccountId") or profile.get("bceUserId")
                       or profile.get("profileId") or "").strip()
        active = next((p for p in profiles if _uid_of(p) == str(profile_uid).strip()), None)
        if active is None:
            raise LocalImportError(f"百度搭子客户端的账号档案里没有 {profile_uid}，请先在客户端登录该账号")
        # 指定档案时只认它自己的 encryptedCookies（顶层 cookies 是当前登录账号的，可能是别人）
        encrypted = active.get("encryptedCookies")
    else:
        # 顶层 cookies 是当前账号；没有就取当前档案的 encryptedCookies，再回落第一个档案
        encrypted = auth.get("cookies") or (active or {}).get("encryptedCookies") or next(
            (p.get("encryptedCookies") for p in profiles if p.get("encryptedCookies")), None)
    if not encrypted:
        raise LocalImportError("auth.json 里没有加密的 Cookie，请重新登录百度搭子桌面端")
    try:
        blob = base64.b64decode(encrypted)
        cookies = json.loads(AESGCM(key_file.read_bytes()).decrypt(blob[:12], blob[28:] + blob[12:28], None))
    except LocalImportError:
        raise
    except Exception as e:
        raise LocalImportError(f"解密登录凭据失败（{type(e).__name__}），请重新登录百度搭子桌面端") from None
    if not isinstance(cookies, list):
        raise LocalImportError("Cookie 载荷不是数组，格式可能已变更")
    cookie, csrf = cookie_header(cookies)
    if not cookie:
        raise LocalImportError("没有能用于 console.bce.baidu.com 的 Cookie，请重新登录百度搭子桌面端")
    uid = str((active or {}).get("bceAccountId") or (active or {}).get("bceUserId")
              or (active or {}).get("profileId") or "").strip()
    return {"uid": uid, "display_name": str((active or {}).get("displayName") or "").strip(),
            "active_profile_id": active_id, "profile_count": len(profiles),
            "cookie": cookie, "csrf": csrf}


def read_dumate_cookies(auth_dir: str | None = None, *, confined: bool = False,
                      profile_uid: str | None = None) -> tuple[str, str]:
    """解密桌面端的 Cookie 罐：auth.json 里是 base64(iv12 + tag16 + 密文)，密钥在同目录的 .cookie-key。

    confined=True 时按凭据来源处理 auth_dir：只允许客户端数据目录本身，见 confined_dumate_dir。
    profile_uid 指定客户端保存的某个账号档案（不传＝当前登录账号），见 read_dumate_auth。
    """
    info = read_dumate_auth(auth_dir, confined=confined, profile_uid=profile_uid)
    return info["cookie"], info["csrf"]


def read_dumate_extras(auth_dir: str | None = None, *, confined: bool = False) -> dict:
    """百度搭子桌面端的设备标识与分发渠道（只读现成文件；读不到就当空，不影响签到）。

    桌面端把设备号写在 {数据目录}/qianfan_desk_xdg/data/sts/device_id.json（device_id），
    分发渠道写在 {数据目录}/channel_distributor。服务端把它们视为可选：手动 Cookie / 没有客户端
    的宿主不带这两个头也能领；这里不生成、不派生任何设备标识。
    """
    try:
        base = confined_dumate_dir(auth_dir) if confined else dumate_dir(auth_dir)
    except LocalImportError:
        return {}
    out: dict[str, str] = {}
    try:
        device = _read_json(base / "qianfan_desk_xdg" / "data" / "sts" / "device_id.json")
        if isinstance(device, dict) and str(device.get("device_id") or "").strip():
            out["device_id"] = str(device["device_id"]).strip()
    except LocalImportError:
        pass
    try:
        channel = (base / "channel_distributor").read_text(encoding="utf-8", errors="ignore").strip()
        if channel:
            out["channel"] = channel[:64]
    except OSError:
        pass
    return out


def read_dumate_profiles(auth_dir: str | None = None) -> list[dict]:
    """列出桌面端客户端里保存的账号档案（auth.json.accountProfiles），不读 Cookie 内容、不解密。

    客户端支持在同一份 auth.json 里保存多个账号（每个档案自带 encryptedCookies 与
    独立的 qianfan_desk_xdg/<bceAccountId> 数据目录）；activeProfileId 指向当前登录的那个。
    uid 与 read_dumate_auth 保持同一口径（bceAccountId > bceUserId > profileId）。
    """
    base = dumate_dir(auth_dir)
    auth_file = base / "auth.json"
    if not auth_file.is_file():
        raise LocalImportError(f"未找到百度搭子登录凭据（查找目录：{base}）。请先登录桌面端")
    auth = _read_json(auth_file)
    if not isinstance(auth, dict):
        raise LocalImportError("auth.json 格式无法识别，请重新登录百度搭子桌面端")
    active_id = str(auth.get("activeProfileId") or "")
    out = []
    for profile in auth.get("accountProfiles") or []:
        if not isinstance(profile, dict):
            continue
        uid = str(profile.get("bceAccountId") or profile.get("bceUserId") or profile.get("profileId") or "").strip()
        if not uid:
            continue
        out.append({"uid": uid, "profile_id": str(profile.get("profileId") or ""),
                    "name": str(profile.get("displayName") or "").strip(),
                    "active": bool(active_id) and str(profile.get("profileId") or "") == active_id,
                    "has_cookies": bool(profile.get("encryptedCookies"))})
    return out


def activate_dumate_profile(auth_dir: str | None, uid: str) -> dict:
    """直接在客户端 auth.json 里把某个已保存的账号档案设为当前登录（需先关闭客户端）。

    只改 activeProfileId 与顶层 cookies（= 该档案自己的 encryptedCookies，客户端原样保存的密文），
    不合成、不解密、不重写任何凭据；其余档案与字段原样保留，原子替换落盘。
    """
    base = dumate_dir(auth_dir)
    auth_file = base / "auth.json"
    if not auth_file.is_file():
        raise LocalImportError(f"未找到百度搭子登录凭据（查找目录：{base}）。请先登录桌面端")
    auth = _read_json(auth_file)
    if not isinstance(auth, dict):
        raise LocalImportError("auth.json 格式无法识别，请重新登录百度搭子桌面端")
    target = None
    for profile in auth.get("accountProfiles") or []:
        if not isinstance(profile, dict):
            continue
        profile_uid = str(profile.get("bceAccountId") or profile.get("bceUserId")
                          or profile.get("profileId") or "").strip()
        if profile_uid == uid:
            target = profile
            break
    if target is None:
        raise LocalImportError(f"百度搭子客户端的账号档案里没有 {uid}，请先在客户端登录该账号")
    profile_id = str(target.get("profileId") or "")
    cookies = target.get("encryptedCookies")
    if not profile_id:
        raise LocalImportError("这个账号档案缺少 profileId，无法切换")
    if not cookies:
        raise LocalImportError("这个账号档案没有保存 Cookie，请在客户端重新登录一次")
    updated = dict(auth)
    updated["activeProfileId"] = profile_id
    updated["cookies"] = cookies
    temp = auth_file.with_name("auth.json.aic-tmp")
    try:
        temp.write_text(json.dumps(updated, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        temp.replace(auth_file)
    finally:
        if temp.exists():
            try:
                temp.unlink()
            except OSError:
                pass
    return {"uid": uid, "profile_id": profile_id, "name": str(target.get("displayName") or "").strip()}


# ---------------------------------------------------------------- 豆包工作（Chromium 内核桌面端）
_DOUBAO_WORK_DIRS = ("DoubaoWork", "Doubao")
_DOUBAO_WORK_HOST = "www.doubao.com"
_DOUBAO_SESSION_COOKIES = ("sessionid", "sessionid_ss", "sid_tt", "sid_guard", "sid_ucp_v1", "uid_tt")
_CHROMIUM_EPOCH_OFFSET = 11644473600000000      # Chromium expires_utc 是 1601 年起的微秒数


def _doubao_work_roots() -> list[Path]:
    """本机豆包工作客户端的 User Data 目录（Local State 在里面）。"""
    base = _env_dir("LOCALAPPDATA", "AppData", "Local")
    roots: list[Path] = []
    for name in _DOUBAO_WORK_DIRS:
        user_data = base / name / "User Data"
        if (user_data / "Local State").is_file():
            roots.append(user_data)
    return roots


def _doubao_work_user_data(profile_dir: Path) -> Path | None:
    """profile_dir 所属的 User Data：往上找带 Local State 的那一层（aha\\users\\… 的嵌套配置也能找到）。"""
    for parent in Path(profile_dir).parents:
        if (parent / "Local State").is_file():
            return parent
    return None


def _doubao_work_rel(profile_dir: Path) -> str:
    """配置目录相对 User Data 的路径（info_cache 的键就是这个形式）；找不到返回空串。"""
    user_data = _doubao_work_user_data(profile_dir)
    if user_data is None:
        return ""
    try:
        return Path(profile_dir).relative_to(user_data).as_posix()
    except ValueError:
        return ""


def _doubao_work_cookie_stores(user_data: Path) -> dict[str, Path]:
    """User Data 下所有带 Cookies 库的配置：顶层 Default / Profile 2…，以及内嵌浏览器的
    aha\\users\\<hash>\\profile_*（同一个账号在这些配置里也有自己的一份 Cookie 库）。"""
    stores: dict[str, Path] = {}
    for pattern in ("*/Network/Cookies", "aha/users/*/*/Network/Cookies"):
        for cookies in sorted(user_data.glob(pattern)):
            if cookies.is_file():
                stores[cookies.parent.parent.relative_to(user_data).as_posix()] = cookies.parent.parent
    return stores


def _doubao_work_info_cache(user_data: Path) -> dict[str, dict]:
    """Local State 的 profile.info_cache：每个配置对应的客户端账号（显示名 / 登录名 / uid）。"""
    try:
        state = _read_json(user_data / "Local State")
    except LocalImportError:
        return {}
    cache = state.get("profile", {}).get("info_cache") if isinstance(state, dict) else None
    if not isinstance(cache, dict):
        return {}
    out: dict[str, dict] = {}
    for key, info in cache.items():
        if not isinstance(info, dict):
            continue
        saman = info.get("saman") if isinstance(info.get("saman"), dict) else {}
        out[str(key).replace("\\", "/")] = {
            "name": str(info.get("name") or "").strip(),
            "display_name": str(saman.get("display_name") or "").strip(),
            "user_name": str(saman.get("user_name") or "").strip(),
            "user_id": str(saman.get("user_id") or "").strip(),
        }
    return out


def doubao_internal_username(value: str) -> bool:
    """豆包内部登录名（user_VsDVNZo7nE 这类 / 纯数字）不是可读昵称：不能当账号名保存或展示。"""
    text = str(value or "").strip()
    return bool(text) and (text.lower().startswith("user_") or text.isdigit())


def doubao_work_profiles() -> list[Path]:
    """本机豆包工作客户端的账号配置目录（Default / Profile 2 …），每个目录下 Network/Cookies。"""
    out: list[Path] = []
    for user_data in _doubao_work_roots():
        for profile in sorted(p for p in user_data.iterdir() if p.is_dir() and (p / "Network" / "Cookies").is_file()):
            out.append(profile)
    return out


def doubao_work_active_profile() -> Path | None:
    """客户端当前激活的配置（Local State → profile.last_used）。客户端只对它的 Cookie 库独占。"""
    for user_data in _doubao_work_roots():
        try:
            state = _read_json(user_data / "Local State")
        except LocalImportError:
            continue
        last = state.get("profile", {}).get("last_used") if isinstance(state, dict) else ""
        if last:
            profile = user_data / str(last)
            if (profile / "Network" / "Cookies").is_file():
                return profile
    return None


def doubao_work_account(profile_dir: Path) -> dict:
    """配置目录对应的账号：Local State 的 info_cache 为准，缺了用配置里的 Preferences → saman.last_user。"""
    info: dict = {}
    user_data = _doubao_work_user_data(profile_dir)
    if user_data is not None:
        info = _doubao_work_info_cache(user_data).get(_doubao_work_rel(profile_dir), {})
    try:
        pref = _read_json(Path(profile_dir) / "Preferences")
    except LocalImportError:
        pref = {}
    saman = pref.get("saman") if isinstance(pref, dict) else None
    last = saman.get("last_user") if isinstance(saman, dict) else None
    user = last if isinstance(last, dict) else {}
    return {
        "display_name": info.get("display_name") or str(pick(user, "name", "display_name") or "").strip(),
        "user_name": info.get("user_name") or str(user.get("user_name") or "").strip(),
        "user_id": info.get("user_id") or str(user.get("user_id") or "").strip(),
    }


def _doubao_work_key(user_data: Path) -> bytes:
    """Chromium cookie 的 os_crypt 密钥：Local State 里的 encrypted_key 去掉 DPAPI 前缀后交给 DPAPI 解开。"""
    try:
        state = _read_json(user_data / "Local State")
    except LocalImportError as e:
        raise LocalImportError(f"读不到豆包工作的 Local State：{e}") from None
    crypt = state.get("os_crypt") if isinstance(state, dict) else None
    try:
        blob = base64.b64decode((crypt or {}).get("encrypted_key") or "")
    except (ValueError, TypeError):
        blob = b""
    if blob[:5] != b"DPAPI":
        raise LocalImportError("豆包工作客户端的 Local State 里没有 os_crypt 密钥，可能尚未登录或版本已变")
    try:
        return _dpapi_unprotect(blob[5:])
    except LocalImportError as e:
        raise LocalImportError(f"豆包工作登录态解不开：{e}") from None


def _decrypt_chromium_v10(blob: bytes, key: bytes, host_key: str) -> str:
    """Chromium v10 Cookie：nonce(12) + AES-GCM(明文)；新版 Chrome 在明文前加了 32 字节 host 哈希，要去掉。"""
    plain = AESGCM(key).decrypt(blob[3:15], blob[15:], None)
    digest = hashlib.sha256(host_key.encode("utf-8")).digest()
    if len(plain) > len(digest) and plain[:len(digest)] == digest:
        plain = plain[len(digest):]
    return plain.decode("utf-8", "replace")


def _doubao_work_store_rows(store: Path) -> list[tuple]:
    """把一个配置的 Cookies 库复制到临时目录再读（客户端正在写时最新数据在 WAL 里）。只读，不碰原文件。"""
    src = Path(store) / "Network" / "Cookies"
    tmp = Path(tempfile.mkdtemp(prefix="aic-doubao-"))
    try:
        copy = tmp / "Cookies"
        shutil.copy2(src, copy)
        for suffix in ("-wal", "-shm"):
            side = src.with_name(src.name + suffix)
            if side.is_file():
                shutil.copy2(side, tmp / ("Cookies" + suffix))
        conn = sqlite3.connect(str(copy))
        try:
            return conn.execute("SELECT host_key, name, value, encrypted_value, expires_utc FROM cookies").fetchall()
        finally:
            conn.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _doubao_work_session_cookies(rows: list[tuple], key: bytes) -> list[dict]:
    """从 cookies 表里只取 .doubao.com 的会话类 Cookie（解 v10 密文，跳过过期的）。"""
    now = time.time()
    out = []
    for host_key, name, value, encrypted, expires_utc in rows:
        host = str(host_key or "")
        if not (host == ".doubao.com" or host == "doubao.com" or host.endswith(".doubao.com")):
            continue
        if name not in _DOUBAO_SESSION_COOKIES:
            continue
        if expires_utc:
            expires_at = (int(expires_utc) - _CHROMIUM_EPOCH_OFFSET) / 1e6
            if expires_at and expires_at < now:
                continue
        text = value or ""
        if not text and encrypted:
            raw = bytes(encrypted)
            if raw[:3] != b"v10":
                continue
            try:
                text = _decrypt_chromium_v10(raw, key, host)
            except Exception:
                continue
        if text:
            out.append({"name": str(name), "value": text, "domain": host})
    return out


def _doubao_work_stores_for(profile_dir: Path) -> list[Path]:
    """读这个账号登录态时可用的 Cookie 库：先它自己的配置，再同账号的其它配置（最近写过的在前）。

    客户端只对自己当前激活的配置独占 Cookies 库（别的进程连只读打开都不行，报 PermissionError），
    同一账号在 aha\\users\\<hash>\\profile_* 的内嵌浏览器配置里通常还有一份同账号的会话，可读。
    """
    profile_dir = Path(profile_dir)
    stores = [profile_dir]
    user_data = _doubao_work_user_data(profile_dir)
    if user_data is None:
        return stores
    account = doubao_work_account(profile_dir)
    ident = account["user_id"] or account["user_name"]
    if not ident:
        return stores
    cache = _doubao_work_info_cache(user_data)
    linked: list[tuple[float, Path]] = []
    for rel, store in _doubao_work_cookie_stores(user_data).items():
        if store == profile_dir:
            continue
        info = cache.get(rel, {})
        if (info.get("user_id") or info.get("user_name")) != ident:
            continue
        try:
            linked.append(((store / "Network" / "Cookies").stat().st_mtime, store))
        except OSError:
            continue
    linked.sort(key=lambda item: item[0], reverse=True)
    return stores + [store for _mtime, store in linked]


def _doubao_work_cookies_with_source(profile_dir: Path) -> tuple[list[dict], Path]:
    """按账号找一份能读的 Cookie 库，返回 (会话 Cookie, 实际读到的配置目录)。

    当前激活的配置被客户端独占时跳过它、换同账号的下一份；全被占用才报错（说明怎么解）。
    """
    profile_dir = Path(profile_dir)
    locked: list[Path] = []
    errors: list[str] = []
    for store in _doubao_work_stores_for(profile_dir):
        user_data = _doubao_work_user_data(store)
        if user_data is None:
            continue
        try:
            key = _doubao_work_key(user_data)
        except LocalImportError as e:
            errors.append(str(e))
            continue
        try:
            rows = _doubao_work_store_rows(store)
        except PermissionError:
            locked.append(store)            # 客户端独占持有（当前激活的配置）
            continue
        except (OSError, sqlite3.Error) as e:
            errors.append(f"读不到豆包工作的 Cookie 库（{type(e).__name__}）")
            continue
        cookies = _doubao_work_session_cookies(rows, key)
        if cookies:
            return cookies, store
    if locked:
        names = "、".join(p.name for p in locked)
        raise LocalImportError(f"豆包工作客户端正独占使用配置 {names} 的 Cookie 库（只对当前激活的账号保持独占），"
                               "这个账号没有其它可读的登录态副本：请在客户端里切到另一个账号，或退出客户端后再读取")
    if errors:
        raise LocalImportError(errors[0])
    return [], profile_dir


def _doubao_work_cookies(profile_dir: Path) -> list[dict]:
    """从客户端 Cookie 库里读出 .doubao.com 的会话 Cookie（自身配置读不到时用同账号的其它配置）。"""
    return _doubao_work_cookies_with_source(profile_dir)[0]


def read_doubao_work(profile_dir: Path) -> dict:
    """读豆包工作客户端这个账号配置的会话 Cookie（只取会话类，不导出整罐）。只读：复制库后读取，不碰客户端文件。

    客户端对当前激活配置的 Cookies 库是独占的（PermissionError）；这种配置改用同账号在
    aha\\users\\<hash>\\profile_* 内嵌配置里的那一份同账号会话（校验过 info_cache 的 user_id）。
    """
    profile_dir = Path(profile_dir)
    cookies, used = _doubao_work_cookies_with_source(profile_dir)
    if not cookies:
        raise LocalImportError("豆包工作客户端里没有找到登录后的会话 Cookie，请先在客户端里登录")
    header, _ = cookie_header(cookies, _DOUBAO_WORK_HOST, "")
    if not header:
        raise LocalImportError("豆包工作客户端的 Cookie 无法用于 www.doubao.com，请重新登录客户端")
    account = doubao_work_account(profile_dir)
    label = account["display_name"] or profile_dir.name
    cred = {"cookie": header, "edition": "cn", "_label": f"豆包工作（{label}）"}
    # 昵称优先；登录名是 user_xxx / 纯数字（豆包内部 ID）时宁可不存，绝不拿内部 ID 当账号名
    username = account["display_name"] or account["user_name"]
    if username and not doubao_internal_username(username):
        cred["username"] = username
    note = [f"配置 {profile_dir.name}"]
    if account["user_id"]:
        note.append(f"uid {account['user_id']}")
    if doubao_work_active_profile() == profile_dir:
        note.append("客户端当前激活配置")
    if used != profile_dir:
        rel = _doubao_work_rel(used) or used.name
        note.append(f"该配置被客户端占用，登录态取自同账号的 {rel}")
    cred["_note"] = " · ".join(note)
    return cred


def doubao_work_username(profile_dir: Path) -> str:
    """豆包工作客户端这个配置的账号名（显示名优先，其次非内部登录名），只读。"""
    account = doubao_work_account(profile_dir)
    name = account["display_name"] or account["user_name"]
    return "" if doubao_internal_username(name) else name


# ---------------------------------------------------------------- 有道 LobsterAI
def _lobsterai_db_files() -> list[Path]:
    """桌面端的登录态库：Windows 在 %APPDATA%\\LobsterAI（或 %LOCALAPPDATA%），其余平台在 ~/.config 或 ~/.lobsterai。"""
    bases = [_env_dir("APPDATA", "AppData", "Roaming") / "LobsterAI"]
    if os.environ.get("LOCALAPPDATA"):
        bases.append(Path(os.environ["LOCALAPPDATA"]) / "LobsterAI")
    bases += [Path.home() / ".config" / "LobsterAI", Path.home() / ".lobsterai"]
    return [base / "lobsterai.sqlite" for base in bases]


def read_lobsterai(path: Path) -> dict:
    """读桌面端 sqlite 的 kv 表：auth_tokens 这一项是 {accessToken, refreshToken} 的 JSON。只读打开，不碰客户端文件。"""
    try:
        conn = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as e:
        raise LocalImportError(f"打不开 LobsterAI 登录态库（{type(e).__name__}）") from None
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = ?", ("auth_tokens",)).fetchone()
    except sqlite3.Error as e:
        raise LocalImportError(f"读不到 auth_tokens（{type(e).__name__}），LobsterAI 客户端的数据格式可能变了") from None
    finally:
        conn.close()
    try:
        data = json.loads(row[0]) if row else None
    except (TypeError, ValueError):
        raise LocalImportError("auth_tokens 不是合法的 JSON，请重新登录 LobsterAI 桌面端") from None
    auth = data.get("auth") if isinstance(data, dict) and isinstance(data.get("auth"), dict) else data
    token = pick(auth, "accessToken", "access_token") if isinstance(auth, dict) else ""
    if not token:
        raise LocalImportError("LobsterAI 桌面端没有登录态，请先在桌面端登录")
    return {"accessToken": token, "refreshToken": pick(auth, "refreshToken", "refresh_token"),
            "edition": "cn", "_label": "有道 LobsterAI"}


# ---------------------------------------------------------------- 对外接口
def minimax_local_import_enabled() -> bool:
    """MiniMax 旧「从本机客户端导入」兜底通道是否开启（默认关，见 config.local_import_opt_in）。"""
    return config.local_import_opt_in("minimax")


def minimax_auth_files() -> list[Path]:
    """MiniMax Code 的 OAuth 授权文件（国内版 cn / 国际版 en 各一份）。"""
    root = _env_dir("MINIMAX_HOME", ".minimax") / "auth" / "prod"
    return sorted(root.glob("*/mcode-public/auth.json"))


def read_minimax(path: Path) -> dict:
    """读 MiniMax Code 的 OAuth 授权：records 里取第一条带 accessToken 的记录。"""
    data = _read_json(path)
    records = data.get("records") if isinstance(data, dict) else None
    if not isinstance(records, dict) or not records:
        raise LocalImportError("MiniMax Code 登录态文件格式无法识别")
    record = next((r for r in records.values()
                   if isinstance(r, dict) and isinstance(r.get("accessToken"), str) and r["accessToken"]), None)
    if record is None:
        raise LocalImportError("MiniMax Code 还没有登录（凭据里没有 accessToken）")
    region = path.parents[1].name if len(path.parents) > 1 else "cn"
    edition = "cn" if region == "cn" else "intl"
    cred = {"accessToken": record["accessToken"], "refreshToken": pick(record, "refreshToken"),
            "expiresAtMs": record.get("expiresAtMs"), "edition": edition, "authFile": str(path)}
    # 兜底通道开着时标签上直说风险：这是唯一会出现「与客户端抢同一个一次性 refresh」的路径
    risk = "，与客户端共用一次性 refresh，有互踢风险" if minimax_local_import_enabled() else ""
    cred["_label"] = f"MiniMax Code（{'国内版' if edition == 'cn' else '国际版'}）{risk}"
    return cred


def save_minimax_auth(path: Path, old_refresh: str, access: str, refresh: str, expires_at_ms: int) -> bool:
    """把续期后的令牌写回 MiniMax Code 的授权文件（auth.json + auth-state.json）。

    MiniMax 的 refreshToken 是轮换的：aiControl 续期后不写回，客户端下次续期就会用旧令牌被拒。
    只在文件里的 refreshToken 仍是续期前那一枚时才写；写失败返回 False，不影响账号库里的新凭据。
    """
    import tempfile
    try:
        data = _read_json(path)
        if not isinstance(data, dict) or not isinstance(data.get("records"), dict):
            return False
        target = None
        for key, rec in data["records"].items():
            if isinstance(rec, dict) and (rec.get("refreshToken") == old_refresh or rec.get("accessToken")):
                target = key
                break
        if target is None:
            return False
        rec = dict(data["records"][target])
        if old_refresh and rec.get("refreshToken") and rec.get("refreshToken") != old_refresh:
            return False    # 客户端已经自己续过一次，别覆盖
        state_path = path.with_name("auth-state.json")
        try:
            state_gen = int(_read_json(state_path).get("generation") or 0)
        except Exception:
            state_gen = 0
        generation = max(int(rec.get("generation") or 0), state_gen) + 1
        rec.update({"schemaVersion": 1, "accessToken": access, "refreshToken": refresh, "tokenType": "Bearer",
                    "clientId": "mcode-public", "audience": "agent-backend",
                    "expiresAtMs": expires_at_ms, "generation": generation})
        data["records"][target] = rec
        _atomic_json(path, data)
        if state_path.exists():
            try:
                state = _read_json(state_path)
                if isinstance(state, dict):
                    state["generation"] = generation
                    state["expiresAtMs"] = expires_at_ms
                    _atomic_json(state_path, state)
            except Exception:
                pass
        refresh_file = path.parent / "refresh" / "auth.json"
        try:
            refresh_file.unlink()
        except OSError:
            pass
        return True
    except Exception:
        return False


def _atomic_json(path: Path, data) -> None:
    import tempfile
    fd, temp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(temp, path)
    except Exception:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- 千问办公 QwenWork
_QWENWORK_DIRS = {"cn": "QwenWorkCN", "intl": "QwenWork"}
_QWENWORK_AUTH_FILES = ("auth-v2.dat", "auth.dat")


def qwenwork_roots() -> list[tuple[str, Path]]:
    """本机千问办公客户端的数据目录：国内版 QwenWorkCN / 国际版 QwenWork（%APPDATA% 下）。"""
    base = _env_dir("APPDATA", "AppData", "Roaming")
    return [(edition, base / name) for edition, name in _QWENWORK_DIRS.items() if (base / name).is_dir()]


def read_qwenwork(root: Path, edition: str | None = None) -> dict:
    """读千问办公客户端登录态：auth-v2.dat（旧版 auth.dat）= "v10" + 12 字节 nonce + AES-256-GCM(会话 JSON)。

    密钥在 Local State 的 os_crypt.encrypted_key 里（DPAPI 保护）。会话 JSON 含 token / refreshToken /
    expiresAt / user{id,name,username,email}；优先 auth-v2.dat（新），没有再用 auth.dat。
    """
    root = Path(root)
    edition = edition if edition in ("cn", "intl") else ("cn" if root.name == "QwenWorkCN" else "intl")
    raw, used = None, ""
    for name in _QWENWORK_AUTH_FILES:
        candidate = root / name
        if candidate.is_file():
            raw, used = candidate.read_bytes(), name
            break
    if raw is None:
        raise LocalImportError("目录里没有 auth-v2.dat / auth.dat，请先在千问办公客户端登录")
    if raw[:3] != b"v10":
        raise LocalImportError(f"{used} 格式无法识别")
    if len(raw) < 3 + 12 + 16:
        raise LocalImportError(f"{used} 过短，可能正被客户端改写，请稍后重试")
    state = _read_json(root / "Local State")
    crypt = state.get("os_crypt") if isinstance(state, dict) else None
    if not isinstance(crypt, dict):
        raise LocalImportError("Local State 里缺少 os_crypt 配置")
    try:
        key_blob = base64.b64decode(crypt.get("encrypted_key") or "")
    except (ValueError, TypeError):
        key_blob = b""
    if key_blob[:5] != b"DPAPI":
        raise LocalImportError("Local State 的 os_crypt 结构变了")
    try:
        key = _dpapi_unprotect(key_blob[5:])
        session = json.loads(AESGCM(key).decrypt(raw[3:15], raw[15:], None).decode("utf-8"))
    except LocalImportError:
        raise
    except Exception as e:
        raise LocalImportError(f"解密登录态失败（{type(e).__name__}），请打开千问办公重新登录一次") from None
    if not isinstance(session, dict):
        raise LocalImportError("登录态不是 JSON 对象")
    token = pick(session, "token", "accessToken", "access_token")
    if not token:
        raise LocalImportError("登录态里没有 token")
    user = session.get("user") if isinstance(session.get("user"), dict) else {}
    cred = {"token": token, "edition": edition,
            "refreshToken": pick(session, "refreshToken", "refresh_token")}
    if uid := pick(user, "id", "uid"):
        cred["uid"] = uid
    username = pick(user, "name", "username") or pick(user, "email")
    if username:
        cred["username"] = username
    if pick(user, "email"):
        cred["email"] = pick(user, "email")
    for key_name in ("planName", "tier"):
        if pick(user, key_name):
            cred[key_name] = pick(user, key_name)
    if expires := pick(session, "expiresAt"):
        cred["expiresAt"] = expires
    cred["authFile"] = str(root / used)
    cred["_label"] = f"千问办公{'（国际版）' if edition == 'intl' else ''} {username or root.name}".strip()
    return cred


# ---- 千问办公：magpie plugin-auth.json 里的登录态（只读）
def qwenwork_magpie_keys() -> list[str]:
    """magpie plugin-auth.json 里的千问办公条目（qwenwork / qwenwork#xxxxxx）；文件不在时返回空。"""
    try:
        data = _read_json(_magpie_auth_path())
    except LocalImportError:
        return []
    if not isinstance(data, dict):
        return []
    return sorted(k for k in data if k == "qwenwork" or k.startswith("qwenwork#"))


def read_qwenwork_magpie(key: str | None = None, *, uid: str = "", email: str = "") -> dict:
    """只读：把 magpie 的千问办公登录态（deviceToken）转成适配器凭据。

    **只读、不回写、不刷新**：千问的 /api/v1/deviceToken/refresh 是一次性轮换，magpie 在 401 时
    会调它并落盘换出来的新令牌；aiControl 若也去刷一次，两边先刷的那份立刻被对方作废，等于互相
    踢下线。所以这里只取 magpie 已经续好的那份（它刷完 aiControl 跟着用就行）。

    key 缺省时按 uid / email 匹配唯一一条；两样都没给、或匹配不到、或多条命中都返回空 dict——
    宁可判「读不到」，也不能猜成别的账号（deviceToken 就是账号全权）。
    """
    data = _read_json(_magpie_auth_path())
    if not isinstance(data, dict):
        return {}
    candidates = [k for k in data if k == "qwenwork" or k.startswith("qwenwork#")]
    if key:
        chosen = key if isinstance(data.get(key), dict) else ""
    else:
        uid, email = str(uid or "").strip(), str(email or "").strip().lower()
        if not uid and not email:
            return {}
        hits = []
        for name in candidates:
            entry = data.get(name)
            if not isinstance(entry, dict):
                continue
            entry_uid = str(entry.get("uid") or "").strip()
            entry_email = str(entry.get("email") or "").strip().lower()
            same = (uid and entry_uid and uid == entry_uid) or (email and entry_email and email == entry_email)
            if same:
                hits.append(name)
        chosen = hits[0] if len(hits) == 1 else ""
    if not chosen:
        return {}
    entry = data.get(chosen)
    if not isinstance(entry, dict):
        return {}
    token = str(entry.get("deviceToken") or entry.get("access") or "").strip()
    if not token:
        return {}
    cred = {"token": token, "edition": "cn", "magpie_key": chosen, "source": f"magpie:{chosen}"}
    if entry.get("uid"):
        cred["uid"] = str(entry["uid"])
    if entry.get("email"):
        cred["email"] = str(entry["email"])
    if entry.get("name"):
        cred["username"] = str(entry["name"])
    if entry.get("accountId"):
        cred["accountId"] = str(entry["accountId"])
        
    cred["_label"] = f"千问办公（magpie {entry.get('name') or chosen}）"
    return cred


# ---------------------------------------------------------------- 商汤小浣熊（桌面客户端）
_RACCOON_DESKTOP_AUTH = (".office-raccoon", "agent", "config", "auth.json")


def _raccoon_desktop_auth_file() -> Path:
    """商汤小浣熊桌面客户端（@raccoonoffice-desktop）落盘的登录态：~/.office-raccoon/agent/config/auth.json。"""
    return Path.home().joinpath(*_RACCOON_DESKTOP_AUTH)


def read_raccoon_desktop(path: Path | None = None) -> dict:
    """桌面客户端的 auth.json 里是 agent 用的 access_token（JWT，iss=xiaohuanxiong.com/iam）+ office_identity。

    和网页 Cookie 里的 raccoon_token 是同一套 Bearer 令牌，适配器直接吃 cookie 形式。
    """
    source = Path(path) if path else _raccoon_desktop_auth_file()
    data = _read_json(source)
    if not isinstance(data, dict):
        raise LocalImportError("auth.json 不是 JSON 对象")
    token = pick(data, "access_token", "accessToken", "token")
    if not token:
        raise LocalImportError("商汤小浣熊客户端的 auth.json 里没有 access_token，请先在客户端登录")
    cred = {"cookie": f"raccoon_token={token}", "edition": "cn"}
    if identity := pick(data, "office_identity"):
        cred["office_identity"] = identity
    cred["authFile"] = str(source)
    cred["_label"] = "商汤小浣熊（桌面客户端）"
    return cred


# ---------------------------------------------------------------- OfficeAce（桌面客户端）
_OFFICEACE_SESSION = (".office-claw", "session.cookie")


def _officeace_session_file() -> Path:
    """OfficeAce 桌面端本地会话：~/.office-claw/session.cookie（"OC-DPAPI-1" + base64 DPAPI 密文）。"""
    return Path.home().joinpath(*_OFFICEACE_SESSION)


def read_officeace_session(path: Path | None = None) -> dict:
    source = Path(path) if path else _officeace_session_file()
    try:
        text = source.read_text(encoding="utf-8").strip()
    except OSError as e:
        raise LocalImportError(f"读不到 OfficeAce 会话文件（{type(e).__name__}）") from None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        raise LocalImportError("OfficeAce 会话文件为空，请先打开客户端登录")
    payload = "".join(lines[1:]) if lines[0].startswith("OC-DPAPI-") else "".join(lines)
    try:
        blob = base64.b64decode(payload)
    except (ValueError, TypeError):
        raise LocalImportError("OfficeAce 会话文件编码异常") from None
    if blob[:4] != b"\x01\x00\x00\x00":
        # DPAPI blob 以 01 00 00 00 开头（data 段）；不是的话按明文 JSON 试一次
        try:
            obj = json.loads(payload)
            blob = b""
        except ValueError:
            raise LocalImportError("OfficeAce 会话文件格式无法识别") from None
    else:
        try:
            plain = _dpapi_unprotect(blob).decode("utf-8")
            obj = json.loads(plain)
        except LocalImportError:
            raise
        except Exception as e:
            raise LocalImportError(f"解密 OfficeAce 会话失败（{type(e).__name__}），请在客户端重新登录") from None
    if not isinstance(obj, dict):
        raise LocalImportError("OfficeAce 会话内容不是 JSON 对象")
    sid = str(obj.get("value") or obj.get("oc_sid") or "").strip()
    if not sid:
        raise LocalImportError("OfficeAce 会话里没有 oc_sid，请先打开客户端登录")
    cred = {"cookie": f"oc_sid={sid}", "edition": "cn"}
    if isinstance(obj.get("expires"), (int, float)) and not isinstance(obj.get("expires"), bool):
        cred["expiresAt"] = obj["expires"]
    cred["authFile"] = str(source)
    cred["_label"] = "OfficeAce（桌面客户端）"
    return cred


# ---------------------------------------------------------------- 讯飞 Loomy（magpie plugin-auth 登录态）
def _magpie_auth_path() -> Path:
    from . import magpie_bridge
    return magpie_bridge.auth_path()


def _loomy_label(entry: dict, key: str) -> str:
    phone = str(entry.get("phone") or "").strip()
    if phone:
        masked = phone[:3] + "****" + phone[-4:] if len(phone) >= 8 else "****"
        return f"讯飞 Loomy {masked}"
    return "讯飞 Loomy" if key == "loomy" else f"讯飞 Loomy（{key.split('#', 1)[-1]}）"


def loomy_magpie_keys() -> list[str]:
    """magpie plugin-auth.json 里的 Loomy 登录态条目（loomy / loomy#xxxxx）。文件不在时返回空。"""
    try:
        data = _read_json(_magpie_auth_path())
    except LocalImportError:
        return []
    if not isinstance(data, dict):
        return []
    return sorted(k for k in data if k == "loomy" or k.startswith("loomy#"))


def read_loomy_magpie(key: str) -> dict:
    """把 magpie 的 Loomy 登录态转成适配器凭据（token = 条目的 access，webSession 一并带上）。"""
    data = _read_json(_magpie_auth_path())
    entry = data.get(key) if isinstance(data, dict) else None
    if not isinstance(entry, dict):
        raise LocalImportError("magpie 的 plugin-auth.json 里没有这条 Loomy 登录态（可能已退出或文件被改写）")
    token = str(entry.get("access") or "").strip()
    if not token:
        raise LocalImportError("magpie 的 Loomy 登录态里没有访问令牌，请在 Loomy 客户端重新登录后同步")
    cred = {"token": token}
    if web := str(entry.get("webSession") or "").strip():
        cred["webSession"] = web
    uid = entry.get("uid") or entry.get("userId")
    if uid:
        cred["uid"] = str(uid)
    if entry.get("accountId"):
        cred["accountId"] = str(entry["accountId"])
    cred["source"] = f"magpie:{key}"
    cred["_label"] = _loomy_label(entry, key)
    return cred



def _candidates(platform: str) -> list[tuple]:
    """(版本, 显示名, 来源标识, 读取函数)。来源标识用于导入时按同一个文件再读一遍。"""
    if platform == "trae":
        return [("cn", f"Trae（{p.parents[2].name}）", str(p), (lambda p=p: read_trae(p)))
                for p in _trae_storage_files()]
    if platform == "workbuddy":
        return [("cn", p.stem, str(p), (lambda p=p: read_workbuddy(p))) for p in workbuddy_auth_files()]
    if platform == "qoder":
        return [(edition, f"Qoder {'国际版' if edition == 'intl' else '国内版'}（{root.name}）", str(root),
                 (lambda root=root, edition=edition: read_qoder(root, edition)))
                for edition in ("cn", "intl") for root in _qoder_auth_dirs(edition)]
    if platform == "badazi":
        base = dumate_dir()
        if not base.is_dir():
            return []
        # 运行时才解密 Cookie（客户端刷新后自动跟上），所以这里只验证能不能读
        out = [("cn", "百度搭子", str(base), lambda: (read_dumate_cookies(), {"local": True, "edition": "cn"})[1])]
        # 客户端在同一份 auth.json 里能保存多个账号档案（accountProfiles）：当前登录的那个就是上面这条，
        # 其余档案各自一行候选（来源带 #uid），凭据里记 profile_uid，运行时按档案解密它自己的 Cookie。
        try:
            profiles = read_dumate_profiles(str(base))
        except LocalImportError:
            profiles = []
        for item in profiles:
            uid = str(item.get("uid") or "").strip()
            if not uid or item.get("active") or not item.get("has_cookies"):
                continue
            name = str(item.get("name") or "").strip() or uid[:8]
            out.append(("cn", f"百度搭子（{name}）", f"{base}#{uid}",
                        (lambda uid=uid: (read_dumate_cookies(profile_uid=uid),
                                          {"local": True, "edition": "cn", "profile_uid": uid})[1])))
        return out
    if platform == "youdao":
        return [("cn", "有道 LobsterAI", str(p), (lambda p=p: read_lobsterai(p)))
                for p in _lobsterai_db_files() if p.is_file()]
    if platform == "doubao":
        # 豆包工作的 Chromium 配置：每个配置目录是一份独立的登录态（Default / Profile 2 …）
        return [("cn", f"豆包工作（{p.name}）", str(p), (lambda p=p: read_doubao_work(p)))
                for p in doubao_work_profiles()]
    if platform == "minimax":
        # 兜底通道默认关：MiniMax 走自己的设备授权，连客户端 auth 目录都不去列，更不会读
        if not minimax_local_import_enabled():
            return []
        return [(("cn" if p.parents[1].name == "cn" else "intl"),
                 f"MiniMax Code（{'国内版' if p.parents[1].name == 'cn' else '国际版'}；"
                 f"与客户端共用一次性 refresh，有互踢风险）", str(p),
                 (lambda p=p: read_minimax(p)))
                for p in minimax_auth_files()]
    if platform == "qwenwork":
        return [(edition, f"千问办公（{'国内版' if edition == 'cn' else '国际版'}）", str(root),
                 (lambda root=root, edition=edition: read_qwenwork(root, edition)))
                for edition, root in qwenwork_roots()
                if any((root / name).is_file() for name in _QWENWORK_AUTH_FILES)]
    if platform == "xiaohuanxiong":
        auth = _raccoon_desktop_auth_file()
        return [("cn", "商汤小浣熊（桌面客户端）", str(auth), read_raccoon_desktop)] if auth.is_file() else []
    if platform == "officeace":
        session = _officeace_session_file()
        return [("cn", "OfficeAce（桌面客户端）", str(session), read_officeace_session)] if session.is_file() else []
    if platform == "loomy":
        # Loomy 没有公开的客户端凭据文件：登录态由 magpie 插件保存（plugin-auth.json 的 loomy 条目）
        path = _magpie_auth_path()
        return [("cn", "讯飞 Loomy（magpie 登录态）", f"{path}#{key}",
                 (lambda key=key: read_loomy_magpie(key)))
                for key in loomy_magpie_keys()]
    raise LocalImportError(f"{platform} 不支持从本机客户端导入")


def credential_locations(platform: str) -> list[str]:
    """这个平台的登录态在本机的文件 / 目录路径（只给路径，不读内容、不解密、不带任何令牌）。

    面板的「复制路径」按钮用：用户拿它去文件管理器里找，或粘给客户端的导入对话框。路径表复用
    _candidates——和「从本机客户端导入」扫的是同一处，不另立一份，免得两边指向不同的文件。
    """
    try:
        found = [str(path) for _edition, _label, path, _reader in _candidates(str(platform or ""))]
    except Exception:
        return []
    out: list[str] = []
    for path in found:
        # _candidates 用「文件#档案」区分同一份文件里的多个账号（百度搭子 / Loomy）；
        # 复制给用户看的只能是真实路径，井号后面那截档案标识去掉
        text = str(path or "").split("#", 1)[0].strip()
        if text and text not in out:
            out.append(text)
    return out

def scan(platform: str) -> list[dict]:
    """列出本机可导入的登录态。只做只读检查，返回项里不带任何密钥。

    登录态是加密信封而本机还没有密钥时，这一项带 needs_key / key_id：面板据此给出「获取密钥」的入口。
    """
    items = []
    for edition, label, source, reader in _candidates(platform):
        item = {"platform": platform, "edition": edition, "label": label, "source": source,
                "ready": True, "error": "", "note": "", "needs_key": False, "key_id": ""}
        try:
            cred = reader()
        except LocalImportError as e:
            item.update(ready=False, error=str(e), needs_key=e.needs_key, key_id=e.key_id)
        except Exception as e:  # 客户端改格式时的兜底：如实报告，不让整个列表失败
            item.update(ready=False, error=f"读取失败（{type(e).__name__}: {e}）")
        else:
            item["label"] = cred.get("_label") or label
            item["edition"] = cred.get("edition", edition)
            item["note"] = cred.get("_note", "")
        items.append(item)
    return items


def scan_all() -> list[dict]:
    """P1：一次扫描本机所有支持导入的客户端。每个平台独立兜底，一个平台出错不影响其他平台。"""
    out = []
    for platform in PLATFORMS:
        try:
            items = scan(platform)
            error = ""
        except Exception as e:      # _candidates 本身出错（如客户端目录不可读）
            items, error = [], f"扫描失败（{type(e).__name__}: {e}）"
        out.append({"platform": platform, "items": items, "error": error,
                    "ready": sum(1 for item in items if item.get("ready"))})
    return out


def credential_for(platform: str, source: str) -> tuple[str, str, str]:
    """按 scan 结果里的 source 再读一遍，返回 (凭据 JSON 字符串, 版本, 显示名)。不在扫描结果里就报错。"""
    for edition, label, path, reader in _candidates(platform):
        if path != source:
            continue
        cred = reader()
        name = cred.pop("_label", None) or label
        cred.pop("_note", None)
        if platform == "qoder":
            # 设备风控标识在导入时才取：要运行客户端自带的组件，不适合放在只读的扫描里
            cred.update(_umid_identity(cred.get("edition", edition)))
            if sys.platform == "win32":
                arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(_platform.machine().lower(), "x86_64")
                cred.setdefault("machine_os", f"{arch}_windows")
                cred.setdefault("hostname", socket.gethostname())
        return json.dumps(cred, ensure_ascii=False), cred.get("edition", edition), name
    raise LocalImportError("没有找到这个来源，请重新扫描")
