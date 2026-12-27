"""四、活性告警 + 通知送达可观测。

- 活性：不只看 credential_issued_at / 令牌到期时间，还看「最后一次成功鉴权」。连续 N 天（默认 3，
  AICTRL_CRED_LIVENESS_DAYS 可改，0 关闭）没有一次成功鉴权，令牌本地却还在有效期 → 疑似已被服务端吊销，
  提前告警（#33 / #67 的 07:30 前瞻就是因为只看到期时间，把两个已死会话报成了正常）。
- 送达：告警没发出去这件事本身要可观测。今晚两条告警 channel=none/status=skipped、07:30 的 16 条全 failed，
  等于没发却没人知道。这里要求：没配渠道 / 渠道失败 / 事件被关，都要在运行日志里明说「没有发出去」，
  报告里给出 delivered=false 与原因；而且之前因为没配渠道被 skipped 的告警，配好渠道后要能补发出去。

每一项都先红后绿。独立数据目录（AICTRL_DATA_DIR=.testdata-session2）+ 临时 HOME；
通知渠道用 httpx.MockTransport 假 webhook，不打真实接口。
"""
import base64
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-liveness")

import httpx
import pytest

from app import config, db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.services import checkin_service as cs  # noqa: E402
from app.services import credential_probe, credential_service, credential_watch  # noqa: E402
from app.services import notifier, runlog, settings  # noqa: E402

NOW = datetime(2026, 12, 27, 7, 30)          # 那天早上凭据前瞻的时刻
DAY = timedelta(days=1)


def _jwt(exp: datetime, **claims) -> str:
    def seg(part):
        return base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()
    return f"{seg({'alg': 'none'})}.{seg({'exp': int(exp.timestamp()), **claims})}.sig"


def _no_local_files(*_args, **_kwargs):
    raise AssertionError("不该读本机客户端文件")


@pytest.fixture(autouse=True)
def world(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SECRET_KEY_PATH", data / ".secret.key")
    clock = {"t": NOW}
    monkeypatch.setattr(config, "now", lambda: clock["t"])
    monkeypatch.setattr(config, "today", lambda: clock["t"].date())
    security._fernet.cache_clear()
    from app.adapters import local
    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [])
    monkeypatch.setattr(local, "read_workbuddy", _no_local_files)
    init_db()
    reset_data()
    yield clock
    reset_data()
    security._fernet.cache_clear()


def _wb(alias="如约而至", issued: datetime = NOW - 5 * DAY, sid="sess-a"):
    """令牌远未到期（2027-01 才到期）的本项目会话。"""
    cred = {"accessToken": _jwt(NOW + 25 * DAY, sub="u-" + alias, sid=sid, jti="jti-a"),
            "refreshToken": _jwt(NOW + 27 * DAY, sub="u-" + alias, sid=sid, jti="jti-r"),
            "uid": "u-" + alias, "domain": "www.codebuddy.cn",
            "expiresAt": int((NOW + 25 * DAY).timestamp() * 1000), "session_owner": "aiControl"}
    return db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(cred)),
                                  "credential_issued_at": issued.isoformat(timespec="seconds"),
                                  "created_at": issued.isoformat(timespec="seconds")})


def _ok_checkin(aid, at: datetime):
    db.insert("checkin_records", {"account_id": aid, "checkin_date": at.date().isoformat(), "result": "ok",
                                  "gained_points": 100, "finished_at": at.isoformat(timespec="seconds"),
                                  "started_at": at.isoformat(timespec="seconds"), "detail_json": "{}"})


def _item(aid, now=None):
    return credential_watch.inspect_credentials(account_id=aid, now=now or config.now())["items"][0]


def _wire_webhook(monkeypatch, status=200):
    """配一个能用的 webhook（假上游），并返回它收到的请求。"""
    got = []

    def handler(request):
        got.append(json.loads(request.content or b"{}"))
        return httpx.Response(status, json={"ok": True} if status < 300 else {"err": "boom"})

    monkeypatch.setattr(notifier, "TRANSPORT", httpx.MockTransport(handler))
    settings.update({"webhook_url": "https://hooks.example.com/aic"})
    return got


def _capture_warn(monkeypatch):
    warned = []
    monkeypatch.setattr(runlog, "warn", lambda source, message: warned.append((source, message)))
    return warned


