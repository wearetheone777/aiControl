"""通道选择：一个账号的动作走哪条通道，以及走不通时怎么回退。

四条通道，后三条都用本机客户端（宿主不支持时自动排除，见 services/host.py）：
  http  用账号库里保存的凭据直接调平台接口（P1 起的适配器）；
  rpc   让运行中的 WorkBuddy 客户端用它自己的登录态代发请求（wbipc），不接触凭据；
  cdp   带调试端口接管客户端，在它的界面里调它自己的签到接口，每次截图留证；
  gui   按窗口比例坐标 / 无障碍树文字点击（底层能力已有，还没有接具体客户端）。

每个账号可以指定通道（accounts.channel），默认 auto：
  · 平台只有客户端通道（C 级）→ 直接用它；
  · 平台有 HTTP 适配器 → 先走 HTTP。遇到登录失效、渠道拦截、没填凭据这三种结果时，
    - 账号根本没填凭据：改走客户端（不然这个账号什么都做不了）；
    - 其余情况要用户打开"HTTP 走不通时改走本机客户端"（默认关）才回退。
  冷却、普通失败不回退：那是网络或平台的问题，客户端走一样的网络；也不借回退做"失败重试"。
回退只切换一次、后期的动作都留在切过去的通道上，并把原先那条通道的结论记在 detail["fallback_from"]。
"""
from __future__ import annotations

import base64
import json

from .. import db, security
from ..adapters.base import AdapterResult, BaseAdapter
from ..adapters import browser as browser_adapters
from ..adapters import client as client_adapters
from ..adapters import doubao_browser as doubao_browser_adapter
from ..adapters import credentials as credentials_owner
from ..adapters.factory import REAL_ADAPTERS, custom_template, is_mock_credential
from ..adapters.factory import get_adapter
from ..adapters.registry import custom_keys
from ..adapters import registry
from ..adapters.workbuddy import WorkBuddyRpcAdapter
from ..channels import ChannelError, clients, evidence, keys, procs, takeover
from ..channels import browser as browser_channel
from ..channels import gui as gui_channel
from ..switcher import sync as switcher_sync
from . import host, proxy_service

AUTO = ""
# 「只认 aiControl 自己登录的会话」的平台：这些平台上粘贴 / 导入来的凭据一律只读（session_source=import），
# 不由 aiControl 续期；其它平台粘贴来的凭据一直由 aiControl 续期（F16）。来源判定见 services/session_source.py
ORIGIN_WHITELIST_PLATFORMS = ("workbuddy",)
CHANNEL_NAMES = {"http": "HTTP 接口", "rpc": "客户端代发", "cdp": "客户端接管", "gui": "界面点击",
                 "browser": "浏览器"}
# HTTP 通道的这几种结果，改走本机客户端还有戏
FALLBACK_RESULTS = ("channel_blocked", "no_session", "no_credential")
# 备用通道"现在用不了"的结果码：换下一条备用通道，都不行就回到 HTTP 的结论
UNUSABLE_CODES = ("rpc_unavailable", "client_missing", "unsupported_host", "running_no_port", "launch_failed",
                  "port_timeout", "no_page", "not_ready", "channel_unsupported",
                  "browser_not_installed", "browser_launch_failed", "browser_setup_failed", "browser_fetch_failed",
                  "browser_closed", "browser_login_required")
# 这些平台的签到写接口缺前端签名，裸 HTTP 会被网关按 710010702 拒，反复裸写还会把整个会话拖成「受限」
# （社区排查见 THIRD-PARTY-NOTICES 的 NOTE-04）。签到先用官方活动页点击（页面自己带签名），
# 浏览器通道用不了才退回 HTTP；只读动作（probe / balance）照旧走 HTTP。
CLICK_FIRST = ("doubao",)
AUTO_HINT = ("有 HTTP 适配器的平台先走 HTTP；只有客户端通道的平台直接用客户端。"
             "账号没填凭据时自动改走本机客户端，其余情况在「桌面能力」里打开回退开关才回退。")
# 写进签到记录 channel 列的通道 key（'' 表示这次没记出来，面板显示"未记录"）
CHANNEL_KEYS = ("http", "rpc", "cdp", "gui", "browser", "mock", "none")


