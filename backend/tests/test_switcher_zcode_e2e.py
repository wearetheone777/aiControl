"""ZCode 冷切换端到端：接口真正消费 spec、只算不切的预检、五条边界。

不碰真实 ~/.zcode：USERPROFILE / HOME / LOCALAPPDATA 都指到 tmp_path，spec 的 data_dir 指向临时目录；
进程探测 / 关客户端 / 拉客户端全部注入假钩子，校验要么注入、要么只读临时目录里的文件，绝不执行真实切号。

数据目录是独立的 backend/tests/.testdata-zcode：快照库 profiles_zcode、加密密钥、运行日志、迁移状态、调度器 / 任务锁
这些按 DATA_DIR 走的文件都落在它下面，用例期间 AICTRL_DATA_DIR 也指向它。两点要注意：
- SQLite 账号库不换文件。db.conn() 的连接按线程缓存、认的是 config.DB_PATH：用例中途换库文件，同进程后面的用例
  （anyio 工作线程会被复用）会接着连到新库上，FOREIGN KEY / TaskBusy 一片。所以只换 DATA_DIR，DB_PATH 不动。
- 不要在模块顶层改 os.environ["AICTRL_DATA_DIR"]。那是进程常驻的：字母序靠后、会起子进程的用例会把它继承下去，
  子进程连到另一个库上。这里用 monkeypatch，用例结束自动还原。
想整个进程都用这个目录（连账号库也独立），在启动 pytest 前设环境变量：
  AICTRL_DATA_DIR=backend/tests/.testdata-zcode python -m pytest tests/test_switcher_zcode_e2e.py
真实账号库由 conftest 的兜底 + reset_data 的防误用挡在外面；真实 ~/.zcode 由临时 HOME 挡在外面。

边界与预期（每条都有先红后绿的用例）：
  客户端未运行      requires_stopped 的客户端不替用户关：未运行才放行，运行中建档 / 切换都拒绝且零写入
  目标账号不存在    没快照就干净地失败；提示和这个客户端的能力一致；非法 uid 不是 500
  凭据缺失 / 损坏   建档拒绝，不留下没有凭据的快照，也不挤掉已有的代
  快照超三代        只留三代；rotated 按次报告；probe 列出全部现存的代
  校验失败回滚      五个文件回到切换前，会话库不碰
"""
import hashlib
import json
import os
import shutil
import urllib.parse
from pathlib import Path

import pytest
from starlette.testclient import TestClient

_HERE = Path(__file__).resolve().parent
from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import host
from app.switcher import flow, identity, locator, profiles, zcode_align

KEY = "zcode"
DATA = _HERE / ".testdata-zcode"
UID_A = "11111111-2222-4333-8444-555555555555"
UID_B = "66666666-7777-4888-8999-aaaaaaaaaaaa"
UID_C = "cccccccc-dddd-4eee-8fff-000000000001"
FIVE = ("credentials.json", "config.json", "provider_config.json", "telemetry-state.json", "setting.json")


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """临时 HOME（.zcode 在它下面）+ 独立数据目录 .testdata-zcode；每个用例前后清库、清快照、清密钥缓存。"""
    DATA.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AICTRL_DATA_DIR", str(DATA))
    monkeypatch.setattr(config, "DATA_DIR", DATA)
    monkeypatch.setattr(config, "SECRET_KEY_PATH", DATA / ".secret.key")
    security._fernet.cache_clear()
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
    reset_data()
    security._fernet.cache_clear()


@pytest.fixture()
def api(monkeypatch):
    real = host.capable
    monkeypatch.setattr(host, "capable", lambda name: True if name == "login_switch" else real(name))
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


# ---------------------------------------------------------------- 造现场

def _key_location(uid: str, channel: str = "zai") -> str:
    host = "https://api.z.ai" if channel == "zai" else "https://open.bigmodel.cn"
    payload = json.dumps([host, channel, uid, None, 1, "non-team"], separators=(",", ":"))
    return "project-key-location:v2:" + urllib.parse.quote(payload, safe="")


def _creds(uid: str, channel: str = "zai") -> dict:
    return {_key_location(uid, channel): "enc:v2:os:QUJD",
            "oauth:active_provider": channel,
            f"oauth:{channel}:user_info": json.dumps({"id": uid, "name": "测试号"}),
            f"oauth:{channel}:access_token": "enc:v2:os:REVG",
            f"oauth:{channel}:session_revision": "enc:v2:os:R0hJ",
            "zcodejwttoken": "enc:v2:os:SktM"}


