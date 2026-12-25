"""凭据续期并发回归（2026-12-25）：OfficeAce / CodeArts / LobsterAI 同账号并发只刷新一次；不同账号不互相阻塞。"""
import json
import os
import threading
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx  # noqa: E402

from helpers import Fake, jwt  # noqa: E402
from app.adapters import codearts, officeace, refresh_guard  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402

NOW = time.time()


class ThreadSafeFake:
    def __init__(self, handler):
        self._handler = handler
        self._lock = threading.Lock()
        self.requests = []

    def __call__(self, request):
        with self._lock:
            self.requests.append((request.method, request.url.path, request.content))
        return self._handler(request)

    def count(self, path):
        with self._lock:
            return sum(1 for row in self.requests if row[1] == path)


def _wait_until(predicate, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def _run_pair(worker):
    results = [None, None]
    barrier = threading.Barrier(2)

    def run(index):
        barrier.wait(5)
        results[index] = worker(index)

    threads = [threading.Thread(target=run, args=(i,), daemon=True) for i in range(2)]
    for t in threads:
        t.start()
    return threads, results


def _new_ref(tag):
    return {"access_key_id": f"AK-{tag}", "secret_access_key": f"SK-{tag}",
            "security_token": f"ST-{tag}", "expires_at": "2099-01-01T00:00:00Z",
            "refresh_token": f"RT-{tag}-new"}


# ---------------------------------------------------------------- OfficeAce
def test_officeace_concurrent_refresh_single_flight(monkeypatch):
    monkeypatch.setattr(officeace.bridge, "adopt_from_magpie", lambda *a, **k: None)
    calls, lock = [], threading.Lock()
    started, release = threading.Event(), threading.Event()

    def fake_refresh(http, **kw):
        with lock:
            calls.append(kw.get("refresh_token"))
        started.set()
        release.wait(5)
        return _new_ref("OA")

    monkeypatch.setattr(officeace.ho, "refresh_huawei_token", fake_refresh)
    cred = {"ak": "OLD", "sk": "OLD", "security_token": "OLDST",
            "expires_at": "2020-01-01T00:00:00Z", "refresh_token": "R1", "code_verifier": "v1"}
    cred_json = json.dumps(cred)
    key = refresh_guard.key_for("officeace", None, cred_json)

    threads, results = _run_pair(lambda i: get_adapter("officeace", credential=cred_json, transport=Fake({})).refresh())
    try:
        assert started.wait(3)
        _wait_until(lambda: len(calls) >= 2 or refresh_guard.waiters(key) >= 1, 2)
    finally:
        release.set()
    for t in threads:
        t.join(5)
    assert len(calls) == 1, calls
    assert all(r is not None and r.result == "ok" for r in results), results
    for r in results:
        assert r.detail["credential_update"]["ak"] == "AK-OA"


# ---------------------------------------------------------------- CodeArts
def test_codearts_concurrent_refresh_single_flight(monkeypatch):
    monkeypatch.setattr(codearts.bridge, "adopt_from_magpie", lambda *a, **k: None)
    calls, lock = [], threading.Lock()
    started, release = threading.Event(), threading.Event()

    def fake_refresh(http, **kw):
        with lock:
            calls.append(kw.get("refresh_token"))
        started.set()
        release.wait(5)
        return _new_ref("CA")

    monkeypatch.setattr(codearts.ho, "refresh_huawei_token", fake_refresh)
    cred = {"ak": "OLD", "sk": "OLD", "security_token": "OLDST", "uid": "u-1",
            "expires_at": "2020-01-01T00:00:00Z", "refresh_token": "R1", "code_verifier": "v1"}
    cred_json = json.dumps(cred)
    key = refresh_guard.key_for("codearts", None, cred_json)

    threads, results = _run_pair(lambda i: get_adapter("codearts", credential=cred_json, transport=Fake({})).refresh())
    try:
        assert started.wait(3)
        _wait_until(lambda: len(calls) >= 2 or refresh_guard.waiters(key) >= 1, 2)
    finally:
        release.set()
    for t in threads:
        t.join(5)
    assert len(calls) == 1, calls
    assert all(r is not None and r.result == "ok" for r in results), results
    for r in results:
        assert r.detail["credential_update"]["ak"] == "AK-CA"
        assert r.detail["credential_update"]["refresh_token"] == "RT-CA-new"


# ---------------------------------------------------------------- LobsterAI（有道）
def test_lobsterai_concurrent_refresh_single_flight():
    new_access = jwt(exp=int(NOW) + 30 * 86400)
    refresh_path = "/api/auth/refresh"
    started, release = threading.Event(), threading.Event()

    def handler(request):
        if request.url.path == refresh_path:
            started.set()
            release.wait(5)
            return httpx.Response(200, json={"code": 0, "data": {"accessToken": new_access,
                                                                 "refreshToken": "rt-new"}})
        return httpx.Response(500, json={"code": 500})

    fake = ThreadSafeFake(handler)
    cred = {"accessToken": jwt(exp=int(NOW) + 2 * 86400), "refreshToken": "rt-old",
            "clientVersion": "2026.9.4"}
    cred_json = json.dumps(cred)
    key = refresh_guard.key_for("youdao", None, cred_json)

    threads, results = _run_pair(lambda i: get_adapter("youdao", credential=cred_json, transport=fake).refresh())
    try:
        assert started.wait(3)
        _wait_until(lambda: fake.count(refresh_path) >= 2 or refresh_guard.waiters(key) >= 1, 2)
    finally:
        release.set()
    for t in threads:
        t.join(5)
    assert fake.count(refresh_path) == 1
    assert all(r is not None and r.result == "ok" for r in results), results
    for r in results:
        upd = r.detail.get("credential_update") or {}
        assert upd.get("accessToken") == new_access and upd.get("refreshToken") == "rt-new"


# ---------------------------------------------------------------- 不是全局锁：不同凭据可以同时在途
def test_refresh_lock_is_per_credential_not_global(monkeypatch):
    monkeypatch.setattr(officeace.bridge, "adopt_from_magpie", lambda *a, **k: None)
    calls, lock = [], threading.Lock()
    both = threading.Event()

    def fake_refresh(http, **kw):
        with lock:
            calls.append(kw.get("refresh_token"))
            if len(calls) >= 2:
                both.set()
        both.wait(2.0)
        return _new_ref("X")

    monkeypatch.setattr(officeace.ho, "refresh_huawei_token", fake_refresh)

    def worker(index):
        cred = {"ak": "OLD", "sk": "OLD", "security_token": "ST",
                "expires_at": "2020-01-01T00:00:00Z", "refresh_token": f"R-{index}"}
        return get_adapter("officeace", credential=json.dumps(cred), transport=Fake({})).refresh()

    t0 = time.monotonic()
    threads, results = _run_pair(worker)
    for t in threads:
        t.join(5)
    elapsed = time.monotonic() - t0
    assert len(calls) == 2, calls
    assert elapsed < 1.5, f"不同凭据的刷新被串行了：{elapsed:.2f}s"
    assert all(r is not None and r.result == "ok" for r in results), results
