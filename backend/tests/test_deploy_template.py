"""F84 systemd 部署模板：单元文件结构完整、占位符齐全、安装脚本语法通过并引用同一模板。"""
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UNIT = ROOT / "deploy" / "ai-control.service"
SCRIPT = ROOT / "tools" / "install_systemd.sh"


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
    if shutil.which("bash"):
        result = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
