"""业务链路测试：签到幂等、积分流水、过期去重、通知载荷、抽奖、余额校准、错过任务补跑、嵌入式服务。"""
import json
import os
import socket
import time
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import demo

from app import config, db
from app.db import init_db, reset_data
from app.services import checkin_service as cs
from app.services import notifier, task_service as ts


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


def make_account(points=100, days=5, exp_pts=50, gain=10, **extra):
    cred = demo({"points": points, "signin_points": gain, "expire_in_days": days, "expire_points": exp_pts, **extra})
    return db.insert("accounts", {
        "platform": "doubao", "alias": "测试号", "status": "active",
        "credential_ref": json.dumps(cred), "created_at": db.now()})


def ledger():
    return [(r["change"], r["reason"], r["ref_id"]) for r in
            db.all("SELECT * FROM point_ledgers ORDER BY id")]


def test_checkin_and_ledger():
    account_id = make_account(gain=12)
    r = cs.run_checkin(account_id)
    assert r["result"] == "ok" and r["gained_points"] == 12 and r["points_after"] == 112
    assert ledger() == [(12, "signin", f"signin:{account_id}:{config.today().isoformat()}")]
    assert db.one("SELECT status FROM accounts WHERE id = ?", (account_id,))["status"] == "active"
    # 流水余额是平台上报的真实余额，不是增减求和
    assert cs.last_known_points(account_id) == (True, 112)


def test_checkin_idempotent():
    account_id = make_account()
    cs.run_checkin(account_id)
    assert cs.run_checkin(account_id)["result"] == "already"
    assert len(ledger()) == 1
    assert db.scalar("SELECT COUNT(*) FROM checkin_records") == 1


def test_expired_session_marks_account():
    account_id = make_account(no_session=True)
    assert cs.run_checkin(account_id)["result"] == "no_session"
    assert db.one("SELECT status FROM accounts WHERE id = ?", (account_id,))["status"] == "expired"
    assert ledger() == []  # 登录失效不产生任何积分流水


def test_ledger_calibrates_to_reported_balance(monkeypatch):
    """平台余额与本地记录不一致（在别处消费过）时，先补一条 adjust 流水再记签到。"""
    account_id = make_account(gain=10)
    cs.run_checkin(account_id)  # 余额 110
    # 次日：平台实际只剩 90（别处消费了 20）
    db.update("accounts", account_id, {"credential_ref": json.dumps(demo(
        {"points": 90, "signin_points": 10, "expire_in_days": 5, "expire_points": 50}))})
    monkeypatch.setattr(config, "today", lambda: config.now().date() + timedelta(days=1))
    r = cs.run_checkin(account_id)
    assert (r["points_before"], r["points_after"], r["gained_points"]) == (90, 100, 10)
    assert [(c, reason) for c, reason, _ in ledger()] == [(10, "signin"), (-20, "adjust"), (10, "signin")]
    assert cs.last_known_points(account_id) == (True, 100)


def test_expiry_scan_and_dedup():
    make_account(days=2, exp_pts=30)
    make_account(days=5, exp_pts=40)
    for row in db.all("SELECT id FROM accounts"):
        cs.run_checkin(row["id"])
    assert [(e["days_left"], e["level"]) for e in cs.expiry_list()] == [(2, "red"), (5, "red")]

    r = cs.check_expiries(do_notify=False)
    assert len(r["critical"]) == 1 and len(r["warn"]) == 1
    again = cs.check_expiries(do_notify=False)  # 同一笔只提醒一次
    assert again["critical"] == [] and again["warn"] == []
    assert sorted(e["status"] for e in db.all("SELECT status FROM point_expiries")) == ["notified", "notified"]


def test_notify_payloads_and_records():
    rows = [{"alias": "测试号", "platform": "豆包", "points": 30, "expire_at": "2026-12-14", "days_left": 2}]
    html = notifier.build_expire_html(rows)
    assert "测试号" in html and "color:#d00" in html
    card = notifier.build_expire_card(rows, "critical")
    assert card["card"]["header"]["color"] == "red" and "测试号" in json.dumps(card, ensure_ascii=False)
    # 未配置通道：不发但留痕为 skipped
    assert notifier.send_email("标题", html)["status"] == "skipped"
    assert notifier.send_feishu(card)["status"] == "skipped"
    assert [r["status"] for r in db.all("SELECT status FROM notifications ORDER BY id")] == ["skipped"] * 2


def test_lottery():
    account_id = make_account()
    cs.run_checkin(account_id)  # 余额 110
    lottery_id = db.insert("lotteries", {
        "platform": "doubao", "name": "测试抽奖", "cost_points": 10, "enabled": 1,
        "prizes": json.dumps([{"name": "+5 积分", "weight": 100}]), "created_at": db.now()})
    r = cs.run_lottery(account_id, db.one("SELECT * FROM lotteries WHERE id = ?", (lottery_id,)))
    assert r["ok"] and r["prize"] == "+5 积分"
    assert (r["points_before"], r["points_after"]) == (110, 105)
    # 积分不足时不扣分、不留记录
    db.update("lotteries", lottery_id, {"cost_points": 1000})
    assert cs.run_lottery(account_id, db.one("SELECT * FROM lotteries WHERE id = ?", (lottery_id,)))["ok"] is False
    assert db.scalar("SELECT COUNT(*) FROM lottery_records") == 1


def _task(cron="0 8 * * *", enabled=1, last_run=None, platform="all"):
    task_id = db.insert("tasks", {
        "name": "测试任务", "cron": cron, "enabled": enabled,
        "adapter_actions": json.dumps([{"platform": platform, "action": "checkin"}]), "created_at": db.now()})
    if last_run:
        db.update("tasks", task_id, {"last_run": last_run})
    return task_id


