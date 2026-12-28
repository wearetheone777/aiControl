"""账号健康总览（待登记 F 号）：一张表看每个账号还能不能用。

口径（与既有模块同源，不另立一套）：
  · 凭据状态 / 最后成功鉴权 / 天数：services.credential_probe（三态 + 临时失败 + 未知）；
  · 近 N 天签到成功率：checkin_records（ok/already 记成功；无活动不计分母；换过凭据后留下的
    当天失败与看板同口径地剔除）——没有记录就是 null，绝不当成 0%；
  · 最近余额与来源：balance_snapshots 的最后一条；旧版「没取到余额」写成的 reported=0 占位值
    不当真实余额（同一天有平台读数就改用读数，没有就标未知）；
  · 近 N 天到期额度：services.expiry_forecast（占位 0 分同样按未知算）。

本文件里的接口响应一律不得出现令牌 / Cookie / 密钥 / 凭据路径，用例里用埋雷串扫一遍。
"""
import os

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata"))
os.environ["AICTRL_SEED"] = "0"

import json  # noqa: E402
from datetime import datetime, timedelta  # noqa: E402

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import config, db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402
from app.services import account_health, credential_service  # noqa: E402

NOW = datetime(2026, 12, 28, 9, 0)
TODAY = NOW.date()


@pytest.fixture()
def clock(monkeypatch):
    """固定“现在”：活性天数、签到窗口、到期窗口都按这个时刻算。"""
    now = {"t": NOW}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(config, "today", lambda: now["t"].date())
    return now


@pytest.fixture()
def client(clock):
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def add(alias, platform="workbuddy", cred=None, issued_hours_ago=1, status="active"):
    values = {"platform": platform, "alias": alias, "status": status, "created_at": db.now()}
    if cred is not None:
        values["credential_ref"] = security.encrypt(json.dumps(cred, ensure_ascii=False))
    if issued_hours_ago is not None:
        values["credential_issued_at"] = (NOW - timedelta(hours=issued_hours_ago)).isoformat(timespec="seconds")
    return db.insert("accounts", values)


def record(account_id, result, *, days_ago=0, code="", detail=None, gained=0):
    day = (TODAY - timedelta(days=days_ago)).isoformat()
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": day, "result": result,
        "gained_points": gained, "points_before": 0, "points_after": 0, "streak_days": 0,
        "detail_json": json.dumps(detail or {}, ensure_ascii=False),
        "started_at": day + "T08:00:00", "finished_at": day + "T08:01:00",
        "attempts": 1, "code": code, "channel": "http"})


def renew_failure(account_id, kind, *, days_ago=0):
    """写一条带分类的续期失败（凭据探针读它判「已吊销 / 临时失败」）。"""
    day = (TODAY - timedelta(days=days_ago)).isoformat()
    return db.insert("action_records", {
        "account_id": account_id, "checkin_date": day, "action": credential_service.RENEW_ACTION,
        "target": "", "result": "failed", "gained_points": 0, "writes": 0, "attempts": 1,
        "code": "", "detail_json": json.dumps({"auth_failure": kind, "message": "平台原文"},
                                                ensure_ascii=False),
        "started_at": day + "T08:00:00", "finished_at": day + "T08:02:00"})


def snapshot(account_id, balance, source="balance_api", *, days_ago=0):
    day = (TODAY - timedelta(days=days_ago)).isoformat()
    return db.insert("balance_snapshots", {"account_id": account_id, "day": day, "balance": balance,
                                           "source": source, "ts": day + "T07:30:00"})


def sample(account_id, balance, *, days_ago=0, at="08:30"):
    day = (TODAY - timedelta(days=days_ago)).isoformat()
    ts = day + " " + at + ":00"
    return db.insert("balance_samples", {"account_id": account_id, "ts": ts, "bucket": ts,
                                         "balance": balance, "source": "balance_api"})


def ledger(account_id, change, balance_after, *, days_ago=0):
    day = (TODAY - timedelta(days=days_ago)).isoformat()
    return db.insert("point_ledgers", {"account_id": account_id, "ts": day + " 09:30:00",
                                       "change": change, "balance_after": balance_after,
                                       "reason": "signin", "ref_id": "", "note": ""})


