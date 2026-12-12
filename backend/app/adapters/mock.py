"""Mock 适配器：无需真实平台凭据即可跑通全链路（签到->积分->过期->通知->面板）。

credential 约定（JSON 字符串，可选）：
  {"points": 120, "expire_in_days": 5, "signin_points": 10, "fail": false}
未传则用默认值。真实平台接入时按同样接口替换即可。
"""
from __future__ import annotations
import json
from datetime import date, timedelta
from .base import BaseAdapter, AdapterResult
from . import registry
from .. import config


class MockAdapter(BaseAdapter):
    platform_key = "mock"
    platform_name = "Mock 演示"
    channel = "mock"
    verified = True
    capabilities = ("probe", "checkin", "claim", "balance", "reconcile", "lottery")

    def __init__(self, platform_key: str = "mock", credential: str | None = None, dry_run: bool = False):
        super().__init__(credential=credential, dry_run=dry_run)
        self.platform_key = platform_key
        meta = registry.get_platform(platform_key) or {}
        self.platform_name = meta.get("name", platform_key)
        self.state = self._parse()

    def _parse(self) -> dict:
        default = {
            "points": 100,
            "signin_points": 10,
            "fail": False,
            "no_session": False,
            "streak_days": 1,
            "expire_in_days": 30,
            "expire_points": 0,
        }
        if not self.credential:
            return default
        try:
            data = json.loads(self.credential)
            if isinstance(data, dict):
                default.update(data)
        except (ValueError, TypeError):
            pass
        return default

    def probe(self) -> AdapterResult:
        if self.state.get("no_session"):
            return AdapterResult(result="no_session", session_valid=False, message="登录态失效")
        return AdapterResult(result="ok", session_valid=True,
                             message=f"登录态正常（{self.platform_name}/Mock）",
                             detail={"channel": self.channel})

    def checkin(self) -> AdapterResult:
        if self.state.get("no_session"):
            return AdapterResult(result="no_session", session_valid=False, message="登录态失效，未签到")
        if self.state.get("fail"):
            return AdapterResult(result="failed", message="模拟签到失败")
        before = int(self.state.get("points", 100))
        gain = int(self.state.get("signin_points", 10)) if not self.dry_run else 0
        after = before + gain
        return AdapterResult(
            result="ok", points_before=before, points_after=after, gained_points=gain,
            streak_days=int(self.state.get("streak_days", 1)),
            message="签到成功" + ("（dry_run，未加分）" if self.dry_run else ""),
            detail={"succeeded": [self.platform_name], "failed": []},
        )

    def claim(self) -> AdapterResult:
        before = int(self.state.get("points", 100))
        gain = 5 if not self.dry_run else 0
        return AdapterResult(result="ok", points_before=before, points_after=before + gain,
                             gained_points=gain, message="领取任务奖励成功" + ("（dry_run）" if self.dry_run else ""))

    def balance(self) -> AdapterResult:
        pts = int(self.state.get("points", 100))
        return AdapterResult(result="ok", points_before=pts, points_after=pts,
                             gained_points=0, message="余额查询成功",
                             detail={
                                 "points": pts,
                                 "expire_at": str(config.today() + timedelta(days=int(self.state.get("expire_in_days", 30)))),
                                 "expire_points": int(self.state.get("expire_points", 0)),
                             })

    def reconcile(self) -> AdapterResult:
        return AdapterResult(result="already", message="巡检：今日已签到（Mock）")

    def lottery(self, lottery: dict | None = None) -> AdapterResult:
        import random
        prizes = (lottery or {}).get("prizes") or [
            {"name": "谢谢参与", "weight": 60},
            {"name": "+5 积分", "weight": 30},
            {"name": "+20 积分", "weight": 10},
        ]
        names = [p.get("name", "奖品") for p in prizes]
        weights = [float(p.get("weight", 1)) for p in prizes]
        won = random.choices(names, weights=weights, k=1)[0]
        import re
        m = re.search(r"(\d+)", won)
        gain = int(m.group(1)) if m else 0
        if self.dry_run:
            gain = 0
        before = int(self.state.get("points", 100))
        return AdapterResult(result="ok", points_before=before, points_after=before + gain,
                             gained_points=gain, message=f"抽奖结果：{won}",
                             detail={"prize": won})
