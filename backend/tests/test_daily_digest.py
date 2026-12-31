"""每日异常汇总：一天一条，把凭据 / provider 对齐 / 账目 / 签到 / 备份五类异常合到一条通知里。

验收口径（本批）：
  ① 五类各一条异常 → 汇总含五类计数与每类前 3 条；
  ② 全零 → 不发，也不写一条假通知；
  ③ 同日重跑 → 只发一条（deduped）；
  ④ 单类很多（20 条签到失败）→ 只列前 3、计数正确、正文不超限；
  ⑤ 通道不可用 → 标未送达并带原因；
  ⑥「一切正常也发」开关生效；
  ⑦ 到点判定（if_due）与作业入口的作业总览结论。

ZCode 数据目录一律用 tmp_path 伪造（conftest 已把默认定位指到空目录），测试进程绝不读真实的 ~/.zcode；
通知一律走 httpx.MockTransport 本地回放，不真实发送任何外部消息。
"""
import json
import os
from datetime import datetime, timedelta

# 本批自己的隔数据目录（与其它主题的 .testdata-* 并列）；外部已指定 AICTRL_DATA_DIR 时尊重外部值，
# 免得把整个进程的数据目录抢过去（conftest 也按这个顺序兜底）。
os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata-digest"))
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import Fake, jwt

from app import config, db, security
from app.db import init_db, reset_data
from app.services import backup_service, daily_digest, job_overview, notifier, settings
from app.services import zcode_provider_check
from app.services import task_service as ts

NOW = datetime(2026, 12, 28, 21, 5)          # 默认汇总时间 21:00 之后
DAY = NOW.date().isoformat()                 # 2026-12-28
PREV = (NOW.date() - timedelta(days=1)).isoformat()
DIGEST_EVENT = "daily_digest"


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    job_overview.reset()
    yield
    reset_data()
    job_overview.reset()


@pytest.fixture()
def clock(monkeypatch):
    """把「现在」固定在 2026-12-28 21:05（默认汇总时间已过）。"""
    now = {"t": NOW}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(config, "today", lambda: now["t"].date())
    return now


@pytest.fixture()
def hook(monkeypatch):
    """配好一个 Webhook 渠道并接到回放器上：所有通知都是本地回放，不联网。"""
    fake = Fake({("POST", "/digest"): [(200, {"ok": True})]})
    monkeypatch.setattr(notifier, "TRANSPORT", httpx.MockTransport(fake))
    settings.update({"webhook_url": "https://hooks.example.com/digest"})
    return fake


def add_account(alias="一号", platform="doubao", *, access_in_hours=720, issued_at=None):
    """一个账号：凭据里只有一个 accessToken（JWT），到期时间按 access_in_hours 造。"""
    exp = int(NOW.timestamp()) + int(access_in_hours * 3600)
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": "active",
        "credential_ref": security.encrypt(json.dumps({"accessToken": jwt(exp=exp)})),
        "created_at": db.now(), "credential_issued_at": issued_at or db.now()})


def seed_balance(account_id, balance=100):
    """前一天 + 当天各一条余额快照：账目自检「当天没动过钱」就是平账，不会刷成未知余额。"""
    for day in (PREV, DAY):
        db.insert("balance_snapshots", {"account_id": account_id, "day": day,
                                        "balance": balance, "source": "checkin", "ts": db.now()})


def add_checkin_failure(account_id, message="平台 503：服务暂时不可用"):
    db.insert("checkin_records", {"account_id": account_id, "checkin_date": DAY, "result": "failed",
                                  "detail_json": json.dumps({"message": message}, ensure_ascii=False),
                                  "started_at": db.now(), "finished_at": db.now()})


def add_backup_failure(error="磁盘已满（测试）"):
    db.insert("audit_logs", {"ts": db.now(), "username": "", "action": "backup.auto.failed",
                             "detail": json.dumps({"trigger": "scheduled", "ok": False, "error": error},
                                                   ensure_ascii=False), "ip": ""})


def make_fresh_backup(stamp="2026-12-28T20:30:00"):
    """一份真备份：备份这一类就不会因为「还没有备份 / 太旧」而多报一条。"""
    return backup_service.write_auto_backup(stamp)["filename"]


