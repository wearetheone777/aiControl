"""路径模板展开（procs.expand_path_template）：%VAR% / $VAR / ~ 跨平台，未知变量原样保留。

客户端配置（switcher/clients/*.json）里的路径是从 Windows 桌面客户端现场抄下来的，模板既有
%USERPROFILE% 也有 ~/.zcode。deb / AppImage 要能定位客户端目录，展开就必须跨平台。

纯逻辑用例不依赖真客户端也不依赖平台：POSIX 分支用 monkeypatch 把 os.name 换成 "posix" 直接验；
另有几条在真 POSIX（CI ubuntu / WSL）上跑，验的正是「Linux 上定位得到」这件事。
Windows 侧另有回归：展开结果必须与改前的 os.path.expandvars(os.path.expanduser(…)) 逐字节一致。
"""
import json
import os
from pathlib import Path

import pytest

from app.channels import procs
from app.switcher import locator


@pytest.fixture()
def fake_home(tmp_path, monkeypatch):
    """临时家目录：USERPROFILE / HOME 都指过去，真 ~/.zcode 不会被读到。"""
    root = tmp_path / "home"
    (root / ".zcode" / "v2").mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(root))
    monkeypatch.setenv("HOME", str(root))
    return root


def _posix(monkeypatch):
    """把平台判定当成 POSIX：procs 在调用时读 os.name，换它就能在 Windows 上验 POSIX 分支。"""
    monkeypatch.setattr(os, "name", "posix")


def _slash(text) -> str:
    """POSIX 期望值：反斜杠分隔符换成正斜杠（tmp_path 自带的反斜杠也一并换）。"""
    return str(text).replace("\\", "/")


def _native(text) -> str:
    """按「当前平台」给期望值：Windows 上反斜杠照旧，POSIX（含 monkeypatch 成 posix 时）用正斜杠。"""
    return str(text) if os.name == "nt" else _slash(text)


# ---------------------------------------------------------------- %VAR% 在 POSIX 上也展开

def test_percent_var_expands_on_posix(monkeypatch, tmp_path):
    """POSIX 的 os.path.expandvars 只认 $VAR，%VAR% 会原样留着 —— 这里必须自己展开。"""
    _posix(monkeypatch)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    got = procs.expand_path_template("%LOCALAPPDATA%\\Programs\\ZCode\\ZCode.exe")
    assert got == _slash(tmp_path / "Local" / "Programs" / "ZCode" / "ZCode.exe"), got


def test_percent_var_expands_on_this_platform(monkeypatch, tmp_path):
    """不分平台：当前平台上 %VAR% 同样展开（Windows 上等价于改前，POSIX 上是新行为）。"""
    monkeypatch.setenv("AICTRL_TEST_DIR", str(tmp_path))
    got = procs.expand_path_template("%AICTRL_TEST_DIR%" + os.sep + "x")
    expected = str(tmp_path) + "\\x" if os.name == "nt" else _slash(tmp_path) + "/x"
    assert got == expected, got


def test_dollar_var_forms_expand(monkeypatch, tmp_path):
    """$NAME 与 ${NAME} 两种 POSIX 写法都认，且变量值里再出现 $ 不二次展开。"""
    monkeypatch.setenv("AICTRL_TEST_DIR", str(tmp_path))
    monkeypatch.setenv("AICTRL_TEST_LITERAL", "$AICTRL_TEST_DIR")
    assert procs.expand_path_template("$AICTRL_TEST_DIR/x").endswith("/x")
    assert procs.expand_path_template("${AICTRL_TEST_DIR}/x").endswith("/x")
    assert procs.expand_path_template("$AICTRL_TEST_LITERAL") == "$AICTRL_TEST_DIR"


# ---------------------------------------------------------------- 未知变量保留原文

def test_unknown_vars_are_kept_verbatim(monkeypatch):
    """未知变量绝不能展开成空串：空串会静默变成一个错的客户端目录。"""
    name = "AICTRL_NO_SUCH_VAR"
    monkeypatch.delenv(name, raising=False)
    for template in (f"%{name}%", f"${name}", f"${{{name}}}"):
        assert procs.expand_path_template(template) == template
        assert procs.expand_path_template(template + "/x") == template + "/x"


def test_unknown_var_inside_a_template_stays_put(monkeypatch):
    """一条模板里混着已知与未知变量：只展开认识的那个。"""
    monkeypatch.setenv("AICTRL_KNOWN", "known")
    monkeypatch.delenv("AICTRL_UNKNOWN", raising=False)
    got = procs.expand_path_template("%AICTRL_KNOWN%/a/$AICTRL_UNKNOWN/b")
    assert got == "known/a/$AICTRL_UNKNOWN/b", got


# ---------------------------------------------------------------- ~ 展开

def test_tilde_expands_to_home(fake_home):
    got = procs.expand_path_template("~/.zcode/v2")
    # 用 Path 比对：Windows 上 expanduser 只换掉 ~，后面的 / 原样留着（与改前一致），这里不纠分隔符
    assert Path(got) == fake_home / ".zcode" / "v2", got


