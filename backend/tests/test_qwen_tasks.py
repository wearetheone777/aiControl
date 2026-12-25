"""千问办公任务中心：每日 3 个 × 30 积分、最便宜 flash 档位、只做净赚任务。

接口形状来自 2026-12-23 实机抓包（qwenwork.cn，网页端同源接口 + 桌面端同一枚 Bearer 令牌）；测试全部走本地回放。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import Fake
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.main import app
from app.services import qwen_tasks, runner

CRED = {"token": "qw-token-1", "edition": "cn"}
TASKS = "/api/marketing/v1/campaigns/task-center/tasks"
RULES = "/api/marketing/v1/campaigns/task-center/task-rules"
RULE = RULES + "/6J4TCAQ4I5HSPY4OQSBIWPMHKZ"
SESSION = "/api/chat-sessions"


def task(tid="rw_1", name="把想说的话写得清楚得体", points=30, priority=1, **extra):
    row = {"task_id": tid, "alias": "task-center", "name": name, "description": "说明",
           "prompt": "帮我写一段通知", "task_type": "EXECUTION", "task_status": "ENABLED",
           "priority": priority, "can_execute": True,
           "benefits": [{"benefit_type": "POINTS", "quantity": points, "period_type": "monthly_credits"}]}
    row.update(extra)
    return row


def tasks_body(*rows):
    return {"campaign": {"alias": "task-center"},
            "tasks": list(rows), "viewer_user_id": "u-1", "next_offset": None}


def rules_body(used=0, limit=3):
    return {"items": [{"rule_id": "6J4TCAQ4I5HSPY4OQSBIWPMHKZ", "rule_type": "OFFICE_DAILY_PER_USER"}]}


def rule_body(used=0, limit=3):
    return {"rule_id": "6J4TCAQ4I5HSPY4OQSBIWPMHKZ", "rule_type": "OFFICE_DAILY_PER_USER",
            "params": {"limit": limit}, "progress": {"used": used}}


def modes_body():
    return {"qwork": [
        {"key": "pro", "price_factor": 1, "enable": True, "is_default": False},
        {"key": "flash", "price_factor": 0.1, "enable": True, "is_default": True},
        {"key": "qwen3.8-max-preview", "price_factor": 1.8, "enable": True, "is_default": False},
    ]}


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


def add_account(platform="qwenwork", cred=None, alias="千问办公测试号"):
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": "active",
        "credential_ref": security.encrypt(json.dumps(cred or CRED)), "created_at": db.now()})


def use_fake(monkeypatch, fake):
    """把 run_account 里的 HTTP 适配器换成回放器。"""
    def build(a, dry_run=False, transport=None):
        return get_adapter("qwenwork", credential=security.decrypt(a["credential_ref"]),
                           dry_run=dry_run, transport=fake)
    monkeypatch.setattr(qwen_tasks.channel_service, "http_adapter", build)
    monkeypatch.setattr(qwen_tasks, "_sleep", lambda s: None)


def happy_routes(used=0, limit=3, rows=None, completed_on_first=True):
    """一次标准的任务执行回放：任务列表 → 规则 → 库存 → 建会话 → 会话/事件 → 账单 → 完成 → 余额。"""
    rows = rows or [task()]
    done_rows = [dict(r, status="COMPLETED", completion_rewards={"points": 30}) for r in rows]
    routes = {
        ("GET", TASKS): [(200, tasks_body(*rows)), (200, tasks_body(*done_rows))],
        ("GET", RULES): [(200, rules_body(used, limit))],
        ("GET", RULE): [(200, rule_body(used, limit))],
        ("POST", TASKS + "/rw_1/pending"): [(200, {"sold_out": False})],
        ("POST", SESSION): [(200, {"id": "sess-1", "initial_prompt_id": "p-1", "first_turn_id": "turn-1"})],
        ("GET", SESSION + "/sess-1"): [(200, {"id": "sess-1", "session_status": "idle",
                                             "extra_data": {"prompts": [{"meta": {"turnId": "turn-1"}}]}})],
        ("GET", SESSION + "/sess-1/events"): [(200, {"items": [
            {"type": "method", "method": "session/prompt"},
            {"type": "result", "method": "prompt_response"}]})],
        ("GET", "/user/billings/sessions/sess-1/turns/turn-1/details"): [
            (200, {"code": "ok", "data": {"transaction_amount": -0.42}})],
        ("GET", "/user/v2/quota"): [(200, {"code": "ok", "data": {"remaining": 316.32}})],
    }
    return routes


# ------------------------------------------------------------------ 纯函数
def test_select_tasks_only_net_positive_and_platform():
    rows = [
        task("rw_a", "积分任务", points=30, priority=2),
        task("rw_b", "抽奖券任务", points=0, priority=1,
             benefits=[{"benefit_type": "LOTTERY_CHANCE", "quantity": 1}]),
        task("rw_c", "桌面专属", points=30, priority=0, extra={"allowed_platforms": ["desktop"]}),
        task("rw_d", "已完成", points=30, priority=0, status="COMPLETED", can_execute=False),
        task("rw_e", "带技能", points=30, priority=1, prompt="用@[skill:news#1]整理"),
    ]
    picked = qwen_tasks.select_tasks(rows, 10, min_reward=1)
    assert [t["task_id"] for t in picked] == ["rw_a", "rw_e"]      # 无特殊工具优先；抽奖券/桌面/已完成都排除
    assert [t["task_id"] for t in qwen_tasks.select_tasks(rows, 1)] == ["rw_a"]
    assert qwen_tasks.select_tasks(rows, 10, min_reward=50) == []


def test_select_tasks_prefers_cheapest_text_task():
    rows = [
        task("rw_img", "制作或修改一张专属图片", prompt="请用标准档模型出 1 张图", priority=1),
        task("rw_doc", "把杂乱信息整理成实用表格", prompt="生成实用的 Excel", priority=2),
        task("rw_plain", "把想说的话写得清楚得体", prompt="帮我写一段通知", priority=30),
    ]
    picked = qwen_tasks.select_tasks(rows, 1)
    assert [t["task_id"] for t in picked] == ["rw_plain"]      # 纯文本最省积分，优先做
    assert [t["task_id"] for t in qwen_tasks.select_tasks(rows, 3)] == ["rw_plain", "rw_doc", "rw_img"]


def test_task_points_and_prompt():
    assert qwen_tasks.task_points(task(points=30)) == 30
    assert qwen_tasks.task_points({"completion_rewards": {"points": 15}}) == 15
    assert qwen_tasks.task_points({"benefits": [{"benefit_type": "LOTTERY_CHANCE", "quantity": 1}]}) == 0
    prompt = qwen_tasks.build_prompt({"prompt": "帮我写一段通知"})
    assert prompt.startswith("帮我写一段通知") and "不要向我提问" in prompt


def test_pick_mode_chooses_cheapest():
    fake = Fake({("GET", "/api/chat-modes"): [(200, modes_body())]})
    adapter = get_adapter("qwenwork", credential=json.dumps(CRED), transport=fake)
    adapter.prepare()
    assert qwen_tasks.pick_mode(adapter) == "flash"
    assert qwen_tasks.pick_mode(adapter, "pro") == "pro"
    fake2 = Fake({("GET", "/api/chat-modes"): [(200, {"qwork": []})]})
    a2 = get_adapter("qwenwork", credential=json.dumps(CRED), transport=fake2)
    a2.prepare()
    assert qwen_tasks.pick_mode(a2) == "flash"


# ------------------------------------------------------------------ 适配器接口
def test_adapter_task_center_uses_web_host_and_bearer():
    fake = Fake({("GET", TASKS): [(200, tasks_body(task()))]})
    adapter = get_adapter("qwenwork", credential=json.dumps(CRED), transport=fake)
    adapter.prepare()
    reply = adapter.task_center_tasks()
    assert reply.ok
    method, host, path, headers, _body, query = fake.requests[0]
    assert (method, host, path) == ("GET", "qwenwork.cn", TASKS)
    assert headers["authorization"] == "Bearer qw-token-1"
    assert "task-center-presentation" in query and "include_reward_claims" in query


# ------------------------------------------------------------------ 完整执行
def test_run_account_runs_one_task_with_flash_and_records_points(monkeypatch):
    account_id = add_account()
    fake = Fake(happy_routes())
    use_fake(monkeypatch, fake)
    units = qwen_tasks.run_account(account_id, {})
    assert len(units) == 1 and units[0]["result"] == "ok" and units[0]["gained_points"] == 30
    assert units[0]["target"] == "rw_1"
    # 建会话用的是最便宜的 flash 档位，并带 task_id 与 initial_prompt
    post = [req for req in fake.requests if req[0] == "POST" and req[2] == SESSION]
    assert len(post) == 1
    body = json.loads(post[0][4].decode("utf-8"))
    assert body["mode"] == "flash" and body["task_id"] == "rw_1"
    assert body["agent_id"] == "a" * 0 or body["agent_id"].startswith("7270e986")
    assert body["initial_prompt"]["text"].startswith("帮我写一段通知")
    # 库存检查带 X-Marketing-CSRF
    pending = [req for req in fake.requests if req[2].endswith("/pending")][0]
    assert pending[3]["x-marketing-csrf"] == "1"
    row = db.one("SELECT * FROM qwen_task_records WHERE account_id = ?", (account_id,))
    assert (row["status"], row["task_name"], row["model"]) == ("done", "把想说的话写得清楚得体", "flash")
    assert row["reward_points"] == 30 and row["consumed_points"] == 0.42
    assert row["net_points"] == pytest.approx(29.58) and row["session_id"] == "sess-1" and row["turn_id"] == "turn-1"
    ledger = db.one("SELECT * FROM point_ledgers WHERE account_id = ? AND reason = 'task'", (account_id,))
    assert ledger["change"] == pytest.approx(29.58) and ledger["balance_after"] == pytest.approx(316.32)


def test_run_account_stops_when_daily_limit_used(monkeypatch):
    account_id = add_account()
    fake = Fake({("GET", TASKS): [(200, tasks_body(task()))],
                 ("GET", RULES): [(200, rules_body(used=3))],
                 ("GET", RULE): [(200, rule_body(used=3))]})
    use_fake(monkeypatch, fake)
    units = qwen_tasks.run_account(account_id, {})
    assert units[0]["result"] == "already" and "3/3" in units[0]["message"]
    assert not [req for req in fake.requests if req[2] == SESSION]


def test_run_account_respects_remaining_quota_and_max_tasks(monkeypatch):
    account_id = add_account()
    rows = [task(f"rw_{i}", f"任务{i}", points=30, priority=i) for i in range(1, 5)]
    routes = happy_routes(used=2, limit=3, rows=rows, completed_on_first=False)
    for i in range(1, 5):
        routes[("POST", TASKS + f"/rw_{i}/pending")] = [(200, {"sold_out": False})]
    routes[("POST", SESSION)] = [(200, {"id": "sess-1", "first_turn_id": "turn-1"})]
    fake = Fake(routes)
    use_fake(monkeypatch, fake)
    units = qwen_tasks.run_account(account_id, {"max_tasks": 5})
    sessions = [req for req in fake.requests if req[0] == "POST" and req[2] == SESSION]
    assert len(sessions) == 1 and units[0]["target"] == "rw_1"      # used=2 → 只剩 1 个额度


def test_run_account_skips_out_of_stock_task(monkeypatch):
    account_id = add_account()
    rows = [task("rw_1", "任务1"), task("rw_2", "任务2", priority=2)]
    routes = happy_routes(rows=rows)
    routes[("POST", TASKS + "/rw_1/pending")] = [(200, {"sold_out": True})]
    routes[("POST", TASKS + "/rw_2/pending")] = [(200, {"sold_out": False})]
    routes[("POST", SESSION)] = [(200, {"id": "sess-1", "first_turn_id": "turn-1"})]
    routes[("GET", TASKS)] = [(200, tasks_body(*rows)),
                              (200, tasks_body(*[dict(r, status="COMPLETED", completion_rewards={"points": 30})
                                                 for r in rows]))]
    fake = Fake(routes)
    use_fake(monkeypatch, fake)
    units = qwen_tasks.run_account(account_id, {})
    by_target = {u["target"]: u for u in units}
    assert by_target["rw_1"]["result"] == "inactive"
    assert by_target["rw_2"]["result"] == "ok"
    skipped = db.one("SELECT * FROM qwen_task_records WHERE task_id = 'rw_1'", ())
    assert skipped["status"] == "skipped"


def test_run_account_401_marks_no_session(monkeypatch):
    account_id = add_account()
    fake = Fake({("GET", TASKS): [(401, {"errorCode": "INVALID_TOKEN"})]})
    use_fake(monkeypatch, fake)
    units = qwen_tasks.run_account(account_id, {})
    assert units[0]["result"] == "no_session" and units[0]["code"] == "401"


def test_run_account_intl_is_unsupported(monkeypatch):
    account_id = add_account(cred={"token": "x", "edition": "intl"})
    fake = Fake({})
    use_fake(monkeypatch, fake)
    units = qwen_tasks.run_account(account_id, {})
    assert units[0]["result"] == "unsupported" and units[0]["code"] == "intl"
    assert fake.requests == []


def test_run_account_does_not_start_again_when_session_pending(monkeypatch):
    account_id = add_account()
    qwen_tasks.save_record(account_id, config.today().isoformat(), "rw_1", task_name="把想说的话写得清楚得体",
                           status="pending", model="flash", session_id="sess-old", message="待确认")
    fake = Fake({("GET", TASKS): [(200, tasks_body(task()))],
                 ("GET", RULES): [(200, rules_body())], ("GET", RULE): [(200, rule_body())]})
    use_fake(monkeypatch, fake)
    units = qwen_tasks.run_account(account_id, {})
    assert units[0]["result"] == "failed" and units[0]["code"] == "pending_confirm"
    assert not [req for req in fake.requests if req[2] == SESSION]


def test_run_account_reconciles_completed_task_to_done(monkeypatch):
    account_id = add_account()
    qwen_tasks.save_record(account_id, config.today().isoformat(), "rw_1", task_name="任务",
                           status="pending", model="flash", session_id="sess-old", reward_points=30,
                           consumed_points=0.3, message="待确认")
    done = task(status="COMPLETED", completion_rewards={"points": 30})
    fake = Fake({("GET", TASKS): [(200, tasks_body(done))], ("GET", RULES): [(200, rules_body(used=1))],
                 ("GET", RULE): [(200, rule_body(used=1))]})
    use_fake(monkeypatch, fake)
    qwen_tasks.run_account(account_id, {"max_tasks": 0} if False else {})
    row = db.one("SELECT * FROM qwen_task_records WHERE account_id = ?", (account_id,))
    assert row["status"] == "done" and row["reward_points"] == 30 and row["net_points"] == pytest.approx(29.7)


# ------------------------------------------------------------------ 执行器 + API
def test_runner_catalog_and_action_options():
    catalog = {a["key"]: a for a in runner.catalog()["actions"]}
    assert catalog["qwen_tasks"]["name"] == "千问任务中心" and catalog["qwen_tasks"]["platforms"] is None
    runner.check_action_options("qwen_tasks", {"max_tasks": 2, "min_reward": 30, "mode": "flash"})
    for bad in ({"max_tasks": 0}, {"max_tasks": True}, {"min_reward": -1}, {"mode": ""}, {"nope": 1}):
        with pytest.raises(ValueError):
            runner.check_action_options("qwen_tasks", bad)


def test_runner_run_action_calls_service(monkeypatch):
    account_id = add_account()
    seen = {}

    def fake_run(aid, opts):
        seen["opts"] = opts
        return [{"target": "rw_1", "target_name": "任务", "result": "ok", "gained_points": 30,
                 "message": "完成", "code": "", "detail": {"model": "flash", "consumed_points": 0.4}}]
    monkeypatch.setattr(qwen_tasks, "run_account", fake_run)
    units = runner.run_action(account_id, "qwen_tasks", {"max_tasks": 2})
    assert units[0]["result"] == "ok" and units[0]["gained_points"] == 30 and units[0]["target"] == "rw_1"
    assert seen["opts"] == {"max_tasks": 2}
    row = db.one("SELECT * FROM action_records WHERE account_id = ? AND action = 'qwen_tasks'", (account_id,))
    assert row["result"] == "ok" and row["target"] == "rw_1"


def test_api_overview_groups_by_day_and_sums():
    account_id = add_account()
    today = config.today().isoformat()
    qwen_tasks.save_record(account_id, today, "rw_1", task_name="任务一", status="done", reward_points=30,
                           consumed_points=0.42, net_points=29.58, model="flash", session_id="s1",
                           finished_at=db.now(), message="完成")
    qwen_tasks.save_record(account_id, today, "rw_2", task_name="任务二", status="failed", reward_points=30,
                           consumed_points=0.0, net_points=30.0, model="flash", message="失败")
    with TestClient(app) as client:
        r = client.get("/api/qwenwork/task-center?days=7")
        assert r.status_code == 200
        data = r.json()
        assert data["today"] == today and data["days"] == 7
        # 口径与三平台统一：获得积分只算已完成任务（失败任务的 30 只是名义值，没到账）
        assert data["summary"]["today"]["done"] == 1 and data["summary"]["today"]["reward"] == 30
        assert data["summary"]["today"]["consumed"] == pytest.approx(0.42)
        assert data["summary"]["today"]["net"] == pytest.approx(29.58)
        day = data["groups"][0]
        assert day["date"] == today and len(day["items"]) == 2 and day["done"] == 1
        assert data["accounts"][0]["id"] == account_id
        # 账号筛选
        other = add_account(alias="另一个号")
        r = client.get(f"/api/qwenwork/task-center?days=7&account_id={other}")
        assert r.status_code == 200 and r.json()["groups"] == []
        r = client.get("/api/qwenwork/task-center?days=7&account_id=999999")
        assert r.status_code == 200 and r.json()["records"] == []


def test_api_run_validates_account_id():
    with TestClient(app) as client:
        assert client.post("/api/qwenwork/task-center/run", json={}).status_code == 422
        assert client.post("/api/qwenwork/task-center/run", json={"account_id": "x"}).status_code == 422
        assert client.post("/api/qwenwork/task-center/run",
                           json={"account_id": 1, "max_tasks": 99}).status_code == 422
