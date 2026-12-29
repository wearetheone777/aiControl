"""备份保留份数可配（backup_keep）+ 占用可见 + 清理白名单（2026-12-29）。

三件事，口径都在这里：

1. 保留份数：新键 ``backup_keep``（默认 14、范围 3–90）是面板唯一入口；0 / 负数 / 越界 / 非整数
   **必须被拒且说清是哪个键、合法范围是多少**，不能悄悄落到默认值。旧键 ``auto_backup_keep``
   （老面板 / 老脚本在写，范围 1–60）仍然认，两个键取**最近写入**的那份生效。
2. 占用可见：备份目录的总数 / 总占用 / 最老最新时间，并按「自动备份 / 手工文件 / 安全快照」三类
   分别给数量与体积——分组用的是清理白名单那一套判定，不另造一份口径。
3. 清理白名单：只删本工具生成的普通自动备份（``auto-YYYYMMDD-HHMMSS.json``）。手工放进目录的文件、
   ``auto-safety-*`` 安全快照、历史 ``*.db.bak-*`` 一律不删；最近 24 小时内被演练台账引用的那份也不删。

全部在临时数据目录里跑（conftest 的 AICTRL_DATA_DIR + 夹具 monkeypatch config.DATA_DIR），
不读写真实 ``backend/data/``，也不删任何真实备份。
"""
import json
import os
from datetime import datetime
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.main import app
from app.services import backup_policy, backup_service
from app.services import settings as st


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "data" / ".secret.key")
    from app import security as sec
    sec._fernet.cache_clear()
    init_db()
    reset_data()
    yield
    reset_data()
    sec._fernet.cache_clear()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def folder() -> Path:
    return Path(backup_service.backups_dir())


def own(stamp: str) -> str:
    """写一份真的 v2 自动备份（本机密钥），返回文件名。"""
    return backup_service.write_auto_backup(stamp)["filename"]


def safety(stamp: str) -> str:
    return backup_service.write_auto_backup(stamp, safety=True)["filename"]


def manual(name: str, size: int = 64) -> Path:
    """手工放进备份目录的文件（模拟用户自己拷进来的备份 / 历史 .db.bak-*）。"""
    folder().mkdir(parents=True, exist_ok=True)
    path = folder() / name
    path.write_bytes(b"x" * size)
    return path


# ---------------------------------------------------------------- ① 配置项生效 + 非法值被拒
def test_backup_keep_defaults_to_14_and_applies(client):
    assert st.BACKUP_KEEP_DEFAULT == 14
    assert st.backup_keep() == 14
    assert backup_policy.policy()["keep"] == 14
    assert backup_service.auto_keep() == 14
    data = client.get("/api/backup/auto").json()["data"]
    assert data["keep"] == 14 and data["keep_min"] == 3 and data["keep_max"] == 90

    # 改成 30：设置、策略、接口三处同时生效
    r = client.put("/api/notify/config", json={"backup_keep": 30})
    assert r.status_code == 200, r.text
    assert r.json()["backup_keep"] == 30
    assert st.backup_keep() == 30
    assert backup_policy.policy()["keep"] == 30
    assert client.get("/api/backup/auto").json()["data"]["keep"] == 30

    # 下限 3、上限 90 都是合法值
    assert client.put("/api/notify/config", json={"backup_keep": 3}).status_code == 200
    assert client.put("/api/notify/config", json={"backup_keep": 90}).status_code == 200
    assert backup_policy.policy()["keep"] == 90

    # 只影响后续清理：改配置不会动已经躺在目录里的文件
    names = [own(stamp) for stamp in ("2026-12-14T03:00:00", "2026-12-15T03:00:00",
                                      "2026-12-16T03:00:00", "2026-12-17T03:00:00")]
    client.put("/api/notify/config", json={"backup_keep": 3})
    assert sorted(p.name for p in folder().iterdir()) == sorted(names)


