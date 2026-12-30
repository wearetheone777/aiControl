"""签到与积分流水的每日对账（2026-12-30，先红后绿）。

为什么要有这批用例：12-29 台账里逐项对过——`checkin_records.gained_points` 当日合计 3100 =
`point_ledgers` 当日 `reason='signin'` 合计 3100，千问任务中心净得 177.8012 也与 `task` 流水一致。
这种一致性**当时没有任何东西守着**：一旦哪批改动引入「记了签到但没记流水」或反之，账目就会
静默漂移（此前已发生过「假 0 快照」「取整丢小数」两次同类事故）。六件事必须被锁死：

  ① 一致时输出「一致」，逐账号与汇总都不报差异；
  ② 单账号差 5 分 → 报差异，并进未读告警（kind=ledger_recon_diff，每日每账号一条）；
  ③ 平台未返回积分（`points_after_known=false`）与 `gained_points IS NULL` 都不当成 0 算差异；
  ④ `adjust`（余额校准）流水不参与签到对账；
  ⑤ 跨日到账延迟（当天签到、次日入流水）降级为提示，不进未读告警；
  ⑥ 反向验证：把那条 `signin` 流水的 reason 改掉 → ② 的差异必须重新出现。

反向验证的另外两条（人工执行一次，见交付报告）：
  · 把 `_signin_totals` 的 `reason = 'signin'` 条件去掉（流水侧不再只认 signin）→ ② 必红；
  · 把 `points_after_known=false` 的判据删掉（未知当 0）→ ③ 必红。

数据目录 AICTRL_DATA_DIR=backend/tests/.testdata（本工作树独占），不读写用户真实 backend/data。
"""
import json
import os
from datetime import datetime

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from app import config, db  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.services import cred_alert_center, ledger_recon, task_service as ts  # noqa: E402
from app.services import settings as st  # noqa: E402

#: 固定「现在」= 2026-12-30 08:00（日报读「昨天」= 12-29，与真实核对那天对齐）
NOW = datetime(2026, 12, 30, 8, 0, 0)
#: 对账日（T+1 结算：昨天）
DAY = "2026-12-29"
NEXT_DAY = "2026-12-30"
PREV_DAY = "2026-12-28"


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "data" / ".secret.key")
    monkeypatch.setattr(config, "now", lambda: NOW)
    init_db()
    reset_data()
    yield
    reset_data()


def account(alias, platform="qwen", status="active"):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": status,
                                  "credential_ref": "", "created_at": db.now()})


def checkin(account_id, day, gained, result="ok", detail=None):
    """一条签到记录（gained_points 与 detail 都照签到服务真实写的形状给）。"""
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": day, "result": result,
        "gained_points": gained, "points_before": 0, "points_after": gained, "streak_days": 1,
        "detail_json": json.dumps(detail or {}, ensure_ascii=False),
        "started_at": f"{day} 09:00:00", "finished_at": f"{day} 09:00:05"})


def ledger(account_id, ts, change, reason="signin", ref=""):
    return db.insert("point_ledgers", {"account_id": account_id, "ts": ts, "change": change,
                                        "balance_after": change, "reason": reason, "ref_id": ref,
                                        "note": ""})


def alerts():
    return db.all("SELECT * FROM cred_alerts WHERE kind = ? ORDER BY id", (ledger_recon.KIND,))


# ───────────────────────────────────────────────────────────── ① 一致
def test_consistent_day_says_consistent():
    a, b = account("qwen-1"), account("qwen-2")
    checkin(a, DAY, 100)
    ledger(a, f"{DAY} 09:00:06", 100, ref=f"signin:{a}:{DAY}")
    checkin(b, DAY, 50)
    ledger(b, f"{DAY} 09:30:00", 50, ref=f"signin:{b}:{DAY}")

    report = ledger_recon.reconcile(DAY)

    assert report["consistent"] is True
    assert report["differences"] == []
    assert report["totals"]["record_sum"] == 150
    assert report["totals"]["ledger_sum"] == 150
    assert report["totals"]["diff"] == 0
    # 文案：逐账号一律 ok，中文一句「一致」，日报那一行是「对账：一致」
    assert {item["state"] for item in report["accounts"]} == {ledger_recon.STATE_OK}
    assert ledger_recon.conclusion(report) == "一致"
    assert ledger_recon.line(report) == "对账：一致"
    # 一致时没有任何未读告警
    assert ledger_recon.run(DAY)["alerts"]["created"] == 0
    assert alerts() == []


