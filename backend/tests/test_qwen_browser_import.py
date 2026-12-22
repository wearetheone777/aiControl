"""千问办公：从本机浏览器登录态导入（不装扩展）——解密 / 扫描 / 导入 / API 的本地测试。

不碰真实浏览器配置：全部在临时目录里造 Cookie 库；account-context 与浏览器 profile 列表都打桩。
"""
import hashlib
import json
import os
import sqlite3

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from starlette.testclient import TestClient

from app import db, security
from app.adapters import browser_cookies as bc
from app.db import init_db, reset_data
from app.main import app
from app.services import qwen_browser_import as qbi

KEY = b"k" * 32
SECRET = "session-secret-value-1"


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


def v10_blob(key: bytes, host: str, value: str, host_hash: bool = True) -> bytes:
    nonce = b"0123456789ab"
    plain = (hashlib.sha256(host.encode()).digest() if host_hash else b"") + value.encode("utf-8")
    return b"v10" + nonce + AESGCM(key).encrypt(nonce, plain, None)


def make_chromium_profile(tmp_path, rows, name="Default", browser="chrome", pref_name: str = ""):
    user_data = tmp_path / f"{browser}-{'userdata' if browser else 'profile'}"
    profile_dir = user_data / name
    (profile_dir / "Network").mkdir(parents=True, exist_ok=True)
    (user_data / "Local State").write_text("{}", encoding="utf-8")
    if pref_name:
        (profile_dir / "Preferences").write_text(json.dumps({"profile": {"name": pref_name}}), encoding="utf-8")
    conn = sqlite3.connect(str(profile_dir / "Network" / "Cookies"))
    conn.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, "
                 "encrypted_value BLOB, path TEXT, expires_utc INTEGER)")
    conn.executemany("INSERT INTO cookies VALUES (?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()
    return bc.BrowserProfile(browser, bc.BROWSER_NAMES[browser], user_data, profile_dir, "/no/such/browser", "chromium")


def test_decrypt_v10_roundtrip_with_and_without_host_hash():
    with_hash = v10_blob(KEY, ".qwenwork.cn", SECRET)
    assert bc.decrypt_v10(with_hash, KEY, ".qwenwork.cn") == SECRET
    without_hash = v10_blob(KEY, ".qwenwork.cn", SECRET, host_hash=False)
    assert bc.decrypt_v10(without_hash, KEY, ".qwenwork.cn") == SECRET
    with pytest.raises(Exception):
        bc.decrypt_v10(with_hash, b"x" * 32, ".qwenwork.cn")


def test_read_site_cookies_filters_hosts_expiry_and_decrypts(tmp_path, monkeypatch):
    monkeypatch.setattr(bc, "chromium_key", lambda user_data, name="": KEY)
    future = 13500000000000000          # Chromium 微秒（1601 起）
    past = 1
    rows = [
        (".qwenwork.cn", "session", "", v10_blob(KEY, ".qwenwork.cn", SECRET), "/", future),
        (".qwenwork.cn", "plain", "plain-value", b"", "/", 0),
        (".qwenwork.cn", "expired", "old", b"", "/", past),
        (".example.com", "other", "nope", b"", "/", 0),
        ("qwenwork.ai", "intl", "", v10_blob(KEY, "qwenwork.ai", "intl-value", host_hash=False), "/", 0),
    ]
    profile = make_chromium_profile(tmp_path, rows, pref_name="个人资料 1")
    assert profile.profile_name == "个人资料 1"
    out = bc.read_site_cookies(profile, ("qwenwork.cn",))
    names = {c["name"]: c["value"] for c in out["cookies"]}
    assert names == {"session": SECRET, "plain": "plain-value"}
    assert out["app_bound"] is False and out["via"] == "v10"


def test_read_site_cookies_app_bound_uses_browser_self_read(tmp_path, monkeypatch):
    rows = [(".qwenwork.cn", "token", "", b"v20" + b"0" * 40, "/", 0),
            (".qwenwork.cn", "_ga", "", b"v20" + b"0" * 40, "/", 0),
            (".qwenwork.ai", "_ga", "", b"v20" + b"0" * 40, "/", 0)]
    profile = make_chromium_profile(tmp_path, rows)
    calls = {}

    def fake_self_read(prof, base_host, domain_by_name, expected_names, timeout=0):
        calls["base"] = base_host
        calls["expected"] = set(expected_names)
        calls["domains"] = dict(domain_by_name)
        return [{"name": "token", "value": SECRET, "domain": ".qwenwork.cn", "path": "/"}]

    monkeypatch.setattr(bc, "_self_read_cookies", fake_self_read)
    out = bc.read_site_cookies(profile, ("qwenwork.cn", "qwenwork.ai"))
    assert out["app_bound"] is True and out["via"] == "browser_netlog"
    assert out["cookies"][0]["value"] == SECRET
    # 只有带登录类 Cookie（token）的国内站才启动浏览器；只有统计 Cookie 的 .ai 不启动
    assert calls["base"] == "qwenwork.cn" and "token" in calls["expected"] and "_ga" in calls["expected"]
    assert calls["domains"]["token"] == ".qwenwork.cn"

    def broken_self_read(prof, base_host, domain_by_name, expected_names, timeout=0):
        raise bc.BrowserCookieError("自读失败", "app_bound")

    monkeypatch.setattr(bc, "_self_read_cookies", broken_self_read)
    with pytest.raises(bc.BrowserCookieError) as err:
        bc.read_site_cookies(profile, ("qwenwork.cn",))
    assert err.value.code == "app_bound"
    with pytest.raises(bc.BrowserCookieError) as err2:
        bc.read_site_cookies(profile, ("qwenwork.cn",), allow_self_read=False)
    assert err2.value.code == "app_bound"


def test_read_site_cookies_reports_locked_browser(tmp_path, monkeypatch):
    profile = make_chromium_profile(tmp_path, [(".qwenwork.cn", "s", "v", b"", "/", 0)])
    monkeypatch.setattr(bc, "_is_locked", lambda path: True)
    with pytest.raises(bc.BrowserCookieError) as err:
        bc.read_site_cookies(profile, ("qwenwork.cn",))
    assert err.value.code == "browser_running"
    assert "Chrome" in err.value.message


def test_read_site_cookies_no_matching_cookie(tmp_path):
    profile = make_chromium_profile(tmp_path, [(".example.com", "s", "v", b"", "/", 0)])
    with pytest.raises(bc.BrowserCookieError) as err:
        bc.read_site_cookies(profile, ("qwenwork.cn",))
    assert err.value.code == "no_cookies"


def test_firefox_profile_cookies(tmp_path):
    root = tmp_path / "firefox"
    profile_dir = root / "Profiles" / "abc.default"
    profile_dir.mkdir(parents=True)
    conn = sqlite3.connect(str(profile_dir / "cookies.sqlite"))
    conn.execute("CREATE TABLE moz_cookies (host TEXT, name TEXT, value TEXT, path TEXT, expiry INTEGER)")
    conn.executemany("INSERT INTO moz_cookies VALUES (?, ?, ?, ?, ?)", [
        (".qwenwork.cn", "session", SECRET, "/", 0),
        (".qwenwork.cn", "expired", "old", "/", 1),
        (".example.com", "other", "x", "/", 0),
    ])
    conn.commit()
    conn.close()
    profile = bc.BrowserProfile("firefox", "Firefox", root, profile_dir, None, "firefox")
    out = bc.read_site_cookies(profile, ("qwenwork.cn",))
    assert [c["name"] for c in out["cookies"]] == ["session"]
    assert out["via"] == "firefox"


# ---------------------------------------------------------------- 扫描 / 导入服务

ACCOUNT_INFO = {"ok": True, "uid": "uid-157", "name": "157qianwenWork", "email": "",
                "balance": 415.84, "plan": "个人免费版"}


def cookie_profile(tmp_path, tmp_file, value=SECRET, browser="chrome"):
    rows = [(".qwenwork.cn", "session", value, b"", "/", 0)]
    return make_chromium_profile(tmp_path / tmp_file, rows, browser=browser)


def test_scan_reports_ready_existing_and_locked(tmp_path, monkeypatch):
    ready_profile = cookie_profile(tmp_path, "a", browser="chrome")
    existing_profile = cookie_profile(tmp_path, "b", value="other-cookie", browser="edge")
    locked_profile = make_chromium_profile(tmp_path / "c", [(".qwenwork.cn", "s", "v", b"", "/", 0)],
                                           browser="brave")
    profiles = [ready_profile, existing_profile, locked_profile]

    def fake_read(profile, hosts, allow_self_read=True):
        if profile is locked_profile:
            raise bc.BrowserCookieError("Brave 正在运行并独占 Cookie 数据库；请先完全关闭 Brave 再重试", "browser_running")
        return bc._chromium_site_cookies(profile, hosts, allow_self_read=False)

    monkeypatch.setattr(bc, "list_profiles", lambda: profiles)
    monkeypatch.setattr(bc, "read_site_cookies", fake_read)
    # account-context 按 Cookie 内容区分两个账号；老账号（扩展导入）没记 uid
    monkeypatch.setattr(qbi, "_context", lambda edition, cookie: ACCOUNT_INFO if cookie == f"session={SECRET}"
                        else {"ok": True, "uid": "uid-other", "name": "另一个号", "email": "",
                              "balance": 1.0, "plan": ""})
    # 已导入过的账户：存的是另一个号的 Cookie（同扩展导入的旧格式，没有 uid）
    db.insert("accounts", {"platform": "qwenwork", "alias": "另一个号", "status": "active",
                           "credential_ref": security.encrypt(json.dumps({"cookie": "session=other-cookie",
                                                                          "edition": "cn"})),
                           "created_at": db.now()})
    result = qbi.scan()
    by_browser = {(c["browser"], c["status"]): c for c in result["candidates"]}
    ready = by_browser[("Chrome", "ready")]
    assert ready["account"]["uid"] == "uid-157" and ready["account"]["name"] == "157qianwenWork"
    assert ready["account"]["balance"] == 415.84 and ready["existing_account"] is None
    existing = by_browser[("Edge", "existing")]
    assert existing["existing_account"]["alias"] == "另一个号"
    locked = by_browser[("Brave", "browser_running")]
    assert "关闭" in locked["message"]
    text = json.dumps(result, ensure_ascii=False)
    assert SECRET not in text and "other-cookie" not in text


def test_import_creates_updates_and_targets_account(tmp_path, monkeypatch):
    profile = cookie_profile(tmp_path, "a")
    monkeypatch.setattr(bc, "list_profiles", lambda: [profile])
    monkeypatch.setattr(qbi, "_context", lambda edition, cookie: ACCOUNT_INFO)

    first = qbi.import_candidate(profile.id, "cn")
    assert first["created"] is True and first["updated"] is False
    account_id = first["account"]["id"]
    assert first["account"]["platform"] == "qwenwork"
    assert "157qianwenWork" in first["message"]
    row = db.one("SELECT credential_ref FROM accounts WHERE id = ?", (account_id,))
    cred = json.loads(security.decrypt(row["credential_ref"]))
    assert cred["cookie"] == f"session={SECRET}" and cred["edition"] == "cn" and cred["uid"] == "uid-157"
    assert SECRET not in json.dumps(first, ensure_ascii=False)

    again = qbi.import_candidate(profile.id, "cn")
    assert again["created"] is False and again["updated"] is False
    assert "已经导入过" in again["message"] and again["account"]["id"] == account_id

    # 浏览器重新登录后 Cookie 变了：同一个账号 → 更新凭据
    profile2 = cookie_profile(tmp_path, "b", value="session-secret-value-2")
    monkeypatch.setattr(bc, "list_profiles", lambda: [profile2])
    updated = qbi.import_candidate(profile2.id, "cn")
    assert updated["created"] is False and updated["updated"] is True
    assert updated["account"]["id"] == account_id
    row = db.one("SELECT credential_ref FROM accounts WHERE id = ?", (account_id,))
    assert "session-secret-value-2" in json.loads(security.decrypt(row["credential_ref"]))["cookie"]

    # 显式指定 account_id：写入那个账号，不新建
    other_id = db.insert("accounts", {"platform": "qwenwork", "alias": "手动建的", "status": "disabled",
                                      "credential_ref": "", "created_at": db.now()})
    targeted = qbi.import_candidate(profile2.id, "cn", account_id=other_id)
    assert targeted["created"] is False and targeted["updated"] is True
    assert targeted["account"]["id"] == other_id and targeted["account"]["status"] == "active"


def test_import_errors_are_explicit(tmp_path, monkeypatch):
    profile = cookie_profile(tmp_path, "a")
    monkeypatch.setattr(bc, "list_profiles", lambda: [profile])
    monkeypatch.setattr(bc, "_is_locked", lambda path: True)
    with pytest.raises(ValueError) as err:
        qbi.import_candidate(profile.id, "cn")
    assert "关闭" in str(err.value)
    with pytest.raises(ValueError):
        qbi.import_candidate("chrome:Default:00000000", "cn")


def test_api_scan_and_import(tmp_path, monkeypatch):
    profile = cookie_profile(tmp_path, "a")
    monkeypatch.setattr(bc, "list_profiles", lambda: [profile])
    monkeypatch.setattr(qbi, "_context", lambda edition, cookie: ACCOUNT_INFO)
    with TestClient(app) as client:
        r = client.get("/api/qwenwork/browser-scan")
        assert r.status_code == 200
        body = r.json()
        assert body["candidates"][0]["status"] == "ready"
        assert SECRET not in r.text
        bad = client.post("/api/qwenwork/browser-import", json={})
        assert bad.status_code == 422
        ok = client.post("/api/qwenwork/browser-import",
                         json={"profile_id": profile.id, "edition": "cn"})
        assert ok.status_code == 200
        data = ok.json()
        assert data["created"] is True and data["account"]["alias"] == "157qianwenWork"
        assert SECRET not in ok.text
        bad_target = client.post("/api/qwenwork/browser-import",
                                 json={"profile_id": profile.id, "account_id": 999999})
        assert bad_target.status_code == 422
