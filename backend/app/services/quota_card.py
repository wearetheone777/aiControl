"""F98 配额卡：当前账号额度的结构化汇总，供外部面板接收。

数据口径复用积分中心的「分平台汇总」（credit_service.by_platform）：每个平台一行，
演示账号与回收站里的账号不计；余额取每个账号最近一天的快照，没有快照的账号计入
unknown，不拿 0 冒充。卡片随通知的 payload 走：自定义 Webhook 的 JSON 在 `card`
字段里带整张卡（配了 webhook_secret 时整份字节一起参与 HMAC 签名）；其它渠道只发
文字版的行。

结构（版本 1）：
  {"type": "quota_card", "version": 1, "generated_at": "...", "window_days": 30,
   "total": {accounts, active, balance, unknown, gained, spent, expiring, expiring_7d},
   "platforms": [{"key", "name", ...同上各字段..., "next_expire"}]}
以后加字段只做新增，已有字段不改名、不改含义。
"""
from __future__ import annotations

import time

from .. import config
from . import credit_service, notifier

VERSION = 1
DEFAULT_DAYS = 30


def build(days: int = DEFAULT_DAYS) -> dict:
    """当前配额卡。只读，不改任何数据。"""
    summary = credit_service.by_platform(days)
    return {"type": "quota_card", "version": VERSION,
            "generated_at": config.now().isoformat(timespec="seconds"),
            "window_days": summary["days"], "total": summary["total"], "platforms": summary["platforms"]}


def lines(card: dict) -> list[str]:
    """文字版：其它渠道（邮件 / 飞书 / 企微……）照常发的行。"""
    total = card["total"]
    out = [f"共 {total['accounts']} 个账号（{total['active']} 个启用）· 已知余额 {total['balance']} 分"
           + (f" · {total['unknown']} 个账号暂无余额" if total["unknown"] else "")]
    for p in card["platforms"]:
        line = (f"{p['name']}：{p['accounts']} 个账号 · {p['balance']} 分"
                f" · 近 {card['window_days']} 天 +{p['gained']} / -{p['spent']}")
        if p["expiring"]:
            line += f" · {card['window_days']} 天内将过期 {p['expiring']} 分"
        out.append(line)
    if not card["platforms"]:
        out.append("还没有可统计的账号")
    return out


def message(days: int = DEFAULT_DAYS) -> dict:
    """一条通知消息：文字行 + 挂在 quota_card 上的整张卡（Webhook 会带出去）。"""
    card = build(days)
    return notifier.message("配额卡", lines(card), "info", quota_card=card)


def push(days: int = DEFAULT_DAYS) -> dict:
    """立即推一份到所有已配置的通知渠道（Webhook 的 JSON 里带 card 字段）。

    不去重：面板上点一次推一次；和日报一样不算告警事件，不走 notify_events 开关。
    """
    return notifier.emit("quota_card", message(days), dedup_key=f"quota_card|{time.time_ns()}", always=True)
