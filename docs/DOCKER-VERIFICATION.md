# 服务端 Docker / 多用户实机验证（P12）

> 环境：Windows 11 + WSL2 Ubuntu 24.04，Docker 29.10 / Compose v5.8，镜像 `python:3.12-slim`。
> 日期：2026-12-16

## 1. 构建

```bash
cd /mnt/c/code/zcode/aiControl
docker compose build
```

结果：`aicontrol:local` 构建成功，镜像约 251 MB。Dockerfile 未改，仍用 `python:3.12-slim`；本机拉取基础镜像时免费镜像源一度返回 403，换 `docker.1ms.run` 拉取后打回本地标签再构建。

## 2. 多用户冒烟

用临时数据目录、避开正式数据：

```bash
rm -rf /tmp/aicontrol-p12-data && mkdir -p /tmp/aicontrol-p12-data
AICTRL_PORT=18126 AICTRL_DATA_HOST=/tmp/aicontrol-p12-data \
  docker compose -p aicontrol-p12 up -d
python tools/verify_docker.py --base-url http://127.0.0.1:18126
```

`tools/verify_docker.py` 的 10 项结果（连续两次干净环境）：

| # | 检查 | 结果 |
|---|---|---|
| 1 | 健康检查 | 通过 |
| 2 | `/api/auth/config` 返回 multi | 通过 |
| 3 | 初始化管理员 / 登录 / `role=admin` | 通过 |
| 4 | 管理员创建普通用户并登录 | 通过 |
| 5 | 普通用户访问 `/api/admin/users` 返回 403 | 通过 |
| 6 | 管理员与普通用户的账号互不可见（管理员看全部，用户只看自己） | 通过 |
| 7 | 管理员开启注册，新用户注册并登录 | 通过 |
| 8 | 修改密码：新会话可用、旧会话 401、旧密码 403、新密码可登录 | 通过 |
| 9 | 管理员能看到普通用户创建的账号 | 通过 |
| 10 | `/api/admin/audit` 可读 | 通过 |

## 3. 重启持久化

```bash
docker compose -p aicontrol-p12 restart
docker exec aiControl python -c "import sqlite3; c=sqlite3.connect('/data/aicontrol.db'); print(c.execute('select count(*) from users').fetchone()[0], c.execute('select count(*) from accounts').fetchone()[0])"
```

重启前后均为 `3 个用户 / 4 个账号`，审计日志 8 条；`/api/auth/config` 仍返回 `initialized: true`。

> 记录：最早一次试验时临时数据目录被清理脚本在容器启动后重建，结果不计入；随后两次从空目录开始、写数据、重启的全流程均保留数据。

## 4. 清场

```bash
docker compose -p aicontrol-p12 down -v
rm -rf /tmp/aicontrol-p12-data
```

## 5. 面板冒烟

用 `tools/verify_panel.py` 在真实 Chrome（158.0.8127.109，headless）里跑：

```bash
python tools/verify_panel.py --url http://127.0.0.1:18126 --username admin --password ...
```

13 项全部通过：登录页出现 → 登录进入主界面 → 总览 / 账号详情 / 积分中心 / 任务可视化 /
抽奖面板 / API 网关 / 通知与平台 / 用户与审计 八页标题都正确 → 管理员页读到测试用户 →
截图成功（74 KB）。

没有覆盖：单用户模式面板（桌面 / APK 形态）仍用 `start.bat` 手工冒烟；修改密码按钮的
前端弹窗没有点，只在 API 冒烟里验证了旧会话失效。

## 6. 未验证 / 已知限制

- 镜像只在 WSL2 上构建与运行过，未在 NAS / 云主机 / Docker Desktop 上跑。
- 反向代理只写了配置样例（`docs/deploy-nginx-tls.md`），没有对着真实域名和证书跑过。
- 多用户面板的真实浏览器点流见第 5 节；如果只做了 API 冒烟，这里会如实写"仅 API"。
