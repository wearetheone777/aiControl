"""三、跨进程锁：同一账号的刷新 / 写入在多个进程之间互斥（文件锁 + 退避）。

进程内的单飞（refresh_guard）与账号线程锁（locks.account_lock）管不住「面板 + 定时任务 + CLI」同时跑：
两个进程各拿同一枚 refreshToken 去续，后到的那个会把先到刚换到的令牌作废。这里给 refresh_account 的
整个临界区加跨进程文件锁；等锁的进程拿到锁后先看凭据是不是刚被别人换过，是就复用、不再发请求。

每一项都先红后绿。数据目录用 .testdata-session2（子进程要和父进程共用同一个库与密钥，所以这里不把
DATA_DIR 改到 tmp）；临时 HOME，不读真实 ~/.workbuddy；平台回包打本机回环的假上游，不碰真实接口。
"""
import base64
import json
import os
import pathlib
import subprocess
import sys
import threading
import time
from datetime import timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-session2")

import pytest

from app import config, db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.services import credential_service as creds  # noqa: E402
from app.services import locks  # noqa: E402
from app.switcher import renew  # noqa: E402

BACKEND = str(pathlib.Path(__file__).resolve().parents[1])
UID = "b1439e8b-6940-426f-8c55-2a43dd0f9461"
NOW = time.time()


def _jwt(sid: str, jti: str, exp: int) -> str:
    def seg(part):
        return base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()
    return f"{seg({'alg': 'none'})}.{seg({'sub': UID, 'sid': sid, 'jti': jti, 'exp': exp})}.sig"


def _cred(endpoint: str, sid: str = "sess-a") -> dict:
    return {"accessToken": _jwt(sid, f"jti-a-{sid}", int(NOW) + 10 * 86400),
            "refreshToken": _jwt(sid, f"jti-r-{sid}", int(NOW) + 30 * 86400),
            "uid": UID, "domain": "www.codebuddy.cn", "expiresAt": int((NOW + 10 * 86400) * 1000),
            "session_owner": "aiControl", "endpoint": endpoint}


def _add(cred, alias="并发续期"):
    return db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(cred)),
                                  "credential_issued_at": (config.now() - timedelta(days=20)).isoformat(timespec="seconds"),
                                  "created_at": db.now()})


def _no_local_files(*_args, **_kwargs):
    raise AssertionError("不该读本机客户端文件")


@pytest.fixture(autouse=True)
def world(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(pathlib.Path, "home", lambda: home)
    from app.adapters import local
    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [])
    monkeypatch.setattr(local, "read_workbuddy", _no_local_files)
    monkeypatch.setattr(renew, "external_auth_dirs", lambda extra=None: [])
    init_db()
    reset_data()
    yield
    reset_data()


# ------------------------------------------------------------------ 锁本身
def test_process_lock_is_exclusive_across_handles_and_reentrant_in_a_thread(tmp_path):
    with locks.process_lock(1):
        with locks.process_lock(1):                    # 同一线程可重入（refresh_account → save_credential）
            pass
        outcome = []

        def rival():                                   # 另一个线程 = 另一个句柄：拿不到
            try:
                with locks.process_lock(1, timeout=0.2):
                    outcome.append("acquired")
            except locks.LockBusy:
                outcome.append("busy")

        thread = threading.Thread(target=rival)
        thread.start()
        thread.join(5)
        assert outcome == ["busy"]
    with locks.process_lock(1, timeout=0.2):           # 释放后可以再拿
        pass


def test_lock_file_lives_under_the_data_dir():
    with locks.process_lock(4242):
        path = pathlib.Path(config.DATA_DIR) / "locks" / "account-4242.lock"
        assert path.is_file()


# ------------------------------------------------------------------ 拿不到锁 / 别人刚续过：跳过，不算失败
def test_refresh_account_reports_busy_when_the_lock_cannot_be_taken(monkeypatch):
    aid = _add(_cred("http://127.0.0.1:9"))
    seen = []

    def busy(account_id, *args, **kwargs):
        seen.append(account_id)
        raise locks.LockBusy("另一个进程正拿着账号锁")

    monkeypatch.setattr(locks, "process_lock", busy)
    out = creds.refresh_account(aid)
    assert out["ok"] is False and out["code"] == "refresh_busy"
    assert "另一个进程" in out["message"]
    assert seen == [aid]
    row = db.one("SELECT status, renew_fail_count, renew_retry_at FROM accounts WHERE id = ?", (aid,))
    assert (row["status"], row["renew_fail_count"], row["renew_retry_at"]) == ("active", 0, None)   # 不进重试队列


