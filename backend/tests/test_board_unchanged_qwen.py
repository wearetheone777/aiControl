"""无签到接口 / 无成功写请求的行在看板上明确显示 unchanged（余额未变）。

锁定口径：
- qwenwork 等 result=unsupported 的行（无论新老记录、无论签到前余额是否读到）都是「本次无成功写请求，
  余额沿用签到前读数」，points_after_basis="unchanged"，并给出 points_change_kind="unchanged" /
  points_change_label="余额未变" 供看板与调用方直接展示。
- 其它 unsupported 平台（catpaw / mirasim / modelscope / zcode / officeace / trae intl）同样受益。
- 既有字段 delta=0、points_after=points_before 保持不变；真正取不到余额的 ok 记录仍是 unknown。
"""
import json
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import checkin_board
from app.services import checkin_service as cs


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _add(platform: str, alias: str = "账号") -> int:
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": "active",
        "created_at": db.now(),
        "credential_ref": security.encrypt(json.dumps({"token": "tok-123"})),
    })


def _record(aid: int, result: str, before: int, after: int, detail: dict, code: str = "") -> int:
    base = {"message": "无每日签到", "channel": "http", **detail}
    return db.insert("checkin_records", {
        "account_id": aid, "checkin_date": config.today().isoformat(), "result": result,
        "gained_points": 0, "points_before": before, "points_after": after, "streak_days": 0,
        "detail_json": json.dumps(base, ensure_ascii=False), "started_at": db.now(),
        "finished_at": db.now(), "attempts": 1, "code": code, "channel": "http",
    })


def _item(aid: int) -> dict:
    board = checkin_board.board(None)
    return next(x for x in board["items"] if x["account_id"] == aid)


def test_qwenwork_legacy_zero_before_unsupported_is_unchanged():
    """老记录 before=0/after=0 且没有 points_after_known 时，basis 不能是空串 ''，要是 unchanged。"""
    aid = _add("qwenwork")
    _record(aid, "unsupported", 0, 0, {})

    item = _item(aid)

    assert item["points_after_basis"] == "unchanged"
    assert item["points_after"] == 0 and item["delta"] == 0
    assert item["points_change_kind"] == "unchanged"
    assert item["points_change_label"] == "余额未变"


def test_qwenwork_new_unsupported_with_unknown_balance_uses_before_unchanged():
    """新记录写了 points_after_known=False（签到前没读到真值），但 unsupported 无写请求：
    不能显示「余额未知」引发误报，应沿用签到前读数并标 unchanged（note 说明余额来源）。"""
    aid = _add("qwenwork")
    _record(aid, "unsupported", 553, 0, {
        "points_after_known": False, "points_after_basis": "unknown",
        "points_unknown_reason": cs.POINTS_AFTER_UNKNOWN_NOTE,
    })

    item = _item(aid)

    assert (item["points_before"], item["points_after"], item["delta"]) == (553, 553, 0)
    assert item["points_known"] is True and item["points_after_basis"] == "unchanged"
    assert item["points_change_kind"] == "unchanged" and item["points_change_label"] == "余额未变"
    assert item["points_note"] == ""


@pytest.mark.parametrize("platform,code", [
    ("qwenwork", "unsupported"),
    ("catpaw", "unsupported"),
    ("mirasim", "unsupported"),
    ("modelscope", "unsupported"),
    ("zcode", "unsupported"),
    ("officeace", "unsupported"),
    ("trae", "intl"),
])
def test_all_unsupported_platforms_report_unchanged(platform, code):
    """顺带核对：所有 result=unsupported 的平台（含 trae 国际版 code=intl）都无成功写请求 → unchanged。"""
    aid = _add(platform, platform)
    _record(aid, "unsupported", 466, 466, {"points_after_known": True, "points_after_basis": "reported"}, code=code)

    item = _item(aid)

    assert item["points_after_basis"] == "unchanged"
    assert (item["points_after"], item["delta"]) == (466, 0)
    assert item["points_change_kind"] == "unchanged" and item["points_change_label"] == "余额未变"


def test_legacy_ok_row_with_nonzero_after_keeps_delta_not_unchanged():
    """护栏：老记录 ok 且 after 非 0（没有 points_after_known 键）basis 为空时，按积分变动处理，
    不能因为 basis 空就误标成「余额未变」。"""
    aid = _add("minimax", "老记录正常")
    _record(aid, "ok", 100, 150, {})

    item = _item(aid)

    assert (item["points_after"], item["delta"]) == (150, 50)
    assert item["points_after_basis"] == ""
    assert item["points_change_kind"] == "delta" and item["points_change_label"] == "积分变动"


def test_other_no_write_results_keep_unchanged_label():
    """already / inactive 等无成功写请求的行：basis=unchanged 时也带「余额未变」标签。"""
    aid = _add("loomy")
    _record(aid, "already", 500, 500, {"points_after_known": True, "points_after_basis": "unchanged"})

    item = _item(aid)

    assert item["points_after_basis"] == "unchanged"
    assert item["points_change_kind"] == "unchanged" and item["points_change_label"] == "余额未变"


def test_real_delta_and_unknown_and_write_unknown_are_not_mislabeled():
    """护栏：真差值是 delta；签到写请求结果未知（code=write_result_unknown）不能谎称余额未变；
    ok 且余额取不到仍是 unknown；not_run 行结构完整。"""
    a = _add("minimax", "真差值")
    b = _add("doubao", "写结果未知")
    c = _add("minimax", "余额未知")
    d = _add("minimax", "未参与")
    _record(a, "ok", 100, 150, {"points_after_known": True, "points_after_basis": "balance_api"})
    _record(b, "failed", 800, 0, {"points_after_known": False, "points_after_basis": "unknown"}, code="write_result_unknown")
    _record(c, "ok", 300, 0, {"points_after_known": False, "points_after_basis": "unknown"})

    ia, ib, ic, id_ = _item(a), _item(b), _item(c), _item(d)
    assert (ia["delta"], ia["points_change_kind"]) == (50, "delta")
    assert (ia["points_change_label"]) == "积分变动"
    assert ib["points_after_basis"] == "unknown" and ib["points_change_kind"] == "unknown"
    assert ic["points_after"] is None and ic["points_change_kind"] == "unknown"
    assert ic["points_change_label"] == "余额未知"
    assert id_["has_record"] is False and "points_change_kind" in id_ and "points_change_label" in id_


def test_daily_api_serializes_unchanged_kind_and_label():
    """/api/checkins/daily 接口原样带出 unchanged 标识。"""
    aid = _add("qwenwork")
    _record(aid, "unsupported", 538, 0, {})

    with TestClient(app) as client:
        items = client.get("/api/checkins/daily").json()["items"]
    row = next(x for x in items if x["account_id"] == aid)

    assert (row["points_after"], row["delta"], row["points_after_basis"]) == (538, 0, "unchanged")
    assert row["points_change_kind"] == "unchanged" and row["points_change_label"] == "余额未变"
