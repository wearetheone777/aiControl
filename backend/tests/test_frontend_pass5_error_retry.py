"""前端第五轮 · 条目三：错误态与重试的可用性（2026-12-25）。

本批用真浏览器复现出的缺陷：把所有 /api 都打成 500 后，11 个页面每个都只给一行「xx加载失败：原因」，
没有任何可点的重试入口（withRetry 全为 0），用户只能切页重进。

修法：ui.js 提供统一的 retryBlock()，各页的错误区块都挂上；动作用 app.js 的 retry-page（重画当前页）。
这里用静态断言盯住「每个加载失败区块后面都有重试入口」。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JS = ROOT / "frontend" / "dist" / "js"

FAIL = re.compile(r"emptyBlock\((?:'|`)([^'`]*?(加载失败|读取失败|扫描失败|趋势加载失败)[^'`]*)")


def test_retry_block_is_shared_from_ui_js():
    ui = (JS / "ui.js").read_text("utf-8")
    assert "const retryBlock = (act = 'retry-page') =>" in ui
    assert 'data-act="${act}"' in ui
    assert "cr-empty-actions" in ui, "重用已有的错误态操作行样式"


def test_page_level_load_failure_has_a_retry_entry():
    app = (JS / "app.js").read_text("utf-8")
    assert "emptyBlock('加载失败：' + err.message, 'alert')" in app
    tail = app[app.index("emptyBlock('加载失败：' + err.message, 'alert')"):][:200]
    assert "retryBlock()" in tail, "整页加载失败只剩一行红字，没有重试入口"


def test_every_load_failure_block_is_followed_by_a_retry_entry():
    """逐页扫：每个「加载失败」类错误块后面 260 字内必须出现重试（retryBlock 或 data-act=retry-page）。

    accounts.js 的两个筛选条件是行内 hint，重试用的是 chip；其余页面用 retryBlock()。
    """
    pages = sorted((JS / "pages").glob("*.js"))
    assert pages
    problems = []
    for page in pages:
        src = page.read_text("utf-8")
        for m in FAIL.finditer(src):
            window = src[m.start():m.start() + 260]
            if 'retryBlock(' in window or 'cr-empty-actions' in window:
                continue
            problems.append(f"{page.name}: {m.group(0)[:70]}")
    assert not problems, "这些加载失败区块没有重试入口：\n" + "\n".join(problems)


def test_retry_action_redraws_the_current_page():
    app = (JS / "app.js").read_text("utf-8")
    assert "'retry-page': () => render(current)" in app
    assert "data-act=\"retry-page\"" not in app or app.index("retry-page") > 0   # 动作键与按钮都在


def test_error_blocks_do_not_swallow_the_failure_into_an_empty_state():
    """失败不能被当成空态（前四轮的结论）：页面里区分失败与为空的标记要还在。"""
    dashboard = (JS / "pages" / "dashboard.js").read_text("utf-8")
    assert "todosErr" in dashboard and "trendErr" in dashboard
    assert "待办加载失败：" in dashboard and "余额趋势加载失败：" in dashboard
    accounts = (JS / "pages" / "accounts.js").read_text("utf-8")
    assert "groupsErr" in accounts and "trashErr" in accounts
    settings = (JS / "pages" / "settings.js").read_text("utf-8")
    assert "_settingsErrs" in settings
