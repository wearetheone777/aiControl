"""ZCode 冷切换：spec、身份探测（多层降级）、五次键级对齐、切后校验、失败回滚。

不碰真实 ~/.zcode：USERPROFILE / HOME / LOCALAPPDATA 都指到 tmp_path，spec 的 data_dir 指向
临时目录；进程探测 / 关客户端 / 拉客户端 / 探测 / 校验全部注入假钩子，绝不执行真实切号。
真实 ~/.zcode 的字节与 mtime 在开发前后用只读命令对比过（见提交说明）。
"""
import json
import shutil
import urllib.parse
from pathlib import Path

import os

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.main import app
from app.services import host
from app.switcher import flow, identity, locator, profiles, zcode_align

KEY = "zcode"
UID_A = "11111111-2222-4333-8444-555555555555"
UID_B = "66666666-7777-4888-8999-aaaaaaaaaaaa"


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """临时 HOME：spec 里的 %USERPROFILE% / ~ 全部落在它下面，真 ~/.zcode 不会被读到。"""
    root = tmp_path / "home"
    (root / ".zcode" / "v2").mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(root))
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("LOCALAPPDATA", str(root / "AppData" / "Local"))
    init_db()
    reset_data()
    shutil.rmtree(profiles.root_for(KEY), ignore_errors=True)
    yield root
    shutil.rmtree(profiles.root_for(KEY), ignore_errors=True)


# ---------------------------------------------------------------- 造现场

def _key_location(uid: str, channel: str = "zai") -> str:
    """真实 credentials.json 里的 project-key-location 键名：URL 编码的 JSON，里面带着账号 ID。"""
    host = "https://api.z.ai" if channel == "zai" else "https://open.bigmodel.cn"
    payload = json.dumps([host, channel, uid, None, 1, "non-team"], separators=(",", ":"))
    return "project-key-location:v2:" + urllib.parse.quote(payload, safe="")


def _creds_plain(uid: str, channel: str = "zai") -> dict:
    return {_key_location(uid, channel): "enc:v2:os:QUJD",
            "oauth:active_provider": channel,
            f"oauth:{channel}:user_info": json.dumps({"id": uid, "name": "测试号"}),
            f"oauth:{channel}:access_token": "enc:v2:os:REVG",
            f"oauth:{channel}:session_revision": "enc:v2:os:R0hJ",
            "zcodejwttoken": "enc:v2:os:SktM"}


def _creds_encrypted_only() -> dict:
    return {"oauth:active_provider": "zai",
            "oauth:zai:user_info": "enc:v2:os:QUJD",
            "oauth:zai:access_token": "enc:v2:os:REVG",
            "zcodejwttoken": "enc:v2:os:SktM"}


def _live(root: Path, uid: str = UID_A, *, creds: dict | None = None, channel: str = "zai") -> Path:
    """造一份 ZCode v2 目录：5 个文件 + 一个假会话库（证明切号不碰白名单外的文件）。"""
    root.mkdir(parents=True, exist_ok=True)
    (root / "credentials.json").write_text(
        json.dumps(creds if creds is not None else _creds_plain(uid, channel)), encoding="utf-8")
    (root / "config.json").write_text(json.dumps({"provider": {
        "builtin:zai": {"enabled": channel == "zai"},
        "builtin:bigmodel": {"enabled": channel != "zai"}}}), encoding="utf-8")
    (root / "setting.json").write_text(json.dumps({
        "locale": "zh-CN",
        "desktopWindowSize": {"width": 1280, "height": 800},
        "lastWorkspaceSession": "sess-keep-me",
        "dataBaseDir": None,
        "modelProviderFamilyModes": {channel: "oauth"},
        "modelProviderFamilySelectedKeys": {channel: f"coding-plan:builtin:{channel}-start-plan"},
        "providerFamilyDomain": channel,
        "providerFamilyDomainUpdatedAt": 1,
    }, ensure_ascii=False), encoding="utf-8")
    (root / "provider_config.json").write_text(json.dumps({
        "schemaVersion": 3,
        "config": {"defaultModelSelection": {
            "providerId": f"account:{channel}-individual-coding-plan",
            "modelId": "glm-5.3-flash"}}}), encoding="utf-8")
    (root / "telemetry-state.json").write_text(json.dumps({
        "deviceMid": "00000000-0000-0000-0000-000000000000",
        "lastDailyActiveDate": "2026-12-26"}), encoding="utf-8")
    (root / "db.sqlite").write_bytes(b"session-db-do-not-touch")
    (root / "tasks-index.sqlite").write_bytes(b"tasks-index-do-not-touch")
    return root


