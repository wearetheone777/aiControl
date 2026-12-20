"""F79 网站国际化（简中 / English）：英文字典要和前端源码对得上；翻译核心函数用 node 跑一遍（没装 node 就跳过）。

字典是 frontend/dist/js/i18n-en.js 里挂到 window.AIC_I18N_EN 的 JSON 字面量，运行时在 js/i18n.js。
这里全是静态检查：不起服务、不碰数据目录。
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
DICT_FILE = DIST / "js" / "i18n-en.js"
CORE_FILE = DIST / "js" / "i18n.js"

# 运行时才拼出来的整句（源码里被插值或条件拆开，找不到原样），不按「必须出现在源码里」检查。
# 往字典里加这类条目时在这里登记一行，写明是哪段代码拼的
RUNTIME_JOINED = {
    "当前积分（平台实时）": "pages/accounts.js 账号详情：'当前积分' + 条件里的'（平台实时）'",
    "已保存的凭据不会回显：在下面重新填写。": "pages/accounts.js 更新凭据弹窗，条件为空时",
    "已保存的凭据不会回显：在下面重新填写，或者用浏览器登录 / 本机客户端导入覆盖。": "pages/accounts.js 更新凭据弹窗，条件成立时",
    "已保存的凭据不会回显：在下面重新填写，或者用浏览器登录覆盖。": "pages/accounts.js 更新凭据弹窗，宿主读不了本机客户端（安卓）时，F100",
    "版本：国内版": "pages/accounts.js 发现本机账号：'版本：' + EDITION_NAME",
    "版本：国际版": "pages/accounts.js 发现本机账号：'版本：' + EDITION_NAME",
    # services/host.py 的 CAPABILITIES / FLAGS：源码里是跨行拼接的字符串，后端拼好之后才显示在桌面能力卡片上
    "把账号池的额度以 OpenAI / Anthropic / Codex 兼容协议暴露给本机其他工具，路径前缀 /gateway，默认关闭": "services/host.py CAPABILITIES / FLAGS，跨行拼接",
    "安卓 App 在应用内打开平台登录页，登录后自动读取登录态并回到面板；桌面端和浏览器模式改用系统浏览器登录": "services/host.py CAPABILITIES / FLAGS，跨行拼接",
    "登录失效、被渠道拦截（11-128）、账号没有填凭据这三种情况，改由本机已登录的客户端去签到。冷却和普通失败不会触发。客户端通道没有用过真实账号核对，建议先手动试一次。": "services/host.py CAPABILITIES / FLAGS，跨行拼接",
    "接管要求客户端带着调试端口启动；它已经在运行时默认只提示、不动它。打开后 aiControl 会先退出它再重新启动，签完保持运行 —— 会打断正在进行的对话。": "services/host.py CAPABILITIES / FLAGS，跨行拼接",
    # 源码里写的是 HTML 实体（&lt;Key&gt;），渲染后的文字才是这个样子
    "与面板令牌分开；调用方带 Authorization: Bearer <Key>": "pages/gateway.js 网关 Key 卡片提示，&lt;Key&gt; 渲染后",
}

# 后端生成、直接显示在核心页面上的文字（待办标题、服务启动 / 停止、任务正在运行的 409）：按后端源码检查
BACKEND_ORIGIN = {
    "服务启动": "main.py",
    "服务停止": "main.py",
    # F19：Loomy 邀请码接口返回的只读说明（adapters/loomy.py 的 invites() note）
    "邀请码只读展示；邀请与绑定请到 Loomy 客户端里自己操作": "adapters/loomy.py",
    "还没配置通知渠道": "services/credit_service.py",
    "告警和日报现在只留在面板里，发不出去": "services/credit_service.py",
    "任务正在运行，等上一次跑完再试": "api/tasks.py",
    # 网关「调度设置」里选号策略 / 合池方式的下拉选项（F79 补：这些是界面上固定出现的选项，不是长句）
    "最早过期优先": "gateway/config.py",
    "余额最多优先": "gateway/config.py",
    "轮询": "gateway/config.py",
    "加权随机（余额 × 成功率）": "gateway/config.py",
    "P2C（成功率 / 延迟二选一）": "gateway/config.py",
    "国内国际混在一个池": "gateway/config.py",
    "先用国内，国内都不可用才用国际": "gateway/config.py",
    "不混池，只走国内": "gateway/config.py",
    # 通知与平台（F79 补）：渠道名、必填 / 可选的字段标签与占位说明都是后端 notifier.py 给的固定文字
    "QQ 邮箱": "services/notifier.py",
    "飞书机器人": "services/notifier.py",
    "企业微信": "services/notifier.py",
    "钉钉群机器人": "services/notifier.py",
    "Server 酱": "services/notifier.py",
    "自定义 Webhook": "services/notifier.py",
    "企业微信应用": "services/notifier.py",
    "QQ 官方机器人": "services/notifier.py",
    "发件账号": "services/notifier.py",
    "收件人（可选）": "services/notifier.py",
    "SMTP 服务器": "services/notifier.py",
    "API 域名（可选）": "services/notifier.py",
    "代理（可选）": "services/notifier.py",
    "企业 ID（CorpID）": "services/notifier.py",
    "应用 AgentId": "services/notifier.py",
    "接收人（可选）": "services/notifier.py",
    "授权码": "services/notifier.py",
    "加签密钥（可选）": "services/notifier.py",
    "Webhook 地址或 key": "services/notifier.py",
    "推送地址或 device_key": "services/notifier.py",
    "Bearer Token（可选）": "services/notifier.py",
    "签名密钥（可选）": "services/notifier.py",
    "填了就带 X-AIControl-Timestamp 与 X-AIControl-Signature": "services/notifier.py",
    "最小发送间隔（秒，可选）": "services/notifier.py",
    "0 = 不限；同一地址两次发送之间至少等这么久": "services/notifier.py",
    "应用 Secret": "services/notifier.py",
    "推送地址": "services/notifier.py",
    "访问令牌（可选）": "services/notifier.py",
    "QQ 邮箱生成的 SMTP 授权码（不是登录密码）": "services/notifier.py",
    "留空发给自己": "services/notifier.py",
    "机器人开启签名校验时填写": "services/notifier.py",
    "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=… 或只填 key": "services/notifier.py",
    "Webhook 地址里 access_token= 后面那一串": "services/notifier.py",
    "机器人安全设置选「加签」时填写": "services/notifier.py",
    "pushplus.plus 上复制的 token": "services/notifier.py",
    "https://api.day.app/你的device_key": "services/notifier.py",
    "留空用 aiControl": "services/notifier.py",
    "找 @BotFather 创建机器人后拿到，形如 123456789:AA…": "services/notifier.py",
    "纯数字；发到群组时是负数，也可以填 @频道用户名": "services/notifier.py",
    "默认 api.telegram.org；自建反代时填": "services/notifier.py",
    "填了就随请求头发 Authorization: Bearer …": "services/notifier.py",
    "在「我的企业」页，形如 ww…": "services/notifier.py",
    "纯数字，在应用详情页": "services/notifier.py",
    "应用详情页的 Secret": "services/notifier.py",
    "成员 UserID，多个用 | 分隔；留空发给 @all": "services/notifier.py",
    "QQ 开放平台机器人页面的 AppID": "services/notifier.py",
    "QQ 开放平台机器人页面的 AppSecret": "services/notifier.py",
    "目标类型": "services/notifier.py",
    "目标 ID": "services/notifier.py",
    "group（群）/ user（单聊）/ channel（频道），留空为 group": "services/notifier.py",
    "群或用户的 OpenID；频道填频道 ID": "services/notifier.py",
    "https://ntfy.sh/你的话题名": "services/notifier.py",
    "话题设置了保留、或自建服务器要鉴权时填": "services/notifier.py",
    # 告警事件组的显示名（来源：settings.py 的 EVENT_GROUPS）
    "积分将过期": "services/settings.py",
    "网关被拦或空响应": "services/settings.py",
    # 成长中心逐项开关的名字（adapters/base.py 的 GROWTH_ITEMS）
    "任务领奖": "adapters/base.py",
    "小程序任务": "adapters/base.py",
    "活动任务": "adapters/base.py",
    "礼包与补偿": "adapters/base.py",
    "Buddy 旅行": "adapters/base.py",
    "领养 Buddy": "adapters/base.py",
    "Buddy 盲盒": "adapters/base.py",
    "补登卡": "adapters/base.py",
    "连登兑换": "adapters/base.py",
    "开盲盒": "adapters/base.py",
    # 桌面能力卡片：能力名与两个通道开关的名字（services/host.py 的 CAPABILITIES / FLAGS）
    "读本机客户端登录态": "services/host.py",
    "接管客户端（CDP）": "services/host.py",
    "客户端代发（wbipc）": "services/host.py",
    "进程密钥": "services/host.py",
    "截图留证": "services/host.py",
    "OpenAI 兼容网关": "services/host.py",
    "HTTP 走不通时改走本机客户端": "services/host.py",
    "客户端没开调试端口时自动重启": "services/host.py",
    # 存储占用按用途拆分的名字与说明（services/maintenance.py 的 _STORAGE_NAMES / _STORAGE_HINTS）
    "数据库": "services/maintenance.py",
    "浏览器配置": "services/maintenance.py",
    "其他文件": "services/maintenance.py",
    "SQLite 数据库（含 WAL / SHM）；网关用量保留 90 天": "services/maintenance.py",
    "自动备份按保留份数轮转，手动放入的文件不动": "services/maintenance.py",
    "通道操作留证截图，保留 7 天自动清理": "services/maintenance.py",
    "浏览器登录 / 兜底会话的本地配置与登录档案": "services/maintenance.py",
    "密钥、DPAPI 缓存、安装标识与其他文件": "services/maintenance.py",
    # Server 酱 SendKey 的格式占位（services/notifier.py）
    "SCT… 或 sctp…t…": "services/notifier.py",
    # 各通知渠道的一句话说明（services/notifier.py 各 Channel 子类的 hint）
    "HTML 邮件，适合放日报和带明细的预警": "services/notifier.py",
    "群里的自定义机器人，发卡片消息；机器人开了签名校验就填加签密钥": "services/notifier.py",
    "群聊里添加的机器人，发 Markdown 消息": "services/notifier.py",
    "群里的自定义机器人；安全设置选「加签」时填加签密钥": "services/notifier.py",
    "微信里收消息：pushplus.plus 上申请一个 token": "services/notifier.py",
    "微信里收消息：填 Server 酱 Turbo 或 Server 酱³ 的 SendKey": "services/notifier.py",
    "iPhone 上的 Bark App：填 App 里复制的推送地址，或只填 device_key（用官方服务器）": "services/notifier.py",
    "机器人给指定聊天发消息。国内网络一般要填代理，或者自建反代的 API 域名": "services/notifier.py",
    "POST 一段 JSON 到你的地址（n8n、Home Assistant、自己的服务都行）": "services/notifier.py",
    "频道设置里「整合 → Webhook」创建的机器人：发一条左侧带级别颜色的卡片消息": "services/notifier.py",
    "Slack 里建的 Incoming Webhook，往指定频道发一条文本消息": "services/notifier.py",
    "企业微信自建应用（不是群机器人）：用 CorpID + AgentId + Secret 取 access_token 后给成员发消息": "services/notifier.py",
    "手机装 ntfy App 订阅同一个话题就能收到：官方服务器填 https://ntfy.sh/话题名，自建填自己的地址": "services/notifier.py",
    "QQ 开放平台机器人：用 AppID / AppSecret 获取令牌，向群、单聊或频道的目标 ID 主动推送": "services/notifier.py",
    # 桌面能力卡片里能力 / 开关的说明（services/host.py 的 CAPABILITIES / FLAGS）
    "用账号库里加密保存的凭据直接调平台接口": "services/host.py",
    "只读这台电脑上已登录客户端的登录文件，免手填凭据": "services/host.py",
    "带调试端口启动客户端，在它的界面里调它自己的签到接口；窗口最小化也能跑": "services/host.py",
    "让运行中的 WorkBuddy 客户端用它自己的登录态发请求，aiControl 不接触凭据": "services/host.py",
    "按窗口比例坐标或无障碍树里的文字点击，给没有调试端口的界面用；需要已解锁的桌面": "services/host.py",
    "解开 WorkBuddy 5.6.2+ 加密保存的登录态（内存扫描 / --inspect，逐次确认）": "services/host.py",
    "每次经客户端通道的操作截一张图，保留 7 天": "services/host.py",
    "把本机客户端切到指定账号": "services/host.py",
    "站点只认浏览器会话、返回质询页或 HTML 时，用系统 Edge / Chrome 补上": "services/host.py",
    # 成长中心逐项开关的说明（adapters/base.py 的 GROWTH_ITEMS）
    "领取已完成任务的奖励，并接下还没接的任务；不伪造任务进度": "adapters/base.py",
    "同一组任务接口换小程序渠道头再查一遍：部分任务只在这个渠道下发；账号没开这个通道时自动跳过": "adapters/base.py",
    "活动页里已完成且没入账的任务奖励；只领已完成项，不伪造浏览或对话进度": "adapters/base.py",
    "新手礼包、一次性补偿积分：先查状态，有可领的才发领取请求": "adapters/base.py",
    "领回已到达的旅行礼物，Buddy 空闲时派去第一个地点": "adapters/base.py",
    "还没有 Buddy 时同意协议并领养第一只（不伪造活跃上报；门槛未达标时今日跳过）": "adapters/base.py",
    "用能量开 Buddy 盲盒：能量够才开，每轮最多开一次（消耗能量，不可逆）": "adapters/base.py",
    "用补登卡补上本月断签的日子，每次运行最多用一张": "adapters/base.py",
    "兑换已解锁的连登档位（入门 7 天 / 进阶 14 天 / 巅峰 28 天）": "adapters/base.py",
    "用掉一次抽奖机会，每次运行最多开一次": "adapters/base.py",
    # 告警事件组的说明（services/settings.py 的 EVENT_GROUPS）
    "剩余天数到了紧急 / 预警阈值时提醒，同一笔只提醒一次": "services/settings.py",
    "要人处理的失败当场报；还会自动补跑的等当天补跑结束仍没成才报": "services/settings.py",
    "账号需要重新登录，同一账号当天只报一次": "services/settings.py",
    "平台限制了账号，任务不再调度它": "services/settings.py",
    "不能自动续期的登录凭证快到期时提醒": "services/settings.py",
    "上游按请求指纹拦截（11128）或回了 200 空内容时提醒；前者会让该池冷却 10 分钟": "services/settings.py",
    "每天一份当天汇总；全部正常时也只有这一条": "services/settings.py",
}
BACKEND_APP = Path(__file__).resolve().parents[1] / "app"


def _pairs(pairs):
    out = {}
    for key, value in pairs:
        assert key not in out, f"字典里重复的条目：{key}"
        out[key] = value
    return out


def dictionary():
    text = DICT_FILE.read_text("utf-8")
    prefix = "window.AIC_I18N_EN = "
    assert text.count(prefix) == 1 and text.rstrip().endswith(";")
    return json.loads(text[text.index(prefix) + len(prefix):text.rstrip().rfind(";")], object_pairs_hook=_pairs)


def sources():
    files = [DIST / "index.html", *(DIST / "js").rglob("*.js")]
    return "\n".join(f.read_text("utf-8") for f in files if f.name not in ("i18n-en.js", "i18n.js"))


def test_dictionary_is_well_formed():
    data = dictionary()
    assert set(data) == {"exact", "pattern"}
    for key, value in data["exact"].items():
        assert isinstance(value, str) and value.strip(), key
        assert key == key.strip() and "\n" not in key, key
        assert any("\u4e00" <= ch <= "\u9fff" for ch in key), key       # 键是中文原文
    assert data["pattern"], "正则样式不能为空"
    for item in data["pattern"]:
        assert 2 <= len(item) <= 3, item
        source, replacement = item[0], item[1]
        assert source.startswith("^"), item                              # 整段匹配，不做子串替换
        assert isinstance(replacement, str) and replacement, item
        if len(item) == 3:
            assert all(isinstance(g, int) and g >= 1 for g in item[2]), item


def test_every_dictionary_entry_still_exists_in_the_frontend():
    """键是从界面文案抄下来的：哪条文案改了 / 删了，这里先发现，免得字典里留着翻不到的死条目。"""
    src = sources()
    stale = [key for key in dictionary()["exact"]
             if key not in RUNTIME_JOINED and key not in BACKEND_ORIGIN and key not in src]
    assert not stale, f"字典里这些中文在前端源码里找不到了：{stale}"


def test_backend_origin_entries_exist_in_the_backend():
    for key, rel in BACKEND_ORIGIN.items():
        assert key in (BACKEND_APP / rel).read_text("utf-8"), f"{key} 不在 app/{rel} 里了"


def test_runtime_joined_list_stays_honest():
    """登记成「运行时拼出来的」条目得真的是拼出来的：原样出现在源码里就该走正常的检查。"""
    src = sources()
    for key, where in RUNTIME_JOINED.items():
        assert where.strip(), key
        assert key not in src, f"{key} 在源码里有原样，不该登记在 RUNTIME_JOINED 里"
    assert set(RUNTIME_JOINED) <= set(dictionary()["exact"]), "RUNTIME_JOINED 里有字典中已经没有的条目"


def test_index_html_loads_i18n_before_the_page_scripts():
    html = (DIST / "index.html").read_text("utf-8")
    order = [html.index(name) for name in ("/js/i18n-en.js", "/js/i18n.js", "/js/icons.js", "/js/app.js")]
    assert order == sorted(order), "字典和 i18n.js 要排在页面脚本前面：首屏渲染时就得起作用"
    assert "aic_lang" in html and "setAttribute('lang'" in html, "首屏前要把 <html lang> 设好"


NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="没装 node：翻译核心函数是 JS，跑不了")
def test_core_translates_examples(tmp_path):
    script = tmp_path / "run.js"
    script.write_text(
        "globalThis.window = globalThis;\n" + DICT_FILE.read_text("utf-8") + "\n" + CORE_FILE.read_text("utf-8") + "\n" + r"""
