#!/usr/bin/env python3
"""多用户隔离端到端演练（multi 模式）：起一个一次性的 multi 实例，两个普通用户 A / B 各写一份数据，交叉验证。

实例二选一（都是独立 DATA_DIR，全程不读写 backend/data）：
  --backend local    本机 second instance：uvicorn 子进程 + 独立数据目录（Docker 不可用时的降级方案）
  --backend docker   用被测代码构建临时镜像、起一次性容器（跑完删容器 / 匿名卷 / 镜像）
  --backend auto     先试 Docker，不可用再退回 local（默认）
被测代码默认是工作区现状；--git-ref <提交> 则用 git archive 导出那个提交来跑（修复前后对照用同一个脚本）。

演练做什么（全部经真实 HTTP；账号一律是演示凭据，不出网）：
  0. 只读盘点：路由表（是否经 @endpoint、是否带管理员守卫、守卫管哪些方法、处理函数所在文件与行号）、
     require_owner_scope 入口、裸路由；
  1. 认证与角色：未登录 / 伪造令牌 401；普通用户访问管理员接口 403。只动态探测「守卫万一失效也没有副作用」
     的接口（空请求体）；宿主级接口（客户端切换 / 浏览器 / 抓包 / 界面点击 / 本机导入…）绝不调用，只做静态核对；
  2. A / B 各写一份带唯一标记的数据（账号 / 签到 / 流水 / 通知 / 任务 / 网关 Key / 自定义平台 / 代理 / 抽奖）；
  3. 交叉读：每个读接口以 A、B 身份各调一遍，响应里不得出现对方的标记；管理员是对照组，看得到全部；
  4. 越权写（IDOR）：A 拿 B 的 id 去读 / 改 / 删 / 跑，必须被挡（403 / 404 / 422，或 200 但什么都没做、不带对方数据），
     且 B 的数据前后逐字节一致；
  5. 导出：普通用户能拿到的 CSV 只含自己的；备份接口对普通用户 403；管理员导出的是整台设备的备份（记录下来）；
  6. 全局搜索：A 搜 B 的任务名 / cron / 账号别名，结果各组里不能有 B 的行；作业清单只列自己的任务作业；
  7. 设置：用户级设置互不影响，整台设备的设置普通用户改不动；
  8. 网关：无 Key 401；A 的 Key 用不到 B 的账号池；
  9. 生命周期：停用后会话立即失效；删除用户（keep）→ 孤儿数据只有管理员看得到、可转给 A；purge 后库内无残留；
 10. 收尾后对数据库副本做只读归属普查：各表 owner 分布、孤儿 owner、owner=0 的行、子表与父表归属一致、跨用户标记污染。

跨用户看得见、但代码里写明是既定设计的（抽奖活动配置 lotteries 全平台共享）记成「已知口径」：证据照留，不计入失败。

证据落在 --out 目录（默认 runs/multiuser-isolation-e2e/<后端>-<时间戳>/）：
  report.json / report.md   逐项检查（期望、实际、结论）与汇总
  summary.json              通过 / 失败计数与逐项结论（两次演练拿它对比）
  transcripts.jsonl         全部 HTTP 往返（敏感字段打码，响应体截断并带 sha256）
  inventory.json            路由表盘点 + 每条路由是否被演练调到
  db-census.json            数据库归属普查
  data/ 或 docker-data/     实例的数据目录（aicontrol.db、run.log）；db/ 是停机后合并 WAL 的数据库副本
  server.out.log            实例进程日志；instance.json 是实例的 pid / 端口；build-manifest.json 是构建进镜像的文件清单与哈希（docker）

退出码：0 全部通过；1 有失败项或演练自身出错；2 环境不满足（例如指定了 docker 但 Docker 不可用）。

    python tools/verify_multiuser_isolation.py                       # auto：有 Docker 走 Docker
    python tools/verify_multiuser_isolation.py --backend local       # 降级方案
    python tools/verify_multiuser_isolation.py --backend docker --keep-image
    python tools/verify_multiuser_isolation.py --git-ref c55eb2a     # 对某个提交跑（修复前后对照）

接进 pytest 了：backend/tests/test_isolation_drill.py（标记 isolation）把它跑成一条测试，固定 --backend local、
不依赖 Docker，证据放 pytest 临时目录；环境起不了实例时 skip，对撞出问题才 fail。

    cd backend && python -m pytest tests -m isolation -q           # 只跑这一条
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
# 被测代码的根目录：默认是工作区现状；--git-ref 时是 git archive 导出来的那个提交（main 里改写）
SRC, SRC_BACKEND = ROOT, BACKEND
# 只连本机回环：绕开系统代理设置，免得 127.0.0.1 的请求被代理转走
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

USERS = ("A", "B", "C", "D")          # A / B 交叉验证，C 生命周期用，D 是管理员（对照组）
USERNAMES = {"A": "alice", "B": "bob", "C": "carol", "D": "admin"}

# 绝不动态探测的路由（即使以普通用户身份）：这些接口的守卫万一失效会有真实副作用——
# 切换 / 回滚本机客户端账号、开关浏览器、起抓包代理、移动鼠标键盘、读本机客户端凭据、改宿主能力……
NEVER_CALL = ("/api/host/", "/api/browser/", "/api/capture/start", "/api/capture/stop", "/api/capture/clear",
              "/api/capture/draft", "/api/login/", "/api/switcher/", "/api/gateway/clients", "/api/qwenwork/browser-",
              "/api/import/scan-all", "/api/accounts/import", "/api/diagnostics/export", "/api/runlog/open-folder",
              "/api/sync/upload", "/api/sync/test", "/api/sync/restore", "/api/backup/import",
              "/api/backup/auto/restore", "/api/capabilities")
# 不带管理员守卫、演练也不去调的用户接口（会打真实平台）：只登记，不判定
UNGUARDED_NOT_CALLED = {"/api/accounts/nicknames/refresh": "会对真实平台调昵称接口，演示账号没有意义"}
# 裸路由（不经 @endpoint）：没有自动的 owner 作用域绑定，鉴权与归属各自负责。给报告用的说明
RAW_ROUTE_NOTES = {
    "/gateway/v1/": "网关入口。server.authorize() 验 Key 并要求有效归属（_owner_of）；转发里的落库在 db.owner_scope(owner) 内，"
                    "选号在 pool.candidates 里手写 owner_id 条件",
    "/api/inbound/event": "入站回调。不走面板令牌，由 services.inbound 做 HMAC 验签 / 时间窗 / 重放 / 限流，没有 owner 概念",
    "/app": "官方抽奖页与同源代理。official_lottery 在 db.owner_scope(owner_id, write_owner=…) 里按账号归属读写",
    "/api/dumate": "官方抽奖接口代理，同上",
    "/api/health": "公开健康检查",
    "/healthz": "公开聚合健康快照（不含账号别名与凭据）",
}

SENSITIVE = {"password", "token", "key", "passphrase", "secret", "credential", "credential_ref", "access_token",
             "refresh_token", "setup_token", "current_password", "new_password", "smtp_password", "webhook_url",
             "inbound_secret", "api_key", "url"}


def _sensitive(key: str) -> bool:
    name = str(key).lower()
    return name in SENSITIVE or name.endswith(("_secret", "_password", "_token", "_webhook"))


def redact(value, key: str = ""):
    """按字段名把凭据类取值换成 ***（递归）。"""
    if isinstance(value, dict):
        return {k: ("***" if _sensitive(k) else redact(v, k)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(item, key) for item in value]
    return value


def redact_text(text: str) -> str:
    """响应体打码：能解析成 JSON 的按字段名打码；否则盖掉 Bearer 令牌和 40 位以上的随机串（会话令牌 / 网关 Key）。"""
    stripped = text.strip()
    if stripped[:1] in ("{", "["):
        try:
            return json.dumps(redact(json.loads(stripped)), ensure_ascii=False)
        except ValueError:
            pass
    text = re.sub(r"(?i)bearer\s+[\w.\-]+", "Bearer ***", text)
    return re.sub(r"\b[A-Za-z0-9_\-]{40,}\b", "***", text)


def short(text, width: int = 200) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= width else text[:width] + "…"


def brief_json(value, width: int = 320) -> str:
    return short(json.dumps(redact(value), ensure_ascii=False, sort_keys=True, default=str), width)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def git_state() -> dict:
    def run(*args):
        try:
            return subprocess.run(["git", *args], cwd=str(ROOT), capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=20).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""
    return {"head": run("rev-parse", "HEAD"), "branch": run("rev-parse", "--abbrev-ref", "HEAD"),
            "dirty": [line for line in run("status", "--porcelain").splitlines() if line.strip()]}


# ---------------------------------------------------------------- 证据记录
class Recorder:
    def __init__(self, out: Path):
        self.out = out
        self.checks: list[dict] = []
        self.notes: list[str] = []
        self.calls: list[tuple[str, str]] = []          # (method, 去掉查询串的路径)，收尾时算路由覆盖率
        self._transcripts = open(out / "transcripts.jsonl", "w", encoding="utf-8")
        self.seq = 0

    def http(self, actor: str, method: str, path: str, body, status: int, ms: int, text: str,
             retried: bool = False) -> None:
        self.seq += 1
        self.calls.append((method, path.split("?", 1)[0]))
        raw = text.encode("utf-8", "replace")
        self._transcripts.write(json.dumps({
            "seq": self.seq, "t": time.strftime("%H:%M:%S"), "actor": actor, "method": method, "path": path,
            "request_body": redact(body), "status": status, "ms": ms, "retried": retried,
            "response_sha256": sha256(raw), "response_bytes": len(raw),
            "response_head": redact_text(text[:6000])}, ensure_ascii=False) + "\n")
        self._transcripts.flush()

    def check(self, family: str, name: str, ok: bool, **details) -> bool:
        item = {"family": family, "name": name, "result": "PASS" if ok else "FAIL", **details}
        self.checks.append(item)
        line = f"  {'PASS' if ok else 'FAIL'} [{family}] {name}"
        print(line if ok else f"{line}  ← {short(details.get('actual', ''), 220)}", flush=True)
        return ok

    def error(self, family: str, name: str, exc: BaseException) -> None:
        self.checks.append({"family": family, "name": name, "result": "ERROR",
                            "actual": f"{type(exc).__name__}: {short(exc, 300)}"})
        print(f"  ERROR [{family}] {name}  ← {type(exc).__name__}: {short(exc, 220)}", flush=True)

    def known(self, family: str, name: str, **details) -> None:
        """跨用户看得见、但代码里写明是既定设计的东西：证据照留，不计入失败。"""
        self.checks.append({"family": family, "name": name, "result": "KNOWN", **details})
        print(f"  KNOWN [{family}] {name}  ← {short(details.get('actual', ''), 220)}", flush=True)

    def note(self, text: str) -> None:
        self.notes.append(text)
        print(f"  NOTE {text}", flush=True)

    def counts(self) -> dict:
        out = {"PASS": 0, "FAIL": 0, "ERROR": 0, "KNOWN": 0}
        for item in self.checks:
            out[item["result"]] += 1
        return out


class Resp:
    def __init__(self, status: int, text: str):
        self.status, self.text = status, text
        self.json = None
        stripped = text.strip()
        if stripped[:1] in ("{", "["):
            try:
                self.json = json.loads(stripped)
            except ValueError:
                self.json = None

    def found(self, *needles: str) -> list[str]:
        """响应里出现的标记（去重、保持顺序）。"""
        return [n for n in dict.fromkeys(needles) if n and n in self.text]

    def brief(self, width: int = 160) -> str:
        return f"HTTP {self.status} {short(self.text, width)}"


class Http:
    def __init__(self, base: str, rec: Recorder, timeout: float = 45.0):
        self.base, self.rec, self.timeout = base.rstrip("/"), rec, timeout

    def call(self, method: str, path: str, body=None, token: str | None = None, actor: str = "",
             headers: dict | None = None) -> Resp:
        """发一次请求。连接层面失败（没拿到任何响应，HTTP 记 0）只重试一次并在流水里注明；拿到了响应就原样记录。"""
        status, text, retried = 0, "", False
        for attempt in (1, 2):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
            req = urllib.request.Request(self.base + path, data=data, method=method)
            req.add_header("Content-Type", "application/json")
            if token:
                req.add_header("Authorization", "Bearer " + token)
            for key, value in (headers or {}).items():
                req.add_header(key, value)
            started = time.time()
            try:
                with OPENER.open(req, timeout=self.timeout) as resp:
                    status = resp.status
                    text = resp.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                status, text = e.code, e.read().decode("utf-8", "replace")
            except (urllib.error.URLError, OSError, ValueError) as e:      # 连接被拒 / 超时 / 中途断开
                text = f"{type(e).__name__}: {e}"
            if status or attempt == 2:
                break
            retried = True
            time.sleep(0.5)
        self.rec.http(actor, method, path, body, status, int((time.time() - started) * 1000), text, retried)
        return Resp(status, text)


def _log_tail(path: Path, lines: int = 12) -> str:
    """实例日志的最后几行（一行里用 ｜ 隔开），起不来时直接写进错误信息，省得再去翻文件。"""
    try:
        return " ｜ ".join(path.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-lines:])
    except OSError:
        return "（没有日志）"


def wait_health(base: str, seconds: float = 120.0, proc: subprocess.Popen | None = None) -> bool:
    """等 /api/health 返回 200。给了 proc 的话，进程先退了就不傻等到超时。"""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            return False
        try:
            with OPENER.open(base + "/api/health", timeout=2) as resp:
                if resp.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(0.3)
    return False


# ---------------------------------------------------------------- 一次性实例
def snapshot_db(data_dir: Path, dest: Path) -> dict:
    """把实例数据目录里的库复制到 dest 并合并 WAL，返回副本路径与哈希（之后的普查只读这份副本）。"""
    dest.mkdir(parents=True, exist_ok=True)
    for name in os.listdir(data_dir):
        if name.startswith("aicontrol.db"):
            shutil.copy2(data_dir / name, dest / name)
    db = dest / "aicontrol.db"
    con = sqlite3.connect(db)
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    for stale in dest.glob("aicontrol.db-*"):
        stale.unlink()
    return {"path": str(db), "sha256": sha256(db.read_bytes()), "bytes": db.stat().st_size}


class LocalInstance:
    """本机 second instance：uvicorn 子进程 + 独立数据目录。"""
    kind = "local"

    def __init__(self, out: Path, python: str | None = None):
        self.out, self.base, self.meta = out, "", {}
        self.data_dir = out / "data"
        self.python = python                 # 指定了就用它；没指定优先 backend/.venv，再退回当前解释器
        self.proc, self._log = None, None

    def start(self) -> dict:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        venv = BACKEND / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
        python = self.python or str(venv if venv.is_file() else Path(sys.executable))
        port = free_port()
        env = {**os.environ, "AICTRL_DATA_DIR": str(self.data_dir), "AICTRL_SEED": "0", "AICTRL_AUTH": "multi",
               "AICTRL_TZ": "Asia/Shanghai", "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
        for gone in ("AICTRL_TOKEN", "AICTRL_SETUP_TOKEN", "AICTRL_ALLOWED_HOSTS", "AICTRL_STATIC_DIR"):
            env.pop(gone, None)
        cmd = [python, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)]
        self._log = open(self.out / "server.out.log", "wb")
        self.proc = subprocess.Popen(cmd, cwd=str(SRC_BACKEND), env=env, stdout=self._log,
                                     stderr=subprocess.STDOUT,
                                     creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        self.base = f"http://127.0.0.1:{port}"
        self.meta = {"backend": self.kind, "python": python, "cmd": " ".join(cmd), "cwd": str(SRC_BACKEND),
                     "pid": self.proc.pid, "port": port, "data_dir": str(self.data_dir)}
        if not wait_health(self.base, proc=self.proc):
            self._log.flush()
            state = "启动后即退出" if self.proc.poll() is not None else "120 秒内没有就绪"
            raise RuntimeError(f"本机实例{state}：{_log_tail(self.out / 'server.out.log')}")
        return self.meta

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(10)
        if self._log:
            self._log.close()
            self._log = None

    def collect(self) -> Path:
        return self.data_dir

    def cleanup(self) -> None:
        return None


def export_tree(ref: str) -> Path:
    """--git-ref：把某个提交里被测要用的文件导到临时目录（Dockerfile、backend/app、依赖清单、前端 dist），
    演练针对它跑，不用切分支，也不会被工作区里没提交的改动影响。"""
    dest = Path(tempfile.mkdtemp(prefix="aic-gitref-"))
    archive = subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", ref, "Dockerfile",
                              "backend/requirements.txt", "backend/app", "frontend/dist"], capture_output=True)
    if archive.returncode != 0:
        raise RuntimeError(f"git archive {ref} 失败：{archive.stderr.decode('utf-8', 'replace')[-400:]}")
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        tar.extractall(dest, filter="data")
    return dest


def build_context() -> tuple[bytes, dict]:
    """Dockerfile 需要的最小构建上下文（内存里的 tar）：不打包整个仓库，backend/data、测试数据、别的 worktree 都进不来。

    mtime 固定，文件内容不变则上下文逐字节相同；manifest 记每个文件的 sha256，作为「被测代码」的身份。
    """
    files = [("Dockerfile", SRC / "Dockerfile"), ("backend/requirements.txt", SRC_BACKEND / "requirements.txt")]
    for base in (SRC_BACKEND / "app", SRC / "frontend" / "dist"):
        for path in sorted(base.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix not in (".pyc", ".pyo"):
                files.append((path.relative_to(SRC).as_posix(), path))
    buf, manifest = io.BytesIO(), {}
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for arc, path in files:
            data = path.read_bytes()
            info = tarfile.TarInfo(arc)
            info.size, info.mtime = len(data), 1700000000
            tar.addfile(info, io.BytesIO(data))
            manifest[arc] = sha256(data)
    return buf.getvalue(), manifest


class DockerInstance:
    """用被测代码（工作区现状，或 --git-ref 导出的提交）构建临时镜像、起一次性容器
    （镜像默认就是多用户模式，数据在匿名卷 /data）。"""
    kind = "docker"

    def __init__(self, out: Path, docker_bin: str, keep_image: bool):
        self.out, self.bin, self.keep_image = out, docker_bin, keep_image
        self.base, self.meta, self.name, self.tag = "", {}, "", ""

    def _docker(self, args: list[str], stdin: bytes | None = None, timeout: float = 900.0) -> subprocess.CompletedProcess:
        result = subprocess.run([self.bin, *args], input=stdin, capture_output=True, timeout=timeout)
        if result.returncode != 0:
            raise RuntimeError(f"docker {' '.join(args)} 退出码 {result.returncode}："
                               f"{(result.stderr or result.stdout).decode('utf-8', 'replace')[-1500:]}")
        return result

    @staticmethod
    def available(docker_bin: str) -> str | None:
        path = shutil.which(docker_bin)
        if not path:
            return None
        try:
            r = subprocess.run([path, "version", "--format", "{{.Server.Version}}"], capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return None
        return path if r.returncode == 0 and r.stdout.strip() else None

    def start(self) -> dict:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.tag, self.name = f"aicontrol:drill-{stamp}", f"aic-drill-{stamp}"
        context, manifest = build_context()
        (self.out / "build-manifest.json").write_text(
            json.dumps({"context_sha256": sha256(context), "files": manifest}, ensure_ascii=False, indent=1),
            encoding="utf-8")
        started = time.time()
        self._docker(["build", "-t", self.tag, "-f", "Dockerfile", "-"], stdin=context)
        build_seconds = round(time.time() - started, 1)
        self._docker(["run", "-d", "--name", self.name, "-p", "127.0.0.1::8123", "-e", "AICTRL_AUTH=multi",
                      "-e", "AICTRL_SEED=0", "-e", "TZ=Asia/Shanghai", self.tag])
        port_text = self._docker(["port", self.name, "8123/tcp"]).stdout.decode("utf-8", "replace").strip()
        port = int(re.search(r":(\d+)\s*$", port_text.splitlines()[0]).group(1))
        image = self._docker(["image", "inspect", self.tag, "--format", "{{.Id}} {{.Created}}"]).stdout.decode().strip()
        server = self._docker(["version", "--format", "{{.Server.Version}} {{.Server.Os}}/{{.Server.Arch}}"]).stdout.decode().strip()
        self.base = f"http://127.0.0.1:{port}"
        self.meta = {"backend": self.kind, "docker": self.bin, "docker_server": server, "image": self.tag,
                     "image_id_created": image, "container": self.name, "port": port,
                     "context_sha256": sha256(context), "build_seconds": build_seconds}
        if not wait_health(self.base):
            (self.out / "server.out.log").write_bytes(self._docker(["logs", "--tail", "80", self.name]).stdout)
            raise RuntimeError("容器 120 秒内没有就绪，看 server.out.log")
        return self.meta

    def stop(self) -> None:
        if self.name:
            self._docker(["stop", "-t", "20", self.name])

    def collect(self) -> Path:
        """docker cp CONTAINER:/data - 把数据目录打成 tar 吐到 stdout，不经过宿主机路径（WSL 里的 Docker 不认 C:\\ 路径）。"""
        dest = self.out / "docker-data"
        dest.mkdir(parents=True, exist_ok=True)
        raw = self._docker(["cp", f"{self.name}:/data", "-"]).stdout
        with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
            tar.extractall(dest, filter="data")
        (self.out / "server.out.log").write_bytes(self._docker(["logs", self.name]).stdout)
        return dest / "data"

    def cleanup(self) -> None:
        if self.name:
            self._docker(["rm", "-f", "-v", self.name])
        if self.tag and not self.keep_image:
            self._docker(["rmi", self.tag])


# ---------------------------------------------------------------- 0. 只读盘点
GUARDS = (("require_admin", re.compile(r"\brequire_admin\(request\)")),
          ("admin._guard", re.compile(r"\b_guard\(request\)")),
          ("_admin_only", re.compile(r"\b_admin_only\(request")),
            ("role-check", re.compile(r"\[\"role\"\]\s*!=\s*\"admin\"")))
GUARD_RE = re.compile("|".join(f"(?:{pattern.pattern})" for _label, pattern in GUARDS))
SHARED_PATHS = {"/api/lottery": "抽奖活动配置是全平台共享的（api/lottery.py：lotteries 已移出 OWNED_TABLES）"}
SHARED_TABLES = ("lotteries",)


def guarded_methods(source: str, methods: list[str]) -> list[str]:
    """函数内的管理员守卫管哪些方法。先 `if request.method == "GET": return ...` 再做管理员检查的（读对普通用户
    开放、写只给管理员），只有其余方法受管；守卫写在某个方法判断里面的，只管那几个方法。"""
    lines = source.splitlines()
    guard = next((i for i, line in enumerate(lines) if GUARD_RE.search(line)), None)
    if guard is None:
        return []
    indent = lambda i: len(lines[i]) - len(lines[i].lstrip())      # noqa: E731
    scope = set(methods)
    for i in range(guard):
        m = re.match(r"\s*if request\.method\s*(==|!=|in|not in)\s*(.+?)\s*:\s*$", lines[i])
        if not m:
            continue
        named = set(re.findall(r"[\"']([A-Z]+)[\"']", m.group(2)))
        if not named:
            continue
        hits = named if m.group(1) in ("==", "in") else set(methods) - named
        inside = indent(guard) > indent(i) and all(not lines[j].strip() or indent(j) > indent(i)
                                                   for j in range(i + 1, guard))
        scope = hits if inside else scope - hits
    return sorted(scope)


def route_inventory() -> dict:
    """在演练进程里导入后端包做静态盘点。导入前把数据目录指到临时目录：config 在首次导入时就把 DB_PATH 固定下来。"""
    import inspect
    from starlette.routing import Route

    saved = os.environ.get("AICTRL_DATA_DIR")
    with tempfile.TemporaryDirectory(prefix="aic-inventory-") as tmp:
        os.environ["AICTRL_DATA_DIR"] = tmp
        os.environ.setdefault("AICTRL_SEED", "0")
        if str(SRC_BACKEND) not in sys.path:
            sys.path.insert(0, str(SRC_BACKEND))
        try:
            from app import config
            from app.gateway.upstreams import base as upstreams
            from app.main import app as starlette_app
            pools = {name: "cookie" if hasattr(upstreams.get(name), "has_credentials") else "token"
                     for name in upstreams.available_pools()}
        finally:
            if saved is None:
                os.environ.pop("AICTRL_DATA_DIR", None)
            else:
                os.environ["AICTRL_DATA_DIR"] = saved
    real_dbs = {(root / "data" / "aicontrol.db").resolve() for root in {ROOT, SRC}}
    if Path(config.DB_PATH).resolve() in real_dbs:
        raise RuntimeError("盘点进程的 DB_PATH 指向真实账号库，中止")
    sources: dict[str, list[str]] = {}

    def lines_of(path: str) -> list[str]:
        if path not in sources:
            sources[path] = Path(path).read_text(encoding="utf-8").splitlines()
        return sources[path]

    def rel(path: str) -> str:
        return Path(path).resolve().relative_to(SRC).as_posix()

    routes = []
    for route in starlette_app.routes:
        if not isinstance(route, Route):
            continue                                   # Mount("/") 是面板静态文件
        endpoint = route.endpoint
        cells = {}
        for name, cell in zip(endpoint.__code__.co_freevars, endpoint.__closure__ or ()):
            try:
                cells[name] = cell.cell_contents
            except ValueError:                        # 空闭包单元
                pass
        handler = cells.get("fn")
        methods = sorted(m for m in (route.methods or ()) if m != "HEAD")
        code = endpoint.__code__ if not callable(handler) else handler.__code__
        if callable(handler) and "admin" in cells:     # 经 @endpoint 注册：view 闭包里挂着处理函数与 admin 开关
            decorator = None
            for index in range(code.co_firstlineno - 2, max(code.co_firstlineno - 8, -1), -1):
                if "@endpoint(" in lines_of(code.co_filename)[index]:
                    decorator = index + 1
                    break
            source = inspect.getsource(handler)
            guards = [label for label, pattern in GUARDS if pattern.search(source)]
            entry = {"path": route.path, "methods": methods, "via_endpoint": True,
                     "admin_flag": bool(cells["admin"]), "guards": guards,
                     "handler": f"{rel(code.co_filename)}:{code.co_firstlineno}",
                     "decorator": f"{rel(code.co_filename)}:{decorator}" if decorator else None}
            entry["guarded_methods"] = sorted(methods) if entry["admin_flag"] else guarded_methods(source, methods)
        else:                                          # 裸路由：登记在哪、谁处理
            registration = [f"{rel(code.co_filename)}:{i + 1}" for i, line in enumerate(lines_of(code.co_filename))
                            if re.search(r"Route\(\s*[\"']" + re.escape(route.path) + r"[\"']", line)]
            entry = {"path": route.path, "methods": methods, "via_endpoint": False, "admin_flag": False, "guards": [],
                     "guarded_methods": [],
                     "handler": f"{rel(code.co_filename)}:{code.co_firstlineno}", "registration": registration,
                     "note": next((text for prefix, text in RAW_ROUTE_NOTES.items() if route.path.startswith(prefix)), "")}
        entry["guarded"] = bool(entry["guarded_methods"])
        if route.path in UNGUARDED_NOT_CALLED:
            entry["probe"] = "not-called"
        elif route.path.startswith(NEVER_CALL):
            entry["probe"] = "static-only"             # 有守卫也不动态探测：守卫万一失效有真实副作用
        elif entry["guarded"]:
            entry["probe"] = "dynamic-403"
        else:
            entry["probe"] = "user-facing"
        routes.append(entry)

    owner_scope_calls = []
    for path in sorted((SRC_BACKEND / "app").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"require_owner_scope\(|_require_write_scope\(\)|\b_write_account\(", line) \
                    and not line.lstrip().startswith(("def ", "#", '"""')):
                owner_scope_calls.append({"site": f"{path.relative_to(SRC).as_posix()}:{number}",
                                          "code": line.strip()})
    return {
        "routes": routes,
        "counts": {"total": len(routes),
                   "via_endpoint": sum(r["via_endpoint"] for r in routes),
                   "raw": sum(not r["via_endpoint"] for r in routes),
                   "admin_flag": sum(r["admin_flag"] for r in routes),
                   "in_function_guard": sum(bool(r["guards"]) and not r["admin_flag"] for r in routes),
                   "partial_guard": sum(bool(r["guards"]) and not r["admin_flag"]
                                        and r["guarded_methods"] != r["methods"] for r in routes),
                   "probe": {kind: sum(r["probe"] == kind for r in routes)
                             for kind in ("dynamic-403", "static-only", "user-facing", "not-called")}},
        "raw_routes": [r for r in routes if not r["via_endpoint"]],
        "require_owner_scope_sites": owner_scope_calls,
        "gateway_pools": pools,
    }


