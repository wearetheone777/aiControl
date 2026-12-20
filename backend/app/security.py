"""本地凭据加解密：Fernet，密钥自动生成落 data/.secret.key。

Windows 上密钥文件用当前 Windows 用户的 DPAPI（CryptProtectData）包了一层：文件以 b"AIC-DPAPI1\\n" 开头，
后面是 DPAPI 密文，解开后才是 Fernet 密钥。老的明文密钥文件照读，读到后先做一次往返校验再原子替换成
DPAPI 形式（失败保持明文，不让密钥写丢）。Linux / Android / macOS 没有 DPAPI，照旧是明文密钥文件。

decrypt 对非 Fernet 字符串（历史明文/手工录入）原样返回，避免签到链路崩溃。
"""
from __future__ import annotations

import base64
import ctypes
import os
import sys
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from . import config

_DPAPI_PREFIX = b"AIC-DPAPI1\n"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


class SecretKeyError(Exception):
    """密钥文件在，但解不开（DPAPI 换了 Windows 用户 / 机器，或文件损坏）。"""


if sys.platform == "win32":
    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _crypt32.CryptProtectData.argtypes = [ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.c_void_p,
                                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                          ctypes.POINTER(_DataBlob)]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.c_void_p,
                                            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                            ctypes.POINTER(_DataBlob)]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p


def _dpapi_available() -> bool:
    return sys.platform == "win32"


def _in_blob(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    return _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi_protect(data: bytes) -> bytes:
    """CryptProtectData：当前 Windows 用户范围；不弹 UI。"""
    if not _dpapi_available():
        raise OSError("DPAPI 只在 Windows 上可用")
    blob_in, _keep = _in_blob(data)
    blob_out = _DataBlob()
    ok = _crypt32.CryptProtectData(ctypes.byref(blob_in), "aiControl .secret.key", None, None, None,
                                   _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out))
    if not ok:
        raise OSError(f"CryptProtectData 失败（错误码 {ctypes.get_last_error()}）")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        _kernel32.LocalFree(blob_out.pbData)


def _dpapi_unprotect(data: bytes) -> bytes:
    if not _dpapi_available():
        raise OSError("DPAPI 只在 Windows 上可用")
    blob_in, _keep = _in_blob(data)
    blob_out = _DataBlob()
    ok = _crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None,
                                     _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out))
    if not ok:
        raise OSError(f"CryptUnprotectData 失败（错误码 {ctypes.get_last_error()}）")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        _kernel32.LocalFree(blob_out.pbData)


def _wrap_key(key: bytes) -> bytes:
    """落盘前包一层：Windows 且 DPAPI 往返校验通过 → DPAPI 包装；否则明文。"""
    if _dpapi_available():
        try:
            blob = _dpapi_protect(key)
            if _dpapi_unprotect(blob) == key:
                return _DPAPI_PREFIX + blob
        except OSError:
            pass
    return key


def _atomic_write(path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _unwrap(raw: bytes) -> bytes:
    if raw.startswith(_DPAPI_PREFIX):
        try:
            return _dpapi_unprotect(raw[len(_DPAPI_PREFIX):]).strip()
        except OSError as e:
            raise SecretKeyError(f"{config.SECRET_KEY_PATH} 用当前 Windows 用户的 DPAPI 解不开（{e}）；"
                                 "换过 Windows 用户或机器时请带上原来的 .secret.key，或重新填写凭据") from None
    return raw.strip()


def key_protected() -> bool:
    """当前 .secret.key 是不是 DPAPI 包装的（doctor 用；文件不在 → False）。"""
    try:
        return config.SECRET_KEY_PATH.read_bytes().startswith(_DPAPI_PREFIX)
    except OSError:
        return False


def read_key_bytes() -> bytes:
    """只读现有密钥文件（不生成、不迁移）：DPAPI 包装的先解开，老明文照读。文件不在抛 FileNotFoundError。"""
    return _unwrap(config.SECRET_KEY_PATH.read_bytes())


def _upgrade_plaintext(path, key: bytes) -> None:
    """Windows 上老的明文 .secret.key 迁成 DPAPI 包装：先校验往返再原子替换；失败保持原样。"""
    if not _dpapi_available() or not key:
        return
    try:
        blob = _dpapi_protect(key)
        if _dpapi_unprotect(blob) != key:
            return
        _atomic_write(path, _DPAPI_PREFIX + blob)
    except OSError:
        pass


def secret_key() -> bytes:
    """本机 Fernet 密钥的原始字节。文件不在就生成并写盘（Windows 上 DPAPI 包装）；
    Windows 上读到老的明文密钥时顺手迁移成 DPAPI 形式。"""
    path = config.SECRET_KEY_PATH
    if path.exists():
        raw = path.read_bytes()
        if raw.startswith(_DPAPI_PREFIX):
            return _unwrap(raw)
        key = raw.strip()
        _upgrade_plaintext(path, key)
        return key
    key = Fernet.generate_key()
    _atomic_write(path, _wrap_key(key))
    return key


@lru_cache(maxsize=1)
def _fernet() -> Fernet:
    return Fernet(secret_key())


def encrypt(plain: str | None) -> str | None:
    if plain is None or plain == "":
        return plain
    return _fernet().encrypt(plain.encode("utf-8")).decode("ascii")


def decrypt(token: str | None) -> str | None:
    if not token:
        return token
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeDecodeError):
        # 非 Fernet token -> 视为明文，原样返回
        return token


def is_ciphertext(token: str | None) -> bool:
    """这段文本是不是 Fernet 密文的形状（不管本机密钥解不解得开）。

    decrypt 解不开时会把原文当明文返回，所以"数据目录搬了机器、没带上 .secret.key"时，
    光看 decrypt 的结果分不出真明文和解不开的密文；导出备份前靠这里识别。
    """
    if not token:
        return False
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return False
    # 版本号 1 字节 + 时间戳 8 + IV 16 + 密文至少 16 + HMAC 32
    return len(raw) >= 73 and raw[0] == 0x80
