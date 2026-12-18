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
    """F46 的 5 分钟冷却测活作业不挂进测试调度器：它会在慢机器上跑到一半的
    网关用例中途解除冷却，让断言随机翻车。测活本身由 test_gateway_probe.py 直接调函数测。"""
    from app.services import task_service as ts

    monkeypatch.setattr(ts.Scheduler, "_restore_gateway_probe", lambda self: None)
