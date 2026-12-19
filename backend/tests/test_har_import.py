"""F08 从 HAR 归纳自定义平台模板：挑请求、认凭据并换成占位符、猜余额字段与成功条件；草稿里不带 HAR 里的凭据。

HAR 是手写的合成样本（形状照浏览器「网络」面板导出的那种），不联网。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app.adapters import generic
from app.db import init_db, reset_data
from app.main import app
from app.services import har_import

TOKEN = "sk-secretTokenAbc1234567890"
OLD_TOKEN = "sk-previousToken0987654321"
SESSION = "s3ss10nV4lueLongEnough"
QTOKEN = "queryTokenValue9876"
OPAQUE = "X9f2Qm7Lw3Rt8Yz1Kd4Vb6Nc0Hj5Gh2S"          # 认不出名字、但一眼就是密钥的请求头的值
HOST = "newapi.example.com"


def entry(method, url, status=200, resp=None, headers=None, body=None, mime="application/json"):
    """一条 HAR 记录：请求头、JSON 请求体、JSON 响应。"""
    return {
        "request": {"method": method, "url": url,
                    "headers": [{"name": name, "value": value} for name, value in (headers or [])],
                    "postData": {"mimeType": mime, "text": json.dumps(body)} if body is not None else {}},
        "response": {"status": status, "content": {"mimeType": mime, "text": json.dumps(resp, ensure_ascii=False)
                                                    if resp is not None else ""}},
    }


AUTH = [("Authorization", f"Bearer {TOKEN}"), ("Cookie", f"session={SESSION}; theme=dark"),
        ("Accept", "application/json"), ("User-Agent", "Mozilla/5.0 (Windows NT 10.0) Chrome/120"),
        ("sec-ch-ua", '"Chromium";v="120"'), ("Host", HOST), ("X-Custom-Thing", OPAQUE)]
USER = {"success": True, "data": {"username": "u", "quota": 12345, "used": 5}}
SIGN = {"success": True, "message": "签到成功", "data": {"quota_awarded": 500}}


def sample_har():
    return {"log": {"version": "1.2", "creator": {"name": "Chrome"}, "entries": [
        entry("GET", "https://cdn.other-cdn.example.com/app.js", headers=AUTH),               # 别的主机
        entry("GET", f"https://{HOST}/signin", headers=AUTH, mime="text/html"),                   # 登录页：HTML，不算接口
        entry("GET", f"http://{HOST}/api/user/self", resp=USER, headers=AUTH),                 # 不是 https
        entry("GET", f"https://{HOST}/api/user/self?access_token={QTOKEN}&utm_source=x", resp=USER, headers=AUTH),
        entry("GET", f"https://{HOST}/api/status", resp={"success": True, "data": {"version": "v1"}}, headers=AUTH),
        entry("POST", f"https://{HOST}/api/user/sign_in", resp=SIGN, headers=AUTH,
              body={"day": "2026-12-19", "ts": 1766092800, "count": 1}),
    ]}}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(generic, "host_allowed", lambda host: True)      # 不做 DNS 解析
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def dump(draft):
    return json.dumps(draft, ensure_ascii=False)


def test_draft_picks_the_requests_and_masks_credentials():
    d = har_import.draft(sample_har())
    assert (d["key"], d["name"]) == ("newapi", HOST)
    # 凭据字段：令牌、整串 Cookie、查询串里的 access_token；都是密钥
    assert [f["key"] for f in d["fields"]] == ["token", "cookie", "access_token"]
    assert all(f["secret"] and f["required"] for f in d["fields"])
    t = d["template"]
    assert t["base_url"] == f"https://{HOST}"
    # 认出来的凭据换成占位符；无害的请求头照带；Host / sec-* 由客户端自己管，不带
    assert t["headers"] == {"Authorization": "Bearer {token}", "Cookie": "{cookie}", "Accept": "application/json",
                            "User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/120"}
    # 三个步骤：登录态检查和余额是同一个接口，余额字段从响应里认出来；签到带成功条件和到账字段
    user = {"method": "GET", "path": "/api/user/self?access_token={access_token}", "points": "data.quota"}
    assert t["steps"]["probe"] == user and t["steps"]["balance"] == user
    assert t["steps"]["checkin"] == {
        "method": "POST", "path": "/api/user/sign_in",
        "body": {"day": "{date}", "ts": "{unix}", "count": 1},            # 当天的日期 / 时间戳换成内置占位符
        "success": [{"path": "success", "truthy": True}], "gained": "data.quota_awarded"}
    # 要人核对的地方说清楚了：没认出来的请求头、要手工补的登录失效判定
    joined = "\n".join(d["notes"])
    assert "X-Custom-Thing" in joined and "session" in joined and "没找到像签到接口" not in joined


def test_no_credential_value_leaks_into_the_draft(client):
    """草稿会原样显示在面板上并可能被保存：HAR 里的凭据值一个都不能出现（包括认不出名字的那个请求头）。"""
    text = client.post("/api/platforms/har-import", json={"har": sample_har()}).text
    d = json.loads(text)
    for secret in (TOKEN, SESSION, QTOKEN, OPAQUE):
        assert secret not in text, secret
    # 存进库里的模板也只是占位符
    assert client.post("/api/platforms", json=d).status_code == 200
    stored = client.get(f"/api/platforms/{d['key']}").json()["template"]
    assert dump(stored) == dump(d["template"]) and TOKEN not in dump(stored)


def test_draft_is_a_valid_template(client):
    """草稿拿过来就能过保存时的校验：不用先改格式。"""
    assert generic.validate_template(har_import.draft(sample_har())["template"]) == []


def test_rotated_token_keeps_one_field_and_masks_both_values():
    har = sample_har()
    first = json.loads(json.dumps(har["log"]["entries"][3]))                  # 用户信息那条用的是旧令牌
    first["request"]["headers"][0]["value"] = f"Bearer {OLD_TOKEN}"
    har["log"]["entries"].insert(3, first)
    d = har_import.draft(har)
    assert [f["key"] for f in d["fields"]].count("token") == 1
    assert OLD_TOKEN not in dump(d) and TOKEN not in dump(d)
    assert d["template"]["headers"]["Authorization"] == "Bearer {token}"
    assert any("2 个不同的值" in note for note in d["notes"])


def test_har_without_a_checkin_request_only_gives_query_steps():
    har = sample_har()
    har["log"]["entries"] = har["log"]["entries"][:4]
    d = har_import.draft(har)
    assert set(d["template"]["steps"]) == {"probe", "balance"}
    assert any("没找到像签到接口" in note for note in d["notes"])


def test_login_page_and_tracking_params_are_not_mistaken_for_the_api():
    """地址里带 sign 的 HTML 页面不是签到接口；utm_* 这种统计参数不进模板。"""
    har = {"log": {"entries": [
        entry("GET", f"https://{HOST}/api/sign_in?utm_medium=x&_abc=1", resp=USER,
              headers=[("Authorization", f"Bearer {TOKEN}")]),
    ]}}
    d = har_import.draft(har)
    # GET + 地址带 sign_in + 返回 JSON：没有别的写入请求时它就是最像签到的那个
    assert d["template"]["steps"]["checkin"]["path"] == "/api/sign_in"
    assert "utm_" not in dump(d["template"])


def test_nonstandard_port_and_referer_credentials_are_preserved_safely():
    referer_secret = "referer-code-9f8e7d6c"
    har = {"log": {"entries": [
        entry("GET", f"https://{HOST}:8443/api/user/self", resp=USER,
              headers=[*AUTH, ("Referer", f"https://{HOST}:8443/app?token={referer_secret}#frag")]),
    ]}}
    d = har_import.draft(har)
    assert d["template"]["base_url"] == f"https://{HOST}:8443"
    assert d["template"]["headers"]["Referer"] == f"https://{HOST}:8443/app"
    assert referer_secret not in dump(d)
    assert any("Referer" in note and "已移除" in note for note in d["notes"])


def test_form_body_and_body_credentials():
    har = {"log": {"entries": [
        entry("POST", f"https://{HOST}/api/checkin", resp={"code": 0, "msg": "ok"},
              headers=[("X-Api-Key", TOKEN)], body={"api_key": QTOKEN, "day": "2026-12-19"}, mime="application/x-www-form-urlencoded"),
    ]}}
    d = har_import.draft(har)
    step = d["template"]["steps"]["checkin"]
    assert d["template"]["headers"] == {"X-Api-Key": "{api_key}"}
    assert [f["key"] for f in d["fields"]] == ["api_key"]
    assert step["body"] == {"api_key": "{api_key}", "day": "{date}"}
    assert step["success"] == [{"path": "code", "eq": 0}]
    assert QTOKEN not in dump(d) and TOKEN not in dump(d)


@pytest.mark.parametrize("bad, message", [
    ({}, "不像 HAR"),
    ({"log": {"entries": "nope"}}, "不像 HAR"),
    ({"log": {"entries": []}}, "没有可用的接口请求"),
    ({"log": {"entries": [entry("GET", f"https://{HOST}/api/x", resp=None, headers=AUTH)]}}, "没认出可用的接口"),
])
def test_unusable_har_is_rejected_with_a_plain_message(bad, message):
    with pytest.raises(ValueError, match=message):
        har_import.draft(bad)


def test_only_the_first_max_entries_are_read():
    """HAR 动辄几十 MB：超过上限的请求不看。"""
    har = sample_har()
    filler = entry("GET", f"https://{HOST}/api/status", resp={"success": True, "data": {"version": "v1"}}, headers=AUTH)
    har["log"]["entries"] = har["log"]["entries"][:5] + [filler] * har_import.MAX_ENTRIES
    d = har_import.draft(har)
    assert "checkin" not in d["template"]["steps"]


def test_api_returns_a_draft_and_stores_nothing(client):
    har = sample_har()
    r = client.post("/api/platforms/har-import", json={"har": har})
    assert r.status_code == 200, r.text
    d = r.json()
    assert set(d) == {"key", "name", "note", "fields", "template", "notes"}
    assert TOKEN not in r.text and SESSION not in r.text and OPAQUE not in r.text
    assert client.get("/api/platforms").json() == []                     # 只猜不存
    assert client.post("/api/platforms/har-import", json={}).status_code == 422
    assert client.post("/api/platforms/har-import", json={"har": "text"}).status_code == 422
    r = client.post("/api/platforms/har-import", json={"har": {"log": {"entries": []}}})
    assert r.status_code == 422 and "没有可用的接口请求" in r.json()["detail"]
    assert client.get("/api/platforms/har-import").status_code == 404     # 不是平台标识


def test_draft_can_be_saved_as_is(client):
    d = client.post("/api/platforms/har-import", json={"har": sample_har()}).json()
    r = client.post("/api/platforms", json=d)
    assert r.status_code == 200, r.text
    listed = client.get("/api/platforms").json()
    assert [p["key"] for p in listed] == ["newapi"] and listed[0]["steps"] == ["balance", "checkin", "probe"]