def _patch_setting(live: Path, patch: dict) -> None:
    """改 setting.json 的某几个键（模拟「这个账号自己选的」偏好）。"""
    data = json.loads((live / "setting.json").read_text(encoding="utf-8"))
    data.update(patch)
    (live / "setting.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _spec(live: Path) -> dict:
    spec = dict(locator.get(KEY))
    spec.update({"data_dir": str(live), "process": []})
    return spec


class FakeProbe:
    def __init__(self, uid="", logged_in=True, message="", state=""):
        self.uid = uid
        self.logged_in = logged_in
        self.message = message
        self.state = state


def stop_ok(spec):
    return True, "假关闭"


def start_ok(spec):
    return True, "假启动"


def _profile_target(live: Path, uid: str = UID_B) -> dict:
    """为目标账号建档：先把现场造成目标账号，存档后再把现场造回账号 A。"""
    _live(live, uid)
    spec = _spec(live)
    profiles.save(KEY, uid, live, meta={"probed_uid": uid}, snapshot_files=spec["snapshot_files"])
    _live(live, UID_A)
    return spec


# ---------------------------------------------------------------- 1 定位配置

def test_zcode_spec_loads_without_session_db(home):
    spec = locator.get(KEY)
    assert spec and spec["platforms"] == ["zcode"] and spec["process"] == ["ZCode.exe"]
    assert spec["requires_stopped"] is True
    # 会话库与任务索引绝不能出现在任何要备份/还原的清单里
    joined = " ".join(spec["snapshot_files"] + spec.get("files", []) + spec.get("residue", []))
    assert ".sqlite" not in joined and "db.sqlite" not in joined
    assert spec["merge_files"] == ["setting.json"] and "setting.json" not in spec["snapshot_files"]


@pytest.mark.skipif(os.name != "nt", reason="需 Windows 环境：ZCode 的 locator 默认路径是 Windows 模板 %USERPROFILE%\\.zcode\\v2，POSIX 上 os.path.expandvars 不展开 %VAR%，CI ubuntu 未安装 ZCode 客户端，该路径在 Linux 未实现也未验证")
def test_live_dir_follows_datadir_setting(home):
    """客户端把数据目录挪到别的盘时，credential 在挪过去的目录里；只看默认路径会读到陈旧副本。

    未定项（不是设计结论）：locator 的默认路径是 %USERPROFILE% 模板，POSIX 上 os.path.expandvars
    不展开 %VAR%，所以本用例当前只在 Windows 跑。若以后要让 Linux 侧也能定位客户端数据目录，
    需要先把 %USERPROFILE% / $HOME 做成跨平台展开，再放开这里的平台门。
    """
    moved = home / "moved" / ".zcode" / "v2"
    moved.mkdir(parents=True)
    (home / ".zcode" / "v2" / "setting.json").write_text(
        json.dumps({"dataBaseDir": str(home / "moved")}), encoding="utf-8")
    assert str(locator.live_dir(locator.get(KEY))).endswith(str(Path("moved") / ".zcode" / "v2"))
    (home / ".zcode" / "v2" / "setting.json").write_text(json.dumps({"dataBaseDir": None}), encoding="utf-8")
    assert str(locator.live_dir(locator.get(KEY))).endswith(str(Path(".zcode") / "v2"))


# ---------------------------------------------------------------- 2 身份探测（三层降级）

def test_probe_reads_uid_from_project_key_location(home):
    live = _live(home / ".zcode" / "v2", UID_A, creds=_creds_plain(UID_A))
    result = identity.probe(_spec(live))
    assert result.logged_in is True and result.uid == UID_A
    assert "键名" in result.message


def test_probe_reads_uid_from_plaintext_user_info(home):
    creds = _creds_encrypted_only()
    creds["oauth:zai:user_info"] = json.dumps({"id": UID_B, "name": "明文兜底"})
    live = _live(home / ".zcode" / "v2", creds=creds)
    result = identity.probe(_spec(live))
    assert result.logged_in is True and result.uid == UID_B
    assert "user_info" in result.message


def test_probe_reports_unknown_when_all_values_encrypted(home):
    """真实机器上 12 个值全是 enc:v2:os：解不出就明确说未确认，绝不猜一个 uid 出来。"""
    live = _live(home / ".zcode" / "v2", creds=_creds_encrypted_only())
    result = identity.probe(_spec(live))
    assert result.logged_in is False and result.uid == ""
    assert "身份未确认" in result.message


def test_probe_reports_missing_credentials(home):
    empty = home / ".zcode" / "v2"
    result = identity.probe(_spec(empty))
    assert result.logged_in is False and result.uid == ""
    assert "没有 credentials.json" in result.message


def test_probe_never_raises_on_broken_json(home):
    live = home / ".zcode" / "v2"
    live.mkdir(parents=True, exist_ok=True)
    (live / "credentials.json").write_text("{broken", encoding="utf-8")
    result = identity.probe(_spec(live))
    assert result.logged_in is False and "credentials.json" in result.message


# ---------------------------------------------------------------- 3 切换：只动白名单

def test_switch_restores_snapshot_files_and_leaves_session_db(home):
    live = home / ".zcode" / "v2"
    spec = _profile_target(live)
    session_db, tasks = live / "db.sqlite", live / "tasks-index.sqlite"
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (session_db, tasks)}
    profiles.set_current(KEY, UID_A)

    result = flow.switch(KEY, UID_B, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe(UID_A),
                         verify_fn=lambda s, u: FakeProbe(u, state="verified"))
    assert result["ok"] is True and result["rolled_back"] is False, result
    # 会话库 / 任务索引：字节与 mtime 都没变（I1 会话零写入）
    for path, (data, mtime) in before.items():
        assert path.read_bytes() == data and path.stat().st_mtime_ns == mtime
    # credentials.json 换成了目标账号的
    assert identity.probe(spec).uid == UID_B
    assert profiles.get_current(KEY) == UID_B


