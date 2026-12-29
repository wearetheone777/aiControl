"""pytest 配置：无论从哪个目录启动，都把 backend/ 放进 sys.path，保证 `import app` 可用。"""
import os
import sys
from pathlib import Path

_BACKEND = str(Path(__file__).resolve().parents[1])
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

# 测试进程必须在测试数据目录里启动：个别测试模块在 import app.* 之后才设置 AICTRL_DATA_DIR，
# 而 app.config 在首次导入时就把 DATA_DIR / DB_PATH 固定下来。这里在任何测试模块导入之前先兜底，
# 避免从主目录跑 pytest 时（主目录存在真实 backend/data/aicontrol.db）把 DB_PATH 绑到真实账号库。
_TESTS_DIR = Path(__file__).resolve().parent
_REAL_DATA_DIR = (_TESTS_DIR.parent / "data").resolve()
_ENV_DATA_DIR = os.environ.get("AICTRL_DATA_DIR", "").strip()
_env_is_real = False
if _ENV_DATA_DIR:
    try:
        _env_is_real = Path(_ENV_DATA_DIR).resolve() == _REAL_DATA_DIR
    except OSError:
        _env_is_real = True
if not _ENV_DATA_DIR or _env_is_real:
    os.environ["AICTRL_DATA_DIR"] = str(_TESTS_DIR / ".testdata")
os.environ.setdefault("AICTRL_SEED", "0")

import pytest  # noqa: E402


def pytest_configure(config):
    # 分组标记：`python -m pytest tests -m isolation -q` 只跑多用户隔离对撞（test_isolation_drill.py，
    # 起本机 second instance，约 10–20 秒）。默认全量里也带着它；环境起不了实例时它自己 skip。
    config.addinivalue_line("markers", "isolation: 多用户隔离对撞自检（起本机 second instance 跑 "
                                        "tools/verify_multiuser_isolation.py，约 10–20 秒；环境不支持时 skip）")


@pytest.fixture()
def clock_before_deadline(monkeypatch):
    """固定「现在」到当天 09:00（补跑截止 22:00 之前）：让与补跑截止有关的用例不再依赖跑测试的时刻。

    为什么（2026-12-29 23:5x 实测）：task_service.plan_retry 在「下一轮补跑时刻 >= 当天 deadline
    （默认 22:00）」时返回 None → retry_at 为空 → 整轮由 partial 落成 failed。同一批用例 15:33 跑绿、
    23:31 跑红，与被测口径无关 → 属于用例自身的时钟依赖（latent flake）。
    修法与 test_xhx_tasks.py 的兄弟用例一致：把 config.now 钉在截止之前，断言一字不改。
    三条用例共用这一个 fixture（不按用例各造一份），需要「过截止」那条行为时用返回的 state 往前拨。
    """
    from datetime import datetime, time

    from app import config

    real_today = config.today()          # 取真实当天（钉时间前取，钉完之后 config.today 仍跟着走）
    state = {"t": datetime.combine(real_today, time(9, 0))}
    monkeypatch.setattr(config, "now", lambda: state["t"])
    return state


@pytest.fixture(autouse=True)
def _no_background_report_check(monkeypatch):
    """服务启动 20 秒后有一次"日报时间过了没发就补发"的检查。测试里推到一小时后，
    免得慢机器上某个用例跑到 20 秒以上时，它插进来往那个用例的库里写一条日报。"""
    from app.services import task_service as ts

    monkeypatch.setattr(ts, "REPORT_CHECK_DELAY", 3600)
    # 自动备份的启动补跑同理（生产 60 秒后检查一次「今天那份是不是错过了」），测试里推到一小时后，
    # 需要验证补跑的用例自己直接调 backup_policy.catch_up / Scheduler._backup_check_job。
    monkeypatch.setattr(ts, "BACKUP_CHECK_DELAY", 3600)
    # 备份演练的启动补跑同理（生产 90 秒后检查一次「今天 03:45 是不是漏跑」），测试推到一小时后
    monkeypatch.setattr(ts, "DRILL_CHECK_DELAY", 3600)
    # 每日异常汇总的启动补发同理（生产 90 秒后检查"今天这份汇总是不是还没发"），测试里推到一小时后，
    # 需要验证补发的用例自己直接调 daily_digest.if_due / Scheduler._daily_digest_job。
    monkeypatch.setattr(ts, "DIGEST_CHECK_DELAY", 3600)


