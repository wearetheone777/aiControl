"""provider 家族/套餐对齐的 dry-run 预览（services.provider_dryrun）：只算不写。

这是给用户看的「改前先看清单」能力，不是自动修复：给定目标家族 / 套餐（或按服务端额度自动选），
返回要改哪个文件、哪个键、当前值 → 目标值，以及哪些文件不会被碰，**全程不写盘**。

六条验收（每条都先红后绿）：
  ① 错位 → 当前值 / 目标值 / 文件路径三件套
  ② 一致 → 「无需修改」
  ③ 无法判定（无额度 / 未登录）→ unknown + 原因，不给修正值
  ④ dry-run 之后目标文件的 sha256 与 mtime 一个都没变
  ⑤ 目标套餐不存在 → plan_unavailable，且不给修正值
  ⑥ 文件缺失 / 读不出来 → 报错（ok=False），不是静默成功
外加：结论必须与巡检三态一致、接口没有写盘入口、模块里不存在写盘调用。

不碰真实 ~/.zcode：全部文件都是 tmp_path 下合成的 setting.json / config.json / provider_config.json / logs。
数据目录用独立的 backend/tests/.testdata-dryrun（只给接口用例建库，纯函数用例不碰库）。
"""
import ast
import hashlib
import json
import shutil
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from starlette.testclient import TestClient

_HERE = Path(__file__).resolve().parent
from app import config, security
from app.db import init_db, reset_data
from app.main import app
from app.services import provider_dryrun, zcode_provider_check as zpc

DATA = _HERE / ".testdata-dryrun"
NOW = datetime(2026, 12, 28, 4, 30)
TOTAL = 100_000_000
START = "account:zai-start-plan"
CODING = "account:zai-individual-coding-plan"

#: 客户端清单里「zai 家族三种连接方式都在」——目标套餐可用时的形态
PROVIDERS = {"builtin:zai": {"enabled": True}, "builtin:zai-start-plan": {"enabled": True},
             "builtin:zai-coding-plan": {"enabled": False}, "builtin:bigmodel": {"enabled": False}}


# ---------------------------------------------------------------- 造现场
def _balance_line(at: datetime, provider_id: str, remaining: int, *, used: int = 0, success: bool = True) -> str:
    """一行 billing/balance 日志（客户端真实日志的形制，只留结论字段）。"""
    balances = [{"entitlement_id": "ent-x", "show_name": "GLM-5.4", "total_units": TOTAL,
                 "used_units": used, "remaining_units": remaining, "available_units": remaining}]
    obj = {"balanceCount": 1, "balances": balances, "code": 0, "msg": "ok",
           "planCount": 1, "providerId": provider_id, "success": success,
           "url": "https://zcode.z.ai/api/v1/zcode-plan/billing/balance?app_version=4.2.1"}
    stamp = at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    return (f"[{stamp}] [info] [pid:1] [main] [host-log] (local-1) [host] [{stamp}] [pid:2] "
            f"[usage-stats] billing/balance 请求完成 {json.dumps(obj, ensure_ascii=False)}")


def _live(tmp_path, *, kind: str = "individual-coding-plan", domain: str = "zai",
          providers=None, default_provider: str = CODING, default_model: str = "glm-5.3-flash",
          log: str = "ok", remaining: int = 66_330_399) -> Path:
    """一份合成的 ZCode v2 数据目录。log ∈ ok / missing / failed / stale。"""
    v2 = tmp_path / ".zcode" / "v2"
    (v2 / "logs").mkdir(parents=True, exist_ok=True)
    (v2 / "setting.json").write_text(json.dumps({
        "locale": "zh-CN", "lastWorkspaceSession": "sess-keep-me",
        "providerFamilyDomain": domain, "providerFamilyDomainUpdatedAt": 1_797_000_000_000,
        "providerFamilyDomainMigrated": True,
        "providerFamilyConnectionSelections": {"zai": {"kind": kind}},
        "modelProviderFamilySelectedKeys": {"zai": f"coding-plan:builtin:zai-{kind}"},
    }, ensure_ascii=False), encoding="utf-8")
    (v2 / "provider_config.json").write_text(json.dumps({
        "schemaVersion": 3,
        "config": {"defaultModelSelection": {"providerId": default_provider, "modelId": default_model}}},
        ensure_ascii=False), encoding="utf-8")
    (v2 / "config.json").write_text(json.dumps({"provider": PROVIDERS if providers is None else providers},
                                               ensure_ascii=False), encoding="utf-8")
    if log != "missing":
        # stale 是「文件名是今天、行里的时间戳是三天前」：采信窗口按行的时间戳判，不是按文件名
        at = NOW - timedelta(days=3) if log == "stale" else NOW - timedelta(hours=1)
        line = _balance_line(at, START, remaining, used=TOTAL - remaining, success=log != "failed")
        (v2 / "logs" / f"{NOW.date().isoformat()}.log").write_text(line + "\n", encoding="utf-8")
    return v2


