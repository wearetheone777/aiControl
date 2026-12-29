"""签到同根因连续失败自动升级为未读告警（2026-12-29）。

过去签到失败只是一条记录（签到页 / 质量报表 / 根因报表都只是「看」），同一种根因在一个账号上连着挂
好几天也没人被告知。这批用例锁五件事（任务书 ①–⑤）加一条入口接线：

  ① 同一账号同一根因连续 3 天 → 产生 1 条未读告警，正文含根因、连续天数与代表样本（脱敏）；
  ② 只有 2 天（不够阈值）→ 不告警；阈值可配（设成 2 就报；设成 0 = 关掉这一步）；
  ③ 去重按「streak 段」（= 这段 streak 的第一天）：同一天跑两次只有一条，中间好过一天之后
     新的一段 streak 必须再报一条。**反向验证**：把去重键里的日期拿掉 → 这段断言必红
     （新的一段永远发不出来，就是 cred_alert_center 历史上「缺日期导致告警永不发」的同一个坑）；
  ④ 中间成功一天 → streak 归零、不再升级；已经发出去的未读告警不被自动标已读（留给人点掉）；
  ⑤ unknown 单独成段：timeout / unknown / unknown 连着三天只算 unknown 2 天 → 一条都不报
     （若把 unknown 并进已知类就会凑成 3 天）；两个账号各自连续 3 天时各报一条。

数据目录 AICTRL_DATA_DIR=backend/tests/.testdata（本文件独占，不碰用户真实 backend/data）。
"""
import json
import os
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import config, db
from app.db import init_db, reset_data
from app.services import checkin_failure_reason as cfr
from app.services import checkin_failure_streak as cfs
from app.services import cred_alert_center
from app.services import settings as st

NOW = datetime(2026, 12, 29, 21, 0)
TIMEOUT_MSG = "签到请求超时：ReadTimeout（15 秒无响应）"
WEIRD_MSG = "平台回了一段谁也看不懂的话（编号 8F2A）"
AUTH_MSG = "千问办公签到失败：401 token 过期，请在客户端重新登录后更新凭据"
# 埋雷串：只为核对告警正文里一个字都不能出现（不是真实令牌）
SECRET = "sk-live-9f2c8a71b4d6"


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def clock(monkeypatch):
    """可推进的时钟：config.now / config.today 都跟着 state 走（跳天看 streak 要靠它）。"""
    state = {"now": NOW}
    monkeypatch.setattr(config, "now", lambda: state["now"])
    monkeypatch.setattr(config, "today", lambda: state["now"].date())
    return state


def travel(clock, days: int):
    clock["now"] = clock["now"] + timedelta(days=days)
    return clock["now"].date()


def day(back=0):
    return (config.today() - timedelta(days=back)).isoformat()


def add(alias="测试号", platform="qwenwork"):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": "active",
                                  "created_at": db.now()})


def record(account_id, result="failed", *, back=0, code="", message=""):
    """加一条签到记录：一天一条（checkin_records 有 UNIQUE(account_id, checkin_date)）。"""
    date = day(back)
    body = {"message": message} if message else {}
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": date, "result": result,
        "gained_points": 0, "points_before": 0, "points_after": 0, "streak_days": 0,
        "detail_json": json.dumps(body, ensure_ascii=False),
        "started_at": date + "T08:00:00", "finished_at": date + "T08:00:00",
        "attempts": 1, "code": code, "channel": "http"})


def unread():
    """未读台账（sync=False：不跑凭据同步，只看这里写了什么）。"""
    return cred_alert_center.summary(sync=False)["items"]


def streak_rows():
    return [item for item in unread() if item["kind"] == cfs.KIND]


# ================================================================ ① 连续 3 天 → 一条告警
def test_01_three_consecutive_days_escalates_exactly_one_alert(clock):
    aid = add("超长测试账号-真实名")
    for back in (2, 1, 0):
        record(aid, back=back, code="timeout", message=f"签到请求超时（Authorization: Bearer {SECRET}）")

    out = cfs.run()
    assert out["ok"] is True and out["enabled"] is True
    assert out["alerted"] == 1 and out["threshold"] == 3

    rows = streak_rows()
    assert len(rows) == 1, rows
    item = rows[0]
    assert item["account_id"] == aid and item["read_at"] is None
    text = item["reason_text"]
    # 根因 + 连续天数 + 代表样本，三样都得在正文里
    assert "连续 3 天" in text, text
    assert cfr.REASON_LABELS["timeout"] in text and "timeout" in text, text
    assert "签到请求超时" in text, text
    assert "qwenwork" in text, text
    assert SECRET not in text, text                          # 样本脱敏：令牌一个字都不能露
    # streak 的第一天进台账（这段 streak 的身份，也就是去重键里的日期）
    assert item["event_date"] == day(2), item
    assert item["action"] == cfs.ACTION


# ================================================================ ② 不够阈值 / 阈值可配
def test_02_two_days_is_silent_and_threshold_is_configurable(clock):
    aid = add()
    for back in (1, 0):
        record(aid, back=back, code="timeout", message=TIMEOUT_MSG)

    out = cfs.run()
    assert out["alerted"] == 0 and out["streaks"] == [], out
    assert streak_rows() == []

    # 阈值设成 2：同样这两天就该报了（默认 3 天只是默认值，不是写死的）
    st.update({"checkin_streak_days": 2})
    assert cfs.days_setting() == 2
    assert cfs.run()["alerted"] == 1
    assert len(streak_rows()) == 1

    # 0 = 关掉这一步：换一个连续 3 天的账号也不报
    st.update({"checkin_streak_days": 0})
    other = add("另一个号")
    for back in (2, 1, 0):
        record(other, back=back, code="timeout", message=TIMEOUT_MSG)
    off = cfs.run()
    assert off["enabled"] is False and off["alerted"] == 0, off
    assert len(streak_rows()) == 1                           # 还是刚才那一条，没有新增


