"""凭据到期预警提前量可配（cred_expiry_lead_hours / cred_expiry_lead_overrides）。

本批五条：
① 默认值不改变现有行为（回归：未配置时仍是 72 小时）；
② 平台覆盖生效且优先于全局默认；
③ 越界 / 非整数 / 非法的平台名被拒并给人话提示；
④ 三处（状态机 / 告警 / 周报·日报·doctor）用同一阈值，边界样本结论一致；
⑤ 改配置后无需重启即生效。

口径唯一落点：app/services/cred_lead_hours.py（平台覆盖 > 全局默认 > 环境变量 > 内置 72 小时）。
"""
import json
import os
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import db, security
from app.db import init_db, reset_data
from app.services import cred_alert_center, cred_lead_hours, credential_watch

NOW = datetime(2026, 12, 29, 12, 0, 0)
ENV_KEY = "AICTRL_CRED_EXPIRY_THRESHOLD_HOURS"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    # 环境变量是改造前的唯一入口，必须清掉才测得到「默认值」这条
    monkeypatch.delenv(ENV_KEY, raising=False)
    init_db()
    reset_data()
    yield
    reset_data()


def add(alias: str, platform: str, hours_left: float) -> int:
    """一个不可自动续期、令牌自带到期时刻的账号（走 threshold 判定的主路径）。"""
    cred = {"token": "opaque-token", "expiresAt": int((NOW + timedelta(hours=hours_left)).timestamp())}
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": "active", "created_at": db.now(),
        "credential_ref": security.encrypt(json.dumps(cred, ensure_ascii=False)),
        "credential_issued_at": (NOW - timedelta(hours=2)).isoformat(),
    })


def by_id(report):
    return {item["account_id"]: item for item in report["items"]}


def configure(**patch):
    from app.services import settings
    return settings.update(patch)


# ---------------------------------------------------------------- ① 默认不改现有行为
def test_default_value_keeps_existing_behaviour():
    """没配过任何东西 → 仍是 72 小时，40 小时内临期、100 小时外正常（改造前就是这个口径）。"""
    inside = add("72 小时内", "doubao", 40)
    outside = add("100 小时后", "doubao", 100)

    rep = credential_watch.inspect_credentials(now=NOW)
    items = by_id(rep)

    assert rep["threshold_hours"] == pytest.approx(72.0)
    assert items[inside]["lead_hours"] == pytest.approx(72.0)
    assert items[inside]["lead_hours_source"] == "default"
    assert items[inside]["state"] == "expiring_soon"
    assert items[outside]["state"] == "ok"
    assert cred_lead_hours.global_hours() == pytest.approx(72.0)


def test_env_variable_still_honoured_and_settings_win(monkeypatch):
    """改造前唯一的入口（环境变量）仍然有效：没配设置时按它；一旦在面板里配了全局值就以设置为准。"""
    monkeypatch.setenv(ENV_KEY, "36")
    assert cred_lead_hours.global_hours() == pytest.approx(36.0)
    assert cred_lead_hours.resolve("loomy") == (pytest.approx(36.0), "env")

    configure(cred_expiry_lead_hours=24)
    assert cred_lead_hours.resolve("loomy") == (pytest.approx(24.0), "global_setting")


# ---------------------------------------------------------------- ② 平台覆盖 > 全局默认
def test_platform_override_wins_over_global_default():
    loomy = add("Loomy 要人工收码", "loomy", 100)     # 100h：全局 24 判正常、loomy 覆盖 168 判临期
    qwen = add("千问办公客户端没开", "qwenwork", 40)   # 40h：全局 24 判正常、覆盖 48 判临期
    steady = add("长期稳定的号", "doubao", 40)         # 40h：走全局 24 → 正常

    configure(cred_expiry_lead_hours=24,
              cred_expiry_lead_overrides={"loomy": 168, "qwenwork": 48})
    items = by_id(credential_watch.inspect_credentials(now=NOW))

    assert items[loomy]["state"] == "expiring_soon"
    assert items[loomy]["lead_hours"] == pytest.approx(168.0)
    assert items[loomy]["lead_hours_source"] == "platform_override"
    assert items[qwen]["state"] == "expiring_soon"
    assert items[qwen]["lead_hours"] == pytest.approx(48.0)
    # 没配覆盖的平台走全局默认，不被别人的覆盖带跑
    assert items[steady]["state"] == "ok"
    assert items[steady]["lead_hours"] == pytest.approx(24.0)
    assert items[steady]["lead_hours_source"] == "global_setting"

    # 面板设置页要能看到「当前生效值 + 哪个平台被覆盖」
    from app.services import settings
    pub = settings.public()
    assert pub["cred_expiry_lead_hours"] == 24
    assert pub["cred_expiry_lead_overrides"] == {"loomy": 168, "qwenwork": 48}
    covered = {row["platform"]: row["hours"] for row in pub["cred_expiry_lead_effective"]["overrides"]}
    assert covered == {"loomy": 168.0, "qwenwork": 48.0}