def _fingerprint(root: Path) -> dict:
    """目录下每个文件的 sha256 + mtime_ns：dry-run 前后必须逐字节、逐时间戳一致。"""
    out = {}
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        data = path.read_bytes()
        out[str(path.relative_to(root))] = (hashlib.sha256(data).hexdigest(), path.stat().st_mtime_ns)
    return out


# ---------------------------------------------------------------- ① 错位 → 三件套
def test_misaligned_returns_file_key_current_and_target(tmp_path):
    live = _live(tmp_path)
    out = provider_dryrun.preview(live, now=NOW)

    assert out["ok"] is True, out
    assert out["status"] == "misaligned", out
    assert out["check_state"] == "misaligned"
    assert out["target"] == {"family": "zai", "kind": "start-plan", "provider_id": START,
                             "source": "server-quota"}
    assert out["would_write"] is False and out["mode"] == "dry-run"

    by_key = {c["key"]: c for c in out["changes"]}
    kind_change = by_key["providerFamilyConnectionSelections.zai.kind"]
    assert kind_change["current"] == "individual-coding-plan" and kind_change["target"] == "start-plan"
    assert kind_change["file"] == "setting.json" and kind_change["path"] == str(live / "setting.json")
    assert Path(kind_change["path"]).is_file()
    model_change = by_key["config.defaultModelSelection"]
    assert model_change["current"] == {"providerId": CODING, "modelId": "glm-5.3-flash"}
    # 只换 provider，模型名沿用用户当前选的那个（build_plan 的既有规则：保留用户的模型选择）
    assert model_change["target"] == {"providerId": START, "modelId": "glm-5.3-flash"}
    assert model_change["file"] == "provider_config.json"
    assert Path(model_change["path"]) == live / "provider_config.json"
    assert "providerFamilyDomainUpdatedAt" in by_key          # 时间戳跟着连接变更一起走
    assert "providerFamilyDomain" not in by_key               # 本来就在 zai：不算修改
    # 逐文件的当前值 → 目标值也能查
    setting_entry = next(f for f in out["files"] if f["file"] == "setting.json")
    assert setting_entry["will_change"] is True and setting_entry["exists"] is True
    assert any(k["key"] == "providerFamilyConnectionSelections.zai.kind" and k["change"]
               for k in setting_entry["keys"])
    assert out["payload"] and all("value" in p for p in out["payload"])


def test_explicit_target_preview_does_not_need_a_log(tmp_path):
    """给定 family+kind 时按给定目标预览（不依赖日志、不联网）。"""
    live = _live(tmp_path, log="missing")
    out = provider_dryrun.preview(live, family="zai", kind="start-plan", now=NOW)
    assert out["ok"] is True and out["status"] == "misaligned"
    assert out["target"]["source"] == "explicit" and out["target"]["provider_id"] == START


def test_half_a_target_is_rejected_instead_of_guessed(tmp_path):
    live = _live(tmp_path)
    out = provider_dryrun.preview(live, family="zai", now=NOW)
    assert out["ok"] is False and out["status"] == "error" and out["reason_code"] == "bad_target"
    assert out["changes"] == [] and out["errors"]
    bad = provider_dryrun.preview(live, family="nope", kind="start-plan", now=NOW)
    assert bad["ok"] is False and "不认识的家族" in bad["reason"]


# ---------------------------------------------------------------- ② 一致 → 无需修改
def test_aligned_returns_no_change(tmp_path):
    live = _live(tmp_path, kind="start-plan", default_provider=START, default_model="GLM-5.4")
    out = provider_dryrun.preview(live, now=NOW)

    assert out["ok"] is True and out["status"] == "aligned", out
    assert out["check_state"] == "aligned"
    assert out["changes"] == [] and out["payload"] == []
    assert "无需修改" in out["note"]
    assert all(f["will_change"] is False for f in out["files"])


