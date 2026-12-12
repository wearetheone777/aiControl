"""任务执行与调度：APScheduler cron 触发，执行记录入库，可手动立即运行。

设备会在调度时间休眠、关机或被系统杀掉（笔记本合盖、安卓省电），所以有两层保障：
  1. 进程还活着但定时器被挂起 → misfire_grace_time 让唤醒后仍补跑；
  2. 进程当时没在运行 → 下次启动时找出"今天已过点但没跑"的任务立即补跑。
"""
from __future__ import annotations

from datetime import datetime, time, timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from .. import config, db
from ..adapters import registry
from . import checkin_service as cs
from . import device

MISFIRE_GRACE = 20 * 3600  # 错过后多久之内仍然补跑（秒）。每日签到当天任何时候开机都应该补上，而不是跳到明天


def _log(run_id: int, line: str) -> None:
    db.conn().execute("UPDATE task_runs SET log = log || ? WHERE id = ?",
                      (f"[{config.now():%H:%M:%S}] {line}\n", run_id))


def run_task(task_id: int) -> dict:
    """执行一个任务的全部 adapter_actions。"""
    task = db.one("SELECT * FROM tasks WHERE id = ?", (task_id,))
    if not task:
        raise LookupError(f"任务不存在: {task_id}")
    run_id = db.insert("task_runs", {"task_id": task_id, "status": "running", "log": "",
                                     "started_at": db.now()})
    _log(run_id, f"开始任务: {task['name']}")
    ok, total, failed = 0, 0, 0
    for action in db.loads(task["adapter_actions"], []):
        platform = action.get("platform", "")
        act = action.get("action", "checkin")
        acct_id = action.get("account_id")

        if act == "expire_check":
            total += 1
            r = cs.check_expiries(do_notify=True)
            if r["email"] and r["email"].get("status") == "failed":
                failed += 1
                _log(run_id, f"[FAIL] 过期检查: {r['email'].get('message', '')}")
            else:
                ok += 1
                _log(run_id, f"[OK] 过期检查: 紧急{len(r['critical'])} 预警{len(r['warn'])}")
            continue

        if acct_id:
            account_ids = [acct_id] if cs.get_account(acct_id) else []
        elif platform in ("all", ""):
            account_ids = [r["id"] for r in db.all("SELECT id FROM accounts WHERE status = 'active'")]
        else:
            account_ids = [r["id"] for r in db.all(
                "SELECT id FROM accounts WHERE platform = ? AND status = 'active'", (platform,))]
        if not account_ids:
            _log(run_id, f"无匹配账号: platform={platform} account_id={acct_id}")
            failed += 1
            continue
        for account_id in account_ids:
            total += 1
            acc = cs.get_account(account_id)
            try:
                if act == "checkin":
                    r = cs.run_checkin(account_id)
                else:
                    r = {"result": "skipped", "message": f"未知 action={act}"}
                if r.get("result") in ("ok", "already"):
                    ok += 1
                    _log(run_id, f"[OK] {acc['alias']}/{acc['platform']} {act}: {r.get('message', '')}")
                else:
                    failed += 1
                    _log(run_id, f"[FAIL] {acc['alias']}/{acc['platform']} {act}: "
                                 f"{r.get('message', r.get('result', ''))}")
            except Exception as e:
                failed += 1
                _log(run_id, f"[ERR] {acc['alias']}/{acc['platform']}: {e}")

    status = "success" if failed == 0 else ("partial" if ok else "failed")
    with db.tx() as c:
        c.execute("UPDATE task_runs SET status = ?, finished_at = ? WHERE id = ?", (status, db.now(), run_id))
        c.execute("UPDATE tasks SET last_run = ? WHERE id = ?", (db.now(), task_id))
    _log(run_id, f"完成: 成功{ok} 失败{failed} 共{total}")
    run = db.one("SELECT * FROM task_runs WHERE id = ?", (run_id,))
    return {"task_id": task_id, "status": status, "ok": ok, "failed": failed,
            "log": run["log"], "run_id": run_id}


def validate_cron(cron: str) -> CronTrigger:
    try:
        return CronTrigger.from_crontab(cron, timezone=config.TIMEZONE)
    except (ValueError, TypeError) as e:
        raise ValueError(f"cron 表达式无效: {cron}（{e}）") from None


def missed_tasks(now: datetime | None = None) -> list[int]:
    """今天已过调度时间、但之后没有运行过的任务（休眠 / 关机 / 晚于调度时间才安装）。

    now 可注入以便测试；只认当天的调度时间点，且不超过 MISFIRE_GRACE。
    """
    now = now or config.now()
    due = []
    for task in db.all("SELECT id, cron, last_run FROM tasks WHERE enabled = 1"):
        try:
            trigger = validate_cron(task["cron"])
        except ValueError:
            continue
        fired = trigger.get_next_fire_time(
            None, datetime.combine(now.date(), time.min, tzinfo=trigger.timezone))
        while fired is not None and fired.replace(tzinfo=None) <= now:
            local_fired = fired.replace(tzinfo=None)
            ran_after = (task["last_run"] is not None
                         and datetime.fromisoformat(task["last_run"].replace("T", " ")) >= local_fired)
            if not ran_after and (now - local_fired).total_seconds() <= MISFIRE_GRACE:
                due.append(task["id"])
                break
            fired = trigger.get_next_fire_time(fired, fired + timedelta(seconds=1))
    return due


class Scheduler:
    def __init__(self):
        self.sched = BackgroundScheduler(timezone=config.TIMEZONE)
        self._running = False

    def start(self):
        if self._running:
            return
        self.sched.start()
        self._running = True

    def shutdown(self):
        if self._running:
            self.sched.shutdown(wait=False)
            self._running = False

    def reload(self):
        """从数据库重建全部启用任务的 cron 作业，并回写下次运行时间。"""
        self.sched.remove_all_jobs()
        for task in db.all("SELECT id, cron, enabled FROM tasks ORDER BY id"):
            next_run = None
            if task["enabled"]:
                try:
                    job = self.sched.add_job(
                        self._job, validate_cron(task["cron"]), args=[task["id"]],
                        id=f"task_{task['id']}", replace_existing=True,
                        misfire_grace_time=MISFIRE_GRACE, coalesce=True)
                    next_run = job.next_run_time.replace(tzinfo=None).isoformat()
                except ValueError:
                    next_run = None
            db.update("tasks", task["id"], {"next_run": next_run})
        # 安卓端：后台作业的时间点要跟着新的调度时间走（桌面端无此钩子，静默跳过）
        device.reschedule()

    def catch_up(self) -> list[int]:
        """启动时补跑错过的任务（在调度线程里立即执行，不阻塞启动）。"""
        if not self._running:
            return []
        due = missed_tasks()
        for task_id in due:
            self.sched.add_job(self._job, "date", args=[task_id],
                               id=f"catchup_{task_id}", replace_existing=True)
        return due

    def _job(self, task_id: int):
        task = db.one("SELECT enabled FROM tasks WHERE id = ?", (task_id,))
        if task and task["enabled"]:
            run_task(task_id)

    def list_jobs(self):
        return sorted(({"id": j.id, "next_run": db.iso(str(j.next_run_time))} for j in self.sched.get_jobs()),
                      key=lambda x: x["id"])


scheduler = Scheduler()
