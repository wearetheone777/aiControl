"""每日账目自检：可逐条查看的异常清单 + 单条幂等重算（先红后绿 + 反向验证）。

口径与 /api/credits/daily-audit 完全一致（audit_items.collect 直接复用 daily_audit），
五类问题：缺流水 / 差额超阈 / 重复入账 / 未知余额 / 迟到奖励未回扫。
全部本地回放，不联网、不打平台接口。

注意：本文件不自己设 AICTRL_DATA_DIR —— 同一个 pytest 进程里若各模块指向不同目录，
app.config.DATA_DIR 会被先导入的那个钉死，后续模块写库直接 FOREIGN KEY 失败（已踩过）。
数据目录由 conftest 兜底到 tests/.testdata（隔离工作树里的那一份）。
"""
import json
from datetime import timedelta

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.main import app
from app.services import audit_items, credit_service


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def today() -> str:
    return config.today().isoformat()


def yesterday() -> str:
    return (config.today() - timedelta(days=1)).isoformat()


def add(alias: str) -> int:
    return db.insert("accounts", {"platform": "trae", "alias": alias, "status": "active",
                                  "credential_ref": "", "created_at": db.now()})


def snap(aid: int, day: str, balance: int, source: str = "reported") -> None:
    db.insert("balance_snapshots", {"account_id": aid, "day": day, "balance": balance,
                                    "source": source, "ts": day + "T06:00:00"})


def sample(aid: int, day: str, hhmm: str, balance: int) -> None:
    ts = f"{day}T{hhmm}:00"
    db.insert("balance_samples", {"account_id": aid, "ts": ts, "bucket": ts[:14] + "00:00",
                                  "balance": balance, "source": "reported"})


def ledger(aid: int, day: str, change: int, balance_after: int, reason: str = "signin", ref: str = "",
           hour: str = "09") -> int:
    return db.insert("point_ledgers", {"account_id": aid, "ts": f"{day}T{hour}:00:00", "change": change,
                                       "balance_after": balance_after, "reason": reason,
                                       "ref_id": ref, "note": ""})


def rec_row(aid: int, day: str, result: str = "ok", gained: int = 0, before: int = 0, after: int = 0,
            known: bool = True) -> int:
    detail = {"points_after_known": known, "points_after_basis": "reported" if known else "unknown"}
    if not known:
        detail["points_unknown_reason"] = "平台未返回余额，实时余额接口也没取到"
    return db.insert("checkin_records", {
        "account_id": aid, "checkin_date": day, "result": result, "gained_points": gained,
        "points_before": before, "points_after": after, "streak_days": 1,
        "detail_json": json.dumps(detail), "started_at": day + "T09:00:00",
        "finished_at": day + "T09:00:05", "attempts": 1, "code": "", "channel": "http"})


def ledger_rows(aid: int | None = None) -> list:
    sql = "SELECT * FROM point_ledgers" + (" WHERE account_id = ?" if aid else "") + " ORDER BY id"
    return db.all(sql, (aid,) if aid else ())


def items_of(out: dict, kind: str) -> list[dict]:
    return [it for it in out["items"] if it["kind"] == kind]


# ------------------------------------------------------------------ ① 清单能区分五类并带建议动作
def test_collect_distinguishes_five_kinds_and_carries_advice():
    day, prev = today(), yesterday()
    # 1) 缺流水：平台余额 +100，本地一笔流水都没有，也没有当天签到记录
    a1 = add("缺流水号")
    snap(a1, prev, 100); snap(a1, day, 200)
    # 2) 差额超阈：本地 +30，平台 +50
    a2 = add("差额号")
    snap(a2, prev, 100); snap(a2, day, 150)
    ledger(a2, day, 30, 130, ref=f"signin:{a2}:{day}")
    # 3) 重复入账：同一 ref_id 落在同一天两次
    a3 = add("重复号")
    snap(a3, prev, 200); snap(a3, day, 200)
    ledger(a3, day, 50, 250, ref=f"signin:{a3}:{day}")
    ledger(a3, day, 50, 250, ref=f"signin:{a3}:{day}", hour="10")
    # 4) 未知余额：当天有快照，前一天没有 → 判不了，不能当 0
    a4 = add("未知号")
    snap(a4, day, 42)
    # 5) 迟到奖励未回扫：平台从 1000 涨到 1300，记录却是「已签 +0」，采样同时看到基线与到账量
    a5 = add("迟到号")
    snap(a5, prev, 1000, source="balance_api"); snap(a5, day, 1300, source="balance_api")
    sample(a5, day, "08:00", 1000); sample(a5, day, "09:30", 1300)
    rec_row(a5, day, result="already", gained=0, before=1000, after=1300)

    out = audit_items.collect(day, day)
    kinds = {it["kind"] for it in out["items"]}
    assert kinds == {"missing_ledger", "diff_over_threshold", "duplicate_ledger",
                     "unknown_balance", "late_reward_pending"}, kinds
    assert out["summary"]["by_kind"]["missing_ledger"] == 1
    assert out["summary"]["by_kind"]["late_reward_pending"] == 1
    for it in out["items"]:
        assert it["advice"] and it["title"] and it["date"] == day
        assert it["account_id"] and it["alias"]
        assert it["id"] == f"{it['kind']}@{it['account_id']}@{day}"
        assert "platform_delta" in it["evidence"] and "local_net" in it["evidence"]
    dup = items_of(out, "duplicate_ledger")[0]
    assert dup["evidence"]["duplicates"][0]["confidence"] == "confirmed"
    assert len(dup["evidence"]["duplicates"][0]["ledger_ids"]) == 2
    # 差额数值：缺流水号的差额 = 0 - 100
    assert items_of(out, "missing_ledger")[0]["diff"] == pytest.approx(-100)
    assert items_of(out, "diff_over_threshold")[0]["diff"] == pytest.approx(-20)


