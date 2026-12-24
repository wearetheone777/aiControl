"""豆包浏览器点击通道：像用户在官方活动页上点原生「立即签到」按钮。

为什么需要这条通道（见 docs/REAL-WORLD-VERIFICATION.md）：
  裸 HTTP 调 `/alice/ug/campaign/landing/checkin` 在部分账号/时段会返回 710010702
  「系统错误」。公开排查（hiclaw168-163/auto-signin-kit、llm011/buddy-proxy）指出，
  活动页前端由 `bdms.js` 生成 `a_bogus` 等签名与设备参数，裸接口缺这一层会被判为
  异常流量；反复裸请求还可能让整个会话被降权（社区排查 NOTE-04 §4.3）。可行做法是让
  官方页面自己在浏览器里发请求：用无头 Edge / Chrome 打开 `www.doubao.com/pc/agent-explore`，
  注入登录 Cookie，把 UA 对齐成客户端标识（`SamanthaDoubao/<版本>`），等签到卡片出现后用
  CDP 真实鼠标事件点击原生「立即签到」按钮，再回读页面状态确认（L0NE-6/DoubaoWork-Daily
  v1.4.0 的 `--browser` 模式同一条路）。

边界：
  - 不做页面内 JS 注入、不 hook fetch/XHR（会被前端反自动化检测识别）；
  - 不自己发签到写请求，签名由页面自己生成；
  - 找不到登录态 / 卡片 / 按钮时如实报错，不猜。
"""
from __future__ import annotations

import json
import math
import os
import re
import time
from pathlib import Path

from ..channels import browser as browser_channel
from ..channels import procs
from .base import AdapterResult
from .credentials import CredentialError
from .doubao import (DEFAULT_CLIENT_VERSION, DoubaoAdapter, SESSION_COOKIES, _ApiFailure, _checkin_state,
                     _number, _total, cookie_header_of)

ACTIVITY_URL = "https://www.doubao.com/pc/agent-explore"
CARD_SELECTOR = '[data-reward-code="daily_signin"]'
READBACK_SECONDS = (0.0, 2.0, 4.0, 6.0, 9.0)
_FAIL_TEXTS = ("签到失败", "请稍后重试", "领取失败")
_ALREADY_TEXTS = ("已签到", "今日已领", "明日再来", "已领取")
_CLIENT_ONLY = "仅支持在豆包电脑版"
_UA_VERSION = re.compile(r"SamanthaDoubao/([0-9]+(?:\.[0-9]+)+)")
_CHROME_VERSION = re.compile(r"(?:Headless)?Chrome/([\d.]+)")


def _client_version() -> str:
    """客户端版本号（SamanthaDoubao 后缀）。装了豆包工作客户端就取它的文件版本，否则用兜底值。"""
    local = os.environ.get("LOCALAPPDATA") or ""
    candidates = [Path(local) / "DoubaoWork" / "Application" / "DoubaoWork.exe"] if local else []
    for exe in candidates:
        version = procs.file_version(str(exe))
        if version:
            parts = version.split(".")
            return ".".join(parts[:3]) if parts[0].isdigit() else DEFAULT_CLIENT_VERSION
    return DEFAULT_CLIENT_VERSION


def _samantha_ua(chrome_version: str, client_version: str) -> dict:
    """与当前浏览器真实 Chrome 版本对齐的 UA 与 Client Hints（前端会校验 UA 与 userAgentData 一致）。"""
    full = chrome_version or "147.0.0.0"
    major = full.split(".")[0]
    return {
        "userAgent": (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                      f"Chrome/{full} Safari/537.36 SamanthaDoubao/{client_version}"),
        "acceptLanguage": "zh-CN,zh;q=0.9",
        "platform": "Win32",
        "userAgentMetadata": {
            "brands": [{"brand": "Not(A:Brand", "version": "99"},
                        {"brand": "Chromium", "version": major},
                        {"brand": "Google Chrome", "version": major}],
            "fullVersionList": [{"brand": "Not(A:Brand", "version": "99.0.0.0"},
                                 {"brand": "Chromium", "version": full},
                                 {"brand": "Google Chrome", "version": full}],
            "fullVersion": full, "platform": "Windows", "platformVersion": "15.0.0",
            "architecture": "x86", "model": "", "mobile": False, "bitness": "64", "wow64": False,
        },
    }


def _trail(from_x: float, from_y: float, to_x: float, to_y: float, steps: int = 8) -> list[tuple[float, float]]:
    """平滑鼠标轨迹：前端脚本会采集指针移动特征。"""
    count = max(2, min(20, int(steps) or 8))
    points = []
    for i in range(1, count + 1):
        t = i / count
        ease = 1 - (1 - t) ** 2
        wave = 0 if i == count else math.sin(t * math.pi) * 6
        points.append((round(from_x + (to_x - from_x) * ease + wave, 1),
                       round(from_y + (to_y - from_y) * ease - wave * 0.5, 1)))
    return points


