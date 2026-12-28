"""条目 1：账号归属批量工具 assign-owner（切多用户的前置步骤）。

为什么需要它：回填（backfill-legacy / migrate 的四表回填）对每行的判定是「按 account_id 找账号，
账号 owner_id 是多少就归多少；账号自身 owner_id = 0 记 no_owner 跳过」。所以账号归属不落定，
回填就是空转；而只改 accounts.owner_id 又不会带着 checkin_records / point_ledgers 等子表走，
owner_scope 按各表自己的 owner_id 过滤，用户照样看不到自己的历史。

本文件锁定：默认 dry-run 一行不写 / --apply 一次改齐 accounts 与全部带 account_id 的归属表 /
幂等 / 跳过并解释（账号不存在、目标 user 不存在、owner=0、回收站、前缀歧义、天然键冲突）/
审计 account_owner_assign 与 _failed / 全局表不在其中 / CLI 子命令默认 dry-run 且不跑 init_db。

设计：docs/superpowers/specs/2026-12-25-assign-owner-batch-tool-design.md
"""
import json
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import cli, config, db
from app.db import init_db, reset_data

OWNER = 7
AUDIT_OK = "account_owner_assign"
AUDIT_FAIL = "account_owner_assign_failed"

# 归属跟账号走的表（口径：OWNED_TABLES ∩ 有 account_id 列），accounts 自身另算
EXPECTED_CHILD_TABLES = (
    "action_records", "account_profiles", "balance_samples", "balance_snapshots",
    "checkin_records", "cred_alerts", "gateway_usage", "lottery_records", "point_expiries",
    "point_ledgers", "qoder_rotations", "qwen_task_records", "xhx_task_records",
)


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


def _account(owner: int = 0, alias: str = "甲账号", status: str = "active") -> int:
    return _insert("accounts", {"platform": "demo", "alias": alias, "status": status,
                                "created_at": db.now(), "credential_ref": "", "owner_id": owner})


def _user(username: str = "alice", role: str = "admin", owner_id: int = 0) -> int:
    return _insert("users", {"username": username, "salt": "s", "password_hash": "x", "role": role,
                             "owner_id": owner_id, "created_at": db.now()})


def _seed_children(account_id: int, owner: int = 0) -> dict[str, list[int]]:
    """给账号在每张归属表里各插一行（owner 默认 0 = 单模式现状）。"""
    day = config.today().isoformat()
    ids: dict[str, list[int]] = {}

    ids["checkin_records"] = [_insert("checkin_records", {
        "account_id": account_id, "checkin_date": day, "result": "ok", "gained_points": 5,
        "points_before": 0, "points_after": 5, "streak_days": 1, "detail_json": "{}",
        "started_at": "2026-12-25T09:00:00", "finished_at": "2026-12-25T09:01:00",
        "attempts": 1, "code": "", "channel": "", "owner_id": owner})]
    ids["point_ledgers"] = [_insert("point_ledgers", {
        "account_id": account_id, "ts": "2026-12-25T09:01:00", "change": 5, "balance_after": 5,
        "reason": "signin", "ref_id": f"signin:{account_id}:{day}", "note": "", "owner_id": owner})]
    ids["point_expiries"] = [_insert("point_expiries", {
        "account_id": account_id, "points": 5, "expire_at": "2027-01-31", "notified_flags": "{}",
        "status": "pending", "source": "reported", "ref_id": "", "label": "", "owner_id": owner})]
    ids["balance_snapshots"] = [_insert("balance_snapshots", {
        "account_id": account_id, "day": day, "balance": 5, "source": "checkin",
        "ts": "2026-12-25T09:01:00", "owner_id": owner})]
    ids["balance_samples"] = [_insert("balance_samples", {
        "account_id": account_id, "ts": "2026-12-25T09:01:00", "bucket": "2026-12-25T09:00",
        "balance": 5, "source": "checkin", "owner_id": owner})]
    ids["action_records"] = [_insert("action_records", {
        "account_id": account_id, "checkin_date": day, "action": "grow", "target": "daily",
        "result": "ok", "gained_points": 1, "writes": 1, "attempts": 1, "code": "",
        "detail_json": "{}", "started_at": "2026-12-25T09:00:00",
        "finished_at": "2026-12-25T09:01:00", "owner_id": owner})]
    lottery_id = _insert("lotteries", {"platform": "demo", "name": "每日抽奖", "cost_points": 1,
                                       "enabled": 1, "prizes": "[]", "created_at": db.now()})
    ids["lottery_records"] = [_insert("lottery_records", {
        "lottery_id": lottery_id, "account_id": account_id, "ts": "2026-12-25T09:02:00",
        "cost_points": 1, "won_points": 0, "prize": "谢谢参与", "owner_id": owner})]
    ids["gateway_usage"] = [_insert("gateway_usage", {
        "ts": "2026-12-25T09:03:00", "pool": "demo", "model": "m1", "account_id": account_id,
        "status": "ok", "owner_id": owner})]
    ids["account_profiles"] = [_insert("account_profiles", {
        "account_id": account_id, "client_key": "workbuddy", "uid": "u1", "snapshot_dir": "",
        "files": 0, "created_at": db.now(), "updated_at": db.now(), "owner_id": owner})]
    ids["qwen_task_records"] = [_insert("qwen_task_records", {
        "account_id": account_id, "run_date": day, "task_id": "t1", "status": "done",
        "owner_id": owner})]
    ids["xhx_task_records"] = [_insert("xhx_task_records", {
        "account_id": account_id, "run_date": day, "task_key": "k1", "status": "done",
        "owner_id": owner})]
    ids["qoder_rotations"] = [_insert("qoder_rotations", {
        "run_date": day, "device_key": "default", "account_id": account_id, "status": "scheduled",
        "owner_id": owner})]
    # 凭据告警未读台账（2026-12-29 新增）：归属跟账号走，换号时历史告警必须一起搬走，
    # 否则新属主看不到旧告警、旧属主一直看着别人的告警。
    ids["cred_alerts"] = [_insert("cred_alerts", {
        "account_id": account_id, "kind": "no_session", "event_date": day, "alias": "甲账号",
        "platform": "demo", "reason": "登录态失效", "action": "relogin",
        "seen_at": "2026-12-25T09:04:00", "read_at": None, "owner_id": owner})]
    return ids