@pytest.mark.parametrize("bad, tip", [(0, "3–90"), (-5, "3–90"), (2, "3–90"), (91, "3–90"),
                                       (1000, "3–90"), (4.5, "整数"), ("abc", "整数"), (True, "整数")])
def test_backup_keep_rejects_zero_negative_out_of_range_and_non_integer(client, bad, tip):
    r = client.put("/api/notify/config", json={"backup_keep": bad})
    assert r.status_code == 422, (bad, r.status_code, r.text)
    detail = r.json()["detail"]
    assert "backup_keep" in detail and tip in detail, detail
    assert backup_policy.policy()["keep"] == 14          # 被拒的写入不改生效值

    with pytest.raises(ValueError) as err:
        st.update({"backup_keep": bad})
    assert "backup_keep" in str(err.value) and tip in str(err.value)


# ---------------------------------------------------------------- ② 清理只删本工具自动备份
def test_prune_only_removes_own_auto_backups():
    st.update({"backup_keep": 3, "auto_backup_days": 3650, "auto_backup_max_mb": 0})
    own_names = [own(stamp) for stamp in ("2020-01-01T03:00:00", "2026-12-18T03:00:00",
                                          "2026-12-19T03:00:00", "2026-12-20T03:00:00")]
    safety_name = safety("2026-12-20T03:30:00")
    others = ["manual-keep.json", "aicontrol.db.bak-20261101", "auto-not-ours.json",
              "backup-2026-01-01.json"]
    for name in others:
        manual(name)

    result = backup_policy.prune("2026-12-21T03:00:00")
    assert result["removed"] == [own_names[0]], result
    assert not (folder() / own_names[0]).exists()
    for name in [own_names[1], own_names[2], own_names[3], safety_name, *others]:
        assert (folder() / name).exists(), f"不该删 {name}"
    assert result["count_after"] == 3          # 只数本工具自动备份（安全快照与手工文件不算）


# ---------------------------------------------------------------- ③ 占用统计
def test_occupancy_reports_totals_groups_and_times(client):
    # 一份都没有时也要给出一份干净的空账（不能因为目录不存在就 500 或少了字段）
    empty = client.get("/api/backup/occupancy").json()["data"]
    assert empty["count"] == 0 and empty["bytes"] == 0
    assert empty["oldest_at"] is None and empty["newest_at"] is None
    assert empty["keep_estimate"]["bytes"] == 0

    auto_a = own("2026-12-18T03:00:00")
    auto_b = own("2026-12-19T03:00:00")
    safety_name = safety("2026-12-19T03:10:00")
    manual_json = manual("manual-keep.json", 1000)
    manual_bak = manual("aicontrol.db.bak-20261101", 2000)
    old = datetime(2019, 5, 1, 12, 0, 0)
    os.utime(manual_bak, (old.timestamp(), old.timestamp()))

    sizes = {p.name: p.stat().st_size for p in folder().iterdir() if p.is_file()}
    stamps = [p.stat().st_mtime for p in folder().iterdir() if p.is_file()]
    data = client.get("/api/backup/occupancy").json()["data"]
    assert data["count"] == len(sizes) == 5
    assert data["bytes"] == sum(sizes.values())
    assert data["mb"] == round(sum(sizes.values()) / 1048576, 2)

    groups = data["groups"]
    for group in groups.values():                      # 内部暂存键不能漏到接口里
        assert not [key for key in group if key.startswith("_")], group
    assert groups["auto"]["count"] == 2
    assert groups["auto"]["bytes"] == sizes[auto_a] + sizes[auto_b]
    assert groups["auto"]["deletable"] is True
    assert groups["safety"]["count"] == 1 and groups["safety"]["bytes"] == sizes[safety_name]
    assert groups["safety"]["deletable"] is False
    assert groups["manual"]["count"] == 2
    assert groups["manual"]["bytes"] == sizes[manual_json.name] + 2000 == 3000
    assert groups["manual"]["deletable"] is False

    # 最老 / 最新按文件时间算（手工文件没有文件名时间戳，也要算进去）
    assert data["oldest_at"] == "2019-05-01T12:00:00"
    assert data["newest_at"] == datetime.fromtimestamp(max(stamps)).strftime("%Y-%m-%dT%H:%M:%S")
    assert groups["manual"]["oldest_at"] == "2019-05-01T12:00:00"

    # 「保留 N 份 ≈ X MB」按自动备份的平均大小估
    avg = (sizes[auto_a] + sizes[auto_b]) / 2
    assert data["keep_estimate"]["keep"] == 14
    assert data["keep_estimate"]["count"] == 2
    assert data["keep_estimate"]["bytes"] == int(avg * 14)
    st.update({"backup_keep": 5})
    assert client.get("/api/backup/occupancy").json()["data"]["keep_estimate"]["keep"] == 5


