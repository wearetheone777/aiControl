"""F104 多端数据同步：把口令加密的备份同步到 WebDAV（网盘、NAS 的通用协议）。

为什么要它：定时自动备份是用本机密钥加密的，换一台机器就解不开；要在手机、桌面、服务器之间搬数据，
以前只能手动「导出 → 传文件 → 导入」。这里按定时自动备份的节奏，把口令加密的备份上传到用户自己的
WebDAV 目录；另一台设备填同样的地址和同步口令，就能列出云端的备份并还原。

几条纪律：
  · 上传的一定是口令加密的包（PBKDF2 + Fernet，见 backup_service.export）。同步口令和 WebDAV 密码
    都加密落库、接口不回显，日志和错误信息里也不带；
  · 只动自己建的文件（aicontrol-sync-*.json）：目录里别的东西不读、不删；
  · 只用标准 HTTP 动作（MKCOL / PUT / GET / DELETE / PROPFIND），不引入 WebDAV 客户端库
    （后端要打进安卓 APK，依赖必须是纯 Python 且尽量少）；
  · 服务器回的 XML 先看有没有 DOCTYPE / ENTITY 再解析，回包过大的直接不要；
  · 同步设置是这台设备的部署配置：读写都固定在全局作用域（owner 0），不受当前请求是谁影响。
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import httpx

from .. import db
from . import backup_service, runlog
from . import settings as st

PREFIX = "aicontrol-sync-"
NAME_RE = re.compile(r"^aicontrol-sync-\d{8}-\d{6}\.json$")
TIMEOUT = httpx.Timeout(60.0, connect=15.0)   # 整份备份的上传 / 下载可能比较大，建连另给 15 秒
MAX_FILE = 64 * 1024 * 1024                   # 单份备份的大小上限：下载按它卡
MAX_LIST = 2 * 1024 * 1024                    # PROPFIND 回包上限
KEEP_DEFAULT = 10
KEEP_MAX = 60
_DAV = "{DAV:}"
_PROPFIND = (b'<?xml version="1.0" encoding="utf-8"?>'
             b'<d:propfind xmlns:d="DAV:"><d:prop><d:getcontentlength/><d:getlastmodified/>'
             b'<d:resourcetype/></d:prop></d:propfind>')
# 这些状态码说明是 WebDAV 那一侧拒绝了这个动作，不是本地配置写错了：接口按 502 回
_REMOTE_STATUSES = {401, 403, 404, 405, 409, 423, 507}


class SyncError(ValueError):
    """同步配置不对，或者 WebDAV 那一侧没办成。信息里不带密码。"""

    def __init__(self, message: str, *, remote: bool = False):
        super().__init__(message)
        self.remote = remote


# ---------------------------------------------------------------- 配置
def clean_url(value) -> str:
    """校验并归一化 WebDAV 目录地址：只留 scheme://主机[:端口]/路径/，结尾一律带斜杠。

    账号密码不能写在地址里（会原样进日志和设置表），要填在各自的设置项里。
    """
    text = str(value or "").strip()
    if any(ch in text for ch in "\r\n\t"):
        raise SyncError("WebDAV 地址不能带换行或制表符")
    try:
        parts = urlsplit(text)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise SyncError("WebDAV 地址格式不合法") from None
    if parts.scheme.lower() not in ("http", "https"):
        raise SyncError("WebDAV 地址只支持 http:// 或 https://")
    if not host:
        raise SyncError("WebDAV 地址缺少主机名")
    if parts.username is not None or parts.password is not None:
        raise SyncError("账号和密码填在下面两个框里，不要写进地址")
    if parts.query or parts.fragment:
        raise SyncError("WebDAV 地址不要带 ? 查询串或 # 之后的内容")
    netloc = f"[{host}]" if ":" in host and not host.startswith("[") else host
    if port:
        netloc += f":{port}"
    return urlunsplit((parts.scheme.lower(), netloc, parts.path, "", "")).rstrip("/") + "/"


def _global():
    """同步设置固定在全局作用域（owner 0）读写：它是这台设备的配置，和当前请求是谁无关。"""
    return db.owner_scope(None, write_owner=0)


# 设置键 → 本模块配置字典里的字段名
_CONF_NAMES = {"sync_url": "url", "sync_username": "username", "sync_password": "password",
               "sync_passphrase": "passphrase", "sync_keep": "keep",
               "sync_include_credentials": "include_credentials"}


def enabled() -> bool:
    with _global():
        return bool(st.get("sync_enabled"))


def _config() -> dict:
    """当前的同步设置，含密钥明文——只在本模块内部用，不要直接回给接口。

    不抛错：库里的地址被手工改坏时 url 留空、原因放进 url_error，由 problem_of 报给面板，
    调度作业里不会因此冒出未处理异常。
    """
    with _global():
        saved = str(st.get("sync_url") or "")
        try:
            url, url_error = (clean_url(saved) if saved.strip() else ""), ""
        except SyncError as e:
            url, url_error = "", str(e)
        return {
            "enabled": bool(st.get("sync_enabled")),
            "url": url, "url_error": url_error,
            "username": str(st.get("sync_username") or "").strip(),
            "password": st.get("sync_password") or "",
            "passphrase": st.get("sync_passphrase") or "",
            "keep": max(1, min(int(st.get("sync_keep") or KEEP_DEFAULT), KEEP_MAX)),
            "include_credentials": st.get("sync_include_credentials") is not False,
        }


def problem_of(conf: dict) -> str:
    """还差什么才能同步；都能用了返回空串。"""
    if conf.get("url_error"):
        return str(conf["url_error"])
    if not conf["url"]:
        return "还没有填 WebDAV 地址"
    if not conf["passphrase"]:
        return "还没有填同步口令（云端的备份用它加密，换设备还原时也要它）"
    return ""


def public_config() -> dict:
    """给面板的配置：密钥只给「是否已设置」。地址回库里保存的原样，不替用户改写。"""
    conf = _config()
    problem = problem_of(conf)
    with _global():
        raw_url = str(st.get("sync_url") or "")
        last_at, last_result = str(st.get("sync_last_at") or ""), str(st.get("sync_last_result") or "")
        auto_time = str(st.get("auto_backup_time") or "")
    return {"enabled": conf["enabled"], "url": raw_url, "username": conf["username"],
            "password_set": bool(conf["password"]), "passphrase_set": bool(conf["passphrase"]),
            "keep": conf["keep"], "include_credentials": bool(conf["include_credentials"]),
            "configured": not problem, "problem": problem,
            "last_at": last_at, "last_result": last_result, "auto_backup_time": auto_time}


def config_with(body: dict | None = None) -> dict:
    """给「测试连接」用：库里保存的设置，叠上面板还没保存的值。

    密钥项传了非空值才覆盖（面板不回显密钥，留空表示沿用已保存的）；地址传了就按传的来，
    形状不对时原因放进 url_error，由 check() 报给面板。
    """
    out = dict(_config())
    body = body or {}
    for key in ("sync_username", "sync_password", "sync_passphrase"):
        if body.get(key):
            value = str(body[key])
            out[_CONF_NAMES[key]] = value.strip() if key == "sync_username" else value
    if body.get("sync_url") is not None:
        out["url"], out["url_error"] = "", ""
        text = str(body["sync_url"]).strip()
        if text:
            try:
                out["url"] = clean_url(text)
            except SyncError as e:
                out["url_error"] = str(e)
    return out


def save_config(body: dict) -> dict:
    """管理员保存同步设置。密钥项不传或传 None 表示不修改，传空串表示清除。"""
    body = body or {}
    patch: dict = {}
    for key in ("sync_url", "sync_username", "sync_password", "sync_passphrase"):
        if key in body and body[key] is not None:
            if not isinstance(body[key], str):
                raise SyncError(f"{key} 必须是字符串")
            patch[key] = body[key]
    for key in ("sync_enabled", "sync_include_credentials"):
        if key in body:
            patch[key] = body[key]
    if "sync_keep" in body:
        patch["sync_keep"] = body["sync_keep"]
    current = _config()
    url = str(patch.get("sync_url", current["url"])).strip()
    if url:
        clean_url(url)                                   # 形状不对当场拒绝
    if patch.get("sync_enabled") is True:
        # 开启前按「保存后的样子」检查一遍：地址、同步口令缺一不可
        after = {**current, **{_CONF_NAMES[key]: value for key, value in patch.items() if key in _CONF_NAMES}}
        missing = problem_of({**after, "url": url, "passphrase": str(after["passphrase"]).strip()})
        if missing:
            raise SyncError(f"开启同步前要先补上：{missing}")
    with _global():
        try:
            st.update(patch, include_sync=True)
        except ValueError as e:
            raise SyncError(str(e)) from None
    return public_config()


# ---------------------------------------------------------------- HTTP
TRANSPORT = None     # 测试里换成带 MockTransport 的回放器；生产是 None，照常直连 WebDAV


def _client(conf: dict, transport=None) -> httpx.Client:
    auth = (conf["username"], conf["password"]) if conf["username"] else None
    return httpx.Client(timeout=TIMEOUT, transport=transport or TRANSPORT, auth=auth, follow_redirects=False)


def _failure(action: str, resp) -> SyncError:
    status = resp.status_code
    if status == 401:
        if "digest" in (resp.headers.get("www-authenticate") or "").lower():
            return SyncError(f"{action}失败：这个 WebDAV 要求摘要认证（Digest），目前只支持 Basic 认证，"
                             "可以试试换应用专用密码", remote=True)
        return SyncError(f"{action}失败：WebDAV 认证没通过（账号或密码不对）", remote=True)
    text = {403: "WebDAV 拒绝访问，没有这个目录的读写权限",
            404: "WebDAV 上没有这个文件或目录",
            405: "WebDAV 不支持这个操作",
            409: "WebDAV 上没有上一级目录，先把要用的目录建好",
            423: "这个文件或目录正被锁着",
            507: "WebDAV 空间不足"}.get(status, f"WebDAV 返回了 HTTP {status}")
    return SyncError(f"{action}失败：{text}", remote=status in _REMOTE_STATUSES or status >= 500)


def _file_url(conf: dict, name: str) -> str:
    return conf["url"] + quote(name)


def _ensure_dir(cli: httpx.Client, conf: dict) -> bool:
    """目录在不在；不在就建（MKCOL）。返回这次有没有新建。已经在时有的服务回 405，也算在。"""
    resp = cli.request("PROPFIND", conf["url"], headers={"Depth": "0"}, content=_PROPFIND)
    if resp.status_code == 207:
        return False
    if resp.status_code != 404:
        raise _failure("检查目录", resp)
    resp = cli.request("MKCOL", conf["url"])
    if resp.status_code not in (200, 201, 204, 405):
        raise _failure("创建目录", resp)
    return resp.status_code != 405


def _read_limited(resp, limit: int, too_big: str) -> bytes:
    chunks, size = [], 0
    for chunk in resp.iter_bytes():
        size += len(chunk)
        if size > limit:
            raise SyncError(too_big)
        chunks.append(chunk)
    return b"".join(chunks)


def _entries(cli: httpx.Client, conf: dict) -> list[dict]:
    """列目录里属于本功能的文件（aicontrol-sync-*.json），新的在前。"""
    with cli.stream("PROPFIND", conf["url"], headers={"Depth": "1"}, content=_PROPFIND) as resp:
        if resp.status_code != 207:
            raise _failure("读取目录", resp)
        raw = _read_limited(resp, MAX_LIST, "WebDAV 目录列表太大：请指定一个专门放同步备份的目录")
    return _parse_listing(raw)


def _parse_listing(raw: bytes) -> list[dict]:
    lowered = raw.lower()
    if b"<!doctype" in lowered or b"<!entity" in lowered:
        raise SyncError("WebDAV 目录列表里带了 DTD / 实体声明，不解析", remote=True)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        raise SyncError("WebDAV 目录列表不是合法的 XML", remote=True) from None
    # 路径里不能再套 .format()：{DAV:} 本身带花括号，会被当成格式化字段
    def text_of(response, tag: str) -> str:
        node = response.find(f"{_DAV}propstat/{_DAV}prop/{_DAV}{tag}")
        return (node.text or "").strip() if node is not None else ""

    out = []
    for response in root.iter(f"{_DAV}response"):
        href = (response.findtext(f"{_DAV}href") or "").strip()
        kind = response.find(f"{_DAV}propstat/{_DAV}prop/{_DAV}resourcetype")
        if not href or (kind is not None and kind.find(f"{_DAV}collection") is not None):
            continue
        name = unquote(href.rstrip("/").rsplit("/", 1)[-1])
        if not NAME_RE.match(name):
            continue                     # 目录里别的文件：不认、不动
        try:
            size = int(text_of(response, "getcontentlength") or 0)
        except ValueError:
            size = 0
        out.append({"filename": name, "size": size, "last_modified": text_of(response, "getlastmodified")})
    return sorted(out, key=lambda item: item["filename"], reverse=True)


def list_remote(*, conf: dict | None = None, transport=None) -> list[dict]:
    conf = conf or _config()
    if not conf["url"]:
        raise SyncError("还没有填 WebDAV 地址")
    try:
        with _client(conf, transport) as cli:
            return _entries(cli, conf)
    except httpx.HTTPError as e:
        raise SyncError(f"读取目录失败：连不上 WebDAV（{type(e).__name__}）", remote=True) from None


def check(*, conf: dict | None = None, transport=None) -> dict:
    """测试连接：目录不在就建一个，再列一次目录。只要求地址填了（同步口令此时可以还没有）。"""
    conf = conf or config_with()
    if conf.get("url_error"):
        return {"ok": False, "message": str(conf["url_error"])}
    if not conf["url"]:
        return {"ok": False, "message": "还没有填 WebDAV 地址"}
    try:
        with _client(conf, transport) as cli:
            created = _ensure_dir(cli, conf)
            count = len(_entries(cli, conf))
    except SyncError as e:
        return {"ok": False, "message": str(e)}
    except httpx.HTTPError as e:
        return {"ok": False, "message": f"连接失败：连不上 WebDAV（{type(e).__name__}）"}
    return {"ok": True, "message": "连接正常" + ("，目录不存在，已创建" if created else "")
            + f"；云端有 {count} 份同步备份"}


def download(filename, *, conf: dict | None = None, transport=None) -> dict:
    """取回一份云端备份的信封（还没解密）。只认本功能自己的文件名。"""
    conf = conf or _config()
    name = str(filename or "")
    if not NAME_RE.match(name):
        raise SyncError("只能取回 aicontrol-sync- 开头、以 .json 结尾的同步备份")
    try:
        with _client(conf, transport) as cli:
            with cli.stream("GET", _file_url(conf, name)) as resp:
                if resp.status_code != 200:
                    raise _failure("下载", resp)
                raw = _read_limited(resp, MAX_FILE, "云端这份备份太大了")
    except httpx.HTTPError as e:
        raise SyncError(f"下载失败：连不上 WebDAV（{type(e).__name__}）", remote=True) from None
    try:
        envelope = json.loads(raw)
    except ValueError:
        raise SyncError("云端文件不是合法的 JSON", remote=True) from None
    if not isinstance(envelope, dict) or envelope.get("format") != backup_service.FORMAT:
        raise SyncError("云端文件不是 aiControl 的备份", remote=True)
    return envelope


def restore(filename, mode: str = "merge", *, conf: dict | None = None, transport=None) -> dict:
    """从云端备份还原（走和手动导入同一条路：merge 只补本机没有的，replace 先清空再写）。"""
    conf = conf or _config()
    if not conf["passphrase"]:
        raise SyncError("还原需要同步口令（这份备份上传时就是用它加密的）")
    envelope = download(filename, conf=conf, transport=transport)
    return backup_service.import_backup(envelope, conf["passphrase"], "replace" if mode == "replace" else "merge")


def _prune(cli: httpx.Client, conf: dict) -> list[str]:
    removed = []
    for old in _entries(cli, conf)[conf["keep"]:]:
        if cli.request("DELETE", _file_url(conf, old["filename"])).status_code in (200, 202, 204, 404):
            removed.append(old["filename"])
    return removed


def _remember(ok: bool, message: str, **extra) -> dict:
    """记下这次同步的时间和结果（面板上看「上次同步」），并写一行运行日志。"""
    try:
        with _global():
            st.update({"sync_last_at": db.now(), "sync_last_result": message[:300]}, include_sync=True)
    except Exception:                     # 记结果失败不影响同步本身的结论
        pass
    (runlog.info if ok else runlog.warn)("sync", f"云端同步：{message}")
    return {"ok": ok, "skipped": False, "message": message, **extra}


def upload(*, conf: dict | None = None, transport=None, now: str | None = None) -> dict:
    """做一份口令加密的备份传到 WebDAV，再按保留份数清理云端旧备份。

    不抛错：配置不全、没开启、WebDAV 那边失败都如实返回 {"ok": False, "message": …}，
    调度作业和面板「立即同步」据此提示。清理旧备份失败不算同步失败（新备份已经传上去了）。
    """
    conf = conf or _config()
    if not conf["enabled"]:
        return {"ok": False, "skipped": True, "message": "云端同步没有开启"}
    missing = problem_of(conf)
    if missing:
        return {"ok": False, "skipped": True, "message": missing}
    try:
        envelope = backup_service.export(conf["passphrase"], conf["include_credentials"])
        body = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
        if len(body) > MAX_FILE:
            return _remember(False, f"同步失败：这份备份有 {len(body) // 1024 // 1024} MB，超过上限")
        digits = "".join(ch for ch in str(now or db.now()) if ch.isdigit())[:14]
        name = f"{PREFIX}{digits[:8]}-{digits[8:14] or '000000'}.json"
        with _client(conf, transport) as cli:
            _ensure_dir(cli, conf)
            resp = cli.put(_file_url(conf, name), content=body, headers={"Content-Type": "application/json"})
            if resp.status_code not in (200, 201, 204):
                raise _failure("上传", resp)
            try:
                removed = _prune(cli, conf)
            except (SyncError, httpx.HTTPError):
                removed = []
                runlog.warn("sync", "云端同步：新备份已上传，但清理旧备份没成功")
    except SyncError as e:
        return _remember(False, str(e))
    except backup_service.BackupError as e:
        return _remember(False, f"同步失败：{e}")
    except httpx.HTTPError as e:
        return _remember(False, f"同步失败：连不上 WebDAV（{type(e).__name__}）")
    except OSError as e:
        return _remember(False, f"同步失败：读写本地数据出错（{type(e).__name__}）")
    summary = envelope["summary"]
    message = f"已上传 {name}（账号 {summary['accounts']} 个" + ("" if summary["credentials"] else "，不含凭据") + "）"
    if removed:
        message += f"，清理云端旧备份 {len(removed)} 份"
    return _remember(True, message, filename=name, size=len(body), accounts=summary["accounts"], removed=removed)
