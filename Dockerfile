# aiControl 服务端部署镜像
# 后端：Starlette + 纯标准库 sqlite3；面板：frontend/dist 零构建静态文件
FROM python:3.12-slim

WORKDIR /app

# 安装后端依赖（含 pytest，简单起见整份 requirements 全装；不引入新依赖）
COPY backend/requirements.txt /app/backend/requirements.txt
RUN python -m pip install --no-cache-dir -r /app/backend/requirements.txt

# backend/ 与静态面板拷入镜像；.dockerignore 已排除 data/build/dist 等大目录
COPY backend/ /app/backend
COPY frontend/dist/ /app/frontend/dist

# 数据目录挂卷持久化；静态目录指向镜像内面板；监听 0.0.0.0 供容器外访问
ENV AICTRL_DATA_DIR=/data \
    AICTRL_STATIC_DIR=/app/frontend/dist \
    AICTRL_LISTEN_HOST=0.0.0.0 \
    AICTRL_LISTEN_PORT=8123 \
    AICTRL_AUTH=multi

# SQLite/密钥等持久化数据放在 /data，务必用卷挂载，否则容器重建后数据丢失
VOLUME ["/data"]
EXPOSE 8123

# 镜像默认多用户模式：首次在浏览器完成管理员初始化；可选 AICTRL_SETUP_TOKEN 防止被别人抢先初始化。
# 单用户模式（免登录）只应在可信的环回地址上使用；监听 0.0.0.0 时必须设 AICTRL_TOKEN，否则启动会拒绝。
# 对外访问请再套 TLS 反向代理（本镜像只监听明文 HTTP）。
CMD ["sh", "-c", "cd /app/backend && exec uvicorn app.main:app --host 0.0.0.0 --port 8123"]
