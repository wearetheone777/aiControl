"""应用配置：环境变量覆盖，单机默认 SQLite 落 data/ 目录。"""
from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = Path(os.getenv("AICTRL_DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)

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

# dry_run：只探测不写积分，默认关
DRY_RUN = os.getenv("AICTRL_DRY_RUN", "0") == "1"

# 首次启动写入示例账号/任务（AICTRL_SEED=0 关闭，测试用）
SEED_ON_START = os.getenv("AICTRL_SEED", "1") != "0"