def test_missed_tasks():
    task_id = _task()
    assert ts.missed_tasks(datetime(2026, 12, 12, 7, 0)) == []            # 还没到点
    assert ts.missed_tasks(datetime(2026, 12, 12, 9, 0)) == [task_id]     # 过了调度时间没跑 → 补跑
    assert ts.missed_tasks(datetime(2026, 12, 12, 21, 0)) == [task_id]     # 晚上 9 点才开机，当天的仍然补
    db.update("tasks", task_id, {"last_run": "2026-12-12T08:30:00"})
    assert ts.missed_tasks(datetime(2026, 12, 12, 9, 0)) == []            # 调度后已经跑过
    db.update("tasks", task_id, {"last_run": "2026-12-11T08:00:00"})
    assert ts.missed_tasks(datetime(2026, 12, 12, 9, 0)) == [task_id]     # 昨天跑过不算
    db.update("tasks", task_id, {"enabled": 0})
    assert ts.missed_tasks(datetime(2026, 12, 12, 9, 0)) == []            # 停用的任务不补跑
    # 零点的任务：拖到 19:30 仍补，拖到 23:00（超过 20 小时宽限期）视为本日已错过
    midnight = _task(cron="0 0 * * *")
    assert ts.missed_tasks(datetime(2026, 12, 12, 19, 30)) == [midnight]
    assert ts.missed_tasks(datetime(2026, 12, 12, 23, 0)) == []


def test_run_task_covers_all_accounts():
    a, b = make_account(), make_account(gain=3)
    make_account(no_session=True)
    r = ts.run_task(_task(platform="all"))
    assert r["status"] == "partial" and (r["ok"], r["failed"]) == (2, 1)
    assert "登录" in r["log"] or "FAIL" in r["log"]
    assert len(db.all("SELECT * FROM checkin_records")) == 3
    assert db.one("SELECT last_run FROM tasks")["last_run"] is not None
    # 再跑一次：当日已签到，全部幂等跳过 → success
    assert ts.run_task(_task(platform="doubao"))["status"] == "success"


def test_invalid_cron_rejected():
    with pytest.raises(ValueError):
        ts.validate_cron("not a cron")


def test_embedded_server(monkeypatch):
    """安卓 App 的启动方式：在后台线程里跑服务，用 127.0.0.1 访问。"""
    from app import server

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = server.start("127.0.0.1", port, log_level="warning")
    try:
        for _ in range(100):
            if server.started():
                break
            time.sleep(0.05)
        assert server.started(), "服务未在 5 秒内就绪"
        with httpx.Client(timeout=5) as c:
            assert c.get(f"http://127.0.0.1:{port}/api/health").json()["ok"] is True
            assert c.get(f"http://127.0.0.1:{port}/api/accounts").status_code == 200
    finally:
        server.stop()
        if server._thread:
            server._thread.join(timeout=5)
    assert server.started() is False
    monkeypatch.setattr(server, "_server", None)
    monkeypatch.setattr(server, "_thread", None)


def test_notify_settings_used_by_sender(monkeypatch):
    """面板保存的通知配置优先于环境变量：发信用它，密钥落库为密文且不回显。"""
    from app.services import settings as st

    monkeypatch.setattr(config, "EXPIRE_WARN_DAYS", 5)
    assert st.public()["expire_warn_days"] == 5 and st.public()["smtp_configured"] is False
    calls = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            calls["host"], calls["port"] = host, port

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def login(self, user, password):
            calls["login"] = (user, password)

        def sendmail(self, from_addr, to, body):
            calls["mail"] = (from_addr, to)

    monkeypatch.setattr(notifier.smtplib, "SMTP_SSL", FakeSMTP)
    out = st.update({"smtp_user": "12345@qq.com", "smtp_password": "auth-code-1",
                     "expire_warn_days": 10, "expire_critical_days": 4})
    assert out["smtp_configured"] is True and (out["expire_warn_days"], out["expire_critical_days"]) == (10, 4)
    assert "auth-code-1" not in json.dumps(out)
    stored = db.one("SELECT value FROM settings WHERE key = 'smtp_password'")["value"]
    assert "auth-code-1" not in stored
    assert notifier.send_email("标题", "<p>x</p>")["status"] == "sent"
    assert calls == {"host": "smtp.qq.com", "port": 465, "login": ("12345@qq.com", "auth-code-1"),
                     "mail": ("12345@qq.com", ["12345@qq.com"])}  # 未填收件人时发给自己
    with pytest.raises(ValueError):
        st.update({"expire_critical_days": 20})  # 紧急阈值不能大于预警阈值
    assert st.expire_days() == (10, 4)
    # 桌面端没有 java 模块：原生通知 / 重排后台作业的挂钩静默跳过
    from app.services import device
    assert device.notify("标题", "内容") is False and device.reschedule() is False


def test_expiry_thresholds_from_settings():
    """阈值在面板调小后，原来会预警的积分不再提醒。"""
    from app.services import settings as st

    st.update({"expire_warn_days": 3, "expire_critical_days": 1})
    make_account(days=5, exp_pts=40)
    for row in db.all("SELECT id FROM accounts"):
        cs.run_checkin(row["id"])
    r = cs.check_expiries(do_notify=False)
    assert r["critical"] == [] and r["warn"] == []
    assert db.scalar("SELECT COUNT(*) FROM point_expiries WHERE status = 'notified'") == 0
