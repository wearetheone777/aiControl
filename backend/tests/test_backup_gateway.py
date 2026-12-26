"""F55 网关配置与 Key 随备份迁移：导出带 Key 哈希 / 模型路由 / 网关设置 / 账号白名单，换库后原明文 Key 照常鉴权。"""
import base64
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from cryptography.fernet import Fernet
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.gateway import config as gw
from app.gateway import keys as gw_keys
from app.main import app
from app.services import backup_service

PW = "pw-f55"
ROUTES = {"gpt-x": "trae", "wb-max": {"pool": "workbuddy", "model": "wb-2"}}


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        yield c


def _seed():
    """两个账号（一个 workbuddy 一个 trae，分属两个池）、一把带各项限制的子 Key、一把主 Key、网关设置与路由。"""
    a1 = db.insert("accounts", {"platform": "workbuddy", "alias": "甲", "status": "active", "credential_ref": "",
                                "created_at": db.now()})
    a2 = db.insert("accounts", {"platform": "trae", "alias": "乙", "status": "active", "credential_ref": "",
                                "created_at": db.now()})
    kid, plain = gw_keys.generate("给同事的", "sub", 50, [a1, a2], models=["wb-*"], pool_scope=["workbuddy"],
                                  total_limit=900)
    master_id, master_plain = gw_keys.generate("主Key", "master")
    gw.update({"gateway_enabled": True, "gateway_strategy": "p2c", "gateway_keep_balance": 77,
               "gateway_model_routes": ROUTES})
    return {"a1": a1, "a2": a2, "kid": kid, "plain": plain, "master_id": master_id, "master_plain": master_plain}


def _payload(envelope):
    return backup_service._decrypt(envelope, PW)


