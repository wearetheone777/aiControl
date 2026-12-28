"""积分中心增强（融合计划 P4）的测试：余额快照与趋势、待办清单、连续天数口径、平台积分时效规则。

验收口径：连续几天有快照后趋势能出图；凭证剩余几天内会出现待办；适配器不上报 expire_at
时仍能按平台规则给出过期提示。全程不联网——快照和规则条目直接喂流水，签到用 Mock 适配器。
"""
import json
import os
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import Fake, demo, jwt
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import checkin_service as cs
from app.services import credit_service as credits
from app.services import notifier
from app.services import settings as st

MOCK = {"points": 100, "signin_points": 12}


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


@pytest.fixture()
def clock(monkeypatch):
    """固定"现在"：过期日、趋势窗口、待办的"今天跑没跑"都按这个时刻算。"""
    now = {"t": datetime(2026, 12, 13, 9, 0)}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(config, "today", lambda: now["t"].date())
    return now


@pytest.fixture()
def wire(monkeypatch):
    """把通知渠道的 HTTP 请求接到回放器上。"""
    def setup(routes):
        fake = Fake(routes)
        monkeypatch.setattr(notifier, "TRANSPORT", httpx.MockTransport(fake))
        return fake
    return setup


@pytest.fixture()
def hook(wire):
    """配好一个自定义 Webhook 渠道并接到回放器上。"""
    st.update({"webhook_url": "https://hooks.example.com/aic"})
    return wire({("POST", "/aic"): [(200, {"ok": True})]})


def add(platform="doubao", cred=None, alias="测试号", status="active"):
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": status,
        "credential_ref": security.encrypt(json.dumps(demo(cred if cred is not None else MOCK))),
        "created_at": db.now()})


def ledger(account_id, day, change, reason="signin", balance=None):
    """造一条流水（趋势的进出、规则估算的进账都读它）。"""
    return db.insert("point_ledgers", {
        "account_id": account_id, "ts": f"{day} 10:00:00", "change": change,
        "balance_after": balance if balance is not None else max(change, 0),
        "reason": reason, "ref_id": f"t:{account_id}:{day}:{change}", "note": "测试"})


def snap(account_id, day, balance, source="reported"):
    return db.insert("balance_snapshots", {"account_id": account_id, "day": day, "balance": balance,
                                           "source": source, "ts": f"{day} 10:00:00"})


def day(offset):
    return (config.today() + timedelta(days=offset)).isoformat()


# ---------------------------------------------------------------- 余额快照
def test_snapshot_keeps_one_row_per_account_per_day(clock):
    a, b = add(alias="甲"), add(alias="乙")
    assert credits.snapshot(a, 120, "checkin") is True
    assert credits.snapshot(a, 135, "reported") is True
    assert credits.snapshot(b, 50, "checkin") is True
    rows = db.all("SELECT * FROM balance_snapshots ORDER BY account_id")
    assert [(r["account_id"], r["day"], r["balance"], r["source"]) for r in rows] == [
        (a, day(0), 135, "reported"), (b, day(0), 50, "checkin")]
    assert credits.latest_balance(a) == 135 and credits.latest_balance(a + 99) is None


def test_snapshot_ignores_values_that_are_not_a_balance(clock):
    account_id = add()
    for bad in (None, "", "abc", {}, True):
        assert credits.snapshot(account_id, bad) is False, bad
    assert db.scalar("SELECT COUNT(*) FROM balance_snapshots") == 0
    assert credits.snapshot(account_id, 0) is True          # 余额真的是 0 要记下来
    assert credits.latest_balance(account_id) == 0


def test_checkin_writes_a_balance_snapshot(client):
    """签到后落一条当天余额；dry_run 不写。"""
    account_id = add(cred={"points": 80, "signin_points": 20})
    out = cs.run_checkin(account_id)
    assert (out["result"], out["points_after"]) == ("ok", 100)
    assert [(r["balance"], r["source"]) for r in db.all("SELECT * FROM balance_snapshots")] == [(100, "reported")]


