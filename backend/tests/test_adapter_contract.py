"""适配器/API 契约健壮性回归（2026-12-25）：本地回放，不打真实接口。"""
import pytest

from app.adapters.http import Reply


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
