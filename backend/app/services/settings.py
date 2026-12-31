"""面板内可改的运行配置：数据库里保存的值优先，其次环境变量。

安卓 App 没有环境变量可设，通知渠道、预警阈值只能在这里配；桌面端两种方式等价。
密码、Webhook、加签密钥等用 data/.secret.key 加密后落库，对外只返回"是否已设置"。
"""
from __future__ import annotations

import json
import re

from .. import config, db, security
from . import cred_lead_hours

TEXT_KEYS = ("smtp_host", "smtp_user", "mail_to", "telegram_chat_id", "telegram_api_host", "telegram_proxy",
             "daily_report_time", "auto_backup_time",
             # 每日异常汇总的时间点（默认 21:00）；留空 = 关闭这个作业
             "daily_digest_time",
             # 每日备份演练的时间点（默认 03:45，晚于自动备份）；留空 = 单独关闭这个作业
             "backup_drill_time",
             # 凭据健康周报存档的时间点（默认每周一 09:00）；留空 = 单独关闭这个作业
             "cred_weekly_time",
             # P15 自动备份：目录（留空 = 数据目录/backups）；天数与体积上限是 RANGES 里的整数键
             "auto_backup_dir",
             # F21：企业微信应用、QQ 官方机器人、Bark 分组
             "wecom_corp_id", "wecom_agent_id", "wecom_to_user", "qq_app_id", "qq_target_type", "bark_group",
             # F104 云端同步：WebDAV 地址 / 账号，S3 兼容对象存储的端点 / 桶 / 区域 / 前缀 / Access Key，
             # 以及服务自己记的上次同步时间与结果（后两项不开放给面板改）
             "sync_backend", "sync_url", "sync_username", "sync_last_at", "sync_last_result",
             "s3_endpoint", "s3_bucket", "s3_region", "s3_prefix", "s3_access_key",
             # F43 补 HTTPDNS（DoH）：解析服务地址与地址族（只对没绑出站代理的直连上游请求生效）
             "httpdns_endpoint", "httpdns_family",
             # 签到退避重试的间隔（秒，逗号分隔）：第 1 次重试前、第 2 次重试前…分别等多久。
             # 次数上限是同组的整数键 checkin_retry_attempts；判定逻辑集中在 services/checkin_retry.py
             "checkin_retry_delays",
             # F125 登录态保活：外部工具（如 wb2api）存 WorkBuddy 登录态的目录，多个用 ; 分隔。
             # 口径（2026-12-25 白名单）：这些目录都属于「外管凭据」——由别的工具持有并续期，
             # aiControl 只读复用其 accessToken（探测 / 非刷新类任务），绝不拿来刷新 refreshToken；
             # 默认不扫 C:/code/wb2api/auths 之类的目录，未显式配置时为空。
             "workbuddy_auth_dirs")
SECRET_KEYS = ("smtp_password", "feishu_webhook", "feishu_secret", "wecom_webhook", "dingtalk_access_token",
               "dingtalk_secret", "pushplus_token", "serverchan_sendkey", "bark_url", "telegram_token",
               "webhook_url", "webhook_token", "webhook_secret",
               # F98：入站回调的签名密钥（外部系统带签名调用 /api/inbound/event 用的，和出站 Webhook 的不是同一个）
               "inbound_secret",
               # F21：Discord / Slack / ntfy 的地址本身就是凭据，和企业微信应用 Secret 一样加密落库、不回显
               "discord_webhook", "slack_webhook", "wecom_secret", "ntfy_url", "ntfy_token",
               "qq_client_secret", "qq_target_id",
               # F104：WebDAV 密码、S3 Secret Key 与同步口令（上传的备份用这个口令加密）
               "sync_password", "sync_passphrase", "s3_secret_key")
# 布尔键：只认真正的布尔值（字符串 "false" 不算——bool("false") 是 True，那种写法会把开关弄反）
SYNC_BOOL_KEYS = ("sync_enabled", "sync_include_credentials", "s3_path_style")
BOOL_KEYS = (*SYNC_BOOL_KEYS, "httpdns_enabled",
             # 每日异常汇总：五类异常都是 0 时还发不发一条「一切正常」（默认不发）
             "daily_digest_always")
# F104 的同步设置是这台设备的部署配置，不是用户数据：不进任何备份（backup_service.SETTING_KEYS 里排除），
# 也不走通用的设置接口（面板上每个用户都能改自己那份），只由管理员接口 /api/sync/config 保存。
SYNC_KEYS = frozenset({"sync_backend", "sync_url", "sync_username", "sync_last_at", "sync_last_result",
                       "sync_password", "sync_passphrase", "sync_keep",
                       "s3_endpoint", "s3_bucket", "s3_region", "s3_prefix", "s3_access_key", "s3_secret_key",
                       *SYNC_BOOL_KEYS})
