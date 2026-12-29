"""经官方桌面客户端（商汤小浣熊 @raccoonoffice-desktop）完成必须由客户端做的两项每日任务。

为什么只能走客户端（2026-12-24 实机抓包 + 公开实现调研）：
  · 每日积分：网页端 points/v2/daily-claim 要阿里云滑块 captcha_param；官方客户端首页的
    「今日积分待领取 · 领取积分」会自己走 prepare → daily-claim（客户端内置验证），实测 #41 点一下
    余额 12275 → 12575、daily_point_claim 变 claimed、账单多一条当天的 daily_grant 300。
    HTTP 那条 desktop/v1/login/points/grant 对桌面客户端登录的账号回 granted=false、不发放；
    公开实现（sevensevenmi/Raccoon-Daily、zixiang0520/raccoon-checkin-web）的「桌面头 setting_info 触发」
    在 #41 上也验证过：popups 为空、账单没有当天记录。所以这里只点客户端自己的按钮，不自己算验证码。
  · 社区今日打卡：只有客户端里用当日案例完成首轮生成才会记打卡。直接 POST local_turns 属于伪造
    任务进度（不真实生成就上报回合），不做；这里点客户端自己的「去打卡」→「发送」，让客户端真的生成
    并把回合上报（local_turns），平台回读日历确认。

接管方式：复用 channels/takeover.py（带 --remote-debugging-port 拉起客户端 → 连上页面 → 用完退出）。
客户端只认 auth.json 里当前登录的一个账号：账号令牌和 auth.json 一致就直接用；不一致时先退出正在运行的
客户端（单实例锁）→ 备份并临时把目标令牌写进 auth.json → 启动客户端 → 用 getWebAuth / getAccountState
校验客户端确实登录的是目标账号（JWT sub 一致）→ 做完动作退出客户端 → 还原原账号登录态。
一个账号的「领取积分 + 去打卡」共用同一次客户端会话（退出 → 切号 → 领取/打卡 → 退出），
按账号逐个轮换，避免反复冷启动与切错号。
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import time

from ..adapters import local
from ..adapters.credentials import jwt_claim, jwt_uid
from ..channels import ChannelError, cdp, procs, takeover

_EXE_WIN = (
    r"C:\Program Files\@raccoonoffice-desktop\商汤小浣熊.exe",
    r"%LOCALAPPDATA%\Programs\@raccoonoffice-desktop\商汤小浣熊.exe",
    r"%LOCALAPPDATA%\@raccoonoffice-desktop\商汤小浣熊.exe",
)
# 定位配置（和 channels/specs/<key>.json 同一套字段；不登记成通道规格，免得 channel_service 把它当成
# 小浣熊账号的签到通道——小浣熊账号的通道仍是 HTTP 适配器，这里只是给它补两条客户端动作）
SPEC = {
    "key": "xiaohuanxiong-desktop",
    "name": "商汤小浣熊",
    "platforms": ["xiaohuanxiong"],
    "channel": "cdp",
    "exe": {"win": list(_EXE_WIN), "mac": [], "linux": []},
    "process": ["商汤小浣熊.exe"],
    "page_url_match": "raccoon-desktop://shell",
    "page_timeout": 60,
    "ready_js": "!!document.body && ((document.body.innerText || '').length > 20)",
    "ready_timeout": 90,
    "viewport": [1280, 800],
    "quit_after": True,
}
PORT_ENV = "AICTRL_XHX_DESKTOP_PORT"
CLAIM_TIMEOUT = 90.0          # 点「领取积分」后等 API 回读 claimed
CHECKIN_TIMEOUT = 600.0       # 发首轮生成后等打卡计入（实测 43 十几秒、41 几分钟）
CHECKIN_POLL = 8.0
IDENTITY_TIMEOUT = 30.0       # 启动后等客户端完成登录态恢复并校验账号身份
BACKUP_SUFFIX = ".aicontrol-backup"
# 客户端动作的瞬时失败（点到了但没到账 / 页面还在加载 / 身份暂时校验不到）：
# 这些不是配置问题，等到点补跑就行，不要判成当天的「需人工」（2026-12-26 #41 取证：00:35 点击超时，
# 同一段代码 00:58 再点 5 秒内到账）。
TRANSIENT_CODES = ("claim_timeout", "claim_button_missing", "claim_button_not_clickable",
                   "desktop_error", "identity_unverified",
                   # 客户端起不来 / 页面没就绪 / 通道临时不可用：都是「等会儿再点一次」能好的，
                   # 以前它们不在这个名单里，于是被当成「需人工」终态，当天的领取直接交回给人
                   # （2026-12-29 收口：为什么自动化有时没走客户端，答案之一就是客户端一抖就落人工）。
                   "running_no_port", "launch_failed", "port_timeout", "no_page", "not_ready",
                   "desktop_unavailable")
RETRY_SECONDS = 900
# 平台风控 200109 的原话是「账号已临时限制使用，限制将在几小时后自动解除，期间不支持提前恢复」：
# 退避 2 小时再试，既不硬撞平台，也不把当天剩下的机会一次打光（2026-12-29）。
RISK_BACKOFF_SECONDS = 2 * 3600

# 客户端失败的「下一步」：不是「需人工」三个字，而是具体到装什么、点哪里、等多久。
# key 是失败码（和 xhx_desktop 返回值 / 通道层 ChannelError.code 同一套），值是 (动作 key, 中文提示)。
NEXT_ACTIONS = {
    "desktop_missing": (
        "install_client",
        r"装官方「商汤小浣熊」桌面客户端（默认路径 C:\Program Files\@raccoonoffice-desktop\商汤小浣熊.exe，"
        "不在默认位置时用环境变量 AICTRL_XHX_DESKTOP_EXE 指向 exe），装好并登录该账号后重跑这一步"),
    "client_account_missing": ("login_client", "在官方客户端里登录这个账号（客户端是单账号登录），登录后重跑"),
    "no_token": ("login_client", "账号缺登录令牌：在客户端登录该账号，或重新导入它落盘的 auth.json"),
    "identity_mismatch": (
        "check_client_login",
        "客户端当前登录的不是这个账号：退出客户端后在本账号的登录态下重跑，或在客户端里登录该账号"),
    "identity_unverified": ("login_client", "读不到客户端登录身份：先把客户端打开并登录，再重跑"),
    "claim_button_missing": ("update_client", "客户端首页没有「领取积分」按钮（界面改版）：升级到最新版客户端后重跑"),
    "claim_button_not_clickable": ("update_client", "「领取积分」按钮点不到（页面还在加载或改版）：升级客户端后重跑"),
    "case_button_missing": ("update_client", "客户端首页没有「去打卡」：升级到最新版客户端后重跑"),
    "case_button_not_clickable": ("restart_client", "「去打卡」点不到：重启客户端后重跑"),
    "case_not_filled": ("update_client", "客户端没把今日案例填进输入框：升级客户端后重跑"),
    "send_button_missing": ("update_client", "客户端里没有发送按钮：升级客户端后重跑"),
    "claim_timeout": ("retry_later", "客户端点了「领取积分」但没回读到账：已排补跑，到点会再点一次"),
    "checkin_timeout": ("retry_later", "已发首轮生成但平台日历还没记打卡：稍后补跑会复核"),
    "desktop_error": ("retry_later", "客户端页面没有回应：已排补跑，到点重试"),
    "desktop_unavailable": ("restart_client", "客户端接管失败：先完全退出客户端（单实例锁）再重跑"),
    "running_no_port": ("restart_client", "客户端已在运行但没有可接管的调试端口：先完全退出客户端再重跑"),
    "launch_failed": ("restart_client", "客户端拉不起来：手动打开一次确认能正常启动，再重跑"),
    "port_timeout": ("restart_client", "等不到客户端的调试端口：完全退出客户端后重跑"),
    "no_page": ("restart_client", "客户端起来了但没有页面：完全退出客户端后重跑"),
    "not_ready": ("retry_later", "客户端界面还没就绪：已排补跑"),
    "client_switch_failed": ("check_client_login", "客户端登录态切换失败：退出客户端后重跑，或手动在客户端登录该账号"),
    "200109": (
        "retry_after_unblock",
        "平台判定非官方客户端访问、临时限制了账号（几小时后自动解除）：已退避重试，期间别再手动反复点"),
    "200114": (
        "platform_unblock",
        "平台直接拒绝为该账号提供服务：平台侧解除前重试也不会变，需要到平台侧确认账号状态"),
}
DEFAULT_NEXT_ACTION = ("retry_later", "重跑这一步；仍失败请把运行日志里的 code 一起反馈")

# 客户端身份接口（preload 暴露的 window.desktopClient）：getWebAuth 返回 accessToken/accountId，
# 只把身份摘要回传 Python，令牌不落日志。
_IDENTITY_JS = """(async () => {
  try {
    const dc = window.desktopClient;
    if (!dc || typeof dc.getWebAuth !== 'function') {
      return {ok: false, error: 'desktopClient.getWebAuth 不可用'};
    }
    const auth = await dc.getWebAuth();
    if (!auth) return {ok: false, error: '客户端未登录'};
    const state = (typeof dc.getAccountState === 'function') ? await dc.getAccountState() : null;
    const stateProfile = (state && state.profile) || {};
    return {
      ok: true,
      accessToken: String(auth.accessToken || ''),
      accountId: String(auth.accountId || stateProfile.id || ''),
      name: String(auth.name || stateProfile.name || '')
    };
  } catch (e) {
    return {ok: false, error: String((e && e.message) || e)};
  }
})()"""


def exe_path() -> str | None:
    from ..channels import clients
    return clients.exe_path(SPEC)


def available() -> bool:
    """这台机器上有没有装官方桌面客户端（没装就只能留在需人工）。"""
    try:
        return exe_path() is not None
    except Exception:
        return False


def _spec() -> dict:
    spec = dict(SPEC)
    raw = os.environ.get(PORT_ENV, "").strip()
    if raw.isdigit():
        spec["port"] = int(raw)
    return spec


def _auth_path():
    return local._raccoon_desktop_auth_file()


def _token_in(text: str | None) -> str:
    try:
        data = json.loads(text or "{}")
    except ValueError:
        return ""
    return str(data.get("access_token") or "").strip() if isinstance(data, dict) else ""


def _jwt_identity(token: str) -> str:
    token = str(token or "").strip()
    return (jwt_claim(token, "sub") or jwt_uid(token)) if token else ""


def _office_identity(adapter) -> str:
    cred = getattr(adapter, "cred", None)
    value = ""
    if isinstance(cred, dict):
        value = str(cred.get("office_identity") or "").strip()
    if not value:
        value = str(getattr(adapter, "org_code", "") or "").strip()
    return value or "personal"


def _cookie_with_token(cookie: str, token: str) -> str:
    """保留原凭据 Cookie 里其它字段（office_identity / user_id / user_name），只换令牌那一段。"""
    raw = str(cookie or "").strip()
    pattern = re.compile(r"(^|;\s*)(raccoon_token|xhx_token)=[^;]*")
    if pattern.search(raw):
        return pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}={token}", raw, count=1)
    if raw:
        return f"raccoon_token={token}; {raw}"
    return f"raccoon_token={token}"


def _page_identity(page) -> dict:
    try:
        value = page.eval(_IDENTITY_JS)
    except cdp.CdpError as e:
        return {"ok": False, "error": str(e)}
    return value if isinstance(value, dict) else {"ok": False, "error": "身份接口返回格式异常"}


def _verify_identity(page, adapter, info: dict, timeout: float = IDENTITY_TIMEOUT) -> dict:
    """确认客户端当前登录的就是目标账号：比对 getWebAuth 的 accessToken JWT sub。

    切号失效/被客户端沿用旧登录态时这里必须拦住，绝不能拿着别的账号去点「领取积分」「去打卡」。
    """
    token = str(getattr(adapter, "token", "") or "").strip()
    expected_sub = _jwt_identity(token)
    attempts = max(1, int(timeout / 0.5))
    last: dict = {}
    for index in range(attempts):
        got = _page_identity(page)
        last = got
        if got.get("ok"):
            access = str(got.get("accessToken") or "")
            actual_sub = _jwt_identity(access)
            matched = (bool(expected_sub and actual_sub and actual_sub == expected_sub)
                       if expected_sub else bool(token and access == token))
            if matched:
                detail = {"sub": actual_sub or expected_sub, "account_id": str(got.get("accountId") or ""),
                          "verified": True}
                info["identity"] = detail
                return detail
        if index + 1 < attempts:
            time.sleep(0.5)
    actual_sub = _jwt_identity(str(last.get("accessToken") or ""))
    if last.get("ok") and (actual_sub or last.get("accountId")):
        raise ChannelError("identity_mismatch",
                           f"客户端当前登录的不是目标账号（期望 {expected_sub or '与账号令牌一致'}，"
                           f"实际 {actual_sub or last.get('accountId') or '未知'}）")
    raise ChannelError("identity_unverified",
                       f"无法确认客户端当前登录账号：{last.get('error') or '客户端未登录或身份接口不可用'}")


@contextlib.contextmanager
def _client_session(adapter, info: dict):
    """让官方客户端以这个账号的登录态跑一次。

    顺序：退出正在运行的客户端（单实例锁）→ 读/备份 auth.json → 切到目标账号 →
    拉起客户端并校验身份 → 交给调用方操作 → 退出客户端 → 回写续期令牌 → 还原原账号登录态。
    """
    token = str(getattr(adapter, "token", "") or "").strip()
    if not token:
        raise ChannelError("no_token", "账号缺少登录令牌，无法切换客户端登录态")
    path = _auth_path()
    names = list(SPEC.get("process") or [])
    exe = exe_path()
    if names and exe and procs.running(names):
        info["quit_running"] = True
        try:
            procs.quit_verified(names, exe)
        except Exception:                    # noqa: BLE001 - 退不掉时让 Takeover 如实报 running_no_port / launch_failed
            pass
    original = path.read_text(encoding="utf-8") if path.is_file() else None
    switched = token != _token_in(original)
    if switched:
        if original is not None:
            try:
                path.with_name(path.name + BACKUP_SUFFIX).write_text(original, encoding="utf-8")
            except OSError:
                pass
        data: dict = {}
        try:
            loaded = json.loads(original or "{}")
            if isinstance(loaded, dict):
                data = dict(loaded)
        except ValueError:
            data = {}
        data["access_token"] = token
        data["office_identity"] = _office_identity(adapter)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    info["switched"] = switched
    holder = takeover.Takeover(_spec(), restart_running=True)
    try:
        page = holder.open()
        _verify_identity(page, adapter, info)
        yield page
    finally:
        try:
            holder.close()
        except Exception:                    # noqa: BLE001 - 收尾尽力而为，不覆盖主流程错误
            pass
        # 客户端可能把令牌续期了：先把这个账号的新令牌交回去写账号库，再还原原账号的登录态
        try:
            fresh = _token_in(path.read_text(encoding="utf-8")) if path.is_file() else ""
        except OSError:
            fresh = ""
        if fresh and fresh != token:
            original_cookie = str(getattr(adapter, "cookie", "") or "")
            info["credential_update"] = {"cookie": _cookie_with_token(original_cookie, fresh)}
        if switched:
            try:
                if original is None:
                    if path.is_file():
                        path.unlink()
                else:
                    path.write_text(original, encoding="utf-8")
                    restored = _token_in(path.read_text(encoding="utf-8"))
                    if restored != _token_in(original):
                        info["restore_error"] = "auth.json 还原后令牌与原值不一致"
            except OSError as e:
                info["restore_error"] = f"{type(e).__name__}: {e}"


def _body_text(page) -> str:
    """客户端首页正文。

    **必须取 textContent**：2026-12-26 实机取证，商汤小浣熊 1.3.6 首页的
    `document.body.innerText` 只有 310 字，而 `textContent` 有 3.7 万字，首页横幅
    「打卡抽好礼 / 去打卡」只出现在 textContent 里。原来按 innerText 判断，社区打卡
    每天都会误判成「首页没有找到『去打卡』按钮」。
    """
    try:
        # 必须是 IIFE：page.eval 走 CDP Runtime.evaluate（returnByValue），传一个「未调用的箭头函数」
        # 只会拿到 function 对象，取不到值——原来那版 `() => ...` 一直返回空串，
        # 「去打卡」永远判断不到（2026-12-26 逐拍取证：20 拍 len 全是 0）。
        return str(page.eval(
            "(() => (document.body ? (document.body.textContent || document.body.innerText || '') : ''))()") or "")
    except cdp.CdpError:
        return ""


def _composer_text(page) -> str:
    try:
        value = page.eval("(() => { const e = document.querySelector('.ProseMirror'); "
                          "return e ? (e.textContent || e.innerText || '') : ''; })()")
    except cdp.CdpError:
        return ""
    return str(value or "")


def _maybe_accept_consent(page) -> bool:
    """「去打卡」后如果弹出活动规则确认框，点客户端自己的同意按钮（不是绕过验证）。"""
    body = _body_text(page)
    if "同意" not in body or not any(k in body for k in ("规则", "协议", "活动")):
        return False
    for label in ("同意并继续", "同意并参与", "立即同意", "我同意", "同意"):
        try:
            if page.click_text([label]):
                return True
        except cdp.CdpError:
            return False
    return False


def _claim_daily_points_on(page, adapter, *, timeout: float) -> dict:
    state = adapter.daily_state() or {}
    if state.get("claimed"):
        return {"ok": True, "code": "already", "points": 0, "message": "今日每日积分已到账（客户端回读）"}
    # Electron 首页的积分卡片是异步拉的：先点一次「首页」，再等按钮出现（实测冷启动要 3–5 秒）
    hit = ""
    for tick in range(12):
        # 卡片是异步拉取的：文案已经在页面上时先让它渲染稳定一会儿再点，避免点在骨架上空转
        if "领取积分" in _body_text(page):
            time.sleep(0.5)
        hit = page.click_text(["领取积分"]) or ""
        if hit:
            break
        if tick in (3, 7):           # 别每 1.5 秒点一次「首页」，会把懒加载的卡片反复打断
            page.click_text(["首页"])
        time.sleep(1.5)
    if not hit:
        fresh = adapter.daily_state() or {}
        if fresh.get("claimed"):
            return {"ok": True, "code": "already", "points": 0, "message": "今日每日积分已到账（客户端回读）"}
        return {"ok": False, "code": "claim_button_missing", "points": 0,
                "message": "客户端首页没有找到「领取积分」按钮（界面改版或未登录）"}
    clicks, ticks = 1, 0
    max_ticks = max(1, int(timeout / 2.0) + 1)
    deadline = time.time() + timeout
    while ticks < max_ticks and time.time() < deadline:
        ticks += 1
        time.sleep(2.0)
        fresh = adapter.daily_state() or {}
        if fresh.get("claimed"):
            points = int(round(float(fresh.get("points") or 0))) or 0
            return {"ok": True, "code": "desktop_claimed", "points": points,
                    "message": f"经官方桌面客户端领取每日积分 +{points}"}
        # 第一次点击可能落在首页还没就绪的卡片上（04:14 真实失败 claim_timeout）：每 5 次轮询补点一次
        if ticks % 5 == 0 and clicks < 4:
            if page.click_text(["领取积分"]):
                clicks += 1
    return {"ok": False, "code": "claim_timeout", "points": 0,
            "message": f"已点客户端「领取积分」，{int(timeout)} 秒内回读仍未到账"}


def claim_daily_points_on(page, adapter, *, timeout: float = CLAIM_TIMEOUT) -> dict:
    """在已打开并校验过身份的客户端页面上点「领取积分」并回读平台状态。"""
    try:
        return _claim_daily_points_on(page, adapter, timeout=timeout)
    except cdp.CdpError as e:
        return {"ok": False, "code": "desktop_error", "points": 0, "message": f"客户端页面没有回应（{e}）"}


def _community_daily_checkin_on(page, adapter, case: dict | None, *, timeout: float, poll: float) -> dict:
    case = case if isinstance(case, dict) else {}
    name = str(case.get("name") or "").strip()
    prompt = " ".join(str(case.get("prompt") or "").split())
    needle = prompt[:14]
    hit, filled, seen = "", "", False
    for attempt in range(3):
        hit = ""
        for tick in range(20):
            body = _body_text(page)
            if "去打卡" in body:
                seen = True
                hit = page.click_text(["去打卡"]) or ""
                if hit:
                    break
            elif tick in (4, 9, 14):
                # 横幅是懒加载的：等了几拍还没出来才轻推一次「首页」。
                # 原来每 1.5 秒点一次会把首页卡片的拉取反复打断，横幅一直不出现（2026-12-26 取证）。
                page.click_text(["首页"])
            time.sleep(1.5)
        if not hit:
            if seen:
                return {"ok": False, "code": "case_button_not_clickable",
                        "message": "客户端首页文案里有「去打卡」但点不到（页面还在加载或界面改版）"}
            return {"ok": False, "code": "case_button_missing",
                    "message": "客户端首页没有找到「去打卡」按钮（界面改版或未登录）"}
        if attempt > 0:
            _maybe_accept_consent(page)
        filled = ""
        for _ in range(12):
            filled = " ".join(_composer_text(page).split())
            if filled and (not needle or needle in filled):
                break
            if _maybe_accept_consent(page):
                time.sleep(0.5)
                continue
            time.sleep(1.0)
        if filled and (not needle or needle in filled):
            break
    if not filled or (needle and needle not in filled):
        return {"ok": False, "code": "case_not_filled",
                "message": "点了客户端「去打卡」但输入框没有填上今日案例提示词（界面改版或案例已下架）"}
    sent = page.click_selector('[aria-label="发送"]') or page.click_text(["发送"])
    if not sent:
        return {"ok": False, "code": "send_button_missing", "message": "客户端里没有找到发送按钮"}
    deadline = time.time() + timeout
    ticks = 0
    max_ticks = max(1, int(timeout / max(poll, 1.0)) + 1)
    while ticks < max_ticks and time.time() < deadline:
        ticks += 1
        time.sleep(poll)
        st = adapter.community_status() or {}
        if st.get("today_checked_in"):
            days = st.get("total_checkin_days")
            return {"ok": True, "code": "desktop_checkin",
                    "message": f"经官方桌面客户端用今日案例发首轮生成，打卡已计入（累计 {days if days is not None else '-'} 天）"}
    return {"ok": False, "code": "checkin_timeout",
            "message": f"已发首轮生成，{int(timeout // 60)} 分钟内平台日历仍未记打卡"}


def community_daily_checkin_on(page, adapter, case: dict | None = None, *, timeout: float = CHECKIN_TIMEOUT,
                               poll: float = CHECKIN_POLL) -> dict:
    """在已打开并校验过身份的客户端页面上点「去打卡」→「发送」，等平台日历回读已打卡。"""
    try:
        return _community_daily_checkin_on(page, adapter, case, timeout=timeout, poll=poll)
    except cdp.CdpError as e:
        return {"ok": False, "code": "desktop_error", "message": f"客户端页面没有回应（{e}）"}


def explain(code: str) -> dict:
    """失败码 → {next_action, next_action_hint}：给面板和记录用的「下一步具体做什么」。"""
    action, hint = NEXT_ACTIONS.get(str(code or ""), DEFAULT_NEXT_ACTION)
    return {"next_action": action, "next_action_hint": hint}


def _with_next_action(outcome: dict) -> dict:
    """失败结果补上 next_action（成功结果原样返回）。"""
    if not isinstance(outcome, dict) or outcome.get("ok"):
        return outcome
    merged = dict(outcome)
    extra = explain(str(merged.get("code") or ""))
    merged.setdefault("next_action", extra["next_action"])
    merged.setdefault("next_action_hint", extra["next_action_hint"])
    return merged


def precheck() -> dict:
    """客户端前置条件只读检查（不发任何网络请求）：装没装、装在哪、是否在跑、auth.json 在不在。

    给「为什么这次没走客户端」一个可核对的事实清单；只有 installed=True 且 auth_file_exists=True
    才可能用客户端真实点击完成领取。
    """
    info = {"installed": False, "exe": "", "running": False, "auth_file": "", "auth_file_exists": False}
    try:
        info["exe"] = str(exe_path() or "")
        info["installed"] = bool(info["exe"])
    except Exception:                        # noqa: BLE001 - 前置检查不该打断签到流程
        pass
    try:
        info["running"] = bool(procs.running(list(SPEC.get("process") or [])))
    except Exception:                        # noqa: BLE001
        pass
    try:
        path = _auth_path()
        info["auth_file"] = str(path)
        info["auth_file_exists"] = bool(path.is_file())
    except Exception:                        # noqa: BLE001
        pass
    return info


def _desktop_missing(action: str) -> dict:
    if action == "claim":
        return {"ok": False, "code": "desktop_missing", "points": 0,
                "message": "没找到商汤小浣熊桌面客户端，无法自动领取每日积分"}
    return {"ok": False, "code": "desktop_missing",
            "message": "没找到商汤小浣熊桌面客户端，无法自动完成今日社区打卡"}


def claim_daily_points(adapter, *, timeout: float = CLAIM_TIMEOUT, info: dict | None = None) -> dict:
    """在官方客户端首页点「领取积分」，回读 API 确认到账。返回 {ok, code, points, message}。"""
    info = info if info is not None else {}
    if not available():
        return _with_next_action(_desktop_missing("claim"))
    try:
        with _client_session(adapter, info) as page:
            return _with_next_action(claim_daily_points_on(page, adapter, timeout=timeout))
    except ChannelError as e:
        return _with_next_action({"ok": False, "code": e.code or "desktop_unavailable", "points": 0,
                                  "message": e.message})
    except cdp.CdpError as e:
        return _with_next_action({"ok": False, "code": "desktop_error", "points": 0,
                                  "message": f"客户端页面没有回应（{e}）"})


def community_daily_checkin(adapter, case: dict | None = None, *, timeout: float = CHECKIN_TIMEOUT,
                           poll: float = CHECKIN_POLL, info: dict | None = None) -> dict:
    """在官方客户端点「去打卡」→「发送」，用今日案例发首轮生成，等平台日历回读为已打卡。

    case 是公开接口拿到的今日案例（name / prompt）；只用来核对输入框是不是被客户端自己填上了。
    """
    info = info if info is not None else {}
    if not available():
        return _with_next_action(_desktop_missing("checkin"))
    try:
        with _client_session(adapter, info) as page:
            return _with_next_action(community_daily_checkin_on(page, adapter, case, timeout=timeout, poll=poll))
    except ChannelError as e:
        return _with_next_action({"ok": False, "code": e.code or "desktop_unavailable", "message": e.message})
    except cdp.CdpError as e:
        return _with_next_action({"ok": False, "code": "desktop_error", "message": f"客户端页面没有回应（{e}）"})


def claim_and_checkin_in_one_session(adapter, case: dict | None = None, *, info: dict | None = None,
                                     claim_timeout: float = CLAIM_TIMEOUT,
                                     checkin_timeout: float = CHECKIN_TIMEOUT,
                                     poll: float = CHECKIN_POLL) -> tuple[dict, dict]:
    """一次客户端会话里按顺序做完「领取积分」和「去打卡」，会话结束即退出客户端。

    返回 (claim_result, checkin_result)。身份校验失败 / 客户端起不来时两项都带同一个失败原因。
    """
    info = info if info is not None else {}
    if not available():
        return (_with_next_action(_desktop_missing("claim")),
                _with_next_action(_desktop_missing("checkin")))
    try:
        with _client_session(adapter, info) as page:
            claim = claim_daily_points_on(page, adapter, timeout=claim_timeout)
            checkin = community_daily_checkin_on(page, adapter, case, timeout=checkin_timeout, poll=poll)
        return _with_next_action(claim), _with_next_action(checkin)
    except ChannelError as e:
        err = {"ok": False, "code": e.code or "desktop_unavailable", "message": e.message}
        return (_with_next_action({**err, "points": 0}), _with_next_action(dict(err)))
    except cdp.CdpError as e:
        message = f"客户端页面没有回应（{e}）"
        return (_with_next_action({"ok": False, "code": "desktop_error", "points": 0, "message": message}),
                _with_next_action({"ok": False, "code": "desktop_error", "message": message}))
