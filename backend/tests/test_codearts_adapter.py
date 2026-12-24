"""CodeArts（华为云码道）签到 / 积分适配器测试：接口形状取自 smart-open/TraeWorkAssistant（MIT）。"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from helpers import Fake  # noqa: E402

from app.adapters import codearts  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402

DELIVERY = ("GET", "/v1/ops/delivery")
CLAIM = ("POST", "/v1/ops/claim")
CONFIRM = ("POST", "/v1/ops/confirm")
STATS = ("GET", "/snap-manager/v1/statistics/plugin")

CRED = {"ak": "AK_TEST123", "sk": "SK_TEST456", "uid": "u-1"}

DAILY_ELIGIBLE = [{"campaignId": 1, "type": "USER_LOGIN", "status": "ELIGIBLE", "claimable": True,
                   "benefitAmount": 100}]
DAILY_CLAIMED = [{"campaignId": 1, "type": "USER_LOGIN", "status": "CLAIMED", "claimable": False}]
DAILY_DONE = [{"campaignId": 1, "type": "USER_LOGIN", "status": "CONFIRMED", "claimable": False}]
STATS_OK = {"metrics": [
    {"name": "usageTotalPackageCredit", "value": 67, "package_credit_amount": 13600,
     "package_credit_used": 9137.06, "package_credit_remain": 4462.94},
    {"name": "usageBasicPackageCredit", "value": 500, "package_credit_amount": 500, "package_credit_remain": 100},
]}


def ok(body):
    return (200, {"code": 0, "message": "success", "data": body})


def ca(fake, **cred):
    return get_adapter("codearts", credential=json.dumps({**CRED, **cred}), transport=fake)


def test_adapter_is_registered_as_real_http_adapter():
    a = ca(Fake({}))
    assert type(a).__name__ == "CodeArtsAdapter" and a.channel == "http"


def test_delivery_signature_matches_reference_vector():
    """签名与 TraeWorkAssistant codearts_sign.rs 的 ops_delivery 测试向量一致。"""
    out = codearts.sign_request("AK_TEST123", "SK_TEST456", "GET",
                                f"https://{codearts.HOST}/v1/ops/delivery?channel=IDE", b"",
                                extra=[("agent-type", "PromptCenter")], sdk_date="20261117T120000Z")
    assert out["Authorization"] == ("SDK-HMAC-SHA256 Access=AK_TEST123, "
                                    "SignedHeaders=agent-type;content-type;host;x-sdk-date, "
                                    "Signature=09cdffd4f60e6b2e266c508924dc5eb3cb00ada240ea6c5d2a6f292bdd3c7f7d")


def test_delivery_request_carries_agent_type_and_client_fingerprint_headers():
    fake = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)], STATS: [ok(STATS_OK)]})
    res = ca(fake).probe()
    assert res.result == "ok"
    headers = fake.headers()
    assert headers["agent-type"] == "PromptCenter"
    assert headers["ide-name"] == "CodeArts Agent" and headers["plugin-name"] == "snap_vscode"
    assert headers["x-snap-traceid"] and headers["user-agent"].endswith("Safari/537.36 device/" +
        __import__("hashlib").sha256(b"u-1").hexdigest()[:8])
    assert "agent-type" in headers["authorization"].split("SignedHeaders=")[1].split(",")[0]
    assert fake.requests[0][1] == codearts.HOST and "channel=IDE" in fake.requests[0][5]


def test_probe_unclaimed_returns_ok_with_balance():
    fake = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)], STATS: [ok(STATS_OK)]})
    res = ca(fake).probe()
    assert res.result == "ok" and res.detail["today_checked_in"] is False
    assert res.points_after == 4463 and res.detail["total"] == 13600


def test_probe_no_campaign_is_inactive():
    fake = Fake({DELIVERY: [ok([])]})
    res = ca(fake).probe()
    assert (res.result, res.code) == ("inactive", "no_campaign")


def test_checkin_claims_eligible_daily_campaign_and_confirms():
    """领取回执按真实平台形状：data.status=CLAIMED + data.totalAmount=50（2026-12-25 真机核对）。"""
    fake = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)],
                 CLAIM: [ok({"status": "CLAIMED", "totalAmount": 100})],
                 CONFIRM: [ok({"status": "CONFIRMED"})],
                 STATS: [ok(STATS_OK)]})
    res = ca(fake).checkin()
    assert (res.result, res.gained_points, res.writes) == ("ok", 100, 1)
    claim_body = json.loads(fake.requests[1][4])
    assert claim_body["campaignId"] == 1 and claim_body["channel"] == "IDE"
    assert claim_body["idempotentKey"].startswith("claim_")
    assert fake.paths() == [DELIVERY[1], CLAIM[1], CONFIRM[1], STATS[1]]
    assert json.loads(fake.requests[2][4]) == {"campaignId": 1}
    assert res.points_after == 4463


def test_checkin_already_from_status_and_from_code_40001():
    done = Fake({DELIVERY: [ok(DAILY_DONE)], STATS: [ok(STATS_OK)]})
    res = ca(done).checkin()
    assert res.result == "already" and CLAIM[1] not in done.paths()
    claimed = Fake({DELIVERY: [ok(DAILY_CLAIMED)], CONFIRM: [ok({})], STATS: [ok(STATS_OK)]})
    res2 = ca(claimed).checkin()
    assert res2.result == "already" and CONFIRM[1] in claimed.paths() and CLAIM[1] not in claimed.paths()
    again = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)], CLAIM: [(200, {"code": 40001, "message": "already"})],
                  STATS: [ok(STATS_OK)]})
    res3 = ca(again).checkin()
    assert res3.result == "already"


def test_checkin_out_of_activity_period_codes():
    fake = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)], CLAIM: [(200, {"code": 40401, "message": "not in period"})]})
    res = ca(fake).checkin()
    assert (res.result, res.code) == ("inactive", "no_campaign")


def test_excluded_campaigns_are_ignored():
    campaigns = [{"campaignId": 2, "type": "INVITE_USER", "status": "ELIGIBLE", "claimable": True},
                 {"campaignId": 3, "type": "STUDENT_CERTIFIED", "status": "ELIGIBLE", "claimable": True}]
    fake = Fake({DELIVERY: [ok(campaigns)]})
    res = ca(fake).checkin()
    assert res.result == "inactive" and CLAIM[1] not in fake.paths()


def test_401_marks_auth_failure_and_429_is_retried():
    fake = Fake({DELIVERY: [(401, {"code": "APIG.0301", "message": "Incorrect IAM authentication information"})]})
    res = ca(fake).probe()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "401")
    fake2 = Fake({DELIVERY: [(429, {})]})
    res2 = ca(fake2).checkin()
    assert (res2.result, res2.retry_after) == ("cooldown", 60)


def test_dry_run_never_claims():
    fake = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)]})
    res = get_adapter("codearts", credential=json.dumps(CRED), transport=fake, dry_run=True).checkin()
    assert res.result == "dry_run" and CLAIM[1] not in fake.paths()


def test_parse_stats_supports_flat_kv_and_end_date():
    flat = {"metrics": [{"key": "usageTotalPackageCredit", "value": "500"},
                        {"key": "usageTotalPackageCreditUsed", "value": 120}],
            "end_date": "2026-12-31"}
    stats = codearts.parse_stats(flat)
    assert (stats["total"], stats["used"], stats["remain"], stats["end_date"]) == (500.0, 120.0, 380.0, "2026-12-31")


def test_missing_ak_sk_is_a_credential_error():
    res = get_adapter("codearts", credential=json.dumps({"ak": "only"})).probe()
    assert (res.result, res.code) == ("failed", "no_credential")


# ---- 2026-12-25 假成功回归：平台没到账就不能报「签到成功」 ----

REAL_STATS = {"metrics": [
    {"name": "usageTotalPackageCredit", "value": 100, "package_credit_amount": 300.0,
     "package_credit_used": 300.0, "package_credit_remain": 0, "package_credit_expiring_amount": 0,
     "package_credit_available": 0, "total_credit_pool": 300.0, "used_credit_pool": 300.0},
], "start_date": "2026-12-16", "end_date": "2027-01-04"}


def test_claim_rejected_by_platform_is_not_reported_as_success():
    """平台用 400 + error_code 拒了 claim（没有 code 字段）时必须判失败，不能报「签到成功」。"""
    fake = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)],
                 CLAIM: [(400, {"error_code": "PROMPTCENTER.00000001",
                                "error_msg": "idempotentKey : Parameter is invalid"})],
                 STATS: [ok(STATS_OK)]})
    res = ca(fake).checkin()
    assert res.result == "failed"
    assert res.gained_points == 0
    assert "Parameter is invalid" in res.message or "PROMPTCENTER" in res.message


def test_claim_http_200_but_no_credit_status_is_not_success():
    """HTTP 200 + code=0 但回执里没有「已到账」状态时也不能算成功。"""
    fake = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)],
                 CLAIM: [ok({"benefitAmount": 50})],
                 STATS: [ok(STATS_OK)]})
    res = ca(fake).checkin()
    assert res.result == "failed"
    assert res.gained_points == 0


def test_claim_confirmed_receipt_counts_as_real_credit():
    """回执 status=CLAIMED/CONFIRMED/CONSUMED 才算真到账，积分取回执里的真实数额。"""
    for status in ("CLAIMED", "CONFIRMED", "CONSUMED"):
        fake = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)],
                     CLAIM: [ok({"status": status, "totalAmount": 50})],
                     CONFIRM: [ok({"status": "CONFIRMED"})],
                     STATS: [ok(STATS_OK)]})
        res = ca(fake).checkin()
        assert res.result == "ok", status
        assert res.gained_points == 50, status


def test_platform_says_already_claimed_today_is_already_not_ok():
    """平台回 40001（当天只能领一次）时判 already，不重复记到账。"""
    fake = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)],
                 CLAIM: [(200, {"code": 40001, "message": "尚未到达权益刷新时间，暂时无法领取"})],
                 STATS: [ok(STATS_OK)]})
    res = ca(fake).checkin()
    assert res.result == "already"
    assert res.gained_points == 0


def test_idempotent_key_has_no_colon_and_is_stable_per_uid():
    """IAM uid 含冒号，直接拼进 idempotentKey 会被平台拒（400）。键必须是 uid 的摘要。"""
    key = codearts._idempotent_key("iam::abc:user:someone", 1700000000000)
    assert ":" not in key
    assert key.startswith("claim_")
    assert key == codearts._idempotent_key("iam::abc:user:someone", 1700000000000)
    assert key != codearts._idempotent_key("iam::other:user:someone", 1700000000000)


def test_claim_request_sends_colon_free_idempotent_key():
    fake = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)],
                 CLAIM: [ok({"status": "CLAIMED", "totalAmount": 50})],
                 CONFIRM: [ok({"status": "CONFIRMED"})],
                 STATS: [ok(STATS_OK)]})
    ca(fake, uid="iam::01a27f87aa74731fb7550f6ab98adfab:user:hw150account3").checkin()
    body = json.loads(fake.requests[1][4])
    assert ":" not in body["idempotentKey"]
    assert body["idempotentKey"].startswith("claim_")


def test_parse_stats_reads_pool_total_used_and_true_remain():
    """余额口径：total/used 取积分池字段，remain 取平台真实的 package_credit_remain。"""
    stats = codearts.parse_stats(REAL_STATS)
    assert stats["total"] == 300.0
    assert stats["used"] == 300.0
    assert stats["remain"] == 0.0


def test_parse_stats_remain_follows_claimed_credits_not_amount_minus_used():
    """领取后套餐额度重置（amount 300→350）、已用停在原值：remain 必须读平台给的真实剩余。"""
    body = {"metrics": [{"name": "usageTotalPackageCredit", "value": 85,
                         "package_credit_amount": 350.0, "package_credit_used": 300.0,
                         "package_credit_remain": 50.0, "package_credit_expiring_amount": 50.0,
                         "package_credit_available": 50.0, "total_credit_pool": 350.0,
                         "used_credit_pool": 300.0}]}
    stats = codearts.parse_stats(body)
    assert stats["remain"] == 50.0
    assert stats["expiring"] == 50.0


def test_balance_reports_expiring_amount():
    """余额结果要带上快到期的额度（当日签到得的 50 分次日过期）。"""
    fake = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)], STATS: [ok(REAL_STATS)]})
    res = ca(fake).balance()
    assert res.result == "ok"
    assert res.points_after == 0
    assert res.detail["expiring"] == 0