const assert = require('assert');
const { t, resolveLang } = window.AIC_I18N_CORE;
assert.strictEqual(t('取消'), 'Cancel');
assert.strictEqual(t('全选当前 10 个'), 'Select all 10 shown');                  // 正则 + 捕获组
assert.strictEqual(t('批量启用：完成 2/3'), 'Enable (batch): 2 of 3 done');      // 捕获组再翻一遍
assert.strictEqual(t('未登记的中文'), '未登记的中文');                            // 不在字典里：原样
assert.strictEqual(t('Dashboard'), 'Dashboard');                                // 没有中文：原样
assert.strictEqual(t('  取消  '), 'Cancel');                                    // 首尾空白不算
assert.strictEqual(t('选择 演示1'), 'Select 演示1');                             // 动态部分不动
assert.strictEqual(t('签到成功'), '签到成功');                                    // 样式要求前面有空格，不会误伤别的句子
assert.strictEqual(
  t('余额取平台回读到的真实值，12/14 天有快照，其余沿用上一次（图上空心点）。两周内多了 40 分。'),
  "Balances are real values read back from the platform; snapshots cover 12/14 of the days (the rest carry over the previous one; hollow dots on the chart). Up 40 points in the last two weeks.");
assert.strictEqual(t('余额取平台回读到的真实值，14/14 天有快照。'),
  "Balances are real values read back from the platform; snapshots cover 14/14 of the days. ");
