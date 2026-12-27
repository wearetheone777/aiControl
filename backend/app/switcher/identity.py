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
import re
import time
from pathlib import Path

from ..adapters import local
from ..adapters.credentials import jwt_claim, jwt_uid
from . import profiles


class ProbeResult:
    def __init__(self, uid: str, logged_in: bool, message: str = "", state: str = "", code: str = ""):
        self.uid = uid
        self.logged_in = logged_in
        self.message = message
        #: 校验结论（只有 verify 会写）：verified / file_only / unverified / mismatch。
        #: 不进 as_dict()：面板接口的形状不变，三态的措辞由 message 带出去。
        self.state = state
        #: 登录态文件本身的状态（只有探测会写）：HARD_ERRORS 里的三个 = 文件缺失或读不出来，
        #: 这样的现场不能建档；unconfirmed = 文件在、身份解不出。不进 as_dict()。
        self.code = code

    def as_dict(self) -> dict:
        return {"uid": self.uid, "logged_in": self.logged_in, "message": self.message}


#: 登录态文件缺失 / 不是合法 JSON / 空的：没有凭据的快照还原回去也登不上，建档必须拒绝
HARD_ERRORS = ("no_file", "bad_json", "empty")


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
        if method == "zcode_credentials":
            return _zcode(root)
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
            last.state = "verified"
            return last
        if time.monotonic() >= deadline:
            if method == _ZC_METHOD:
                return _zcode_after_timeout(spec, target_uid, last, secs)
            last.message = f"{secs:.0f} 秒内未确认登录身份（探测到：{last.uid or '未登录'}）"
            last.state = "mismatch" if last.uid else "unverified"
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


# ---------------------------------------------------------------- ZCode（智谱桌面端）

_ZC_METHOD = "zcode_credentials"
#: project-key-location 的键名是 URL 编码的 JSON（["https://api.z.ai","zai","<uid>",null,1,"non-team"]），
#: 里面那个带引号的串就是账号 ID：api.z.ai 是 UUID、bigmodel.cn 是 19 位数字。
_ZC_QUOTED = re.compile(r'"([A-Za-z0-9][A-Za-z0-9._-]{5,63})"')
_ZC_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_ZC_DIGITS = re.compile(r"^\d{6,25}$")
_ZC_USER_INFO_ID = ("id", "userId", "user_id", "customerId", "uid")


def _zcode(root: Path) -> ProbeResult:
    """ZCode：唯一登录态是 v2/credentials.json（本机实测 12 个值全是 enc:v2:os）。

    三层降级见 zcode_uid()；三层都拿不到就明确说「身份未确认」，绝不猜一个 uid 出来。
    """
    path = root / "credentials.json"
    if not path.is_file():
        return ProbeResult("", False, "没有 credentials.json", code="no_file")
    try:
        creds = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ProbeResult("", False, "credentials.json 读不出来（不是合法 JSON）", code="bad_json")
    if not isinstance(creds, dict) or not creds:
        return ProbeResult("", False, "credentials.json 是空的", code="empty")
    uid, how = zcode_uid(creds)
    code = "" if uid else "unconfirmed"
    return ProbeResult(uid, bool(uid), f"已读取 credentials.json：{how}", code=code)


def zcode_uid(creds: dict) -> tuple[str, str]:
    """从 credentials.json 判断「当前登录的是谁」，返回 (uid, 依据说明)；拿不到就 ("", 说明)。

    L1 键名旁路（零解密）：project-key-location:* 的键名里带着账号 ID。本机实测这是唯一
      不需要 Windows 凭据管理器的路径（值全是 enc:v2:os）。
    L2 明文值：oauth:<渠道>:user_info 的 JSON（id / user_id / customerId…）、
      oauth:<渠道>:access_token 与 zcodejwttoken 若是明文 JWT，取 sub / user_id。
    L3 全加密：明确报「身份未确认」——不按 provider 名、长度或顺序猜。
    """
    if not isinstance(creds, dict):
        return "", "credentials.json 不是 JSON 对象"
    for key in creds:
        name = str(key)
        if name.startswith("project-key-location:"):
            uid = _zcode_id_from_key(name)
            if uid:
                return uid, "从 project-key-location 键名读出身份（未解密）"
    for key, value in creds.items():
        name = str(key)
        if isinstance(value, str) and value.startswith("enc:"):
            continue
        if name.endswith(":user_info"):
            uid = _zcode_id_from_user_info(value)
            if uid:
                return uid, f"从 {name} 的明文读出身份"
        if name.endswith(":access_token") or name == "zcodejwttoken":
            token = value if isinstance(value, str) else ""
            uid = jwt_claim(token, "sub") or jwt_claim(token, "user_id") or jwt_uid(token)
            if uid:
                return uid, f"从 {name} 的 JWT 读出身份"
    return "", "凭据是加密值（enc:），本机没有可用的解密路径，身份未确认（不做猜测）"


def _zcode_id_from_key(key: str) -> str:
    """键名 → 账号 ID：只认 UUID 或 6~25 位数字，渠道名（zai / non-team）这类串不算。"""
    import urllib.parse
    candidates = _ZC_QUOTED.findall(urllib.parse.unquote(key))
    for pattern in (_ZC_UUID, _ZC_DIGITS):
        for candidate in candidates:
            if pattern.match(candidate):
                return candidate
    return ""


def _zcode_id_from_user_info(value) -> str:
    data = value
    if isinstance(value, str):
        try:
            data = json.loads(value)
        except ValueError:
            return ""
    if not isinstance(data, dict):
        return ""
    for field in _ZC_USER_INFO_ID:
        text = str(data.get(field) or "").strip()
        if text:
            return text
    return ""


def _zcode_after_timeout(spec: dict, target_uid: str, last: ProbeResult, secs: float) -> ProbeResult:
    """ZCode 的校验超时处理：解不出身份时至少区分「文件还是我写的那份」和「已被回写」。

    客户端启动会重写 credentials.json（本机实测切号后 7 秒就被回写），所以：
      file_only  解不出身份，但 live 的 credentials.json 与目标快照逐字节相同 → 没被覆盖
      unverified 超时 / 文件已被改写 / 快照读不到 → 说不清，让用户打开客户端核对
    这两种都不算「切成了」，也都不该直接判失败——来回抖比「让用户看一眼」更糟。
    """
    key = str(spec.get("key") or "")
    if key:
        try:
            written = {item["path"]: item["data"] for item in profiles.read(key, target_uid)}
            live_bytes = (_live_dir(spec) / "credentials.json").read_bytes()
            expected = written.get("credentials.json")
        except Exception:
            expected, live_bytes = None, b""
        if expected and expected == live_bytes:
            return ProbeResult(
                "", False,
                "已写入并确认 credentials.json 未被客户端回写覆盖，但登录身份解不出（凭据是加密值），"
                "请打开客户端核对", state="file_only")
    return ProbeResult(
        "", False,
        f"{secs:.0f} 秒内未确认登录身份，且 credentials.json 与写入内容不一致（可能被客户端改写）："
        f"{last.message}", state="unverified")


def _live_dir(spec: dict) -> Path:
    from . import locator
    return locator.live_dir(spec)
