#!/bin/bash
# macOS：双击本文件即可启动（首次如提示无法打开，在文件上右键 → 打开）
cd "$(dirname "$0")" || exit 1
if command -v python3 >/dev/null 2>&1; then
  python3 run.py
else
  echo "未找到 Python。请先安装 Python 3.10 或更高版本：https://www.python.org/downloads/"
  read -r -p "按回车关闭…"
fi