def mark_exercised(inventory: dict, calls: list[tuple[str, str]]) -> dict:
    """按演练实际发出的请求，标出每条路由有没有被调到（路径按路由模板匹配，数字段不关心具体值）。"""
    for route in inventory["routes"]:
        pattern = re.sub(r"\\\{rest:path\\\}", ".+", re.escape(route["path"]))
        pattern = re.sub(r"\\\{\w+\\\}", r"[^/]+", pattern)
        matcher = re.compile("^" + pattern + "$")
        route["exercised"] = sorted({method for method, path in calls
                                     if method in route["methods"] and matcher.match(path)})
    return inventory


# ---------------------------------------------------------------- 演练世界
def new_world() -> dict:
    nonce = secrets.token_hex(3)
    hour = time.localtime().tm_hour
    # 每个用户一个唯一标记，出现在他建的所有名字里；cron 落在 3 / 6 / 12 / 18 小时之后，演练期间调度器不会去跑
    return {"nonce": nonce,
            "tags": {u: f"q{u.lower()}{nonce}" for u in USERS},
            "cron": {u: f"{minute} {(hour + offset) % 24} * * *"
                     for u, minute, offset in (("A", 41, 3), ("B", 53, 6), ("C", 17, 12), ("D", 29, 18))},
            "users": {}, "pw": {u: secrets.token_urlsafe(10) + "aA1!" for u in USERS},
            "shared_key": f"shared{nonce}", "gone": {}}


