"""条目 1/2：`point_ledgers`（仅 ref_id != ''）与 `checkin_records` 的可选回填。

覆盖：默认 dry-run 不写库 / 只处理非空 ref / 同天然键合并（属主行优先、attempts 取大、detail 取更完整、
时间取更早）/ 跳过账号已删与账号无主 / owner 作用域内整步跳过 / 幂等第二次不写审计 /
跑前跑后 owner_zero_census() 对比（point_ledgers 下降、ref_id = '' 仍在、notifications 不变）/
CLI 默认 dry-run 且不跑 init_db、--apply 才写库 / 预检报告给出回填机会。

设计：docs/superpowers/specs/2026-12-25-ledger-checkin-backfill-design.md
"""
import json
import os
from datetime import timedelta
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import cli, config, db
from app.db import init_db, reset_data
from app.services import multi_switch_preflight as preflight

OWNER = 7
LEDGER_AUDIT = "legacy_ledger_backfill"
CHECKIN_AUDIT = "legacy_checkin_backfill"


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    yield
    reset_data()


def _insert(table: str, row: dict) -> int:
    cols = ", ".join(row)
    marks = ", ".join("?" * len(row))
    return int(db.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values())).lastrowid)


def _account(owner: int, alias: str = "甲账号") -> int:
    account_id = db.insert("accounts", {"platform": "demo", "alias": alias, "status": "active",
                                        "created_at": db.now(), "credential_ref": ""})
    db.update("accounts", account_id, {"owner_id": owner})
    return account_id


def _day(offset: int) -> str:
    return (config.today() + timedelta(days=offset)).isoformat()


def _ledger(account_id: int, owner: int, *, ref: str, change: int = 10, balance_after: int = 100,
            reason: str = "signin", note: str = "", ts: str = "2026-12-20T09:00:00") -> int:
    return _insert("point_ledgers", {"account_id": account_id, "ts": ts, "change": change,
                                     "balance_after": balance_after, "reason": reason, "ref_id": ref,
                                     "note": note, "owner_id": owner})


def _checkin(account_id: int, owner: int, *, day: str, result: str = "ok", gained: int = 10,
             attempts: int = 1, detail: str = '{"a": 1}', started: str = "2026-12-20T10:00:00",
             finished: str = "2026-12-20T10:05:00", code: str = "", channel: str = "") -> int:
    return _insert("checkin_records", {"account_id": account_id, "checkin_date": day, "result": result,
                                       "gained_points": gained, "points_before": 0, "points_after": gained,
                                       "streak_days": 1, "detail_json": detail, "started_at": started,
                                       "finished_at": finished, "attempts": attempts, "code": code,
                                       "channel": channel, "owner_id": owner})


def _owners(table: str) -> dict[int, int]:
    return {int(r["id"]): int(r["owner_id"]) for r in db.all(f"SELECT id, owner_id FROM {table} ORDER BY id")}


def _owners_raw(table: str) -> dict[int, int]:
    """绕过 owner 重写读全量（作用域内 db.all 会被过滤，看不到 0 号行）。"""
    rows = db.conn().execute(f"SELECT id, owner_id FROM {table} ORDER BY id").fetchall()
    return {int(r["id"]): int(r["owner_id"]) for r in rows}


def _audits(action: str) -> list:
    return db.all("SELECT * FROM audit_logs WHERE action = ? ORDER BY id", (action,))


def _legacy_checkin_shape() -> None:
    """把 checkin_records 换成「不带 UNIQUE(account_id, checkin_date)」的老库形态：同键两份才能并存。"""
    db.execute("ALTER TABLE checkin_records RENAME TO checkin_records__old")
    db.execute("CREATE TABLE checkin_records (id INTEGER PRIMARY KEY AUTOINCREMENT, "
               "account_id INTEGER NOT NULL REFERENCES accounts(id), checkin_date DATE NOT NULL, "
               "result TEXT NOT NULL, gained_points INTEGER NOT NULL DEFAULT 0, "
               "points_before INTEGER NOT NULL DEFAULT 0, points_after INTEGER NOT NULL DEFAULT 0, "
               "streak_days INTEGER NOT NULL DEFAULT 0, detail_json TEXT, started_at DATETIME, "
               "finished_at DATETIME, attempts INTEGER NOT NULL DEFAULT 1, code TEXT NOT NULL DEFAULT '', "
               "channel TEXT NOT NULL DEFAULT '', owner_id INTEGER NOT NULL DEFAULT 0)")
    db.execute("DROP TABLE checkin_records__old")


def _restore_checkin_table() -> None:
    """还原标准表结构（含唯一键与索引），否则共享测试库会被换形状污染后面的用例。"""
    db.execute("DROP TABLE IF EXISTS checkin_records")
    db.conn().executescript(db.SCHEMA)


