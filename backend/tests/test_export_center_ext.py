"""导出中心扩展三类数据集（凭据告警台账 / 备份清单 / 趋势数据）的验收用例。

五条验收：
 ① 三类都导 CSV / JSON，列头稳定（与 _SPEC 一致），CSV 带 BOM；
 ② 未知值导出为空 + JSON known=false（不是 0），且真 0 不被误判成未知；
 ③ 时间范围与账号过滤生效（含默认近 30 天、趋势 90 天上限），行数 / 范围 / 生成时间在结果里可见；
 ④ 脱敏：令牌形状的长串与完整账号名都不出现在导出内容里（原因句里的原名也要打码）；
 ⑤ 无数据时导出的是一份只有表头的合法文件，不报错。

反向验证（见汇报）：把 _trend_rows 的未知值改成写 0，② 必须变红。
数据目录沿用 backend/tests/.testdata；备份文件放在临时目录（monkeypatch backups_dir），不写真实 data/。
"""
import csv
import io
import json
import os
import uuid
from datetime import date, datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import config, db  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402
from app.services import backup_service, data_export  # noqa: E402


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


def _today() -> str:
    return config.today().isoformat()


def _account(platform="doubao", alias="测试号", status="active") -> int:
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": status,
                                  "created_at": db.now()})


def _alert(account_id, *, day="2026-12-20", kind="expiring_soon", alias="测试号", platform="doubao",
           reason="凭据 12.5 小时后到期", read=False) -> int:
    return db.insert("cred_alerts", {
        "account_id": account_id, "kind": kind, "event_date": day, "alias": alias,
        "platform": platform, "reason": reason, "expire_at": "2026-12-21T06:00:00",
        "expires_in_hours": 12.5, "action": "relogin", "action_label": "重新登录",
        "seen_at": db.now(), "read_at": db.now() if read else None, "updated_at": db.now()})


def _backup_file(folder, name, *, with_manifest=True):
    """造一份最小的备份信封（带 / 不带 manifest）：导出只看文件尾部有没有 manifest，不解析内容。"""
    payload = {"format": "aicontrol-backup", "version": 2, "tables": ["accounts"]}
    if with_manifest:
        payload["manifest"] = {"algorithm": "sha256", "counts": {"accounts": 1},
                               "sha256": {"accounts": "0" * 64}}
    path = folder / name
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _csv_rows(text):
    assert text.startswith("\ufeff"), "CSV 必须以 UTF-8 BOM 开头，Excel 打开中文才不乱码"
    return list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))


# ─────────────────────────────────────────── ① 三类都能导两态，列头稳定
def test_three_new_datasets_export_csv_and_json(tmp_path, monkeypatch):
    monkeypatch.setattr(backup_service, "backups_dir", lambda: tmp_path)
    acc = _account("doubao", "扩展批号")
    _alert(acc)
    db.insert("checkin_records", {"account_id": acc, "checkin_date": _today(), "result": "ok",
                                  "gained_points": 5, "points_before": 100, "points_after": 105})
    db.insert("balance_snapshots", {"account_id": acc, "day": _today(), "balance": 105})
    _backup_file(tmp_path, "auto-20261229-033000.json")
    assert set(data_export.NEW_DATASETS) == {"cred_alerts", "backups", "trends"}
    for dataset in data_export.NEW_DATASETS:
        columns, keys = data_export._SPEC[dataset]
        csv_out = data_export.build(dataset, "csv")
        assert csv_out["media_type"].startswith("text/csv")
        lines = _csv_rows(csv_out["text"])
        assert lines[0] == list(columns), dataset + " CSV 列头变了"
        assert len(lines) >= 2, dataset + " 没导出数据行"
        assert "\r\n" in csv_out["text"]
        payload = json.loads(data_export.build(dataset, "json")["text"])
        assert payload["dataset"] == dataset and payload["format"] == "json"
        assert [c["key"] for c in payload["columns"]] == list(keys)
        assert [c["label"] for c in payload["columns"]] == list(columns)
        assert payload["count"] == len(payload["rows"]) >= 1
        assert list(payload["rows"][0]) == list(keys)
    # 趋势数据一共产出「按日 × 指标」多行，指标与单位是面板上的说法
    trends = json.loads(data_export.build("trends", "json")["text"])["rows"]
    assert {r["metric"] for r in trends} == {"积分余额", "签到成功率", "到期积分"}
    # 合计行的分组名是「全部账号」：它不是账号名，不能被当成别名打码
    assert {r["group"] for r in trends} == {"全部账号"}
    assert {r["unit"] for r in trends if r["metric"] == "签到成功率"} == {"%"}
    # 备份清单：manifest 有无、大小带单位、时间 ISO
    backup = json.loads(data_export.build("backups", "json")["text"])["rows"][0]
    assert backup["filename"] == "auto-20261229-033000.json"
    assert backup["manifest"] is True and backup["safety"] is False
    assert backup["size_kb"] >= 0 and backup["created_at"] == "2026-12-29T03:30:00"


