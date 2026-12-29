"""P9 登录态切换测试：快照库、六步流程、防误覆盖守卫、回滚、token 回写、接口。

不碰真实客户端：客户端目录用临时目录伪造，进程/启动/探测/校验都注入假钩子。
"""
import json
import os
import shutil
import time
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.services import host
from app.main import app
from app.switcher import auto, flow, identity, locator, profiles, renew, sync
from app.switcher.profiles import ProfileError

KEY = "trae_cn"


@pytest.fixture()
def env(tmp_path):
    """每个用例一套干净的数据目录快照区和假客户端目录。"""
    init_db()
    reset_data()
    for path in config.DATA_DIR.glob("profiles_*"):
        shutil.rmtree(path, ignore_errors=True)
    live = tmp_path / "live"
    (live / "User" / "globalStorage").mkdir(parents=True)
    (live / "User" / "globalStorage" / "storage.json").write_text('{"v": 1}', encoding="utf-8")
    (live / "machineid").write_text("dev-a", encoding="utf-8")
    yield live
    for path in config.DATA_DIR.glob("profiles_*"):
        shutil.rmtree(path, ignore_errors=True)


def spec_of(live: Path) -> dict:
    return {"data_dir": str(live), "process": [], "residue": ["code.lock", "state.vscdb-wal"],
            "probe": {"method": "trae_storage", "timeout": 1},
            "verify": {"method": "trae_uid_log", "timeout": 1}}


class FakeProbe:
    def __init__(self, uid="", logged_in=True, message=""):
        self.uid = uid
        self.logged_in = logged_in
        self.message = message


def stop_ok(spec):
    return True, "假关闭"


def start_ok(spec):
    return True, "假启动"


# ---------------------------------------------------------------- 快照库

def test_save_restore_roundtrip(env):
    result = profiles.save(KEY, "uidA", env, meta={"probed_uid": "uidA"})
    assert result["files"] == 2 and not result["rotated"]
    target = Path(str(env) + "-restore")
    restored = profiles.restore(KEY, "uidA", target)
    assert restored["files"] == 2 and restored["generation"] == "current"
    assert (target / "machineid").read_text(encoding="utf-8") == "dev-a"


def test_two_generations_rotate(env):
    profiles.save(KEY, "uidA", env, meta={"probed_uid": "uidA"})
    env.joinpath("machineid").write_text("dev-b", encoding="utf-8")
    profiles.save(KEY, "uidA", env, meta={"probed_uid": "uidA"})
    env.joinpath("machineid").write_text("dev-c", encoding="utf-8")
    profiles.save(KEY, "uidA", env, meta={"probed_uid": "uidA"})
    root = profiles.root_for(KEY)
    assert (root / "uidA").is_file() and (root / "uidA.bak").is_file() and (root / "uidA.bak2").is_file()
    # 主快照坏了自动回退 .bak
    (root / "uidA").write_text("坏掉的密文", encoding="utf-8")
    target = Path(str(env) + "-restore")
    result = profiles.restore(KEY, "uidA", target)
    assert result["generation"] == ".bak"
    assert (target / "machineid").read_text(encoding="utf-8") == "dev-b"


def test_corrupt_all_generations_raise(env):
    profiles.save(KEY, "uidA", env, meta={"probed_uid": "uidA"})
    for name in ("uidA", "uidA.bak"):
        path = profiles.root_for(KEY) / name
        if path.exists():
            path.write_text("x", encoding="utf-8")
    with pytest.raises(ProfileError) as info:
        profiles.restore(KEY, "uidA", Path(str(env) + "-restore"))
    assert info.value.code == "bad_snapshot"


def test_path_traversal_in_snapshot_rejected(env):
    profiles.save(KEY, "uidA", env)
    # 手工塞一个带 .. 的快照（合法 Fernet，但内容非法）
    from app import security
    import base64
    manifest = {"version": 1, "files": [{"path": "../../evil.txt", "data": base64.b64encode(b"x").decode()}]}
    (profiles.root_for(KEY) / "uidB").write_text(security.encrypt(json.dumps(manifest)), encoding="utf-8")
    with pytest.raises(ProfileError) as info:
        profiles.read(KEY, "uidB")
    assert info.value.code == "bad_snapshot"


def test_foreign_machine_snapshot_rejected(env):
    profiles.save(KEY, "uidA", env)
    meta_path = profiles.root_for(KEY) / "uidA.meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["machine"] = "another-machine"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(ProfileError) as info:
        profiles.restore(KEY, "uidA", Path(str(env) + "-restore"))
    assert info.value.code == "foreign_snapshot"


def test_uid_whitelist_blocks_traversal(env):
    with pytest.raises(ProfileError):
        profiles.slot_dir(KEY, "../evil")
    with pytest.raises(ProfileError):
        profiles.slot_dir("../../x", "uidA")


def test_last_backup_and_restore(env):
    assert profiles.backup_last(KEY, env) is True
    env.joinpath("machineid").write_text("changed", encoding="utf-8")
    target = Path(str(env) + "-restore")
    profiles.restore_last(KEY, target)
    assert (target / "machineid").read_text(encoding="utf-8") == "dev-a"
    assert profiles.backup_last(KEY, Path(str(env) + "-missing")) is False


# ---------------------------------------------------------------- 六步流程

def test_switch_requires_confirm(env):
    profiles.save(KEY, "uidB", env)
    result = flow.switch(KEY, "uidB", spec_of(env), confirm=False,
                         stop_fn=stop_ok, start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe("uidA"), verify_fn=lambda s, u: FakeProbe(u))
    assert result["ok"] is False and "确认" in result["message"]


def test_switch_without_snapshot_refuses(env):
    result = flow.switch(KEY, "uidB", spec_of(env), confirm=True,
                         stop_fn=stop_ok, start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe("uidA"), verify_fn=lambda s, u: FakeProbe(u))
    assert result["ok"] is False and "没有快照" in result["message"]


def test_switch_happy_path_steps(env):
    profiles.save(KEY, "uidB", env, meta={"probed_uid": "uidB"})
    env.joinpath("code.lock").write_text("lock", encoding="utf-8")
    profiles.set_current(KEY, "uidA")
    result = flow.switch(KEY, "uidB", spec_of(env), confirm=True,
                         stop_fn=stop_ok, start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe("uidA"),
                         verify_fn=lambda s, u: FakeProbe(u))
    assert result["ok"] is True and not result["rolled_back"]
    stages = [step["stage"] for step in result["steps"]]
    assert stages == ["precheck", "stop", "backup", "backup", "restore", "restore", "start", "verify"]
    assert not (env / "code.lock").exists()           # 残留清理
    assert profiles.get_current(KEY) == "uidB"


def test_switch_guard_skips_writeback_on_mismatch(env):
    """探测到的登录账号与标记不一致：只写 last，不回写账号槽（防止误覆盖）。"""
    profiles.save(KEY, "uidB", env, meta={"probed_uid": "uidB"})
    profiles.save(KEY, "uidA", env, meta={"probed_uid": "uidA"})
    profiles.set_current(KEY, "uidA")
    env.joinpath("machineid").write_text("polluted", encoding="utf-8")   # 现场已被污染
    result = flow.switch(KEY, "uidB", spec_of(env), confirm=True,
                         stop_fn=stop_ok, start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe("uidC"),          # 实际登录是第三个账号
                         verify_fn=lambda s, u: FakeProbe(u))
    assert result["ok"] is True
    backup = [s for s in result["steps"] if s["stage"] == "backup"]
    assert any("不一致，跳过回写" in s["message"] for s in backup)
    # uidA 的快照没被污染
    target = Path(str(env) + "-check")
    profiles.restore(KEY, "uidA", target)
    # uidA 快照建自 dev-a 时代，内容应保持 dev-a；last 里才是 polluted
    last = Path(str(env) + "-last")
    profiles.restore_last(KEY, last)
    assert (last / "machineid").read_text(encoding="utf-8") == "polluted"


def test_switch_verify_mismatch_warns_but_ok(env):
    profiles.save(KEY, "uidB", env, meta={"probed_uid": "uidB"})
    result = flow.switch(KEY, "uidB", spec_of(env), confirm=True,
                         stop_fn=stop_ok, start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe("uidA"),
                         verify_fn=lambda s, u: FakeProbe("", message="20 秒内未确认登录身份"))
    assert result["ok"] is True and result["rolled_back"] is False
    assert any(s["stage"] == "verify" and s["status"] == "warn" for s in result["steps"])
    assert "未确认" in result["message"]


def test_switch_restore_failure_rolls_back(env):
    profiles.save(KEY, "uidB", env, meta={"probed_uid": "uidB"})
    # 把目标快照弄坏：restore 会抛错，流程应回滚 last 并重启
    (profiles.root_for(KEY) / "uidB").write_text("坏", encoding="utf-8")
    result = flow.switch(KEY, "uidB", spec_of(env), confirm=True,
                         stop_fn=stop_ok, start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe("uidA"),
                         verify_fn=lambda s, u: FakeProbe(u))
    assert result["ok"] is False and result["rolled_back"] is True
    assert any(s["stage"] == "rollback" for s in result["steps"])


def test_switch_aborts_when_client_wont_close(env):
    """客户端关不掉（强杀也没退）时中止：不在运行中的客户端上写登录态文件。"""
    profiles.save(KEY, "uidB", env, meta={"probed_uid": "uidB"})
    env.joinpath("machineid").write_text("before", encoding="utf-8")
    result = flow.switch(KEY, "uidB", spec_of(env), confirm=True,
                         stop_fn=lambda s: (False, "客户端仍在运行"),
                         start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe("uidA"),
                         verify_fn=lambda s, u: FakeProbe(u))
    assert result["ok"] is False and "手动退出" in result["message"]
    assert (env / "machineid").read_text(encoding="utf-8") == "before"     # 没动过文件


def test_save_current_aborts_when_client_wont_close(env):
    result = flow.save_current(KEY, "uidA", spec_of(env),
                               probe_fn=lambda s: FakeProbe("uidA"),
                               stop_fn=lambda s: (False, "客户端仍在运行"), start_fn=start_ok)
    assert result["ok"] is False and not profiles.probe(KEY, "uidA")["exists"]


def test_rollback_restores_last(env):
    profiles.backup_last(KEY, env)
    env.joinpath("machineid").write_text("after-switch", encoding="utf-8")
    result = flow.rollback(KEY, {"data_dir": str(env), "process": []}, start_fn=start_ok)
    assert result["ok"] is True
    assert (env / "machineid").read_text(encoding="utf-8") == "dev-a"


def test_rollback_restores_marker_from_last(env):
    profiles.backup_last(KEY, env, probed_uid="uidA")
    profiles.set_current(KEY, "uidB")
    result = flow.rollback(KEY, {"data_dir": str(env), "process": []}, start_fn=start_ok)
    assert result["ok"] is True and profiles.get_current(KEY) == "uidA"


def test_rollback_aborts_when_client_wont_close(env, monkeypatch):
    profiles.backup_last(KEY, env)
    env.joinpath("machineid").write_text("after-switch", encoding="utf-8")
    monkeypatch.setattr(flow.procs, "alive", lambda names: True)
    result = flow.rollback(KEY, {"data_dir": str(env), "process": ["fake.exe"]},
                           start_fn=start_ok, stop_fn=lambda s: (False, "客户端仍在运行"))
    assert result["ok"] is False and "手动退出" in result["message"]
    assert (env / "machineid").read_text(encoding="utf-8") == "after-switch"


