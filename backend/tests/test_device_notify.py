"""F74 桌面通知 / F73 账号状态：桌面壳下事件通知写成一行 AIC_NOTIFY、账号状态摘要写成一行 AIC_STATUS；
浏览器模式与安卓桥的行为不变。"""
import json
import os
import sys
import types

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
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


# ---- F73 账号状态：托盘菜单顶部那一行 + 各平台状态，走同一条 stdout 协议（AIC_STATUS）----

STATUS_PREFIX = "AIC_STATUS "


@pytest.fixture(autouse=True)
def fresh_status():
    """device.status 只在和上一次不同的时候才写——每项测试都从「还没写过」开始。"""
    monkey = pytest.MonkeyPatch()
    monkey.setattr(device, "_last_status", None)
    yield
    monkey.undo()


def status_json(out):
    assert out.startswith(STATUS_PREFIX) and out.count("\n") == 1, repr(out)
    return json.loads(out[len(STATUS_PREFIX):])


def test_status_line_is_written_only_when_the_summary_changes(capsys, monkeypatch):
    monkeypatch.setenv("AICTRL_HOST", "desktop")
    summary = {"total": 5, "active": 3, "signed": 2, "failed": 1, "platforms": [{"name": "Trae", "signed": 2, "active": 3}]}
    assert device.status(summary) is True
    out = capsys.readouterr().out
    assert status_json(out) == summary
    assert out.isascii()
    assert device.status(dict(summary)) is False            # 内容没变：不重复写
    assert capsys.readouterr().out == ""
    assert device.status({**summary, "signed": 3}) is True
    assert status_json(capsys.readouterr().out)["signed"] == 3


def test_status_carries_counts_and_platform_names_only(capsys, monkeypatch):
    """摘要里别的字段一律不带：这条线会落到壳的日志里，账号别名之类的不能跟着走。"""
    monkeypatch.setenv("AICTRL_HOST", "desktop")
    device.status({"total": 2, "alias": "小A", "credential": "secret", "platforms": [
        {"name": "豆包", "signed": 1, "active": 2, "alias": "小A"}, "坏数据", {"name": "Trae"}]})
    assert status_json(capsys.readouterr().out) == {
        "total": 2, "active": None, "signed": None, "failed": None,
        "platforms": [{"name": "豆包", "signed": 1, "active": 2}, {"name": "Trae", "signed": None, "active": None}]}


def test_status_is_skipped_outside_the_desktop_shell(capsys, monkeypatch):
    summary = {"total": 1, "active": 1, "signed": 1, "failed": 0}
    assert device.status(summary) is False                   # 浏览器模式：没人解析 stdout
    assert capsys.readouterr().out == ""
    monkeypatch.setenv("AICTRL_HOST", "desktop")
    capture = sys.stdout
    monkeypatch.setattr(sys, "stdout", types.SimpleNamespace(write=capture.write, flush=capture.flush,
                                                             isatty=lambda: True))
    assert device.status(summary) is False                   # 直接在终端里跑：终端不是协议管道
    assert capsys.readouterr().out == ""


def _seed_accounts():
    """3 个启用账号（豆包 ×2、Trae ×1）和 1 个停用的 Trae；今天豆包签成 1 个、Trae 已签 1 个、
    停用那个留了一条失败记录。"""
    ids = {}
    for platform, alias, status in (("doubao", "豆一", "active"), ("doubao", "豆二", "active"),
                                    ("trae", "T一", "active"), ("trae", "T停", "disabled")):
        ids[alias] = db.insert("accounts", {
            "platform": platform, "alias": alias, "status": status, "created_at": db.now(),
            "credential_ref": security.encrypt(json.dumps({"points": 100, "mock": True}))})
    for alias, result in (("豆一", "ok"), ("T一", "already"), ("T停", "failed")):
        db.insert("checkin_records", {
            "account_id": ids[alias], "checkin_date": config.today().isoformat(), "result": result,
            "gained_points": 10 if result == "ok" else 0, "points_before": 0, "points_after": 0, "streak_days": 0,
            "started_at": db.now(), "finished_at": db.now(), "attempts": 1})
    return ids


def test_tray_summary_matches_the_overview_page(capsys, monkeypatch, client):
    from desktop_main import tray_summary

    _seed_accounts()
    page = client.get("/api/dashboard").json()
    summary = tray_summary()
    # 四个数字和总览页同一个口径：总账号数 / 启用数 / 今日成功 + 已签 / 今日有问题的记录数
    assert (summary["total"], summary["active"]) == (page["accounts"]["total"], page["accounts"]["active"]) == (4, 3)
    assert (summary["signed"], summary["failed"]) == (
        page["today"]["success"] + page["today"]["already"], page["today"]["failed"]) == (2, 0)
    # 停用的 Trae 那条失败记录不再计进「今日失败」：它在 inactive 桶里单独计数
    # （2026-12-28 口径统一：今天没签成只算在册且启用，停用 / 失效 / 受限另列）
    assert page["today"]["inactive"]["failed"] == 1
    assert page["today"]["inactive"]["accounts"] == 1
    # 各平台只算启用的账号：停用的 Trae 那条记录不计进去
    from app.adapters.registry import platform_name
    assert summary["platforms"] == [
        {"name": platform_name("doubao"), "signed": 1, "active": 2},
        {"name": platform_name("trae"), "signed": 1, "active": 1}]
    assert summary["platforms"][0]["name"] == "豆包"          # 子菜单里显示的是平台名，不是内部键

    monkeypatch.setenv("AICTRL_HOST", "desktop")
    from desktop_main import _push_tray_status
    _push_tray_status()
    assert status_json(capsys.readouterr().out) == summary     # 原样交给壳
    _push_tray_status()
    assert capsys.readouterr().out == ""                      # 没变化：30 秒后再算也不重复写


def test_tray_summary_of_an_empty_install(capsys, monkeypatch, client):
    from desktop_main import tray_summary

    assert tray_summary() == {"total": 0, "active": 0, "signed": 0, "failed": 0, "platforms": []}