# ---------------------------------------------------------------- ③ 无法判定 → unknown
def test_unknown_states_give_a_reason_and_no_suggestion_values(tmp_path):
    cases = {
        "billing_log_missing": _live(tmp_path / "a", log="missing"),
        "not_logged_in": _live(tmp_path / "b", log="failed"),
        "billing_log_stale": _live(tmp_path / "c", log="stale"),
        "quota_exhausted": _live(tmp_path / "d", remaining=0),
    }
    for code, live in cases.items():
        out = provider_dryrun.preview(live, now=NOW)
        assert out["status"] == "unknown", (code, out)
        assert out["ok"] is True, "判不了是一个有效结论，不是错误"
        assert out["reason_code"] == code, (code, out["reason_code"])
        assert out["reason"] == zpc.NO_QUOTA_TEXT[code]
        assert out["changes"] == [] and out["payload"] == [], "判不出来时不许给修正值"
        assert out["check_state"] == "no_quota"
        assert out["files"] == [], "连文件都没看，不能假装看过"


def test_stale_log_window_can_be_widened_explicitly(tmp_path):
    live = _live(tmp_path, log="stale")          # 3 天前的日志
    assert provider_dryrun.preview(live, now=NOW)["status"] == "unknown"
    out = provider_dryrun.preview(live, now=NOW, max_age_hours=24 * 7)
    assert out["ok"] is True and out["status"] == "misaligned"


# ---------------------------------------------------------------- ④ 不写盘
def test_dry_run_leaves_every_file_byte_identical(tmp_path):
    live = _live(tmp_path)
    before = _fingerprint(live)

    out = provider_dryrun.preview(live, now=NOW)
    provider_dryrun.preview(live, family="zai", kind="start-plan", now=NOW)
    provider_dryrun.preview(live, now=NOW, max_age_hours=1)

    assert out["status"] == "misaligned" and out["changes"], "前置：本该有修正预览"
    assert _fingerprint(live) == before, "dry-run 改了文件：sha256 / mtime 必须一个都不变"


def test_untouched_list_names_the_files_that_are_never_written(tmp_path):
    live = _live(tmp_path)
    (live / "credentials.json").write_text("{\"oauth:zai:access_token\": \"enc:v2:os:QUJD\"}", encoding="utf-8")
    (live / "cli" / "db").mkdir(parents=True)
    (live / "cli" / "db" / "db.sqlite").write_bytes(b"session-db")
    out = provider_dryrun.preview(live, now=NOW)

    paths = [item["path"] for item in out["untouched"]]
    assert paths[:3] == ["credentials.json", "config.json", "telemetry-state.json"]
    assert "cli/db/db.sqlite" in paths and "v2/tasks-index.sqlite" in paths
    assert all(item["reason"] for item in out["untouched"]), "每条都要说清为什么不动"
    solo = next(item for item in out["untouched"] if item["path"] == "cli/db/db.sqlite")
    assert solo["exists"] is True and solo["size"] == len(b"session-db")
    cred = next(item for item in out["untouched"] if item["path"] == "credentials.json")
    assert cred["exists"] is True and "凭据" in cred["reason"]
    tasks = next(item for item in out["untouched"] if item["path"] == "v2/tasks-index.sqlite")
    assert tasks["abs"] == str(live.parent / "v2" / "tasks-index.sqlite"), "别把 v2 拼成 v2/v2"
    assert all(item["path"] not in (c["file"] for c in out["changes"]) for item in out["untouched"])


def test_module_has_no_write_path(tmp_path):
    """结构上不可写：源码里没有任何写盘调用，也没有 apply / write 入口。"""
    src = Path(provider_dryrun.__file__).read_text(encoding="utf-8")
    called = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Call):
            func = node.func
            called.add(func.attr if isinstance(func, ast.Attribute) else
                       func.id if isinstance(func, ast.Name) else "")
    forbidden = {"write_text", "write_bytes", "open", "replace", "unlink", "mkdir", "rmdir",
                 "copy", "copy2", "move", "rename", "rename_"}
    assert called & forbidden == set(), f"dry-run 模块里出现了写盘调用：{called & forbidden}"
    for name in ("apply", "write", "save", "commit", "align"):
        assert not hasattr(provider_dryrun, name), f"不许提供写入口：{name}"