def test_ledger_dry_run_reports_without_writing():
    """默认 dry-run：只报数，不改归属、不写审计。"""
    account_id = _account(OWNER)
    movable = _ledger(account_id, 0, ref="signin:1:2026-12-20")
    _ledger(account_id, 0, ref="", note="无天然键")

    result = db.run_optional_backfill("point_ledgers")

    assert result["apply"] is False and result["changed"] is False
    assert result["candidates"] == 2
    assert result["backfilled"] == 1 and result["merged"] == 0
    assert result["skipped_no_ref"] == 1
    assert _owners("point_ledgers") == {movable: 0, movable + 1: 0}
    assert _audits(LEDGER_AUDIT) == []


def test_ledger_backfill_only_moves_non_empty_ref():
    """ref_id != '' 的行归给账号属主；ref_id = '' 的行一行不动。"""
    account_id = _account(OWNER)
    movable = _ledger(account_id, 0, ref="signin:1:2026-12-20")
    empty_ref = _ledger(account_id, 0, ref="", note="旧版本行")

    result = db.run_optional_backfill("point_ledgers", apply=True)

    assert result["changed"] is True and result["backfilled"] == 1 and result["skipped_no_ref"] == 1
    assert _owners("point_ledgers") == {movable: OWNER, empty_ref: 0}
    row = db.one("SELECT * FROM point_ledgers WHERE id = ?", (empty_ref,))
    assert row["note"] == "旧版本行" and str(row["ts"]) == "2026-12-20T09:00:00"
    assert len(_audits(LEDGER_AUDIT)) == 1


def test_ledger_backfill_merges_same_ref_twin():
    """同 (account_id, ref_id) 已有属主行：合并进属主行、删 0 号行，被删 id 进审计。"""
    account_id = _account(OWNER)
    orphan = _ledger(account_id, 0, ref="signin:1:2026-12-20", ts="2026-12-20T08:00:00", note="第一次")
    keep = _ledger(account_id, OWNER, ref="signin:1:2026-12-20", ts="2026-12-20T09:30:00",
                   change=50, balance_after=123, note="")

    result = db.run_optional_backfill("point_ledgers", apply=True)

    assert result["merged"] == 1 and result["merged_ids"] == [orphan]
    rows = db.all("SELECT * FROM point_ledgers ORDER BY id")
    assert [int(r["id"]) for r in rows] == [keep]
    merged = rows[0]
    assert int(merged["owner_id"]) == OWNER
    assert int(merged["change"]) == 50 and int(merged["balance_after"]) == 123   # 属主行数值是当前口径
    assert str(merged["ts"]) == "2026-12-20T08:00:00"                            # 更早的发生时间
    assert merged["note"] == "第一次"                                            # 属主行为空才用 0 号行
    detail = json.loads(_audits(LEDGER_AUDIT)[0]["detail"])
    assert detail["table"] == "point_ledgers" and detail["merged_ids"] == [orphan]


def test_ledger_dry_run_predicts_duplicates_inside_zero_rows():
    """0 号行内部同 ref 重复：dry-run 的转移/合并分解必须与 apply 完全一致（否则报数会骗人）。"""
    account_id = _account(OWNER)
    first = _ledger(account_id, 0, ref="signin:1:2026-12-20", ts="2026-12-20T08:00:00")
    second = _ledger(account_id, 0, ref="signin:1:2026-12-20", ts="2026-12-20T09:00:00")

    dry = db.run_optional_backfill("point_ledgers")
    assert dry["backfilled"] == 1 and dry["merged"] == 1 and dry["merged_ids"] == [second]

    applied = db.run_optional_backfill("point_ledgers", apply=True)
    assert (applied["backfilled"], applied["merged"]) == (dry["backfilled"], dry["merged"])
    rows = db.all("SELECT * FROM point_ledgers ORDER BY id")
    assert [int(r["id"]) for r in rows] == [first]
    assert int(rows[0]["owner_id"]) == OWNER and str(rows[0]["ts"]) == "2026-12-20T08:00:00"


def test_ledger_backfill_skips_missing_and_unowned_accounts():
    """账号已删 / 账号仍无主：行原地保留，只在统计里计数。"""
    good = _account(OWNER, "有属主账号")
    unowned = _account(0, "无主账号")
    good_row = _ledger(good, 0, ref="signin:good:2026-12-20")
    unowned_row = _ledger(unowned, 0, ref="signin:unowned:2026-12-20")
    conn = db.conn()
    conn.execute("PRAGMA foreign_keys = OFF")
    gone_row = _ledger(999_999, 0, ref="signin:gone:2026-12-20")
    conn.execute("PRAGMA foreign_keys = ON")

    result = db.run_optional_backfill("point_ledgers", apply=True)

    assert result["backfilled"] == 1
    assert result["no_owner"] == 1 and result["no_owner_ids"] == [unowned_row]
    assert result["no_account"] == 1 and result["no_account_ids"] == [gone_row]
    assert _owners("point_ledgers") == {good_row: OWNER, unowned_row: 0, gone_row: 0}