# ─────────────────────────────────────────── ② 未知：空 + known=false，绝不写 0
def test_unknown_values_export_empty_and_known_false(tmp_path, monkeypatch):
    monkeypatch.setattr(backup_service, "backups_dir", lambda: tmp_path)
    acc = _account("doubao", "未知号")          # 没有任何余额快照 / 到期记录
    _backup_file(tmp_path, "auto-20261229-033000.json")   # 也从来没演练过
    today = _today()
    rows = json.loads(data_export.build("trends", "json", start=today, end=today)["text"])["rows"]
    balance = [r for r in rows if r["metric"] == "积分余额"]
    assert balance, "当天应有余额行（未知也是行）"
    assert all(r["value"] is None and r["known"] is False for r in balance)
    assert all(r["value"] != 0 for r in balance), "未知被写成了 0"
    csv_lines = _csv_rows(data_export.build("trends", "csv", start=today, end=today)["text"])
    metric_at = data_export.TREND_KEYS.index("metric")
    value_at = data_export.TREND_KEYS.index("value")
    known_at = data_export.TREND_KEYS.index("known")
    balance_lines = [r for r in csv_lines[1:] if r[metric_at] == "积分余额"]
    assert balance_lines and all(r[value_at] == "" for r in balance_lines)
    assert all(r[known_at] == "否" for r in balance_lines)
    # 备份：没演练过 → 结论 / 时间都为空，不是「一致」
    backup = json.loads(data_export.build("backups", "json")["text"])["rows"][0]
    assert backup["drill_conclusion"] is None and backup["drill_at"] is None
    backup_csv = _csv_rows(data_export.build("backups", "csv")["text"])[1]
    assert backup_csv[data_export.BACKUP_KEYS.index("drill_conclusion")] == ""
    # 真 0 不能被当成未知：给了今天的余额快照 0 → value=0，known=true
    db.insert("balance_snapshots", {"account_id": acc, "day": today, "balance": 0})
    zero = [r for r in json.loads(data_export.build("trends", "json", start=today, end=today)["text"])["rows"]
            if r["metric"] == "积分余额" and r["date"] == today][0]
    assert zero["value"] == 0 and zero["known"] is True


# ─────────────────────────────────────────── ③ 时间范围 / 账号过滤 / 结果里的范围与行数
def test_time_range_account_filter_and_meta(client, tmp_path, monkeypatch):
    # 默认近 30 天窗口跟着「今天」走：把时钟钉在 2026-12-30，三条告警（12-01 / 12-15 / 12-20）
    # 才都落在窗口内。不钉的话用例只在 12-30 当天绿，12-31 起 12-01 那条会滑出窗口（日期敏感误红）。
    monkeypatch.setattr(config, "today", lambda: date(2026, 12, 30))
    monkeypatch.setattr(config, "now", lambda: datetime(2026, 12, 30, 12, 0))
    monkeypatch.setattr(backup_service, "backups_dir", lambda: tmp_path)
    today = date.fromisoformat(_today())
    day1 = (today - timedelta(days=23)).isoformat()   # 三条约都在默认近 30 天窗口内
    day2 = (today - timedelta(days=9)).isoformat()
    day3 = (today - timedelta(days=4)).isoformat()
    a1 = _account("doubao", "甲号")
    a2 = _account("trae", "乙号")
    _alert(a1, day=day1)
    _alert(a1, day=day2, kind="no_session")
    _alert(a2, day=day3)
    rows = json.loads(data_export.build("cred_alerts", "json",
                                       start=(today - timedelta(days=14)).isoformat(),
                                       end=(today - timedelta(days=6)).isoformat())["text"])["rows"]
    assert [r["event_date"] for r in rows] == [day2]
    rows = json.loads(data_export.build("cred_alerts", "json", account_id=a2)["text"])["rows"]
    assert {r["account_id"] for r in rows} == {a2}
    # 默认近 30 天：不给范围时 start = 今天 - 29 / end = 今天，notes 里说明这是默认来的
    out = data_export.build("cred_alerts", "json")
    assert out["meta"]["range_defaulted"] is True
    assert out["meta"]["end"] == today.isoformat()
    assert out["meta"]["start"] == (today - timedelta(days=29)).isoformat()
    assert any("默认近 30 天" in note for note in out["meta"]["notes"])
    # 备份按备份时间筛（时间戳来自文件名）
    _backup_file(tmp_path, "auto-20261229-033000.json")
    assert data_export.build("backups", "json", start="2026-12-30", end="2027-01-05")["meta"]["rows"] == 0
    assert data_export.build("backups", "json", start="2026-12-28", end="2026-12-30")["meta"]["rows"] == 1
    # 趋势：请求 200 天按 90 天上限算，实际窗口写进 meta，行数不超上限
    wide = data_export.build("trends", "json", start=(today - timedelta(days=199)).isoformat(),
                            end=today.isoformat())
    assert wide["meta"]["rows"] <= 90 * 3
    assert wide["meta"]["start"] >= (today - timedelta(days=89)).isoformat()
    assert wide["meta"]["end"] == today.isoformat()
    assert any("90" in note for note in wide["meta"]["notes"])
    # 结果里能看到「导出行数 / 时间范围 / 生成时间」：预览与响应头都给
    preview = client.get("/api/export", params={"dataset": "cred_alerts", "preview": 1}).json()
    assert preview["preview"] is True and preview["rows"] == 3
    assert preview["start"] and preview["end"] and preview["generated_at"]
    assert preview["filename"].startswith("aicontrol-cred_alerts-")
    r = client.get("/api/export", params={"dataset": "cred_alerts", "format": "csv"})
    assert r.status_code == 200
    assert r.headers["x-export-range-start"] == preview["start"]
    # 生成时间两次取值必然差几毫秒：只要同样是一份 ISO 时间（同一天同一时段）即可
    assert r.headers["x-export-generated-at"][:16] == preview["generated_at"][:16]
    assert "T" in r.headers["x-export-generated-at"]


