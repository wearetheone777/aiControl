"""同一账号并发刷新单飞：两个适配器同时 401，只发一次 refresh、两者都拿到新令牌（回放 + threading.Barrier）。"""
import json
import os
import threading
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import jwt

from app.adapters import local, qoder, refresh_guard, trae, workbuddy
from app.adapters.factory import get_adapter

MINIMAX_STATUS = "/minimax-cloud/api/v1/signin/status"
MINIMAX_TOKEN = "/oauth2/token"
WB_STATUS = "/v2/billing/meter/checkin-activity-status"
WB_REFRESH = "/v2/plugin/auth/token/refresh"
QD_CAMPAIGNS = "/sash/api/v1/me/campaigns"
QD_PLAN = "/api/v2/user/plan"
QD_PLAN_PAID = {"user_type": "personal_pro", "plan_tier_name": "Pro", "is_paid_plan": True}
QD_REFRESH = "/api/v1/deviceToken/refresh"
TRAE_STATUS = "/trae/api/v2/ug/checkin_credits/status"
TRAE_EXCHANGE = "/trae/api/v3/oauth/ExchangeToken"


class ThreadSafeFake:
    """线程安全回放器：handler(request) 按请求动态回包，同时记录全部请求。"""

    def __init__(self, handler):
        self._handler = handler
        self._lock = threading.Lock()
        self.requests = []

    def __call__(self, request):
        with self._lock:
            self.requests.append((request.method, request.url.host, request.url.path,
                                  {k.lower(): v for k, v in request.headers.items()}, request.content))
        return self._handler(request)

    def count(self, path):
        with self._lock:
            return sum(1 for r in self.requests if r[2] == path)

    def paths(self):
        with self._lock:
            return [r[2] for r in self.requests]


def _wait_until(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


def _start_pair(cred_json, platform, action):
    """两个线程各建一个同凭据适配器并同时执行 action；错误收进列表返回。"""
    barrier = threading.Barrier(2)
    out = {}
    errors = []

    def worker(index):
        try:
            adapter = get_adapter(platform, credential=cred_json, transport=TRANSPORT)
            barrier.wait(5)
            out[index] = (adapter, action(adapter))
        except BaseException as exc:          # noqa: BLE001 - 测试要看到线程里的原始异常
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(2)]
    for t in threads:
        t.start()
    return threads, out, errors


# ---------------------------------------------------------------- 单飞本身

def test_single_flight_runs_once_for_concurrent_callers_and_shares_result():
    key = "unit:single-flight:shared"
    calls = []
    started = threading.Event()
    release = threading.Event()

    def fn():
        calls.append(1)
        started.set()
        assert release.wait(5)
        return {"access": "new-token"}

    results = [None, None]
    threads = [threading.Thread(target=lambda i=i: results.__setitem__(i, refresh_guard.single_flight(key, fn)))
               for i in range(2)]
    for t in threads:
        t.start()
    try:
        assert started.wait(2)
        assert _wait_until(lambda: refresh_guard.waiters(key) >= 1)
    finally:
        release.set()
    for t in threads:
        t.join(5)
        assert not t.is_alive()
    assert calls == [1]
    assert results == [{"access": "new-token"}, {"access": "new-token"}]


def test_single_flight_releases_key_after_completion():
    key = "unit:single-flight:release"
    calls = []
    assert refresh_guard.single_flight(key, lambda: calls.append(1) or "a") == "a"
    assert refresh_guard.single_flight(key, lambda: calls.append(2) or "b") == "b"
    assert calls == [1, 2]


# ---------------------------------------------------------------- MiniMax

def test_minimax_concurrent_401_refreshes_once_and_both_get_new_token():
    cred = {"accessToken": "mm-old", "refreshToken": "mm-refresh-1",
            "expiresAtMs": int((time.time() + 12 * 3600) * 1000), "edition": "cn"}
    cred_json = json.dumps(cred)
    key = refresh_guard.key_for("minimax", None, cred_json)
    owner_started, release = threading.Event(), threading.Event()
    status_barrier = threading.Barrier(2)
    refresh_calls = []

    def handler(request):
        path = request.url.path
        auth = request.headers.get("authorization", "")
        if path == MINIMAX_STATUS:
            if auth == "Bearer mm-old":
                status_barrier.wait(timeout=5)
                return httpx.Response(401, json={"error": "unauthorized"})
            if auth == "Bearer mm-new":
                return httpx.Response(200, json={
                    "base_resp": {"status_code": 0, "status_msg": ""},
                    "data": {"days": [{"day_no": 1, "points": 20, "bonus_points": 0,
                                       "status": 3, "is_today": True}]}})
            return httpx.Response(401, json={"error": "unauthorized"})
        if path == MINIMAX_TOKEN:
            refresh_calls.append(1)
            owner_started.set()
            assert release.wait(5)
            return httpx.Response(200, json={"access_token": "mm-new", "refresh_token": "mm-refresh-2",
                                             "expires_in": 43200})
        raise AssertionError(f"未预设的请求：{path}")

    global TRANSPORT
    TRANSPORT = ThreadSafeFake(handler)
    threads, out, errors = _start_pair(cred_json, "minimax", lambda adapter: adapter.probe())
    try:
        assert owner_started.wait(5)
        assert _wait_until(lambda: refresh_guard.waiters(key) >= 1)
    finally:
        release.set()
    for t in threads:
        t.join(5)
        assert not t.is_alive()
    assert not errors, errors
    assert len(refresh_calls) == 1
    assert out[0][1].result == "ok" and out[1][1].result == "ok"
    for index in (0, 1):
        adapter, res = out[index]
        assert adapter.access == "mm-new"
        assert res.detail["credential_update"]["accessToken"] == "mm-new"
        assert res.detail["credential_update"]["refreshToken"] == "mm-refresh-2"


