"""切号后按服务端额度对齐 provider 家族（权威键 + defaultModelSelection）。

**为什么要有这一层**：客户端真正消费的是 setting.json 的
`providerFamilyConnectionSelections[family].kind`（legacy 迁移的一次性产物；迁移之后
`modelProviderFamilySelectedKeys` 只是历史包袱、不再被消费）。切号只换 credentials.json 的话，
这个键还指着上一个账号的套餐 → 模型页显示「未就绪」、发送回落到需要真 API Key 的模板 provider
（zai-api）→「当前模型未配置 API Key 或 Key 格式无效」。

**家族归属的权威来源是服务端**：billing/balance 返回的 providerId（account:<family>-<kind>）
与 plans[].plan_id。**不用本地配置猜家族**（CreditDaddy 就是这么判错的：zai_cn 被判成 zai）。

不碰真实 ~/.zcode：HOME / USERPROFILE / LOCALAPPDATA 都指到 tmp_path，客户端现场是临时目录。
服务端答案一律注入假数据（balance_fn）；默认实现（真发网络请求）在测试里被换成哨兵，
并且默认实现本身在 pytest 进程里也不发请求。
数据目录：backend/tests/.testdata-align（独立，不碰主库的 .testdata）。
"""
import json
import os
import shutil
from pathlib import Path

import pytest

from app import config, security
from app.db import init_db, reset_data
from app.switcher import flow, identity, locator, profiles, provider_align, zcode_align

KEY = "zcode"
UID_A = "11111111-2222-4333-8444-555555555555"
UID_B = "66666666-7777-4888-8999-aaaaaaaaaaaa"
DATA = Path(__file__).resolve().parent / ".testdata-align"
OLD_STAMP = 1798378244498
FIVE = ("credentials.json", "config.json", "provider_config.json", "telemetry-state.json", "setting.json")


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """临时 HOME（.zcode 在它下面）+ 独立数据目录 .testdata-align。"""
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


# ---------------------------------------------------------------- 造现场

def _key_location(uid: str, channel: str = "zai") -> str:
    host = "https://api.z.ai" if channel == "zai" else "https://open.bigmodel.cn"
    payload = json.dumps([host, channel, uid, None, 1, "non-team"], separators=(",", ":"))
    return "project-key-location:v2:" + urllib_quote(payload)


def urllib_quote(text: str) -> str:
    import urllib.parse
    return urllib.parse.quote(text, safe="")


def _creds(uid: str, channel: str = "zai") -> dict:
    return {_key_location(uid, channel): "enc:v2:os:QUJD",
            "oauth:active_provider": channel,
            f"oauth:{channel}:user_info": json.dumps({"id": uid, "name": "测试号"}),
            f"oauth:{channel}:access_token": "enc:v2:os:REVG",
            f"oauth:{channel}:session_revision": "enc:v2:os:R0hJ",
            "zcodejwttoken": "enc:v2:os:SktM"}


def _live(v2: Path, uid: str = UID_A, *, channel: str = "zai",
          selection: dict | None = None, domain: str = "zai", updated_at: int = OLD_STAMP,
          default_provider: str = "account:zai-individual-coding-plan",
          default_model: str = "glm-5.3-flash") -> Path:
    """造一份 ZCode v2 现场。

    默认带上 providerFamilyConnectionSelections（= 客户端 legacy 迁移之后的真实形态）。
    """
    v2.mkdir(parents=True, exist_ok=True)
    (v2 / "credentials.json").write_text(json.dumps(_creds(uid, channel)), encoding="utf-8")
    # 客户端的供应商清单：本渠道的三种连接方式都列在里面（另一侧只有基础 provider）。
    # 「目标套餐还列不列得出来」现在是对齐与巡检共用的判断（availability_from_providers），
    # 所以现场得像真客户端一样把 builtin:<家族>-<连接方式> 列全——缺键就是「客户端已经不提供了」。
    providers = {
        "builtin:zai": {"enabled": channel == "zai"},
        "builtin:zai-start-plan": {"enabled": channel == "zai"},
        "builtin:zai-coding-plan": {"enabled": False},
        "builtin:bigmodel": {"enabled": channel != "zai"},
        "builtin:bigmodel-coding-plan": {"enabled": channel != "zai"},
        "builtin:bigmodel-start-plan": {"enabled": channel != "zai"},
    }
    (v2 / "config.json").write_text(json.dumps({"provider": providers}), encoding="utf-8")
    (v2 / "setting.json").write_text(json.dumps({
        "locale": "zh-CN", "lastWorkspaceSession": "sess-keep-me", "dataBaseDir": None,
        "modelProviderFamilyModes": {channel: "oauth"},
        "modelProviderFamilySelectedKeys": {channel: f"coding-plan:builtin:{channel}-start-plan"},
        "providerFamilyDomain": domain,
        "providerFamilyDomainUpdatedAt": updated_at,
        "providerFamilyDomainMigrated": True,
        "providerFamilyConnectionSelections": selection if selection is not None
        else {channel: {"kind": "individual-coding-plan"}},
    }, ensure_ascii=False), encoding="utf-8")
    (v2 / "provider_config.json").write_text(json.dumps({
        "schemaVersion": 3,
        "config": {"defaultModelSelection": {"providerId": default_provider, "modelId": default_model}}},
        ensure_ascii=False), encoding="utf-8")
    (v2 / "telemetry-state.json").write_text(json.dumps({
        "deviceMid": "00000000-0000-0000-0000-000000000000",
        "lastDailyActiveDate": "2026-12-26"}), encoding="utf-8")
    return v2