def actual_channel(adapter) -> str:
    """这次动作实际走的通道 key。

    ChainedAdapter 回退后 active 已经指向切过去的那条，所以顺着 active 取。
    不直接信 adapter.channel：百度搭子把 self.channel 用作凭据里的分发渠道（请求头要带），
    跟"走哪条通道"不是一回事。adapter 在 build() 里打上 channel_key；测试替身没有就按
    channel 属性回落，只认已知通道白名单，认不出来返回空串（面板显示"未记录"）。
    """
    if isinstance(adapter, ChainedAdapter):
        return actual_channel(adapter.active)
    key = str(getattr(adapter, "channel_key", "") or "")
    if key in CHANNEL_KEYS:
        return key
    legacy = str(getattr(adapter, "channel", "") or "")
    return legacy if legacy in CHANNEL_KEYS else ""


class BlockedAdapter(BaseAdapter):
    """账号指定的通道在这台宿主上用不了：每个动作都如实说明原因。配置问题，补跑不再重试。"""

    channel = "none"
    channel_key = "none"
    verified = False
    capabilities = ()

    def __init__(self, platform_key: str, code: str, message: str):
        super().__init__()
        self.platform_key, self.platform_name = platform_key, platform_key
        self.code, self.message = code, message

    def _blocked(self) -> AdapterResult:
        return AdapterResult(result="failed", code=self.code, message=self.message)

    probe = checkin = balance = _blocked


class ChainedAdapter:
    """HTTP 优先，必要时切到备用通道。probe / checkin / balance 会触发切换，其余动作一律走 HTTP。

    allow=False 时只记录不切换：账号有凭据而回退开关没开，结论就停在 HTTP 那条通道上。
    browser_backups 是浏览器备用通道（§3.7）：HTTP 返回 needs_browser 时启用，
    与本机客户端那条链无关（浏览器用自己的 profile，不会打断正在用的客户端）。
    """

    def __init__(self, primary: BaseAdapter, backups: list, allow: bool = True,
                 browser_backups: list | None = None, allow_browser: bool = True, checkin_first=None):
        self.primary = self.active = primary
        self._backups = list(backups)
        self._browser_backups = list(browser_backups or [])
        self.allow = allow
        self.allow_browser = allow_browser
        self._checkin_first = checkin_first
        self.history: list[dict] = []

    def __getattr__(self, name):
        return getattr(self.active, name)          # channel、platform_name、capabilities…… 都跟着当前通道走

    def _try_checkin_first(self) -> AdapterResult | None:
        """签到先走官方页面点击（签名由页面自己生成）；这条通道用不了时返回 None，交回默认链。

        用不了 = 抛错，或结果是 UNUSABLE_CODES（浏览器没装 / 起不来 / 身份设置失败 / 页面停在登录页）。
        平台明确拒绝（710010702）、已签、成功都直接作为结论返回，不再补发裸 HTTP 写请求。
        """
        candidate = None
        try:
            candidate = self._checkin_first()
            out = candidate.checkin()
        except Exception as e:                 # 备用通道自己出错：记下来换默认链，不掩盖 HTTP 的结论
            self.history.append({"channel": getattr(candidate, "channel", "?"),
                                 "code": getattr(e, "code", type(e).__name__), "message": str(e)[:160]})
            release = getattr(candidate, "_release", None)
            if release is not None:
                release()
            return None
        if out.result == "failed" and out.code in UNUSABLE_CODES:
            self.history.append({"channel": candidate.channel, "code": out.code, "message": out.message[:160]})
            return None
        self.active = candidate
        out.detail.setdefault("channel", candidate.channel)
        out.detail["preferred_channel"] = candidate.channel
        if self.history:
            out.detail["fallback_failed"] = list(self.history)
        return out

    def _chain(self, method: str) -> AdapterResult:
        if method == "checkin" and self._checkin_first is not None:
            out = self._try_checkin_first()
            if out is not None:
                return out
        first = getattr(self.active, method)()
        client_ok = first.result in FALLBACK_RESULTS and self.allow
        browser_ok = first.needs_browser and self.allow_browser
        if not client_ok and not browser_ok:
            if self.history:                      # 先试过的那条通道为什么没用，如实记在结论里
                first.detail.setdefault("fallback_failed", list(self.history))
            return first
        candidates = (self._backups + self._browser_backups) if client_ok else list(self._browser_backups)
        while candidates:
            candidate = None
            try:
                candidate = candidates.pop(0)()
                out = getattr(candidate, method)()
            except Exception as e:                 # 备用通道自己出错：记下来换下一条，不掩盖 HTTP 的结论
                self.history.append({"channel": getattr(candidate, "channel", "?"),
                                     "code": getattr(e, "code", type(e).__name__), "message": str(e)[:160]})
                # 客户端通道可能已经把客户端拉起来了：异常穿出时也要放掉，别留一个开着调试端口的进程
                release = getattr(candidate, "_release", None)
                if release is not None:
                    release()
                continue
            if out.result == "failed" and out.code in UNUSABLE_CODES:
                self.history.append({"channel": candidate.channel, "code": out.code, "message": out.message[:160]})
                continue
            self.active = candidate
            out.detail["fallback_from"] = {"channel": self.primary.channel, "result": first.result, "code": first.code,
                                           "message": first.message[:160]}
            out.detail.setdefault("channel", candidate.channel)
            return out
        if self.history:
            first.detail["fallback_failed"] = list(self.history)
        return first

    def probe(self) -> AdapterResult:
        return self._chain("probe")

    def checkin(self) -> AdapterResult:
        return self._chain("checkin")

    def balance(self) -> AdapterResult:
        return self._chain("balance")


