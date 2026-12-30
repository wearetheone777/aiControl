"""核心只读接口的性能护栏：SQL 往返次数不随账号数 / 记录深度增长，热查询必须走索引。

为什么用「次数」而不是「毫秒」当护栏（2026-12-30 定）：
  上一轮性能优化实测 /api/accounts 151.66ms → 26.48ms、/api/checkins/daily 152.60ms → 9.23ms，
  但没有任何东西守着这两个数。写死毫秒阈值一定会假红——CI 与本机的 SQLite / CPU / 磁盘差异能轻松
  差 3–5 倍；而这一轮优化真正改掉的是**往返次数**（29 个账号 = 145 条 SQL → 6 条），耗时的下降是
  次数下降的结果，不是独立变量。所以护栏锁两件机器无关的事：

    ① 往返次数：一次请求里执行的 SQL 条数 ≤ 基线 × 1.5（基线实测值见各用例注释），且与账号数无关；
    ② 索引利用：请求里对 checkin_records（历史记录表，随签到天数线性长）的查询不许出现全表扫描。

两条都能在真实退化时变红，且都不会因为机器慢而变红：
  · 退回「循环里逐账号查」→ 次数从 6 涨到 5N+1（30 个账号 = 151 条），超上限直接红；
  · 把 WHERE checkin_date = ? 写成 WHERE date(checkin_date) = ? → 次数不变但计划从 SEARCH 变 SCAN，②红。

夹具规模按生产相近取：30 个账号 × 每个账号 30 天签到记录 + 每天 2 条流水（= 900 条签到 / 1800 条流水）。
不连真实库：AICTRL_DATA_DIR 指向 tests/.testdata，开工先 init_db() + reset_data()。
"""
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import json
import re
from datetime import timedelta

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import account_identity

# 「数据语句」之外（PRAGMA / BEGIN / COMMIT / EXPLAIN）都是连接管理噪声，不进计数：
# 它们取决于「连接是不是刚建」，与接口本身的成本无关，计进去只会让数字随连接状态漂移。
_DATA_STATEMENT = re.compile(r"^(SELECT|INSERT|UPDATE|DELETE|REPLACE|WITH)\b", re.I)
# 随历史线性增长的表：这些表上的全表扫描是能拖垮接口的那一类，护栏只盯它们。
_GROWTH_TABLES = ("checkin_records", "point_ledgers")

# 夹具：生产相近规模（见模块 docstring）
ACCOUNTS = 30
DAYS = 30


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
    """不开 lifespan：护栏只量数据访问，调度器后台作业插进来的 SQL 会把计数变成随机数。"""
    return TestClient(app)


@pytest.fixture()
def sql_roundtrips(monkeypatch):
    """一次请求里执行的数据语句（全文，供计数与 EXPLAIN 复用）。

    数在连接层（sqlite3 的 trace 回调）而不是 db._exec 上：db._exec 只覆盖 all/one/scalar/execute，
    绕过它直接 conn().execute() 的代码会漏计——护栏的漏洞比阈值宽松更糟。
    """
    statements: list[str] = []
    original_conn = db.conn

    def trace(sql):
        text = " ".join(str(sql or "").split())
        if text and _DATA_STATEMENT.match(text):
            statements.append(text)

    def counting_conn():
        conn = original_conn()
        conn.set_trace_callback(trace)      # 幂等：每次取连接都重设，覆盖新开的线程连接
        return conn

    monkeypatch.setattr(db, "conn", counting_conn)
    return statements


def _encrypt(index: int) -> str:
    """一份「看起来像真的」凭据：非 mock（否则会被当演示账号过滤掉统计口径），也不带本地文件依赖。"""
    return security.encrypt(json.dumps({"token": "perf-guard-token-%03d" % index}))