def _spec(v2: Path) -> dict:
    spec = dict(locator.get(KEY))
    spec.update({"data_dir": str(v2), "process": []})
    return spec


def _balance(provider_id: str = "account:bigmodel-start-plan", *,
             plan_id: str = "zcode-v3-start-plan-1225-abc", remaining: int = 99500000) -> dict:
    """服务端 billing/balance 的回答（回放，不发网络请求）。"""
    return {"code": 0, "data": {
        "plans": [{"plan_id": plan_id, "name": "ZCode Start Plan", "status": "active",
                   "provider_id": provider_id, "ends_at": 1791000000}],
        "balances": [{"show_name": "GLM-5.4", "unit_type": "token", "total_units": 100000000,
                      "used_units": 500000, "remaining_units": remaining, "expire_at": 1791000000,
                      "period": "monthly", "provider_id": provider_id, "plan_id": plan_id}]}}


def _fake_balance(body: dict):
    """注入的「读服务端余额」函数：记录调用次数，返回固定答案。"""
    calls = []

    def fn(key: str, uid: str):
        calls.append((key, uid))
        return body
    fn.calls = calls
    return fn


def _freeze_mtime(path: Path) -> int:
    """把 mtime 设成一个很早的值：文件只要被重写过，mtime 一定变。"""
    stamp = 1_000_000_000
    os.utime(path, (stamp, stamp))
    return path.stat().st_mtime_ns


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


# ---------------------------------------------------------------- 1 解析规则

def test_parse_provider_id_and_plan_id():
    """服务端给的 providerId / plan_id → 家族与连接方式（不猜）。"""
    assert provider_align.parse_provider_id("account:bigmodel-start-plan") == ("bigmodel", "start-plan")
    assert provider_align.parse_provider_id("account:zai-individual-coding-plan") == ("zai", "individual-coding-plan")
    assert provider_align.parse_provider_id("account:zai-team-coding-plan") == ("zai", "team-coding-plan")
    assert provider_align.parse_provider_id("account:zai-api") == ("", "")      # 模板 provider 不是账号 provider
    assert provider_align.parse_provider_id("") == ("", "")
    assert provider_align.parse_plan_id("zcode-v3-start-plan-1225-abc") == "start-plan"
    assert provider_align.parse_plan_id("zcode-v3-team-coding-plan-x") == "team-coding-plan"
    assert provider_align.parse_plan_id("zcode-v3-coding-plan-x") == "individual-coding-plan"
    assert provider_align.parse_plan_id("weekly-allowance") == ""


# ---------------------------------------------------------------- 2 对齐：写权威键

