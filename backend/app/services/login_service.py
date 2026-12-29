"""浏览器登录：起一个登录流程，拿到凭据后写进账号（新建，或覆盖指定账号的凭据）。

两种走法，取决于宿主（F100）：
  桌面 / 浏览器模式：后端自己拉起系统浏览器，面板轮询 GET /api/login/status；
  安卓壳（只有应用内登录页）：后端不拉浏览器，把地址交给原生壳打开（HostedLogin），壳把登录页的
  跳转和 Cookie 报回来（POST /api/login/complete，壳内直接走 bootstrap.login_report），
  后端巡检进度、落库后通知壳关登录页。两种走法的 status / cancel 响应同形，面板不用区分。
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import urllib.parse

from .. import config, db, security
from ..api import accounts as accounts_api
from ..adapters import local, registry, trae
from ..adapters.doubao import COOKIE_HOST as DOUBAO_COOKIE_HOST
from ..adapters.doubao import SESSION_COOKIES as DOUBAO_SESSION_COOKIES
from ..adapters.local import cookie_header
from ..logins import manager
from ..logins.base import FAILED, OK, PENDING, LoginError
from ..logins.browser import BrowserCookieFlow
from ..logins.dumate_qr import DumateQrFlow
from ..logins.huawei import HuaweiCloudLoginFlow
from ..logins.host import HostedCookieFlow, HostedLogin, normalize_cookies
from ..logins.minimax import MiniMaxDeviceFlow
from ..logins.qoder import QoderLoginFlow
from ..logins.raccoon import RaccoonLoginFlow
from ..logins.trae import TraeLoginFlow
from ..logins.installation import install_id
from ..logins.workbuddy import WorkBuddyLoginFlow
from ..logins.workbuddy_qr import WorkBuddyQrFlow
from . import auth, checkin_service as cs, credential_service as creds, device, runlog
from . import host as host_service

DUMATE_CONSOLE_URL = "https://console.bce.baidu.com/"
# 直接打开 console 里的搭子页不是登录页；登录入口在 bce 通行证，登录后回跳到 console 域。
DUMATE_URL = "https://login.bce.baidu.com/?redirect=" + urllib.parse.quote(DUMATE_CONSOLE_URL, safe="")
# 调 /api/dumate/* 需要 console 域会话 Cookie（bce-long-term-sessionid）；它只在访问过 console 域后才存在。
DUMATE_WANT = {"bce-user-info": "baidu.com", "bce-long-term-sessionid": "baidu.com"}
DUMATE_SETTLE_URLS = (
    "https://console.bce.baidu.com/",
    "https://console.bce.baidu.com/ai/#/app/dumate/overview",
)
DOUBAO_URL = "https://www.doubao.com/"
_SAFE_NAME = re.compile(r"[^0-9A-Za-z._-]+")
HOSTED = "webview"       # start 响应里 host 字段的值：这次登录由应用内登录页完成（空串 = 后端自己开浏览器）
HOSTED_HINT = "在应用内的登录页完成登录，登录完成后会自动回到面板"


class SessionNotFound(LookupError):
    """登录会话不存在或已经结束：只用来把「没有这个会话」和其他代码 bug 的 LookupError 区分开。"""


def _dumate_credential(cookies: list) -> dict:
    cookie, csrf = cookie_header(cookies)
    return {"cookie": cookie, "csrf": csrf}


def _doubao_credential(cookies: list) -> dict:
    """只留会话类 Cookie：签到接口要的就是这几条，不把整罐 Cookie 都存进账号库。"""
    cookie, _ = cookie_header([c for c in cookies if c.get("name") in DOUBAO_SESSION_COOKIES], DOUBAO_COOKIE_HOST, "")
    return {"cookie": cookie}


#: 别名里的身份后缀分隔符：<基础别名> · <平台给的标识>
IDENTITY_SEP = " · "
log = logging.getLogger(__name__)


def _identity_label(credential: dict) -> str:
    """凭据里平台给的账号标识（登录名 / realUserID）——都是平台返回的，取不到就空串。

    只认「平台明确给的账号标识」这两个既有字段：username（登录名）与 uid（realUserID）。
    """
    for key in ("username", "uid"):
        value = str((credential or {}).get(key) or "").strip()
        if value:
            return value
    return ""


def _alias_with_identity(alias: str, identity: str) -> str:
    """别名带可辨识后缀：<基础别名> · <平台给的标识>。

    没有标识就原样返回（不编造）；已经有后缀就换掉后缀那一段——换号后不会叠成两层后缀。
    """
    base = str(alias or "").strip()
    ident = str(identity or "").strip()
    if not base or not ident:
        return base
    head, sep, _tail = base.rpartition(IDENTITY_SEP)
    return f"{head if sep else base}{IDENTITY_SEP}{ident}"


def _profile_dir(platform: str, alias: str, account_id: int | None):
    """Cookie 类平台每个账号一个浏览器配置目录：下次还是这个账号时往往还登录着。
    别名里有文件名用不了的字符（中文、空格等）时目录名取它的哈希：否则所有中文别名都会落进同一个目录，
    后登录的账号一开窗口就是前一个账号的登录态。"""
    safe = alias.strip("._")[:40]
    if safe and not _SAFE_NAME.search(safe):
        name = safe
    elif alias:
        name = "alias-" + hashlib.sha1(alias.encode("utf-8")).hexdigest()[:12]
    else:
        name = f"account-{account_id}" if account_id else "default"
    return config.DATA_DIR / "browser-profiles" / platform / name


def _trae_taken_devices(account_id: int | None = None) -> set[str]:
    """其它 Trae 账号已经占用的设备号：一个设备号一天只能签一个账号，新登录要避开。"""
    taken: set[str] = set()
    for row in db.all("SELECT id, credential_ref FROM accounts WHERE platform = 'trae' AND status != 'deleted'"):
        if account_id is not None and str(row["id"]) == str(account_id):
            continue
        try:
            cred = json.loads(security.decrypt(row["credential_ref"]) or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(cred, dict) and cred.get("device_id"):
            taken.add(str(cred["device_id"]).strip())
    return taken


def _trae_device_identity(device_id: str, account_id: int | None = None) -> tuple[str, dict]:
    """Trae 浏览器登录的设备身份：撞号就同源衍生，衍生号配一套自己的设备密钥。

    本机客户端真机码被别的账号占用时，沿用同一个号当天必得 9095；改用同源衍生号（前缀不变、
    末 4 位递增）——不能退化成随机号（会被拒成 9074）。本机没有该号的客户端密钥时生成一套
    ECDSA P-256 密钥对随账号保存，新版 v3 续期签 DeviceProof 要用。
    """
    base = str(device_id or "").strip()
    taken = _trae_taken_devices(account_id)
    chosen = (trae.sibling_device_id(base, taken) or base) if base in taken else base
    material = local.trae_device_keys(chosen) if trae.is_device_id(chosen) else {}
    if not material and trae.is_device_id(chosen):
        material = {**trae.new_device_keypair(), "machine_id": install_id().replace("-", "")}
    return chosen, dict(material or {})


def build_flow(platform: str, options: dict | None = None, account_id: int | None = None, alias: str = "",
               in_app: bool = False):
    """造登录流程。in_app=True 走应用内登录页：不拉系统浏览器、不开浏览器窗口，登录页和 Cookie 都由宿主负责。"""
    meta = (registry.get_platform(platform) or {}).get("login") or {}
    if not meta:
        raise LoginError(f"{registry.platform_name(platform)} 不支持浏览器登录")
    options = options or {}
    edition = str(options.get("edition") or "cn")
    # 应用内登录页的流程不自己开浏览器：交给宿主的地址就是 self.url
    open_in_app = (lambda url: None) if in_app else None
    if platform == "badazi" and str(options.get("method") or "") == "qr":
        flow = DumateQrFlow()
        flow.platform = platform
        flow.account_id = account_id
        flow.alias = alias
        return flow
    if platform == "trae":
        asked = str(options.get("device_id") or "").strip()
        device_id, material = _trae_device_identity(asked, account_id)
        flow = TraeLoginFlow(device_id=device_id, device_material=material, open_browser=open_in_app) if in_app \
            else TraeLoginFlow(device_id=device_id, device_material=material)
        if device_id != asked:
            flow.hint = (f"设备号 {asked} 已被其它 Trae 账号占用，本次改用同源衍生设备号 {device_id}；"
                         "在浏览器里登录 Trae，登录完成后页面会自动跳回本机")
    elif platform == "badazi":
        dumate = dict(settle_urls=DUMATE_SETTLE_URLS, settle_cookie=("BDUSS", "baidu.com"))
        flow = HostedCookieFlow(DUMATE_URL, DUMATE_WANT, _dumate_credential, **dumate) if in_app else \
            BrowserCookieFlow(DUMATE_URL, _profile_dir(platform, alias, account_id), DUMATE_WANT,
                              _dumate_credential, **dumate)
    elif platform == "doubao":
        # 等到 sessionid 出现就算登录完成：签到要的就是这条会话 Cookie（参考实现：最少需要一个 sessionid 类 Cookie）
        want = {"sessionid": "doubao.com"}
        flow = HostedCookieFlow(DOUBAO_URL, want, _doubao_credential) if in_app else \
            BrowserCookieFlow(DOUBAO_URL, _profile_dir(platform, alias, account_id), want, _doubao_credential)
    elif platform in ("codearts", "officeace"):
        # 华为云授权码 + PKCE + DPoP：本机回环收回调，一次拿到整套凭据（两家只差 provider 参数）
        flow = HuaweiCloudLoginFlow(platform, open_browser=open_in_app)
    elif platform == "qoder":
        # 设备号优先用本机客户端自己的；没有就用这份安装的固定标识
        machine_id = options.get("machine_id") or local.qoder_machine_id(edition)
        flow = QoderLoginFlow(edition, machine_id=machine_id, open_browser=open_in_app) if in_app else \
            QoderLoginFlow(edition, machine_id=machine_id)
    elif platform == "xiaohuanxiong":
        # 浏览器 OAuth 回环（/code/authorize → 127.0.0.1 回调 → login_with_authorization_code 换 token）；
        # 应用内登录页那边拿不到本机回环，用粘贴 office-raccoon://auth/callback 链接这条路。
        flow = RaccoonLoginFlow(open_browser=open_in_app) if in_app else RaccoonLoginFlow()
    elif platform == "minimax":
        # aiControl 自己的设备授权（mcode-public + PKCE）：不借客户端登录态，避免一次性 refresh 互踢
        flow = MiniMaxDeviceFlow("intl" if edition in ("intl", "en", "international") else "cn",
                                 open_browser=open_in_app) if in_app else \
            MiniMaxDeviceFlow("intl" if edition in ("intl", "en", "international") else "cn")
    elif platform == "workbuddy":
        if str(options.get("method") or "") == "qr":
            # 扫码登录是纯 HTTP 流程：二维码直接在面板里显示，不打开浏览器
            flow = WorkBuddyQrFlow(edition)
        else:
            flow = WorkBuddyLoginFlow(edition, open_browser=open_in_app) if in_app else WorkBuddyLoginFlow(edition)
    else:
        raise LoginError(f"{registry.platform_name(platform)} 的浏览器登录还没有接上")
    # 每个平台都把 platform 标到流程上：写新账号时靠它落库（BrowserCookieFlow 没有类级默认值，漏设会入库空平台）
    flow.platform = platform
    flow.account_id = account_id
    flow.alias = alias
    return flow


def in_app_login() -> bool:
    """这台宿主用不用应用内登录页：安卓壳（能力矩阵 login_webview）且原生壳带 openLogin。"""
    return host_service.capable("login_webview") and device.supports("openLogin")


def _open_page(session: HostedLogin) -> bool:
    return device.open_login(session.session_id, json.dumps(session.describe(), ensure_ascii=False))


def _host_done(session: HostedLogin, status: str, message: str) -> None:
    device.login_done(session.session_id, status, message)


def _host_navigate(session: HostedLogin, url: str) -> None:
    device.login_navigate(session.session_id, url)


def _sweep() -> None:
    """宿主登录的结论会留在登记表里等面板来读；一直没人读的（弹窗早关了）过一阵就清掉。"""
    for session_id, flow in manager.entries():
        if getattr(flow, "expired", None) and flow.expired():
            manager.drop(session_id)


def _mark_create_new(flow, create_new: bool) -> None:
    """标记这次登录是否显式要求新建账号（落库时按它跳过同 uid 判重）。"""
    if create_new:
        flow.create_new_account = True


def start(platform: str, options: dict | None = None, account_id: int | None = None, alias: str = "",
          create_new: bool = False) -> dict:
    def build(in_app: bool = False):
        flow = (build_flow(platform, options, account_id, alias, in_app=True) if in_app
                else build_flow(platform, options, account_id, alias))
        _mark_create_new(flow, create_new)
        return flow

    if platform in ("badazi", "workbuddy") and str((options or {}).get("method") or "") == "qr":
        # 扫码登录是纯 HTTP 流程：二维码直接在面板里显示，不需要系统浏览器，也不需要应用内登录页
        flow = build(in_app=False)
        try:
            flow.start()
        except LoginError:
            flow.close()
            raise
        except Exception as e:
            flow.close()
            raise LoginError(f"登录流程启动失败：{type(e).__name__}: {e}") from None
        return {"session_id": manager.register(flow), "platform": platform, "kind": flow.kind,
                "url": "", "message": flow.hint, "expires_in": max(int(flow.deadline - time.time()), 0),
                "host": "", "callback": "", "cookie_urls": [],
                "qr": getattr(flow, "qr", ""), "qr_status": getattr(flow, "state", "")}
    in_app = in_app_login()
    if in_app and config.AUTH_MODE == "multi":
        # 应用内登录的落库发生在巡检线程 / 宿主报回线程，没有请求上下文：
        # 发起时必须已有有效写归属（管理员是 write_owner=管理员 id），缺失直接拒绝，不捕获 (None, None) 落到 owner_id=0。
        write_owner = db.write_owner()
        if write_owner is None or int(write_owner) <= 0:
            raise LoginError("多用户模式下缺少有效的用户归属，拒绝发起应用内登录")
    flow = build(in_app=in_app)
    try:
        flow.start()
    except LoginError:
        raise
    except Exception as e:
        flow.close()
        raise LoginError(f"登录流程启动失败：{type(e).__name__}: {e}") from None
    info = {"session_id": "", "platform": platform, "kind": flow.kind,
            "url": flow.url, "message": flow.hint, "expires_in": max(int(flow.deadline - time.time()), 0),
            # 应用内登录页（F100）用到的三项；后端自己开浏览器时为空，面板照旧
            "host": "", "callback": "", "cookie_urls": []}
    if flow.kind == "device":
        # 设备码：面板要把它单独显示出来让人照着确认，不能只塞在提示句里。
        # 只给设备码这一类流程加这个键——别的流程的响应形状一个字都不动。
        info["device_code"] = str(getattr(flow, "user_code", "") or "")
    if not in_app:
        info["session_id"] = manager.register(flow)
        return info
    _sweep()
    # 落库多半不在发起登录的那个请求里发生：巡检线程、宿主的报回线程都没有请求上下文。
    # 记下发起人的 owner 作用域，HostedLogin 每次问进度前照它重新绑定（multi 模式下不绑，账号会落到 owner_id=0）
    owner = db.current_owner(), db.current_write_owner()
    session = HostedLogin(flow, _write_account, _host_done, _host_navigate,
                          scope=lambda: db.owner_scope(owner[0], write_owner=owner[1]))
    info["session_id"] = session.session_id = manager.register(session)
    if _open_page(session):
        info.update(host=HOSTED, callback=session.callback, cookie_urls=session.cookie_urls)
        flow.hint = info["message"] = HOSTED_HINT
    elif flow.kind == "cookie":
        # Cookie 类平台的登录态只能从应用内登录页带回来：页面打不开就别让面板干等
        manager.drop(session.session_id)
        raise LoginError(f"应用内登录页没能打开：这台设备上 {registry.platform_name(platform)} 只能手填凭据")
    else:
        # 回跳到本机、设备授权轮询这两类在系统浏览器里一样能完成：退回"自己打开链接"
        runlog.warn("login", "应用内登录页没能打开，这次登录改为在浏览器里打开链接")
    session.watch()
    return info


def status(session_id: str) -> dict:
    """问一次进度。拿到凭据的那一次会顺便写进账号，并带上一次测试连接的结果。"""
    flow = manager.get(session_id)
    if flow is None:
        raise SessionNotFound(session_id)
    result = flow.poll()
    if result["status"] == PENDING:
        return result
    manager.drop(session_id)
    if result["status"] != OK or getattr(flow, "settled", False):
        # 失败的结论不写库；宿主登录的结论是巡检线程落过库的，这里只把它交给面板
        return result
    return _write_account(flow, result)


def _write_account(flow, result: dict) -> dict:
    """拿到凭据的结论写进账号（覆盖指定账号 / 同身份账号，或新建），带上一次测试连接的结果。
    响应里不带回凭据：它只进加密存储。"""
    if config.AUTH_MODE == "multi":
        # 落库入口守卫：没有有效写归属（None / 0）一律 403，绝不把账号写成 owner_id=0
        auth.require_owner_scope(db.write_owner())
    cred_json = json.dumps(result.pop("credential"), ensure_ascii=False)
    credential = creds.credential_fields(cred_json, default_owner=creds.OWNER_AICONTROL)
    name = flow.alias or result.get("label") or registry.platform_name(flow.platform)
    # 平台给的账号标识（登录名 / realUserID）：有就挂到别名后面，没有就不挂——不编造标识。
    # 只给显式开了 alias_identity 的平台改别名（注册表里登记）：别名是用户自己起的，
    # 别的平台不擅自改；MiniMax 开是因为同一台机器上常驻多个号，不带标识分不清谁是谁。
    identity = ""
    if (registry.get_platform(flow.platform) or {}).get("alias_identity"):
        identity = _identity_label(json.loads(cred_json) if cred_json else {})
        if not identity:
            # 身份未知：不伪造后缀（绝不把别的账号标识挂到这一行），但留一条可观测告警
            log.warning("MiniMax 身份待确认（账号 #%s）：凭据里没有平台给的 uid / username，别名不挂身份后缀",
                        flow.account_id or "新建")
    replacing = False
    if flow.account_id:
        replacing = True
        row = db.one("SELECT alias, status FROM accounts WHERE id = ?", (flow.account_id,))
        if row is not None and str(row["status"] or "") == "deleted":
            # 回收站里的账号一个字节都不改：凭据、别名、状态全部保持原样
            # （免得一次重授权把删掉的账号悄悄复活，或者给它挂上新别名）
            return {"status": FAILED,
                    "message": "这个账号在回收站里，没有改动它：要重新授权请先把它恢复出来"}
        fields = {**credential, "status": "active"}
        # 换过凭据要刷新 credential_issued_at：当天旧终态（inactive / failed 等）靠它判断可重跑
        alias = _alias_with_identity(str(row["alias"] or name) if row is not None else name, identity)
        if alias and alias != (str(row["alias"]) if row is not None else ""):
            fields["alias"] = alias
        db.update("accounts", flow.account_id, fields)
    else:
        # 与 api/accounts.py 手动添加 / 批量导入同口径：同平台身份字段（uid 等）相同即同一个账号。
        # 重登拿到的是一条全新会话，不能静默新建第二个账号，否则新旧凭据并存、旧的 external 只读号会碍事。
        # 显式选择「新建账号」时跳过判重，仍允许同 uid 并存（例如刻意给同一账号配独立会话）。
        existing = None if getattr(flow, "create_new_account", False) else accounts_api._find_identity_duplicate(
            flow.platform, json.loads(cred_json))
        if existing is not None:
            replacing = True
            result["replaced"] = True
            flow.account_id = existing
            row = db.one("SELECT alias, status FROM accounts WHERE id = ?", (existing,))
            fields = {**credential, "status": "active"}
            alias = _alias_with_identity(str(row["alias"] or name) if row is not None else name, identity)
            if alias and alias != (str(row["alias"]) if row is not None else ""):
                fields["alias"] = alias
            db.update("accounts", existing, fields)
        else:
            flow.account_id = db.insert("accounts", {
                "platform": flow.platform, "alias": _alias_with_identity(name, identity), "status": "active",
                **credential, "created_at": db.now()})
    if replacing:
        # 换凭据后原来的客户端快照绑定很可能已是旧会话：清掉绑定，避免误判新会话与快照共享 /
        # 被客户端托管（F143 刷新白名单）；需要切号时用户重新建档即可。
        db.execute("DELETE FROM account_profiles WHERE account_id = ?", (flow.account_id,))
    result["account"] = cs.account_overview(flow.account_id)
    try:
        result["probe"] = creds.probe_account(flow.account_id)
    except Exception as e:                      # 测试连接只是附带信息，失败不影响"已写入"
        result["probe"] = {"ok": False, "result": "failed", "message": f"{type(e).__name__}: {e}"}
    return result


def host_complete(session_id: str, url: str, cookies=None) -> dict:
    """宿主把登录页的当前地址和 Cookie 快照交回来（安卓壳：bootstrap.login_report；也可走接口）。
    回给宿主的只有进度：凭据只进加密存储。"""
    flow = manager.get(session_id)
    if flow is None:
        raise SessionNotFound(session_id)
    if not hasattr(flow, "report"):
        raise LoginError("这次登录不是由应用内登录页发起的")
    return flow.report(url or "", normalize_cookies(cookies))


def reopen(session_id: str) -> dict:
    """让宿主再打开一次应用内登录页（页面被关掉了、或当初没能打开时）。"""
    flow = manager.get(session_id)
    if flow is None:
        raise SessionNotFound(session_id)
    if not isinstance(flow, HostedLogin):
        raise LoginError("这次登录不是由应用内登录页发起的")
    if flow.settled:
        raise LoginError("这次登录已经结束，请重新发起")
    if time.time() > flow.deadline:
        # 巡检还没来得及报超时：这时重开登录页，用户刚开始填就会被超时收掉，直接让他重新发起
        raise LoginError("这次登录已经超时，请重新发起")
    if not _open_page(flow):
        raise LoginError("应用内登录页没能打开，请重新发起")
    return {"ok": True, "message": "登录页已打开"}


def submit_callback(session_id: str, value: str) -> dict:
    flow = manager.get(session_id)
    if flow is None:
        raise SessionNotFound(session_id)
    flow.submit(value)
    return status(session_id)


def cancel(session_id: str) -> dict:
    flow = manager.get(session_id)
    if flow is None:
        raise SessionNotFound(session_id)
    if hasattr(flow, "report"):
        # 宿主登录多半是在登录页上点的取消：面板那边的轮询还在跑，把"已取消"的结论留给它读一次
        flow.cancel()
        return {"ok": True, "message": "已取消"}
    manager.drop(session_id)
    flow.cancel()
    return {"ok": True, "message": "已取消"}
