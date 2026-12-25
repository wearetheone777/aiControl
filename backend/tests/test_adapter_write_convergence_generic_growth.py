"""Generic 适配器与 WorkBuddy 成长中心写请求口径回归（2026-12-25）。"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx  # noqa: E402

from helpers import Fake, jwt  # noqa: E402

from app.adapters import base  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402
from app.adapters.generic import GenericAdapter  # noqa: E402

NOW = int(time.time())

BASE = "https://10.0.0.8"
TEMPLATE = {
    "base_url": BASE,
    "headers": {"Authorization": "Bearer {token}"},
    "steps": {
        "probe": {"method": "GET", "path": "/api/user", "points": "data.quota",
                  "session": [{"path": "code", "eq": 401}]},
        "checkin": {"method": "POST", "path": "/api/sign_in", "body": {"day": "{today}"},
                    "success": [{"path": "code", "eq": 0}],
                    "already": [{"path": "msg", "contains": "已签"}],
                    "session": [{"path": "code", "eq": 401}],
                    "gained": "data.award"},
        "balance": {"method": "GET", "path": "/api/user", "points": "data.quota"},
    },
}

G = "/v2/activity/growth"
TASKS = ("GET", G + "/tasks")
LEVEL_TASKS = ("GET", "/activity/growth/tasks")
TRAVEL_STATUS = ("GET", G + "/buddy/travel/status")
TRAVEL_CLAIM = ("POST", G + "/buddy/travel/claim")
LEVEL_404 = (404, {"msg": "not found"})
DONE_CHAT = {"task_code": "daily_chat", "title": "每日对话", "accept_status": "completed",
             "reward_credit": 100, "reward_energy": 8}


def ok(data):
    return (200, {"code": 0, "data": data})


# ---------------------------------------------------------------- Generic 适配器

def _generic(fake):
    return GenericAdapter(credential=json.dumps({"token": "tk-1"}), transport=fake, template=TEMPLATE,
                          platform_key="newapi", platform_name="自建网关")


def test_generic_checkin_timeout_is_result_unknown_not_success():
    fake = Fake({("POST", "/api/sign_in"): [(0, httpx.ReadTimeout("read timed out"))]})
    res = _generic(fake).checkin()
    assert res.result not in ("ok", "already")
    assert (res.result, res.code) == ("failed", base.WRITE_UNKNOWN_CODE)
    assert res.detail.get("write_result") == "unknown" and res.detail.get("confirm_required") is True
    assert res.writes == 1 and "结果未知" in res.message and "平台确认" in res.message
    assert base.retryable(res.result, res.code) is False
    assert fake.paths().count("/api/sign_in") == 1


def test_generic_checkin_500_keeps_locked_failed_500_but_marks_unknown():
    fake = Fake({("POST", "/api/sign_in"): [(500, {"msg": "内部错误"})]})
    res = _generic(fake).checkin()
    assert (res.result, res.code) == ("failed", "500")       # 既有测试锁定
    assert res.detail.get("write_result") == "unknown" and res.detail.get("confirm_required") is True
    assert "内部错误" in res.message and "结果未知" in res.message and "平台确认" in res.message
    assert fake.paths().count("/api/sign_in") == 1


def test_generic_probe_network_still_cooldown():
    fake = Fake({("GET", "/api/user"): [(0, httpx.ReadTimeout("read timed out"))]})
    res = _generic(fake).probe()
    assert res.result == "cooldown" and res.retry_after
    assert "网络不可达" in res.message


# ---------------------------------------------------------------- WorkBuddy 成长中心

def _wb(fake, **cred):
    creds = {"accessToken": jwt(exp=NOW + 10 * 86400), "refreshToken": "r1", "uid": "u1",
             "domain": "codebuddy.cn", **cred}
    return get_adapter("workbuddy", credential=json.dumps(creds), transport=fake)


def test_workbuddy_travel_claim_500_keeps_cooldown_but_is_not_claimed():
    fake = Fake({TRAVEL_STATUS: [ok({"state": "arrived", "record_id": 7})],
                 TRAVEL_CLAIM: [(500, {"msg": "busy"})]})
    res = _wb(fake).growth({"travel": "auto"})["travel"]
    assert res.result == "cooldown" and res.code == "500"     # 既有测试锁定
    assert res.detail.get("write_result") == "unknown" and res.detail.get("confirm_required") is True
    assert "领旅行礼物失败" in res.message and "结果未知" in res.message and "平台确认" in res.message
    assert TRAVEL_CLAIM[1] in fake.paths()
    assert not any(p.endswith("/buddy/travel/depart") for p in fake.paths())
    # UI 口径：cooldown 不会显示成「已签 / 已完成 / 已领」
    from app.services import result_state
    info = result_state.describe(res.result, res.code, res.retry_after)
    assert info["state"] == "limited" and "已领" not in info["text"] and info["text"] != "已完成"


def test_workbuddy_growth_write_401_syncs_without_resending(tmp_path, monkeypatch):
    from app.adapters import local
    path = tmp_path / "workbuddy-desktop.info"
    path.write_text("{}", encoding="utf-8")
    fresh_token = jwt(exp=NOW + 11 * 86400)
    fresh = {"accessToken": fresh_token, "refreshToken": "r2", "uid": "u1", "edition": "cn",
             "domain": "www.workbuddy.cn", "expiresAt": int((NOW + 11 * 86400) * 1000)}
    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [path])
    monkeypatch.setattr(local, "read_workbuddy", lambda p, secret=None: dict(fresh))
    fake = Fake({TASKS: [ok({"tasks": [DONE_CHAT]})],
                 ("POST", G + "/tasks/daily_chat/claim"): [(401, {"code": 401})]})
    adapter = _wb(fake, authFile=str(path), expiresAt=int((NOW + 10 * 86400) * 1000))
    res = adapter.growth({"tasks": "auto"})["tasks"]
    assert (res.result, res.code) == ("cooldown", "auth_refreshed")
    assert res.retry_after and res.retry_after > 0 and res.writes == 1
    assert "未自动重发" in res.message
    assert fake.paths().count(G + "/tasks/daily_chat/claim") == 1
    assert not res.detail.get("credential_update")


def test_workbuddy_growth_write_timeout_is_result_unknown():
    fake = Fake({TASKS: [ok({"tasks": [DONE_CHAT]})],
                 ("POST", G + "/tasks/daily_chat/claim"): [(0, httpx.ReadTimeout("read timed out"))]})
    res = _wb(fake).growth({"tasks": "auto"})["tasks"]
    assert (res.result, res.code) == ("failed", base.WRITE_UNKNOWN_CODE)
    assert res.detail.get("write_result") == "unknown" and res.detail.get("confirm_required") is True
    assert res.writes == 1 and "结果未知" in res.message
    assert base.retryable(res.result, res.code) is False
    assert fake.paths().count(G + "/tasks/daily_chat/claim") == 1
