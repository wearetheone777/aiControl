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
