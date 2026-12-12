#!/usr/bin/env python3
"""构建 Tauri 2 桌面应用（Windows 为主，macOS/Linux 同路径可用）。

    python tools/build_desktop.py                 # 开发式构建：cargo build + 用仓库 venv 跑后端
    python tools/build_desktop.py --bundle        # 出安装包：PyInstaller 后端 + tauri build（NSIS）
    python tools/build_desktop.py --backend pyinstaller  # 仅重建后端 exe 资源

后端两种模式：
  venv        壳启动 backend/.venv 的 python 直接跑 desktop_main.py（改代码即生效，开发用）
  pyinstaller PyInstaller 打成 desktop-tauri/src-tauri/resources/aicontrol-backend/（随安装包分发）
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAURI = ROOT / "desktop-tauri" / "src-tauri"
BACKEND = ROOT / "backend"
RES = TAURI / "resources" / "aicontrol-backend"
LOG = ROOT / ".toolchain" / "desktop-build.log"


def log(msg: str) -> None:
    print(msg, flush=True)


def cargo_bin() -> str:
    """cargo 可执行文件全路径。Git Bash 继承来的环境块有畸形键，env= 传自定义环境时
    PATH 搜索不可靠，因此一律用全路径调用。"""
    exe = "cargo.exe" if os.name == "nt" else "cargo"
    for cand in (shutil.which("cargo"), Path.home() / ".cargo" / "bin" / exe):
        if cand and Path(cand).exists():
            return str(cand)
    raise RuntimeError("未找到 cargo。先运行：python tools/setup_desktop.py --install")


def ensure_rust() -> None:
    p = subprocess.run([cargo_bin(), "--version"], capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"cargo 不可用：{(p.stderr or p.stdout).strip()[:200] or '执行失败'}")
    log(f"  {p.stdout.strip()}")


def ensure_icons() -> None:
    if not (TAURI / "icons" / "icon.ico").exists():
        subprocess.run([sys.executable, str(ROOT / "tools/make_icons.py")], check=True)


def ensure_venv() -> str:
    """开发模式后端：backend/.venv 装齐依赖，返回 python 路径。"""
    py = BACKEND / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    if not py.exists():
        log(f"  创建 {py.parent}")
        subprocess.run([sys.executable, "-m", "venv", str(BACKEND / ".venv")], check=True)
    probe = subprocess.run([str(py), "-c", "import starlette, uvicorn, apscheduler, cryptography"],
                           capture_output=True)
    if probe.returncode != 0:
        log("  安装后端依赖…")
        subprocess.run([str(py), "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                        "-r", str(BACKEND / "requirements.txt")], check=True)
    return str(py)


def build_backend_exe() -> Path:
    """PyInstaller 目录模式打包后端，产物拷进 Tauri 资源目录。"""
    py = ensure_venv()
    subprocess.run([py, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "pyinstaller"],
                   check=True)
    log("  PyInstaller 打包后端（console 模式，壳侧无窗启动）…")
    subprocess.run([py, "-m", "PyInstaller", "--noconfirm", "--clean", "aicontrol-backend.spec"],
                   cwd=BACKEND, check=True)
    dist = BACKEND / "dist" / "aicontrol-backend"
    exe = dist / ("aicontrol-backend.exe" if os.name == "nt" else "aicontrol-backend")
    if not exe.exists():
        raise RuntimeError(f"PyInstaller 产物缺失: {exe}")
    shutil.rmtree(RES, ignore_errors=True)
    shutil.copytree(dist, RES)
    # 静态面板随之后端资源走（spec 已把 frontend/dist 打进 _MEIPASS）——资源目录整体即后端
    log(f"  后端资源就绪: {RES}")
    return exe


def prepare_dev_resources() -> None:
    """tauri-build 会校验 bundle.resources 路径存在：dev 模式放占位文件，
    实际后端由壳回落到仓库 venv（见 main.rs 的查找顺序）。"""
    RES.mkdir(parents=True, exist_ok=True)
    (RES / "PLACEHOLDER.txt").write_text(
        "开发模式占位：真实后端由 backend/.venv 直接运行 desktop_main.py。\n"
        "打包（--bundle）时本目录会被 PyInstaller 产物整体替换。\n", encoding="utf-8")


def run_cargo(args: list[str]) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    cmd = [cargo_bin()] + args
    log("$ " + " ".join(cmd))
    with open(LOG, "ab") as f:
        f.write(f"\n==== {' '.join(cmd)} ====\n".encode())
        proc = subprocess.run(cmd, cwd=TAURI, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, bufsize=1, text=True, encoding="utf-8",
                              errors="replace")
        f.write((proc.stdout or "").encode("utf-8", "replace"))
    if proc.returncode != 0:
        tail = "\n".join((proc.stdout or "").splitlines()[-25:])
        raise RuntimeError(f"cargo 失败（退出码 {proc.returncode}），完整日志 {LOG}：\n{tail}")


def run_npm_tauri(args: list[str]) -> None:
    npx = shutil.which("npx") or "npx"
    cli = [npx, "--yes", "@tauri-apps/cli@2", *args]
    log("$ " + " ".join(cli))
    # tauri CLI 会再 spawn cargo：把 cargo 所在目录显式塞进子进程 PATH
    # （Git Bash 下继承的环境块不可靠，见 cargo_bin 注释）
    env = dict(os.environ)
    path_key = next((k for k in env if k.upper() == "PATH"), "PATH")
    env[path_key] = str(Path(cargo_bin()).parent) + os.pathsep + env[path_key]
    proc = subprocess.run(cli, cwd=TAURI.parent, env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"tauri {' '.join(args)} 失败（退出码 {proc.returncode}）")


def main() -> int:
    ap = argparse.ArgumentParser(description="构建 aiControl Tauri 桌面端")
    ap.add_argument("--bundle", action="store_true", help="打安装包（PyInstaller 后端 + tauri build）")
    ap.add_argument("--backend", choices=["venv", "pyinstaller"], help="仅准备后端，不构建壳")
    ap.add_argument("--no-icons", action="store_true")
    args = ap.parse_args()

    try:
        ensure_rust()
        if not args.no_icons:
            ensure_icons()
        if args.backend == "pyinstaller":
            build_backend_exe()
            return 0
        if args.backend == "venv":
            ensure_venv()
            prepare_dev_resources()
            return 0
        if args.bundle:
            build_backend_exe()
            run_npm_tauri(["build"])
            bundles = list((TAURI / "target" / "release" / "bundle" / "nsis").glob("*.exe"))
            if not bundles:
                raise RuntimeError("tauri build 完成但找不到 NSIS 安装包")
            DIST = ROOT / "dist"
            DIST.mkdir(exist_ok=True)
            out = DIST / bundles[0].name
            shutil.copy2(bundles[0], out)
            log(f"\n安装包: {out}  ({out.stat().st_size / (1 << 20):.1f} MB)")
        else:
            ensure_venv()
            prepare_dev_resources()
            run_cargo(["build"])
            exe = TAURI / "target" / "debug" / ("aicontrol-desktop.exe" if os.name == "nt" else "aicontrol-desktop")
            log(f"\n开发构建完成: {exe}")
            log("运行：直接执行上面的程序（会自动拉起仓库 venv 后端并打开窗口）")
    except Exception as e:
        log(f"\n构建失败: {e}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