# 整台设备的设置：由没有 owner 作用域的后台线程 / 网关读取（调度器排自动备份与凭据巡视、网关算关联冷却），
# 所以固定读写全局那一份（owner 0），不跟着当前请求的用户走。以前管理员在面板保存时写在自己名下，
# 调度器重启后按全局读不到——多用户模式下定时自动备份重启一次就不再排期。多用户下只有管理员能改。
GLOBAL_KEYS = frozenset({"auto_backup_time", "auto_backup_keep", "credential_patrol_hours", "credential_renew_age_days",
                         # 备份保留份数（面板唯一入口，3–90）：后台调度线程按同一份口径清理，属设备级设置
                         "backup_keep",
                         # 每日异常汇总也是整台设备的常驻作业（后台调度线程读同一份）：时间与「一切正常也发」
                         "daily_digest_time", "daily_digest_always",
                         # 每日备份演练也是整台设备的常驻作业（后台调度线程读同一份时间）
                         "backup_drill_time",
                         # 凭据健康周报存档同理：整台设备的常驻作业，后台调度线程按同一份时间排期
                         "cred_weekly_time",
                         # P15：保留天数 / 总体积上限 / 备份目录也是整台设备的设置（后台调度线程要按同一份口径清理）
                         "auto_backup_days", "auto_backup_max_mb", "auto_backup_dir",
                         # F125：续期令牌剩多少天就提前续（wb2api 的 keepalive_refresh_window，默认 7 天）
                         "credential_refresh_window_days", "workbuddy_auth_dirs",
                         "proxy_group_cooldown_minutes",
                         # F98：入站回调没有会话（外部系统用签名），密钥只能是一份设备级的；多用户下只有管理员能设
                         "inbound_secret",
                         # F43 补 HTTPDNS：网关线程与后台适配器请求都读这份设备级设置；多用户下只有管理员能改
                         "httpdns_enabled", "httpdns_endpoint", "httpdns_family",
                         # 签到同根因连续失败也是整台设备的常驻作业（后台调度线程按同一份阈值判断）
                         "checkin_streak_days",
                         # 签到积分对账的到账延迟宽限天数：后台调度线程每天按同一份口径判「延迟」还是「差异」
                         "ledger_recon_lag_days",
                         # 凭据到期预警提前量（全局默认 + 按平台覆盖）：后台巡视、告警中心、日报 / 周报 / doctor
                         # 都按同一份判定，属设备级设置；口径见 services/cred_lead_hours.py
                         "cred_expiry_lead_hours", "cred_expiry_lead_overrides"})


def _device_scope():
    """整台设备的设置固定在全局作用域读写：settings 表受 owner 作用域管辖，作用域激活时 INSERT 的
    owner_id 会被改写成当前写入者，所以要显式绑到 owner 0。"""
    return db.owner_scope(None, write_owner=0)


def _device_row(key: str):
    """读整台设备那一行设置（含 updated_at），与 get() 同一套回落：全局那份没有时沿用最近改过的那条。"""
    with _device_scope():
        row = db.one("SELECT value, updated_at FROM settings WHERE key = ? AND owner_id = 0", (key,))
        if row is None:
            row = db.one("SELECT value, updated_at FROM settings WHERE key = ? AND owner_id != 0 "
                         "ORDER BY updated_at DESC, owner_id LIMIT 1", (key,))
    return row


def _row_int(row) -> int | None:
    """那一行是不是一个干净的整数：脏值（布尔 / 非数字 / 小数 / 空）返回 None，**不拿默认值顶替**——
    否则一条写坏的旧行会因为「回落到 14」而被当成用户的新选择，把正确的值盖掉。"""
    if row is None:
        return None
    try:
        value = json.loads(row["value"])
    except (ValueError, TypeError):
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def backup_keep() -> int:
    """生效的备份保留份数（自动备份清理时按它留几份）。

    两个键都认：新键 ``backup_keep``（3–90，面板写这个）与旧键 ``auto_backup_keep``（1–60，老面板 / 老脚本还在写）；
    取**最近写入**的那份——同一个语义不该有两份互相打架的配置，也不该让旧页面的写入被静默忽略。
    两个键都没写过（或都写坏了）→ 默认 14，与改造前一致。
    """
    found = []
    for key in (BACKUP_KEEP_KEY, BACKUP_KEEP_LEGACY):
        row = _device_row(key)
        value = _row_int(row)
        if value is None:
            continue
        found.append((str(row["updated_at"] or ""), key == BACKUP_KEEP_KEY, value))
    if not found:
        return BACKUP_KEEP_DEFAULT
    found.sort()                       # updated_at 递增；同一时刻新键排后面（同刻写入以新键为准）
    return found[-1][2]


