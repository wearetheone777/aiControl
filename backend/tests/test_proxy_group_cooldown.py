"""F42 补 关联风控冷却按出口分组：账号被平台判为受限时，同平台、同一代理出口的兄弟账号在网关选号里避让一段。

全部是本地回放，不打真实接口：代理只登记地址、不联网；平台响应用 helpers.Fake（httpx.MockTransport）
或假的 httpx.AsyncClient；账号受限靠回放 403 / 11140 触发。
"""
import json
import os
import time
from datetime import timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import Fake
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.gateway import pool
from app.gateway import config as gw
from app.gateway import server as gw_server
from app.main import app
from app.services import backup_service, channel_service, checkin_service as cs, proxy_service, runlog
from app.services import settings as st

PROXY_URL = "http://user:proxy-pass@127.0.0.1:8888"
# 网关上游用的凭据（带到期时间，选号按它排）；签到适配器的凭据不带到期时间，否则它会先去续期令牌
WB_CRED = {"accessToken": "at-1", "refreshToken": "rt-1", "uid": "u-10002000", "domain": "www.codebuddy.cn",
           "expiresAt": time.time() + 3600}
WB_CHECKIN_CRED = {"accessToken": "a1", "refreshToken": "r1", "uid": "u1", "domain": "codebuddy.cn"}
WB_STATUS = ("POST", "/v2/billing/meter/checkin-activity-status")
WB_CLAIM = ("POST", "/v2/billing/meter/daily-checkin")
WB_RESOURCE = ("POST", "/billing/meter/get-user-resource-summary")
WB_OPEN = {"code": 0, "data": {"active": True, "today_checked_in": False, "daily_credit": 100}}


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    pool._reset()
    yield
    reset_data()
    pool._reset()


def proxy(label="出口"):
    return proxy_service.create({"label": label, "url": PROXY_URL})["id"]


def account(alias="号", platform="workbuddy", proxy_id=None, status="active", owner_id=None, cred=None):
    data = {"platform": platform, "alias": alias, "status": status,
            "credential_ref": security.encrypt(json.dumps(WB_CRED if cred is None else cred)),
            "created_at": db.now()}
    if proxy_id is not None:
        data["proxy_id"] = proxy_id
    if owner_id is not None:
        data["owner_id"] = owner_id
    return db.insert("accounts", data)


def mock_account(alias="模拟号", proxy_id=None):
    """Mock 适配器的账号：probe 不发网络请求，测活用例用它。"""
    return account(alias, proxy_id=proxy_id, cred={"mock": True, "points": 500})


def candidates():
    return [item["id"] for item in pool.candidates("workbuddy")]


def three_on_one_exit():
    """同一个出口上的三个账号：一个出事、两个兄弟。"""
    pid = proxy()
    return pid, account("出事的号", proxy_id=pid), account("兄弟甲", proxy_id=pid), account("兄弟乙", proxy_id=pid)


# ---------------------------------------------------------------- 分组口径
def test_siblings_on_the_same_exit_enter_group_cooldown():
    pid, trigger, brother, sister = three_on_one_exit()
    assert candidates() == [trigger, brother, sister]
    sticky = {"account_id": brother, "pool": "workbuddy", "until": pool._now() + 300}
    pool._load()["sticky"]["s-1"] = dict(sticky)
    pool._save()
    assert pool._usable(sticky, "workbuddy", None) is True

    out = proxy_service.on_restricted(trigger, "account restricted")
    assert out == {"by": trigger, "platform": "workbuddy", "proxy_id": pid, "minutes": 30,
                   "armed": [brother, sister], "covered": [brother, sister]}
    # 触发账号自己不挂关联冷却（它有自己的账号级冷却 / 受限状态）；兄弟账号带着原因、倒计时和分组信息
    assert pool.group_state(trigger) == {} and pool.account_ready(trigger) == (True, 0.0)
    entry = pool.group_state(brother)
    assert (entry["by"], entry["proxy_id"], entry["platform"]) == (trigger, pid, "workbuddy")
    assert entry["reason"] == f"关联冷却：同出口账号 #{trigger} 受限"
    for sibling in (brother, sister):
        ready, wait = pool.account_ready(sibling)
        assert ready is False and 0 < wait <= 30 * 60
    # 选号：候选里只剩触发账号；粘在兄弟账号上的会话不再回到它
    assert candidates() == [trigger]
    assert pool._usable(sticky, "workbuddy", None) is False
    assert pool.pick("workbuddy", session_key="s-1")["id"] == trigger