def test_align_writes_authoritative_keys_when_family_differs(home):
    """目标家族与现场不一致 → 四个权威键 + defaultModelSelection 一起改。"""
    v2 = home / ".zcode" / "v2"
    _live(v2, selection={"zai": {"kind": "individual-coding-plan"}}, domain="zai")
    balance = _fake_balance(_balance("account:bigmodel-start-plan"))

    result = provider_align.align_provider(live_dir=v2, balance_fn=balance, now_ms=1000)

    assert result["status"] == "aligned", result
    assert result["family"] == "bigmodel" and result["kind"] == "start-plan"
    setting = json.loads((v2 / "setting.json").read_text(encoding="utf-8"))
    assert setting["providerFamilyDomain"] == "bigmodel"
    assert setting["providerFamilyDomainMigrated"] is True
    assert setting["providerFamilyConnectionSelections"]["bigmodel"] == {"kind": "start-plan"}
    # 客户端的时间戳规则：max(now, 旧值+1)
    assert setting["providerFamilyDomainUpdatedAt"] == OLD_STAMP + 1
    provider_config = json.loads((v2 / "provider_config.json").read_text(encoding="utf-8"))
    assert provider_config["config"]["defaultModelSelection"] == {
        "providerId": "account:bigmodel-start-plan", "modelId": "GLM-5.4"}
    assert len(balance.calls) == 1        # 只问一次服务端


def test_align_is_idempotent_when_already_aligned(home):
    """已经是目标状态 → 一个字节都不写（mtime 与内容都不变）。"""
    v2 = home / ".zcode" / "v2"
    _live(v2, selection={"bigmodel": {"kind": "start-plan"}}, domain="bigmodel",
          default_provider="account:bigmodel-start-plan", default_model="GLM-5.4")
    before = {name: (v2 / name).read_bytes() for name in ("setting.json", "provider_config.json")}
    stamps = {name: _freeze_mtime(v2 / name) for name in before}

    result = provider_align.align_provider(live_dir=v2, balance_fn=_fake_balance(_balance()),
                                            now_ms=OLD_STAMP + 10)

    assert result["status"] == "already_aligned", result
    assert result["changes"] == []
    for name in before:
        assert (v2 / name).read_bytes() == before[name], name
        assert (v2 / name).stat().st_mtime_ns == stamps[name], name


def test_align_writes_individual_coding_plan_kind_not_start_plan(home):
    """服务端说 individual-coding-plan 就写 individual-coding-plan：不能一律 start-plan。"""
    v2 = home / ".zcode" / "v2"
    _live(v2, selection={"zai": {"kind": "start-plan"}}, domain="zai")

    result = provider_align.align_provider(
        live_dir=v2,
        balance_fn=_fake_balance(_balance("account:zai-individual-coding-plan",
                                          plan_id="zcode-v3-coding-plan-8899")),
        now_ms=1000)

    assert result["status"] == "aligned", result
    assert result["kind"] == "individual-coding-plan"
    setting = json.loads((v2 / "setting.json").read_text(encoding="utf-8"))
    assert setting["providerFamilyConnectionSelections"]["zai"] == {"kind": "individual-coding-plan"}
    provider_config = json.loads((v2 / "provider_config.json").read_text(encoding="utf-8"))
    assert provider_config["config"]["defaultModelSelection"]["providerId"] == "account:zai-individual-coding-plan"


def test_align_does_not_write_without_usable_plan(home):
    """服务端没有套餐 / 认不出家族 → 不写任何文件，并说清原因。"""
    v2 = home / ".zcode" / "v2"
    _live(v2, selection={"zai": {"kind": "individual-coding-plan"}}, domain="zai")
    before = {name: (v2 / name).read_bytes() for name in ("setting.json", "provider_config.json")}
    stamps = {name: _freeze_mtime(v2 / name) for name in before}

    empty = provider_align.align_provider(live_dir=v2, now_ms=1000,
                                          balance_fn=_fake_balance({"code": 0, "data": {"plans": [], "balances": []}}))
    assert empty["status"] == "no_plan", empty
    assert empty["reason"]

    unknown = provider_align.align_provider(
        live_dir=v2, now_ms=1000,
        balance_fn=_fake_balance({"code": 0, "data": {
            "plans": [{"plan_id": "weekly-allowance", "status": "active"}], "balances": []}}))
    assert unknown["status"] == "no_plan", unknown
    assert unknown["reason"]

    for name in before:
        assert (v2 / name).read_bytes() == before[name], name
        assert (v2 / name).stat().st_mtime_ns == stamps[name], name


def test_align_skips_read_only_source_and_returns_advice(home):
    """只读源（external / import）：不写客户端配置，只给「该怎么对齐」的建议。"""
    v2 = home / ".zcode" / "v2"
    _live(v2, selection={"zai": {"kind": "individual-coding-plan"}}, domain="zai")
    before = {name: (v2 / name).read_bytes() for name in ("setting.json", "provider_config.json")}
    stamps = {name: _freeze_mtime(v2 / name) for name in before}

    result = provider_align.align_provider(live_dir=v2, read_only=True, now_ms=1000,
                                           balance_fn=_fake_balance(_balance()))

    assert result["status"] == "read_only", result
    assert "bigmodel" in result["advice"] and "start-plan" in result["advice"]
    assert result["changes"] == []
    for name in before:
        assert (v2 / name).read_bytes() == before[name], name
        assert (v2 / name).stat().st_mtime_ns == stamps[name], name


