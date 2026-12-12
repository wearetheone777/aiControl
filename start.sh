#!/usr/bin/env sh
# Linux / macOS：sh start.sh
cd "$(dirname "$0")" || exit 1
for py in python3 python; do
  command -v "$py" >/dev/null 2>&1 && exec "$py" run.py "$@"
done
echo "未找到 Python。请先安装 Python 3.10 或更高版本。" >&2
exit 1