def test_balance_sync_writes_a_snapshot(client):
    from app.services import runner
    account_id = add(cred={"points": 66, "signin_points": 10})
    units = runner.run_action(account_id, "balance_sync")
    assert units[0]["result"] == "ok"
    row = db.one("SELECT * FROM balance_snapshots")
    assert (row["balance"], row["source"]) == (66, "reported")


# ---------------------------------------------------------------- 余额趋势
def test_trend_carries_the_last_known_balance_forward(clock):
    account_id = add()
    snap(account_id, day(-6), 100)
    snap(account_id, day(-5), 120)
    snap(account_id, day(-1), 90)                    # 中间断了一天
    out = credits.trend(account_id, 7)
    assert [p["balance"] for p in out["points"]] == [100, 120, 120, 120, 120, 90, 90]
    assert [p["observed"] for p in out["points"]] == [True, True, False, False, False, True, False]
    assert out["coverage"] == {"days": 7, "observed": 3}
    assert (out["current"], out["change"]) == (90, -10)


def test_trend_before_the_first_snapshot_has_no_invented_balance(clock):
    account_id = add()
    snap(account_id, day(-2), 70)
    out = credits.trend(account_id, 5)
    assert [p["balance"] for p in out["points"]] == [0, 0, 70, 70, 70]
    # 只有真有快照的那天算"观测到"，往后沿用不算新的观测
    assert [p["observed"] for p in out["points"]] == [False, False, True, False, False]
    assert out["coverage"] == {"days": 5, "observed": 1}


def test_trend_adds_accounts_and_counts_daily_gain_and_spend(clock):
    # 合计口径排除演示账号（mock 凭据）：这条验的是「多账号相加」，给真凭据才会被算进来
    a, b = add(cred={"token": "t-甲"}, alias="甲"), add(cred={"token": "t-乙"}, alias="乙")
    snap(a, day(-1), 100)
    snap(b, day(-1), 30)
    ledger(a, day(-1), 40)
    ledger(a, day(-1), -15, "lottery")
    out = credits.trend(None, 3)
    assert out["points"][-1]["balance"] == 130
    assert out["points"][-2]["gained"] == 40 and out["points"][-2]["spent"] == 15
    assert out["empty"] is False


def test_trend_window_is_clamped(clock):
    add()
    assert credits.trend(None, 0)["days"] == 2          # 太小
    assert credits.trend(None, 5000)["days"] == 365     # 太大
    assert len(credits.trend(None, 14)["points"]) == 14
    assert credits.trend(None, 7)["empty"] is True      # 一条快照都没有


# ---------------------------------------------------------------- 连续天数口径
def test_streak_prefers_the_reported_value_and_marks_the_source():
    reported = add(cred={**MOCK, "streak_days": 9})
    out = cs.run_checkin(reported)
    assert (out["streak_days"], out["streak_source"]) == (9, "reported")

    local = add(cred={**MOCK, "streak_days": 0}, alias="不上报连登的号")
    out = cs.run_checkin(local)
    assert out["streak_source"] == "local"
    detail = db.one("SELECT detail_json FROM checkin_records WHERE account_id = ?", (local,))
    assert json.loads(detail["detail_json"])["streak_source"] == "local"
    assert out["streak_days"] == 1                      # 本机只有今天这一条记录


# ---------------------------------------------------------------- 平台积分时效规则
def test_rule_expiry_uses_the_platform_window(clock):
    """Qoder 当日窗口 / MiniMax 滚动 30 天 / WorkBuddy 月底清零。"""
    qoder, minimax, workbuddy = add("qoder", alias="Q"), add("minimax", alias="M"), add("workbuddy", alias="W")
    ledger(qoder, day(0), 100)
    ledger(minimax, day(-3), 60)
    ledger(workbuddy, day(-13), 30)          # 11-30 那天领的，月底清零
    out = credits.apply_expiry_rules()
    got = {(r["account_id"], r["expire_at"], r["points"], r["source"]): r["id"]
           for r in db.all("SELECT * FROM point_expiries")}
    assert (qoder, day(0), 100, "rule") in got
    assert (minimax, day(27), 60, "rule") in got
    assert (workbuddy, "2026-11-30", 30, "rule") in got
    assert {p for p in out["platforms"]} == {"qoder", "minimax", "workbuddy"}


