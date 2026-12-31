"""数据导出（CSV / JSON）口径测试。

六条验收：
 ① CSV 带 UTF-8 BOM、CRLF、逗号 / 引号 / 换行按 RFC 4180 转义；
 ② JSON 结构稳定、时间 ISO 8601、字段名与接口一致；
 ③ 未知值导出为空串 / null，不写 0（且真 0 不被误判成未知）；
 ④ 脱敏：令牌 / Cookie / 密钥 / 完整 auth 文件路径绝不出现在导出内容里，账号只给来源类型；
 ⑤ 超上限截断并在响应头 / JSON 里标记；
 ⑥ 时间范围过滤正确。

反向验证（见汇报）：把 _redact_text 改成直接返回原值后，④ 必须变红。
数据目录沿用项目约定的 backend/tests/.testdata（conftest 统一兜底），不读写生产库。
"""
import csv
import io
import json
import os
import uuid

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402
from app.services import data_export  # noqa: E402


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def _account(platform="doubao", alias="测试号", credential=None) -> int:
    values = {"platform": platform, "alias": alias, "status": "active", "created_at": db.now()}
    if credential is not None:
        values["credential_ref"] = security.encrypt(json.dumps(credential))
    return db.insert("accounts", values)


def _csv_rows(text: str) -> list[list[str]]:
    assert text.startswith("\ufeff"), "CSV 必须以 UTF-8 BOM 开头，Excel 打开中文才不乱码"
    return list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))


# ─────────────────────────────────────────── ① CSV：BOM + RFC 4180 转义
def test_csv_has_bom_crlf_and_escapes_comma_quote_newline():
    acc = _account("doubao")
    nasty = '带逗号, 带"引号" 还有\n换行'
    db.insert("point_ledgers", {"account_id": acc, "ts": "2026-12-20 08:00:00", "change": 5,
                                "balance_after": 105, "reason": "signin", "note": nasty})
    out = data_export.build("ledgers", "csv")
    text = out["text"]
    assert text.startswith("\ufeff")
    assert "\r\n" in text and "\r\r" not in text
    rows = _csv_rows(text)
    assert rows[0] == list(data_export.LEDGER_COLUMNS)
    assert len(rows) == 2
    # 转义后反解回来必须一字不差（逗号 / 引号 / 换行都没被吃掉）
    assert rows[1][data_export.LEDGER_KEYS.index("note")] == nasty
    assert rows[1][data_export.LEDGER_KEYS.index("change")] == "5"
    assert out["media_type"].startswith("text/csv")


# ─────────────────────────────────────────── ② JSON：结构稳定 + ISO 8601
def test_json_structure_stable_and_times_iso():
    acc = _account("doubao")
    db.insert("checkin_records", {"account_id": acc, "checkin_date": "2026-12-20", "result": "ok",
                                  "gained_points": 10, "points_before": 100, "points_after": 110,
                                  "streak_days": 3, "attempts": 1, "code": "",
                                  "started_at": "2026-12-20 08:00:00",
                                  "finished_at": "2026-12-20 08:00:31"})
    payload = json.loads(data_export.build("checkins", "json")["text"])
    assert list(payload) == ["dataset", "format", "generated_at", "range", "limit", "count",
                            "truncated", "columns", "rows"]
    assert payload["dataset"] == "checkins" and payload["format"] == "json"
    assert payload["count"] == 1 and payload["truncated"] is False
    assert " " not in payload["generated_at"] and "T" in payload["generated_at"]
    assert [c["key"] for c in payload["columns"]] == list(data_export.CHECKIN_KEYS)
    assert [c["label"] for c in payload["columns"]] == list(data_export.CHECKIN_COLUMNS)
    row = payload["rows"][0]
    assert list(row) == list(data_export.CHECKIN_KEYS)
    assert row["started_at"] == "2026-12-20T08:00:00"
    assert row["finished_at"] == "2026-12-20T08:00:31"
    assert row["gained_points"] == 10 and row["points_after"] == 110