# ---------------------------------------------------------------- 目录
def _specs(platform: str, channel: str) -> list[dict]:
    return [spec for spec in clients.for_platform(platform)
            if spec.get("channel") == channel and host.capable(channel)]


def rpc_spec(platform: str) -> dict | None:
    """声明了 wbipc 的客户端配置；宿主不支持代发时返回 None。"""
    if not host.capable("rpc"):
        return None
    return next((spec for spec in clients.for_platform(platform) if spec.get("rpc") == "wbipc"), None)


def cdp_spec(platform: str) -> dict | None:
    if not host.capable("cdp"):
        return None
    return next(iter(_specs(platform, "cdp")), None)


def has_http(platform: str) -> bool:
    return platform in REAL_ADAPTERS or platform in custom_keys()


def _has_browser_click(platform: str) -> bool:
    """这个平台有没有内置的浏览器点击适配器（豆包：官方活动页点原生签到按钮）。"""
    return platform == doubao_browser_adapter.DoubaoClickAdapter.platform_key


def options(platform: str) -> list[dict]:
    """这个平台的账号在这台宿主上能选哪些通道。面板的"签到通道"下拉据此渲染。"""
    out = [{"key": AUTO, "label": "自动", "hint": AUTO_HINT, "available": True, "reason": ""}]
    out.append({"key": "http", "label": CHANNEL_NAMES["http"], "hint": "用账号库里保存的凭据直接调平台接口",
                "available": has_http(platform),
                "reason": "" if has_http(platform) else "这个平台还没有 HTTP 适配器，只能经本机客户端"})
    if custom_template(platform) is not None or _has_browser_click(platform):
        installed = browser_channel.installed()
        hint = ("用系统 Edge / Chrome 打开站点、带着浏览器登录态调接口；站点只认浏览器会话时用"
                if custom_template(platform) is not None else
                "在官方活动页里用无头 Edge / Chrome 点原生「立即签到」按钮（页面自己带签名），"
                "HTTP 被风控拒绝（710010702）时用")
        out.append({"key": "browser", "label": CHANNEL_NAMES["browser"],
                    "hint": hint,
                    "available": host.capable("browser_fallback") and installed,
                    "reason": "" if host.capable("browser_fallback") and installed
                              else ("这台设备不支持浏览器通道" if not host.capable("browser_fallback")
                                    else "这台机器上没有 Edge / Chrome")})
    unsupported = "这台设备不支持接管桌面客户端：桌面安装包或浏览器模式才可用"
    for spec in clients.for_platform(platform):
        channel = spec.get("channel") or "cdp"
        if channel == "cdp":
            out.append({"key": "cdp", "label": f"{CHANNEL_NAMES['cdp']}（{spec['name']}）",
                        "hint": (spec.get("note") or "") + ("定位配置来自公开实现，没有对着真实客户端核对过。"
                                                            if not spec.get("verified") else ""),
                        "available": host.capable("cdp"),
                        "reason": "" if host.capable("cdp") else unsupported,
                        "verified": bool(spec.get("verified"))})
        if spec.get("rpc") == "wbipc":
            out.append({"key": "rpc", "label": CHANNEL_NAMES["rpc"],
                        "hint": f"让运行中的 {spec['name']} 客户端用它自己的登录态发请求；用的是客户端里当前登录的账号",
                        "available": host.capable("rpc"), "reason": "" if host.capable("rpc") else unsupported})
    return out