def _balance_line(at: datetime, provider_id: str, remaining: int) -> str:
    """ZCode 客户端日志里 billing/balance 那一行的形状（只放判定要用的字段）。"""
    obj = {"balanceCount": 1, "providerId": provider_id, "success": True,
           "balances": [{"show_name": "GLM-5.4", "total_units": 100_000_000, "used_units": 34_000_000,
                         "remaining_units": remaining}],
           "url": "https://zcode.z.ai/api/v1/zcode-plan/billing/balance"}
    stamp = at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    return f"[{stamp}] [info] [usage-stats] billing/balance 请求完成 {json.dumps(obj, ensure_ascii=False)}"


def make_zcode_live(tmp_path, monkeypatch, *, kind="individual-coding-plan", remaining=66_000_000):
    """一份「有 Start Plan 额度、连接方式却还是个人编程套餐」的 ZCode 数据目录（= 错位）。"""
    live = tmp_path / "zcode" / "v2"
    (live / "logs").mkdir(parents=True)
    (live / "setting.json").write_text(json.dumps({
        "providerFamilyDomain": "bigmodel",
        "providerFamilyConnectionSelections": {"bigmodel": {"kind": kind}}}), encoding="utf-8")
    (live / "provider_config.json").write_text(json.dumps({"config": {
        "defaultModelSelection": {"providerId": "account:bigmodel-start-plan", "modelId": "GLM-5.4"}}}),
        encoding="utf-8")
    (live / "logs" / f"{NOW:%Y-%m-%d}.log").write_text(
        _balance_line(NOW - timedelta(hours=1), "account:bigmodel-start-plan", remaining) + "\n", encoding="utf-8")
    monkeypatch.setattr(zcode_provider_check, "default_live_dir", lambda: live)
    return live


def digest_rows():
    return db.all("SELECT * FROM notifications WHERE event = ? ORDER BY id", (DIGEST_EVENT,))


def bullet_lines(text):
    return [line for line in text.splitlines() if line.startswith("·")]


# ---------------------------------------------------------------- ① 五类各一条
def test_one_anomaly_per_class_is_summarized_with_counts_and_top_items(tmp_path, monkeypatch, clock, hook):
    aid = add_account("过期号", access_in_hours=-2)    # 凭据已失效（accessToken 已过期、该平台不能自动续期）
    add_checkin_failure(aid)                        # 签到失败 1 条
    add_backup_failure()                            # 备份失败 1 条
    make_fresh_backup()                             # …但最近一份备份是好的，不额外多报
    make_zcode_live(tmp_path, monkeypatch)          # provider 错位 1 条
    # 账目这一类：只有一个「读不到余额」的未知余额（当天与基准日都没有快照）——不写快照就是它

    out = daily_digest.run(NOW)

    assert out["counts"] == {"credential": 1, "provider": 1, "ledger": 1, "checkin": 1, "backup": 1}
    assert out["total"] == 5 and out["status"] == "sent" and out["delivered"] is True
    assert "5 项待处理" in out["text"]
    for head in ("凭据：1 项", "provider 对齐：1 项", "账目：1 项", "签到：1 项", "备份：1 项"):
        assert head in out["text"], head
    # 每类的前 3 条都带账号 / 一句话原因 / 建议动作
    assert "过期号（豆包）" in out["text"] and "登录凭据已过期" in out["text"]
    assert "bigmodel 家族的连接方式错位" in out["text"] and "建议：" in out["text"]
    assert "读不到余额" in out["text"]
    assert "平台 503" in out["text"]
    assert "磁盘已满（测试）" in out["text"]
    rows = digest_rows()
    assert len(rows) == 1 and rows[0]["status"] == "sent" and rows[0]["dedup_key"] == f"daily_digest|{DAY}"
    assert len(hook.requests) == 1                     # 一条汇总只发一次，不是五条


