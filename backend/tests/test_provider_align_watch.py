"""每日凭据前瞻（07:30）顺带做的 ZCode provider 对齐检查：只读判定 + 错位告警 + 送达可观测。

判定逻辑来自 tools/check_zcode_provider_alignment.py 抽出的可 import 模块（app.services.zcode_provider_check），
在进程内直接调用，不 shell 出子进程。三态：一致 / 错位 / 无额度。

ZCode 数据目录一律用临时目录伪造（tmp_path 下的 .zcode/v2），测试进程绝不读真实的 ~/.zcode：
conftest 把默认定位指到空的临时目录，这里的用例再通过 run(zcode_live_dir=...) 显式指定。
数据目录：默认 AICTRL_DATA_DIR = tests/.testdata-alignwatch；外部已设置时尊重外部值。
"""
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata-alignwatch"))
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest

from app import config, db, security
from app.db import init_db, reset_data
from app.services import credential_watch, notifier, runlog, settings
from app.services import task_service as ts

NOW = datetime(2026, 12, 28, 7, 30)          # 每日前瞻的时刻
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
TOOL = Path(__file__).resolve().parents[2] / "tools" / "check_zcode_provider_alignment.py"
ZAI_START = "account:zai-start-plan"
BIGMODEL_START = "account:bigmodel-start-plan"
KIND_CODING = {"kind": "individual-coding-plan"}
KIND_START = {"kind": "start-plan"}
TOTAL = 100_000_000


@pytest.fixture(autouse=True)
def world(tmp_path, monkeypatch):
    """临时 HOME + 临时数据目录：不碰真实的 ~/.zcode，也不碰任何真实账号库。"""
    home = tmp_path / "home"
    home.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SECRET_KEY_PATH", data / ".secret.key")
    clock = {"t": NOW}
    monkeypatch.setattr(config, "now", lambda: clock["t"])
    monkeypatch.setattr(config, "today", lambda: clock["t"].date())
    security._fernet.cache_clear()
    init_db()
    reset_data()
    yield clock
    reset_data()
    security._fernet.cache_clear()


def _balance_line(at: datetime, provider_id: str, remaining: int, *, used: int = 0, success: bool = True) -> str:
    """客户端日志里 [usage-stats] billing/balance 请求完成 那一行的形状。"""
    balances = [{"entitlement_id": "ent-x", "show_name": "GLM-5.4", "total_units": TOTAL, "used_units": used,
                 "remaining_units": remaining, "available_units": remaining, "reserved_units": 0}]
    obj = {"balanceCount": 1, "balances": balances, "code": 0, "msg": "ok",
           "payload": {"code": 0, "logid": "x", "msg": "ok",
                       "data": {"plans": [{"plan_id": "zcode-v3-start-plan-x", "status": "active"}]}},
           "planCount": 1, "providerId": provider_id, "success": success,
           "url": "https://zcode.z.ai/api/v1/zcode-plan/billing/balance?app_version=4.2.1"}
    if not success:
        obj.update(code=401, msg="unauthorized", balances=None, balanceCount=0)
    stamp = at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    return (f"[{stamp}] [info] [pid:1] [main] [host-log] (local-1) [host] [{stamp}] [pid:2] "
            f"[usage-stats] billing/balance 请求完成 {json.dumps(obj, ensure_ascii=False)}")


