"""面板一键补跑（手动重跑）：只写一次、幂等、终态与待完成条件不被无脑重试。

口径（实现见 services/rerun_policy.py + services/rerun_service.py）：

  · 终态失败（凭据被吊销 / 设备被占用 / 平台明确拒绝）、待完成条件（需平台业务条件，
    如「30 日内首次付费」）、已成功的记录一律拒绝重跑，并给出原因；
  · 同一目标在「已发起未结束」窗口内重复调用返回同一结果，不重复执行；
  · 真的重跑一次就把这次尝试落账：签到写进当天记录的 attempts_log（外加一条 rerun_log），
    任务新增一条 kind=rerun 的运行记录；
  · 批量只跑可重跑项，不可重跑的列进 skipped 并写明原因，绝不带进去执行；
  · 目标不存在 / 缺数据 / 参数不合法都不崩，按 404 / 409 / 422 说清楚。

所有平台调用都是本地替身（channel_service.get_adapter / runner 走脚本适配器），不发任何真实请求。
"""
import json
import os
import threading

os.environ.setdefault("AICTRL_SEED", "0")

import pytest
from starlette.testclient import TestClient

from app import db, security
from app.adapters.base import AdapterResult
from app.db import init_db, reset_data
from app.main import app
from app.services import channel_service
from app.services import checkin_service as cs
from app.services import rerun_service
from app.services import settings as st

TODAY = __import__("app.config", fromlist=["config"]).today().isoformat()


class ScriptAdapter:
    """按脚本吐签到结果的适配器替身：结果用完后重复最后一条。"""

    platform_name = "MiniMax"
    channel_key = "http"
    channel = "http"
    capabilities = ("probe", "checkin", "balance")

    def __init__(self, results, balance=1000):
        self.results = list(results)
        self.last = self.results[-1]
        self.balance_value = balance
        self.checkins = 0

    def probe(self):
        return AdapterResult(result="ok", message="登录态正常")

    def balance(self):
        return AdapterResult(result="ok", points_after=self.balance_value,
                             detail={"points": self.balance_value}, message=f"余额 {self.balance_value}")

    def checkin(self):
        self.checkins += 1
        return self.results.pop(0) if self.results else self.last


class GateAdapter(ScriptAdapter):
    """卡在 checkin() 里的适配器：用来验证「已发起未结束」窗口内的重复调用不会重复执行。"""

    def __init__(self, results, entered: threading.Event, release: threading.Event):
        super().__init__(results)
        self.entered = entered
        self.release = release
        self.calls = 0          # 进到 checkin() 就算一次（计数放在门外，卡住期间也数得到）

    def checkin(self):
        self.calls += 1
        self.entered.set()
        self.release.wait(10)
        return super().checkin()


@pytest.fixture(autouse=True)
def single_attempt(monkeypatch):
    """本文件只关心「重跑了几次」：把签到内的退避重试压成一次尝试，计数才干净。

    退避策略本身由 tests/test_checkin_retry.py 覆盖，这里不改它的口径，只是不让它多打请求。
    """
    original = st.get

    def fake_get(key):
        if key == "checkin_retry_attempts":
            return 1
        if key == "checkin_retry_delays":
            return "1"
        return original(key)

    monkeypatch.setattr(st, "get", fake_get)


@pytest.fixture(autouse=True)
def clean_state():
    """每个用例前后清掉进程内的「已发起未结束」窗口，免得上一个用例的 token 影响下一个。"""
    rerun_service.reset_state()
    yield
    rerun_service.reset_state()


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def use(monkeypatch, adapter):
    monkeypatch.setattr(channel_service, "get_adapter",
                        lambda platform, credential=None, dry_run=False: adapter)


def add_account(platform="minimax", alias="补跑测试号"):
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": "active", "created_at": db.now(),
        "credential_ref": security.encrypt(json.dumps({"accessToken": "t"}))})


def seed_record(monkeypatch, result, platform="minimax", alias="补跑测试号"):
    """造一条「今天已经跑过一次、结果是 result」的签到记录，返回 (account_id, record_id)。"""
    adapter = ScriptAdapter([result])
    use(monkeypatch, adapter)
    account_id = add_account(platform, alias)
    cs.run_checkin(account_id)
    rec = db.one("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ?", (account_id, TODAY))
    assert rec is not None and rec["result"] == result.result
    return account_id, rec["id"], adapter


def record(account_id):
    return db.one("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ?", (account_id, TODAY))


def detail_of(account_id):
    return db.loads(record(account_id)["detail_json"], {}) or {}