# ─────────────────────────────────────────── ④ 脱敏：令牌长串 / 完整账号名都不出现
def test_new_datasets_redact_tokens_and_mask_aliases(tmp_path, monkeypatch):
    monkeypatch.setattr(backup_service, "backups_dir", lambda: tmp_path)
    raw = (uuid.uuid4().hex + uuid.uuid4().hex)[:64]      # 64 位十六进制：正好命中脱敏规则
    full_alias = "很长的真实账号名字"
    acc = _account("doubao", full_alias)
    _alert(acc, alias=full_alias, reason="Authorization: Bearer " + raw)
    # 原因句里带原名（没有令牌，脱敏不会把它整段抹掉）：这条专门验「别名打码也进了自由文本」
    _alert(acc, kind="renew_failed", alias=full_alias, reason="账号 " + full_alias + " 续期失败")
    _backup_file(tmp_path, "auto-20261229-033000.json")
    db.insert("balance_snapshots", {"account_id": acc, "day": _today(), "balance": 88})
    for dataset in data_export.NEW_DATASETS:
        for fmt in data_export.FORMATS:
            text = data_export.build(dataset, fmt)["text"]
            assert raw not in text, dataset + "/" + fmt + " 泄漏了令牌形状的长串"
            assert full_alias not in text, dataset + "/" + fmt + " 泄漏了完整账号名"
    masked = full_alias[0] + "*" * (len(full_alias) - 2) + full_alias[-1]
    # 按账号分组的趋势行，分组名就是账号名 → 同样打码
    per_account = json.loads(data_export.build("trends", "json", account_id=acc, start=_today(),
                                               end=_today())["text"])["rows"]
    assert per_account and {row["group"] for row in per_account} == {masked}
    alerts = json.loads(data_export.build("cred_alerts", "json")["text"])["rows"]
    assert {row["alias"] for row in alerts} == {masked}
    renew = [row for row in alerts if row["kind_label"] == "续期失败"][0]
    assert masked in renew["reason"], "原因句里的账号名也要换成打码形式"
    assert full_alias not in renew["reason"]


# ─────────────────────────────────────────── ⑤ 无数据：只有表头的合法文件，不报错
def test_empty_data_exports_header_only_file(client, tmp_path, monkeypatch):
    monkeypatch.setattr(backup_service, "backups_dir", lambda: tmp_path)     # 空目录：一份备份也没有
    for dataset in ("cred_alerts", "backups"):
        columns, _keys = data_export._SPEC[dataset]
        lines = _csv_rows(data_export.build(dataset, "csv")["text"])
        assert lines == [list(columns)], dataset + " 无数据时应只有表头"
        payload = json.loads(data_export.build(dataset, "json")["text"])
        assert payload["count"] == 0 and payload["rows"] == [] and payload["truncated"] is False
    r = client.get("/api/export", params={"dataset": "cred_alerts", "format": "csv"})
    assert r.status_code == 200 and r.headers["x-export-rows"] == "0"
    assert r.text.startswith("\ufeff")
    r = client.get("/api/export", params={"dataset": "backups", "format": "json"})
    assert r.status_code == 200 and json.loads(r.text)["count"] == 0
    # 趋势：一个账号都没有时仍是「未知行」而不是报错，且不写 0
    trends = json.loads(data_export.build("trends", "json")["text"])
    assert trends["count"] >= 1
    assert all(row["value"] is None or row["value"] != 0 or row["known"] for row in trends["rows"])
