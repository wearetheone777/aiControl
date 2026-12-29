"""F76 运行日志：落盘前脱敏（F95）的滚动日志 + 内存环形缓冲，给面板「运行日志」页读。

为什么要有它：以前日志只进 stdout，服务一重启就什么都不剩，出问题只能靠用户复述。这里把运行期事件
（接口 500、调度器 / uvicorn 冒到顶层的错误，后续再接任务与网关）写进 数据目录/logs/run.log，
2 MB 一轮转、留 3 份。

为什么脱敏集中在 handler 里做：错误信息、请求地址、异常栈里经常带着令牌（JWT、access_token=…、Authorization 头），
各个调用点各记各的迟早会漏。写盘前统一过一遍 redact()，磁盘上和内存缓冲里都只有脱敏后的文本。

同一套 redact() 也用在其它几个出口上（F95 补）：平台返回的错误文字（适配器的 message / detail）除了进运行日志，
还会落进任务执行日志、动作记录、签到记录、通知记录并经通知渠道发到外部、进网关请求日志——这几处都在各自
落库 / 外发之前过一遍，见 task_service._log、runner._save、checkin_service._record_detail、notifier._insert / deliver、
gateway/usage.record。
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import re
import subprocess
import sys
import threading
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path

from .. import config

LOGGER_NAME = "aicontrol.run"
FILE_NAME = "run.log"
MAX_BYTES = 2 * 1024 * 1024      # 单个文件上限，超过就轮转
BACKUP_COUNT = 3                 # run.log.1 … run.log.3
RING_SIZE = 500                  # 内存里留最近这么多条，接口只读内存
TAIL_BYTES = 256 * 1024          # 回读文件时只读每个文件的末尾这么多
TAIL_TARGET = 2000               # 回读时凑够这么多条（或读完全部备份）就停
TIME_FMT = "%Y-%m-%dT%H:%M:%S"

# 级别筛选是「至少这个级别」：选「警告」时错误也要出来
LEVEL_SETS = {
    "INFO": {"INFO", "WARNING", "ERROR", "CRITICAL"},
    "WARN": {"WARNING", "ERROR", "CRITICAL"},
    "ERROR": {"ERROR", "CRITICAL"},
}

# 敏感字段名：查询串 / JSON / k=v 里的 key。access_token、apiKey、refresh-token 这类带分隔符的写法也算；
# 前面不能紧贴字母数字，monkey=、max_tokens= 这类普通字段不动。
_KEY = (r"(?<![A-Za-z0-9])(?:access[-_]?token|refresh[-_]?token|id[-_]?token|api[-_]?token|api[-_]?key"
        r"|secret[-_]?key|private[-_]?key|client[-_]?secret|app[-_]?secret|token|key|secret|password|passwd"
        r"|pwd|cookie|authorization|sign)")
# 不带引号的值：第一个字符必须是实义字符（只是空格或逗号的不算值，否则 key: "…" 脱敏后会被再抹一遍）；
# 遇到 & ; 引号 括号 竖线这些结构符就断；空格和逗号在结构符之前、或后面跟着「下一个 key=value / "key":」时也算断，
# 这样 `password=my secret pass` 整段被抹掉，`password=abc status=ok` 又不会连 status 一起吞。
_PLAIN_VALUE = r"""[^\s&;|"'<>,\]\)}\\](?:[^\s&;|"'<>,\]\)}\\]|\\.|[ ,](?!\s*[&;|"'<>,\]\)}\\])(?!\s*["']?[\w\-]+["']?\s*[=:](?!//)))*"""
_FLAGS = re.IGNORECASE

_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)
_AUTH_SCHEME = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{6,}", _FLAGS)
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{3,}\.[A-Za-z0-9_-]{3,}\.[A-Za-z0-9_-]*")
_KV_QUOTED = re.compile("(?P<pre>" + _KEY + r"""["']?\s*[=:]\s*)(?:"[^"\\]*(?:\\.[^"\\]*)*"|'(?:[^'\\]|\\.)*')""",
                        _FLAGS)
# Cookie / Authorization 这两个头的值本身带分号和空格（a=1; b=2），一律抹到行尾；已经是 *** 的不重复处理
_HEADER = re.compile(r"\b(?P<pre>(?:cookie|authorization)[\"']?\s*[=:]\s*)(?!\*{3})[^\n\"']+", _FLAGS)
_KV_PLAIN = re.compile("(?P<pre>" + _KEY + r'''["']?\s*[=:]\s*)''' + _PLAIN_VALUE, _FLAGS)
# 不带空格的长串：32 位以上的十六进制（sha256 等）、以及 32 位以上且含数字的 base64 / base64url 串。
# 斜杠不算进去，URL 路径 /v1/some/long/path/… 不会被整段当成密钥；等号只允许出现在串尾（base64 的补位），
# 串中间有等号的（b64=QmFz…）说明等号前面是键名，从等号后面开始匹配。
_HEX = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{32,}(?![0-9A-Za-z])")
_OPAQUE = re.compile(r"(?<![A-Za-z0-9_-])(?=[A-Za-z0-9_-]{32,}(?![A-Za-z0-9_-]))(?=[A-Za-z0-9_-]*[0-9])"
                     r"[A-Za-z0-9_-]+={0,2}")

# 备份文件名放行（2026-12-29）：演练结论与台账正文里必带备份文件名（auto-20261229-033000.json、
# aicontrol-online-20261228-041516.json），而它常常长到 32 位以上又带数字，会被下面的 _OPAQUE 整段抹成
# ***.json —— 人就看不出刚才演练的是哪一份备份了（真机验收拓出）。文件名不是凭据，所以先摘出来占位、
# 脱敏完再放回。放行范围刻意很窄：只认「本工具备份名」——auto/manual/aicontrol 前缀 + YYYYMMDD-HHMMSS
# 时间戳 + 备份类扩展名；像令牌的文件名（40 位十六进制 + .json）照旧整段抹掉，换后缀混不过去
# （见 tests/test_drill_status.py::test_long_filename_is_not_a_loophole）。
_BACKUP_FILE = re.compile(
    r"(?<![A-Za-z0-9._-])(?:auto|manual|aicontrol)[A-Za-z0-9_.-]*"
    r"-\d{8}-\d{6}[A-Za-z0-9_.-]*\.(?:json|sqlite3?|db|bak|zip)(?![A-Za-z0-9_-])", _FLAGS)

_LINE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d) ([A-Z]+) \[([^\]\n]*)\] (.*)$", re.S)

