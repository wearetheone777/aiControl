"""数据库隔离守卫回归（2026-12-25 主库被测试清空事故）。

事故链：test_adapter_contract.py 在设置 AICTRL_DATA_DIR 之前就 import app.adapters.http，
app.config 在导入期把 DB_PATH 固定为真实 backend/data/aicontrol.db；随后测试 fixture 只把
config.DATA_DIR monkeypatch 到临时目录再调用 reset_data()，reset_data() 只校验 DATA_DIR（放行），
而 tx()/conn() 实际用的仍是 config.DB_PATH（真实库），把全部业务表 DELETE 清空。
本文件锁定：测试进程不绑定真实库；reset_data 在 DB_PATH 指向真实库时必拒绝。
"""
import os
from pathlib import Path

import pytest

os.environ.setdefault("AICTRL_DATA_DIR", str(Path(__file__).resolve().parent / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

from app import config, db  # noqa: E402

_TESTS_DIR = Path(__file__).resolve().parent
_REAL_DB = (config.BASE_DIR / "data" / "aicontrol.db").resolve()


def test_test_process_never_binds_real_database():
    current = Path(config.DB_PATH).resolve()
    assert current != _REAL_DB
    assert (_TESTS_DIR / ".testdata").resolve() in current.parents


def test_reset_data_refuses_real_db_path_even_if_data_dir_is_tmp(tmp_path, monkeypatch):
    """复现事故：DATA_DIR 被换成临时目录（绕过旧校验），但 DB_PATH 仍是真实库时严禁清表。"""
    real_stat = _REAL_DB.stat() if _REAL_DB.exists() else None
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "DB_PATH", _REAL_DB)
    monkeypatch.delenv("AICTRL_ALLOW_DATA_RESET", raising=False)
    with pytest.raises(RuntimeError, match="拒绝清空默认数据目录"):
        db.reset_data()
    if real_stat is not None:
        after = _REAL_DB.stat()
        assert (after.st_size, after.st_mtime_ns) == (real_stat.st_size, real_stat.st_mtime_ns)


def _fresh_import_db_path(code: str) -> str:
    import subprocess
    import sys

    env = os.environ.copy()
    env.pop("AICTRL_DATA_DIR", None)
    env["AICTRL_SEED"] = "0"
    proc = subprocess.run([sys.executable, "-c", code], cwd=str(config.BASE_DIR), env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip().splitlines()[-1]


def test_adapter_contract_module_import_binds_test_db_not_real():
    """test_adapter_contract.py 作为首个测试模块被导入时，也不能把 DB_PATH 绑到真实库。"""
    tests = str(_TESTS_DIR)
    backend = str(config.BASE_DIR)
    code = (
        "import sys\n"
        f"sys.path.insert(0, {tests!r})\n"
        f"sys.path.insert(0, {backend!r})\n"
        "import test_adapter_contract\n"
        "from app import config\n"
        "print(config.DB_PATH)\n"
    )
    out = _fresh_import_db_path(code)
    assert Path(out).resolve() != _REAL_DB
    assert Path(out).resolve() == (_TESTS_DIR / ".testdata" / "aicontrol.db").resolve()


def test_conftest_bootstraps_test_data_dir_before_any_app_import():
    """即使无 AICTRL_DATA_DIR 启动，导入 conftest 后数据目录也已指到测试目录而非真实库。"""
    tests = str(_TESTS_DIR)
    backend = str(config.BASE_DIR)
    code = (
        "import sys\n"
        f"sys.path.insert(0, {backend!r})\n"
        f"sys.path.insert(0, {tests!r})\n"
        "import conftest\n"
        "from app import config\n"
        "print(config.DB_PATH)\n"
    )
    out = _fresh_import_db_path(code)
    assert Path(out).resolve() == (_TESTS_DIR / ".testdata" / "aicontrol.db").resolve()
