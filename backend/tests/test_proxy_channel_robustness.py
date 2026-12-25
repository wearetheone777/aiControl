"""代理池与渠道管理健壮性回归：脏代理 URL、连续失败摘除/恢复、可用诊断、共享语义与并发租约。

全部本地回放，不打真实接口；测试数据落在 backend/tests/.testdata 隔离目录。
"""
import json
import os
import socket
import threading
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import db, security
from app.db import init_db, reset_data
from app.services import channel_service, proxy_service


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    proxy_service._reset_health()
    yield
    proxy_service._reset_health()
    reset_data()


def _raw_proxy(label, url, enabled=1):
    """绕过 create 的校验，模拟手工改库 / 异常写入留下的脏代理行。"""
    return db.insert("proxies", {"label": label, "url_ref": security.encrypt(url), "enabled": enabled,
                                  "created_at": db.now()})


def _account(alias, proxy_id=None, platform="trae"):
    data = {"platform": platform, "alias": alias, "status": "active",
            "credential_ref": security.encrypt(json.dumps({"token": "x"})), "created_at": db.now()}
    if proxy_id is not None:
        data["proxy_id"] = proxy_id
    aid = db.insert("accounts", data)
    return db.one("SELECT * FROM accounts WHERE id = ?", (aid,))


# ---------------------------------------------------------------- 1. 脏值代理
def test_dirty_proxy_urls_are_never_selected():
    for label, raw in (("空地址", ""), ("缺scheme", "127.0.0.1:8080"), ("端口非数字", "http://127.0.0.1:abc"),
                       ("带路径", "http://127.0.0.1:8080/path")):
        pid = _raw_proxy(label, raw)
        row = _account(label, pid)
        assert proxy_service.for_account(row) is None, label
    assert proxy_service.available_count() == 0


def test_dirty_proxy_url_does_not_reach_http_client(monkeypatch):
    pid = _raw_proxy("缺scheme", "127.0.0.1:8080")
    row = _account("坏出口", pid)
    seen = []

    class DummyClient:
        def set_proxy(self, url):
            seen.append(url)

    class DummyAdapter:
        def __init__(self):
            self.http = DummyClient()
            self.allow_refresh = True

    monkeypatch.setattr(channel_service, "get_adapter", lambda *a, **kw: DummyAdapter())
    channel_service.build(row)
    assert seen == []


def test_dirty_proxy_url_does_not_raise_in_apply_proxy(monkeypatch):
    pid = _raw_proxy("端口非数字", "http://127.0.0.1:abc")
    row = _account("坏出口2", pid)
    calls = []

    class Client:
        def set_proxy(self, url):
            calls.append(url)

    class Adapter:
        http = Client()

    channel_service._apply_account_proxy(Adapter(), row)
    assert calls == []


# ---------------------------------------------------------------- 2. 连续失败摘除与恢复
def test_consecutive_failures_take_proxy_out_and_success_restores():
    pid = proxy_service.create({"label": "会挂的出口", "url": "http://127.0.0.1:8888"})["id"]
    row = _account("绑定号", pid)
    assert proxy_service.for_account(row) == "http://127.0.0.1:8888"
    assert proxy_service.available_count() == 1

    for _ in range(proxy_service.FAIL_THRESHOLD - 1):
        proxy_service.report_result(pid, False, "ConnectError: refused")
    assert proxy_service.for_account(row) == "http://127.0.0.1:8888"   # 还没到阈值

    proxy_service.report_result(pid, False, "ConnectError: refused")
    assert proxy_service.for_account(row) is None                       # 到阈值 → 摘除回直连
    assert proxy_service.available_count() == 0
    info = proxy_service.available_proxies()
    assert [item["id"] for item in info["down"]] == [pid]
    assert info["usable"] == 0 and info["usable_ids"] == [] and info["total"] == 1

    proxy_service.report_result(pid, True)
    assert proxy_service.for_account(row) == "http://127.0.0.1:8888"
    assert proxy_service.available_count() == 1


def test_proxy_auto_returns_after_cooldown_expires():
    pid = proxy_service.create({"label": "冷却到期", "url": "http://127.0.0.1:8888"})["id"]
    row = _account("绑定号", pid)
    for _ in range(proxy_service.FAIL_THRESHOLD):
        proxy_service.report_result(pid, False, "timeout")
    assert proxy_service.for_account(row) is None

    proxy_service._health[pid]["down_until"] = time.time() - 1          # 模拟冷却时间已过
    assert proxy_service.for_account(row) == "http://127.0.0.1:8888"