def test_switch_aligns_provider_and_family_keys(home):
    """只换 credentials 不够：provider 开关 / 家族选择 / 默认模型都要指向这个账号的渠道。"""
    live = home / ".zcode" / "v2"
    spec = _profile_target(live)
    # 目标是 bigmodel 渠道的账号现场
    _live(live, UID_B, channel="bigmodel")
    profiles.save(KEY, UID_B, live, meta={"probed_uid": UID_B}, snapshot_files=spec["snapshot_files"])
    _live(live, UID_A, channel="zai")
    profiles.set_current(KEY, UID_A)

    result = flow.switch(KEY, UID_B, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe(UID_A),
                         verify_fn=lambda s, u: FakeProbe(u, state="verified"))
    assert result["ok"] is True, result
    config_json = json.loads((live / "config.json").read_text(encoding="utf-8"))
    assert config_json["provider"]["builtin:bigmodel"]["enabled"] is True
    assert config_json["provider"]["builtin:zai"]["enabled"] is False
    setting = json.loads((live / "setting.json").read_text(encoding="utf-8"))
    assert setting["modelProviderFamilyModes"]["bigmodel"] == "oauth"
    assert setting["providerFamilyDomain"] == "bigmodel"
    assert setting["modelProviderFamilySelectedKeys"]["bigmodel"] == "coding-plan:builtin:bigmodel-coding-plan"
    selection = json.loads((live / "provider_config.json").read_text(encoding="utf-8"))["config"]["defaultModelSelection"]
    assert selection["providerId"].startswith("account:bigmodel")
    telemetry = json.loads((live / "telemetry-state.json").read_text(encoding="utf-8"))
    assert telemetry["lastDailyActiveDate"] == "2026-12-26"          # 其它键保留
    assert telemetry["deviceMid"] == zcode_align.device_mid_for(UID_B)
    assert telemetry["deviceMid"] != zcode_align.device_mid_for(UID_A)  # 每账号独立派生


