"""F94：.secret.key 的 Windows DPAPI 保护——新密钥 DPAPI 包装、老明文照读并迁移、损坏报错、非 Windows 明文回退。"""
import os
import sys

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest  # noqa: E402
from cryptography.fernet import Fernet  # noqa: E402

from app import config, security  # noqa: E402

WIN = sys.platform == "win32"


@pytest.fixture(autouse=True)
def _fresh_key_cache():
    security._fernet.cache_clear()
    yield
    security._fernet.cache_clear()


@pytest.fixture()
def key_path(tmp_path, monkeypatch):
    path = tmp_path / ".secret.key"
    monkeypatch.setattr(config, "SECRET_KEY_PATH", path)
    security._fernet.cache_clear()
    return path


def test_new_key_file_plaintext_when_dpapi_unavailable(key_path, monkeypatch):
    monkeypatch.setattr(security, "_dpapi_available", lambda: False)
    key = security.secret_key()
    assert key_path.read_bytes().strip() == key
    assert security.key_protected() is False
    assert security.read_key_bytes() == key
    assert security.decrypt(security.encrypt("y")) == "y"


def test_legacy_plaintext_key_is_read_and_left_alone_when_dpapi_unavailable(key_path, monkeypatch):
    monkeypatch.setattr(security, "_dpapi_available", lambda: False)
    key = Fernet.generate_key()
    key_path.write_bytes(key)
    assert security.secret_key() == key
    assert key_path.read_bytes() == key          # 没 DPAPI 的地方不迁移
    assert security.read_key_bytes() == key


@pytest.mark.skipif(not WIN, reason="DPAPI 只在 Windows 上")
def test_dpapi_protect_unprotect_roundtrip():
    blob = security._dpapi_protect(b"hello-dpapi")
    assert blob != b"hello-dpapi"
    assert security._dpapi_unprotect(blob) == b"hello-dpapi"


@pytest.mark.skipif(not WIN, reason="DPAPI 只在 Windows 上")
def test_windows_key_file_is_dpapi_wrapped_and_roundtrips(key_path):
    key = security.secret_key()
    raw = key_path.read_bytes()
    assert raw.startswith(security._DPAPI_PREFIX)
    assert key not in raw                        # 明文 Fernet 密钥不出现在文件里
    assert security.key_protected() is True
    assert security.read_key_bytes() == key
    assert security.secret_key() == key
    token = security.encrypt("top-secret")
    assert security.decrypt(token) == "top-secret"
    assert security.is_ciphertext(token) is True


@pytest.mark.skipif(not WIN, reason="DPAPI 只在 Windows 上")
def test_legacy_plaintext_key_is_upgraded_to_dpapi_on_windows(key_path):
    key = Fernet.generate_key()
    key_path.write_bytes(key)
    assert security.key_protected() is False
    assert security.secret_key() == key          # 老明文照读
    assert security.key_protected() is True      # 读过后迁移成 DPAPI 包装
    assert key not in key_path.read_bytes()
    assert security.secret_key() == key
    assert security.decrypt(security.encrypt("x")) == "x"


@pytest.mark.skipif(not WIN, reason="DPAPI 只在 Windows 上")
def test_corrupt_dpapi_blob_is_a_clear_error(key_path):
    key_path.write_bytes(security._DPAPI_PREFIX + b"not-a-dpapi-blob")
    with pytest.raises(security.SecretKeyError) as caught:
        security.secret_key()
    assert "DPAPI" in str(caught.value) and ".secret.key" in str(caught.value)
    with pytest.raises(security.SecretKeyError):
        security.read_key_bytes()


@pytest.mark.skipif(not WIN, reason="DPAPI 只在 Windows 上")
def test_pool_server_secret_is_the_unwrapped_key(key_path):
    from app.gateway import pool
    key = security.secret_key()
    assert pool._server_secret() == key          # 不是文件里那坨 DPAPI 密文


@pytest.mark.skipif(not WIN, reason="DPAPI 只在 Windows 上")
def test_doctor_reports_dpapi_protection(key_path):
    from app.db import init_db, reset_data
    from app.services import doctor
    init_db()
    reset_data()
    try:
        security.secret_key()
        report = doctor.run(include_host=False)
        item = next(i for i in report["checks"] if i["key"] == "secret_key")
        assert item["level"] == "ok" and "DPAPI" in item["message"]
    finally:
        reset_data()