def _live(v2: Path, uid: str = UID_A, *, creds: dict | None = None, channel: str = "zai") -> Path:
    """造一份 ZCode v2 目录：5 个登录态 / 配置文件。会话库另放在 _stores() 里。"""
    v2.mkdir(parents=True, exist_ok=True)
    (v2 / "credentials.json").write_text(
        json.dumps(creds if creds is not None else _creds(uid, channel)), encoding="utf-8")
    (v2 / "config.json").write_text(json.dumps({"provider": {
        "builtin:zai": {"enabled": channel == "zai"},
        "builtin:bigmodel": {"enabled": channel != "zai"}}}), encoding="utf-8")
    (v2 / "setting.json").write_text(json.dumps({
        "locale": "zh-CN", "lastWorkspaceSession": "sess-keep-me", "dataBaseDir": None,
        "modelProviderFamilyModes": {channel: "oauth"},
        "modelProviderFamilySelectedKeys": {channel: f"coding-plan:builtin:{channel}-start-plan"},
        "providerFamilyDomain": channel, "providerFamilyDomainUpdatedAt": 1}, ensure_ascii=False), encoding="utf-8")
    (v2 / "provider_config.json").write_text(json.dumps({
        "schemaVersion": 3, "config": {"defaultModelSelection": {
            "providerId": f"account:{channel}-individual-coding-plan", "modelId": "glm-5.3-flash"}}}), encoding="utf-8")
    (v2 / "telemetry-state.json").write_text(json.dumps({
        "deviceMid": "00000000-0000-0000-0000-000000000000", "lastDailyActiveDate": "2026-12-26"}),
        encoding="utf-8")
    return v2


def _stores(home: Path) -> dict[str, Path]:
    """会话库与任务索引（spec 的 never_touch）：切号前后的字节与 mtime 都不能变。"""
    out = {"cli/db/db.sqlite": home / ".zcode" / "cli" / "db" / "db.sqlite",
           "v2/tasks-index.sqlite": home / ".zcode" / "v2" / "tasks-index.sqlite"}
    for rel, path in out.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"do-not-touch:" + rel.encode())
    return out


def _spec(v2: Path, *, process: list[str] | None = None) -> dict:
    spec = dict(locator.get(KEY))
    spec.update({"data_dir": str(v2), "process": list(locator.get(KEY)["process"]) if process is None else process})
    return spec


def _snapshot_of(v2: Path, uid: str = UID_B, channel: str = "zai", *,
                 back_to: str = UID_A, back_channel: str = "zai") -> dict:
    """为 uid 建档：现场造成它、存档，再把现场造回 back_to（空串就不造回去）。"""
    _live(v2, uid, channel=channel)
    spec = _spec(v2, process=[])
    profiles.save(KEY, uid, v2, meta={"probed_uid": uid, **zcode_align.capture_meta(v2)},
                  snapshot_files=spec["snapshot_files"])
    if back_to:
        _live(v2, back_to, channel=back_channel)
    return spec


def _fake_exe(home: Path) -> Path:
    exe = home / "AppData" / "Local" / "Programs" / "ZCode" / "ZCode.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"MZ-fake")
    return exe


def _tree(*roots: Path) -> dict:
    """目录树指纹：路径 → (大小, mtime_ns, 内容哈希)。用来证明「一个文件都没写」。"""
    out = {}
    for root in roots:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file():
                out[str(path)] = (path.stat().st_size, path.stat().st_mtime_ns,
                                  hashlib.sha256(path.read_bytes()).hexdigest())
    return out


class Probe:
    def __init__(self, uid="", logged_in=True, message="", state="", code=""):
        self.uid, self.logged_in, self.message, self.state, self.code = uid, logged_in, message, state, code


def _rec(calls: list):
    """会记下调用的假钩子：谁被调过一目了然。"""
    return {"stop": lambda spec: (calls.append("stop"), (True, "假关闭"))[1],
            "start": lambda spec: (calls.append("start"), (True, "假启动"))[1]}


def _trap():
    def boom(*a, **k):
        raise AssertionError("预检不应该写任何东西")
    return boom


def _guard(monkeypatch, alive: bool):
    monkeypatch.setattr(flow.procs, "alive", lambda names, exe=None: alive)


# ================================================================ 0 夹具：数据目录隔离