def test_other_platform_and_direct_accounts_are_untouched():
    pid = proxy()
    trigger = account("出事的号", proxy_id=pid)
    direct = account("直连号")                                        # 没绑代理：本机直连
    other = account("别的平台同代理", platform="trae", proxy_id=pid)    # 同一个代理，不同平台
    disabled = account("停用的兄弟", proxy_id=pid, status="disabled")
    trashed = account("回收站的兄弟", proxy_id=pid)
    db.update("accounts", trashed, {"status": "deleted", "deleted_at": db.now()})

    proxy_service.on_restricted(trigger)
    for untouched in (trigger, direct, other, disabled, trashed):
        assert pool.group_state(untouched) == {}
    assert pool.account_ready(direct) == (True, 0.0) and pool.account_ready(other) == (True, 0.0)

    # 直连账号自己被判受限也不归组：本机直连就是用户自己的网络，一个号受限就全停等于整体不可用
    assert proxy_service.on_restricted(direct)["skipped"] == "direct"
    assert pool._load()["group"] == {}
    # 同平台同出口但没有别的启用账号：无事可做
    lone_pid = proxy("独享出口")
    lone = account("独享的号", proxy_id=lone_pid)
    assert proxy_service.on_restricted(lone)["skipped"] == "no_siblings"
    assert proxy_service.on_restricted(99999)["skipped"] == "missing"


def test_disabled_or_expired_proxy_does_not_group():
    pid = proxy()
    trigger, brother = account("出事的号", proxy_id=pid), account("兄弟", proxy_id=pid)

    proxy_service.update(pid, {"enabled": False})                   # 停用 = 两个账号此刻都是直连
    assert proxy_service.on_restricted(trigger)["skipped"] == "direct"
    assert pool.account_ready(brother) == (True, 0.0)

    yesterday = (config.today() - timedelta(days=1)).isoformat()
    proxy_service.update(pid, {"enabled": True, "expires_at": yesterday})   # 过期同理
    assert proxy_service.on_restricted(trigger)["skipped"] == "direct"
    assert pool._load()["group"] == {}

    proxy_service.update(pid, {"expires_at": None})                 # 代理重新生效后，同一次受限才归组
    assert proxy_service.on_restricted(trigger)["armed"] == [brother]
    assert pool.account_ready(brother)[0] is False


def test_setting_default_range_off_switch_and_backup():
    assert proxy_service.cooldown_minutes() == 30 and st.public()["proxy_group_cooldown_minutes"] == 30
    with pytest.raises(ValueError, match="必须是整数"):
        st.update({"proxy_group_cooldown_minutes": "30"})
    for bad in (-1, 7 * 1440 + 1):
        with pytest.raises(ValueError, match="取值范围"):
            st.update({"proxy_group_cooldown_minutes": bad})

    st.update({"proxy_group_cooldown_minutes": 10})
    assert proxy_service.cooldown_minutes() == 10 and st.public()["proxy_group_cooldown_minutes"] == 10
    pid, trigger, brother, sister = three_on_one_exit()
    proxy_service.on_restricted(trigger)
    ready, wait = pool.account_ready(brother)
    assert ready is False and 0 < wait <= 10 * 60

    st.update({"proxy_group_cooldown_minutes": 0})                  # 0 = 关闭
    assert proxy_service.cooldown_minutes() == 0
    # 已经挂着的关联冷却不被设置追溯清除：到点自动恢复，或者在面板上手动解除
    assert pool.group_state(sister)["by"] == trigger and pool.account_ready(sister)[0] is False
    pool.revive_account(brother)
    assert pool.account_ready(brother)[0] is True and pool.account_ready(sister)[0] is True
    # 关闭之后不再新挂
    assert proxy_service.on_restricted(trigger)["skipped"] == "disabled"
    assert pool._load()["group"] == {} and pool.account_ready(sister)[0] is True

    # 进备份：和其它整数设置项一样
    st.update({"proxy_group_cooldown_minutes": 45})
    envelope = backup_service.export("backup-pass", include_credentials=False)
    reset_data()
    backup_service.import_backup(envelope, "backup-pass", "replace")
    assert proxy_service.cooldown_minutes() == 45


