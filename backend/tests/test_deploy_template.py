"""F84 systemd 部署模板：单元文件结构完整、占位符齐全、安装脚本语法通过并引用同一模板。"""
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
UNIT = ROOT / "deploy" / "ai-control.service"
SCRIPT = ROOT / "tools" / "install_systemd.sh"


def _bash_sees_windows_path(bash: str, probe: Path) -> bool:
    """判断 PATH 上的 bash 能否看到 Windows 绝对路径。

    Windows 上 shutil.which("bash") 常命中 WSL 的 bash.exe，而 WSL 不认 C:\\... 路径
    （反斜杠被吃掉），于是 bash -n <Windows 路径> 必然 127。用被测脚本自身做一次探测：
    这个 bash 能看到该路径，才说明它可以真正解析这个文件。
    """
    result = subprocess.run([bash, "-c", 'test -f "$1"', "_", str(probe)], capture_output=True, text=True)
    return result.returncode == 0


def test_unit_template_has_required_sections_and_placeholders():
    text = UNIT.read_text(encoding="utf-8")
    for section in ("[Unit]", "[Service]", "[Install]"):
        assert section in text
    for key in ("Description=", "After=network-online.target", "User=@RUN_USER@", "Group=@RUN_USER@",
                "WorkingDirectory=@DIR@/backend", "Environment=AICTRL_DATA_DIR=@DATA_DIR@",
                "Environment=AICTRL_STATIC_DIR=@DIR@/frontend/dist",
                "Environment=AICTRL_LISTEN_HOST=@HOST@", "Environment=AICTRL_LISTEN_PORT=@PORT@",
                "Environment=AICTRL_AUTH=multi", "EnvironmentFile=-/etc/ai-control.env",
                "ExecStart=@DIR@/backend/.venv/bin/python -m uvicorn app.main:app --host @HOST@ --port @PORT@",
                "Restart=on-failure", "TimeoutStopSec=30", "ReadWritePaths=@DATA_DIR@",
                "WantedBy=multi-user.target"):
        assert key in text, key
    # 口令类环境变量不写进单元文件（放 /etc/ai-control.env）
    assert "AICTRL_TOKEN=" not in text and "AICTRL_SETUP_TOKEN=" not in text


def test_install_script_syntax_and_wiring():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "set -euo pipefail" in text
    assert "deploy/ai-control.service" in text
    assert "systemctl daemon-reload" in text and "systemctl enable ai-control.service" in text
    assert "python3 -m venv" in text and "useradd --system" in text
    assert "--no-start" in text
    # 模板里每个 @占位符@ 安装脚本都要替换
    unit = UNIT.read_text(encoding="utf-8")
    for placeholder in set(re.findall(r"@[A-Z_]+@", unit)):
        assert placeholder in text, placeholder
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("环境没有 bash，无法执行 bash -n（上面的静态断言已全部执行）")
    if sys.platform == "win32" and not _bash_sees_windows_path(bash, SCRIPT):
        pytest.skip(
            f"WSL bash cannot parse Windows paths：{bash} 看不到 {SCRIPT}；"
            "本次跳过仅限 Windows + WSL bash，Linux/CI 与原生 POSIX bash 照常执行 bash -n"
        )
    result = subprocess.run([bash, "-n", str(SCRIPT)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