def test_fixture_keeps_zcode_data_in_its_own_dir(home):
    """快照库、密钥、日志按 DATA_DIR 走，全部落在独立的 .testdata-zcode；AICTRL_DATA_DIR 在用例期间也指向它。"""
    assert config.DATA_DIR == DATA and Path(os.environ["AICTRL_DATA_DIR"]) == DATA
    assert profiles.root_for(KEY).parent == DATA
    assert config.SECRET_KEY_PATH.parent == DATA
    v2 = _live(home / ".zcode" / "v2", UID_A)
    profiles.save(KEY, UID_A, v2, meta={"probed_uid": UID_A}, snapshot_files=_spec(v2, process=[])["snapshot_files"])
    assert (DATA / f"profiles_{KEY}").is_dir()


# ================================================================ 1 接口真正消费 spec

@pytest.mark.skipif(os.name != "nt", reason="需 Windows 环境：ZCode 的 locator 默认路径是 Windows 模板 %USERPROFILE%\\.zcode\\v2，POSIX 上 os.path.expandvars 不展开 %VAR%，CI ubuntu 未安装 ZCode 客户端，该路径在 Linux 未实现也未验证")
def test_clients_endpoint_lists_zcode_with_cold_switch_fields(home, api, monkeypatch):
    """/api/switcher/clients 里的 ZCode：冷切换的约束和文件清单都要给面板，账号字段照常渲染。"""
    v2 = home / ".zcode" / "v2"
    _live(v2, UID_A)
    _stores(home)
    _snapshot_of(v2, UID_B)
    profiles.set_current(KEY, UID_A)
    _fake_exe(home)
    # 只探测 ZCode：这台机器上别的客户端的登录态文件一个都不读（spec 先取好，get 内部会调 all）
    spec = locator.get(KEY)
    monkeypatch.setattr(locator, "all", lambda: {KEY: spec})

    data = api.get("/api/switcher/clients").json()

    zc = next(c for c in data["clients"] if c["key"] == KEY)
    assert zc["installed"] is True and zc["requires_stopped"] is True
    assert zc["switch_files"] == ["credentials.json", "config.json", "provider_config.json", "telemetry-state.json"]
    assert zc["merge_files"] == ["setting.json"]
    assert zc["never_touch"] == ["cli/db/db.sqlite", "v2/tasks-index.sqlite"]
    assert zc["auto_accounts"] is False                 # 不能自动发现 / 合成账号：面板要引导用户先建档
    assert zc["current"]["uid"] == UID_A and zc["current"]["logged_in"] is True
    assert set(zc["current"]) == {"uid", "logged_in", "message"}     # 原有形状不动
    assert zc["marker"] == UID_A
    row = next(a for a in zc["accounts"] if a["uid"] == UID_B)
    assert row["has_snapshot"] is True and row["can_switch"] is True and row["files"] == 4


# ================================================================ 2 预检：只算不切

def _ready(home, monkeypatch):
    """A 登录中、B 已建档、客户端没在运行：最平常的一次冷切换前的现场。"""
    v2 = home / ".zcode" / "v2"
    _live(v2, UID_A)
    _stores(home)
    spec = _snapshot_of(v2, UID_B)
    profiles.set_current(KEY, UID_A)
    _guard(monkeypatch, alive=False)
    return v2, _spec(v2)


