"""经本机客户端完成动作的适配器：接管客户端的界面，在页面里调它自己的接口或点它的按钮。

和 HTTP 适配器的区别是"用谁的登录态"：HTTP 适配器拿账号库里保存的凭据发请求；这里用的是
**客户端当前登录的那个账号**，不读也不存任何凭据。所以：
  · 每个结果都标明经的是哪条通道（detail["channel"]），面板据此写"经客户端"；
  · 客户端当前登录的是不是这个账号，只有定位配置里给了 identity_js 才能核对，核对不了的如实标注
    （detail["client_account"]：verified / unverified / mismatch / unknown）；
  · 每次操作结束截一张图留证（detail["screenshot"]）。

怎么操作页面由 app/channels/specs/<key>.json 的 flow 字段决定：
  js    每个动作是页面里的一段 JS（awaitPromise），返回的对象按 mapping 对到结果状态机上。
        WorkBuddy 走这条：调它自己的 window.wb.account.checkinStatus() / checkin()。
  dom   操作阶梯（§3.5）：等界面就绪 → 跑前置步骤（点头像开菜单、点入口、展开折叠区）→
        读状态 → 没签就点领取按钮 → 0 / 2 / 4 / 6 秒回读；读不到明确结果记"待确认"并留截图。
        CodeArts 走这条：它的签到入口只在界面上，没有可依赖的内部接口。
  visit 打开客户端并确认已登录：登录即发放、界面上没有签到按钮的平台（AS Studio）走这条，
        checkin = 确认当天登录（本次拉起记 ok，本来就在运行记 already）；read_only=true 的
        只读余额客户端（AutoClaw）checkin 如实回 unsupported。
接口名、选择器、文案都来自公开实现（见配置里的 reference），没有对着真实客户端核对过 ——
客户端改版后改配置即可，不用重新打包。
"""
from __future__ import annotations

import json
import time

from ..channels import ChannelError, cdp
from ..channels import takeover
from . import local
from .base import AdapterResult, BaseAdapter

CONFIRM_SECONDS = 10.0     # js 流：领取后等状态变成"已签"的时间
READBACK_SECONDS = (0, 2, 4, 6)   # dom 流：点击后的回读时点（参照操作阶梯）
_SESSION_WORDS = ("12153", "401", "unauthorized", "not logged", "login required", "未登录", "请先登录", "登录失效", "登录过期")
# 页面被踢回登录页的文案（zaoba 的 dom.js 同一套判据，只取事实）
_LOGIN_TEXT = ("扫码登录", "登录后", "请先登录", "手机号登录", "验证码登录", "账号登录", "立即登录",
               "登录/注册", "登录或注册", "登录以同步", "登录以使用", "未登录")
_LOGGED_IN_TEXT = ("退出登录", "切换账号", "个人中心", "我的主页", "账户设置", "头像")


def build(spec: dict, credential: str | None = None, dry_run: bool = False, **kwargs) -> BaseAdapter:
    """按定位配置的 flow 选实现。"""
    cls = {"dom": DomClientAdapter, "visit": VisitClientAdapter}.get(spec.get("flow") or "js", JsClientAdapter)
    return cls(spec, credential=credential, dry_run=dry_run, **kwargs)


