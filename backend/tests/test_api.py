"""API 行为固化测试：迁移 Web 框架 / 数据层前后保持同一份测试通过。

只走 HTTP 黑盒，不依赖内部实现；数据准备也尽量走接口。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"  # 不写入示例数据，每条用例自己造数据

import pytest
from helpers import demo
from starlette.testclient import TestClient

from app.main import app
from app import config, db
from app.api import checkins as checkins_api
from app.db import init_db, reset_data

CRED = '{"points": 100, "signin_points": 12, "expire_in_days": 2, "expire_points": 30}'
TODAY = config.today().isoformat()


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:  # 进入 lifespan：建表、调度器启动
        reset_data()
        yield c


def make_account(c, alias="测试号", cred=CRED, platform="doubao"):
    # 演示数据统一在这里补上显式标记：豆包、智谱清言已实装真实签到，不带 "mock": true 不会走演示适配器
    r = c.post("/api/accounts", json={"platform": platform, "alias": alias,
                                      "credential_ref": json.dumps(demo(json.loads(cred)))})
    assert r.status_code == 200, r.text
    return r.json()


def _id(c, alias):
    return next(a["id"] for a in c.get("/api/accounts").json() if a["alias"] == alias)


def test_health_and_static(client):
    assert client.get("/api/health").json() == {"ok": True, "service": "aiControl"}
    page = client.get("/")
    assert page.status_code == 200 and "aiControl" in page.text
    assert client.get("/api/no-such-endpoint").status_code == 404


def test_notify_config_roundtrip(client):
    """通知配置在面板里保存并生效；密钥不回显；非法取值被拒。"""
    empty = client.get("/api/notify/config").json()
    assert empty["smtp_configured"] is False and empty["feishu_configured"] is False
    assert empty["expire_warn_days"] == 7 and empty["expire_critical_days"] == 3
    r = client.put("/api/notify/config", json={
        "smtp_user": "a@qq.com", "smtp_password": "pw-secret", "mail_to": "me@qq.com", "smtp_port": 465,
        "feishu_webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/abc",
        "expire_warn_days": 9, "expire_critical_days": 2})
    assert r.status_code == 200, r.text
    data = r.json()
    assert (data["smtp_configured"], data["feishu_configured"], data["smtp_password_set"]) == (True, True, True)
    assert (data["smtp_user"], data["mail_to"], data["expire_warn_days"]) == ("a@qq.com", "me@qq.com", 9)
    assert "pw-secret" not in r.text and "hook/abc" not in r.text
    assert client.get("/api/notify/config").json()["expire_critical_days"] == 2
    assert client.put("/api/notify/config", json={"expire_critical_days": 30}).status_code == 422  # 紧急 > 预警
    assert client.put("/api/notify/config", json={"mail_to": "not-an-email"}).status_code == 422
    assert client.put("/api/notify/config", json={"smtp_port": 70000}).status_code == 422
    assert client.put("/api/notify/config", json={"smtp_port": "abc"}).status_code == 422
    assert client.put("/api/notify/config", json={"feishu_webhook": "http://insecure"}).status_code == 422
    # 密钥留空不修改；空串清除
    assert client.put("/api/notify/config", json={"smtp_password": None}).json()["smtp_password_set"] is True
    assert client.put("/api/notify/config", json={"smtp_password": ""}).json()["smtp_configured"] is False


def test_api_token(client, monkeypatch):
    """安卓端设置 AICTRL_TOKEN 后：没带令牌的 API 请求一律 401，health 与页面不受影响。"""
    from app import config, main

    monkeypatch.setattr(config, "API_TOKEN", "s3cret")
    with TestClient(main.build_app()) as c:
        assert c.get("/api/accounts").status_code == 401
        assert c.get("/api/accounts", headers={"X-AIC-Token": "wrong"}).status_code == 401
        assert c.post("/api/accounts", json={}).status_code == 401
        assert c.get("/api/health").status_code == 200
        assert c.get("/").status_code == 200
        assert c.get("/api/accounts", headers={"X-AIC-Token": "s3cret"}).status_code == 200


def test_dashboard_shape(client):
    d = client.get("/api/dashboard").json()
    assert set(d) == {"accounts", "today", "expiring", "trend", "tasks"}
    assert set(d["accounts"]) == {"total", "active", "trashed"} and d["accounts"]["total"] == 0
    # today 的所有数字都来自 services.checkin_tally（单一真源）：口径字段 + 在册且启用的分项 +
    # 回收站 / 在册但非启用两个桶，旧字段名（success / already / failed / gained_points）不变
    assert set(d["today"]) == {"scope", "scope_label", "definition", "accounts", "success", "already",
                               "signed", "failed", "retrying", "no_activity", "not_run",
                               "concluded_not_signed", "not_succeeded", "failed_by_result",
                               "stale_ignored", "gained_points", "ledger_points", "deleted", "inactive"}
    assert set(d["expiring"]) == {"count", "points_7d", "items"}
    # records = 当天任何签到记录的条数（0 = 那天没跑，面板据此断开而不是画成「成功 0 次」）
    assert len(d["trend"]) == 7 and set(d["trend"][0]) == {"date", "success", "points", "records"}
    assert d["trend"][-1]["date"] == TODAY
    assert set(d["tasks"]) == {"total", "enabled", "last_run"}


def test_platform_catalog(client):
    plats = client.get("/api/dashboard/platforms").json()
    keys = {p["key"]: p for p in plats}
    assert len(plats) >= 30
    assert keys["doubao"]["verified"] is True and keys["doubao"]["name"] == "豆包"
    assert keys["kimi"]["verified"] is False
    assert all({"key", "name", "verified", "channel", "note"} <= set(p) for p in plats)


def test_account_crud(client):
    a = make_account(client)
    assert a["has_credential"] is True and a["today_result"] is None and a["streak_days"] == 0
    # 刚建的账号还没有流水 / 快照 / 签到记录 → 余额是「未知」（None），不是 0。
    # 旧断言锁定的是「没有数据就写 0」的占位口径（2026-12-28 全库审计 D1）。
    assert a["points_after"] is None and a["platform_name"] == "豆包"

    got = client.get(f"/api/accounts/{a['id']}").json()
    assert got["alias"] == "测试号" and got["verified"] is True

    upd = client.put(f"/api/accounts/{a['id']}", json={"alias": "改名后", "status": "disabled"})
    assert upd.status_code == 200 and upd.json()["alias"] == "改名后" and upd.json()["status"] == "disabled"

    assert len([x for x in client.get("/api/accounts").json() if x["id"] == a["id"]]) == 1
    assert client.delete(f"/api/accounts/{a['id']}").json()["ok"] is True
    assert client.get(f"/api/accounts/{a['id']}").status_code == 404
    assert client.delete(f"/api/accounts/{a['id']}").status_code == 404
    # 凭据不明文回传
    assert "credential" not in {k for k in got if k != "has_credential"}


def test_account_with_history_can_be_deleted(client):
    """签过到的账号带着余额快照和流水，照样要能删（回归：快照表的外键曾让删除报 500）。

    F61 起删除是软删除（进回收站、保留关联记录），彻底删除走回收站 purge——
    两条路径都不能被外键卡住。"""
    a = make_account(client)
    db.insert("balance_snapshots", {"account_id": a["id"], "day": TODAY, "balance": 100, "source": "checkin",
                                    "ts": db.now()})
    db.insert("point_ledgers", {"account_id": a["id"], "ts": db.now(), "change": 12, "balance_after": 112,
                                "reason": "signin"})

    assert client.delete(f"/api/accounts/{a['id']}").json()["ok"] is True
    # 软删除：回收站里能查到，关联记录还在（可恢复）
    assert [x["id"] for x in client.get("/api/accounts/trash").json()] == [a["id"]]
    assert client.post(f"/api/accounts/trash/{a['id']}/purge", json={}).json()["ok"] is True
    for table in ("balance_snapshots", "point_ledgers", "checkin_records", "point_expiries", "action_records"):
        assert db.scalar(f"SELECT COUNT(*) FROM {table} WHERE account_id = ?", (a["id"],)) == 0


def test_account_delete_covers_every_account_foreign_key(client):
    """按真实表结构守住：新加一张带 account_id 外键的表、删账号却忘了清它时，这里先红，而不是线上 500。"""
    from app.api.accounts import ACCOUNT_ROW_TABLES

    tables = {row["name"] for row in db.all("SELECT name FROM sqlite_master WHERE type = 'table'")}
    referencing = {name for name in tables
                   if any(fk["table"] == "accounts" for fk in db.all(f"PRAGMA foreign_key_list({name})"))}
    # 老库升级上来的表可能没建外键（如 point_expiries），所以是包含关系；反过来清单里的表都必须真实存在
    assert referencing <= set(ACCOUNT_ROW_TABLES)
    assert set(ACCOUNT_ROW_TABLES) <= tables


def test_account_validation(client):
    assert client.post("/api/accounts", json={}).status_code == 422
    assert client.post("/api/accounts", json={"alias": "缺平台"}).status_code == 422


def test_checkin_run_idempotent_and_ledger(client):
    a = make_account(client)
    b = make_account(client, alias="二号", cred='{"points": 50, "signin_points": 5}')
    r = client.post("/api/checkins/run").json()
    assert r["ok"] is True and "成功2/2" in r["message"]
    by_id = {x["account_id"]: x for x in r["data"]}
    assert by_id[a["id"]]["result"] == "ok" and by_id[a["id"]]["points_before"] == 100
    assert by_id[a["id"]]["points_after"] == 112 and by_id[a["id"]]["gained_points"] == 12
    assert by_id[b["id"]]["points_after"] == 55

    again = client.post("/api/checkins/run").json()
    assert all(x["result"] == "already" for x in again["data"])

    ledger = client.get("/api/credits/ledger").json()
    assert sorted(x["change"] for x in ledger) == [5, 12]
    assert {x["reason"] for x in ledger} == {"signin"}
    assert {x["ref_id"] for x in ledger} == {f"signin:{a['id']}:{TODAY}", f"signin:{b['id']}:{TODAY}"}

    recs = client.get("/api/checkins", params={"account_id": a["id"]}).json()
    assert len(recs) == 1 and recs[0]["checkin_date"] == TODAY and recs[0]["result"] == "ok"
    assert len(client.get("/api/checkins").json()) == 2

    # 单账号签到只处理指定账号
    c3 = make_account(client, alias="三号", cred='{"points": 10, "signin_points": 1}')
    only = client.post("/api/checkins/run", params={"account_id": c3["id"]}).json()
    assert len(only["data"]) == 1 and only["data"][0]["points_after"] == 11

    dash = client.get("/api/dashboard").json()
    assert dash["today"]["success"] == 3 and dash["today"]["gained_points"] == 18


def test_account_summary_after_checkin(client):
    a = make_account(client)
    client.post("/api/checkins/run")
    got = client.get(f"/api/accounts/{a['id']}").json()
    assert got["today_result"] == "ok" and got["today_gained"] == 12
    assert got["points_before"] == 100 and got["points_after"] == 112
    assert got["total_days"] == 1 and got["streak_days"] == 1
    assert got["success_list"][0]["gained"] == 12 and got["fail_list"] == []
    assert got["last_checkin_at"]


def test_expired_session_marks_account(client):
    a = make_account(client, cred='{"points": 100, "no_session": true}')
    r = client.post("/api/checkins/run").json()
    assert r["data"][0]["result"] == "no_session"
    got = client.get(f"/api/accounts/{a['id']}").json()
    assert got["status"] == "expired" and got["today_result"] == "no_session"
    assert got["fail_list"][0]["result"] == "no_session"


def test_expire_scan_levels_and_dedup(client):
    make_account(client, alias="紧急", cred='{"points": 100, "signin_points": 3, "expire_in_days": 2, "expire_points": 30}')
    make_account(client, alias="预警", platform="zhipu",
                 cred='{"points": 100, "signin_points": 3, "expire_in_days": 5, "expire_points": 40}')
    # trae 已实装真实签到：演示凭据必须显式写 "mock": true 才会走 MockAdapter
    make_account(client, alias="尚早", platform="trae",
                 cred='{"mock": true, "points": 100, "signin_points": 3, "expire_in_days": 20, "expire_points": 50}')
    client.post("/api/checkins/run")

    exp = client.get("/api/credits/expiries").json()
    # 面板分级：≤7 天红、≤30 天橙；通知分级另算（≤3 天紧急、≤7 天预警）
    assert [(x["alias"], x["level"], x["days_left"]) for x in exp] == [
        ("紧急", "red", 2), ("预警", "red", 5), ("尚早", "orange", 20)]

    checkins_api._expire_last = 0.0
    r = client.post("/api/credits/expire-check", params={"notify": False}).json()
    assert [x["alias"] for x in r["data"]["critical"]] == ["紧急"]
    assert [x["alias"] for x in r["data"]["warn"]] == ["预警"]
    assert r["data"]["email"] is None and r["data"]["feishu"] is None

    checkins_api._expire_last = 0.0
    again = client.post("/api/credits/expire-check", params={"notify": False}).json()
    assert again["data"]["critical"] == [] and again["data"]["warn"] == []

    dash = client.get("/api/dashboard").json()
    assert dash["expiring"]["count"] == 3 and dash["expiring"]["points_7d"] == 70
    assert [x["alias"] for x in dash["expiring"]["items"]] == ["紧急", "预警", "尚早"]

    # 已提醒过的不再重复发；新出现的一笔在 notify=true 时会走通知（未配置 SMTP/飞书 → 记为 skipped）
    checkins_api._expire_last = 0.0
    again_notify = client.post("/api/credits/expire-check", params={"notify": True}).json()
    assert again_notify["data"]["email"] is None and again_notify["data"]["feishu"] is None

    make_account(client, alias="新增", platform="minimax",
                 cred='{"points": 100, "signin_points": 3, "expire_in_days": 3, "expire_points": 60}')
    client.post("/api/checkins/run", params={"account_id": _id(client, "新增")})
    checkins_api._expire_last = 0.0
    with_notify = client.post("/api/credits/expire-check", params={"notify": True}).json()
    assert [x["alias"] for x in with_notify["data"]["critical"]] == ["新增"]
    assert with_notify["data"]["email"]["status"] == "skipped"
    assert with_notify["data"]["feishu"]["status"] == "skipped"


def test_expire_check_is_throttled_for_60_seconds_and_audited(client, monkeypatch):
    from app.services import checkin_service as cs
    calls = []
    real = cs.check_expiries
    monkeypatch.setattr(cs, "check_expiries", lambda **kw: calls.append(kw) or real(**kw))
    checkins_api._expire_last = 0.0
    first = client.post("/api/credits/expire-check", params={"notify": False})
    assert first.status_code == 200
    second = client.post("/api/credits/expire-check", params={"notify": False})
    assert second.status_code == 429 and "60" in second.json()["detail"]
    assert len(calls) == 1
    rows = db.all("SELECT action, detail FROM audit_logs WHERE action = ?", ("credits.expire_check",))
    assert rows and "notify=False" in rows[-1]["detail"]


def test_tasks_create_run_logs(client):
    make_account(client)
    t = client.post("/api/tasks", json={"name": "测试任务", "cron": "0 9 * * *", "enabled": True,
                                        "adapter_actions": [{"platform": "doubao", "action": "checkin"}]}).json()
    assert t["id"] > 0 and t["enabled"] is True and t["next_run"] is not None

    listed = client.get("/api/tasks").json()
    assert listed[0]["name"] == "测试任务" and listed[0]["cron"] == "0 9 * * *"

    r = client.post(f"/api/tasks/{t['id']}/run").json()
    assert r["ok"] is True and r["data"]["status"] == "success" and r["data"]["ok"] == 1
    runs = client.get(f"/api/tasks/{t['id']}/runs").json()
    assert len(runs) == 1 and "开始任务" in runs[0]["log"] and runs[0]["status"] == "success"

    upd = client.put(f"/api/tasks/{t['id']}", json={"enabled": False}).json()
    assert upd["enabled"] is False
    jobs = lambda: [j["id"] for j in client.get("/api/tasks/jobs/now").json()["jobs"]]  # noqa: E731
    # 任务的作业没了，只剩内置作业：P15 每日自动备份、日报、F16 凭据巡视、每日凭据到期前瞻、
    # 每日备份还原演练（backup_drill，03:45，见 test_backup_drill_daily）与凭据健康周报存档
    # （cred_weekly，每周一 09:00，见 test_cred_weekly_job）
    assert jobs() == ["auto_backup", "backup_drill", "cred_patrol", "cred_weekly", "credential_watch",
                      "daily_digest", "report"]
    client.put(f"/api/tasks/{t['id']}", json={"enabled": True})
    assert jobs() == ["auto_backup", "backup_drill", "cred_patrol", "cred_weekly", "credential_watch",
                      "daily_digest", "report", f"task_{t['id']}"]

    assert client.delete(f"/api/tasks/{t['id']}").json()["ok"] is True
    assert client.post("/api/tasks/999999/run").status_code == 404
    assert client.get("/api/tasks").json() == []


def test_lottery_flow(client):
    a = make_account(client)
    client.post("/api/checkins/run")  # 余额 112
    l = client.post("/api/lottery", json={"platform": "doubao", "name": "测试抽奖", "cost_points": 10,
                                          "prizes": [{"name": "+5 积分", "weight": 100}]}).json()
    assert l["cost_points"] == 10 and l["enabled"] is True and l["prizes"][0]["weight"] == 100

    r = client.post(f"/api/lottery/{l['id']}/draw", params={"account_id": a["id"]}).json()
    assert r["ok"] is True and r["data"]["prize"] == "+5 积分"
    assert r["data"]["points_before"] == 112 and r["data"]["points_after"] == 107

    recs = client.get(f"/api/lottery/{l['id']}/records").json()
    assert len(recs) == 1 and recs[0]["cost_points"] == 10 and recs[0]["won_points"] == 5
    ledger = sorted((x["reason"], x["change"]) for x in client.get("/api/credits/ledger").json())
    assert ledger == [("lottery", -5), ("signin", 12)]
    # 账号当前积分跟随最新流水余额，而不是停留在签到时的数值
    assert client.get(f"/api/accounts/{a['id']}").json()["points_after"] == 107

    assert client.post(f"/api/lottery/{l['id']}/draw", params={"account_id": 999}).status_code == 404
    other = client.post("/api/accounts", json={"platform": "trae", "alias": "别的平台",
                                                "credential_ref": json.dumps({"mock": True})}).json()
    mismatch = client.post(f"/api/lottery/{l['id']}/draw", params={"account_id": other["id"]})
    assert mismatch.status_code == 422 and "平台不一致" in mismatch.json()["detail"]
    assert len(client.get(f"/api/lottery/{l['id']}/records").json()) == 1
    # enabled 只认布尔：字符串 "false" 不能静默当成开（同 gateway_enabled 的口径）
    assert client.post("/api/lottery", json={"platform": "doubao", "name": "坏 enabled",
                                             "enabled": "false"}).status_code == 422
    off = client.post("/api/lottery", json={"platform": "doubao", "name": "停用的抽奖", "enabled": False}).json()
    assert off["enabled"] is False
    assert client.delete(f"/api/lottery/{l['id']}").json()["ok"] is True
    left = client.get("/api/lottery").json()
    assert all(x["id"] != l["id"] for x in left) and any(x["name"] == "停用的抽奖" for x in left)


def test_notify_endpoints(client):
    cfg = client.get("/api/notify/config").json()
    assert cfg["smtp_configured"] is False and cfg["feishu_configured"] is False
    assert cfg["expire_warn_days"] == 7 and cfg["expire_critical_days"] == 3

    mail = client.post("/api/notify/test-email").json()
    assert mail["ok"] is False and mail["data"]["status"] == "skipped"
    fs = client.post("/api/notify/test-feishu").json()
    assert fs["ok"] is False and fs["data"]["status"] == "skipped"

    notes = client.get("/api/notify").json()
    assert [n["channel"] for n in notes] == ["feishu", "email"]
    assert all(n["status"] == "skipped" for n in notes)
    assert {"id", "channel", "level", "title", "status", "error", "sent_at"} <= set(notes[0])
