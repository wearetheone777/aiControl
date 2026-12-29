"""续期成功率统计（cred_renew_stats）：口径、分母 0、反复失败筛选、未知错误码不并类、输出无凭据。

数据来源与生产一致：用 credential_service.record_renew_attempt 造续期留痕（写的是 action_records 的
credential_renew 行 + detail_json.history），再按窗口读回来统计——不直接拼统计结果。
"""
import json
import os
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db
from app.db import init_db, reset_data
from app.services import checkin_failure_reason
from app.services import credential_service, cred_renew_stats

NOW = datetime(2026, 12, 29, 12, 0, 0)      # 窗口 days=7 → 2026-12-23 00:00 ~ 12-29 12:00


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def add_account(alias, platform, status="active"):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": status, "created_at": db.now()})


def seq(account_id, day, items, hour=8):
    """按顺序造这一天的续期尝试：items = [(ok, code, message), ...]（时刻逐次 +1 小时，保证先后可判）。"""
    for index, (ok, code, message) in enumerate(items):
        when = datetime.fromisoformat(day) + timedelta(hours=hour + index)
        credential_service.record_renew_attempt(int(account_id), bool(ok), "ok" if ok else "failed",
                                                code, message, trigger="credential_expiry_watch", now_dt=when)


def failing_ids(report):
    return {item["account_id"] for item in report["failing"]}


def platform_row(report, key):
    return next(row for row in report["platforms"] if row["platform"] == key)


def account_row(report, account_id):
    return next(row for row in report["accounts"] if row["account_id"] == account_id)


# ──────────────────────────────────────────────────────────── ① 成功率与次数
def test_renew_success_rate_and_counts_per_platform_and_account():
    """不同结果序列 → 按平台与账号两个维度分别数尝试 / 成功 / 失败 / 成功率，并留逐次痕迹。"""
    mm = add_account("MiniMax 157", "minimax")
    lmy = add_account("讯飞 Loomy", "loomy")
    seq(mm, "2026-12-29", [(True, "", "续期成功"), (False, "401", "token expired")])
    seq(lmy, "2026-12-28", [(False, "502", "502 Bad Gateway")])
    seq(lmy, "2026-12-27", [(False, "502", "502 Bad Gateway")])

    out = cred_renew_stats.collect(days=7, now=NOW)

    assert out["totals"]["attempts"] == 4 and out["totals"]["ok"] == 1 and out["totals"]["fail"] == 3
    assert out["totals"]["rate_text"] == "25.0" and out["totals"]["success_rate"] == pytest.approx(0.25)
    assert out["window"] == {"from": "2026-12-23", "to": "2026-12-29",
                             "start_at": "2026-12-23T00:00:00", "end_at": "2026-12-29T12:00:00"}

    row_mm, row_lmy = account_row(out, mm), account_row(out, lmy)
    assert (row_mm["attempts"], row_mm["ok"], row_mm["fail"], row_mm["rate_text"]) == (2, 1, 1, "50.0")
    assert (row_lmy["attempts"], row_lmy["ok"], row_lmy["fail"], row_lmy["rate_text"]) == (2, 0, 2, "0.0")

    plat_mm, plat_lmy = platform_row(out, "minimax"), platform_row(out, "loomy")
    assert (plat_mm["attempts"], plat_mm["ok"], plat_mm["fail"]) == (2, 1, 1)
    assert (plat_lmy["attempts"], plat_lmy["ok"], plat_lmy["fail"]) == (2, 0, 2)
    assert plat_lmy["top_codes"] == [{"code": "502", "count": 2, "reason": checkin_failure_reason.REASON_GATEWAY_5XX,
                                      "reason_label": "网关 5xx", "reason_label_en": "gateway 5xx", "unknown": False}]
    assert plat_lmy["last_failure"]["code"] == "502" and plat_lmy["last_failure"]["reason"] == "gateway_5xx"
    assert plat_lmy["last_failure"]["message"] == "502 Bad Gateway"
    assert plat_mm["last_failure"]["code"] == "401" and plat_mm["last_failure"]["at"].startswith("2026-12-29T09:")

    # 窗口外（12-10）的尝试只进 30 天窗口，不进 7 天窗口
    seq(mm, "2026-12-10", [(True, "", "续期成功")])
    assert cred_renew_stats.collect(days=7, now=NOW)["totals"]["attempts"] == 4
    out30 = cred_renew_stats.collect(days=30, now=NOW)
    assert out30["totals"]["attempts"] == 5 and account_row(out30, mm)["attempts"] == 3

    # 逐次留痕真的落库了（statistics 的唯一数据源）：同一天两次尝试 = 两条留痕，顺序与成败都要在
    detail = json.loads(db.one(
        "SELECT detail_json FROM action_records WHERE account_id = ? AND action = ? AND checkin_date = ?",
        (mm, credential_service.RENEW_ACTION, "2026-12-29"))["detail_json"])
    assert [item["ok"] for item in detail["history"]] == [True, False]
    assert detail["history"][1]["code"] == "401" and detail["history"][1]["trigger"] == "credential_expiry_watch"
    assert detail["history"][1]["at"].startswith("2026-12-29T09:")