def _raw_owners(table: str) -> dict[int, int]:
    """绕过 owner 重写读全量（0 号行在作用域里看不见）。"""
    rows = db.conn().execute(f"SELECT id, owner_id FROM {table} ORDER BY id").fetchall()
    return {int(r["id"]): int(r["owner_id"]) for r in rows}


def _audits(action: str) -> list:
    return db.all("SELECT * FROM audit_logs WHERE action = ? ORDER BY id", (action,))


# ── 表集合口径 ────────────────────────────────────────────────────────────────
def test_owned_account_tables_cover_every_account_id_owned_table():
    """表集合必须是「OWNED_TABLES 里带 account_id 的那批」，漏登记就会留下看不见的历史。"""
    from app.db import OWNED_TABLES
    tables = set(db.OWNED_ACCOUNT_TABLES)

    assert tables == set(EXPECTED_CHILD_TABLES)
    assert tables <= set(OWNED_TABLES), tables - set(OWNED_TABLES)
    # 每张表都必须真的有 account_id 列（不是靠反射猜）
    for table in sorted(tables):
        columns = {row["name"] for row in db.conn().execute(f"PRAGMA table_info({table})")}
        assert "account_id" in columns, table
    # 全局 / 用户级配置表不在其中
    for name in ("settings", "custom_platforms", "notifications", "tasks", "task_runs", "proxies"):
        assert name not in tables, name


# ── dry-run 与 apply ──────────────────────────────────────────────────────────
def test_dry_run_reports_every_table_and_writes_nothing():
    account_id = _account()
    owner_id = _user()
    _seed_children(account_id)

    out = db.assign_account_owner(account_id, owner_id, apply=False)

    assert out["apply"] is False and out["skipped"] == "" and out["error"] == ""
    assert out["changed"] is False
    assert set(out["tables"]) == set(EXPECTED_CHILD_TABLES) | {"accounts"}
    assert out["tables"]["accounts"]["candidates"] == 1
    for table in EXPECTED_CHILD_TABLES:
        assert out["tables"][table]["candidates"] == 1, table
    assert out["total_candidates"] == len(EXPECTED_CHILD_TABLES) + 1
    assert out["total_changed"] == 0                  # dry-run 一行没改
    # 库里的归属仍是原样，且没有审计
    assert _raw_owners("accounts")[account_id] == 0
    for table in EXPECTED_CHILD_TABLES:
        assert set(_raw_owners(table).values()) == {0}, table
    assert _audits(AUDIT_OK) == []


