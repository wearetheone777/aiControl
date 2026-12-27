"""签到失败的退避重试：临时失败按间隔再试、终态失败一次都不重试、每次尝试都落账。

口径（实现见 services/checkin_retry.py）：

  · 可重试失败（网络 / 5xx / 超时 / 平台短暂异常）按「次数上限 + 间隔递增」再试；
  · 终态失败（账号失效、需重登、参数错误、平台明确拒绝）一次都不重试；
  · 写请求结果未知（write_result_unknown）不自动重发——沿用适配器批的既有口径；
  · 每次尝试在当天那条记录 detail.attempts_log 里留一条（第几次、结果码、平台原文），
    最终状态取最后一次尝试：中间失败不写进终态，重试次数也不算签到次数；
  · 平台没返回余额时保持「未知」，不写 0；
  · 免费抽奖只跟着最终那次成功跑一次，不因重试多耗免费次数。

数据目录走 conftest 的兜底（单独跑时外部用 AICTRL_DATA_DIR 指到工作树内的临时目录）；
适配器一律用下面的替身，不发任何真实请求。
"""
import json
import os

os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import db, security
from app.adapters.base import AdapterResult
from app.db import init_db, reset_data
from app.services import channel_service
from app.services import checkin_retry as retry
from app.services import checkin_service as cs
from app.services import runner
from app.services import settings as st

POLICY = {"max_attempts": 3, "delays": (1, 2)}

_original_get = st.get


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def fast_retry(monkeypatch):
    """策略换成「一天最多 3 次、等 1 / 2 秒」，sleep 换成记录函数：用例不真等。"""

    def fake_get(key):
        table = {"checkin_retry_attempts": 3, "checkin_retry_delays": "1,2"}
        return table[key] if key in table else _original_get(key)

    waits = []
    monkeypatch.setattr(st, "get", fake_get)
    monkeypatch.setattr(cs, "_sleep", lambda seconds: waits.append(seconds))
    return waits


class ScriptAdapter:
    """按脚本吐签到结果的适配器替身：结果用完后重复最后一条。"""

    platform_name = "MiniMax"
    channel_key = "http"
    channel = "http"
    capabilities = ("probe", "checkin", "balance")

    def __init__(self, results, balance=1000, balance_fails=False):
        self.results = list(results)
        self.last = self.results[-1]
        self.balance_value = balance
        self.balance_fails = balance_fails
        self.checkins = 0
        self.balances = 0

    def probe(self):
        return AdapterResult(result="ok", message="登录态正常")

    def balance(self):
        self.balances += 1
        if self.balance_fails:
            return AdapterResult(result="failed", code="no_balance", message="余额接口暂时不可用")
        return AdapterResult(result="ok", points_after=self.balance_value,
                             detail={"points": self.balance_value}, message=f"余额 {self.balance_value}")

    def checkin(self):
        self.checkins += 1
        return self.results.pop(0) if self.results else self.last


def use(monkeypatch, adapter):
    monkeypatch.setattr(channel_service, "get_adapter",
                        lambda platform, credential=None, dry_run=False: adapter)


def add(platform="minimax", alias="重试测试号"):
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": "active", "created_at": db.now(),
        "credential_ref": security.encrypt(json.dumps({"accessToken": "t"}))})


def record_of(account_id):
    return db.one("SELECT * FROM checkin_records WHERE account_id = ?", (account_id,))


def attempts_log_of(account_id):
    rec = record_of(account_id)
    return (db.loads(rec["detail_json"], {}) or {}).get("attempts_log") or []


# ---------------------------------------------------------------- 分级本身
def test_retry_classification_matches_three_states():
    """临时失败重试；终态 / 确定性结论 / 写结果未知都不重试（顺手修：rotation 原来算可重试）。"""
    assert retry.should_retry("cooldown", "network", 1, POLICY) is True
    assert retry.should_retry("failed", "503", 1, POLICY) is True
    assert retry.should_retry("failed", "", 1, POLICY) is True            # 说不清的失败：宁可多试
    assert retry.should_retry("failed", "write_result_unknown", 1, POLICY) is False
    assert retry.should_retry("failed", "no_credential", 1, POLICY) is False
    assert retry.should_retry("no_session", "", 1, POLICY) is False
    assert retry.should_retry("restricted", "11140", 1, POLICY) is False
    assert retry.should_retry("device_rejected", "9095", 1, POLICY) is False
    # Qoder 轮换待命是确定性的：今天不是这个账号，补跑排到截止时间也没用
    assert retry.should_retry("cooldown", "rotation", 1, POLICY) is False
    # 次数用尽：哪怕是可重试的失败也不再试
    assert retry.should_retry("cooldown", "network", 3, POLICY) is False


