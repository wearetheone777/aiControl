"""auto_accounts() 的口径：这个客户端能不能把「登录过的账号」自己列出来。

面板据此说两种话（frontend/dist/js/pages/switcher.js:97-104）：
  auto_accounts=True  → 「在客户端里登录过的账号会自动出现在这里，可直接切换」
  auto_accounts=False → 「先在客户端登录并完全退出，再点『为当前账号建档』」

以前只看客户端**族**（trae / workbuddy），于是百度搭子这种「客户端自己的 auth.json.accountProfiles
保存了多份账号档案、identity.profiles_of() 能全列出来、flow 还能直接按档案切换」的客户端被判成
manual=true：面板让它去逐个建档，实际点「切换」就能切过去。这里锁住三件事：

1. 能真列出账号的客户端（dumate / trae / workbuddy）auto_accounts=True；
2. 只有一个「当前账号」可读的（qoder / 豆包 / codebuddy / zcode）仍然 False——它们凭据文件里只有
   当前登录的那一份，列不出第二个账号，保守 manual 才是对的（逐账号登录后建档）；
3. 「能自动列账号」和「能用账号库凭据重新封装快照」是两件事：百度搭子属于前者不属于后者，
   所以预检不能说「切换时会自动补建」，缺快照的提示也不能让人去导入凭据。

不碰真实客户端与真实数据目录：客户端目录用临时目录伪造，数据目录是 backend/tests/.testdata
（gitignore 里已登记），每个用例前后清库、清快照。
"""
import base64
import json
import os
import shutil
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import host
from app.switcher import auto, flow, identity, locator

KEY = "badazi_cn"


@pytest.fixture()
def env():
    init_db()
    reset_data()
    for path in config.DATA_DIR.glob("profiles_*"):
        shutil.rmtree(path, ignore_errors=True)
    yield
    for path in config.DATA_DIR.glob("profiles_*"):
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture()
def api(monkeypatch):
    real = host.capable
    monkeypatch.setattr(host, "capable", lambda name: True if name == "login_switch" else real(name))
    # 这个接口会对「本机已安装」的客户端做只读探测：按纪律不碰真实客户端目录，统一换成「未登录」，
    # 用例只看 auto_accounts 这个字段（它只由 spec 决定，与探测结果无关）。
    monkeypatch.setattr(identity, "probe",
                        lambda spec, timeout=None: identity.ProbeResult("", False, "用例不读真实客户端"))
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


# ---------------------------------------------------------------- 造现场：客户端里存了两个账号档案
def _dumate_blob(key: bytes, value: str) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    iv = os.urandom(12)
    cookies = [{"name": "BDUSS", "value": value, "domain": ".baidu.com"}]
    sealed = AESGCM(key).encrypt(iv, json.dumps(cookies).encode(), None)
    return base64.b64encode(iv + sealed[-16:] + sealed[:-16]).decode()


def _write_dumate_auth(root: Path, active: str = "a") -> None:
    """auth.json：accountProfiles 里两个账号（accA / accB），activeProfileId 指当前登录的那个。"""
    root.mkdir(parents=True, exist_ok=True)
    key = os.urandom(32)
    (root / ".cookie-key").write_bytes(key)
    profiles_list = []
    for pid, account_id, name in (("p-a", "accA", "账号甲"), ("p-b", "accB", "账号乙")):
        profiles_list.append({"profileId": pid, "bceAccountId": account_id, "bceUserId": account_id,
                              "displayName": name, "encryptedCookies": _dumate_blob(key, f"{account_id}-cookie")})
    active_pid = "p-a" if active == "a" else "p-b"
    auth = {"activeProfileId": active_pid,
            "cookies": next(p["encryptedCookies"] for p in profiles_list if p["profileId"] == active_pid),
            "accountProfiles": profiles_list}
    (root / "auth.json").write_text(json.dumps(auth, ensure_ascii=False), encoding="utf-8")


def _spec(key: str, live: Path) -> dict:
    spec = dict(locator.get(key))
    spec.update({"data_dir": str(live), "process": []})
    return spec


