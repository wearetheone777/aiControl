"""智谱清言（chatglm.cn）每日登录积分适配器。

链路来自 BorisSun0424-boop/zaoba（MIT，src/adapters/zhipu.js）。签到不是按钮，而是页面加载时前端自动调用的接口，
所以纯接口就能签到，不需要浏览器：
  POST /chatglm/member-api/member/daily_login_score   领取；回 status=10001 表示今天已领（幂等）
  GET  /chatglm/member-api/member/member_info          当前积分（left_score 是 1/100 精度）
请求要带本地算出来的签名头 X-Sign = md5("{ts}-{nonce}-{APP_SECRET}")，并且同时带 Authorization: Bearer <token>；
缺 Authorization 时服务端统一回 400 / 40003，看着像没登录，其实是缺请求头。

**登录态只有约 24 小时**：token 过期后，参考实现靠打开一次首页让前端自动续期；续期接口的请求格式参考实现里没有，
所以这个适配器不续期，token 过期后要重新登录网页版、更新凭据。
凭据 JSON：{"token": "<Cookie 里的 chatglm_token>", "device_id": "可省略"}
  设备 ID 必须和签发 token 时的一致（网页 localStorage 里的 chatglm-deid）；token 里带着 device_id 时自动取，不用手填。
"""
from __future__ import annotations

import hashlib
import secrets
import time

from .base import AdapterResult
from .credentials import CredentialError, jwt_claim, pick
from .http import HttpAdapter, Reply

HOST = "https://chatglm.cn"
CHECKIN_PATH = "/chatglm/member-api/member/daily_login_score"
MEMBER_PATH = "/chatglm/member-api/member/member_info"
# 网页前端里写死的签名常量与版本号（取自参考实现）
APP_SECRET = "8a1317a7468aa3ad86e997d08f3f31cb"
APP_VERSION = "2.0.7"
STATUS_ALREADY = "10001"                    # 今日已领
STATUS_OK = ("10000", "0")                  # 领取成功（空串不算：WAF 拦截页 / 空响应不能被记成成功）
STATUS_LOGIN = ("40003", "40102", "401")    # 未登录 / 缺请求头 / 设备 ID 对不上
_UNIT = 100                                 # 积分的 1/100 精度


def signed_timestamp(now_ms: int | None = None) -> str:
    """复刻官方前端的时间戳处理：13 位毫秒串，倒数第二位替换成"其余各位数字之和 % 10"，签名用的是改写后的串。"""
    raw = str(int(time.time() * 1000) if now_ms is None else now_ms)
    digits = [int(digit) for digit in raw]
    return raw[:-2] + str((sum(digits) - digits[-2]) % 10) + raw[-1]


def sign(timestamp: str, nonce: str) -> str:
    return hashlib.md5(f"{timestamp}-{nonce}-{APP_SECRET}".encode()).hexdigest()


def _points(value) -> int | None:
    """1/100 精度的积分换算成整数；读不出来返回 None。"""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return int(round(float(value) / _UNIT))
    except (TypeError, ValueError):
        return None


def _gained(result: dict) -> int:
    """本次到账的登录积分。数值大于 1000 时按 1/100 精度换算（参考实现的判别方式）。"""
    value = result.get("score")
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return 0
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    return int(round(number / _UNIT if number > 1000 else number))


def _status(reply: Reply) -> str:
    """业务码：这个接口放在 status 里，个别时候在 code 里。"""
    return str(reply.dict.get("status") if reply.dict.get("status") is not None else reply.dict.get("code") or "")


def _result(reply: Reply) -> dict:
    value = reply.dict.get("result")
    return value if isinstance(value, dict) else {}


def _balance_of(reply: Reply) -> int | None:
    """当前积分：result.left_score（有时再包一层 data），是 1/100 精度；读不出来返回 None。"""
    result = _result(reply)
    value = result.get("left_score")
    if value is None and isinstance(result.get("data"), dict):
        value = result["data"].get("left_score")
    return _points(value)