# ---------------------------------------------------------------- ① 临时失败 → 重试到成功
def test_temporary_failure_retries_until_success(monkeypatch, fast_retry):
    adapter = ScriptAdapter([
        AdapterResult(result="cooldown", code="network", message="平台 503：busy", retry_after=30),
        AdapterResult(result="ok", gained_points=200, writes=1, message="签到成功 +200")])
    use(monkeypatch, adapter)
    account_id = add()

    out = cs.run_checkin(account_id)

    assert (out["result"], out["retry_count"]) == ("ok", 1)
    assert out["gained_points"] == 200
    assert fast_retry == [1]                     # 第一次重试前等 1 秒，成功即停
    assert adapter.checkins == 2
    rec = record_of(account_id)
    assert (rec["result"], rec["attempts"]) == ("ok", 2)      # 最终状态取最后一次
    log = attempts_log_of(account_id)
    assert [x["n"] for x in log] == [1, 2]
    assert (log[0]["result"], log[0]["code"]) == ("cooldown", "network")
    assert "busy" in log[0]["message"] and "签到成功" in log[1]["message"]
    # 中间失败不是终态失败：记录里没有把第一次写成失败结论
    assert db.loads(rec["detail_json"], {}).get("failed") == []


# ---------------------------------------------------------------- ② 终态失败一次都不重试
def test_terminal_failure_is_never_retried(monkeypatch, fast_retry):
    # 设备被占（Trae 9095）：平台明确拒绝，当天再试也不会变——不重试，也不用发告警
    adapter = ScriptAdapter([AdapterResult(result="device_rejected", code="9095", message="这台设备今天已经领过了")])
    use(monkeypatch, adapter)
    account_id = add("trae")

    out = cs.run_checkin(account_id)

    assert out["result"] == "device_rejected"
    assert out["retry_count"] == 0 and not out.get("retry_exhausted")
    assert adapter.checkins == 1 and fast_retry == []         # 一次都没有再发
    rec = record_of(account_id)
    assert (rec["result"], rec["attempts"]) == ("device_rejected", 1)
    log = attempts_log_of(account_id)
    assert len(log) == 1 and log[0]["code"] == "9095"


# ---------------------------------------------------------------- ③ 超过次数上限 → 停手
def test_retry_stops_at_limit_and_keeps_platform_text(monkeypatch, fast_retry):
    adapter = ScriptAdapter([AdapterResult(result="failed", code="server_busy", message="平台忙碌，请稍后再试")])
    use(monkeypatch, adapter)
    account_id = add()

    out = cs.run_checkin(account_id)

    assert out["result"] == "failed"                          # 最后一次尝试的结论
    assert out["attempts"] == 3 and out["retry_count"] == 2
    assert out["retry_exhausted"] is True
    assert fast_retry == [1, 2]                               # 间隔递增，到上限就停
    assert adapter.checkins == 3
    log = attempts_log_of(account_id)
    assert [x["n"] for x in log] == [1, 2, 3]
    assert all(x["code"] == "server_busy" for x in log)
    assert "平台忙碌" in log[-1]["message"] and "平台忙碌" in out["message"]


# ---------------------------------------------------------------- ④ 未知余额不写 0
def test_unknown_balance_stays_unknown_across_retries(monkeypatch, fast_retry):
    adapter = ScriptAdapter([AdapterResult(result="cooldown", code="network", message="平台 503：busy"),
                             AdapterResult(result="ok", gained_points=0, writes=1, message="签到成功")],
                            balance_fails=True)
    use(monkeypatch, adapter)
    account_id = add()

    out = cs.run_checkin(account_id)

    assert out["result"] == "ok"
    assert out["points_after"] is None                        # 未知，不是 0
    rec = record_of(account_id)
    assert rec["points_after"] == 0                           # 列 NOT NULL 的占位
    detail = db.loads(rec["detail_json"], {})
    assert detail["points_after_known"] is False
    assert detail["points_after_basis"] == "unknown"
    assert db.scalar("SELECT COUNT(*) FROM balance_snapshots") == 0     # 没把 0 写进快照


# ---------------------------------------------------------------- ⑤ 免费抽奖只消耗一次
def test_free_lottery_runs_once_across_retries(monkeypatch, fast_retry):
    db.insert("lotteries", {"platform": "badazi", "name": "每日免费抽奖", "cost_points": 0,
                            "enabled": 1, "created_at": db.now()})
    calls = []
    monkeypatch.setattr(runner, "run_action",
                        lambda account_id, action, **kw: calls.append(action) or [])
    adapter = ScriptAdapter([AdapterResult(result="failed", code="server_busy", message="平台短暂异常"),
                             AdapterResult(result="ok", gained_points=10, writes=1, message="签到成功 +10")])
    use(monkeypatch, adapter)
    account_id = add("badazi")

    out = cs.run_checkin(account_id)

    assert out["result"] == "ok" and out["retry_count"] == 1
    assert calls == ["lottery"]                               # 只跟最终那次成功抽一次
    assert out["lottery"]["draws"] == 0 and out["lottery"]["skipped"] == 0


# ---------------------------------------------------------------- ⑥ 已成功不被重跑
def test_success_is_not_rerun(monkeypatch, fast_retry):
    adapter = ScriptAdapter([AdapterResult(result="ok", gained_points=100, writes=1, message="签到成功 +100")])
    use(monkeypatch, adapter)
    account_id = add()

    assert cs.run_checkin(account_id)["result"] == "ok"
    runs = adapter.checkins
    again = cs.run_checkin(account_id)

    assert again["result"] == "already"
    assert adapter.checkins == runs                           # 当天已签：幂等跳过，没有再发请求
    assert (again.get("retry_count") or 0) == 0
    assert [r["attempts"] for r in db.all("SELECT attempts FROM checkin_records")] == [1]
