"""豆包任务领奖：多步写流程任一步结果未知就停手（2026-12-25 口径 S3 + S4）。

修复前 _claim 在第一个任务回 5xx 之后仍继续发第二个领取请求（探针实测 2 次 claim），
最终 failed/claim_failed 可被 runner 补跑 → 当天重放整批领奖。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx  # noqa: E402

from helpers import Fake  # noqa: E402

from app.adapters import base  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402

DETAIL = ("POST", "/alice/ug/campaign/v3/detail/")
CLAIM = ("POST", "/alice/ug/campaign/item/reward/claim/")
CRED = {"cookie": "sessionid=s1; sid_guard=g1"}
TWO_TASKS = {"code": 0, "data": {"tasks": [
    {"campaign_code": "c1", "title": "任务1", "task_id": "t1", "task_status": 2,
     "reward_summaries": [{"reward_amount": 10}]},
    {"campaign_code": "c2", "title": "任务2", "task_id": "t2", "task_status": 2,
     "reward_summaries": [{"reward_amount": 20}]},
]}}


def _adapter(claim_replies):
    fake = Fake({DETAIL: [(200, TWO_TASKS)], CLAIM: list(claim_replies)})
    return fake, get_adapter("doubao", credential=json.dumps(CRED), transport=fake)


def _claimed_task_ids(fake):
    return [json.loads(row[4]).get("task_id") for row in fake.requests if row[2] == CLAIM[1]]


def _assert_unknown(res):
    assert (res.result, res.code) == ("failed", base.WRITE_UNKNOWN_CODE), (res.result, res.code, res.message)
    assert res.detail.get("write_result") == "unknown" and res.detail.get("confirm_required") is True
    assert base.retryable(res.result, res.code) is False, "结果未知的写请求不能被补跑阶梯当天重发"


def test_claim_stops_at_first_5xx_and_reports_result_unknown():
    fake, adapter = _adapter([(500, {"code": 500, "msg": "busy"})])
    res = adapter.claim()
    _assert_unknown(res)
    assert _claimed_task_ids(fake) == ["t1"], "第一步结果未知后不能再发第二个领取请求"
    assert res.detail.get("task_id") == "t1"


def test_claim_stops_at_first_timeout_and_reports_result_unknown():
    fake, adapter = _adapter([(0, httpx.ReadTimeout("read timed out"))])
    res = adapter.claim()
    _assert_unknown(res)
    assert _claimed_task_ids(fake) == ["t1"]


def test_claim_continues_after_definite_4xx_rejection():
    """4xx 是平台明确拒了这一次，不是结果未知：继续领下一个是安全的，不能过度收紧。"""
    fake, adapter = _adapter([(400, {"code": 400, "msg": "task not claimable"}),
                              (200, {"code": 0, "data": {}})])
    res = adapter.claim()
    assert _claimed_task_ids(fake) == ["t1", "t2"]
    assert res.result == "ok" and res.gained_points == 20