def check_choice(platform: str, channel: str) -> None:
    """账号要指定的通道是否可选；不可选时抛 ValueError。"""
    if channel == AUTO:
        return
    hit = next((item for item in options(platform) if item["key"] == channel), None)
    if hit is None:
        raise ValueError(f"这个平台不能用「{CHANNEL_NAMES.get(channel, channel)}」通道")
    if not hit["available"]:
        raise ValueError(hit["reason"] or f"这台设备不支持「{CHANNEL_NAMES[channel]}」通道")


class _LazyRpc:
    """第一次发请求时才去读通道描述文件：客户端没在运行时得到的是"通道用不了"的结果，而不是构造适配器时就抛异常。"""

    def __init__(self):
        self._client = None

    def http(self, *args, **kwargs):
        if self._client is None:
            self._client = keys.WbipcClient(*keys.load_endpoint())
        return self._client.http(*args, **kwargs)


def _externally_managed(credential) -> bool:
    """从外部工具（wb2api 等）收编来的会话：续期归外部工具，aiControl 不抢轮换令牌。"""
    try:
        from ..switcher import renew
        return renew.externally_managed(credential)
    except Exception:
        return False


def _client_pointer(credential) -> bool:
    """凭据是不是本机客户端 auth 文件 / 外部会话的只读指针（任意嵌套层）。

    MiniMax Code / Trae / Qoder 这类客户端会持续轮换 refreshToken，库里那份只是指针快照；
    aiControl 代刷会和客户端互相作废（2026-12-22 事故）。旧实现只把 authFile 当 WorkBuddy 的
    白名单条件，非 WorkBuddy 平台漏判成可续期（凭据到期接口因此把 #38 报成 auto）。
    """
    try:
        parsed = credential
        if isinstance(parsed, str):
            try:
                parsed = json.loads(parsed or "{}")
            except ValueError:
                return False
        return bool(credentials_owner.session_owner_markers(parsed))
    except Exception:
        return False


def _workbuddy_whitelist_ok(platform: str, credential_text: str) -> bool:
    """WorkBuddy 专属白名单：只有显式 session_owner=aiControl 且无外管/客户端指针的凭据才可刷新。

    其它平台保持既有归属判定（客户端管理 / externalSession），不因本改造改变行为。
    """
    if str(platform or "").lower() not in ORIGIN_WHITELIST_PLATFORMS:
        return True
    try:
        parsed = json.loads(credential_text)
    except ValueError:
        return False
    return credentials_owner.session_owner_allows_refresh(parsed)


def refresh_allowed_base(a) -> bool:
    """这个账号能不能由 aiControl 续期——只看凭据自己的来源与归属，不看「还有没有别的写者」。

    外部导入 / 外管 / 客户端 auth 文件 / 账号库与客户端快照共享会话 / 客户端正在登录同一账号，
    一律拒绝（只读探测与非刷新类任务照常）。白名单依据见 adapters/credentials.session_owner_of：
    凭据要显式带 session_owner=aiControl 且不带 externalSession / authFile。
    凭据来源类型（session_source：external / import 只读）同样在这里拒绝。
    写者占用检测（session_writers）判断「另一行是不是写者」时用的就是这一层，避免互相递归。
    """
    credential = security.decrypt(a["credential_ref"] or "").strip()
    has_credential = bool(credential)
    if not has_credential:
        return True
    if _client_pointer(credential):
        return False
    if not _workbuddy_whitelist_ok(a["platform"], credential):
        return False
    if _externally_managed(credential):
        return False
    if not _source_allows_refresh(a):
        return False
    return not switcher_sync.account_is_client_managed(a) and not switcher_sync.account_shares_client_session(a)