# ------------------------------------------------------------------ 活性：最后一次成功鉴权
def test_no_successful_auth_for_days_is_flagged_as_suspected_revocation():
    """令牌 2027-01 才到期、凭据 5 天前写入，但已经 4 天没有一次成功鉴权。"""
    aid = _wb()
    _ok_checkin(aid, NOW - 4 * DAY)
    item = _item(aid)
    assert item["reason_code"] == "liveness_stale"
    assert item["state"] == "expiring_soon"                     # 提前告警，不是等到期
    assert item["days_since_auth_ok"] == 4 and item["last_auth_ok_at"]
    assert "4 天没有一次成功鉴权" in item["reason"] and "疑似" in item["reason"]


def test_a_recent_success_keeps_the_account_ok():
    aid = _wb()
    _ok_checkin(aid, NOW - DAY)
    item = _item(aid)
    assert item["reason_code"] != "liveness_stale"
    assert item["days_since_auth_ok"] == 1


def test_a_credential_never_used_counts_from_the_time_it_was_issued():
    aid = _wb(issued=NOW - 6 * DAY)                             # 从没签过到
    item = _item(aid)
    assert item["reason_code"] == "liveness_stale" and item["days_since_auth_ok"] == 6


def test_liveness_threshold_is_configurable_and_can_be_turned_off(monkeypatch):
    aid = _wb()
    _ok_checkin(aid, NOW - 4 * DAY)
    monkeypatch.setenv("AICTRL_CRED_LIVENESS_DAYS", "10")
    assert _item(aid)["reason_code"] != "liveness_stale"
    monkeypatch.setenv("AICTRL_CRED_LIVENESS_DAYS", "0")        # 0 = 关闭
    assert _item(aid)["reason_code"] != "liveness_stale"
    monkeypatch.delenv("AICTRL_CRED_LIVENESS_DAYS")
    assert _item(aid)["reason_code"] == "liveness_stale"
    monkeypatch.setenv("AICTRL_CRED_LIVENESS_DAYS", "abc")         # 写坏了回落到默认值，不是把面板弄挂
    assert _item(aid)["reason_code"] == "liveness_stale"


def test_the_0730_sweep_would_have_caught_the_dead_sessions_two_days_later():
    """#33 的形状：12-22 写入、12-26 00:32 最后一次成功、12-27 被吊销。
    只看活性，12-27 07:30 还不能下结论（才隔 1 天多）；到 12-29 还没有成功鉴权就要报。"""
    aid = _wb("Alonely", issued=datetime(2026, 12, 22, 20, 14))
    _ok_checkin(aid, datetime(2026, 12, 26, 0, 32))
    assert _item(aid, now=datetime(2026, 12, 27, 7, 30))["reason_code"] != "liveness_stale"
    late = _item(aid, now=datetime(2026, 12, 29, 7, 30))
    assert late["reason_code"] == "liveness_stale"


def test_liveness_summary_counts_stale_accounts():
    stale = _wb("疑似")
    _ok_checkin(stale, NOW - 5 * DAY)
    fresh = _wb("正常")
    _ok_checkin(fresh, NOW - DAY)
    report = credential_watch.inspect_credentials(now=NOW)
    assert report["summary"]["liveness_stale"] == 1
    assert report["summary"]["expiring_soon"] == 1


# ------------------------------------------------------------------ 送达可观测：没发出去要明说
def test_watch_alert_without_a_channel_is_reported_as_not_delivered(monkeypatch):
    """没配任何通知渠道：报告要写 delivered=false 与原因，运行日志要有「没有发出去」。"""
    aid = _wb()
    _ok_checkin(aid, NOW - 5 * DAY)
    warned = _capture_warn(monkeypatch)

    report = credential_watch.run(now=NOW, notify=True)

    result = report["notify_result"]
    assert result["attempted"] == 1
    assert result["delivered"] is False
    assert "没有配置通知渠道" in result["problem"]
    assert (result["undelivered"][0]["account_id"], result["undelivered"][0]["status"]) == (aid, "skipped")
    assert any("没有发出去" in message for _source, message in warned), warned


def test_watch_alert_is_delivered_when_a_channel_works(monkeypatch):
    aid = _wb()
    _ok_checkin(aid, NOW - 5 * DAY)
    warned = _capture_warn(monkeypatch)
    got = _wire_webhook(monkeypatch)

    report = credential_watch.run(now=NOW, notify=True)

    result = report["notify_result"]
    assert (result["sent"], result["delivered"], result["problem"]) == (1, True, "")
    assert len(got) == 1 and "疑似" in json.dumps(got[0], ensure_ascii=False)
    assert not any("没有发出去" in message for _source, message in warned), warned