# ---------------------------------------------------------------- 到期、解除、测活、持久化
def test_group_cooldown_expires_on_its_own(monkeypatch):
    _, trigger, brother, sister = three_on_one_exit()
    proxy_service.on_restricted(trigger)
    real_now = pool._now
    monkeypatch.setattr(pool, "_now", lambda: real_now() + 29 * 60)
    assert pool.account_ready(brother)[0] is False                  # 还没到点
    monkeypatch.setattr(pool, "_now", lambda: real_now() + 31 * 60)
    assert pool.account_ready(brother) == (True, 0.0) and pool.group_state(sister) == {}
    assert candidates() == [trigger, brother, sister]


def test_revive_releases_the_whole_group():
    pid, trigger, brother, sister = three_on_one_exit()
    pool.on_upstream_error("workbuddy", trigger, 403, "11140")      # 触发账号自己冷 24 小时，兄弟进关联冷却
    assert pool.account_ready(brother)[0] is False and pool.account_ready(sister)[0] is False

    # 对兄弟之一点「解除冷却」：整组一起放回，触发账号自己的账号级冷却不动
    out = pool.revive_account(brother)
    assert out["ok"] is True and out["changed"] is True and out["released"] == [brother, sister]
    assert "同出口 2 个账号" in out["message"] and "解除" in out["message"]
    assert pool.account_ready(brother)[0] is True and pool.account_ready(sister)[0] is True
    assert pool._load()["group"] == {}
    assert pool.account_ready(trigger)[0] is False

    # 对触发账号点「解除冷却」：它带出的关联冷却一起解除
    pool.on_upstream_error("workbuddy", trigger, 403, "11140")
    assert pool.group_state(sister)["by"] == trigger
    out = pool.revive_account(trigger)
    assert out["changed"] is True and out["released"] == [brother, sister]
    assert "同出口 2 个账号" in out["message"] and pool.account_ready(trigger) == (True, 0.0)
    assert pool._load()["group"] == {}
    again = pool.revive_account(sister)
    assert again["changed"] is False and again["released"] == [] and "没有冷却" in again["message"]


def test_probe_success_clears_only_its_own_group_cooldown(monkeypatch):
    pid = proxy()
    trigger = account("出事的号", proxy_id=pid)
    brother, sister = mock_account("兄弟", proxy_id=pid), mock_account("姐妹", proxy_id=pid)
    proxy_service.on_restricted(trigger)

    # 手动测活通过：只放回它自己，兄弟的照旧（这个账号好了不代表出口就没事了）
    out = pool.probe_account(brother)
    assert out["ok"] is True and out["result"] == "ok" and out["changed"] is True
    assert "解除冷却" in out["message"]
    assert pool.account_ready(brother) == (True, 0.0)
    assert pool.group_state(sister)["by"] == trigger and pool.account_ready(sister)[0] is False

    # 自动测活不去碰关联冷却：主动去撞一个刚出过事的出口没有意义
    probed = []
    monkeypatch.setattr(pool, "_probe_one", lambda row, transport=None: probed.append(int(row["id"])) or "ok")
    assert pool.recovery_candidates() == []
    assert pool.sweep_probe()["checked"] == 0 and probed == []
    assert pool.group_state(sister)["by"] == trigger

    # 测活结论是受限：账号标成受限，并以它为触发者重新计一段（以最新的为准）。
    # 此刻同出口的启用账号是出事的号（它只被 on_restricted 触发过，状态还是 active）和刚放回的兄弟
    monkeypatch.setattr(pool, "_probe_one", lambda row, transport=None: "restricted")
    out = pool.probe_account(sister)
    assert out["result"] == "restricted"
    assert db.one("SELECT status FROM accounts WHERE id = ?", (sister,))["status"] == "restricted"
    assert pool.group_state(brother)["by"] == sister and pool.account_ready(brother)[0] is False


def test_group_cooldown_survives_a_restart():
    _, trigger, brother, sister = three_on_one_exit()
    proxy_service.on_restricted(trigger)
    pool._reset()
    assert pool.account_ready(brother)[0] is False                  # 状态在库里，重启不丢
    assert pool.group_state(sister)["by"] == trigger
    assert candidates() == [trigger]