def _seal(payload):
    """改过负载后重新封成备份文件，模拟老版本 / 被改过的备份。"""
    salt = b"0123456789abcdef"
    token = Fernet(backup_service._derive(PW, salt, backup_service.ITERATIONS)).encrypt(
        json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    return {"format": backup_service.FORMAT, "version": backup_service.VERSION, "created_at": db.now(),
            "kdf": {"name": "pbkdf2-sha256", "iterations": backup_service.ITERATIONS,
                    "salt": base64.b64encode(salt).decode()},
            "cipher": "fernet", "token": token.decode()}


def _account_id(alias):
    return db.one("SELECT id FROM accounts WHERE alias = ?", (alias,))["id"]


def test_export_carries_keys_routes_settings_and_membership_without_plaintext():
    s = _seed()
    plan = backup_service.plan(True)
    assert plan["gateway_keys"] == 2 and plan["gateway_routes"] == 2
    assert plan["gateway_settings"] == 4 and plan["pool_members"] == 2

    envelope = backup_service.export(PW)
    assert envelope["summary"]["gateway_keys"] == 2 and envelope["summary"]["gateway_routes"] == 2
    raw = json.dumps(envelope, ensure_ascii=False)
    assert s["plain"] not in raw and s["master_plain"] not in raw      # 库里没有明文，备份里也不该有

    payload = _payload(envelope)
    key = next(k for k in payload["gateway_keys"] if k["kind"] == "sub")
    assert key["key_hash"] == gw_keys._hash(s["plain"]) and key["enabled"] == 1 and key["label"] == "给同事的"
    assert key["daily_limit"] == 50 and key["total_limit"] == 900
    assert key["models"] == ["wb-*"] and key["pool_scope"] == ["workbuddy"] and key["expires_at"] is None
    assert key["allow_accounts"] == [s["a1"], s["a2"]]
    assert payload["gateway_settings"]["gateway_model_routes"] == ROUTES
    assert payload["gateway_settings"]["gateway_strategy"] == "p2c" and payload["gateway_settings"]["gateway_enabled"] is True
    assert [a["id"] for a in payload["accounts"]] == [s["a1"], s["a2"]]      # 账号行带上导出机器上的 id


def test_import_into_empty_db_keeps_original_key_working_and_remaps_whitelist():
    s = _seed()
    envelope = backup_service.export(PW)
    reset_data()
    # 先占住导出时用过的那段 id，保证还原后的账号 id 与导出时不同：reset_data() 会把自增计数一起归零，
    # 只占一个 id 的话，还原出来的账号可能正好落在导出时的 id 上
    for i in range(max(s["a1"], s["a2"])):
        db.insert("accounts", {"platform": "qoder", "alias": "占位" if i == 0 else f"占位{i + 1}", "status": "active",
                               "credential_ref": "", "created_at": db.now()})
    out = backup_service.import_backup(envelope, PW, "merge")
    assert out["ok"] and out["accounts"] == 2 and out["gateway_keys"] == 2 and out["gateway_keys_skipped"] == 0
    assert out["gateway_routes"] == 2 and out["gateway_settings"] == 4
    assert out["pool_members"] == 2 and out["pool_members_skipped"] == 0
    assert "网关 Key 2 个" in out["message"]

    a1, a2 = _account_id("甲"), _account_id("乙")
    assert {a1, a2}.isdisjoint({s["a1"], s["a2"]})                 # id 确实变了
    # 原来的明文 Key 在新库上照常鉴权，各项限制与改写后的账号白名单都在
    row = gw_keys.verify(s["plain"])
    assert row["label"] == "给同事的" and row["kind"] == "sub" and row["daily_limit"] == 50
    assert json.loads(row["allow_accounts"]) == [a1, a2] and row["total_limit"] == 900
    assert gw_keys.allows_account(row, a1) and gw_keys.allows_account(row, a2)
    assert not gw_keys.allows_account(row, _account_id("占位"))
    assert gw_keys.model_patterns(row) == ["wb-*"] and gw_keys.pool_scope_of(row) == ["workbuddy"]
    assert gw_keys.verify(s["master_plain"])["kind"] == "master"
    assert gw.get("gateway_strategy") == "p2c" and gw.get("gateway_keep_balance") == 77 and gw.enabled() is True
    assert gw.route_for("gpt-x") == {"pool": "trae", "model": ""}
    assert gw.route_for("wb-max") == {"pool": "workbuddy", "model": "wb-2"}
    assert len(gw_keys.list_keys()) == 2


def test_import_skips_whitelist_entries_that_match_no_account():
    s = _seed()
    payload = _payload(backup_service.export(PW))
    payload["gateway_keys"][0]["allow_accounts"] = [s["a1"], 424242, "x", None]
    payload["accounts"] = [a for a in payload["accounts"] if a["alias"] != "乙"]   # 乙不在备份里
    reset_data()
    info = backup_service.preview(_seal(payload), PW)
    assert info["gateway_keys"] == 2 and info["gateway_keys_new"] == 2 and info["pool_members"] == 2
    assert info["pool_members_unmatched"] == 1                           # 424242；"x" / None 不算条目
    out = backup_service.import_backup(_seal(payload), PW, "merge")
    a1 = _account_id("甲")
    key = next(k for k in gw_keys.list_keys() if k["kind"] == "sub")
    assert key["allow_accounts"] == [a1]
    assert out["gateway_keys"] == 2 and out["pool_members"] == 1
    assert out["pool_members_skipped"] == 3 and "对不上账号" in out["message"]
    assert gw_keys.verify(s["plain"])                                   # Key 本身照常还原


def test_merge_keeps_local_keys_and_routes_replace_takes_backup_versions():
    s = _seed()
    payload = _payload(backup_service.export(PW))
    payload["gateway_keys"][0]["label"] = "备份里改过名"
    payload["gateway_settings"] = {"gateway_model_routes": {"gpt-x": "qoder"}, "gateway_strategy": "round",
                                   "gateway_enabled": True}
    envelope = _seal(payload)
    local_id, _ = gw_keys.generate("本机新建", "sub")                     # 备份之后本机又建了一把
    gw_keys.update(s["kid"], {"label": "本机改过名"})
    gw.update({"gateway_model_routes": {"local-only": "qoder"}})

    out = backup_service.import_backup(envelope, PW, "merge")
    assert out["gateway_keys"] == 0 and out["gateway_keys_skipped"] == 2   # 同一把 Key（哈希相同）保留本机版本
    assert out["gateway_settings"] == 0 and out["gateway_settings_skipped"] == 3
    assert out["gateway_routes"] == 0
    labels = {k["label"] for k in gw_keys.list_keys()}
    assert labels == {"本机改过名", "主Key", "本机新建"} and db.one("SELECT COUNT(*) AS n FROM gateway_keys")["n"] == 3
    assert local_id in {k["id"] for k in gw_keys.list_keys()}
    assert gw.route_for("gpt-x")["pool"] == "" and gw.route_for("local-only")["pool"] == "qoder"
    assert gw.get("gateway_strategy") == "p2c"

    out = backup_service.import_backup(envelope, PW, "replace")
    assert out["gateway_keys"] == 2 and out["gateway_keys_skipped"] == 0
    assert out["gateway_settings"] == 3 and out["gateway_routes"] == 1
    keys = gw_keys.list_keys()
    assert {k["label"] for k in keys} == {"备份里改过名", "主Key"}      # 本机新建的那把被覆盖还原清掉了
    assert local_id not in {k["id"] for k in keys}
    assert gw.route_for("gpt-x")["pool"] == "qoder" and gw.route_for("local-only")["pool"] == ""
    assert gw.get("gateway_strategy") == "round" and gw.enabled() is True
    assert gw.get("gateway_keep_balance") == 50                            # 备份里没有的项回到默认
    assert db.scalar("SELECT COUNT(*) FROM gateway_keys WHERE key_hash = ?", (gw_keys._hash(s["plain"]),)) == 1
    assert gw_keys.verify(s["plain"])["label"] == "备份里改过名"


def test_import_drops_malformed_key_rows_and_unsupported_pool_scope():
    _seed()
    payload = _payload(backup_service.export(PW))
    payload["gateway_keys"] = [
        {"label": "没有哈希", "kind": "sub", "key_hash": "nothex"},
        {"label": "配额不对", "kind": "sub", "key_hash": "a" * 64, "daily_limit": -5},
        {"label": "新版池", "kind": "sub", "key_hash": "b" * 64, "pool_scope": ["workbuddy", "newpool"]},
        "junk"]
    payload["gateway_settings"] = {"gateway_model_routes": {"x": "不存在的池"}, "gateway_keep_balance": 999,
                                   "not_a_key": 1}
    out = backup_service.import_backup(_seal(payload), PW, "merge")
    assert out["gateway_keys"] == 1 and out["gateway_keys_skipped"] == 2
    key = next(k for k in gw_keys.list_keys() if k["label"] == "新版池")     # 造的时候两把真 Key 还在
    assert key["pool_scope"] == ["workbuddy"] and len(gw_keys.list_keys()) == 3
    # 模型路由的池不认识 → 跳过；keep_balance 本机已有 → merge 保留本机版本；不认识的键直接忽略
    assert out["gateway_settings"] == 0 and out["gateway_settings_skipped"] == 2
    assert gw.get("gateway_keep_balance") == 77 and gw.route_for("gpt-x")["pool"] == "trae"


def test_old_backup_without_gateway_data_still_imports():
    payload = {"accounts": [{"platform": "trae", "alias": "老备份的号", "status": "active", "credential": ""}],
               "settings": {}, "custom_platforms": []}
    out = backup_service.import_backup(_seal(payload), PW, "merge")
    assert out["ok"] and out["accounts"] == 1 and out["gateway_keys"] == 0 and "网关" not in out["message"]
    info = backup_service.preview(_seal(payload), PW)
    assert info["gateway_keys"] == 0 and info["pool_members_unmatched"] == 0 and info["gateway_routes"] == 0


def test_include_credentials_false_exports_keys_disabled_and_restore_grants_no_access():
    s = _seed()
    plan = backup_service.plan(False)
    assert plan["gateway_keys"] == 2 and plan["pool_members"] == 2 and plan["gateway_routes"] == 2

    envelope = backup_service.export(PW, include_credentials=False)
    payload = _payload(envelope)
    assert [k["enabled"] for k in payload["gateway_keys"]] == [0, 0]     # 哈希、限制照带，只是禁用
    assert payload["gateway_keys"][0]["key_hash"] == gw_keys._hash(s["plain"])
    assert payload["gateway_settings"]["gateway_model_routes"] == ROUTES  # 网关设置是普通设置，照常导
    info = backup_service.preview(envelope, PW)
    assert info["gateway_keys"] == 2 and info["includes_credentials"] is False

    # 本机同名账号已经有凭据：不含凭据的包不能凭空放开访问
    reset_data()
    db.insert("accounts", {"platform": "workbuddy", "alias": "甲", "status": "active",
                           "credential_ref": "cred", "created_at": db.now()})
    db.insert("accounts", {"platform": "trae", "alias": "乙", "status": "active",
                           "credential_ref": "cred", "created_at": db.now()})
    out = backup_service.import_backup(envelope, PW, "merge")
    assert out["gateway_keys"] == 2 and out["pool_members"] == 2 and out["accounts_skipped"] == 2
    with pytest.raises(gw_keys.KeyAuthError) as e:
        gw_keys.verify(s["plain"])
    assert e.value.status == 403
    # 主人在面板里重新启用后，原来的明文 Key 才继续可用
    new_id = db.one("SELECT id FROM gateway_keys WHERE key_hash = ?", (gw_keys._hash(s["plain"]),))["id"]
    gw_keys.update(new_id, {"enabled": True})
    assert json.loads(gw_keys.verify(s["plain"])["allow_accounts"]) == [_account_id("甲"), _account_id("乙")]


def test_plan_and_import_preview_api_report_gateway_counts(client):
    s = _seed()
    plan = client.post("/api/backup/plan", json={}).json()["data"]
    assert plan["gateway_keys"] == 2 and plan["gateway_routes"] == 2 and plan["pool_members"] == 2
    assert client.get("/api/backup/plan?include_credentials=false").json()["data"]["gateway_keys"] == 2

    exported = client.post("/api/backup/export", json={"passphrase": PW}).json()
    assert "网关 Key 2 个" in exported["message"] and "模型路由 2 条" in exported["message"]
    envelope = exported["data"]["file"]
    preview = client.post("/api/backup/preview", json={"file": envelope, "passphrase": PW}).json()
    data = preview["data"]
    assert data["gateway_keys"] == 2 and data["gateway_keys_new"] == 0     # 本机就是导出的那台，都不算新增
    assert data["gateway_routes"] == 2 and data["gateway_settings"] == 4 and data["pool_members"] == 2
    assert data["pool_members_unmatched"] == 0 and data["current"]["gateway_keys"] == 2

    reset_data()
    restored = client.post("/api/backup/import", json={"file": envelope, "passphrase": PW, "mode": "merge"}).json()
    assert restored["ok"] and restored["gateway_keys"] == 2 and restored["gateway_routes"] == 2
    assert gw_keys.verify(s["plain"])


def test_auto_backup_carries_gateway_data_too():
    s = _seed()
    made = backup_service.auto_backup()
    assert made["accounts"] == 2
    saved = json.loads((backup_service.backups_dir() / made["filename"]).read_text(encoding="utf-8"))
    try:
        assert len(backup_service._auto_payload(saved)["gateway_keys"]) == 2
        db.execute("DELETE FROM gateway_keys")
        out = backup_service.restore_auto(made["filename"], "replace")
        assert out["gateway_keys"] == 2 and gw_keys.verify(s["plain"]) and gw.get("gateway_strategy") == "p2c"
    finally:
        backup_service.prune_backups(0)


def test_multi_user_gateway_keys_are_scoped_per_owner(monkeypatch):
    """多用户：Key 与账号一样按 owner 隔离；网关设置是全局的，只有管理员（owner=None）导出 / 还原。"""
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    alice_plain, bob_plain = gw_keys.PREFIX + "a" * 30, gw_keys.PREFIX + "b" * 30
    with db.owner_scope(11):
        db.insert("accounts", {"platform": "workbuddy", "alias": "alice的号", "status": "active", "credential_ref": "",
                               "created_at": db.now()})
        alice_account = db.one("SELECT id FROM accounts WHERE alias = 'alice的号'")["id"]
        db.insert("gateway_keys", {"label": "alice", "kind": "sub", "key_hash": gw_keys._hash(alice_plain),
                                   "enabled": 1, "daily_limit": 0, "allow_accounts": json.dumps([alice_account]),
                                   "models": "[]", "pool_scope": "[]", "total_limit": 0, "created_at": db.now()})
    with db.owner_scope(22):
        db.insert("accounts", {"platform": "trae", "alias": "bob的号", "status": "active", "credential_ref": "",
                               "created_at": db.now()})
        db.insert("gateway_keys", {"label": "bob", "kind": "sub", "key_hash": gw_keys._hash(bob_plain),
                                   "enabled": 1, "daily_limit": 0, "allow_accounts": "[]", "models": "[]",
                                   "pool_scope": "[]", "total_limit": 0, "created_at": db.now()})
    gw.update({"gateway_model_routes": {"gpt-x": "trae"}, "gateway_enabled": True})

    with db.owner_scope(11):                        # alice 导出：只有她自己的账号与 Key，没有全局网关设置
        envelope = backup_service.export(PW)
        payload = _payload(envelope)
        assert [k["label"] for k in payload["gateway_keys"]] == ["alice"]
        assert [a["alias"] for a in payload["accounts"]] == ["alice的号"] and payload["gateway_settings"] == {}
        assert backup_service.plan(True)["gateway_keys"] == 1 and backup_service.plan(True)["gateway_routes"] == 0

    with db.owner_scope(None):                      # 管理员：看得到全部 Key 与全局网关设置
        admin_payload = _payload(backup_service.export(PW))
        assert {k["label"] for k in admin_payload["gateway_keys"]} == {"alice", "bob"}
        assert admin_payload["gateway_settings"]["gateway_model_routes"] == {"gpt-x": "trae"}
        gw.update({"gateway_model_routes": {"gpt-x": "qoder"}})         # 本机之后自己改过路由

    with db.owner_scope(11):
        db.execute("DELETE FROM gateway_keys")      # alice 清掉自己的 Key 再还原
        out = backup_service.import_backup(envelope, PW, "merge")
        assert out["gateway_keys"] == 1 and out["accounts_skipped"] == 1
        row = db.one("SELECT * FROM gateway_keys WHERE label = 'alice'")
        assert row["owner_id"] == 11 and row["key_hash"] == gw_keys._hash(alice_plain)
        assert json.loads(row["allow_accounts"]) == [alice_account]
        assert [k["label"] for k in gw_keys.list_keys()] == ["alice"]
        # alice 拿到管理员的备份（里面有全局网关设置）也不会改到全局网关设置
        out = backup_service.import_backup(_seal(admin_payload), PW, "merge")
        assert out["gateway_settings"] == 0 and out["gateway_settings_skipped"] == 0
        assert gw.route_for("gpt-x")["pool"] == "qoder"
    with db.owner_scope(22):
        assert [k["label"] for k in gw_keys.list_keys()] == ["bob"]     # bob 的 Key 全程没被动


def test_no_credentials_export_leaves_out_custom_outbound_headers():
    """自定义出站头的值是用户手填的自由文本，可能夹着密钥：不含凭据的包里整项不带，其余网关设置照常。"""
    _seed()
    headers = {"X-Private-Data": "true", "X-Api-Secret": "sk-abc"}
    gw.update({"gateway_extra_headers": headers})
    assert _payload(backup_service.export(PW))["gateway_settings"]["gateway_extra_headers"] == headers
    plain = _payload(backup_service.export(PW, include_credentials=False))
    assert "gateway_extra_headers" not in plain["gateway_settings"]
    assert plain["gateway_settings"]["gateway_model_routes"] == ROUTES
    assert backup_service.plan(False)["gateway_settings"] == backup_service.plan(True)["gateway_settings"] - 1


def test_replace_import_only_clears_the_importing_owners_rows(monkeypatch):
    """多用户：普通用户的覆盖导入只清他自己的数据；别人的账号、流水和设置、全局网关设置都原样保留。

    以前 _clear() 对连接直接 DELETE，不带 owner 条件，一个普通用户的覆盖导入会把整张表清空。
    """
    monkeypatch.setattr(config, "AUTH_MODE", "multi")

    def feed(owner, alias, change, warn):
        with db.owner_scope(owner):
            acc = db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                         "credential_ref": "", "created_at": db.now()})
            db.insert("point_ledgers", {"account_id": acc, "ts": db.now(), "change": change, "balance_after": change,
                                        "reason": "signin"})
            db.insert("settings", {"key": "expire_warn_days", "value": str(warn), "updated_at": db.now()})

    feed(11, "alice的号", 5, 11)
    feed(22, "bob的号", 7, 22)
    with db.owner_scope(22):
        envelope = backup_service.export(PW)           # bob 自己的备份：一个账号、他自己的设置
    gw.update({"gateway_enabled": True})                # 全局网关设置

    with db.owner_scope(22):
        out = backup_service.import_backup(envelope, PW, "replace")
    assert out["ok"] and out["accounts"] == 1

    with db.owner_scope(None):
        assert sorted(a["alias"] for a in db.all("SELECT alias FROM accounts")) == ["alice的号", "bob的号"]
        # 范围扩展后 bob 自己的流水随备份携带并还原为 7；alice 的流水原样保留为 5
        assert sorted(int(r["change"]) for r in db.all("SELECT change FROM point_ledgers")) == [5, 7]
        assert sorted((int(r["owner_id"]), int(json.loads(r["value"]))) for r in db.all(
            "SELECT owner_id, value FROM settings WHERE key = 'expire_warn_days'")) == [(11, 11), (22, 22)]
        assert gw.get("gateway_enabled") is True