def test_read_only_source_detected_from_snapshot_meta(home):
    """快照 meta 标了 external_shared → 判成只读源（不写）。"""
    v2 = home / ".zcode" / "v2"
    _live(v2)
    result = provider_align.align_provider(live_dir=v2, meta={"external_shared": True}, now_ms=1000,
                                           balance_fn=_fake_balance(_balance()))
    assert result["status"] == "read_only", result


def test_default_balance_fn_never_requests_network_in_tests(home, monkeypatch):
    """pytest 进程里默认实现绝不发真实网络请求（真发网络只在生产，且要 aiControl 自有会话）。"""
    def boom(*args, **kwargs):
        raise AssertionError("测试里不许发网络请求")

    monkeypatch.setattr(provider_align.httpx, "Client", boom)
    assert provider_align.default_balance_fn(KEY, UID_B) is None


# ---------------------------------------------------------------- 3 legacy 键误用

def test_zcode_align_writes_authoritative_connection_selection(home):
    """zcode_align 不能再只写 legacy 键：权威键也要写。"""
    v2 = home / ".zcode" / "v2"
    _live(v2, channel="zai", selection={"zai": {"kind": "individual-coding-plan"}})

    result = zcode_align.apply({"device_mid": "keep"}, v2, {"merge_patch": {}})

    assert result["ok"] is True, result
    setting = json.loads((v2 / "setting.json").read_text(encoding="utf-8"))
    # legacy 键 coding-plan:builtin:zai-start-plan ≡ 权威键 {kind: start-plan}
    assert setting["providerFamilyConnectionSelections"]["zai"] == {"kind": "start-plan"}
    assert setting["providerFamilyDomainMigrated"] is True


# ---------------------------------------------------------------- 4 接进切号流程

def test_switch_applies_alignment_after_restore(home, monkeypatch):
    """切号写完凭据后：按服务端额度写权威键 + 把 defaultModelSelection 指向带额度的 provider。"""
    v2 = home / ".zcode" / "v2"
    _live(v2, UID_B, channel="bigmodel", default_provider="account:bigmodel-individual-coding-plan")
    spec = _spec(v2)
    profiles.save(KEY, UID_B, v2, meta={"probed_uid": UID_B}, snapshot_files=spec["snapshot_files"])
    _live(v2, UID_A, channel="zai")
    profiles.set_current(KEY, UID_A)
    monkeypatch.setattr(provider_align, "default_balance_fn",
                        lambda key, uid: _balance("account:bigmodel-start-plan"))

    result = flow.switch(KEY, UID_B, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe(UID_A),
                         verify_fn=lambda s, u: FakeProbe(u, state="verified"))

    assert result["ok"] is True, result
    setting = json.loads((v2 / "setting.json").read_text(encoding="utf-8"))
    assert setting["providerFamilyDomain"] == "bigmodel"
    assert setting["providerFamilyConnectionSelections"]["bigmodel"] == {"kind": "start-plan"}
    provider_config = json.loads((v2 / "provider_config.json").read_text(encoding="utf-8"))
    assert provider_config["config"]["defaultModelSelection"] == {
        "providerId": "account:bigmodel-start-plan", "modelId": "GLM-5.4"}


def test_switch_rolls_back_when_alignment_raises(home, monkeypatch):
    """对齐步骤抛错 → 切号不能停在「切了但指错渠道」的中间态：回滚 + 明确报错。"""
    v2 = home / ".zcode" / "v2"
    _live(v2, UID_B, channel="bigmodel")
    spec = _spec(v2)
    profiles.save(KEY, UID_B, v2, meta={"probed_uid": UID_B}, snapshot_files=spec["snapshot_files"])
    _live(v2, UID_A, channel="zai")
    profiles.set_current(KEY, UID_A)

    def boom(*args, **kwargs):
        raise RuntimeError("对齐炸了")

    monkeypatch.setattr(zcode_align, "align_provider", boom)

    result = flow.switch(KEY, UID_B, spec, confirm=True, stop_fn=stop_ok, start_fn=start_ok,
                         probe_fn=lambda s: FakeProbe(UID_A),
                         verify_fn=lambda s, u: FakeProbe(u, state="verified"))

    assert result["ok"] is False, result
    assert result["rolled_back"] is True, result
    assert any("对齐" in step["message"] for step in result["steps"]), result["steps"]
    assert "对齐" in result["message"]
    assert identity.probe(spec).uid == UID_A          # 回到切换前的账号
    assert profiles.get_current(KEY) == UID_A