def test_tilde_with_unknown_user_is_kept():
    """POSIX 上认不出的 ~user 原样保留（ntpath.expanduser 会把 ~foo 拼成 C:\\Users\\foo，那是 Windows 语义）。"""
    if os.name == "nt":
        pytest.skip("只在 POSIX 上验：Windows 的 expanduser 对 ~user 有自己的拼法")
    got = procs.expand_path_template("~aicontrol-no-such-user/x")
    assert got.startswith("~aicontrol-no-such-user"), got


# ---------------------------------------------------------------- %USERPROFILE% 退回 HOME

def test_userprofile_falls_back_to_home_on_posix(monkeypatch, fake_home):
    """Linux 上通常没有 USERPROFILE：客户端模板靠 HOME 兜底才能定位到 ~/.zcode。"""
    _posix(monkeypatch)
    monkeypatch.delenv("USERPROFILE", raising=False)
    assert procs.expand_path_template("%USERPROFILE%\\.zcode\\v2") == _slash(fake_home / ".zcode" / "v2")


def test_userprofile_missing_on_windows_stays_literal(monkeypatch):
    """Windows 上不兜底：没配就原样留着（与改前一致，不猜一个家目录出来）。"""
    if os.name != "nt":
        pytest.skip("非 Windows 上 %USERPROFILE% 缺变量要退回 HOME，另一条用例已覆盖")
    monkeypatch.delenv("USERPROFILE", raising=False)
    assert procs.expand_path_template("%USERPROFILE%\\.zcode\\v2") == "%USERPROFILE%\\.zcode\\v2"


# ---------------------------------------------------------------- 非 Windows 上分隔符归一

def test_windows_separators_become_posix_on_non_windows(monkeypatch, fake_home):
    _posix(monkeypatch)
    got = procs.expand_path_template("%USERPROFILE%\\.office-raccoon\\agent\\config")
    assert got == _slash(fake_home / ".office-raccoon" / "agent" / "config"), got
    assert "\\" not in got


def test_separators_are_untouched_on_windows(fake_home):
    if os.name != "nt":
        pytest.skip("反斜杠在 POSIX 上要归一成正斜杠，另一条用例已覆盖")
    assert procs.expand_path_template("%USERPROFILE%\\.zcode\\v2") == str(fake_home) + "\\.zcode\\v2"


# ---------------------------------------------------------------- Windows 回归：与改前一致
@pytest.mark.skipif(os.name != "nt", reason="回归基线是 Windows 的 os.path.expandvars(os.path.expanduser(…))")
def test_windows_expansion_matches_legacy_impl(monkeypatch, tmp_path):
    """改前的实现就是 os.path.expandvars(os.path.expanduser(path))：Windows 上必须逐字节一致。"""
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.delenv("AICTRL_LEGACY_MISSING", raising=False)
    templates = [
        "%USERPROFILE%\\.zcode\\v2",
        "%USERPROFILE%\\.zcode\\v2\\setting.json",
        "%LOCALAPPDATA%\\Programs\\ZCode\\ZCode.exe",
        "%APPDATA%\\CodeBuddy CN",
        "%LOCALAPPDATA%\\CodeBuddyExtension\\Data\\Public",
        "%AICTRL_LEGACY_MISSING%\\x",
        "$AICTRL_LEGACY_MISSING\\x",
        "${AICTRL_LEGACY_MISSING}\\x",
        "~\\.zcode\\v2",
        "C:\\fixed\\path",
        "plain",
        "",
    ]
    for template in templates:
        assert procs.expand_path_template(template) == os.path.expandvars(os.path.expanduser(template)), template


def test_legacy_name_expand_goes_through_the_same_function():
    """旧名 procs.expand 必须与新函数同源（不许各处各展）。"""
    for template in ("%AICTRL_X%/a", "~/.zcode/v2", "$AICTRL_X/b"):
        assert procs.expand(template) == procs.expand_path_template(template)


# ---------------------------------------------------------------- locator 真正吃得下模板

def test_locator_live_dir_on_posix(fake_home, monkeypatch):
    """端到端定位：POSIX 上 ZCode 的 data_dir（%USERPROFILE%\\.zcode\\v2）要解析到 ~/.zcode/v2。"""
    _posix(monkeypatch)
    got = locator.live_dir(locator.get("zcode"))
    assert str(got) == _slash(fake_home / ".zcode" / "v2"), str(got)


def test_locator_live_dir_on_this_platform(fake_home):
    assert locator.live_dir(locator.get("zcode")) == fake_home / ".zcode" / "v2"


def test_locator_follows_datadir_setting_on_posix(fake_home, monkeypatch):
    """客户端把数据目录挪走后，后缀 \\.zcode\\v2 也要在 POSIX 上拼对。"""
    _posix(monkeypatch)
    moved = fake_home / "moved"
    moved.mkdir(parents=True)
    (fake_home / ".zcode" / "v2" / "setting.json").write_text(
        json.dumps({"dataBaseDir": str(moved)}), encoding="utf-8")
    got = locator.live_dir(locator.get("zcode"))
    assert str(got) == _slash(moved / ".zcode" / "v2"), str(got)