# ─────────────────────────────────────────── ③ 未知值：空 / null，不写 0
def test_unknown_values_are_empty_or_null_never_zero():
    acc = _account("doubao", "未知余额号")
    # 平台没在签到响应里返回余额（新记录写 points_after_known=False）：界面判「余额未知」
    db.insert("checkin_records", {"account_id": acc, "checkin_date": "2026-12-20", "result": "ok",
                                  "gained_points": 0, "points_before": 100, "points_after": 0,
                                  "detail_json": json.dumps({"points_after_known": False})})
    # 真 0 余额（前后都已知）：必须保留 0，不能被当成未知
    db.insert("checkin_records", {"account_id": acc, "checkin_date": "2026-12-21", "result": "ok",
                                  "gained_points": 0, "points_before": 0, "points_after": 0,
                                  "detail_json": json.dumps({"points_after_known": True,
                                                             "points_after_basis": "reported"})})
    payload = json.loads(data_export.build("checkins", "json")["text"])
    unknown, real_zero = payload["rows"][0], payload["rows"][1]
    assert unknown["points_after"] is None
    assert real_zero["points_after"] == 0
    rows = _csv_rows(data_export.build("checkins", "csv")["text"])
    idx = data_export.CHECKIN_KEYS.index("points_after")
    assert rows[1][idx] == ""          # 未知 → 空串，不是 0
    assert rows[2][idx] == "0"         # 真 0 → 0
    # 账号清单：今天没有签到记录 → 今日结果 / 今日获得 / 今日到期为空，不写 0
    accounts = json.loads(data_export.build("accounts", "json")["text"])["rows"]
    row = [a for a in accounts if a["id"] == acc][0]
    assert row["today_result"] is None and row["today_gained"] is None
    assert row["today_expiring"] is None


# ─────────────────────────────────────────── ④ 脱敏
# 假令牌在运行时用 uuid4 拼（文件里不留任何像凭据的字面量）：64 位十六进制正好命中脱敏的十六进制规则。
def test_export_redacts_tokens_cookies_keys_and_auth_paths():
    raw = (uuid.uuid4().hex + uuid.uuid4().hex)[:64]
    access = raw + "a"
    refresh = raw + "r"
    api_key = raw + "k"
    cookie = "Cookie: " + raw + "c"
    auth_path = "C:\\Users\\zhou\\.minimax\\auth\\prod\\cn\\mcode-public\\auth.json"
    acc = _account("minimaxcode", "脱敏号", credential={
        "accessToken": access, "refreshToken": refresh, "authFile": auth_path})
    for note in ("Authorization: Bearer " + access,
                 "refresh_token=" + refresh,
                 "api_key=" + api_key,
                 cookie,
                 "登录态从 " + auth_path + " 导入"):
        db.insert("point_ledgers", {"account_id": acc, "ts": "2026-12-20 08:00:00", "change": 1,
                                    "balance_after": 1, "reason": "signin", "note": note})
    secrets = (access, refresh, api_key, raw + "c", auth_path)
    for dataset in data_export.DATASETS:
        for fmt in data_export.FORMATS:
            text = data_export.build(dataset, fmt)["text"]
            for item in secrets:
                assert item not in text, dataset + "/" + fmt + " 泄漏了凭据：" + item[:12]
    # 账号清单里只出现「来源类型」，不出现值或路径
    accounts = json.loads(data_export.build("accounts", "json")["text"])["rows"]
    row = [a for a in accounts if a["id"] == acc][0]
    assert row["credential_source"] == "authFile"
    # 来源类型只看键名
    assert data_export.credential_source(security.encrypt(json.dumps({"refreshToken": "x"}))) == "oauth"
    assert data_export.credential_source(security.encrypt(json.dumps({"auth": {"cookie": "a=1"}}))) == "cookie"
    assert data_export.credential_source(security.encrypt(json.dumps({"ak": "a", "sk": "b"}))) == "apiKey"
    assert data_export.credential_source("") == ""
    # 普通中文 / 账号名不被误伤
    assert "登录态从" in data_export.build("ledgers", "csv")["text"]
    assert "脱敏号" in data_export.build("accounts", "csv")["text"]


def test_credential_source_never_leaks_when_undecryptable():
    acc = _account("doubao", "坏凭据号", credential={"token": "t"})
    db.update("accounts", acc, {"credential_ref": "not-a-ciphertext"})
    payload = data_export.build("accounts", "json")["text"]
    rows = json.loads(payload)["rows"]
    assert rows[0]["credential_source"] == "encrypted"
    assert "not-a-ciphertext" not in payload