def test_a_failing_channel_is_observable_too(monkeypatch):
    """配了渠道但它发不出去（今晚 16 条 failed 的那种）：也要写明「渠道发送失败」。"""
    aid = _wb()
    _ok_checkin(aid, NOW - 5 * DAY)
    _capture_warn(monkeypatch)
    _wire_webhook(monkeypatch, status=500)
    monkeypatch.setattr(notifier, "RETRY_DELAY", 0)

    result = credential_watch.run(now=NOW, notify=True)["notify_result"]

    assert result["delivered"] is False
    assert "发送失败" in result["problem"]
    assert result["undelivered"][0]["status"] == "failed"


def test_an_alert_skipped_for_missing_channel_still_goes_out_once_a_channel_exists(monkeypatch):
    """之前因为没配渠道被记成 skipped 的告警，不能把之后的补发也挡掉。"""
    aid = _wb()
    msg = notifier.message("登录失效：如约而至", ["登录态被服务端吊销"], "critical")
    first = notifier.emit("no_session", msg, account_id=aid)
    assert first["status"] == "skipped"
    got = _wire_webhook(monkeypatch)
    again = notifier.emit("no_session", msg, account_id=aid)
    assert again["status"] == "sent" and len(got) == 1


def test_mark_status_says_so_when_the_alert_did_not_go_out(monkeypatch):
    """签到把账号标成 expired 时发的那条告警：没发出去要写进运行日志；发出去就不吵。"""
    aid = _wb()
    a = db.one("SELECT * FROM accounts WHERE id = ?", (aid,))
    warned = _capture_warn(monkeypatch)
    result = cs.mark_status(a, "expired", "登录态被服务端吊销（未尝试续期）：Session has been revoked")
    assert result["status"] == "skipped"
    assert any("没有发出去" in message and "如约而至" in message for _source, message in warned), warned

    db.update("accounts", aid, {"status": "active"})
    warned.clear()
    _wire_webhook(monkeypatch)
    cs.mark_status(db.one("SELECT * FROM accounts WHERE id = ?", (aid,)), "expired", "又失效了")
    assert not any("没有发出去" in message for _source, message in warned), warned


def test_watch_says_so_when_no_channel_is_configured_even_without_alerts(monkeypatch):
    """通道不可用本身要可观测：今天没有账号要告警，也得先说一声「之后的告警发不出去」。"""
    aid = _wb("正常")
    _ok_checkin(aid, NOW - DAY)
    warned = _capture_warn(monkeypatch)

    result = credential_watch.run(now=NOW, notify=True)["notify_result"]

    assert result["attempted"] == 0 and result["channel_ready"] is False
    assert any("没有配置通知渠道" in m for _source, m in warned), warned

    warned.clear()
    from app.services import task_service as ts
    ts.Scheduler._credential_watch_job()
    line = "".join(m for _source, m in warned if "凭据到期前瞻" in m)
    assert "没有配置通知渠道" in line, warned                   # 作业汇总也按警告级别写出来


def test_the_daily_job_log_line_says_when_alerts_did_not_go_out(monkeypatch):
    """定时作业那行汇总日志也要说出来：以前只写「通知 0 条（去重 0）」，没配渠道就这么被略过。
    配好渠道后的下一次巡检要把那条补发出去。"""
    aid = _wb()
    _ok_checkin(aid, NOW - 5 * DAY)
    warned = _capture_warn(monkeypatch)
    from app.services import task_service as ts

    ts.Scheduler._credential_watch_job()

    line = "".join(m for _source, m in warned if "凭据到期前瞻" in m)
    assert "没发出去 1 条" in line and "没有配置通知渠道" in line, warned
    audit = db.all("SELECT detail FROM audit_logs WHERE action = 'credential.watch'")
    assert '"delivered": false' in audit[-1]["detail"]

    warned.clear()
    got = _wire_webhook(monkeypatch)
    ts.Scheduler._credential_watch_job()
    line = "".join(m for _source, m in warned if "凭据到期前瞻" in m)
    assert "通知 1 条" in line and "没发出去" not in line, warned
    assert len(got) == 1 and "疑似" in json.dumps(got[0], ensure_ascii=False)


def test_account_panel_renders_the_undelivered_alert_hint():
    """账号详情的凭据框：最近一条登录失效告警没发出去时，面板上要写出来，不是只在接口里有。"""
    src = (os.path.dirname(__file__).rsplit("backend", 1)[0]
           + "frontend/dist/js/pages/accounts.js")
    page = open(src, encoding="utf-8").read()
    assert "cred-alert-undelivered" in page and "最近一条登录失效告警没有发出去" in page
    assert "alert_delivery" in page