def test_stale_adapter_401_after_refresh_completed_reuses_result():
    """第一个适配器续期完成后，另一个拿旧令牌发出的 401 才到：复用刚轮换的结果，不再用旧 refreshToken 续第二次。"""
    cred = {"accessToken": "mm-old", "refreshToken": "mm-refresh-1",
            "expiresAtMs": int((time.time() + 12 * 3600) * 1000), "edition": "cn"}
    cred_json = json.dumps(cred)
    refresh_calls = []

    def handler(request):
        path = request.url.path
        auth = request.headers.get("authorization", "")
        if path == MINIMAX_STATUS:
            if auth == "Bearer mm-old":
                return httpx.Response(401, json={"error": "unauthorized"})
            if auth == "Bearer mm-new":
                return httpx.Response(200, json={
                    "base_resp": {"status_code": 0, "status_msg": ""},
                    "data": {"days": [{"day_no": 1, "points": 20, "bonus_points": 0,
                                       "status": 3, "is_today": True}]}})
            return httpx.Response(401, json={"error": "unauthorized"})
        if path == MINIMAX_TOKEN:
            refresh_calls.append(1)
            return httpx.Response(200, json={"access_token": "mm-new", "refresh_token": "mm-refresh-2",
                                             "expires_in": 43200})
        raise AssertionError(f"未预设的请求：{path}")

    global TRANSPORT
    TRANSPORT = ThreadSafeFake(handler)
    first = get_adapter("minimax", credential=cred_json, transport=TRANSPORT)
    assert first.probe().result == "ok"
    second = get_adapter("minimax", credential=cred_json, transport=TRANSPORT)     # 旧凭据构造的迟到请求
    res = second.probe()
    assert res.result == "ok"
    assert len(refresh_calls) == 1                       # 没有第二次续期请求
    assert second.access == "mm-new" and second.refresh_token == "mm-refresh-2"
    assert res.detail["credential_update"]["accessToken"] == "mm-new"


# ---------------------------------------------------------------- WorkBuddy

def test_workbuddy_concurrent_401_refreshes_once_and_both_get_new_token():
    """WorkBuddy 动作不再自动续期（白名单收口）；显式唯一入口 refresh() 并发调用仍单飞一次。"""
    old_token = jwt(jti="old", exp=int(time.time()) + 10 * 86400)
    new_token = jwt(jti="new", exp=int(time.time()) + 10 * 86400)
    cred = {"accessToken": old_token, "refreshToken": "wb-r1", "uid": "u1", "domain": "codebuddy.cn",
            "expiresAt": int((time.time() + 10 * 86400) * 1000), "session_owner": "aiControl"}
    cred_json = json.dumps(cred)
    key = refresh_guard.key_for("workbuddy", None, cred_json)
    owner_started, release = threading.Event(), threading.Event()
    status_barrier = threading.Barrier(2)
    refresh_calls = []

    def handler(request):
        path = request.url.path
        auth = request.headers.get("authorization", "")
        if path == WB_STATUS:
            if auth == f"Bearer {old_token}":
                status_barrier.wait(timeout=5)
                return httpx.Response(401, json={"code": 401})
            if auth == f"Bearer {new_token}":
                return httpx.Response(200, json={"code": 0, "data": {
                    "active": True, "today_checked_in": True, "daily_credit": 100, "streak_days": 3}})
            return httpx.Response(401, json={"code": 401})
        if path == WB_REFRESH:
            refresh_calls.append(1)
            owner_started.set()
            assert release.wait(5)
            return httpx.Response(200, json={"accessToken": new_token, "refreshToken": "wb-r2",
                                             "expiresIn": 3600, "domain": "codebuddy.cn"})
        raise AssertionError(f"未预设的请求：{path}")

    global TRANSPORT
    TRANSPORT = ThreadSafeFake(handler)
    threads, out, errors = _start_pair(cred_json, "workbuddy", lambda adapter: adapter.refresh())
    try:
        assert owner_started.wait(5)
        assert _wait_until(lambda: refresh_guard.waiters(key) >= 1)
    finally:
        release.set()
    for t in threads:
        t.join(5)
        assert not t.is_alive()
    assert not errors, errors
    assert len(refresh_calls) == 1
    assert out[0][1].result == "ok" and out[1][1].result == "ok"
    for index in (0, 1):
        adapter, res = out[index]
        assert adapter.access == new_token and adapter.refresh_token == "wb-r2"
        assert res.detail["credential_update"]["accessToken"] == new_token
        assert res.detail["credential_update"]["refreshToken"] == "wb-r2"