@pytest.mark.skipif(os.name != "nt", reason="需 Windows 环境：ZCode 的 locator 默认路径是 Windows 模板 %USERPROFILE%\\.zcode\\v2，POSIX 上 os.path.expandvars 不展开 %VAR%，CI ubuntu 未安装 ZCode 客户端，该路径在 Linux 未实现也未验证")
def test_preflight_reports_the_plan_and_writes_nothing(home, monkeypatch):
    v2, spec = _ready(home, monkeypatch)
    before = _tree(home, profiles.root_for(KEY))
    for name in ("save", "backup_last", "restore", "restore_last", "write_files", "set_current"):
        monkeypatch.setattr(profiles, name, _trap())

    plan = flow.preflight(KEY, UID_B, spec)

    assert plan["ok"] is True and plan["ready"] is True, plan
    assert plan["target"]["uid"] == UID_B and plan["target"]["snapshot"]["generations"] == ["current"]
    assert plan["current"]["uid"] == UID_A and plan["current"]["marker"] == UID_A
    assert plan["client"]["running"] is False and plan["client"]["requires_stopped"] is True
    # 将要改写的 5 个文件：4 个整份替换 + setting.json 键级合并
    assert [(f["path"], f["mode"]) for f in plan["files"]] == [
        ("credentials.json", "replace"), ("config.json", "replace"), ("provider_config.json", "replace"),
        ("telemetry-state.json", "replace"), ("setting.json", "merge")]
    assert all(f["in_snapshot"] for f in plan["files"][:4]) and plan["files"][4]["in_snapshot"] is False
    assert plan["files"][4]["keys"] == list(zcode_align.MERGE_KEYS)
    # 会话库不会被碰：原样列出来
    assert [u["path"] for u in plan["untouched"]] == ["cli/db/db.sqlite", "v2/tasks-index.sqlite"]
    assert all(u["exists"] for u in plan["untouched"]) and all(u["size"] for u in plan["untouched"])
    assert any("没有在运行" in step["message"] for step in plan["steps"])
    # 只算不切：客户端目录与快照库一个字节都没动
    assert _tree(home, profiles.root_for(KEY)) == before


def test_api_preflight_is_read_only(home, api, monkeypatch):
    v2, _ = _ready(home, monkeypatch)
    before = _tree(home, profiles.root_for(KEY))

    response = api.get("/api/switcher/preflight", params={"client": KEY, "uid": UID_B})

    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["ready"] is True and plan["target"]["uid"] == UID_B and len(plan["files"]) == 5
    assert _tree(home, profiles.root_for(KEY)) == before
    assert api.get("/api/switcher/preflight", params={"client": "no-such-client", "uid": UID_B}).status_code == 404


def test_preflight_says_no_when_client_running_or_snapshot_missing(home, monkeypatch):
    v2, spec = _ready(home, monkeypatch)
    # 客户端在运行：算得出来，但现在不能切（这类客户端必须由用户自己先退出）
    _guard(monkeypatch, alive=True)
    plan = flow.preflight(KEY, UID_B, spec)
    assert plan["ok"] is True and plan["ready"] is False and plan["code"] == "client_running"
    assert "请先退出" in plan["message"]
    # 目标账号没有快照：ZCode 的登录态不能按凭据重新封装，提示只能是「去客户端登录后建档」
    _guard(monkeypatch, alive=False)
    plan = flow.preflight(KEY, "nobody", spec)
    assert plan["ready"] is False and plan["code"] == "no_snapshot"
    assert "建档" in plan["message"] and "导入" not in plan["message"]
    assert all(f["in_snapshot"] is False for f in plan["files"][:4])
    # 非法 uid：说清楚，不抛
    plan = flow.preflight(KEY, "../x", spec)
    assert plan["ok"] is True and plan["ready"] is False and plan["code"] == "bad_uid"


# ================================================================ 3 边界

# ---- 客户端未运行 / 运行中

def test_switch_with_client_not_running_never_stops_it(home, monkeypatch):
    """未运行（冷）：不去关它，进度里写明；预检同样放行。"""
    v2, _ = _ready(home, monkeypatch)
    spec = _spec(v2, process=["ZCode.exe"])
    calls: list = []
    hooks = _rec(calls)
    result = flow.switch(KEY, UID_B, spec, confirm=True, stop_fn=hooks["stop"], start_fn=hooks["start"],
                         probe_fn=lambda s: Probe(UID_A), verify_fn=lambda s, u: Probe(u, state="verified"))
    assert result["ok"] is True, result
    assert "stop" not in calls and calls == ["start"]
    stop = next(s for s in result["steps"] if s["stage"] == "stop")
    assert stop["status"] == "ok" and "没有在运行" in stop["message"]
    assert flow.preflight(KEY, UID_B, spec)["ready"] is True


