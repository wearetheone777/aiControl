# aiControl 浏览器扩展（Chrome / Edge，MV3）

把当前站点的登录 Cookie / Token 一键导入本机 aiControl 面板，省得手抄凭据。只读当前站点会话，只发给你在弹窗里填的本机面板地址（默认 `http://127.0.0.1:8123`），不经过任何第三方。

## 安装（未上架应用商店，用开发者模式加载）

1. 打开 `chrome://extensions/`（Edge 是 `edge://extensions/`），打开右上角「开发者模式」。
2. 点「加载已解压的扩展程序」，选择本目录 `extension/`。
3. 浏览器工具栏出现「aiControl 会话导入」图标（没固定的话在拼图菜单里）。

## 使用

1. 在浏览器里登录要导入的站点，并停在对应页面：
   - 豆包：`https://www.doubao.com/`（登录后任意聊天页）
   - 百度搭子 DuMate：先打开 `https://console.bce.baidu.com/dumate/channel` 并登录百度账号
   - ModelScope 魔搭：`https://www.modelscope.cn/`
   - 智谱清言：`https://www.chatglm.cn/`
   - 小米 MiMo：`https://platform.xiaomimimo.com/`
   - LongCat：`https://longcat.chat/`
   - Meoo 秒悟：`https://meoo.com/`
   - Token Harbor：`https://tokenharbor.ai/`
   - River AI：`https://console.river.ai/`（会一起读 `auth.` / `login.console.river.ai` 的 WorkOS 会话 Cookie）
   - 办公小浣熊：`https://office.xiaohuanxiong.com/home`（会一起读裸域 `xiaohuanxiong.com` 的 Cookie，含 `raccoon_token`）
   - WPS 灵犀：`https://lingxi.kdocs.cn/`（会一起读 `www.kdocs.cn` 的 WPS 会话 Cookie）
   - 千问办公（国内版）：`https://qwenwork.cn/app/`（登录态是 HttpOnly Cookie，适配器用 Cookie 调网页端账号上下文与任务中心）
2. 点扩展图标：弹窗会显示识别到的平台与默认账号名（可改）。
3. 本机面板如果不是 `http://127.0.0.1:8123`，在「面板设置」里改地址；面板设了 `AICTRL_TOKEN` 时把令牌也填上。
4. 点「读取并导入」，成功后提示「已导入：账号名（#编号）」，到面板「账号详情」里点「测试」核对登录态。

## 说明与边界

- 只支持上面十二个站点（后八个导入的凭据就是 Cookie 整串：F07「会话即额度」七个 + 千问办公网页导入；其中 WPS 灵犀支持每日签到，其余只读）；其它站点会提示「当前站点暂不支持」，不发送任何数据。
- 权限：`cookies`（读当前站点会话）、`storage`（存面板地址与令牌）、`scripting`（智谱读 localStorage 里的 `chatglm-deid` 设备号）、`activeTab`；host 权限只列本机面板与这十二个站点域名，不加载远程脚本。
- 读到的是浏览器当前登录态；只新增账号（不覆盖已有账号的凭据），同名可手动改名。
- 油猴脚本读不到 HttpOnly Cookie，所以本项目做的是扩展而不是油猴脚本。
- 本扩展目录未在真实 Chrome 商店发布流程里验证；CI 只跑 `backend/tests/test_extension.py` 与 `tools/verify_extension.py`（注入 `chrome.*` 存根的 headless 冒烟）。