def test_rule_expiry_is_recomputed_not_added_up(clock):
    """同一批进账重算多次不会翻倍；新的一天进账累到对应的过期日上。"""
    account_id = add("minimax")
    ledger(account_id, day(-1), 50)
    credits.apply_expiry_rules(account_id)
    credits.apply_expiry_rules(account_id)
    assert db.scalar("SELECT COUNT(*) FROM point_expiries") == 1
    assert db.scalar("SELECT points FROM point_expiries") == 50
    ledger(account_id, day(-31), 20)                    # 另一批，过期日不同
    credits.apply_expiry_rules(account_id)
    assert sorted(r["points"] for r in db.all("SELECT * FROM point_expiries")) == [20, 50]


def test_reported_expiry_wins_and_clears_the_estimates(clock):
    account_id = add("minimax")
    ledger(account_id, day(-1), 50)
    credits.apply_expiry_rules(account_id)
    assert db.scalar("SELECT COUNT(*) FROM point_expiries WHERE source = 'rule'") == 1
    with db.tx() as c:
        cs.register_expiry(c, account_id, {"expire_at": day(9), "expire_points": 42})
    credits.apply_expiry_rules(account_id)
    rows = db.all("SELECT * FROM point_expiries ORDER BY id")
    assert [(r["source"], r["points"], r["expire_at"]) for r in rows] == [("reported", 42, day(9))]


def test_package_expiries_list_registers_reported_and_clears_estimates(clock):
    """F31 补：Trae 那种按到期日聚合的 expiries 列表（pkg:<date>）登记成 reported，估算规则随之清掉。"""
    account_id = add("minimax")
    ledger(account_id, day(-1), 50)
    credits.apply_expiry_rules(account_id)
    assert db.scalar("SELECT COUNT(*) FROM point_expiries WHERE source = 'rule'") == 1
    with db.tx() as c:
        cs.register_expiry(c, account_id, {"expiries": [{"expire_at": day(3), "points": 3},
                                                         {"expire_at": day(11), "points": 500}]})
    credits.apply_expiry_rules(account_id)
    rows = db.all("SELECT source, points, expire_at, ref_id FROM point_expiries ORDER BY expire_at")
    assert [(r["source"], r["points"], r["expire_at"], r["ref_id"]) for r in rows] == [
        ("reported", 3, day(3), f"pkg:{day(3)}"), ("reported", 500, day(11), f"pkg:{day(11)}")]


def test_platforms_without_a_rule_get_no_estimates(clock):
    account_id = add("doubao")
    ledger(account_id, day(-1), 50)
    credits.apply_expiry_rules(account_id)
    assert db.scalar("SELECT COUNT(*) FROM point_expiries") == 0


def test_expiry_list_marks_estimated_items(clock):
    account_id = add("qoder")
    ledger(account_id, day(0), 100)
    credits.apply_expiry_rules(account_id)
    items = cs.expiry_list()
    assert len(items) == 1 and items[0]["estimated"] is True and items[0]["days_left"] == 0
    assert items[0]["level"] == "red"


def test_expire_check_picks_up_estimated_expiries(client, clock, hook):
    """平台不报过期日时，过期检查仍能按规则报出来（P4 验收第 3 条）。"""
    account_id = add("qoder", alias="Qoder-当日窗口")
    ledger(account_id, day(0), 100)
    out = cs.check_expiries()
    assert [t["alias"] for t in out["critical"]] == ["Qoder-当日窗口"]
    assert out["critical"][0]["points"] == 100
    assert [json.loads(r[4])["title"] for r in hook.requests] == ["积分过期预警：1 项即将过期"]