def test_snapshot_refuses_while_client_running_and_never_stops_it(home, monkeypatch):
    """运行中：这类客户端不替用户关——建档和切换一样拒绝，零调用、零写入；退出后才建档。"""
    v2 = home / ".zcode" / "v2"
    _live(v2, UID_A)
    spec = _spec(v2, process=["ZCode.exe"])
    before = _tree(home, profiles.root_for(KEY))
    calls: list = []
    hooks = _rec(calls)
    _guard(monkeypatch, alive=True)

    result = flow.save_current(KEY, UID_A, spec, stop_fn=hooks["stop"], start_fn=hooks["start"],
                               probe_fn=identity.probe)

    assert result["ok"] is False and result["code"] == "client_running", result
    assert "请先退出" in result["message"]
    assert calls == []                                      # 没去关、没去起
    assert _tree(home, profiles.root_for(KEY)) == before    # 没建档
    assert profiles.probe(KEY, UID_A)["exists"] is False

    _guard(monkeypatch, alive=False)
    calls.clear()
    result = flow.save_current(KEY, UID_A, spec, stop_fn=hooks["stop"], start_fn=hooks["start"],
                               probe_fn=identity.probe)
    assert result["ok"] is True and profiles.probe(KEY, UID_A)["exists"] is True, result
    assert calls == []                                      # 未运行：不关也不起，现场保持原样


# ---- 目标账号不存在

def test_switch_to_account_without_snapshot_fails_cleanly(home, monkeypatch):
    v2, spec = _ready(home, monkeypatch)
    before = _tree(home, profiles.root_for(KEY))
    calls: list = []
    hooks = _rec(calls)
    result = flow.switch(KEY, "nobody", spec, confirm=True, stop_fn=hooks["stop"], start_fn=hooks["start"],
                         probe_fn=lambda s: Probe(UID_A), verify_fn=lambda s, u: Probe(u, state="verified"))
    assert result["ok"] is False and "没有快照" in result["message"], result
    assert calls == [] and _tree(home, profiles.root_for(KEY)) == before
    # 提示和这个客户端的能力一致：ZCode 不能按账号库凭据合成，别让人白去导入凭据
    messages = " ".join(step["message"] for step in result["steps"])
    assert "只能在客户端里登录" in messages and "导入" not in messages


def test_illegal_uid_is_rejected_not_a_server_error(home, api, monkeypatch):
    v2 = home / ".zcode" / "v2"
    _live(v2, UID_A)
    _guard(monkeypatch, alive=False)
    response = api.post("/api/switcher/switch", json={"client": KEY, "uid": "../etc", "confirm": True})
    assert response.status_code == 422, response.text
    assert "账号标识不合法" in response.json()["detail"]
    # 绑定接口同样不该 500
    account_id = db.insert("accounts", {"platform": "zcode", "alias": "zc", "status": "active", "credential_ref": ""})
    response = api.post("/api/switcher/bind", json={"client": KEY, "uid": "../etc", "account_id": account_id})
    assert response.status_code == 422 and "账号标识不合法" in response.json()["detail"]


# ---- 凭据文件缺失 / 损坏

def test_snapshot_refuses_when_credentials_missing_or_corrupt(home, monkeypatch):
    v2 = home / ".zcode" / "v2"
    spec = _spec(v2, process=["ZCode.exe"])
    _guard(monkeypatch, alive=False)
    calls: list = []
    hooks = _rec(calls)
    # 已有两代快照：失败的建档不能把它们挤掉
    _live(v2, UID_A)
    profiles.save(KEY, UID_A, v2, meta={"probed_uid": UID_A}, snapshot_files=spec["snapshot_files"])
    profiles.save(KEY, UID_A, v2, meta={"probed_uid": UID_A}, snapshot_files=spec["snapshot_files"])
    root = profiles.root_for(KEY)
    keep = {name: (root / name).read_bytes() for name in (UID_A, f"{UID_A}.bak")}

    (v2 / "credentials.json").unlink()                         # 缺失：其它 4 个文件都在
    result = flow.save_current(KEY, UID_A, spec, stop_fn=hooks["stop"], start_fn=hooks["start"],
                               probe_fn=identity.probe)
    assert result["ok"] is False and "credentials.json" in result["message"], result

    (v2 / "credentials.json").write_text("{broken", encoding="utf-8")     # 损坏
    result = flow.save_current(KEY, UID_A, spec, stop_fn=hooks["stop"], start_fn=hooks["start"],
                               probe_fn=identity.probe)
    assert result["ok"] is False and "credentials.json" in result["message"], result

    assert "stop" not in calls
    assert {(root / name).read_bytes() for name in keep} == set(keep.values())   # 两代原样
    assert not (root / f"{UID_A}.bak2").exists() and not (root / f"{UID_A}.tmp").exists()

    # 切换预检里的自动建档同样不收：没有凭据就解不出「当前登录的是谁」，不会给它建快照
    _live(v2, UID_B)
    (v2 / "credentials.json").unlink()
    built = flow.auto.ensure_slot(KEY, UID_B, spec, live_dir=v2)
    assert built["ok"] is False and profiles.probe(KEY, UID_B)["exists"] is False, built