def test_credential_panel_shows_whether_the_accounts_alert_was_delivered(monkeypatch):
    """凭据面板：这个账号最近一条登录失效告警到底发出去没有（sent / skipped / failed + 原因）。"""
    aid = _wb()
    a = db.one("SELECT * FROM accounts WHERE id = ?", (aid,))
    assert _item(aid)["alert_delivery"] is None                # 还没告警过
    cs.mark_status(a, "expired", "登录态被服务端吊销")
    delivery = _item(aid)["alert_delivery"]
    assert (delivery["status"], delivery["error"]) == ("skipped", "没有配置通知渠道")

    db.update("accounts", aid, {"status": "active"})
    _wire_webhook(monkeypatch)
    cs.mark_status(db.one("SELECT * FROM accounts WHERE id = ?", (aid,)), "expired", "又失效了")
    assert _item(aid)["alert_delivery"]["status"] == "sent"

# ------------------------------------------------------------------ 活性探针：最后成功鉴权 + 三种判定
def test_probe_reports_the_last_successful_auth_and_how_long_ago():
    """台账要能回答「这个账号最后一次成功鉴权是什么时候、隔了几天」。"""
    aid = _wb()
    _ok_checkin(aid, NOW - 4 * DAY)
    out = credential_probe.assess(db.one("SELECT * FROM accounts WHERE id = ?", (aid,)), now=NOW)
    assert out["last_auth_ok_at"]
    assert out["days_since_auth_ok"] == 4
    assert out["liveness_days"] == credential_probe.DEFAULT_LIVENESS_DAYS
    # 令牌还在有效期内，却连续 4 天没有成功鉴权 → 疑似被吊销（进巡检告警项）
    assert out["state"] == credential_probe.STALE
    assert out["terminal"] is False


def test_probe_says_a_revoked_session_is_terminal_and_never_retried():
    """平台原文带 revoked → 被吊销（终态）：不再退避重试，台账写真实原因。"""
    aid = _wb()
    credential_service.record_renew_attempt(
        aid, False, "failed", "auth_revoked", "Session has been revoked, please login again",
        detail={"auth_failure": "revoked", "platform_error": "invalid_token",
                "platform_error_description": "Session has been revoked, please login again"},
        now_dt=NOW)
    out = credential_probe.assess(db.one("SELECT * FROM accounts WHERE id = ?", (aid,)), now=NOW)
    assert out["state"] == credential_probe.REVOKED
    assert out["terminal"] is True and out["retryable"] is False
    assert "吊销" in out["reason"] and "Session has been revoked" in out["reason"]
    # 人工动作要写清：在哪台客户端、去做什么、回来做什么
    assert out["manual_action"]["action"] == "relogin"
    assert "WorkBuddy 客户端" in out["manual_action"]["label"]
    assert "测试连接" in out["manual_action"]["label"]


def test_probe_treats_a_network_failure_as_transient_and_retryable():
    """网络 / 5xx / 超时这类临时失败才进重试队列，不是终态。"""
    aid = _wb()
    _ok_checkin(aid, NOW - DAY)
    credential_service.record_renew_attempt(aid, False, "failed", "network", "连接超时",
                                            detail={"auth_failure": "transient"}, now_dt=NOW)
    out = credential_probe.assess(db.one("SELECT * FROM accounts WHERE id = ?", (aid,)), now=NOW)
    assert out["state"] == credential_probe.TRANSIENT
    assert out["retryable"] is True and out["terminal"] is False
    assert out["manual_action"]["action"] == "none"


def test_probe_prefers_the_revocation_evidence_over_the_liveness_guess():
    """有平台原文（吊销）就以它为准，不停留在「疑似」。"""
    aid = _wb()
    _ok_checkin(aid, NOW - 9 * DAY)
    credential_service.record_renew_attempt(aid, False, "failed", "invalid_grant", "invalid_grant",
                                            detail={"auth_failure": "revoked"}, now_dt=NOW)
    out = credential_probe.assess(db.one("SELECT * FROM accounts WHERE id = ?", (aid,)), now=NOW)
    assert out["state"] == credential_probe.REVOKED
    assert out["terminal"] is True


def test_the_patrol_does_not_back_off_a_revoked_account_and_writes_the_real_reason(monkeypatch):
    """被吊销是终态：不排退避、不再自动重试，台账写清真实原因与人工动作。"""
    aid = _wb()

    def fake_refresh(account_id):
        return {"ok": False, "result": "failed", "code": "auth_revoked",
                "message": "Session has been revoked, please login again",
                "data": {"auth_failure": "revoked", "platform_error": "invalid_token",
                         "platform_error_description": "Session has been revoked, please login again"}}

    monkeypatch.setattr(credential_service, "refresh_account", fake_refresh)
    credential_watch.run(now=NOW, auto_renew=True)

    row = db.one("SELECT * FROM accounts WHERE id = ?", (aid,))
    assert row["renew_retry_at"] is None, "终态账号不该排进重试队列"
    assert int(row["renew_fail_count"] or 0) == 0
    rec = db.one("SELECT * FROM action_records WHERE account_id = ? AND action = 'credential_renew'", (aid,))
    detail = json.loads(rec["detail_json"])
    assert detail["auth_failure"] == "revoked"
    assert "Session has been revoked" in detail["platform_error_description"]
    assert detail["manual_action"]["action"] == "relogin"
    assert "重新登录" in detail["manual_action"]["label"]