# ------------------------------------------------------------------ ② 重算补齐差额
def test_recalc_materializes_missing_ledger_and_clears_diff():
    day, prev = today(), yesterday()
    aid = add("已签但缺流水")
    snap(aid, prev, 1000); snap(aid, day, 1300)
    rec_row(aid, day, result="ok", gained=300, before=1000, after=1300)
    before_count = len(ledger_rows(aid))

    out = audit_items.collect(day, day)
    item = items_of(out, "missing_ledger")[0]
    res = audit_items.recalc(item["id"])

    assert res["result"] == "resolved" and res["changed"] is True
    assert res["before"]["diff"] == pytest.approx(-300) and res["after"]["diff"] == pytest.approx(0)
    rows = ledger_rows(aid)
    assert len(rows) == before_count + 1
    assert rows[-1]["change"] == 300 and rows[-1]["ref_id"] == f"signin:{aid}:{day}"
    assert rows[-1]["balance_after"] == 1300               # 写的是平台真值，不是 0
    assert audit_items.collect(day, day)["items"] == []


# ------------------------------------------------------------------ ③ 同一异常重算两次：幂等
def test_recalc_twice_adds_no_ledger_and_keeps_conclusion():
    day, prev = today(), yesterday()
    aid = add("幂等号")
    snap(aid, prev, 1000); snap(aid, day, 1300)
    rec_row(aid, day, result="ok", gained=300, before=1000, after=1300)
    item_id = f"missing_ledger@{aid}@{day}"

    first = audit_items.recalc(item_id)
    after_first = len(ledger_rows(aid))
    second = audit_items.recalc(item_id)

    assert first["changed"] is True and second["changed"] is False
    assert second["result"] in ("already_done", "resolved", "noop")
    assert len(ledger_rows(aid)) == after_first == 1
    assert second["after"]["diff"] == pytest.approx(0)
    # 插入层的幂等保护单独也要成立：直接连叫两次补记，只落一条（反向验证打的就是这里）
    other = add("幂等号-插入层")
    snap(other, prev, 500); snap(other, day, 800)
    rec_row(other, day, result="ok", gained=300, before=500, after=800)
    s1 = audit_items._materialize_missing_ledger(other, day)
    s2 = audit_items._materialize_missing_ledger(other, day)
    assert s1["status"] == "applied" and s2["status"] == "already"
    assert len(ledger_rows(other)) == 1


# ------------------------------------------------------------------ ④ 未知余额不写 0
def test_recalc_unknown_balance_keeps_unknown_and_writes_no_zero():
    day = today()
    aid = add("余额未知号")
    rec_row(aid, day, result="ok", gained=0, before=800, after=0, known=False)

    out = audit_items.collect(day, day)
    item = items_of(out, "unknown_balance")[0]
    assert item["evidence"]["today_balance"] is None
    res = audit_items.recalc(item["id"])

    assert res["result"] == "unknown" and res["changed"] is False
    assert db.all("SELECT * FROM balance_snapshots WHERE account_id = ?", (aid,)) == []
    assert db.scalar("SELECT COUNT(*) FROM balance_snapshots WHERE account_id = ? AND balance = 0", (aid,)) == 0
    assert audit_items.collect(day, day)["items"][0]["kind"] == "unknown_balance"


