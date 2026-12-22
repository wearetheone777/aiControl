"""OfficeAce（OfficeClaw 桌面端）只读积分适配器：读本机 OfficeAce 本地服务的订阅积分接口。

2026-12-22 本机实测（真实登录态，经临时拉起的本地服务 https://127.0.0.1:3004）：
  登录态：~/.office-claw/session.cookie（"OC-DPAPI-1" + base64 的 DPAPI 密文 → {"value": oc_sid, "expires": ...}），
          本地服务请求带 Cookie: oc_sid=<sid>。
  GET /api/subscription/current →
      {planName, planId, tier, status, expiresAt, totalCredits, usedCredits, unlimitedCredits?,
       bonusSkus: [{activityId, activityName, points, currentValue, effectiveTime, expiredTime}], skus: [...]}
      余额 = totalCredits - usedCredits（unlimitedCredits=true 时记 0 并标注不限）；
      bonusSkus 每项是一笔赠送积分（points 总额、currentValue 已用、expiredTime 到期）→ 积分包与到期提醒。
  （/api/subscription/claim-bonus 是客户端自己触发的小时级自动领取，本适配器不代领、只读。）

局限：OfficeAce 的积分接口只挂在桌面端本地服务上（普通 HTTP 访问云端 api.office-claw.com 在本机 TLS 握手被拒），
所以客户端没开时 probe/balance 如实失败并提示先打开 OfficeAce 客户端。
"""
from __future__ import annotations

import re

import httpx

from .base import UNSUPPORTED, AdapterResult, BaseAdapter
from .credentials import CredentialError, load, pick
from .http import JsonClient

DEFAULT_BASE = "https://127.0.0.1:3004"
CURRENT_PATH = "/api/subscription/current"


def _num(value) -> float | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def _day_of(value) -> str:
    """ISO 时间串 → YYYY-MM-DD；认不出或 9999 年占位返回空串。"""
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", str(value or ""))
    if not match or int(match.group(1)) >= 9000:
        return ""
    return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"


def _expiry_groups(packages: list[dict]) -> list[dict]:
    groups: dict[str, float] = {}
    for p in packages:
        day, left = p.get("expire_at"), p.get("left") or 0
        if day and left > 0:
            groups[day] = groups.get(day, 0.0) + float(left)
    return [{"expire_at": d, "points": int(round(v))} for d, v in sorted(groups.items()) if int(round(v)) > 0]


