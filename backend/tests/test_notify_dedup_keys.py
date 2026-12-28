"""告警去重键的两处「永不发」缺陷（本批附带修）：去重键里少一个日期，等于把这条告警永久消掉。

盘点结论（2026-12-28，逐个 emit 点看 dedup_key）：
  · gateway_blocked：键只有池名（「gateway_blocked:workbuddy」）——同一个池第一次被风控拦截之后就永久
    被去重，第二天再被拦也没人知道。改成「池|日期」：同一个池每天最多一条。
  · cred_expiry_renew_fail：键是「账号|次数档|失败结果」，没有日期——连续失败计数的档位（1 / 2 / many）
    用过一次就被永久占住；账号恢复一次之后下次再坏，同样档位的告警再也发不出去。改成再带日期：
    同一档位每天最多一条（既不刷屏，也不会永不发）。
  · 其余 emit 点复核过、不动：gateway_empty / gateway_recovered 走默认「事件|账号|日期」；
    backup:ok:日期 / backup:cleanup:日期 自带日期；cred_expiring 按「账号 + 剩余天数档」故意只报一次
    （注释写明了「越临近越提醒，但不天天刷屏」）；expire_* 靠 point_expiries.notified_flags 做幂等，
    所以 dedup_key 故意留空；quota_card 是人手点的一次性卡片。

测试口径：本地回放（httpx.MockTransport），两天各触发一次同一件事 → 必须各发一条；同一天重复触发 → 只一条。
"""
import json
import os
from datetime import datetime

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata-digest"))
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import Fake, jwt

from app import config, db, security
from app.db import init_db, reset_data
from app.gateway import server as gw_server
from app.services import credential_service, credential_watch, notifier, settings

DAY1 = datetime(2026, 12, 28, 10, 0)
DAY2 = datetime(2026, 12, 29, 10, 0)


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def clock(monkeypatch):
    now = {"t": DAY1}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(config, "today", lambda: now["t"].date())
    return now


@pytest.fixture()
def hook(monkeypatch):
    fake = Fake({("POST", "/digest"): [(200, {"ok": True})]})
    monkeypatch.setattr(notifier, "TRANSPORT", httpx.MockTransport(fake))
    settings.update({"webhook_url": "https://hooks.example.com/digest"})
    return fake


def rows(event):
    return db.all("SELECT * FROM notifications WHERE event = ? ORDER BY id", (event,))


def renew_fail_rows():
    return db.all("SELECT * FROM notifications WHERE dedup_key LIKE 'cred_expiry_renew_fail|%' ORDER BY id")


# ---------------------------------------------------------------- ① 网关风控拦截
def test_gateway_blocked_alerts_once_a_day_not_once_ever(hook, clock):
    gw_server._alert("workbuddy", 7, "gateway_blocked", "11128：上游按请求指纹拦截")
    gw_server._alert("workbuddy", 7, "gateway_blocked", "11128：上游按请求指纹拦截")
    assert len(rows("gateway_blocked")) == 1                 # 同一个池、同一天：只一条（不刷屏）

    clock["t"] = DAY2                                        # 第二天又被拦：必须重新告警
    gw_server._alert("workbuddy", 7, "gateway_blocked", "11128：上游按请求指纹拦截")
    sent = rows("gateway_blocked")
    assert len(sent) == 2 and sent[-1]["status"] == "sent"
    assert f"{DAY2:%Y-%m-%d}" in sent[-1]["dedup_key"] and "workbuddy" in sent[-1]["dedup_key"]
    assert len(hook.requests) == 2


# ---------------------------------------------------------------- ② 续期连续失败
def add_renewable_account(alias="要续的号"):
    """trae 账号：accessToken 已过期、refreshToken 还在有效期内 → 可自动续期（状态：即将到期）。"""
    now_ts = int(DAY1.timestamp())
    cred = {"accessToken": jwt(exp=now_ts - 3600), "refreshToken": jwt(exp=now_ts + 30 * 86400)}
    return db.insert("accounts", {
        "platform": "trae", "alias": alias, "status": "active",
        "credential_ref": security.encrypt(json.dumps(cred)),
        "created_at": db.now(), "credential_issued_at": db.now()})


def clear_backoff(account_id):
    """清掉退避时间：下一次 run 才会真的再试一次（不退避的用例由真实的 renew_retry_at 挡住）。"""
    db.update("accounts", account_id, {"renew_retry_at": None})


def test_renew_failure_alert_repeats_on_a_later_day(hook, clock, monkeypatch):
    account_id = add_renewable_account()
    monkeypatch.setattr(credential_service, "refresh_account",
                        lambda _aid, **_kw: {"ok": False, "result": "failed", "code": "500",
                                             "message": "上游 500：服务暂时不可用"})

    for _ in range(int(credential_service.RENEW_FAIL_NOTIFY_THRESHOLD)):
        clear_backoff(account_id)
        credential_watch.run(auto_renew=True, notify=True)
    first = renew_fail_rows()
    assert len(first) == 1, [row["dedup_key"] for row in first]        # 到达阈值时提醒一次
    assert "many" in first[0]["dedup_key"]

    clear_backoff(account_id)                                         # 同一天再失败一次：不再重复
    credential_watch.run(auto_renew=True, notify=True)
    assert len(renew_fail_rows()) == 1

    clock["t"] = DAY2                                                 # 第二天还在连续失败：要能再报一次
    clear_backoff(account_id)
    credential_watch.run(auto_renew=True, notify=True)
    again = renew_fail_rows()
    assert len(again) == 2, [row["dedup_key"] for row in again]
    assert again[-1]["status"] == "sent" and f"{DAY2:%Y-%m-%d}" in again[-1]["dedup_key"]