# ------------------------------------------------------------------ ⑤ done 的结论不被无理由改回
def test_recalc_does_not_flip_done_conclusion_without_real_diff():
    day, prev = today(), yesterday()
    aid = add("已判定 done")
    snap(aid, prev, 1000); snap(aid, day, 1300)
    rec_row(aid, day, result="ok", gained=300, before=1000, after=1300)
    ledger(aid, day, 300, 1300, ref=f"signin:{aid}:{day}")

    # 已经平了：清单里没有这一条，重算只能复核，不能写
    assert audit_items.collect(day, day)["items"] == []
    res = audit_items.recalc(f"missing_ledger@{aid}@{day}")
    assert res["result"] == "already_done" and res["changed"] is False
    assert len(ledger_rows(aid)) == 1
    assert credit_service.daily_audit(day, aid)["accounts"][0]["anomaly"] is False

    # 真出现差额（平台又少了 300）：重算不许再补一条流水，但要把真实差额写清
    db.update("balance_snapshots", db.one("SELECT id FROM balance_snapshots WHERE account_id = ? AND day = ?",
                                          (aid, day))["id"], {"balance": 1000})
    res2 = audit_items.recalc(f"missing_ledger@{aid}@{day}")
    assert res2["result"] in ("unresolved", "needs_review")
    assert res2["changed"] is False
    assert len(ledger_rows(aid)) == 1
    assert "300" in (res2["message"] or "") or "300" in (res2["reason"] or "")


# ------------------------------------------------------------------ ⑥ 重算失败有审计与原因
def test_recalc_failure_writes_audit_with_reason(monkeypatch):
    day, prev = today(), yesterday()
    aid = add("回扫失败号")
    snap(aid, prev, 1000); snap(aid, day, 1300)
    sample(aid, day, "08:00", 1000); sample(aid, day, "09:30", 1300)
    rec_row(aid, day, result="already", gained=0, before=1000, after=1300)

    def boom(*a, **kw):
        raise RuntimeError("账单接口 500")

    monkeypatch.setattr(audit_items.cs, "backfill_late_credit", boom)
    item = items_of(audit_items.collect(day, day), "late_reward_pending")[0]
    res = audit_items.recalc(item["id"])

    assert res["result"] == "error" and res["changed"] is False
    assert "账单接口 500" in res["reason"]
    hist = audit_items.history(item["id"])
    assert hist["count"] >= 1
    last = hist["events"][0]
    assert last["result"] == "error" and "账单接口 500" in last["reason"]
    assert db.one("SELECT * FROM audit_logs WHERE action = 'audit.recalc'") is not None
    # 失败没有留下半条流水
    assert ledger_rows(aid) == []


# ------------------------------------------------------------------ ⑦ 迟到奖励回扫后不再报异常
def test_late_reward_backfill_clears_late_pending_item():
    day, prev = today(), yesterday()
    aid = add("迟到已回扫号")
    snap(aid, prev, 1000, source="balance_api"); snap(aid, day, 1300, source="balance_api")
    sample(aid, day, "08:00", 1000); sample(aid, day, "09:30", 1300)
    rec_row(aid, day, result="already", gained=0, before=1000, after=1300)

    audit = credit_service.daily_audit(day, aid)
    row = audit["accounts"][0]
    assert row["late_pending"] is True and row["anomaly"] is False
    assert audit["summary"]["anomalies"] == 0 and audit["summary"]["late_pending"] == 1
    item = items_of(audit_items.collect(day, day), "late_reward_pending")[0]

    res = audit_items.recalc(item["id"])
    assert res["result"] == "resolved"
    after = credit_service.daily_audit(day, aid)
    assert after["accounts"][0]["anomaly"] is False
    assert after["accounts"][0]["late_pending"] is False
    assert after["accounts"][0]["diff"] == pytest.approx(0)
    assert audit_items.collect(day, day)["items"] == []


# ------------------------------------------------------------------ 接口契约（真实 JSON）
def test_api_list_and_recalc_contract():
    day, prev = today(), yesterday()
    aid = add("接口号")
    snap(aid, prev, 100); snap(aid, day, 200)
    with TestClient(app) as client:
        r = client.get(f"/api/credits/audit-items?date={day}")
        assert r.status_code == 200
        data = r.json()
        assert data["from"] == day and data["to"] == day
        item = data["items"][0]
        assert item["kind"] == "missing_ledger" and item["alias"] == "接口号"
        assert data["summary"]["by_kind"]["missing_ledger"] == 1
        rr = client.post(f"/api/credits/audit-items/recalc?item_id={item['id']}")
        assert rr.status_code == 200
        body = rr.json()
        assert body["result"] in ("unresolved", "resolved", "noop")
        assert "duration_ms" in body and "changed" in body
        assert client.get(f"/api/credits/audit-items?from={day}&to=bad").status_code == 422
        assert client.post("/api/credits/audit-items/recalc").status_code == 422
        hist = client.get(f"/api/credits/audit-items/history?item_id={item['id']}").json()
        assert hist["count"] >= 1 and hist["events"][0]["item_id"] == item["id"]
