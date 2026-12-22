#!/usr/bin/env python3
"""打包安卓 APK。工具链来自 tools/setup_android.py（装在项目内 .toolchain/，不碰系统环境）。

    python tools/setup_android.py                  # 第一次：安装 JDK 17 / Android SDK / Gradle
    python tools/build_apk.py                      # release 包（调试证书签名，可直接安装）
    python tools/build_apk.py --debug              # debug 包（可用 chrome://inspect 调试 WebView）
    python tools/build_apk.py --abi arm64-v8a      # 只打一个 ABI，体积减半

后端与面板在构建时自动从 backend/app、frontend/dist 同步进 APK，不用手工拷贝。
产物：dist/aiControl-<版本>-<release|debug>.apk
"""
from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import setup_android as tc  # noqa: E402

ROOT = tc.ROOT
ANDROID = ROOT / "android"
DIST = ROOT / "dist"
BACKEND = ROOT / "backend"
BACKEND_APP = BACKEND / "app"
FRONTEND_DIST = ROOT / "frontend" / "dist"
PY_VERSION = "3.12"
DEFAULT_ABIS = "arm64-v8a,x86_64"
# 同步目标目录（Gradle 工程直接读取，构建前由本脚本刷新）
PY_SRC = ANDROID / "app/src/main/python/app"
WWW_SRC = ANDROID / "app/src/main/assets/www"


def log(msg: str) -> None:
    print(msg, flush=True)


