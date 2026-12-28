"""自动备份「开箱可用」门禁与保留语义（本批：auto-backup-gate）。

调查结论（用本文件锁定）：
1. 设置页那句「// 定时自动备份仅管理员可用」不是门禁，是前端模板字符串里没被注释掉的 JS 注释
   （frontend/dist/js/pages/settings.js:662），被当作文本渲染。真正的判定只有前端
   `AUTH.mode === 'multi' && !isAdmin()`；后端 web.require_admin 在 single 模式直接放行。
2. 启用条件只看配置：settings.auto_backup_time（默认 03:30，留空 = 关闭），与账号角色无关。
3. 真实缺口：桌面端 03:30 通常没在跑，CronTrigger 不补跑 → 单用户装机后永远「还没有自动备份」。
   本批加启动补跑（backup_check 一次性作业 → backup_policy.catch_up）。
4. 保留语义：「份数」与「天数」是两条独立上限、取更严的那个（AND）。此前 天数 最小只能是 1，
   用户把份数调到 30 仍被默认 14 天卡住（实测 keep=30/days=14 只留 15 份）。本批允许 days=0（不限）。

全部用临时数据目录（.testdata-abgate），不碰真实 data/。
"""
import json
import os
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-abgate")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.main import app
from app.services import backup_policy, backup_service
from app.services import settings as st
from app.services import task_service as ts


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


def folder():
    return backup_service.backups_dir()


def files():
    return sorted(p.name for p in folder().glob("auto-*.json")) if folder().is_dir() else []


def make(stamps):
    return [backup_service.write_auto_backup(stamp)["filename"] for stamp in stamps]


# ① 默认配置：作业进面板清单、时间就是 03:30、单用户模式没有任何角色门禁
def test_default_config_schedules_auto_backup_and_has_no_role_gate():
    with TestClient(app) as c:
        jobs = {job["id"]: job["next_run"] for job in c.get("/api/tasks/jobs/now").json()["jobs"]}
        assert "auto_backup" in jobs, f"默认配置下没有挂上定时自动备份：{sorted(jobs)}"
        assert jobs["auto_backup"][11:16] == "03:30"
        # 启用条件只看配置
        assert st.auto_backup_time() == (3, 30)
        # 单用户模式：宿主级备份接口不看角色（require_admin 直接放行）
        listing = c.get("/api/backup/auto")
        assert listing.status_code == 200, listing.text
        assert listing.json()["data"]["time"] == "03:30"
        assert listing.json()["data"]["keep"] == 14
        # 一次性补跑检查是内部作业，不进面板清单
        assert "backup_check" not in jobs


# ② 调度器登记的那个可调用对象真跑一次 → v2 备份 + manifest，且能被清理策略校验
def test_scheduled_job_really_writes_v2_backup_with_manifest():
    with TestClient(app):
        job = ts.scheduler.sched.get_job("auto_backup")
        assert job is not None, "auto_backup 作业没有登记"
        job.func()                       # 走调度器登记的函数，而不是直接调服务
    made = files()
    assert len(made) == 1, made
    envelope = json.loads((folder() / made[0]).read_text(encoding="utf-8"))
    assert envelope["format"] == backup_service.FORMAT
    assert envelope["version"] == 2
    assert envelope["manifest"]["algorithm"] == "sha256"
    assert set(backup_service.REQUIRED_V2_TABLES) <= set(envelope["manifest"]["sha256"])
    assert backup_service.verify_auto_backup(made[0]) == (True, "")
    # 审计留痕（触发来源是定时）
    rows = db.all("SELECT action, detail FROM audit_logs WHERE action LIKE 'backup.auto%'")
    assert rows and '"trigger": "scheduled"' in rows[-1]["detail"]


