#!/usr/bin/env python3
"""安卓打包工具链一键安装：装到项目内 .toolchain/，不改系统环境变量，删目录即卸载。

内容：JDK 17、Android SDK 命令行工具 + platform/build-tools、Gradle。
跨平台：Windows / macOS / Linux。

    python tools/setup_android.py               # 国内网络：JDK / Gradle 走镜像
    python tools/setup_android.py --no-mirror   # 全部走官方源

装完用 python tools/build_apk.py 打包。
"""
from __future__ import annotations

import argparse
import hashlib
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
TC = ROOT / ".toolchain"
JDK_DIR = TC / "jdk"
SDK_DIR = TC / "android-sdk"
GRADLE_DIR = TC / "gradle"
GRADLE_HOME = TC / "gradle-home"
DL_DIR = TC / "downloads"

JDK_MAJOR = 17
GRADLE_VERSION = "8.9"
# build-tools 34.0.0 是 AGP 8.7 实际调用的版本；不预装的话首次构建时 Gradle 会联网补下
SDK_PACKAGES = ["platform-tools", "platforms/android-35", "build-tools/34.0.0"]

GOOGLE_REPO = "https://dl.google.com/android/repository/repository2-3.xml"
TUNA_ADOPTIUM = "https://mirrors.tuna.tsinghua.edu.cn/Adoptium"
HUAWEI_GRADLE = "https://mirrors.huaweicloud.com/gradle"
OFFICIAL_JDK_API = "https://api.adoptium.net/v3/binary/latest/{major}/ga/{os}/{arch}/jdk/hotspot/normal/eclipse"
OFFICIAL_GRADLE = "https://services.gradle.org/distributions"
OFFICIAL_GRADLE_SHA = "https://downloads.gradle.org/distributions"  # 校验值始终取官方，镜像只加速下载

UA = {"User-Agent": "aiControl-setup/1.0"}


def log(msg: str) -> None:
    print(msg, flush=True)


def os_key() -> str:
    return {"win32": "windows", "darwin": "mac"}.get(sys.platform, "linux")


def arch_key() -> str:
    return "aarch64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"


def is_windows() -> bool:
    return os_key() == "windows"


_DIRECT_FIRST = True  # 镜像模式直连优先；--no-mirror 时代理优先


def open_url(url: str, timeout: int = 30):
    """两条线路依次尝试。镜像模式下直连优先（本机代理对个别域名会中断 TLS），官方源代理优先。"""
    errors = []
    for opener in _openers():
        try:
            return opener.open(urllib.request.Request(url, headers=UA), timeout=timeout)
        except Exception as e:  # 连接阶段的任何错误都换下一条线路
            errors.append(f"{type(e).__name__}: {e}")
    raise RuntimeError(f"无法连接 {url}\n  " + "\n  ".join(errors))


def _openers() -> list[urllib.request.OpenerDirector]:
    system = urllib.request.build_opener()
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    if not urllib.request.getproxies():
        return [direct]
    return [direct, system] if _DIRECT_FIRST else [system, direct]


def fetch(url: str, timeout: int = 30) -> bytes:
    with open_url(url, timeout) as r:
        return r.read()


