"""CodeArts 领取幂等键：必须按「账号 + 日期 + 活动」稳定派生（2026-12-25 口径 S5）。

修复前 _idempotent_key 的种子只有 uid|date：同一天两个不同活动派生出同一个键
（探针实测：campaignId 1 与 2 都拿到 claim_ac0378e350289493），
平台按 idempotentKey 去重时会互相抵消——第二个活动的领取被当成重复请求。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from helpers import Fake  # noqa: E402

from app.adapters import codearts  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402

DELIVERY = ("GET", codearts.OPS_DELIVERY_PATH)
CLAIM = ("POST", codearts.OPS_CLAIM_PATH)
CONFIRM = ("POST", codearts.OPS_CONFIRM_PATH)
STATS = ("GET", codearts.STATS_PLUGIN_PATH)

CRED = {"ak": "AK_TEST123", "sk": "SK_TEST456", "uid": "u-1"}
TWO_ELIGIBLE = [
    {"campaignId": 1, "type": "USER_LOGIN", "status": "ELIGIBLE", "claimable": True, "benefitAmount": 50},
    {"campaignId": 2, "type": "USER_LOGIN", "status": "ELIGIBLE", "claimable": True, "benefitAmount": 80},
]


def ok(body):
    return (200, {"code": 0, "message": "success", "data": body})


def _routes():
    return {DELIVERY: [ok(TWO_ELIGIBLE)],
            CLAIM: [ok({"status": "CLAIMED", "totalAmount": 50})],
            CONFIRM: [ok({"status": "CONFIRMED"})],
            STATS: [ok({"metrics": []})]}


def _ca(fake):
    return get_adapter("codearts", credential=json.dumps(CRED), transport=fake)


def _claim_pairs(fake):
    out = []
    for row in fake.requests:
        if row[2] == CLAIM[1]:
            body = json.loads(row[4])
            out.append((body.get("campaignId"), body.get("idempotentKey")))
    return out


def test_two_campaigns_same_day_derive_distinct_idempotent_keys():
    fake = Fake(_routes())
    _ca(fake).checkin()
    pairs = _claim_pairs(fake)
    assert [cid for cid, _ in pairs] == [1, 2]
    keys = [key for _, key in pairs]
    assert len(set(keys)) == 2, f"两个不同活动必须派生出不同的幂等键，实际：{keys}"


def test_same_campaign_and_day_keeps_the_same_key_across_runs():
    first, second = Fake(_routes()), Fake(_routes())
    for fake in (first, second):
        _ca(fake).checkin()
    key_run_1 = _claim_pairs(first)[0][1]
    key_run_2 = _claim_pairs(second)[0][1]
    assert key_run_1 == key_run_2, "同一活动同一账号同一天，跨轮补跑必须复用同一个幂等键"


def test_key_differs_across_account_day_and_campaign_without_colon():
    base = codearts._idempotent_key("iam::a:user:u1", 20261225, "1")
    assert ":" not in base and base.startswith("claim_")
    assert base == codearts._idempotent_key("iam::a:user:u1", 20261225, "1")
    assert base != codearts._idempotent_key("iam::a:user:u1", 20261226, "1")
    assert base != codearts._idempotent_key("iam::a:user:u2", 20261225, "1")
    assert base != codearts._idempotent_key("iam::a:user:u1", 20261225, "2")