# ---------------------------------------------------------------- 待办清单
def test_todos_lists_what_needs_attention(clock):
    st.update({"expire_warn_days": 7, "cred_warn_days": 7})
    dead = add(alias="失效号", status="expired")
    limited = add(alias="受限号", status="restricted")
    live = add(alias="正常号", cred={"points": 10, "signin_points": 5})
    assert dead and limited
    with db.tx() as c:
        cs.register_expiry(c, live, {"expire_at": day(3), "expire_points": 40})

    out = credits.todos()
    keys = {i["key"]: i for i in out["items"]}
    assert set(keys) == {"no_session", "restricted", "expire", "no_channel", "no_checkin_task"}
    assert keys["no_session"]["level"] == "critical" and keys["no_session"]["count"] == 1
    assert "失效号" in keys["no_session"]["detail"]
    assert keys["expire"]["level"] == "warn" and keys["expire"]["count"] == 1
    assert out["count"] == 4 and out["issues"] == 4      # 提示类（没配渠道）不计入
    assert out["items"][0]["level"] == "critical"        # 严重程度排序


def test_todos_reports_credential_about_to_expire(clock):
    """凭证剩余 5 天且不能自动续期 → 出现待办（P4 验收第 2 条）。"""
    st.update({"cred_warn_days": 7})
    exp_at = int(datetime(2026, 12, 18, 9, 0).timestamp())
    add(alias="要重新登录的号", cred={"token": "abc", "expiresAt": exp_at})
    add(alias="能自动续期的号", cred={"token": "abc", "refreshToken": "r", "expiresAt": exp_at})
    out = credits.todos()
    item = next(i for i in out["items"] if i["key"] == "cred_expiring")
    assert (item["level"], item["count"], item["page"]) == ("warn", 1, "accounts")
    assert "要重新登录的号" in item["detail"] and "能自动续期的号" not in item["detail"]


def test_todos_checkin_gaps_need_a_scheduled_task(clock):
    """没有启用的签到任务时不报"今天没跑"；有了任务才报，跑过的账号也不再报。"""
    account_id = add(alias="没跑的号")
    assert "not_run" not in {i["key"] for i in credits.todos()["items"]}

    db.insert("tasks", {"name": "每日签到", "cron": "0 8 * * *", "enabled": 1,
                        "adapter_actions": json.dumps([{"platform": "all", "action": "checkin"}]), "created_at": db.now(),
                        "next_run": "2026-12-13 08:00:00", "options_json": "{}"})
    keys = {i["key"] for i in credits.todos()["items"]}
    assert "not_run" in keys and "retry_pending" not in keys

    cs.run_checkin(account_id)
    assert "not_run" not in {i["key"] for i in credits.todos()["items"]}


def test_todos_warns_when_no_enabled_checkin_task(clock):
    """有启用账号却没有任何启用中的签到 / 补跑任务 → 提示自动签到不会执行。"""
    add(alias="甲", status="active")
    item = next(i for i in credits.todos()["items"] if i["key"] == "no_checkin_task")
    assert (item["level"], item["page"], item["count"]) == ("warn", "tasks", 1)
    assert "不会被自动签到" in item["detail"]
    task_id = db.insert("tasks", {"name": "停用的签到", "cron": "0 8 * * *", "enabled": 0,
                                  "adapter_actions": json.dumps([{"platform": "all", "action": "checkin"}]),
                                  "created_at": db.now(), "options_json": "{}"})
    assert "no_checkin_task" in {i["key"] for i in credits.todos()["items"]}
    db.update("tasks", task_id, {"enabled": 1})
    assert "no_checkin_task" not in {i["key"] for i in credits.todos()["items"]}