def build_dataset(accounts: int = ACCOUNTS, days: int = DAYS) -> list[int]:
    """造生产相近规模的库：accounts 个账号 × 每个 days 天签到 + 每天 2 条流水。

    平台取 5 个「昵称只从凭据里读、不碰本机客户端文件」的平台轮流分配（trae / qoder / 豆包 /
    MiniMax 解昵称时会读 storage.json 之类，护栏不该被磁盘 IO 影响，也不该去碰用户家目录）。
    """
    platforms = ("kimi", "zhipu", "longcat", "mimo", "ima")
    ids: list[int] = []
    with db.tx() as t:
        for i in range(accounts):
            cursor = t.execute(
                "INSERT INTO accounts (platform, alias, status, credential_ref, created_at) VALUES (?,?,?,?,?)",
                (platforms[i % len(platforms)], "性能号%02d" % i, "active", _encrypt(i), db.now()))
            ids.append(int(cursor.lastrowid))
        records, ledgers = [], []
        for account_id in ids:
            for back in range(days):
                day = (config.today() - timedelta(days=back)).isoformat()
                ok = back % 7 != 3                     # 每 7 天有一天失败：真实账号不会天天全绿
                records.append((account_id, day, "ok" if ok else "failed", 10 if ok else 0, 100,
                                110 if ok else 100, days - back, json.dumps({"message": "签到成功"}),
                                db.now(), db.now(), 1, "", "http"))
                # 每天两条流水：一条签到入账、一条消耗；都带 ref_id（唯一索引上的正常形态）
                ledgers.append((account_id, day + "T08:00:00", 10 if ok else 0, 110, "signin",
                                "signin:%s:%s" % (account_id, day), ""))
                ledgers.append((account_id, day + "T12:00:00", -3, 107, "consume",
                                "consume:%s:%s" % (account_id, day), ""))
        t.executemany(
            "INSERT INTO checkin_records (account_id, checkin_date, result, gained_points, points_before, "
            "points_after, streak_days, detail_json, started_at, finished_at, attempts, code, channel) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", records)
        t.executemany(
            "INSERT INTO point_ledgers (account_id, ts, change, balance_after, reason, ref_id, note) "
            "VALUES (?,?,?,?,?,?,?)", ledgers)
    return ids


def measure(client, path: str, statements: list[str]) -> tuple[int, object]:
    """先热身一次再计数：连接建立、PRAGMA、昵称缓存都发生在第一次请求里，不该算进护栏。"""
    warm = client.get(path)
    assert warm.status_code == 200, "%s 预热失败：%s %s" % (path, warm.status_code, warm.text[:300])
    statements.clear()
    response = client.get(path)
    assert response.status_code == 200, "%s 失败：%s %s" % (path, response.status_code, response.text[:300])
    return len(statements), response


def _short(sql: str) -> str:
    return sql if len(sql) <= 110 else sql[:110] + "…"


def _digest(statements: list[str], limit: int = 6) -> str:
    """失败信息只列前几条 + 总数：N+1 退化时这里有上百条，全列出来会把 CI 日志压垮。"""
    head = "；".join(_short(sql) for sql in statements[:limit])
    return head if len(statements) <= limit else "%s；…共 %d 条" % (head, len(statements))


# ---------------------------------------------------------------- ① 往返次数上限
def test_accounts_list_sql_budget(client, sql_roundtrips):
    """GET /api/accounts：30 个账号实测 6 条（1 条取 id + 5 条批量预取），上限 9（基线 ×1.5）。

    退回逐账号查询就是 1 + 5×30 = 151 条：账号越多越慢，这正是上一轮修掉的 N+1。
    """
    build_dataset()
    count, response = measure(client, "/api/accounts", sql_roundtrips)
    assert len(response.json()) == ACCOUNTS
    assert count <= 9, "账号列表用了 %d 条 SQL（基线 6，上限 9）：%s" % (count, _digest(sql_roundtrips))


def test_checkins_daily_sql_budget(client, sql_roundtrips):
    """GET /api/checkins/daily：30 个账号 / 30 天历史实测 6 条（当日记录 / 余额真值 / 账号行 /
    统计口径账号 / 当日流水净增 / 最近 7 天日期条），上限 9。

    退回「每个账号各查一次当日记录 / 余额 / 连签」是 3N+ 条。
    """
    build_dataset()
    count, response = measure(client, "/api/checkins/daily", sql_roundtrips)
    assert len(response.json()["items"]) == ACCOUNTS
    assert count <= 9, "签到看板用了 %d 条 SQL（基线 6，上限 9）：%s" % (count, _digest(sql_roundtrips))