# ───────────────────────────────────────────────────────────── ② 差 5 分
def test_single_account_gap_becomes_a_difference_and_an_unread_alert():
    a = account("qwen-1")
    checkin(a, DAY, 100)
    ledger(a, f"{DAY} 09:00:06", 95, ref=f"signin:{a}:{DAY}")   # 少了 5 分

    report = ledger_recon.run(DAY)

    assert report["consistent"] is False
    assert [item["account_id"] for item in report["differences"]] == [a]
    assert report["differences"][0]["diff"] == 5
    assert report["totals"]["diff"] == 5
    assert ledger_recon.conclusion(report) == "1 个账号有差异"
    assert ledger_recon.line(report) == "对账：1 个账号有差异"

    rows = alerts()
    assert len(rows) == 1, "差异要进未读告警"
    row = rows[0]
    assert row["read_at"] is None
    assert row["event_date"] == DAY, "去重键含对账日：每日每账号一条"
    assert int(row["account_id"]) == a
    assert ledger_recon.KIND in cred_alert_center.SYSTEM_KINDS
    assert "100" in row["reason"] and "95" in row["reason"] and "5" in row["reason"]

    # 同一天再跑一次：同一个键，不新增未读（不刷屏）
    again = ledger_recon.run(DAY)
    assert again["alerts"]["created"] == 0
    assert len(alerts()) == 1

    # 次日还有差异 → 新的一天、新的一条未读
    checkin(a, NEXT_DAY, 100)
    ledger(a, f"{NEXT_DAY} 09:00:06", 95, ref=f"signin:{a}:{NEXT_DAY}")
    ledger_recon.run(NEXT_DAY)
    assert len(alerts()) == 2

    # 结论转好（补齐流水）→ 当天那条未读被归档
    ledger(a, f"{DAY} 10:00:00", 5, ref=f"signin:{a}:{DAY}:fix")
    fixed = ledger_recon.run(DAY)
    assert fixed["consistent"] is True
    assert fixed["alerts"]["archived"] == 1
    assert all(row["read_at"] is not None for row in alerts() if row["event_date"] == DAY)


def test_read_alert_is_not_reopened_by_a_later_run_of_the_same_day():
    """人点掉之后，同一天再跑（日报预览 / CLI / 两个作业）不许把它重新变回未读。"""
    a = account("qwen-1")
    checkin(a, DAY, 100)
    ledger(a, f"{DAY} 09:00:06", 95, ref=f"signin:{a}:{DAY}")
    ledger_recon.run(DAY)
    rows = alerts()
    assert len(rows) == 1 and rows[0]["read_at"] is None

    cred_alert_center.mark_read([rows[0]["id"]], now=NOW)
    again = ledger_recon.run(DAY)

    assert again["alerts"]["created"] == 0
    assert again["alerts"]["skipped_read"] == 1, "读过就不再重开（与签到连续失败告警同一口径）"
    assert alerts()[0]["read_at"] is not None


# ───────────────────────────────────────────────────────────── ③ 未知不当 0
def test_points_unknown_is_not_treated_as_zero():
    """平台没返回积分（`points_after_known=false`）+ 当天确实有一条 signin 流水。

    把「未知」当 0 去看，这里就是 0 − 100 = −100 的假差异；正确口径是「不参与对账」。
    """
    a = account("qwen-1")
    checkin(a, DAY, 0, detail={"points_after_known": False,
                               "points_unknown_reason": "平台未在签到响应里返回余额，实时余额接口也没有取到"})
    ledger(a, f"{DAY} 09:00:06", 100, ref=f"signin:{a}:{DAY}")

    report = ledger_recon.reconcile(DAY)

    item = report["accounts"][0]
    assert item["state"] == ledger_recon.STATE_UNKNOWN
    assert item["unknown_records"] == 1
    assert report["consistent"] is True, "未知不是差异"
    assert report["differences"] == []
    assert [row["account_id"] for row in report["unknown"]] == [a]
    assert report["totals"]["record_sum"] == 0, "未知记录不求和"
    assert report["totals"]["unknown_accounts"] == 1
    assert ledger_recon.run(DAY)["alerts"]["created"] == 0
    assert alerts() == []


