"""Trae（国内版）每日签到适配器。

链路与判定来自 L0NE-6/Trae-AutoCheckin、ChenLun-dev/Trae-Checkin、qilimixingkong/trae-checkin、
smart-open/TraeWorkAssistant（均为 MIT）：
POST 查状态 → 未签才 POST 领取 → 用同一个设备号回查确认。领取接口对"今日已签"的账号
同样返回 code=0，所以只认回查结果。
设备号只用凭据里带来的那一个（一个设备号一天只能签一个账号，第二个账号会得到 9095）。
浏览器登录时若用户填的本机真机码已被另一个 Trae 账号占用，由 login_service 用 sibling_device_id
同源衍生一个独立设备号并配一套独立设备密钥（做法参考 xiaoyinge/trae-signin-gui，无许可证，仅借鉴设计）。

凭据 JSON：{"token": "<accessToken>", "device_id": "<设备号>", "refresh_token": "可选",
            "device_private_key": "可选", "device_public_key": "可选", "machine_id": "可选"}
续期走新版 POST /trae/api/v3/oauth/ExchangeToken：用设备私钥签 DeviceProof（凭据里带的优先，
没有就按 device_id 从本机 Trae 客户端 storage.json 的 iCubeAuthInfo://icube-dc:<id> 读），
没有设备私钥时退回旧 api.trae.com.cn/cloudide 端点。refreshToken 已失效（20101）只能重新
登录（浏览器登录）或从客户端重新导入；status 的 4014 / enable=false 是鉴权失败，不是未开放签到。
"""
from __future__ import annotations

import base64
import platform
import re
import secrets
import time
from collections import namedtuple
from datetime import datetime
from zoneinfo import ZoneInfo

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from .. import config
from . import entries, refresh_guard
from .base import AdapterResult, write_result_unknown
from .credentials import CredentialError, expiry_detail, jwt_exp, jwt_uid, pick
from .http import HttpAdapter, NetworkError

HOST = "https://api.trae.cn"
STATUS_PATH = "/trae/api/v2/ug/checkin_credits/status"
CLAIM_PATH = "/trae/api/v2/ug/checkin_credits/claim"
ENTITLE_PATH = "/trae/api/v2/pay/user_current_entitlement_list"
OAUTH_HOST = "https://api.trae.com.cn"
EXCHANGE_PATH = "/cloudide/api/v3/trae/oauth/ExchangeToken"
CLIENT_ID = "en1oxy7wnw8j9n"      # SOLO 谱系的客户端号：浏览器登录拿到的 refreshToken 属于这一支
CLIENT_ID_TRAE = "ono9krqynydwx5"  # Trae CN 桌面端（IDE 线）客户端号：新版 v3 续期优先试它
PLATFORM_CODE_IDE = "IDE_PC"
PLATFORM_CODE_SOLO = "SOLO_PC"
SOLO_APP_VERSION = "0.1.43"
PROOF_PATH = "/trae/api/v3/oauth/ExchangeToken"   # 新版续期端点（必须带 DeviceProof）
APP_VERSION = "1.107.1"
ALREADY_CODE = 9004        # 本账号今日已签
DEVICE_USED_CODE = 9095    # 本设备今日已为别的账号签过
RATE_LIMIT_CODE = 9074     # 参与人太多，服务端按时间窗口限流
AUTH_FAIL_CODES = (1001, 1002, 4014, 401, 403)   # 4014：令牌被服务端判成未认证（客户端轮换 / 过期）
RATE_HTTP_CODES = (429, 500, 502, 503, 504)
COOLDOWN_SECONDS = 55 * 60
_STATUS_RETRY_AFTER = 300
_Status = namedtuple("_Status", "checked_in credits enable code http")


class TokenRejected(Exception):
    """服务端拒绝了 refreshToken（已失效、被轮换掉，或不属于这一支客户端）。"""


def _norm_pem(value: str) -> str:
    value = (value or "").strip()
    return value.replace("\\n", "\n") if "\\n" in value and "\n" not in value else value