def refresh_allowed_for(a) -> bool:
    """这个账号此刻能不能由 aiControl 续期：基础归属允许，且同一账号没有另一个写者。

    单写多读：本库里还有一行会续同一账号、或外部目录（wb2api 的 auths/ 等）里有同 uid 的会话时，
    本处降级为只读——不续期，面板标「该账号有 N 个消费方，本处只读」。
    """
    if not refresh_allowed_base(a):
        return False
    return _no_writer_conflict(a)


def _no_writer_conflict(a) -> bool:
    """同一账号有没有另一个写者（session_writers.detect）；有则本处只读。"""
    from . import session_writers                 # 延迟导入：session_writers 反过来要用 refresh_allowed_base
    return not session_writers.detect(a)["conflict"]


def _source_allows_refresh(a) -> bool:
    """凭据来源类型允不允许续期（只读来源 external / import 在类型层面就没有 refresh）。"""
    from . import session_source                 # 延迟导入：session_source 依赖本模块的白名单常量
    return session_source.can_refresh(a)


def _terminal_revoked(a) -> bool:
    """这份凭据是否已被服务端吊销（终态）：是就不许适配器拿旧 refreshToken 自动换新，只能本人重登后重新导入。

    巡视与手动续期在 credential_service 里已经拒绝终态；这里是第三道闸——适配器内部在 accessToken 到期时
    自己发起的 refresh。判定失败（读不到台账等）按「不是终态」处理，不影响只读探测。
    """
    from . import credential_service             # 延迟导入：credential_service 反过来要用本模块的白名单
    if not a["credential_ref"]:
        return False
    try:
        return credential_service.terminal_revoked(a)
    except Exception:
        return False