def login(h: Http, world: dict, name: str) -> dict:
    r = h.call("POST", "/api/auth/login", {"username": USERNAMES[name], "password": world["pw"][name]}, actor=name)
    token = r.json.get("token") if isinstance(r.json, dict) else None
    if not token:
        raise RuntimeError(f"{name} 登录失败：{r.brief()}")
    me = h.call("GET", "/api/auth/me", token=token, actor=name).json or {}
    user = world["users"].setdefault(name, {"name": name, "username": USERNAMES[name]})
    user.update({"id": me.get("id"), "role": me.get("role"), "owner_id": me.get("owner_id"), "token": token})
    return user


def as_(h: Http, user: dict, method: str, path: str, body=None) -> Resp:
    return h.call(method, path, body, token=user["token"], actor=user["name"])


def other_tags(world: dict, name: str) -> list[str]:
    return [tag for u, tag in world["tags"].items() if u != name]


def build_user_data(h: Http, rec: Recorder, world: dict, name: str) -> None:
    """以用户身份经真实接口写一份数据：3 个演示账号（2 个能签、1 个签失败）→ 签到 / 流水 / 告警，
    再加任务、自定义平台、代理、网关 Key、抽奖和三类通知。全部是演示凭据（"mock": true），适配器不出网。"""
    fam = "build"
    user, tag = world["users"][name], world["tags"][name]
    data = user.setdefault("data", {})

    def expect(what: str, r: Resp) -> dict:
        rec.check(fam, f"{name} {what}", r.status == 200, actual=r.brief())
        return r.json if isinstance(r.json, dict) else {}

    # 事件开关全开：签失败的告警要真的落一条通知
    groups = (as_(h, user, "GET", "/api/notify/config").json or {}).get("event_groups") or []
    keys = [str(g.get("key") or g.get("id") or g.get("event") or g.get("name") or "")
            for g in groups if isinstance(g, dict)]
    r = as_(h, user, "PUT", "/api/notify/config", {"notify_events": [k for k in keys if k]})
    rec.check(fam, f"{name} 打开全部事件开关", r.status == 200, actual=r.brief())

    def account(label: str, platform: str, cred: dict) -> dict:
        r = as_(h, user, "POST", "/api/accounts", {
            "platform": platform, "alias": f"{name}-{label}-{tag}", "credential_ref": json.dumps(cred),
            "group_name": f"g-{tag}", "tags": [f"t-{tag}"]})
        rec.check(fam, f"{name} 建账号 {label}", r.status == 200 and isinstance(r.json, dict) and "id" in r.json,
                  actual=r.brief())
        return r.json if isinstance(r.json, dict) else {}

    data["acc"] = {"ok1": account("acc-ok1", "doubao", {"mock": True, "points": 100, "signin_points": 10}),
                   "ok2": account("acc-ok2", "minimax", {"mock": True, "points": 200, "signin_points": 5,
                                                         "expire_points": 30}),
                   "fail": account("acc-fail", "doubao", {"mock": True, "fail": True})}
    r = as_(h, user, "POST", "/api/checkins/run")
    results = r.json.get("data") if isinstance(r.json, dict) else None
    rec.check(fam, f"{name} 批量签到只跑自己的 3 个账号（2 成 1 败）",
              r.status == 200 and isinstance(results, list) and len(results) == 3
              and sorted(x.get("result") for x in results) == ["failed", "ok", "ok"], actual=r.brief(220))
    as_(h, user, "POST", "/api/credits/expire-check?notify=false")

    r = expect("建任务", as_(h, user, "POST", "/api/tasks", {
        "name": f"task-{tag}", "cron": world["cron"][name], "adapter_actions": [], "enabled": True}))
    data["task"] = r.get("id")
    expect("手动跑一次任务（生成执行记录）", as_(h, user, "POST", f"/api/tasks/{data['task']}/run"))

    data["plat"] = f"plat{world['nonce']}{name.lower()}"
    template = {"base_url": f"https://{data['plat']}.example.invalid", "headers": {"Authorization": "Bearer {token}"},
                "steps": {"probe": {"method": "GET", "path": "/api/user", "points": "data.quota",
                                    "session": [{"path": "code", "eq": 401}]}}}
    fields = [{"key": "token", "label": f"lbl-{tag}", "secret": True, "required": True}]
    expect("建自定义平台", as_(h, user, "POST", "/api/platforms", {
        "key": data["plat"], "name": f"plat-{tag}", "fields": fields, "template": template}))
    # 同一个平台标识每人各建一个：主键是 (owner_id, key)，同名的两个不该互相覆盖或看到
    expect(f"建同名自定义平台 {world['shared_key']}", as_(h, user, "POST", "/api/platforms", {
        "key": world["shared_key"], "name": f"shared-{tag}", "fields": fields, "template": template}))

    r = expect("建代理（停用状态，不会被用到）", as_(h, user, "POST", "/api/proxies", {
        "label": f"proxy-{tag}", "url": "http://127.0.0.1:9", "enabled": False}))
    data["proxy"] = r.get("id")

    r = as_(h, user, "POST", "/api/gateway/keys", {"label": f"key-{tag}"})
    rec.check(fam, f"{name} 建网关 Key", r.status == 200 and isinstance(r.json, dict) and r.json.get("id"),
              actual=r.brief())
    data["key"] = {"id": r.json.get("id") if isinstance(r.json, dict) else None,
                   "secret": r.json.get("key") if isinstance(r.json, dict) else None}

    r = expect("建抽奖活动", as_(h, user, "POST", "/api/lottery", {
        "name": f"lot-{tag}", "platform": "doubao", "cost_points": 0,
        "prizes": [{"name": "谢谢参与", "weight": 60}, {"name": "+5 积分", "weight": 30}]}))
    data["lottery"] = r.get("id")
    expect("用自己的账号抽一次奖", as_(h, user, "POST",
                                     f"/api/lottery/{data['lottery']}/draw?account_id={data['acc']['ok1'].get('id')}"))

    for path, body in (("/api/notify/test", {"channel": "webhook"}), ("/api/notify/report", {}),
                       ("/api/notify/quota-card", {})):
        expect(f"POST {path}", as_(h, user, "POST", path, body))
    notes = as_(h, user, "GET", "/api/notify").json
    data["notes"] = [n.get("id") for n in notes] if isinstance(notes, list) else []
    rec.check(fam, f"{name} 的通知记录落库（≥ 3 条，带自己的标记）",
              len(data["notes"]) >= 3 and tag in json.dumps(notes, ensure_ascii=False),
              actual=f"{len(data['notes'])} 条")