def test_switch_keeps_user_preferences_in_setting(home):
    """setting.json 有 60+ 个键是用户偏好：键级对齐只能改家族那几个键。"""
    live = home / ".zcode" / "v2"
    spec = _profile_target(live)
    (live / "setting.json").write_text(json.dumps({
        "locale": "ja-JP", "desktopWindowSize": {"width": 900, "height": 600},
        "taskAutoArchiveOlderThanDays": 7, "lastWorkspaceSession": "sess-keep-me"}), encoding="utf-8")
    before = json.loads((live / "setting.json").read_text(encoding="utf-8"))
    profiles.set_current(KEY, UID_A)

    result = flow.switch(KEY, UID_B, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe(UID_A),
                         verify_fn=lambda s, u: FakeProbe(u, state="verified"))
    assert result["ok"] is True, result
    after = json.loads((live / "setting.json").read_text(encoding="utf-8"))
    for name, value in before.items():
        assert after[name] == value, name
    assert after["modelProviderFamilyModes"]["zai"] == "oauth"


def test_switch_back_restores_family_patch(home):
    """切回原账号：解不出渠道（凭据全加密）时，家族选择只能按该账号快照里的补丁恢复。

    这也是 setting.json 不进快照的代价换来的能力：整份回滚会把 locale / 窗口尺寸 /
    上次打开的任务一起倒回去（用户最在意的「回到原会话」正好相反），所以只存 4 个键。
    """
    live = home / ".zcode" / "v2"
    spec = _spec(live)
    # 账号 B 先建档
    _live(live, UID_B, channel="zai")
    profiles.save(KEY, UID_B, live, meta={**zcode_align.capture_meta(live), "probed_uid": UID_B},
                  snapshot_files=spec["snapshot_files"])
    # 账号 A 的现场：自己选的是 team 变体（不是默认的 start-plan），另有用户偏好
    _live(live, UID_A, channel="zai")
    _patch_setting(live, {"modelProviderFamilySelectedKeys": {"zai": "coding-plan:builtin:zai-team-coding-plan"},
                          "providerFamilyDomain": "zai", "providerFamilyDomainUpdatedAt": 111,
                          "locale": "ja-JP", "lastWorkspaceSession": "sess-keep-me"})
    profiles.set_current(KEY, UID_A)

    first = flow.switch(KEY, UID_A, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok,
                        probe_fn=lambda s: FakeProbe(UID_B),
                        verify_fn=lambda s, u: FakeProbe(u, state="verified"))
    # 第一次切换：A → B（备份步骤会把 A 的 setting.json 补丁存进它的快照 meta）
    first = flow.switch(KEY, UID_B, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok,
                        probe_fn=lambda s: FakeProbe(UID_A),
                        verify_fn=lambda s, u: FakeProbe(u, state="verified"))
    assert first["ok"] is True and identity.probe(spec).uid == UID_B, first
    assert profiles.read_meta(KEY, UID_A).get("merge_patch"), "建档时没采集 setting.json 补丁"
    # 客户端在 B 账号下把家族选择改成了默认值（setting.json 不在快照里，现场就是它自己写的）
    _patch_setting(live, {"modelProviderFamilySelectedKeys": {"zai": "coding-plan:builtin:zai-start-plan"},
                          "providerFamilyDomainUpdatedAt": 222,
                          "locale": "ja-JP", "lastWorkspaceSession": "sess-keep-me"})
    # 切回 A：家族选择应当从 A 的补丁恢复，用户偏好保持现场（不整份倒回）
    second = flow.switch(KEY, UID_A, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe(UID_B),
                         verify_fn=lambda s, u: FakeProbe(u, state="verified"))
    assert second["ok"] is True, second
    setting = json.loads((live / "setting.json").read_text(encoding="utf-8"))
    assert setting["modelProviderFamilySelectedKeys"]["zai"] == "coding-plan:builtin:zai-team-coding-plan"
    assert setting["providerFamilyDomainUpdatedAt"] == 111                   # 从补丁恢复（不是重新生成）
    assert setting["lastWorkspaceSession"] == "sess-keep-me"                # 用户偏好没被整份倒回
    assert setting["locale"] == "ja-JP"
    assert identity.probe(spec).uid == UID_A


