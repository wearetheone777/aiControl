"""ZCode 提供方对齐巡检工具（tools/check_zcode_provider_alignment.py）的测试。

诊断「ZCode 有 Start Plan 额度，但聊天里选不到 / 显示未就绪」：服务端额度落在哪个 provider 上、
setting.json 的连接选择和 provider_config.json 的默认模型是否与之一致。

全部用临时 HOME 模拟 ~/.zcode（--home 指过去），绝不读写真实 ~/.zcode。工具默认 dry-run；
--apply 只在临时目录里验证。每条用例都先红后绿。
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[2] / "tools" / "check_zcode_provider_alignment.py"
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)

# 2026-12-27 22:23 那次观测的形状：额度在 zai 的 start-plan，权威键写的却是个人编程套餐
ZAI_START = "account:zai-start-plan"
BIGMODEL_START = "account:bigmodel-start-plan"
KIND_CODING = {"kind": "individual-coding-plan"}
KIND_START = {"kind": "start-plan"}
TOTAL = 100_000_000


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def _stamp() -> int:
    return int(datetime.now().timestamp() * 1000)


def _balance_line(at: datetime, provider_id: str, remaining: int, *, success: bool = True,
                  show_name: str = "GLM-5.4", total: int = TOTAL, used: int | None = None,
                  extra: dict | None = None, balances: list | None = None) -> str:
    """客户端日志里 [usage-stats] billing/balance 请求完成 那一行的形状（行尾是完整 JSON）。"""
    balances = balances if balances is not None else [
        {"entitlement_id": "ent-zcode-v3-start-plan-x", "show_name": show_name, "total_units": total,
         "used_units": used if used is not None else total - remaining, "remaining_units": remaining,
         "available_units": remaining, "reserved_units": 0}]
    obj = {"balanceCount": len(balances), "balances": balances, "code": 0, "durationMs": 118, "msg": "success",
           "payload": {"code": 0, "logid": "log-x", "msg": "success",
                       "data": {"plans": [{"plan_id": "zcode-v3-start-plan-x", "status": "active"}]}},
           "planCount": 1, "providerId": provider_id, "success": success,
           "url": "https://zcode.z.ai/api/v1/zcode-plan/billing/balance?app_version=4.2.1"}
    if not success:
        obj.update(code=401, msg="unauthorized", balances=None, balanceCount=0)
    obj.update(extra or {})
    ts = _ts(at)
    return (f"[{ts}] [info] [pid:1] [main] [host-log] (local-1) [host] [{ts}] [pid:2] "
            f"[usage-stats] billing/balance 请求完成 {json.dumps(obj, ensure_ascii=False)}")


def _log_name(at: datetime) -> str:
    return f"{at.date().isoformat()}.log"


class Home:
    """一个假的 ~/.zcode：默认是 22:23 那次错位的形状。"""

    def __init__(self, tmp_path: Path):
        self.root = tmp_path / "home"
        self.v2 = self.root / ".zcode" / "v2"
        self.v2.mkdir(parents=True)
        self.setting_extra: dict = {}
        self.domain = "bigmodel"
        self.updated_at = 1_797_000_000_000
        self.migrated = True
        self.selections = {"zai": KIND_CODING, "bigmodel": KIND_CODING}
        self.selected_keys = {"bigmodel": "coding-plan:builtin:bigmodel-coding-plan",
                              "zai": "coding-plan:builtin:zai-start-plan"}
        self.default = {"providerId": BIGMODEL_START, "modelId": "GLM-5.4"}
        self.wrap_config = True
        self.credential_keys = [f"account-provider:{ZAI_START}:identity"]
        self.credential_values: dict | None = None
        self.lines: list[str] = [_balance_line(datetime.now() - HOUR, ZAI_START, 95_610_083)]
        self.with_logs = True

    def path(self, name: str) -> Path:
        return self.v2 / name

    def write(self):
        setting = {"locale": "zh-CN", "providerFamilyDomain": self.domain,
                   "providerFamilyDomainUpdatedAt": self.updated_at,
                   "providerFamilyDomainMigrated": self.migrated,
                   "providerFamilyConnectionSelections": self.selections,
                   "modelProviderFamilySelectedKeys": self.selected_keys, **self.setting_extra}
        self.path("setting.json").write_text(json.dumps(setting, ensure_ascii=False, indent=2), encoding="utf-8")
        config = {"defaultModelSelection": self.default, "providerOrder": [ZAI_START, BIGMODEL_START],
                  "modelConfigRules": {"providerModelRules": [
                      {"modelId": "GLM-5.4", "providerId": BIGMODEL_START, "config": {"enabled": True}}],
                      "manualProviderModelRules": []}}
        provider_config = {"schemaVersion": 1, "config": config} if self.wrap_config else config
        self.path("provider_config.json").write_text(json.dumps(provider_config, ensure_ascii=False, indent=2),
                                                     encoding="utf-8")
        values = self.credential_values or {}
        self.path("credentials.json").write_text(
            json.dumps({k: values.get(k, "enc-v1:not-a-plain-token") for k in self.credential_keys},
                       ensure_ascii=False), encoding="utf-8")
        if self.with_logs and self.lines:
            (self.v2 / "logs").mkdir(exist_ok=True)
            (self.v2 / "logs" / _log_name(datetime.now())).write_text("\n".join(self.lines) + "\n", encoding="utf-8")
        return self.root

    def bytes_of(self, name: str) -> bytes:
        return self.path(name).read_bytes()

    def backups(self) -> list[str]:
        return sorted(p.name for p in self.v2.glob("*.bak-*"))


def _run(home: Path, *args: str, expect: int | None = None):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    env.pop("ZCODE_DESKTOP_HOME_DIR", None)
    proc = subprocess.run([sys.executable, str(TOOL), "--home", str(home), *args],
                          capture_output=True, text=True, encoding="utf-8", env=env)
    if expect is not None:
        assert proc.returncode == expect, f"退出码 {proc.returncode}（期望 {expect}）\n{proc.stdout}\n{proc.stderr}"
    return proc


def _json(home: Path, *args: str, expect: int | None = None):
    proc = _run(home, "--json", *args, expect=expect)
    return json.loads(proc.stdout), proc


@pytest.fixture
def home(tmp_path):
    return Home(tmp_path)


# ------------------------------------------------------------------ 四种输入与退出码
def test_consistent_world_exits_0(home):
    """一致：额度在 bigmodel 的 start-plan，域名、连接选择、默认模型都指向它。"""
    home.lines = [_balance_line(datetime.now() - HOUR, BIGMODEL_START, 66_330_399, used=33_669_601)]
    home.selections = {"bigmodel": KIND_START, "zai": KIND_CODING}
    out, _ = _json(home.write(), expect=0)
    assert out["verdict"] == "aligned" and out["problems"] == []
    assert out["quota"]["provider_id"] == BIGMODEL_START and out["quota"]["family"] == "bigmodel"
    assert all(c["ok"] for c in out["checks"].values())
    assert out["plan"]["needed"] is False


def test_misaligned_world_exits_2_and_names_family_and_plan(home):
    """错位（22:23 的样本）：额度在 zai 的 start-plan，域名是 bigmodel、连接选择是个人编程套餐、
    默认模型指向另一个家族的 start-plan。"""
    out, _ = _json(home.write(), expect=2)
    assert out["verdict"] == "misaligned"
    quota = out["quota"]
    assert (quota["provider_id"], quota["family"], quota["remaining_units"]) == (ZAI_START, "zai", 95_610_083)
    assert out["checks"]["family_domain"] == {"ok": False, "expected": "zai", "actual": "bigmodel"}
    assert out["checks"]["connection_kind"] == {"ok": False, "family": "zai", "expected": "start-plan",
                                                "actual": "individual-coding-plan"}
    default = out["checks"]["default_model_selection"]
    assert (default["ok"], default["expected_provider_id"], default["actual_provider_id"]) == (
        False, ZAI_START, BIGMODEL_START)
    joined = "\n".join(out["problems"])
    assert "家族/套餐错位" in joined and "bigmodel" in joined and "individual-coding-plan" in joined


def test_right_family_wrong_plan_is_a_plan_only_mismatch(home):
    """家族对了、套餐没对：额度在 bigmodel 的 start-plan，域名和默认模型都是它，只有连接选择还是个人编程套餐。"""
    home.lines = [_balance_line(datetime.now() - HOUR, BIGMODEL_START, 66_330_399)]
    out, _ = _json(home.write(), expect=2)
    assert out["checks"]["family_domain"]["ok"] is True
    assert out["checks"]["default_model_selection"]["ok"] is True
    assert out["checks"]["connection_kind"]["ok"] is False
    assert "套餐错位" in "\n".join(out["problems"]) and "家族错位" not in "\n".join(out["problems"])
    keys = {(w["file"], w["key"]) for w in out["plan"]["writes"] if w["change"]}
    assert keys == {("setting.json", "providerFamilyConnectionSelections"),
                    ("setting.json", "providerFamilyDomainUpdatedAt")}


def test_no_quota_exits_3(home):
    """无额度：start-plan 最近一次成功的响应里 remaining_units 已经是 0（更早一行还有余额也不算）。"""
    home.lines = [_balance_line(datetime.now() - 2 * HOUR, ZAI_START, 5_000),
                  _balance_line(datetime.now() - HOUR, ZAI_START, 0, used=TOTAL)]
    out, _ = _json(home.write(), expect=3)
    assert out["verdict"] == "no_quota" and out["quota"]["found"] is False
    assert out["quota"]["reason"] == "quota_exhausted"
    assert out["checks"] == {} and out["plan"]["needed"] is False


def test_missing_log_exits_3(home):
    """日志缺失：没有 billing/balance 行就无从判断额度，按无额度处理，但原因要写清楚。"""
    home.with_logs = False
    out, _ = _json(home.write(), expect=3)
    assert out["verdict"] == "no_quota" and out["quota"]["reason"] == "billing_log_missing"
    proc = _run(home.root, expect=3)
    assert "日志" in proc.stdout and "billing/balance" in proc.stdout


# ------------------------------------------------------------------ 额度判定：以最新成功行为准
def test_latest_line_wins_over_an_older_line_with_quota(home):
    """2026-12-27 当天的真实形状：zai 的 start-plan 14:48 用完，14:51 起客户端换到 bigmodel 的 start-plan。"""
    base = datetime.now() - 9 * HOUR
    home.lines = [_balance_line(base, ZAI_START, 95_610_083),
                  _balance_line(base + 8 * HOUR, ZAI_START, 0, used=TOTAL),
                  _balance_line(base + 8 * HOUR + timedelta(minutes=3), BIGMODEL_START, TOTAL)]
    home.selections = {"bigmodel": KIND_START, "zai": KIND_CODING}
    home.default = {"providerId": BIGMODEL_START, "modelId": "GLM-5.4"}
    out, _ = _json(home.write(), expect=0)
    assert out["quota"]["provider_id"] == BIGMODEL_START
    assert out["quota"]["others"] == [{"provider_id": ZAI_START, "remaining_units": 0,
                                       "at": out["quota"]["others"][0]["at"]}]
    assert out["checks"]["connection_kind"]["family"] == "bigmodel"


def test_stale_log_is_not_trusted(home):
    """三天前的成功响应说明不了「当前」有没有额度：窗口外的行不采信。"""
    home.lines = [_balance_line(datetime.now() - 3 * DAY, ZAI_START, 95_610_083)]
    out, _ = _json(home.write(), expect=3)
    assert out["quota"]["found"] is False and out["quota"]["reason"] == "billing_log_stale"
    wider, _ = _json(home.root, "--max-age-hours", "96", expect=2)       # 窗口放宽后采信，但这个世界本身是错位的
    assert wider["quota"]["provider_id"] == ZAI_START


def test_failed_balance_lines_are_ignored(home):
    """success=false 的响应（401 等）不带可信的余额：跳过它，用更早一次成功的。"""
    home.lines = [_balance_line(datetime.now() - 2 * HOUR, ZAI_START, 5_000),
                  _balance_line(datetime.now() - HOUR, ZAI_START, 0, success=False)]
    home.selections = {"zai": KIND_START}
    home.domain = "zai"
    home.default = {"providerId": ZAI_START, "modelId": "GLM-5.4"}
    out, _ = _json(home.write(), expect=0)
    assert out["quota"]["remaining_units"] == 5_000


def test_quota_on_a_coding_plan_is_not_a_start_plan(home):
    """有额度但落在个人编程套餐上：不算 Start Plan 额度，原因写明看到的是哪个 provider。"""
    home.lines = [_balance_line(datetime.now() - HOUR, "account:bigmodel-individual-coding-plan", 123)]
    out, _ = _json(home.write(), expect=3)
    assert out["quota"]["found"] is False and out["quota"]["reason"] == "no_start_plan_line"
    assert out["quota"]["observed"]["provider_id"] == "account:bigmodel-individual-coding-plan"


def test_lines_without_balances_do_not_count_as_quota(home):
    """响应不带余额（balances 是空列表，像 [coding-plan-availability] 那种行）：不能误判成有额度。"""
    home.lines = [_balance_line(datetime.now() - HOUR, ZAI_START, 0, balances=[])]
    out, _ = _json(home.write(), expect=3)
    assert out["quota"]["found"] is False and out["quota"]["reason"] == "no_balance"


# ------------------------------------------------------------------ 建议：照客户端 UI 的写法
def test_plan_mirrors_the_client_ui_write_rules(home):
    """styles-7PG7NJkP.js:531 的 Usn()：域名 = 家族、时间戳、Migrated、保留其它家族只改这一个；默认模型指向带额度的 provider。"""
    out, _ = _json(home.write(), expect=2)
    writes = {(w["file"], w["key"]): w for w in out["plan"]["writes"]}
    assert writes[("setting.json", "providerFamilyDomain")]["value"] == "zai"
    assert writes[("setting.json", "providerFamilyDomainMigrated")]["value"] is True
    assert writes[("setting.json", "providerFamilyConnectionSelections")]["value"] == {
        "zai": KIND_START, "bigmodel": KIND_CODING}
    assert writes[("provider_config.json", "defaultModelSelection")]["value"] == {
        "providerId": ZAI_START, "modelId": "GLM-5.4"}
    changed = sorted(w["key"] for w in out["plan"]["writes"] if w["change"])
    assert changed == sorted(["providerFamilyDomain", "providerFamilyDomainUpdatedAt",
                              "providerFamilyConnectionSelections", "defaultModelSelection"])


def test_domain_timestamp_only_moves_forward(home):
    """客户端写的是 max(Date.now(), 旧值 + 1)：旧值很大时只加一，旧值很小时取当前时刻。"""
    before = _stamp()
    out, _ = _json(home.write(), expect=2)
    value = next(w["value"] for w in out["plan"]["writes"] if w["key"] == "providerFamilyDomainUpdatedAt")
    assert value >= before

    home.updated_at = before + 10 ** 9
    out, _ = _json(home.write(), expect=2)
    value = next(w["value"] for w in out["plan"]["writes"] if w["key"] == "providerFamilyDomainUpdatedAt")
    assert value == before + 10 ** 9 + 1


def test_model_can_be_passed_in_when_unknown(home):
    """不知道该 provider 有哪些模型时不要瞎猜：留空并提示，--model 可指定。"""
    home.default = None
    home.lines = [_balance_line(datetime.now() - HOUR, ZAI_START, 95_610_083, show_name="")]
    out, _ = _json(home.write(), expect=2)
    assert out["plan"]["model_id"] is None
    proc = _run(home.root, expect=2)
    assert "--model" in proc.stdout
    out, _ = _json(home.root, "--model", "GLM-5.4", expect=2)
    assert out["plan"]["model_id"] == "GLM-5.4"


# ------------------------------------------------------------------ 默认 dry-run；--apply 先预览、先备份
def test_default_is_dry_run_and_writes_nothing(home):
    root = home.write()
    before = {name: home.bytes_of(name) for name in ("setting.json", "provider_config.json", "credentials.json")}
    proc = _run(root, expect=2)
    assert home.backups() == []
    assert {name: home.bytes_of(name) for name in before} == before
    assert "不改文件" in proc.stdout and "dry-run" in proc.stdout


def test_apply_prints_preview_backs_up_then_writes_only_the_planned_keys(home):
    root = home.write()
    original = {name: home.bytes_of(name) for name in ("setting.json", "provider_config.json")}
    proc = _run(root, "--apply", expect=0)             # 写完后复核应一致

    out = proc.stdout
    assert out.index("dry-run") < out.index("备份") < out.index("已写入"), out
    assert sorted(home.backups()) == ["provider_config.json.bak-" + home.backups()[0][-15:],
                                      "setting.json.bak-" + home.backups()[0][-15:]]
    assert home.path("setting.json.bak-" + home.backups()[0][-15:]).read_bytes() == original["setting.json"]
    assert (home.path("provider_config.json.bak-" + home.backups()[0][-15:]).read_bytes()
            == original["provider_config.json"])

    setting = json.loads(home.path("setting.json").read_text(encoding="utf-8"))
    assert setting["providerFamilyDomain"] == "zai" and setting["providerFamilyDomainMigrated"] is True
    assert setting["providerFamilyConnectionSelections"] == {"zai": KIND_START, "bigmodel": KIND_CODING}
    assert setting["providerFamilyDomainUpdatedAt"] > home.updated_at
    assert setting["locale"] == "zh-CN"                 # 没计划的键原样保留
    assert setting["modelProviderFamilySelectedKeys"] == home.selected_keys
    config = json.loads(home.path("provider_config.json").read_text(encoding="utf-8"))
    assert config["schemaVersion"] == 1 and config["config"]["providerOrder"] == [ZAI_START, BIGMODEL_START]
    assert config["config"]["defaultModelSelection"] == {"providerId": ZAI_START, "modelId": "GLM-5.4"}
    assert config["config"]["modelConfigRules"]["providerModelRules"][0]["providerId"] == BIGMODEL_START
    assert "enc-v1" not in proc.stdout + proc.stderr    # 凭据文件不读值、不打印


def test_apply_in_json_mode_keeps_stdout_machine_readable(home):
    """--json --apply：stdout 仍是一份 JSON，反映写入后的状态（写入前的结论在 before）；
    dry-run 预览走 stderr 且先于写入出现。"""
    root = home.write()
    out, proc = _json(root, "--apply", expect=0)
    assert out["mode"] == "apply" and out["verdict"] == "aligned"
    assert out["before"]["verdict"] == "misaligned" and out["before"]["problems"]
    assert out["applied"] == {"ok": True, "written": ["setting.json", "provider_config.json"],
                              "backups": out["applied"]["backups"], "after_verdict": "aligned"}
    assert len(out["applied"]["backups"]) == 2
    assert "dry-run" in proc.stderr and "已写入" in proc.stderr
    assert proc.stderr.index("dry-run") < proc.stderr.index("已写入")


def test_apply_on_an_aligned_or_quotaless_world_writes_nothing(home):
    home.selections = {"zai": KIND_START}
    home.domain = "zai"
    home.default = {"providerId": ZAI_START, "modelId": "GLM-5.4"}
    root = home.write()
    before = home.bytes_of("setting.json")
    _run(root, "--apply", expect=0)
    assert home.bytes_of("setting.json") == before and home.backups() == []

    home.lines = [_balance_line(datetime.now() - HOUR, ZAI_START, 0, used=TOTAL)]
    home.write()
    quotaless = home.bytes_of("setting.json")
    proc = _run(root, "--apply", expect=3)
    assert home.bytes_of("setting.json") == quotaless and home.backups() == []
    assert "不写" in proc.stdout


# ------------------------------------------------------------------ 只输出结论字段
def test_output_never_contains_secrets(home):
    """凭据值、日志里夹带的 token / refreshToken、设置里的 apiKey：文本和 JSON 两种输出都不能出现。"""
    jwt = "eyJhbGciOiJIUzI1NiJ9." + "A" * 48 + ".sig-9f8e7d6c"
    refresh = "rt-9f8e7d6c5b4a39211706f5e4d3c2b1a0"
    api_key = "sk-abcdefghijklmnopqrstuvwxyz0123456789"
    hexish = "0123456789abcdef0123456789abcdef0123456789abcdef"
    home.credential_keys = [f"account-provider:{ZAI_START}:identity", "oauth:zai:token"]
    home.credential_values = {key: jwt for key in home.credential_keys}
    home.lines = [_balance_line(datetime.now() - HOUR, ZAI_START, 95_610_083,
                                extra={"authorization": f"Bearer {api_key}", "refreshToken": refresh,
                                       "debug": hexish})]
    home.setting_extra = {"connectionProfiles": {"work": {"apiKey": api_key, "cookie": hexish}}}
    root = home.write()

    for args in ((), ("--apply",)):
        proc = _run(root, *args, expect=0 if args else 2)
        blob = proc.stdout + proc.stderr
        for secret in (jwt, refresh, api_key, hexish, "enc-v1", "not-a-plain-token"):
            assert secret not in blob, f"{args}: 输出里出现了 {secret[:12]}…"
        assert ZAI_START in blob                   # 结论字段照常输出


def test_credential_keys_are_reported_by_presence_only(home):
    out, _ = _json(home.write(), expect=2)
    providers = out["credentials"]["providers"]
    assert providers[ZAI_START]["identity"] is True
    assert providers[BIGMODEL_START]["identity"] is False


def test_flat_provider_config_is_supported(home):
    """defaultModelSelection 直接在顶层（没有 config 包一层）的旧形状也能认。"""
    home.wrap_config = False
    out, _ = _json(home.write(), expect=2)
    assert out["checks"]["default_model_selection"]["actual_provider_id"] == BIGMODEL_START
    assert [w["key"] for w in out["plan"]["writes"] if w["file"] == "provider_config.json"] == ["defaultModelSelection"]


def test_legacy_field_divergence_is_reported_as_evidence(home):
    """旧键说 zai 选的是 start-plan、权威键却说个人编程套餐：这是上游单向迁移的证据，只报告不改变退出码。"""
    out, _ = _json(home.write(), expect=2)
    assert out["evidence"]["legacy_diverges"] is True
    assert out["evidence"]["legacy_implied_kind"] == "start-plan"
    home.selected_keys = {"zai": "coding-plan:builtin:zai-coding-plan",
                          "bigmodel": "coding-plan:builtin:bigmodel-coding-plan"}
    out, _ = _json(home.write(), expect=2)
    assert out["evidence"]["legacy_diverges"] is False


def test_evidence_covers_every_family_not_only_the_quota_one(home):
    """额度换到 bigmodel 之后，zai 那边「旧键说 start-plan、权威键说个人编程套餐」的错位还在：
    证据要按家族全量列出，不能只看额度所在的那个。"""
    home.lines = [_balance_line(datetime.now() - HOUR, BIGMODEL_START, 66_330_399)]
    out, _ = _json(home.write(), expect=2)
    assert out["evidence"]["legacy_diverges"] is False           # 额度所在的 bigmodel：旧键与权威键一致
    families = out["evidence"]["families"]
    assert families["zai"] == {"selected_key": "coding-plan:builtin:zai-start-plan", "implied_kind": "start-plan",
                               "authoritative_kind": "individual-coding-plan", "diverges": True}
    assert families["bigmodel"]["diverges"] is False
    proc = _run(home.root, expect=2)
    assert "modelProviderFamilySelectedKeys.zai" in proc.stdout and "单向" in proc.stdout


# ------------------------------------------------------------------ 健壮性
def test_unreadable_setting_json_is_reported_without_crashing(home):
    home.write()
    home.path("setting.json").write_text("{not json", encoding="utf-8")
    out, _ = _json(home.root, expect=2)
    assert out["files"]["setting"] is False and out["verdict"] == "misaligned"
    assert "{not json" not in json.dumps(out, ensure_ascii=False)


def test_bad_argument_exits_1_not_2(home):
    """退出码 2 留给「错位」：参数错误用 1（argparse 默认也是 2，这里必须改掉）。"""
    _run(home.write(), expect=2)
    proc = _run(home.root, "--max-age-hours", "abc")
    assert proc.returncode == 1, proc.stderr


def test_text_report_names_the_three_checks(home):
    proc = _run(home.write(), expect=2)
    for marker in ("①", "②", "③", "家族/套餐错位", "providerFamilyConnectionSelections",
                   "defaultModelSelection", "--apply"):
        assert marker in proc.stdout, marker
