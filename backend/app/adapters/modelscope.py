"""ModelScope（魔搭，modelscope.cn）魔粒余额适配器（只读）。

接口事实来源：techysy/CreditDaddy 的 src/modelscopeClient.js（2026-12-20 读取；仓库当前许可 NOASSERTION、
1.8 之前为 MIT，只采用接口路径 / 字段名 / 判定规则这类事实，代码为独立实现）：
  GET https://modelscope.cn/openapi/v1/magicubes/balance                          魔粒余额：
      data.total_balance（官方「My Magicubes」口径），available_balance 兜底
  GET https://modelscope.cn/openapi/v1/magicubes/transactions?page=1&page_size=50  发放 / 消耗 / 过期记录
      （data 列表，或 data.records / list / items；每条 type=EARN·SPEND_CONFIRM·EXPIRE、
        expire_days、total_amount 或 amount、date 或 gmt_created）
  GET https://modelscope.cn/api/v1/users/login/info                                身份（大写信封 {Code,Message,Success,Data}）

凭据：{"cookie": "modelscope.cn 的 havana 登录会话 Cookie"}。
**没有签到接口**：魔粒随登录每日自动发放（参考实现查过前端 chunk，没有 claim / signIn 写接口），
所以 checkin() 如实返回 unsupported，不发任何写请求。
"""
from __future__ import annotations

import math
from datetime import timedelta

from .base import UNSUPPORTED, AdapterResult
from .credentials import CredentialError, pick
from .http import HttpAdapter

BASE = "https://modelscope.cn"
BALANCE_PATH = "/openapi/v1/magicubes/balance"
TRANSACTIONS_PATH = "/openapi/v1/magicubes/transactions"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/136.0.0.0 Safari/537.36")
_BALANCE_KEYS = ("total_balance", "totalBalance", "available_balance", "availableBalance",
                 "balance", "amount", "total", "magicube", "magicubes", "available")
_CHARGE_TYPES = ("EARN",)
_USAGE_TYPES = ("SPEND_CONFIRM", "SPEND", "EXPIRE")


def _num(value) -> float | None:
    """非负数字（保留两位小数）；布尔、空值、读不出来都返回 None。"""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 2) if math.isfinite(number) and number >= 0 else None


def balance_of(body) -> float | None:
    """从魔粒余额响应里取余额：data（没有就看 result，再没有看根）里的 total_balance 优先。"""
    if not isinstance(body, dict):
        return None
    data = body.get("data") if isinstance(body.get("data"), dict) else None
    result = body.get("result") if isinstance(body.get("result"), dict) else None
    for source in (data or result or {}, body):
        for key in _BALANCE_KEYS:
            value = source.get(key)
            if isinstance(value, dict):
                value = value.get("amount", value.get("total"))
            number = _num(value)
            if number is not None:
                return number
    return None


def records_of(body) -> list[dict]:
    """发放 / 消耗记录列表：data 本身是数组，或 data.records / list / items，或根上的同名字段。"""
    if not isinstance(body, dict):
        return []
    data = body.get("data")
    candidates = []
    if isinstance(data, list):
        candidates.append(data)
    elif isinstance(data, dict):
        candidates.extend(data.get(key) for key in ("records", "list", "items"))
    candidates.extend(body.get(key) for key in ("records", "list", "items"))
    for candidate in candidates:
        if isinstance(candidate, list):
            return [item for item in candidate if isinstance(item, dict)]
    return []


def _record_amount(record: dict) -> float | None:
    value = record.get("total_amount")
    return _num(record.get("amount") if value is None else value)


def _record_stamp(record: dict) -> str:
    return str(record.get("date") or record.get("gmt_created") or "").strip()