# ---------------------------------------------------------------- 1. 百度搭子：能自动列账号
def test_dumate_can_list_its_own_accounts_so_it_is_not_manual(env, tmp_path):
    """客户端 auth.json 里存着两个账号档案、profiles_of() 都能读出来：面板不能再判 manual。"""
    live = tmp_path / "qianfan-desktop-app"
    _write_dumate_auth(live, "a")
    spec = _spec(KEY, live)

    profiles_list = identity.profiles_of(spec)
    assert {p["uid"] for p in profiles_list} == {"accA", "accB"}   # 客户端自己就列得出两个账号

    assert auto.auto_accounts(KEY, spec) is True, "百度搭子能列出账号，却被判成需要手动建档"

    rows = auto.merge_accounts(KEY, spec, identity.probe(spec), profiles_list, [])
    assert {row["uid"] for row in rows} == {"accA", "accB"}
    assert all(row["in_client"] and row["can_switch"] for row in rows)   # 两个都能直接切
    assert next(row for row in rows if row["uid"] == "accA")["active"] is True


def test_dumate_client_spec_says_auto_accounts_through_the_api(api):
    """面板拿到的就是这个字段：badazi_cn 的 auto_accounts 必须是 True（否则文案自相矛盾）。"""
    payload = api.get("/api/switcher/clients").json()
    clients = {item["key"]: item for item in payload["clients"]}
    assert clients[KEY]["auto_accounts"] is True


# ---------------------------------------------------------------- 2. 只有一个当前账号可读的：保守 manual
def test_clients_with_only_the_current_account_stay_manual(env, tmp_path):
    """qoder / 豆包 / codebuddy / zcode 的凭据文件里只有当前登录那一份，列不出第二个账号。"""
    empty = tmp_path / "nothing-here"
    for key in ("qoder_cn", "qoder_intl", "doubao_cn", "codebuddy_cn", "codebuddy_intl", "zcode"):
        spec = _spec(key, empty)
        assert identity.profiles_of(spec) == [], f"{key} 不该被当成能列账号的客户端"
        assert auto.auto_accounts(key, spec) is False, f"{key} 列不出账号，不该对用户说「账号会自动出现」"


def test_api_keeps_single_account_clients_manual(api):
    payload = api.get("/api/switcher/clients").json()
    clients = {item["key"]: item for item in payload["clients"]}
    for key in ("qoder_cn", "doubao_cn", "codebuddy_cn", "zcode"):
        assert clients[key]["auto_accounts"] is False, key
    # 能列账号的三家仍然是 True（Trae / WorkBuddy 一直如此）
    for key in ("trae_cn", "workbuddy_cn", KEY):
        assert clients[key]["auto_accounts"] is True, key


# ---------------------------------------------------------------- 3. 能列 ≠ 能用凭据合成
def test_only_trae_and_workbuddy_can_synthesize_snapshots(env):
    """百度搭子能自动列账号，但登录态不能按账号库凭据重新封装（没有 dumate 的封装器）。"""
    assert auto.can_synthesize("trae_cn") is True
    assert auto.can_synthesize("workbuddy_cn") is True
    for key in (KEY, "qoder_cn", "doubao_cn", "codebuddy_cn", "zcode"):
        assert auto.can_synthesize(key) is False, key


def test_dumate_missing_snapshot_hint_does_not_invite_importing_credentials(env, tmp_path):
    live = tmp_path / "qianfan-desktop-app"
    _write_dumate_auth(live, "a")
    hint = auto.missing_hint(KEY, "accZ", _spec(KEY, live), "accA")
    assert "在客户端登录该账号一次" in hint
    assert "导入它的凭据" not in hint, "百度搭子不能用账号库凭据合成快照，不该让人去导入凭据"


def test_dumate_preflight_does_not_promise_auto_build(env, tmp_path):
    """账号库里有个 badazi 凭据、快照与客户端档案都没有：预检不能说「切换时会自动补建」。"""
    live = tmp_path / "qianfan-desktop-app"
    _write_dumate_auth(live, "a")
    db.insert("accounts", {"platform": "badazi", "alias": "凭据号",
                           "credential_ref": security.encrypt(json.dumps({"uid": "accZ"}))})
    spec = _spec(KEY, live)

    assert auto.credential_for(KEY, "accZ") is not None        # 账号库里确实有凭据
    plan = flow.preflight(KEY, "accZ", spec)

    assert plan["target"]["restore"] != "auto_build"
    messages = " ".join(step["message"] for step in plan["steps"])
    assert "自动补建" not in messages, "预检承诺了切换时会自动合成快照，但百度搭子合成不了"
    assert "在客户端登录该账号一次" in messages