class OfficeAceAdapter(BaseAdapter):
    platform_key = "officeace"
    platform_name = "OfficeAce"
    channel = "http"
    verified = True
    capabilities = ("probe", "balance")
    base_url = DEFAULT_BASE

    def __init__(self, credential: str | None = None, dry_run: bool = False, transport=None):
        super().__init__(credential, dry_run)
        self._transport = transport
        # 与其它 HTTP 适配器同构：self.http 是 JsonClient（生产里 transport 为 None）；
        # 本地服务是自签证书 https://127.0.0.1:3004，实际请求走 _get 里单独的 httpx 客户端。
        self.http = JsonClient(transport)
        self.allow_refresh = True
        self.cred: dict = {}
        self.credential_update: dict = {}
        self.sid = ""
        self.base = DEFAULT_BASE
        self.auth_file = ""

    def prepare(self) -> None:
        cred = load(self.credential)
        if self.credential_update:
            cred = {**cred, **self.credential_update}
        self.cred = cred
        raw = pick(self.cred, "cookie", "session", "oc_sid")
        if not raw or not str(raw).strip():
            raise CredentialError("缺少 oc_sid 会话（先从本机 OfficeAce 客户端导入登录态）")
        raw = str(raw).strip()
        match = re.search(r"(?:^|;\s*)oc_sid=([^;]+)", raw)
        self.sid = (match.group(1) if match else raw).strip()
        self.base = str(pick(self.cred, "base", "baseUrl") or self.base_url).rstrip("/")
        self.auth_file = pick(self.cred, "authFile")

    def _client(self) -> httpx.Client:
        transport = self._transport
        if transport is not None and not isinstance(transport, httpx.BaseTransport):
            transport = httpx.MockTransport(transport)
        return httpx.Client(transport=transport, timeout=15, verify=False, trust_env=False)

    def _get(self, path: str):
        """返回 (status, body dict | None, text, 连接错误或 None)。"""
        headers = {"Accept": "application/json", "Cookie": f"oc_sid={self.sid}",
                   "Referer": "https://127.0.0.1:3003/"}
        try:
            with self._client() as client:
                resp = client.get(self.base + path, headers=headers)
        except httpx.HTTPError as e:
            return 0, None, "", e
        try:
            body = resp.json()
        except ValueError:
            body = None
        return resp.status_code, body if isinstance(body, dict) else None, resp.text, None

    def _sync_from_client(self) -> bool:
        """桌面客户端换了会话：从 session.cookie 重读 oc_sid（只读文件，不刷新）。"""
        if not self.auth_file:
            return False
        try:
            from pathlib import Path
            from . import local
            fresh = local.read_officeace_session(Path(self.auth_file))
        except Exception:
            return False
        cookie = str(fresh.get("cookie") or "").strip()
        match = re.search(r"(?:^|;\s*)oc_sid=([^;]+)", cookie)
        sid = (match.group(1) if match else cookie).strip()
        if not sid or sid == self.sid:
            return False
        self.sid = sid
        self.cred = {**self.cred, "cookie": cookie}
        update = {"cookie": cookie, "authFile": self.auth_file}
        if fresh.get("expiresAt") is not None:
            update["expiresAt"] = fresh["expiresAt"]
        self.credential_update = update
        return True

    def _with_update(self, result: AdapterResult) -> AdapterResult:
        if self.credential_update:
            result.detail.setdefault("credential_update", dict(self.credential_update))
        return result

    def _call(self):
        status, body, text, err = self._get(CURRENT_PATH)
        if err is None and status in (401, 403) and self._sync_from_client():
            status, body, text, err = self._get(CURRENT_PATH)
        if err is not None:
            return None, AdapterResult(
                result="failed", code="service_down",
                message="OfficeAce 本地服务未运行（请先打开 OfficeAce 客户端再试；接口只挂在桌面端 127.0.0.1:3004）")
        if status in (401, 403):
            return None, AdapterResult(result="no_session", session_valid=False, code=str(status),
                                       message="OfficeAce 会话已失效，请打开 OfficeAce 客户端重新登录后再导入")
        if status != 200 or body is None:
            return None, AdapterResult(result="failed", code=str(status),
                                       message=f"OfficeAce 订阅接口失败（HTTP {status}：{(text or '')[:80]}）")
        return body, None

    def _summary(self, data: dict) -> dict:
        total = _num(data.get("totalCredits"))
        used = _num(data.get("usedCredits")) or 0.0
        unlimited = data.get("unlimitedCredits") is True
        remaining = None if unlimited else (max(0.0, total - used) if total is not None else None)
        packages: list[dict] = []
        for sku in data.get("bonusSkus") or []:
            if not isinstance(sku, dict):
                continue
            granted = _num(sku.get("points")) or 0.0
            consumed = _num(sku.get("currentValue")) or 0.0
            left = max(0.0, granted - consumed)
            packages.append({
                "total": round(granted, 3), "left": round(left, 3), "used": round(consumed, 3),
                "expire_at": _day_of(sku.get("expiredTime")), "start_at": _day_of(sku.get("effectiveTime")),
                "package_type": str(sku.get("activityName") or sku.get("activityId") or "赠送积分"),
                "source": "OfficeAce", "product": "", "unit": "积分",
                "status": "active" if left > 0 else "exhausted"})
        packages.sort(key=lambda p: (p["expire_at"] or "9999-12-31", p["start_at"] or ""))
        return {"total": total, "used": used, "remaining": remaining, "unlimited": unlimited,
                "plan": str(data.get("planName") or data.get("planId") or "").strip(),
                "tier": str(data.get("tier") or ""), "status": str(data.get("status") or ""),
                "expires_at": _day_of(data.get("expiresAt")), "packages": packages}

    def probe(self) -> AdapterResult:
        try:
            self.prepare()
        except CredentialError as e:
            return AdapterResult(result="failed", code="no_credential", message=str(e))
        data, failed = self._call()
        if failed:
            return self._with_update(failed)
        info = self._summary(data)
        plan = info["plan"]
        return self._with_update(AdapterResult(
            result="ok", message=f"登录态正常{('（' + plan + '）') if plan else ''}",
            detail={"plan": plan, "tier": info["tier"], "edition": "cn",
                    "status": info["status"], "expires_at": info["expires_at"]}))

    def balance(self) -> AdapterResult:
        try:
            self.prepare()
        except CredentialError as e:
            return AdapterResult(result="failed", code="no_credential", message=str(e))
        data, failed = self._call()
        if failed:
            return self._with_update(failed)
        info = self._summary(data)
        packages = info["packages"]
        remaining = info["remaining"]
        if remaining is None:
            remaining = sum(p["left"] for p in packages)
        points = int(round(remaining))
        exact = round(float(remaining), 2)
        expiries = _expiry_groups(packages)
        detail = {"points": points, "points_exact": exact, "total_points": info["total"],
                  "used_points": info["used"], "unit": "积分",
                  "is_subscribed": info["status"] == "active", "plan": info["plan"],
                  "expires_at": info["expires_at"], "packages": packages, "expiries": expiries}
        if info["unlimited"]:
            detail["unlimited"] = True
        if info["unlimited"]:
            message = f"余额查询成功：不限积分（{info['plan'] or 'OfficeAce'}）"
        else:
            message = f"余额查询成功：{exact:g} 积分" + (f"（{info['plan']}）" if info["plan"] else "")
        active = [p for p in packages if p["left"] > 0]
        if active:
            message += f"，{len(active)} 笔赠送积分未用完"
        return self._with_update(AdapterResult(result="ok", points_before=points, points_after=points,
                                               message=message, detail=detail))

    def checkin(self) -> AdapterResult:
        return AdapterResult(result=UNSUPPORTED, code="unsupported",
                             message="OfficeAce 没有每日签到，只有订阅积分（只读）")