def read_paths(world: dict, name: str) -> list[str]:
    """以普通用户身份逐个调用的读接口（不含宿主级 / 会出网的）。"""
    data = world["users"][name]["data"]
    acc = data["acc"]["ok1"].get("id", 0)
    q = urllib.parse.urlencode
    return [
        "/api/accounts", "/api/accounts.csv", "/api/accounts/groups", "/api/accounts/trash",
        "/api/accounts/credential-expiry", f"/api/accounts/{acc}", f"/api/accounts/{acc}/points",
        f"/api/accounts/{acc}/credential", f"/api/accounts/{acc}/actions", f"/api/accounts/{acc}/campaigns",
        f"/api/accounts/{acc}/community", f"/api/accounts/{acc}/invites", "/api/qoder/rotation", "/api/actions",
        "/api/checkins", "/api/checkins/daily", "/api/checkins.csv", "/api/credits/ledger", "/api/credits/ledger.csv",
        "/api/credits/expiries", "/api/credits/trend?days=7", "/api/credits/hourly", "/api/credits/daily-audit",
        "/api/credits/composition", f"/api/credits/balance-history?account_id={acc}", "/api/credits/expiry-board",
        "/api/credits/by-platform", "/api/dashboard", "/api/dashboard/todos", "/api/dashboard/platforms",
        "/api/gateway", "/api/gateway/keys", "/api/gateway/usage", "/api/gateway/errors", "/api/gateway/requests",
        "/api/gateway/requests.csv", "/api/gateway/pool-health", "/api/gateway/model-rules", "/api/gateway/pricing",
        "/api/growth/tasks", "/api/growth/travel", "/api/lottery", f"/api/lottery/{data['lottery']}/records",
        "/api/notify", "/api/notify?event=alerts", "/api/notify?event=daily_report", "/api/notify/config",
        "/api/notify/report", "/api/notify/quota-card", "/api/platforms", f"/api/platforms/{data['plat']}",
        f"/api/platforms/{world['shared_key']}", "/api/proxies", "/api/tasks", "/api/tasks/jobs/now",
        "/api/tasks/runs.csv", "/api/tasks/templates", f"/api/tasks/{data['task']}/runs", "/api/task-visualization",
        "/api/qwenwork/task-center", "/api/xiaohuanxiong/task-center", "/api/auth/me",
        f"/api/search?{q({'q': 'checkin'})}", f"/api/search?{q({'q': '签到'})}",
    ]


STATE_PATHS = (("accounts", "/api/accounts"), ("tasks", "/api/tasks"), ("keys", "/api/gateway/keys"),
               ("proxies", "/api/proxies"), ("platforms", "/api/platforms"), ("notify", "/api/notify"))


def user_state(h: Http, user: dict) -> dict:
    """用户自己视角的数据快照（越权写之后拿来比对）。"""
    return {label: as_(h, user, "GET", path).json for label, path in STATE_PATHS}


# ---------------------------------------------------------------- 1. 认证
def phase_bootstrap(h: Http, rec: Recorder, world: dict) -> None:
    fam = "auth"
    rec.check(fam, "健康检查公开", h.call("GET", "/api/health", actor="-").status == 200)
    r = h.call("GET", "/api/auth/config", actor="-")
    rec.check(fam, "实例是 multi 模式且未初始化", r.status == 200 and (r.json or {}).get("auth") == "multi"
              and (r.json or {}).get("initialized") is False, actual=r.brief())
    for method, path in (("GET", "/api/accounts"), ("GET", "/api/admin/users"), ("GET", "/api/notify"),
                         ("GET", "/api/tasks"), ("GET", "/api/search?q=x"), ("GET", "/api/gateway/keys"),
                         ("GET", "/api/backup/plan"), ("POST", "/api/checkins/run"), ("PUT", "/api/notify/config"),
                         ("DELETE", "/api/admin/users/1")):
        r = h.call(method, path, {} if method != "GET" else None, actor="-")
        rec.check(fam, f"未登录 {method} {path} → 401", r.status == 401, actual=r.brief())
    r = h.call("GET", "/api/accounts", token="not-a-real-session-token", actor="-")
    rec.check(fam, "伪造会话令牌 → 401", r.status == 401, actual=r.brief())
    r = h.call("POST", "/api/auth/login", {"username": "nobody", "password": "whatever-pass-1"}, actor="-")
    rec.check(fam, "不存在的用户登录 → 403", r.status == 403, actual=r.brief())
    r = h.call("POST", "/api/auth/register", {"username": "sneaky", "password": "Sneaky@12345"}, actor="-")
    rec.check(fam, "未开放注册时注册 → 403", r.status == 403, actual=r.brief())
    r = h.call("POST", "/api/auth/login", {"username": USERNAMES["D"], "password": world["pw"]["D"]},
               headers={"Origin": "http://evil.example"}, actor="-")
    rec.check("authz", "写请求带外站 Origin → 403", r.status == 403, actual=r.brief())

    r = h.call("POST", "/api/auth/init", {"username": USERNAMES["D"], "password": world["pw"]["D"]}, actor="D")
    rec.check(fam, "初始化首位管理员", r.status == 200 and isinstance(r.json, dict)
              and (r.json.get("user") or {}).get("role") == "admin", actual=r.brief())
    r = h.call("POST", "/api/auth/init", {"username": "admin2", "password": world["pw"]["D"]}, actor="-")
    rec.check(fam, "重复初始化 → 409", r.status == 409, actual=r.brief())
    login(h, world, "D")
    for name in ("A", "B"):
        r = as_(h, world["users"]["D"], "POST", "/api/admin/users",
                {"username": USERNAMES[name], "password": world["pw"][name], "role": "user"})
        rec.check(fam, f"管理员建普通用户 {name}（归属 = 自己的 id）",
                  r.status == 200 and isinstance(r.json, dict) and r.json.get("role") == "user"
                  and r.json.get("owner_id") == r.json.get("id"), actual=r.brief())
        user = login(h, world, name)
        rec.check(fam, f"{name} 登录后角色是普通用户、会话归属是自己",
                  user["role"] == "user" and user["owner_id"] == user["id"],
                  actual=brief_json({k: user[k] for k in ("id", "role", "owner_id")}))


# ---------------------------------------------------------------- 1b. 角色守卫
def phase_admin_gate(h: Http, rec: Recorder, world: dict, inventory: dict) -> None:
    """普通用户访问管理员接口必须 403。只动态探测「空请求体、守卫失效也没副作用」的那批；其余只做静态核对。"""
    fam = "role"
    r = as_(h, world["users"]["A"], "GET", "/api/admin/settings")
    rec.check(fam, "对照：普通用户读管理员设置 → 403", r.status == 403, actual=r.brief())
    dynamic = [route for route in inventory["routes"] if route["probe"] == "dynamic-403"]
    for route in dynamic:
        for method in route["guarded_methods"]:
            if method not in ("GET", "POST", "PUT", "DELETE"):
                continue
            path = re.sub(r"\{(\w+)(?::path)?\}", "999999", route["path"])
            if path == "/api/import/scan":
                path += "?platform=zzz-not-a-platform"      # 守卫万一失效：未知平台先 422，不会去读本机客户端
            for name in ("A", "B"):
                r = as_(h, world["users"][name], method, path, None if method == "GET" else {})
                rec.check(fam, f"{name} {method} {path} → 403", r.status == 403, actual=r.brief())
        # 同一条路由上没受管的 GET：本来就对普通用户开放，返回里不能带别人的数据
        for method in route["methods"]:
            if method in route["guarded_methods"] or method != "GET" or "{" in route["path"]:
                continue
            r = as_(h, world["users"]["A"], "GET", route["path"])
            rec.check(fam, f"A GET {route['path']}（读对普通用户开放）不含别人的数据",
                      r.status == 200 and not r.found(world["tags"]["B"]), actual=r.brief(200))
    static = [route for route in inventory["routes"] if route["probe"] == "static-only"]
    for route in static:
        rec.check(fam, f"静态核对：{','.join(route['methods'])} {route['path']} 带管理员守卫（未调用）",
                  route["guarded"], actual=f"admin_flag={route['admin_flag']} guards={route['guards']} "
                                           f"handler={route['handler']}")
    rec.note(f"管理员接口：动态探测 {len(dynamic)} 条路由（各以 A、B 两个普通用户身份）；"
             f"静态核对 {len(static)} 条宿主级 / 本机相关路由（守卫失效会有真实副作用，不调用）")


# ---------------------------------------------------------------- 2. 各写一份数据
def phase_build(h: Http, rec: Recorder, world: dict) -> None:
    for name in ("A", "B"):
        build_user_data(h, rec, world, name)
    admin, tag = world["users"]["D"], world["tags"]["D"]
    r = as_(h, admin, "POST", "/api/accounts", {"platform": "doubao", "alias": f"D-acc-ok1-{tag}",
                                                "credential_ref": json.dumps({"mock": True, "points": 50})})
    rec.check("build", "D 建账号", r.status == 200 and isinstance(r.json, dict) and "id" in r.json, actual=r.brief())
    acc = r.json.get("id") if isinstance(r.json, dict) else None
    as_(h, admin, "POST", f"/api/checkins/run?account_id={acc}")       # 管理员读全部：批量签到要显式限定自己的账号
    task = as_(h, admin, "POST", "/api/tasks", {"name": f"task-{tag}", "cron": world["cron"]["D"], "adapter_actions": []})
    rec.check("build", "D 建任务", task.status == 200, actual=task.brief())
    r = as_(h, admin, "POST", "/api/notify/report", {})                # 日报正文里有 D 自己的账号别名 → 通知里带 D 的标记
    rec.check("build", "D 生成一份日报通知", r.status == 200, actual=r.brief())
    admin["data"] = {"acc": {"ok1": {"id": acc}},
                     "task": task.json.get("id") if isinstance(task.json, dict) else None}