def test_null_gained_points_is_unknown_not_zero(monkeypatch):
    """`gained_points IS NULL`（老库 / 异常数据，schema 是 NOT NULL，正常写不进来）同样按未知处理。

    这条用桩造行：把记录侧换成一条 gained_points=None 的记录 —— 真实库造不出来，但代码必须防住，
    否则 SUM 会把 NULL 吃掉当 0，再和流水一比就成了假差异。
    """
    a = account("qwen-1")
    ledger(a, f"{DAY} 09:00:06", 100, ref=f"signin:{a}:{DAY}")
    real_records = ledger_recon._records

    def fake_records(day_str):
        if day_str == DAY:
            return [{"account_id": a, "result": "ok", "gained_points": None, "detail_json": "{}"}]
        return real_records(day_str)

    monkeypatch.setattr(ledger_recon, "_records", fake_records)
    report = ledger_recon.reconcile(DAY)

    item = report["accounts"][0]
    assert item["state"] == ledger_recon.STATE_UNKNOWN
    assert item["null_records"] == 1
    assert report["consistent"] is True
    assert report["totals"]["record_sum"] == 0


# ───────────────────────────────────────────────────────────── ④ adjust 不参与
def test_balance_adjust_ledger_is_not_part_of_the_checkin_recon():
    a, b = account("qwen-1"), account("qwen-2")
    # a：正常签到 100 + 一条余额校准 −40（在别处消费过，平台余额比本地少 40）
    checkin(a, DAY, 100)
    ledger(a, f"{DAY} 09:00:06", 100, ref=f"signin:{a}:{DAY}")
    ledger(a, f"{DAY} 09:05:00", -40, reason="adjust", ref=f"adjust:{a}:{DAY}")
    # b：当天只有余额校准、没有签到记录也没有 signin 流水
    ledger(b, f"{DAY} 10:00:00", -30, reason="adjust", ref=f"adjust:{b}:{DAY}")

    report = ledger_recon.reconcile(DAY)

    assert report["consistent"] is True, "adjust 是余额校准，不是签到得分"
    assert report["totals"]["ledger_sum"] == 100, "流水侧只认 reason='signin'"
    assert report["totals"]["record_sum"] == 100
    assert {item["state"] for item in report["accounts"]} == {ledger_recon.STATE_OK}


def test_claim_and_task_ledgers_are_not_part_of_the_checkin_recon():
    """领奖 / 千问任务这些流水各有各的核对方式，不能混进签到对账。"""
    a = account("qwen-1")
    checkin(a, DAY, 100)
    ledger(a, f"{DAY} 09:00:06", 100, ref=f"signin:{a}:{DAY}")
    ledger(a, f"{DAY} 09:20:00", 30, reason="claim")
    ledger(a, f"{DAY} 09:30:00", 177, reason="task")

    report = ledger_recon.reconcile(DAY)

    assert report["consistent"] is True
    assert report["totals"]["ledger_sum"] == 100


# ───────────────────────────────────────────────────────────── ⑤ 跨日延迟
def test_next_day_credit_is_downgraded_to_a_hint():
    a = account("qwen-1")
    checkin(a, DAY, 100)                                    # 当天签到得分
    ledger(a, f"{NEXT_DAY} 08:10:00", 100, ref=f"signin:{a}:{DAY}")   # 次日才入流水

    report = ledger_recon.run(DAY)

    assert report["consistent"] is True, "延迟不是差异：lag_days 内降级为提示"
    assert [row["account_id"] for row in report["late"]] == [a]
    assert report["late"][0]["late"]["kind"] == "next_day"
    assert "延迟" in ledger_recon.line(report)
    assert alerts() == [], "提示级不进未读告警"

    # 宽限关掉（lag_days=0）→ 同一份数据就是真差异
    strict = ledger_recon.reconcile(DAY, lag_days=0)
    assert strict["consistent"] is False
    assert strict["differences"][0]["diff"] == 100
    assert ledger_recon.run(DAY, lag_days=0)["alerts"]["created"] == 1


def test_previous_day_credit_arriving_today_is_also_a_hint():
    """反方向：前一天的签到流水今天才落库 —— 今天看是「流水多于记录」，同样只作提示。"""
    a = account("qwen-1")
    checkin(a, PREV_DAY, 80)
    ledger(a, f"{DAY} 00:30:00", 80, ref=f"signin:{a}:{PREV_DAY}")

    report = ledger_recon.reconcile(DAY)

    assert report["consistent"] is True
    assert [row["account_id"] for row in report["late"]] == [a]
    assert report["late"][0]["late"]["kind"] == "prev_day"