class ModelScopeAdapter(HttpAdapter):
    platform_key = "modelscope"
    platform_name = "ModelScope"
    capabilities = ("probe", "balance")

    def prepare(self) -> None:
        super().prepare()
        self.cookie = pick(self.cred, "cookie", "Cookie", "token", "session")
        if not self.cookie or not str(self.cookie).strip():
            raise CredentialError("缺少 cookie（modelscope.cn 的 havana 登录会话）")
        self.cookie = str(self.cookie).strip()

    def _headers(self) -> dict:
        return {"Accept": "application/json, text/plain, */*", "Cookie": self.cookie,
                "Referer": BASE + "/magicube/usage?tab=earn", "User-Agent": UA}

    def _balance_reply(self):
        return self.send("GET", BASE + BALANCE_PATH, self._headers())

    @staticmethod
    def _lost() -> AdapterResult:
        return AdapterResult(result="no_session", session_valid=False, code="401",
                             message="ModelScope 会话已失效（HTTP 401/403），请重新登录 modelscope.cn 后更新 Cookie")

    def _balance_from(self, reply) -> AdapterResult:
        if reply.status in (401, 403):
            lost = self._lost()
            lost.code = str(reply.status)
            return lost
        value = balance_of(reply.body) if reply.ok else None
        if value is None:
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"魔粒余额查询失败（HTTP {reply.status}：{reply.error()}）")
        points = int(round(value))
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message=f"余额查询成功，魔粒 {value:g}",
                             detail={"points": points, "points_exact": value})

    def _probe(self) -> AdapterResult:
        result = self._balance_from(self._balance_reply())
        if result.result == "ok":
            result.message = f"登录态正常，魔粒余额 {result.detail.get('points_exact', result.points_after):g}"
            result.points_before = 0
        return result

    def _balance(self) -> AdapterResult:
        return self._balance_from(self._balance_reply())

    def checkin(self) -> AdapterResult:
        """魔粒随登录每日自动发放，没有可领的签到接口：如实说，不伪造签到、不发写请求。"""
        return AdapterResult(result=UNSUPPORTED, code="unsupported",
                             message="ModelScope（魔搭）的魔粒随登录每日自动发放，没有可领的签到接口")

    def points_detail(self, days: int = 30, limit: int = 30) -> dict:
        """F04 / F110：真实余额 + 发放与消耗流水（transactions 接口），按日期窗口过滤、最新在前。"""
        def clamp(value, low, high, default):
            try:
                return max(low, min(int(value or default), high))
            except (TypeError, ValueError):
                return default

        days, limit = clamp(days, 1, 365, 30), clamp(limit, 1, 100, 30)
        from .. import config

        fetched = config.now().isoformat(timespec="seconds")
        missing = {"ok": False, "error": "", "items": [], "total_count": 0}
        out = {"ok": False, "supported": True, "days": days, "limit": limit, "fetched_at": fetched,
               "balance": None, "packages": [], "packages_supported": False, "active_package_count": 0,
               "expiries": [], "records_supported": False,
               "usage": dict(missing), "charge": dict(missing)}
        try:
            self.prepare()
        except CredentialError as e:
            return {**out, "error": f"凭据不可用：{e}"}
        reply = self._balance_reply()
        if reply.status in (401, 403):
            return {**out, "code": str(reply.status), "error": self._lost().message}
        value = balance_of(reply.body) if reply.ok else None
        if value is None:
            return {**out, "code": str(reply.status),
                    "error": f"魔粒余额查询失败（HTTP {reply.status}：{reply.error()}）"}
        points = int(round(value))
        out.update({"ok": True,
                    "balance": {"points": points, "points_exact": value, "total": None, "used": None,
                                "is_subscribed": False}})
        treply = self.send("GET", f"{BASE}{TRANSACTIONS_PATH}?page=1&page_size=50", self._headers())
        if treply.status in (401, 403):
            error = self._lost().message
            out["charge"] = {**missing, "error": error}
            out["usage"] = {**missing, "error": error}
            return out
        if not treply.ok:
            error = f"发放 / 消耗记录查询失败（HTTP {treply.status}：{treply.error()}）"
            out["charge"] = {**missing, "error": error}
            out["usage"] = {**missing, "error": error}
            return out
        cutoff = (config.today() - timedelta(days=days)).isoformat()
        charge, usage = [], []
        for record in records_of(treply.body):
            stamp = _record_stamp(record)
            if stamp and stamp[:10] < cutoff:
                continue
            amount = _record_amount(record)
            kind = str(record.get("type") or "").strip().upper()
            item = {"ts": stamp, "change": amount, "package_type": "", "source": "", "change_type": kind,
                    "expires_at": "", "package_id": ""}
            if kind in _CHARGE_TYPES:
                item["source"] = "魔粒发放"
                charge.append(item)
            elif kind in _USAGE_TYPES:
                item["change"] = None if amount is None else -amount
                item["source"] = "魔粒过期" if kind == "EXPIRE" else "魔粒消耗"
                usage.append(item)
        # 只按日期排（记录里 date 可能只有日期、gmt_created 带时分秒，字符串直接比会把带时间的排前面）
        charge.sort(key=lambda item: item["ts"][:10], reverse=True)
        usage.sort(key=lambda item: item["ts"][:10], reverse=True)
        out["records_supported"] = True
        out["charge"] = {"ok": True, "error": "", "items": charge[:limit], "total_count": len(charge)}
        out["usage"] = {"ok": True, "error": "", "items": usage[:limit], "total_count": len(usage)}
        return out