_RING: deque[dict] = deque(maxlen=RING_SIZE)
_RING_LOCK = threading.Lock()
_HANDLER = None        # install() 后是 _Handler；类型写在注释里是因为类定义在下面
_BRIDGE = None         # 挂在根记录器上的 _RootBridge


def _stash_files(text: str) -> tuple[str, list[str]]:
    """把备份文件名换成占位符：占位符里只有 \\x00 包着的序号，任何一条脱敏规则都不认它。"""
    kept: list[str] = []

    def take(match) -> str:
        kept.append(match.group(0))
        return "\x00" + str(len(kept) - 1) + "\x00"

    return _BACKUP_FILE.sub(take, text), kept


def _unstash_files(text: str, kept: list[str]) -> str:
    for index, name in enumerate(kept):
        text = text.replace("\x00" + str(index) + "\x00", name)
    return text


def redact(text) -> str:
    """F95 脱敏：JWT、Bearer / Basic 令牌、敏感字段的值（查询串 / JSON / k=v）、32 位以上的十六进制或 base64 长串 → ***。
    普通文本（中文、cron、URL 路径、短 ID）不动；**备份文件名放行**（见 _BACKUP_FILE，演练结论里要认出是哪份备份）。"""
    if not text:
        return ""
    text, kept = _stash_files(str(text))      # 备份文件名先摘出去，脱敏完原样放回
    text = _PEM.sub("***", text)
    text = _AUTH_SCHEME.sub(r"\1 ***", text)
    text = _JWT.sub("***", text)
    # 引号里的值保留引号，JSON 看着还是 JSON
    text = _KV_QUOTED.sub(lambda m: m.group("pre") + m.group(0)[-1] + "***" + m.group(0)[-1], text)
    text = _HEADER.sub(lambda m: m.group("pre") + "***", text)
    text = _KV_PLAIN.sub(lambda m: m.group("pre") + "***", text)
    text = _HEX.sub("***", text)
    text = _OPAQUE.sub("***", text)
    return _unstash_files(text, kept)