# ---------------------------------------------------------------- 构造
def build(a, dry_run: bool = False):
    """给一个账号造适配器。所有"拿账号去跑动作"的地方都从这里拿，不要再直接调 factory.get_adapter。"""
    platform = a["platform"]
    preferred = a["channel"] if "channel" in a.keys() else AUTO
    credential = security.decrypt(a["credential_ref"])
    has_credential = bool(credential and credential.strip())
    label = f"{platform}-a{a['id']}"
    allow_refresh: bool | None = None

    def refresh_allowed() -> bool:
        """这个账号能不能由 aiControl 续期（白名单）：只有 session_owner=aiControl 且无外管 / 客户端指针才可。"""
        nonlocal allow_refresh
        if allow_refresh is None:
            allow_refresh = (not has_credential or (
                not _client_pointer(credential)
                and _workbuddy_whitelist_ok(platform, credential)
                and not _externally_managed(credential)
                and _source_allows_refresh(a)
                and not _terminal_revoked(a)
                and not switcher_sync.account_is_client_managed(a)
                and not switcher_sync.account_shares_client_session(a)
                and _no_writer_conflict(a)))
        return allow_refresh

    def http():
        # 模块级的 get_adapter：服务层测试在这里换成带回放器的工厂
        adapter = get_adapter(platform, credential=credential, dry_run=dry_run)
        adapter.account_id = a["id"]
        adapter.allow_refresh = refresh_allowed()
        adapter.channel_key = "http"      # 签到记录里记"实际走的通道"，不信 adapter.channel（见 actual_channel）
        _apply_account_proxy(adapter, a)
        return adapter

    def browser_adapter():
        if _has_browser_click(platform):
            out = doubao_browser_adapter.DoubaoClickAdapter(
                credential=credential, dry_run=dry_run, account_id=a["id"],
                evidence=lambda png, action: evidence.save(png, f"{label}-{action}"))
            out.channel_key = "browser"
            return out
        template = custom_template(platform)
        if template is None:
            return BlockedAdapter(platform, "channel_unsupported",
                                  f"{platform} 没有可复用的请求模板，浏览器通道暂不可用")
        out = browser_adapters.BrowserSiteAdapter(
            credential=credential, dry_run=dry_run, template=template, platform_key=platform,
            platform_name=registry.platform_name(platform), account_id=a["id"])
        out.channel_key = "browser"
        return out

    def cdp_adapter(spec: dict):
        out = client_adapters.build(spec, credential=credential, dry_run=dry_run, alias=a["alias"],
                             evidence=lambda png, action: evidence.save(png, f"{label}-{action}"),
                             takeover_factory=lambda s: takeover.Takeover(s, restart_running=host.flag("channel_restart")))
        out.channel_key = spec.get("channel") or "cdp"
        return out

    def rpc_adapter():
        out = WorkBuddyRpcAdapter(rpc=_LazyRpc(), dry_run=dry_run)
        out.channel_key = "rpc"
        return out

    if preferred == "http":
        return http()
    if preferred == "browser":
        try:
            check_choice(platform, preferred)
        except ValueError as e:
            return BlockedAdapter(platform, "channel_unsupported", str(e))
        return browser_adapter()
    if preferred in CHANNEL_NAMES:
        try:
            check_choice(platform, preferred)
        except ValueError as e:
            return BlockedAdapter(platform, "channel_unsupported", str(e))
        if preferred == "rpc":
            return rpc_adapter()
        return cdp_adapter(_specs(platform, preferred)[0])
    backups: list = []
    if rpc_spec(platform) is not None:
        backups.append(rpc_adapter)
    for spec in _specs(platform, "cdp"):
        backups.append(lambda spec=spec: cdp_adapter(spec))
    browser_backups: list = []
    if (custom_template(platform) is not None or _has_browser_click(platform)) \
            and host.capable("browser_fallback") and browser_channel.installed():
        browser_backups.append(browser_adapter)
    if not has_http(platform):
        # C 级平台：没有 HTTP 适配器，只能靠客户端；客户端也没有时照旧返回"尚未实装"
        if backups:
            return backups[0]()
        if browser_backups:
            return browser_backups[0]()
        return http()
    if not backups and not browser_backups:
        return http()
    allow = not has_credential or host.flag("channel_fallback")
    # 演示凭据（{"mock": true}）走的是演示适配器，没有真实签到可点，别去开浏览器
    checkin_first = (browser_backups[0] if platform in CLICK_FIRST and has_credential and browser_backups
                     and not is_mock_credential(credential, strict=True) else None)
    # checkin_first 已经试过浏览器点击：默认链就不必在 HTTP 被拒后再点一次（allow_browser=False）
    return ChainedAdapter(http(), backups, allow=allow, browser_backups=browser_backups, checkin_first=checkin_first,
                          allow_browser=checkin_first is None)


def http_adapter(a, dry_run: bool = False, transport=None):
    """不管账号选的是哪条签到通道，都造一个 HTTP 适配器（积分详情等只读查询用）。

    账号哪怕签到走客户端接管 / 浏览器通道，只要账号库里有凭据，就能直接 HTTP 读平台余额；
    客户端当前登录的账号仍然遵守「续期只能有一方」：不主动续期。
    transport 供测试注入假上游（网关冷却测活用），真实调用一律留空。
    """
    platform = a["platform"]
    credential = security.decrypt(a["credential_ref"])
    has_credential = bool(credential and credential.strip())
    adapter = get_adapter(platform, credential=credential, dry_run=dry_run, transport=transport)
    adapter.account_id = a["id"]
    adapter.allow_refresh = (not has_credential or (
        _workbuddy_whitelist_ok(platform, credential)
        and _source_allows_refresh(a)
        and not _terminal_revoked(a)
        and _no_writer_conflict(a)
        and not switcher_sync.account_is_client_managed(a)
        and not _externally_managed(credential)
        and not switcher_sync.account_shares_client_session(a)))
    adapter.channel_key = "http"
    if transport is None:
        _apply_account_proxy(adapter, a)
    return adapter


