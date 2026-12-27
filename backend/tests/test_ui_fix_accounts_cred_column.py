"""界面六处问题之一：账号页「凭据活性」列在 1440 宽被裁切。

上一批真实界面核对（ui-check-20261228/02-accounts-list.png）看到的是：日期只剩「2026-12-28 0」、
「疑似已被吊销」后面的说明被截断、「该账号有 1 个消费方，本处只…」被切。
根因：全域 td 是 white-space:nowrap，凭据活性这一列四段文字只能靠横滚才读全。

这里钉住两件事：表格里这一列有自己的类名（能和别的列分开），CSS 里这一列允许换行并给最小宽度。
"""
import re
from pathlib import Path

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
ACCOUNTS = DIST / "js" / "pages" / "accounts.js"
CSS = DIST / "css" / "app.css"


def test_credential_column_can_wrap_at_1440_without_horizontal_scroll():
    src = ACCOUNTS.read_text(encoding="utf-8")
    # 表头与单元格都得带上这个类名，否则 CSS 没法只针对这一列
    assert '<th class="acct-cred-cell">凭据活性</th>' in src
    assert '<td class="acct-cred-cell" data-cell="cred">' in src, "凭据活性单元格要能单独定位"

    css = CSS.read_text(encoding="utf-8")
    rule = re.search(r"\.acct-table-wrap td\.acct-cred-cell\{([^}]*)\}", css)
    assert rule, "缺少凭据活性列的单元格规则"
    body = rule.group(1)
    assert "white-space:normal" in body, "这一列必须允许换行，不能只靠横滚看全"
    assert re.search(r"min-width:\s*16\d px|min-width:\s*1[6-9]\dpx", body.replace(" ", "")), body
    # 列内的 chip（「该账号有 N 个消费方，本处只读」）本身是 nowrap 的，得一起放开
    chip = re.search(r"\.acct-table-wrap td\.acct-cred-cell \.chip\{([^}]*)\}", css)
    assert chip and "white-space:normal" in chip.group(1)
