"""F95 补：任务执行日志、动作记录、签到记录、通知（落库 + 外发）、网关请求日志在落库 / 外发前脱敏。

运行日志早就脱敏了，但适配器回的错误文字还有别的出口：断网时 httpx 的异常里带着完整请求地址（查询串里就有
access_token），这句话会原样进任务执行日志、签到 / 动作记录、通知记录并经通知渠道发到外部。这里让回放器在
请求时抛出带令牌的网络异常，核对每个出口都只剩 ***，普通文字（中文、HTTP 状态码、账号别名）原样保留。
平台响应一律本地回放（helpers.Fake 挂在 httpx.MockTransport 上），不联网。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import Fake, demo, jwt

from app import db, security
from app.db import init_db, reset_data
from app.gateway import usage
from app.services import checkin_service as cs
from app.services import channel_service, runner
from app.services import notifier, runlog
from app.services import settings as st
from app.services import task_service as ts
from app.adapters.factory import get_adapter

STATUS = ("POST", "/trae/api/v2/ug/checkin_credits/status")
ENTITLE = ("POST", "/trae/api/v2/pay/user_current_entitlement_list")
TRA = {"token": "t1", "device_id": "1234567890123456"}
# 一眼像密钥的假值：32 位以上带数字的 base64 串、JWT、查询串里的 access_token
OPAQUE = "ZmFrZVNlY3JldFRva2VuVmFsdWUxMjM0NTY3ODk"
TOKEN = jwt(sub="u1", uid=42)
SECRET_URL = f"https://api.trae.cn/v1/ug/checkin_credits/status?access_token={OPAQUE}"
LEAK = f"连接失败，地址 {SECRET_URL}，Authorization: Bearer {OPAQUE}，{TOKEN}"
SECRETS = (OPAQUE, TOKEN, "Bearer")


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


def route_all(monkeypatch, fake):
    """编排、凭据服务、runner 里构造出来的每个适配器都走回放器（同 test_tasks）。"""
    factory = lambda platform, credential, dry_run: get_adapter(platform, credential, dry_run, transport=fake)  # noqa: E731
    monkeypatch.setattr(channel_service, "get_adapter", factory)


def add(platform, cred, alias=None):
    return db.insert("accounts", {
        "platform": platform, "alias": alias or f"{platform}-号", "status": "active",
        "credential_ref": security.encrypt(json.dumps(demo(cred))), "created_at": db.now()})


def task_row(actions):
    return db.insert("tasks", {"name": "测试任务", "cron": "0 8 * * *", "enabled": 1,
                               "adapter_actions": json.dumps(actions), "created_at": db.now()})


def last_run(task_id):
    return db.one("SELECT * FROM task_runs WHERE task_id = ? ORDER BY id DESC", (task_id,))


def offline(*routes):
    """回放器：这些路由一律断网，异常文字里带着令牌（httpx 的连接异常就是这么带完整地址的）。"""
    down = (0, httpx.ConnectError(LEAK))
    return Fake({route: [down] for route in routes})


def assert_clean(text):
    text = text or ""
    leaked = [name for name, value in (("opaque", OPAQUE), ("jwt", TOKEN)) if value in text]
    assert not leaked, f"出口里还有没脱敏的 {leaked}: {text[:200]}"
    return text


# ------------------------------------------------------------------ 整包脱敏
def test_redact_deep_walks_structures_and_keeps_keys_and_scalars():
    source = {"message": f"网络不可达（{LEAK}）", "failed": [f"HTTP 401 {SECRET_URL}"], "succeeded": [],
              "nested": {"notes": (f"Bearer {OPAQUE}", 3, None, True)}, "retry_after": 90, "count": 2, "ok": False}
    out = runlog.redact_deep(source)
    assert_clean(json.dumps(out, ensure_ascii=False))
    assert "***" in out["message"] and "***" in out["failed"][0] and out["nested"]["notes"][0] == "Bearer ***"
    assert list(out) == list(source) and out["nested"].keys() == {"notes"}
    assert out["retry_after"] == 90 and out["count"] == 2 and out["ok"] is False and out["succeeded"] == []
    assert isinstance(out["nested"]["notes"], list)
    # 已经脱敏过的再过一遍不会变；普通文字不动；非字符串原样返回
    assert runlog.redact_deep(out) == out
    plain = "签到成功，+10 积分；已连续 5 天，账号 #42（HTTP 503，0 8 * * *，截止 22:00）"
    assert runlog.redact_deep({"a": [plain]}) == {"a": [plain]}
    assert runlog.redact_deep(7) == 7 and runlog.redact_deep(None) is None


# ------------------------------------------------------------------ 签到：执行日志 + 签到记录 + 返回值
def test_checkin_network_error_is_redacted_in_task_log_record_and_result(monkeypatch):
    route_all(monkeypatch, offline(STATUS, ENTITLE))
    account_id = add("trae", TRA)
    task_id = task_row([{"action": "checkin", "platform": "trae"}])

    ts.run_task(task_id)

    log = assert_clean(last_run(task_id)["log"])
    assert "网络不可达，稍后自动重试（ConnectError:" in log and "[WAIT] trae-号/trae 签到: " in log
    row = db.one("SELECT * FROM checkin_records WHERE account_id = ?", (account_id,))
    detail = json.loads(assert_clean(row["detail_json"]))
    assert "***" in detail["message"] and detail["failed"] == []      # 冷却不算失败，message 同样是脱敏后的那句
    # 记录不是终态，再跑一次会真的再发请求：返回给面板 / 批量签到弹窗的 message 也是脱敏后的
    out = assert_clean(cs.run_checkin(account_id)["message"])
    assert "网络不可达" in out and "***" in out


# ------------------------------------------------------------------ 动作记录（刷新余额）
def test_action_record_detail_is_redacted(monkeypatch):
    route_all(monkeypatch, offline(STATUS, ENTITLE))
    account_id = add("trae", TRA)
    task_id = task_row([{"action": "balance_sync", "platform": "trae"}])

    ts.run_task(task_id)

    assert_clean(last_run(task_id)["log"])
    row = db.one("SELECT * FROM action_records WHERE account_id = ? AND action = 'balance_sync'", (account_id,))
    detail = json.loads(assert_clean(row["detail_json"]))
    assert row["result"] == "cooldown" and "***" in detail["message"]
    # 补跑时这条没结论的记录会被读回成 unit 再发一次请求：读回来的 message 同样是干净的
    again = runner.run_action(account_id, "balance_sync", only_pending=True)[0]
    assert again["result"] == "cooldown" and "***" in assert_clean(again["message"])


# ------------------------------------------------------------------ 通知：落库 + 外发 + 发送失败
def test_notification_payload_and_outbound_body_are_redacted(monkeypatch):
    st.update({"webhook_url": "https://hooks.example.com/aic"})
    fake = Fake({("POST", "/aic"): [(200, {"ok": True})]})
    monkeypatch.setattr(notifier, "TRANSPORT", httpx.MockTransport(fake))
    account = {"id": 7, "alias": "一号", "platform": "trae"}

    # 登录失效的告警把平台返回的原因原样拼进正文（「平台返回：…」），这一行经 Webhook 发到外部
    out = notifier.account_event("no_session", account, LEAK)
    assert out["status"] == "sent", out
    body = fake.requests[0][4].decode("utf-8")
    assert_clean(body)
    assert "登录失效：一号" in body and "平台返回：" in body and "***" in body
    rows = db.all("SELECT title, payload, error FROM notifications ORDER BY id")
    assert [r["title"] for r in rows] == ["登录失效：一号"]
    payload = assert_clean(rows[0]["payload"])
    assert payload.startswith("登录失效：一号\n一号（Trae CN）的登录态已经失效") and "平台返回：" in payload
    assert "***" in payload
    assert rows[0]["error"] == ""


def test_failed_send_error_is_redacted_in_record_and_result(monkeypatch):
    st.update({"webhook_url": "https://hooks.example.com/aic"})
    fake = Fake({("POST", "/aic"): [(404, {"message": f"no such hook {SECRET_URL}"})]})
    monkeypatch.setattr(notifier, "TRANSPORT", httpx.MockTransport(fake))
    monkeypatch.setattr(notifier, "RETRY_DELAY", 0)

    result = notifier.channel("webhook").deliver(notifier.message("签到没成功：一号", [f"签到：{LEAK}"]), event="checkin_failed")

    assert result["status"] == "failed" and "***" in assert_clean(result["message"])
    row = db.one("SELECT status, payload, error, retry_at FROM notifications")
    assert row["status"] == "failed" and row["retry_at"] is None       # 404 仍是配置类错误：判定看原始文本，不排重试
    assert "***" in assert_clean(row["error"]) and "***" in assert_clean(row["payload"])


def test_pending_row_written_before_send_is_redacted_too(monkeypatch):
    """emit 先落一条 pending 再发送：没配置渠道时只有这一条记录，它也不能带着令牌。"""
    out = notifier.failed_event({"id": 7, "alias": "一号", "platform": "trae"}, [("签到", f"HTTP 401 {SECRET_URL}")])
    assert out["status"] == "skipped"
    row = db.one("SELECT channel, status, payload, error FROM notifications")
    assert row["channel"] == "none" and row["status"] == "skipped"
    payload = assert_clean(row["payload"])
    # 地址本身留着（排错要看是哪个接口），只有查询串里的令牌值被抹掉
    assert payload == f"签到没成功：一号\n签到：HTTP 401 https://api.trae.cn/v1/ug/checkin_credits/status?access_token=***"


# ------------------------------------------------------------------ 任务收尾：results_json 整包
def _stub_unit(account_id, action, message, detail):
    return [{"account_id": account_id, "alias": "演示号", "platform": "mock", "action": action, "target": "",
             "target_name": "签到", "result": "failed", "code": "stub", "gained_points": 0, "writes": 0,
             "attempts": 1, "retry_after": 0, "checkin_after": "", "message": message, "skipped": False,
             "detail": detail}]


def test_task_results_json_is_redacted(monkeypatch):
    """任务收尾把这次运行的全部结果整包落进 results_json（任务接口与执行日志 CSV 都读它）：
    内存里那份 unit 的 detail（平台明细）和单个账号出错时兜底那条 message（异常原文）落库前都要脱敏。"""
    account_id = add("mock", {"points": 100})
    # 1) 正常返回的 unit：message 已脱敏，detail 里的 notes 还是平台原话
    monkeypatch.setattr(runner, "run_action", lambda account_id, action, opts=None, *, only_pending=False, force=False:
                        _stub_unit(account_id, action, f"失败：{LEAK}", {"notes": [f"上游回了 {SECRET_URL}"], "actionable": False}))
    task_id = task_row([{"action": "checkin", "platform": "mock"}])
    ts.run_task(task_id)
    stored = json.loads(db.one("SELECT results_json FROM task_runs WHERE task_id = ?", (task_id,))["results_json"])
    assert "***" in assert_clean(stored[0]["message"]) and "失败：" in stored[0]["message"]
    assert stored[0]["detail"]["notes"] == ["上游回了 https://api.trae.cn/v1/ug/checkin_credits/status?access_token=***"]
    assert stored[0]["detail"]["actionable"] is False and stored[0]["account_id"] == account_id

    # 2) 单个账号整个动作抛异常：兜底那条 message 是异常原文
    def boom(account_id, action, opts=None, *, only_pending=False, force=False):
        raise RuntimeError(f"适配器炸了：{LEAK}")
    monkeypatch.setattr(runner, "run_action", boom)
    task_id = task_row([{"action": "checkin", "platform": "mock"}])
    ts.run_task(task_id)
    stored = json.loads(db.one("SELECT results_json FROM task_runs WHERE task_id = ?", (task_id,))["results_json"])
    assert stored[0]["code"] == "exception" and "适配器炸了" in assert_clean(stored[0]["message"])
    assert "***" in stored[0]["message"]


# ------------------------------------------------------------------ 网关请求日志
def test_gateway_usage_error_is_redacted():
    usage.record("trae", "trae-model", 1, None, "openai", False, "failed", code="401",
                 error=f"上游拒绝：{LEAK}")
    row = db.one("SELECT error FROM gateway_usage")
    assert "***" in assert_clean(row["error"]) and "上游拒绝" in row["error"]


# ------------------------------------------------------------------ 普通文字不被误伤
def test_ordinary_text_survives_every_exit(monkeypatch):
    account_id = add("mock", {"points": 100, "signin_points": 10}, alias="演示号")
    task_id = task_row([{"action": "checkin", "platform": "mock"}])

    ts.run_task(task_id)

    log = last_run(task_id)["log"]
    assert "[OK] 演示号/mock 签到: 签到成功（+10）" in log
    row = db.one("SELECT detail_json FROM checkin_records WHERE account_id = ?", (account_id,))
    assert json.loads(row["detail_json"])["message"] == "签到成功"
    notifier.emit("checkin_failed", notifier.message("签到没成功：演示号", ["签到：状态查询未成功（HTTP 503），5 分钟后可再试"]))
    assert db.one("SELECT payload FROM notifications")["payload"] == "签到没成功：演示号\n签到：状态查询未成功（HTTP 503），5 分钟后可再试"
    assert "***" not in log