# 整数键 → 允许的取值范围
RANGES = {"smtp_port": (1, 65535), "expire_warn_days": (0, 3650), "expire_critical_days": (0, 3650),
          # 积分到期预测：看未来几天（1–90）、提前几天提醒（0 = 只在到期当天提醒）
          "expiry_forecast_days": (1, 90), "expiry_lead_days": (0, 30),
          "cred_warn_days": (1, 90),
          # 备份保留份数：新键 backup_keep 是面板唯一入口（3–90，默认 14）；
          # 旧键 auto_backup_keep 留着（老面板 / 老脚本在写，1–60），两者取最近写入者生效，见 backup_keep()
          "backup_keep": (3, 90), "auto_backup_keep": (1, 60),
          # P15：保留天数（按备份文件名里的时间戳算）与自动备份总大小上限（MB，0 = 不限）
          # 「份数」与「天数」是两条独立上限、同时生效（先到者删）；天数 0 = 不限，
          # 这样「最多保留份数」才能单独说了算（此前最小是 1，份数调大也被默认 14 天卡住）
          "auto_backup_days": (0, 3650), "auto_backup_max_mb": (0, 102400),
          # P1 错峰：多账号批量 / 调度签到时，账号之间随机等待 1–N 秒；0 = 关闭
          "checkin_jitter_seconds": (0, 60),
          # 签到失败退避重试：当天最多尝试几次（含第一次）；1 = 不重试
          "checkin_retry_attempts": (1, 6),
          # 同步 HTTP 路径（批量签到 / 单账号签到按钮）允许在请求里等多久；0 = 不等，交给任务补跑
          "checkin_retry_inline_wait_seconds": (0, 600),
          # F16 凭据巡视：每隔几小时看一遍（0 = 关闭）、续期令牌满多少天就主动续一次
          "credential_patrol_hours": (0, 168), "credential_renew_age_days": (1, 365),
          # F125：续期令牌进窗口（天）就提前续；0 = 关闭只看年龄
          "credential_refresh_window_days": (0, 90),
          # F98：同一个 Webhook 地址两次发送的最小间隔；0 = 不限
          "webhook_min_interval": (0, 3600),
          # F104：云端保留最近几份同步备份
          "sync_keep": (1, 60),
          # F42 补：账号被平台判为受限时，同平台、同出口（同一代理）的其它账号在网关选号里避让多久；0 = 关闭
          "proxy_group_cooldown_minutes": (0, 7 * 1440),
          # 签到同根因连续失败升级告警：同一账号同一根因连续几天就报（0 = 关掉这一步）；
          # 与根因报表同一窗口上限，见 services/checkin_failure_streak.py
          "checkin_streak_days": (0, 30),
          # 签到积分对账：到账延迟宽限天数（0 = 不宽限，所有差异都报；默认 1 = 一天内降级为提示）。
          # 口径见 services/ledger_recon.py 的模块头
          "ledger_recon_lag_days": (0, 7),
          # 凭据到期预警提前量（小时）：1–720；不配 = 内置 72 小时（改造前的现值，行为不变）。
          # 平台覆盖走 cred_expiry_lead_overrides（对象键，在 update() 里单独校验）
          "cred_expiry_lead_hours": (int(cred_lead_hours.MIN_LEAD_HOURS), int(cred_lead_hours.MAX_LEAD_HOURS))}

# 整数键的中文名：校验不通过时提示要说人话（写明是哪个键、合法范围），而不是只回「超出取值范围」
_RANGE_TIPS = {"backup_keep": "备份保留份数", "auto_backup_keep": "备份保留份数（旧键）",
                "cred_expiry_lead_hours": "凭据到期预警提前量（小时）"}

DEFAULT_REPORT_TIME = "21:30"
# 每日异常汇总的默认时间：改口径只改这里（调度器与 if_due 都读 settings.daily_digest_time）
DAILY_DIGEST_TIME_DEFAULT = "21:00"
# P15 自动备份的默认值：改口径只改这里（备份作业与保留策略都读这几个常量）
AUTO_BACKUP_TIME_DEFAULT = "03:30"     # 每天一次；留空 = 关闭
# 备份保留份数的口径（2026-12-29）：面板写 backup_keep（3–90，默认 14）；旧键 auto_backup_keep 仍然认，
# 两个键取「最近写入」的那份生效——换名字而不是另立一套，老面板写下的值不会被静默忽略。
BACKUP_KEEP_KEY = "backup_keep"
BACKUP_KEEP_LEGACY = "auto_backup_keep"
BACKUP_KEEP_LOW, BACKUP_KEEP_HIGH = 3, 90
BACKUP_KEEP_DEFAULT = 14                        # 默认保留几份（与改造前一致）
AUTO_BACKUP_KEEP_DEFAULT = BACKUP_KEEP_DEFAULT  # 旧名，指向同一口径：别让两处 14 各写一遍再走岔
AUTO_BACKUP_DAYS_DEFAULT = 14          # 最多留几天
AUTO_BACKUP_MAX_MB_DEFAULT = 2048      # 总大小上限 2 GiB；0 = 不限
# 每日备份还原演练的默认时间：必须晚于 AUTO_BACKUP_TIME_DEFAULT（03:30），演练的才是当天的备份；
# 留空 = 单独关掉这个作业（自动备份不受影响）。见 services/backup_drill_job.py
BACKUP_DRILL_TIME_DEFAULT = "03:45"
# 凭据健康周报存档作业的默认时间：**每周一** 09:00 生成上一个完整自然周（周一到周日）的周报；
# 只填 HH:MM，星期固定周一（周报的口径就是自然周，换星期没有意义）。留空 = 单独关掉这个作业。
# 见 services/credential_weekly_job.py
CRED_WEEKLY_TIME_DEFAULT = "09:00"
# 告警开关。一组可以管几个事件：积分过期分紧急、预警两级，但只关一起关
EVENT_GROUPS = (
    {"key": "expire", "name": "积分将过期", "hint": "剩余天数到了紧急 / 预警阈值时提醒，同一笔只提醒一次"},
    {"key": "checkin_failed", "name": "签到没成功",
     "hint": "要人处理的失败当场报；还会自动补跑的等当天补跑结束仍没成才报"},
    {"key": "no_session", "name": "登录失效", "hint": "账号需要重新登录，同一账号当天只报一次"},
    {"key": "restricted", "name": "账号受限", "hint": "平台限制了账号，任务不再调度它"},
    {"key": "cred_expiring", "name": "登录凭证将过期", "hint": "不能自动续期的登录凭证快到期时提醒"},
    {"key": "cred_patrol_failed", "name": "凭据续期失败", "hint": "凭据巡视连续续期失败达到阈值时提醒，同一轮连续失败只报一次"},
    {"key": "gateway", "name": "网关被拦或空响应",
     "hint": "上游按请求指纹拦截（11128）或回了 200 空内容时提醒；前者会让该池冷却 10 分钟"},
    {"key": "daily_report", "name": "日报", "hint": "每天一份当天汇总；全部正常时也只有这一条"},
    {"key": "backup", "name": "自动备份",
     "hint": "备份成功 / 失败、备份校验不通过、清理失败或达到体积上限都会通知；没发出去会明说未送达"},
)
_ALL_GROUPS = [group["key"] for group in EVENT_GROUPS]