def test_ledger_backfill_is_idempotent():
    """第二次 apply：候选为空 → 不改数据、不写审计。"""
    account_id = _account(OWNER)
    _ledger(account_id, 0, ref="signin:1:2026-12-20")

    assert db.run_optional_backfill("point_ledgers", apply=True)["changed"] is True
    before = _owners("point_ledgers")
    audits_before = len(_audits(LEDGER_AUDIT))

    result = db.run_optional_backfill("point_ledgers", apply=True)

    assert result["changed"] is False and result["candidates"] == 0
    assert _owners("point_ledgers") == before
    assert len(_audits(LEDGER_AUDIT)) == audits_before == 1


def test_ledger_backfill_skipped_inside_owner_scope():
    """owner 作用域内整步跳过：db_scope 会给 UPDATE 补 owner 条件，可能静默改 0 行。"""
    account_id = _account(OWNER)
    row = _ledger(account_id, 0, ref="signin:1:2026-12-20")

    with db.owner_scope(OWNER, write_owner=OWNER):
        result = db.run_optional_backfill("point_ledgers", apply=True)
        assert result["skipped"] == "owner_scope" and result["changed"] is False
        assert _owners_raw("point_ledgers") == {row: 0}

    assert db.run_optional_backfill("point_ledgers", apply=True)["changed"] is True
    assert _owners("point_ledgers") == {row: OWNER}


def test_checkin_backfill_merges_conflict_columns():
    """同 (account_id, checkin_date) 冲突：属主行优先、attempts 取大、detail 取更完整、时间取更早。"""
    account_id = _account(OWNER)
    day = _day(-1)
    try:
        _legacy_checkin_shape()
        orphan = _checkin(account_id, 0, day=day, gained=30, attempts=5,
                          detail='{"a": 1, "b": 2, "c": 3}', started="2026-12-20T08:00:00",
                          finished="2026-12-20T08:07:00", code="ok", channel="cdp")
        keep = _checkin(account_id, OWNER, day=day, gained=100, attempts=2, detail='{"a": 1}',
                        started="2026-12-20T10:00:00", finished="2026-12-20T10:05:00")

        result = db.run_optional_backfill("checkin_records", apply=True)

        assert result["merged"] == 1 and result["merged_ids"] == [orphan]
        rows = db.all("SELECT * FROM checkin_records ORDER BY id")
        assert [int(r["id"]) for r in rows] == [keep]
        merged = rows[0]
        assert int(merged["owner_id"]) == OWNER
        assert int(merged["gained_points"]) == 100                  # 属主行优先
        assert int(merged["attempts"]) == 5                         # 取较大者
        assert json.loads(merged["detail_json"]) == {"a": 1, "b": 2, "c": 3}
        assert str(merged["started_at"]) == "2026-12-20T08:00:00"   # 更早
        assert str(merged["finished_at"]) == "2026-12-20T08:07:00"  # 更早
        assert merged["code"] == "ok" and merged["channel"] == "cdp"
        detail = json.loads(_audits(CHECKIN_AUDIT)[0]["detail"])
        assert detail["table"] == "checkin_records" and detail["merged_ids"] == [orphan]
    finally:
        _restore_checkin_table()


def test_checkin_backfill_dry_run_and_idempotent():
    """dry-run 不写；apply 后第二次不再改动、不写审计。"""
    account_id = _account(OWNER)
    day = _day(-2)
    row = _checkin(account_id, 0, day=day)

    dry = db.run_optional_backfill("checkin_records")
    assert dry["apply"] is False and dry["backfilled"] == 1 and dry["changed"] is False
    assert _owners("checkin_records") == {row: 0}
    assert _audits(CHECKIN_AUDIT) == []

    assert db.run_optional_backfill("checkin_records", apply=True)["changed"] is True
    assert _owners("checkin_records") == {row: OWNER}
    assert len(_audits(CHECKIN_AUDIT)) == 1

    again = db.run_optional_backfill("checkin_records", apply=True)
    assert again["changed"] is False and again["candidates"] == 0
    assert len(_audits(CHECKIN_AUDIT)) == 1