# ================================= ③ 去重按 streak 段：同日一条，新的一段再报一条
def test_03_dedup_is_per_streak_segment(clock):
    aid = add()
    for back in (2, 1, 0):
        record(aid, back=back, code="timeout", message=TIMEOUT_MSG)
    assert cfs.run()["alerted"] == 1
    first_day = day(2)

    # 同一天再跑一次（重启 / 补跑 / 两个作业各调一次）：还是那一条，不新增、不重开
    again = cfs.run()
    assert again["alerted"] == 0, again
    rows = streak_rows()
    assert len(rows) == 1 and rows[0]["event_date"] == first_day, rows

    # 第二天仍在同一段 streak：正文跟着涨到 4 天，但仍然只有一条（不刷屏）
    travel(clock, 1)
    record(aid, back=0, code="timeout", message=TIMEOUT_MSG)
    grew = cfs.run()
    assert grew["alerted"] == 0 and grew["refreshed"] == 1, grew
    rows = streak_rows()
    assert len(rows) == 1
    assert "连续 4 天" in rows[0]["reason_text"], rows[0]["reason_text"]

    # 中间好过一天 → 那段 streak 结束；再连着挂 3 天是**新的一段** → 必须再报一条
    travel(clock, 1)
    record(aid, result="ok", back=0)
    assert cfs.run()["alerted"] == 0
    for _ in range(3):
        travel(clock, 1)
        record(aid, back=0, code="timeout", message=TIMEOUT_MSG)
    fresh = cfs.run()
    assert fresh["alerted"] == 1, fresh
    rows = streak_rows()
    assert len(rows) == 2, [(item["event_date"], item["reason_text"]) for item in rows]
    assert {item["event_date"] for item in rows} == {first_day, day(2)}, rows


# ============================================ ④ 成功一天即归零，且不自动标已读
def test_04_success_resets_streak_and_never_auto_reads(clock):
    aid = add()
    for back in (2, 1, 0):
        record(aid, back=back, code="timeout", message=TIMEOUT_MSG)
    assert cfs.run()["alerted"] == 1
    assert streak_rows()[0]["read_at"] is None

    travel(clock, 1)
    record(aid, result="ok", back=0)                        # 今天签上了
    out = cfs.run()
    assert out["alerted"] == 0 and out["streaks"] == [], out
    rows = streak_rows()
    assert len(rows) == 1                                    # 没有新增
    assert rows[0]["read_at"] is None                        # 也没被顺手标成已读（留给人）

    # 连着再成功两天：仍然静默，旧告警也不动
    for _ in range(2):
        travel(clock, 1)
        record(aid, result="ok", back=0)
        assert cfs.run()["alerted"] == 0
    assert len(streak_rows()) == 1 and streak_rows()[0]["read_at"] is None

    # 换根因也算断：timeout 之后挂 401，不是「还是同一个根因」接着算
    travel(clock, 1)
    record(aid, back=0, code="401", message=AUTH_MSG)
    swapped = cfs.run()
    assert swapped["alerted"] == 0, swapped
    assert swapped["streaks"] == [], swapped                 # 401 只有 1 天，还不算 streak


# ==================================== ⑤ unknown 单独成段，不与已知根因合并计数
def test_05_unknown_is_never_merged_into_a_known_reason(clock):
    """timeout / unknown / unknown 连着三天：只算 unknown 2 天，一条都不报。

    若把 unknown 并进已知类（历史上的「看起来像什么就归什么」），这三天会被算成连续 3 天失败，
    这条断言就是那道闸。
    """
    aid = add("怪号")
    record(aid, back=2, code="timeout", message=TIMEOUT_MSG)
    record(aid, back=1, code="E_WEIRD", message=WEIRD_MSG)
    record(aid, back=0, code="", message="")

    out = cfs.run()
    assert out["alerted"] == 0, out
    assert out["streaks"] == [], out
    assert streak_rows() == []


def test_05b_unknown_streak_alerts_on_its_own_with_its_own_wording(clock):
    weird = add("怪号")
    for back in (2, 1, 0):
        record(weird, back=back, code="E_WEIRD", message=WEIRD_MSG)
    timeout = add("超时号")
    for back in (2, 1, 0):
        record(timeout, back=back, code="timeout", message=TIMEOUT_MSG)

    out = cfs.run()
    assert out["alerted"] == 2, out
    rows = {item["account_id"]: item for item in streak_rows()}
    assert set(rows) == {weird, timeout}
    unknown_text = rows[weird]["reason_text"]
    assert "未识别" in unknown_text and "unknown" in unknown_text, unknown_text
    assert "补判据" in unknown_text, unknown_text              # 明确说「这是规则没覆盖到」
    assert cfr.REASON_LABELS["timeout"] in rows[timeout]["reason_text"]
    assert "未识别" not in rows[timeout]["reason_text"]


# ================================================ ⑥ 挂在每日巡检之后（入口接线）
def test_06_daily_inspection_job_runs_the_step(clock):
    from app.services import task_service as ts

    aid = add()
    for back in (2, 1, 0):
        record(aid, back=back, code="timeout", message=TIMEOUT_MSG)

    ts.Scheduler._daily_digest_job()          # 21:00 的每日巡检入口
    rows = streak_rows()
    assert len(rows) == 1, rows
    assert rows[0]["account_id"] == aid

    # 同一个入口再跑一次（两个作业各调一次 / 重启补跑）：幂等
    ts.Scheduler._daily_digest_job()
    assert len(streak_rows()) == 1