@pytest.fixture(autouse=True)
def _no_gateway_probe_job(monkeypatch):
    """F46 的 5 分钟冷却测活、F24 的通知异步重试两个维护作业不挂进测试调度器：
    前者会在慢机器上跑到一半的网关用例中途解除冷却，后者会往通知记录里插重发结果，
    都会让断言随机翻车。两者都由各自的测试直接调函数验证。"""
    from app.services import task_service as ts

    monkeypatch.setattr(ts.Scheduler, "_restore_gateway_probe", lambda self: None)
    monkeypatch.setattr(ts.Scheduler, "_restore_notify_retry", lambda self: None)


@pytest.fixture(autouse=True)
def _no_checkin_backoff_sleep(monkeypatch):
    """签到失败的退避重试在测试里不真等（生产由 checkin_service._sleep 承担）。

    既有用例大量故意制造 503 / cooldown 来验证补跑与记账，真等 1、5 分钟会把全量拖到超时。
    要断言间隔的用例（test_checkin_retry.py）自己再替换一次 cs._sleep 成记录函数。
    """
    from app.services import checkin_service as cs

    monkeypatch.setattr(cs, "_sleep", lambda seconds: None)


@pytest.fixture(autouse=True)
def _reset_expiry_sync_throttle():
    """自动到期同步的节流状态是进程级的：每个用例前后清空，免得上一个用例的账号 id 影响下一个。"""
    from app.services import credit_service
    credit_service.reset_expiry_sync_state()
    yield
    credit_service.reset_expiry_sync_state()


@pytest.fixture(autouse=True)
def _reset_process_level_state():
    """进程级节流 / 持久化幂等状态在每个用例前后清空。

    checkins_api._expire_last 不重置会让 test_api 之后同进程跑的 test_notify 被 60 秒节流挡成 429；
    动作幂等表现在落库，也要清掉，避免上一个用例的 request_id 在下一个用例里命中缓存。
    """
    from app.api import actions as actions_api
    from app.api import checkins as checkins_api

    def reset():
        checkins_api._expire_last = 0.0
        actions_api.clear_idempotency()

    reset()
    yield
    reset()


@pytest.fixture(autouse=True)
def _no_real_zcode_live_dir(tmp_path_factory, monkeypatch):
    """每日凭据前瞻会顺带读 ZCode 客户端的数据目录（默认 ~/.zcode/v2）做 provider 对齐检查。

    测试进程绝不读真实的 ~/.zcode：默认定位一律指到一个不存在的临时路径（=「没装客户端」，检查直接跳过）。
    要造数据的用例自己再改这个函数，或给 credential_watch.run 传 zcode_live_dir。
    """
    from app.services import zcode_provider_check

    empty = tmp_path_factory.getbasetemp() / "zcode-live-not-installed" / "v2"
    monkeypatch.setattr(zcode_provider_check, "default_live_dir", lambda: empty)


@pytest.fixture(autouse=True)
def _forbid_real_db_path():
    """测试进程绝不允许把 config.DB_PATH 绑到真实账号库 backend/data/aicontrol.db。"""
    from app import config

    real_db = (config.BASE_DIR / "data" / "aicontrol.db").resolve()
    current = Path(config.DB_PATH).resolve()
    if current == real_db:
        pytest.fail(f"测试进程的 config.DB_PATH 指向真实账号库 {real_db}；"
                    "请检查 conftest 的 AICTRL_DATA_DIR 兜底与测试模块的环境设置")
    yield


