"""CodeArts（华为云码道，国内站）签到与积分适配器。

链路来自 smart-open/TraeWorkAssistant（MIT，src-tauri/src/tasks/codearts_*.rs），
独立 Python 实现，签名复用 gateway/upstreams/codearts.py 的 SDK-HMAC-SHA256。

端点（全部用 AK/SK 签名；`/v1/ops/*` 必带小写 `agent-type: PromptCenter` 并参与签名）：
  GET  https://snap-access.cn-north-4.myhuaweicloud.com/v1/ops/delivery?channel=IDE   活动列表（四态预检）
  POST .../v1/ops/claim       {"campaignId": <id>, "channel": "IDE", "idempotentKey": "claim_<uid>_<ms>"}
  POST .../v1/ops/confirm     {"campaignId": <id>}   领取后确认（失败忽略）
  GET  .../snap-manager/v1/statistics/plugin          积分统计（metrics[]，裸对象不是 {code,data} 信封）

活动状态：ELIGIBLE 可领 / CLAIMED 已领待确认 / CONFIRMED、CONSUMED 已完；只处理每日签到
（type=USER_LOGIN 或 campaignId=1）或 claimable 且 ELIGIBLE 的活动；INVITE_USER / STUDENT_CERTIFIED 排除。
领取业务码：40001 = 今天已领；40401 / 4006 = 当前不在活动期。

凭据 JSON：{"ak": "...", "sk": "...", "security_token": "可省略（OAuth 临时凭据用）"}
非敏感余额字段：points=剩余总额（usageTotalPackageCredit 等的 remain），detail 里带 total / used / 到期日。
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid

from .base import AdapterResult, write_result_unknown
from .credentials import CredentialError, pick, timestamp
from .http import HttpAdapter, NetworkError, Reply
from . import huawei_oauth as ho
from . import magpie_bridge as bridge
from . import refresh_guard
from ..gateway.upstreams.codearts import HOST, sign_request

OPS_DELIVERY_PATH = "/v1/ops/delivery"
OPS_CLAIM_PATH = "/v1/ops/claim"
OPS_CONFIRM_PATH = "/v1/ops/confirm"
STATS_PLUGIN_PATH = "/snap-manager/v1/statistics/plugin"
OPS_HEADERS = [("agent-type", "PromptCenter")]
EXCLUDED_TYPES = {"INVITE_USER", "STUDENT_CERTIFIED"}

# 客户端指纹（对齐真实 CodeArts Agent 客户端；按账号稳定 id 派生，不随 AK 轮换漂移）
IDE_NAME = "CodeArts Agent"
IDE_VERSION = "1.109.5"
PLUGIN_NAME = "snap_vscode"
PLUGIN_VERSION = "26.11.200"


def _num(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _dig(obj, *keys):
    """在 body 和 data 两层里按顺序取第一个有值的字段。"""
    if not isinstance(obj, dict):
        return None
    data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
    for source in (data, obj):
        for key in keys:
            if key in source and source[key] is not None:
                return source[key]
    return None


def _type_of(c: dict) -> str:
    return str(_dig(c, "type", "campaignType") or "").upper()


def _campaign_id(c: dict):
    return _dig(c, "campaignId", "campaign_id", "id")


def _is_daily(c: dict) -> bool:
    if _type_of(c) == "USER_LOGIN":
        return True
    return _num(_campaign_id(c)) == 1


def _is_claimable(c: dict) -> bool:
    value = _dig(c, "claimable")
    if isinstance(value, bool):
        return value
    num = _num(value)
    return num is not None and num > 0


def _extract_campaigns(body) -> list[dict]:
    if isinstance(body, list):
        return [c for c in body if isinstance(c, dict)]
    if not isinstance(body, dict):
        return []
    data = body.get("data") if body.get("data") is not None else body
    if isinstance(data, list):
        return [c for c in data if isinstance(c, dict)]
    if isinstance(data, dict):
        for key in ("list", "campaigns", "items", "records"):
            arr = data.get(key)
            if isinstance(arr, list):
                return [c for c in arr if isinstance(c, dict)]
    return []


def _envelope_code(body) -> int | None:
    """业务码。body 里没有 code 字段时返回 None ——「没有业务码」和「业务码=0」不是一回事：
    平台用 error_code / error_msg 报错时就是这种形状，当成 0 会把失败读成成功。"""
    if not isinstance(body, dict):
        return None
    num = _num(body.get("code"))
    return int(num) if num is not None else None


def _envelope_message(body) -> str:
    if not isinstance(body, dict):
        return ""
    return str(body.get("message") or body.get("msg") or body.get("error_msg") or "").strip()


def _error_code(body) -> str:
    """平台另一种报错形状：{"error_code": ..., "error_msg": ...}（没有 code 字段）。"""
    if not isinstance(body, dict):
        return ""
    return str(body.get("error_code") or "").strip()


# 领取回执里代表「积分已到账」的���态。平台只在这几种状态下才算真领到。
CREDITED_STATUSES = {"CLAIMED", "CONFIRMED", "CONSUMED"}


def _claim_receipt(body) -> tuple[bool, str]:
    """领取回执 → (是否已到账, 说明)。只有平台回执里的 status 是已到账态才算真领到；
    光有 HTTP 200 或 code=0 不算数（2026-12-25 假成功就是这么来的）。"""
    if not isinstance(body, dict):
        return False, "领取回执格式无法识别"
    code = _envelope_code(body)
    message = _envelope_message(body)
    if code == 40001:
        return False, "今日已领取（平台返回 40001）"
    if code is not None and code != 0:
        return False, message or f"领取被平台拒绝（code={code}）"
    error_code = _error_code(body)
    if error_code:
        return False, message or f"领取被平台拒绝（{error_code}）"
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    status = str(_dig(data, "status") or body.get("status") or "").upper()
    if status in CREDITED_STATUSES:
        return True, status
    return False, message or "平台未回执到账状态，不能算签到成功"


def _idempotent_key(uid: str, stamp_ms: int, campaign: str = "") -> str:
    """领取幂等键：按「账号 + 日期 + 活动」稳定派生（口径 S5）。

    IAM uid 里带冒号（iam::xxx:user:yyy），直接拼进 idempotentKey 会被平台判参数非法
    （HTTP 400 / PROMPTCENTER.00000001）；改用摘要。活动必须进种子：漏了它，同一天两个
    不同活动会派生出同一个键，平台按 idempotentKey 去重时第二个领取被当成重复请求。
    同一活动 + 同一天 + 同一账号的结果稳定，跨轮补跑 / 401 后重放都复用同一个键。
    """
    seed = hashlib.sha1(f"{uid}|{stamp_ms}|{campaign}".encode("utf-8")).hexdigest()[:16]
    return f"claim_{seed}"


def _parse_end_date(value) -> str:
    """到期日统一成 YYYY-MM-DD；解析不了返回空串。"""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        num = float(value)
        if num <= 0:
            return ""
        seconds = num / 1000 if num > 1e11 else num
        try:
            return time.strftime("%Y-%m-%d", time.gmtime(seconds))
        except (OverflowError, OSError, ValueError):
            return ""
    text = str(value).strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return ""


def parse_stats(body) -> dict:
    """积分统计响应 → {remain, total, used, end_date}；结构认不出时 return 空值。"""
    root = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else body
    raw_metrics: list = []
    if isinstance(body, list):
        raw_metrics = [m for m in body if isinstance(m, dict)]
    elif isinstance(root, dict):
        for key in ("metrics", "list", "items", "records"):
            arr = root.get(key)
            if isinstance(arr, list):
                raw_metrics = [m for m in arr if isinstance(m, dict)]
                break
    elif isinstance(root, list):
        raw_metrics = [m for m in root if isinstance(m, dict)]
    # 展平 {key/name, value} 形态的 KV 指标项，兼容两种响应写法
    flat = list(raw_metrics)
    for item in raw_metrics:
        key = item.get("key") or item.get("name") or item.get("metric") or item.get("metricKey")
        if isinstance(key, str) and "value" in item:
            extra = {key: item.get("value")}
            for k in ("end_date", "endDate"):
                if k in item:
                    extra[k] = item[k]
            flat.append(extra)

    def named(*names):
        for m in raw_metrics:
            if isinstance(m.get("name"), str) and m["name"] in names:
                return m
        return None

    def metric(*keys):
        for m in flat:
            for k in keys:
                if k in m:
                    n = _num(m[k])
                    if n is not None:
                        return n
        return None

    total_item = named("usageTotalPackageCredit", "totalCredit", "total_credit", "total")
    pkg_amount = _num(total_item.get("package_credit_amount")) if total_item else None
    pkg_used = _num(total_item.get("package_credit_used")) if total_item else None
    pkg_remain = _num(total_item.get("package_credit_remain")) if total_item else None
    # 口径（2026-12-25 真机核对）：平台给两套数——
    #   package_credit_amount / package_credit_used 是「套餐额度」这一层，签到后会被重置并加赠；
    #   package_credit_remain 是平台算好的真实剩余（当天的签到积分就体现在这里）；
    #   package_credit_expiring_amount 是其中快到期的部分（当日签到得的 50 分次日过期）。
    # 读数优先取平台给的 remain，不要拿 amount - used 反推。
    total = pkg_amount if pkg_amount is not None else metric("usageTotalPackageCredit", "totalCredit", "total_credit", "total")
    used = pkg_used if pkg_used is not None else metric("usageTotalPackageCreditUsed", "usedCredit", "used_credit")
    remain_direct = pkg_remain
    if remain_direct is None:
        remain_direct = metric("usageTotalPackageCreditRemain", "usageTotalPackageCreditRemaining",
                               "remainCredit", "remainingCredit", "remaining_credit", "remain", "remaining")
    if remain_direct is not None:
        remain = remain_direct
    elif total is not None and used is not None:
        remain = max(0.0, total - used)
    elif total is not None:
        remain = max(0.0, total)
    else:
        remain = None
    expiring = 0.0
    if total_item:
        expiring = _num(total_item.get("package_credit_expiring_amount")) or 0.0
    if not expiring:
        expiring = metric("package_credit_expiring_amount") or 0.0
    end_date = ""
    for source in (body, root):
        if isinstance(source, dict):
            for key in ("end_date", "endDate", "expireAt", "expire_at"):
                end_date = _parse_end_date(source.get(key))
                if end_date:
                    break
        if end_date:
            break
    if not end_date:
        for m in flat:
            for key in ("end_date", "endDate", "expireAt", "expire_at"):
                end_date = _parse_end_date(m.get(key))
                if end_date:
                    break
            if end_date:
                break
    return {"remain": remain, "total": total, "used": used, "expiring": expiring, "end_date": end_date}


class CodeArtsAdapter(HttpAdapter):
    platform_key = "codearts"
    platform_name = "CodeArts"
    capabilities = ("probe", "checkin", "balance")

    def prepare(self) -> None:
        super().prepare()
        self._load_fields()
        self._refresh_key = refresh_guard.key_for(self.platform_key, getattr(self, "account_id", None),
                                                  self.credential)
        if not (self.ak and self.sk):
            raise CredentialError("缺少 ak / sk（华为云长期密钥或 OAuth 临时凭据）")
        # 账号稳定标识：优先凭据里指定的 uid，否则用 AK 前缀；只用于派生客户端指纹，不参与签名
        self.account_seed = pick(self.cred, "uid", "userId", "account_id") or self.ak
        if not hasattr(self, "_writes"):
            self._writes = 0
            self._requests = 0
        if not hasattr(self, "_refresh_done"):
            self._refresh_done = False
            self._refresh_error = None
            self._synced = False
        if not self._synced:
            self._synced = True
            self._sync_from_magpie()
        if not self._refresh_done and self.allow_refresh and self.refresh_token and ho.is_near_expiry(self.cred):
            self._refresh_token_now()

    def _load_fields(self) -> None:
        self.ak = pick(self.cred, "ak", "access_key_id", "accessKeyId", "accessKey")
        self.sk = pick(self.cred, "sk", "secret_access_key", "secretAccessKey", "secretKey")
        self.security_token = pick(self.cred, "security_token", "securityToken", "x_security_token")
        self.refresh_token = pick(self.cred, "refresh_token", "refreshToken", "refresh")
        self.code_verifier = pick(self.cred, "code_verifier", "codeVerifier") or ""
        self.dpop_jwk = self.cred.get("dpop_private_key_jwk") or self.cred.get("dpopPrivateJwk")
        self.oauth_client = pick(self.cred, "oauth_client", "oauthClient") or ho.CODEARTS_CLIENT_ID
        self.magpie_key = pick(self.cred, "magpie_key") or ""

    def _sync_from_magpie(self) -> None:
        """magpie 路由先续过期时采用它的新令牌（一次性 refresh_token 不能两边各存一份）。"""
        fresh = bridge.adopt_from_magpie("codearts", self.cred)
        if not fresh:
            return
        self.cred = {**self.cred, **fresh}
        self.credential_update = {**self.credential_update, **fresh}
        self._load_fields()

    def _refresh_token_now(self, force: bool = False) -> bool:
        """用一次性 refresh_token 换新 STS 临时凭据；成功后挂 credential_update 并回写 magpie。

        同一账号并发只刷新一次：refresh_token 一次性轮换，各刷一次会把对方刚换到的令牌作废。
        """
        if not self.refresh_token:
            self._refresh_error = ho.RefreshError("凭据没有 refresh_token，只能重新登录", permanent=True)
            return False
        if self._refresh_done and not force:
            return True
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
        self._load_fields()
        return True

    def _refresh_remote(self) -> dict:
        """真正向华为云 STS 换令牌；单飞保证同一账号只有一个线程执行这里。"""
        current = self.refresh_token
        try:
            new = ho.refresh_huawei_token(self.http, refresh_token=current,
                                          client_id=self.oauth_client, code_verifier=self.code_verifier,
                                          dpop_private_key_jwk=self.dpop_jwk)
        except ho.RefreshError as e:
            # magpie 可能刚好也续期并写了新令牌：再读一次文件，变了就换用它的重试一次
            fresh = bridge.adopt_from_magpie("codearts", self.cred)
            if fresh and fresh.get("refresh_token") and fresh.get("refresh_token") != current:
                self.cred = {**self.cred, **fresh}
                self._load_fields()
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
                bridge.mirror_to_magpie("codearts", {**self.cred, **update})
            except Exception:
                pass
        return {"ok": True, "update": update}

    def _request_signed(self, method: str, path: str, query: str = "", body: dict | None = None) -> Reply:
        """签名请求；鉴权失败且还能续期时换新令牌重试一次（STS 临时凭据约 1 小时过期）。"""
        reply = self._signed(method, path, query, body)
        if (self._auth_failed(reply) and self.allow_refresh and self.refresh_token
                and not self._refresh_done):
            if self._refresh_token_now():
                reply = self._signed(method, path, query, body)
        return reply

    # ---- 签名请求
    def _signed(self, method: str, path: str, query: str = "", body: dict | None = None) -> Reply:
        url = f"https://{HOST}{path}" + (f"?{query}" if query else "")
        payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8") if body is not None else b""
        headers = sign_request(self.ak, self.sk, method, url, payload, extra=OPS_HEADERS,
                               security_token=self.security_token)
        # 客户端指纹头（真实客户端同款；数量与 UA 按账号派生）
        seed = __import__("hashlib").sha256(self.account_seed.encode("utf-8")).hexdigest()[:8]
        headers.update({
            "user-agent": (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           f"(KHTML, like Gecko) {IDE_NAME}/{IDE_VERSION} Chrome/126.0.6478.234 "
                           f"Electron/31.7.7 Safari/537.36 device/{seed}"),
            "ide-name": IDE_NAME, "ide-version": IDE_VERSION,
            "plugin-name": PLUGIN_NAME, "plugin-version": PLUGIN_VERSION,
            "x-snap-traceid": uuid.uuid4().hex,
        })
        self._requests += 1
        if body is not None:
            return self.http.request(method, url, headers, json_body=body)
        return self.http.request(method, url, headers)

    @staticmethod
    def _auth_failed(reply: Reply) -> bool:
        if reply.status in (401, 403):
            return True
        text = reply.text or ""
        return "APIG.0301" in text or "APIG.0303" in text or "InvalidAccessKeyId" in text

    def _fail(self, reply: Reply, label: str, writes: int = 0) -> AdapterResult:
        if self._auth_failed(reply):
            return AdapterResult(result="no_session", session_valid=False, code="401", writes=writes,
                                 message=f"AK/SK 鉴权失败（HTTP {reply.status}，请检查密钥或重新登录）")
        if reply.status == 429:
            return AdapterResult(result="cooldown", code="429", retry_after=60, writes=writes,
                                 message=f"{label}被限流（HTTP 429），稍后自动重试")
        if reply.status >= 500:
            return AdapterResult(result="cooldown", code=str(reply.status), retry_after=300, writes=writes,
                                 message=f"{label}服务端错误（HTTP {reply.status}），稍后自动重试")
        code = _envelope_code(reply.dict if isinstance(reply.dict, dict) else None)
        msg = _envelope_message(reply.dict if isinstance(reply.dict, dict) else None)
        return AdapterResult(result="failed", code=str(code or reply.status), writes=writes,
                             message=f"{label}失败（{msg or ('HTTP ' + str(reply.status))}）")

    def _with_balance(self, result: AdapterResult, detail_keys: tuple[str, ...] = ()) -> AdapterResult:
        """余额补查一次；detail_keys 里的字段（总额 / 已用 / 到期日）一并挂到结论上。拿不到不影响结论。"""
        try:
            balance = self._balance()
        except NetworkError:
            return result
        if balance.result == "ok":
            result.points_after = balance.points_after
            result.detail["points"] = balance.points_after
            for key in detail_keys:
                if key in balance.detail:
                    result.detail[key] = balance.detail[key]
        return result

    # ---- 余额
    def _fetch_stats(self) -> tuple[dict | None, AdapterResult | None]:
        reply = self._request_signed("GET", STATS_PLUGIN_PATH)
        if reply.status != 200:
            return None, self._fail(reply, "积分统计查询")
        stats = parse_stats(reply.dict if reply.dict is not None else None)
        if stats["remain"] is None and stats["total"] is None:
            return None, AdapterResult(result="failed", code="stats_shape",
                                       message="积分统计结构未识别（接口可能已变更）")
        return stats, None

    def _balance(self) -> AdapterResult:
        stats, failed = self._fetch_stats()
        if failed:
            return failed
        remain = int(round(stats["remain"] or 0))
        detail = {"points": remain, "total": int(round(stats["total"] or 0)),
                  "used": int(round(stats["used"] or 0)) if stats["used"] is not None else 0,
                  "expiring": int(round(stats.get("expiring") or 0))}
        if stats["end_date"]:
            detail["expire_at"] = stats["end_date"]
        return AdapterResult(result="ok", points_before=remain, points_after=remain,
                             message="余额查询成功", detail=detail)

    # ---- 探测 / 签到
    def _delivery(self) -> tuple[list[dict] | None, AdapterResult | None]:
        reply = self._request_signed("GET", OPS_DELIVERY_PATH, "channel=IDE")
        if reply.status != 200:
            return None, self._fail(reply, "活动列表查询")
        body = reply.dict
        code = _envelope_code(body)
        if code is not None and code != 0:
            return None, AdapterResult(result="failed", code=str(code),
                                       message=f"活动列表业务错误（code={code}）：{_envelope_message(body)}")
        campaigns = _extract_campaigns(body)
        if not campaigns:
            return [], None
        return campaigns, None

    @staticmethod
    def _today_state(campaigns: list[dict]) -> str:
        """从活动列表推出今天的状态：eligible / claimed / done / none。"""
        states = []
        for c in campaigns:
            if _type_of(c) in EXCLUDED_TYPES:
                continue
            daily = _is_daily(c)
            status = str(_dig(c, "status") or "").upper()
            if not daily and not (_is_claimable(c) and status == "ELIGIBLE"):
                continue
            states.append(status)
        if not states:
            return "none"
        if "ELIGIBLE" in states:
            return "eligible"
        if "CLAIMED" in states:
            return "claimed"
        if any(s in ("CONFIRMED", "CONSUMED") for s in states):
            return "done"
        return "none"

    def _probe(self) -> AdapterResult:
        campaigns, failed = self._delivery()
        if failed:
            return failed
        state = self._today_state(campaigns or [])
        if state == "none":
            # 活动列表为空 / 没有可参与的每日活动：接口是通的，只是当前不在活动期
            return AdapterResult(result="inactive", code="no_campaign",
                                 message="当前没有可参与的签到活动（活动列表为空或不在活动期）")
        checked = state in ("claimed", "done")
        out = AdapterResult(result="ok", message=f"登录态正常，今日{'已' if checked else '未'}签到",
                            detail={"today_checked_in": checked})
        return self._with_balance(out, detail_keys=("total", "used", "expire_at", "expiring"))

    def _confirm(self, campaign_id) -> None:
        """claim 成功或 CLAIMED 态后补一次确认：失败忽略，不影响领取结论。"""
        try:
            self._signed("POST", OPS_CONFIRM_PATH, body={"campaignId": campaign_id})
        except Exception:
            pass

    def _checkin(self) -> AdapterResult:
        campaigns, failed = self._delivery()
        if failed:
            return failed
        if not campaigns:
            return AdapterResult(result="inactive", code="no_campaign", message="当前不在活动期（活动列表为空）")
        uid = pick(self.cred, "uid", "userId") or "acct"
        did_success = False
        did_already = False
        reward = 0.0
        last_fail: AdapterResult | None = None
        for c in campaigns:
            if _type_of(c) in EXCLUDED_TYPES:
                continue
            cid = _campaign_id(c)
            status = str(_dig(c, "status") or "").upper()
            daily = _is_daily(c)
            if not daily and not (_is_claimable(c) and status == "ELIGIBLE"):
                continue
            if status == "ELIGIBLE":
                if self.dry_run:
                    return AdapterResult(result="dry_run", message="dry_run：今日有可领活动，未发起领取")
                # 幂等键按「账号 + 当天 + 活动」稳定：同一请求 401 刷新重试、跨轮重放都复用同一个 key，
                # 平台凭它去重（不能把毫秒时间戳拼进去，否则每次自动补跑都变成新请求）
                body = {"campaignId": cid, "channel": "IDE",
                        "idempotentKey": _idempotent_key(uid, int(time.strftime("%Y%m%d")), cid)}
                try:
                    reply = self._request_signed("POST", OPS_CLAIM_PATH, body=body)
                except NetworkError as e:
                    return write_result_unknown("CodeArts 领取", writes=self._writes + 1,
                                                detail={"network_error": str(e)[:120], "campaign": cid,
                                                        "idempotent_key": body["idempotentKey"]})
                if self._auth_failed(reply):
                    return AdapterResult(result="no_session", session_valid=False, code="401", writes=self._writes + 1,
                                         message=f"AK/SK 鉴权失败（claim HTTP {reply.status}）")
                if reply.status == 429:
                    last_fail = AdapterResult(result="cooldown", code="429", retry_after=60,
                                              message="上游限流（claim HTTP 429），稍后自动重试")
                    continue
                if reply.status >= 500:
                    return write_result_unknown("CodeArts 领取", writes=self._writes + 1,
                                                detail={"http_status": reply.status, "campaign": cid,
                                                        "idempotent_key": body["idempotentKey"]},
                                                reason=f"HTTP {reply.status}")
                self._writes += 1
                code = _envelope_code(reply.dict)
                if reply.status >= 400:
                    # 平台明确拒了（4xx）：这是失败，不能按「没报错」算成功
                    msg = _envelope_message(reply.dict) or (reply.text or "")[:120] or f"HTTP {reply.status}"
                    err_code = _error_code(reply.dict) or str(reply.status)
                    last_fail = AdapterResult(result="failed", code=str(err_code),
                                              message=f"领取失败：{msg}")
                    continue
                credited, receipt_note = _claim_receipt(reply.dict)
                if not credited:
                    if code == 40001:
                        did_already = True
                    elif code in (40401, 4006):
                        continue        # 当前不在活动期：跳过这一项
                    else:
                        last_fail = AdapterResult(result="failed",
                                                  code=str(_error_code(reply.dict) or code or ""),
                                                  message=f"领取未到账：{receipt_note}")
                    continue
                did_success = True
                # 积分取平台回执里的真实数额（data.totalAmount），没有才回退到活动项上写的 benefitAmount
                data = reply.dict.get("data") if isinstance(reply.dict.get("data"), dict) else {}
                r = _num(_dig(data, "totalAmount", "total_amount", "benefitAmount",
                              "benefit_amount", "reward"))
                if r is None:
                    r = _num(_dig(c, "benefitAmount", "benefit_amount", "reward"))
                reward += r or 0.0
                self._confirm(cid)
            elif status == "CLAIMED":
                did_already = True
                self._confirm(cid)
            elif status in ("CONFIRMED", "CONSUMED"):
                did_already = True
            elif not status:
                continue
            else:
                last_fail = AdapterResult(result="failed", code=status,
                                          message=f"活动状态未识别（status={status}, campaignId={cid}）")
        if did_success:
            out = AdapterResult(result="ok", gained_points=int(round(reward)), writes=self._writes,
                                message=f"签到成功 +{int(round(reward))} 积分" if reward else "签到成功")
            return self._with_balance(out, detail_keys=("total", "used", "expire_at", "expiring"))
        if last_fail is not None:
            last_fail.writes = self._writes
            return last_fail
        if did_already:
            out = AdapterResult(result="already", writes=self._writes, message="今日已领取/已确认，无需重复操作")
            return self._with_balance(out, detail_keys=("total", "used", "expire_at", "expiring"))
        return AdapterResult(result="inactive", code="no_campaign", message="当前不在活动期（无可领活动）")

    def _refresh_manual(self) -> AdapterResult:
        """手动续期：换新的 STS 临时凭据并回写 magpie；长期 AK/SK 没有 refresh_token 时如实说明。"""
        if not self.refresh_token:
            return AdapterResult(result="no_entry", code="no_refresh_token",
                                 message="CodeArts 的 AK/SK 长期有效，无需续期；OAuth 临时凭据请在账号管理里重新登录")
        if self._refresh_done:
            return AdapterResult(result="ok", message="续期成功（本次运行已换过新令牌）",
                                 detail={"expires_at": self.cred.get("expires_at", "")})
        self._refresh_done = False
        if not self._refresh_token_now(force=True):
            err = self._refresh_error
            permanent = bool(getattr(err, "permanent", False))
            return AdapterResult(result="no_session" if permanent else "failed",
                                 session_valid=not permanent, code="refresh_failed",
                                 message=f"CodeArts 续期失败：{err}")
        return AdapterResult(result="ok", message="续期成功，新临时凭据有效期至 " +
                             str(self.cred.get("expires_at", "")),
                             detail={"expires_at": self.cred.get("expires_at", "")})
