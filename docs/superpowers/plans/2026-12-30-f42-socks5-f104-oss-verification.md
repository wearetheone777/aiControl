# 实施计划：F42 SOCKS5 离线端到端 + F104 OSS 虚拟主机风格专项核对（2026-12-30）

设计：docs/superpowers/specs/2026-12-30-f42-socks5-f104-oss-verification.md
基线：dev 71c5a3f；工作树 .worktrees/feat-auto-20261230-4d3e3f0c（分支 feat/auto-20261230-4d3e3f0c）

## 步骤

1. 写测试（先跑一遍确认现状）：
   - backend/tests/test_proxy_e2e.py：新增本地 SOCKS5 服务端与 5 条用例（无认证隧道 / 用户名密码 / 密码错误 / socks5h 域名 / probe 出口 IP）。
   - backend/tests/test_sync_s3.py：新增 OSS 虚拟主机风格全流程用例。
2. 跑相关测试：python -m pytest tests/test_proxy_e2e.py tests/test_sync_s3.py tests/test_proxies.py -q；若有失败，区分是测试辅助服务端问题还是产品缺陷（产品缺陷才改产品代码，并补回归）。
3. 全量：后台跑 AICTRL_DATA_DIR=<绝对路径 …\backend\tests\.testdata> python -m pytest tests -q，本回合内轮询完成并记录汇总行。
4. 文档同步：FEATURE-BACKLOG.md / .en.md（F49 / F64 现状、F42 / F104 证据）、REAL-WORLD-VERIFICATION.md、ITERATION.md 第 3 / 4.1 / 5 节。
5. 提交并推送到 origin/dev（本机代理 http://127.0.0.1:7897），回主目录 git merge --ff-only，确认 HEAD / dev / origin/dev 一致，删临时分支与工作树。

## 验收标准

- 新增 SOCKS5 与 OSS 用例全部通过；相关回归通过；全量无新增失败并给出汇总行；
- 未改产品代码除非测试揭示真实缺陷；未碰前端 / 版本号 / main / tag / Release；
- 文档四处同步，未验证项已写入 REAL-WORLD-VERIFICATION。