# ---------------------------------------------------------------- ③ 越界 / 非法被拒
@pytest.mark.parametrize("bad", [0, 721, 1.5, "48", True, None])
def test_out_of_range_or_non_integer_default_rejected(bad):
    """越界、非整数、类型不对都要拒，并且提示里点名是哪个设置项、范围多少。"""
    with pytest.raises(ValueError) as err:
        configure(cred_expiry_lead_hours=bad)
    message = str(err.value)
    assert "cred_expiry_lead_hours" in message
    assert "1" in message and "720" in message


@pytest.mark.parametrize("bad", [
    {"loomy": 0}, {"loomy": 721}, {"loomy": 1.5}, {"loomy": "168"},
    {"Loomy X": 24}, {"": 24}, ["loomy", 24],
])
def test_bad_override_rejected(bad):
    with pytest.raises(ValueError) as err:
        configure(cred_expiry_lead_overrides=bad)
    assert "cred_expiry_lead_overrides" in str(err.value)


def test_valid_bounds_accepted():
    """1 / 720 是合法边界，不能误拒。"""
    configure(cred_expiry_lead_hours=1)
    assert cred_lead_hours.global_hours() == pytest.approx(1.0)
    configure(cred_expiry_lead_hours=720, cred_expiry_lead_overrides={"loomy": 720})
    assert cred_lead_hours.resolve("loomy")[0] == pytest.approx(720.0)


# ---------------------------------------------------------------- ④ 三处同一阈值
def test_state_alert_and_reports_share_one_threshold():
    """边界样本：loomy 覆盖 168 小时、剩 100 小时 —— 状态机 / 告警 / 日报 / 周报 / doctor 结论必须一致。"""
    from app.services import credential_weekly, daily_digest, doctor_report

    boundary = add("Loomy 边界号", "loomy", 100)
    healthy = add("远离阈值的号", "loomy", 400)
    configure(cred_expiry_lead_hours=24, cred_expiry_lead_overrides={"loomy": 168})

    # ① 状态机
    items = by_id(credential_watch.inspect_credentials(now=NOW))
    assert items[boundary]["state"] == "expiring_soon"
    assert items[healthy]["state"] == "ok"

    # ② 告警中心（去重键 / 去重逻辑不动，只看判出来的 kind）
    alerts = {(int(entry["account_id"]), entry["kind"]) for entry in cred_alert_center.collect(now=NOW)}
    assert (boundary, cred_alert_center.EXPIRING_SOON) in alerts
    assert not any(aid == healthy for aid, _kind in alerts)

    # ③ 日报 / 周报 / doctor
    day = daily_digest.collect(NOW)
    assert day["counts"]["credential"] == 1
    assert "临期 1" in day["sections"]["credential"]["detail"]

    weekly = credential_weekly.collect(NOW)
    assert weekly["snapshot"]["expiring_soon"] == 1

    block = doctor_report._credential_block(7, NOW)
    text = " ".join(block["lines"] + [block["summary"]])
    assert "按 24 小时阈值判定" in text          # 全局默认值照实写出来
    assert "平台覆盖" in text and "168 小时" in text  # 哪个平台被覆盖到多少，也要看得见


# ---------------------------------------------------------------- ⑤ 改配置立即生效
def test_config_change_takes_effect_without_restart():
    """同一进程里改设置，下一次判定立刻按新值走（判定时现读设置，没有进程内缓存）。"""
    account = add("先判正常", "loomy", 100)

    configure(cred_expiry_lead_hours=24)
    assert by_id(credential_watch.inspect_credentials(now=NOW))[account]["state"] == "ok"

    configure(cred_expiry_lead_overrides={"loomy": 168})
    assert by_id(credential_watch.inspect_credentials(now=NOW))[account]["state"] == "expiring_soon"

    # 去掉覆盖后立即回落到全局默认，不留残值
    configure(cred_expiry_lead_overrides={})
    assert by_id(credential_watch.inspect_credentials(now=NOW))[account]["state"] == "ok"

# ---------------------------------------------------------------- ③ 再用面板接口验一遍（含提示与生效值）
@pytest.fixture()
def client():
    from starlette.testclient import TestClient
    from app.main import app

    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def test_api_rejects_bad_values_and_exposes_effective_config(client):
    """PUT /api/notify/config 是面板保存设置的那个入口：坏值 422 + 点名，好值回显当前生效值。"""
    bad = client.put("/api/notify/config", json={"cred_expiry_lead_hours": 0})
    assert bad.status_code == 422 and "cred_expiry_lead_hours" in bad.text
    assert client.put("/api/notify/config", json={"cred_expiry_lead_hours": 1.5}).status_code == 422
    assert client.put("/api/notify/config",
                      json={"cred_expiry_lead_overrides": {"loomy": 9999}}).status_code == 422

    ok = client.put("/api/notify/config",
                    json={"cred_expiry_lead_hours": 48, "cred_expiry_lead_overrides": {"loomy": 168}})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["cred_expiry_lead_hours"] == 48
    assert body["cred_expiry_lead_overrides"] == {"loomy": 168}
    assert body["cred_expiry_lead_effective"]["default_hours"] == 48.0
    # 其他平台仍按全局 48 判
    assert cred_lead_hours.resolve("qwenwork") == (48.0, "global_setting")
    assert cred_lead_hours.resolve("loomy") == (168.0, "platform_override")