class ClientAdapter(BaseAdapter):
    channel = "cdp"
    capabilities = ("probe", "checkin", "balance")

    def __init__(self, spec: dict, credential: str | None = None, dry_run: bool = False,
                 takeover_factory=None, evidence=None, sleep=time.sleep, alias: str = ""):
        super().__init__(credential, dry_run)
        self.spec = spec
        self.alias = str(alias or "")
        self.platform_key = (spec.get("platforms") or [""])[0]
        self.platform_name = spec.get("name") or self.platform_key
        # takeover_factory(spec) 给一个有 open() / close() 的接管对象（测试里换成不出进程的替身）；
        # evidence(png, 动作名) -> 截图路径，由 services 层按账号命名
        self._takeover_factory = takeover_factory or (lambda s: takeover.Takeover(s))
        self._evidence = evidence
        self._sleep = sleep
        self._session = None
        self._page = None
        self._shot_page = None
        self._extra_pages = []
        self._account_state = None
        self._switched_from = None
        self._switched_to = ""

    # ---- 对外入口 ----
    def probe(self) -> AdapterResult:
        return self._guarded(self._probe, "probe")

    def checkin(self) -> AdapterResult:
        return self._guarded(self._checkin, "checkin")

    def balance(self) -> AdapterResult:
        return self._guarded(self._balance, "balance")

    # ---- 壳：接管 → 核对身份 → 执行 → 截图 → 释放 ----
    def _guarded(self, action, name: str) -> AdapterResult:
        self._session = self._takeover_factory(self.spec)
        self._shot_page = None
        self._extra_pages = []
        self._account_state = None
        self._switched_from = None
        self._switched_to = ""
        try:
            self._page = self._session.open()
        except ChannelError as e:
            return self._finish(AdapterResult(result="failed", code=e.code, message=e.message), name)
        except cdp.CdpError as e:
            return self._finish(AdapterResult(result="cooldown", code="client_disconnected", retry_after=300,
                                              message=f"连不上客户端的调试连接（{e}），稍后自动重试"), name)
        try:
            switched = self._ensure_account()       # F03 补：配了 accounts 就先切到账号对应的客户端账号
            if switched is not None:
                res = switched
            else:
                wrong = self._wrong_account()
                res = wrong if wrong else action()
        except cdp.CdpError as e:
            res = AdapterResult(result="cooldown", code="client_error", retry_after=300,
                                message=f"客户端页面没有回应（{e}），稍后自动重试")
        return self._finish(res, name)

    def _finish(self, res: AdapterResult, name: str) -> AdapterResult:
        res.detail["channel"] = self.channel
        state = getattr(self, "_account_state", None)
        if state:
            res.detail["client_account"] = state
            if state == "unverified" and res.result in ("ok", "already", "inactive", "dry_run", "cooldown"):
                # 客户端通道用的是客户端里当前登录的账号：核对不了就得说清楚
                res.message += "（没能核对客户端当前登录的是不是这个账号）"
        if self._shot_page is not None or self._page is not None:
            shot = self._screenshot(name)
            if shot:
                res.detail["screenshot"] = shot
        switch_info = self._restore_account()       # 切过号：截完证再切回原来登录的账号
        if switch_info:
            res.detail["account_switch"] = switch_info
        self._release()
        return res

    def _release(self) -> None:
        session, self._session = self._session, None
        page, self._page = self._page, None
        extras, self._extra_pages = self._extra_pages, []
        self._shot_page = None
        for extra in extras:
            self._close_page(extra)
        if page is not None:
            try:
                page.close()
            except cdp.CdpError:
                pass
        if session is not None:
            session.close()

    def _screenshot(self, name: str) -> str | None:
        if self._evidence is None:
            return None
        page = self._shot_page or self._page
        if page is None:
            return None
        try:
            png = page.screenshot()
        except cdp.CdpError:
            return None              # 截不到图（窗口最小化时偶尔会）不影响动作本身的结论
        return self._evidence(png, name)

    # ---- 身份核对 ----
    def _wrong_account(self) -> AdapterResult | None:
        if self._account_state == "verified":       # 切号后已经按客户端账号名核对过
            return None
        expected = self._expected_uid()
        if not expected:
            return None
        state = self._identity()
        if state == "mismatch":
            self._account_state = state
            return AdapterResult(result="failed", code="client_account_mismatch",
                                 message=f"客户端当前登录的不是这个账号（客户端里是 uid {self._client_uid()}，"
                                         f"这个账号是 uid {expected}）")
        self._account_state = state
        return None

    def _identity(self) -> str:
        script = self.spec.get("identity_js") or ""
        if not script:
            return "unverified"
        try:
            identity = self._page.eval(script) or {}
        except cdp.CdpError:
            return "unverified"
        uid = str(identity.get("uid") or "") if isinstance(identity, dict) else ""
        if not uid:
            return "unverified"
        self._client_uid_value = uid
        return "mismatch" if uid != self._expected_uid() else "verified"

    def _client_uid(self) -> str:
        return getattr(self, "_client_uid_value", "")

    def _expected_uid(self) -> str:
        if not self.credential:
            return ""
        try:
            cred = json.loads(self.credential)
        except ValueError:
            return ""
        if not isinstance(cred, dict):
            return ""
        account = cred.get("account") if isinstance(cred.get("account"), dict) else cred
        return str(account.get("uid") or "").strip() if isinstance(account, dict) else ""

    # ---- 客户端账号切换（F03 补）----
    def _accounts_cfg(self) -> dict:
        cfg = self.spec.get("accounts")
        return cfg if isinstance(cfg, dict) else {}

    def _target_account_name(self) -> str:
        """定位配置里 accounts.name_from 指定的字段：凭据里的 username / nickname，或账号别名。"""
        cfg = self._accounts_cfg()
        if not cfg:
            return ""
        try:
            cred = json.loads(self.credential) if self.credential else {}
        except ValueError:
            cred = {}
        if not isinstance(cred, dict):
            cred = {}
        account = cred.get("account") if isinstance(cred.get("account"), dict) else {}
        for key in (cfg.get("name_from") or ["username"]):
            value = self.alias if key == "alias" else (cred.get(key) or account.get(key))
            name = str(value or "").strip()
            if name and not local.doubao_internal_username(name):
                return name
        return ""

    def _eval_account_menu(self) -> dict | None:
        script = self._accounts_cfg().get("popover_js") or ""
        if not script or self._page is None:
            return None
        try:
            value = self._page.eval(script)
        except cdp.CdpError:
            return None
        return value if isinstance(value, dict) else None

    def _open_account_menu(self) -> tuple[dict | None, AdapterResult | None]:
        """展开客户端左下角的账号菜单；已经开着就直接读。返回 (state, 失败结果)。"""
        state = self._eval_account_menu()
        if state and state.get("open"):
            return state, None
        cfg = self._accounts_cfg()
        script = cfg.get("button_js") or ""
        wait = float(cfg.get("menu_wait") or 0.8)
        for _ in range(3):
            box = None
            if script and self._page is not None:
                try:
                    box = self._page.eval(script)
                except cdp.CdpError:
                    box = None
            if not isinstance(box, dict) or not _is_box(box):
                return None, AdapterResult(result="failed", code="client_account_menu",
                                           message="找不到客户端左下角的账号按钮（客户端可能改版了），请看截图")
            self._page.click(box["x"], box["y"])
            if wait:
                self._sleep(wait)
            state = self._eval_account_menu()
            if state and state.get("open"):
                return state, None
        return None, AdapterResult(result="failed", code="client_account_menu",
                                   message="点了账号按钮但账号菜单没有出来（客户端可能改版了），请看截图")

    def _page_account_name(self, page) -> str:
        script = self._accounts_cfg().get("button_js") or ""
        if not script or page is None:
            return ""
        try:
            value = page.eval(script)
        except cdp.CdpError:
            return ""
        return str(value.get("name") or "").strip() if isinstance(value, dict) else ""

    def _connect_extra(self, match: str, timeout: float):
        connector = getattr(self._session, "connect_target", None)
        if not callable(connector):
            return None
        try:
            return connector(match, timeout=timeout)
        except Exception:
            return None

    def _close_page(self, page) -> None:
        if page is None:
            return
        try:
            page.close()
        except Exception:
            pass

    def _wait_switched(self, target: str, timeout: float):
        """切号后客户端会整页刷新：连上新页面，等界面就绪并核对当前账号名。"""
        deadline = time.monotonic() + max(float(timeout), 0.0)
        match = self.spec.get("page_url_match") or ""
        ready = self.spec.get("ready_js")
        while True:
            page = self._connect_extra(match, 2.0)
            if page is not None:
                ok = True
                if ready:
                    try:
                        ok = page.wait_for(ready, 15.0, 0.5) is not None
                    except Exception:
                        ok = False
                if ok:
                    name = self._page_account_name(page)
                    if name == target or not name:
                        old, self._page = self._page, page
                        self._close_page(old)
                        return page, name
                self._close_page(page)
            if time.monotonic() >= deadline:
                return None, ""
            self._sleep(0.5)

    def _ensure_account(self) -> AdapterResult | None:
        """配了 accounts 且账号有可识别的名字时，先把客户端切到这个账号再操作。"""
        cfg = self._accounts_cfg()
        target = self._target_account_name()
        if not cfg or not target or self._page is None:
            return None
        self._switched_to = target
        state, failed = self._open_account_menu()
        if failed:
            return failed
        names = [str(n).strip() for n in (state.get("names") or []) if str(n).strip()]
        current = str(state.get("current") or "").strip()
        if current == target:
            self._account_state = "verified"
            return None
        if not names:
            return AdapterResult(result="failed", code="client_account_menu",
                                 message=f"读不到客户端的账号列表（客户端可能改版了），没法切到「{target}」，请看截图")
        sane = len(names) <= 8 and all(len(n) <= 20 and "\n" not in n for n in names)
        if not sane:
            return AdapterResult(result="failed", code="client_account_menu",
                                 message=f"客户端账号列表解析异常（{len(names)} 项），没法安全切到「{target}」")
        if target not in names:
            return AdapterResult(result="failed", code="client_account_missing",
                                 message=f"客户端账号列表里没有「{target}」（现有：{'、'.join(names[:8])}）；"
                                         "请先在客户端里登录这个账号")
        click_script = (cfg.get("click_js") or "").replace("__TARGET__", json.dumps(target, ensure_ascii=False))
        try:
            box = self._page.eval(click_script) if click_script else None
        except cdp.CdpError:
            box = None
        if not isinstance(box, dict) or not _is_box(box):
            return AdapterResult(result="failed", code="client_account_menu",
                                 message=f"账号菜单里点不到「{target}」（客户端可能改版了），请看截图")
        self._page.click(box["x"], box["y"])
        page, name = self._wait_switched(target, float(cfg.get("switch_timeout") or 45))
        if page is None:
            return AdapterResult(result="failed", code="client_switch_failed",
                                 message=f"切换到账号「{target}」没成功（客户端没有刷新出这个账号，可能改版或响应慢），请看截图")
        self._switched_from = current
        self._account_state = "verified" if name == target else "unverified"
        return None

    def _restore_account(self) -> dict | None:
        """切过号就在用完后切回原来那个账号（尽力而为，失败不影响本次结论）。"""
        cfg = self._accounts_cfg()
        original, target = self._switched_from, self._switched_to
        if not original or not target or original == target or not cfg.get("restore", True):
            return None
        info = {"from": original, "to": target, "restored": False}
        try:
            state, failed = self._open_account_menu()
            if failed or not state:
                return info
            current = str(state.get("current") or "").strip()
            if current == original:
                info["restored"] = True
                return info
            if original not in (state.get("names") or []):
                info["message"] = f"原账号「{original}」不在客户端的账号列表里，没法切回"
                return info
            click_script = (cfg.get("click_js") or "").replace("__TARGET__", json.dumps(original, ensure_ascii=False))
            box = self._page.eval(click_script) if click_script else None
            if not isinstance(box, dict) or not _is_box(box):
                return info
            self._page.click(box["x"], box["y"])
            page, name = self._wait_switched(original, min(float(cfg.get("switch_timeout") or 45), 20.0))
            info["restored"] = page is not None and (name == original or not name)
            return info
        except Exception as e:
            info["message"] = f"切回原账号失败：{type(e).__name__}"
            return info

    # 子类实现
    def _probe(self) -> AdapterResult:
        raise NotImplementedError

    def _checkin(self) -> AdapterResult:
        raise NotImplementedError

    def _balance(self) -> AdapterResult:
        raise NotImplementedError


