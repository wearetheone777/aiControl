"""性能回归：账号列表的 N+1 批量化，以及「凭据 → 昵称」的进程内缓存。

背景（2026-12-29 实测）：
  · GET /api/accounts 原来每个账号各查 5 条 SQL（账号行 / 签到记录 / 余额快照 / 最新流水 / 有签到的日期），
    29 个账号就是 145 次往返；
  · GET /api/accounts 与 GET /api/checkins/daily 每个账号都要重解一次凭据，其中 trae / qoder / 豆包 /
    MiniMax 还要读本机客户端的 storage.json 等文件。

这里只断言「次数」（SQL 条数、解密次数）与「payload 逐字段一致」，不断言耗时——耗时在 CI 上会抖，
次数不会；人为退回逐账号查询 / 去掉缓存时，下面这些用例立刻变红。
"""
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import json
from datetime import timedelta

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import account_identity, checkin_board


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    account_identity.clear_profile_cache()
    yield
    reset_data()
    account_identity.clear_profile_cache()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def add_account(platform="doubao", alias="测试号", credential=None, **extra):
    """直接落库建账号：接口层的加账号逻辑与这里要量的东西无关，省掉一次请求。"""
    cred = credential if credential is not None else json.dumps({"mock": True, "points": 100})
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": "active",
                                  "credential_ref": cred, "created_at": db.now(), **extra})


def add_record(account_id, days_ago=0, result="ok", gained=10, before=100, after=110, **extra):
    day = (config.today() - timedelta(days=days_ago)).isoformat()
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": day, "result": result, "gained_points": gained,
        "points_before": before, "points_after": after, "streak_days": extra.pop("streak_days", 0),
        "detail_json": json.dumps(extra.pop("detail", {})), "started_at": db.now(), "finished_at": db.now(),
        "attempts": extra.pop("attempts", 1), "code": extra.pop("code", ""),
        "channel": extra.pop("channel", "")})


@pytest.fixture()
def count_sql(monkeypatch):
    """数一次请求里执行了多少条 SQL（db._exec 是所有读写 SQL 的唯一漏斗）。"""
    original = db._exec
    calls = []

    def spy(sql, params):
        calls.append(" ".join(sql.split())[:60])
        return original(sql, params)

    monkeypatch.setattr(db, "_exec", spy)
    return calls


# ---------------------------------------------------------------- ① N+1 回归（慢模式能被抓到）
def test_accounts_list_uses_constant_number_of_queries(client, count_sql):
    """账号列表的 SQL 条数必须与账号数无关（原来每账号 5 条 = N+1）。"""
    for i in range(8):
        add_account(alias=f"号{i}")
    count_sql.clear()                     # 只数「列账号」这一件事，建账号的 INSERT 不算
    assert client.get("/api/accounts").status_code == 200
    few = len(count_sql)
    assert few <= 8, f"账号列表用了 {few} 条 SQL：{count_sql}"

    # 账号数翻三倍：SQL 条数一条都不能多（逐账号查询会线性增长）
    for i in range(16):
        add_account(alias=f"补{i}")
    count_sql.clear()
    assert client.get("/api/accounts").status_code == 200
    assert len(count_sql) == few, f"账号从 8 增到 24 后 SQL 变成 {len(count_sql)} 条：{count_sql}"


def test_accounts_list_query_count_does_not_grow_with_records(client, count_sql):
    """每账号的记录条数（3 → 120）也不能改变 SQL 条数：不然数据一多就退化。"""
    ids = [add_account(alias=f"少{i}") for i in range(3)]
    for account_id in ids:
        for back in range(3):
            add_record(account_id, days_ago=back)
    count_sql.clear()
    client.get("/api/accounts")
    small = len(count_sql)

    for account_id in ids:
        for back in range(3, 120):
            add_record(account_id, days_ago=back, result="failed", gained=0, after=0)
    count_sql.clear()
    client.get("/api/accounts")
    assert len(count_sql) == small, f"记录从 3 条涨到 120 条后 SQL 变成 {len(count_sql)} 条"


# ---------------------------------------------------------------- ② 契约：批量与逐账号逐字段一致
def test_batched_list_matches_single_account_payload(client):
    """列表（批量预取）与单账号详情必须给出同一份 payload——批量化不许改任何字段。"""
    rich = add_account(alias="完整号")
    add_record(rich, days_ago=0, result="ok", gained=12, before=100, after=112,
               detail={"points_after_known": True, "points_after_basis": "reported",
                       "streak_source": "reported"}, channel="http", streak_days=2)
    add_record(rich, days_ago=1, result="ok", gained=8, before=92, after=100, streak_days=1)
    add_record(rich, days_ago=2, result="failed", gained=0, after=0, code="network",
               detail={"message": "网络错误", "failed": ["网络错误"]})
    db.insert("point_ledgers", {"account_id": rich, "ts": db.now(), "change": 20, "balance_after": 120,
                                "reason": "signin", "ref_id": f"perf-{rich}", "note": ""})
    db.insert("balance_snapshots", {"account_id": rich, "day": config.today().isoformat(),
                                    "balance": 120, "source": "checkin", "ts": db.now()})
    empty = add_account(alias="空号")

    listed = {item["id"]: item for item in client.get("/api/accounts").json()}
    assert set(listed) == {rich, empty}
    for account_id in (rich, empty):
        single = client.get(f"/api/accounts/{account_id}").json()
        batched = listed[account_id]
        # 字段集合与每个字段的值都必须一致（批量预取漏取任何一类数据都会在这里露出来）
        assert set(batched) == set(single)
        for key in single:
            assert batched[key] == single[key], f"账号 {account_id} 的 {key} 不一致"


