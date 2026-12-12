"""本地凭据加解密：Fernet，密钥自动生成落 data/.secret.key。

decrypt 对非 Fernet 字符串（历史明文/手工录入）原样返回，避免签到链路崩溃。
"""
from __future__ import annotations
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