_STATE_JS = r"""(() => {
  const text = (document.body && document.body.innerText) || '';
  const card = document.querySelector('[data-reward-code="daily_signin"]');
  const cardText = card ? (card.innerText || '') : '';
  const btns = card ? [...card.querySelectorAll('button,[role="button"]')] : [];
  const signBtn = btns.find(b => /签到|领取/.test(b.innerText || '') && !b.disabled
                         && b.getAttribute('aria-disabled') !== 'true');
  const rect = signBtn ? (signBtn.scrollIntoView({block: 'center', inline: 'center'}),
                          signBtn.getBoundingClientRect()) : null;
  const toasts = [...document.querySelectorAll('[class*="toast"],[class*="Toast"],[class*="message"],[role="alert"]')]
    .map(e => (e.innerText || '').trim()).filter(Boolean);
  return JSON.stringify({
    href: location.href,
    hasCard: !!card,
    cardText: cardText.slice(0, 300),
    canSign: !!signBtn,
    btn: rect ? {x: rect.x + rect.width / 2, y: rect.y + rect.height / 2,
                 label: (signBtn.innerText || '').trim().slice(0, 40)} : null,
    signed: !!card && !signBtn && /每日签到/.test(cardText),
    loginWall: /扫码登录|手机号登录|验证码登录/.test(text) || (text.includes('登录') && !card),
    clientOnly: text.includes(%s),
    versionTooLow: /版本过低|请升级/.test(text),
    regionBan: location.pathname.includes('region-ban'),
    toasts: toasts.slice(0, 4),
    text: text.slice(0, 600)
  });
})()""" % json.dumps(_CLIENT_ONLY, ensure_ascii=False)