# ───────────────────────────────────────────────────────────── ⑥ 反向验证
def test_reverse_changing_the_signin_reason_makes_the_gap_reappear():
    """反向验证（② 的反面）：把那条 signin 流水的 reason 改成 claim，② 里的「差 5 分」必须出现。

    ② 现在是「100 分签到 vs 95 分流水」的差异；这里把流水侧改成一致，再把 reason 改掉 ——
    流水侧因此重新缺席，差异必须回来（= ② 的检测真的挂在流水是否存在上，不是恒绿）。
    """
    a = account("qwen-1")
    checkin(a, DAY, 100)
    ledger(a, f"{DAY} 09:00:06", 100, ref=f"signin:{a}:{DAY}")
    assert ledger_recon.reconcile(DAY)["consistent"] is True

    db.execute("UPDATE point_ledgers SET reason = 'claim' WHERE account_id = ?", (a,))
    report = ledger_recon.reconcile(DAY)

    assert report["consistent"] is False
    assert report["differences"][0]["diff"] == 100


# ───────────────────────────────────────────────────────────── 日报块
def test_daily_report_checkin_block_says_recon_only_when_there_are_differences():
    """日报「昨日签到与积分」块附一行对账结论；一致时不占位（用户 2026-12-30 明确要求）。"""
    from app.services import daily_report_text as dtext
    from app.services import daily_rollup

    a = account("qwen-1")
    checkin(a, DAY, 100)
    ledger(a, f"{DAY} 09:00:06", 100, ref=f"signin:{a}:{DAY}")

    block = daily_rollup.checkin_points(NOW)
    assert "对账" not in block["line"], "一致时这一行不占位"
    english = dtext.render(dtext._checkin_points_block(block), "en")
    assert "reconciliation" not in english

    db.execute("UPDATE point_ledgers SET change = 95")
    block = daily_rollup.checkin_points(NOW)
    assert "对账：1 个账号有差异" in block["line"]
    assert block["status"] == "attention"
    english = dtext.render(dtext._checkin_points_block(block), "en")
    assert "reconciliation" in english and "1 account" in english
    assert "对账" not in english, "英文侧不许出现中文"


def test_daily_report_checkin_block_keeps_the_hint_for_late_credit():
    """一致但有延迟 → 那一行要出现（降级为提示不等于藏起来）。"""
    from app.services import daily_rollup

    a = account("qwen-1")
    checkin(a, DAY, 100)
    ledger(a, f"{NEXT_DAY} 08:10:00", 100, ref=f"signin:{a}:{DAY}")

    block = daily_rollup.checkin_points(NOW)
    assert "对账：一致" in block["line"]
    assert "延迟" in block["line"]


# ───────────────────────────────────────────────────────────── CLI
def test_cli_recon_prints_json_and_uses_exit_code(capsys):
    from app import cli

    a = account("qwen-1")
    checkin(a, DAY, 100)
    ledger(a, f"{DAY} 09:00:06", 90, ref=f"signin:{a}:{DAY}")

    code = cli.main(["recon", "--date", DAY, "--json", "--no-alert"])
    body = json.loads(capsys.readouterr().out)
    assert code == 1, "有差异退出码 1（与 doctor 同风格：0 = 一致）"
    assert body["consistent"] is False
    assert body["differences"][0]["diff"] == 10
    assert alerts() == [], "--no-alert 只打印，不写未读告警"

    db.execute("UPDATE point_ledgers SET change = 100")
    assert cli.main(["recon", "--date", DAY, "--json", "--no-alert"]) == 0


def test_cli_recon_defaults_to_yesterday(capsys):
    from app import cli

    assert cli.main(["recon", "--json", "--no-alert"]) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["day"] == DAY, "默认对账昨天（T+1 结算）"


# ───────────────────────────────────────────────────────────── 定时作业
def test_daily_patrol_step_reconciles_yesterday_after_the_digest():
    """定时入口：与签到连续失败巡检同一处（每日汇总 / 备份演练之后），幂等、不抛异常。"""
    a = account("qwen-1")
    checkin(a, DAY, 100)
    ledger(a, f"{DAY} 09:00:06", 95, ref=f"signin:{a}:{DAY}")

    first = ts.Scheduler._ledger_recon_step("daily_digest")
    assert first["day"] == DAY and first["alerts"]["created"] == 1
    second = ts.Scheduler._ledger_recon_step("backup_drill")
    assert second["alerts"]["created"] == 0
    assert len(alerts()) == 1
    assert db.one("SELECT value FROM settings WHERE key = ?", ("ledger_recon_lag_days",)) is None, \
        "默认值不该被写进设置（只在读的时候回落）"
