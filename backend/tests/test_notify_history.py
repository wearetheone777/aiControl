"""通知历史 + 失败重投（幂等 / 未送达必带原因 / 渠道不可用显式失败）。

验收口径：
  ① 历史按时间倒序，可按渠道 / 状态 / 时间窗口筛选，默认最近 200 条；没有记录返回空数组。
  ② 失败记录重投成功后状态改成 sent，并留审计（运行日志可查）。
  ③ 重复重投幂等：同一记录只发一次；并发认领时第二个请求直接回「进行中」。
  ④ 未送达的记录（failed / skipped / pending / sending）一定有原因，绝不会写成 sent。
  ⑤ 渠道不可用 → 明确回失败（不是静默跳过），且记录仍是可再次重投的状态。
  ⑥ 没有记录时返回空数组，不报错。
另外两条是顺手修的吞异常回归：续期失败告警发不出去、自动重发自己出错，都必须留痕。
全部本地回放（helpers.Fake + httpx.MockTransport）：不发真实消息，不碰 backend/data。
"""
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-notify")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import Fake
from starlette.testclient import TestClient

from app import db
from app.db import init_db, reset_data
from app.main import app
from app.services import notifier, runlog
from app.services import settings as st

HOOK = "https://hooks.example.com/aic"
MSG = notifier.message("标题", ["一行内容"], "warn")


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


@pytest.fixture()
def wire(monkeypatch):
    """通知渠道的 HTTP 接到回放器上；同步重试的等待归零，免得测试真睡一秒。"""
    monkeypatch.setattr(notifier, "RETRY_DELAY", 0)

    def setup(routes):
        fake = Fake(routes)
        monkeypatch.setattr(notifier, "TRANSPORT", httpx.MockTransport(fake))
        return fake

    return setup


def seed(title, *, channel="webhook", status="sent", error="", sent_at="2026-12-28 09:00:00", **extra):
    return db.insert("notifications", {
        "channel": channel, "level": "warn", "title": title, "payload": f"{title}\n正文一行",
        "status": status, "error": error, "event": "test", "dedup_key": f"k-{title}",
        "sent_at": sent_at, **extra})


def row(row_id):
    return db.one("SELECT * FROM notifications WHERE id = ?", (row_id,))


def failed_row(wire):
    """造一条真的发送失败记录：渠道回 500（首发 + 同步重试各一次）。"""
    st.update({"webhook_url": HOOK})
    wire({("POST", "/aic"): [(500, "boom")]})
    out = notifier.channel("webhook").deliver(MSG, event="test")
    assert out["status"] == "failed"
    return db.scalar("SELECT id FROM notifications ORDER BY id DESC LIMIT 1")


# ---------------------------------------------------------------- ① 历史：倒序 + 筛选
def test_history_newest_first_and_filterable(client):
    seed("旧", channel="feishu", sent_at="2026-12-01T10:00:00.000000")
    seed("中", channel="webhook", sent_at="2026-12-02T10:00:00.000000")
    seed("新", channel="feishu", sent_at="2026-12-03T10:00:00.000000")
    seed("失败", channel="webhook", status="failed", error="HTTP 500：boom",
         sent_at="2026-12-04T10:00:00.000000")
    seed("跳过", channel="bark", status="skipped", error="Bark未配置", sent_at=None)

    rows = client.get("/api/notify").json()
    assert [r["title"] for r in rows] == ["跳过", "失败", "新", "中", "旧"]          # 新的在前
    stamps = [r["sent_at"] for r in rows if r["sent_at"]]
    assert stamps == sorted(stamps, reverse=True)                                  # 时间倒序
    for item in rows:                                                              # 每行都有要的字段
        assert {"title", "channel", "status", "reason", "summary", "dedup_key", "sent_at"} <= set(item)

    got = lambda params: [r["title"] for r in client.get("/api/notify", params=params).json()]  # noqa: E731
    assert got({"channel": "feishu"}) == ["新", "旧"]
    assert got({"status": "failed"}) == ["失败"]
    assert got({"status": "undelivered"}) == ["跳过", "失败"]
    assert got({"since": "2026-12-02"}) == ["失败", "新", "中"]
    assert got({"until": "2026-12-02T23:59"}) == ["中", "旧"]
    assert got({"since": "2026-12-02T00:00", "until": "2026-12-03"}) == ["新", "中"]
    # 条件不认识就 422，不静默当没筛
    for bad in ({"status": "snet"}, {"channel": "没这个渠道"}, {"since": "昨天"}, {"until": "2026-13-01"}):
        assert client.get("/api/notify", params=bad).status_code == 422, bad


def test_history_without_records_is_an_empty_array(client):
    assert client.get("/api/notify").json() == []
    for params in ({"channel": "webhook"}, {"status": "failed"}, {"since": "2020-01-01"}):
        assert client.get("/api/notify", params=params).json() == [], params


# ---------------------------------------------------------------- ② 重投成功 + 审计
def test_resend_marks_sent_and_writes_audit(client, wire):
    assert runlog.install()
    row_id = failed_row(wire)
    fake = wire({("POST", "/aic"): [(200, {"ok": True})]})
    r = client.post("/api/notify/resend", json={"id": row_id}).json()
    assert (r["ok"], r["message"]) == (True, "已重发")
    after = row(row_id)
    assert (after["status"], after["error"]) == ("sent", "")
    assert after["retry_at"] is None and after["sent_at"]
    assert len(fake.requests) == 1
    said = [line["message"] for line in runlog.read(q="通知重投", limit=20)["lines"]]
    assert any(f"#{row_id}" in text for text in said), said      # 审计留痕