def test_todos_counts_failed_and_pending_retries(clock):
    account_id = add(alias="签失败的号", cred={"points": 10, "fail": True})
    task_id = db.insert("tasks", {"name": "签到", "cron": "0 8 * * *", "enabled": 1,
                                  "adapter_actions": json.dumps([{"platform": "all", "action": "checkin"}]), "created_at": db.now(),
                                  "last_run": db.now(), "options_json": "{}"})
    cs.run_checkin(account_id)
    db.update("tasks", task_id, {"retry_at": "2026-12-13 09:15:00"})
    keys = {i["key"]: i for i in credits.todos()["items"]}
    assert keys["checkin_failed"]["count"] == 1 and keys["checkin_failed"]["level"] == "warn"
    assert keys["retry_pending"]["level"] == "info"
    assert credits.todos()["count"] == 1                 # 只有"没签成"算要处理


def test_todos_accepts_both_stored_action_shapes(clock):
    """库里标准形状是 [{"platform","action"}]，手写 / 老数据可能是 ["checkin"]：两种都要认。"""
    add(alias="没跑的号")
    for actions in (json.dumps([{"platform": "all", "action": "checkin"}]), json.dumps(["checkin"])):
        db.conn().execute("DELETE FROM tasks")
        db.conn().execute("DELETE FROM checkin_records")
        db.insert("tasks", {"name": "签到", "cron": "0 8 * * *", "enabled": 1, "adapter_actions": actions,
                            "created_at": db.now(), "last_run": db.now(), "options_json": "{}"})
        assert "not_run" in {i["key"] for i in credits.todos()["items"]}, actions


def test_todos_distinguishes_access_and_refresh_token_risk(clock):
    """不能续期的和"能续期但续期令牌快到期"的账号，待办说明要分开写。"""
    st.update({"cred_warn_days": 7})
    add(alias="裸令牌", cred={"token": "abc", "expiresAt": int((datetime.now() + timedelta(days=6)).timestamp())})
    add(alias="靠续期", cred={"token": "abc", "refreshToken": "r2",
                            "expiresAt": int((datetime.now() + timedelta(days=60)).timestamp())})
    item = next(i for i in credits.todos()["items"] if i["key"] == "cred_expiring")
    assert item["count"] == 1 and "不能自动续期" in item["detail"] and "靠续期" not in item["detail"]

    db.conn().execute("DELETE FROM accounts")
    add(alias="靠续期", cred={"token": "abc", "refreshToken": jwt(exp=(datetime.now() + timedelta(days=3)).timestamp())})
    item = next(i for i in credits.todos()["items"] if i["key"] == "cred_expiring")
    assert item["count"] == 1 and "续期令牌也要到期" in item["detail"]


def test_todos_says_so_when_everything_is_fine(clock):
    st.update({"webhook_url": "https://hooks.example.com/aic"})
    account_id = add(alias="正常号")
    cs.run_checkin(account_id)
    db.insert("tasks", {"name": "每日签到", "cron": "0 8 * * *", "enabled": 1,
                        "adapter_actions": json.dumps([{"platform": "all", "action": "checkin"}]),
                        "created_at": db.now(), "options_json": "{}"})
    out = credits.todos()
    assert out["items"] == [] and out["count"] == 0 and out["issues"] == 0


# ---------------------------------------------------------------- 接口
def test_credit_trend_and_todo_endpoints(client, clock):
    account_id = add(alias="甲")
    db.insert("tasks", {"name": "每日签到", "cron": "0 8 * * *", "enabled": 1,
                        "adapter_actions": json.dumps([{"platform": "all", "action": "checkin"}]),
                        "created_at": db.now(), "options_json": "{}"})
    snap(account_id, day(-1), 100)
    snap(account_id, day(0), 120)
    t = client.get(f"/api/credits/trend?account_id={account_id}&days=7").json()
    assert t["account_id"] == account_id and len(t["points"]) == 7
    assert t["points"][-1]["balance"] == 120 and t["current"] == 120
    assert client.get("/api/credits/trend?days=14").json()["days"] == 14
    assert client.get("/api/credits/trend?days=abc").status_code == 422

    d = client.get("/api/dashboard/todos").json()
    assert {"count", "issues", "items"} <= set(d)
    assert [i["key"] for i in d["items"]] == ["no_channel"] and d["count"] == 0


