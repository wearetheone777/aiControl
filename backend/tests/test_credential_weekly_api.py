"""凭据健康周报接进面板与日报（2026-12-29）：接口 / 日报尾部摘要 / 双语 / 未知不当作 0。

周报本身（取数与渲染）已在 services/credential_weekly 里做好且有 7 条用例；本批只把它接出去，
所以这里锁的是「接出去之后结论没变形」：

  ① 接口与 CLI 同输入同输出：?week=this|at=… 的 Markdown 与 python -m app.tools.weekly_credential
     逐字相同；上周视图 = CLI 以上周日 23:59:59 为「现在」跑出来的同一份；
  ③ 日报尾部（既有三块之后）只多一行周报摘要，无事件时写「本周无相关事件」；
  ④ 英文侧不出现中日韩字符（中文原文 / 平台中文名都不许漏进英文正文）；
  ⑤ 未知 / 无数据不当作 0：只有未知项时 compare 的 known=False、账号不进失效与修复；
     上周有 2 个而本周 0 个时照实写 0（那是已知的 0，不是没数据）。

② 面板渲染（四块 + Top3）在 test_frontend_credential_weekly.py（node 真跑页面文件）。
反向验证（⑤ 的反面）：把日报那一行改成永远印计数（不许写「无相关事件」）→ ⑤ 必红。

数据目录 AICTRL_DATA_DIR=backend/tests/.testdata（本工作树独占），不碰用户真实 backend/data。
"""
import json
import os
import re
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import config, db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402
from app.services import credential_weekly, notifier  # noqa: E402