class ZCode:
    """一份假的 ZCode 数据目录（<home>/.zcode/v2）。默认是「额度在 bigmodel 的 start-plan、连接方式却还是个人编程套餐」。"""

    def __init__(self, root: Path):
        self.v2 = root / ".zcode" / "v2"
        self.domain = "bigmodel"
        self.updated_at = 1_797_000_000_000
        self.selections = {"zai": KIND_CODING, "bigmodel": KIND_CODING}
        self.default = {"providerId": BIGMODEL_START, "modelId": "GLM-5.4"}
        self.lines = [_balance_line(NOW - HOUR, BIGMODEL_START, 66_330_399, used=33_669_601)]
        self.log_files: dict[str, list[str]] | None = None     # 指定日志文件名时不按日期命名

    def build(self) -> Path:
        (self.v2 / "logs").mkdir(parents=True, exist_ok=True)
        (self.v2 / "setting.json").write_text(json.dumps({
            "locale": "zh-CN", "providerFamilyDomain": self.domain,
            "providerFamilyDomainUpdatedAt": self.updated_at, "providerFamilyDomainMigrated": True,
            "providerFamilyConnectionSelections": self.selections,
            "modelProviderFamilySelectedKeys": {"zai": "coding-plan:builtin:zai-start-plan",
                                                "bigmodel": "coding-plan:builtin:bigmodel-coding-plan"}},
            ensure_ascii=False, indent=2), encoding="utf-8")
        (self.v2 / "provider_config.json").write_text(
            json.dumps({"schemaVersion": 1, "config": {"defaultModelSelection": self.default, "providerOrder": []}}),
            encoding="utf-8")
        files = self.log_files if self.log_files is not None else {f"{NOW.date().isoformat()}.log": self.lines}
        for name, lines in files.items():
            (self.v2 / "logs" / name).write_text("".join(line + "\n" for line in lines), encoding="utf-8")
        return self.v2

    def aligned(self) -> "ZCode":
        self.selections = {"zai": KIND_CODING, "bigmodel": KIND_START}
        return self


def _wire_webhook(monkeypatch, status: int = 200) -> list[dict]:
    """配一个能用的 webhook（假上游），返回它收到的请求体。"""
    got: list[dict] = []

    def handler(request):
        got.append(json.loads(request.content or b"{}"))
        return httpx.Response(status, json={"ok": True} if status < 300 else {"err": "boom"})

    monkeypatch.setattr(notifier, "TRANSPORT", httpx.MockTransport(handler))
    settings.update({"webhook_url": "https://hooks.example.com/aic"})
    return got


def _capture_warn(monkeypatch) -> list[tuple[str, str]]:
    warned: list[tuple[str, str]] = []
    monkeypatch.setattr(runlog, "warn", lambda source, message: warned.append((source, message)))
    return warned


def _alert_rows() -> list:
    return db.all("SELECT event, dedup_key, status FROM notifications WHERE dedup_key LIKE 'zcode_provider_misaligned|%'")


def _patrol(live: Path, at: datetime = NOW, **kwargs) -> dict:
    report = credential_watch.run(now=at, notify=True, zcode_live_dir=live, **kwargs)
    return report


# ------------------------------------------------------------------ ① 一致 → 不报
def test_aligned_zcode_is_not_reported(tmp_path, monkeypatch):
    got = _wire_webhook(monkeypatch)
    live = ZCode(tmp_path).aligned().build()

    report = _patrol(live)

    alignment = report["provider_alignment"]
    assert alignment["state"] == "aligned" and alignment["alert"] is None
    assert alignment["family"] == "bigmodel" and alignment["actual"] == "start-plan"
    assert got == [] and _alert_rows() == []
    assert report["notify_result"]["delivered"] is True          # 没有因为多查了一项而把送达账弄花