class ZhipuAdapter(HttpAdapter):
    platform_key = "zhipu"
    platform_name = "智谱清言"
    capabilities = ("probe", "checkin", "balance")

    def prepare(self) -> None:
        super().prepare()
        self.token = pick(self.cred, "token", "chatglm_token", "accessToken")
        if not self.token:
            raise CredentialError("缺少 token（Cookie 里的 chatglm_token）")
        # 设备 ID 必须和签发 token 时的一致，否则接口回 40003；token 里带着，就不再要用户手填
        self.device_id = pick(self.cred, "device_id", "deviceId") or jwt_claim(self.token, "device_id")
        if not self.device_id:
            raise CredentialError("缺少 device_id（网页 localStorage 里的 chatglm-deid）")

    def _headers(self) -> dict:
        ts = signed_timestamp()
        nonce = secrets.token_hex(16)
        return {"Content-Type": "application/json", "Accept": "application/json", "App-Name": "chatglm",
                "X-App-Platform": "pc", "X-App-Version": APP_VERSION, "X-Device-Id": self.device_id,
                "X-Timestamp": ts, "X-Nonce": nonce, "X-Sign": sign(ts, nonce),
                "Authorization": f"Bearer {self.token}"}

    def _member(self) -> Reply:
        return self.send("GET", HOST + MEMBER_PATH, self._headers())

    @staticmethod
    def _login_lost(reply: Reply, status: str) -> AdapterResult:
        return AdapterResult(result="no_session", session_valid=False, code=status or str(reply.status),
                             message=f"登录态已失效，或设备 ID 和 token 对不上（{status or reply.status}）；"
                                     "智谱清言的 token 约 24 小时过期，本版本不自动续期，请重新登录网页版后更新凭据")

    def _probe(self) -> AdapterResult:
        reply = self._member()
        status = _status(reply)
        if reply.status == 401 or status in STATUS_LOGIN:
            return self._login_lost(reply, status)
        points = _balance_of(reply)
        if not reply.ok or points is None:
            return AdapterResult(result="failed", code=status or str(reply.status),
                                 message=f"会员信息查询失败（HTTP {reply.status}：{reply.error()}）")
        return AdapterResult(result="ok", points_after=points, message=f"登录态正常，当前积分 {points}",
                             detail={"points": points})

    def _checkin(self) -> AdapterResult:
        # 签到接口本身就是"领取"，没有单独的"今天领没领"查询；演练模式只查会员信息确认登录态，不发领取
        if self.dry_run:
            probe = self._probe()
            return probe if probe.result != "ok" else AdapterResult(
                result="dry_run", message="dry_run：登录态正常，未发起领取（签到接口本身就是领取）")
        reply = self.send("POST", HOST + CHECKIN_PATH, self._headers(), {})
        status = _status(reply)
        if reply.status == 401 or status in STATUS_LOGIN:
            return self._login_lost(reply, status)
        if status == STATUS_ALREADY:
            return self._with_balance(AdapterResult(result="already", code=status, message="今日登录积分已领取"))
        if reply.status == 200 and status in STATUS_OK:
            return self._with_balance(AdapterResult(result="ok", code=status, writes=1, gained_points=_gained(_result(reply)),
                                                     message="签到成功"))
        return AdapterResult(result="failed", code=status or str(reply.status), writes=1,
                             message=f"签到失败（status={status or reply.status}：{reply.error()}）")

    def _balance(self) -> AdapterResult:
        reply = self._member()
        status = _status(reply)
        if reply.status == 401 or status in STATUS_LOGIN:
            return self._login_lost(reply, status)
        points = _balance_of(reply)
        if not reply.ok or points is None:
            return AdapterResult(result="failed", code=status or str(reply.status),
                                 message=f"余额查询失败（HTTP {reply.status}：{reply.error()}）")
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message="余额查询成功", detail={"points": points})