#: 固定「现在」：2026-12-31 是周四。本周 = 12-28 ~ 12-31；上周 = 12-21 ~ 12-27。
NOW = datetime(2026, 12, 31, 10, 0, 0)
AT = "2026-12-31T10:00:00"
#: 上周视图的口径：以上周日（12-27）23:59:59 作为「现在」
LAST_AT = "2026-12-27T23:59:59"
CJK = re.compile("[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def clock(monkeypatch):
    monkeypatch.setattr(config, "now", lambda: NOW)
    monkeypatch.setattr(config, "today", lambda: NOW.date())
    return NOW


def add(alias, platform="qwenwork", status="active", cred=None, issued_hours_ago=2):
    """一个账号（凭据加密存在 credential_ref 里，与生产一致）。"""
    fields = {"platform": platform, "alias": alias, "status": status, "created_at": db.now()}
    if cred is not None:
        fields["credential_ref"] = security.encrypt(json.dumps(cred, ensure_ascii=False))
    if issued_hours_ago is not None:
        fields["credential_issued_at"] = (NOW - timedelta(hours=issued_hours_ago)).isoformat()
    return db.insert("accounts", fields)


def cred_expiring(hours: float) -> dict:
    """一个 expiresAt 落在 hours 小时后的凭据（与既有的凭据用例同一造法）。"""
    return {"token": "opaque-token", "expiresAt": int((NOW + timedelta(hours=hours)).timestamp())}


def alert(account_id, kind, day, alias=""):
    """往逐日台账里写一条事件行（周报只读这张表）。"""
    return db.insert("cred_alerts", {
        "account_id": account_id, "kind": kind, "event_date": str(day),
        "alias": alias, "platform": "qwenwork", "reason": "", "reason_code": "",
        "seen_at": db.now(), "updated_at": db.now(),
    })


def weekly(client, week="this", at=AT) -> dict:
    """调一次接口，返回 data 段。"""
    resp = client.get("/api/credentials/weekly", params={"week": week, "at": at})
    assert resp.status_code == 200, resp.text
    return resp.json()


# ============================================================ ① 接口与 CLI 同输入同输出
def test_api_matches_cli_for_the_same_input(clock, capsys):
    from app.tools import weekly_credential as cli

    a = add("甲", cred=cred_expiring(100))
    alert(a, "expired", "2026-12-29", "甲")                     # 本周（周二）
    b = add("乙")
    alert(b, "no_session", "2026-12-22", "乙")                  # 上周（周二）

    with TestClient(app) as client:
        data = weekly(client)
        assert data["week"] == "this"
        assert data["window"] == {"start": "2026-12-28", "end": "2026-12-31", "open": True}

    assert cli.main(["--at", AT]) == 0
    assert data["markdown"] == capsys.readouterr().out           # 逐字相同，不是「看起来一样」
    assert cli.main(["--at", AT, "--lang", "en"]) == 0
    assert data["markdown_en"] == capsys.readouterr().out
    assert cli.main(["--at", AT, "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert data["markdown"] == payload["markdown"]
    assert data["headline"] == payload["headline"]
    assert data["headline"] == credential_weekly.headline(payload, "zh")

    # 上周视图 = CLI 以上周日 23:59:59 为「现在」跑出来的同一份
    with TestClient(app) as client:
        last = weekly(client, "last")
    # open=True 是 credential_weekly 自己的口径（周区间以「今天」为终点）：上周视图里「今天」= 上周日，
    # 所以区间正好是整个上周一到上周日；面板会把这个窗口原样写出来，不靠标题里的「周一至今天」去猜。
    assert last["window"] == {"start": "2026-12-21", "end": "2026-12-27", "open": True}
    assert cli.main(["--at", LAST_AT]) == 0
    assert last["markdown"] == capsys.readouterr().out


def test_endpoint_rejects_bad_params(clock):
    """week / at 只认白名单与 ISO 时间：错的不静默当默认，直接 422。"""
    with TestClient(app) as client:
        assert client.get("/api/credentials/weekly?week=next").status_code == 422
        assert client.get("/api/credentials/weekly?at=not-a-time").status_code == 422


def test_blocks_carry_four_blocks_and_top3(clock):
    """面板要的四块 + Top3 在结构化块里都有，字段够用（形状契约）。"""
    a = add("甲", cred=cred_expiring(100))
    alert(a, "expired", "2026-12-29", "甲")
    add("乙", cred=cred_expiring(30))
    add("丙", status="expired")

    with TestClient(app) as client:
        data = weekly(client)
    blocks = data["blocks"]
    assert {"compare", "fixed", "upcoming", "top", "unknown", "snapshot", "counts"} <= set(blocks)
    assert {"this", "last", "delta", "known", "accounts"} <= set(blocks["compare"]["dead"])
    assert 1 <= len(blocks["top"]) <= 3
    for entry in blocks["top"]:
        assert {"account_id", "alias", "platform", "platform_name", "platform_name_en",
                "kind", "kind_label", "kind_label_en", "reason", "reason_en",
                "action_label", "action_label_en"} <= set(entry), entry
    for entry in blocks["upcoming"]:
        assert {"action_label_en", "platform_name_en", "state_label_en", "expires_in_hours"} <= set(entry)
    for entry in blocks["fixed"]:
        assert {"kind_labels_en", "platform_name_en", "recovered_from"} <= set(entry)
    assert data["entry"]["cli"] == "python -m app.tools.weekly_credential"


# ============================================================ ③ 日报尾部一行摘要
def test_daily_report_tail_appends_one_weekly_line(clock):
    a = add("甲", cred=cred_expiring(100))                       # 本周一次已失效、此刻恢复正常
    alert(a, "expired", "2026-12-29", "甲")
    add("乙", cred=cred_expiring(30))                            # 30 小时后到期：进「7 天内到期」
    add("丙", status="expired")                                  # 已失效：最需处理的第一条

    lines = notifier.report_message(NOW)["lines"]
    # 甲 100 小时后到期、乙 30 小时后到期：两个都在 7 天窗口里
    expected = "凭据周报：本周新增到期 1、已修复 1、7 天内到期 2，最需处理：丙（千问办公 QwenWork）"
    assert lines[-1] == expected
    assert sum(1 for line in lines if line.startswith("凭据周报：")) == 1     # 只一行

    md = notifier.report_markdown(NOW).rstrip().splitlines()
    assert md[-1] == "- " + expected                            # 排在既有三块之后

    # 无事件：写「本周无相关事件」，不写 0
    reset_data()
    lines2 = notifier.report_message(NOW)["lines"]
    assert lines2[-1] == "凭据周报：本周无相关事件"
    assert "0" not in lines2[-1]
    assert notifier.report_markdown(NOW).rstrip().splitlines()[-1] == "- 凭据周报：本周无相关事件"


# ============================================================ ④ 英文侧无中文
def test_english_side_has_no_chinese(clock):
    """英文界面下：Markdown / 一句话结论 / 结构化块标签 / 日报那一行，都不许漏中文。

    账号别名与任务名是数据，这里统一用 ASCII，于是整份英文正文都不该有中日韩字符。
    """
    a = add("acct-a", cred=cred_expiring(100))
    alert(a, "expired", "2026-12-29", "acct-a")
    add("acct-b", cred=cred_expiring(30))
    add("acct-c", status="expired")
    add("acct-d", status="expired", cred={"token": "opaque"})   # 已失效 + 到期未知

    with TestClient(app) as client:
        data = weekly(client)
    assert not CJK.search(data["markdown_en"]), data["markdown_en"]
    assert not CJK.search(data["headline_en"]), data["headline_en"]
    assert data["headline_en"] != data["headline"]              # 真翻译了，不是抄一份中文
    assert data["markdown_en"].startswith("# Credential health weekly")

    labels = []
    for name in ("dead", "expiring", "renew_failed"):
        for account in data["blocks"]["compare"][name]["accounts"]:
            labels += account["kind_labels_en"]
    for entry in data["blocks"]["top"]:
        labels += [entry["kind_label_en"], entry["reason_en"], entry["action_label_en"],
                   entry["platform_name_en"]]
    for entry in data["blocks"]["upcoming"]:
        labels += [entry["action_label_en"], entry["platform_name_en"], entry["state_label_en"]]
    for entry in data["blocks"]["fixed"]:
        labels += list(entry["kind_labels_en"]) + [entry["platform_name_en"]]
    for text in labels:
        assert not CJK.search(str(text)), f"英文侧漏了中文：{text!r}"

    lines_en = notifier.report_message(NOW, "en")["lines"]
    assert lines_en[-1].startswith("Credential weekly: ")
    assert not CJK.search("\n".join(lines_en)), [line for line in lines_en if CJK.search(line)]
    assert not CJK.search(notifier.report_markdown(NOW, lang="en"))


# ============================================================ ⑤ 未知 / 无数据不当作 0
def test_unknown_and_no_data_never_count_as_zero(clock):
    # (a) 只有未知项：已失效但到期时刻读不出来 —— 不进失效统计，也不算修复
    unknown_id = add("到期说不清", status="expired", cred={"token": "opaque"})
    with TestClient(app) as client:
        data = weekly(client)
    dead = data["blocks"]["compare"]["dead"]
    assert (dead["this"], dead["last"]) == (0, 0)
    assert dead["known"] is False, "两边都没有数据时不能标成「已知的 0」"
    assert unknown_id in [item["account_id"] for item in data["blocks"]["unknown"]["expired_unknown"]]
    assert unknown_id not in [item["account_id"] for item in data["blocks"]["fixed"]]
    assert all(unknown_id != item["account_id"] for name in ("dead", "expiring", "renew_failed")
               for item in data["blocks"]["compare"][name]["accounts"])
    assert notifier.report_message(NOW)["lines"][-1] == "凭据周报：本周无相关事件"

    # (b) 空库：不编数字，也不写 0
    reset_data()
    with TestClient(app) as client:
        empty = weekly(client)
    for name in ("dead", "expiring", "renew_failed"):
        assert empty["blocks"]["compare"][name]["known"] is False
    assert empty["blocks"]["snapshot"]["total"] == 0
    assert "本周无相关事件" in empty["markdown"] and "0 个" not in empty["markdown"]
    assert notifier.report_message(NOW)["lines"][-1] == "凭据周报：本周无相关事件"

    # (c) 已知的 0 要照实写 0：上周 2 个、本周 0 个
    for alias, day in (("上周一", "2026-12-22"), ("上周二", "2026-12-23")):
        aid = add(alias, status="expired")
        alert(aid, "expired", day, alias)
    with TestClient(app) as client:
        data3 = weekly(client)
    dead3 = data3["blocks"]["compare"]["dead"]
    assert (dead3["this"], dead3["last"]) == (0, 2) and dead3["known"] is True
    line3 = notifier.report_message(NOW)["lines"][-1]
    assert line3.startswith("凭据周报：本周新增到期 0、")
