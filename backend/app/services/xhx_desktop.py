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
客户端只认 auth.json 里当前登录的一个账号：账号令牌和 auth.json 一致就直接用；不一致时临时把令牌
写进 auth.json（备份原值，用完还原），使客户端以该账号登录态运行——同一台机器上切号是正常操作。
"""
from __future__ import annotations

import contextlib
import json
import os
import time

from ..adapters import local
from ..channels import ChannelError, cdp, takeover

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


@contextlib.contextmanager
def _client_session(adapter, info: dict):
    """让官方客户端以这个账号的登录态跑一次；切过账号的，用完把 auth.json 还原。"""
    token = str(getattr(adapter, "token", "") or "").strip()
    path = _auth_path()
    original = path.read_text(encoding="utf-8") if path.is_file() else None
    switched = bool(token) and token != _token_in(original)
    if switched:
        data = {}
        try:
            loaded = json.loads(original or "{}")
            if isinstance(loaded, dict):
                data = dict(loaded)
        except ValueError:
            data = {}
        data["access_token"] = token
        data.setdefault("office_identity", "personal")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    info["switched"] = switched
    holder = takeover.Takeover(_spec())
    try:
        page = holder.open()
    except BaseException:
        if switched and original is not None:
            try:
                path.write_text(original, encoding="utf-8")
            except OSError:
                pass
        raise
    try:
        yield page
    finally:
        try:
            holder.close()
        except Exception:
            pass
        if switched:
            # 客户端可能把令牌续期了：先把这个账号的新令牌交回去写账号库，再还原原账号的登录态
            try:
                fresh = _token_in(path.read_text(encoding="utf-8")) if path.is_file() else ""
            except OSError:
                fresh = ""
            if fresh and fresh != token:
                info["credential_update"] = {"cookie": f"raccoon_token={fresh}"}
            if original is not None:
                try:
                    path.write_text(original, encoding="utf-8")
                except OSError:
                    pass


def _composer_text(page) -> str:
    try:
        value = page.eval("() => { const e = document.querySelector('.ProseMirror'); "
                          "return e ? (e.innerText || '') : ''; }")
    except cdp.CdpError:
        return ""
    return str(value or "")


def claim_daily_points(adapter, *, timeout: float = CLAIM_TIMEOUT, info: dict | None = None) -> dict:
    """在官方客户端首页点「领取积分」，回读 API 确认到账。返回 {ok, code, points, message}。"""
    info = info if info is not None else {}
    if not available():
        return {"ok": False, "code": "desktop_missing", "points": 0,
                "message": "没找到商汤小浣熊桌面客户端，无法自动领取每日积分"}
    try:
        with _client_session(adapter, info) as page:
            state = adapter.daily_state() or {}
            if state.get("claimed"):
                return {"ok": True, "code": "already", "points": 0, "message": "今日每日积分已到账（客户端回读）"}
            # Electron 首页的积分卡片是异步拉的：先点一次「首页」，再等按钮出现（实测冷启动要 3–5 秒）
            hit = ""
            for _ in range(12):
                hit = page.click_text(["领取积分"])
                if hit:
                    break
                page.click_text(["首页"])
                time.sleep(1.5)
            if not hit:
                fresh = adapter.daily_state() or {}
                if fresh.get("claimed"):
                    return {"ok": True, "code": "already", "points": 0, "message": "今日每日积分已到账（客户端回读）"}
                return {"ok": False, "code": "claim_button_missing", "points": 0,
                        "message": "客户端首页没有找到「领取积分」按钮（界面改版或未登录）"}
            deadline = time.time() + timeout
            while time.time() < deadline:
                time.sleep(2.0)
                fresh = adapter.daily_state() or {}
                if fresh.get("claimed"):
                    points = int(round(float(fresh.get("points") or 0))) or 0
                    return {"ok": True, "code": "desktop_claimed", "points": points,
                            "message": f"经官方桌面客户端领取每日积分 +{points}"}
            return {"ok": False, "code": "claim_timeout", "points": 0,
                    "message": f"已点客户端「领取积分」，{int(timeout)} 秒内回读仍未到账"}
    except ChannelError as e:
        return {"ok": False, "code": e.code or "desktop_unavailable", "points": 0, "message": e.message}
    except cdp.CdpError as e:
        return {"ok": False, "code": "desktop_error", "points": 0, "message": f"客户端页面没有回应（{e}）"}


def community_daily_checkin(adapter, case: dict | None = None, *, timeout: float = CHECKIN_TIMEOUT,
                           poll: float = CHECKIN_POLL, info: dict | None = None) -> dict:
    """在官方客户端点「去打卡」→「发送」，用今日案例发首轮生成，等平台日历回读为已打卡。

    case 是公开接口拿到的今日案例（name / prompt）；只用来核对输入框是不是被客户端自己填上了。
    """
    info = info if info is not None else {}
    if not available():
        return {"ok": False, "code": "desktop_missing",
                "message": "没找到商汤小浣熊桌面客户端，无法自动完成今日社区打卡"}
    case = case if isinstance(case, dict) else {}
    name = str(case.get("name") or "").strip()
    prompt = " ".join(str(case.get("prompt") or "").split())
    needle = prompt[:14]
    try:
        with _client_session(adapter, info) as page:
            # 先等首页把「去打卡」渲染出来再点一次：Electron 首页异步拉取，且循环里反复点「首页」
            # 会把已经填进输入框的当日案例冲掉，所以找到就立刻停手，只点一次。
            hit = ""
            for _ in range(20):
                # 先等首页正文里出现「去打卡」（Electron 首页异步拉取，按钮渲染稳重后再点，坐标才准）
                body = page.eval("() => (document.body ? document.body.innerText : '')") or ""
                if "去打卡" in body:
                    hit = page.click_text(["去打卡"])
                    if hit:
                        break
                page.click_text(["首页"])
                time.sleep(1.5)
            if not hit:
                return {"ok": False, "code": "case_button_missing",
                        "message": "客户端首页没有找到「去打卡」按钮（界面改版或未登录）"}
            filled = ""
            for _ in range(15):
                filled = " ".join(_composer_text(page).split())
                if filled and (not needle or needle in filled):
                    break
                time.sleep(1.0)
            if not filled or (needle and needle not in filled):
                return {"ok": False, "code": "case_not_filled",
                        "message": "点了客户端「去打卡」但输入框没有填上今日案例提示词（界面改版或案例已下架）"}
            sent = page.click_selector('[aria-label="发送"]') or page.click_text(["发送"])
            if not sent:
                return {"ok": False, "code": "send_button_missing", "message": "客户端里没有找到发送按钮"}
            deadline = time.time() + timeout
            while time.time() < deadline:
                time.sleep(poll)
                st = adapter.community_status() or {}
                if st.get("today_checked_in"):
                    days = st.get("total_checkin_days")
                    return {"ok": True, "code": "desktop_checkin",
                            "message": f"经官方桌面客户端用今日案例发首轮生成，打卡已计入（累计 {days if days is not None else '-'} 天）"}
            return {"ok": False, "code": "checkin_timeout",
                    "message": f"已发首轮生成，{int(timeout // 60)} 分钟内平台日历仍未记打卡"}
    except ChannelError as e:
        return {"ok": False, "code": e.code or "desktop_unavailable", "message": e.message}
    except cdp.CdpError as e:
        return {"ok": False, "code": "desktop_error", "message": f"客户端页面没有回应（{e}）"}
