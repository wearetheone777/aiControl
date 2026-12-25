"""F76 运行日志 / F95 写盘前脱敏：脱敏规则、写读回环、级别 / 关键词 / 时间筛选、轮转、清空、接口。

每个用例一套独立的日志目录（tmp_path）：先卸掉别的测试文件或 lifespan 装上的处理器，再指向临时目录重装。
"""
import base64
import copy
import json
import logging.config
import os
import sys
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient
from uvicorn.config import LOGGING_CONFIG

from app import config, web
from app.db import init_db, reset_data
from app.main import app, build_app
from app.services import runlog

JWT = ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0."
       "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U")
SHA = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
B64 = base64.b64encode(b"Base64SecretTokenValue1234567890").decode()
PADDED = base64.b64encode(b"AnotherOpaqueSecretValue-With-Padding!!").decode()   # 38 字节 → 52 位，带 = 补位
ORDINARY = ("任务「早间签到」下次运行 0 8 * * *（工作日 30 12 * * *，截止 22:00）"
            " | 签到成功，+10 积分；已连续 5 天，账号 #42（task-7 / a1b2c3d4）"
            " | POST https://api.example.com/v1/chat/completions?model=gpt-4o -> 200，耗时 1.25s"
            " | 输入 tokens: 120，输出 tokens: 45，max_tokens=4096"
            " | C:\\code\\zcode\\aiControl\\backend\\app\\main.py 第 12 行 | token 已过期，需要重新登录 | Key 已禁用"
            " | 2026-12-18T22:10:05 调度器启动 | sk-short-abc | 客户端版本 1.2.3，设备 device_id=12345678901234567890")