def test_save_current_rejects_mismatched_login(env):
    result = flow.save_current(KEY, "uidA", spec_of(env),
                               probe_fn=lambda s: FakeProbe("uidB"), stop_fn=stop_ok, start_fn=start_ok)
    assert result["ok"] is False and "不一致" in result["message"]
    assert not profiles.probe(KEY, "uidA")["exists"]


def test_save_current_writes_snapshot(env):
    result = flow.save_current(KEY, "uidA", spec_of(env),
                               probe_fn=lambda s: FakeProbe("uidA"), stop_fn=stop_ok, start_fn=start_ok)
    assert result["ok"] is True
    info = profiles.probe(KEY, "uidA")
    assert info["exists"] and info["files"] == 2
    assert profiles.get_current(KEY) == "uidA"


# ---------------------------------------------------------------- 同步

def test_renewal_owner_follows_live_login(env):
    spec = spec_of(env)
    spec["probe"] = {"method": "doubao_cookies", "timeout": 1}    # 探测必然失败 → fail-open
    assert sync.renewal_owner(KEY, "uidA", spec) == "aiControl"


def test_trae_token_writeback_roundtrip(env):
    """新 token 写回 Trae 快照：重新加密后还能解出，客户端读到的就是新 token。"""
    from app.adapters import local
    env_storage = {"iCubeAuthInfo://icube.cloudide": _tc({"accessToken": "old", "refreshToken": "oldref"})}
    env.joinpath("User", "globalStorage", "storage.json").write_text(json.dumps(env_storage), encoding="utf-8")
    profiles.save(KEY, "uidA", env, meta={"probed_uid": "uidA"})
    result = sync.write_tokens(KEY, "uidA", "newtok", "newref")
    assert result["ok"] is True
    files = {item["path"]: item["data"] for item in profiles.read(KEY, "uidA")}
    storage = json.loads(files["User\\globalStorage\\storage.json"].decode("utf-8"))
    data = json.loads(local._decrypt_icube(storage["iCubeAuthInfo://icube.cloudide"]))
    assert data["accessToken"] == "newtok" and data["refreshToken"] == "newref"


def _tc(data: dict) -> str:
    from app.switcher.sync import _encrypt_trae_blob
    return _encrypt_trae_blob(json.dumps(data))


def test_write_tokens_unsupported_client(env):
    profiles.save("workbuddy_cn", "uidA", env)
    result = sync.write_tokens("workbuddy_cn", "uidA", "tok")
    assert result["ok"] is False and "不能离线重新加密" in result["message"]


def test_bind_account_and_slots(env):
    account_id = db.insert("accounts", {"platform": "trae", "alias": "测试号", "status": "active",
                                        "credential_ref": "", "created_at": db.now()})
    profiles.save(KEY, "uidA", env, meta={"probed_uid": "uidA"})
    sync.bind_account(account_id, KEY, "uidA")
    slots = sync.slots(KEY)
    assert slots and slots[0]["account"]["alias"] == "测试号"


def test_account_is_client_managed_follows_live_login(env, monkeypatch):
    """绑定快照还不够：客户端此刻必须登录着这个 uid，才把续期交给客户端。"""
    account_id = db.insert("accounts", {"platform": "trae", "alias": "测试号", "status": "active",
                                        "credential_ref": "", "created_at": db.now()})
    profiles.save(KEY, "uidA", env, meta={"probed_uid": "uidA"})
    sync.bind_account(account_id, KEY, "uidA")
    account = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))

    monkeypatch.setattr(identity, "probe", lambda spec: FakeProbe("uidA"))
    assert sync.account_is_client_managed(account) is True

    monkeypatch.setattr(identity, "probe", lambda spec: FakeProbe("uidB"))
    assert sync.account_is_client_managed(account) is False


def test_account_is_client_managed_fails_open(env, monkeypatch):
    """没有绑定 / 探测抛异常时按 aiControl 续期，不要把签到打断。"""
    account_id = db.insert("accounts", {"platform": "trae", "alias": "测试号", "status": "active",
                                        "credential_ref": "", "created_at": db.now()})
    account = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    assert sync.account_is_client_managed(account) is False

    profiles.save(KEY, "uidA", env, meta={"probed_uid": "uidA"})
    sync.bind_account(account_id, KEY, "uidA")

    def boom(spec):
        raise OSError("客户端目录读不了")

    monkeypatch.setattr(identity, "probe", boom)
    assert sync.account_is_client_managed(account) is False


def test_write_back_updates_bound_trae_snapshot(env):
    """续期后的新 token 经 write_back 写回快照，客户端下次还原就是新令牌。"""
    from app.adapters import local
    env_storage = {"iCubeAuthInfo://icube.cloudide": _tc({"accessToken": "old", "refreshToken": "oldref"})}
    env.joinpath("User", "globalStorage", "storage.json").write_text(json.dumps(env_storage), encoding="utf-8")
    profiles.save(KEY, "uidA", env, meta={"probed_uid": "uidA"})
    account_id = db.insert("accounts", {"platform": "trae", "alias": "测试号", "status": "active",
                                        "credential_ref": "", "created_at": db.now()})
    sync.bind_account(account_id, KEY, "uidA")
    account = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))

    notes = sync.write_back(account, {"token": "newtok", "refresh_token": "newref"})
    assert notes and notes[0]["ok"] is True
    files = {item["path"]: item["data"] for item in profiles.read(KEY, "uidA")}
    storage = json.loads(files["User\\globalStorage\\storage.json"].decode("utf-8"))
    data = json.loads(local._decrypt_icube(storage["iCubeAuthInfo://icube.cloudide"]))
    assert data["accessToken"] == "newtok" and data["refreshToken"] == "newref"


def test_write_back_skips_unsupported_client(env):
    profiles.save("workbuddy_cn", "uidA", env)
    account_id = db.insert("accounts", {"platform": "workbuddy", "alias": "测试号", "status": "active",
                                        "credential_ref": "", "created_at": db.now()})
    sync.bind_account(account_id, "workbuddy_cn", "uidA")
    account = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    assert sync.write_back(account, {"accessToken": "newtok"}) == []


def test_channel_service_disables_refresh_for_client_managed(env, monkeypatch):
    """构造适配器时把续期归属传下去：客户端在登录就关掉 aiControl 的自动续期。"""
    from app import security
    from app.adapters.mock import MockAdapter
    from app.services import channel_service

    account_id = db.insert("accounts", {
        "platform": "trae", "alias": "测试号", "status": "active",
        "credential_ref": security.encrypt(json.dumps({"token": "t", "refresh_token": "r"})),
        "created_at": db.now()})
    profiles.save(KEY, "uidA", env, meta={"probed_uid": "uidA"})
    sync.bind_account(account_id, KEY, "uidA")
    account = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))

    monkeypatch.setattr(channel_service, "get_adapter",
                        lambda platform, credential=None, dry_run=False: MockAdapter(platform_key=platform))
    monkeypatch.setattr(identity, "probe", lambda spec: FakeProbe("uidA"))
    assert channel_service.build(account).allow_refresh is False

    monkeypatch.setattr(identity, "probe", lambda spec: FakeProbe("uidB"))
    assert channel_service.build(account).allow_refresh is True


def test_trae_refresh_respects_client_management():
    """allow_refresh=False 时既不发续期请求，手动续期也给出明确提示。"""
    from app.adapters.trae import TraeAdapter

    adapter = TraeAdapter(credential=json.dumps({"token": "t", "refresh_token": "r"}))
    adapter.allow_refresh = False
    assert adapter._refresh() is False
    result = adapter.refresh()
    assert result.result == "no_entry" and result.code == "refresh_managed_by_client"


def test_save_credential_writes_back_bound_snapshot(env):
    """签到 / 续期落库新凭据时，绑定快照的 Trae 账号同步拿到新 token。"""
    from app import security
    from app.adapters import local
    from app.services import checkin_service as cs

    old = {"token": "old", "refresh_token": "oldref"}
    env_storage = {"iCubeAuthInfo://icube.cloudide": _tc(old)}
    env.joinpath("User", "globalStorage", "storage.json").write_text(json.dumps(env_storage), encoding="utf-8")
    profiles.save(KEY, "uidA", env, meta={"probed_uid": "uidA"})
    account_id = db.insert("accounts", {
        "platform": "trae", "alias": "测试号", "status": "active",
        "credential_ref": security.encrypt(json.dumps(old)), "created_at": db.now()})
    sync.bind_account(account_id, KEY, "uidA")
    account = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))

    notes = cs.save_credential(account, {"token": "newtok", "refresh_token": "newref"})
    assert notes and notes[0]["ok"] is True
    files = {item["path"]: item["data"] for item in profiles.read(KEY, "uidA")}
    storage = json.loads(files["User\\globalStorage\\storage.json"].decode("utf-8"))
    data = json.loads(local._decrypt_icube(storage["iCubeAuthInfo://icube.cloudide"]))
    assert data["token"] == "newtok" and data["refresh_token"] == "newref"


# ---------------------------------------------------------------- 定位配置

def test_all_client_specs_load():
    specs = locator.all()
    assert len(specs) >= 9
    for key, spec in specs.items():
        assert spec["key"] == key and spec["name"]
        assert spec["platforms"] and spec["data_dir"] and spec["process"]
        assert spec.get("probe", {}).get("method") and spec.get("verify", {}).get("method")


def test_key_for_account_maps_platform_and_edition():
    assert locator.key_for_account("trae", "cn") == "trae_cn"
    assert locator.key_for_account("qoder", "intl") == "qoder_intl"
    assert locator.key_for_account("doubao", "intl") in (None, "doubao_cn")


def test_workbuddy_probe_reads_plain_uid_without_key(tmp_path):
    """token 是信封、没有密钥时也要能探测出 uid（account.uid 是明文），不能报错。"""
    auth_dir = tmp_path / "auth"
    auth_dir.mkdir()
    (auth_dir / "workbuddy-desktop.info").write_text(json.dumps({
        "auth": {"accessToken": {"$wbEncrypted": {"envelope": "x", "keyId": "abcdef0123456789"}}},
        "account": {"uid": "u-123"}}), encoding="utf-8")
    spec = {"data_dir": str(tmp_path), "auth_file": str(Path("auth") / "workbuddy-desktop.info"),
            "probe": {"method": "workbuddy_auth", "timeout": 1}}
    result = identity.probe(spec)
    assert result.uid == "u-123" and result.logged_in is True


def test_qoder_intl_probe_handles_glob_dirs(tmp_path, monkeypatch):
    """国际版目录是 com.qoder.app* 前缀匹配：探测不能因为路径排序抛异常。"""
    root = tmp_path / "com.qoder.app"
    root.mkdir()
    spec = {"data_dir": str(root), "edition": "intl", "probe": {"method": "qoder_auth", "timeout": 1}}
    result = identity.probe(spec)
    assert result.logged_in is False                     # 没有 auth.v1.dat
    assert "Path.stat" not in result.message             # 不再出现实现错误



# ---------------------------------------------------------------- 百度搭子（DuMate）客户端

