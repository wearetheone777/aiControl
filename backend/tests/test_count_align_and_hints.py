"""2026-12-26 批：计数口径对齐 + 多账号 assign-owner 提示 + 一处误判修复。

条目 1：db.optional_backfill_pending() 的 conflicts 把「并入已有属主行」与「同批互并」挤成一个数，
        与 db.run_optional_backfill 的 merged / same_batch_dup 三分口径对不上。这里锁定三分不变量，
        并锁「总数与同库真跑 dry-run 逐项相等」「与 preflight-multi 第五节同口径」。
条目 2：多账号 assign-owner 的命令级退出码是各账号码的最严重值，审计里却是逐账号的，CLI 文本要说清。
条目 3：doctor 的通知渠道检查「读失败」被当成「没配置」并出两条同 key 检查项。

设计：docs/superpowers/specs/2026-12-26-count-align-and-hints-design.md
"""
import json
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import cli, db
from app.db import init_db, reset_data
from app.services import doctor, notifier
from app.services import multi_switch_preflight as preflight

OWNER = 7


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _insert(table: str, row: dict) -> int:
    cols = ", ".join(row)
    marks = ", ".join("?" * len(row))
    return int(db.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values())).lastrowid)


def _account(owner: int = 0, alias: str = "账号") -> int:
    return _insert("accounts", {"platform": "demo", "alias": alias, "status": "active",
                                "created_at": db.now(), "credential_ref": "", "owner_id": owner})


def _user(username: str = "alice") -> int:
    return _insert("users", {"username": username, "salt": "s", "password_hash": "x", "role": "admin",
                             "owner_id": 0, "created_at": db.now()})


def _ledger(account_id: int, owner: int = 0, ref: str = "signin:1:2026-12-25") -> int:
    return _insert("point_ledgers", {"account_id": account_id, "ts": "2026-12-25T09:00:00", "change": 5,
                                     "balance_after": 5, "reason": "signin", "ref_id": ref, "note": "",
                                     "owner_id": owner})


def _seed_merge_into_owner() -> int:
    """形态 A：1 条 0 号行，属主名下已有同天然键行 → 只能并进已有属主行。"""
    account = _account(OWNER, "A")
    _ledger(account, OWNER, "signin:A")
    _ledger(account, 0, "signin:A")
    return account


def _seed_same_batch_two() -> int:
    """形态 B：2 条同键 0 号行、属主名下没有 → 1 条转走 + 1 条同批互并。"""
    account = _account(OWNER, "B")
    _ledger(account, 0, "signin:B")
    _ledger(account, 0, "signin:B")
    return account


def _seed_same_batch_three() -> int:
    """形态 C：3 条同键 0 号行 → 1 条转走 + 2 条同批互并。"""
    account = _account(OWNER, "C")
    for _ in range(3):
        _ledger(account, 0, "signin:C")
    return account


def _seed_three_with_owner_row() -> int:
    """形态 D：3 条同键 0 号行 + 已有的属主行 → 3 条全部并进已有属主行，同批互并为 0。

    这条最容易写错：若把「有属主行」的 0 号行也记成载体，第 2/3 条会被误记成同批互并。
    """
    account = _account(OWNER, "D")
    _ledger(account, OWNER, "signin:D")
    for _ in range(3):
        _ledger(account, 0, "signin:D")
    return account


def _split() -> dict:
    pend = db.optional_backfill_pending()["tables"]["point_ledgers"]
    dry = db.run_optional_backfill("point_ledgers", apply=False)
    return {"pend": pend, "dry": dry}


# ── 条目 1：三种（四种）形态的实测计数 ────────────────────────────────────────
def test_shape_merge_into_existing_owner_row():
    _seed_merge_into_owner()
    got = _split()
    assert (got["dry"]["backfilled"], got["dry"]["merged"], got["dry"]["same_batch_dup"]) == (0, 1, 0)
    assert got["pend"]["collectable"] == 1
    assert got["pend"]["backfilled"] == 0
    assert got["pend"]["merged_into_owner"] == 1
    assert got["pend"]["same_batch_dup"] == 0
    assert got["pend"]["conflicts"] == 1


def test_shape_same_batch_two_rows():
    _seed_same_batch_two()
    got = _split()
    assert (got["dry"]["backfilled"], got["dry"]["merged"], got["dry"]["same_batch_dup"]) == (1, 1, 1)
    assert got["pend"]["collectable"] == 2
    assert got["pend"]["backfilled"] == 1
    assert got["pend"]["merged_into_owner"] == 0
    assert got["pend"]["same_batch_dup"] == 1
    assert got["pend"]["conflicts"] == 1