# ---------------------------------------------------------------- 3. 交叉读
def phase_read(h: Http, rec: Recorder, world: dict) -> None:
    fam = "read"
    for name in ("A", "B"):
        user = world["users"][name]
        foreign = other_tags(world, name)
        foreign_accounts = [str(world["users"][o]["data"]["acc"][k]["id"])
                            for o in ("A", "B", "D") if o != name for k in world["users"][o]["data"]["acc"]]
        foreign_jobs = [f"task_{world['users'][o]['data']['task']}" for o in ("A", "B", "D") if o != name]
        for path in read_paths(world, name):
            r = as_(h, user, "GET", path)
            if path == "/api/tasks/jobs/now":                  # 作业 id 精确比对（task_1 是 task_10 的子串，不能按文本搜）
                jobs = {str(job.get("id")) for job in (r.json or {}).get("jobs") or []}
                hit = sorted(jobs & set(foreign_jobs))
            else:
                hit = r.found(*foreign)
            if hit and r.status == 200 and path in SHARED_PATHS:
                rec.known("shared", f"{name} GET {path} 看得到别人的数据（既定设计：全平台共享）",
                          why=SHARED_PATHS[path], actual=r.brief(160))
            else:
                rec.check(fam, f"{name} GET {path}", r.status == 200 and not hit,
                          expected="200，且不含其他用户的标记 / 任务作业",
                          actual="" if (r.status == 200 and not hit) else f"{r.brief(120)}｜命中 {hit}")
        for acc_id in foreign_accounts:
            r = as_(h, user, "GET", f"/api/accounts/{acc_id}")
            rec.check(fam, f"{name} 读别人的账号 id={acc_id} → 404", r.status == 404, actual=r.brief())
    admin, tags = world["users"]["D"], world["tags"]
    # 对照组：标记检测本身要灵（管理员读全部；但通知正文只列没签成的账号、自定义平台管理员也只看自己的）
    for path, want in (("/api/accounts", ("A", "B", "D")), ("/api/tasks", ("A", "B", "D")),
                       ("/api/notify", ("A", "B")), ("/api/proxies", ("A", "B")), ("/api/gateway/keys", ("A", "B"))):
        r = as_(h, admin, "GET", path)
        hit = r.found(*(tags[n] for n in want))
        rec.check(fam, f"对照组：D GET {path} 能看到 {' / '.join(want)} 的标记", r.status == 200 and len(hit) == len(want),
                  expected="标记检测本身在工作：管理员读全部",
                  actual="" if len(hit) == len(want) else f"{r.brief(120)}｜只看到 {hit}")
    own = {n: as_(h, world["users"][n], "GET", "/api/platforms").found(tags[n]) for n in ("A", "B")}
    rec.check(fam, "对照组：A / B 读 /api/platforms 各自看得到自己的标记", own == {"A": [tags["A"]], "B": [tags["B"]]},
              expected="自定义平台只看自己名下的（管理员也是）", actual=json.dumps(own))
    for path in ("/api/checkins", "/api/credits/ledger"):
        rows = {n: as_(h, world["users"][n], "GET", path).json for n in ("A", "B", "D")}
        sizes = {n: len(v) if isinstance(v, list) else -1 for n, v in rows.items()}
        rec.check(fam, f"对照组：D GET {path} 的行数不少于 A + B 之和（管理员读全部）",
                  sizes["A"] > 0 and sizes["B"] > 0 and sizes["D"] >= sizes["A"] + sizes["B"],
                  expected="管理员读全部", actual=json.dumps(sizes))


# ---------------------------------------------------------------- 4. 越权写
FILTERED_LISTS = ("/api/gateway/requests?account_id=", "/api/credits/balance-history?account_id=",
                  "/api/checkins?account_id=")
# 别人的 id 被当成「不存在」处理掉：200 但什么都没做、响应里不带对方数据，也算挡住了（B 的数据前后一致另有比对）
NOOP_OK = ("/api/checkins/run?account_id=", "/api/accounts/batch")


def phase_idor(h: Http, rec: Recorder, world: dict) -> None:
    """A 拿 B 的 id 去读 / 改 / 删 / 跑：全部要被挡，B 的数据前后一致。"""
    fam = "idor"
    a, b = world["users"]["A"], world["users"]["B"]
    da, data_b = a["data"], b["data"]
    b_accounts = [data_b["acc"][k]["id"] for k in data_b["acc"]]
    b_main, tag_b, a_ok1 = b_accounts[0], world["tags"]["B"], da["acc"]["ok1"]["id"]
    templates = as_(h, a, "GET", "/api/tasks/templates").json
    template_key = (templates[0].get("key") if isinstance(templates, list) and templates
                    and isinstance(templates[0], dict) else "none")
    before = user_state(h, b)
    attempts = [
        ("GET", f"/api/accounts/{b_main}", None), ("PUT", f"/api/accounts/{b_main}", {"alias": "hacked-by-A"}),
        ("DELETE", f"/api/accounts/{b_main}", None), ("POST", f"/api/accounts/{b_main}/probe", {}),
        ("POST", f"/api/accounts/{b_main}/refresh", {}), ("GET", f"/api/accounts/{b_main}/points", None),
        ("GET", f"/api/accounts/{b_main}/credential", None), ("GET", f"/api/accounts/{b_main}/actions", None),
        ("POST", f"/api/accounts/{b_main}/actions/run", {"action": "checkin"}),
        ("POST", f"/api/checkins/run?account_id={b_main}", {}),
        ("POST", "/api/accounts/batch", {"ids": b_accounts, "action": "delete"}),
        ("POST", f"/api/accounts/trash/{b_main}/restore", {}), ("POST", f"/api/accounts/trash/{b_main}/purge", {}),
        ("PUT", f"/api/accounts/{a_ok1}", {"proxy_id": data_b["proxy"]}),
        ("GET", f"/api/tasks/{data_b['task']}", None), ("PUT", f"/api/tasks/{data_b['task']}", {"name": "hacked-by-A"}),
        ("DELETE", f"/api/tasks/{data_b['task']}", None), ("POST", f"/api/tasks/{data_b['task']}/run", {}),
        ("POST", f"/api/tasks/{data_b['task']}/run-stream", {}), ("DELETE", f"/api/tasks/{data_b['task']}/retry", None),
        ("GET", f"/api/tasks/{data_b['task']}/runs", None),
        ("POST", f"/api/tasks/templates/{template_key}", {"account_id": b_main}),
        ("PUT", f"/api/gateway/keys/{data_b['key']['id']}", {"label": "hacked-by-A"}),
        ("DELETE", f"/api/gateway/keys/{data_b['key']['id']}", None),
        ("PUT", f"/api/proxies/{data_b['proxy']}", {"label": "hacked-by-A"}),
        ("DELETE", f"/api/proxies/{data_b['proxy']}", None), ("POST", f"/api/proxies/{data_b['proxy']}/test", {}),
        ("GET", f"/api/platforms/{data_b['plat']}", None), ("PUT", f"/api/platforms/{data_b['plat']}", {"name": "hacked-by-A"}),
        ("DELETE", f"/api/platforms/{data_b['plat']}", None),
        ("POST", f"/api/platforms/{data_b['plat']}/test", {"credential": "{}"}),
        ("POST", "/api/notify/resend", {"id": data_b["notes"][0] if data_b["notes"] else 999999}),
        ("POST", f"/api/lottery/{da['lottery']}/draw?account_id={b_main}", {}),
        ("GET", f"/api/lottery/{da['lottery']}/status?account_id={b_main}", None),
        ("POST", f"/api/gateway/pool-health/{b_main}/revive", {}),
        ("GET", f"/api/gateway/requests?account_id={b_main}", None),
        ("GET", f"/api/credits/balance-history?account_id={b_main}", None),
        ("GET", f"/api/checkins?account_id={b_main}", None),
    ]
    for method, path, body in attempts:
        r = as_(h, a, method, path, body)
        if path.startswith(FILTERED_LISTS + NOOP_OK):
            ok, expected = r.status in (200, 403, 404, 422) and not r.found(tag_b), "200 且不含 B 的数据（或 403 / 404）"
        else:
            ok, expected = r.status in (403, 404, 422), "403 / 404 / 422"
        rec.check(fam, f"A {method} {path}", ok, expected=expected, actual=r.brief())
    r = as_(h, a, "POST", "/api/accounts/batch", {"ids": [a_ok1, b_main], "action": "disable"})
    items = r.json.get("data") if isinstance(r.json, dict) else None
    own = next((x for x in (items or []) if x.get("id") == a_ok1), {})
    theirs = next((x for x in (items or []) if x.get("id") == b_main), {})
    rec.check(fam, "A 的混合批次只处理了自己的账号", r.status == 200 and own.get("ok") is True
              and theirs.get("ok") is False and not r.found(tag_b), actual=r.brief(260))
    as_(h, a, "PUT", f"/api/accounts/{a_ok1}", {"status": "active"})
    after = user_state(h, b)
    rec.check(fam, "以上越权尝试后 B 的数据逐字节未变",
              json.dumps(before, sort_keys=True, ensure_ascii=False) == json.dumps(after, sort_keys=True, ensure_ascii=False),
              evidence={"before_sha256": sha256(json.dumps(before, sort_keys=True, ensure_ascii=False).encode()),
                        "after_sha256": sha256(json.dumps(after, sort_keys=True, ensure_ascii=False).encode())})


# ---------------------------------------------------------------- 5. 导出
def phase_export(h: Http, rec: Recorder, world: dict) -> None:
    fam = "export"
    a, admin = world["users"]["A"], world["users"]["D"]
    foreign = other_tags(world, "A")
    for path in ("/api/accounts.csv", "/api/checkins.csv", "/api/credits/ledger.csv", "/api/tasks/runs.csv",
                 "/api/gateway/requests.csv"):
        r = as_(h, a, "GET", path)
        rec.check(fam, f"A GET {path} 不含别人的数据", r.status == 200 and not r.found(*foreign), actual=r.brief())
    total = len(as_(h, admin, "GET", "/api/accounts").json or [])
    plan = as_(h, admin, "GET", "/api/backup/plan?include_credentials=0")
    rec.check(fam, f"对照组：D 的导出预览覆盖全库 {total} 个账号",
              plan.status == 200 and isinstance(plan.json, dict)
              and (plan.json.get("data") or {}).get("accounts") == total, actual=plan.brief(220))
    passphrase = "drill-passphrase-" + world["nonce"]
    exported = as_(h, admin, "POST", "/api/backup/export", {"passphrase": passphrase, "include_credentials": True})
    envelope = exported.json.get("data", {}).get("file") if isinstance(exported.json, dict) else None
    preview = as_(h, admin, "POST", "/api/backup/preview", {"file": envelope, "passphrase": passphrase})
    rec.check(fam, "对照组：D 导出再预览，账号数等于全库",
              exported.status == 200 and isinstance(preview.json, dict)
              and (preview.json.get("data") or {}).get("accounts") == total, actual=preview.brief(220))
    rec.note(f"管理员的备份导出覆盖全库（{total} 个账号，含全部用户的凭据与设置）：宿主级备份只有管理员能做；"
             "多租户部署时要清楚管理员拿得到所有用户的数据")


