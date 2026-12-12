#!/usr/bin/env python3
"""桌面端（Tauri 2）环境检查与一键安装：Rust 工具链 + MSVC 生成工具 + WebView2。

    python tools/setup_desktop.py

只检查并给出缺失项的安装命令；加 --install 自动安装（Rust 走 rustup，MSVC 走 VS Build Tools 静默安装）。
已装好的部分自动跳过。
"""
from __future__ import annotations

import argparse
import ctypes
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TC = ROOT / ".toolchain"
RUSTUP_INIT = TC / "downloads" / "rustup-init.exe"
VSBT = TC / "downloads" / "vs_BuildTools.exe"
VSBT_LOG = TC / "vsbt.log"


def log(msg: str) -> None:
    print(msg, flush=True)


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, **kw)


def is_admin() -> bool:
    if sys.platform != "win32":
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# ---------------- 检查项 ----------------

def check_rust() -> tuple[bool, str]:
    rustc = shutil.which("rustc") or (Path.home() / ".cargo/bin/rustc.exe")
    if not Path(rustc).exists():
        return False, "未安装 Rust（rustc 不在 PATH，~/.cargo/bin 也不存在）"
    p = run([str(rustc), "-V"], capture_output=True, text=True)
    m = re.search(r"(\d+)\.(\d+)", p.stdout or "")
    if not m:
        return False, f"rustc 无法运行（{p.stderr.strip()[:80] or '无输出'}）——工具链损坏，需重装"
    major, minor = int(m.group(1)), int(m.group(2))
    if (major, minor) < (1, 77):
        return False, f"Rust {major}.{minor} 过旧，Tauri 2 需要 ≥ 1.77"
    return True, f"Rust {major}.{minor}"


def check_msvc() -> tuple[bool, str]:
    if sys.platform != "win32":
        return True, "非 Windows，跳过（macOS 用 clang、Linux 用 gcc）"
    import os
    if os.environ.get("CARGO_BUILD_TARGET") == "x86_64-pc-windows-gnu":
        return True, "GNU 工具链（不强制 MSVC）"
    base = Path("C:/Program Files (x86)/Microsoft Visual Studio/2022")
    for edition in ("BuildTools", "Community", "Professional", "Enterprise"):
        tools = base / edition / "VC/Tools/MSVC"
        if tools.is_dir() and any(tools.iterdir()):
            cl = next(tools.glob("*/bin/Hostx64/x64/cl.exe"), None)
            if cl:
                return True, f"MSVC {cl.parent.parent.parent.parent.name}（{edition}）"
    return False, "缺少 MSVC 生成工具（Visual Studio Build Tools + C++ 工作负载）"


def check_webview2() -> tuple[bool, str]:
    if sys.platform != "win32":
        return True, "非 Windows，跳过"
    import winreg
    paths = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
    ]
    for hive, key in paths:
        try:
            with winreg.OpenKey(hive, key) as k:
                version = winreg.QueryValueEx(k, "pv")[0]
            if version and version != "0.0.0.0":
                return True, f"WebView2 Runtime {version}"
        except OSError:
            continue
    return False, "缺少 WebView2 Runtime（Windows 10 旧版本/精简系统常见）"


def check_node() -> tuple[bool, str]:
    node = shutil.which("node")
    if not node:
        return False, "未安装 Node.js（仅 tauri CLI 以 npm 方式使用时需要；本仓库用 cargo 方式，可忽略）"
    p = run([node, "-v"], capture_output=True, text=True)
    return True, f"Node {p.stdout.strip()}"


# ---------------- 安装 ----------------

RSPROXY = "https://rsproxy.cn"  # 实测直连 static.rust-lang.org / crates.io 国内会卡死


def write_cargo_mirror() -> None:
    """为 cargo 配置 rsproxy 镜像源（已配置过则跳过）。"""
    cfg = Path.home() / ".cargo" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    text = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
    if "rsproxy" in text:
        return
    cfg.write_text(text + f"""
# rsproxy.cn 镜像：crates.io 直连在国内不稳定（aiControl 桌面端构建所需）
[source.crates-io]
replace-with = 'rsproxy-sparse'

[source.rsproxy-sparse]
registry = "sparse+{RSPROXY}/index/"

[net]
git-fetch-with-cli = true
""", encoding="utf-8")
    log(f"  cargo 镜像已写入 {cfg}")