TRANSIENT = AdapterResult(result="failed", code="server_busy", message="平台忙碌，请稍后再试")
TERMINAL = AdapterResult(result="restricted", code="11140", message="账号已被平台限制（凭据被吊销）")
MANUAL = AdapterResult(result="manual", message="已完成 4/5；未完成：30 日内首次付费")
SUCCESS = AdapterResult(result="ok", gained_points=120, writes=1, message="签到成功 +120")


def post_rerun(client, record_id):
    return client.post(f"/api/checkins/{record_id}/rerun", json={})


# ---------------------------------------------------------------- ① 终态失败被拒且带原因
def test_terminal_failure_is_refused_with_reason(client, monkeypatch):
    account_id, record_id, seed_adapter = seed_record(monkeypatch, TERMINAL)
    after = ScriptAdapter([SUCCESS])
    use(monkeypatch, after)

    r = post_rerun(client, record_id)

    assert r.status_code == 409, r.text
    body = r.json()
    assert body["status"] == "refused" and body["reason_code"] == "terminal"
    assert "终态失败" in body["detail"]
    assert "凭据被吊销" in body["detail"]            # 平台原话要能看见，不能只说「不允许」
    assert after.checkins == 0                        # 一次都没真的发请求
    assert record(account_id)["attempts"] == 1         # 尝试次数没有平白加一


# ---------------------------------------------------------------- ② 待完成条件被拒
def test_pending_condition_is_refused(client, monkeypatch):
    account_id, record_id, _ = seed_record(monkeypatch, MANUAL)
    after = ScriptAdapter([SUCCESS])
    use(monkeypatch, after)

    r = post_rerun(client, record_id)

    assert r.status_code == 409, r.text
    body = r.json()
    assert body["reason_code"] == "manual"
    assert "待完成条件" in body["detail"]
    assert "30 日内首次付费" in body["detail"]
    assert after.checkins == 0


# ---------------------------------------------------------------- ③ 已成功被拒
def test_success_is_refused(client, monkeypatch):
    account_id, record_id, _ = seed_record(monkeypatch, SUCCESS)
    after = ScriptAdapter([SUCCESS])
    use(monkeypatch, after)

    r = post_rerun(client, record_id)

    assert r.status_code == 409, r.text
    body = r.json()
    assert body["reason_code"] == "success"
    assert "已成功" in body["detail"]
    assert after.checkins == 0


# ---------------------------------------------------------------- ④ 重复调用幂等（只执行一次）
def test_repeat_click_in_same_window_runs_once(client, monkeypatch):
    account_id, record_id, seed_adapter = seed_record(monkeypatch, TRANSIENT)
    entered, release = threading.Event(), threading.Event()
    gated = GateAdapter([SUCCESS], entered, release)
    use(monkeypatch, gated)
    first = {}

    def worker():
        first["out"] = post_rerun(client, record_id)

    thread = threading.Thread(target=worker, name="rerun-test", daemon=True)
    thread.start()
    try:
        assert entered.wait(10), "补跑没有进入适配器"
        # 第一次还在跑：第二次点同一个目标只能拿到「正在执行」，不能再发一次请求
        second = post_rerun(client, record_id)
        assert second.status_code == 200, second.text
        second_body = second.json()
        assert second_body["status"] == "deduped" and second_body["deduped"] is True
        token_seen = second_body["token"]
        assert isinstance(token_seen, str) and token_seen
        assert gated.calls == 1                       # 只有第一次那一个请求
    finally:
        release.set()
        thread.join(10)
    assert not thread.is_alive()
    assert first["out"].status_code == 200, first["out"].text
    assert first["out"].json()["token"] == token_seen      # 两次拿到的是同一个执行令牌
    assert gated.calls == 1
    # 结束后窗口内再点：返回同一份结果，仍然不重复执行
    third = post_rerun(client, record_id)
    assert third.status_code == 200 and third.json()["status"] == "deduped"
    assert third.json()["result"] == "ok"
    assert gated.calls == 1
    # 换一个目标就不受这个窗口影响（幂等是按目标算的，不是全局锁死）
    other_id, other_record_id, _ = seed_record(monkeypatch, TRANSIENT, alias="另一个号")
    assert other_record_id != record_id
    assert rerun_service.is_in_flight("checkin", other_record_id) is False