# ---------------------------------------------------------------- 5 目标套餐已不存在：两个模块同一个口径

def _digest(v2: Path, *names: str) -> dict:
    """(sha256, mtime_ns)：判断「有没有真的写过」用。"""
    import hashlib
    out = {}
    for name in names:
        path = v2 / name
        data = path.read_bytes()
        out[name] = (hashlib.sha256(data).hexdigest(), path.stat().st_mtime_ns)
    return out


def test_provider_align_refuses_a_discontinued_target_plan(home):
    """客户端清单里已经没有 zai 的 start-plan（Start Plan 被官方停用后的真实形态）→ 不写，且说清为什么。

    以前这里不看清单、照样把权威键写成 start-plan：巡检会说「不可用」，切号却照写，两边口径岔开。
    """
    v2 = home / ".zcode" / "v2"
    _live(v2, selection={"zai": {"kind": "individual-coding-plan"}}, domain="zai")
    (v2 / "config.json").write_text(json.dumps({"provider": {"builtin:zai": {"enabled": True}}}),
                                    encoding="utf-8")
    before = _digest(v2, "setting.json", "provider_config.json")

    result = provider_align.align_provider(live_dir=v2, now_ms=1000,
                                           balance_fn=_fake_balance(_balance("account:zai-start-plan")))

    assert result["status"] == "plan_unavailable", result
    assert result["changes"] == []
    assert result["availability"] == {"state": "missing", "key": "builtin:zai-start-plan",
                                      "available": False}
    assert "已不存在" in result["reason"] and "start-plan" in result["reason"]
    assert any("不在客户端的供应商清单里" in warning for warning in result["warnings"]), result["warnings"]
    assert _digest(v2, "setting.json", "provider_config.json") == before, "不可用时一个字节都不许写"


def test_zcode_align_does_not_point_the_client_at_a_dropped_plan(home):
    """zcode_align 同样不往不可用的套餐上写：不新建清单里没有的 provider 键，也不改权威键 / 默认模型。"""
    v2 = home / ".zcode" / "v2"
    _live(v2, channel="zai", selection={"zai": {"kind": "individual-coding-plan"}})
    (v2 / "config.json").write_text(json.dumps({"provider": {"builtin:zai": {"enabled": True}}}),
                                    encoding="utf-8")

    result = zcode_align.apply({"device_mid": "keep"}, v2, {"merge_patch": {}})

    assert result["ok"] is True, result
    config = json.loads((v2 / "config.json").read_text(encoding="utf-8"))
    assert "builtin:zai-start-plan" not in config["provider"], "不能凭空造客户端已经不提供的键"
    setting = json.loads((v2 / "setting.json").read_text(encoding="utf-8"))
    assert setting["providerFamilyConnectionSelections"]["zai"] == {"kind": "individual-coding-plan"}
    provider_config = json.loads((v2 / "provider_config.json").read_text(encoding="utf-8"))
    assert provider_config["config"]["defaultModelSelection"]["providerId"] == "account:zai-individual-coding-plan"
    joined = "；".join(result["warnings"])
    assert "不新建这个键" in joined and "不在客户端的供应商清单里" in joined, result["warnings"]


def test_zcode_align_still_aligns_when_the_target_plan_is_listed(home):
    """清单里有这个套餐（可用）→ 照旧对齐：新加的守卫不能顺手把正常的写入也挡掉。"""
    v2 = home / ".zcode" / "v2"
    _live(v2, channel="zai", selection={"zai": {"kind": "individual-coding-plan"}})

    result = zcode_align.apply({"device_mid": "keep"}, v2, {"merge_patch": {}})

    setting = json.loads((v2 / "setting.json").read_text(encoding="utf-8"))
    assert setting["providerFamilyConnectionSelections"]["zai"] == {"kind": "start-plan"}
    assert not any("不新建这个键" in warning for warning in result["warnings"]), result["warnings"]
    assert result["changes"]