class JsClientAdapter(ClientAdapter):
    """页面里直接调客户端自己的接口（WorkBuddy 的 window.wb.account.*）。"""

    def __init__(self, spec: dict, **kwargs):
        super().__init__(spec, **kwargs)
        self.mapping = spec.get("mapping") or {}
        self.actions = spec.get("actions") or {}

    def _call(self, name: str) -> dict:
        step = self.actions.get(name) or {}
        if not step.get("js"):
            raise cdp.CdpError(f"定位配置里没有 {name} 这一步")
        value = self._page.eval(step["js"], timeout=45)
        if not isinstance(value, dict):
            raise cdp.CdpError(f"{name} 没有返回对象")
        return value

    def _field(self, raw: dict, name: str, default=None):
        return raw.get(self.mapping.get(name, name), default)

    def _status(self):
        """读状态。返回 (状态字典 | None, 失败结果 | None)。"""
        raw = self._call("status")
        if raw.get("__error"):
            return None, _js_error(str(raw["__error"]))
        if self._field(raw, "checked_in") is None:
            return None, AdapterResult(result="failed", code="client_error",
                                       message="读到的签到状态里没有「是否已签」，客户端可能改版了，请看截图")
        return raw, None

    def _probe(self) -> AdapterResult:
        status, failed = self._status()
        if failed:
            return failed
        checked = bool(self._field(status, "checked_in"))
        points = self._points(status)
        return AdapterResult(result="ok", points_after=points or 0,
                             message=f"客户端已登录，今日{'已' if checked else '未'}签到",
                             detail={"today_checked_in": checked, "today_credits": self._field(status, "today_credit") or 0,
                                     **({"points": points} if points is not None else {})})

    def _checkin(self) -> AdapterResult:
        status, failed = self._status()
        if failed:
            return failed
        if self._field(status, "checked_in"):
            return self._done(status, AdapterResult(result="already", message="今日已签到"))
        if self._field(status, "active") is False:
            return AdapterResult(result="inactive", message="签到活动未开启")
        if self.dry_run:
            return AdapterResult(result="dry_run", message="dry_run：今日未签到，没有发起领取")
        claim = self._call("claim")
        if claim.get("__error"):
            return _js_error(str(claim["__error"]), writes=1)
        # 领取调用成功不等于到账：以回读到的状态为准
        deadline = time.monotonic() + CONFIRM_SECONDS
        while True:
            status, failed = self._status()
            if failed:
                return failed
            if self._field(status, "checked_in"):
                gained = _int(self._field(claim, "gained")) or _int(self._field(status, "today_credit"))
                return self._done(status, AdapterResult(result="ok", gained_points=gained, writes=1,
                                                         message="签到成功（经客户端，已回读确认）"))
            if time.monotonic() >= deadline:
                return AdapterResult(result="cooldown", code="unconfirmed", writes=1, retry_after=120,
                                     message="领取已提交，回读尚未确认到账，稍后自动确认")
            self._sleep(0.8)

    def _balance(self) -> AdapterResult:
        status, failed = self._status()
        if failed:
            return failed
        points = self._points(status)
        if points is None:
            return AdapterResult(result="no_entry",
                                 message=f"{self.platform_name} 的客户端通道读不到余额，按本地流水记账")
        return AdapterResult(result="ok", points_after=points, message="余额查询成功", detail={"points": points})

    def _points(self, status):
        value = self._field(status, "points")
        return _int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    def _done(self, status, res: AdapterResult) -> AdapterResult:
        res.streak_days = _int(self._field(status, "streak_days"))
        points = self._points(status)
        if points is not None:
            res.points_after = points
            res.detail["points"] = points
        res.detail["today_credits"] = self._field(status, "today_credit") or 0
        return res


