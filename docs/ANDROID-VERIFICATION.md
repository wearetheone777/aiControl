# Android APK 验证（P12）

> 日期：2026-12-16｜构建机：Windows 11｜工具链：`.toolchain/`（JDK 17 + Android SDK + Gradle 8.9）

## 构建

```bash
python tools/build_apk.py
```

结果：`dist/aiControl-2.1.0-release.apk`（44.3 MB），两个 ABI（arm64-v8a / x86_64），
SHA-256 `8119ed64e978bd427d1b4cf69ce3c355612f30675ebf56dafb542a771e581653`。
（发版前先把 `versionCode` / `versionName` 升到 21 / 2.1.0，重新构建后得到这个包。）

构建脚本自检通过：

- Python 运行时 2 个 ABI，后端模块 128 个；
- `cryptography` 原生扩展在包内；
- 面板文件 18 个，包含 P11 新增的 `auth.js` / `admin.js` / `switcher.js` 和「用户与审计」「客户端账号」「API 网关」页面；
- `app.imy` 里确认有本轮新增的 `app/services/doctor.pyc`、`app/api/doctor.pyc`，
  以及修改过的 `app/seed.pyc`、`app/switcher/sync.pyc`。

## 安装与真机运行

当前机器没有连接 Android 设备，`adb devices` 为空；本轮**未完成真机运行验证**（用户选择本轮跳过真机）。
等设备接入后按下面步骤跑：

```bash
# 手机开启 USB 调试并授权
.toolchain/android-sdk/platform-tools/adb.exe devices
.toolchain/android-sdk/platform-tools/adb.exe install -r dist/aiControl-2.1.0-release.apk
```

真机上要看的项：

1. 首次启动：前台服务常驻、WebView 加载本地面板、单用户模式无登录页；
2. 添加账号：手填凭据 / 粘贴 token（Android 没有桌面客户端导入与浏览器登录）；
3. 签到：HTTP 适配器能跑通；宿主能力矩阵把 CDP / 本机导入 / 登录态切换隐藏；
4. 任务：调度、WorkManager 补跑、开机自启、后台被系统限制后的行为；
5. 通知：Android 系统通知与通知渠道权限；
6. 升级安装：覆盖安装后 SQLite 数据不丢、老库自动迁移；
7. 重启设备后：服务恢复、错过的任务补跑。

## 已知限制（来自代码与文档）

- APK 使用调试证书签名，适合自用 / 内测，不适合上架。
- Android 端没有桌面客户端，因此没有 CDP / 界面点击 / 进程密钥 / 登录态切换 / 浏览器兜底；
  这些入口在面板上隐藏。
- Android 端登录 WebView（P5 遗留）没有做；添加账号靠手填凭据或粘贴 token。
- 真机上的厂商后台限制（小米 / 华为 / OPPO 等）没有逐一验证，需要时把 aiControl 加入电池优化白名单。