def test_shape_same_batch_three_rows():
    _seed_same_batch_three()
    got = _split()
    assert (got["dry"]["backfilled"], got["dry"]["merged"], got["dry"]["same_batch_dup"]) == (1, 2, 2)
    assert got["pend"]["collectable"] == 3
    assert got["pend"]["backfilled"] == 1
    assert got["pend"]["merged_into_owner"] == 0
    assert got["pend"]["same_batch_dup"] == 2
    assert got["pend"]["conflicts"] == 2


def test_shape_three_rows_with_existing_owner_row_are_not_same_batch():
    _seed_three_with_owner_row()
    got = _split()
    assert (got["dry"]["backfilled"], got["dry"]["merged"], got["dry"]["same_batch_dup"]) == (0, 3, 0)
    assert got["pend"]["collectable"] == 3
    assert got["pend"]["backfilled"] == 0
    assert got["pend"]["merged_into_owner"] == 3
    assert got["pend"]["same_batch_dup"] == 0
    assert got["pend"]["conflicts"] == 3


def test_pending_totals_equal_dry_run_on_mixed_db():
    """四种形态同库存：conflicts 仍是合计（与真跑 merged 相等），三项分解逐项相等。"""
    _seed_merge_into_owner()
    _seed_same_batch_two()
    _seed_same_batch_three()
    _seed_three_with_owner_row()
    pend = db.optional_backfill_pending()
    dry = db.run_optional_backfill("point_ledgers", apply=False)

    assert (dry["backfilled"], dry["merged"], dry["same_batch_dup"]) == (2, 7, 3)
    info = pend["tables"]["point_ledgers"]
    assert info["candidates"] == 9
    assert info["collectable"] == 9
    assert info["conflicts"] == dry["merged"] == 7           # 语义不变：合计
    assert info["same_batch_dup"] == dry["same_batch_dup"] == 3
    assert info["merged_into_owner"] == dry["merged"] - dry["same_batch_dup"] == 4
    assert info["backfilled"] == dry["backfilled"] == 2
    # 合计与逐表两个层级都要满足两条不变量
    for level in (info, pend):
        assert level["conflicts"] == level["merged_into_owner"] + level["same_batch_dup"]
        assert level["collectable"] == (level["backfilled"] + level["merged_into_owner"]
                                        + level["same_batch_dup"])


def test_pending_ignores_rows_that_cannot_be_backfilled():
    """无天然键 / 账号已删 / 账号仍无主的行不进任何一桶（口径与真跑一致）。"""
    owned = _account(OWNER, "甲")
    unowned = _account(0, "乙")
    _ledger(owned, 0, ref="")                 # 无天然键
    _ledger(unowned, 0, ref="signin:u")       # 账号仍无主
    _ledger(unowned, 0, ref="signin:u")       # 同上，不因同键算成同批互并
    _ledger(owned, 0, ref="signin:ok")        # 唯一可转走

    pend = db.optional_backfill_pending()["tables"]["point_ledgers"]
    dry = db.run_optional_backfill("point_ledgers", apply=False)

    assert pend["skipped_no_ref"] == 1
    assert pend["no_owner"] == 2
    assert pend["collectable"] == 1
    assert (pend["backfilled"], pend["merged_into_owner"], pend["same_batch_dup"]) == (1, 0, 0)
    assert pend["conflicts"] == 0
    assert (dry["backfilled"], dry["merged"], dry["same_batch_dup"]) == (1, 0, 0)


def test_pending_agrees_with_preflight_fifth_section():
    """预检第五节早就是三分口径：它与 db 的只读计数必须逐项相等。"""
    _seed_merge_into_owner()
    _seed_same_batch_three()
    rep = preflight.report()["optional_backfill"]
    pend = db.optional_backfill_pending()
    info = pend["tables"]["point_ledgers"]

    assert info["merged_into_owner"] == rep["conflicts"] == 1
    assert info["same_batch_dup"] == rep["same_batch_dup"] == 2
    assert info["collectable"] == rep["backfillable"] == 4
    assert info["conflicts"] == rep["conflicts"] + rep["same_batch_dup"] == 3


# ── 条目 1：文本口径 ─────────────────────────────────────────────────────────
def _migration_item() -> dict:
    report = doctor.run(include_host=False)
    return next(item for item in report["checks"] if item["key"] == "migration")


def test_doctor_migration_message_splits_the_two_kinds_of_merge():
    _seed_merge_into_owner()
    _seed_same_batch_two()
    item = _migration_item()

    assert item["level"] == "warn"
    assert "可被回填收掉" in item["message"]          # 既有子串不动
    assert "并入已有属主行" in item["message"]
    assert "同批互并" in item["message"]


def test_doctor_next_step_reports_same_batch_without_sending_user_to_preflight():
    _seed_merge_into_owner()
    _seed_same_batch_two()
    steps = doctor.run(include_host=False)["next_steps"]
    step = next(s for s in steps if s["key"] == "backfill_optional")

    assert "可转移 1" in step["expect"] and "合并 2" in step["expect"]   # 既有口径保留
    assert "并入已有属主行 1" in step["expect"]
    assert "同批互并 1" in step["expect"]
    assert "第五节" not in step["expect"]


