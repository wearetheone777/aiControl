"""条目 3：测试隔离——重置进程级节流状态（先红）。

复现：先在用例 A 里触发 /api/credits/expire-check（把 checkins_api._expire_last 留在当前时刻），
紧接着用例 B 再调同一接口会被 60 秒节流挡成 429。conftest 新增 autouse fixture 后两者都通过。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import db, security
from app.db import init_db, reset_data
from app.main import app
from app.api import checkins as checkins_api


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def _account(alias="过期号", expire_in_days=None):
    data = {"mock": True, "points": 100, "signin_points": 10}
    if expire_in_days is not None:
        data.update({"expire_in_days": expire_in_days, "expire_points": 30})
    cred = json.dumps(data)
    return db.insert("accounts", {"platform": "doubao", "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(cred), "created_at": db.now()})


def test_pollutes_process_level_expire_throttle(client):
    aid = _account("先跑的用例", expire_in_days=2)
    client.post("/api/checkins/run", params={"account_id": aid})
    r = client.post("/api/credits/expire-check", params={"notify": False})
    assert r.status_code == 200, r.text
    assert checkins_api._expire_last != 0.0


def test_expire_check_passes_after_previous_test_polluted_state(client):
    assert checkins_api._expire_last == 0.0, "autouse fixture 应在每个用例前重置进程级节流状态"
    aid = _account("受影响的用例", expire_in_days=2)
    client.post("/api/checkins/run", params={"account_id": aid})
    r = client.post("/api/credits/expire-check", params={"notify": False})
    assert r.status_code == 200, r.text
    assert r.json()["message"].startswith("扫描完成")


# ── 共享库的跨进程用例：子进程返回后作废全部缓存连接 ────────────────────────────────
from conftest import drop_all_connections  # noqa: E402


@pytest.fixture(autouse=True)
def _drop_connections_after_child_processes():
    """本文件每条用例都会起子进程跑**同一份** .testdata（跨进程幂等/选举必须共享）。

    子进程退出时 SQLite 会把 -wal/-shm checkpoint 后删除；父进程里调度器等后台线程各自缓存的
    连接仍指着已 unlink 的 wal-index，一写就把 WAL 写花，此后任何连接（含新线程新开的）都报
    database disk image is malformed / disk I/O error（只在 Linux 发生：Windows 上被映射的
    -shm 删不掉，子进程拿不到那把独占锁）。用例结束立刻作废全部连接，下次访问重开一条干净的。
    """
    yield
    drop_all_connections()