_EMPTY = lambda: ""  # noqa: E731
_DEFAULTS = {
    **{key: _EMPTY for key in (*TEXT_KEYS, *SECRET_KEYS)},
    "smtp_host": lambda: config.SMTP_HOST,
    "smtp_port": lambda: config.SMTP_PORT,
    "smtp_user": lambda: config.SMTP_USER,
    "smtp_password": lambda: config.SMTP_PASSWORD,
    "mail_to": lambda: config.MAIL_TO,
    "feishu_webhook": lambda: config.FEISHU_WEBHOOK,
    "feishu_secret": lambda: config.FEISHU_SECRET,
    "expire_warn_days": lambda: config.EXPIRE_WARN_DAYS,
    "expire_critical_days": lambda: config.EXPIRE_CRITICAL_DAYS,
    "expiry_forecast_days": lambda: config.EXPIRY_FORECAST_DAYS,
    "expiry_lead_days": lambda: config.EXPIRY_LEAD_DAYS,
    "cred_warn_days": lambda: 7,
    "daily_report_time": lambda: DEFAULT_REPORT_TIME,
    # P15：默认每天备份一次（03:30），留空 = 关闭
    "auto_backup_time": lambda: AUTO_BACKUP_TIME_DEFAULT,
    "daily_digest_time": lambda: DAILY_DIGEST_TIME_DEFAULT,
    # 每日备份演练：默认开着（03:45）；留空 = 关闭
    "backup_drill_time": lambda: BACKUP_DRILL_TIME_DEFAULT,
    # 凭据健康周报存档：默认开着（每周一 09:00）；留空 = 关闭
    "cred_weekly_time": lambda: CRED_WEEKLY_TIME_DEFAULT,
    "daily_digest_always": lambda: False,
    "backup_keep": lambda: BACKUP_KEEP_DEFAULT,
    "auto_backup_keep": lambda: AUTO_BACKUP_KEEP_DEFAULT,
    "auto_backup_days": lambda: AUTO_BACKUP_DAYS_DEFAULT,
    "auto_backup_max_mb": lambda: AUTO_BACKUP_MAX_MB_DEFAULT,
    "auto_backup_dir": lambda: "",
    "checkin_jitter_seconds": lambda: 0,
    "checkin_retry_attempts": lambda: 3,
    "checkin_retry_inline_wait_seconds": lambda: 0,
    "checkin_retry_delays": lambda: "60,300",
    "credential_patrol_hours": lambda: 6,
    "credential_renew_age_days": lambda: 15,
    "credential_refresh_window_days": lambda: 7,
    "webhook_min_interval": lambda: 0,
    "sync_backend": lambda: "webdav",
    "sync_url": lambda: "", "sync_username": lambda: "", "sync_password": lambda: "", "sync_passphrase": lambda: "",
    "sync_keep": lambda: 10, "sync_last_at": lambda: "", "sync_last_result": lambda: "",
    "sync_enabled": lambda: False,
    "sync_include_credentials": lambda: True,
    "s3_endpoint": lambda: "", "s3_bucket": lambda: "", "s3_region": lambda: "us-east-1", "s3_prefix": lambda: "",
    "s3_access_key": lambda: "", "s3_secret_key": lambda: "", "s3_path_style": lambda: True,
    "proxy_group_cooldown_minutes": lambda: 30,
    "checkin_streak_days": lambda: config.CHECKIN_STREAK_DAYS,
    # 对账的延迟宽限默认 1 天（当天签到、次日入流水是真实存在的情况）；0 = 不宽限
    "ledger_recon_lag_days": lambda: 1,
    "notify_events": lambda: None,
    # 提前量没配过时给 None（不是 72）：这样 env AICTRL_CRED_EXPIRY_THRESHOLD_HOURS 还能生效，
    # 真正的默认值由 cred_lead_hours.global_default() 一处给出
    "cred_expiry_lead_hours": lambda: None,
    "cred_expiry_lead_overrides": lambda: {},
    # F43 补 HTTPDNS（DoH）：默认关闭；默认解析服务是阿里 DNS 的 JSON 接口（用 IP 访问，不依赖系统 DNS）
    "httpdns_enabled": lambda: False,
    "httpdns_endpoint": lambda: "https://223.5.5.5/resolve",
    "httpdns_family": lambda: "auto",
}

