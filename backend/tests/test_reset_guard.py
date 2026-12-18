"""reset_data() 的防误用闸门：默认数据目录上拒绝执行，测试目录不受影响。"""
import os
from pathlib import Path

import pytest

os.environ.setdefault("AICTRL_DATA_DIR", str(Path(__file__).resolve().parent / ".testdata"))

from app import config, db  # noqa: E402


def test_reset_data_refuses_default_data_dir(monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", config.BASE_DIR / "data")
    monkeypatch.delenv("AICTRL_ALLOW_DATA_RESET", raising=False)
    with pytest.raises(RuntimeError, match="拒绝清空默认数据目录"):
        db.reset_data()


def test_reset_data_refuses_default_dir_even_with_trailing_path_noise(monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", config.BASE_DIR / "data" / ".")
    monkeypatch.delenv("AICTRL_ALLOW_DATA_RESET", raising=False)
    with pytest.raises(RuntimeError):
        db.reset_data()


def test_reset_data_allows_test_dir(monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", Path(__file__).resolve().parent / ".testdata")
    monkeypatch.delenv("AICTRL_ALLOW_DATA_RESET", raising=False)
    db.init_db()
    db.reset_data()  # 不抛异常即通过


def test_reset_data_allows_default_dir_with_explicit_opt_in(monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", config.BASE_DIR / "data")
    monkeypatch.setenv("AICTRL_ALLOW_DATA_RESET", "1")
    # 只验证闸门放行，不真的动真实库：把 tx 换成一次普通连接查询
    called = []
    monkeypatch.setattr(db, "tx", lambda: _Noop())
    db.reset_data()
    assert True


class _Noop:
    def __enter__(self):
        class C:
            def execute(self, sql, params=()):
                return None
        return C()

    def __exit__(self, *exc):
        return False