def test_apply_moves_account_and_every_child_row_to_target_owner():
    account_id = _account()
    owner_id = _user()
    _seed_children(account_id)

    out = db.assign_account_owner(account_id, owner_id, apply=True)

    assert out["changed"] is True and out["skipped"] == ""
    assert out["total_changed"] == len(EXPECTED_CHILD_TABLES) + 1
    assert _raw_owners("accounts")[account_id] == owner_id
    for table in EXPECTED_CHILD_TABLES:
        assert set(_raw_owners(table).values()) == {owner_id}, table

    audits = _audits(AUDIT_OK)
    assert len(audits) == 1
    detail = json.loads(audits[0]["detail"])
    assert detail["account_id"] == account_id and detail["to_owner"] == owner_id
    assert detail["from_owner"] == 0
    assert set(detail["tables"]) == set(EXPECTED_CHILD_TABLES) | {"accounts"}
    assert all(count == 1 for count in detail["tables"].values())
    assert detail["total"] == len(EXPECTED_CHILD_TABLES) + 1


def test_second_apply_is_idempotent():
    account_id = _account()
    owner_id = _user()
    _seed_children(account_id)

    first = db.assign_account_owner(account_id, owner_id, apply=True)
    second = db.assign_account_owner(account_id, owner_id, apply=True)

    assert first["changed"] is True
    assert second["changed"] is False
    assert second["total_candidates"] == 0
    assert second["total_changed"] == 0
    assert len(_audits(AUDIT_OK)) == 1              # 第二次不刷审计


def test_global_tables_are_reported_as_excluded_and_left_alone():
    """settings / custom_platforms / notifications 是全局或按用户扇出的行，跟账号无关。"""
    account_id = _account()
    owner_id = _user()
    _seed_children(account_id)
    _insert("settings", {"key": "notify_channel", "value": "webhook", "updated_at": db.now(), "owner_id": 0})
    _insert("custom_platforms", {"owner_id": 0, "key": "myplat", "name": "自定义", "note": "",
                                 "fields": "[]", "template": "{}", "created_at": db.now()})
    _insert("notifications", {"channel": "webhook", "level": "info", "title": "t", "payload": "",
                              "status": "sent", "error": "", "event": "e", "dedup_key": "",
                              "sent_at": db.now(), "owner_id": 0})

    out = db.assign_account_owner(account_id, owner_id, apply=True)

    assert "settings" in out["excluded"] and "notifications" in out["excluded"]
    assert "custom_platforms" in out["excluded"]
    assert "settings" not in out["tables"] and "notifications" not in out["tables"]
    # 这三张表没有 id 主键 / 不随账号走：确认它们仍是 0 号（没被顺手改掉）
    raw = db.conn()
    assert [row[0] for row in raw.execute("SELECT owner_id FROM settings")] == [0]
    assert [row[0] for row in raw.execute("SELECT owner_id FROM custom_platforms")] == [0]
    assert set(_raw_owners("notifications").values()) == {0}


# ── 跳过并解释 ────────────────────────────────────────────────────────────────
def test_deleted_account_is_skipped_unless_include_deleted():
    account_id = _account(status="deleted")
    owner_id = _user()
    _seed_children(account_id)

    skipped = db.assign_account_owner(account_id, owner_id, apply=True)
    assert skipped["skipped"] == "deleted_account"
    assert skipped["changed"] is False
    assert _raw_owners("accounts")[account_id] == 0

    forced = db.assign_account_owner(account_id, owner_id, apply=True, include_deleted=True)
    assert forced["changed"] is True
    assert _raw_owners("accounts")[account_id] == owner_id


def test_missing_account_and_missing_user_are_skipped():
    account_id = _account()
    owner_id = _user()

    missing_account = db.assign_account_owner(999999, owner_id, apply=False)
    assert missing_account["skipped"] == "no_account" and missing_account["changed"] is False

    missing_user = db.assign_account_owner(account_id, 424242, apply=False)
    assert missing_user["skipped"] == "no_user" and missing_user["changed"] is False
    assert _raw_owners("accounts")[account_id] == 0

    # 目标 user 被删（不存在）时也不写审计
    assert _audits(AUDIT_OK) == [] and _audits(AUDIT_FAIL) == []


def test_owner_zero_is_not_a_valid_target():
    account_id = _account()
    out = db.assign_account_owner(account_id, 0, apply=False)
    assert out["skipped"] == "global_owner"
    assert out["changed"] is False