# 填了值的文本 / 密钥键要过的格式检查：(正则, 不合法时的提示)
_PATTERNS = {
    "feishu_webhook": (r"^https://\S+$", "飞书 Webhook 必须是 https:// 地址"),
    "wecom_webhook": (r"^(https://\S+|[0-9A-Za-z_-]{8,})$", "企业微信机器人填 Webhook 地址（https://）或 key"),
    "dingtalk_access_token": (r"^[0-9A-Za-z]+$", "钉钉机器人的 access_token 只含字母和数字"),
    "pushplus_token": (r"^\S+$", "PushPlus token 不能带空格"),
    "serverchan_sendkey": (r"^[0-9A-Za-z-]{10,}$", "Server 酱 SendKey 格式不对（SCT… 或 sctp…t…）"),
    "bark_url": (r"^(https?://\S+|[0-9A-Za-z_-]+)$", "Bark 填推送地址（http(s)://…）或 device_key"),
    "telegram_token": (r"^[0-9]+:[0-9A-Za-z_-]+$", "Telegram Bot Token 的格式是「数字:字母数字」"),
    "telegram_chat_id": (r"^(-?[0-9]+|@[0-9A-Za-z_]{5,})$", "Telegram Chat ID 填数字（群组是负数）或 @频道用户名"),
    "telegram_api_host": (r"^[0-9A-Za-z.-]+(:[0-9]{1,5})?$", "Telegram API 域名只写主机名，不带 https://"),
    "telegram_proxy": (r"^(https?|socks5)://\S+$", "代理地址要以 http:// 或 socks5:// 开头"),
    "webhook_url": (r"^https?://\S+$", "Webhook 地址要以 http:// 或 https:// 开头"),
    "webhook_secret": (r"^\S+$", "Webhook 签名密钥不能带空格"),
    "inbound_secret": (r"^\S+$", "入站回调签名密钥不能带空格"),
    "daily_report_time": (r"^([01]?[0-9]|2[0-3]):([0-5]?[0-9])$", "日报时间要是「HH:MM」形式"),
    "checkin_retry_delays": (r"^[0-9]+(,[0-9]+)*$", "重试间隔要写成「60,300」这样的秒数，逗号分隔"),
    "auto_backup_time": (r"^([01]?[0-9]|2[0-3]):([0-5]?[0-9])$", "自动备份时间要是「HH:MM」形式（留空关闭）"),
    "daily_digest_time": (r"^([01]?[0-9]|2[0-3]):([0-5]?[0-9])$", "每日汇总时间要是「HH:MM」形式（留空关闭）"),
    "backup_drill_time": (r"^([01]?[0-9]|2[0-3]):([0-5]?[0-9])$", "备份演练时间要是「HH:MM」形式（留空关闭）"),
    "cred_weekly_time": (r"^([01]?[0-9]|2[0-3]):([0-5]?[0-9])$", "周报存档时间要是「HH:MM」形式（每周一，留空关闭）"),
    "auto_backup_dir": (r"^[^\x00-\x1f]+$", "备份目录不能包含换行等控制字符"),
    # F21 更多渠道
    "discord_webhook": (r"^https://[0-9A-Za-z.-]+(:[0-9]{1,5})?/api/webhooks/\S+$",
                        "Discord Webhook 必须是 https://…/api/webhooks/… 形式的地址"),
    "slack_webhook": (r"^https://hooks\.slack\.com/\S+$", "Slack Webhook 必须是 https://hooks.slack.com/ 开头的地址"),
    "wecom_corp_id": (r"^[0-9A-Za-z_-]+$", "企业 ID（CorpID）只含字母、数字、- 和 _"),
    "wecom_agent_id": (r"^[0-9]+$", "企业微信应用的 AgentId 是纯数字"),
    "wecom_secret": (r"^\S+$", "企业微信应用的 Secret 不能带空格"),
    "wecom_to_user": (r"^[0-9A-Za-z_.@|+-]+$", "接收人填成员 UserID，多个用 | 分隔；留空发给所有人"),
    "ntfy_url": (r"^https?://[0-9A-Za-z.-]+(:[0-9]{1,5})?/\S+$", "ntfy 地址要带话题名，形如 https://ntfy.sh/话题名"),
    "ntfy_token": (r"^\S+$", "ntfy token 不能带空格"),
    "qq_app_id": (r"^[0-9]+$", "QQ 机器人 AppID 是纯数字"),
    "qq_client_secret": (r"^\S+$", "QQ 机器人 AppSecret 不能带空格"),
    "qq_target_type": (r"^(group|user|channel)$", "QQ 机器人目标类型只能是 group / user / channel"),
    "qq_target_id": (r"^[0-9A-Za-z_=-]+$", "QQ 机器人目标 ID 只含字母、数字、_、- 和 ="),
    "sync_backend": (r"^(webdav|s3)$", "同步后端只能是 webdav 或 s3"),
    "sync_url": (r"^https?://\S+$", "WebDAV 地址要以 http:// 或 https:// 开头"),
    "s3_endpoint": (r"^https?://\S+$", "S3 端点地址要以 http:// 或 https:// 开头"),
    "s3_bucket": (r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$", "S3 存储桶名只能用小写字母、数字、点和短横线（3–63 位）"),
    "s3_region": (r"^[a-z0-9-]{2,32}$", "S3 区域名只能用小写字母、数字和短横线（如 us-east-1）"),
    "s3_prefix": (r"^[A-Za-z0-9._/-]*$", "S3 前缀只能含字母、数字、点、下划线、斜杠和短横线"),
    "s3_access_key": (r"^\S+$", "S3 Access Key 不能带空格"),
    "s3_secret_key": (r"^\S+$", "S3 Secret Key 不能带空格"),
    "httpdns_endpoint": (r"^https://[^\s,]+(,https://[^\s,]+)*$", "DoH 地址要以 https:// 开头"),
    "httpdns_family": (r"^(auto|v4|v6)$", "地址族只能是 auto / v4 / v6"),
}


def get(key: str):
    """未在面板保存过的键回落到环境变量默认值。

    请求里按当前用户取；管理员请求（owner=None）按写入 owner 取，避免读到
    恰好排在前面的另一个用户的设置；没有作用域时才退回原来的单行查询。
    """
    owner = db.write_owner()
    if key in GLOBAL_KEYS:
        with _device_scope():
            row = db.one("SELECT value FROM settings WHERE key = ? AND owner_id = 0", (key,))
            if row is None:
                # 修复前管理员保存时写在自己名下：全局那一份还没有时沿用最近改过的那一条
                row = db.one("SELECT value FROM settings WHERE key = ? AND owner_id != 0 "
                             "ORDER BY updated_at DESC, owner_id LIMIT 1", (key,))
    elif owner is None:
        # 无 owner 作用域（如后台启动早期）按全局设置读，避免跨用户读到别人的配置
        row = db.one("SELECT value FROM settings WHERE key = ? AND owner_id = 0", (key,))
    else:
        row = db.one("SELECT value FROM settings WHERE key = ? AND owner_id = ?", (key, owner))
    if row is None:
        return _DEFAULTS[key]()
    try:
        value = json.loads(row["value"])
    except ValueError:
        return _DEFAULTS[key]()
    if key in SECRET_KEYS:
        return security.decrypt(value) or ""
    return value


def _safe_int(value, key: str) -> int:
    """把设置值转成整数；遇到库里被写坏的脏值（非数字 / bool）回落到该项默认值，不打挂读取接口。"""
    if isinstance(value, bool):
        value = None
    try:
        return int(value)
    except (TypeError, ValueError):
        default = _DEFAULTS.get(key)
        return int(default()) if callable(default) else 0


def smtp() -> dict:
    return {"host": get("smtp_host") or "smtp.qq.com", "port": _safe_int(get("smtp_port"), "smtp_port"),
            "user": get("smtp_user") or "", "password": get("smtp_password") or "",
            "mail_to": get("mail_to") or ""}


def feishu() -> tuple[str, str]:
    return get("feishu_webhook") or "", get("feishu_secret") or ""


def expire_days() -> tuple[int, int]:
    """（预警阈值，紧急阈值），单位天。"""
    return _safe_int(get("expire_warn_days"), "expire_warn_days"), _safe_int(get("expire_critical_days"), "expire_critical_days")


def cred_warn_days() -> int:
    return _safe_int(get("cred_warn_days"), "cred_warn_days")


def enabled_events() -> set[str]:
    """开着的告警组。没设置过就是全开。"""
    saved = get("notify_events")
    if saved is None:
        return set(_ALL_GROUPS)
    if isinstance(saved, list):
        return {v for v in saved if v in _ALL_GROUPS}
    return set(_ALL_GROUPS)


def auto_backup_time() -> tuple[int, int] | None:
    """自动备份的时间（时, 分）；没设置（空串）返回 None 表示关闭。"""
    raw = str(get("auto_backup_time") or "").strip()
    if not raw:
        return None
    try:
        hour, _, minute = raw.partition(":")
        hour, minute = int(hour), int(minute)
        if not (0 <= hour < 24 and 0 <= minute < 60):
            return None
    except ValueError:
        return None
    return hour, minute


def report_time() -> tuple[int, int]:
    """日报时间的（时, 分）。库里存了不合法的值（手工改过库）时回落到默认。"""
    try:
        hour, _, minute = str(get("daily_report_time") or DEFAULT_REPORT_TIME).partition(":")
        hour, minute = int(hour), int(minute)
        if not (0 <= hour < 24 and 0 <= minute < 60):
            raise ValueError
    except ValueError:
        return int(DEFAULT_REPORT_TIME[:2]), int(DEFAULT_REPORT_TIME[3:])
    return hour, minute


def daily_digest_time() -> tuple[int, int] | None:
    """每日异常汇总的时间（时, 分）；留空返回 None 表示关闭，写坏了也按关闭处理并由 daily_digest.enabled 说明原因。"""
    raw = str(get("daily_digest_time") or "").strip()
    if not raw:
        return None
    try:
        hour, _, minute = raw.partition(":")
        hour, minute = int(hour), int(minute)
        if not (0 <= hour < 24 and 0 <= minute < 60):
            return None
    except ValueError:
        return None
    return hour, minute


def backup_drill_time() -> tuple[int, int] | None:
    """每日备份演练的时间（时, 分）；留空返回 None 表示单独关掉这个作业（自动备份不受影响）。

    写坏了也按关闭处理，原因由 backup_drill_job.enabled() 说明——不静默、也不假装排上了。
    """
    raw = str(get("backup_drill_time") or "").strip()
    if not raw:
        return None
    try:
        hour, _, minute = raw.partition(":")
        hour, minute = int(hour), int(minute)
        if not (0 <= hour < 24 and 0 <= minute < 60):
            return None
    except ValueError:
        return None
    return hour, minute


def cred_weekly_time() -> tuple[int, int] | None:
    """凭据健康周报存档的时间（时, 分），星期固定周一；留空返回 None 表示单独关掉这个作业。

    写坏了也按关闭处理，原因由 credential_weekly_job.enabled() 说明——不静默、也不假装排上了。
    """
    raw = str(get("cred_weekly_time") or "").strip()
    if not raw:
        return None
    try:
        hour, _, minute = raw.partition(":")
        hour, minute = int(hour), int(minute)
        if not (0 <= hour < 24 and 0 <= minute < 60):
            return None
    except ValueError:
        return None
    return hour, minute


def daily_digest_always() -> bool:
    """五类异常都是 0 时要不要仍发一条「一切正常」（默认 False = 不打扰）。只认真正的布尔值。"""
    return get("daily_digest_always") is True


def _plain_hours(value):
    """小时数对外给干净数字：整小时给 int（面板输入框要整数），带小数的照实给。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    return int(number) if number == int(number) else number


def public() -> dict:
    s, (webhook, feishu_secret), (warn, critical) = smtp(), feishu(), expire_days()
    lead = cred_lead_hours.describe()
    hour, minute = report_time()
    digest_hour, digest_minute = daily_digest_time() or (None, None)
    enabled = enabled_events()
    return {
        "smtp_host": s["host"], "smtp_port": s["port"], "smtp_user": s["user"], "mail_to": s["mail_to"],
        "smtp_password_set": bool(s["password"]),
        "feishu_webhook_set": bool(webhook), "feishu_secret_set": bool(feishu_secret),
        "inbound_secret_set": bool(get("inbound_secret") or ""),
        "smtp_configured": bool(s["user"] and s["password"]),
        "feishu_configured": bool(webhook),
        "expire_warn_days": warn, "expire_critical_days": critical,
        "cred_warn_days": cred_warn_days(),
        "daily_report_time": f"{hour:02d}:{minute:02d}",
        # 每日异常汇总：时间留空 = 关闭；always 是「一切正常也发」
        "daily_digest_time": (f"{digest_hour:02d}:{digest_minute:02d}"
                              if digest_hour is not None else str(get("daily_digest_time") or "")),
        "daily_digest_always": daily_digest_always(),
        # 每日备份演练：时间留空 = 单独关闭（与自动备份互不影响）
        "backup_drill_time": str(get("backup_drill_time") or ""),
        # 凭据健康周报存档：时间留空 = 单独关闭（星期固定周一）
        "cred_weekly_time": str(get("cred_weekly_time") or ""),
        "auto_backup_time": str(get("auto_backup_time") or ""),
        # 备份保留份数：两个键都给生效值（旧键还在被老面板 / 老脚本读，值必须与生效的一致）
        "backup_keep": backup_keep(),
        "auto_backup_keep": backup_keep(),
        "auto_backup_days": _safe_int(get("auto_backup_days"), "auto_backup_days"),
        "auto_backup_max_mb": _safe_int(get("auto_backup_max_mb"), "auto_backup_max_mb"),
        "auto_backup_dir": str(get("auto_backup_dir") or ""),
        "checkin_jitter_seconds": _safe_int(get("checkin_jitter_seconds"), "checkin_jitter_seconds"),
        "checkin_retry_attempts": _safe_int(get("checkin_retry_attempts"), "checkin_retry_attempts"),
        "checkin_retry_delays": str(get("checkin_retry_delays") or ""),
        "credential_patrol_hours": _safe_int(get("credential_patrol_hours"), "credential_patrol_hours"),
        "credential_renew_age_days": _safe_int(get("credential_renew_age_days"), "credential_renew_age_days"),
        "credential_refresh_window_days": _safe_int(get("credential_refresh_window_days"), "credential_refresh_window_days"),
        "workbuddy_auth_dirs": str(get("workbuddy_auth_dirs") or ""),
        # 凭据到期预警提前量：给「当前生效值 + 哪些平台被覆盖」（面板设置页只看这一处）
        "cred_expiry_lead_hours": _plain_hours(lead["default_hours"]),
        "cred_expiry_lead_overrides": {row["platform"]: _plain_hours(row["hours"]) for row in lead["overrides"]},
        "cred_expiry_lead_effective": lead,
        "proxy_group_cooldown_minutes": _safe_int(get("proxy_group_cooldown_minutes"), "proxy_group_cooldown_minutes"),
        "httpdns_enabled": bool(get("httpdns_enabled")),
        "httpdns_endpoint": str(get("httpdns_endpoint") or ""),
        "httpdns_family": str(get("httpdns_family") or "auto"),
        "events": {group["key"]: group["key"] in enabled for group in EVENT_GROUPS},
    }


def update(patch: dict, include_sync: bool = False) -> dict:
    """保存面板提交的配置。只处理出现的键：密钥类传 None 表示不修改，传空串表示清除。

    include_sync=True 才处理 F104 的同步设置（只有管理员接口 /api/sync/config 这么调）；
    其它途径发来的同步键一律忽略，普通用户改不到这台设备的同步配置。
    """
    if config.AUTH_MODE == "multi" and db.current_owner() is not None:
        # 多用户模式下普通用户改不到整台设备的设置：表单里带了也只当没带，他自己的通知设置照常保存
        patch = {key: value for key, value in patch.items() if key not in GLOBAL_KEYS}
    data, plain = {}, {}
    for key in TEXT_KEYS + SECRET_KEYS:
        if key not in patch or patch[key] is None:
            continue
        if key in SYNC_KEYS and not include_sync:
            continue
        value = patch[key]
        if not isinstance(value, str):
            raise ValueError(f"{key} 必须是字符串")
        value = value.strip()
        plain[key] = value  # 格式校验要用明文，落库才是密文
        data[key] = security.encrypt(value) if (key in SECRET_KEYS and value) else value
    for key, (low, high) in RANGES.items():
        if key not in patch or (key in SYNC_KEYS and not include_sync):
            continue
        value = patch[key]
        # 备份保留份数：拒绝时要说清是哪个键、合法范围是多少（不静默落默认值）
        label = _RANGE_TIPS.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
            raise ValueError((f"{label}（{key}）必须是 {low}–{high} 之间的整数，收到 {value!r}" if label
                              else f"{key} 必须是整数"))
        value = int(value)
        if not low <= value <= high:
            raise ValueError((f"{label}（{key}）要在 {low}–{high} 之间，收到 {value}" if label
                              else f"{key} 超出取值范围"))
        data[key] = value
    for key in BOOL_KEYS:
        if key not in patch or (key in SYNC_KEYS and not include_sync):
            continue
        if not isinstance(patch[key], bool):
            raise ValueError(f"{key} 必须是布尔值")
        data[key] = patch[key]
    if cred_lead_hours.OVERRIDES_KEY in patch and patch[cred_lead_hours.OVERRIDES_KEY] is not None:
        # 平台覆盖表：坏一个值就整表拒（不写半张表），提示里点名是哪个设置项 / 哪个平台 / 合法范围
        data[cred_lead_hours.OVERRIDES_KEY] = cred_lead_hours.normalize_overrides(
            patch[cred_lead_hours.OVERRIDES_KEY])
    if "notify_events" in patch:
        value = patch["notify_events"]
        if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
            raise ValueError("notify_events 必须是字符串数组")
        unknown = [v for v in value if v not in _ALL_GROUPS]
        if unknown:
            raise ValueError(f"未知的告警类型：{'、'.join(unknown)}")
        data["notify_events"] = sorted(set(value), key=_ALL_GROUPS.index)

    # 比较前把两侧都归一成整数：库里被写坏的数字设置（str / None / bool）按读取口径回落默认，
    # 不再让 update 抛 TypeError 变 500，也不把脏的紧急阈值误报成「紧急大于预警」。
    warn = _safe_int(data["expire_warn_days"] if "expire_warn_days" in data else get("expire_warn_days"),
                     "expire_warn_days")
    critical = _safe_int(data["expire_critical_days"] if "expire_critical_days" in data else get("expire_critical_days"),
                         "expire_critical_days")
    if critical > warn:
        raise ValueError("紧急阈值不能大于预警阈值")
    for key, value in plain.items():
        pattern, tip = _PATTERNS.get(key, (None, ""))
        if value and pattern and not re.match(pattern, value):
            raise ValueError(tip)
    if plain.get("mail_to") and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", plain["mail_to"]):
        raise ValueError("收件邮箱格式不正确")
    if "daily_report_time" in data:
        hour, _, minute = data["daily_report_time"].partition(":")
        data["daily_report_time"] = f"{int(hour):02d}:{int(minute):02d}"
    if data.get("auto_backup_time"):
        hour, _, minute = data["auto_backup_time"].partition(":")
        data["auto_backup_time"] = f"{int(hour):02d}:{int(minute):02d}"
    if data.get("daily_digest_time"):
        hour, _, minute = data["daily_digest_time"].partition(":")
        data["daily_digest_time"] = f"{int(hour):02d}:{int(minute):02d}"

    if data:
        owner = db.write_owner()
        if owner is None:
            owner = 0
        sql = ("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (?, ?, ?, ?) "
               "ON CONFLICT(owner_id, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at")
        with db.tx() as c:
            for key, value in data.items():
                if key in GLOBAL_KEYS:
                    continue
                c.execute(sql, (owner, key, json.dumps(value), db.now()))
        device = {key: value for key, value in data.items() if key in GLOBAL_KEYS}
        if device:
            with _device_scope(), db.tx() as c:      # 整台设备的设置写到全局那一份（owner 0）
                for key, value in device.items():
                    c.execute(sql, (0, key, json.dumps(value), db.now()))
    return public()