# ──────────────────────────────────────────────────────────── ② 分母为 0 不渲染 0%
def test_zero_denominator_rate_is_not_rendered_as_zero_percent():
    """窗口内没有尝试：比率给 None + 「无续期尝试」，输出里不许出现 0.0%。"""
    add_account("从没续过", "qoder")

    out = cred_renew_stats.collect(days=7, now=NOW)
    row = platform_row(out, "qoder")
    assert row["attempts"] == 0
    assert row["success_rate"] is None and row["rate_text"] is None
    assert row["last_failure"] is None and row["top_codes"] == []
    assert out["totals"]["success_rate"] is None and out["totals"]["rate_text"] is None
    assert out["totals"]["accounts_without_attempts"] == 1
    assert out["failing_count"] == 0

    markdown = cred_renew_stats.render_markdown(out)
    assert "0.0%" not in markdown
    assert "无续期尝试" in markdown

    markdown_en = cred_renew_stats.render_markdown(out, "en")
    assert "0.0%" not in markdown_en
    assert "no renewal attempts" in markdown_en


# ──────────────────────────────────────────────────────────── ③ 反复失败筛选（含阈值边界）
def test_repeated_failure_filter_boundaries():
    """连续失败 ≥3 次、或成功率 <50% 且尝试 ≥3 次：两条判据各自的边界都要对。"""
    streak3 = add_account("连续三次", "minimax")              # 3 连败：streak 边界命中
    streak2 = add_account("连续两次", "minimax")              # 2 连败、尝试 2 次：两条都不命中
    half = add_account("正好一半", "loomy")                   # 成功率正好 50%：不命中（严格小于）
    low = add_account("低成功率", "loomy")                    # 失败,成功,失败,失败 → streak 2、25% 且 4 次：命中
    enough = add_account("三次一成功", "qoder")               # 失败,失败,成功 → 33.3% 且正好 3 次：命中（边界）
    too_few = add_account("尝试太少", "qoder")                # 失败,成功 → 50% 且只有 2 次：不命中

    seq(streak3, "2026-12-28", [(False, "401", "unauthorized")] * 3)
    seq(streak2, "2026-12-28", [(False, "401", "unauthorized")] * 2)
    seq(half, "2026-12-28", [(False, "429", "too many requests"), (False, "429", "too many requests"),
                             (True, "", "续期成功"), (True, "", "续期成功")])
    seq(low, "2026-12-28", [(False, "504", "504 Gateway Timeout"), (True, "", "续期成功"),
                            (False, "504", "504 Gateway Timeout"), (False, "504", "504 Gateway Timeout")])
    seq(enough, "2026-12-28", [(False, "timeout", "read timeout"), (False, "timeout", "read timeout"),
                               (True, "", "续期成功")])
    seq(too_few, "2026-12-28", [(False, "timeout", "read timeout"), (True, "", "续期成功")])

    out = cred_renew_stats.collect(days=7, now=NOW)
    assert failing_ids(out) == {streak3, low, enough}

    by_id = {item["account_id"]: item for item in out["failing"]}
    # 3 连败且成功率 0%：两条判据同时命中，triggered_by 记成 streak+rate（谁说中都要能看见）
    assert by_id[streak3]["streak"] == 3 and by_id[streak3]["triggered_by"] == "streak+rate"
    assert by_id[low]["streak"] == 2 and by_id[low]["triggered_by"] == "rate"
    assert by_id[enough]["success_rate"] == pytest.approx(1 / 3) and by_id[enough]["triggered_by"] == "rate"
    assert by_id[streak3]["most_likely"]["reason"] == checkin_failure_reason.REASON_CREDENTIAL_EXPIRED
    assert by_id[low]["most_likely"]["reason"] == checkin_failure_reason.REASON_GATEWAY_5XX
    assert by_id[streak3]["alias_masked"] == "连**次" and by_id[streak3]["alias"] == "连续三次"   # 4 字 → 首尾留字、中间抹 *

    # 阈值可调：min_streak=2 把「连续两次」纳进来；min_streak=4 又把 3 连败那条放出去
    assert failing_ids(cred_renew_stats.collect(days=7, now=NOW, min_streak=2)) == {streak3, streak2, low, enough}
    # 连续判据抬高到 4 次、同时把成功率判据要求抬到 10 次尝试 → 三条都由「连续」进来的账号全被排除
    wider = cred_renew_stats.collect(days=7, now=NOW, min_streak=4, min_attempts=10)
    assert failing_ids(wider) == set()
    # 只抬高 min_streak、成功率判据照旧：3 连败那条仍因成功率 0% 留在清单里（两条判据互不覆盖）
    assert streak3 in failing_ids(cred_renew_stats.collect(days=7, now=NOW, min_streak=4))
    # 成功率判据可调：low_rate=0.6 时「正好一半」和「尝试太少」……后者尝试数仍不够，只有前者进来
    lax = cred_renew_stats.collect(days=7, now=NOW, low_rate=0.6)
    assert half in failing_ids(lax) and too_few not in failing_ids(lax)
    # min_attempts=2 时「尝试太少」也进来（成功率 50% ≥ low_rate 就仍不进；配 low_rate=0.6 才进）
    assert too_few in failing_ids(cred_renew_stats.collect(days=7, now=NOW, low_rate=0.6, min_attempts=2))

    with pytest.raises(ValueError):
        cred_renew_stats.collect(days=7, now=NOW, min_streak=0)
    with pytest.raises(ValueError):
        cred_renew_stats.collect(days=7, now=NOW, low_rate=1.5)


