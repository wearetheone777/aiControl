"""OfficeAce 适配器：云端订阅积分 / 每日签到（华为云 V11-HMAC）+ 本机桌面端只读回退。

云端（华为云 OAuth 临时凭据，与 CodeArts 同一 IAM 账号）：
  GET  https://officeace.cn-southwest-2.huaweicloud-agentarts.com/v1/subscription
       → {skus:[{sku_name, sku_code, quotas:[{sku_attr_code:"officeace_points", sku_value, current_value, expired_time}]}],
          bonus_skus:[{activity_name, points, current_value, expired_time, effective_time}]}
  POST .../v1/subscription/bonus/claim  每日签到（「每日签到有礼」+50）；2xx 且 bonus_skus 为空 = 今日已领
  签名：V11-HMAC-SHA256（派生密钥 + x-subscription-type: v2）；refresh_token 一次性轮换，续期走 STS DPoP。

本地（旧导入方式，仅只读）：~/.office-claw/session.cookie → oc_sid → https://127.0.0.1:3004/api/subscription/current，
需要 OfficeAce 客户端在运行；没有签到。保留以兼容既有只读账号。
"""
from __future__ import annotations

import json
import re
import time

import httpx

from .base import UNSUPPORTED, AdapterResult, BaseAdapter
from .credentials import CredentialError, load, pick
from .http import JsonClient, NetworkError
from . import huawei_oauth as ho
from . import magpie_bridge as bridge
from . import refresh_guard

DEFAULT_BASE = "https://127.0.0.1:3004"
CURRENT_PATH = "/api/subscription/current"
# 只有华为云 STS 临时凭据标识（security_token / 驼峰别名）或显式 mode=cloud 才判为云端；
# refresh_token / dpop 键并非云端专属，单独出现不能当作云端模式（F-02）。
_CLOUD_KEYS = ("security_token", "securityToken")


def _num(value) -> float | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def _network_failure(exc) -> tuple[str, str]:
    """把网络异常分成超时 / TLS / DNS / 连接被拒 / 连接失败 / 其它，便于 UI 显示可读原因。"""
    raw = str(exc)
    low = raw.lower()
    if "timeout" in low or "timed out" in low:
        return "timeout", f"OfficeAce 云端接口网络超时（{raw}）"
    if any(mark in low for mark in ("ssl", "tls", "certificate", "cert_verify", "handshake")):
        return "tls_error", f"OfficeAce 云端接口 TLS 握手或证书校验失败（{raw}）"
    if any(mark in low for mark in ("getaddrinfo", "name or service not known", "nodename nor servname",
                                    "no address associated", "dns", "[errno 11001]", "[errno 11002]", "enotfound")):
        return "dns_error", f"OfficeAce 云端接口 DNS 解析失败（{raw}）"
    if any(mark in low for mark in ("refused", "econnrefused", "[errno 10061]")):
        return "connect_refused", f"OfficeAce 云端接口连接被拒绝（{raw}）"
    if getattr(exc, "connect", False) or "connecterror" in low:
        # 通用连接失败沿用既有 code=network（既有调用方/测试按它判网络冷却），但消息保留连接失败细节
        return "network", f"OfficeAce 云端接口连接失败（{raw}）"
    return "network", f"OfficeAce 云端接口网络错误（{raw}）"


_LOCAL_KEYS = ("totalCredits", "usedCredits", "unlimitedCredits", "planName", "planId", "bonusSkus")


def _local_shape_error(data) -> str:
    if not isinstance(data, dict):
        return "响应不是 JSON 对象"
    if not any(key in data for key in _LOCAL_KEYS):
        return "响应缺少订阅字段（可能是错误页或接口变更）"
    if "bonusSkus" in data and data.get("bonusSkus") is not None and not isinstance(data.get("bonusSkus"), list):
        return f"bonusSkus 字段不是数组（实际为 {type(data.get('bonusSkus')).__name__}）"
    return ""


