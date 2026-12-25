"""网关与凭据链路审计 · 条目 1：凭据指纹与 owner 判定的边界。

合成 JWT / 假凭据，只读纯函数，不碰真实账号。覆盖：
  · owner 判定的嵌套黑名单（auth / account / extra 层带 external 标记一律 external）
  · identity_claims 对扁平 / 嵌套两种凭据形状给出一致身份
  · 只差一位字符的假凭据不误判为同一账号；同账号多端不同 token 仍是同一 uid
"""
import base64
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from app.adapters.credentials import (OWNER_AICONTROL, OWNER_EXTERNAL, identity_claims,
                                      session_owner_allows_refresh, session_owner_of)


def _seg(obj) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode("utf-8")).decode("ascii").rstrip("=")


def _jwt(payload: dict, sig: str = "sig") -> str:
    return f"{_seg({'alg': 'HS256', 'typ': 'JWT'})}.{_seg(payload)}.{sig}"


# ---------------------------------------------------------------- owner 判定
def test_owner_whitelist_top_and_auth_stays_aicontrol():
    assert session_owner_of({"accessToken": "a", "session_owner": "aiControl"}) == OWNER_AICONTROL
    assert session_owner_of({"auth": {"accessToken": "a", "session_owner": "aiControl"}}) == OWNER_AICONTROL
    assert session_owner_allows_refresh({"session_owner": "aiControl"}) is True


def test_owner_rejects_external_marker_in_any_documented_layer():
    """任意一层带 session_owner=external 都是黑名单：现在只查顶层与 auth，account / extra 层会被漏掉。"""
    cases = [
        {"session_owner": "aiControl", "auth": {"session_owner": "external"}},
        {"session_owner": "aiControl", "account": {"session_owner": "external"}},
        {"session_owner": "aiControl", "extra": {"session_owner": "external"}},
        {"auth": {"session_owner": "aiControl"}, "account": {"session_owner": "external"}},
    ]
    for cred in cases:
        assert session_owner_of(cred) == OWNER_EXTERNAL, cred
        assert session_owner_allows_refresh(cred) is False, cred


def test_owner_rejects_external_pointer_nested_in_any_layer():
    cases = [
        {"session_owner": "aiControl", "auth": {"authFile": "/tmp/a.json"}},
        {"session_owner": "aiControl", "account": {"externalSession": {"source": "x"}}},
        {"session_owner": "aiControl", "extra": {"authFile": "/tmp/b.json"}},
        {"session_owner": "aiControl", "externalSession": "false"},   # 存在性标记，字符串也算
    ]
    for cred in cases:
        assert session_owner_of(cred) == OWNER_EXTERNAL, cred
        assert session_owner_allows_refresh(cred) is False, cred


def test_owner_defaults_to_external_for_legacy_or_non_dict():
    assert session_owner_of({"accessToken": "a"}) == OWNER_EXTERNAL
    assert session_owner_of("not-a-dict") == OWNER_EXTERNAL
    assert session_owner_of(None) == OWNER_EXTERNAL
    assert session_owner_allows_refresh({"accessToken": "a"}) is False


# ---------------------------------------------------------------- identity_claims
def test_identity_claims_flat_and_nested_shapes_agree():
    token = _jwt({"sub": "user-10002000", "exp": 1900000000})
    flat = {"accessToken": token, "uid": "user-10002000"}
    nested = {"auth": {"accessToken": token, "refreshToken": "rt-1"},
              "account": {"uid": "user-10002000", "nickname": "n"}}
    assert identity_claims(flat) == identity_claims(nested) == {"user-10002000"}


def test_identity_claims_one_char_apart_are_different_accounts():
    a = {"uid": "user-10002000"}
    b = {"uid": "user-10002001"}
    assert identity_claims(a) == {"user-10002000"}
    assert identity_claims(b) == {"user-10002001"}
    assert not (identity_claims(a) & identity_claims(b))


def test_identity_claims_same_account_two_logins_with_different_tokens_is_one_account():
    login_a = _jwt({"sub": "user-10002000", "iat": 1}, sig="sigA")
    login_b = _jwt({"sub": "user-10002000", "iat": 2}, sig="sigB")
    assert login_a != login_b
    cred_a = {"accessToken": login_a}
    cred_b = {"accessToken": login_b}
    assert identity_claims(cred_a) == identity_claims(cred_b) == {"user-10002000"}


def test_identity_claims_one_char_changed_in_signature_keeps_payload_identity():
    """只改签名末位：payload 没变 → 还是同一个账号（判重不该把它当新账号）。"""
    original = _jwt({"sub": "user-10002000"}, sig="abc123")
    changed = original[:-1] + "X"
    assert identity_claims({"accessToken": original}) == identity_claims({"accessToken": changed}) == {"user-10002000"}


def test_identity_claims_ignores_short_non_jwt_tokens_and_short_ids():
    assert identity_claims({"accessToken": "at-1", "uid": "u1"}) == set()
    assert identity_claims({"accessToken": "", "uid": ""}) == set()
    assert identity_claims(None) == set()
    assert identity_claims("not-a-dict") == set()