def sync_sources() -> None:
    """backend/app → python 源集；frontend/dist + 内容指纹 → assets/www。

    放在构建脚本而不是 Gradle 任务里：AGP 对 src/main/assets 的消费任务（lint 等）
    不会自动等待自定义同步任务，实测要么报"缺少依赖声明"要么静默漏文件。
    """
    import hashlib

    def digest(path: Path) -> str:
        h = hashlib.sha256()
        for f in sorted(path.rglob("*")):
            if f.is_file():
                h.update(str(f.relative_to(path)).encode("utf-8"))
                h.update(f.read_bytes())
        return h.hexdigest()[:16]

    def replace(src: Path, dest: Path, extra: dict[str, str] | None = None) -> None:
        marker = dest.parent / f".{dest.name}.stamp"
        stamp = digest(src) + "".join(sorted((extra or {}).values()))
        if dest.exists() and marker.exists() and marker.read_text() == stamp:
            return  # 与上次完全一致，不动（避免 Gradle 无谓重跑）
        shutil.rmtree(dest, ignore_errors=True)
        shutil.copytree(src, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
        for name, content in (extra or {}).items():
            (dest / name).write_text(content, encoding="utf-8")
        marker.write_text(stamp)

    replace(BACKEND_APP, PY_SRC)
    # 指纹文件名不能以点开头：AGP 的 mergeAssets 会静默忽略隐藏文件
    replace(FRONTEND_DIST, WWW_SRC, {"build.txt": digest(FRONTEND_DIST) + "\n"})
    log("  源码已同步：backend/app → APK Python · frontend/dist → APK assets")


def check_toolchain() -> None:
    missing = []
    if not tc.find_jdk_home(tc.JDK_DIR):
        missing.append(f"JDK 17 → {tc.JDK_DIR}")
    if not (tc.SDK_DIR / "platforms/android-35").exists():
        missing.append(f"Android SDK → {tc.SDK_DIR}")
    if not (tc.GRADLE_DIR / "bin").exists():
        missing.append(f"Gradle → {tc.GRADLE_DIR}")
    if missing:
        raise RuntimeError("安卓工具链不完整：\n  " + "\n  ".join(missing)
                           + "\n先运行：python tools/setup_android.py")
    for needed in (BACKEND_APP / "main.py", FRONTEND_DIST / "index.html"):
        if not needed.exists():
            raise RuntimeError(f"缺少 {needed.relative_to(ROOT)}，无法打包")


def find_build_python() -> str:
    """Chaquopy 要求构建机的 Python 与 APK 内的 Python 同一 minor 版本。"""
    seen = set()
    candidates = [sys.executable] + [shutil.which(n) for n in ("python3.12", "python3", "python")]
    for exe in candidates:
        if not exe or exe in seen:
            continue
        seen.add(exe)
        try:
            out = subprocess.run([exe, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
                                 capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            continue  # Windows 应用商店的 python3 占位程序就是这种情况
        if out.stdout.strip() == PY_VERSION:
            return exe
    raise RuntimeError(f"找不到 Python {PY_VERSION}（Chaquopy 构建要求与 APK 内的 Python 同版本）。"
                       f"请安装 Python {PY_VERSION} 并加入 PATH，或直接用它运行本脚本。")


def run_gradle(task: str, build_python: str, abis: str) -> None:
    jdk = tc.find_jdk_home(tc.JDK_DIR)
    gradle = tc.GRADLE_DIR / "bin" / ("gradle.bat" if tc.is_windows() else "gradle")
    (ANDROID / "local.properties").write_text(f"sdk.dir={tc.SDK_DIR.as_posix()}\n", encoding="utf-8")
    env = dict(os.environ, JAVA_HOME=str(jdk), GRADLE_USER_HOME=str(tc.GRADLE_HOME))
    # 受限环境（沙箱 / CI）里系统临时目录、~/.android 可能不可写：构建期统一落到项目内
    # android/app/build 下（已被 git 忽略），不动系统设置，也不依赖外部环境变量。
    build_tmp = ANDROID / "app" / "build" / "tmp"
    build_tmp.mkdir(parents=True, exist_ok=True)
    for key in ("TEMP", "TMP", "TMPDIR"):
        env[key] = str(build_tmp)
    # 已有 ANDROID_USER_HOME 的用户保留自己的设置；没设才用项目内的
    env.setdefault("ANDROID_USER_HOME", str(ANDROID / "app" / "build" / ".android-home"))
    env["PATH"] = str(jdk / "bin") + os.pathsep + env.get("PATH", "")
    log(f"$ gradle {task}（abis={abis}）")
    proc = subprocess.run(
        [str(gradle), task, "--no-daemon", "--console=plain",
         f"-Djava.io.tmpdir={build_tmp}",
         f"-PbuildPython={build_python}", f"-Pabis={abis}"],
        cwd=ANDROID, env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"Gradle 构建失败（退出码 {proc.returncode}），看上面的输出定位")


def verify(apk: Path, abis: list[str]) -> None:
    """从产物反查关键内容都在：两个平台的后端、Python 运行时、cryptography、面板文件。"""
    with zipfile.ZipFile(apk) as z:
        names = set(z.namelist())
        expected = {f"lib/{abi}/libpython3.12.so" for abi in abis}
        expected |= {f"lib/{abi}/libsqlite3_python.so" for abi in abis}
        expected |= {"assets/chaquopy/stdlib-common.imy", "assets/www/build.txt", "assets/www/index.html"}
        missing = sorted(expected - names)
        if missing:
            raise RuntimeError("APK 缺少关键文件：\n  " + "\n  ".join(missing))
        app = zipfile.ZipFile(io.BytesIO(z.read("assets/chaquopy/app.imy"))).namelist()
        for name in ("bootstrap.pyc", "app/main.pyc", "app/server.pyc", "app/services/checkin_service.pyc"):
            if name not in app:
                raise RuntimeError(f"APK 内的后端包不完整，缺少 {name}")
        # 单 ABI 构建时 Chaquopy 会把 ABI 目录里的文件并入 requirements-common.imy，
        # 多 ABI 时才留在各自的 requirements-<abi>.imy，所以全部 requirements-*.imy 都要看
        crypto: set[str] = set()
        for imy in (n for n in names if n.startswith("assets/chaquopy/requirements-") and n.endswith(".imy")):
            crypto.update(zipfile.ZipFile(io.BytesIO(z.read(imy))).namelist())
        if not any(n.endswith("cryptography/hazmat/bindings/_rust.so") for n in crypto):
            raise RuntimeError("APK 内没有 cryptography 的原生扩展，凭据加密将不可用")
        www = sum(1 for n in names if n.startswith("assets/www/"))
    log(f"  校验通过：Python 运行时 {len(abis)} 个 ABI · 后端模块 {len(app)} 个 · cryptography 原生扩展 · 面板文件 {www} 个")


def collect(variant: str) -> Path:
    out = ANDROID / "app/build/outputs/apk" / variant
    info = json.loads((out / "output-metadata.json").read_text("utf-8"))["elements"][0]
    DIST.mkdir(exist_ok=True)
    dest = DIST / f"aiControl-{info['versionName']}-{variant}.apk"
    shutil.copy2(out / info["outputFile"], dest)
    return dest


def main() -> int:
    ap = argparse.ArgumentParser(description="打包 aiControl 安卓 APK")
    ap.add_argument("--debug", action="store_true", help="打 debug 包（不混淆、可调试 WebView）")
    ap.add_argument("--abi", default=DEFAULT_ABIS,
                    help=f"逗号分隔的 ABI，默认 {DEFAULT_ABIS}。只打 arm64-v8a 体积减半")
    ap.add_argument("--sync-only", action="store_true",
                    help="只把 backend/frontend 同步进安卓工程（CI 用 runner 自带工具链时调这步）")
    args = ap.parse_args()
    abis = [a.strip() for a in args.abi.split(",") if a.strip()]
    variant = "debug" if args.debug else "release"
    try:
        if args.sync_only:
            sync_sources()
            return 0
        check_toolchain()
        build_python = find_build_python()
        sync_sources()
        run_gradle(f"assemble{variant.capitalize()}", build_python, ",".join(abis))
        apk = collect(variant)
        verify(apk, abis)
    except Exception as e:
        log(f"\n打包失败: {e}")
        return 1
    log(f"\nAPK: {apk}  ({apk.stat().st_size / (1 << 20):.1f} MB)")
    log(f"SHA-256: {tc.file_hash(apk, 'sha256')}")
    adb = tc.SDK_DIR / "platform-tools" / ("adb.exe" if tc.is_windows() else "adb")
    log(f"安装：手机开启 USB 调试后执行\n  \"{adb}\" install -r \"{apk}\"")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