def test_patrol_treats_busy_and_refreshed_elsewhere_as_deferred(monkeypatch):
    aid = _add(_cred("http://127.0.0.1:9"))
    monkeypatch.setattr(creds, "refresh_account", lambda account_id: {
        "ok": False, "result": "skipped", "code": "refreshed_elsewhere", "message": "另一个进程刚刷新过"})
    out = creds.patrol(0)
    assert (out["checked"], out["failed"], out["revoked"], out["deferred"]) == (1, 0, 0, 1)
    row = db.one("SELECT renew_fail_count, renew_retry_at FROM accounts WHERE id = ?", (aid,))
    assert (row["renew_fail_count"], row["renew_retry_at"]) == (0, None)


def test_save_credential_still_writes_when_the_process_lock_is_busy(monkeypatch):
    """写入侧也走跨进程锁；等太久拿不到也不能把刚轮换到的令牌弄丢——记一行日志，照常落库。"""
    aid = _add(_cred("http://127.0.0.1:9"))
    warned = []

    def busy(account_id, *args, **kwargs):
        raise locks.LockBusy("busy")

    monkeypatch.setattr(locks, "process_lock", busy)
    from app.services import checkin_service as cs, runlog
    monkeypatch.setattr(runlog, "warn", lambda source, message: warned.append((source, message)))
    cs.save_credential(db.one("SELECT * FROM accounts WHERE id = ?", (aid,)), {"accessToken": "new-a", "refreshToken": "new-r"})
    stored = json.loads(security.decrypt(db.one("SELECT credential_ref FROM accounts WHERE id = ?", (aid,))["credential_ref"]))
    assert stored["refreshToken"] == "new-r"                   # 令牌没丢
    assert any("跨进程锁" in message for _source, message in warned)


# ------------------------------------------------------------------ 两个进程并发刷新：只有一个真的续了
CHILD = r'''
import json, sys
sys.path.insert(0, sys.argv[3])
from app import db
from app.services import credential_service as creds
db.init_db()
aid, marker = int(sys.argv[1]), sys.argv[2]
if marker != "-":
    open(marker, "w").close()              # 告诉父进程：我马上要去拿锁了
out = creds.refresh_account(aid)
print("RESULT " + json.dumps(out, ensure_ascii=False))
'''


class _Upstream:
    """本机假上游：只数续期请求。第一笔先扣住不放，直到父进程放行——保证 B 是在 A 续期期间启动的。"""

    def __init__(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        state = self.state = {"refresh": 0, "first": threading.Event(), "release": threading.Event()}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path.endswith("/v2/plugin/auth/token/refresh"):
                    state["refresh"] += 1
                    if state["refresh"] == 1:
                        state["first"].set()
                        state["release"].wait(60)
                    body = {"accessToken": "new-access", "refreshToken": "wb-r2", "expiresIn": 3600,
                            "domain": "www.codebuddy.cn"}
                else:
                    body = {"code": 0}
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.server.server_close()
        return False


def _result(proc):
    stdout, stderr = proc.communicate(timeout=90)
    assert proc.returncode == 0, f"子进程退出码 {proc.returncode}\n{stderr[-2000:]}"
    line = next(ln for ln in stdout.splitlines() if ln.startswith("RESULT "))
    return json.loads(line[len("RESULT "):])


def test_two_processes_refreshing_the_same_account_send_exactly_one_request(tmp_path):
    from app.adapters import local
    with _Upstream() as upstream:
        aid = _add(_cred(f"http://127.0.0.1:{upstream.port}"))
        data_dir = pathlib.Path(config.DB_PATH).parent
        home = tmp_path / "home"
        env = {**os.environ, "AICTRL_DATA_DIR": str(data_dir), "AICTRL_SEED": "0",
               "HOME": str(home), "USERPROFILE": str(home), "PYTHONIOENCODING": "utf-8"}

        def child(marker):
            return subprocess.Popen([sys.executable, "-c", CHILD, str(aid), marker, BACKEND], cwd=BACKEND, env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")

        first = child("-")
        try:
            assert upstream.state["first"].wait(60), "进程 A 没有发出续期请求"
            marker = tmp_path / "b-ready"
            second = child(str(marker))
            deadline = time.time() + 60
            while not marker.exists() and time.time() < deadline:
                time.sleep(0.05)
            assert marker.exists(), "进程 B 没有启动"
            time.sleep(0.8)                       # B 已在跨进程锁上等
            upstream.state["release"].set()
            out_a, out_b = _result(first), _result(second)
        finally:
            upstream.state["release"].set()

    assert upstream.state["refresh"] == 1, "平台收到了不止一次续期请求"
    assert out_a["ok"] is True, out_a
    assert out_b["ok"] is False and out_b["code"] == "refreshed_elsewhere", out_b
    assert "另一个进程刚刷新过" in out_b["message"]
    stored = json.loads(security.decrypt(db.one("SELECT credential_ref FROM accounts WHERE id = ?", (aid,))["credential_ref"]))
    assert stored["refreshToken"] == "wb-r2" and stored["accessToken"] == "new-access"
