"""客户端当前登录身份的探测与切换后校验（§3.9 第 1、5 步）。

探测只读、不写、不解密以外的动作；能复用 P5 的读取函数就直接复用：
  trae_storage    读 storage.json 的 tc 信封，从 accessToken 里取 uid
  workbuddy_auth  读 auth 文件的 account.uid（明文，信封只影响 token 不影响 uid）
  qoder_auth      解 auth.v1.dat，从 token 里取 uid
  dumate_auth     解 auth.json + .cookie-key 的桌面端 Cookie 罐，取当前账号档案的 bceAccountId
  codebuddy_vscdb 登录真源在客户端加密 vscdb 里，工具侧读不出 → 未登录态（fail-open 返回空）
  doubao_cookies  Chromium Cookie 解密链路没做，只确认登录态文件在 → 未登录态
  raccoon_auth    读 auth.json 的 access_token（JWT），取 sub 作为 uid（小浣熊桌面客户端）

切换后校验与探测同源：客户端启动后会重写登录态文件，重读比对目标 uid；
豆包没有切换后校验，只确认进程存活（§3.9 第 5 步）。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from ..adapters import local
from ..adapters.credentials import jwt_claim, jwt_uid


class ProbeResult:
    def __init__(self, uid: str, logged_in: bool, message: str = ""):
        self.uid = uid
        self.logged_in = logged_in
        self.message = message

    def as_dict(self) -> dict:
        return {"uid": self.uid, "logged_in": self.logged_in, "message": self.message}


def probe(spec: dict, timeout: float | None = None) -> ProbeResult:
    """探测这个客户端当前登录的账号。任何读取失败都归为未登录态，不抛异常。"""
    method = str(spec.get("probe", {}).get("method") or "")
    root = _live_dir(spec)
    try:
        if method == "trae_storage":
            return _trae(root, spec)
        if method == "workbuddy_auth":
            return _workbuddy(root, spec)
        if method == "qoder_auth":
            return _qoder(root, spec)
        if method == "dumate_auth":
            return _dumate(root)
        if method == "codebuddy_vscdb":
            return _codebuddy(root)
        if method == "doubao_cookies":
            return _doubao(root)
        if method == "raccoon_auth":
            return _raccoon(root, spec)
    except Exception as e:  # 探测失败一律按未登录处理，切换流程按"没有登录会话"走
        return ProbeResult("", False, f"探测失败（按未登录处理）：{e}")
    return ProbeResult("", False, f"这台客户端的登录态探测方式没有实现：{method}")


def profiles_of(spec: dict) -> list[dict]:
    """客户端内已保存的账号档案（目前只有百度搭子 DuMate 支持多档案）。读不到返回空列表。"""
    if str((spec.get("probe") or {}).get("method") or "") != "dumate_auth":
        return []
    try:
        return local.read_dumate_profiles(str(_live_dir(spec)))
    except Exception:
        return []


def has_profile(spec: dict, uid: str) -> bool:
    return any(str(item.get("uid") or "") == str(uid) for item in profiles_of(spec))


def switch_to_profile(spec: dict, uid: str) -> dict:
    """把客户端当前登录档案切到 uid（需先关闭客户端；目前只有百度搭子 DuMate）。"""
    if str((spec.get("probe") or {}).get("method") or "") != "dumate_auth":
        raise ValueError("这个客户端不支持按账号档案切换")
    return local.activate_dumate_profile(str(_live_dir(spec)), uid)


def verify(spec: dict, target_uid: str, timeout: float | None = None) -> ProbeResult:
    """切换并重启客户端后，校验登录身份是不是目标账号。超时返回 uid=""。"""
    method = str(spec.get("verify", {}).get("method") or "")
    secs = float(spec.get("verify", {}).get("timeout") or timeout or 20)
    deadline = time.monotonic() + secs
    last = ProbeResult("", False, "校验超时")
    while True:
        last = probe(spec)
        if last.uid and (method == "doubao_process" or last.uid == target_uid):
            return last
        if time.monotonic() >= deadline:
            last.message = f"{secs:.0f} 秒内未确认登录身份（探测到：{last.uid or '未登录'}）"
            return last
        time.sleep(1.0)


# ---------------------------------------------------------------- 各客户端

def _trae(root: Path, spec: dict) -> ProbeResult:
    path = root / "User" / "globalStorage" / "storage.json"
    if not path.is_file():
        return ProbeResult("", False, "没有 storage.json")
    cred = local.read_trae(path)
    uid = jwt_uid(cred.get("token") or "")
    return ProbeResult(uid, bool(uid), "已读取 storage.json" if uid else "storage.json 里没有可识别的登录信息")


def _workbuddy(root: Path, spec: dict) -> ProbeResult:
    rel = str(spec.get("auth_file") or "auth\\workbuddy-desktop.info")
    path = root / rel
    if not path.is_file():
        return ProbeResult("", False, f"没有 {rel}")
    try:
        cred = local.read_workbuddy(path)
    except local.LocalImportError as e:
        # token 是信封时没密钥读不出完整凭据，但 account.uid 是明文：直接从原 JSON 取
        uid = _wb_uid_from_raw(path)
        return ProbeResult(uid, bool(uid), f"登录态解密受限（{e}），uid 仍可读取" if uid else str(e))
    uid = str(cred.get("uid") or "").strip()
    return ProbeResult(uid, bool(uid), "已读取 auth 文件" if uid else "auth 文件里没有 uid")


def _wb_uid_from_raw(path: Path) -> str:
    """信封登录态下 account.uid 仍是明文，直接从原文件取，不需要密钥。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    account = data.get("account") if isinstance(data.get("account"), dict) else data
    return str(account.get("uid") or "").strip() if isinstance(account, dict) else ""