_DEVICE_ID = re.compile(r"^\d{12,20}$")


def is_device_id(value) -> bool:
    """官方客户端设备号（Aha 号）形态：12~20 位纯数字，15/16 位都见过（社区实测）。"""
    return bool(_DEVICE_ID.match(str(value or "").strip()))


def sibling_device_id(base: str, taken=()) -> str:
    """同源衍生的另一位设备号：前缀不动、末 4 位递增，跳过已占用与 base 本身。

    一个真机码一天只能签一个账号，另一个账号用同一个号会得到 9095（该设备今天已为别的账号签过）。
    社区 trae-signin-gui 的做法是给多账号各分配一位同源号，而不是随机号（随机号会被拒成 9074）。
    返回空串 = base 不合法或 10000 个候选都被占用。
    """
    base = str(base or "").strip()
    if not is_device_id(base):
        return ""
    used = {str(x).strip() for x in taken} | {base}
    head, start = base[:-4], int(base[-4:])
    for step in range(1, 10000):
        cand = f"{head}{(start + step) % 10000:04d}"
        if is_device_id(cand) and cand not in used:
            return cand
    return ""


def new_device_keypair() -> dict:
    """给账号单独生成一套设备密钥（ECDSA P-256 PEM）：新版 v3 ExchangeToken 签 DeviceProof 用。

    设备号被同源衍生后本机客户端里没有它的密钥，配套生成一对随账号保存，续期时才有据可签。
    """
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode("ascii")
    public = key.public_key().public_bytes(serialization.Encoding.PEM,
                                           serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    return {"device_private_key": private, "device_public_key": public}


def _device_proof(private_key_pem: str, path: str, client_id: str, refresh_token: str,
                  public_key_pem: str, device_id: str, machine_id: str,
                  platform_code: str, client_version: str) -> tuple[dict, dict]:
    """新版 v3 ExchangeToken 的设备证明：ECDSA P-256 / SHA-256 签 canonical 文本。

    参考 L0NE-6/Trae-AutoCheckin、qilimixingkong/trae-checkin（均 MIT）：签名原文是
    POST\n<path>\n<ClientID>\n<RefreshToken>\n<ts>\n<nonce>，缺 DeviceProof 会被拒成 20405。
    """
    key = serialization.load_pem_private_key(_norm_pem(private_key_pem).encode("utf-8"), password=None)
    timestamp = int(time.time())
    nonce = secrets.token_hex(16)
    canonical = "\n".join(["POST", path, client_id, refresh_token, str(timestamp), nonce])
    signature = base64.b64encode(key.sign(canonical.encode("utf-8"), ec.ECDSA(hashes.SHA256()))).decode("ascii")
    proof = {"Signature": signature, "Timestamp": timestamp, "Nonce": nonce}
    info = {
        "DeviceID": device_id, "MachineID": machine_id, "PlatformCode": platform_code,
        "DeviceType": "PC", "DeviceName": platform.node() or "PC", "DeviceModel": "",
        "ClientVersion": client_version, "DevicePublicKey": _norm_pem(public_key_pem),
        "DeviceBrand": "", "DeviceCPU": "", "OSInfo": platform.system() or "Windows",
        "OSVersion": platform.release() or "",
    }
    return proof, info


def _exchange_values(reply) -> tuple[str, str]:
    """从 ExchangeToken 响应里取 (accessToken, refreshToken)；大写 Result 或小写信封都认。"""
    result = reply.dict.get("Result") if isinstance(reply.dict.get("Result"), dict) else {}
    if not result and isinstance(reply.dict.get("data"), dict):
        result = reply.dict["data"]
    token = result.get("Token") or result.get("AccessToken") or reply.dig("Token") or reply.dig("AccessToken")
    refresh = result.get("RefreshToken") or reply.dig("RefreshToken") or ""
    return (token if isinstance(token, str) else ""), (refresh if isinstance(refresh, str) else "")


def _exchange_error(reply) -> tuple[str, str]:
    meta = reply.dict.get("ResponseMetadata")
    error = meta.get("Error") if isinstance(meta, dict) else None
    error = error if isinstance(error, dict) else {}
    code = str(error.get("Code") or reply.dict.get("code") or "")
    data = error.get("Data") if isinstance(error.get("Data"), dict) else {}
    message = (error.get("Message") or data.get("__Message.error") or reply.dict.get("message") or reply.error(100))
    return code, str(message).strip()


def exchange_token(client, refresh_token: str, uid: str = "", device: dict | None = None,
                   host: str = HOST) -> dict:
    """用 refreshToken 换 accessToken。Trae 会同时轮换 refreshToken，返回的新 refresh 必须回写。

    新版协议（2026-12 起）：POST <host>/trae/api/v3/oauth/ExchangeToken，必须带 DeviceProof
    （设备私钥 ECDSA 签名）+ DeviceInfo，否则被拒成 20405；没有设备私钥时退回旧版
    api.trae.com.cn/cloudide 端点（服务端仍可能要求设备证明，此时把两边的错误都带回来）。
    """
    rejected = ""
    device = device or {}
    private, public = device.get("private_key"), device.get("public_key")
    device_id = str(device.get("device_id") or "")
    machine_id = str(device.get("machine_id") or "")
    if private and public and device_id:
        combos = ((CLIENT_ID_TRAE, PLATFORM_CODE_IDE, APP_VERSION),
                  (CLIENT_ID, PLATFORM_CODE_IDE, APP_VERSION),
                  (CLIENT_ID, PLATFORM_CODE_SOLO, SOLO_APP_VERSION))
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": f"Trae/{APP_VERSION}", "x-cloudide-token": "", "x-device-id": device_id}
        for client_id, platform_code, app_version in combos:
            proof, info = _device_proof(private, PROOF_PATH, client_id, refresh_token, public,
                                        device_id, machine_id, platform_code, app_version)
            body = {"ClientID": client_id, "ClientSecret": "", "RefreshToken": refresh_token,
                    "DeviceInfo": info, "DeviceProof": proof, "IDEVersion": app_version}
            reply = client.post(host + PROOF_PATH, headers, body)
            token, fresh = _exchange_values(reply)
            if reply.ok and token:
                return {"token": token, "refresh_token": fresh or refresh_token}
            code, message = _exchange_error(reply)
            rejected = f"code={code} {message}".strip()
            # 10101 客户端不匹配 / 20403 设备不匹配：换下一组「钥匙 × 产品线」再试；其余码直接停
            if code not in ("10101", "20403"):
                break
    reply = client.post(OAUTH_HOST + EXCHANGE_PATH,
                        {"Content-Type": "application/json", "Accept": "application/json",
                         "User-Agent": f"Trae/{APP_VERSION}"},
                        {"ClientID": CLIENT_ID, "RefreshToken": refresh_token,
                         "ClientSecret": "-", "UserID": uid or ""})
    token, fresh = _exchange_values(reply)
    if reply.ok and token:
        return {"token": token, "refresh_token": fresh or refresh_token}
    code, message = _exchange_error(reply)
    detail = f"code={code} {message}".strip()
    if rejected and rejected != detail:
        detail = f"{detail}；设备证明续期：{rejected}"
    raise TokenRejected(detail)


def _int(value) -> int:
    """平台把布尔也当整数回传（True 会被记成 1 分），这里一律排除。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(round(value))


def _biz_code(body) -> int:
    """业务码：认数字零值（0 / 0.0）与字符串 "0" / "00"；false、空串、小数码、非整数都按 -1（失败）。"""
    if not isinstance(body, dict) or "code" not in body:
        return -1
    raw = body.get("code")
    if isinstance(raw, bool) or raw is None:
        return -1
    if isinstance(raw, (int, float)):
        if raw != raw or raw in (float("inf"), float("-inf")):
            return -1
        if isinstance(raw, float) and not raw.is_integer():
            return -1
        return int(raw)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return -1
        try:
            return int(text)
        except ValueError:
            return -1
    return -1


def _flag(value):
    """严格布尔解析：True/False、0/1、"true"/"false"/"1"/"0"；其它（含缺失、列表）返回 None。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value == 1:
            return True
        if value == 0:
            return False
        return None
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1"):
            return True
        if text in ("false", "0"):
            return False
    return None


def _reward(payload: dict) -> int:
    """本次签到的积分数：credits 优先，否则 extra_credits；两者不相加。"""
    credits = _int(payload.get("credits"))
    return credits or _int(payload.get("extra_credits"))


def _claim_reward(reply) -> int:
    """领取接口返回的本次奖励：真实响应是 credits（也兼容 points / reward 等字段名）。"""
    for key in ("points", "credits", "reward", "reward_credits", "claim_credits", "checkin_credits", "extra_credits"):
        amount = _int(reply.dig(key))
        if amount > 0:
            return amount
    return 0


def _day(value) -> str:
    """秒级时间戳 → YYYY-MM-DD（按配置时区，和「今天」一个口径）；0 或解析不了返回空串。"""
    num = _int(value)
    if num <= 0:
        return ""
    try:
        return datetime.fromtimestamp(num, ZoneInfo(config.TIMEZONE)).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def _packages(reply) -> list[dict]:
    """F31 补：user_entitlement_pack_list → 统一积分包形状（和百度搭子同一套渲染字段）。

    2026-12-20 真实返回每个包：entitlement_base_info.quota.credits_limit（额度）、usage.credits_amount（已用）、
    expire_time（到期秒级时间戳）、entitlement_base_info.start_time、group_name / display_desc（例：每日签到 / 签到奖励）、
    group_type、status、is_hide。没有 credits_limit 的权益（「免费」这类功能权益）不是积分包，跳过（和 _balance_points 同口径）。
    """
    packs = reply.dig("user_entitlement_pack_list")
    if not isinstance(packs, list):
        return []
    out = []
    for pack in packs:
        if not isinstance(pack, dict):
            continue
        info = pack.get("entitlement_base_info") if isinstance(pack.get("entitlement_base_info"), dict) else {}
        quota = info.get("quota") if isinstance(info.get("quota"), dict) else {}
        limit = _int(quota.get("credits_limit"))
        if limit <= 0:
            continue
        usage = pack.get("usage") if isinstance(pack.get("usage"), dict) else {}
        used = usage.get("credits_amount")
        used = float(used) if isinstance(used, (int, float)) and not isinstance(used, bool) else 0.0
        left = max(limit - used, 0.0)
        out.append({
            "total": float(limit), "used": round(used, 2), "left": round(left, 2),
            "expire_at": _day(pack.get("expire_time") or info.get("end_time")),
            "start_at": _day(info.get("start_time")),
            "package_type": str(pack.get("group_name") or pack.get("display_desc") or ""),
            "product": str(pack.get("display_desc") or ""),
            "source": "",
            "status": "active" if left > 0 else "exhausted",
        })
    out.sort(key=lambda p: (p["expire_at"] or "9999-12-31", -(p["left"] or 0)))
    return out


def _expiry_groups(packages: list[dict]) -> list[dict]:
    """把未用完的积分包按到期日合并（point_expiries 需要整数分）；和百度搭子同一口径。"""
    groups: dict[str, float] = {}
    for p in packages:
        day, left = p.get("expire_at"), p.get("left") or 0
        if day and left > 0:
            groups[day] = groups.get(day, 0.0) + float(left)
    return [{"expire_at": day, "points": int(round(points))} for day, points in sorted(groups.items())
            if int(round(points)) > 0]


def _balance_points(reply) -> int | None:
    """可用余额 = usage_summary.total_amount − consumed_amount；没有 usage_summary 时按积分包求和。"""
    root = reply.dig("usage_summary")
    if isinstance(root, dict):
        total, used = _int(root.get("total_amount")), _int(root.get("consumed_amount"))
        if total > 0:
            return max(total - used, 0)
    packs = reply.dig("user_entitlement_pack_list")
    if isinstance(packs, list):
        total, found = 0, False
        for pack in packs:
            if not isinstance(pack, dict):
                continue
            info = pack.get("entitlement_base_info") or {}
            quota = info.get("quota") if isinstance(info, dict) else None
            limit = _int(quota.get("credits_limit")) if isinstance(quota, dict) else 0
            used = _int((pack.get("usage") or {}).get("credits_amount")) if isinstance(pack.get("usage"), dict) else 0
            if limit > 0:
                found = True
                total += max(limit - used, 0)
        if found:
            return total
    return None


class TraeAdapter(HttpAdapter):
    platform_key = "trae"
    platform_name = "Trae CN"
    capabilities = ("probe", "checkin", "balance")

    def prepare(self) -> None:
        super().prepare()
        self.token = pick(self.cred, "token", "accessToken", "access_token")
        self.device_id = pick(self.cred, "device_id", "deviceId", "realDeviceId")
        self.refresh_token = pick(self.cred, "refresh_token", "refreshToken")
        self.device_private_key = pick(self.cred, "device_private_key", "deviceKeyPem", "devicePrivateKey")
        self.device_public_key = pick(self.cred, "device_public_key", "devicePublicKey", "devicePubPem")
        self.machine_id = pick(self.cred, "machine_id", "machineId", "machineID")
        self.uid = pick(self.cred, "uid", "userId") or jwt_uid(self.token)
        if not self.token:
            raise CredentialError("缺少 token（accessToken）")
        self.expires_at = jwt_exp(self.token)
        # 国际版没有签到活动，接口也不同；这里只如实返回，不发请求
        self.intl = pick(self.cred, "edition").lower() == "intl"
        edition = "intl" if self.intl else "cn"
        builtin = entries.entries_for("trae", edition)
        self.entry_platform = "trae"
        self.entry_edition = edition
        self.host = (pick(self.cred, "host") or (builtin[0] if builtin else HOST)).rstrip("/")
        self.entry_bases = tuple(dict.fromkeys([self.host, *builtin]))
        self._refresh_rejected = False
        self._refresh_key = refresh_guard.key_for(self.platform_key, getattr(self, "account_id", None),
                                                  self.credential)

    def _headers(self) -> dict:
        # 与桌面端 _applyUgDeviceHeaders 对齐：缺设备头会被服务端拒成 9074
        headers = {
            "Authorization": f"Cloud-IDE-JWT {self.token}", "X-User-Region": "CN",
            "User-Agent": f"Trae/{APP_VERSION}", "Content-Type": "application/json",
            "x-app-version": APP_VERSION,
            "x-device-type": platform.system() or "Windows",
            "x-os-version": platform.version() or "10.0.19045",
        }
        if self.device_id:
            headers["x-device-id"] = self.device_id
        return headers

    def _status(self) -> _Status:
        """请求体固定为空 JSON；查询不通、响应不是 JSON 对象或 checked_in 类型异常时 checked_in 为 None。"""
        reply = self.send("POST", self.host + STATUS_PATH, self._headers(), {})
        body = reply.dict if reply.ok else {}
        code = _biz_code(reply.dict)
        if not reply.ok:
            return _Status(None, 0, None, code, reply.status)
        checked = _flag(body.get("checked_in")) if "checked_in" in body else None
        enable = _flag(body.get("enable")) if "enable" in body else None
        return _Status(checked, _reward(body), enable, code, reply.status)

    def _device_material(self) -> dict | None:
        """续期签名材料：凭据里带的设备私钥对优先；旧凭据没有时按 device_id 从本机客户端找。"""
        if not (self.device_private_key and self.device_public_key) and self.device_id and not self.intl:
            from . import local
            found = local.trae_device_keys(self.device_id)
            if found:
                self.device_private_key = str(found.get("device_private_key") or "").strip()
                self.device_public_key = str(found.get("device_public_key") or "").strip()
                self.machine_id = str(found.get("machine_id") or "").strip() or self.machine_id
        if not (self.device_id and self.device_private_key and self.device_public_key):
            return None
        return {"device_id": self.device_id, "private_key": self.device_private_key,
                "public_key": self.device_public_key, "machine_id": self.machine_id}

    def _refresh(self) -> bool:
        """鉴权失败时用 refreshToken 续期一次；新凭据通过 credential_update 带回 runner。

        走新版 v3 端点，带设备私钥签的 DeviceProof；客户端正在登录这个账号时不做续期：
        Trae 的 refreshToken 是轮换链，两边同时续期会互相作废。同一账号并发 401 走进程内单飞。
        """
        if not self.allow_refresh or not self.refresh_token or self._refresh_rejected:
            return False
        outcome = refresh_guard.single_flight(self._refresh_key, self._refresh_remote, stale=self.refresh_token)
        if not outcome.get("ok"):
            if outcome.get("rejected"):
                self._refresh_rejected = True
            return False
        self.token, self.refresh_token = outcome["token"], outcome["refresh_token"]
        self.expires_at = jwt_exp(self.token)
        for key in ("device_private_key", "device_public_key", "machine_id"):
            if key in outcome["update"]:
                setattr(self, key, outcome["update"][key])
        self.credential_update = dict(outcome["update"])
        return True

    def _refresh_remote(self) -> dict:
        material = self._device_material()
        try:
            self._requests += 1
            tokens = exchange_token(self.http, self.refresh_token, self.uid, device=material, host=self.host)
        except TokenRejected:
            return {"ok": False, "rejected": True}
        update = {"token": tokens["token"], "refresh_token": tokens["refresh_token"]}
        if material:
            update.update({"device_private_key": self.device_private_key,
                           "device_public_key": self.device_public_key})
            if self.machine_id:
                update["machine_id"] = self.machine_id
        return {"ok": True, "token": tokens["token"], "refresh_token": tokens["refresh_token"],
                "update": update}

    def _sync_from_client(self) -> bool:
        """本机 Trae 客户端当前登录的就是这个账号时，用它更新过的令牌同步一次（只读文件，不联网）。

        客户端会自己轮换 accessToken / refreshToken，库里留的旧令牌会被服务端判成未认证（code 4014）。
        uid（JWT data.id）不一致的客户端登录态不碰：不同账号不能互相顶替。
        """
        if self.intl or not self.uid:
            return False
        from . import local
        for path in local.trae_storage_files():
            try:
                fresh = local.read_trae(path)
            except local.LocalImportError:
                continue
            if fresh.get("edition") != "cn":
                continue
            token = str(fresh.get("token") or "").strip()
            if not token or token == self.token or jwt_uid(token) != self.uid:
                continue
            new_did = str(fresh.get("device_id") or "").strip()
            self.token = token
            self.refresh_token = fresh.get("refresh_token") or self.refresh_token
            if new_did:
                self.device_id = new_did
            self.expires_at = jwt_exp(token)
            update = {"token": self.token, "refresh_token": self.refresh_token}
            if new_did:
                update["device_id"] = new_did
            for key in ("device_private_key", "device_public_key", "machine_id"):
                value = str(fresh.get(key) or "").strip()
                if value:
                    setattr(self, key, value)
                    update[key] = value
            self.credential_update = update
            return True
        return False

    def _ensure_live_token(self) -> AdapterResult | None:
        """accessToken 已知过期时先同步客户端 / 续期；仍不可用就短路，不发任何业务请求。"""
        if not self.expires_at or self.expires_at > time.time():
            return None
        if self._sync_from_client() or self._refresh():
            if not self.expires_at or self.expires_at > time.time():
                return None
        hint = "；自动续期被拒绝" if self._refresh_rejected else ""
        return AdapterResult(result="no_session", session_valid=False, code="expired",
                             message=f"Trae accessToken 已过期（expires_at={int(self.expires_at)}），未发送请求{hint}；"
                                     "请用浏览器登录或从本机客户端重新导入")

    def _live_status(self) -> _Status:
        status = self._status()
        if self._auth_failed(status):
            # 先用本机客户端当前的令牌同步（不消耗轮换链），不行再用 refreshToken 续期
            if self._sync_from_client() or self._refresh():
                status = self._status()
        return status

    @staticmethod
    def _auth_failed(status: _Status) -> bool:
        return status.code in AUTH_FAIL_CODES or status.http in (401, 403)

    def _no_session(self, code="") -> AdapterResult:
        hint = "；自动续期被拒绝" if self._refresh_rejected else ""
        return AdapterResult(result="no_session", session_valid=False, code=str(code or ""),
                             message=f"登录态失效或 token 无效{hint}，请在 Trae 客户端重新登录后更新凭据，或用浏览器登录")

    INT_POSTURE = "Trae 国际版没有每日签到活动，余额接口也未实装（国际站接口路径与国内版不同，已停止向国内路径发请求）；账号只保留记录"

    def _probe(self) -> AdapterResult:
        if self.intl:
            # 国际版（host *.trae.ai / edition=intl）不套用国内站接口：探测也不发请求，如实说明
            return AdapterResult(result="unsupported", code="intl", message=self.INT_POSTURE)
        failed = self._ensure_live_token()
        if failed:
            return failed
        status = self._live_status()
        if self._auth_failed(status):
            return self._no_session(status.code or status.http)
        detail = {**expiry_detail(self.expires_at)}
        if status.checked_in is None:
            return AdapterResult(result="failed", code=str(status.code or status.http),
                                 message=f"状态查询未成功（HTTP {status.http}），稍后自动重试",
                                 retry_after=_STATUS_RETRY_AFTER)
        if status.code not in (0, None):
            # HTTP 200 但业务码非 0（限流 / 未签发等）：不能当"登录态正常、今日未签到"
            return AdapterResult(result="failed", code=str(status.code),
                                 message=f"状态接口返回 code={status.code}，稍后自动重试",
                                 retry_after=_STATUS_RETRY_AFTER)
        detail.update(today_checked_in=status.checked_in, today_credits=status.credits,
                      checkin_enabled=status.enable)
        return AdapterResult(result="ok", message=f"登录态正常，今日{'已' if status.checked_in else '未'}签到", detail=detail)

    def _checkin(self) -> AdapterResult:
        if self.intl:
            return AdapterResult(result="inactive", code="intl", message="Trae 国际版没有每日签到活动")
        failed = self._ensure_live_token()
        if failed:
            return failed
        before = self._live_status()
        if self._auth_failed(before):
            return self._no_session(before.code or before.http)
        # 状态查询本身不通（HTTP 异常 / 非 JSON / checked_in 类型异常）：先不发领取，等下一轮
        if before.checked_in is None:
            return AdapterResult(result="cooldown", code=str(before.code or before.http),
                                 retry_after=_STATUS_RETRY_AFTER,
                                 message=f"状态查询未成功（HTTP {before.http}），本轮不发起领取，稍后自动重试")
        if before.checked_in:
            return self._with_balance(AdapterResult(result="already", message="今日已签到", detail={"today_credits": before.credits}))
        # 业务码不是 0 时 enable 不可信（此前把 4014 未认证误判成「未开放签到」）：如实报失败
        if before.code not in (0, None):
            return AdapterResult(result="failed", code=str(before.code),
                                 message=f"状态接口返回 code={before.code}，本轮不发起领取，稍后自动重试")
        # 服务端明确 enable=false 且鉴权正常：这个账号没有开放签到，再请求只是白烧限流额度
        if before.enable is False:
            return AdapterResult(result="inactive", message="该账号未开放签到（enable=false）")

        if self.dry_run:
            return AdapterResult(result="dry_run", message="dry_run：今日未签到，未发起领取")

        try:
            reply = self.send("POST", self.host + CLAIM_PATH, self._headers(), {})
        except NetworkError as e:
            return write_result_unknown("Trae 领取", writes=1, detail={"network_error": str(e)[:120]})
        if reply.status >= 500:
            return write_result_unknown("Trae 领取", writes=1, detail={"http_status": reply.status},
                                        reason=f"HTTP {reply.status}")
        code = _biz_code(reply.dict)
        if reply.status in (401, 403) or code in AUTH_FAIL_CODES:
            if self._refresh():
                # 写请求已经发出：只续期并带回新凭据，不自动重发领取（避免重复领取）
                return AdapterResult(result="cooldown", code="auth_refreshed", retry_after=120,
                                     message="领取请求被鉴权拒绝，已续期凭据但未自动重发领取请求（避免重复领取），稍后自动复核")
            return self._no_session(code if code in AUTH_FAIL_CODES else reply.status)
        if code == 0:
            # claim 的 code=0 可能是假成功：当日已签过的账号对任何设备号都回 0。
            # 真领到以同一个设备号回查 checked_in 是否翻转为准。
            after = self._status()
            if after.checked_in is True:
                gained = _claim_reward(reply) or before.credits
                result = AdapterResult(result="ok", gained_points=gained, code="0",
                                       message="签到成功（已回查确认）", detail={"today_credits": gained})
                return self._with_balance(result)
            return AdapterResult(result="cooldown", code="0", retry_after=COOLDOWN_SECONDS,
                                 message="领取接口返回成功，但回查未确认到账，稍后自动重试")
        if code == ALREADY_CODE:
            return self._with_balance(AdapterResult(result="already", code=str(code), message="今日已签到"))
        if code == DEVICE_USED_CODE:
            return AdapterResult(result="device_rejected", code=str(code),
                                 message="该设备号今天已为另一个账号签到；每个设备号每天只能签一个账号")
        if code == RATE_LIMIT_CODE or reply.status in RATE_HTTP_CODES:
            return AdapterResult(result="cooldown", code=str(code), retry_after=COOLDOWN_SECONDS,
                                 message="参与用户太多（9074），本轮未签成，稍后自动重试")
        if code in AUTH_FAIL_CODES or reply.status in (401, 403):
            return self._no_session(code if code in AUTH_FAIL_CODES else reply.status)
        return AdapterResult(result="failed", code=str(code), message=f"签到失败：code={code} {reply.error(120)}")

    def _balance(self) -> AdapterResult:
        if self.intl:
            # 国内站的余额路径在 growsg-normal.trae.ai 上回 404（#31 实测）：国际版不发请求，给出明确说明
            return AdapterResult(result="unsupported", code="intl", message=self.INT_POSTURE)
        failed = self._ensure_live_token()
        if failed:
            return failed
        reply = self.send("POST", self.host + ENTITLE_PATH, self._headers(), {"require_usage": True})
        points = _balance_points(reply) if reply.ok else None
        if points is None:
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"余额查询失败（HTTP {reply.status}）")
        detail = {"points": points}
        summary = reply.dig("usage_summary")
        if isinstance(summary, dict):
            total, used = _int(summary.get("total_amount")), _int(summary.get("consumed_amount"))
            if total > 0:
                detail.update(total_points=total, used_points=used)
        packages = _packages(reply)
        if packages:
            detail["packages"] = packages
        detail["expiries"] = _expiry_groups(packages)
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message="余额查询成功", detail=detail)

    def _refresh_manual(self) -> AdapterResult:
        if not self.refresh_token:
            return AdapterResult(result="failed", code="no_refresh_token",
                                 message="凭据里没有 refresh_token，无法续期；请用浏览器登录或从本机客户端重新导入")
        if self._refresh():
            return AdapterResult(result="ok", code="0", message="accessToken 已续期，新凭据已写回账号")
        if self._refresh_rejected:
            return AdapterResult(result="no_session", session_valid=False, code="refresh_rejected",
                                 message="服务端拒绝了 refreshToken，请用浏览器登录重新获取")
        return AdapterResult(result="failed", message="续期失败：服务端异常或网络不通，稍后可再试")