def test_overview_contract_snapshot(client):
    """契约快照：关键字段的具体取值（删字段 / 少查数据 / 降精度都会打破它）。"""
    account_id = add_account(platform="doubao", alias="契约号")
    add_record(account_id, days_ago=0, result="ok", gained=12, before=100, after=112,
               detail={"points_after_known": True, "points_after_basis": "reported",
                       "streak_source": "reported"}, channel="http", streak_days=3)
    add_record(account_id, days_ago=1, result="ok", gained=8, before=92, after=100, streak_days=2)
    add_record(account_id, days_ago=2, result="already", gained=0, after=0)
    db.insert("point_ledgers", {"account_id": account_id, "ts": db.now(), "change": 20,
                                "balance_after": 120, "reason": "signin",
                                "ref_id": f"perf-{account_id}", "note": ""})
    db.insert("balance_snapshots", {"account_id": account_id, "day": config.today().isoformat(),
                                    "balance": 120, "source": "checkin", "ts": db.now()})

    items = client.get("/api/accounts").json()
    assert len(items) == 1, [item["id"] for item in items]      # 夹具已清库，只应有这一个账号
    row = items[0]
    assert row["platform"] == "doubao" and row["alias"] == "契约号"
    assert row["today_result"] == "ok" and row["today_gained"] == 12
    assert row["today_state"] == "ok" and row["points_after"] == 120
    assert row["balance_source"] == "snapshot", (
        row["balance_source"], row["id"],
        [dict(r) for r in db.all("SELECT id, account_id, day, balance FROM balance_snapshots")])
    assert row["streak_days"] == 3 and row["streak_source"] == "reported"
    # total_days / success_list 只认 result == 'ok'（already 是「本来就签过」，不算自己签成的天）
    assert row["total_days"] == 2
    assert row["success_list"] == [{"date": config.today().isoformat(), "gained": 12},
                                   {"date": (config.today() - timedelta(days=1)).isoformat(), "gained": 8}]
    assert row["fail_list"] == []
    assert row["channel_info"]["preferred"] == ""
    assert row["today_channel"] == "http"
    # 下面这些字段原来就有，批量化后一个都不许少
    for key in ("edition", "channel_info", "platform_name", "username", "verified", "tier", "real",
                "demo", "custom", "has_credential", "validity", "points_before", "points_after",
                "balance_source", "success_list", "fail_list", "today_state_kind", "today_state_text",
                "today_retry_at", "today_retry_after", "needs_browser", "streak_days", "streak_source",
                "total_days"):
        assert key in row, key


# ---------------------------------------------------------------- ③ 凭据解析缓存（去掉缓存就变红）
def test_credential_profile_decrypts_each_credential_once(monkeypatch):
    """同一份凭据在一段时间内只解一次：第二次调用不再碰 security.decrypt。"""
    ref = security.encrypt(json.dumps({"accessToken": "eyJhbGciOiJIUzI1NiJ9.eyJuaWNrbmFtZSI6InUifQ.sig", "refreshToken": "r" * 32}))
    account_identity.clear_profile_cache()
    calls = []
    original = security.decrypt

    def spy(token):
        calls.append(token)
        return original(token)

    monkeypatch.setattr(security, "decrypt", spy)

    first = account_identity.credential_profile("trae", ref)
    assert len(calls) == 1
    second = account_identity.credential_profile("trae", ref)
    assert len(calls) == 1, "第二次仍解密了：缓存没生效"
    assert first == second
    # 换了凭据（换号 / 续期写回）就是新条目，必须重新解一次，不能拿旧昵称冒充
    other_ref = security.encrypt(json.dumps({"accessToken": "eyJhbGciOiJIUzI1NiJ9.eyJuaWNrbmFtZSI6InUifQ.sig"}))
    account_identity.credential_profile("trae", other_ref)
    assert len(calls) == 2
    assert account_identity.profile_cache_stats()["hit"] >= 1


def test_username_cache_keeps_board_payload_identical():
    """缓存只影响「多久解一次」，不能影响昵称结果：两次看板的 payload 必须一致。"""
    account_id = add_account(platform="trae", alias="trae 号",
                             credential=security.encrypt(json.dumps({"token": "eyJhbGciOiJIUzI1NiJ9.eyJuaWNrbmFtZSI6InUifQ.sig"})))
    add_record(account_id, days_ago=0, result="ok", gained=5)
    account_identity.clear_profile_cache()
    first = checkin_board.board(None)
    second = checkin_board.board(None)
    assert first["items"][0]["username"] == second["items"][0]["username"]
    assert first["summary"] == second["summary"]
    assert account_identity.profile_cache_stats()["hit"] >= 1


def test_board_and_accounts_share_one_resolution_per_credential(client, monkeypatch):
    """两条接口共用同一份缓存：先后刷新看板与账号列表，每个凭据只解一次。"""
    ref = security.encrypt(json.dumps({"token": "eyJhbGciOiJIUzI1NiJ9.eyJuaWNrbmFtZSI6InUifQ.sig"}))
    for i in range(6):
        add_account(platform="trae", alias=f"trae-{i}", credential=ref)
    account_identity.clear_profile_cache()

    assert client.get("/api/checkins/daily").status_code == 200
    after_board = account_identity.profile_cache_stats()
    assert after_board["miss"] == 1, after_board          # 6 个账号共用同一份凭据密文，只解一次
    assert after_board["hit"] >= 5, after_board

    # 账号列表用的是同一份缓存：不再产生 miss（account_overview 里另有 edition_of 会解一次密，
    # 那是另一个用途，不经过这里，所以这里只认 profile 缓存自己的计数）
    assert client.get("/api/accounts").status_code == 200
    after_accounts = account_identity.profile_cache_stats()
    assert after_accounts["miss"] == after_board["miss"], after_accounts
    assert after_accounts["hit"] > after_board["hit"], after_accounts