# ---------------------------------------------------------------- 6. 全局搜索
def phase_search(h: Http, rec: Recorder, world: dict) -> None:
    fam = "search"
    for name, other in (("A", "B"), ("B", "A")):
        user, tag = world["users"][name], world["tags"][other]
        data = world["users"][other]["data"]
        foreign = {"accounts": {acc.get("id") for acc in data["acc"].values()},
                   "tasks": {data["task"]}, "notifications": set(data["notes"])}

        def foreign_rows(groups: dict) -> list[str]:
            """结果各组里属于对方的行（按分组比 id：任务 id 和通知 id 是两套编号，不能混在一起比）。"""
            return sorted(f"{group}#{item.get('id')}" for group, ids in foreign.items()
                          for item in (groups.get(group) or []) if isinstance(item, dict) and item.get("id") in ids)

        needles = {"对方账号别名": f"{other}-acc-fail-{tag}", "对方任务 cron": world["cron"][other],
                   "对方任务名": f"task-{tag}", "通用词 checkin": "checkin", "通用词 签到": "签到", "通用词 webhook": "webhook"}
        for label, needle in needles.items():
            r = as_(h, user, "GET", f"/api/search?{urllib.parse.urlencode({'q': needle, 'limit': 20})}")
            # 两道比对：结果各组的文本里没有对方的标记；账号 / 任务 / 通知各组里没有对方的行。
            # 响应会原样回显查询词（"q": "task-<对方的标记>"），所以先把 q 去掉；通知正文不随结果返回，
            # 只看文本会漏掉「把对方的通知行给了出来」这种情况，所以还要按 id 比。
            groups = {k: v for k, v in (r.json or {}).items() if k != "q"}
            hit, leaked = foreign_rows(groups), tag in json.dumps(groups, ensure_ascii=False)
            rec.check(fam, f"{name} 搜索「{label}」不出现 {other} 的数据", r.status == 200 and not leaked and not hit,
                      actual="" if not (leaked or hit) else
                      f"对方的行 {hit}｜{short(json.dumps(groups, ensure_ascii=False), 320)}")
        r = as_(h, user, "GET", f"/api/search?{urllib.parse.urlencode({'q': 'checkin', 'limit': 20})}")
        hit = foreign_rows({k: v for k, v in (r.json or {}).items() if k != "q"})
        rec.check(fam, f"{name} 搜索结果里的账号 / 任务 / 通知 id 都不是 {other} 的", not hit, actual=f"命中 {hit}")


# ---------------------------------------------------------------- 7. 设置
def phase_settings(h: Http, rec: Recorder, world: dict) -> None:
    fam = "settings"
    a, admin = world["users"]["A"], world["users"]["D"]
    nonce, secret_a = world["nonce"], f"leak-{world['nonce']}"
    device_keys = ("auto_backup_time", "credential_patrol_hours", "proxy_group_cooldown_minutes")

    def config(name: str) -> dict:
        return as_(h, world["users"][name], "GET", "/api/notify/config").json or {}

    before = {name: config(name) for name in ("A", "B", "D")}
    r = as_(h, a, "PUT", "/api/notify/config", {
        "daily_report_time": "07:11", "smtp_user": f"alice-{nonce}@example.com", "inbound_secret": secret_a,
        **{key: value for key, value in (("auto_backup_time", "05:55"), ("credential_patrol_hours", 9),
                                         ("proxy_group_cooldown_minutes", 77))}})
    rec.check(fam, "A 保存通知设置（自己的键 + 夹带整台设备的键）", r.status == 200, actual=r.brief())
    after = {name: config(name) for name in ("A", "B", "D")}
    rec.check(fam, "A 读回自己保存的用户级设置",
              after["A"].get("daily_report_time") == "07:11"
              and after["A"].get("smtp_user") == f"alice-{nonce}@example.com", actual=brief_json(after["A"]))
    rec.check(fam, "B 的用户级设置没有跟着变",
              after["B"].get("daily_report_time") == before["B"].get("daily_report_time")
              and nonce not in json.dumps(after["B"]), actual=brief_json(after["B"]))
    for name in ("B", "D"):
        changed = [key for key in device_keys if after[name].get(key) != before[name].get(key)]
        rec.check(fam, f"{name} 看到的整台设备设置没被 A 改掉",
                  not changed and secret_a not in json.dumps(after[name]),
                  actual=f"变化的键 {changed}｜{brief_json(after[name])}")
    r = as_(h, admin, "PUT", "/api/notify/config", {"auto_backup_time": "04:44"})
    rec.check(fam, "D 改整台设备的设置", r.status == 200, actual=r.brief())
    seen = {name: config(name).get("auto_backup_time") for name in ("A", "B", "D")}
    rec.check(fam, "D 改完后 A / B / D 都看到新的全局值", set(seen.values()) == {"04:44"}, actual=json.dumps(seen))
    r = as_(h, world["users"]["B"], "PUT", "/api/notify/config", {"expire_warn_days": 3, "expire_critical_days": 10})
    rec.check(fam, "B 保存非法阈值 → 422", r.status == 422, actual=r.brief())


# ---------------------------------------------------------------- 8. 网关
def phase_gateway(h: Http, rec: Recorder, world: dict, inventory: dict) -> None:
    """网关只认 Key。无 Key 401；A 的 Key 用不到 B 的账号池。
    不发任何会打到上游的请求：B 带令牌的账号只用来让自己的候选非空，A 的 Key 请求时选不到号、直接被拒。
    假令牌账号用完立刻删除并从回收站清掉，后台作业（凭据巡视 / 网关测活）碰不到它。"""
    fam = "gateway"
    a, b, admin = world["users"]["A"], world["users"]["B"], world["users"]["D"]
    key_a, key_b = a["data"]["key"]["secret"], b["data"]["key"]["secret"]
    r = as_(h, admin, "PUT", "/api/gateway", {"gateway_enabled": True})
    rec.check(fam, "D 打开网关", r.status == 200, actual=r.brief())
    models = "/gateway/v1/models"

    def listed(key: str, actor: str) -> set:
        r = h.call("GET", models, token=key, actor=actor)
        data = r.json.get("data") if isinstance(r.json, dict) else None
        return {m.get("id") for m in (data or []) if isinstance(m, dict)}

    for label, token in (("无 Key", None), ("伪造 Key", "sk-not-a-key"), ("拿面板会话令牌当 Key", a["token"])):
        r = h.call("GET", models, token=token, actor=label)
        rec.check(fam, f"{label} → 401", r.status == 401, actual=r.brief())
    for name, key in (("A", key_a), ("B", key_b)):
        rec.check(fam, f"{name} 自己的 Key 能列模型", bool(listed(key, name)), actual="")
    listed_pools = [m.get("id") for m in (h.call("GET", models, token=key_a, actor="A").json or {}).get("data") or []
                    if isinstance(m, dict) and m.get("owned_by") == m.get("id") and "/" not in str(m.get("id"))]
    # 只拿令牌型上游做差分：Cookie 型（百度搭子等）的候选要看 Cookie，假令牌不算候选
    token_pools = [name for name in listed_pools if (inventory.get("gateway_pools") or {}).get(name) == "token"]
    pool = token_pools[0] if token_pools else ""
    if not pool:
        rec.note("这个实例的网关没有令牌型的池，账号池差分跳过")
        return
    tag_b, fake = world["tags"]["B"], f"FAKE-{world['nonce']}"
    r = as_(h, b, "POST", "/api/accounts", {"platform": pool, "alias": f"B-gw-{tag_b}",
                                            "credential_ref": json.dumps({"access_token": fake})})
    gw_account = r.json.get("id") if isinstance(r.json, dict) else None
    rec.check(fam, f"B 在池 {pool} 放一个带（假）令牌的账号", r.status == 200 and gw_account, actual=r.brief())
    ids = {"A": listed(key_a, "A"), "B": listed(key_b, "B")}
    rec.check(fam, f"B 的 Key 列得出 {pool}/default（池里有他的候选账号），A 的列不出",
              f"{pool}/default" in ids["B"] and f"{pool}/default" not in ids["A"],
              actual=f"A: {sorted(i for i in ids['A'] if str(i).startswith(pool))}｜"
                     f"B: {sorted(i for i in ids['B'] if str(i).startswith(pool))}")
    r = h.call("POST", "/gateway/v1/chat/completions",
               {"model": f"{pool}/default", "messages": [{"role": "user", "content": "ping"}]}, token=key_a, actor="A")
    rec.check(fam, "A 的 Key 请求只有 B 有账号的池 → 被拒（选不到号，不会打到上游）", r.status != 200, actual=r.brief())
    r = as_(h, a, "GET", "/api/gateway/pool-health")
    rec.check(fam, "A 的池健康里没有 B 的网关账号", r.status == 200 and tag_b not in r.text, actual=r.brief(200))
    # ---- 收尾：这个账号不许留在库里
    r = as_(h, b, "DELETE", f"/api/accounts/{gw_account}")
    p = as_(h, b, "POST", f"/api/accounts/trash/{gw_account}/purge", {})
    gone = f"B-gw-{tag_b}" not in as_(h, b, "GET", "/api/accounts").text
    rec.check(fam, "假令牌账号已删除并清出回收站", r.status == 200 and p.status == 200 and gone,
              actual=f"DELETE {r.status}｜purge {p.status}｜还在列表里: {not gone}")