# ---------------------------------------------------------------- ⑤ 目标套餐已不存在
def test_unavailable_target_plan_returns_no_target_values(tmp_path):
    live = _live(tmp_path, providers={"builtin:zai": {"enabled": True}})      # 清单里没有 start-plan
    out = provider_dryrun.preview(live, now=NOW)

    assert out["ok"] is True and out["status"] == "plan_unavailable", out
    assert out["plan_available"]["available"] is False
    assert out["plan_available"]["state"] == "missing"
    assert out["changes"] == [] and out["payload"] == [], "套餐不可用时不许给修正值"
    assert all(f["will_change"] is False and f["keys"] == [] for f in out["files"])
    assert "不可用" in out["reason"] and "start-plan" in out["reason"]
    assert "客户端里已经没有" in out["suggestion"]
    assert out["check_state"] == "misaligned"        # 与巡检一致：仍是错位，只是不能这么修


def test_disabled_target_plan_is_still_fixable_but_flagged(tmp_path):
    """enabled=false 是用户关掉的开关，不是「套餐没了」：照常给清单，只在问题上提一句。"""
    providers = {"builtin:zai": {"enabled": True}, "builtin:zai-start-plan": {"enabled": False}}
    out = provider_dryrun.preview(_live(tmp_path, providers=providers), now=NOW)
    assert out["status"] == "misaligned", out
    assert out["plan_available"]["state"] == "disabled"
    assert out["changes"], "开关关着也能修（切号流程会打开它），不能当成不可用"
    assert any("关着" in problem for problem in out["problems"]), out["problems"]


def test_without_a_client_provider_list_the_preview_still_works(tmp_path):
    """读不到客户端清单（config.json 不在）→ 不算「套餐没了」，照常给清单。"""
    live = _live(tmp_path)
    (live / "config.json").unlink()
    out = provider_dryrun.preview(live, now=NOW)
    assert out["status"] == "misaligned" and out["plan_available"]["available"] is None
    assert out["plan_available"]["state"] == "unknown"


# ---------------------------------------------------------------- ⑥ 文件缺失 / 读不出来 → 报错
def test_missing_settings_file_is_an_error_not_a_silent_success(tmp_path):
    live = _live(tmp_path)
    (live / "setting.json").unlink()
    out = provider_dryrun.preview(live, now=NOW)

    assert out["ok"] is False, "文件不在却返回成功＝静默成功，必须报错"
    assert out["status"] == "unknown" and out["reason_code"] == "file_missing"
    assert out["errors"] and "setting.json" in out["errors"][0]["message"]
    assert out["changes"] == []
    assert next(f for f in out["files"] if f["file"] == "setting.json")["exists"] is False