def test_switch_is_idempotent_when_target_already_live(home):
    live = home / ".zcode" / "v2"
    spec = _profile_target(live)
    _live(live, UID_B)
    before = (live / "credentials.json").read_bytes()
    calls = []

    result = flow.switch(KEY, UID_B, spec, confirm=True,
                         stop_fn=lambda s: (calls.append("stop"), (True, "假关闭"))[1],
                         start_fn=lambda s: (calls.append("start"), (True, "假启动"))[1],
                         probe_fn=lambda s: FakeProbe(UID_B),
                         verify_fn=lambda s, u: FakeProbe(u, state="verified"))
    assert result["ok"] is True and "无需切换" in result["message"], result
    assert calls == []                                       # 没关、没起、没写
    assert (live / "credentials.json").read_bytes() == before
    assert profiles.get_current(KEY) == UID_B


def test_switch_refuses_when_client_running(home, monkeypatch):
    """运行中的客户端会把内存里的旧登录写回文件：一律拒绝，零写入。"""
    live = home / ".zcode" / "v2"
    spec = _profile_target(live)
    spec["process"] = ["ZCode.exe"]
    before = (live / "credentials.json").read_bytes()
    monkeypatch.setattr(flow.procs, "alive", lambda names, exe=None: True)

    result = flow.switch(KEY, UID_B, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe(UID_A),
                         verify_fn=lambda s, u: FakeProbe(u, state="verified"))
    assert result["ok"] is False and result["code"] == "client_running", result
    assert "请先退出" in result["message"]
    assert (live / "credentials.json").read_bytes() == before


def test_switch_requires_confirm(home):
    live = home / ".zcode" / "v2"
    spec = _profile_target(live)
    before = (live / "credentials.json").read_bytes()
    result = flow.switch(KEY, UID_B, spec, confirm=False, stop_fn=stop_ok, start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe(UID_A),
                         verify_fn=lambda s, u: FakeProbe(u, state="verified"))
    assert result["ok"] is False and "确认" in result["message"]
    assert (live / "credentials.json").read_bytes() == before


def test_align_is_fail_soft_on_broken_provider_config(home):
    """对齐失败只告警：客户端已经被关掉了，阻断比「少对齐一个键」更糟。"""
    live = home / ".zcode" / "v2"
    _live(live, UID_B)
    (live / "provider_config.json").write_text("{broken", encoding="utf-8")
    spec = _spec(live)
    profiles.save(KEY, UID_B, live, meta={"probed_uid": UID_B}, snapshot_files=spec["snapshot_files"])
    _live(live, UID_A)
    profiles.set_current(KEY, UID_A)

    result = flow.switch(KEY, UID_B, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe(UID_A),
                         verify_fn=lambda s, u: FakeProbe(u, state="verified"))
    assert result["ok"] is True, result
    assert any(step["status"] == "warn" and "provider_config" in step["message"] for step in result["steps"])


# ---------------------------------------------------------------- 4 校验失败 → 回滚

def test_switch_verify_failure_rolls_back_to_previous_state(home):
    live = home / ".zcode" / "v2"
    spec = _profile_target(live)
    original = (live / "credentials.json").read_bytes()
    profiles.set_current(KEY, UID_A)

    result = flow.switch(KEY, UID_B, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe(UID_A),
                         verify_fn=lambda s, u: FakeProbe("", False, "45 秒内未确认", state="unverified"))
    assert result["ok"] is False and result["rolled_back"] is True, result
    assert any("已从 last 快照回滚" in step["message"] for step in result["steps"]), result
    assert (live / "credentials.json").read_bytes() == original     # 回到切换前的现场
    assert identity.probe(spec).uid == UID_A
    assert profiles.get_current(KEY) == UID_A