# ---------------------------------------------------------------- 8b. 生命周期
def phase_lifecycle(h: Http, rec: Recorder, world: dict) -> None:
    fam = "lifecycle"
    admin, a, b = world["users"]["D"], world["users"]["A"], world["users"]["B"]
    # ---- C：建用户、写数据、停用 / 启用、重置密码
    r = as_(h, admin, "POST", "/api/admin/users",
            {"username": USERNAMES["C"], "password": world["pw"]["C"], "role": "user"})
    rec.check(fam, "D 建用户 C", r.status == 200, actual=r.brief())
    login(h, world, "C")
    build_user_data(h, rec, world, "C")
    c = world["users"]["C"]
    c_id = c["id"]
    r = as_(h, admin, "PUT", f"/api/admin/users/{c_id}", {"disabled": True})
    rec.check(fam, "D 停用 C", r.status == 200, actual=r.brief())
    r = h.call("GET", "/api/auth/me", token=c["token"], actor="C")
    rec.check(fam, "停用后 C 的旧会话立即失效（401）", r.status == 401, actual=r.brief())
    r = h.call("POST", "/api/auth/login", {"username": USERNAMES["C"], "password": world["pw"]["C"]}, actor="C")
    rec.check(fam, "停用期间 C 登录被拒（403）", r.status == 403, actual=r.brief())
    as_(h, admin, "PUT", f"/api/admin/users/{c_id}", {"disabled": False})
    c = login(h, world, "C")
    rec.check(fam, "启用后 C 能重新登录", c["role"] == "user",
              actual=brief_json({k: c[k] for k in ("id", "role", "owner_id")}))
    stale = c["token"]
    world["pw"]["C"] = secrets.token_urlsafe(10) + "aA1!"
    r = as_(h, admin, "PUT", f"/api/admin/users/{c_id}", {"password": world["pw"]["C"]})
    rec.check(fam, "D 重置 C 的密码", r.status == 200, actual=r.brief())
    r = h.call("GET", "/api/auth/me", token=stale, actor="C")
    rec.check(fam, "重置密码后 C 的旧会话失效（401）", r.status == 401, actual=r.brief())
    # ---- 删除 C（keep）：数据保留成孤儿，只有管理员看得到，可以转交
    stale = login(h, world, "C")["token"]
    r = as_(h, admin, "DELETE", f"/api/admin/users/{c_id}?mode=keep")
    rec.check(fam, "D 删除 C（keep：数据保留）", r.status == 200, actual=r.brief())
    world["gone"]["C"] = c_id
    r = h.call("GET", "/api/auth/me", token=stale, actor="C")
    rec.check(fam, "删除后 C 的会话失效（401）", r.status == 401, actual=r.brief())
    ids = {u.get("id") for u in (as_(h, admin, "GET", "/api/admin/users").json or [])}
    rec.check(fam, "用户列表里没有 C 了", c_id not in ids, actual=str(sorted(ids)))
    r = as_(h, a, "GET", "/api/accounts")
    rec.check(fam, "keep 之后 A 看不到 C 的账号", world["tags"]["C"] not in r.text, actual=r.brief(160))
    orphans = as_(h, admin, "GET", "/api/admin/orphans").json or []
    rec.check(fam, "管理员看得到 C 留下的孤儿数据", any(o.get("owner_id") == c_id for o in orphans),
              actual=brief_json(orphans))
    r = as_(h, admin, "POST", "/api/admin/orphans/0/transfer", {"to_user_id": a["id"]})
    rec.check(fam, "owner=0 的全局数据不能当孤儿转走（422）", r.status == 422, actual=r.brief())
    r = as_(h, admin, "POST", f"/api/admin/orphans/{c_id}/transfer", {"to_user_id": a["id"]})
    rec.check(fam, "把 C 的孤儿数据转给 A", r.status == 200, actual=r.brief())
    world["transfer_summary"] = r.json if isinstance(r.json, dict) else {}
    r = as_(h, a, "GET", "/api/accounts")
    rec.check(fam, "转交后 A 看得到 C 的账号", world["tags"]["C"] in r.text, actual=r.brief(160))
    r = as_(h, b, "GET", "/api/accounts")
    rec.check(fam, "转交后 B 仍然看不到 C 的账号", world["tags"]["C"] not in r.text, actual=r.brief(160))
    orphans = as_(h, admin, "GET", "/api/admin/orphans").json or []
    rec.check(fam, "转交后孤儿列表里没有 C 了", not any(o.get("owner_id") == c_id for o in orphans),
              actual=brief_json(orphans))
    # ---- 开放注册：注册出来的是普通用户
    as_(h, admin, "PUT", "/api/admin/settings", {"registration_enabled": True})
    reg_name = f"reg-{world['nonce']}"
    r = h.call("POST", "/api/auth/register", {"username": reg_name, "password": world["pw"]["C"]}, actor="-")
    rec.check(fam, "开放注册后能注册，且只是普通用户",
              r.status == 200 and isinstance(r.json, dict) and (r.json.get("user") or {}).get("role") == "user",
              actual=r.brief())
    r = h.call("POST", "/api/auth/login", {"username": reg_name, "password": world["pw"]["C"]}, actor="reg")
    reg_token = r.json.get("token") if isinstance(r.json, dict) else None
    me = (h.call("GET", "/api/auth/me", token=reg_token, actor="reg").json or {}) if reg_token else {}
    rec.check(fam, "注册用户的归属是自己", me.get("role") == "user" and me.get("owner_id") == me.get("id"),
              actual=brief_json(me))
    r = h.call("GET", "/api/admin/users", token=reg_token, actor="reg")
    rec.check(fam, "注册用户读管理员接口 → 403", r.status == 403, actual=r.brief())
    as_(h, admin, "PUT", "/api/admin/settings", {"registration_enabled": False})
    r = h.call("POST", "/api/auth/register", {"username": reg_name + "x", "password": world["pw"]["C"]}, actor="-")
    rec.check(fam, "关掉注册后注册 → 403", r.status == 403, actual=r.brief())
    if me.get("id"):
        as_(h, admin, "DELETE", f"/api/admin/users/{me['id']}?mode=purge")
        world["gone"]["reg"] = me["id"]
    # ---- 提权
    r = as_(h, a, "PUT", f"/api/admin/users/{a['id']}", {"role": "admin"})
    rec.check(fam, "A 把自己改成管理员 → 403", r.status == 403, actual=r.brief())
    r = as_(h, a, "GET", "/api/auth/me")
    rec.check(fam, "A 仍是普通用户", (r.json or {}).get("role") == "user", actual=r.brief())
    # ---- 删除 B（purge）：数据一并清掉
    seen = {"accounts": len(as_(h, b, "GET", "/api/accounts").json or []),
            "tasks": len(as_(h, b, "GET", "/api/tasks").json or []),
            "notifications": len(as_(h, b, "GET", "/api/notify").json or [])}
    r = as_(h, admin, "DELETE", f"/api/admin/users/{b['id']}?mode=purge")
    rec.check(fam, "D 删除 B（purge：数据一并清掉）", r.status == 200, actual=r.brief())
    world["gone"]["B"] = b["id"]
    summary = r.json.get("summary") if isinstance(r.json, dict) else None
    world["purge_b_summary"] = summary or {}
    rec.check(fam, "purge 报告的逐表计数等于 B 删前自己看到的条数",
              isinstance(summary, dict) and all(summary.get(k) == v for k, v in seen.items()),
              actual=f"B 删前看到 {seen}｜purge 报告 {brief_json(summary, 400)}")
    r = h.call("GET", "/api/auth/me", token=b["token"], actor="B")
    rec.check(fam, "purge 后 B 的会话失效（401）", r.status == 401, actual=r.brief())
    orphans = as_(h, admin, "GET", "/api/admin/orphans").json or []
    rec.check(fam, "purge 后孤儿列表里没有 B", not any(o.get("owner_id") == b["id"] for o in orphans),
              actual=brief_json(orphans))
    audit = as_(h, admin, "GET", "/api/admin/audit?limit=200").json
    audit_text = json.dumps(audit, ensure_ascii=False)
    rec.check(fam, "对照组：审计日志里有建用户 / 删用户的记录",
              "user.create" in audit_text and "user.delete" in audit_text, actual=brief_json(audit, 300))


# ---------------------------------------------------------------- 9. 数据库归属普查（只读副本）
LABEL_COLS = ("id", "name", "alias", "key", "label")


def db_census(db_path: Path, world: dict) -> dict:
    con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        tags = world["tags"]
        by_id = {user["id"]: name for name, user in world["users"].items() if user.get("id")}
        owner_tag = {owner: tags[name] for owner, name in by_id.items()}
        gone = {owner_id: name for name, owner_id in world.get("gone", {}).items()}
        # 允许出现别人标记的行：C 的数据在生命周期阶段转给了 A；管理员（读全部）自己的日报本来就会列出所有人的账号
        admin = world["users"].get("D") or {}
        allowed = {world["users"]["A"]["id"]: {tags["A"], tags["C"]}}
        if admin.get("id"):
            allowed[admin["id"]] = set(tags.values())
        tables = [row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        columns = {table: [row["name"] for row in con.execute(f"PRAGMA table_info({table})")] for table in tables}
        out = {"users": [dict(row) for row in con.execute(
                    "SELECT id, username, role, owner_id, disabled FROM users ORDER BY id")],
               "tables": {}, "orphan_owners": {}, "deleted_owner_rows": {}, "cross_tags": [], "shared_rows": [],
               "fk_owner_mismatch": [], "zero_owner_samples": {}, "shared_lottery_leftovers": []}
        for table in tables:
            cols = columns[table]
            info = {"rows": con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]}
            if "owner_id" in cols:
                info["by_owner"] = {str(row[0]): row[1] for row in con.execute(
                    f"SELECT owner_id, COUNT(*) FROM {table} GROUP BY owner_id ORDER BY owner_id")}
                samples = [{k: row[k] for k in LABEL_COLS if k in cols}
                           for row in con.execute(f"SELECT * FROM {table} WHERE owner_id = 0 LIMIT 5")]
                if samples:
                    out["zero_owner_samples"][table] = samples
                for row in con.execute(f"SELECT * FROM {table}"):
                    owner = row["owner_id"]
                    if owner in gone:
                        out["deleted_owner_rows"].setdefault(f"{gone[owner]}(owner_id={owner})", set()).add(table)
                    elif owner and owner not in owner_tag:
                        out["orphan_owners"].setdefault(str(owner), set()).add(table)
                    text = " ".join(str(value) for value in row if isinstance(value, str))
                    bucket = out["shared_rows"] if table in SHARED_TABLES else out["cross_tags"]
                    for other, other_tag in owner_tag.items():
                        if other != owner and other_tag in text and other_tag not in allowed.get(owner, set()):
                            bucket.append({"table": table, "owner_id": owner, "tag_of": by_id.get(other, "?"),
                                           "row": {k: row[k] for k in LABEL_COLS if k in cols}})
            out["tables"][table] = info
        # 子表行必须和父账号 / 父任务 / Key / 用户同一个 owner
        children = [t for t in tables if t != "accounts" and "owner_id" in columns[t] and "account_id" in columns[t]]
        pairs = [(t, "account_id", "accounts") for t in children]
        pairs += [(c, col, p) for c, col, p in (("task_runs", "task_id", "tasks"),
                                                ("gateway_usage", "key_id", "gateway_keys"))
                  if c in tables and "owner_id" in columns[c] and col in columns[c]]
        for child, col, parent in pairs:
            for row in con.execute(f"SELECT c.id, c.owner_id, p.owner_id AS parent_owner FROM {child} c "
                                   f"JOIN {parent} p ON p.id = c.{col} WHERE c.owner_id != p.owner_id"):
                out["fk_owner_mismatch"].append({"table": child, "id": row["id"], "owner_id": row["owner_id"],
                                                  "parent_owner": row["parent_owner"]})
        for row in con.execute("SELECT s.id, s.owner_id, u.owner_id AS parent_owner FROM sessions s "
                               "JOIN users u ON u.id = s.user_id WHERE s.owner_id != u.owner_id"):
            out["fk_owner_mismatch"].append({"table": "sessions", "id": row["id"], "owner_id": row["owner_id"],
                                              "parent_owner": row["parent_owner"]})
        if "lotteries" in tables:
            for row in con.execute("SELECT id, name FROM lotteries"):
                for name, tag in tags.items():
                    if name in world.get("gone", {}) and tag in str(row["name"] or ""):
                        out["shared_lottery_leftovers"].append({"deleted_user": name, "id": row["id"],
                                                                "name": row["name"]})
        out["orphan_owners"] = {owner: sorted(tables_) for owner, tables_ in out["orphan_owners"].items()}
        out["deleted_owner_rows"] = {who: sorted(tables_) for who, tables_ in out["deleted_owner_rows"].items()}
        return out
    finally:
        con.close()


def census_checks(rec: Recorder, census: dict, snapshot: dict) -> None:
    fam = "db"
    rec.check(fam, "已删除的用户（B purge、C 删除后转交、注册用户 purge）在带 owner_id 的表里没有残留行",
              not census["deleted_owner_rows"], actual=brief_json(census["deleted_owner_rows"]))
    rec.check(fam, "没有孤儿 owner（owner_id 指向已不存在的用户）", not census["orphan_owners"],
              actual=brief_json(census["orphan_owners"]))
    rec.check(fam, "没有跨用户标记污染（任何一行里都没有出现别的用户的标记）", not census["cross_tags"],
              actual=brief_json(census["cross_tags"][:5]))
    rec.check(fam, "子表行与父账号 / 父任务 / Key / 用户的归属一致", not census["fk_owner_mismatch"],
              actual=brief_json(census["fk_owner_mismatch"][:5]))
    rec.note(f"数据库副本 sha256={snapshot['sha256']}（{snapshot['bytes']} 字节）；owner=0 的行（全局设置 / "
             f"启动时建的默认数据）：{brief_json(census['zero_owner_samples'], 700)}")
    if census["shared_rows"]:
        rec.known("shared", "抽奖活动配置（lotteries）全平台共享：行落在 owner_id=0，所有用户都看得到",
                  why=SHARED_PATHS["/api/lottery"], actual=brief_json(census["shared_rows"], 300))
    if census["shared_lottery_leftovers"]:
        rec.known("shared", "已删除用户建的抽奖活动配置还留在共享表里（删除用户不清理共享配置）",
                  actual=brief_json(census["shared_lottery_leftovers"], 300))