# ③ 关掉（时间留空）就不排期、也不产出；补跑同样不动手
def test_disabled_config_never_schedules_or_runs():
    st.update({"auto_backup_time": ""})
    with TestClient(app):
        jobs = {job.id for job in ts.scheduler.sched.get_jobs()}
        assert "auto_backup" not in jobs and "backup_check" not in jobs
    assert backup_policy.enabled() == (False, "自动备份时间留空（关闭）")
    out = backup_policy.catch_up()
    assert out["ran"] is False and "留空" in out["reason"]
    assert files() == []


# ④ 保留份数与保留天数：两条都真的生效，且 days=0 表示不限天数（份数说了算）
def test_keep_and_days_are_both_effective_and_days_zero_means_unlimited():
    # 份数生效
    st.update({"auto_backup_keep": 3, "auto_backup_days": 3650, "auto_backup_max_mb": 0})
    make([f"2026-12-{day:02d}T03:30:00" for day in (10, 11, 12, 13, 14)])
    result = backup_policy.prune("2026-12-15T08:00:00")
    assert result["count_after"] == 3, result["removed"]

    # 天数生效
    st.update({"auto_backup_keep": 60, "auto_backup_days": 2, "auto_backup_max_mb": 0})
    result = backup_policy.prune("2026-12-15T08:00:00")
    assert result["count_after"] == 2, result["removed"]

    # days=0 = 不限天数：份数调到 30 就真的留 20 份（修复前被默认 14 天卡成 15 份）
    st.update({"auto_backup_keep": 30, "auto_backup_days": 0, "auto_backup_max_mb": 0})
    for path in folder().iterdir():
        path.unlink()
    make([f"2026-12-{day:02d}T03:30:00" for day in range(1, 21)])
    assert backup_policy.policy()["days"] == 0
    result = backup_policy.prune("2026-12-20T08:00:00")
    assert result["count_after"] == 20, result["removed"]
    # 面板读到的仍是整数（0 = 不限），不是 None
    with TestClient(app) as c:
        data = c.get("/api/backup/auto").json()["data"]
        assert data["days"] == 0 and data["keep"] == 30


# ⑤ 启动补跑：昨晚 03:30 关机、今天 08:00 开机 → 补出一份；同一天再启动不重复
def test_startup_catch_up_covers_missed_daily_backup():
    backup_service.write_auto_backup("2026-12-27T03:30:00")
    before = files()
    assert len(before) == 1
    out = backup_policy.catch_up("2026-12-28T08:00:00")
    assert out["ran"] is True and out["ok"] is True, out
    assert out["trigger"] == "catch_up"
    assert len(files()) == 2
    assert backup_service.verify_auto_backup(out["filename"]) == (True, "")
    # 同一天再开机（或多次启动）不再补
    again = backup_policy.catch_up("2026-12-28T09:30:00")
    assert again["ran"] is False
    assert len(files()) == 2


# ⑥ 一份都还没有（刚装机）也要补，且补完按保留策略清理
def test_first_start_without_any_backup_runs_one():
    out = backup_policy.catch_up("2026-12-28T08:00:00")
    assert out["ran"] is True and out["ok"] is True, out
    assert len(files()) == 1


# ⑦ 补跑作业真的挂在调度器上（启动后 60 秒的一次性检查），关掉时不留
def test_startup_registers_one_shot_backup_check_job():
    with TestClient(app):
        ids = {job.id for job in ts.scheduler.sched.get_jobs()}
        assert "backup_check" in ids, ids
    st.update({"auto_backup_time": ""})
    with TestClient(app):
        ids = {job.id for job in ts.scheduler.sched.get_jobs()}
        assert "backup_check" not in ids


# ⑧ 时间写坏了：说清楚为什么没排期（不再静默）
def test_invalid_saved_time_reports_reason_instead_of_silent_skip():
    with db.tx() as conn:
        conn.execute("INSERT OR REPLACE INTO settings (owner_id, key, value, updated_at) VALUES (0, ?, ?, ?)",
                     ("auto_backup_time", json.dumps("3:5pm"), db.now()))
    enabled, reason = backup_policy.enabled()
    assert enabled is False and "3:5pm" in reason and "HH:MM" in reason