def file_hash(path: Path, algo: str) -> str:
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path, sha256: str | None = None) -> Path:
    """带进度与 SHA-256 校验的下载；已存在且校验通过则跳过。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and sha256 and file_hash(dest, "sha256") == sha256:
        log(f"  已存在，跳过下载: {dest.name}")
        return dest
    log(f"  下载 {url}")
    part = dest.with_name(dest.name + ".part")
    done, total, shown = 0, 0, -1
    with open_url(url, 60) as r, open(part, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        while chunk := r.read(1 << 20):
            f.write(chunk)
            done += len(chunk)
            if done >> 25 != shown:  # 每 32MB 报一次进度
                shown = done >> 25
                log(f"    {done / (1 << 20):.0f} MB" + (f" / {total / (1 << 20):.0f} MB" if total else ""))
    if sha256 and file_hash(part, "sha256") != sha256:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"校验失败（SHA-256 不匹配）: {url}")
    part.replace(dest)
    log(f"  完成 {dest.name}（{dest.stat().st_size / (1 << 20):.0f} MB）")
    return dest


def extract(archive: Path, into: Path) -> Path:
    """解压并返回压缩包内的顶层目录。Windows 用 zip，其余平台用 tar.gz 以保留可执行权限。"""
    shutil.rmtree(into, ignore_errors=True)
    into.mkdir(parents=True)
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            z.extractall(into)
    else:
        try:
            with tarfile.open(archive) as t:
                t.extractall(into, filter="data")
        except TypeError:  # Python < 3.12 没有 filter 参数
            with tarfile.open(archive) as t:
                t.extractall(into)
    inner = [p for p in into.iterdir() if p.is_dir()]
    if len(inner) != 1:
        raise RuntimeError(f"压缩包结构与预期不符: {archive.name}")
    return inner[0]


# ---------------- JDK ----------------

def find_jdk_home(base: Path) -> Path | None:
    """返回含 bin/java 的目录（macOS 在 Contents/Home 下）。"""
    exe = "java.exe" if is_windows() else "java"
    for cand in (base / "bin" / exe, base / "Contents" / "Home" / "bin" / exe):
        if cand.exists():
            return cand.parent.parent
    return None


def java_exe(jdk: Path) -> str:
    home = find_jdk_home(jdk)
    if not home:
        raise RuntimeError("JDK 未安装")
    return str(home / "bin" / ("java.exe" if is_windows() else "java"))


def version_key(name: str) -> tuple:
    return tuple(int(x) if x.isdigit() else x for x in re.split(r"[._]", name))


def jdk_url(mirror: bool) -> tuple[str, str | None]:
    os_, arch = os_key(), arch_key()
    if not mirror:
        return OFFICIAL_JDK_API.format(major=JDK_MAJOR, os=os_, arch=arch), None
    ext = "zip" if is_windows() else "tar.gz"
    base = f"{TUNA_ADOPTIUM}/{JDK_MAJOR}/jdk/{arch}/{os_}"
    listing = fetch(base + "/").decode("utf-8", "replace")
    pattern = re.escape(f"OpenJDK{JDK_MAJOR}U-jdk_{arch}_{os_}_hotspot_") + r"([\w.]+)\." + re.escape(ext) + r"(?![\w.])"
    builds = {m.group(1) for m in re.finditer(pattern, listing)}
    if not builds:
        raise RuntimeError(f"镜像上找不到 JDK {JDK_MAJOR}（{os_}/{arch}），可加 --no-mirror 改走官方源")
    build = max(builds, key=version_key)
    url = f"{base}/OpenJDK{JDK_MAJOR}U-jdk_{arch}_{os_}_hotspot_{build}.{ext}"
    sha = None
    try:  # 镜像未附校验文件时为 None，传输完整性由 HTTPS 保证
        sha = fetch(url + ".sha256.txt").decode().split()[0]
    except Exception:
        sha = None
    return url, sha


def install_jdk(mirror: bool) -> None:
    if find_jdk_home(JDK_DIR):
        log(f"[1/3] JDK 已安装: {find_jdk_home(JDK_DIR)}")
        return
    log(f"[1/3] 安装 JDK {JDK_MAJOR}")
    url, sha = jdk_url(mirror)
    archive = download(url, DL_DIR / url.rsplit("/", 1)[-1], sha)
    inner = extract(archive, TC / "_jdk_extract")
    shutil.rmtree(JDK_DIR, ignore_errors=True)
    shutil.move(str(inner), str(JDK_DIR))
    shutil.rmtree(TC / "_jdk_extract", ignore_errors=True)
    log(f"  JDK 就绪: {find_jdk_home(JDK_DIR)}")


# ---------------- Android SDK ----------------

def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def child(elem: ET.Element, name: str) -> ET.Element | None:
    return next((c for c in elem if local(c.tag) == name), None)


def cmdline_tools_url() -> tuple[str, str]:
    """从 Google 仓库清单取当前系统的 cmdline-tools;latest 压缩包名与 SHA-1。"""
    host_wanted = {"windows": "windows", "mac": "macosx"}.get(os_key(), "linux")
    root = ET.fromstring(fetch(GOOGLE_REPO))
    for pkg in root.iter():
        if local(pkg.tag) != "remotePackage" or pkg.get("path") != "cmdline-tools;latest":
            continue
        chan = child(pkg, "channelRef")
        if chan is None or chan.get("ref") != "channel-0":
            continue
        for arc in pkg.iter():
            if local(arc.tag) != "archive":
                continue
            host = child(arc, "host-os")
            if host is not None and host.text == host_wanted:
                comp = child(arc, "complete")
                return child(comp, "url").text, child(comp, "checksum").text
    raise RuntimeError("Google 仓库清单里找不到当前系统的 cmdline-tools;latest")


def sdk_cli() -> list[str]:
    """新版 cmdline-tools（≥ 20）里 sdkmanager 已弃用，改用原生 Android CLI：android sdk install ..."""
    ct = SDK_DIR / "cmdline-tools" / "latest"
    exe = ct / "bin" / ("android.exe" if is_windows() else "android")
    if not exe.exists():
        raise RuntimeError(f"找不到 Android CLI: {exe}")
    return [str(exe), f"--sdk={SDK_DIR}", "sdk"]


def sdk_installed() -> bool:
    return all((SDK_DIR / p).exists() for p in ("platform-tools", "platforms/android-35", "build-tools/34.0.0"))


def install_sdk() -> None:
    log("[2/3] 安装 Android SDK")
    ct = SDK_DIR / "cmdline-tools" / "latest"
    if not (ct / "bin").exists():
        rel, sha1 = cmdline_tools_url()
        archive = download(f"https://dl.google.com/android/repository/{rel}", DL_DIR / rel.rsplit("/", 1)[-1])
        if file_hash(archive, "sha1") != sha1:
            raise RuntimeError(f"cmdline-tools 校验失败: {archive.name}")
        inner = extract(archive, TC / "_sdk_extract")  # cmdline-tools
        ct.parent.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(ct, ignore_errors=True)
        shutil.move(str(inner), str(ct))
        shutil.rmtree(TC / "_sdk_extract", ignore_errors=True)
    if sdk_installed():
        log("  SDK 组件已安装")
    else:
        log("  安装组件（Android CLI 会在安装时写入 SDK 许可: licenses/android-sdk-license）")
        proc = subprocess.run([*sdk_cli(), "install", *SDK_PACKAGES], input=b"y\n" * 30, capture_output=True)
        out = (proc.stdout + proc.stderr).decode("utf-8", "replace")
        if proc.returncode != 0 or not sdk_installed():
            raise RuntimeError("安装 SDK 组件失败:\n" + "\n".join(out.splitlines()[-12:]))
        for line in out.splitlines()[-6:]:
            log("  " + line.strip()[:110])
    log(f"  SDK 就绪: {SDK_DIR}")


# ---------------- Gradle ----------------

def install_gradle(mirror: bool) -> None:
    if (GRADLE_DIR / "bin").exists():
        log(f"[3/3] Gradle 已安装: {GRADLE_DIR}")
    else:
        log(f"[3/3] 安装 Gradle {GRADLE_VERSION}")
        name = f"gradle-{GRADLE_VERSION}-bin.zip"
        base = HUAWEI_GRADLE if mirror else OFFICIAL_GRADLE
        sha = None
        try:
            text = fetch(f"{OFFICIAL_GRADLE_SHA}/{name}.sha256").decode().strip()
            sha = text.split()[0].lower()
        except Exception:
            sha = None
        if not re.fullmatch(r"[0-9a-f]{64}", sha or ""):
            raise RuntimeError(f"取不到 Gradle {GRADLE_VERSION} 的官方 SHA-256，拒绝使用未校验的安装包")
        archive = download(f"{base}/{name}", DL_DIR / name, sha)
        inner = extract(archive, TC / "_gradle_extract")
        shutil.rmtree(GRADLE_DIR, ignore_errors=True)
        shutil.move(str(inner), str(GRADLE_DIR))
        shutil.rmtree(TC / "_gradle_extract", ignore_errors=True)
    if not is_windows():
        for p in (GRADLE_DIR / "bin").iterdir():
            p.chmod(0o755)
    GRADLE_HOME.mkdir(parents=True, exist_ok=True)
    # Gradle 使用的 JDK 写进其用户级配置（与系统环境无关）
    jdk = find_jdk_home(JDK_DIR)
    (GRADLE_HOME / "gradle.properties").write_text(
        f"org.gradle.java.home={jdk.as_posix()}\n", encoding="utf-8")
    log(f"  Gradle 就绪（缓存目录 {GRADLE_HOME}）")


def main() -> int:
    ap = argparse.ArgumentParser(description="安装安卓打包工具链到项目内 .toolchain/")
    ap.add_argument("--no-mirror", action="store_true", help="全部走官方源")
    args = ap.parse_args()
    mirror = not args.no_mirror
    global _DIRECT_FIRST
    _DIRECT_FIRST = mirror
    try:
        install_jdk(mirror)
        install_sdk()
        install_gradle(mirror)
    except Exception as e:
        log(f"\n安装失败: {e}")
        return 1
    log("\n工具链安装完成。下一步：python tools/build_apk.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