def redact_deep(value):
    """F95 补：给要整包落库 / 外发的结构用（动作记录的 detail、通知的 card）——字符串逐个 redact()，
    字典 / 列表 / 元组递归进去，键名和其它类型的值不动。已经脱敏过的再过一遍也不会变。"""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {key: redact_deep(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_deep(item) for item in value]
    return value


def log_dir() -> Path:
    return Path(config.DATA_DIR) / "logs"


def log_file() -> Path:
    return log_dir() / FILE_NAME


def can_open_folder() -> bool:
    """这台机器上能不能在文件管理器里打开日志文件夹：安卓壳没有桌面可开；桌面安装包和本机浏览器模式可以。"""
    from . import host
    return host.form() != host.ANDROID


def open_folder() -> Path:
    """在系统的文件管理器里打开日志文件夹（还没建就先建出来）。系统里没有可用的打开程序时抛 OSError。"""
    path = log_dir()
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(path)
    elif sys.platform == "darwin":
        _spawn("open", str(path))
    else:
        _spawn("xdg-open", str(path))
    return path


def _spawn(*cmd: str) -> None:
    """另起一个进程去开文件夹：不继承本进程的输入输出，也不挂在它下面一起被回收。"""
    try:
        subprocess.Popen(list(cmd), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except FileNotFoundError:
        raise OSError(f"这台机器上没有 {cmd[0]}") from None


def _rotated() -> list[Path]:
    """当前日志 + 轮转备份，新的在前。"""
    base = log_file()
    return [base] + [base.with_name(f"{FILE_NAME}.{i}") for i in range(1, BACKUP_COUNT + 1)]


class _Formatter(logging.Formatter):
    """「时间 级别 [来源] 内容」；异常栈缩进到下面各行。整段过一遍脱敏后才交出去。"""

    def __init__(self):
        super().__init__("%(asctime)s %(levelname)s [%(source)s] %(message)s", TIME_FMT)

    def format(self, record):
        # 自己没指定来源的记录（根记录器上第三方库冒出来的）用 logger 名当来源
        record.source = getattr(record, "source", "") or record.name
        head, _, rest = super().format(record).partition("\n")
        return redact(head + ("\n".join([""] + ["    " + line for line in rest.split("\n")]) if rest else ""))


class _Handler(logging.handlers.RotatingFileHandler):
    def emit(self, record):
        try:
            line = self.format(record)
            if self.stream is None:
                self.stream = self._open()
            if self.maxBytes > 0:
                self.stream.seek(0, 2)  # 文本 append 模式下 tell() 要先 seek 到末尾才准
                # tell() 是字节偏移，这一行的大小也得按编码后的字节数算：按字符数算的话，
                # 中文多的日志能把上限撑到三倍（UTF-8 下一个汉字三个字节）
                size = len((line + self.terminator).encode(self.encoding or "utf-8", "replace"))
                if self.stream.tell() + size >= self.maxBytes:
                    try:
                        self.doRollover()
                    except OSError:
                        pass            # 备份被别的进程占着等：轮转失败就继续写当前文件
                if self.stream is None:
                    self.stream = self._open()
            self.stream.write(line + self.terminator)
            self.flush()
            match = _LINE.match(line)
            if match:
                _RING.append(dict(zip(("time", "level", "source", "message"), match.groups())))
        except Exception:
            self.handleError(record)


# 这些日志器在真实部署里不向根记录器传播：uvicorn 的默认日志配置把 `uvicorn` 这一层设成 propagate=False，
# 它和 uvicorn.error 的告警到不了根记录器，桥接得直接挂在它们身上。uvicorn 每次重新配置日志都会清掉已有处理器，
# 所以 install() 每次调用都补挂一遍（服务启动时 uvicorn 已经配好日志，lifespan 里再装，顺序正好）。
BRIDGE_LOGGERS = ("uvicorn",)


class _RootBridge(logging.Handler):
    """挂在根记录器（和 BRIDGE_LOGGERS）上：APScheduler / uvicorn / Starlette 冒到顶层的 WARNING 及以上
    转给同一个文件处理器。根记录器的级别被别处调成 DEBUG 时，也不会把各库的 INFO 噪声灌进文件。"""

    def emit(self, record):
        if record.levelno < logging.WARNING or _HANDLER is None or getattr(record, "_aic_runlog", False):
            return
        record._aic_runlog = True     # 既挂在 uvicorn 上、又传播到根记录器的同一条记录只落一次
        _HANDLER.handle(record)


def _attach_bridges() -> None:
    """把桥接补挂到不向根记录器传播的第三方日志器上（被它们重新配置日志清掉了就再挂回去）。"""
    for name in BRIDGE_LOGGERS:
        log = logging.getLogger(name)
        if _BRIDGE is not None and _BRIDGE not in log.handlers:
            log.addHandler(_BRIDGE)


def _read_tail(path: Path) -> str:
    size = path.stat().st_size
    with open(path, "rb") as f:
        f.seek(max(0, size - TAIL_BYTES))
        return f.read(TAIL_BYTES).decode("utf-8", errors="replace")


def _parse(text: str, partial: bool) -> list[dict]:
    """把文件内容解析回条目；不以时间开头的行是上一条的多行内容（异常栈）。"""
    lines = text.splitlines()      # Windows 文本模式写出的行尾带回车（\r\n），按行切时要把回车一并去掉
    if partial and lines:
        lines = lines[1:]      # 从中间截断的第一行不完整，丢掉
    entries: list[dict] = []
    for line in lines:
        match = _LINE.match(line)
        if match:
            entries.append(dict(zip(("time", "level", "source", "message"), match.groups())))
        elif entries and line:
            entries[-1]["message"] += "\n" + line
    return entries


def _tail() -> tuple[list[dict], int]:
    """从文件末尾回读，新的在前读：当前文件里的条目不够时继续读轮转备份。返回 (按时间先后排好的条目, 解析到的条数)。"""
    entries: list[dict] = []
    scanned = 0
    for path in _rotated():
        if not path.is_file():
            continue
        part = _parse(_read_tail(path), path.stat().st_size > TAIL_BYTES)
        if not part:
            continue
        scanned += len(part)
        entries[:0] = part
        if len(entries) >= TAIL_TARGET:
            break
    return entries, scanned


def install() -> bool:
    """挂上处理器（幂等，测试里可以反复调）。日志目录建不出来或文件打不开（只读存储、磁盘满）时返回 False，
    不影响服务启动。装好后把文件末尾的旧日志预读进缓冲：重启后页面上还看得到重启前发生了什么。"""
    global _HANDLER, _BRIDGE
    if _HANDLER is not None:
        _attach_bridges()
        return True
    try:
        log_dir().mkdir(parents=True, exist_ok=True)
        handler = _Handler(str(log_file()), maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8")
    except Exception:
        return False
    handler.setFormatter(_Formatter())
    log = logging.getLogger(LOGGER_NAME)
    log.setLevel(logging.INFO)
    log.propagate = False
    log.addHandler(handler)
    bridge = _RootBridge(level=logging.WARNING)
    logging.getLogger().addHandler(bridge)
    _HANDLER, _BRIDGE = handler, bridge
    _attach_bridges()
    try:
        seed = _tail()[0][-RING_SIZE:]
        with _RING_LOCK:
            _RING.clear()
            _RING.extend(seed)
    except OSError:
        pass
    return True


def uninstall() -> None:
    """摘掉处理器并关文件（测试用；Windows 上不关文件临时目录删不掉）。"""
    global _HANDLER, _BRIDGE
    handler, bridge = _HANDLER, _BRIDGE
    _HANDLER = _BRIDGE = None
    for attached in (handler, bridge):
        if attached is not None:
            for name in ("", LOGGER_NAME, *BRIDGE_LOGGERS):
                logging.getLogger(name).removeHandler(attached)
            attached.close()
    with _RING_LOCK:
        _RING.clear()


def _log(level: int, source: str, message, exc_info=None) -> None:
    """记日志永远不能把调用方带崩：处理器没装、格式化出错都吞掉。"""
    try:
        logging.getLogger(LOGGER_NAME).log(level, message, extra={"source": source}, exc_info=exc_info)
    except Exception:
        pass


def info(source: str, message) -> None:
    _log(logging.INFO, source, message)


def warn(source: str, message) -> None:
    _log(logging.WARNING, source, message)


def error(source: str, message) -> None:
    _log(logging.ERROR, source, message)


def exception(source: str, message) -> None:
    """在 except 块里调：连同异常栈一起记为 ERROR。"""
    _log(logging.ERROR, source, message, exc_info=True)


def files() -> list[dict]:
    """当前日志与轮转备份，新的在前：[{name, bytes}]。"""
    out = []
    for path in _rotated():
        try:
            out.append({"name": path.name, "bytes": path.stat().st_size})
        except OSError:
            continue
    return out


def read(q: str = "", level: str = "", hours=None, limit: int = 200) -> dict:
    """读日志：内存缓冲优先，缓冲是空的（刚清空 / 处理器没装）才回读文件末尾。

    level 是「至少这个级别」（warn 含 error）；q 对来源和内容做不分大小写的子串匹配；hours 限定最近几小时。
    结果按时间先后排，超过 limit 时只留最新的那些并把 truncated 置真。
    """
    with _RING_LOCK:
        lines = list(_RING)
    origin = "buffer"
    if lines:
        scanned = len(lines)
    else:
        try:
            lines, scanned = _tail()
        except OSError:
            lines, scanned = [], 0
        origin = "file"
    allowed = LEVEL_SETS.get((level or "").upper())
    since = (datetime.now() - timedelta(hours=hours)).strftime(TIME_FMT) if hours else ""
    needle = str(q or "").strip().lower()
    hits = [x for x in lines
            if (not allowed or x["level"] in allowed)
            and (not since or x["time"] >= since)
            and (not needle or needle in f"{x['source']} {x['message']}".lower())]
    limit = max(1, int(limit))
    listing = files()
    return {"lines": hits[-limit:], "returned": min(len(hits), limit), "scanned": scanned,
            "truncated": len(hits) > limit, "origin": origin,
            "file_bytes": listing[0]["bytes"] if listing else 0, "files": listing,
            # F76 补：日志文件夹在哪、这台机器上能不能替用户在文件管理器里打开它
            "folder": str(log_dir()), "can_open": can_open_folder()}


def clear() -> int:
    """清空：缓冲区、当前文件（截成 0 字节）、轮转备份。返回删掉的备份个数。"""
    with _RING_LOCK:
        _RING.clear()
    handler = _HANDLER
    if handler is not None:
        handler.acquire()
    try:
        removed = 0
        for path in _rotated()[1:]:
            try:
                path.unlink()
                removed += 1
            except OSError:
                continue
        try:
            with open(log_file(), "w", encoding="utf-8"):
                pass        # 只截断不删：处理器还握着这个文件，截断后接着往末尾写
        except OSError:
            pass
        return removed
    finally:
        if handler is not None:
            handler.release()