def test_the_patrol_backs_off_a_transient_failure(monkeypatch):
    """临时失败照旧退避重试。"""
    aid = _wb()

    def fake_refresh(account_id):
        return {"ok": False, "result": "failed", "code": "network", "message": "连接超时",
                "data": {"auth_failure": "transient"}}

    monkeypatch.setattr(credential_service, "refresh_account", fake_refresh)
    credential_watch.run(now=NOW, auto_renew=True)

    row = db.one("SELECT * FROM accounts WHERE id = ?", (aid,))
    assert row["renew_retry_at"], "临时失败要排进重试队列"
    assert int(row["renew_fail_count"] or 0) == 1


def test_a_revoked_account_is_not_picked_for_automatic_renewal():
    """终态账号不再被巡视挑中续期：吊销后继续用旧 refresh 只会更糟。"""
    aid = _wb()
    credential_service.record_renew_attempt(aid, False, "failed", "auth_revoked",
                                            "Session has been revoked",
                                            detail={"auth_failure": "revoked"}, now_dt=NOW)
    item = _item(aid)
    assert item["reason_code"] == "revoked_terminal"
    assert item["state"] == "expired"
    assert item["terminal"] is True and item["retryable"] is False
    assert credential_watch._should_attempt(item) is False
    assert "重新登录" in item["manual_action"]["label"]


def test_the_account_panel_shows_the_last_successful_auth_and_the_consumer_count():
    """面板上要能看到「最后成功鉴权」与「消费方数量 / 本处只读」。"""
    src = (os.path.dirname(__file__).rsplit("backend", 1)[0]
           + "frontend/dist/js/pages/accounts.js")
    page = open(src, encoding="utf-8").read()
    assert "最后成功鉴权" in page
    assert "消费方" in page
    assert "cw.manual_action" in page
    assert "cw.liveness_state" in page


def test_new_ui_text_has_an_english_entry():
    """新增中文文案都要有英文（i18n-en.js），未知 code 走统一兜底。"""
    dist = (os.path.dirname(__file__).rsplit("backend", 1)[0] + "frontend/dist/js")
    text = open(dist + "/i18n-en.js", encoding="utf-8").read()
    prefix = "window.AIC_I18N_EN = "
    data = json.loads(text[text.index(prefix) + len(prefix):text.rstrip().rfind(";")])
    exact, patterns = data["exact"], [p[0] for p in data["pattern"]]
    for zh in ("最后成功鉴权", "消费方", "本处只读", "活性正常", "疑似已被吊销", "已被吊销（终态）"):
        assert zh in exact or any(re.search(p, zh) for p in patterns), zh


def test_the_i18n_runtime_translates_the_new_text_and_falls_back_on_unknown_codes():
    """i18n.js 运行时：新文案能翻；未知 code 统一兜底「未知状态」，不把原始 code 丢给用户。"""
    import shutil
    import subprocess
    node = shutil.which("node")
    if node is None:
        pytest.skip("没装 node：翻译核心函数是 JS，跑不了")
    dist = Path(__file__).resolve().parents[2] / "frontend" / "dist" / "js"
    script = Path(__file__).resolve().parent / ".t_liveness_i18n.js"
    script.write_text(
        "globalThis.window = globalThis;\n" + (dist / "i18n-en.js").read_text("utf-8") + "\n"
        + (dist / "i18n.js").read_text("utf-8") + "\n" + r"""
const assert = require('assert');
const { t } = window.AIC_I18N_CORE;
const { codeText } = window.I18N;
assert.strictEqual(t('最后成功鉴权'), 'Last successful authentication');
assert.strictEqual(t('消费方'), 'Consumers');
assert.strictEqual(codeText('revoked'), '已被吊销（终态）');
assert.strictEqual(codeText('stale'), '疑似已被吊销');
assert.strictEqual(codeText('alive'), '活性正常');
assert.strictEqual(codeText('no-such-code'), '未知状态');
""", "utf-8")
    try:
        out = subprocess.run([node, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    finally:
        script.unlink(missing_ok=True)
    assert out.returncode == 0, out.stderr