# ---------------------------------------------------------------- ② 全零不打扰
def test_all_zero_sends_nothing_and_writes_no_notification(clock, hook):
    settings.update({"auto_backup_time": ""})        # 备份作业关掉：这一台机器还没有任何备份也不算异常
    out = daily_digest.run(NOW)

    assert out["total"] == 0 and out["status"] == "all_clear"
    assert out["sent"] is False and out["notified"] is False and out["text"] == ""
    assert digest_rows() == []                        # 连一条「什么都没发生」的假通知都不写
    assert hook.requests == []


# ---------------------------------------------------------------- ③ 同日重跑只发一条
def test_second_run_on_the_same_day_is_deduped(clock, hook):
    aid = add_account("失败号")
    seed_balance(aid)
    add_checkin_failure(aid)

    first = daily_digest.run(NOW)
    second = daily_digest.run(NOW + timedelta(minutes=30))

    assert first["status"] == "sent" and first["delivered"] is True
    assert second["status"] == "deduped" and second["delivered"] is True     # 之前那条确实发出去了
    assert len(digest_rows()) == 1 and len(hook.requests) == 1


# ---------------------------------------------------------------- ④ 单类很多：只列前 3
def test_many_failures_in_one_class_lists_only_top_three(clock, hook):
    settings.update({"auto_backup_time": ""})
    for index in range(20):
        aid = add_account(f"号{index:02d}")
        seed_balance(aid)                             # 账目保持平账，只留签到这一类异常
        add_checkin_failure(aid, message=f"平台 503（第 {index} 个）")

    out = daily_digest.run(NOW)

    assert out["counts"]["checkin"] == 20 and out["counts"]["ledger"] == 0
    assert "签到：20 项" in out["text"] and "只列前 3" in out["text"]
    shown = [line for line in bullet_lines(out["text"]) if "平台 503" in line]
    assert len(shown) == 3
    assert len(out["text"]) <= daily_digest.MAX_BODY_CHARS
    assert out["truncated"] is False                 # 3 条要完整列出来，不是靠截断凑数


# ---------------------------------------------------------------- ⑤ 通道不可用
def test_channel_unavailable_marks_undelivered_with_reason(clock):
    aid = add_account("失败号")
    seed_balance(aid)
    add_checkin_failure(aid)
    # 一个渠道都没配：汇总照样要把「没发出去」说清楚，不能静默
    out = daily_digest.run(NOW)

    assert out["status"] == "skipped" and out["delivered"] is False
    assert "没有配置通知渠道" in out["problem"]
    row = digest_rows()[0]
    assert row["status"] == "skipped" and "没有配置通知渠道" in row["error"]
    # 作业总览里这条作业是「失败」，不是「跑成功」
    assert ts.Scheduler._daily_digest_job()["ok"] is False
    assert job_overview.ledger.get("daily_digest")["status"] == "failed"


def test_channel_error_keeps_the_error_text(clock, monkeypatch):
    fake = Fake({("POST", "/digest"): [(500, "upstream boom")]})
    monkeypatch.setattr(notifier, "TRANSPORT", httpx.MockTransport(fake))
    settings.update({"webhook_url": "https://hooks.example.com/digest"})
    aid = add_account("失败号")
    seed_balance(aid)
    add_checkin_failure(aid)

    out = daily_digest.run(NOW)

    assert out["status"] == "failed" and out["delivered"] is False
    assert "HTTP 500" in out["problem"] or "500" in out["problem"]
    assert digest_rows()[0]["status"] == "failed" and digest_rows()[0]["error"]


# ---------------------------------------------------------------- ⑥ 一切正常也发
def test_always_send_switch_makes_an_all_clear_digest(clock, hook):
    settings.update({"auto_backup_time": "", "daily_digest_always": True})
    out = daily_digest.run(NOW)

    assert out["total"] == 0 and out["status"] == "sent" and out["delivered"] is True
    assert "一切正常" in out["title"] and "五项都是 0" in out["text"]
    assert len(digest_rows()) == 1 and digest_rows()[0]["level"] == "info"


def test_always_send_off_by_default(clock, hook):
    settings.update({"auto_backup_time": ""})
    assert settings.daily_digest_always() is False
    assert settings.public()["daily_digest_always"] is False
    assert daily_digest.run(NOW)["status"] == "all_clear"