assert.strictEqual(t('已签到 12 · 失败 3'), 'already 12 · failed 3');
assert.strictEqual(t('2026-12-22 过期（按平台规则估算）'), "expires 2026-12-22 (estimated from the platform's rules)");
assert.strictEqual(t('经HTTP 接口'), 'via HTTP API');
assert.strictEqual(t('限流 5 分钟'), 'Rate-limited, 5 min');
for (const [source] of window.AIC_I18N_EN.pattern) new RegExp(source);         // 字典里的每个正则都要能编译
assert.strictEqual(resolveLang('zh', 'en-US'), 'zh');
assert.strictEqual(resolveLang('en', 'zh-CN'), 'en');
assert.strictEqual(resolveLang('auto', 'en-GB'), 'en');
assert.strictEqual(resolveLang(null, 'zh-CN'), 'zh');
assert.strictEqual(resolveLang(null, 'en'), 'en');
// F12 后续：任务「立即执行」的实时进度弹窗（pages/progress.js + pages/tasks.js）
assert.strictEqual(t('任务「早间签到」 · 立即执行'), 'Run now · task “早间签到”');      // 标题：任务名是用户起的，原样留着
assert.strictEqual(t('任务 · 立即执行'), 'Task · Run now');
assert.strictEqual(t('执行完成：部分完成，1 项将于 08:05 补跑'), 'Finished: Partially done, 1 will be retried at 08:05');
assert.strictEqual(t('执行完成：全部完成'), 'Finished: All done');
assert.strictEqual(t('执行完成：部分完成 · 成功 1 · 失败 1 · 待补跑 1 · 共 3（另有 2 项当天已有结论，未重复执行） · 1 项将于 08:05 补跑'),
  'Finished: Partially done · 1 succeeded · 1 failed · 1 to retry · 3 in total (another 2 settled earlier today, not run again) · 1 will be retried at 08:05');
