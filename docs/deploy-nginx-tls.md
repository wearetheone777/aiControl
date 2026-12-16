# 服务端部署：Nginx TLS 反向代理

容器只监听明文 HTTP 8123，**不要把它直接暴露到公网**。多用户模式（`AICTRL_AUTH=multi`）通过登录会话保护接口，但密码、会话令牌和网关 Key 在明文 HTTP 下仍会被同一网络里的人看到；官方网关 Key 还会被上游调用方以 `Authorization: Bearer` 发送。

下面是最小可用的 Nginx 配置：TLS 终止在 Nginx，后端仍然只监听本机或内网。

## 1. 启动容器

在仓库根目录：

```bash
AICTRL_AUTH=multi \
AICTRL_SETUP_TOKEN="$(openssl rand -hex 16)" \
docker compose up -d
```

- `AICTRL_SETUP_TOKEN` 只在第一次初始化管理员时校验，防止服务刚起来被别人抢先建号；初始化后可以去掉。
- 数据落在宿主机 `./data`（SQLite + `.secret.key`），备份时这两个一起拷走；换机器必须带上 `.secret.key`，否则账号凭据解不开。
- 默认映射 `8123:8123`；如果前面有 Nginx，建议改成只绑本机：`ports: ["127.0.0.1:8123:8123"]`。

## 2. Nginx 配置

```nginx
server {
    listen 443 ssl http2;
    server_name aicontrol.example.com;

    ssl_certificate     /etc/letsencrypt/live/aicontrol.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/aicontrol.example.com/privkey.pem;

    # 面板和普通 API
    location / {
        proxy_pass http://127.0.0.1:8123;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    # OpenAI 兼容网关：SSE 流式必须关闭缓冲
    location /gateway/ {
        proxy_pass http://127.0.0.1:8123;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 3600s;
        chunked_transfer_encoding on;
    }
}

server {
    listen 80;
    server_name aicontrol.example.com;
    return 301 https://$host$request_uri;
}
```

## 3. 对外访问前的检查

```bash
curl -I https://aicontrol.example.com/api/health          # 200
curl -I https://aicontrol.example.com/api/accounts        # 未登录应 401
```

- 在面板「用户与审计」里确认管理员已初始化、注册开关符合预期。
- 「通知与平台 → API 网关」如果启用，必须至少创建一个 Key；监听非环回地址时没有启用的 Key 会直接拒绝网关请求。
- 反向代理后面，`AICTRL_SETUP_TOKEN` 可以删除；会话令牌默认 7 天，可在面板调整。
- 每日备份：`./data/aicontrol.db` 与 `./data/.secret.key` 必须一起备份；截图目录和客户端快照可以按需保留。