def _qoder(root: Path, spec: dict) -> ProbeResult:
    edition = "intl" if str(spec.get("edition") or "") == "intl" else "cn"
    # 目录名是 com.qodercn.app*（国内版） / com.qoder.app*（国际版）前缀匹配；配置里写的就是实际目录名时优先用它
    import glob
    pattern = "com.qoder.app*" if edition == "intl" else "com.qodercn.app*"
    dirs = [root] if root.is_dir() else []
    dirs += [Path(p) for p in glob.glob(str(root.parent / pattern))
             if Path(p).is_dir() and Path(p) != root]
    if not dirs:
        dirs = [root]
    for candidate in sorted(dirs, key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            cred = local.read_qoder(candidate, edition)
        except local.LocalImportError:
            continue
        # Qoder 的 token 不是 JWT：当前账号标识在会话 user.id（read_qoder 放进 cred["uid"]）
        uid = str(cred.get("uid") or "").strip() or jwt_uid(cred.get("token") or "")
        if uid:
            return ProbeResult(uid, True, "已解出登录态")
    return ProbeResult("", False, "Qoder 登录态解不出或没有登录")


def _codebuddy(root: Path) -> ProbeResult:
    # 登录真源在客户端加密 vscdb 内，工具侧读不出 → 按未登录（fail-open，不阻断切换）
    return ProbeResult("", False, "CodeBuddy 的登录真源在客户端加密数据库里，工具侧无法读取（切换后以客户端界面为准）")


def _dumate(root: Path) -> ProbeResult:
    try:
        info = local.read_dumate_auth(str(root))
    except local.LocalImportError as e:
        return ProbeResult("", False, str(e))
    uid = str(info.get("uid") or "").strip()
    if not uid:
        return ProbeResult("", False, "auth.json 里没有当前账号档案的标识（activeProfileId 对不上 accountProfiles）")
    name = info.get("display_name") or ""
    return ProbeResult(uid, True, f"已读取登录态{('（' + name + '）') if name else ''}")


def _raccoon(root: Path, spec: dict) -> ProbeResult:
    """商汤小浣熊桌面客户端：auth.json 的 access_token 是 JWT，sub 即账号 uid（pu-…）。"""
    path = root / "auth.json"
    if not path.is_file():
        return ProbeResult("", False, "没有 auth.json")
    try:
        cred = local.read_raccoon_desktop(path)
    except local.LocalImportError as e:
        return ProbeResult("", False, str(e))
    cookie = str(cred.get("cookie") or "")
    token = cookie.split("=", 1)[-1].strip() if cookie else ""
    uid = jwt_claim(token, "sub") or jwt_uid(token)
    if not uid:
        return ProbeResult("", False, "auth.json 的 access_token 里没有可识别的 sub（不是 JWT 或格式变了）")
    identity = str(cred.get("office_identity") or "").strip()
    message = "已读取 auth.json" + (f"（office_identity={identity}）" if identity else "")
    return ProbeResult(uid, True, message)


def _doubao(root: Path) -> ProbeResult:
    cookies = root / "Network" / "Cookies"
    return ProbeResult("", bool(cookies.is_file()),
                       "豆包的 Cookie 解密链路未做，只确认登录态文件存在" if cookies.is_file() else "没有 Cookies 文件")


def _live_dir(spec: dict) -> Path:
    from ..channels import procs
    return Path(procs.expand(str(spec.get("data_dir") or "")))