# ── 条目 2：多账号 assign-owner 的码差异提示 ─────────────────────────────────
def test_assign_owner_multi_account_prints_code_split(capsys):
    """多账号码分布提示：用业务性跳过（回收站账号未带 --include-deleted，码 1）+ 正常账号（码 0）锁文案。
    账号引用写错（不存在/歧义）自本批起是参数错码 4，不再用「不存在的号」制造码 1。"""
    owner_id = _user()
    first = _account(0, "甲账号")
    trashed = _insert("accounts", {"platform": "demo", "alias": "回收站账号", "status": "deleted",
                                   "created_at": db.now(), "credential_ref": "", "owner_id": 0,
                                   "deleted_at": db.now(), "deleted_prev_status": "active"})
    code = cli.main(["assign-owner", "--account", str(first), "--account", str(trashed),
                     "--owner", str(owner_id)])
    out = capsys.readouterr().out

    assert code == cli.EXIT_SKIPPED                       # max(0, 1)
    assert "本次共 2 个账号" in out
    assert "码 1 的 1 个" in out and "码 0 的 1 个" in out
    assert "account_owner_assign" in out and "detail.exit_code" in out


def test_assign_owner_multi_account_apply_wording(capsys):
    owner_id = _user()
    first = _account(0, "甲账号")
    trashed = _insert("accounts", {"platform": "demo", "alias": "回收站账号", "status": "deleted",
                                   "created_at": db.now(), "credential_ref": "", "owner_id": 0,
                                   "deleted_at": db.now(), "deleted_prev_status": "active"})
    code = cli.main(["assign-owner", "--account", str(first), "--account", str(trashed),
                     "--owner", str(owner_id), "--apply"])
    out = capsys.readouterr().out

    assert code == cli.EXIT_SKIPPED
    assert "本次共 2 个账号" in out
    assert "改动过的账号各一条 account_owner_assign" in out


def test_assign_owner_single_account_keeps_output_quiet(capsys):
    owner_id = _user()
    first = _account(0, "甲账号")
    assert cli.main(["assign-owner", "--account", str(first), "--owner", str(owner_id)]) == cli.EXIT_OK
    assert "本次共" not in capsys.readouterr().out


def test_assign_owner_json_structure_unchanged(capsys):
    """--json 顶层自本批起按契约新增 exit_codes / exit_code_meaning（标注退出码 4），
    其余既有键（apply / exit_code / results）与单账号摊平结构不变；results 项不加新键。"""
    owner_id = _user()
    first = _account(0, "甲账号")
    code = cli.main(["assign-owner", "--account", str(first), "--account", "不存在的号",
                     "--owner", str(owner_id), "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert code == cli.EXIT_INVALID_ARG == 4     # 账号引用不存在属参数错
    assert set(payload) == {"apply", "exit_code", "exit_code_meaning", "exit_codes", "results"}
    assert "4" in payload["exit_codes"]
    base = set(db.assign_owner_result(False))
    for item in payload["results"]:
        assert set(item) - base == {"account_ref"}
    assert "本次共" not in json.dumps(payload, ensure_ascii=False)


# ── 条目 3：通知渠道「读失败」不是「没配置」 ─────────────────────────────────
def _notify_items() -> list[dict]:
    return [item for item in doctor.run(include_host=False)["checks"] if item["key"] == "notify"]


def test_notify_read_failure_is_one_item_and_not_reported_as_none_configured(monkeypatch):
    def boom():
        raise KeyError("smtp_password")

    monkeypatch.setattr(notifier.CHANNELS[0], "configured", boom)
    items = _notify_items()

    assert len(items) == 1, [item["message"] for item in items]
    assert "配置读取失败" in items[0]["message"]
    assert "没有配置任何通知渠道" not in items[0]["message"]
    assert notifier.CHANNELS[0].name in items[0]["message"]
    assert "不代表没配置" in items[0]["message"]


def test_notify_all_channels_read_failure_keeps_single_item(monkeypatch):
    def boom():
        raise RuntimeError("配置读不出来")

    for channel in notifier.CHANNELS:
        monkeypatch.setattr(channel, "configured", boom)
    items = _notify_items()

    assert len(items) == 1, [item["message"] for item in items]
    assert "配置读取失败" in items[0]["message"]
    assert "没有配置任何通知渠道" not in items[0]["message"]


def test_notify_genuinely_unconfigured_still_says_so(monkeypatch):
    """真没配（不是读不出来）时，既有那句话必须原样保留。"""
    for channel in notifier.CHANNELS:
        monkeypatch.setattr(channel, "configured", lambda: False)
    items = _notify_items()

    assert len(items) == 1
    assert items[0]["message"] == "没有配置任何通知渠道"