def install_rust() -> None:
    write_cargo_mirror()
    if not RUSTUP_INIT.exists():
        RUSTUP_INIT.parent.mkdir(parents=True, exist_ok=True)
        log("  下载 rustup-init")
        req = urllib.request.Request("https://win.rustup.rs/x86_64",
                                     headers={"User-Agent": "aiControl-setup/1.0"})
        with urllib.request.urlopen(req, timeout=120) as r, open(RUSTUP_INIT, "wb") as f:
            shutil.copyfileobj(r, f)
    log("  安装 Rust（minimal profile，stable，走 rsproxy 镜像）")
    env = dict(os.environ, RUSTUP_DIST_SERVER=RSPROXY, RUSTUP_UPDATE_ROOT=f"{RSPROXY}/rustup")
    proc = run([str(RUSTUP_INIT), "-y", "--profile", "minimal", "--default-toolchain", "stable"], env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"rustup 安装失败（退出码 {proc.returncode}）")


def install_msvc() -> None:
    if not VSBT.exists():
        log("  下载 VS Build Tools 引导程序（约 4MB）")
        VSBT.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request("https://aka.ms/vs/17/release/vs_BuildTools.exe",
                                     headers={"User-Agent": "aiControl-setup/1.0"})
        with urllib.request.urlopen(req, timeout=300) as r, open(VSBT, "wb") as f:
            shutil.copyfileobj(r, f)
    log("  静默安装 C++ 生成工具（约 2-4GB，视网络 5-20 分钟）")
    VSBT_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(VSBT_LOG, "wb") as logf:
        proc = run([str(VSBT), "--quiet", "--wait", "--norestart", "--nocache",
                    "--add", "Microsoft.VisualStudio.Workload.VCTools", "--includeRecommended"],
                   stdout=logf, stderr=subprocess.STDOUT)
    if proc.returncode not in (0, 3010):
        raise RuntimeError(f"VS Build Tools 安装失败（退出码 {proc.returncode}），日志见 {VSBT_LOG}")


def install_webview2() -> None:
    """下载 Evergreen bootstrapper 并静默安装（机器级安装需提权，用户级不需要）。"""
    setup = TC / "downloads" / "MicrosoftEdgeWebview2Setup.exe"
    if not setup.exists():
        setup.parent.mkdir(parents=True, exist_ok=True)
        log("  下载 WebView2 Evergreen 安装程序")
        req = urllib.request.Request(
            "https://go.microsoft.com/fwlink/p/?LinkId=2124703",
            headers={"User-Agent": "aiControl-setup/1.0"})
        with urllib.request.urlopen(req, timeout=120) as r, open(setup, "wb") as f:
            shutil.copyfileobj(r, f)
    log("  静默安装 WebView2 Runtime")
    proc = run([str(setup), "/silent", "/install"])
    if proc.returncode != 0:
        raise RuntimeError(f"WebView2 安装失败（退出码 {proc.returncode}），"
                           "可手动运行 MicrosoftEdgeWebview2Setup.exe")


# ---------------- 主流程 ----------------

CHECKS = [("Rust 工具链", check_rust, install_rust),
          ("MSVC 生成工具", check_msvc, install_msvc),
          ("WebView2 Runtime", check_webview2, install_webview2),
          ("Node.js（可选）", check_node, None)]


def main() -> int:
    ap = argparse.ArgumentParser(description="检查/安装 Tauri 桌面端构建环境")
    ap.add_argument("--install", action="store_true", help="自动安装缺失项")
    args = ap.parse_args()
    ok_all = True
    for name, check, installer in CHECKS:
        ok, detail = check()
        mark = "OK  " if ok else "MISS"
        log(f"[{mark}] {name}: {detail}")
        if ok:
            continue
        ok_all = False
        if not args.install or installer is None:
            continue
        try:
            installer()
            ok2, detail2 = check()
            log(f"       → {'OK' if ok2 else '仍不可用'}: {detail2}")
            ok_all = ok_all or ok2
        except Exception as e:
            log(f"       → 自动安装失败: {e}")
    if ok_all:
        log("\n桌面端构建环境就绪。下一步：python tools/build_desktop.py")
        return 0
    log("\n仍有缺失项。--install 可自动安装 Rust 与 MSVC；WebView2 需手动安装。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