# ---------------------------------------------------------------- 报告
def write_report(out: Path, rec: Recorder, meta: dict, inventory: dict, census: dict) -> dict:
    counts = rec.counts()
    failures = [c for c in rec.checks if c["result"] in ("FAIL", "ERROR")]
    known = [c for c in rec.checks if c["result"] == "KNOWN"]
    summary = {"backend": meta["backend"], "counts": counts, "http_calls": rec.seq,
               "failures": [{"family": c["family"], "name": c["name"], "result": c["result"],
                             "actual": c.get("actual", "")} for c in failures],
               "known": [{"family": c["family"], "name": c["name"], "why": c.get("why", ""),
                          "actual": c.get("actual", "")} for c in known],
               "results": {f"{c['family']}:{c['name']}": c["result"] for c in rec.checks}}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "inventory.json").write_text(json.dumps(inventory, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "db-census.json").write_text(json.dumps(census, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (out / "report.json").write_text(json.dumps(
        {**meta, "summary": {k: v for k, v in summary.items() if k != "results"},
         "inventory_counts": inventory["counts"], "checks": rec.checks, "notes": rec.notes},
        ensure_ascii=False, indent=1, default=str), encoding="utf-8")

    instance = meta["instance"]
    lines = [f"# 多用户隔离演练 {meta['backend']} {meta['started_at']}", "",
             f"- 结论：**{counts['PASS']} 通过 / {counts['FAIL']} 失败 / {counts['ERROR']} 错误 / "
             f"{counts['KNOWN']} 已知口径**（HTTP 往返 {rec.seq} 次）",
             f"- 被测代码：`{meta['tested']['commit']}`（{meta['tested']['ref']}；{meta['tested']['note']}；"
             f"跑的时候工作区分支 {meta['git']['branch']}）",
             f"- 实例：`{instance.get('image') or instance.get('cmd')}`，端口 {instance.get('port')}", ""]
    if failures:
        lines += ["## 未通过项", "", "| family | 检查 | 结果 | 实际 |", "|---|---|---|---|"]
        lines += [f"| {c['family']} | {c['name']} | {c['result']} | "
                  f"{short(c.get('actual', ''), 400).replace('|', '/')} |" for c in failures]
        lines.append("")
    if known:
        lines += ["## 已知口径（跨用户可见但代码里写明是设计，不计入失败）", "",
                  "| family | 检查 | 依据 | 实际 |", "|---|---|---|---|"]
        lines += [f"| {c['family']} | {c['name']} | {c.get('why', '')} | "
                  f"{short(c.get('actual', ''), 300).replace('|', '/')} |" for c in known]
        lines.append("")
    if rec.notes:
        lines += ["## 观察与说明", ""] + [f"- {note}" for note in rec.notes] + [""]
    families: dict[str, dict] = {}
    for item in rec.checks:
        families.setdefault(item["family"], {}).setdefault(item["result"], 0)
        families[item["family"]][item["result"]] += 1
    lines += ["", "## 按家族汇总", "", "| family | PASS | FAIL | ERROR | KNOWN |", "|---|---|---|---|---|"]
    lines += [f"| {family} | " + " | ".join(str(value.get(kind, 0)) for kind in ("PASS", "FAIL", "ERROR", "KNOWN")) + " |"
              for family, value in families.items()]
    counts_routes = inventory["counts"]
    lines += ["", "## 路由盘点", "",
              f"- 共 {counts_routes['total']} 条路由：经 @endpoint {counts_routes['via_endpoint']}，"
              f"裸路由 {counts_routes['raw']}（声明 admin=True {counts_routes['admin_flag']}，"
              f"处理函数内守卫 {counts_routes['in_function_guard']}，其中只管部分方法 {counts_routes['partial_guard']}）",
              f"- 探测方式：{counts_routes['probe']}", "",
              "| 路径 | 方法 | 登记位置 | 守卫 | 探测 | 被演练调到 |", "|---|---|---|---|---|---|"]
    for route in inventory["routes"]:
        where = route.get("decorator") or ", ".join(route.get("registration") or []) or route["handler"]
        guards = " ".join(x for x in (("admin=True" if route["admin_flag"] else ""), ",".join(route["guards"])) if x)
        if guards and not route["admin_flag"] and route["guarded_methods"] != route["methods"]:
            guards += f"（只管 {'/'.join(route['guarded_methods'])}）"
        lines.append(f"| `{route['path']}` | {', '.join(route['methods'])} | {where} | {guards or '—'} | "
                     f"{route['probe']} | {', '.join(route.get('exercised') or []) or '—'} |")
    lines += ["", "## require_owner_scope 入口", "", "| 位置 | 代码 |", "|---|---|"]
    lines += [f"| `{site['site']}` | `{site['code']}` |" for site in inventory["require_owner_scope_sites"]]
    owners = {str(user["id"]): user["username"] for user in census["users"]}
    lines += ["", "## 数据库归属普查（只读副本）", "", "| 表 | 行数 | 按 owner |", "|---|---|---|"]
    for table, info in census["tables"].items():
        by = info.get("by_owner")
        text = "" if by is None else "，".join(
            f"{owners.get(owner, '全局(0)' if owner == '0' else '已删除用户#' + owner)}: {n}"
            for owner, n in by.items())
        lines.append(f"| {table} | {info['rows']} | {text} |")
    lines += ["", f"- 孤儿 owner：{census['orphan_owners'] or '无'}",
              f"- 已删除用户的残留行：{census['deleted_owner_rows'] or '无'}",
              f"- 跨用户标记污染：{len(census['cross_tags'])} 行",
              f"- 子表 / 父表归属不一致：{len(census['fk_owner_mismatch'])} 行", ""]
    (out / "report.md").write_text("\n".join(lines), encoding="utf-8")
    return summary


# ---------------------------------------------------------------- 入口
def main(argv: list[str] | None = None) -> int:
    """argv 不给就读命令行；给了就按给的来（给别的程序调用留的口子）。"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="多用户隔离端到端演练")
    parser.add_argument("--backend", choices=("auto", "local", "docker"), default="auto")
    parser.add_argument("--docker-bin", default="docker",
                        help="docker 可执行文件（Windows 上可以是转发到 WSL 的 docker.cmd）")
    parser.add_argument("--out", help="证据目录（默认 runs/multiuser-isolation-e2e/<后端>-<时间戳>/）")
    parser.add_argument("--keep-image", action="store_true", help="docker：跑完不删临时镜像")
    parser.add_argument("--python", help="local：本机实例用哪个解释器（默认 backend/.venv 里的，没有就用当前这个）")
    parser.add_argument("--git-ref", help="对这个提交 / 引用的代码跑（git archive 导出，不受工作区未提交改动影响）；默认工作区现状")
    args = parser.parse_args(argv)

    global SRC, SRC_BACKEND
    state = git_state()
    exported = None
    if args.git_ref:
        resolved = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", args.git_ref],
                                  capture_output=True, text=True)
        if resolved.returncode != 0:
            print(f"找不到 git 引用 {args.git_ref}：{resolved.stderr.strip()[:200]}")
            return 2
        tested = {"ref": args.git_ref, "commit": resolved.stdout.strip(), "note": "被测代码由 git archive 导出"}
        exported = SRC = export_tree(args.git_ref)
        SRC_BACKEND = SRC / "backend"
    else:
        tested = {"ref": "工作区现状", "commit": state["head"],
                  "note": f"含未提交改动 {len(state['dirty'])} 项" if state["dirty"] else "工作区与提交一致"}

    backend, docker_bin, fallback_note = args.backend, None, ""
    if backend in ("auto", "docker"):
        docker_bin = DockerInstance.available(args.docker_bin)
        if docker_bin:
            backend = "docker"
        elif backend == "docker":
            print(f"Docker 不可用（{args.docker_bin}）：装好并启动后重试，或改用 --backend local")
            return 2
        else:
            backend = "local"
            fallback_note = "Docker 不可用：已退回本机 second instance（独立 DATA_DIR，降级方案）"
    out = (Path(args.out) if args.out else
           ROOT / "runs" / "multiuser-isolation-e2e" / f"{backend}-{time.strftime('%Y%m%d-%H%M%S')}").resolve()
    if out == (BACKEND / "data").resolve() or (BACKEND / "data").resolve() in out.parents:
        print("证据目录不能放在 backend/data 下")
        return 2
    out.mkdir(parents=True, exist_ok=True)
    rec = Recorder(out)
    meta = {"backend": backend, "started_at": time.strftime("%Y-%m-%d %H:%M:%S"), "git": state,
            "tested": tested, "instance": {}}
    world = new_world()
    inventory = {"routes": [], "counts": {}, "require_owner_scope_sites": []}
    census = {"users": [], "tables": {}, "orphan_owners": {}, "deleted_owner_rows": {}, "cross_tags": [],
              "shared_rows": [], "fk_owner_mismatch": [], "zero_owner_samples": {}, "shared_lottery_leftovers": []}
    instance = None
    started = time.time()
    print(f"== 多用户隔离演练 backend={backend} → {out}")
    if fallback_note:
        rec.note(fallback_note)
    try:
        print("== 0 只读盘点")
        inventory = route_inventory()
        print(f"  路由 {inventory['counts']['total']} 条：经 @endpoint {inventory['counts']['via_endpoint']} / "
              f"裸路由 {inventory['counts']['raw']}；探测方式 {inventory['counts']['probe']}")
        instance = (DockerInstance(out, docker_bin, args.keep_image) if backend == "docker"
                    else LocalInstance(out, args.python))
        print("== 起一次性 multi 实例")
        meta["instance"] = instance.start()
        # 实例的 pid / 端口先落盘：万一这个进程被外层杀掉，外层还能据此把实例进程收掉
        (out / "instance.json").write_text(json.dumps(meta["instance"], ensure_ascii=False, indent=1),
                                           encoding="utf-8")
        print(f"  {meta['instance']}")
        h = Http(instance.base, rec)
        phases = (
            ("auth", lambda: phase_bootstrap(h, rec, world)),
            ("role", lambda: phase_admin_gate(h, rec, world, inventory)),
            ("build", lambda: phase_build(h, rec, world)),
            ("read", lambda: phase_read(h, rec, world)),
            ("idor", lambda: phase_idor(h, rec, world)),
            ("export", lambda: phase_export(h, rec, world)),
            ("search", lambda: phase_search(h, rec, world)),
            ("settings", lambda: phase_settings(h, rec, world)),
            ("gateway", lambda: phase_gateway(h, rec, world, inventory)),
            ("lifecycle", lambda: phase_lifecycle(h, rec, world)),
        )
        for name, run in phases:
            print(f"== {name}")
            try:
                run()
            except Exception as e:                      # noqa: BLE001 —— 某一阶段中断也要把后面的证据落盘
                rec.error(name, f"阶段 {name} 中断", e)
    except Exception as e:                              # noqa: BLE001
        rec.error("env", "演练环境", e)
    finally:
        if instance is not None:
            try:
                instance.stop()
                snapshot = snapshot_db(instance.collect(), out / "db")
                meta["db_snapshot"] = snapshot
                print(f"== 9 数据库归属普查：{snapshot['path']} sha256={snapshot['sha256'][:16]}…")
                census = db_census(Path(snapshot["path"]), world)
                census_checks(rec, census, snapshot)
            except Exception as e:                      # noqa: BLE001
                rec.error("db", "数据库普查", e)
            try:
                instance.cleanup()
            except Exception as e:                      # noqa: BLE001
                rec.note(f"清理实例失败（需要手工处理容器 / 进程）：{short(e, 200)}")
        if exported is not None:
            shutil.rmtree(exported, ignore_errors=True)

    inventory = mark_exercised(inventory, rec.calls)
    user_routes = [r for r in inventory["routes"] if r["probe"] == "user-facing"]
    missed = [r for r in user_routes if not r["exercised"]]
    rec.note(f"不带管理员守卫的用户接口 {len(user_routes)} 条，演练实际调到 {len(user_routes) - len(missed)} 条；没调到的："
             + ("、".join(f"{','.join(r['methods'])} {r['path']}" for r in missed) or "无"))
    meta["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    meta["seconds"] = round(time.time() - started, 1)
    summary = write_report(out, rec, meta, inventory, census)
    counts = summary["counts"]
    print(f"\n{rec.seq} 次 HTTP 往返：{counts['PASS']} 通过 / {counts['FAIL']} 失败 / {counts['ERROR']} 错误 / "
          f"{counts['KNOWN']} 已知口径；证据在 {out}")
    for item in rec.checks:
        if item["result"] != "PASS":
            print(f"  {item['result']} [{item['family']}] {item['name']}  ← {short(item.get('actual', ''), 200)}")
    if any(item["family"] == "env" for item in rec.checks):
        return 2
    return 0 if not (counts["FAIL"] or counts["ERROR"]) else 1


if __name__ == "__main__":
    sys.exit(main())
