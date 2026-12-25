"""前端第五轮 · 条目二：键盘可达性与焦点管理（2026-12-25）。

本批用真浏览器复现出的三个真缺陷（headless chromium 实测，见 docs/superpowers/plans/2026-12-25-frontend-pass5-plan.md）：
1. openModal 不把焦点移进弹窗 —— 弹窗打开后 activeElement 还是触发按钮；
2. 第一次 Tab 就跑到身后页面 —— Tab 没有限制在弹窗内；
3. 关闭后不还原焦点 —— Esc 关掉弹窗后 activeElement 落在其他按钮 / body。

这里用静态断言盯住修法，避免以后被改回去（真浏览器复测不属于单元测试能覆盖的范围）。
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "frontend" / "dist" / "js" / "ui.js"
APP = ROOT / "frontend" / "dist" / "js" / "app.js"


@pytest.fixture(scope="module")
def ui():
    return UI.read_text("utf-8")


def test_dialog_is_focusable_and_declared_as_a_dialog(ui):
    """弹窗本体要能被聚焦（tabindex=-1）并声明成 aria 对话框，否则焦点无处可放。"""
    assert 'role="dialog"' in ui and 'aria-modal="true"' in ui
    assert 'tabindex="-1"' in ui, "弹窗本体缺 tabindex=\"-1\"：没法把焦点放进去"
    assert 'aria-label="${esc(title)}"' in ui, "弹窗缺少可读名称"


def test_open_moves_focus_into_the_dialog(ui):
    assert "const FOCUSABLE_SEL" in ui, "没有可聚焦元素选择器"
    assert "function modalFocusables" in ui
    assert "const focusTarget = first || dialog;" in ui, "openModal 打开后要把焦点移进弹窗"
    assert "focusTarget.focus()" in ui
    assert "modalFocusables(dialog)[0]" in ui


def test_tab_is_trapped_inside_the_dialog(ui):
    assert "const _onModalKey" in ui, "缺少弹窗键盘处理器"
    # Esc 关弹窗与 Tab 循环要在同一个处理器里
    assert "if (e.key === 'Escape') { closeModal(); return; }" in ui
    assert "if (e.key !== 'Tab') return;" in ui
    assert "last.focus()" in ui and "first.focus()" in ui, "Tab / Shift+Tab 到边界要绕回另一端"
    assert "!dialog.contains(document.activeElement)" in ui, "焦点万一跑到弹窗外也要拉回来"


def test_close_restores_focus_to_the_trigger(ui):
    assert "_modalReturnFocus" in ui, "关闭弹窗时要记得把焦点还给谁"
    assert "_modalReturnFocus = active" in ui or "_modalReturnFocus = active &&" in ui
    assert "document.contains(back)" in ui, "触发元素还在才还原焦点"
    assert "target.focus()" in ui


def test_modal_keydown_listener_is_removed_on_close(ui):
    assert ui.count("document.addEventListener('keydown', _onModalKey)") == 1
    assert ui.count("document.removeEventListener('keydown', _onModalKey)") == 1, (
        "关闭弹窗必须摘掉键盘监听，否则会累积")


def test_rows_are_activated_through_real_buttons():
    """表格行本身不可聚焦，但行内动作是原生 <button data-act>，键盘能 Tab 到、Enter 能触发。"""
    accounts = (ROOT / "frontend" / "dist" / "js" / "pages" / "accounts.js").read_text("utf-8")
    assert "<tr>" in accounts
    assert "data-act=" in accounts, "行内动作要挂 data-act"
    # 行内的动作按钮由 btn() 生成，必须是 <button>（原生可聚焦）
    assert "<button class=\"btn" in accounts


def test_page_level_retry_action_exists():
    app = APP.read_text("utf-8")
    assert "'retry-page': () => render(current)" in app, "缺少重画当前页的重试动作"
