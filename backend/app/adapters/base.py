"""统一签到适配器接口。

融合调研项目的能力划分：
  probe()      -> 是否登录/登录态有效（credit-board / baidang201 的只读探测）
  capabilities()-> 支持哪些动作
  checkin()    -> 只签到，幂等（Minatoxiaohu / agent-auto-signin 思路）
  claim()      -> 领取任务/奖励，与签到分离
  balance()    -> 只读余额，不写操作
  reconcile()  -> 巡检补签（baidang201 巡检兜底）
所有方法返回统一 CheckinResult-like dict，禁止盲目重试（runner 层控制）。
"""
from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class AdapterResult:
    result: str = "failed"          # ok/already/failed/no_session/no_entry/disabled
    points_before: int = 0
    points_after: int = 0
    gained_points: int = 0
    message: str = ""
    detail: dict = field(default_factory=dict)
    session_valid: bool = True
    streak_days: int = 0


class BaseAdapter(ABC):
    platform_key: str = "base"
    platform_name: str = "基础平台"
    channel: str = "mock"           # http / cdp / gui / mock
    # 已验证能力；未验证平台 supported=False，只占位
    verified: bool = False
    capabilities: tuple[str, ...] = ("probe", "checkin", "balance")

    def __init__(self, credential: str | None = None, dry_run: bool = False):
        self.credential = credential or ""
        self.dry_run = dry_run

    @abstractmethod
    def probe(self) -> AdapterResult:
        ...

    def checkin(self) -> AdapterResult:
        return AdapterResult(result="no_entry", message="该平台签到方法未实装")

    def claim(self) -> AdapterResult:
        return AdapterResult(result="no_entry", message="该平台领奖方法未实装")

    def balance(self) -> AdapterResult:
        return AdapterResult(result="failed", message="该平台余额方法未实装")

    def reconcile(self) -> AdapterResult:
        return AdapterResult(result="no_entry", message="该平台巡检方法未实装")

    def lottery(self, lottery: dict | None = None) -> AdapterResult:
        return AdapterResult(result="no_entry", message="该平台抽奖方法未实装")