# ---------------------------------------------------------------- ⑤ 成功重跑后状态与尝试记录更新
def test_successful_rerun_updates_state_and_attempt_log(client, monkeypatch):
    account_id, record_id, seed_adapter = seed_record(monkeypatch, TRANSIENT)
    attempts_before = record(account_id)["attempts"]
    after = ScriptAdapter([SUCCESS])
    use(monkeypatch, after)

    r = post_rerun(client, record_id)

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ran" and body["result"] == "ok"
    assert after.checkins == 1
    rec = record(account_id)
    assert rec["result"] == "ok" and rec["attempts"] == attempts_before + 1
    detail = detail_of(account_id)
    log = detail.get("attempts_log") or []
    assert [e["n"] for e in log] == [attempts_before, attempts_before + 1]
    assert log[-1]["result"] == "ok"
    # 本次尝试也留一条补跑账：谁点的、什么时候、什么结果（不看 attempts_log 也能单独追溯）
    rerun_log = detail.get("rerun_log") or []
    assert len(rerun_log) == 1
    assert rerun_log[0]["result"] == "ok" and rerun_log[0]["token"] == body["token"]
    assert rerun_log[0]["attempts"] == attempts_before + 1
    # 看板这一行跟着变成成功，按钮不再出现
    item = next(x for x in client.get(f"/api/checkins/daily?date={TODAY}").json()["items"]
                if x["account_id"] == account_id)
    assert item["state"] == "success" and item["rerun"]["allowed"] is False


# ---------------------------------------------------------------- ⑥ 批量只包含可重跑项
def test_batch_only_includes_rerunnable(client, monkeypatch):
    ok_id, ok_rec, _ = seed_record(monkeypatch, SUCCESS, alias="成功的号")
    bad_id, bad_rec, _ = seed_record(monkeypatch, TERMINAL, alias="终态的号")
    retry_id, retry_rec, _ = seed_record(monkeypatch, TRANSIENT, alias="可重跑的号")
    after = ScriptAdapter([SUCCESS])
    use(monkeypatch, after)

    r = client.post("/api/rerun/batch", json={"targets": [
        {"kind": "checkin", "id": ok_rec}, {"kind": "checkin", "id": bad_rec},
        {"kind": "checkin", "id": retry_rec}]})

    assert r.status_code == 200, r.text
    out = r.json()
    assert out["total"] == 3 and out["ran"] == 1 and out["skipped"] == 2
    assert after.checkins == 1                       # 只有可重跑那一条真的发了请求
    assert [x["target"]["id"] for x in out["results"]] == [retry_rec]
    reasons = {x["target"]["id"]: x["reason_code"] for x in out["skipped_items"]}
    assert reasons == {ok_rec: "success", bad_rec: "terminal"}
    assert record(ok_id)["attempts"] == 1 and record(bad_id)["attempts"] == 1

    # 「重跑今天所有可重跑失败」由后端挑目标：同一天里再放一条临时失败，必须只挑得出这一条
    # （刚补跑成功的那条已是 ok、终态那条仍是 restricted、都不许被带进来）
    _again_id, fresh_rec, _ = seed_record(monkeypatch, TRANSIENT, alias="又失败的号")
    rerun_service.reset_state()
    again = ScriptAdapter([SUCCESS])
    use(monkeypatch, again)
    r2 = client.post(f"/api/checkins/rerun-failures?date={TODAY}", json={})
    assert r2.status_code == 200, r2.text
    out2 = r2.json()
    assert out2["total"] == 1 and out2["ran"] == 1 and out2["skipped"] == 0
    assert [x["target"]["id"] for x in out2["results"]] == [fresh_rec]
    assert again.checkins == 1


# ---------------------------------------------------------------- ⑦ 未知 / 缺数据不崩
def test_unknown_and_missing_targets_do_not_crash(client, monkeypatch):
    use(monkeypatch, ScriptAdapter([SUCCESS]))
    assert post_rerun(client, 999999).status_code == 404
    assert client.post("/api/tasks/999999/rerun", json={}).status_code == 404

    # 参数不合法：422，不是 500
    assert client.post("/api/rerun/batch", json={"targets": []}).status_code == 422
    assert client.post("/api/rerun/batch", json={"targets": [{"kind": "nope", "id": 1}]}).status_code == 422
    assert client.post("/api/rerun/batch", json={"targets": [{"kind": "checkin", "id": "x"}]}).status_code == 422

    # 账号进了回收站：拒绝，但要说清原因，不能 500
    account_id, record_id, _ = seed_record(monkeypatch, TRANSIENT, alias="待删除号")
    db.update("accounts", account_id, {"status": "deleted"})
    r = post_rerun(client, record_id)
    assert r.status_code == 409 and r.json()["reason_code"] == "deleted"

    # 这一天没有任何记录：正常回一份空结果
    empty = client.post("/api/checkins/rerun-failures?date=2020-01-01", json={})
    assert empty.status_code == 200 and empty.json()["total"] == 0
    # 日期写坏：422
    assert client.post("/api/checkins/rerun-failures?date=2020-13-99", json={}).status_code == 422

    # 任务从来没有跑过：拒绝并说明「没有可重跑的目标」
    task_id = client.post("/api/tasks", json={
        "name": "没跑过的任务", "cron": "0 8 * * *",
        "adapter_actions": [{"action": "checkin", "platform": "minimax"}],
        "options": {"stagger": [1], "deadline": "00:00"}}).json()["id"]
    never = client.post(f"/api/tasks/{task_id}/rerun", json={})
    assert never.status_code == 409 and never.json()["reason_code"] == "no_run"


