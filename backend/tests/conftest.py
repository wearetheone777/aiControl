"""pytest 配置：无论从哪个目录启动，都把 backend/ 放进 sys.path，保证 `import app` 可用。"""
import sys
from pathlib import Path

_BACKEND = str(Path(__file__).resolve().parents[1])
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_background_report_check(monkeypatch):
    """服务启动 20 秒后有一次"日报时间过了没发就补发"的检查。测试里推到一小时后，
    免得慢机器上某个用例跑到 20 秒以上时，它插进来往那个用例的库里写一条日报。"""
    from app.services import task_service as ts

    monkeypatch.setattr(ts, "REPORT_CHECK_DELAY", 3600)


@pytest.fixture(autouse=True)
def _no_gateway_probe_job(monkeypatch):
    """F46 的 5 分钟冷却测活、F24 的通知异步重试两个维护作业不挂进测试调度器：
    前者会在慢机器上跑到一半的网关用例中途解除冷却，后者会往通知记录里插重发结果，
    都会让断言随机翻车。两者都由各自的测试直接调函数验证。"""
    from app.services import task_service as ts

    monkeypatch.setattr(ts.Scheduler, "_restore_gateway_probe", lambda self: None)
    monkeypatch.setattr(ts.Scheduler, "_restore_notify_retry", lambda self: None)


@pytest.fixture(autouse=True)
def _reset_expiry_sync_throttle():
    """自动到期同步的节流状态是进程级的：每个用例前后清空，免得上一个用例的账号 id 影响下一个。"""
    from app.services import credit_service
    credit_service.reset_expiry_sync_state()
    yield
    credit_service.reset_expiry_sync_state()


@pytest.fixture(autouse=True)
def _reset_adapter_entries():
    """F43 入口熔断状态是进程级的：每个用例前后清空，免得上一例的熔断影响下一例。"""
    from app.adapters import entries, refresh_guard
    entries.reset()
    refresh_guard.reset()
    yield
    entries.reset()
    refresh_guard.reset()