# ---------------------------------------------------------------- Qoder

def test_qoder_concurrent_401_refreshes_once_and_both_get_new_token():
    cred = {"token": "q-old", "edition": "cn", "refresh_token": "q-r1", "machine_token": "mt"}
    cred_json = json.dumps(cred)
    key = refresh_guard.key_for("qoder", None, cred_json)
    owner_started, release = threading.Event(), threading.Event()
    status_barrier = threading.Barrier(2)
    refresh_calls = []

    def handler(request):
        path = request.url.path
        auth = request.headers.get("authorization", "")
        if path in (QD_CAMPAIGNS, QD_PLAN):
            if auth == "Bearer q-old":
                status_barrier.wait(timeout=5)
                return httpx.Response(401, json={})
            if auth == "Bearer q-new":
                return httpx.Response(200, json=QD_PLAN_PAID if path == QD_PLAN else {"campaigns": []})
            return httpx.Response(401, json={})
        if path == QD_REFRESH:
            refresh_calls.append(1)
            owner_started.set()
            assert release.wait(5)
            return httpx.Response(200, json={"token": "q-new", "refresh_token": "q-r2"})
        raise AssertionError(f"未预设的请求：{path}")

    global TRANSPORT
    TRANSPORT = ThreadSafeFake(handler)
    threads, out, errors = _start_pair(cred_json, "qoder", lambda adapter: adapter.probe())
    try:
        assert owner_started.wait(5)
        assert _wait_until(lambda: refresh_guard.waiters(key) >= 1)
    finally:
        release.set()
    for t in threads:
        t.join(5)
        assert not t.is_alive()
    assert not errors, errors
    assert len(refresh_calls) == 1
    assert out[0][1].result == "ok" and out[1][1].result == "ok"
    for index in (0, 1):
        adapter, res = out[index]
        assert adapter.token == "q-new" and adapter.auth_token == "q-new"
        assert adapter.refresh_token == "q-r2"
        assert res.detail["credential_update"]["token"] == "q-new"
        assert res.detail["credential_update"]["refresh_token"] == "q-r2"


# ---------------------------------------------------------------- Trae

def test_trae_concurrent_auth_failure_refreshes_once_and_both_get_new_token(monkeypatch):
    monkeypatch.setattr(local, "trae_storage_files", lambda: [])
    monkeypatch.setattr(local, "trae_device_keys", lambda did: {})
    stale = jwt(data={"id": "u1"}, exp=int(time.time()) + 3600)
    fresh = jwt(data={"id": "u1"}, exp=int(time.time()) + 7200)
    keys = trae.new_device_keypair()
    cred = {"token": stale, "uid": "u1", "refresh_token": "rt-old",
            "device_id": "1234567890123456", "machine_id": "m1",
            "device_private_key": keys["device_private_key"], "device_public_key": keys["device_public_key"]}
    cred_json = json.dumps(cred)
    key = refresh_guard.key_for("trae", None, cred_json)
    owner_started, release = threading.Event(), threading.Event()
    status_barrier = threading.Barrier(2)
    refresh_calls = []

    def handler(request):
        path = request.url.path
        auth = request.headers.get("authorization", "")
        if path == TRAE_STATUS:
            if auth == f"Cloud-IDE-JWT {stale}":
                status_barrier.wait(timeout=5)
                return httpx.Response(200, json={"code": 4014, "enable": False, "checked_in": False})
            if auth == f"Cloud-IDE-JWT {fresh}":
                return httpx.Response(200, json={"code": 0, "checked_in": True, "credits": 0, "enable": True})
            return httpx.Response(200, json={"code": 4014, "enable": False, "checked_in": False})
        if path == TRAE_EXCHANGE:
            refresh_calls.append(1)
            owner_started.set()
            assert release.wait(5)
            return httpx.Response(200, json={"Result": {"Token": fresh, "RefreshToken": "rt-new"}})
        raise AssertionError(f"未预设的请求：{path}")

    global TRANSPORT
    TRANSPORT = ThreadSafeFake(handler)
    threads, out, errors = _start_pair(cred_json, "trae", lambda adapter: adapter.probe())
    try:
        assert owner_started.wait(5)
        assert _wait_until(lambda: refresh_guard.waiters(key) >= 1)
    finally:
        release.set()
    for t in threads:
        t.join(5)
        assert not t.is_alive()
    assert not errors, errors
    assert len(refresh_calls) == 1
    assert out[0][1].result == "ok" and out[1][1].result == "ok"
    for index in (0, 1):
        adapter, res = out[index]
        assert adapter.token == fresh and adapter.refresh_token == "rt-new"
        assert res.detail["credential_update"]["token"] == fresh
        assert res.detail["credential_update"]["refresh_token"] == "rt-new"