def test_expiries_api_exposes_the_estimate_flag(client, clock):
    account_id = add("qoder", alias="Q")
    ledger(account_id, day(0), 100)
    credits.apply_expiry_rules(account_id)
    rows = client.get("/api/credits/expiries").json()
    assert len(rows) == 1 and rows[0]["estimated"] is True


def test_daily_report_uses_snapshot_balances_and_flags_estimates(client, clock, hook):
    st.update({"expire_warn_days": 7})
    a = add(alias="甲", cred={"points": 500, "signin_points": 20})
    cs.run_checkin(a)
    credits.snapshot(a, 12, "reported")          # 平台后来把余额改成了 12（在别处花掉了）
    b = add("qoder", alias="乙")
    ledger(b, day(0), 100)
    credits.apply_expiry_rules(b)
    text = "\n".join(notifier.report_message()["lines"])
    # 甲用快照的 12（平台真实值，不是流水推算的 520），乙没有快照退回流水的 100
    assert "当前余额合计 112" in text
    assert "其中 1 项按平台积分时效规则估算" in text
    assert "按平台积分时效规则估算" in text


def test_account_overview_reports_streak_and_balance_sources(clock):
    """面板要能区分"平台说的连续"和"本机数出来的本期累计"，以及余额是快照还是推算。"""
    reported = add(alias="报连登的", cred={**MOCK, "streak_days": 6})
    plain = add(alias="不报连登的", cred={**MOCK, "streak_days": 0})
    timed = add("qoder", alias="有积分时效的")
    cs.run_checkin(reported)
    cs.run_checkin(plain)
    got = {a["alias"]: cs.account_overview(a["id"]) for a in db.all("SELECT * FROM accounts")}
    assert (got["报连登的"]["streak_source"], got["报连登的"]["streak_days"]) == ("reported", 6)
    assert (got["不报连登的"]["streak_source"], got["不报连登的"]["streak_days"]) == ("local", 1)
    assert got["报连登的"]["balance_source"] == "snapshot"
    assert got["有积分时效的"]["balance_source"] == "none"
    assert got["有积分时效的"]["validity"]["kind"] == "daily"
    assert got["报连登的"]["validity"] is None


def test_old_database_gains_the_new_columns_and_table():
    """老库（没有 source / ref_id 列、没有快照表）升级后规则与趋势照常工作。"""
    with db.tx() as c:
        c.execute("DROP TABLE balance_snapshots")
        c.execute("DROP INDEX ix_point_expiries_ref")
        c.execute("""CREATE TABLE old_exp (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL,
                     points INTEGER NOT NULL, expire_at DATE NOT NULL, notified_flags TEXT NOT NULL DEFAULT '{}',
                     status TEXT NOT NULL DEFAULT 'pending')""")
        # 遗留行的账号 id 取一个撞不上的：reset_data() 会把自增计数归零，清库后新建的第一个账号就是 1；
        # 撞上时这条「已上报」会被当成那个账号的，apply_expiry_rules 就不再给它补估算条目
        c.execute("INSERT INTO old_exp (account_id, points, expire_at) VALUES (999999, 30, '2026-12-20')")
        c.execute("DROP TABLE point_expiries")
        c.execute("ALTER TABLE old_exp RENAME TO point_expiries")
    db.conn().executescript(db.SCHEMA)      # 建缺失的表（balance_snapshots 刚被删掉）
    applied = db.migrate()
    assert "point_expiries.source" in applied and "point_expiries.ref_id" in applied
    account_id = add("minimax")
    ledger(account_id, day(-1), 40)
    credits.apply_expiry_rules(account_id)
    assert [r["source"] for r in db.all("SELECT * FROM point_expiries ORDER BY id")] == ["reported", "rule"]
    assert credits.snapshot(account_id, 7) and credits.trend(account_id, 3)["current"] == 7