def _cloud_shape_error(data) -> str:
    if not isinstance(data, dict):
        return "响应不是 JSON 对象"
    if "skus" not in data and "bonus_skus" not in data:
        return "响应缺少 skus / bonus_skus 字段（可能是错误页或接口变更）"
    for key in ("skus", "bonus_skus"):
        value = data.get(key)
        if value is not None and not isinstance(value, list):
            return f"{key} 字段不是数组（实际为 {type(value).__name__}）"
    return ""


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
    capabilities = ("probe", "checkin", "balance")
    base_url = DEFAULT_BASE

    def __init__(self, credential: str | None = None, dry_run: bool = False, transport=None):
        super().__init__(credential, dry_run)
        self._transport = transport
        self.http = JsonClient(transport)
        self.allow_refresh = True
        self.cred: dict = {}
        self.credential_update: dict = {}
        self.mode = "local"
        self.sid = ""
        self.base = DEFAULT_BASE
        self.auth_file = ""
        self.ak = self.sk = self.security_token = ""
        self.refresh_token = ""
        self.code_verifier = ""
        self.dpop_jwk = None
        self.oauth_client = ho.OFFICEACE_CLIENT_ID
        self.project_id = ""
        self.magpie_key = ""
        self._refresh_done = False
        self._refresh_error = None
        self._synced = False

    # ---- 模式识别与准备
    @staticmethod
    def _is_cloud(cred: dict) -> bool:
        if not cred:
            return False
        if str(cred.get("mode") or "").strip().lower() == "cloud":
            return True
        return any(cred.get(k) for k in _CLOUD_KEYS)

    def prepare(self) -> None:
        cred = load(self.credential)
        if self.credential_update:
            cred = {**cred, **self.credential_update}
        self.cred = cred
        if self._is_cloud(cred):
            self.mode = "cloud"
            self._prepare_cloud()
            return
        self.mode = "local"
        raw = pick(self.cred, "cookie", "session", "oc_sid")
        if not raw or not str(raw).strip():
            raise CredentialError("缺少 oc_sid 会话（先从本机 OfficeAce 客户端导入登录态）")
        raw = str(raw).strip()
        match = re.search(r"(?:^|;\s*)oc_sid=([^;]+)", raw)
        self.sid = (match.group(1) if match else raw).strip()
        self.base = str(pick(self.cred, "base", "baseUrl") or self.base_url).rstrip("/")
        self.auth_file = pick(self.cred, "authFile")

    def _prepare_cloud(self) -> None:
        self._load_cloud_fields()
        self._refresh_key = refresh_guard.key_for(self.platform_key, getattr(self, "account_id", None),
                                                  self.credential)
        if not (self.ak and self.sk and self.security_token):
            raise CredentialError("缺少华为云临时凭据（ak / sk / security_token）")
        if not self._synced:
            self._synced = True
            self._sync_from_magpie()
        if not self._refresh_done and self.allow_refresh and self.refresh_token and ho.is_near_expiry(self.cred):
            self._refresh_token_now()

    def _load_cloud_fields(self) -> None:
        self.ak = pick(self.cred, "ak", "access_key_id", "access")
        self.sk = pick(self.cred, "sk", "secret_access_key", "secret")
        self.security_token = pick(self.cred, "security_token", "securityToken")
        self.refresh_token = pick(self.cred, "refresh_token", "refreshToken", "refresh")
        self.code_verifier = pick(self.cred, "code_verifier", "codeVerifier") or ""
        self.dpop_jwk = self.cred.get("dpop_private_key_jwk") or self.cred.get("dpopPrivateJwk")
        self.oauth_client = (pick(self.cred, "oauth_client", "oauthClient")
                             or ho.OFFICEACE_CLIENT_ID)
        self.project_id = pick(self.cred, "project_id", "projectId") or ""
        self.magpie_key = pick(self.cred, "magpie_key") or ""

    def _sync_from_magpie(self) -> None:
        fresh = bridge.adopt_from_magpie("officeace", self.cred)
        if not fresh:
            return
        self.cred = {**self.cred, **fresh}
        self.credential_update = {**self.credential_update, **fresh}
        self._load_cloud_fields()

    def _refresh_token_now(self, force: bool = False) -> bool:
        if not self.refresh_token:
            self._refresh_error = ho.RefreshError("凭据没有 refresh_token，只能重新登录", permanent=True)
            return False
        if self._refresh_done and not force:
            return True
        # 同一账号并发只刷新一次：refresh_token 一次性轮换，两个线程各刷一次会把对方刚换到的令牌作废
        # 只合并同一时刻的在途刷新（不启用 stale 复用：刷新失败后旧 refresh_token 仍须按服务端结果报错）
        outcome = refresh_guard.single_flight(self._refresh_key, self._refresh_remote)
        if not outcome.get("ok"):
            self._refresh_error = outcome.get("error")
            return False
        update = outcome.get("update") or {}
        self.cred = {**self.cred, **update}
        self.credential_update = {**self.credential_update, **update}
        self._refresh_done = True
        self._refresh_error = None
        self._load_cloud_fields()
        return True

    def _refresh_remote(self) -> dict:
        """真正向华为云 STS 换令牌；单飞保证同一账号只有一个线程执行这里。"""
        current = self.refresh_token
        try:
            new = ho.refresh_huawei_token(self.http, refresh_token=current,
                                          client_id=self.oauth_client, code_verifier=self.code_verifier,
                                          dpop_private_key_jwk=self.dpop_jwk)
        except ho.RefreshError as e:
            fresh = bridge.adopt_from_magpie("officeace", self.cred)
            if fresh and fresh.get("refresh_token") and fresh.get("refresh_token") != current:
                self.cred = {**self.cred, **fresh}
                self._load_cloud_fields()
                try:
                    new = ho.refresh_huawei_token(self.http, refresh_token=self.refresh_token,
                                                  client_id=self.oauth_client, code_verifier=self.code_verifier,
                                                  dpop_private_key_jwk=self.dpop_jwk)
                except ho.RefreshError as e2:
                    return {"ok": False, "error": e2}
            else:
                return {"ok": False, "error": e}
        update = {
            "ak": new.get("access_key_id") or self.ak,
            "sk": new.get("secret_access_key") or self.sk,
            "security_token": new.get("security_token") or self.security_token,
            "expires_at": new.get("expires_at") or self.cred.get("expires_at") or "",
            "refresh_token": new.get("refresh_token") or self.refresh_token,
            "code_verifier": self.code_verifier,
            "dpop_private_key_jwk": self.dpop_jwk,
            "oauth_client": self.oauth_client,
        }
        if self.magpie_key:
            update["magpie_key"] = self.magpie_key
        if self.magpie_key:
            try:
                bridge.mirror_to_magpie("officeace", {**self.cred, **update})
            except Exception:
                pass
        return {"ok": True, "update": update}

    # ---- 本地只读（保留旧行为）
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

    def _cloud_expired_failure(self) -> AdapterResult | None:
        """云端临时凭据已知过期且续期没成功：发请求前短路，别拿过期签名打平台。"""
        expires_at = self.cred.get("expires_at") or self.cred.get("expiresAt")
        expires = ho.parse_timestamp(expires_at)
        if expires is None or expires > time.time():
            return None
        return AdapterResult(result="no_session", session_valid=False, code="expired",
                             message=f"OfficeAce 华为云临时凭据已过期（expires_at={expires_at}），未发送请求；请重新登录/导入")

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
        bonus_skus = data.get("bonusSkus") if isinstance(data.get("bonusSkus"), list) else []
        for sku in bonus_skus:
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

    # ---- 云端（华为云订阅接口）
    def _cloud_headers(self, method: str, url: str, body: str = "") -> dict:
        return ho.sign_officeace_v11(self.ak, self.sk, self.security_token, method, url, body,
                                     project_id=self.project_id)

    def _cloud_request(self, method: str, path: str, body: str = ""):
        """签名请求；401/403 且凭据可续期时刷新一次（只对只读请求重发）。

        返回 (status, body|None, text, 网络失败或 None)；网络失败是 (code, 可读消息)。
        """
        url = ho.OFFICEACE_SUBSCRIPTION_BASE + path
        self._cloud_last_refreshed = False
        for attempt in range(2):
            headers = self._cloud_headers(method, url, body)
            try:
                reply = self.http.request(method, url, headers)
            except NetworkError as e:
                failure = _network_failure(e)
                return 0, None, failure[1], failure
            status = int(getattr(reply, "status", 0) or 0)
            text = getattr(reply, "text", "") or ""
            data = reply.body if isinstance(reply.body, (dict, list)) else None
            if status in (401, 403) and attempt == 0 and self.allow_refresh and self.refresh_token \
                    and not self._refresh_done and not ho.is_officeace_no_package(status, text):
                if self._refresh_token_now():
                    self._cloud_last_refreshed = True
                    if method.upper() in ("GET", "HEAD"):
                        continue
                    return status, data, text, None
            return status, data, text, None
        return status, data, text, None

    def _cloud_subscription(self):
        status, data, text, net_failure = self._cloud_request("GET", ho.OFFICEACE_SUBSCRIPTION_PATH)
        if status == 0:
            code, message = net_failure or ("network", "OfficeAce 云端订阅接口网络错误")
            return None, AdapterResult(result="cooldown", code=code, retry_after=300,
                                       message=f"{message}，稍后自动重试")
        if status in (401, 403):
            return None, AdapterResult(result="no_session", session_valid=False, code=str(status),
                                       message="OfficeAce 华为云临时凭据失效，请重新登录/导入")
        if status != 200 or not isinstance(data, dict):
            return None, AdapterResult(result="failed", code=str(status),
                                       message=f"OfficeAce 订阅接口失败（HTTP {status}：{(text or '')[:80]}）")
        shape_error = _cloud_shape_error(data)
        if shape_error:
            return None, AdapterResult(result="failed", code="bad_response",
                                       message=f"OfficeAce 订阅响应格式异常：{shape_error}")
        return data, None

    def _cloud_summary(self, data: dict) -> dict:
        packages: list[dict] = []
        total = used = remaining = 0.0
        plan = ""
        now = time.time()
        skus = data.get("skus") if isinstance(data.get("skus"), list) else []
        for sku in skus:
            if not isinstance(sku, dict):
                continue
            name = str(sku.get("sku_name") or "套餐")
            is_trial = str(sku.get("sku_code") or "").endswith(".trial")
            quotas = sku.get("quotas") if isinstance(sku.get("quotas"), list) else []
            for q in quotas:
                if not isinstance(q, dict) or q.get("sku_attr_code") != "officeace_points":
                    continue
                t = _num(q.get("sku_value")) or 0.0
                u = _num(q.get("current_value")) or 0.0
                if t <= 0:
                    continue
                exp_raw = "" if is_trial else q.get("expired_time")
                exp_ts = ho.parse_timestamp(exp_raw) if exp_raw else None
                expired = exp_ts is not None and exp_ts <= now
                consumed = min(t, max(0.0, u))
                left = max(0.0, t - consumed)
                if not plan:
                    plan = name
                if not expired:
                    total += t
                    used += consumed
                    remaining += left
                packages.append({
                    "total": round(t, 3), "left": round(left, 3), "used": round(consumed, 3),
                    "expire_at": _day_of(exp_raw), "start_at": "",
                    "package_type": name, "source": "OfficeAce", "product": "", "unit": "积分",
                    "status": "expired" if expired else ("active" if left > 0 else "exhausted")})
        bonus_skus = data.get("bonus_skus") if isinstance(data.get("bonus_skus"), list) else []
        for bonus in bonus_skus:
            if not isinstance(bonus, dict):
                continue
            points = _num(bonus.get("points")) or 0.0
            if points <= 0:
                continue
            exp_raw = bonus.get("expired_time")
            exp_ts = ho.parse_timestamp(exp_raw) if exp_raw else None
            expired = exp_ts is not None and exp_ts <= now
            consumed = min(points, max(0.0, _num(bonus.get("current_value")) or 0.0))
            left = max(0.0, points - consumed)
            if not expired:
                total += points
                used += consumed
                remaining += left
            packages.append({
                "total": round(points, 3), "left": round(left, 3), "used": round(consumed, 3),
                "expire_at": _day_of(exp_raw), "start_at": _day_of(bonus.get("effective_time")),
                "package_type": str(bonus.get("activity_name") or "活动奖励"),
                "source": "OfficeAce", "product": "", "unit": "积分",
                "status": "expired" if expired else ("active" if left > 0 else "exhausted")})
        packages.sort(key=lambda p: (p["expire_at"] or "9999-12-31", p["start_at"] or ""))
        return {"total": total, "used": used, "remaining": remaining, "unlimited": False,
                "plan": plan, "tier": "", "status": "active" if total > 0 else "",
                "expires_at": "", "packages": packages}

    # ---- 对外动作
    def probe(self) -> AdapterResult:
        try:
            self.prepare()
        except CredentialError as e:
            return AdapterResult(result="failed", code="no_credential", message=str(e))
        if self.mode == "cloud":
            expired = self._cloud_expired_failure()
            if expired:
                return self._with_update(expired)
            data, failed = self._cloud_subscription()
            if failed:
                return self._with_update(failed)
            info = self._cloud_summary(data)
            plan = info["plan"]
            return self._with_update(AdapterResult(
                result="ok", message=f"登录态正常{('（' + plan + '）') if plan else ''}",
                detail={"plan": plan, "tier": info["tier"], "edition": "cn",
                        "status": info["status"], "expires_at": info["expires_at"]}))
        data, failed = self._call()
        if failed:
            return self._with_update(failed)
        shape_error = _local_shape_error(data)
        if shape_error:
            return self._with_update(AdapterResult(result="failed", code="bad_response",
                                                   message=f"OfficeAce 订阅响应格式异常：{shape_error}"))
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
        if self.mode == "cloud":
            expired = self._cloud_expired_failure()
            if expired:
                return self._with_update(expired)
            data, failed = self._cloud_subscription()
            if failed:
                return self._with_update(failed)
            info = self._cloud_summary(data)
        else:
            data, failed = self._call()
            if failed:
                return self._with_update(failed)
            shape_error = _local_shape_error(data)
            if shape_error:
                return self._with_update(AdapterResult(result="failed", code="bad_response",
                                                       message=f"OfficeAce 订阅响应格式异常：{shape_error}"))
            info = self._summary(data)
        packages = info["packages"]
        remaining = info["remaining"]
        if remaining is None:
            remaining = sum(p["left"] for p in packages if p.get("status") != "expired")
        points = int(round(remaining))
        exact = round(float(remaining), 2)
        expiries = _expiry_groups([p for p in packages if p.get("status") != "expired"])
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
        active = [p for p in packages if p["left"] > 0 and p.get("status") != "expired"]
        if active:
            message += f"，{len(active)} 笔赠送积分未用完"
        return self._with_update(AdapterResult(result="ok", points_before=points, points_after=points,
                                               message=message, detail=detail))

    def checkin(self) -> AdapterResult:
        try:
            self.prepare()
        except CredentialError as e:
            return AdapterResult(result="failed", code="no_credential", message=str(e))
        if self.mode != "cloud":
            return AdapterResult(result=UNSUPPORTED, code="unsupported",
                                 message="OfficeAce 没有每日签到，只有订阅积分（只读）")
        if self.dry_run:
            return AdapterResult(result="dry_run", message="dry_run：今日 OfficeAce 签到未发起领取")
        expired = self._cloud_expired_failure()
        if expired:
            return self._with_update(expired)
        status, data, text, net_failure = self._cloud_request("POST", ho.OFFICEACE_BONUS_CLAIM_PATH)
        body_text = (text or "").strip()
        if status == 0:
            code, message = net_failure or ("network", "OfficeAce 云端签到接口网络错误")
            # 写请求已发出但响应丢失：平台侧可能已领取；重复领取返回空 bonus_skus → already，保留冷却复核
            return self._with_update(AdapterResult(
                result="cooldown", code=code, retry_after=300,
                message=f"{message}；结果未知，请到平台确认后再决定是否重试（稍后自动复核）",
                detail={"write_result": "unknown", "confirm_required": True}))
        if ho.is_officeace_no_package(status, body_text):
            return self._with_update(AdapterResult(
                result="inactive", code="no_package",
                message="未订购套餐：账号需先在 OfficeAce 客户端开通个人体验版后才能参加每日签到"))
        if status in (401, 403):
            if getattr(self, "_cloud_last_refreshed", False):
                return self._with_update(AdapterResult(
                    result="cooldown", code="auth_refreshed", retry_after=60,
                    message="OfficeAce 临时凭据已过期并已续期，但未自动重发签到请求（避免重复提交），稍后自动重试"))
            return self._with_update(AdapterResult(result="no_session", session_valid=False, code=str(status),
                                                   message="OfficeAce 华为云临时凭据失效，请重新登录/导入"))
        if status == 429:
            return self._with_update(AdapterResult(result="cooldown", code="429", retry_after=60,
                                                   message="OfficeAce 签到被限流（HTTP 429），稍后自动重试"))
        if status >= 500:
            return self._with_update(AdapterResult(
                result="cooldown", code=str(status), retry_after=300,
                message=f"OfficeAce 服务端错误（HTTP {status}）；结果未知，请到平台确认后再决定是否重试（稍后自动复核）",
                detail={"write_result": "unknown", "confirm_required": True}))
        if not (200 <= status < 300):
            return self._with_update(AdapterResult(
                result="failed", code=str(status),
                message=f"OfficeAce 签到失败（HTTP {status}：{body_text[:120] or '无响应内容'}）"))
        skus = None
        if body_text:
            try:
                parsed = json.loads(body_text)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict) and isinstance(parsed.get("bonus_skus"), list):
                skus = parsed["bonus_skus"]
        if skus is None:
            # 空响应 / 非 JSON / 缺少 bonus_skus 字段：无法判定是否领取成功，不当终态，交补跑复核
            out = AdapterResult(result="cooldown", code="unconfirmed", retry_after=120, writes=1,
                                message="OfficeAce 签到已提交但未拿到可确认的响应，稍后自动复核")
        else:
            items = []
            for s in skus:
                if not isinstance(s, dict):
                    continue
                name = str(s.get("activity_name") or "活动奖励")
                points = int(round(_num(s.get("points")) or 0.0))
                items.append((name, points))
            credit = sum(p for _, p in items)
            if not items:
                out = AdapterResult(result="already", writes=1, message="今日已无新增可领（今日已签到）")
            else:
                out = AdapterResult(result="ok", gained_points=credit, writes=1,
                                    message="；".join(f"{n} +{p}" for n, p in items))
        try:
            balance = self.balance()
            if balance.result == "ok":
                out.points_after = balance.points_after
                out.detail["points"] = balance.points_after
        except Exception:
            pass
        return self._with_update(out)

    def refresh(self) -> AdapterResult:
        try:
            self.prepare()
        except CredentialError as e:
            return AdapterResult(result="failed", code="no_credential", message=str(e))
        if self.mode != "cloud":
            return AdapterResult(result="no_entry", code="readonly",
                                 message="OfficeAce 本地只读账号没有续期能力；华为云 OAuth 凭据才可续期")
        if not self.allow_refresh:
            return AdapterResult(result="no_entry", code="refresh_managed_by_client",
                                 message="该账号当前由客户端管理，不在这里续期")
        if not self.refresh_token:
            return AdapterResult(result="no_entry", code="no_refresh_token",
                                 message="OfficeAce 凭据没有 refresh_token，只能重新登录")
        if not self._refresh_done:
            if not self._refresh_token_now(force=True):
                err = self._refresh_error
                permanent = bool(getattr(err, "permanent", False))
                return self._with_update(AdapterResult(
                    result="no_session" if permanent else "failed", session_valid=not permanent,
                    code="refresh_failed", message=f"OfficeAce 续期失败：{err}"))
        return self._with_update(AdapterResult(result="ok", message="续期成功，新临时凭据有效期至 " +
                                               str(self.cred.get("expires_at", "")),
                                               detail={"expires_at": self.cred.get("expires_at", "")}))