# ------------------------------------------------------------------ ② 错位 → 报一次，带 family / expected / actual / 建议
def test_misaligned_zcode_alerts_once_with_family_expected_actual_and_suggestion(tmp_path, monkeypatch):
    got = _wire_webhook(monkeypatch)
    live = ZCode(tmp_path).build()
    before = {p.name: p.read_bytes() for p in live.iterdir() if p.is_file()}

    report = _patrol(live)

    alignment = report["provider_alignment"]
    assert alignment["state"] == "misaligned"
    assert alignment["family"] == "bigmodel"
    assert alignment["expected"] == "start-plan"
    assert alignment["actual"] == "individual-coding-plan"
    assert "bigmodel" in alignment["suggestion"] and "start-plan" in alignment["suggestion"]
    alert = alignment["alert"]
    assert alert["status"] == "sent" and alert["delivered"] is True
    assert len(got) == 1
    text = json.dumps(got[0], ensure_ascii=False)
    for needle in ("bigmodel", "start-plan", "individual-coding-plan", alignment["suggestion"]):
        assert needle in text, needle
    # 「期望 / 实际」已经说清的事，后面「没对上的具体键」不再重复一遍
    assert sum("individual-coding-plan" in line for line in got[0]["lines"]) == 1, got[0]["lines"]
    day = NOW.date().isoformat()
    rows = _alert_rows()
    assert [(r["event"], r["dedup_key"], r["status"]) for r in rows] == [
        ("cred_expiring", f"zcode_provider_misaligned|bigmodel|individual-coding-plan|{day}", "sent")]
    # 只报警不修文件：客户端配置一个字节都不动
    after = {p.name: p.read_bytes() for p in live.iterdir() if p.is_file()}
    assert after == before and sorted(p.name for p in live.iterdir()) == sorted([*before, "logs"])


# ------------------------------------------------------------------ ③ 同日重复巡检 → 去重
def test_same_misalignment_same_day_is_reported_once(tmp_path, monkeypatch):
    got = _wire_webhook(monkeypatch)
    live = ZCode(tmp_path).build()

    first = _patrol(live)["provider_alignment"]["alert"]
    again = _patrol(live, at=NOW + HOUR)["provider_alignment"]["alert"]

    assert first["status"] == "sent"
    assert again["status"] == "deduped" and again["delivered"] is True
    assert len(got) == 1 and len(_alert_rows()) == 1

    # 同一天换了一个错位（额度挪到 zai、而 zai 的连接方式不对）：是另一件事，要另报一次
    zai = ZCode(tmp_path)
    zai.lines = [_balance_line(NOW + 2 * HOUR, ZAI_START, 95_610_083, used=4_389_917)]
    zai.selections = {"zai": KIND_CODING, "bigmodel": KIND_START}
    shifted = _patrol(zai.build(), at=NOW + 3 * HOUR)["provider_alignment"]
    assert shifted["family"] == "zai" and shifted["alert"]["status"] == "sent"
    assert len(got) == 2 and len(_alert_rows()) == 2


def test_deduped_alert_that_never_went_out_is_still_marked_undelivered(tmp_path):
    """没配渠道时第一次是 skipped；同日第二次命中去重，但绝不能因为「去重了」就显示成已送达。"""
    live = ZCode(tmp_path).build()

    first = _patrol(live)["provider_alignment"]["alert"]
    again = _patrol(live, at=NOW + HOUR)["provider_alignment"]["alert"]

    assert first["status"] == "skipped" and first["delivered"] is False
    assert again["status"] == "deduped" and again["delivered"] is False
    assert "没发出去" in again["problem"] or "没有配置通知渠道" in again["problem"]


# ------------------------------------------------------------------ ④ 通道不可用 → 明说未送达
def test_undeliverable_alert_is_flagged_instead_of_silently_passing(tmp_path, monkeypatch):
    _capture_warn(monkeypatch)
    live = ZCode(tmp_path).build()

    report = _patrol(live)

    alert = report["provider_alignment"]["alert"]
    assert alert["delivered"] is False and alert["status"] == "skipped"
    assert "没有配置通知渠道" in alert["problem"]
    result = report["notify_result"]
    assert result["delivered"] is False and result["channel_ready"] is False
    assert result["attempted"] == 1 and result["failed"] == 1
    undelivered = [u for u in result["undelivered"] if u.get("kind") == "zcode_provider_misaligned"]
    assert len(undelivered) == 1 and undelivered[0]["family"] == "bigmodel"
    assert "没有配置通知渠道" in result["problem"]

    # 配了渠道但它发不出去（500）：同样要明说，不能当成已送达
    got = _wire_webhook(monkeypatch, status=500)
    monkeypatch.setattr(notifier, "RETRY_DELAY", 0)
    report = _patrol(ZCode(tmp_path).build(), at=NOW + HOUR)
    alert = report["provider_alignment"]["alert"]
    assert alert["status"] == "failed" and alert["delivered"] is False
    assert "发送失败" in alert["problem"]
    assert report["notify_result"]["delivered"] is False