def expiry(account_id, points, *, days_ahead=2, status="pending", label=""):
    return db.insert("point_expiries", {
        "account_id": account_id, "points": points,
        "expire_at": (TODAY + timedelta(days=days_ahead)).isoformat(),
        "notified_flags": "{}", "status": status, "source": "reported", "ref_id": "",
        "label": label})


def overview(client, sort=None, days=None):
    params = {}
    if sort is not None:
        params["sort"] = sort
    if days is not None:
        params["days"] = days
    resp = client.get("/api/health/accounts", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def by_alias(body):
    return {row["alias"]: row for row in body["accounts"]}


# ---------------------------------------------------------------- ① 多账号聚合字段齐全

def test_overview_has_every_field_for_full_and_empty_accounts(client):
    full = add("满数据号", issued_hours_ago=1)
    bare = add("空号", issued_hours_ago=1)
    record(full, "ok", days_ago=1, gained=20)
    record(full, "failed", days_ago=2, code="server_error")
    snapshot(full, 1500, "balance_api")
    expiry(full, 300, days_ahead=2)

    body = overview(client)
    assert body["window_days"] == 7 and body["sort"] == "severity"
    assert body["counts"]["total"] == 2
    rows = by_alias(body)
    assert set(rows) == {"满数据号", "空号"}

    row = rows["满数据号"]
    # 身份 / 凭据 / 鉴权
    assert row["account_id"] == full and row["platform"] == "workbuddy"
    assert row["platform_name"] and row["credential_state"] == "alive"
    assert row["credential_state_label"] == "正常"
    assert row["last_auth_ok_at"].startswith((TODAY - timedelta(days=1)).isoformat())
    # 起算点是「最后成功鉴权」与「凭据写入」里较晚的那个：这个号 1 小时前刚写入过凭据
    assert row["days_since_auth_ok_anchor"] == "credential_issued"
    assert 0 < row["days_since_auth_ok"] < 1
    # 近 7 天签到：1 成 1 败
    assert row["checkin"]["success"] == 1 and row["checkin"]["total"] == 2
    assert row["checkin"]["failed"] == 1 and row["checkin"]["success_rate"] == 0.5
    # 余额与来源（只给类型，不给路径）
    assert row["balance"]["points"] == 1500 and row["balance"]["known"] is True
    assert row["balance"]["source"] == "balance_api" and row["balance"]["day"] == TODAY.isoformat()
    # 近 7 天到期
    assert row["expiring"]["points"] == 300 and row["expiring"]["state"] == "known"
    assert row["needs_attention"] is True and "1 次失败" in row["attention_reason"]

    empty = rows["空号"]
    # 一处都不许填 0 冒充「已知」
    assert empty["last_auth_ok_at"] is None
    assert empty["checkin"]["total"] == 0 and empty["checkin"]["success_rate"] is None
    assert empty["balance"]["points"] is None and empty["balance"]["known"] is False
    assert empty["balance"]["source"] == "unknown" and empty["balance"]["day"] is None
    assert empty["expiring"]["points"] is None and empty["expiring"]["state"] == "unknown"
    assert empty["needs_attention"] is False and empty["attention_reason"] == ""
    assert body["counts"]["unknown_balance"] == 1
    assert body["counts"]["unknown_checkin_rate"] == 1
    assert body["counts"]["unknown_expiry"] == 1


# ---------------------------------------------------------------- ② 无记录 = null，不是 0%

def test_success_rate_is_null_without_records_and_zero_when_all_failed(client):
    add("没跑过")
    all_failed = add("全失败")
    record(all_failed, "failed", days_ago=1, code="server_error")
    record(all_failed, "failed", days_ago=2, code="server_error")

    resp = client.get("/api/health/accounts")
    assert '"success_rate":null' in resp.text          # 空账号是真的 null（不是 0）
    rows = by_alias(resp.json())
    assert rows["没跑过"]["checkin"]["success_rate"] is None
    assert rows["没跑过"]["checkin"]["total"] == 0
    # 全失败才是 0.0：两者在响应里必须长得不一样
    assert rows["全失败"]["checkin"]["success_rate"] == 0.0
    assert rows["全失败"]["checkin"]["success"] == 0 and rows["全失败"]["checkin"]["total"] == 2


def test_no_activity_days_stay_out_of_the_denominator(client):
    """平台没有签到活动（inactive / unsupported / no_entry）不算失败，也不进分母。"""
    aid = add("没活动")
    record(aid, "inactive", days_ago=1, code="no_campaign")
    record(aid, "ok", days_ago=2)
    row = by_alias(overview(client))["没活动"]
    assert row["checkin"]["total"] == 1 and row["checkin"]["success"] == 1
    assert row["checkin"]["success_rate"] == 1.0 and row["checkin"]["no_activity"] == 1


# ---------------------------------------------------------------- ③ 严重度排序

def test_severity_sort_puts_terminal_first_then_older_auth(client):
    alive_recent = add("丁-正常-新", issued_hours_ago=1)
    alive_old = add("戊-正常-旧", issued_hours_ago=1)
    transient = add("丙-临时", issued_hours_ago=1)
    add("乙-疑似", issued_hours_ago=121)
    revoked = add("甲-吊销", issued_hours_ago=1)
    record(alive_recent, "ok", days_ago=0)
    record(alive_old, "ok", days_ago=3)
    record(transient, "failed", days_ago=0, code="server_error",
           detail={"auth_failure": "transient"})
    renew_failure(revoked, "revoked", days_ago=0)

    body = overview(client)
    ids = [row["account_id"] for row in body["accounts"]]
    # 终态 > 疑似吊销 > 临时失败 > 其他；同档按最后成功鉴权升序（越久没成功越靠前）
    assert [row["alias"] for row in body["accounts"]] == ["甲-吊销", "乙-疑似", "丙-临时", "戊-正常-旧", "丁-正常-新"]
    assert [row["severity"] for row in body["accounts"]] == [0, 1, 2, 3, 3]
    assert [row["credential_state"] for row in body["accounts"]] == [
        "revoked", "stale", "transient", "alive", "alive"]
    assert ids[0] == revoked

    # ?sort= 能换口径：按名字就是字母序，不再按严重度
    named = overview(client, sort="name")
    assert [row["alias"] for row in named["accounts"]] == sorted(
        row["alias"] for row in named["accounts"])
    assert named["sort"] == "name"
    assert client.get("/api/health/accounts", params={"sort": "whatever"}).status_code == 422


def test_sort_last_auth_and_platform(client):
    a = add("乙号", platform="trae", issued_hours_ago=1)
    b = add("甲号", platform="workbuddy", issued_hours_ago=1)
    record(a, "ok", days_ago=1)
    record(b, "ok", days_ago=4)
    assert [r["account_id"] for r in overview(client, sort="last_auth")["accounts"]] == [b, a]
    assert [r["platform"] for r in overview(client, sort="platform")["accounts"]] == ["trae", "workbuddy"]


# ---------------------------------------------------------------- ④ needs_attention 文案具体

def test_attention_reasons_carry_days_and_counts(client):
    add("疑似号", issued_hours_ago=121)
    transient = add("临时号", issued_hours_ago=1)
    revoked = add("吊销号", issued_hours_ago=1)
    healthy = add("正常号", issued_hours_ago=1)
    record(transient, "failed", days_ago=0, code="server_error",
           detail={"auth_failure": "transient"})
    record(transient, "failed", days_ago=1, code="server_error",
           detail={"auth_failure": "transient"})
    renew_failure(revoked, "revoked", days_ago=0)
    record(healthy, "ok", days_ago=0)

    rows = by_alias(overview(client))
    assert rows["疑似号"]["needs_attention"] is True
    assert "凭据疑似被吊销" in rows["疑似号"]["attention_reason"]
    assert "5 天无成功鉴权" in rows["疑似号"]["attention_reason"]

    assert rows["吊销号"]["needs_attention"] is True
    assert "终态" in rows["吊销号"]["attention_reason"]
    assert "吊销" in rows["吊销号"]["attention_reason"]

    assert rows["临时号"]["needs_attention"] is True
    assert "临时故障" in rows["临时号"]["attention_reason"]
    assert "2 次签到失败" in rows["临时号"]["attention_reason"]

    assert rows["正常号"]["needs_attention"] is False
    assert rows["正常号"]["attention_reason"] == ""
    assert rows["正常号"]["checkin"]["success_rate"] == 1.0


# ---------------------------------------------------------------- ⑤ 响应体不含任何口令

BANNED_KEYS = ("token", "cookie", "secret", "password", "private_key", "credential_ref")
SECRET_ACCESS = "ACC_SECRET_a1"
SECRET_REFRESH = "REF_SECRET_b2"
COOKIE_VALUE = "COOK_VAL_c3f7"
SECRET_PASSWORD = "PASS_SECRET_d4"

def _keys(value, out=None):
    out = [] if out is None else out
    if isinstance(value, dict):
        for key, item in value.items():
            out.append(str(key))
            _keys(item, out)
    elif isinstance(value, list):
        for item in value:
            _keys(item, out)
    return out


def test_response_never_leaks_tokens_cookies_or_key_paths(client):
    credential = {"accessToken": SECRET_ACCESS, "refreshToken": SECRET_REFRESH,
                  "cookie": COOKIE_VALUE, "password": SECRET_PASSWORD, "uid": "u-1"}
    add("带凭据号", cred=credential)
    resp = client.get("/api/health/accounts")
    assert resp.status_code == 200
    text = resp.text
    # 埋雷串一个都不许出现（连前缀片段也不行）
    for secret in (SECRET_ACCESS, SECRET_REFRESH, COOKIE_VALUE, SECRET_PASSWORD):
        assert secret not in text, secret
        assert secret[:8] not in text, secret
    # 凭据字段名、鉴权头、JWT、API Key 形态同样不许出现
    for leak in ("accessToken", "refreshToken", "credential_ref", "cookies", "Cookie"):
        assert leak not in text, leak
    for shape in ("Bearer ", "sk-", "eyJ"):
        assert shape not in text, shape
    # 字段名逐个扫一遍（不是只看整包文本）
    for key in _keys(resp.json()):
        assert not any(bad in key.lower() for bad in BANNED_KEYS), key
    # 来源只是类型：不带路径 / 盘符
    for row in resp.json()["accounts"]:
        source = row["balance"]["source"]
        assert "/" not in source and chr(92) not in source and ":" not in source


# ---------------------------------------------------------------- ⑥ 旧版占位 0 不当真实余额

def test_legacy_reported_zero_is_not_a_real_balance(client):
    """盘点发现的口径漏洞：旧版「没取到余额」把 0 写进 balance_snapshots 并标 reported。

    这类 0 分不清真假，直接在总览里显示 0 就是拿未知冒充真值：同一天有平台读数就改用读数，
    没有任何佐证就标未知；只有「余额接口读到 0」或「流水真的花到 0」才认作真实余额。
    """
    placeholder = add("占位0号")
    snapshot(placeholder, 0, "reported")
    backfilled = add("占位0但有读数号")
    snapshot(backfilled, 0, "reported")
    sample(backfilled, 900, at="09:10")
    real_zero = add("真0号")
    snapshot(real_zero, 0, "reported")
    ledger(real_zero, -500, 0)
    api_zero = add("接口读到0号")
    snapshot(api_zero, 0, "balance_api")

    rows = by_alias(overview(client))

    ph = rows["占位0号"]["balance"]
    assert ph["known"] is False and ph["points"] is None
    assert ph["source"] == "placeholder_zero"
    assert "占位" in ph["note"]

    bf = rows["占位0但有读数号"]["balance"]
    assert bf["known"] is True and bf["points"] == 900
    assert bf["source"] == "balance_sample" and "占位" in bf["note"]

    rz = rows["真0号"]["balance"]
    assert rz["known"] is True and rz["points"] == 0 and rz["source"] == "reported"

    az = rows["接口读到0号"]["balance"]
    assert az["known"] is True and az["points"] == 0 and az["source"] == "balance_api"

    # 未知不进「已知余额」的计数口径：只有 1 个账号是真的余额未知
    assert overview(client)["counts"]["unknown_balance"] == 1


# ---------------------------------------------------------------- 窗口与参数

def test_window_days_can_be_narrowed(client):
    aid = add("窗口号")
    record(aid, "failed", days_ago=5, code="server_error")
    record(aid, "ok", days_ago=1)
    narrow = by_alias(overview(client, days=3))["窗口号"]
    assert narrow["checkin"]["window_days"] == 3
    assert narrow["checkin"]["total"] == 1 and narrow["checkin"]["success"] == 1
    wide = by_alias(overview(client))["窗口号"]
    assert wide["checkin"]["total"] == 2 and wide["checkin"]["success_rate"] == 0.5
    assert client.get("/api/health/accounts", params={"days": "abc"}).status_code == 422


def test_service_rejects_unknown_sort_directly():
    with pytest.raises(ValueError):
        account_health.overview(sort="by-vibes")