def _dumate_blob(key: bytes, value: str) -> str:
    import base64
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    iv = os.urandom(12)
    cookies = [{"name": "BDUSS", "value": value, "domain": ".baidu.com"},
               {"name": "bce-user-info", "value": '"csrf1"', "domain": "console.bce.baidu.com"}]
    sealed = AESGCM(key).encrypt(iv, json.dumps(cookies).encode(), None)
    return base64.b64encode(iv + sealed[-16:] + sealed[:-16]).decode()


def _write_dumate_auth(root: Path, active: str = "a", keep_key: bytes | None = None) -> bytes:
    root.mkdir(parents=True, exist_ok=True)
    key = keep_key or os.urandom(32)
    (root / ".cookie-key").write_bytes(key)
    blobs, profiles_list = {}, []
    for pid, account_id, name in (("p-a", "accA", "账号甲"), ("p-b", "accB", "账号乙")):
        blob = _dumate_blob(key, f"{account_id}-cookie")
        blobs[pid] = blob
        profiles_list.append({"profileId": pid, "bceAccountId": account_id, "bceUserId": account_id,
                              "displayName": name, "encryptedCookies": blob})
    active_pid = "p-a" if active == "a" else "p-b"
    auth = {"activeProfileId": active_pid, "cookies": blobs[active_pid], "accountProfiles": profiles_list}
    (root / "auth.json").write_text(json.dumps(auth, ensure_ascii=False), encoding="utf-8")
    return key


def test_badazi_client_spec_is_loaded_with_subset_snapshot():
    spec = locator.get("badazi_cn")
    assert spec and spec["platforms"] == ["badazi"] and spec["edition"] == "cn"
    assert locator.key_for_account("badazi", "cn") == "badazi_cn"
    assert spec["snapshot_files"] == ["auth.json", ".cookie-key"]
    assert spec["probe"]["method"] == "dumate_auth" and spec["verify"]["method"] == "dumate_auth"


def test_dumate_probe_reads_active_profile_from_auth_json(tmp_path):
    from app.adapters import local
    spec = {"data_dir": str(tmp_path), "probe": {"method": "dumate_auth", "timeout": 1}}
    _write_dumate_auth(tmp_path, "a")
    info = local.read_dumate_auth(str(tmp_path))
    assert info["uid"] == "accA" and info["display_name"] == "账号甲" and info["profile_count"] == 2
    assert "BDUSS=accA-cookie" in info["cookie"] and info["csrf"] == "csrf1"
    result = identity.probe(spec)
    assert result.logged_in and result.uid == "accA" and "账号甲" in result.message

    _write_dumate_auth(tmp_path, "b", keep_key=(tmp_path / ".cookie-key").read_bytes())
    result = identity.probe(spec)
    assert result.logged_in and result.uid == "accB" and "账号乙" in result.message

    (tmp_path / "auth.json").write_text("{broken", encoding="utf-8")
    result = identity.probe(spec)
    assert result.logged_in is False and ("auth.json" in result.message or "JSON" in result.message)
    missing = identity.probe({"data_dir": str(tmp_path / "nope"), "probe": {"method": "dumate_auth"}})
    assert missing.logged_in is False


def test_dumate_snapshot_files_subset_and_missing_files(tmp_path):
    live = tmp_path / "live"
    _write_dumate_auth(live, "a")
    (live / "Cache").mkdir()
    (live / "Cache" / "big.bin").write_bytes(b"x" * 2048)
    only = ["auth.json", ".cookie-key"]
    result = profiles.save("badazi_cn", "accA", live, meta={"probed_uid": "accA"}, snapshot_files=only)
    assert result["files"] == 2
    paths = {item["path"] for item in profiles.read("badazi_cn", "accA")}
    assert paths == {"auth.json", ".cookie-key"}
    target = tmp_path / "restore"
    profiles.restore("badazi_cn", "accA", target)
    assert (target / "auth.json").is_file() and (target / ".cookie-key").read_bytes() == (live / ".cookie-key").read_bytes()
    assert not (target / "Cache").exists()

    assert profiles.backup_last("badazi_cn", live, probed_uid="accA", snapshot_files=only) is True
    assert {item["path"] for item in profiles.read("badazi_cn", "last")} == {"auth.json", ".cookie-key"}

    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ProfileError) as info:
        profiles.save("badazi_cn", "accB", empty, snapshot_files=only)
    assert info.value.code == "no_live_files"
    assert profiles.backup_last("badazi_cn", empty, snapshot_files=only) is False

    refreshed = sync.refresh_snapshot("badazi_cn", "accA", live_dir=live, probed_uid="accA")
    assert refreshed["ok"] and refreshed["files"] == 2


def test_dumate_account_switch_flow_roundtrip(tmp_path):
    """两个账号各自建档后，按六步流程来回切换；只还原 auth.json + .cookie-key，缓存与原账号数据不动。"""
    live = tmp_path / "qianfan-desktop-app"
    _write_dumate_auth(live, "a")
    cache = live / "Cache" / "big.bin"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"cache")
    xdg = live / "qianfan_desk_xdg" / "accA" / "data"
    xdg.mkdir(parents=True)
    (xdg / "opencode.db").write_bytes(b"db")
    spec = dict(locator.get("badazi_cn"))
    spec.update({"data_dir": str(live), "process": []})
    only = spec["snapshot_files"]

    profiles.save("badazi_cn", "accA", live, meta={"probed_uid": "accA"}, snapshot_files=only)
    _write_dumate_auth(live, "b", keep_key=(live / ".cookie-key").read_bytes())
    profiles.save("badazi_cn", "accB", live, meta={"probed_uid": "accB"}, snapshot_files=only)
    profiles.set_current("badazi_cn", "accB")

    first = flow.switch("badazi_cn", "accA", spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok)
    assert first["ok"] is True and "已切换至账号 accA" in first["message"], first
    auth = json.loads((live / "auth.json").read_text(encoding="utf-8"))
    assert auth["activeProfileId"] == "p-a"
    assert identity.probe(spec).uid == "accA" and profiles.get_current("badazi_cn") == "accA"
    assert cache.read_bytes() == b"cache" and (xdg / "opencode.db").is_file()
    assert {item["path"] for item in profiles.read("badazi_cn", "last")} == {"auth.json", ".cookie-key"}

    second = flow.switch("badazi_cn", "accB", spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok)
    assert second["ok"] is True and "已切换至账号 accB" in second["message"], second
    auth = json.loads((live / "auth.json").read_text(encoding="utf-8"))
    assert auth["activeProfileId"] == "p-b"
    assert identity.probe(spec).uid == "accB" and profiles.get_current("badazi_cn") == "accB"


def test_dumate_direct_profile_switch_without_snapshots(tmp_path):
    """客户端 auth.json 里已保存多个账号档案时：不需要先建档也能直接来回切，回滚走 last 快照。"""
    live = tmp_path / "qianfan-desktop-app"
    _write_dumate_auth(live, "b")
    spec = dict(locator.get("badazi_cn"))
    spec.update({"data_dir": str(live), "process": []})
    profiles_list = identity.profiles_of(spec)
    assert {p["uid"] for p in profiles_list} == {"accA", "accB"}
    assert next(p for p in profiles_list if p["active"])["uid"] == "accB"
    assert identity.has_profile(spec, "accA") and not identity.has_profile(spec, "accZ")
    assert identity.profiles_of({"probe": {"method": "trae_storage"}, "data_dir": str(live)}) == []

    first = flow.switch("badazi_cn", "accA", spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok)
    assert first["ok"] is True and "已切换至账号 accA" in first["message"], first
    restore_steps = [s for s in first["steps"] if s["stage"] == "restore" and s["status"] == "ok"]
    assert restore_steps and "客户端内已保存的账号档案" in restore_steps[-1]["message"]
    auth = json.loads((live / "auth.json").read_text(encoding="utf-8"))
    assert auth["activeProfileId"] == "p-a" and auth["cookies"] == auth["accountProfiles"][0]["encryptedCookies"]
    assert identity.probe(spec).uid == "accA" and profiles.get_current("badazi_cn") == "accA"
    # 切换前现场已存为 last（只有两个文件）
    assert {item["path"] for item in profiles.read("badazi_cn", "last")} == {"auth.json", ".cookie-key"}

    second = flow.switch("badazi_cn", "accB", spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok)
    assert second["ok"] is True and "已切换至账号 accB" in second["message"], second
    assert identity.probe(spec).uid == "accB" and profiles.get_current("badazi_cn") == "accB"

    rolled = flow.rollback("badazi_cn", spec, start_fn=start_ok)
    assert rolled["ok"] is True
    assert identity.probe(spec).uid == "accA" and profiles.get_current("badazi_cn") == "accA"


def test_dumate_unknown_profile_without_snapshot_is_refused(tmp_path):
    live = tmp_path / "qianfan-desktop-app"
    _write_dumate_auth(live, "a")
    spec = dict(locator.get("badazi_cn"))
    spec.update({"data_dir": str(live), "process": []})
    result = flow.switch("badazi_cn", "ghost", spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok)
    assert result["ok"] is False and "没有快照" in result["message"]
    assert identity.probe(spec).uid == "accA"                 # 什么都没动


def test_dumate_activate_profile_rejects_missing_or_broken_profile(tmp_path):
    from app.adapters import local
    live = tmp_path / "qianfan-desktop-app"
    _write_dumate_auth(live, "a")
    with pytest.raises(local.LocalImportError) as err:
        local.activate_dumate_profile(str(live), "ghost")
    assert "没有 ghost" in str(err.value)
    auth = json.loads((live / "auth.json").read_text(encoding="utf-8"))
    auth["accountProfiles"][1]["encryptedCookies"] = ""
    (live / "auth.json").write_text(json.dumps(auth), encoding="utf-8")
    with pytest.raises(local.LocalImportError) as err:
        local.activate_dumate_profile(str(live), "accB")
    assert "重新登录" in str(err.value)
    assert json.loads((live / "auth.json").read_text(encoding="utf-8"))["activeProfileId"] == "p-a"

# ---------------------------------------------------------------- 接口

@pytest.fixture()
def api(monkeypatch):
    # 切换相关接口在真实宿主机上才可用；测试注入能力开关，避免 Linux CI 上被宿主机检测拦住
    real = host.capable
    monkeypatch.setattr(host, "capable", lambda name: True if name == "login_switch" else real(name))
    with TestClient(app) as client:
        yield client


def test_switcher_clients_endpoint(api):
    payload = api.get("/api/switcher/clients").json()
    assert payload["supported"] is True
    assert {c["key"] for c in payload["clients"]} >= {"trae_cn", "workbuddy_cn", "doubao_cn", "badazi_cn"}
    for item in payload["clients"]:
        assert "current" in item and "slots" in item


def test_switcher_snapshot_requires_confirm(api):
    response = api.post("/api/switcher/snapshot", json={"client": KEY, "uid": "uidA"})
    assert response.status_code == 422 and "确认" in response.json()["detail"]