def test_job_summary_says_when_the_alignment_alert_did_not_go_out(tmp_path, monkeypatch, tmp_path_factory):
    """定时作业那一行汇总日志同样要写出来：错位 + 未送达。"""
    from app.services import zcode_provider_check

    live = ZCode(tmp_path).build()
    monkeypatch.setattr(zcode_provider_check, "default_live_dir", lambda: live)
    warned = _capture_warn(monkeypatch)

    ts.Scheduler._credential_watch_job()

    line = "".join(m for _source, m in warned if "凭据到期前瞻" in m)
    assert "ZCode provider 错位" in line and "bigmodel" in line, warned
    assert "未送达" in line and "没有配置通知渠道" in line, warned
    audit = db.all("SELECT detail FROM audit_logs WHERE action = 'credential.watch'")
    assert audit and '"zcode_provider_misaligned"' in audit[-1]["detail"]

    # 配好渠道后：作业日志写「已送达」，不再提未送达
    _wire_webhook(monkeypatch)
    warned.clear()
    ts.Scheduler._credential_watch_job()
    line = "".join(m for _source, m in warned if "凭据到期前瞻" in m)
    assert "已送达" in line and "未送达" not in line, warned


# ------------------------------------------------------------------ ⑤ 无额度 / 未登录 → 报「无法判定」，不是「一致」
@pytest.mark.parametrize("shape", ["quota_exhausted", "not_logged_in", "no_log", "stale_log"])
def test_no_quota_or_not_logged_in_reports_unknown_not_aligned(tmp_path, monkeypatch, shape):
    zcode = ZCode(tmp_path)
    if shape == "quota_exhausted":
        zcode.lines = [_balance_line(NOW - HOUR, BIGMODEL_START, 0, used=TOTAL)]
    elif shape == "not_logged_in":
        zcode.lines = [_balance_line(NOW - HOUR, BIGMODEL_START, 0, success=False)]
    elif shape == "stale_log":
        zcode.lines = [_balance_line(NOW - 3 * DAY, BIGMODEL_START, 5)]
    else:
        zcode.lines = []
    live = zcode.build()
    got = _wire_webhook(monkeypatch)

    report = _patrol(live)

    alignment = report["provider_alignment"]
    assert alignment["state"] == "no_quota"
    assert "无法判定" in alignment["note"] and "一致" not in alignment["note"]
    assert alignment["alert"] is None                        # 判不了就不推送，只写进巡检结果
    assert got == [] and _alert_rows() == []

    from app.services import zcode_provider_check
    monkeypatch.setattr(zcode_provider_check, "default_live_dir", lambda: live)
    warned = _capture_warn(monkeypatch)
    ts.Scheduler._credential_watch_job()                    # 作业汇总里也写「无法判定」
    line = "".join(m for _source, m in warned if "凭据到期前瞻" in m)
    assert "ZCode provider" in line and "无法判定" in line, warned


def test_missing_zcode_installation_is_not_a_problem(tmp_path):
    report = _patrol(tmp_path / "not-installed" / ".zcode" / "v2")
    alignment = report["provider_alignment"]
    assert alignment["state"] == "not_installed" and alignment["alert"] is None
    assert "无法判定" not in alignment.get("note", "")          # 没装客户端不是「判不了」，不制造噪音


def test_single_account_inspection_skips_the_zcode_check(tmp_path):
    report = credential_watch.run(now=NOW, notify=False, account_id=1, zcode_live_dir=ZCode(tmp_path).build())
    assert report["provider_alignment"]["state"] == "skipped"