def test_checkin_backfill_tolerates_broken_detail_json():
    """detail_json 解析不了不抛错：只有一边能解析就用能解析的，都不能就保留属主行原样。"""
    account_id = _account(OWNER)
    try:
        _legacy_checkin_shape()
        keep_a = _checkin(account_id, OWNER, day=_day(-3), detail='{"a": 1}')
        _checkin(account_id, 0, day=_day(-3), detail="not json")
        keep_b = _checkin(account_id, OWNER, day=_day(-4), detail="broken")
        _checkin(account_id, 0, day=_day(-4), detail='{"x": 9}')

        result = db.run_optional_backfill("checkin_records", apply=True)

        assert result["merged"] == 2
        rows = {int(r["id"]): r for r in db.all("SELECT * FROM checkin_records ORDER BY id")}
        assert rows[keep_a]["detail_json"] == '{"a": 1}'       # 0 号行解析不了 → 保留属主行原样
        assert rows[keep_b]["detail_json"] == '{"x": 9}'       # 属主行解析不了 → 用 0 号行那份
    finally:
        _restore_checkin_table()


def test_optional_backfill_rejects_unknown_table():
    with pytest.raises(ValueError):
        db.run_optional_backfill("notifications")


def test_census_drops_by_backfilled_rows_and_keeps_empty_ref():
    """跑前/跑后 owner_zero_census() 对比：两张表下降、ref_id = '' 仍在、notifications 不变。"""
    account_id = _account(OWNER)
    _ledger(account_id, 0, ref="signin:1:2026-12-20")
    _ledger(account_id, 0, ref="adjust:1:2026-12-20:1:1")
    _ledger(account_id, 0, ref="", note="没有天然键")
    _checkin(account_id, 0, day=_day(-1))
    _checkin(account_id, 0, day=_day(-2))
    _insert("notifications", {"channel": "webhook", "title": "日报", "payload": "{}", "owner_id": 0})

    before = db.owner_zero_census()["tables"]
    assert before["point_ledgers"] == 3 and before["checkin_records"] == 2
    assert before["notifications"] == 1

    db.run_optional_backfill("point_ledgers", apply=True)
    db.run_optional_backfill("checkin_records", apply=True)

    after = db.owner_zero_census()["tables"]
    assert after["point_ledgers"] == 1          # 只剩 ref_id = '' 的那一行
    assert after["checkin_records"] == 0
    assert after["notifications"] == 1          # 通知不回填
    remaining = db.all("SELECT ref_id, owner_id FROM point_ledgers ORDER BY id")
    assert len(remaining) == 3                                      # 已回填行只改归属，不删
    assert [r["ref_id"] for r in remaining if int(r["owner_id"]) == 0] == [""]


def test_cli_dry_run_does_not_write_and_skips_init_db(monkeypatch, capsys):
    """CLI 默认 dry-run：不写库、不跑 init_db()；--apply 才落归属。"""
    account_id = _account(OWNER)
    row = _ledger(account_id, 0, ref="signin:1:2026-12-20")

    def boom():
        raise AssertionError("backfill-legacy 默认 dry-run 不应跑 init_db/migrate")

    monkeypatch.setattr(db, "migrate", boom)
    rc = cli.main(["backfill-legacy", "--step", "point_ledgers", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert payload["apply"] is False
    assert payload["steps"]["point_ledgers"]["backfilled"] == 1
    assert _owners("point_ledgers") == {row: 0}
    assert _audits(LEDGER_AUDIT) == []

    monkeypatch.undo()
    rc = cli.main(["backfill-legacy", "--step", "point_ledgers", "--apply", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 0 and payload["apply"] is True
    assert _owners("point_ledgers") == {row: OWNER}
    assert len(_audits(LEDGER_AUDIT)) == 1


def test_cli_backfill_text_output_reports_dry_run(capsys):
    account_id = _account(OWNER)
    _ledger(account_id, 0, ref="signin:1:2026-12-20")

    rc = cli.main(["backfill-legacy", "--step", "all"])
    out = capsys.readouterr().out

    assert rc == 0
    assert "dry-run" in out and "point_ledgers" in out and "checkin_records" in out


def test_cli_backfill_missing_database(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "nope.db")
    rc = cli.main(["backfill-legacy"])
    out = capsys.readouterr().out

    assert rc == 2
    assert "找不到数据库" in out
    assert not (tmp_path / "nope.db").exists()      # 不允许顺手建一个空库


def test_preflight_reports_optional_backfill_opportunities():
    """预检报告要能回答「这两张表还有多少可回填、跑完哪几个数字会变」。"""
    account_id = _account(OWNER)
    _ledger(account_id, 0, ref="signin:1:2026-12-20")
    _ledger(account_id, 0, ref="")
    _checkin(account_id, 0, day=_day(-1))

    report = preflight.report()
    section = report["optional_backfill"]["tables"]
    assert section["point_ledgers"]["owner_zero"] == 2
    assert section["point_ledgers"]["backfillable"] == 1
    assert section["point_ledgers"]["skipped_no_ref"] == 1
    assert section["checkin_records"]["owner_zero"] == 1
    assert section["checkin_records"]["backfillable"] == 1

    text = preflight.render(report)
    assert "可选回填" in text and "backfill-legacy" in text
