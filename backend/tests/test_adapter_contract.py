"""适配器/API 契约健壮性回归（2026-12-25）：本地回放，不打真实接口。"""
import pytest

from app.adapters.http import Reply


@pytest.mark.parametrize("body", [{"code": 0}, {"code": 0.0}, {"code": "0"}, {"code": "00"}, {}])
def test_reply_business_ok_accepts_zero_code_shapes(body):
    assert Reply(200, body).business_ok() is True


@pytest.mark.parametrize("body", [{"code": "1"}, {"code": 1}, {"code": True}, {"code": "0001"}])
def test_reply_business_ok_rejects_nonzero_code_shapes(body):
    assert Reply(200, body).business_ok() is False