# ─────────────────────────────────────────── ⑤ 上限与截断标记
def test_rows_truncated_and_marked_in_meta_and_headers(client):
    acc = _account("doubao")
    for day in range(1, 6):
        db.insert("point_ledgers", {"account_id": acc, "ts": f"2026-12-0{day} 08:00:00",
                                    "change": day, "balance_after": day, "reason": "signin", "note": ""})
    out = data_export.build("ledgers", "json", limit=2)
    payload = json.loads(out["text"])
    assert payload["count"] == 2 and payload["truncated"] is True and payload["limit"] == 2
    # 截断保留最新两行，且按时间正序输出
    assert [r["ts"][:10] for r in payload["rows"]] == ["2026-12-04", "2026-12-05"]
    assert data_export.build("ledgers", "csv", limit=2)["meta"]["truncated"] is True
    full = json.loads(data_export.build("ledgers", "json", limit=50)["text"])
    assert full["truncated"] is False and full["count"] == 5
    # 接口层：截断标记在响应头，JSON 正文里也有
    r = client.get("/api/export", params={"dataset": "ledgers", "format": "csv", "limit": 2})
    assert r.status_code == 200
    assert r.headers["x-export-truncated"] == "1"
    assert r.headers["x-export-rows"] == "2"
    assert r.headers["x-export-limit"] == "2"
    assert r.headers["x-export-dataset"] == "ledgers"
    assert r.text.startswith("\ufeff")
    assert r.headers["content-type"].startswith("text/csv")
    r = client.get("/api/export", params={"dataset": "ledgers", "format": "json", "limit": 50})
    body = r.json()
    assert r.headers["x-export-truncated"] == "0"
    assert body["truncated"] is False and body["count"] == 5


def test_default_limit_is_50000_and_configurable(monkeypatch):
    assert data_export.DEFAULT_MAX_ROWS == 50000
    from app.services import settings as st
    monkeypatch.setattr(st, "get", lambda key, default=None: "3" if key == "export_max_rows" else default)
    assert data_export.max_rows() == 3
    acc = _account("doubao")
    for day in range(1, 5):
        db.insert("point_ledgers", {"account_id": acc, "ts": f"2026-12-0{day} 08:00:00",
                                    "change": day, "balance_after": day, "reason": "signin"})
    payload = json.loads(data_export.build("ledgers", "json")["text"])
    assert payload["limit"] == 3 and payload["count"] == 3 and payload["truncated"] is True


# ─────────────────────────────────────────── ⑥ 时间范围
def test_time_range_filters_each_dataset():
    acc = _account("doubao", "区间号")
    for day in ("2026-12-01", "2026-12-15", "2026-12-28"):
        db.insert("point_ledgers", {"account_id": acc, "ts": f"{day} 08:00:00", "change": 1,
                                    "balance_after": 1, "reason": "signin"})
        db.insert("checkin_records", {"account_id": acc, "checkin_date": day, "result": "ok",
                                      "gained_points": 1, "points_before": 1, "points_after": 2})
    db.insert("point_expiries", {"account_id": acc, "points": 10, "expire_at": "2026-12-15",
                                 "status": "pending", "ref_id": "pkg:1"})
    db.insert("point_expiries", {"account_id": acc, "points": 20, "expire_at": "2027-01-20",
                                 "status": "pending", "ref_id": "pkg:2"})
    ledgers = json.loads(data_export.build("ledgers", "json", start="2026-12-10", end="2026-12-20")["text"])
    assert [r["ts"][:10] for r in ledgers["rows"]] == ["2026-12-15"]
    assert ledgers["range"] == {"start": "2026-12-10", "end": "2026-12-20"}
    checkins = json.loads(data_export.build("checkins", "json", start="2026-12-10", end="2026-12-20")["text"])
    assert [r["checkin_date"] for r in checkins["rows"]] == ["2026-12-15"]
    expiries = json.loads(data_export.build("expiries", "json", start="2026-12-01",
                                            end="2026-12-31")["text"])
    assert [r["expire_at"] for r in expiries["rows"]] == ["2026-12-15"]
    # 只给 start：之后的全要
    after = json.loads(data_export.build("ledgers", "json", start="2026-12-16")["text"])
    assert [r["ts"][:10] for r in after["rows"]] == ["2026-12-28"]


def test_account_id_filter_and_parameter_validation(client):
    a1 = _account("doubao", "甲")
    a2 = _account("trae", "乙")
    for acc in (a1, a2):
        db.insert("point_ledgers", {"account_id": acc, "ts": "2026-12-20 08:00:00", "change": 1,
                                    "balance_after": 1, "reason": "signin"})
    rows = json.loads(data_export.build("ledgers", "json", account_id=a1)["text"])["rows"]
    assert {r["account_id"] for r in rows} == {a1}
    for bad in ({"start": "2026-12-20", "end": "2026-12-01"}, {"start": "昨天"}):
        with pytest.raises(data_export.ExportError):
            data_export.build("ledgers", "csv", **bad)
    with pytest.raises(data_export.ExportError):
        data_export.build("unknown", "csv")
    with pytest.raises(data_export.ExportError):
        data_export.build("ledgers", "xml")
    assert client.get("/api/export", params={"dataset": "nope"}).status_code == 422
    assert client.get("/api/export", params={"dataset": "ledgers", "format": "xml"}).status_code == 422
    assert client.get("/api/export", params={"dataset": "ledgers", "start": "2026-12-20",
                                             "end": "2026-12-01"}).status_code == 422
    assert client.get("/api/export", params={"dataset": "ledgers", "limit": 0}).status_code == 422
    assert client.get("/api/export").status_code == 422


