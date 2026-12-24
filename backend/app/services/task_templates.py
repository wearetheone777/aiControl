"""内置任务模板：把常见的定时任务写好运行时间和动作，面板上选一下就能建，不用每次手填 cron。

模板建出来的任务和手工新建的走同一套校验（api/tasks.py 的 _validated），这里只管"内容对不对"。
运行时间都排在默认日报时间（21:30）之前，日报里能看到当天结果。
"""
from __future__ import annotations

TEMPLATES = (
    {"key": "morning_checkin", "name": "早间签到", "cron": "5 8 * * *",
     "description": "每天早上给账号范围内的账号签到；当天已签的账号不会再发领取请求",
     "actions": [{"platform": "all", "action": "checkin"}]},
    {"key": "evening_reconcile", "name": "晚间补签", "cron": "0 20 * * *",
     "description": "晚上对还没签成的账号再走一遍签到：早上被限流、没开机、登录晚了的在这里兜底",
     "actions": [{"platform": "all", "action": "reconcile"}]},
    {"key": "balance_sync", "name": "刷新余额", "cron": "40 7 * * *",
     "description": "签到前回读平台余额、校准本地流水，并登记即将过期的积分；只读，不发领取请求",
     "actions": [{"platform": "all", "action": "balance_sync"}]},
    {"key": "expire_check", "name": "过期检查", "cron": "0 9 * * *",
     "description": "扫描即将过期的积分并按阈值去重通知；对全部账号生效，不看账号范围",
     "actions": [{"platform": "all", "action": "expire_check"}]},
    {"key": "community_checkin", "name": "小浣熊社区打卡", "cron": "10 8 * * *",
     "description": "小浣熊社区 21 天打卡挑战：同意规则、读日历、补签、领累计奖励与转盘抽奖；"
                    "每日打卡本身要在桌面端发送今日案例首轮生成",
     "actions": [{"platform": "xiaohuanxiong", "action": "community_checkin"}]},
    {"key": "wb_growth", "name": "WorkBuddy 成长中心", "cron": "30 10 * * *",
     "description": "按「通知与平台」里的逐项开关执行 WorkBuddy 成长中心；不接新任务，不可逆项默认只查不做",
     "actions": [{"platform": "workbuddy", "action": "growth"}]},
    # 保活：让登录态每隔几小时用上一回，免得长期闲置。用的是只读的余额回读，和「刷新余额」是同一个动作，
    # 只是跑得更勤；对令牌到期有没有实际帮助没有在真实账号上核对过（见 BACKLOG 的 F11 行）
    {"key": "xhx_daily_tasks", "name": "小浣熊每日任务", "cron": "25 8 * * *",
     "description": "小浣熊每日任务：每日积分、社区 21 天打卡自动部分（补签 / 累计奖励 / 转盘）、新人任务与邀请进度核对、积分余额",
     "actions": [{"platform": "xiaohuanxiong", "action": "xhx_tasks"}]},
    {"key": "qwen_task_center", "name": "千问办公任务中心", "cron": "30 9 * * *",
     "description": "每天做千问办公任务中心的积分任务（每日最多 3 个，每个 +30 积分），用最便宜的模型档位、只做净赚任务",
     "actions": [{"platform": "qwenwork", "action": "qwen_tasks"}]},
    {"key": "keepalive", "name": "保活巡游", "cron": "0 */6 * * *",
     "description": "每 6 小时回读一次账号余额：登录态定期用上一回，免得长期闲置；只读，不发领取请求",
     "actions": [{"platform": "all", "action": "balance_sync", "options": {"expiry": False}}]},
)


def all_templates() -> tuple[dict, ...]:
    return TEMPLATES


def get(key: str) -> dict | None:
    return next((tpl for tpl in TEMPLATES if tpl["key"] == key), None)


def public(tpl: dict) -> dict:
    """给面板的模板；动作给一份副本，面板改不了模板本身。"""
    return {"key": tpl["key"], "name": tpl["name"], "description": tpl["description"], "cron": tpl["cron"],
            "actions": [dict(action) for action in tpl["actions"]]}