# ---------------------------------------------------------------- ③ 幂等
def test_resend_twice_only_sends_once(client, wire):
    row_id = failed_row(wire)
    fake = wire({("POST", "/aic"): [(200, {"ok": True})]})
    first = client.post("/api/notify/resend", json={"id": row_id}).json()
    second = client.post("/api/notify/resend", json={"id": row_id}).json()
    assert first["ok"] is True
    assert (second["ok"], second["message"]) == (False, "已送达，无需重发")
    assert len(fake.requests) == 1                                # 只发一次
    assert row(row_id)["status"] == "sent"
    # 并发：已被另一路认领（status=sending）时不再发，也不谎称成功
    busy = seed("重投中", status="sending", sent_at=db.now())
    third = client.post("/api/notify/resend", json={"id": busy}).json()
    assert third["ok"] is False and "进行中" in third["message"]
    assert len(fake.requests) == 1
    # 认领超时（进程崩在中间留下的 sending）可以再认领一次
    stale = seed("卡住的", status="sending", sent_at="2026-12-01T00:00:00.000000")
    fourth = client.post("/api/notify/resend", json={"id": stale}).json()
    assert fourth["ok"] is True and len(fake.requests) == 2


# ---------------------------------------------------------------- ④ 未送达必带原因
def test_undelivered_always_has_reason_and_never_looks_sent(client, wire):
    # 渠道回 200 但业务错误码：这就是没发出去，不能记成 sent
    st.update({"feishu_webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/abc"})
    wire({("POST", "/open-apis/bot/v2/hook/abc"): [(200, {"code": 19021, "msg": "sign match fail"})]})
    out = notifier.channel("feishu").deliver(MSG, event="test")
    assert out["status"] == "failed" and "sign match fail" in out["message"]
    # 没配置渠道 → skipped，也要有原因
    st.update({"bark_url": ""})
    assert notifier.channel("bark").deliver(MSG, event="test")["status"] == "skipped"
    # 写入口自己兜底：渠道抛了没有说明的错，库里也得有原因
    notifier._record("webhook", notifier.message("空原因", ["一行"]), "failed", "", "")
    rows = client.get("/api/notify").json()
    assert rows
    for item in rows:
        assert item["delivered"] is (item["status"] == "sent")
        if item["delivered"]:
            assert item["reason"] == ""
        else:
            assert item["reason"].strip(), item
    for stored in db.all("SELECT status, error FROM notifications"):
        if stored["status"] in ("failed", "skipped"):
            assert stored["error"].strip(), stored


# ---------------------------------------------------------------- ⑤ 渠道不可用：明确失败且仍可重投
def test_unavailable_channel_fails_explicitly_and_stays_resendable(client, wire):
    row_id = failed_row(wire)
    st.update({"webhook_url": ""})                       # 渠道被关掉
    fake = wire({("POST", "/aic"): [(200, {"ok": True})]})
    r = client.post("/api/notify/resend", json={"id": row_id}).json()
    assert r["ok"] is False and "未配置" in r["message"]
    assert len(fake.requests) == 0
    after = row(row_id)
    assert after["status"] == "skipped" and "未配置" in after["error"]
    item = next(x for x in client.get("/api/notify").json() if x["id"] == row_id)
    assert item["delivered"] is False and "未配置" in item["reason"]
    # 补好渠道后还能再重投：一次「渠道不可用」的重投不能把记录变成永远不能再重投
    st.update({"webhook_url": HOOK})
    fake = wire({("POST", "/aic"): [(200, {"ok": True})]})
    again = client.post("/api/notify/resend", json={"id": row_id}).json()
    assert again["ok"] is True and row(row_id)["status"] == "sent" and len(fake.requests) == 1


# ---------------------------------------------------------------- 顺手修的吞异常
def test_renew_failure_alert_error_is_not_swallowed(monkeypatch):
    """凭据续期失败告警发不出去时必须留痕：以前是 except Exception: pass，面板什么都看不到。"""
    from app.services import credential_service as creds

    assert runlog.install()

    def boom(*args, **kwargs):
        raise RuntimeError("notifier 内部炸了")

    monkeypatch.setattr(notifier, "emit", boom)
    creds._notify_renew_failures({"id": 1, "alias": "一号", "platform": "doubao"}, 3, {"message": "HTTP 401"},
                                 "2026-12-01")
    said = [line["message"] for line in runlog.read(q="续期失败", limit=20)["lines"]]
    assert any("没发出去" in text for text in said), said


def test_auto_retry_error_is_logged(monkeypatch):
    """自动重发自己出错也要留痕：以前只把计数器 +1，面板上看不出为什么这条一直没发出去。"""
    assert runlog.install()
    row_id = seed("排队待重发", status="failed", error="HTTP 500：boom", retry_at="2020-01-01T00:00:00.000000")

    def boom(*args, **kwargs):
        raise RuntimeError("重发时库被锁住了")

    monkeypatch.setattr(notifier, "resend_failed", boom)
    out = notifier.retry_due()
    assert out["checked"] == 1 and out["failed"] == 1
    said = [line["message"] for line in runlog.read(q="自动重发", limit=20)["lines"]]
    assert any(f"#{row_id}" in text for text in said), said