def test_available_proxies_counts_enabled_expired_and_bound():
    live = proxy_service.create({"label": "可用", "url": "http://127.0.0.1:8888"})["id"]
    disabled = proxy_service.create({"label": "停用", "url": "http://127.0.0.1:8889", "enabled": False})["id"]
    expired = proxy_service.create({"label": "过期", "url": "http://127.0.0.1:8890",
                                    "expires_at": "2020-01-01"})["id"]
    dirty = _raw_proxy("脏", "127.0.0.1:1")
    info = proxy_service.available_proxies()
    assert live in info["usable_ids"] and disabled not in info["usable_ids"]
    assert expired not in info["usable_ids"] and dirty not in info["usable_ids"]
    assert info["total"] == 4 and info["usable"] == 1


# ---------------------------------------------------------------- 3. 共享语义与租约并发
def test_shared_proxy_is_diagnosed_and_labelled(monkeypatch):
    pid = proxy_service.create({"label": "共享", "url": "http://u:p@127.0.0.1:8888"})["id"]
    a = _account("账号甲", pid)
    b = _account("账号乙", pid)
    assert proxy_service.proxy_usage(pid) == {"accounts": [a["id"], b["id"]], "shared": True, "count": 2}
    assert proxy_service.proxy_usage(pid)["shared"] is True
    assert proxy_service.available_proxies()["shared_count"] == 1

    class Client:
        def __init__(self):
            self.urls = []

        def set_proxy(self, url):
            self.urls.append(url)

    class Adapter:
        def __init__(self):
            self.http = Client()

    logged = []
    monkeypatch.setattr(proxy_service, "_log", lambda *a: logged.append(a))
    channel_service._apply_account_proxy(Adapter(), a)
    channel_service._apply_account_proxy(Adapter(), b)
    assert logged, "共享代理应写诊断日志"


def test_lease_is_exclusive_until_released():
    pid = proxy_service.create({"label": "独占", "url": "http://127.0.0.1:8888"})["id"]
    token = proxy_service.lease(pid, 1)
    assert token is not None
    assert proxy_service.lease(pid, 2) is None
    proxy_service.release(token)
    assert proxy_service.lease(pid, 2) is not None


def test_concurrent_status_updates_stay_consistent():
    pid = proxy_service.create({"label": "并发", "url": "http://127.0.0.1:8888"})["id"]
    row = _account("并发号", pid)
    errors = []

    def worker():
        try:
            for _ in range(50):
                proxy_service.report_result(pid, False, "boom")
                proxy_service.for_account(row)
                proxy_service.available_proxies()
        except Exception as e:                 # 任何线程里的异常都要报出来
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert proxy_service.available_proxies()["total"] == 1


def test_channel_adapter_reports_proxy_failures_then_skips_bad_proxy(monkeypatch):
    pid = proxy_service.create({"label": "会挂的出口", "url": "http://127.0.0.1:8888"})["id"]
    row = _account("绑定号", pid)

    class FailingClient:
        def __init__(self):
            self.request = self._request
            self.urls = []

        def set_proxy(self, url):
            self.urls.append(url)

        def _request(self, *args, **kwargs):
            raise OSError("connect refused")

    class DummyAdapter:
        def __init__(self):
            self.http = FailingClient()
            self.allow_refresh = True

    monkeypatch.setattr(channel_service, "get_adapter", lambda *a, **kw: DummyAdapter())
    built = channel_service.build(row)
    assert built.http.urls == ["http://127.0.0.1:8888"]
    for _ in range(proxy_service.FAIL_THRESHOLD):
        with pytest.raises(OSError):
            built.http.request("GET", "http://example.invalid/")
    assert proxy_service.for_account(row) is None
    assert proxy_service.available_proxies()["usable"] == 0


def test_for_account_dirty_proxy_id_still_falls_back_to_direct():
    aid = db.insert("accounts", {"platform": "trae", "alias": "脏绑定", "status": "active", "proxy_id": "abc",
                                  "credential_ref": security.encrypt(json.dumps({"token": "x"})),
                                  "created_at": db.now()})
    row = db.one("SELECT * FROM accounts WHERE id = ?", (aid,))
    assert proxy_service.for_account(row) is None