# ---------------------------------------------------------------- ⑦ 到点判定与配置
def test_if_due_respects_time_and_switch(clock, hook):
    aid = add_account("失败号")
    seed_balance(aid)
    add_checkin_failure(aid)

    assert settings.daily_digest_time() == (21, 0)                 # 默认 21:00
    assert daily_digest.if_due(datetime(2026, 12, 28, 20, 59))["status"] == "not_due"
    assert digest_rows() == []
    assert daily_digest.if_due(NOW)["status"] == "sent"
    assert daily_digest.if_due(NOW + timedelta(hours=1))["status"] == "deduped"   # 同一天不重发

    settings.update({"daily_digest_time": ""})                    # 留空 = 关掉这个作业
    assert daily_digest.enabled() == (False, "每日汇总时间留空（关闭）")
    assert daily_digest.if_due(NOW)["status"] == "disabled"
    assert settings.public()["daily_digest_time"] == ""


def test_time_setting_is_normalized_and_validated():
    assert settings.update({"daily_digest_time": "7:5"})["daily_digest_time"] == "07:05"
    assert settings.daily_digest_time() == (7, 5)
    with pytest.raises(ValueError):
        settings.update({"daily_digest_time": "25:00"})
    with pytest.raises(ValueError):
        settings.update({"daily_digest_always": "true"})          # 布尔开关只认真正的布尔值


def test_message_is_cut_to_one_screen_when_everything_is_broken(tmp_path, monkeypatch, clock, hook):
    """五类都塞满：正文必须 ≤ 1200 字，五类的计数都还在（不能为了让正文变小就把某一类省略掉）。"""
    make_zcode_live(tmp_path, monkeypatch)
    add_backup_failure()
    for index in range(6):
        aid = add_account(f"号{index}", access_in_hours=-2)       # 凭据已失效（6 条）
        add_checkin_failure(aid, message="平台 503：服务暂时不可用，请稍后再试" * 2)
    out = daily_digest.run(NOW)

    assert out["counts"]["credential"] == 6 and out["counts"]["checkin"] == 6
    assert len(out["text"]) <= daily_digest.MAX_BODY_CHARS
    for head in ("凭据：6 项", "provider 对齐：1 项", "账目：6 项", "签到：6 项", "备份：1 项"):
        assert head in out["text"], head
    assert len(bullet_lines(out["text"])) <= 5 * daily_digest.TOP_N


def test_fit_drops_the_least_important_bullets_and_says_where_to_look():
    """正文超长时的唯一处理口径：先撤后面的「· 待办」行，再补一句「已截断，去面板看」。"""
    title = "每日异常汇总 · 12-28 周一：99 项待处理"
    rows = [("header", "凭据：99 项（已失效 99，只列前 3）")]
    rows += [("bullet", "· " + "号" * 40 + "：原因很长" * 8 + " —— 建议：重新登录") for _ in range(24)]

    lines, truncated = daily_digest._fit(title, rows)

    assert truncated is True and lines[-1] == daily_digest.TRUNCATE_NOTE
    assert sum(len(line) + 1 for line in lines) + len(title) + 1 <= daily_digest.MAX_BODY_CHARS
    assert lines[0].startswith("凭据：99 项")        # 计数那一行永远留着，先撤的是明细


def test_checkin_section_keeps_free_plan_skipped_out_of_failures(clock):
    """Qoder 免费套餐 skipped 不是失败：不进失败计数、不列待办，也不污染平台分布。"""
    aid = add_account("免费号", platform="qoder")
    db.insert("checkin_records", {
        "account_id": aid, "checkin_date": DAY, "result": "skipped", "code": "free_plan",
        "detail_json": json.dumps({"message": "Qoder 免费套餐（Free）不适用每日签到，已跳过"}, ensure_ascii=False),
        "started_at": db.now(), "finished_at": db.now()})
    sec = daily_digest._checkin_section(NOW, DAY)
    assert (sec["count"], sec["failed"], sec["needs_you"], sec["waiting"]) == (0, 0, 0, 0)
    assert sec["items"] == [] and sec["platforms"] == {} and sec["detail"] == ""