def drop_cached_connection() -> None:
    """丢掉当前线程缓存的 SQLite 连接（下一次 db.conn() 重新打开）。

    为什么（2026-12-29 排查 CI 全量变红）：用例里起的子进程（python -m app.cli /
    app.tools.doctor / app.tools.health_report）和父进程共用 tests/.testdata/aicontrol.db。
    子进程退出时 SQLite 会把 -wal / -shm checkpoint 并删除；父进程线程本地缓存的那条连接
    还指着已经 unlink 的 wal-index，接着按旧偏移写就把 WAL 写花，之后**任何**连接重放这个
    WAL 都报 database disk image is malformed / disk I/O error。Linux 才复现：Windows 上
    被映射的 -shm 删不掉，子进程拿不到那把独占锁，所以那边一直是绿的。
    起子进程的用例在子进程返回后调一次，父进程就会拿干净的 wal-index 重连。
    """
    from app import db

    cached = getattr(db._local, "conn", None)
    if cached is None:
        return
    try:
        cached.close()
    except Exception:               # 连接已坏 / 事务半开：关不掉也照样丢掉缓存
        pass
    db._local.conn = None


def subprocess_data_dir(tmp_dir) -> Path:
    """给子进程准备一份**本用例库的快照目录**，让它别碰父进程正在用的库。

    为什么不能共用（2026-12-29 CI 全量变红的根因）：用例里起的子进程（python -m app.cli /
    app.tools.doctor / app.tools.health_report）退出时，SQLite 会把 -wal / -shm checkpoint
    并删除。父进程里不止当前线程有连接——调度器等后台线程也各自缓存了一条，它们还指着已经被
    unlink 的 wal-index，一旦写入就把 WAL 写花，之后**每个**连接（含新开的）都会报
    database disk image is malformed / disk I/O error。Linux 才发生：Windows 上被映射的
    -shm 删不掉，子进程拿不到那把独占锁，所以那边一直是绿的。
    把子进程隔离到自己的副本上，父进程的库就完全不会被它碰到；先 checkpoint 再拷，副本才是完整的。
    """
    import shutil

    from app import config as _config
    from app import db as _db

    try:
        _db.conn().execute("PRAGMA wal_checkpoint(FULL)")
    except Exception:               # 连接已坏也别让「准备副本」这一步盖住真正的断言失败
        pass
    target = Path(tmp_dir) / "subprocess-data"
    target.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_config.DB_PATH, target / "aicontrol.db")
    return target


_TRACKED_CONNS: list = []
_CLOSED_CONNS: dict = {}


def _install_conn_tracking() -> None:
    """把 db.conn 包一层，登记每条连接（按线程各不相同），供 drop_all_connections() 统一作废。"""
    from app import db as _db

    if getattr(_db.conn, "_aicontrol_tracked", False):
        return
    original = _db.conn

    def tracked():
        cached = getattr(_db._local, "conn", None)
        if cached is not None and id(cached) in _CLOSED_CONNS:
            _db._local.conn = None                # 这条已被统一关掉：本线程重新开一条
            cached = None
        conn = original()
        if conn is not cached:
            _TRACKED_CONNS.append(conn)
        return conn

    tracked._aicontrol_tracked = True
    _db.conn = tracked


def drop_all_connections() -> None:
    """作废**所有线程**缓存过的连接（不只是当前线程）。

    为什么必须是"所有线程"：子进程（python -m app.cli / app.tools.doctor 等）和父进程共用
    tests/.testdata/aicontrol.db，子进程退出时 SQLite 会把 -wal/-shm checkpoint 后删除。父进程里
    调度器等后台线程各自缓存了一条连接，它们仍指着已经 unlink 的 wal-index，一写就把 WAL 写花；
    此后**任何**连接（含新线程新开的）重放坏 WAL 都报 database disk image is malformed / disk I/O
    error。只在 Linux 发生：Windows 上被映射的 -shm 删不掉，子进程拿不到那把独占锁。
    关掉之后，各线程下次 conn() 会看到缓存的连接已在 _CLOSED_CONNS 里，自动重开一条干净的。
    """
    from app import db as _db

    for conn in _TRACKED_CONNS:
        try:
            conn.close()
        except Exception:                 # 连接已坏 / 事务半开：关不掉也照样作废
            pass
        _CLOSED_CONNS[id(conn)] = conn     # 强引用，避免 id 复用后误判
    _TRACKED_CONNS.clear()
    if getattr(_db._local, "conn", None) is not None:
        _db._local.conn = None