def test_unreadable_settings_file_is_an_error(tmp_path, monkeypatch):
    live = _live(tmp_path)
    real = Path.read_text

    def deny(self, *args, **kwargs):
        if self.name == "setting.json":
            raise PermissionError(13, "Access is denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny)
    out = provider_dryrun.preview(live, now=NOW)

    assert out["ok"] is False and out["status"] == "error"
    assert out["reason_code"] == "file_unreadable" and "Access is denied" in out["errors"][0]["message"]
    assert out["changes"] == []


def test_broken_json_is_reported_not_ignored(tmp_path):
    live = _live(tmp_path)
    (live / "provider_config.json").write_text("{not json", encoding="utf-8")
    out = provider_dryrun.preview(live, now=NOW)
    assert out["ok"] is False and out["reason_code"] == "file_unreadable"
    assert "provider_config.json" in out["reason"]


# ---------------------------------------------------------------- 与巡检同口径
def test_verdict_matches_the_patrol_check(tmp_path):
    """同一份现场：预览的 check_state 必须与每日巡检的三态逐一相同（错位 / 一致 / 无法判定）。"""
    scenes = {
        "misaligned": _live(tmp_path / "m"),
        "aligned": _live(tmp_path / "a", kind="start-plan", default_provider=START, default_model="GLM-5.4"),
        "no_quota": _live(tmp_path / "n", log="missing"),
    }
    for expected, live in scenes.items():
        patrol = zpc.check(live, now=NOW)
        out = provider_dryrun.preview(live, now=NOW)
        assert patrol["state"] == expected, (expected, patrol)
        assert out["check_state"] == patrol["state"], (expected, out["check_state"])
        assert out["status"] == ("unknown" if expected == "no_quota" else expected)


def test_preview_and_patrol_agree_on_the_advice_text(tmp_path):
    """错位时的建议逐字来自巡检（同一个 suggestion_for），不另写一套文案。"""
    live = _live(tmp_path)
    patrol = zpc.check(live, now=NOW)
    out = provider_dryrun.preview(live, now=NOW)
    assert out["suggestion"] == patrol["suggestion"]
    assert out["problems"] == patrol["problems"]


# ---------------------------------------------------------------- 接口
class _FrozenNow(datetime):
    """只把 provider_dryrun 里的 datetime.now() 钉在 NOW 上（子类保留 strptime 等类方法）。"""

    @classmethod
    def now(cls, tz=None):
        return NOW if tz is None else NOW.replace(tzinfo=tz)


@pytest.fixture()
def live(tmp_path, monkeypatch):
    """接口用例的现场：合成目录 + **钉住时钟**。

    为什么必须钉：接口 GET /api/switcher/zcode/provider-dryrun 不传 now，preview() 就取
    datetime.now() 去量「这条 billing/balance 日志还在不在 48 小时采信窗口内」
    （zcode_provider_check.DEFAULT_MAX_AGE_HOURS = 48）。而本文件的现场是按固定的 NOW
    （2026-12-28 04:30，日志行在 03:30）合成的。两者一混，用例就带上了保质期：不钉时钟时，
    真实时间一过「日志行时间 + 48h」它就从 misaligned 掉成 billing_log_stale，
    在没有任何代码改动的情况下自己变红（0b1c6f9 当天是绿的，两天后就红了）。
    这里只替换 provider_dryrun 模块名字空间里的 datetime，不碰系统时间、不联网、
    不影响其余用 now=NOW 显式传参的纯函数用例。
    """
    DATA.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(provider_dryrun, "datetime", _FrozenNow)
    return _live(tmp_path)


@pytest.fixture()
def api(tmp_path, monkeypatch):
    """独立数据目录 .testdata-dryrun 的 TestClient（接口用例才需要库）。"""
    DATA.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AICTRL_DATA_DIR", str(DATA))
    monkeypatch.setattr(config, "DATA_DIR", DATA)
    monkeypatch.setattr(config, "SECRET_KEY_PATH", DATA / ".secret.key")
    security._fernet.cache_clear()
    init_db()
    reset_data()
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client
    finally:
        reset_data()
        shutil.rmtree(DATA, ignore_errors=True)
        security._fernet.cache_clear()


URL = "/api/switcher/zcode/provider-dryrun"


def test_api_preview_is_read_only_and_auto_selects(live, api, monkeypatch):
    monkeypatch.setattr(zpc, "default_live_dir", lambda: live)
    before = _fingerprint(live)

    response = api.get(URL)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "misaligned" and body["would_write"] is False
    assert body["changes"] and body["target"]["provider_id"] == START
    assert _fingerprint(live) == before, "接口跑完文件必须一个字节都没变"
    assert api.post(URL).status_code in (404, 405), "只读接口不该有写方法"


def test_api_accepts_an_explicit_target(live, api, monkeypatch):
    monkeypatch.setattr(zpc, "default_live_dir", lambda: live)
    response = api.get(URL, params={"family": "zai", "kind": "start-plan"})
    assert response.status_code == 200, response.text
    assert response.json()["target"]["source"] == "explicit"
    assert api.get(URL, params={"family": "nope", "kind": "start-plan"}).status_code == 422


def test_api_errors_when_it_cannot_preview(live, api, monkeypatch):
    monkeypatch.setattr(zpc, "default_live_dir", lambda: live)
    (live / "setting.json").unlink()
    response = api.get(URL)
    assert response.status_code == 422, response.text
    assert "setting.json" in response.json()["detail"]
    assert api.get(URL, params={"family": "zai", "kind": "start-plan"}).status_code == 422


def test_api_says_not_installed_instead_of_pretending(monkeypatch, api):
    monkeypatch.setattr(zpc, "default_live_dir", lambda: None)
    response = api.get(URL)
    assert response.status_code == 404 and "ZCode" in response.json()["detail"]


def test_backend_module_is_registered_for_desktop_packaging():
    spec = (Path(__file__).resolve().parents[2] / "backend" / "aicontrol-backend.spec").read_text(encoding="utf-8")
    assert '"app.services.provider_dryrun"' in spec, "新后端模块要登记进桌面端打包 spec"