def test_qoder_rotation_natural_key_conflict_is_skipped_not_fatal():
    """qoder_rotations 的唯一键含 owner_id：目标名下已有同 (run_date, device_key) 行时跳过该行。"""
    account_id = _account()
    owner_id = _user()
    _seed_children(account_id)
    day = config.today().isoformat()
    existing = _insert("qoder_rotations", {"run_date": day, "device_key": "default",
                                           "account_id": account_id, "status": "done",
                                           "owner_id": owner_id})

    out = db.assign_account_owner(account_id, owner_id, apply=True)

    assert out["changed"] is True
    assert out["conflicts"] and out["conflicts"].get("qoder_rotations")
    assert out["tables"]["qoder_rotations"]["conflicts"] == [out["conflicts"]["qoder_rotations"][0]]
    # 冲突行留在 0 号，其它表照常改到目标
    assert _raw_owners("qoder_rotations") == {existing: owner_id, out["conflicts"]["qoder_rotations"][0]: 0}
    assert set(_raw_owners("checkin_records").values()) == {owner_id}


def test_failure_rolls_back_whole_batch_and_writes_failed_audit():
    account_id = _account()
    owner_id = _user()
    _seed_children(account_id)
    db.execute("CREATE TRIGGER boom BEFORE UPDATE ON balance_samples "
               "BEGIN SELECT RAISE(ABORT, 'boom'); END")
    try:
        out = db.assign_account_owner(account_id, owner_id, apply=True)

        assert out["skipped"] == "failed" and "boom" in out["error"]
        assert out["changed"] is False
        # 整批回滚：一张表都没改（包括在触发失败之前已经更新过的表）
        assert _raw_owners("accounts")[account_id] == 0
        for table in EXPECTED_CHILD_TABLES:
            assert set(_raw_owners(table).values()) == {0}, table
        fails = _audits(AUDIT_FAIL)
        assert len(fails) == 1 and "boom" in fails[0]["detail"]
    finally:
        # reset_data() 不删触发器：不清理会让后续用例（含下一次 pytest 运行）一起炸
        db.execute("DROP TRIGGER IF EXISTS boom")


# ── 账号解析 ──────────────────────────────────────────────────────────────────
def test_find_accounts_resolves_id_alias_and_prefix():
    first = _account(alias="工作号甲")
    second = _account(alias="个人号乙")

    assert [item["id"] for item in db.find_accounts(str(first))] == [first]
    assert [item["id"] for item in db.find_accounts("工作号甲")] == [first]
    assert [item["id"] for item in db.find_accounts("工作")] == [first]
    assert [item["id"] for item in db.find_accounts("查无此号")] == []

    third = _account(alias="工作号丙")
    assert {item["id"] for item in db.find_accounts("工作")} == {first, third}
    assert {item["id"] for item in db.find_accounts("个人")} == {second}


# ── CLI ───────────────────────────────────────────────────────────────────────
def test_cli_defaults_to_dry_run_and_apply_writes(capsys):
    account_id = _account(alias="工作号甲")
    owner_id = _user()
    _seed_children(account_id)

    code = cli.main(["assign-owner", "--account", "工作号甲", "--owner", str(owner_id)])
    assert code == 0
    text = capsys.readouterr().out
    assert "dry-run" in text and "checkin_records" in text
    assert _raw_owners("accounts")[account_id] == 0

    code = cli.main(["assign-owner", "--account", str(account_id), "--owner", str(owner_id), "--apply"])
    assert code == 0
    assert _raw_owners("accounts")[account_id] == owner_id
    capsys.readouterr()


def test_cli_json_shape_and_ambiguity_exit_code(capsys):
    first = _account(alias="工作号甲")
    second = _account(alias="工作号乙")
    owner_id = _user()

    code = cli.main(["assign-owner", "--account", "工作", "--owner", str(owner_id), "--json"])
    assert code == cli.EXIT_INVALID_ARG == 4    # 前缀命中两个：账号引用写错/歧义属参数错，返回 4
    payload = json.loads(capsys.readouterr().out)
    assert payload["skipped"] == "ambiguous_account"
    assert {item["id"] for item in payload["candidates"]} == {first, second}

    code = cli.main(["assign-owner", "--account", str(first), "--owner", str(owner_id), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["account"]["id"] == first and payload["owner"]["id"] == owner_id
    assert payload["results"][0]["apply"] is False


def test_cli_does_not_run_init_db_for_dry_run(monkeypatch):
    """dry-run 必须纯读：init_db() 会跑 migrate（写库 + 可能回填）。"""
    account_id = _account()
    owner_id = _user()

    def boom():
        raise AssertionError("assign-owner 不应调用 init_db()")

    monkeypatch.setattr(db, "init_db", boom)
    assert cli.main(["assign-owner", "--account", str(account_id), "--owner", str(owner_id)]) == 0