# ---------------------------------------------------------------- 任务侧：临时失败能重跑，成功后拒绝
def make_task(client, account_id, name="补跑任务"):
    r = client.post("/api/tasks", json={
        "name": name, "cron": "0 8 * * *",
        "adapter_actions": [{"action": "checkin", "account_id": account_id}],
        # 截止时间放到 00:00：这一轮不排自动补跑作业，用例不依赖时钟
        "options": {"stagger": [1], "deadline": "00:00"}})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_task_rerun_after_transient_failure(client, monkeypatch):
    use(monkeypatch, ScriptAdapter([TRANSIENT]))
    account_id = add_account(alias="任务账号")
    task_id = make_task(client, account_id)

    first = client.post(f"/api/tasks/{task_id}/run", json={})
    assert first.status_code == 200, first.text
    assert first.json()["data"]["status"] == "failed"
    listed = next(t for t in client.get("/api/tasks").json() if t["id"] == task_id)
    assert listed["rerun"]["allowed"] is True
    assert listed["last_run_summary"]["status"] == "failed"

    fixed = ScriptAdapter([SUCCESS])
    use(monkeypatch, fixed)
    r = client.post(f"/api/tasks/{task_id}/rerun", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ran" and body["run_status"] == "success"
    assert fixed.checkins == 1
    runs = client.get(f"/api/tasks/{task_id}/runs").json()
    assert runs[0]["kind"] == "rerun" and "[RERUN]" in runs[0]["log"]
    # 刚补跑完的窗口内再点：返回同一份结果，不重复执行
    again = client.post(f"/api/tasks/{task_id}/rerun", json={})
    assert again.status_code == 200 and again.json()["status"] == "deduped"
    assert again.json()["token"] == body["token"]
    assert fixed.checkins == 1
    # 窗口过期后再点（模拟隔一会儿再点）：已经成功，拒绝且不再发请求
    rerun_service.reset_state()
    later = client.post(f"/api/tasks/{task_id}/rerun", json={})
    assert later.status_code == 409 and later.json()["reason_code"] == "success"
    assert fixed.checkins == 1


# ---------------------------------------------------------------- 面板接线：按钮只画在可重跑的行上
_LOADER = r'''const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
const fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));
function stubEl() {
  return {
    innerHTML: '', textContent: '', value: '', hidden: false, disabled: false, offsetWidth: 0,
    dataset: {}, classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } }, style: {},
    appendChild() {}, remove() {}, addEventListener() {}, removeEventListener() {}, focus() {}, blur() {},
    setAttribute() {}, removeAttribute() {}, getAttribute() { return null; }, hasAttribute() { return false; },
    querySelector() { return null; }, querySelectorAll() { return []; }, closest() { return null; },
    insertAdjacentHTML() {}, click() {},
    getBoundingClientRect() { return { left: 0, top: 0, width: 600, height: 200 }; },
  };
}
const ctx = {
  console,
  setTimeout: () => 0, clearTimeout: () => 0, setInterval: () => 0, clearInterval: () => 0,
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {}, href: 'http://127.0.0.1/', search: '', hash: '' },
  URL,
  Icon: () => '',
  fixture,
  document: {
    getElementById() { return stubEl(); }, querySelector() { return null; }, querySelectorAll() { return []; },
    addEventListener() {}, removeEventListener() {}, createElement() { return stubEl(); },
    body: stubEl(), documentElement: stubEl(), activeElement: null, contains() { return true; },
    createTextNode() { return {}; }, createTreeWalker() { return { nextNode: () => null }; },
  },
};
ctx.window = ctx;
ctx.globalThis = ctx;
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || 'ui.js').split(',')) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
const out = vm.runInContext(fs.readFileSync(process.env.FE_BODY, 'utf8'), ctx, { filename: 'body.js' });
process.stdout.write(JSON.stringify(out));'''

def _run_node(tmp_path, load, body, fixture):
    import shutil as _shutil
    import subprocess as _subprocess

    node = _shutil.which("node")
    if node is None:
        pytest.skip("没装 node：前端函数是 JS，跑不了")
    (tmp_path / "loader.js").write_text(_LOADER, encoding="utf-8")
    (tmp_path / "body.js").write_text(body, encoding="utf-8")
    (tmp_path / "fixture.json").write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    dist = __import__("pathlib").Path(__file__).resolve().parents[2] / "frontend" / "dist"
    env = {**os.environ, "FE_DIST": str(dist), "FE_BODY": str(tmp_path / "body.js"),
           "FE_LOAD": load, "FE_FIXTURE": str(tmp_path / "fixture.json")}
    out = _subprocess.run([node, str(tmp_path / "loader.js")], capture_output=True, text=True,
                          encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _board_row(record_id, result, state, *, allowed, reason="", code="", message="", attempts=1):
    """签到看板的一行（字段与 /api/checkins/daily 的 items 同名）。"""
    return {"account_id": 100 + record_id, "alias": "账号%d" % record_id, "username": "",
            "platform": "minimax", "platform_name": "MiniMax", "account_status": "active",
            "group_name": "", "tags": [], "record_id": record_id, "has_record": True,
            "state": state, "result": result, "code": code, "message": message, "failed": [],
            "detail": {}, "channel": "http", "gained_points": 0, "points_before": 100,
            "points_after": 100, "delta": 0, "points_known": True, "points_after_basis": "reported",
            "points_note": "", "points_change_kind": "delta", "points_change_label": "积分变动",
            "streak_days": 3, "streak_source": "local", "attempts": attempts,
            "started_at": "2026-12-28T08:00:00", "finished_at": "2026-12-28T08:00:20",
            "retry_after": 0, "retry_at": None, "retry_seconds": 0, "state_kind": state,
            "state_text": state, "checkin_after": None,
            "rerun": {"allowed": allowed, "reason_code": "" if allowed else "terminal",
                      "reason": reason, "layer": "temporary" if allowed else "terminal"}}


def test_panel_only_shows_rerun_on_rerunnable_rows(tmp_path):
    """面板接线：可重跑的行才有「重新跑」按钮；终态失败 / 已成功的行只显示「不可重跑」+ 原因（悬停可见）。"""
    fixture = {"ok": _board_row(1, "failed", "failed", allowed=True, code="server_busy", message="平台忙碌"),
               "bad": _board_row(2, "restricted", "failed", allowed=False, code="11140",
                                 message="账号已被平台限制", reason="终态失败：平台明确拒绝或凭据 / 配置问题"),
               "done": _board_row(3, "ok", "success", allowed=False, reason="已成功：这条签到记录已经签上了")}
    out = _run_node(tmp_path, "i18n.js,labels.js,ui.js,pages/checkins.js",
                    "(() => ({ ok: ckRow(fixture.ok), bad: ckRow(fixture.bad), done: ckRow(fixture.done),"
                    " all: [fixture.ok, fixture.bad, fixture.done].map(ckRerunAllowed) }))()", fixture)
    assert 'data-ck-act="rerun"' in out["ok"] and 'data-arg="1"' in out["ok"]
    assert "重新跑" in out["ok"]
    assert "data-ck-act=\"rerun\"" not in out["bad"] and "不可重跑" in out["bad"]
    assert "终态失败" in out["bad"]                     # 原因写在 title 里，不点也能看出来
    assert "不可重跑" in out["done"] and 'data-ck-act="rerun"' not in out["done"]
    assert out["all"] == [True, False, False]


# ---------------------------------------------------------------- 口径不漂移：失败分层与 checkin_history 同源
def test_failure_layer_matches_history():
    from app.services import checkin_history

    samples = [("failed", "server_busy", {}), ("failed", "", {}), ("cooldown", "network", {}),
               ("cooldown", "rotation", {}), ("restricted", "11140", {}), ("device_rejected", "9095", {}),
               ("no_session", "", {}), ("failed", "no_credential", {}), ("failed", "revoked", {}),
               ("manual", "", {}), ("inactive", "", {}), ("unsupported", "", {})]
    for result, code, detail in samples:
        assert rerun_service.failure_layer(result, code, detail) == checkin_history.failure_kind(result, code, detail), \
            f"{result}/{code} 的分层与签到历史不一致"