# ─────────────────────────────────────────── 四个数据集都能导两态
def test_all_four_datasets_export_csv_and_json():
    acc = _account("doubao", "四合一")
    db.insert("point_ledgers", {"account_id": acc, "ts": "2026-12-20 08:00:00", "change": 1,
                                "balance_after": 1, "reason": "signin"})
    db.insert("checkin_records", {"account_id": acc, "checkin_date": "2026-12-20", "result": "ok",
                                  "gained_points": 1, "points_before": 1, "points_after": 2})
    db.insert("point_expiries", {"account_id": acc, "points": 10, "expire_at": "2026-12-25",
                                 "status": "pending", "ref_id": "pkg:9"})
    for dataset in data_export.DATASETS:
        csv_out = data_export.build(dataset, "csv")
        rows = _csv_rows(csv_out["text"])
        columns, keys = data_export._SPEC[dataset]
        assert rows[0] == list(columns)
        assert len(rows) >= 2, f"{dataset} 没导出数据行"
        payload = json.loads(data_export.build(dataset, "json")["text"])
        assert [c["key"] for c in payload["columns"]] == list(keys)
        assert payload["count"] == len(payload["rows"]) >= 1
    expiries = json.loads(data_export.build("expiries", "json")["text"])["rows"]
    assert expiries[0]["points"] == 10 and expiries[0]["expire_at"] == "2026-12-25"
    assert expiries[0]["estimated"] is False

def test_accounts_truncation_keeps_newest_accounts():
    """账号数据集也按「保留最新 N 个」截断（与签到 / 流水同口径），输出仍是 id 正序。"""
    ids = [_account("doubao", "号" + str(i)) for i in range(5)]
    payload = json.loads(data_export.build("accounts", "json", limit=2)["text"])
    assert payload["truncated"] is True
    assert [r["id"] for r in payload["rows"]] == [ids[3], ids[4]]


# ─────────────────────────────────────────── 盘点：既有 CSV 导出（export_service）无 BOM / 换行 / 转义缺陷
def test_legacy_csv_export_has_bom_crlf_and_escaping():
    """既是盘点结论也是回归锁：老导出的 BOM、CRLF、引号转义、公式前缀转义都在，本批不改它的输出格式。"""
    from app.services import export_service
    acc = _account("doubao")
    db.insert("point_ledgers", {"account_id": acc, "ts": "2026-12-20 08:00:00", "change": 5,
                                "balance_after": 105, "reason": "signin",
                                "note": '=公式, 带"引号"\n换行'})
    text = export_service.ledger_csv()
    assert text.startswith("\ufeff")
    assert "\r\n" in text and "\r\r" not in text
    rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
    assert rows[0] == list(export_service.LEDGER_COLUMNS)
    # 公式前缀被前置单引号（CWE-1236），逗号 / 引号 / 换行原样反解回来
    assert rows[1][7] == "'=公式, 带\"引号\"\n换行"



def test_task_runs_csv_counts_skipped_as_done_not_unfinished():
    """任务运行导出：Qoder 免费套餐 skipped 算已完成、不进未完成数，也不再被当成失败。"""
    from app.services import export_service
    tid = db.insert("tasks", {"name": "每日签到", "cron": "0 8 * * *", "enabled": 1,
                              "adapter_actions": json.dumps([{"platform": "all", "action": "checkin"}]),
                              "created_at": db.now()})
    db.insert("task_runs", {
        "task_id": tid, "status": "success", "kind": "manual", "step": 0, "log": "",
        "results_json": json.dumps([
            {"result": "skipped", "code": "free_plan", "gained_points": 0, "message": "已跳过"},
            {"result": "failed", "code": "boom", "gained_points": 0, "message": "平台拒绝"},
            {"result": "ok", "gained_points": 100, "message": "成功"}], ensure_ascii=False),
        "started_at": db.now(), "finished_at": db.now()})
    rows = _csv_rows(export_service.task_runs_csv())
    row = next(r for r in rows[1:] if r[1] == str(tid))
    assert row[9:12] == ["3", "1", "100"]      # 结果数 / 未完成数 / 积分合计
