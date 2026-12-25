"""适配器/API 契约健壮性回归（2026-12-25）：本地回放，不打真实接口。"""
import os

# 必须在导入 app 之前把数据目录指向测试目录：本文件先导入 app.adapters.http，它会连带导入
# app.config 并在导入期固定 DB_PATH；晚于导入再设会绑定到 backend/data/aicontrol.db（真实库）。
os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from app.adapters.http import Reply  # noqa: E402


@pytest.mark.parametrize("body", [{"code": 0}, {"code": 0.0}, {"code": "0"}, {"code": "00"}, {}])
def test_reply_business_ok_accepts_zero_code_shapes(body):
    assert Reply(200, body).business_ok() is True


@pytest.mark.parametrize("body", [{"code": "1"}, {"code": 1}, {"code": True}, {"code": "0001"}])
def test_reply_business_ok_rejects_nonzero_code_shapes(body):
    assert Reply(200, body).business_ok() is False


import json

from app.adapters.factory import get_adapter
from helpers import Fake


def _loomy(fake):
    cred = json.dumps({"token": "t1"})
    return get_adapter("loomy", credential=cred, transport=fake)


def test_loomy_summary_accepts_code_envelope_without_success():
    # 平台返回 {"code":"0","data":{...}}（不带 success）：应与 _invites_call 同口径判成功
    summary = {"code": "0", "data": {"permanent": 100, "daily": 5000,
                                      "dailyCheckIn": {"status": "available", "amount": 5000}}}
    fake = Fake({("GET", "/api/workspace/auth/points-summary"): [(200, summary)]})
    adapter = _loomy(fake)
    adapter.prepare()          # 与 _guard 同路径：先整理凭据再调接口
    info, error = adapter._summary()
    assert error is None and info is not None
    assert info["remaining"] == 5100



from app.adapters.generic import GenericAdapter


def test_generic_step_returns_failed_when_check_url_rejects():
    template = {"base_url": "https://127.0.0.1/api", "steps": {"probe": {"method": "GET", "path": "/u"}}}
    adapter = GenericAdapter(credential=json.dumps({"token": "t"}), template=template)
    # check_url 在请求期拦截回环地址 → 应翻成失败结果，而不是抛 TemplateError（500）
    res = adapter.probe()
    assert res.result == "failed" and res.code == "template_url"


from app.db import init_db  # noqa: E402
from app.api.checkins import run_checkins_stream  # noqa: E402
from app.web import ApiError  # noqa: E402


def _stream_call(body):
    class _Req:
        method = "POST"
        query_params = {}
        path_params = {}
        url = type("U", (), {"path": "/"})()
        state = {}
    try:
        run_checkins_stream(_Req(), body)
    except ApiError as e:
        return e.status
    return None


def test_checkin_stream_rejects_bool_and_float_ids():
    init_db()
    assert _stream_call({"ids": [True]}) == 422
    assert _stream_call({"ids": [1.5]}) == 422


def test_checkin_stream_accepts_int_ids():
    init_db()
    # 合法整数 ids 不因校验被拒（账号不存在走 missing 分支，不抛 422）
    assert _stream_call({"ids": [1, 2]}) is None


from app.adapters.badazi import DumateAdapter


@pytest.mark.parametrize("body,expected", [
    ({"code": "0"}, True), ({"code": 0}, True), ({"success": True}, True),
    ({"success": False}, False), ({"code": "1"}, False), ({"code": 1}, False),
])
def test_badazi_succeeded_uses_business_ok_zero_code_rule(body, expected):
    assert DumateAdapter._succeeded(Reply(200, body)) is expected