# ------------------------------------------------------------------ 核心判定可 import、不出子进程、只读
def test_judgement_is_importable_and_returns_three_states_without_a_subprocess(tmp_path):
    from app.services import zcode_provider_check as core

    misaligned = core.check(ZCode(tmp_path).build(), now=NOW)
    aligned = core.check(ZCode(tmp_path).aligned().build(), now=NOW)
    exhausted = ZCode(tmp_path)
    exhausted.lines = [_balance_line(NOW - HOUR, BIGMODEL_START, 0, used=TOTAL)]
    no_quota = core.check(exhausted.build(), now=NOW)
    assert (misaligned["state"], aligned["state"], no_quota["state"]) == ("misaligned", "aligned", "no_quota")
    assert misaligned["family"] == "bigmodel" and misaligned["expected"] == "start-plan"
    assert misaligned["actual"] == "individual-coding-plan" and misaligned["suggestion"]

    # 巡检和工具都直接 import 这个模块；判定逻辑只此一份，谁都不 shell 出子进程
    watch_src = Path(credential_watch.__file__).read_text(encoding="utf-8")
    core_src = Path(core.__file__).read_text(encoding="utf-8")
    tool_src = TOOL.read_text(encoding="utf-8")
    assert "zcode_provider_check" in watch_src and "subprocess" not in watch_src
    assert "zcode_provider_check" in tool_src and "subprocess" not in tool_src
    assert "def judge_quota" in core_src and "def judge_quota" not in tool_src
    spec = (Path(__file__).resolve().parents[1] / "aicontrol-backend.spec").read_text(encoding="utf-8")
    assert '"app.services.zcode_provider_check"' in spec       # 新后端模块登记进桌面端打包 spec


def test_patrol_reads_zcode_config_but_never_credentials_and_never_writes(tmp_path, monkeypatch):
    live = ZCode(tmp_path).build()
    (live / "credentials.json").write_text("{not even json", encoding="utf-8")
    before = {p.relative_to(live): p.read_bytes() for p in live.rglob("*") if p.is_file()}
    opened: list[str] = []
    real_open, real_read_text = Path.open, Path.read_text

    def spy_open(self, *args, **kwargs):
        opened.append(str(self))
        return real_open(self, *args, **kwargs)

    def spy_read_text(self, *args, **kwargs):
        opened.append(str(self))
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", spy_open)
    monkeypatch.setattr(Path, "read_text", spy_read_text)

    _patrol(live)

    touched = [p for p in opened if str(live) in p]
    assert any(p.endswith("setting.json") for p in touched), touched
    assert not any(p.endswith("credentials.json") for p in touched), touched
    assert {p.relative_to(live): p.read_bytes() for p in live.rglob("*") if p.is_file()} == before


def test_old_log_files_are_skipped_unless_their_name_has_no_date(tmp_path):
    """日志一天一个文件、会一直涨：窗口外的旧文件整个跳过，不逐行解析。"""
    from app.services import zcode_provider_check as core

    old = ZCode(tmp_path)
    old.log_files = {f"{(NOW - 10 * DAY).date().isoformat()}.log": [_balance_line(NOW - HOUR, BIGMODEL_START, 5)]}
    assert core.check(old.build(), now=NOW)["state"] == "no_quota"          # 旧文件里的行再新也不看

    undated = ZCode(tmp_path)
    undated.log_files = {"main.log": [_balance_line(NOW - HOUR, BIGMODEL_START, 5)]}
    assert core.check(undated.build(), now=NOW)["state"] == "misaligned"    # 文件名没日期的照常解析


def test_inside_tests_the_default_zcode_dir_is_never_the_real_one(tmp_path, tmp_path_factory):
    """不传目录时走默认定位；测试进程里它被 conftest 指到空的临时目录，而不是 ~/.zcode/v2。"""
    from app.services import zcode_provider_check as core

    live = core.default_live_dir()
    assert live is not None and Path(live).is_relative_to(tmp_path_factory.getbasetemp())
    assert not Path(live).exists()
    report = credential_watch.run(now=NOW, notify=True)      # 不传 zcode_live_dir
    assert report["provider_alignment"]["state"] == "not_installed"
    assert report["provider_alignment"]["alert"] is None