# ──────────────────────────────────────────────────────────── ④ 未知错误码不并入已知类
def test_unknown_error_code_is_not_merged_into_known_reasons():
    """认不出的错误码 / 原文 → unknown，且不进任何已知类；清单里单列出来。"""
    weird = add_account("怪错误", "qoder")
    expired = add_account("真失效", "qoder")
    seq(weird, "2026-12-28", [(False, "E_WEIRD_7", "unexpected handshake failure")] * 3)
    seq(expired, "2026-12-29", [(False, "401", "unauthorized")] * 3)      # 更晚，平台最近一次失败是它

    out = cred_renew_stats.collect(days=7, now=NOW)
    by_id = {item["account_id"]: item for item in out["failing"]}
    assert by_id[weird]["most_likely"]["reason"] == checkin_failure_reason.REASON_UNKNOWN
    assert by_id[weird]["most_likely"]["unknown"] is True
    assert by_id[weird]["most_likely"]["evidence"] == "no_rule_matched"
    assert by_id[weird]["most_likely"]["message"] == "unexpected handshake failure"
    assert by_id[expired]["most_likely"]["reason"] == checkin_failure_reason.REASON_CREDENTIAL_EXPIRED
    assert out["unknown_count"] == 1

    # 平台维度的错误码分布：两个错误码各归各类，未知那个不被算成「凭据失效」
    codes = {item["code"]: item for item in platform_row(out, "qoder")["top_codes"]}
    assert codes["E_WEIRD_7"]["reason"] == checkin_failure_reason.REASON_UNKNOWN and codes["E_WEIRD_7"]["unknown"] is True
    assert codes["401"]["reason"] == checkin_failure_reason.REASON_CREDENTIAL_EXPIRED
    assert platform_row(out, "qoder")["last_failure"]["reason"] == checkin_failure_reason.REASON_CREDENTIAL_EXPIRED

    # 清单里单列：已知类那节没有它，未识别那节有它
    markdown = cred_renew_stats.render_markdown(out)
    known_block = markdown[markdown.index("## 反复失败"):markdown.index("## 未识别原因")]
    unknown_block = markdown[markdown.index("## 未识别原因"):]
    assert "怪*误" not in known_block and "真*效" in known_block
    assert "怪*误" in unknown_block and "E_WEIRD_7" in unknown_block
    assert "判据没命中八类中的任何一类" in unknown_block