class DomClientAdapter(ClientAdapter):
    """操作阶梯：等就绪 → 前置步骤 → 读状态 → 点领取 → 多次回读。

    配置字段：
      ready_js / ready_timeout     界面就绪的判据（takeover 里已经等过一遍，这里只兜底）
      steps                        前置步骤数组，按顺序执行，每步 {"click_selector" | "click_text",
                                   "skip_if", "wait_for", "wait"} —— skip_if 命中就跳过（菜单已开着再点会关掉）
      state_js                     返回 {"signed": bool, "btn": {"x","y"}|null, "text": str} 的 JS
      entry_absent_ok              页面里没有签到入口时算"已签"还是"没找到"（默认按 signed 判）
      keywords                     判定"已签 / 成功 / 失败"的文案
    """

    def __init__(self, spec: dict, **kwargs):
        super().__init__(spec, **kwargs)
        self.steps = spec.get("steps") or []
        self.state_js = spec.get("state_js") or ""
        self.keywords = spec.get("keywords") or {}

    def _ready(self) -> bool:
        script = self.spec.get("ready_js")
        if not script:
            return True
        return bool(self._page.wait_for(script, float(self.spec.get("ready_timeout") or 30.0), 0.8))

    def _login_wall(self) -> AdapterResult | None:
        """被踢回登录页：客户端里没登录，账号要重新登录一次客户端。"""
        if not self.spec.get("login_check", True):
            return None
        try:
            text = str(self._page.text(4000) or "")
        except cdp.CdpError:
            return None
        if any(word in text for word in _LOGGED_IN_TEXT):
            return None
        hit = next((word for word in _LOGIN_TEXT if word in text), "")
        return AdapterResult(result="no_session", session_valid=False, code="client_login",
                             message=f"客户端界面停在登录页（出现「{hit}」），请在客户端里登录") if hit else None

    def _run_steps(self, steps=None) -> AdapterResult | None:
        for step in (self.steps if steps is None else steps):
            if step.get("skip_if") and self._present(step["skip_if"]):
                continue
            done = False
            if step.get("click_js"):
                done = self._click_js(step["click_js"])
            if not done and step.get("click_selector"):
                done = self._page.click_selector(step["click_selector"])
            if not done and step.get("click_text"):
                done = bool(self._page.click_text(list(step["click_text"])))
            if not done:
                return AdapterResult(result="failed", code="client_step",
                                     message=f"界面上找不到「{step.get('label') or step.get('click_text') or step.get('click_selector') or '步骤'}」，"
                                             "客户端可能改版了，请看截图")
            wait_for = step.get("wait_for")
            if wait_for and not self._page.wait_for(_present_js(wait_for), float(step.get("wait_timeout") or 15.0), 0.7):
                return AdapterResult(result="failed", code="client_step",
                                     message=f"点了「{step.get('label') or ''}」之后界面没出现要的东西，客户端可能改版了，请看截图")
            if step.get("wait"):
                self._sleep(float(step["wait"]))
        return None

    def _click_js(self, script: str) -> bool:
        """步骤里的动态定位：脚本返回页面坐标 {x, y}（或 null）就点它。"""
        try:
            box = self._page.eval(script)
        except cdp.CdpError:
            return False
        if not isinstance(box, dict):
            return False
        x, y = box.get("x"), box.get("y")
        if not all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in (x, y)):
            return False
        self._page.click(x, y)
        return True

    def _present(self, selector: str) -> bool:
        try:
            return bool(self._page.eval(_present_js(selector)))
        except cdp.CdpError:
            return False

    def _state(self) -> dict | None:
        if not self.state_js:
            return None
        value = self._page.eval(self.state_js)
        return value if isinstance(value, dict) else None

    def _probe(self) -> AdapterResult:
        if not self._ready():
            return AdapterResult(result="failed", code="not_ready", message=f"{self.platform_name} 的界面没加载出来，请看截图")
        wall = self._login_wall()
        if wall:
            return wall
        if (miss := self._run_steps()) is not None:
            return miss
        state = self._state()
        if state is None:
            return AdapterResult(result="ok", message="客户端已登录（这个平台没有可读的签到状态）")
        return AdapterResult(result="ok", message=f"客户端已登录，今日{'已' if state.get('signed') else '未'}签到",
                             detail={"today_checked_in": bool(state.get("signed"))})

    def _checkin(self) -> AdapterResult:
        if not self._ready():
            return AdapterResult(result="failed", code="not_ready", message=f"{self.platform_name} 的界面没加载出来，请看截图")
        wall = self._login_wall()
        if wall:
            return wall
        if (miss := self._run_steps()) is not None:
            return miss
        state = self._state()
        if state is None:
            return AdapterResult(result="no_entry", message=f"{self.platform_name} 的定位配置没有状态判据，无法确认签到结果")
        if state.get("signed"):
            return AdapterResult(result="already", message=self.keywords.get("already", "今日已签到"))
        if self.dry_run:
            return AdapterResult(result="dry_run", message="dry_run：界面上未签到，没有点击领取")
        btn = state.get("btn") or None
        if not btn:
            # 弹窗路径没有入口：有任务面板兜底就先走兜底，兜底也不行再如实报「没有入口」
            fallback = self._fallback_checkin()
            if fallback is not None:
                if fallback.result in ("ok", "already"):
                    return fallback
                return AdapterResult(result="failed", code="client_no_entry",
                                     message="界面里没有签到入口（活动可能已结束或改版），"
                                             f"任务面板兜底也没成功：{fallback.message}", detail=fallback.detail)
            return AdapterResult(result="failed", code="client_no_entry",
                                 message="界面里没有签到入口（活动可能已结束或改版），请看截图")
        self._page.click(btn["x"], btn["y"])
        elapsed = 0
        for delay in READBACK_SECONDS:
            if delay > elapsed:
                self._sleep(delay - elapsed)
                elapsed = delay
            after = self._state() or {}
            if after.get("signed"):
                return AdapterResult(result="ok", writes=1, message=self.keywords.get("success", "签到成功（已回读确认）"))
            text = str(after.get("text") or "")
            if any(word in text for word in (self.keywords.get("fail") or [])):
                return AdapterResult(result="failed", code="client_rejected", writes=1,
                                     message=f"平台提示没签成：{text[:120]}")
        fallback = self._fallback_checkin()
        if fallback is not None:
            if fallback.result == "ok":
                fallback.writes = max(int(fallback.writes or 0), 1)
                fallback.message += "（弹窗没回读到结果，改走任务面板兜底）"
                return fallback
            if fallback.result == "already":
                return AdapterResult(result="ok", writes=1, message="签到成功（弹窗没回读到，任务面板兜底显示今日已签到）")
        suffix = f"；任务面板兜底也没成功：{fallback.message}" if fallback is not None else ""
        return AdapterResult(result="cooldown", code="unconfirmed", writes=1, retry_after=120,
                             message="已点击领取，但回读没确认到账（可能弹窗没关或界面没刷新），稍后自动确认" + suffix)

    def _fallback_cfg(self) -> dict:
        fb = self.spec.get("fallback")
        return fb if isinstance(fb, dict) else {}

    def _fallback_checkin(self) -> AdapterResult | None:
        """弹窗路径走不通时的兜底：账号菜单 →「免费用豆包工作」→「每日签到」卡片。"""
        fb = self._fallback_cfg()
        if not fb:
            return None
        name = fb.get("name") or "任务面板"
        state, failed = self._open_account_menu()
        if failed:
            return AdapterResult(result="failed", code="client_fallback",
                                 message=f"打不开账号菜单，进不了{name}：{failed.message}")
        entry = fb.get("entry_text") or ["免费用豆包工作"]
        if not self._page.click_text(list(entry)):
            return AdapterResult(result="failed", code="client_fallback",
                                 message=f"账号菜单里找不到「{entry[0]}」入口（客户端可能改版了），请看截图")
        page = self._connect_extra(fb.get("url_match") or "", float(fb.get("target_timeout") or 20.0))
        if page is None:
            return AdapterResult(result="failed", code="client_fallback",
                                 message=f"没等到{name}页面打开（客户端可能改版或响应慢），请看截图")
        self._extra_pages.append(page)
        self._shot_page = page
        script = fb.get("card_state_js") or ""
        if not script:
            return AdapterResult(result="failed", code="client_fallback", message=f"{name}没有配置卡片判据")
        deadline = time.monotonic() + float(fb.get("card_timeout") or 30.0)
        card = None
        while True:
            try:
                card = page.eval(script)
            except cdp.CdpError:
                card = None
            if isinstance(card, dict) and card.get("found"):
                break
            if time.monotonic() >= deadline:
                return AdapterResult(result="failed", code="client_fallback",
                                     message=f"{name}里没找到「每日签到」卡片（客户端可能改版了），请看截图")
            self._sleep(0.8)
        if card.get("done"):
            return AdapterResult(result="already", message="任务面板显示今日已签到")
        btn = card.get("btn") or None
        if not isinstance(btn, dict) or not _is_box(btn):
            return AdapterResult(result="failed", code="client_fallback",
                                 message="任务面板的签到卡片没有可点的按钮（客户端可能改版了），请看截图")
        page.click(btn["x"], btn["y"])
        wait = float(fb.get("wait_after_click") or 2.5)
        if wait:
            self._sleep(wait)
        try:
            after = page.eval(script)
        except cdp.CdpError:
            after = None
        if isinstance(after, dict) and after.get("done"):
            return AdapterResult(result="ok", writes=1, message=f"已通过{name}的「每日签到」卡片签到")
        return AdapterResult(result="failed", code="client_fallback", writes=1,
                             message="点了任务面板的签到按钮但页面没变化（可能客户端改版或网络慢），请看截图")

    def _balance(self) -> AdapterResult:
        script = self.spec.get("balance_js")
        if not script:
            return AdapterResult(result="no_entry",
                                 message=f"{self.platform_name} 的客户端通道读不到余额，按本地流水记账")
        if not self._ready():
            return AdapterResult(result="failed", code="not_ready", message=f"{self.platform_name} 的界面没加载出来，请看截图")
        wall = self._login_wall()
        if wall:
            return wall
        if (miss := self._run_steps(self.spec.get("balance_steps") or [])) is not None:
            return miss
        value = self._page.eval(script)
        points = _number(value)
        if points is None:
            return AdapterResult(result="failed", code="client_error", message="余额读不到，客户端可能改版了，请看截图")
        return AdapterResult(result="ok", points_after=points, message="余额查询成功", detail={"points": points})