# ---- 快照超三代轮转

def _save_gen(v2: Path, uid: str, index: int) -> dict:
    (v2 / "telemetry-state.json").write_text(json.dumps({"deviceMid": f"gen-{index}"}), encoding="utf-8")
    return profiles.save(KEY, uid, v2, meta={"probed_uid": uid}, snapshot_files=_spec(v2, process=[])["snapshot_files"])


def test_fourth_save_keeps_only_three_generations(home):
    v2 = _live(home / ".zcode" / "v2", UID_A)
    for index in range(4):
        _save_gen(v2, UID_A, index)
    root = profiles.root_for(KEY)
    assert sorted(p.name for p in root.iterdir() if p.is_file() and not p.name.endswith(".json")) == \
        sorted([UID_A, f"{UID_A}.bak", f"{UID_A}.bak2"])
    files, generation = profiles.read_gen(KEY, UID_A)
    assert generation == "current" and b"gen-3" in files[3]["data"]
    (root / UID_A).write_text("坏掉的密文", encoding="utf-8")            # 主快照坏了 → 上一代（gen-2）
    files, generation = profiles.read_gen(KEY, UID_A)
    assert generation == ".bak" and b"gen-2" in files[3]["data"]


def test_rotation_flag_is_reported_per_save_not_sticky(home):
    """rotated 说的是「这一次」有没有挤走旧快照，不是进程里曾经发生过。"""
    v2 = _live(home / ".zcode" / "v2", UID_A)
    assert _save_gen(v2, UID_A, 0)["rotated"] is False
    assert _save_gen(v2, UID_A, 1)["rotated"] is True
    assert _save_gen(v2, UID_B, 0)["rotated"] is False                 # 别的账号第一次建档


def test_probe_lists_every_existing_generation(home):
    v2 = _live(home / ".zcode" / "v2", UID_A)
    for index in range(4):
        _save_gen(v2, UID_A, index)
    assert profiles.probe(KEY, UID_A)["generations"] == ["current", ".bak", ".bak2"]


# ---- 校验失败回滚

def test_verify_failure_rolls_back_all_five_files_and_leaves_session_stores(home, monkeypatch):
    """客户端启动后把内存里的旧登录写回（ZCode 实测会这样）→ 校验不过 → 五个文件回到切换前。"""
    v2 = home / ".zcode" / "v2"
    _live(v2, UID_A)
    stores = _stores(home)
    spec = _snapshot_of(v2, UID_B, channel="bigmodel")
    profiles.set_current(KEY, UID_A)
    spec["verify"] = {"method": "zcode_credentials", "timeout": 0.2}
    before = {name: (v2 / name).read_bytes() for name in FIVE}
    stores_before = _tree(*stores.values())

    def start_then_client_rewrites(s):
        (v2 / "credentials.json").write_bytes(before["credentials.json"])      # 回写成账号 A
        return True, "假启动"

    result = flow.switch(KEY, UID_B, spec, confirm=True, stop_fn=lambda s: (True, "假关闭"),
                         start_fn=start_then_client_rewrites, probe_fn=identity.probe, verify_fn=identity.verify)

    assert result["ok"] is False and result["rolled_back"] is True and result["code"] == "verify_failed", result
    assert any("已从 last 快照回滚" in step["message"] for step in result["steps"])
    for name in ("credentials.json", "provider_config.json"):          # 逐字节回去
        assert (v2 / name).read_bytes() == before[name], name
    providers = json.loads((v2 / "config.json").read_text(encoding="utf-8"))["provider"]
    assert providers["builtin:zai"]["enabled"] is True and providers["builtin:bigmodel"]["enabled"] is False
    telemetry = json.loads((v2 / "telemetry-state.json").read_text(encoding="utf-8"))
    assert telemetry["lastDailyActiveDate"] == "2026-12-26"          # 第 4 个：内容回去，deviceMid 按账号派生
    assert telemetry["deviceMid"] == zcode_align.device_mid_for(UID_A)
    assert json.loads((v2 / "setting.json").read_text(encoding="utf-8")) == json.loads(before["setting.json"])
    assert identity.probe(spec).uid == UID_A and profiles.get_current(KEY) == UID_A
    assert _tree(*stores.values()) == stores_before                   # 会话库与任务索引没被碰