@pytest.fixture()
def logs(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    runlog.uninstall()
    assert runlog.install() is True
    return tmp_path / "logs"


@pytest.fixture()
def uvicorn_logging():
    """按服务真实的启动方式（app/server.py 里的 uvicorn.Config）套上 uvicorn 的默认日志配置，用完还原。

    不套的话 uvicorn.error 没有处理器、会一路传播到根记录器，测试通过但线上抓不到——第一版就是这么漏的。
    """
    names = ("uvicorn", "uvicorn.error", "uvicorn.access")
    before = {name: (list(logging.getLogger(name).handlers), logging.getLogger(name).propagate,
                      logging.getLogger(name).level) for name in names}
    logging.config.dictConfig(copy.deepcopy(LOGGING_CONFIG))
    yield
    for name in names:
        log = logging.getLogger(name)
        for attached in list(log.handlers):
            if attached not in before[name][0] and attached is not runlog._BRIDGE:
                log.removeHandler(attached)
                attached.close()
        log.propagate, log.level = before[name][1], before[name][2]


@pytest.fixture()
def client(logs):
    init_db()
    with TestClient(app) as c:  # 进入 lifespan：会再调一次 install()（幂等）
        reset_data()
        yield c


def _lines(**kw):
    return [(x["level"], x["source"], x["message"]) for x in runlog.read(**kw)["lines"]]


@pytest.mark.parametrize("raw, masked", [
    (f"Authorization: Bearer {JWT}", "Authorization: ***"),
    ("Bearer abc.DEF-123_456", "Bearer ***"),
    (f"token={JWT}", "token=***"),
    ("Authorization: Basic dXNlcjpwYXNzdzByZA==", "Authorization: ***"),
    ("GET /v1/chat?access_token=abc123.def&model=x&api_key=sk-live-00112233&sign=deadbeef99&ts=1700000000",
     "GET /v1/chat?access_token=***&model=x&api_key=***&sign=***&ts=1700000000"),
    ('{"token": "t0k", "password": "p@ss \\"w0rd", "refreshToken": "r1", "client_secret": "cs-1", "user": "bob"}',
     '{"token": "***", "password": "***", "refreshToken": "***", "client_secret": "***", "user": "bob"}'),
    ("{'passwd': 'p w', 'n': 1}", "{'passwd': '***', 'n': 1}"),
    ('{"token": null, "user": "bob"}', '{"token": ***, "user": "bob"}'),
    ("password=hunter2 status=ok", "password=*** status=ok"),
    ("client_secret: s3cr3t-xyz", "client_secret: ***"),
    ("smtp_password=pw-1 | 密码key=abc123 | x-api-key: sk-ant-99887766",
     "smtp_password=*** | 密码key=*** | x-api-key: ***"),
    ("password=my secret pass with spaces", "password=***"),
    ("Cookie: sid=abc1234567; theme=dark", "Cookie: ***"),
    ("Set-Cookie: sid=xyz9876543; Path=/; HttpOnly", "Set-Cookie: ***"),
    (f"sha256={SHA}", "sha256=***"),
    (f"b64={B64}", "b64=***"),
    (f"padded={PADDED}", "padded=***"),
    ("-----BEGIN PRIVATE KEY-----\nMIIabc\n-----END PRIVATE KEY-----", "***"),
])
def test_redact_masks_tokens_and_secrets(raw, masked):
    assert runlog.redact(raw) == masked


def test_redact_keeps_ordinary_text():
    assert runlog.redact(ORDINARY) == ORDINARY
    assert runlog.redact("") == "" and runlog.redact(None) == ""


def test_write_then_read_round_trip(logs):
    runlog.info("task", "任务开始")
    runlog.warn("gateway", "上游限流")
    runlog.error("api", "请求失败")
    try:
        raise ValueError("boom 参数非法")
    except ValueError:
        runlog.exception("api", "GET /api/x 未处理异常")
    assert _lines()[:3] == [("INFO", "task", "任务开始"), ("WARNING", "gateway", "上游限流"), ("ERROR", "api", "请求失败")]
    entry = runlog.read()["lines"][3]
    assert (entry["level"], entry["source"]) == ("ERROR", "api")
    assert entry["message"].startswith("GET /api/x 未处理异常\n    Traceback (most recent call last):\n")
    assert "ValueError: boom 参数非法" in entry["message"]
    assert set(entry) == {"time", "level", "source", "message"} and entry["time"].startswith(datetime.now().strftime("%Y-%m-%dT"))
    # 文件格式：ISO 时间 级别 [来源] 内容；异常栈缩进 4 格跟在后面
    text = (logs / "run.log").read_text("utf-8")
    assert " INFO [task] 任务开始\n" in text and " WARNING [gateway] 上游限流\n" in text
    assert " ERROR [api] 请求失败\n" in text
    assert " ERROR [api] GET /api/x 未处理异常\n    Traceback (most recent call last):\n" in text
    assert "ValueError: boom 参数非法\n" in text and text.endswith("\n")


def test_secret_never_reaches_disk(logs):
    runlog.info("task", f"请求失败 token=abc123def {JWT} password=hunter2 sha256={SHA}")
    runlog.exception("api", "https://h/v1/x?access_token=QUERYSECRET&key=KEYSECRET")
    runlog.error("gateway", f"Bearer BEARERSECRET123 Authorization: Bearer {B64}")
    raw = (logs / "run.log").read_bytes()
    for secret in (JWT, "abc123def", "hunter2", SHA, "QUERYSECRET", "KEYSECRET", "BEARERSECRET123", B64):
        assert secret.encode() not in raw, secret
    assert b"token=***" in raw and b"access_token=***&key=***" in raw and b"Authorization: ***" in raw
    assert all("***" in x["message"] for x in runlog.read()["lines"])     # 内存缓冲里同样只有脱敏后的文本


def test_level_query_and_hours_filters(logs, monkeypatch):
    for i in range(3):
        runlog.info("task", f"日常 {i}")
    runlog.warn("gateway", "上游限流")
    runlog.error("api", "请求失败")
    logging.getLogger("aicontrol.run").critical("严重故障", extra={"source": "api"})
    assert [m for _, _, m in _lines(level="warn")] == ["上游限流", "请求失败", "严重故障"]  # warn 含 error / critical
    assert [m for _, _, m in _lines(level="ERROR")] == ["请求失败", "严重故障"]
    assert len(_lines(level="info")) == 6
    assert [m for _, _, m in _lines(q="API")] == ["请求失败", "严重故障"]            # 关键词对来源也生效
    assert [m for _, _, m in _lines(q="日常")] == ["日常 0", "日常 1", "日常 2"]
    assert _lines(q="不存在的词") == []
    out = runlog.read(limit=2)
    assert [x["message"] for x in out["lines"]] == ["请求失败", "严重故障"]       # 超出 limit 留最新的
    assert (out["returned"], out["truncated"], out["scanned"], out["origin"]) == (2, True, 6, "buffer")

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now() + timedelta(hours=3)

    monkeypatch.setattr(runlog, "datetime", Later)
    assert runlog.read(hours=1)["lines"] == []                                   # 三小时后：全都不在「最近 1 小时」里
    assert runlog.read(hours=168)["scanned"] == 6


def test_rotation_at_size_cap(logs, monkeypatch):
    monkeypatch.setattr(runlog._HANDLER, "maxBytes", 3000)
    line = "这一行写长一点好让文件快点写满 abcdefghijklmnopqrstuvwxyz"
    for i in range(300):
        runlog.info("task", f"轮转测试第 {i} 行，{line}")
    assert [f["name"] for f in runlog.files()] == ["run.log", "run.log.1", "run.log.2", "run.log.3"]   # 只留 3 份备份
    assert all(f["bytes"] <= 3000 + 200 for f in runlog.files())                  # 每个文件都不超过上限（一行以内）
    assert [x["message"] for x in runlog.read(limit=1000)["lines"][-2:]] == [
        f"轮转测试第 298 行，{line}", f"轮转测试第 299 行，{line}"]


def test_rotation_counts_bytes_not_characters(logs, monkeypatch):
    """轮转按编码后的字节数算：一行里全是中文时字符数只有字节数的三分之一，不能因此让文件超出上限。"""
    monkeypatch.setattr(runlog._HANDLER, "maxBytes", 2000)
    line = "中文日志的一行" * 10            # 70 个汉字 = 70 个字符，UTF-8 下 210 字节
    for i in range(40):
        runlog.info("task", f"{line} 第 {i} 条")
    files = runlog.files()
    assert len(files) > 1                                          # 确实发生过轮转
    assert all(f["bytes"] <= 2000 + 8 for f in files), files       # 每个文件都不超过上限（Windows 换行多 1 字节）


def test_file_tail_when_buffer_is_empty(logs, monkeypatch):
    """缓冲是空的（另一个进程在读 / 处理器没装）：回读文件末尾，轮转备份里的也接上，最新的在后。"""
    monkeypatch.setattr(runlog._HANDLER, "maxBytes", 2500)
    try:
        raise KeyError("missing")
    except KeyError:
        runlog.exception("api", "带异常栈的一条")
    for i in range(120):
        runlog.info("task", f"回读 {i}")
    runlog.uninstall()
    current = logs / "run.log"
    current.write_text("孤立的一行，不是日志格式\n" + current.read_text("utf-8"), encoding="utf-8")   # 开头的残行丢弃
    out = runlog.read(limit=1000)
    assert (out["origin"], out["truncated"], out["scanned"]) == ("file", False, 121)
    assert len(out["lines"]) == 121 and out["lines"][-1]["message"] == "回读 119"
    assert out["lines"][0]["level"] == "ERROR" and out["lines"][0]["message"].startswith("带异常栈的一条\n    Traceback")
    assert "KeyError: 'missing'" in out["lines"][0]["message"]
    assert out["file_bytes"] > 0 and out["files"][0]["name"] == "run.log" and len(out["files"]) >= 2
    small = runlog.read(limit=5)
    assert (small["returned"], small["truncated"], small["scanned"]) == (5, True, 121)
    assert small["lines"][-1]["message"] == "回读 119"
    assert runlog.read(q="回读 119")["lines"][0]["message"] == "回读 119"


def test_install_seeds_buffer_from_previous_run(logs):
    """重启前的日志还在：装上处理器时把文件末尾预读进缓冲，页面上不会一重启就空了。"""
    runlog.info("task", "重启前的一条")
    runlog.uninstall()
    assert runlog.read()["lines"][0]["message"] == "重启前的一条"                  # 缓冲空了才回读文件
    assert runlog.install() is True
    assert _lines() == [("INFO", "task", "重启前的一条")] and runlog.read()["origin"] == "buffer"
    runlog.info("app", "服务启动")
    assert [m for _, _, m in _lines()] == ["重启前的一条", "服务启动"]


def test_clear_truncates_and_removes_backups(logs, monkeypatch):
    monkeypatch.setattr(runlog._HANDLER, "maxBytes", 2500)
    for i in range(120):
        runlog.info("task", f"清空前 {i}")
    assert (logs / "run.log.1").exists()
    assert runlog.clear() >= 1
    assert (logs / "run.log").stat().st_size == 0
    assert not any((logs / f"run.log.{i}").exists() for i in (1, 2, 3))
    assert runlog.files() == [{"name": "run.log", "bytes": 0}]
    assert runlog.read()["lines"] == []
    runlog.info("task", "清空后还能继续写")
    assert _lines() == [("INFO", "task", "清空后还能继续写")]
    assert (logs / "run.log").read_text("utf-8").count("\n") == 1


def test_root_logger_warnings_are_captured(logs, uvicorn_logging):
    """uvicorn 的日志器按服务真实的启动方式配过（propagate 关着）：它的告警也要进文件。"""
    # 顺序和服务真实启动一致：uvicorn 先配好自己的日志器，lifespan 里再 install() 把桥接挂上去
    runlog.uninstall()
    assert runlog.install() is True
    try:
        raise RuntimeError("job failed")
    except RuntimeError:
        logging.getLogger("apscheduler.executors.default").exception("任务作业炸了")
    logging.getLogger("uvicorn.error").warning("端口被占用")
    logging.getLogger("some.noisy.lib").info("info 噪声不进文件")
    logging.getLogger("aicontrol.run.api").warning("子记录器冒上来的也进")
    lines = runlog.read()["lines"]
    assert [(x["level"], x["source"]) for x in lines] == [("ERROR", "apscheduler.executors.default"),
                                                          ("WARNING", "uvicorn.error"), ("WARNING", "aicontrol.run.api")]
    assert lines[0]["message"].startswith("任务作业炸了\n    Traceback") and "RuntimeError: job failed" in lines[0]["message"]


def test_bridge_survives_uvicorn_reconfiguring_its_logging(logs, uvicorn_logging):
    """已经装好的桥接被 uvicorn 重新配置日志清掉后，下一次 install() 补挂回去；没挂回去之前 uvicorn 的告警会丢。"""
    assert runlog._BRIDGE not in logging.getLogger("uvicorn").handlers      # 夹具里的 dictConfig 刚把它清掉
    logging.getLogger("uvicorn.error").warning("桥接不在：这条进不了文件")
    assert _lines() == []
    assert runlog.install() is True                                         # 幂等的那次调用顺手补挂
    assert runlog._BRIDGE in logging.getLogger("uvicorn").handlers
    logging.getLogger("uvicorn.error").error("启动失败")
    assert _lines() == [("ERROR", "uvicorn.error", "启动失败")]


def test_install_is_idempotent_and_degrades_silently(logs, monkeypatch):
    handler = runlog._HANDLER
    assert runlog.install() is True and runlog._HANDLER is handler
    # 只数本模块的文件处理器：pytest 的日志捕获处理器也会挂在这个记录器上，数目随版本变
    own = lambda: [h for h in logging.getLogger("aicontrol.run").handlers if isinstance(h, type(handler))]  # noqa: E731
    assert own() == [handler]
    runlog.uninstall()
    assert own() == [] and runlog._HANDLER is None
    runlog.uninstall()                                                              # 重复卸载不报错
    # 数据目录下面建不出 logs/（这里拿一个文件当目录）：install 返回 False，不抛异常
    blocker = logs.parent / "blocker"
    blocker.write_text("x")
    monkeypatch.setattr(config, "DATA_DIR", blocker)
    assert runlog.install() is False and runlog._HANDLER is None
    runlog.info("task", "没装上也不崩")                                             # 没有处理器：静默丢弃
    assert runlog.read()["lines"] == []


def test_api_endpoints(client, logs, monkeypatch):
    runlog.info("task", "alpha 任务开始")
    runlog.warn("gateway", "bravo 上游限流")
    runlog.error("api", "charlie GET /api/x 失败")

    def messages(**params):
        r = client.get("/api/runlog", params=params)
        assert r.status_code == 200, r.text
        # 启动时可能多一条「迁移完成：…」（库里有待归属存量行时 init_db 会记一条，WARNING 级），
        # 本用例只看服务启动 + 下面这三条
        return [x["message"] for x in r.json()["lines"] if not x["message"].startswith("迁移完成")]

    r = client.get("/api/runlog").json()
    assert {"lines", "returned", "scanned", "truncated", "file_bytes", "files", "folder", "can_open"} <= set(r)
    assert r["file_bytes"] > 0 and r["files"][0]["name"] == "run.log" and r["truncated"] is False
    assert r["folder"] == str(logs) and r["can_open"] is True                    # 测试跑在桌面 / 浏览器模式下
    assert set(r["lines"][0]) == {"time", "level", "source", "message"}
    assert messages() == ["服务启动", "alpha 任务开始", "bravo 上游限流", "charlie GET /api/x 失败"]
    assert messages(level="warn") == ["bravo 上游限流", "charlie GET /api/x 失败"]   # 级别是层级过滤
    assert messages(level="ERROR") == ["charlie GET /api/x 失败"]
    assert messages(level="warning") == ["bravo 上游限流", "charlie GET /api/x 失败"]
    assert messages(q="ALPHA") == ["alpha 任务开始"]                              # 关键词不分大小写
    assert messages(q="上游") == ["bravo 上游限流"]
    assert messages(q="gateway") == ["bravo 上游限流"]                            # 关键词匹配来源
    assert messages(hours=1) == messages()
    r = client.get("/api/runlog", params={"limit": 2}).json()
    assert [x["message"] for x in r["lines"]] == ["bravo 上游限流", "charlie GET /api/x 失败"]
    assert (r["returned"], r["truncated"]) == (2, True)
    assert client.get("/api/runlog", params={"level": "bogus"}).status_code == 422
    assert client.get("/api/runlog", params={"limit": "abc"}).status_code == 422

    r = client.delete("/api/runlog")
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True and "已清空" in r.json()["message"]
    text = (logs / "run.log").read_text("utf-8")                                   # 旧内容没了，只剩清空这一条
    assert text.count("\n") == 1 and "运行日志已清空" in text
    assert messages() == ["运行日志已清空（删除轮转备份 0 份）"]                     # 清空本身记一条，之后照常记录
    runlog.error("api", "清空后的新错误")
    assert messages()[-1] == "清空后的新错误"

    # F76 补：打开目录——不真的去开文件管理器，只看它按这台机器的系统走了哪条路、开的是哪个文件夹
    calls = []
    monkeypatch.setattr(os, "startfile", lambda p: calls.append(("startfile", str(p))), raising=False)
    monkeypatch.setattr(runlog, "_spawn", lambda *cmd: calls.append(("spawn", *cmd)))
    r = client.post("/api/runlog/open-folder")
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True and r.json()["folder"] == str(logs)
    assert calls == ([("startfile", str(logs))] if sys.platform == "win32" else
                    [("spawn", "open", str(logs))] if sys.platform == "darwin" else [("spawn", "xdg-open", str(logs))])


def test_open_folder_dispatches_by_platform(logs, monkeypatch):
    """Windows 走 os.startfile，macOS 走 open，其他走 xdg-open；文件夹还没建就先建；系统里没有这个程序时如实报错。"""
    calls = []
    real_spawn = runlog._spawn
    monkeypatch.setattr(os, "startfile", lambda p: calls.append(("startfile", str(p))), raising=False)
    monkeypatch.setattr(runlog, "_spawn", lambda *cmd: calls.append(("spawn", *cmd)))

    empty = logs.parent / "elsewhere"                   # 日志文件夹还不存在的数据目录
    monkeypatch.setattr(config, "DATA_DIR", empty)
    monkeypatch.setattr(sys, "platform", "win32")
    assert runlog.open_folder() == empty / "logs" and (empty / "logs").is_dir()
    assert calls[-1] == ("startfile", str(empty / "logs"))
    monkeypatch.setattr(sys, "platform", "darwin")
    runlog.open_folder()
    assert calls[-1] == ("spawn", "open", str(empty / "logs"))
    monkeypatch.setattr(sys, "platform", "linux")
    runlog.open_folder()
    assert calls[-1] == ("spawn", "xdg-open", str(empty / "logs"))

    with pytest.raises(OSError, match="没有"):
        real_spawn("aicontrol-no-such-program-xyz")         # 真去起一个不存在的程序：报的是人话，不是 FileNotFoundError


def test_folder_cannot_be_opened_on_android(client, logs, monkeypatch):
    """安卓壳没有桌面可开：读取接口如实说不能开，打开接口回 422 并告诉用户日志在哪。"""
    from app.services import host
    monkeypatch.setattr(host, "form", lambda: host.ANDROID)
    assert client.get("/api/runlog").json()["can_open"] is False
    r = client.post("/api/runlog/open-folder")
    assert r.status_code == 422 and "logs" in r.json()["detail"]


def test_switcher_results_are_logged(logs, client, monkeypatch):
    """F76 补：客户端账号的建档 / 切换 / 回滚各记一行。成功且中间没有告警是信息，失败或哪一步有告警是警告；
    没点确认的切换（客户端没被碰）不记。流程本身换成假的，不打真实客户端。"""
    from app.services import host
    from app.switcher import flow, locator
    monkeypatch.setattr(host, "capable", lambda name: True)
    monkeypatch.setattr(locator, "get", lambda key: {"key": key})
    fake = {
        "save_current": lambda *a: {"ok": True, "steps": [{"stage": "backup", "status": "ok", "message": "已保存"}],
                                    "message": "已为账号 uidB 建档"},
        "switch": lambda key, uid, spec, confirm=False: {
            "ok": confirm, "uid": uid, "rolled_back": False, "steps": [{"stage": "verify", "status": "ok", "message": "x"}],
            "message": "已切换至账号 uidB" if confirm else "未确认"},
        "rollback": lambda *a: {"ok": False, "steps": [{"stage": "restore", "status": "error", "message": "last 快照不可用"}],
                                "message": "last 快照不可用"},
    }
    for name, fn in fake.items():
        monkeypatch.setattr(flow, name, fn)

    client.post("/api/switcher/switch", json={"client": "trae", "uid": "uidB"})                  # 没点确认
    client.post("/api/switcher/switch", json={"client": "trae", "uid": "uidB", "confirm": True})
    client.post("/api/switcher/snapshot", json={"client": "trae", "uid": "uidB", "confirm": True})
    client.post("/api/switcher/rollback", json={"client": "trae"})
    lines = client.get("/api/runlog", params={"q": "客户端账号"}).json()["lines"]
    assert [(x["level"], x["source"], x["message"]) for x in lines] == [
        ("INFO", "switcher", "客户端账号切换：trae → 账号 uidB；已切换至账号 uidB"),
        ("INFO", "switcher", "客户端账号建档：trae → 账号 uidB；已为账号 uidB 建档"),
        ("WARNING", "switcher", "客户端账号回滚：trae；last 快照不可用"),
    ]


def test_api_500_is_logged_without_body(logs):
    secret = "sk-live-SECRET1234567890abcdef"
    boom = "/api/__runlog_boom"

    @web.endpoint(boom, methods=("POST",))
    def _boom(request, body: dict):
        raise RuntimeError(f"炸了 token={secret}")

    try:
        init_db()
        with TestClient(build_app(), raise_server_exceptions=False) as c:
            reset_data()
            assert c.post(boom, json={"password": "BODY-SECRET-VALUE"}).status_code == 500
            lines = c.get("/api/runlog", params={"q": boom}).json()["lines"]
    finally:
        web._ROUTES[:] = [route for route in web._ROUTES if route.path != boom]
    assert len(lines) == 1
    assert (lines[0]["level"], lines[0]["source"]) == ("ERROR", "api")
    assert f"POST {boom} 未处理异常" in lines[0]["message"] and "RuntimeError" in lines[0]["message"]
    dumped = json.dumps(lines, ensure_ascii=False)
    assert "BODY-SECRET-VALUE" not in dumped and secret not in dumped and "token=***" in dumped


def test_runlog_is_admin_only_in_multi_mode(logs, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    with TestClient(build_app()) as c:
        reset_data()
        c.post("/api/auth/init", json={"username": "admin", "password": "Admin@123"})

        def login(username, password):
            return {"Authorization": "Bearer " + c.post("/api/auth/login", json={"username": username,
                                                                                 "password": password}).json()["token"]}

        admin, alice = login("admin", "Admin@123"), None
        c.post("/api/admin/users", json={"username": "alice", "password": "Alice@123", "role": "user"}, headers=admin)
        alice = login("alice", "Alice@123")
        runlog.info("task", "多用户模式下的一条")
        assert c.get("/api/runlog").status_code == 401                              # 没登录
        assert c.get("/api/runlog", headers=alice).status_code == 403               # 普通用户：宿主级数据不给看
        assert c.delete("/api/runlog", headers=alice).status_code == 403
        assert c.post("/api/runlog/open-folder", headers=alice).status_code == 403
        assert c.get("/api/runlog", headers=admin).json()["lines"][-1]["message"] == "多用户模式下的一条"
        assert c.delete("/api/runlog", headers=admin).status_code == 200
        monkeypatch.setattr(runlog, "open_folder", lambda: logs)                    # 不真的去开文件管理器
        assert c.post("/api/runlog/open-folder", headers=admin).status_code == 200
        actions = [item["action"] for item in c.get("/api/admin/audit", headers=admin).json()["items"]]
        assert "runlog.clear" in actions                                            # 清空这种破坏性操作进审计
        assert "runlog.open_folder" in actions                                      # 在宿主机上开文件夹也进审计
