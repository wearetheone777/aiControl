"""F11 任务模板：内置模板清单，以及从模板建任务（可改范围 / 时间 / 指定账号，校验与手工新建一致）。"""
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import db, security
from app.api import tasks as tasks_api
from app.db import init_db, reset_data
from app.main import app
from app.services import task_templates as templates


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def add_account(platform="trae", alias="模板测试号"):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt('{"mock": true}'), "created_at": db.now()})


def test_templates_are_valid_and_listed(client):
    """每个模板都要能原样通过手工新建的校验，否则面板上点下去就是 422。"""
    listed = client.get("/api/tasks/templates")
    assert listed.status_code == 200
    rows = listed.json()
    assert [row["key"] for row in rows] == [tpl["key"] for tpl in templates.all_templates()]
    for row, tpl in zip(rows, templates.all_templates()):
        assert (row["name"], row["cron"], row["actions"]) == (tpl["name"], tpl["cron"], tpl["actions"])
        assert row["description"]
        assert row["global"] == all(a["action"] in tasks_api.runner.GLOBAL_ACTIONS for a in tpl["actions"])
        tasks_api._validated({"name": row["name"], "cron": row["cron"], "adapter_actions": row["actions"]},
                             partial=False)


def test_create_from_template_uses_defaults(client):
    r = client.post("/api/tasks/templates/morning_checkin", json={})
    assert r.status_code == 200, r.text
    task = r.json()
    assert (task["name"], task["cron"], task["enabled"]) == ("早间签到", "5 8 * * *", True)
    assert task["adapter_actions"] == [{"platform": "all", "action": "checkin"}]
    assert task["options"]["stagger"] == [5, 15, 30, 60]      # 没指定补跑策略，用默认阶梯
    assert task["next_run"]                                   # 调度器已回写下一次运行时间
    assert [t["id"] for t in client.get("/api/tasks").json()] == [task["id"]]


def test_create_with_overrides(client):
    account_id = add_account("workbuddy")
    r = client.post("/api/tasks/templates/morning_checkin",
                    json={"name": "只签 WorkBuddy", "cron": "0 9 * * *", "platform": "workbuddy", "enabled": False})
    assert r.status_code == 200, r.text
    task = r.json()
    assert (task["name"], task["cron"], task["enabled"]) == ("只签 WorkBuddy", "0 9 * * *", False)
    assert task["adapter_actions"] == [{"platform": "workbuddy", "action": "checkin"}]
    assert task["next_run"] is None                            # 停用的任务不排班

    r = client.post("/api/tasks/templates/morning_checkin", json={"account_id": account_id})
    assert r.status_code == 200, r.text
    assert r.json()["adapter_actions"] == [{"platform": "all", "action": "checkin", "account_id": account_id}]


def test_global_template_ignores_scope(client):
    """过期检查对全部账号生效：面板选了范围也不写进任务。"""
    add_account("trae")
    r = client.post("/api/tasks/templates/expire_check", json={"platform": "trae"})
    assert r.status_code == 200, r.text
    assert r.json()["adapter_actions"] == [{"platform": "all", "action": "expire_check"}]


def test_keepalive_template_only_reads_balances(client):
    """保活巡游只带只读的余额回读（没有领取 / 抽奖这类写动作），每 6 小时一次；建好就能跑，同一天再跑不重复记账。"""
    account_id = add_account("trae")
    r = client.post("/api/tasks/templates/keepalive", json={})
    assert r.status_code == 200, r.text
    task = r.json()
    assert (task["name"], task["cron"]) == ("保活巡游", "0 */6 * * *")
    assert task["adapter_actions"] == [{"platform": "all", "action": "balance_sync",
                                        "options": {"expiry": False}}]
    assert all(a["action"] == "balance_sync" for a in task["adapter_actions"])     # 只读：没有任何写动作

    for _ in range(2):
        run = client.post(f"/api/tasks/{task['id']}/run", json={})
        assert run.status_code == 200 and run.json()["ok"] is True, run.text
    days = db.all("SELECT action, result FROM action_records WHERE account_id = ?", (account_id,))
    assert len(days) == 1 and days[0]["action"] == "balance_sync"                 # 一天一条，不随运行次数涨
    assert db.scalar("SELECT COUNT(*) FROM balance_snapshots WHERE account_id = ?", (account_id,)) == 1


def test_community_checkin_template_targets_xiaohuanxiong(client):
    """小浣熊社区打卡模板：只对 xiaohuanxiong 账号发 community_checkin（每天一次）。"""
    r = client.post("/api/tasks/templates/community_checkin", json={})
    assert r.status_code == 200, r.text
    task = r.json()
    assert (task["name"], task["cron"], task["enabled"]) == ("小浣熊社区打卡", "10 8 * * *", True)
    assert task["adapter_actions"] == [{"platform": "xiaohuanxiong", "action": "community_checkin"}]
    assert r.status_code == 200 and client.get("/api/tasks").json()


@pytest.mark.parametrize("key, body, status", [
    ("nope", {}, 404),
    ("morning_checkin", {"cron": "every day"}, 422),
    ("morning_checkin", {"platform": "nosuch"}, 422),
    ("morning_checkin", {"account_id": 999999}, 422),          # 账号不存在
    ("morning_checkin", {"account_id": "1"}, 422),
    ("morning_checkin", {"enabled": "yes"}, 422),
    ("morning_checkin", {"name": 12}, 422),
])
def test_create_rejects_bad_input(client, key, body, status):
    r = client.post(f"/api/tasks/templates/{key}", json=body)
    assert r.status_code == status, r.text
    assert client.get("/api/tasks").json() == []               # 没留下半截任务
