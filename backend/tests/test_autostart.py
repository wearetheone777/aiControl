"""F106 桌面壳开机自启：可用性判断、Windows 注册表 Run / Linux autostart / macOS LaunchAgent、/api/capabilities 开关。"""
import os
import sys

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest  # noqa: E402

from app.services import autostart  # noqa: E402

WIN = sys.platform == "win32"


@pytest.fixture()
def desktop_env(tmp_path, monkeypatch):
    exe = tmp_path / ("aiControl.exe" if WIN else "aiControl")
    exe.write_bytes(b"")
    monkeypatch.setenv("AICTRL_HOST", "desktop")
    monkeypatch.setenv("AICTRL_SHELL_EXE", str(exe))
    return exe


def test_unavailable_outside_desktop_or_without_shell_exe(tmp_path, monkeypatch):
    monkeypatch.delenv("AICTRL_HOST", raising=False)
    monkeypatch.setenv("AICTRL_SHELL_EXE", str(tmp_path / "x"))
    st = autostart.status()
    assert st["available"] is False and st["enabled"] is False and "桌面壳" in st["reason"]
    with pytest.raises(autostart.AutostartError):
        autostart.set_enabled(True)

    monkeypatch.setenv("AICTRL_HOST", "desktop")
    monkeypatch.delenv("AICTRL_SHELL_EXE", raising=False)
    assert autostart.status()["available"] is False and "shell-exe" in autostart.status()["reason"]

    monkeypatch.setenv("AICTRL_SHELL_EXE", str(tmp_path / "missing-exe"))
    st = autostart.status()
    assert st["available"] is False and "找不到" in st["reason"]
    with pytest.raises(autostart.AutostartError):
        autostart.set_enabled(True)


def test_same_target_normalises_quotes_and_case(tmp_path):
    exe = str(tmp_path / "aiControl.exe")
    assert autostart._same_target(f'"{exe}" ', exe) is True
    if WIN:
        assert autostart._same_target(exe.upper(), exe.lower()) is True
    assert autostart._same_target(str(tmp_path / "other" / "aiControl.exe"), exe) is False
    assert autostart._same_target("", exe) is False


@pytest.mark.skipif(not WIN, reason="Windows 注册表启动项")
def test_windows_registry_run_entry_toggle(desktop_env, monkeypatch):
    import winreg
    subkey = rf"Software\aiControl-test-autostart-{os.getpid()}"
    monkeypatch.setattr(autostart, "WIN_RUN_KEY", subkey)       # 测试用临时子键，不碰真实 Run 项
    try:
        st = autostart.status()
        assert st["available"] is True and st["enabled"] is False and st["platform"] == "windows"
        st = autostart.set_enabled(True)
        assert st["available"] is True and st["enabled"] is True
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ) as key:
            value, kind = winreg.QueryValueEx(key, autostart.WIN_VALUE)
        assert value == f'"{desktop_env}"' and kind == winreg.REG_SZ
        assert autostart.status()["enabled"] is True
        st = autostart.set_enabled(False)
        assert st["enabled"] is False
        with pytest.raises(FileNotFoundError):
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ) as key:
                winreg.QueryValueEx(key, autostart.WIN_VALUE)
        assert autostart.set_enabled(False)["enabled"] is False   # 再关一次不报错
    finally:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, subkey)
        except OSError:
            pass


def test_linux_desktop_entry_write_and_remove(tmp_path):
    path = tmp_path / "autostart" / "aicontrol.desktop"
    exe = str(tmp_path / "aiControl")
    assert autostart._linux_state(path, exe) is False
    autostart._linux_apply(path, True, exe)
    text = path.read_text(encoding="utf-8")
    assert "[Desktop Entry]" in text and "Type=Application" in text and f'Exec="{exe}"' in text
    assert autostart._linux_state(path, exe) is True
    assert autostart._linux_state(path, exe + "-other") is False
    autostart._linux_apply(path, False, exe)
    assert not path.exists()
    autostart._linux_apply(path, False, exe)                    # 再删不报错


def test_macos_launch_agent_plist_write_and_remove(tmp_path):
    path = tmp_path / "LaunchAgents" / autostart.PLIST_NAME
    exe = "/Applications/aiControl & Co/aiControl"
    autostart._macos_apply(path, True, exe)
    text = path.read_text(encoding="utf-8")
    assert "<key>RunAtLoad</key><true/>" in text and autostart.APP_ID in text
    assert f"<string>{autostart.escape(exe)}</string>" in text and "&amp;" in text
    assert autostart._macos_state(path, exe) is True
    assert autostart._macos_state(path, exe + "-other") is False
    autostart._macos_apply(path, False, exe)
    assert not path.exists()


def test_capabilities_reports_autostart_and_validates_toggle(desktop_env, monkeypatch):
    from starlette.testclient import TestClient
    from app.db import init_db, reset_data
    from app.main import app
    calls = []
    monkeypatch.setattr(autostart, "set_enabled",
                        lambda enabled: calls.append(enabled) or {"available": True, "enabled": enabled,
                                                                    "target": str(desktop_env), "platform": "test",
                                                                    "reason": ""})
    init_db()
    reset_data()
    try:
        with TestClient(app) as client:
            data = client.get("/api/capabilities").json()
            assert data["autostart"]["available"] is True and data["autostart"]["target"] == str(desktop_env)
            assert client.put("/api/capabilities", json={"autostart": "yes"}).status_code == 422
            assert client.put("/api/capabilities", json={"autostart": True}).status_code == 200
            assert client.put("/api/capabilities", json={"autostart": False}).status_code == 200
            assert calls == [True, False]
            assert client.put("/api/capabilities", json={"autostart": True, "channel_fallback": "x"}).status_code == 422
    finally:
        reset_data()


def test_capabilities_rejects_autostart_when_unavailable(monkeypatch):
    from starlette.testclient import TestClient
    from app.db import init_db, reset_data
    from app.main import app
    monkeypatch.delenv("AICTRL_HOST", raising=False)
    monkeypatch.delenv("AICTRL_SHELL_EXE", raising=False)
    init_db()
    reset_data()
    try:
        with TestClient(app) as client:
            data = client.get("/api/capabilities").json()
            assert data["autostart"]["available"] is False
            r = client.put("/api/capabilities", json={"autostart": True})
            assert r.status_code == 422 and "桌面壳" in r.json().get("detail", "")
    finally:
        reset_data()