# ──────────────────────────────────────────────────────────── ⑤ 输出不含凭据 / 令牌字段
def test_output_never_contains_tokens_or_credential_fields():
    """平台原文里带令牌也不能漏出来：脱敏后进报告，JSON 与 Markdown 都不许出现原文令牌或凭据字段名。"""
    aid = add_account("带令牌的号", "minimax")
    secret = "REFRESH_SECRET_VALUE_1234567890"
    seq(aid, "2026-12-28", [(False, "401", f"refresh failed token={secret}"),
                            (False, "401", f"Authorization: Bearer {secret}"),
                            (False, "401", f"accessToken={secret}&refreshToken={secret}")])

    out = cred_renew_stats.collect(days=7, now=NOW)
    text_json = json.dumps(out, ensure_ascii=False, default=str)
    markdown = cred_renew_stats.render_markdown(out)
    markdown_en = cred_renew_stats.render_markdown(out, "en")

    for text in (text_json, markdown, markdown_en):
        assert secret not in text                       # 令牌原文一个字都不许留下
        assert "credential_ref" not in text             # 凭据字段本身不进报告
        assert "Bearer " + secret not in text
        assert "&refreshToken=" + secret not in text
    # 平台原文保留「说的是哪个字段坏了」，值一律抹成 ***（键名不是凭据，值才是）
    assert "accessToken=***" in text_json and "refreshToken=***" in text_json
    assert "accessToken=***&refreshToken=***" in text_json   # k=v 令牌整段抹成 ***，键名与结构保留
    # Markdown 侧同样只留结论：最近一次失败的原文带着 ***，令牌值不在
    assert "accessToken=***&refreshToken=***" in markdown and secret not in markdown


# ──────────────────────────────────────────────────────────── 老记录兜底
def test_legacy_rows_without_history_count_once_with_last_result():
    """本批之前的老行没有逐次留痕：按「当天最后一次结果」各计 1 次，并在备注里写明可能少计。"""
    aid = add_account("老记录", "codearts")
    db.insert("action_records", {
        "account_id": aid, "checkin_date": "2026-12-26", "action": credential_service.RENEW_ACTION, "target": "",
        "result": "failed", "code": "502", "attempts": 3,
        "detail_json": json.dumps({"message": "502 Bad Gateway", "ok": False, "trigger": "credential_patrol"},
                                  ensure_ascii=False),
        "started_at": "2026-12-26T09:00:00", "finished_at": "2026-12-26T09:05:00"})

    out = cred_renew_stats.collect(days=7, now=NOW)
    assert out["totals"]["attempts"] == 1 and out["totals"]["legacy_attempts"] == 1
    row = account_row(out, aid)
    assert row["attempts"] == 1 and row["success_rate"] == 0.0
    assert row["top_codes"][0]["reason"] == checkin_failure_reason.REASON_GATEWAY_5XX
    assert row["last_failure"]["at"] == "2026-12-26T09:05:00"
    assert any(kind == "legacy" for kind, _ in out["notes"])

    markdown = cred_renew_stats.render_markdown(out)
    assert "老记录" in markdown and "老" in markdown
    assert "按当日最后一次结果各计 1 次" in markdown