# ---------------------------------------------------------------- 不续时、不该触发的
def test_same_trigger_does_not_extend_the_countdown(monkeypatch):
    pid = proxy()
    trigger, second = account("出事的号", proxy_id=pid), account("后来出事的号", proxy_id=pid)
    brother = account("兄弟", proxy_id=pid)
    proxy_service.on_restricted(trigger)
    first_until = pool.group_state(brother)["until"]

    # 网关里一次受限先后经过 on_upstream_error 和 _mark：两处都触发，倒计时不续
    pool.on_upstream_error("workbuddy", trigger, 403, "11140", message="账号存在异常行为，已被限制使用")
    gw_server._mark(trigger, "restricted", "账号存在异常行为，已被限制使用")
    assert db.one("SELECT status FROM accounts WHERE id = ?", (trigger,))["status"] == "restricted"
    assert pool.group_state(brother)["until"] == first_until
    assert pool.group_state(second)["by"] == trigger                # second 也是 trigger 的兄弟，一起在避让
    assert proxy_service.on_restricted(trigger) == {
        "by": trigger, "platform": "workbuddy", "proxy_id": pid, "minutes": 30,
        "armed": [], "covered": [second, brother]}

    # 没到期：时钟往前走也不续
    real_now = pool._now
    monkeypatch.setattr(pool, "_now", lambda: real_now() + 10 * 60)
    assert proxy_service.on_restricted(trigger)["armed"] == []
    assert pool.group_state(brother)["until"] == first_until

    # 别的账号触发：新的证据，以最新的为准（倒计时重新算、原因换成新的触发账号）
    later = proxy_service.on_restricted(second)
    assert later["armed"] == [brother]
    assert pool.group_state(brother)["by"] == second and pool.group_state(brother)["until"] > first_until
    # 同一个新触发者再判一次：同样不续
    assert proxy_service.on_restricted(second)["armed"] == []
    second_until = pool.group_state(brother)["until"]

    # 到期之后再收到受限判定：算新的证据，重新起一段
    monkeypatch.setattr(pool, "_now", lambda: real_now() + 60 * 60)
    assert pool.account_ready(brother)[0] is True
    assert proxy_service.on_restricted(second)["armed"] == [brother]
    assert pool.group_state(brother)["until"] > second_until and pool.account_ready(brother)[0] is False


def test_auth_rate_limit_balance_and_other_errors_never_trigger():
    pid = proxy()
    trigger, brother = account("出事的号", proxy_id=pid), account("兄弟", proxy_id=pid)
    pool.on_upstream_error("workbuddy", trigger, 401, "12153")
    gw_server._mark(trigger, "expired", "token expired")
    pool.on_upstream_error("workbuddy", trigger, 429, "429", retry_after=120)
    pool.on_upstream_error("workbuddy", trigger, 429, "429", retry_after=120, model="wb")
    pool.on_upstream_error("workbuddy", trigger, 402, "balance", balance_exhausted=True)
    pool.on_upstream_error("workbuddy", trigger, 404, "model_unregistered")
    pool.on_upstream_error("workbuddy", trigger, 404, "not_found")
    pool.on_upstream_error("workbuddy", trigger, 500, "500")
    pool.on_upstream_error("workbuddy", trigger, 599, "empty")
    # 11128 是整池冷却（渠道指纹拦截），不是账号受限，不按出口分组
    pool.on_upstream_error("workbuddy", trigger, 403, "11128", 0, "request illegal")
    assert pool._load()["group"] == {} and pool.account_ready(brother) == (True, 0.0)
    row = db.one("SELECT * FROM accounts WHERE id = ?", (trigger,))
    cs.mark_status(row, "expired", "登录态失效")
    assert pool._load()["group"] == {}


def test_log_line_carries_only_conclusion_fields(monkeypatch):
    pid, trigger, brother, sister = three_on_one_exit()
    lines = []
    monkeypatch.setattr(runlog, "info", lambda source, message: lines.append((source, message)))
    proxy_service.on_restricted(trigger, "restricted, token=abcSecretValue1234567890")
    assert lines == [("proxy", f"账号 #{trigger}（workbuddy）被平台判为受限：同出口 2 个账号进入关联冷却 30 分钟；"
                              "平台返回：restricted, token=***")]
    for secret in (PROXY_URL, "proxy-pass", "abcSecretValue1234567890", "兄弟甲"):
        assert secret not in lines[0][1]
    # 不续时的重复触发、没有归组的触发都不记日志
    proxy_service.on_restricted(trigger)
    proxy_service.on_restricted(account("直连号"))
    assert len(lines) == 1