@pytest.fixture(scope="session", autouse=True)
def _conn_tracking_installed():
    """装好连接登记，drop_all_connections() 才能把**别的线程**缓存的连接也一并作废。

    为什么不在全局包 subprocess：test_backup_drill::test_drill_never_writes_to_real_db 断言
    演练前后库文件 size / mtime_ns / sha256 都不许变，而关闭连接会触发 WAL checkpoint 落盘、
    改动 mtime，会把它误判成「演练写了真库」。所以只让确实共享库的跨进程用例自己调。
    """
    _install_conn_tracking()
    yield


@pytest.fixture(autouse=True)
def _no_stale_connection_across_tests():
    """每个用例开始前丢掉上一条用例留下的连接。

    为什么（2026-12-29 CI 排查）：用例里起的子进程和父进程共用 tests/.testdata/aicontrol.db，
    子进程退出时 SQLite 会 checkpoint 并删掉 -wal/-shm；父进程线程本地缓存的那条连接还指着
    已经 unlink 的 wal-index，再写就把 WAL 写花（Linux 才复现，Windows 删不掉被映射的 -shm）。
    起子进程的用例自己会在子进程返回后调一次 drop_cached_connection()，这里再兜一层：
    任何一条用例（含以后新加的）带出来的坏连接都不会传染给下一条。
    """
    drop_all_connections()
    yield
    drop_all_connections()


@pytest.fixture(autouse=True)
def _reset_adapter_entries():
    """F43 入口熔断状态是进程级的：每个用例前后清空，免得上一例的熔断影响下一例。"""
    from app.adapters import entries, refresh_guard
    entries.reset()
    refresh_guard.reset()
    yield
    entries.reset()
    refresh_guard.reset()


@pytest.fixture(scope="session", autouse=True)
def _one_pytest_per_data_dir():
    """同一个数据目录同一时刻只能有一个 pytest 进程在跑。

    为什么（2026-12-29 排查 test_multiuser 偶发失败）：AICTRL_DATA_DIR 指向的 .testdata 是一个**可写**库，
    各测试夹具会 init_db() + reset_data() 清 users / sessions 与全部业务表。两个进程同时用它时，任何一方
    的一次 reset 都会删掉另一方「刚初始化好、正在用」的管理员与会话，症状是登录 / 多用户类用例偶发
    403·401·409 失败、单跑又全绿（此时它成了被清空的那一方），且失败项每次都不一样。
    这里用跨进程文件锁把它变成「启动即失败」的明确错误，而不是跑到一半随机翻红；租约随进程退出自动释放，
    不会留下要人工清理的锁（与调度器 leader 锁同一套实现）。

    两个进程真想并行：各给自己一个独立的 AICTRL_DATA_DIR（不同工作树本来就是这样）。
    """
    from app import config
    from app.services import task_service as ts

    handle = ts._try_acquire_file_lock(Path(config.DATA_DIR) / ".pytest-run.lock")
    if handle is None:
        pytest.exit(f"数据目录 {config.DATA_DIR} 已被另一个 pytest 进程占用：两个进程共用同一个 testdata "
                    f"会互相清库（users / sessions 被删 → 登录与多用户用例偶发 403/401），失败项随机。"
                    f"等它跑完，或给这次跑单独指定 AICTRL_DATA_DIR。", returncode=3)
    try:
        yield
    finally:
        ts._release_file_lock(handle)

