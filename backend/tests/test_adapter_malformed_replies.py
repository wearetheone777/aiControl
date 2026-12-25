"""适配器对畸形上游响应的容错回归：非 JSON / HTML / 质询页 / 空响应体。

覆盖 generic 适配器 _step 的浏览器兜底判定路径（此前只在 test_browser 里单测了
detect_browser_reason，没走适配器集成），以及 http.Reply 对非 dict 体、业务码、
错误文案的统一语义。全部用 helpers.Fake 本地回放，不联网。
"""
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-adapter")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from helpers import Fake  # noqa: E402
from app.adapters import generic  # noqa: E402
from app.adapters.generic import GenericAdapter  # noqa: E402
from app.adapters.http import Reply  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _adapter(steps, routes):
    tpl = {"base_url": "https://example.test", "steps": steps}
    ad = GenericAdapter(credential="{}", template=tpl, transport=Fake(routes))
    ad.prepare()
    return ad


CHECKIN = {"method": "POST", "path": "/sign", "success": [{"path": "message", "eq": "ok"}]}
BALANCE = {"method": "GET", "path": "/me", "points": "data.quota"}


# ---------------------------------------------------------------- generic 适配器：浏览器兜底判定

def test_generic_checkin_html_reply_is_failed_and_flags_browser_fallback():
    """接口返回 HTML（非 JSON）：判为失败并标 needs_browser，不当成签到成功。"""
    ad = _adapter({"checkin": CHECKIN}, {("POST", "/sign"): [(200, "<html><body>请登录</body></html>")]})
    res = ad.checkin()
    assert res.result == "failed"
    assert res.code == "html_response"
    assert res.needs_browser is True
    assert "HTML" in res.message


def test_generic_checkin_challenge_page_is_failed_with_challenge_code():
    """Cloudflare / Turnstile 质询页：判为 challenge，提示改走浏览器。"""
    ad = _adapter({"checkin": CHECKIN},
                  {("POST", "/sign"): [(200, "<html>cdn-cgi/challenge-platform/x</html>")]})
    res = ad.checkin()
    assert res.result == "failed"
    assert res.code == "challenge"
    assert res.needs_browser is True


def test_generic_balance_html_reply_is_failed_not_ok():
    """余额接口返回 HTML：余额查询失败，不把 HTML 当 0 余额。"""
    ad = _adapter({"balance": BALANCE}, {("GET", "/me"): [(200, "<html>login</html>")]})
    res = ad.balance()
    assert res.result == "failed"
    assert res.code == "html_response"
    assert res.needs_browser is True


def test_generic_checkin_plain_text_without_success_marker_is_failed():
    """非 JSON 也非 HTML 的纯文本：没有等到成功标志，如实报失败，不伪造成功。"""
    ad = _adapter({"checkin": CHECKIN}, {("POST", "/sign"): [(200, "all good")]})
    res = ad.checkin()
    assert res.result == "failed"
    assert res.needs_browser is False
    assert "没有等到的成功标志" in res.message


def test_generic_checkin_empty_json_dict_without_success_marker_is_failed():
    """空 dict 响应（缺成功标志）：判失败，不把空响应当成签到成功。"""
    ad = _adapter({"checkin": CHECKIN}, {("POST", "/sign"): [(200, {})]})
    res = ad.checkin()
    assert res.result == "failed"
    assert "没有等到的成功标志" in res.message


# ---------------------------------------------------------------- http.Reply 统一语义

def test_reply_non_dict_body_yields_empty_dict_and_none_business_code():
    """非 dict 体（解析失败 / 纯文本）：dict 回落为 {}，业务码为 None。"""
    reply = Reply(200, None, "plain text")
    assert reply.dict == {}
    assert reply.business_code() is None
    assert reply.ok is True


def test_reply_business_ok_requires_http_2xx_and_zero_or_absent_code():
    """business_ok：HTTP 2xx 且业务码为 0 或缺省才算成功；非 2xx 或非 0 码都不算。"""
    assert Reply(200, {"code": 0}).business_ok() is True
    assert Reply(200, {"code": None}).business_ok() is True
    assert Reply(200, {}).business_ok() is True
    assert Reply(200, {"code": 1}).business_ok() is False
    assert Reply(500, {"code": 0}).business_ok() is False
    assert Reply(401, {}).business_ok() is False


def test_reply_error_prefers_msg_message_then_text_then_http_status():
    """error()：优先业务 msg / message，其次响应文本，最后回退 HTTP 状态。"""
    assert Reply(500, {"msg": "boom"}, "").error() == "boom"
    assert Reply(500, {"message": "oops"}, "").error() == "oops"
    assert Reply(500, {}, "raw text here").error() == "raw text here"
    assert Reply(500, {}, "").error() == "HTTP 500"


def test_reply_dig_walks_envelope_for_non_dict_body_returns_default():
    """非 dict 体上 dig 取值：直接回默认值，不抛异常。"""
    reply = Reply(200, None, "text")
    assert reply.dig("code", "fallback") == "fallback"
    assert reply.dig("data", {}) == {}