# ---------------------------------------------------------------- 多用户
def test_group_cooldown_stays_within_its_owner_in_multi_mode(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    with db.owner_scope(1):
        p1 = proxy("用户一的出口")
        trigger = account("一·出事", proxy_id=p1, owner_id=1)
        brother = account("一·兄弟", proxy_id=p1, owner_id=1)
        direct = account("一·直连", owner_id=1)
    with db.owner_scope(2):
        p2 = proxy("用户二的出口")
        theirs = account("二·自己的出口", proxy_id=p2, owner_id=2)
        # 故意绕过绑定校验：别的用户的账号指向了同一个代理 id。没有按 owner 重新绑定的话它会被当成兄弟
        intruder = account("二·越界", proxy_id=p1, owner_id=2)
    with db.owner_scope(None):
        before = {item["id"] for item in pool.health()["accounts"]}
    assert before == {trigger, brother, direct, theirs, intruder}

    # 网关转发 / 调度线程没有 owner 作用域：按触发账号行的 owner 重新绑定后再找兄弟
    out = proxy_service.on_restricted(trigger)
    assert out["armed"] == [brother] and out["proxy_id"] == p1
    for untouched in (theirs, intruder, direct):
        assert pool.group_state(untouched) == {} and pool.account_ready(untouched) == (True, 0.0)
    assert pool.group_state(brother)["by"] == trigger

    # 别的用户的作用域里既触发不了、也解除不了这个用户的关联冷却
    with db.owner_scope(2):
        assert proxy_service.on_restricted(trigger)["skipped"] == "missing"
        with pytest.raises(LookupError):
            pool.revive_account(brother)
        assert [item["id"] for item in pool.candidates("workbuddy")] == [theirs, intruder]
        mine = pool.health()
        assert mine["summary"]["group_cooling"] == 0 and [item["id"] for item in mine["accounts"]] == [theirs, intruder]
    with db.owner_scope(1):
        mine = pool.health()
        rows = {item["id"]: item for item in mine["accounts"]}
        assert mine["summary"]["group_cooling"] == 1
        assert rows[brother]["cooling"]["reason"] == f"关联冷却：同出口账号 #{trigger} 受限"
        assert [item["id"] for item in pool.candidates("workbuddy")] == [trigger, direct]
        assert pool.revive_account(brother)["released"] == [brother]
        assert [item["id"] for item in pool.candidates("workbuddy")] == [trigger, brother, direct]
    with db.owner_scope(None):
        assert pool.health()["summary"]["group_cooling"] == 0


# ---------------------------------------------------------------- 可观测
def test_health_and_status_report_reason_countdown_and_group_fields():
    pid, trigger, brother, sister = three_on_one_exit()
    pool.on_upstream_error("workbuddy", trigger, 403, "11140")
    out = pool.health()
    items = {item["id"]: item for item in out["accounts"]}
    row = items[brother]
    assert row["status"] == "cooling" and row["account_status"] == "active"
    assert row["cooling"]["reason"] == f"关联冷却：同出口账号 #{trigger} 受限"
    assert 0 < row["cooling"]["retry_after"] <= 30 * 60
    assert row["cooling"]["group_by"] == trigger and "next_probe" not in row["cooling"]   # 关联冷却不安排自动测活
    assert row["group_cooldown"] == {"by": trigger, "proxy_id": pid, "retry_after": row["cooling"]["retry_after"]}
    assert items[sister]["group_cooldown"]["by"] == trigger and items[sister]["status"] == "cooling"
    assert items[trigger]["group_cooldown"] is None and items[trigger]["cooling"]["reason"] == "restricted"
    assert out["summary"]["cooling"] == 3 and out["summary"]["group_cooling"] == 2
    assert out["group_cooldown_minutes"] == 30

    # 账号自己的冷却和关联冷却同时挂着：cooling 显示自己的（带测活安排），关联冷却另给字段
    pool.on_upstream_error("workbuddy", brother, 429, "429", retry_after=120)
    row = {item["id"]: item for item in pool.health()["accounts"]}[brother]
    assert row["cooling"]["reason"] == "429" and "next_probe" in row["cooling"] and "group_by" not in row["cooling"]
    assert row["group_cooldown"]["by"] == trigger
    assert pool.health()["summary"]["group_cooling"] == 2

    # 池状态里的「正在冷却」也列出关联冷却，带触发账号
    snap = pool.status()
    entry = next(c for c in snap["cooling"] if c["account_id"] == sister)
    assert entry["reason"] == f"关联冷却：同出口账号 #{trigger} 受限"
    assert entry["group_by"] == trigger and entry["probed"] is False and "next_probe" not in entry
    assert [c["account_id"] for c in snap["cooling"]].count(brother) == 1
    assert snap["pools"]["workbuddy"]["available"] == 0 and snap["group_cooldown_minutes"] == 30


def test_pool_health_endpoint_exposes_group_cooldown():
    """起服务后接口照样给得出原因 / 倒计时 / 触发账号，面板上的「解除冷却」是整组解除。"""
    with TestClient(app) as client:
        reset_data()
        pool._reset()
        pid, trigger, brother, sister = three_on_one_exit()
        proxy_service.on_restricted(trigger)
        data = client.get("/api/gateway/pool-health").json()
        assert data["summary"]["group_cooling"] == 2 and data["group_cooldown_minutes"] == 30
        row = next(item for item in data["accounts"] if item["id"] == brother)
        assert 0 < row["cooling"]["retry_after"] <= 30 * 60
        assert row["cooling"] == {"reason": f"关联冷却：同出口账号 #{trigger} 受限",
                                  "retry_after": row["cooling"]["retry_after"], "group_by": trigger}
        assert row["status"] == "cooling" and row["group_cooldown"]["by"] == trigger
        # 面板上的「解除冷却」：整组一起解除
        revived = client.post(f"/api/gateway/pool-health/{brother}/revive").json()
        assert revived["ok"] is True and revived["changed"] is True and revived["released"] == [brother, sister]
        assert client.get("/api/gateway/pool-health").json()["summary"]["group_cooling"] == 0


# ---------------------------------------------------------------- 签到侧与网关完整链路
def test_checkin_side_restriction_triggers_group_cooldown(monkeypatch):
    pid = proxy()
    trigger, brother = account("出事的号", proxy_id=pid, cred=WB_CHECKIN_CRED), account("兄弟", proxy_id=pid)
    fake = Fake({WB_STATUS: [(200, WB_OPEN)],
                 WB_RESOURCE: [(200, {"code": 0, "data": {"TotalCredits": 50}})],
                 WB_CLAIM: [(403, {"code": 11140, "msg": "account restricted"})]})
    monkeypatch.setattr(channel_service, "get_adapter",
                        lambda platform, credential, dry_run: get_adapter(platform, credential, dry_run, transport=fake))
    # 既有缺口（不在本增量里修）：httpx 0.29 下同时给 transport 和 proxy 时以 proxy 为准，注入的回放器被绕过，
    # 请求会真的去连代理地址（JsonClient.set_proxy）。这里不让适配器换出口，请求才走回放器、不联网；
    # 被测的「受限 → 按出口分组 → 关联冷却」只看账号绑定的 proxy_id，和 HTTP 客户端走不走代理无关。
    monkeypatch.setattr(channel_service, "_apply_account_proxy", lambda adapter, a: None)
    assert cs.run_checkin(trigger)["result"] == "restricted"
    assert len(fake.requests) == 4
    assert db.one("SELECT status FROM accounts WHERE id = ?", (trigger,))["status"] == "restricted"
    assert pool.group_state(brother)["by"] == trigger and pool.account_ready(brother)[0] is False

    # 已经是受限状态的账号再次被判受限：不重复报警，但上一段关联冷却到期后要能重新起一段
    real_now = pool._now
    monkeypatch.setattr(pool, "_now", lambda: real_now() + 31 * 60)
    alerts = len(db.all("SELECT * FROM notifications WHERE event = 'restricted'"))
    cs.mark_restricted(trigger)
    assert len(db.all("SELECT * FROM notifications WHERE event = 'restricted'")) == alerts
    assert pool.group_state(brother)["by"] == trigger and pool.account_ready(brother)[0] is False

    # 登录失效走的是另一个状态：不触发
    cs.mark_status(db.one("SELECT * FROM accounts WHERE id = ?", (trigger,)), "expired", "登录态失效")
    assert pool.group_state(brother)["by"] == trigger


def sse(text):
    """一段最小的工作 SSE：一个内容帧 + 收尾帧 + [DONE]。"""
    frame = lambda delta: "data: " + json.dumps({"choices": [{"delta": delta, "finish_reason": None}]},  # noqa: E731
                                                ensure_ascii=False)
    return [frame({"content": text}), frame({}), "data: [DONE]"]


class FakeStream:
    """假上游响应：403 时正文是 11140（账号被平台限制）。"""

    def __init__(self, lines, status=200, headers=None):
        self.lines, self.status_code, self.headers = lines, status, headers or {}

    async def aiter_lines(self):
        for line in self.lines:
            yield line

    async def aread(self):
        if self.status_code == 403:
            return json.dumps({"code": 11140, "msg": "账号存在异常行为，已被限制使用"}).encode()
        return b'{"error":"boom"}'


class FakeClient:
    """替身 httpx.AsyncClient：按队列返回预设响应，记下发出去的请求次数。"""

    calls = []
    responses = []

    def __init__(self, *args, **kwargs):
        pass

    def stream(self, method, url, headers=None, json=None):
        self.url = url
        return self

    async def __aenter__(self):
        FakeClient.calls.append(self.url)
        item = FakeClient.responses.pop(0) if len(FakeClient.responses) > 1 else FakeClient.responses[0]
        if isinstance(item, Exception):
            raise item
        return item

    async def __aexit__(self, *exc):
        return False

    async def aclose(self):
        return None


@pytest.fixture()
def gateway_on(monkeypatch):
    """起服务后再清库、再开网关：清库会把设置一起清掉，顺序反了网关就是关着的。"""
    FakeClient.calls, FakeClient.responses = [], []
    monkeypatch.setattr(gw_server.httpx, "AsyncClient", FakeClient)
    with TestClient(app) as client:
        reset_data()
        pool._reset()
        gw.update({"gateway_enabled": True})
        yield client


def chat():
    return {"model": "wb", "messages": [{"role": "user", "content": "你好"}]}


def test_gateway_request_restricted_skips_siblings_on_the_same_exit(gateway_on):
    pid, trigger, brother, sister = three_on_one_exit()
    assert candidates() == [trigger, brother, sister]
    FakeClient.responses = [FakeStream([], status=403)]
    out = gateway_on.post("/gateway/v1/chat/completions", json=chat())
    # 换号也换不出可用账号：兄弟都在关联冷却里。没有再向同一个出口发请求，直接回「没有可用账号」
    assert out.status_code == 503 and out.json()["error"]["code"] == "no_available_account"
    assert len(FakeClient.calls) == 1
    assert db.one("SELECT status FROM accounts WHERE id = ?", (trigger,))["status"] == "restricted"
    assert [row["status"] for row in db.all("SELECT status FROM gateway_usage")] == ["failed"]
    assert pool.group_state(brother)["by"] == trigger and pool.group_state(sister)["by"] == trigger
    data = gateway_on.get("/api/gateway/pool-health").json()
    assert data["summary"]["group_cooling"] == 2
    rows = {row["id"]: row for row in data["accounts"]}
    assert rows[brother]["cooling"]["reason"] == f"关联冷却：同出口账号 #{trigger} 受限"

    # 一个人为解除整组后，下一次请求又能用兄弟账号
    revived = gateway_on.post(f"/api/gateway/pool-health/{brother}/revive").json()
    assert revived["released"] == [brother, sister]
    FakeClient.responses = [FakeStream(sse("来自兄弟"))]
    out = gateway_on.post("/gateway/v1/chat/completions", json=chat())
    assert out.status_code == 200 and out.json()["choices"][0]["message"]["content"] == "来自兄弟"
    assert len(FakeClient.calls) == 2
    used = [row["account_id"] for row in db.all("SELECT account_id FROM gateway_usage ORDER BY id")]
    assert used == [trigger, brother]


def test_gateway_429_still_switches_to_a_sibling_on_the_same_exit(gateway_on):
    """限流不是出口的信号：同出口的兄弟照常顶上，只有「受限」才整组避让。"""
    _, trigger, brother, sister = three_on_one_exit()
    FakeClient.responses = [FakeStream([], status=429, headers={"retry-after": "60"}), FakeStream(sse("来自兄弟"))]
    out = gateway_on.post("/gateway/v1/chat/completions", json=chat())
    assert out.status_code == 200 and out.json()["choices"][0]["message"]["content"] == "来自兄弟"
    assert pool._load()["group"] == {}
    used = [row["account_id"] for row in db.all("SELECT account_id FROM gateway_usage ORDER BY id")]
    assert used == [trigger, brother]                            # trigger 冷却后换到下一个兄弟
    assert pool.account_ready(sister) == (True, 0.0)
