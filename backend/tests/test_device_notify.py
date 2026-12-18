"""F74 桌面通知：事件通知在桌面壳下写成一行 AIC_NOTIFY（壳据此弹系统通知）；浏览器模式与安卓桥的行为不变。"""
import json
import os
import sys
import types

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app.db import init_db, reset_data
from app.main import app
from app.services import device, notifier


@pytest.fixture(autouse=True)
def host(monkeypatch):
    monkeypatch.delenv("AICTRL_HOST", raising=False)


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def notify_json(out):
    assert out.startswith("AIC_NOTIFY ") and out.count("\n") == 1, repr(out)
    return json.loads(out[len("AIC_NOTIFY "):])


def test_desktop_host_writes_one_ascii_notify_line(capsys, monkeypatch):
    monkeypatch.setenv("AICTRL_HOST", "desktop")
    assert device.notify("签到没成功", "小A：登录失效\n小B：失败") is True
    out = capsys.readouterr().out
    assert notify_json(out) == {"title": "签到没成功", "body": "小A：登录失效\n小B：失败"}
    assert out.isascii()                                # 不受控制台编码影响


def test_browser_host_prints_nothing(capsys):
    assert device.notify("标题", "正文") is False
    assert capsys.readouterr().out == ""


def test_terminal_stdout_is_left_alone(capsys, monkeypatch):
    """直接在终端里跑 desktop_main.py（没人解析 stdout）时不往终端里打协议行。"""
    monkeypatch.setenv("AICTRL_HOST", "desktop")
    capture = sys.stdout
    monkeypatch.setattr(sys, "stdout", types.SimpleNamespace(write=capture.write, flush=capture.flush,
                                                             isatty=lambda: True))
    assert device.notify("标题", "正文") is False
    assert capsys.readouterr().out == ""


def test_notify_line_is_redacted(capsys, monkeypatch):
    monkeypatch.setenv("AICTRL_HOST", "desktop")
    token = "eyJhbGciOiJIUzI1NiJ9." + "a" * 38 + "." + "b" * 43     # JWT 的形状
    device.notify("登录失效", f"账号的凭据：Bearer {token}")
    out = capsys.readouterr().out
    assert token not in out
    assert notify_json(out)["title"] == "登录失效"


def test_android_bridge_is_used_and_no_protocol_line(capsys, monkeypatch):
    calls = []
    bridge = types.SimpleNamespace(pushNotify=lambda *a: calls.append(("pushNotify", *a)),
                                   rescheduleWork=lambda *a: calls.append(("rescheduleWork", *a)))
    fake = types.ModuleType("java")
    fake.jclass = lambda name: bridge
    monkeypatch.setenv("AICTRL_HOST", "android")
    monkeypatch.setitem(sys.modules, "java", fake)
    assert device.notify("标题", "正文") is True
    assert device.reschedule() is True
    assert calls == [("pushNotify", "标题", "正文"), ("rescheduleWork",)]
    assert capsys.readouterr().out == ""


def test_events_reach_the_desktop_shell_but_daily_report_does_not(capsys, monkeypatch, client):
    monkeypatch.setenv("AICTRL_HOST", "desktop")
    r = notifier.emit("checkin_failed", notifier.message("签到没成功", ["小A：登录失效"], "warn"),
                      account_id=7, dedup_key="")
    assert r["status"] == "skipped"                      # 没配渠道：渠道里记为跳过，系统通知照发
    assert notify_json(capsys.readouterr().out) == {"title": "签到没成功", "body": "小A：登录失效"}
    notifier.emit("daily_report", notifier.message("日报", ["今天都不错"], "info"), dedup_key="")
    assert capsys.readouterr().out == ""                 # 日报不弹系统通知，和安卓一致


def test_disabled_event_does_not_reach_the_shell(capsys, monkeypatch, client):
    """事件在「通知与平台」里关着时桌面也不弹——沿用同一套事件开关。"""
    monkeypatch.setenv("AICTRL_HOST", "desktop")
    settings_update = {"notify_events": []}
    from app.services import settings
    settings.update(settings_update)
    r = notifier.emit("checkin_failed", notifier.message("签到没成功", ["小A：登录失效"], "warn"), account_id=7)
    assert r["status"] == "disabled"
    assert capsys.readouterr().out == ""