assert.strictEqual(t('已停止：已出结果 3 项，后面的没有执行'), 'Stopped: 3 done, the rest were not run');
assert.strictEqual(t('任务正在运行，等上一次跑完再试'), 'The task is still running — wait for it to finish');
assert.strictEqual(t('成长中心 · 第 1 项'), 'Growth Center · item 1');
assert.strictEqual(t('已中止：成功 1 · 失败 1 · 共 3'), 'Stopped: 1 succeeded · 1 failed · 3 in total');
// F79 补：积分中心（pages/credits.js）。带插值的整句走正则样式；「N 成功 / M 失败」排在更宽的「(.+) 失败」前面才轮得到
assert.strictEqual(t('近 30 天共 12 笔，合计消耗 456.7 积分 · 显示最近 15 笔'), 'Last 30 days: 12 entries, 456.7 points used in total · showing the latest 15');
assert.strictEqual(t('3 成功 / 1 失败'), '3 succeeded / 1 failed');
assert.strictEqual(t('账号 #12 主号'), 'Account #12 主号');                      // 账号名是用户起的，原样留着
assert.strictEqual(t('积分 · 1 个账号余额未知'), 'points · 1 account(s) with unknown balance');
assert.strictEqual(t('2026-12-25：1,234 积分过期 · 主号（500）、工作号（734） 等'), '2026-12-25: 1,234 points expire · 主号（500）、工作号（734） etc.');
// F79 补：顿号接成的列表每段都翻出来才算，否则保持原样（后端长句里恰好有一段认得时不会只翻半句）
assert.strictEqual(t('登录态检查、签到、余额'), 'Session check, Check in, Balance');
assert.strictEqual(t('登录失效、被渠道拦截（11-128）、账号没有填凭据这三种情况，改由本机已登录的客户端去签到。'),
  '登录失效、被渠道拦截（11-128）、账号没有填凭据这三种情况，改由本机已登录的客户端去签到。');
""", "utf-8")
    out = subprocess.run([NODE, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
