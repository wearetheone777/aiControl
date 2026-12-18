#!/usr/bin/env bash
# F84：把 aiControl 安装成 systemd 服务（Linux 服务器 / NAS 通用）。
#
#   sudo bash tools/install_systemd.sh [--dir /opt/aiControl] [--port 8123] \
#        [--user aicontrol] [--data-dir /var/lib/ai-control] [--host 127.0.0.1] [--no-start]
#
# 做的事情：
#   1. 创建运行用户（默认 aicontrol，系统用户，不能登录）
#   2. 把当前仓库同步到 --dir（只用 tar，不依赖 rsync / git）
#   3. 建虚拟环境并安装 backend/requirements.txt
#   4. 用 deploy/ai-control.service 模板生成 /etc/systemd/system/ai-control.service
#   5. systemctl daemon-reload && enable && restart（--no-start 只 enable 不启动）
#
# 默认只监听 127.0.0.1（由反向代理终结 TLS）。直接把 --host 设成 0.0.0.0 时，
# 单用户模式必须设置 AICTRL_TOKEN，多用户模式请先完成管理员初始化再对外。
set -euo pipefail

DIR=/opt/aiControl
PORT=8123
RUN_USER=aicontrol
DATA_DIR=/var/lib/ai-control
HOST=127.0.0.1
START=1

while [ $# -gt 0 ]; do
  case "$1" in
    --dir) DIR="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --user) RUN_USER="$2"; shift 2 ;;
    --data-dir) DATA_DIR="$2"; shift 2 ;;
    --host) HOST="$2"; shift 2 ;;
    --no-start) START=0; shift ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "未知参数：$1（--help 查看用法）" >&2; exit 2 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
TEMPLATE="$REPO_DIR/deploy/ai-control.service"
UNIT=/etc/systemd/system/ai-control.service
PY="$DIR/backend/.venv/bin/python"

if [ "$(id -u)" -ne 0 ]; then
  echo "需要 root 权限：sudo bash tools/install_systemd.sh ..." >&2
  exit 1
fi
command -v systemctl >/dev/null 2>&1 || { echo "这台机器没有 systemd（systemctl 不存在）" >&2; exit 1; }
[ -f "$TEMPLATE" ] || { echo "找不到模板：$TEMPLATE" >&2; exit 1; }

if ! id -u "$RUN_USER" >/dev/null 2>&1; then
  useradd --system --home-dir "$DATA_DIR" --shell /usr/sbin/nologin "$RUN_USER"
fi

mkdir -p "$DIR"
# 同步代码：排除数据目录、虚拟环境与本地构建产物
tar -C "$REPO_DIR" \
    --exclude='./.git' --exclude='./.toolchain' --exclude='./data' \
    --exclude='./backend/data' --exclude='./backend/data-*' --exclude='./backend/.venv' \
    --exclude='./backend/build' --exclude='./backend/dist' --exclude='./android' \
    --exclude='./desktop-tauri/target' --exclude='./desktop-tauri/node_modules' \
    -cf - . | tar -C "$DIR" -xf -

python3 -m venv "$DIR/backend/.venv"
"$PY" -m pip install --quiet --disable-pip-version-check -r "$DIR/backend/requirements.txt"

mkdir -p "$DATA_DIR"
chown -R "$RUN_USER:$RUN_USER" "$DATA_DIR"
# 代码目录对运行用户只读即可（虚拟环境与静态文件要能读）
chmod -R a+rX "$DIR"

sed -e "s|@DIR@|${DIR}|g" \
    -e "s|@RUN_USER@|${RUN_USER}|g" \
    -e "s|@DATA_DIR@|${DATA_DIR}|g" \
    -e "s|@HOST@|${HOST}|g" \
    -e "s|@PORT@|${PORT}|g" \
    "$TEMPLATE" > "$UNIT"

systemctl daemon-reload
systemctl enable ai-control.service
if [ "$START" -eq 1 ]; then
  systemctl restart ai-control.service
  systemctl --no-pager --lines=0 status ai-control.service || true
fi
echo
echo "已安装：${UNIT}"
echo "监听：${HOST}:${PORT}   数据目录：${DATA_DIR}   运行用户：${RUN_USER}"
echo "首次访问：http://<主机>:${PORT}（多用户模式先初始化管理员）"
echo "查看日志：journalctl -u ai-control -f"
