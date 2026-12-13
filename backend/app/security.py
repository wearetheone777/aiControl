"""本地凭据加解密：Fernet，密钥自动生成落 data/.secret.key。

decrypt 对非 Fernet 字符串（历史明文/手工录入）原样返回，避免签到链路崩溃。
"""
from __future__ import annotations
import base64
from functools import lru_cache
from cryptography.fernet import Fernet, InvalidToken
from .config import SECRET_KEY_PATH


@lru_cache(maxsize=1)
def _fernet() -> Fernet:
    if SECRET_KEY_PATH.exists():
        key = SECRET_KEY_PATH.read_bytes().strip()
    else:
        key = Fernet.generate_key()
        SECRET_KEY_PATH.write_bytes(key)
    return Fernet(key)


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