class VisitClientAdapter(DomClientAdapter):
    """打开客户端并确认已登录（flow=visit）：登录即发放的平台，或只读余额的客户端。

    界面上没有签到 / 领取按钮：checkin 只确认当天客户端已登录——本次由接管拉起记 ok，
    本来就在运行记 already；read_only=true 的客户端 checkin 如实回 unsupported（只读余额，不参与签到）。
    配置字段沿用 dom 的 ready_js / ready_timeout / state_js（返回 {account} 可自检登录态）/ steps /
    balance_steps / balance_js，另加 read_only。
    """

    def _logged_in(self, steps=None) -> tuple[str, AdapterResult | None]:
        if not self._ready():
            return "", AdapterResult(result="failed", code="not_ready",
                                     message=f"{self.platform_name} 的界面没加载出来，请看截图")
        wall = self._login_wall()
        if wall:
            return "", wall
        if steps is not None:
            if steps and (miss := self._run_steps(steps)) is not None:
                return "", miss
        elif self.steps and (miss := self._run_steps()) is not None:
            return "", miss
        if not self.state_js:
            return "", None
        state = self._state()
        if state is None:
            return "", AdapterResult(result="failed", code="client_error",
                                     message="登录态判据没有返回对象，客户端可能改版了，请看截图")
        account = str(state.get("account") or "").strip()
        if not account:
            return "", AdapterResult(result="no_session", session_valid=False, code="client_login",
                                     message=f"{self.platform_name} 客户端界面看不到登录账号，请在客户端里登录")
        return account, None

    def _probe(self) -> AdapterResult:
        _account, failed = self._logged_in()
        if failed:
            return failed
        return AdapterResult(result="ok", message=f"客户端已登录（{self.platform_name}）")

    def checkin(self) -> AdapterResult:
        if self.spec.get("read_only"):
            # 只读余额的客户端不参与签到：不接管、不拉起客户端，也不装作成功
            return AdapterResult(result="unsupported",
                                 message=f"{self.platform_name} 的客户端通道只读余额，不参与签到",
                                 detail={"channel": self.channel})
        return super().checkin()

    def _checkin(self) -> AdapterResult:
        _account, failed = self._logged_in()
        if failed:
            return failed
        if bool(getattr(self._session, "launched", False)):
            return AdapterResult(result="ok",
                                 message=f"已启动 {self.platform_name} 并确认登录（每日登录积分随登录发放）")
        return AdapterResult(result="already",
                             message=f"{self.platform_name} 客户端已登录（每日登录积分随登录发放，今日登录已确认）")

    def _balance(self) -> AdapterResult:
        script = self.spec.get("balance_js") or ""
        if not script:
            return AdapterResult(result="no_entry",
                                 message=f"{self.platform_name} 的客户端通道读不到余额，按本地流水记账")
        _account, failed = self._logged_in(self.spec.get("balance_steps") or [])
        if failed:
            return failed
        points = _number(self._page.eval(script))
        if points is None:
            return AdapterResult(result="failed", code="client_error", message="余额读不到，客户端可能改版了，请看截图")
        return AdapterResult(result="ok", points_after=points, message="余额查询成功", detail={"points": points})


def _is_box(value) -> bool:
    if not isinstance(value, dict):
        return False
    return all(isinstance(value.get(k), (int, float)) and not isinstance(value.get(k), bool) for k in ("x", "y"))


def _present_js(selector: str) -> str:
    return f"!!document.querySelector({json.dumps(selector)})"


def _int(value) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _number(value) -> int | None:
    """余额脚本的返回值：数字（或带千分位的数字串）四舍五入成整数；别的形状算读不到。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(round(value))
    if isinstance(value, str) and value.strip():
        try:
            return int(round(float(value.replace(",", "").strip())))
        except ValueError:
            return None
    return None


def _js_error(text: str, writes: int = 0) -> AdapterResult:
    """页面里的接口抛了错：像登录问题的按登录失效处理，其余原样带出来。"""
    low = text.lower()
    if any(word in low for word in _SESSION_WORDS):
        return AdapterResult(result="no_session", session_valid=False, code="client_session", writes=writes,
                             message="客户端里的登录已失效，请在客户端里重新登录")
    return AdapterResult(result="failed", code="client_error", writes=writes, message=f"客户端接口报错：{text[:160]}")
