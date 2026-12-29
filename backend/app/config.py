"""应用配置：环境变量覆盖，单机默认 SQLite 落 data/ 目录。"""
from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = Path(os.getenv("AICTRL_DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)


def local_import_opt_in(platform: str) -> bool:
    """「从本机客户端导入登录态」这个兜底通道是否被显式开启（默认关）。

    MiniMax 这类平台的 refreshToken 是一次性的：和客户端共用会互相踢下线，所以这个通道默认关闭，
    只有显式设置 AICTRL_<平台>_LOCAL_IMPORT=1 才打开（registry.local_import_allowed 按此判定）。
    """
    name = f"AICTRL_{str(platform or '').strip().upper()}_LOCAL_IMPORT"
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")

DB_PATH = DATA_DIR / "aicontrol.db"
DATABASE_URL = os.getenv("AICTRL_DATABASE_URL", "sqlite:///" + str(DB_PATH).replace("\\", "/"))

# 时区：调度触发与"今天"的判断统一按此时区，跨设备/跨系统时区结果一致
TIMEZONE = os.getenv("AICTRL_TZ", "Asia/Shanghai")


def now() -> datetime:
    """配置时区下的当前时间（不带 tzinfo，直接落库；前端按本地时间解析显示）。"""
    return datetime.now(ZoneInfo(TIMEZONE)).replace(tzinfo=None)


def today() -> date:
    return now().date()


# 凭据加密密钥：首次运行自动生成并写到 data/.secret.key，之后复用
SECRET_KEY_PATH = DATA_DIR / ".secret.key"

# 签到调度默认时间
DEFAULT_MORNING_CRON = os.getenv("AICTRL_MORNING_CRON", "0 8 * * *")
DEFAULT_MAKEUP_CRON = os.getenv("AICTRL_MAKEUP_CRON", "30 12 * * *")

# 过期预警阈值（天）：<= 该值触发通知
EXPIRE_WARN_DAYS = int(os.getenv("AICTRL_EXPIRE_WARN_DAYS", "7"))
EXPIRE_CRITICAL_DAYS = int(os.getenv("AICTRL_EXPIRE_CRITICAL_DAYS", "3"))
# 面板标红阈值
EXPIRE_RED_DAYS = int(os.getenv("AICTRL_EXPIRE_RED_DAYS", "7"))
EXPIRE_ORANGE_DAYS = int(os.getenv("AICTRL_EXPIRE_ORANGE_DAYS", "30"))

# 积分到期预测：默认看未来 7 天、提前 2 天提醒（面板可在设置里改，见 settings.RANGES）
EXPIRY_FORECAST_DAYS = int(os.getenv("AICTRL_EXPIRY_FORECAST_DAYS", "7"))
EXPIRY_LEAD_DAYS = int(os.getenv("AICTRL_EXPIRY_LEAD_DAYS", "2"))

# 签到同根因连续失败升级告警：同一账号同一根因连续几天就写一条未读告警（面板可在设置里改，0 = 关闭）
CHECKIN_STREAK_DAYS = int(os.getenv("AICTRL_CHECKIN_STREAK_DAYS", "3"))

# QQ 邮箱 SMTP
SMTP_HOST = os.getenv("AICTRL_SMTP_HOST", "smtp.qq.com")
SMTP_PORT = int(os.getenv("AICTRL_SMTP_PORT", "465"))
SMTP_USER = os.getenv("AICTRL_SMTP_USER", "")
SMTP_PASSWORD = os.getenv("AICTRL_SMTP_PASSWORD", "")
MAIL_FROM = os.getenv("AICTRL_MAIL_FROM", SMTP_USER)
MAIL_TO = os.getenv("AICTRL_MAIL_TO", SMTP_USER)

# 飞书自定义机器人
FEISHU_WEBHOOK = os.getenv("AICTRL_FEISHU_WEBHOOK", "")
FEISHU_SECRET = os.getenv("AICTRL_FEISHU_SECRET", "")
# 以上通知配置也可在面板里改并保存到数据库（services/settings.py），面板保存的值优先。
# 安卓 App 没有环境变量，只能走面板。

# 实际监听地址：server.start() 会写回来，网关据此判断"是不是只有本机能连"（非环回必须启用 Key）
LISTEN_HOST = os.getenv("AICTRL_LISTEN_HOST", "127.0.0.1")
LISTEN_PORT = int(os.getenv("AICTRL_LISTEN_PORT", "0") or 0)

# 本地 API 访问令牌：设置后，除 /api/health 外的 API 必须带请求头 X-AIC-Token。
# 安卓端由原生壳生成并随页面 URL 传入——手机上其他 App 同样能访问 127.0.0.1。
API_TOKEN = os.getenv("AICTRL_TOKEN", "")

# 允许的 Host 头（逗号分隔的 host 或 host:port）。留空不限制；设置后只接受列表里的 Host
# 与环回地址（127.0.0.1 / localhost / ::1），防 DNS 重绑定。反向代理后面部署时填对外域名。
ALLOWED_HOSTS = tuple(value.strip().lower() for value in os.getenv("AICTRL_ALLOWED_HOSTS", "").split(",")
                      if value.strip())

# 鉴权模式：single 保持原来的本地行为；multi 启用登录、会话与 owner 隔离。
# 桌面端与 APK 不设这个变量，恒为 single。
AUTH_MODE = os.getenv("AICTRL_AUTH", "single").strip().lower()
if AUTH_MODE not in ("single", "multi"):
    AUTH_MODE = "single"
# 会话默认 7 天；管理员可在面板改（存 settings 表）
SESSION_DAYS = int(os.getenv("AICTRL_SESSION_DAYS", "7") or 7)
# 可选：多用户首次初始化管理员时要提供的令牌。对外暴露的服务器建议设置，
# 避免服务刚启动、还没初始化时被其他人抢先创建管理员。
SETUP_TOKEN = os.getenv("AICTRL_SETUP_TOKEN", "").strip()
# 登录失败限速：同一用户名+IP 在 LOCKOUT_WINDOW 秒里失败 LOCKOUT_THRESHOLD 次后锁定 LOCKOUT_SECONDS 秒
LOGIN_FAIL_THRESHOLD = int(os.getenv("AICTRL_LOGIN_FAIL_THRESHOLD", "5") or 5)
LOGIN_LOCKOUT_SECONDS = int(os.getenv("AICTRL_LOGIN_LOCKOUT", "300") or 300)

# dry_run：只探测不写积分，默认关
DRY_RUN = os.getenv("AICTRL_DRY_RUN", "0") == "1"

# 首次启动写入示例账号/任务（AICTRL_SEED=0 关闭，测试用）
SEED_ON_START = os.getenv("AICTRL_SEED", "1") != "0"