def test_switcher_switch_requires_confirm(api):
    response = api.post("/api/switcher/switch", json={"client": KEY, "uid": "uidA"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is False and "确认" in payload["message"]


def test_switcher_unknown_client(api):
    response = api.post("/api/switcher/switch", json={"client": "nope", "uid": "x", "confirm": True})
    assert response.status_code == 404


def test_switcher_bind_checks_snapshot(api):
    account = api.post("/api/accounts", json={"platform": "trae", "alias": "绑定号", "credential_ref": ""}).json()
    response = api.post("/api/switcher/bind",
                        json={"client": KEY, "uid": "ghost", "account_id": account["id"]})
    assert response.status_code == 404 and "建档" in response.json()["detail"]

def test_badazi_identity_username_reads_browser_login_display_name():
    from app.services import account_identity
    cred = json.dumps({"cookie": "BDUSS=bd; bce-login-display-name=%E6%B5%8B%E8%AF%95%E5%8F%B7; bce-user-info=x",
                       "csrf": "x"})
    assert account_identity.username_of("badazi", cred) == "测试号"


def test_badazi_identity_username_reads_active_profile_display_name(tmp_path, monkeypatch):
    from app.services import account_identity
    monkeypatch.setenv("APPDATA", str(tmp_path))
    live = tmp_path / "qianfan-desktop-app"          # 凭据里的 auth_dir 只允许指向客户端数据目录
    _write_dumate_auth(live, "a")
    cred = json.dumps({"local": True, "auth_dir": str(live)})
    assert account_identity.username_of("badazi", cred) == "账号甲"
    _write_dumate_auth(live, "b", keep_key=(live / ".cookie-key").read_bytes())
    assert account_identity.username_of("badazi", cred) == "账号乙"



# ---------------------------------------------------------------- 真实登录态格式（2026-12-22 本机实测）

def _b64url(raw: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def test_trae_probe_reads_uid_from_nested_jwt_data_id(tmp_path, monkeypatch):
    """Trae 新版 accessToken 的 uid 在 JWT 的 data.id 里（{"data":{"id":"2328..."}}），不在顶层。"""
    from app.adapters import local as local_mod
    from app.adapters.credentials import jwt_uid
    token = "eyJhbGciOiJub25lIn0." + _b64url(json.dumps({"data": {"id": "2328120646465818"}, "exp": 1}).encode()) + ".sig"
    assert jwt_uid(token) == "2328120646465818"
    storage = tmp_path / "User" / "globalStorage" / "storage.json"
    storage.parent.mkdir(parents=True)
    storage.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(local_mod, "read_trae", lambda path: {"token": token, "username": "test"})
    spec = {"data_dir": str(tmp_path), "probe": {"method": "trae_storage", "timeout": 1}}
    result = identity.probe(spec)
    assert result.logged_in is True and result.uid == "2328120646465818"


def test_qoder_probe_uses_session_user_id_and_real_dir_name(tmp_path, monkeypatch):
    """Qoder 的 token 是不透明短串（不是 JWT）：身份取会话 user.id；配置里写实际目录名 com.qoder*.app.stable。"""
    import base64
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from app.adapters import local as local_mod
    key, nonce = os.urandom(32), os.urandom(12)
    root = tmp_path / "com.qodercn.app.stable"
    root.mkdir()
    session = {"token": "dt-opaque-27-chars", "refreshToken": "rt", "user": {"id": "019e-uuid", "name": "aliyun1", "email": ""}}
    sealed = AESGCM(key).encrypt(nonce, json.dumps(session).encode(), None)
    (root / "auth.v1.dat").write_bytes(b"v10" + nonce + sealed)
    (root / "Local State").write_text(json.dumps({"os_crypt": {
        "encrypted_key": base64.b64encode(b"DPAPI" + b"k").decode()}}), encoding="utf-8")
    monkeypatch.setattr(local_mod, "_dpapi_unprotect", lambda blob: key)
    cred = local_mod.read_qoder(root, "cn")
    assert cred["uid"] == "019e-uuid" and cred["token"] == "dt-opaque-27-chars"
    spec = {"data_dir": str(root), "edition": "cn", "probe": {"method": "qoder_auth", "timeout": 1}}
    result = identity.probe(spec)
    assert result.logged_in is True and result.uid == "019e-uuid"
    assert locator.get("qoder_cn")["data_dir"].endswith("com.qodercn.app.stable")
    assert locator.get("qoder_intl")["data_dir"].endswith("com.qoder.app.stable")


def test_list_slots_hides_current_marker_sidecars(env):
    """set_current 写的 current.meta.json / current_account.meta.json 不是账号快照，槽位列表里不能出现。"""
    profiles.save(KEY, "uidA", env)
    profiles.set_current(KEY, "uidA")
    assert [item["uid"] for item in profiles.list_slots(KEY)] == ["uidA"]
    assert profiles.get_current(KEY) == "uidA"

# ---------------------------------------------------------------- 商汤小浣熊（桌面客户端）

def _raccoon_jwt(sub: str) -> str:
    import base64

    def part(data: dict) -> str:
        raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    payload = {"iss": "xiaohuanxiong.com/iam", "ver": 0}
    if sub:
        payload["sub"] = sub
    return part({"alg": "HS256", "typ": "JWT"}) + "." + part(payload) + ".sig"


def _write_raccoon_auth(root: Path, token: str | None, office_identity: str = "personal") -> None:
    root.mkdir(parents=True, exist_ok=True)
    data = {"office_identity": office_identity}
    if token is not None:
        data["access_token"] = token
    (root / "auth.json").write_text(json.dumps(data), encoding="utf-8")


def _raccoon_spec(root: Path) -> dict:
    return {"key": "xiaohuanxiong_cn", "data_dir": str(root), "process": [],
            "snapshot_files": ["auth.json"],
            "probe": {"method": "raccoon_auth", "timeout": 1},
            "verify": {"method": "raccoon_auth", "timeout": 0.05}}


def test_raccoon_probe_reads_jwt_sub_from_auth_json(tmp_path):
    uid_a = "pu-01a27ee5-98e2-73db-bf70-35f4543cc30e"
    uid_b = "pu-01a27eef-f4c6-7c71-98d3-6a08d5aaddc6"
    _write_raccoon_auth(tmp_path, _raccoon_jwt(uid_a))
    spec = _raccoon_spec(tmp_path)
    result = identity.probe(spec)
    assert result.logged_in is True and result.uid == uid_a
    assert "auth.json" in result.message and "personal" in result.message
    _write_raccoon_auth(tmp_path, _raccoon_jwt(uid_b))
    result = identity.probe(spec)
    assert result.logged_in is True and result.uid == uid_b


def test_raccoon_probe_missing_or_bad_auth_is_logged_out(tmp_path):
    spec = _raccoon_spec(tmp_path)
    missing = identity.probe(spec)
    assert missing.logged_in is False and missing.uid == "" and "auth.json" in missing.message

    _write_raccoon_auth(tmp_path, None)                  # auth.json 里没有 access_token
    no_token = identity.probe(spec)
    assert no_token.logged_in is False and no_token.uid == "" and "access_token" in no_token.message

    _write_raccoon_auth(tmp_path, "opaque-not-a-jwt")    # 不是 JWT
    bad = identity.probe(spec)
    assert bad.logged_in is False and bad.uid == "" and "sub" in bad.message

    _write_raccoon_auth(tmp_path, _raccoon_jwt(""))      # JWT 里没有 sub
    no_sub = identity.probe(spec)
    assert no_sub.logged_in is False and no_sub.uid == ""

    (tmp_path / "auth.json").write_text("{broken", encoding="utf-8")
    broken = identity.probe(spec)
    assert broken.logged_in is False and broken.uid == ""


def test_raccoon_verify_matches_target_uid(tmp_path):
    token_sub = "pu-01a27ee5-98e2-73db-bf70-35f4543cc30e"
    other_uid = "pu-01a27eef-f4c6-7c71-98d3-6a08d5aaddc6"
    _write_raccoon_auth(tmp_path, _raccoon_jwt(token_sub))
    spec = _raccoon_spec(tmp_path)
    ok = identity.verify(spec, token_sub)
    assert ok.uid == token_sub and ok.logged_in is True

    mismatch = identity.verify(spec, other_uid)
    assert mismatch.uid == token_sub and mismatch.logged_in is True
    assert "未确认登录身份" in mismatch.message and token_sub in mismatch.message


def test_raccoon_switch_flow_verifies_and_writes_back_account_slot(env):
    """小浣熊六步切换：probe 认出当前 uid → 备份回写账号槽；verify 认出还原后的 uid → ok。"""
    uid_a = "pu-01a27ee5-98e2-73db-bf70-35f4543cc30e"
    uid_b = "pu-01a27eef-f4c6-7c71-98d3-6a08d5aaddc6"
    key = "xiaohuanxiong_cn"
    _write_raccoon_auth(env, _raccoon_jwt(uid_b))
    profiles.save(key, uid_b, env, meta={"probed_uid": uid_b}, snapshot_files=["auth.json"])
    _write_raccoon_auth(env, _raccoon_jwt(uid_a))         # 现场当前登录 A
    profiles.set_current(key, uid_a)
    spec = _raccoon_spec(env)

    result = flow.switch(key, uid_b, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok)
    assert result["ok"] is True
    assert any(step["stage"] == "backup" and step["status"] == "ok" and "已回写其快照" in step["message"]
               for step in result["steps"])
    verify_steps = [step for step in result["steps"] if step["stage"] == "verify"]
    assert verify_steps and verify_steps[-1]["status"] == "ok" and uid_b in verify_steps[-1]["message"]
    assert uid_a in [slot["uid"] for slot in profiles.list_slots(key)]
    assert identity.probe(spec).uid == uid_b
    assert profiles.get_current(key) == uid_b

# ---------------------------------------------------------------- 自动建档（Trae / WorkBuddy 不再要求手工点）

def _jwt_token(payload: dict) -> str:
    import base64

    def part(data: dict) -> str:
        raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    return part({"alg": "none"}) + "." + part(payload) + ".sig"


def _trae_live(env: Path, uid: str, device_id: str = "1111111111111111") -> None:
    """把假客户端目录写成「当前登录 uid」的 Trae 现场（storage.json 的形状与真客户端一致）。"""
    token = _jwt_token({"data": {"id": uid}, "exp": 1900000000})
    blob = {"token": token, "refreshToken": "ref-" + uid,
            "expiredAt": "2027-01-05T00:00:00.000Z", "refreshExpiredAt": "2027-06-20T00:00:00.000Z",
            "userId": uid, "host": "https://api.trae.cn",
            "account": {"username": "用户" + uid, "avatar_url": "https://x/old.jpg", "cloudIdeTenantId": "old-tenant"}}
    storage = {"iCubeAuthInfo://icube.cloudide": _tc(blob),
               ("iCubeAuthInfo://icube-dc:" + device_id): _tc({"privateKeyPEM": "P", "publicKeyPEM": "U"}),
               "iCubeAuthInfo://usertag": _tc({uid: "cn"}),
               "icube_gtm": {"users": {uid: {}}}, "telemetry.machineId": "m"}
    env.joinpath("User", "globalStorage", "storage.json").write_text(json.dumps(storage), encoding="utf-8")


def _trae_account(uid: str, device_id: str = "2222222222222222", alias: str = "") -> int:
    from app import security
    cred = {"token": _jwt_token({"data": {"id": uid}, "exp": 1900000000}), "refresh_token": "ref-" + uid,
            "device_id": device_id, "edition": "cn", "username": "用户" + uid, "uid": uid,
            "host": "https://api.trae.cn", "device_private_key": "PRIV-" + uid, "device_public_key": "PUB-" + uid}
    return db.insert("accounts", {"platform": "trae", "alias": alias or ("测试号" + uid), "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(cred)), "created_at": db.now()})


def test_auto_ensure_slot_saves_live_login_as_snapshot(env):
    """目标就是客户端当前登录的账号：不用手工建档，直接存成它的快照。"""
    _trae_live(env, "3675042082466132")
    spec = spec_of(env)
    built = auto.ensure_slot(KEY, "3675042082466132", spec)
    assert built["ok"] is True and built["source"] == "live", built
    assert profiles.probe(KEY, "3675042082466132")["exists"] is True
    assert profiles.read_meta(KEY, "3675042082466132").get("auto") is True


def test_auto_ensure_slot_synthesizes_trae_snapshot_from_credential(env):
    """目标账号此刻没登录在客户端、但账号库里有凭据：按 Trae 自己的 storage.json 格式合成快照。"""
    from app.adapters import local
    _trae_live(env, "3675042082466132", device_id="1111111111111111")
    account_id = _trae_account("2328120646465818", device_id="2222222222222222")
    spec = spec_of(env)
    built = auto.ensure_slot(KEY, "2328120646465818", spec)
    assert built["ok"] is True and built["source"] == "synthesized", built
    files = {item["path"]: item["data"] for item in profiles.read(KEY, "2328120646465818")}
    storage = json.loads(files["User\\globalStorage\\storage.json"].decode("utf-8"))
    data = json.loads(local._decrypt_icube(storage["iCubeAuthInfo://icube.cloudide"]))
    assert data["userId"] == "2328120646465818" and data["token"].count(".") == 2
    assert data["account"]["username"] == "用户2328120646465818"
    assert data["account"]["avatar_url"] == "" and data["account"]["cloudIdeTenantId"] == ""
    assert "uidFusionInfo" not in data and "tokenReleaseAt" not in data
    devices = [name for name in storage if name.startswith("iCubeAuthInfo://icube-dc:")]
    assert devices == ["iCubeAuthInfo://icube-dc:2222222222222222"]
    device = json.loads(local._decrypt_icube(storage[devices[0]]))
    assert device["privateKeyPEM"] == "PRIV-2328120646465818"
    assert profiles.read_meta(KEY, "2328120646465818").get("synthesized") is True
    assert sync.slots(KEY)[0]["account"]["account_id"] == account_id      # 自动绑到账号库里的账号
    assert identity.probe(spec).uid == "3675042082466132"                 # 客户端现场没被动过


@pytest.mark.skipif(os.name != "nt", reason="需 Windows 环境核对快照目录树：Trae 的快照文件清单是 Windows 反斜杠相对路径（User\\globalStorage\\storage.json），POSIX 上的相对路径归一与目录树布局都还没实现，本机也没有 Trae 客户端可核对")
def test_switch_auto_builds_both_trae_snapshots_without_manual_step(env):
    """零建档起手：切到没登录过的账号 → 预检自动合成；当前登录账号在关闭后自动存快照；再切回来。"""
    _trae_live(env, "3675042082466132", device_id="1111111111111111")
    _trae_account("2328120646465818", device_id="2222222222222222")
    spec = spec_of(env)
    result = flow.switch(KEY, "2328120646465818", spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok)
    assert result["ok"] is True and not result["rolled_back"], result
    assert any(step["stage"] == "precheck" and "自动建档" in step["message"] for step in result["steps"])
    assert identity.probe(spec).uid == "2328120646465818"
    assert {slot["uid"] for slot in profiles.list_slots(KEY)} == {"3675042082466132", "2328120646465818"}

    back = flow.switch(KEY, "3675042082466132", spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok)
    assert back["ok"] is True, back
    assert identity.probe(spec).uid == "3675042082466132"


def test_auto_discover_lists_client_accounts_that_can_switch(env):
    """客户端里认出的账号：只列出真能切的（当前登录 / 有快照 / 账号库有凭据），其余不凑数。"""
    _trae_live(env, "3675042082466132")
    storage_path = env / "User" / "globalStorage" / "storage.json"
    storage = json.loads(storage_path.read_text(encoding="utf-8"))
    storage["iCubeAuthInfo://usertag"] = _tc({"3675042082466132": "cn", "2328120646465818": "cn",
                                              "9999999999999999": "cn"})
    storage_path.write_text(json.dumps(storage), encoding="utf-8")
    spec = spec_of(env)
    rows = auto.discover(KEY, spec)
    assert [row["uid"] for row in rows] == ["3675042082466132"]
    assert rows[0]["active"] is True and rows[0]["has_cookies"] is True
    _trae_account("2328120646465818", alias="最好157")
    rows = auto.discover(KEY, spec)
    assert {row["uid"] for row in rows} == {"3675042082466132", "2328120646465818"}
    target = next(row for row in rows if row["uid"] == "2328120646465818")
    assert target["active"] is False and target["has_credential"] is True and target["has_snapshot"] is False
    assert target["name"] == "最好157"


_WB_SECRET = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="     # 32 字节 base64（44 位），WorkBuddy 信封密钥


def _wb_live(root: Path, uid: str, token: str, secret: str) -> None:
    from app.channels import keys
    data = {"auth": {"accessToken": keys.seal(token, secret), "refreshToken": keys.seal("r-" + token, secret),
                     "expiresIn": 2419200, "refreshExpiresIn": 2592000, "tokenType": "Bearer",
                     "sessionState": "sess-old", "domain": "www.workbuddy.cn", "lastRefreshTime": 1,
                     "expiresAt": 1000, "refreshExpiresAt": 2000},
            "account": {"uid": uid, "nickname": keys.seal("旧账号", secret), "avatarUrl": "https://x/old.jpg",
                        "uin": "330103968205", "type": "personal", "uniqueUserId": "personal_" + uid,
                        "wechatOpenId": "wx-old", "mpOpenId": "mp-old", "lastLogin": True},
            "accounts": [{"uid": uid}], "allAccounts": [{"uid": uid}]}
    root.mkdir(parents=True, exist_ok=True)
    (root / "workbuddy-desktop.info").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _wb_account(uid: str, nickname: str = "如约而至"):
    from app import security
    token = _jwt_token({"sub": uid, "nickname": nickname, "preferred_username": "15091559294",
                        "sid": "sess-new", "session_state": "sess-new", "exp": 1900000000})
    refresh = _jwt_token({"sub": uid, "exp": 1900000000})
    cred = {"accessToken": token, "refreshToken": refresh, "domain": "www.workbuddy.cn", "uid": uid,
            "nickname": nickname, "edition": "cn", "expiresAt": 1900000000}
    account_id = db.insert("accounts", {"platform": "workbuddy", "alias": nickname, "status": "active",
                                        "credential_ref": security.encrypt(json.dumps(cred)), "created_at": db.now()})
    return account_id, token


def _wb_spec(root: Path) -> dict:
    spec = dict(locator.get("workbuddy_cn"))
    spec.update({"data_dir": str(root), "process": []})
    return spec


def test_auto_ensure_slot_synthesizes_workbuddy_snapshot(tmp_path, monkeypatch):
    """WorkBuddy 目标账号：用账号库凭据按 $wbEncrypted 信封格式重新封装成 auth 文件快照。"""
    from app.channels import keys
    monkeypatch.setenv("AICTRL_WB_ATREST_KEY", _WB_SECRET)
    key = "workbuddy_cn"
    shutil.rmtree(profiles.root_for(key), ignore_errors=True)
    live = tmp_path / "auth"
    uid_a, uid_b = "2d0e117c-2cf5-46a8-a4c7-3cc190b7c08b", "b1439e8b-6940-426f-8c55-2a43dd0f9461"
    _wb_live(live, uid_a, "token-old", _WB_SECRET)
    account_id, token = _wb_account(uid_b)
    spec = _wb_spec(live)
    built = auto.ensure_slot(key, uid_b, spec)
    assert built["ok"] is True and built["source"] == "synthesized", built
    files = {item["path"]: item["data"] for item in profiles.read(key, uid_b)}
    out = json.loads(files["workbuddy-desktop.info"].decode("utf-8"))
    assert out["account"]["uid"] == uid_b and out["accounts"][0]["uid"] == uid_b and out["allAccounts"][0]["uid"] == uid_b
    assert keys.open_field(out["auth"]["accessToken"], _WB_SECRET) == token
    assert keys.open_field(out["account"]["nickname"], _WB_SECRET) == "如约而至"
    assert keys.open_field(out["account"]["phoneNumber"], _WB_SECRET) == "15091559294"
    assert out["auth"]["sessionState"] == "sess-new" and out["auth"]["domain"] == "www.workbuddy.cn"
    assert out["auth"]["expiresAt"] == 1900000000 * 1000
    assert "uin" not in out["account"] and out["account"]["avatarUrl"] == "" and "wechatOpenId" not in out["account"]
    assert sync.slots(key)[0]["account"]["account_id"] == account_id
    assert identity.probe(spec).uid == uid_a                               # 客户端现场没被动过


def test_auto_synth_workbuddy_needs_atrest_key(tmp_path, monkeypatch):
    """本机没有 WorkBuddy 的信封密钥时如实说缺密钥，不去造解不开的假信封。"""
    from app.channels import keys
    monkeypatch.delenv("AICTRL_WB_ATREST_KEY", raising=False)
    monkeypatch.setattr(keys, "cache_load", lambda: None)
    key = "workbuddy_cn"
    shutil.rmtree(profiles.root_for(key), ignore_errors=True)
    live = tmp_path / "auth"
    _wb_live(live, "2d0e117c-2cf5-46a8-a4c7-3cc190b7c08b", "token-old", _WB_SECRET)
    uid_b = "b1439e8b-6940-426f-8c55-2a43dd0f9461"
    _wb_account(uid_b)
    built = auto.ensure_slot(key, uid_b, _wb_spec(live))
    assert built["ok"] is False and "密钥" in built["message"], built
    assert profiles.probe(key, uid_b)["exists"] is False


class _Reply:
    """续期接口的假响应（只用到 status_code / text / json()）。"""

    def __init__(self, status: int, body: dict | None = None):
        self.status_code = status
        self._body = body or {}
        self.text = json.dumps(self._body, ensure_ascii=False)

    def json(self):
        return self._body


def _wb_refresh_reply(uid: str, n: int = 1, status: int = 200):
    """服务端续期成功的假响应：发一对全新的 JWT（每次 n 不同，便于断言旧令牌被换掉）。"""
    access = _jwt_token({"sub": uid, "sid": f"sess-{n}", "session_state": f"sess-{n}",
                         "jti": f"access-{uid}-{n}", "exp": 1900000000 + n})
    refresh = _jwt_token({"sub": uid, "jti": f"refresh-{uid}-{n}", "exp": 1910000000 + n})
    body = {"accessToken": access, "refreshToken": refresh, "expiresIn": 2419200, "domain": "www.workbuddy.cn"}
    return _Reply(status, body if status == 200 else {"error": "invalid_grant"})


def _wb_no_client_capture(monkeypatch):
    """假客户端不会自己改写 auth 文件：切后回写的等待用桩替代，避免每条用例等满 12 秒。"""
    monkeypatch.setattr(renew, "CAPTURE_WAIT", 0.05)


def test_switch_workbuddy_auto_builds_and_switches_back(tmp_path, monkeypatch):
    """WorkBuddy 零建档起手（独立会话）：没有快照也不从账号库凭据合成，走浏览器授权为客户端新建一条独立会话 → 切换 → 再切回。"""
    monkeypatch.setenv("AICTRL_WB_ATREST_KEY", _WB_SECRET)
    key = "workbuddy_cn"
    shutil.rmtree(profiles.root_for(key), ignore_errors=True)
    live = tmp_path / "auth"
    uid_a, uid_b = "2d0e117c-2cf5-46a8-a4c7-3cc190b7c08b", "b1439e8b-6940-426f-8c55-2a43dd0f9461"
    _wb_live(live, uid_a, "token-old", _WB_SECRET)
    _wb_account(uid_b)
    spec = _wb_spec(live)
    _wb_no_client_capture(monkeypatch)
    access = _jwt_token({"sub": uid_b, "sid": "sess-oauth", "session_state": "sess-oauth", "exp": 1900000011})
    refresh = _jwt_token({"sub": uid_b, "jti": "refresh-oauth", "exp": 1910000011})
    seen = []

    def fake_browser(edition, host, wait, flow_factory=None):
        seen.append((edition, host))
        return {"status": "ok", "credential": {"accessToken": access, "refreshToken": refresh,
                                               "domain": host, "uid": uid_b, "expiresAt": 1900000011}}

    monkeypatch.setattr(renew, "_browser_login", fake_browser)
    monkeypatch.setattr(renew, "_post_refresh", lambda domain, rt, ent="": _wb_refresh_reply(uid_b, 1))
    result = flow.switch(key, uid_b, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok)
    assert result["ok"] is True and identity.probe(spec).uid == uid_b, result
    assert seen == [("cn", "www.workbuddy.cn")]
    assert any(step["stage"] == "precheck" and "独立" in step["message"] for step in result["steps"])
    assert profiles.read_meta(key, uid_b).get("recovered_from") == "browser"
    back = flow.switch(key, uid_a, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok)
    assert back["ok"] is True and identity.probe(spec).uid == uid_a, back

def test_switch_workbuddy_refreshes_target_slot_before_restore(tmp_path, monkeypatch):
    """切前续期：目标快照里的旧 refreshToken 先用服务端换新，再写回快照（旧令牌被换掉）。"""
    from app.channels import keys
    monkeypatch.setenv("AICTRL_WB_ATREST_KEY", _WB_SECRET)
    key = "workbuddy_cn"
    shutil.rmtree(profiles.root_for(key), ignore_errors=True)
    uid = "b1439e8b-6940-426f-8c55-2a43dd0f9461"
    live = tmp_path / "auth"
    _wb_live(live, "2d0e117c-2cf5-46a8-a4c7-3cc190b7c08b", "token-old", _WB_SECRET)
    _wb_live(live, uid, "token-target", _WB_SECRET)
    profiles.save(key, uid, live, meta={"probed_uid": uid}, snapshot_files=["workbuddy-desktop.info"])
    _wb_live(live, "2d0e117c-2cf5-46a8-a4c7-3cc190b7c08b", "token-old", _WB_SECRET)
    fake = _wb_refresh_reply(uid, 7)
    monkeypatch.setattr(renew, "_post_refresh", lambda domain, rt, ent="": fake)
    fresh = renew.refresh_snapshot(key, uid, _wb_spec(live))
    assert fresh["ok"] is True, fresh
    out = json.loads({f["path"]: f["data"] for f in profiles.read(key, uid)}["workbuddy-desktop.info"])
    assert keys.open_field(out["auth"]["refreshToken"], _WB_SECRET) == fake.json()["refreshToken"]
    assert keys.open_field(out["auth"]["accessToken"], _WB_SECRET) == fake.json()["accessToken"]
    assert out["auth"]["sessionState"] == "sess-7" and out["auth"]["expiresAt"] == (1900000000 + 7) * 1000
    assert profiles.read_meta(key, uid).get("renewed_at")


def test_switch_workbuddy_refuses_dead_snapshot_and_keeps_current_login(tmp_path, monkeypatch):
    """目标快照的 refreshToken 已被服务端拒（旧令牌已用掉）：拒绝切换，客户端和当前登录的账号都不动。"""
    monkeypatch.setenv("AICTRL_WB_ATREST_KEY", _WB_SECRET)
    key = "workbuddy_cn"
    shutil.rmtree(profiles.root_for(key), ignore_errors=True)
    live = tmp_path / "auth"
    uid_a, uid_b = "2d0e117c-2cf5-46a8-a4c7-3cc190b7c08b", "b1439e8b-6940-426f-8c55-2a43dd0f9461"
    _wb_live(live, uid_a, "token-old", _WB_SECRET)
    _wb_live(live, uid_b, "token-dead", _WB_SECRET)
    profiles.save(key, uid_b, live, meta={"probed_uid": uid_b}, snapshot_files=["workbuddy-desktop.info"])
    _wb_live(live, uid_a, "token-old", _WB_SECRET)      # 客户端现场回到账号 A
    before = (live / "workbuddy-desktop.info").read_bytes()
    spec = _wb_spec(live)
    monkeypatch.setattr(renew, "_post_refresh", lambda domain, rt, ent="": _Reply(401))
    # 自动恢复里的浏览器授权尝试用桩替代：不真的开浏览器、不打平台
    browser_calls = []
    monkeypatch.setattr(renew, "_browser_login",
                        lambda edition, host, wait, flow_factory=None: browser_calls.append((edition, host))
                        or {"status": "failed", "message": "假浏览器没有该账号的登录态"})
    called = []
    result = flow.switch(key, uid_b, spec, confirm=True,
                         stop_fn=lambda s: (called.append("stop"), (True, "假关闭"))[1], start_fn=start_ok)
    assert result["ok"] is False and "失效" in result["message"], result
    assert "自动恢复" in result["message"] and "登录一次" in result["message"]
    assert browser_calls == [("cn", "www.workbuddy.cn")]   # 先自动试过浏览器登录态，才让用户登录
    assert called == []                                  # 连客户端都没关
    assert (live / "workbuddy-desktop.info").read_bytes() == before
    assert identity.probe(spec).uid == uid_a


def test_switch_workbuddy_capture_after_start_writes_refreshed_live_into_slot(tmp_path, monkeypatch):
    """切后回写：客户端启动后自己续期改写了 auth 文件 → 现场（新令牌）写回目标快照。"""
    from app.channels import keys
    monkeypatch.setenv("AICTRL_WB_ATREST_KEY", _WB_SECRET)
    key = "workbuddy_cn"
    shutil.rmtree(profiles.root_for(key), ignore_errors=True)
    live = tmp_path / "auth"
    uid = "b1439e8b-6940-426f-8c55-2a43dd0f9461"
    _wb_live(live, uid, "token-before", _WB_SECRET)
    before = (live / "workbuddy-desktop.info").read_bytes()
    profiles.save(key, uid, live, meta={"probed_uid": uid}, snapshot_files=["workbuddy-desktop.info"])
    _wb_live(live, uid, "token-refreshed-by-client", _WB_SECRET)          # 模拟客户端自己续期后改写
    got = renew.capture_after_start(key, uid, _wb_spec(live), live, before, wait=0.2, poll=0.05)
    assert got["ok"] is True, got
    out = json.loads({f["path"]: f["data"] for f in profiles.read(key, uid)}["workbuddy-desktop.info"])
    assert keys.open_field(out["auth"]["accessToken"], _WB_SECRET) == "token-refreshed-by-client"
    assert profiles.read_meta(key, uid).get("captured_at")


def test_switch_workbuddy_does_not_copy_account_credential_into_snapshot(tmp_path, monkeypatch):
    """快照失效时不再拿账号库凭据补进客户端快照（同一份 refreshToken 两个消费者会互杀）：改走浏览器独立授权。"""
    from app import security
    from app.channels import keys
    monkeypatch.setenv("AICTRL_WB_ATREST_KEY", _WB_SECRET)
    key = "workbuddy_cn"
    shutil.rmtree(profiles.root_for(key), ignore_errors=True)
    live = tmp_path / "auth"
    uid_a, uid_b = "2d0e117c-2cf5-46a8-a4c7-3cc190b7c08b", "b1439e8b-6940-426f-8c55-2a43dd0f9461"
    _wb_live(live, uid_a, "token-old", _WB_SECRET)
    _wb_live(live, uid_b, "token-dead", _WB_SECRET)
    profiles.save(key, uid_b, live, meta={"probed_uid": uid_b}, snapshot_files=["workbuddy-desktop.info"])
    _wb_live(live, uid_a, "token-old", _WB_SECRET)
    account_id, _ = _wb_account(uid_b)
    spec = _wb_spec(live)
    _wb_no_client_capture(monkeypatch)
    access = _jwt_token({"sub": uid_b, "sid": "sess-oauth2", "session_state": "sess-oauth2", "exp": 1900000021})
    refresh = _jwt_token({"sub": uid_b, "jti": "refresh-oauth2", "exp": 1910000021})
    posts = []
    monkeypatch.setattr(renew, "_post_refresh", lambda domain, rt, ent="": posts.append(rt) or _Reply(401))
    monkeypatch.setattr(renew, "_browser_login",
                        lambda edition, host, wait, flow_factory=None: {"status": "ok", "credential": {
                            "accessToken": access, "refreshToken": refresh, "domain": host,
                            "uid": uid_b, "expiresAt": 1900000021}})
    result = flow.switch(key, uid_b, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok)
    assert result["ok"] is True and identity.probe(spec).uid == uid_b, result
    assert len(posts) == 1                                   # 只续过快照自己的 refreshToken（被拒），没续账号库的
    out = json.loads({f["path"]: f["data"] for f in profiles.read(key, uid_b)}["workbuddy-desktop.info"])
    assert keys.open_field(out["auth"]["accessToken"], _WB_SECRET) == access
    assert profiles.read_meta(key, uid_b).get("recovered_from") == "browser"
    row = db.one("SELECT credential_ref FROM accounts WHERE id = ?", (account_id,))
    db_cred = json.loads(security.decrypt(row["credential_ref"]))
    assert db_cred["accessToken"] != access                  # 账号库没被写成客户端那条会话


def test_switch_workbuddy_recovers_dead_snapshot_from_browser(tmp_path, monkeypatch):
    """快照失效但浏览器里还登录着该账号：走客户端同一套授权页新建一条独立会话，只写快照、不写账号库。"""
    from app import security
    from app.channels import keys
    monkeypatch.setenv("AICTRL_WB_ATREST_KEY", _WB_SECRET)
    key = "workbuddy_cn"
    shutil.rmtree(profiles.root_for(key), ignore_errors=True)
    live = tmp_path / "auth"
    uid_a, uid_b = "2d0e117c-2cf5-46a8-a4c7-3cc190b7c08b", "b1439e8b-6940-426f-8c55-2a43dd0f9461"
    _wb_live(live, uid_a, "token-old", _WB_SECRET)
    _wb_live(live, uid_b, "token-dead", _WB_SECRET)
    profiles.save(key, uid_b, live, meta={"probed_uid": uid_b}, snapshot_files=["workbuddy-desktop.info"])
    _wb_live(live, uid_a, "token-old", _WB_SECRET)
    account_id, _ = _wb_account(uid_b)
    spec = _wb_spec(live)
    _wb_no_client_capture(monkeypatch)
    monkeypatch.setattr(renew, "_post_refresh", lambda domain, rt, ent="": _Reply(401))
    access = _jwt_token({"sub": uid_b, "sid": "sess-browser", "session_state": "sess-browser", "exp": 1900000005})
    refresh = _jwt_token({"sub": uid_b, "jti": "refresh-browser", "exp": 1910000005})
    seen = []

    def fake_browser(edition, host, wait, flow_factory=None):
        seen.append((edition, host))
        return {"status": "ok", "credential": {"accessToken": access, "refreshToken": refresh,
                                               "domain": host, "uid": uid_b, "expiresAt": 1900000005}}
    monkeypatch.setattr(renew, "_browser_login", fake_browser)
    result = flow.switch(key, uid_b, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok)
    assert result["ok"] is True and identity.probe(spec).uid == uid_b, result
    assert seen == [("cn", "www.workbuddy.cn")]             # 用快照记录的国内版域名开授权页
    out = json.loads({f["path"]: f["data"] for f in profiles.read(key, uid_b)}["workbuddy-desktop.info"])
    assert keys.open_field(out["auth"]["accessToken"], _WB_SECRET) == access
    assert keys.open_field(out["auth"]["refreshToken"], _WB_SECRET) == refresh
    assert out["auth"]["sessionState"] == "sess-browser"
    assert profiles.read_meta(key, uid_b).get("recovered_from") == "browser"
    row = db.one("SELECT credential_ref FROM accounts WHERE id = ?", (account_id,))
    db_cred = json.loads(security.decrypt(row["credential_ref"]))
    assert db_cred["accessToken"] != access and db_cred["refreshToken"] != refresh   # 独立会话：不写账号库
    assert any(step["stage"] == "precheck" and "浏览器" in step["message"] for step in result["steps"])


def test_recover_from_browser_refuses_other_account(tmp_path, monkeypatch):
    """浏览器自动授权拿到的是别的账号：拒绝覆盖目标快照。"""
    from app.channels import keys
    monkeypatch.setenv("AICTRL_WB_ATREST_KEY", _WB_SECRET)
    key = "workbuddy_cn"
    shutil.rmtree(profiles.root_for(key), ignore_errors=True)
    live = tmp_path / "auth"
    uid = "b1439e8b-6940-426f-8c55-2a43dd0f9461"
    other = "2d0e117c-2cf5-46a8-a4c7-3cc190b7c08b"
    _wb_live(live, uid, "token-dead", _WB_SECRET)
    profiles.save(key, uid, live, meta={"probed_uid": uid}, snapshot_files=["workbuddy-desktop.info"])
    before = {f["path"]: f["data"] for f in profiles.read(key, uid)}
    access = _jwt_token({"sub": other, "exp": 1900000005})
    refresh = _jwt_token({"sub": other, "jti": "r-other", "exp": 1910000005})
    monkeypatch.setattr(renew, "_browser_login",
                        lambda *a, **k: {"status": "ok", "credential": {"accessToken": access,
                                                                        "refreshToken": refresh, "uid": other}})
    got = renew.recover_from_browser(key, uid, _wb_spec(live), wait=0.1)
    assert got["ok"] is False and other in got["message"] and "不覆盖" in got["message"], got
    after = {f["path"]: f["data"] for f in profiles.read(key, uid)}
    assert after == before
    out = json.loads(after["workbuddy-desktop.info"])
    assert keys.open_field(out["auth"]["refreshToken"], _WB_SECRET) == "r-token-dead"


def test_switch_workbuddy_target_already_live_skips_restore(tmp_path, monkeypatch):
    """目标就是客户端当前登录的账号：不还原（免得拿旧快照盖掉现场），也不向服务端续期。"""
    monkeypatch.setenv("AICTRL_WB_ATREST_KEY", _WB_SECRET)
    key = "workbuddy_cn"
    shutil.rmtree(profiles.root_for(key), ignore_errors=True)
    live = tmp_path / "auth"
    uid = "2d0e117c-2cf5-46a8-a4c7-3cc190b7c08b"
    _wb_live(live, uid, "token-live", _WB_SECRET)
    profiles.save(key, uid, live, meta={"probed_uid": uid}, snapshot_files=["workbuddy-desktop.info"])
    spec = _wb_spec(live)
    _wb_no_client_capture(monkeypatch)
    called = []
    monkeypatch.setattr(renew, "_post_refresh", lambda *a, **k: called.append(1) or _Reply(500))
    result = flow.switch(key, uid, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok)
    assert result["ok"] is True, result
    assert called == []
    assert any(step["stage"] == "restore" and "无需还原" in step["message"] for step in result["steps"])

# ---------------------------------------------------------------- F125 外部登录态复用（wb2api auths）

def _wb2api_file(folder: Path, uid: str, access: str, refresh: str) -> Path:
    """wb2api 的 auths/workbuddy-<uid>.json 形状：account + auth，明文令牌。"""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"workbuddy-{uid}.json"
    path.write_text(json.dumps({"account": {"uid": uid, "nickname": "如约而至", "enterpriseId": ""},
                                "auth": {"accessToken": access, "refreshToken": refresh, "domain": "www.workbuddy.cn",
                                         "expiresAt": 1900000500, "realm": "cn"}}, ensure_ascii=False), encoding="utf-8")
    return path


def test_recover_snapshot_never_copies_external_shared_session_into_client(tmp_path, monkeypatch):
    """外部工具（wb2api）的会话是共享 refreshToken：不写进客户端快照；客户端要独立会话就走浏览器授权新建。"""
    from app import security
    from app.channels import keys
    monkeypatch.setenv("AICTRL_WB_ATREST_KEY", _WB_SECRET)
    key = "workbuddy_cn"
    shutil.rmtree(profiles.root_for(key), ignore_errors=True)
    init_db()
    live = tmp_path / "auth"
    uid = "b1439e8b-6940-426f-8c55-2a43dd0f9461"
    _wb_live(live, uid, "token-dead", _WB_SECRET)
    profiles.save(key, uid, live, meta={"probed_uid": uid}, snapshot_files=["workbuddy-desktop.info"])
    account_id, _ = _wb_account(uid)
    spec = _wb_spec(live)
    ext = tmp_path / "wb2api-auths"
    ext_access = _jwt_token({"sub": uid, "sid": "sess-ext", "session_state": "sess-ext", "exp": 1900000400})
    ext_refresh = _jwt_token({"sub": uid, "jti": "r-ext", "exp": 1910000400})
    _wb2api_file(ext, uid, ext_access, ext_refresh)
    monkeypatch.setattr(renew, "external_auth_dirs", lambda extra=None: [ext])
    monkeypatch.setattr(renew, "_probe_external", lambda cred, post=None: True)
    monkeypatch.setattr(renew, "_post_refresh", lambda domain, rt, ent="": _Reply(401))
    refused = renew.recover_from_external(key, uid, spec)
    assert refused["ok"] is False and "共享" in refused["message"], refused
    access = _jwt_token({"sub": uid, "sid": "sess-indep", "session_state": "sess-indep", "exp": 1900000410})
    refresh = _jwt_token({"sub": uid, "jti": "r-indep", "exp": 1910000410})
    monkeypatch.setattr(renew, "_browser_login",
                        lambda edition, host, wait, flow_factory=None: {"status": "ok", "credential": {
                            "accessToken": access, "refreshToken": refresh, "domain": host,
                            "uid": uid, "expiresAt": 1900000410}})
    got = renew.recover_snapshot(key, uid, spec)
    assert got["ok"] is True and "独立" in got["message"], got
    out = json.loads({f["path"]: f["data"] for f in profiles.read(key, uid)}["workbuddy-desktop.info"])
    assert keys.open_field(out["auth"]["accessToken"], _WB_SECRET) == access
    assert keys.open_field(out["auth"]["refreshToken"], _WB_SECRET) == refresh
    assert out["auth"]["sessionState"] == "sess-indep"
    assert profiles.read_meta(key, uid).get("recovered_from") == "browser"
    row = db.one("SELECT credential_ref FROM accounts WHERE id = ?", (account_id,))
    db_cred = json.loads(security.decrypt(row["credential_ref"]))
    assert db_cred["accessToken"] not in (ext_access, access)


def test_refresh_snapshot_refuses_shared_external_snapshot(tmp_path, monkeypatch):
    """标了从外部工具收编的共享会话快照：不续期、不还原，直接要求独立授权（否则两边轮换互杀）。"""
    monkeypatch.setenv("AICTRL_WB_ATREST_KEY", _WB_SECRET)
    key = "workbuddy_cn"
    shutil.rmtree(profiles.root_for(key), ignore_errors=True)
    live = tmp_path / "auth"
    uid = "b1439e8b-6940-426f-8c55-2a43dd0f9461"
    _wb_live(live, uid, "token-shared", _WB_SECRET)
    profiles.save(key, uid, live, snapshot_files=["workbuddy-desktop.info"],
                  meta={"probed_uid": uid, "recovered_from": "external", "external_shared": True})
    before = {f["path"]: f["data"] for f in profiles.read(key, uid)}
    calls = []
    monkeypatch.setattr(renew, "_post_refresh", lambda domain, rt, ent="": calls.append(rt) or _Reply(200, {}))
    assert renew.snapshot_is_shared(key, uid) is True
    got = renew.refresh_snapshot(key, uid, _wb_spec(live))
    assert got["ok"] is False and "共享" in got["message"], got
    assert calls == []                                  # 一次续期请求都没发
    assert {f["path"]: f["data"] for f in profiles.read(key, uid)} == before
    browser_calls = []
    monkeypatch.setattr(renew, "_browser_login",
                        lambda edition, host, wait, flow_factory=None: browser_calls.append(1)
                        or {"status": "failed", "message": "假浏览器没有该账号的登录态"})
    out = renew.recover_snapshot(key, uid, _wb_spec(live))
    assert out["ok"] is False and browser_calls == [1]  # 共享快照只能走浏览器独立授权
    assert "共享" in out["message"]


def test_adopt_account_imports_external_session_into_db_only_not_snapshot(tmp_path, monkeypatch):
    """cli adopt：外部会话只收编进账号库（只读复用、不续期），不写客户端快照（写了就会被客户端续期顶掉）。"""
    from app import security
    from app.channels import keys
    monkeypatch.setenv("AICTRL_WB_ATREST_KEY", _WB_SECRET)
    key = "workbuddy_cn"
    shutil.rmtree(profiles.root_for(key), ignore_errors=True)
    init_db()
    live = tmp_path / "auth"
    uid = "b1439e8b-6940-426f-8c55-2a43dd0f9461"
    _wb_live(live, uid, "token-dead", _WB_SECRET)
    profiles.save(key, uid, live, meta={"probed_uid": uid}, snapshot_files=["workbuddy-desktop.info"])
    before = {f["path"]: f["data"] for f in profiles.read(key, uid)}
    account_id, _ = _wb_account(uid)
    sync.bind_account(account_id, key, uid)   # 快照与账号 #id 绑定（面板里是同一个账号）
    db.update("accounts", account_id, {"status": "expired"})
    access = _jwt_token({"sub": uid, "sid": "sess-ext2", "session_state": "sess-ext2", "exp": 1900000400})
    refresh = _jwt_token({"sub": uid, "jti": "r-ext2", "exp": 1910000400})
    source = tmp_path / "export.json"
    source.write_text(json.dumps({"accessToken": access, "refreshToken": refresh, "domain": "www.workbuddy.cn",
                                  "uid": uid, "nickname": "如约而至", "expiresAt": 1900000400}), encoding="utf-8")
    monkeypatch.setattr(renew, "_probe_external", lambda cred, post=None: True)
    got = renew.adopt_account(account_id, source=str(source))
    assert got["ok"] is True and got["uid"] == uid, got
    assert got["snapshots"] == [] and "不写客户端快照" in got["message"]
    assert "accessToken" not in json.dumps(got) and access not in json.dumps(got)   # 摘要里不带令牌
    row = db.one("SELECT status, credential_ref FROM accounts WHERE id = ?", (account_id,))
    assert row["status"] == "active"
    cred = json.loads(security.decrypt(row["credential_ref"]))
    assert cred["accessToken"] == access and cred["refreshToken"] == refresh
    assert cred["externalSession"]["source"] == "export.json"      # 标记为外部工具托管的会话
    assert renew.externally_managed(cred) is True
    after = {f["path"]: f["data"] for f in profiles.read(key, uid)}
    assert after == before                                             # 客户端快照一个字节都没动
    out = json.loads(after["workbuddy-desktop.info"])
    assert keys.open_field(out["auth"]["accessToken"], _WB_SECRET) == "token-dead"


def test_adopt_account_refuses_dead_session_and_other_uid(tmp_path, monkeypatch):
    """探测已失效、或 uid 对不上：都拒绝导入，账号库保持原样。"""
    from app import security
    monkeypatch.setenv("AICTRL_WB_ATREST_KEY", _WB_SECRET)
    init_db()
    uid = "b1439e8b-6940-426f-8c55-2a43dd0f9461"
    other = "2d0e117c-2cf5-46a8-a4c7-3cc190b7c08b"
    account_id, _ = _wb_account(uid)
    before = db.one("SELECT credential_ref, status FROM accounts WHERE id = ?", (account_id,))["credential_ref"]
    dead = tmp_path / "dead.json"
    dead.write_text(json.dumps({"accessToken": _jwt_token({"sub": uid, "exp": 1900000400}),
                                "refreshToken": _jwt_token({"sub": uid, "exp": 1910000400}),
                                "domain": "www.workbuddy.cn", "uid": uid}), encoding="utf-8")
    monkeypatch.setattr(renew, "_probe_external", lambda cred, post=None: False)
    got = renew.adopt_account(account_id, source=str(dead))
    assert got["ok"] is False and "拒绝" in got["message"], got
    assert db.one("SELECT credential_ref FROM accounts WHERE id = ?", (account_id,))["credential_ref"] == before
    wrong = tmp_path / "wrong.json"
    wrong.write_text(json.dumps({"accessToken": _jwt_token({"sub": other, "exp": 1900000400}),
                                 "refreshToken": _jwt_token({"sub": other, "exp": 1910000400}),
                                 "domain": "www.workbuddy.cn", "uid": other}), encoding="utf-8")
    monkeypatch.setattr(renew, "_probe_external", lambda cred, post=None: True)
    got = renew.adopt_account(account_id, source=str(wrong))
    assert got["ok"] is False and "不是目标账号" in got["message"], got
    assert db.one("SELECT credential_ref FROM accounts WHERE id = ?", (account_id,))["credential_ref"] == before



def test_account_shares_client_session_blocks_aiControl_refresh(tmp_path, monkeypatch):
    """账号库凭据与客户端快照 sid 相同时：续期归客户端，aiControl 不续期；sid 不同才允许。"""
    from app import security, db as _db
    from app.services import channel_service
    monkeypatch.setenv("AICTRL_WB_ATREST_KEY", _WB_SECRET)
    monkeypatch.setattr(sync, "account_is_client_managed", lambda a: False)
    key = "workbuddy_cn"
    shutil.rmtree(profiles.root_for(key), ignore_errors=True)
    init_db()
    live = tmp_path / "auth"
    uid = "b1439e8b-6940-426f-8c55-2a43dd0f9461"
    _wb_live(live, uid, "token-x", _WB_SECRET)
    data = json.loads((live / "workbuddy-desktop.info").read_text(encoding="utf-8"))
    data["auth"]["sessionState"] = "sess-shared"
    (live / "workbuddy-desktop.info").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    profiles.save(key, uid, live, meta={"probed_uid": uid}, snapshot_files=["workbuddy-desktop.info"])
    token = _jwt_token({"sub": uid, "sid": "sess-shared", "session_state": "sess-shared", "exp": 1900000000})
    refresh = _jwt_token({"sub": uid, "jti": "r-shared", "exp": 1910000000})
    cred = {"accessToken": token, "refreshToken": refresh, "domain": "www.workbuddy.cn", "uid": uid, "edition": "cn",
            "session_owner": "aiControl"}
    account_id = _db.insert("accounts", {"platform": "workbuddy", "alias": "shared", "status": "active",
                                         "credential_ref": security.encrypt(json.dumps(cred)), "created_at": _db.now()})
    sync.bind_account(account_id, key, uid)
    a = _db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    assert sync.account_shares_client_session(a) is True
    assert channel_service.refresh_allowed_for(a) is False
    # 换成另一条独立会话（sid 不同）：允许 aiControl 续期
    token2 = _jwt_token({"sub": uid, "sid": "sess-own", "session_state": "sess-own", "exp": 1900000000})
    cred2 = dict(cred, accessToken=token2)
    _db.update("accounts", account_id, {"credential_ref": security.encrypt(json.dumps(cred2))})
    a2 = _db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    assert sync.account_shares_client_session(a2) is False
    assert channel_service.refresh_allowed_for(a2) is True


def test_rollback_cleans_stale_logout_marker(tmp_path, monkeypatch):
    """回滚也必须清残留：上次掉线留下的 logged-out 标记不删，客户端启动会命中 logoutMarkerHit 又登出。"""
    monkeypatch.setenv("AICTRL_WB_ATREST_KEY", _WB_SECRET)
    key = "workbuddy_cn"
    shutil.rmtree(profiles.root_for(key), ignore_errors=True)
    live = tmp_path / "auth"
    uid = "2d0e117c-2cf5-46a8-a4c7-3cc190b7c08b"
    _wb_live(live, uid, "token-live", _WB_SECRET)
    profiles.backup_last(key, live, probed_uid=uid, snapshot_files=["workbuddy-desktop.info"])
    (live / "workbuddy-desktop.info").write_text("{}", encoding="utf-8")
    (live / "workbuddy-desktop.info.logged-out").write_text("marker", encoding="utf-8")
    spec = _wb_spec(live)
    out = flow.rollback(key, spec, stop_fn=stop_ok, start_fn=start_ok)
    assert out["ok"] is True, out
    assert not (live / "workbuddy-desktop.info.logged-out").exists()
    assert identity.probe(spec).uid == uid

# ---------------------------------------------------------------- 面板账号列表按 uid 合并（同一账号不重复显示）

def _trae_with_two_known(env, uid_a: str, uid_b: str) -> None:
    """客户端现场：当前登录 uid_a，登录记录（usertag）里同时认得出 uid_a 与 uid_b。"""
    _trae_live(env, uid_a)
    path = env / "User" / "globalStorage" / "storage.json"
    storage = json.loads(path.read_text(encoding="utf-8"))
    storage["iCubeAuthInfo://usertag"] = _tc({uid_a: "cn", uid_b: "cn"})
    path.write_text(json.dumps(storage), encoding="utf-8")


def test_merge_accounts_dedupes_profiles_and_slots_by_uid(env):
    """同一个账号既在客户端自动发现里、又有快照：按 uid 合并成一行，快照时间与切换/绑定入口都还在。"""
    uid_a, uid_b = "3675042082466132", "2328120646465818"
    _trae_with_two_known(env, uid_a, uid_b)
    _trae_account(uid_b, alias="最好157")
    spec = spec_of(env)
    for uid in (uid_a, uid_b):
        profiles.save(KEY, uid, env, meta={"probed_uid": uid},
                      snapshot_files=["User/globalStorage/storage.json"])
    profiles.set_current(KEY, uid_a)
    raw_profiles = auto.discover(KEY, spec)
    slots = sync.slots(KEY)
    assert {row["uid"] for row in raw_profiles} == {uid_a, uid_b}
    assert {slot["uid"] for slot in slots} == {uid_a, uid_b}
    rows = auto.merge_accounts(KEY, spec, identity.probe(spec), raw_profiles, slots, marker=uid_a)
    assert [row["uid"] for row in rows] == [uid_a, uid_b]          # 每个 uid 只有一行
    first, second = rows
    assert first["active"] is True and first["marked"] is True and first["has_snapshot"] is True
    assert first["files"] == 1 and first["saved_at"] and first["can_switch"] and first["can_bind"]
    assert second["active"] is False and second["name"] == "最好157"
    assert second["has_snapshot"] is True and second["can_switch"] and second["can_bind"]


def test_merge_accounts_keeps_slot_only_accounts(env):
    """只有快照、客户端登录记录里已经没有的账号（比如手工/旧快照）不能被合并丢掉。"""
    uid_a, uid_old = "3675042082466132", "accA"
    _trae_live(env, uid_a)
    spec = spec_of(env)
    profiles.save(KEY, uid_old, env, meta={"probed_uid": uid_old},
                  snapshot_files=["User/globalStorage/storage.json"])
    rows = auto.merge_accounts(KEY, spec, identity.probe(spec), auto.discover(KEY, spec), sync.slots(KEY))
    assert {row["uid"] for row in rows} == {uid_a, uid_old}
    old = next(row for row in rows if row["uid"] == uid_old)
    assert old["has_snapshot"] is True and old["can_switch"] is True and old["can_bind"] is True


def test_switcher_clients_api_returns_one_row_per_uid(env, api, monkeypatch):
    """接口层：trae_cn 的 accounts 按 uid 合并后只有 2 条（profiles 与 slots 各有 2 条、不再各显示一遍）。"""
    uid_a, uid_b = "3675042082466132", "2328120646465818"
    _trae_with_two_known(env, uid_a, uid_b)
    _trae_account(uid_b, alias="最好157")
    for uid in (uid_a, uid_b):
        profiles.save(KEY, uid, env, meta={"probed_uid": uid},
                      snapshot_files=["User/globalStorage/storage.json"])
    profiles.set_current(KEY, uid_a)
    spec = {**spec_of(env), "key": KEY, "name": "Trae 国内版", "edition": "cn", "platforms": ["trae"]}
    monkeypatch.setattr(locator, "all", lambda: {KEY: spec})
    monkeypatch.setattr(locator, "public", lambda s: {
        "key": s["key"], "name": s["name"], "edition": "cn", "platforms": ["trae"],
        "layout": "icube", "installed": True, "exe": "", "version": "", "running": False,
        "live_dir": str(env), "note": "", "reference": ""})
    payload = api.get("/api/switcher/clients").json()
    item = next(c for c in payload["clients"] if c["key"] == KEY)
    rows = item["accounts"]
    assert [row["uid"] for row in rows] == [uid_a, uid_b]
    assert len({row["uid"] for row in rows}) == 2
    assert len(item["slots"]) == 2 and len(item["profiles"]) == 2
    assert all(row["has_snapshot"] and row["can_switch"] and row["can_bind"] for row in rows)
    assert rows[0]["active"] is True and rows[1]["name"] == "最好157"
