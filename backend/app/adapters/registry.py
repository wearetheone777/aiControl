"""平台注册中心：每个 AI 平台一个条目；有参考实现的标 verified，否则占位待验证。

平台分级来自 GitHub 调研（2026-12）：
  verified=True  -> 有可参考的开源实现（HTTP/CDP/GUI），可实装 adapter
  verified=False -> 未发现可信通用签到仓库，预留插件位，面板显示"待验证"
"""
from __future__ import annotations
from typing import Optional

PLATFORMS: dict[str, dict] = {
    # ---- 有参考实现：优先实装 ----
    "doubao":        {"name": "豆包",           "verified": True,  "channel": "cdp",   "note": "credit-board CDP/GUI 签到"},
    "workbuddy":     {"name": "WorkBuddy",      "verified": True,  "channel": "http",  "note": "checkinStatus()/checkin() CDP + HTTP"},
    "trae":          {"name": "Trae CN",        "verified": True,  "channel": "http",  "note": "本地凭据/token 刷新/多账号 deviceId"},
    "zhipu":         {"name": "智谱清言",        "verified": True,  "channel": "http",  "note": "页面加载接口 + 本地签名"},
    "minimax":       {"name": "MiniMax",        "verified": True,  "channel": "http",  "note": "MiniMax Code HTTP 接口"},
    "codearts":      {"name": "CodeArts",       "verified": True,  "channel": "gui",   "note": "GUI 签到"},
    "coze":          {"name": "扣子 Coze",      "verified": True,  "channel": "gui",   "note": "GUI 签到"},
    "ima":           {"name": "ima",            "verified": True,  "channel": "gui",   "note": "GUI/巡检"},
    "qoder":         {"name": "Qoder",          "verified": True,  "channel": "http",  "note": "每日 Credits/福利中心"},
    "badazi":        {"name": "百度搭子",        "verified": True,  "channel": "http",  "note": "HTTP 接口签到"},
    "teleagent":     {"name": "TeleAgent",      "verified": True,  "channel": "http",  "note": "HTTP 接口签到"},
    "astudio":       {"name": "AS Studio",      "verified": True,  "channel": "gui",   "note": "仅保证登录/只读余额"},
    "autoclaw":      {"name": "AutoClaw",       "verified": True,  "channel": "http",  "note": "只读余额"},
    # ---- 待验证插件位 ----
    "wenxin":        {"name": "文心一言",        "verified": False, "channel": "tbd",   "note": "未发现可信通用签到仓库"},
    "qianwen":       {"name": "通义千问",        "verified": False, "channel": "tbd",   "note": "未发现可信通用签到仓库"},
    "kimi":          {"name": "Kimi",           "verified": False, "channel": "tbd",   "note": "仅有额度查询，无签到"},
    "deepseek":      {"name": "DeepSeek",       "verified": False, "channel": "tbd",   "note": "未发现签到仓库"},
    "yuanbao":       {"name": "腾讯元宝",        "verified": False, "channel": "tbd",   "note": "App 福利中心入口，网页未确认"},
    "xinghuo":       {"name": "讯飞星火",        "verified": False, "channel": "tbd",   "note": "待验证"},
    "secret":        {"name": "秘塔 AI",        "verified": False, "channel": "tbd",   "note": "待验证"},
    "tiangong":      {"name": "天工",           "verified": False, "channel": "tbd",   "note": "待验证"},
    "baichuan":      {"name": "百川",           "verified": False, "channel": "tbd",   "note": "待验证"},
    "360zhinao":     {"name": "360 智脑",       "verified": False, "channel": "tbd",   "note": "待验证"},
    "youdao":        {"name": "有道",           "verified": False, "channel": "tbd",   "note": "待验证"},
    "zhihu":         {"name": "知乎直答",        "verified": False, "channel": "tbd",   "note": "待验证"},
    "quark":         {"name": "夸克",           "verified": False, "channel": "tbd",   "note": "待验证"},
    "hailuo":        {"name": "海螺 AI",        "verified": False, "channel": "tbd",   "note": "待验证"},
    "keling":        {"name": "可灵",           "verified": False, "channel": "tbd",   "note": "待验证"},
    "jimeng":        {"name": "即梦",           "verified": False, "channel": "tbd",   "note": "待验证"},
    "midjourney":    {"name": "Midjourney",     "verified": False, "channel": "tbd",   "note": "仅订阅，无签到"},
    "chatgpt":       {"name": "ChatGPT",        "verified": False, "channel": "tbd",   "note": "仅用量查询"},
    "claude":        {"name": "Claude",         "verified": False, "channel": "tbd",   "note": "仅用量查询"},
    "gemini":        {"name": "Gemini",         "verified": False, "channel": "tbd",   "note": "仅用量查询"},
}


def get_platform(key: str) -> Optional[dict]:
    return PLATFORMS.get(key)


def platform_name(key: str) -> str:
    p = PLATFORMS.get(key)
    return p["name"] if p else key
