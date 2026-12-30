# F42 SOCKS5 出口与 F104 OSS 虚拟主机风格离线验证设计

日期：2026-12-30　分支：feat/auto-20261230-4d3e3f0c　范围：只加离线测试与文档，不改产品代码、不改对外 API。

## 背景与现状

- F49（联网搜索 / 生图 / web_search）：backend/app/gateway 与各上游均无 search 路由或 web_search 工具实现，仓库里也没有上游搜索接口形状的样本；按任务约束不硬造实现，记录为需要样本 / 未验证。
- F64（设备标识）：每账号独立设备号的只读派生已有实现与回归——Trae 浏览器登录撞号时 sibling_device_id 同源衍生（test_adapters.py）、豆包 web_id/tea_uuid 由 Cookie 确定性派生（test_b_tier.py）、小浣熊 X-Client-Device-ID 由令牌 JWT iss+sub 派生 UUID5（test_session_quota.py）。设备号生成 / 重置是红线，不新增、不暴露重置能力。
- F42 遗留：test_proxy_e2e.py 只用本地 HTTP 代理核对过，socks5 / socks5h 只在校验层被覆盖（test_proxies.py），没有证明请求真的经 SOCKS5 拿隧道。
- F104 遗留：S3 虚拟主机风格只在通用用例里顺带断言过一次，没有面向阿里云 OSS 形态（endpoint 不带桶、桶名作 Host 前缀、区域为 oss-cn-hangzhou）的专门核对。

## 口径 / 设计

1. F42：在 backend/tests/test_proxy_e2e.py 增加最小本地 SOCKS5 服务端（标准库 socketserver，RFC 1928/1929）：支持无认证与用户名密码认证、IPv4 与域名（socks5h）CONNECT 目标、记录握手与目标、把字节双向隧道到本地源站；不联网。覆盖：
   - socks5://127.0.0.1:端口 经 proxy_service.create → for_account → channel_service.build 的真实请求到达本地源站，源站看到的对端是 SOCKS5 服务端另起的出站端口；
   - 带用户名密码的 SOCKS5 账号：凭据到达服务端并认证通过；
   - 密码错误：按既有网络错误形态失败，源站没收到请求；
   - socks5h://：域名目标由服务端解析（ATYP=域名）；
   - 面板「测试代理」同一条正式路径 proxy_service.probe 经 SOCKS5 拿到出口 IP（PROBE_URL 指向本地源站）。
2. F104：在 backend/tests/test_sync_s3.py 增加阿里云 OSS 虚拟主机风格专项用例：endpoint https://oss-cn-hangzhou.aliyuncs.com + s3_path_style=False + s3_region=oss-cn-hangzhou，走 fake() 的假 S3（内存），核对上传 / 列表 / 取回 / 清理全流程的 Host 为 桶.oss-cn-hangzhou.aliyuncs.com、路径不含桶名、签名 Credential scope 含该区域、SignedHeaders 含 host。
3. 文档：F49 / F64 在 FEATURE-BACKLOG.md 与 FEATURE-BACKLOG.en.md 改现状说明（不改状态为 ✅）；F42 / F104 补离线验证证据并保留真实环境未验证项；REAL-WORLD-VERIFICATION.md 记录未验证结论与本轮验证；ITERATION.md 记基线与本轮。

## 不在范围

- 不连真实 SOCKS5 代理、真实 OSS / S3 / WebDAV 端点，不发真实平台请求；
- 不实现 F49 搜索接口，不新增 / 重置任何设备号，不改前端、不改版本号、不碰 main / tag / Release。