class DoubaoClickAdapter:
    """在无头 Edge / Chrome 里打开豆包官方活动页并点击原生签到按钮。"""

    channel = "browser"
    platform_key = "doubao"
    platform_name = "豆包"
    capabilities = ("probe", "checkin", "balance")

    def __init__(self, credential: str | None = None, dry_run: bool = False, account_id: int | None = None,
                 page=None, opener=None, owned_page: bool | None = None, evidence=None, sleep=time.sleep,
                 client_version: str | None = None):
        self.credential = credential or ""
        self.dry_run = dry_run
        self.account_id = account_id
        self._page = page
        self._opener = opener or browser_channel.open_session
        self._owned = (page is None) if owned_page is None else owned_page
        self._evidence = evidence
        self._sleep = sleep
        self._client_version = client_version or _client_version()

    # ---- 对外入口
    def probe(self) -> AdapterResult:
        return self._run(self._probe)

    def checkin(self) -> AdapterResult:
        return self._run(self._checkin)

    def balance(self) -> AdapterResult:
        return self._run(self._balance)

    def _run(self, action) -> AdapterResult:
        try:
            return action()
        except browser_channel.BrowserError as e:
            return AdapterResult(result="failed", code=e.code, message=e.message, attempts=1)
        except CredentialError as e:
            return AdapterResult(result="failed", code="no_credential", message=f"凭据不可用：{e}", attempts=1)
        finally:
            self._release()

    def _release(self) -> None:
        if self._owned and self.account_id is not None:
            browser_channel.close_session(self.account_id)
            self._page = None

    # ---- 页面准备
    def _ensure_page(self, fresh: bool = False):
        if fresh and self._page is not None:
            self._drop_page()
        if self._page is not None:
            return self._page
        if self.account_id is None:
            raise browser_channel.BrowserError("浏览器通道没有绑定账号，无法确定用哪个 profile",
                                               "browser_launch_failed")
        session = self._opener(self.account_id, url="about:blank", visible=False)
        self._page = session.page
        return self._page

    def _drop_page(self) -> None:
        """丢掉当前这一页：会话是本适配器拉起来的就连浏览器一起关，重新拉一页干净的。"""
        if self._owned and self.account_id is not None:
            browser_channel.close_session(self.account_id)
        self._page = None

    def _cookie_pairs(self) -> list[tuple[str, str]]:
        cred = json.loads(self.credential) if self.credential else {}
        if not isinstance(cred, dict):
            raise CredentialError("凭据必须是 JSON 对象")
        header = cookie_header_of(cred)
        if not header:
            raise CredentialError("缺少 cookie，请先登录豆包或从本机客户端导入")
        pairs = []
        for chunk in header.split(";"):
            name, sep, value = chunk.strip().partition("=")
            if sep and name.strip() and value.strip():
                pairs.append((name.strip(), value.strip()))
        if not {name for name, _ in pairs} & set(SESSION_COOKIES):
            raise CredentialError("Cookie 里没有 sessionid 类登录 Cookie")
        return pairs

    def _apply_client_identity(self, page) -> None:
        """把这一页装成客户端里的活动页：UA + Client Hints 对齐、注入登录 Cookie、固定视口。

        CDP 调用给 15 秒上限（原来是整链 30 秒）：连上调试端口但页面没回应时尽快失败，
        好换一页干净的重来，而不是把整个签到拖到超时。
        """
        try:
            raw_ua = page.eval("navigator.userAgent") or ""
        except Exception:
            raw_ua = ""
        match = _CHROME_VERSION.search(raw_ua or "")
        chrome_version = match.group(1) if match else "147.0.0.0"
        page.call("Emulation.setUserAgentOverride", _samantha_ua(chrome_version, self._client_version),
                  timeout=15)
        try:
            page.call("Network.enable", timeout=15)
        except Exception:
            pass
        for name, value in self._cookie_pairs():
            page.call("Network.setCookie", {"name": name, "value": value, "domain": ".doubao.com",
                                            "path": "/", "secure": True}, timeout=15)
        try:
            page.viewport(1280, 900)
        except Exception:
            pass

    def _prepare_page(self):
        """打开活动页并等签到卡片。身份设置超时（12-23 实测过的 `setUserAgentOverride` 无回应）
        时丢掉这页、重新拉一个会话再试一次；还不行如实报 `browser_setup_failed`。"""
        last_error = None
        for attempt in (1, 2):
            page = self._ensure_page(fresh=attempt > 1)
            try:
                self._apply_client_identity(page)
            except CredentialError:
                self._drop_page()
                raise                                  # 凭据不对不是页面问题，别白试第二次
            except Exception as e:
                last_error = e
                self._drop_page()
                continue
            page.navigate(ACTIVITY_URL)
            waited = 0.0
            step = 0
            state = None
            while waited < 30:
                self._sleep(0.7)
                waited += 0.7
                step += 1
                # 载入期间的自然鼠标轨迹：页面脚本会采集
                try:
                    page.call("Input.dispatchMouseEvent", {
                        "type": "mouseMoved", "x": 220 + (step * 47) % 480, "y": 170 + (step * 31) % 300})
                except Exception:
                    pass
                state = self._state(page)
                if state and (state.get("hasCard") or state.get("loginWall") or state.get("clientOnly")
                              or state.get("regionBan") or state.get("versionTooLow")):
                    return page, state
            # 页面一直没读出可识别状态：这页是坏的，丢掉重来；不把半初始化页留给下次复用
            last_error = last_error or "页面 30 秒内未加载出可识别状态"
            self._drop_page()
        raise browser_channel.BrowserError(f"活动页加载或客户端身份设置失败（{last_error}）", "browser_setup_failed")

    def _state(self, page) -> dict | None:
        try:
            value = page.eval(_STATE_JS)
        except Exception:
            return None
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                return None
        return value if isinstance(value, dict) else None

    # ---- 动作
    def _probe(self) -> AdapterResult:
        _page, state = self._prepare_page()
        if not state:
            return AdapterResult(result="failed", code="browser_page_timeout", message="豆包活动页没有加载出来")
        blocked = self._blocked(state)
        if blocked:
            return blocked
        if not state.get("hasCard"):
            return AdapterResult(result="failed", code="browser_no_card",
                                 message="活动页里没有找到「每日签到」卡片（活动可能改版、未开放或账号不符合资格）")
        signed = bool(state.get("signed"))
        out = AdapterResult(result="ok", message=f"登录态正常，今日{'已' if signed else '未'}签到",
                            detail={"today_checked_in": signed, "channel": self.channel})
        self._enrich(out)
        return out

    def _checkin(self) -> AdapterResult:
        page, state = self._prepare_page()
        if not state:
            return AdapterResult(result="failed", code="browser_page_timeout",
                                 message="豆包活动页没有加载出来，稍后自动重试")
        blocked = self._blocked(state)
        if blocked:
            return blocked
        if not state.get("hasCard"):
            return AdapterResult(result="failed", code="browser_no_card",
                                 message="活动页里没有找到「每日签到」卡片（活动可能改版、未开放或账号不符合资格）")
        if state.get("signed"):
            out = AdapterResult(result="already", message="活动页显示今日已签到", detail={"today_checked_in": True,
                                                                                     "channel": self.channel})
            self._enrich(out)
            return out
        if self.dry_run:
            return AdapterResult(result="dry_run", message="dry_run：活动页未签到，没有点击任何按钮")
        btn = state.get("btn")
        if not state.get("canSign") or not isinstance(btn, dict):
            return AdapterResult(result="failed", code="browser_no_button",
                                 message="活动页里没有找到可点击的「立即签到」按钮，活动可能改版或已结束")
        x, y = btn.get("x"), btn.get("y")
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0
                   for v in (x, y)):
            return AdapterResult(result="failed", code="browser_no_button", message="签到按钮坐标无效")
        page.call("Page.bringToFront")
        try:
            page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 260, "y": 195})
        except Exception:
            pass
        for px, py in _trail(260, 195, float(x), float(y), 8):
            self._sleep(0.05)
            try:
                page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": px, "y": py})
            except Exception:
                pass
        self._sleep(0.12)
        for kind in ("mousePressed", "mouseReleased"):
            page.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1})
            if kind == "mousePressed":
                self._sleep(0.075)

        waited = 0.0
        last = state
        while waited < 9:
            self._sleep(0.5)
            waited += 0.5
            last = self._state(page) or last
            if last.get("signed"):
                out = AdapterResult(result="ok", writes=1,
                                    message="签到成功（在官方活动页点击原生按钮，已回读确认）",
                                    detail={"today_checked_in": True, "channel": self.channel})
                self._enrich(out)
                return out
            toasts = " ".join(last.get("toasts") or [])
            if any(word in toasts for word in _FAIL_TEXTS) or (
                    not last.get("canSign") and any(word in (last.get("cardText") or "") for word in _FAIL_TEXTS)):
                shot = self._screenshot(page, "doubao-browser-failed")
                return AdapterResult(result="failed", code="710010702", writes=1,
                                     message="平台拒绝签到（点击官方活动页的「立即签到」后提示「签到失败，请稍后重试」）："
                                             "页面自己发出的请求也被拒，社区排查指向这个会话已被裸接口请求拖成「受限」"
                                             "（NOTE-04 §4.3：此后客户端里手工点也失败，换一份新会话才恢复）。"
                                             "今天不再自动重试：请重新登录豆包/豆包工作客户端（或重新导入 Cookie）后再试",
                                     detail={"channel": self.channel, "toast": toasts[:200],
                                             **({"screenshot": shot} if shot else {})})
        shot = self._screenshot(page, "doubao-browser-unconfirmed")
        return AdapterResult(result="cooldown", code="unconfirmed", writes=1, retry_after=300,
                             message="已点击「立即签到」，但页面 9 秒内没有回读确认，稍后先复查状态再决定",
                             detail={"channel": self.channel, **({"screenshot": shot} if shot else {})})

    def _balance(self) -> AdapterResult:
        try:
            reader = DoubaoAdapter(credential=self.credential, dry_run=True)
            reader.prepare()
            data = reader._detail()
        except _ApiFailure as e:
            return e.result
        total = _total(data)
        if total is None:
            return AdapterResult(result="no_entry", message="活动详情里没有额度总量，按本地流水记账")
        return AdapterResult(result="ok", points_before=total, points_after=total,
                             streak_days=_number(_checkin_state(data).get("continuous_days")) or 0,
                             message="余额查询成功", detail={"points": total})

    # ---- 辅助
    def _blocked(self, state: dict) -> AdapterResult | None:
        if state.get("regionBan"):
            return AdapterResult(result="failed", code="region_ban",
                                 message="豆包活动页提示当前地区不可用（region-ban），检查网络代理")
        if state.get("clientOnly"):
            return AdapterResult(result="failed", code="client_only",
                                 message="活动页提示仅支持在豆包电脑版参与")
        if state.get("versionTooLow"):
            return AdapterResult(result="failed", code="client_too_old",
                                 message=f"活动页提示客户端版本过低（当前按 SamanthaDoubao/{self._client_version} 请求）："
                                         "装上最新豆包电脑版后重试，或把 DOUBAO_CLIENT_VERSION 设成新版本号")
        if state.get("loginWall") and not state.get("hasCard"):
            return AdapterResult(result="no_session", session_valid=False, code="browser_login_required",
                                 message="豆包活动页停在登录页：请重新登录豆包或从本机客户端重新导入")
        return None

    def _enrich(self, out: AdapterResult) -> None:
        """成功/已签后从只读的活动详情补上余额与连续天数（失败不影响结论）。"""
        try:
            reader = DoubaoAdapter(credential=self.credential, dry_run=True)
            reader.prepare()
            data = reader._detail()
        except Exception:
            return
        total = _total(data)
        if total is not None:
            out.points_after = total
            out.detail["points"] = total
        streak = _number(_checkin_state(data).get("continuous_days")) or 0
        if streak and not out.streak_days:
            out.streak_days = streak

    def _screenshot(self, page, action: str) -> str:
        if not self._evidence:
            return ""
        try:
            png = page.screenshot(scale=0.6)
        except Exception:
            return ""
        return self._evidence(png, action) or ""