def test_switch_verify_file_only_is_not_a_failure(home):
    """解不出身份但文件没被回写：不自动回滚（来回抖更糟），提示用户打开客户端核对。"""
    live = home / ".zcode" / "v2"
    spec = _profile_target(live)
    profiles.set_current(KEY, UID_A)

    result = flow.switch(KEY, UID_B, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe(UID_A),
                         verify_fn=lambda s, u: FakeProbe("", False, "文件已确认写入未被覆盖", state="file_only"))
    assert result["ok"] is True and result["rolled_back"] is False, result
    assert any(step["stage"] == "verify" and step["status"] == "warn" for step in result["steps"])
    assert identity.probe(spec).uid == UID_B


def test_verify_reports_file_only_when_identity_is_encrypted(home):
    live = home / ".zcode" / "v2"
    _live(live, creds=_creds_encrypted_only())
    spec = _spec(live)
    spec["verify"] = {"method": "zcode_credentials", "timeout": 0.2}
    uid = zcode_align.device_mid_for("probe-uid")
    profiles.save(KEY, UID_B, live, meta={"probed_uid": UID_B}, snapshot_files=spec["snapshot_files"])

    result = identity.verify(spec, UID_B)
    assert result.state == "file_only", result.as_dict()
    assert "请打开客户端核对" in result.message


def test_verify_reports_unverified_when_file_was_rewritten(home):
    live = home / ".zcode" / "v2"
    _live(live, creds=_creds_encrypted_only())
    spec = _spec(live)
    spec["verify"] = {"method": "zcode_credentials", "timeout": 0.2}
    profiles.save(KEY, UID_B, live, meta={"probed_uid": UID_B}, snapshot_files=spec["snapshot_files"])
    data = json.loads((live / "credentials.json").read_text(encoding="utf-8"))
    data["oauth:zai:session_revision"] = "enc:v2:os:TkVX"        # 客户端启动后回写
    (live / "credentials.json").write_text(json.dumps(data), encoding="utf-8")

    result = identity.verify(spec, UID_B)
    assert result.state == "unverified", result.as_dict()
    assert "未确认" in result.message


# ---------------------------------------------------------------- 5 快照三代

def test_snapshot_rotates_three_generations(home):
    live = _live(home / ".zcode" / "v2", UID_A)
    spec = _spec(live)
    for index in range(3):
        (live / "telemetry-state.json").write_text(json.dumps({"deviceMid": f"gen-{index}"}), encoding="utf-8")
        profiles.save(KEY, UID_A, live, meta={"probed_uid": UID_A}, snapshot_files=spec["snapshot_files"])
    root = profiles.root_for(KEY)
    assert (root / UID_A).is_file() and (root / f"{UID_A}.bak").is_file() and (root / f"{UID_A}.bak2").is_file()
    # 主快照坏了自动回退上一代
    (root / UID_A).write_text("坏掉的密文", encoding="utf-8")
    files, generation = profiles.read_gen(KEY, UID_A)
    assert generation == ".bak" and len(files) == 4


# ---------------------------------------------------------------- 6 接口（不改形状）

@pytest.fixture()
def api(monkeypatch):
    real = host.capable
    monkeypatch.setattr(host, "capable", lambda name: True if name == "login_switch" else real(name))
    with TestClient(app) as client:
        yield client


def test_api_switch_returns_409_when_client_running(home, api, monkeypatch):
    live = _live(home / ".zcode" / "v2", UID_A)
    monkeypatch.setattr(flow.procs, "alive", lambda names, exe=None: True)
    monkeypatch.setattr(flow, "_live_dir", lambda spec: live)
    response = api.post("/api/switcher/switch", json={"client": KEY, "uid": UID_B, "confirm": True})
    assert response.status_code == 409, response.text
    assert "请先退出" in response.json()["detail"]


def test_api_switch_keeps_response_shape(home, api, monkeypatch):
    live = _live(home / ".zcode" / "v2", UID_A)
    monkeypatch.setattr(flow, "_live_dir", lambda spec: live)
    monkeypatch.setattr(flow.procs, "alive", lambda names, exe=None: False)
    response = api.post("/api/switcher/switch", json={"client": KEY, "uid": UID_B})
    assert response.status_code == 200
    payload = response.json()
    assert set(payload) == {"ok", "steps", "uid", "rolled_back", "message"}
    assert payload["ok"] is False
