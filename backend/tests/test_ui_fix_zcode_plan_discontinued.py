"""界面六处问题之四：ZCode 卡片仍无条件建议把 zai 家族切到 start-plan，而该套餐已被官方停用。

上一批：卡片写「下一步：在客户端把 zai 家族的连接方式改成 start-plan」，对已停用的套餐毫无提示，
照着做只会白折腾。这里钉住：目标套餐在客户端自己的供应商清单里已经不存在 / 被关掉时，
判定要给出「不可用」的证据（不读 credentials.json、不联网、不写文件），建议也要改成「先去客户端确认」
而不是「改成它」。读不到清单时一律算「无法判定」，绝不能当成可用。
"""
import json
from datetime import datetime, timedelta
from pathlib import Path

from app.services import zcode_provider_check as zpc

NOW = datetime(2026, 12, 28, 4, 30)
TOTAL = 100_000_000
START = "account:zai-start-plan"


def _balance_line(at, provider_id, remaining, *, used=0):
    balances = [{"entitlement_id": "ent-x", "show_name": "GLM-5.4", "total_units": TOTAL, "used_units": used,
                 "remaining_units": remaining, "available_units": remaining, "reserved_units": 0}]
    obj = {"balanceCount": 1, "balances": balances, "code": 0, "msg": "ok",
           "payload": {"code": 0, "logid": "x", "msg": "ok",
                       "data": {"plans": [{"plan_id": "zcode-v3-start-plan-x", "status": "active"}]}},
           "planCount": 1, "providerId": provider_id, "success": True,
           "url": "https://zcode.z.ai/api/v1/zcode-plan/billing/balance?app_version=4.2.1"}
    stamp = at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    return (f"[{stamp}] [info] [pid:1] [main] [host-log] (local-1) [host] [{stamp}] [pid:2] "
            f"[usage-stats] billing/balance 请求完成 {json.dumps(obj, ensure_ascii=False)}")


def _live(tmp_path, providers, *, write_config=True):
    """一份假的 ZCode 数据目录：日志说 zai 的 start-plan 有额度，本地连接方式却还是个人编程套餐。"""
    v2 = tmp_path / ".zcode" / "v2"
    (v2 / "logs").mkdir(parents=True, exist_ok=True)
    (v2 / "setting.json").write_text(json.dumps({
        "providerFamilyDomain": "zai", "providerFamilyDomainUpdatedAt": 1_797_000_000_000,
        "providerFamilyDomainMigrated": True,
        "providerFamilyConnectionSelections": {"zai": {"kind": "individual-coding-plan"}},
        "modelProviderFamilySelectedKeys": {"zai": "coding-plan:builtin:zai-start-plan"},
    }, ensure_ascii=False), encoding="utf-8")
    (v2 / "provider_config.json").write_text(json.dumps(
        {"schemaVersion": 1, "config": {"defaultModelSelection": {"providerId": START, "modelId": "GLM-5.4"},
                                        "providerOrder": []}}), encoding="utf-8")
    if write_config:
        (v2 / "config.json").write_text(json.dumps({"provider": providers}, ensure_ascii=False), encoding="utf-8")
    (v2 / "logs" / f"{NOW.date().isoformat()}.log").write_text(
        _balance_line(NOW - timedelta(hours=1), START, 66_330_399, used=33_669_601) + "\n", encoding="utf-8")
    return v2


def test_disabled_target_plan_is_reported_as_unavailable_and_the_advice_changes(tmp_path):
    live = _live(tmp_path, {"builtin:zai": {"enabled": True}, "builtin:zai-start-plan": {"enabled": False}})
    res = zpc.check(live, now=NOW)
    assert res["state"] == "misaligned"
    assert res["expected_available"] is False
    assert res["expected_available_state"] == "disabled"
    assert "客户端里已经没有" in res["suggestion"], res["suggestion"]
    assert "再把它选为连接方式" not in res["suggestion"], "套餐已不可用时不能再无条件建议切过去"
    assert "zai" in res["suggestion"] and "start-plan" in res["suggestion"]


def test_provider_key_missing_from_the_client_list_counts_as_unavailable(tmp_path):
    live = _live(tmp_path, {"builtin:zai": {"enabled": True}})
    res = zpc.check(live, now=NOW)
    assert res["expected_available"] is False and res["expected_available_state"] == "missing"


def test_available_target_plan_keeps_a_guarded_advice(tmp_path):
    live = _live(tmp_path, {"builtin:zai": {"enabled": True}, "builtin:zai-start-plan": {"enabled": True}})
    res = zpc.check(live, now=NOW)
    assert res["expected_available"] is True and res["expected_available_state"] == "enabled"
    assert "仍可用" in res["suggestion"] and "start-plan" in res["suggestion"]


def test_without_a_client_provider_list_the_verdict_stays_unknown(tmp_path):
    live = _live(tmp_path, {}, write_config=False)
    res = zpc.check(live, now=NOW)
    assert res["expected_available"] is None and res["expected_available_state"] == "unknown"
    assert "仍可用" in res["suggestion"], "判不出来时按「先去客户端确认」处理，不能断言它没了"