def _wire_proxy_health(client, proxy_id: int) -> None:
    """给 HTTP 适配器客户端的 request 包一层：请求成败回报给代理健康状态（不改变返回值 / 异常形态）。"""
    original = getattr(client, "request", None)
    if not callable(original) or getattr(client, "_aic_proxy_health_pid", None) == proxy_id:
        return

    def wrapped(*args, **kwargs):
        try:
            reply = original(*args, **kwargs)
        except Exception as e:
            proxy_service.report_result(proxy_id, False, f"{type(e).__name__}: {e}")
            raise
        proxy_service.report_result(proxy_id, True)
        return reply

    try:
        client.request = wrapped
        client._aic_proxy_health_pid = proxy_id
    except (AttributeError, TypeError):
        pass          # 客户端对象不允许挂属性（只读 / __slots__）：不接线，退回原有行为


def _apply_account_proxy(adapter, a) -> None:
    """HTTP 适配器按账号绑定代理；客户端 / 浏览器通道由各自宿主网络配置决定。

    同一代理被多个账号绑定时按共享语义使用，并在运行日志标注一次，提醒带会话 Cookie 的代理可能互相干扰。
    """
    url = proxy_service.for_account(a)
    client = getattr(adapter, "http", None)
    if url and client is not None and hasattr(client, "set_proxy"):
        client.set_proxy(url)
        try:
            proxy_id = int(a["proxy_id"])
        except (KeyError, IndexError, TypeError, ValueError):
            proxy_id = None
        if proxy_id is not None:
            _wire_proxy_health(client, proxy_id)
            proxy_service.note_shared_usage(proxy_id)


def describe(a) -> dict:
    """账号概况里的通道信息：指定了哪条、能选哪些。"""
    preferred = a["channel"] if "channel" in a.keys() else AUTO
    return {"preferred": preferred, "label": "自动" if not preferred else CHANNEL_NAMES.get(preferred, preferred),
            "options": options(a["platform"])}


def save_choice(account_id: int, channel: str) -> dict:
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    if not row:
        raise LookupError(account_id)
    check_choice(row["platform"], channel)
    db.update("accounts", account_id, {"channel": channel})
    return describe(db.one("SELECT * FROM accounts WHERE id = ?", (account_id,)))


def gui_client_pids() -> set[int]:
    """已登记桌面客户端的进程 PID：界面点击只能作用在它们自己的窗口上。"""
    names = [name for spec in clients.all().values() for name in (spec.get("process") or [])]
    return {int(pid) for pid in procs.pids_for(names) if pid}


def gui_window_owned(hwnd: int) -> bool:
    """这个窗口是不是已登记客户端进程自己的窗口（GetWindowThreadProcessId 校验归属）。"""
    pid = gui_channel.process_id(hwnd)
    return bool(pid) and pid in gui_client_pids()


def gui_windows(title: str = "") -> list[dict]:
    """面板的"界面点击"校准用：只列已登记客户端自己的顶层窗口。这台宿主不支持时如实返回空。"""
    if not host.capable("gui"):
        return []
    allowed = gui_client_pids()
    if not allowed:
        return []
    return [item for item in gui_channel.windows(title=title) if int(item.get("pid") or 0) in allowed]


def gui_test(hwnd: int, x: float, y: float, activate: bool) -> dict:
    """校准：按比例坐标点一下指定窗口并截图。

    activate 为真时先把窗口置前、用真实鼠标点（会动用户当前的焦点和鼠标，要已解锁的桌面）；
    否则把鼠标消息直接投给那个窗口，不动焦点，窗口被挡住也能点。
    """
    if not host.capable("gui"):
        raise ValueError("这台设备不支持界面点击")
    if not gui_window_owned(hwnd):
        raise ValueError("这个窗口不属于已登记的桌面客户端：界面点击只允许作用在客户端自己的窗口上")
    if activate:
        if not gui_channel.interactive():
            raise ValueError("当前不在已解锁的桌面会话里，点不了；锁屏或后台服务里不能用界面点击")
        if not gui_channel.foreground(hwnd):
            raise ValueError("没能把窗口置到前台：系统或安全软件拦住了，或者桌面被锁")
    try:
        point = gui_channel.click(hwnd, x, y, post=not activate)
    except ChannelError as e:
        raise ValueError(e.message) from None
    png = gui_channel.capture(hwnd)
    return {"point": list(point), "screenshot": "data:image/png;base64," + base64.b64encode(png).decode("ascii") if png else ""}
