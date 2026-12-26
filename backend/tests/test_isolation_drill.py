"""多用户隔离对撞自检（pytest 入口）。

tools/verify_multiuser_isolation.py 是独立脚本：起一个一次性的 multi 实例，两个普通用户各写一份数据，
交叉对撞 450 项（认证 / 管理员守卫 / 交叉读 / 越权写 / 导出 / 全局搜索 / 设置 / 网关选号 / 生命周期 / 库归属普查）。
这里把它跑成一条测试，防止以后有人把 owner 注入改坏——注入器一旦写错，交叉读和全局搜索两族会立刻翻红。

- 不依赖 Docker：固定 --backend local（本机 second instance）。
- 双 DATA_DIR 双实例：pytest 自己的测试库在 backend/tests/.testdata；对撞实例用 backend/tests/.testdata-isolation/
  下每次新建的目录当 DATA_DIR（不入库），另起一个 uvicorn 进程、随机回环端口，和别的测试、和 8123 上的真实实例
  都互不影响。不用系统临时目录：实例进程是 backend/.venv 的解释器起的，受控环境里它未必写得了那里。
- 环境不支持 → skip（没装 uvicorn / 绑不了回环端口 / 实例起不来），不算失败；
  对撞出了问题 → fail，未通过项贴进断言信息，证据目录留着（跑通或 skip 时清掉）。

    cd backend && python -m pytest tests -m isolation -q
"""
import importlib.util
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parents[1]
DRILL = ROOT / "tools" / "verify_multiuser_isolation.py"
DATA_PARENT = TESTS_DIR / ".testdata-isolation"      # .gitignore 里有；每次跑在里面新建一个目录
TIMEOUT = 300          # 正常 10–20 秒；留足慢机器的余量，超过就当卡死


def _env_blocker() -> str:
    """起不了 second instance 的原因；能起返回空串。"""
    if importlib.util.find_spec("uvicorn") is None:
        return "没装 uvicorn，起不了本机 second instance"
    try:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
    except OSError as e:
        return f"绑不了回环端口，起不了本机 second instance：{e}"
    return ""


def _kill_instance(out: Path) -> None:
    """对撞进程被超时杀掉时，它起的实例进程不会跟着死：按 instance.json 里记的 pid 补一刀。"""
    try:
        pid = json.loads((out / "instance.json").read_text(encoding="utf-8"))["pid"]
        os.kill(pid, getattr(signal, "SIGTERM", 9))
    except (OSError, ValueError, KeyError):         # 没来得及写 / 进程已经没了
        pass


@pytest.mark.isolation
def test_multiuser_isolation_drill():
    blocker = _env_blocker()
    if blocker:
        pytest.skip(blocker)
    DATA_PARENT.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="run-", dir=DATA_PARENT))
    keep = False                                      # 只有对撞没通过时才留着证据
    try:
        # --python：实例固定用跑 pytest 的这个解释器，依赖和被测的测试是同一套（脚本默认会优先 backend/.venv）
        try:
            proc = subprocess.run([sys.executable, str(DRILL), "--backend", "local", "--python", sys.executable,
                                   "--out", str(out)],
                                  cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            _kill_instance(out)
            pytest.fail(f"多用户隔离对撞 {TIMEOUT} 秒没跑完（实例已收掉）")
        # 只留错误行和汇总行，skip 的原因一眼能看懂
        tail = "\n".join(line for line in (proc.stdout + proc.stderr).splitlines()
                         if line.startswith(("  ERROR", "  FAIL")) or "次 HTTP 往返" in line)
        try:
            summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            summary = None
        # 退出码 2 = 环境不满足（实例没起来 / 起了没就绪），不是隔离出了问题
        if proc.returncode == 2 or summary is None:
            pytest.skip(f"环境不支持，对撞实例没跑起来（退出码 {proc.returncode}）：\n{tail}")
        failed = [f"[{item['family']}] {item['name']}  ← {str(item.get('actual', ''))[:300]}"
                  for item in summary.get("failures", [])]
        keep = bool(failed) or proc.returncode != 0
        assert proc.returncode == 0 and not failed, (
            f"多用户隔离对撞未通过：{summary.get('counts', {})}（证据目录 {out}，逐项见其中 report.md）\n"
            + "\n".join(failed))
    finally:
        if not keep:
            shutil.rmtree(out, ignore_errors=True)