def test_credits_by_platform_sql_budget(client, sql_roundtrips):
    """GET /api/credits/by-platform?days=1：30 个账号实测 4 条（账号口径 / 最新余额每账号一条 /
    近 N 天进出 GROUP BY 账号 / 过期清单一条 JOIN），上限 6。

    退回「每个账号各查一次最新余额 / 到期积分」是 2N+ 条。
    """
    build_dataset()
    count, response = measure(client, "/api/credits/by-platform?days=1", sql_roundtrips)
    assert response.json()["total"]["accounts"] == ACCOUNTS
    assert count <= 6, "分平台汇总用了 %d 条 SQL（基线 4，上限 6）：%s" % (count, _digest(sql_roundtrips))


# ---------------------------------------------------------------- ① 与规模无关
@pytest.mark.parametrize("path", ["/api/accounts", "/api/checkins/daily", "/api/credits/by-platform?days=1"])
def test_sql_count_does_not_grow_with_accounts(client, sql_roundtrips, path):
    """账号数 5 → 30 翻六倍，SQL 条数一条都不能多。

    比「≤ 基线 ×1.5」更严：它连「每 REGION 多一条固定查询」这类线性项都能抓到，
    而且完全不依赖阈值——两次测量在同一进程、同一台机器上，没有机器速度变量。
    """
    build_dataset(accounts=5)
    few, _ = measure(client, path, sql_roundtrips)

    reset_data()
    account_identity.clear_profile_cache()
    build_dataset(accounts=ACCOUNTS)
    many, _ = measure(client, path, sql_roundtrips)

    assert many == few, "%s：账号 5 → %d 后 SQL 从 %d 条变成 %d 条：%s" % (
        path, ACCOUNTS, few, many, _digest(sql_roundtrips))


@pytest.mark.parametrize("path", ["/api/accounts", "/api/checkins/daily"])
def test_sql_count_does_not_grow_with_history(client, sql_roundtrips, path):
    """每账号历史 30 天 → 90 天（记录 ×3），SQL 条数不许变。

    上一轮优化把「每账号全部签到记录」改成一次 IN 查询；若有人改回逐账号取、或按天逐日查，
    这里会立刻红（而在 30 天的小数据上看不出来）。
    """
    build_dataset(days=DAYS)
    few, _ = measure(client, path, sql_roundtrips)

    reset_data()
    account_identity.clear_profile_cache()
    build_dataset(days=DAYS * 3)
    many, _ = measure(client, path, sql_roundtrips)

    assert many == few, "%s：历史 %d → %d 天后 SQL 从 %d 条变成 %d 条：%s" % (
        path, DAYS, DAYS * 3, few, many, _digest(sql_roundtrips))


# ---------------------------------------------------------------- ② 索引利用（全表扫描护栏）
def _plans(sql: str) -> list[str]:
    return [str(row["detail"]) for row in db.all("EXPLAIN QUERY PLAN " + sql)]


def _unindexed_scan(sql: str) -> list[str]:
    bad = []
    for detail in _plans(sql):
        upper = detail.upper()
        if upper.startswith("SCAN") and "INDEX" not in upper:
            bad.append(detail)
    return bad


@pytest.mark.parametrize("path", ["/api/accounts", "/api/checkins/daily"])
def test_growth_table_queries_use_indexes(client, sql_roundtrips, path):
    """请求里对 checkin_records / point_ledgers 的查询不许全表扫描。

    为什么单列这两张表：它们随「账号数 × 签到天数」线性长大，全表扫描是唯一会随时间越跑越慢的形态
    （accounts / balance_snapshots 的整表读是有意的，量级由账号数限定，不在本护栏里）。
    注：point_ledgers 的「按天净增」用 substr(ts,1,10) 取日期，天然走不了索引——它是按设计接受的扫描，
    这里只对带 account_id 谓词的那条（走 ix_point_ledgers_account_ts）要求 SEARCH。
    """
    build_dataset()
    measure(client, path, sql_roundtrips)

    hot = [sql for sql in sql_roundtrips if any(table in sql.lower() for table in _GROWTH_TABLES)]
    assert hot, "%s 没有抓到任何成长表的查询：计数探针可能失效了" % path

    offenders = []
    for sql in hot:
        if "point_ledgers" in sql.lower() and "account_id in" not in sql.lower():
            continue                      # 见 docstring：按 substr(ts) 取日期的净增查询是有意为之
        bad = _unindexed_scan(sql)
        if bad:
            offenders.append((_short(sql), bad))
    assert not offenders, "%s 出现成长表全表扫描（索引没被用上）：%s" % (path, offenders)