# ---------------------------------------------------------------- ④ 正在被演练引用的那份不删
def test_prune_spares_backup_referenced_by_recent_drill():
    st.update({"backup_keep": 3, "auto_backup_days": 3650, "auto_backup_max_mb": 0})
    names = [own(stamp) for stamp in ("2026-12-18T03:00:00", "2026-12-19T03:00:00",
                                      "2026-12-20T03:00:00", "2026-12-21T03:00:00")]
    db.insert("backup_drill_runs", {"trigger": "manual", "run_date": "2026-12-21",
                                    "started_at": "2026-12-21T03:00:00",
                                    "finished_at": "2026-12-21T03:00:05",
                                    "file_name": names[0], "file_size": 1,
                                    "conclusion": "ok", "state": "ok"})

    result = backup_policy.prune("2026-12-21T03:10:00")
    assert names[0] not in result["removed"]
    assert (folder() / names[0]).exists(), "正在被演练引用的那份被删了"
    assert any(item["filename"] == names[0] for item in result.get("protected") or []), result
    assert result["removed"] == [names[1]]          # 份数照样要收到 keep，删的是次旧的
    assert result["count_after"] == 3

    # 过了保护窗口（24 小时）照常按份数清理：再写一份，最旧的这份就轮到它了
    own("2026-12-22T03:00:00")
    later = backup_policy.prune("2026-12-30T03:00:00")
    assert names[0] in later["removed"], later


# ---------------------------------------------------------------- 面板接线：配置项 + 占用卡片
def test_panel_renders_keep_config_and_occupancy_card():
    dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    settings_js = (dist / "js" / "pages" / "settings.js").read_text("utf-8")
    assert 'id="auto-backup-keep"' in settings_js
    assert 'min="3" max="90"' in settings_js          # 输入框的范围跟着后端口径走
    assert "function occupancyBox(" in settings_js and "${occupancyBox(info)}" in settings_js
    for label in ("备份总数", "备份总占用", "最老一份", "最新一份", "保留 "):
        assert label in settings_js, label
    assert "≈" in settings_js                             # 「保留 N 份 ≈ X MB」
    app_js = (dist / "js" / "app.js").read_text("utf-8")
    assert "backup_keep: keep" in app_js                  # 面板读写的键与后端一致
    assert "3–90 之间" in app_js                            # 前端也先拦一道，不只靠后端 422


# ---------------------------------------------------------------- ⑤ 默认值 14 不变
def test_default_keep_is_still_14_and_legacy_key_still_works():
    assert st.BACKUP_KEEP_DEFAULT == 14
    assert st.public()["backup_keep"] == 14
    assert st.backup_keep() == 14
    assert st.get("auto_backup_keep") == 14
    assert backup_service.auto_keep() == 14
    assert backup_policy.policy()["keep"] == 14

    # 旧键（老面板 / 老脚本还在写）依然生效，新键写入后以最近写入者为准
    st.update({"auto_backup_keep": 5})
    assert st.backup_keep() == 5 and backup_policy.policy()["keep"] == 5
    st.update({"backup_keep": 9})
    assert st.backup_keep() == 9 and backup_policy.policy()["keep"] == 9
