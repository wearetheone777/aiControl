"""运行环境自检：把"平台接口没问题、是本机配置坏了"这类问题先暴露出来。

只做只读检查，不改数据库、不创建密钥、不发网络请求（客户端探测也只读文件/进程）。
结果是分级列表，任一项 fail 时 CLI 返回非 0；面板 / 接口拿到的是同一份结构。

检查项：
  数据目录可写与磁盘余量；SQLite quick_check 与老库待补列；
  .secret.key 是否在、能否加解密；账号凭据能否用本机密钥解开；
  宿主能力、检出客户端、登录态切换配置；通知渠道配置与最近失败；
  启用任务、待补跑、今日签到覆盖；网关监听与 Key；截图留证体积；时区/鉴权模式。
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .. import config, db, security
from ..channels import evidence
from ..gateway import config as gateway_config
from . import checkin_service as cs, host, notifier

MIN_FREE_BYTES = 200 * 1024 * 1024
SCREENSHOT_WARN_BYTES = 500 * 1024 * 1024


def _strip(text: str | None) -> str:
    return (text or "").strip()


def _data_dir(checks: list[dict]) -> None:
    path = Path(config.DATA_DIR)
    try:
        free = shutil.disk_usage(str(path)).free
    except OSError as e:
        checks.append(_item("data_dir", "fail", "数据目录", f"{path} 不可访问：{e}",
                            "检查 AICTRL_DATA_DIR 是否存在、当前用户有没有权限"))
        return
    if not os.access(str(path), os.W_OK):
        checks.append(_item("data_dir", "fail", "数据目录", f"{path} 不可写",
                            "换一个可写目录，或用有权限的用户运行"))
        return
    level, hint = "ok", ""
    if free < MIN_FREE_BYTES:
        level = "warn"
        hint = "磁盘剩余不足 200 MB，数据库和截图写入可能失败"
    checks.append(_item("data_dir", level, "数据目录", f"{path}（剩余 {free / 1024 / 1024:.0f} MB）", hint))


def _secret_key(checks: list[dict]) -> bool:
    """返回密钥是否可用。不可用时后续依赖解密的检查跳过，避免误判成"凭据全坏"。"""
    accounts = db.scalar("SELECT COUNT(*) FROM accounts") or 0
    has_credential = int(db.scalar(
        "SELECT COUNT(*) FROM accounts WHERE credential_ref IS NOT NULL AND credential_ref != ''") or 0)
    if not config.SECRET_KEY_PATH.exists():
        level = "fail" if has_credential else "warn"
        checks.append(_item("secret_key", level, "加密密钥",
                            f"{config.SECRET_KEY_PATH} 不存在" + (f"，但已有 {has_credential} 个账号凭据" if has_credential else ""),
                            "首次启动会自动生成；如果是从别的机器搬来的数据目录，必须同时带上原来的 .secret.key，否则凭据解不开"))
        return False
    try:
        key = security.read_key_bytes()                    # Windows 上 .secret.key 可能被 DPAPI 包着，交给 security 解
        fernet = Fernet(key)
        token = fernet.encrypt(b"doctor")
        if fernet.decrypt(token) != b"doctor":
            raise InvalidToken("roundtrip")
    except (OSError, ValueError, InvalidToken, security.SecretKeyError) as e:
        checks.append(_item("secret_key", "fail", "加密密钥",
                            f"{config.SECRET_KEY_PATH} 不可用：{type(e).__name__}",
                            "恢复原来的 .secret.key；没有备份时只能重新填写全部账号凭据和通知密钥"))
        return False
    protected = security.key_protected()
    checks.append(_item("secret_key", "ok", "加密密钥",
                        f"{config.SECRET_KEY_PATH} 可读写，加解密往返正常" + ("（Windows DPAPI 保护）" if protected else ""),
                        "" if accounts else "目前还没有账号"))
    return True


def _database(checks: list[dict]) -> None:
    try:
        row = db.conn().execute("PRAGMA quick_check").fetchone()
        result = str(row[0]) if row else ""
        tables = int(db.scalar("SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'") or 0)
        pending = db.pending_columns()
    except Exception as e:                     # sqlite3 的错误类型随场景不同，统一报出来
        checks.append(_item("database", "fail", "数据库", f"打不开或检查失败：{type(e).__name__}: {e}",
                            "确认数据目录里 aicontrol.db 没有损坏；必要时从备份恢复"))
        return
    if result.lower() != "ok":
        checks.append(_item("database", "fail", "数据库", f"PRAGMA quick_check 返回 {result or '空'}",
                            "数据库可能损坏：先停止服务并备份 aicontrol.db，再从备份恢复"))
        return
    if pending:
        checks.append(_item("database", "warn", "数据库",
                            f"quick_check 正常，{tables} 张表；有 {len(pending)} 个待补列：{'、'.join(pending[:5])}",
                            "重启服务会自动补列；如果反复出现，检查数据库是否只读"))
        return
    checks.append(_item("database", "ok", "数据库", f"quick_check 正常，{tables} 张表，结构已是最新", ""))


def _credentials(checks: list[dict], key_ok: bool) -> None:
    if not key_ok:
        checks.append(_item("credentials", "warn", "账号凭据", "密钥不可用，跳过凭据解密检查",
                            "先修复 .secret.key，再跑一次 doctor"))
        return
    accounts = db.all("SELECT id, alias, credential_ref FROM accounts ORDER BY id")
    if not accounts:
        checks.append(_item("credentials", "ok", "账号凭据", "还没有账号", "在面板或命令行添加账号后再检查"))
        return
    broken, missing = [], []
    for a in accounts:
        ref = _strip(a["credential_ref"])
        if not ref:
            missing.append(a["alias"] or f"#{a['id']}")
            continue
        # decrypt 对解不开的密文会原样返回：只有"看起来是密文、解出来还是原文"才算坏
        if security.is_ciphertext(ref) and security.decrypt(ref) == ref:
            broken.append(a["alias"] or f"#{a['id']}")
    if broken:
        checks.append(_item("credentials", "fail", "账号凭据",
                            f"{len(broken)} 个账号的凭据解不开：{'、'.join(broken[:3])}"
                            + ("等" if len(broken) > 3 else ""),
                            "多半是数据目录换过机器但没带 .secret.key；恢复原密钥，或重新填写这些账号的凭据"))
        return
    message = f"{len(accounts)} 个账号，凭据均可解密"
    if missing:
        message += f"；{len(missing)} 个账号没有填凭据（走客户端通道或还没配置）"
    checks.append(_item("credentials", "ok", "账号凭据", message, ""))


def _host(checks: list[dict], include_host: bool) -> None:
    if not include_host:
        return
    try:
        form = host.form()
        caps = host.capabilities()
        present = host.client_list()
        installed = [c["name"] for c in present if c.get("installed")]
        available = [host.CAPABILITIES[key][0] for key, ok in caps.items() if ok]
    except Exception as e:
        checks.append(_item("host", "warn", "宿主能力", f"探测失败：{type(e).__name__}: {e}",
                            "这台机器上的客户端/进程信息可能读不全，不影响 HTTP 签到"))
        return
    hint = ""
    level = "ok"
    if form in (host.DESKTOP, host.BROWSER) and not installed:
        level, hint = "warn", "没有检出可接管的 AI 客户端；只使用 HTTP 适配器时这是正常的"
    checks.append(_item("host", level, "宿主能力",
                        f"运行形态：{form}；可用：{'、'.join(available) or '无'}；"
                        f"检出客户端：{'、'.join(installed) or '无'}", hint))

    try:
        from ..switcher import locator
        specs = locator.all()
        installed_switch = [spec["name"] for spec in specs.values() if locator.installed(spec)]
    except Exception as e:
        checks.append(_item("switcher", "warn", "登录态切换", f"定位配置读取失败：{type(e).__name__}",
                            "检查 app/switcher/clients 与数据目录 switcher-clients 下的 JSON"))
        return
    if not installed_switch:
        checks.append(_item("switcher", "warn", "登录态切换", "没有检出支持切换的客户端",
                            "只使用 HTTP / 浏览器通道时可以忽略"))
    else:
        checks.append(_item("switcher", "ok", "登录态切换",
                            f"{len(installed_switch)} 个客户端可切换：{'、'.join(installed_switch[:5])}"
                            + ("等" if len(installed_switch) > 5 else ""), ""))


def _notify(checks: list[dict]) -> None:
    """通知渠道：**读失败不等于没配置**。

    以前渠道列表用一次列表推导读完，任何一个渠道的 configured() 抛异常就让整份列表落空，
    随后按「configured = []」继续往下走——同一次自检里出现两条 key 都叫 notify 的检查项，
    一条说「渠道配置读取失败」，紧接着一条说「没有配置任何通知渠道」并建议去配一个：
    结论自相矛盾，还把真问题（配置读不出来）藏成「用户没配」。
    这里逐渠道捕获：读到的照常算「已配置」，读不到的单独报一条并明说「不代表没配置」。
    别的检查项（_host / _backups / _gateway）遇到读失败都是「记一条并 return」，口径与之一致。
    """
    configured: list[str] = []
    broken: list[str] = []
    try:
        channels = list(notifier.CHANNELS)
    except Exception as e:                     # 渠道列表本身都读不出来：同样只报「读取失败」
        channels = []
        broken.append(f"渠道列表（{type(e).__name__}）")
    for channel in channels:
        name = str(getattr(channel, "name", "") or type(channel).__name__)
        try:
            if channel.configured():
                configured.append(name)
        except Exception as e:
            broken.append(f"{name}（{type(e).__name__}）")
    if broken:
        checks.append(_item("notify", "warn", "通知渠道",
                            f"{len(broken)} 个渠道配置读取失败：{'、'.join(broken[:3])}"
                            + (f"；其余 {len(configured)} 个已配置" if configured else "")
                            + "。读不到的渠道不代表没配置，先把配置修好再判断要不要加渠道",
                            "到「通知与平台」核对这些渠道的必填项是否齐全（缺键 / 类型不对都会读失败），改完重跑 doctor"))
    elif not configured:
        checks.append(_item("notify", "warn", "通知渠道", "没有配置任何通知渠道",
                            "签到失败、登录失效和日报都不会推送到手机/邮箱；在「通知与平台」里至少配一个"))
    else:
        checks.append(_item("notify", "ok", "通知渠道", f"已配置 {len(configured)} 个：{'、'.join(configured)}", ""))
    try:
        since = (config.now() - timedelta(days=1)).isoformat(sep=" ")
        failed = int(db.scalar(
            "SELECT COUNT(*) FROM notifications WHERE status = 'failed' AND COALESCE(sent_at, '') >= ?",
            (since,)) or 0)
    except Exception:
        failed = 0
    if failed:
        checks.append(_item("notify_failed", "warn", "最近发送失败", f"过去 24 小时有 {failed} 条通知发送失败",
                            "到「通知记录」里看失败原因，必要时重新发送测试消息"))


def _backups(checks: list[dict]) -> None:
    """自动备份（P14）：是否开启、最近一份多大 / 多久前、目录里有多少份。只读目录，不触发备份。"""
    try:
        from . import backup_policy, backup_service, settings as st
        when = st.auto_backup_time()
        files = backup_service.list_backups()
        current = backup_policy.policy()
    except Exception as e:
        checks.append(_item("backup", "warn", "自动备份", f"备份目录读取失败：{type(e).__name__}: {e}", ""))
        return
    if not when:
        msg = f"未开启定时备份" + (f"（backups/ 下已有 {len(files)} 份自动备份）" if files else "")
        checks.append(_item("backup", "warn", "自动备份", msg,
                            "在「通知与平台 → 备份与迁移」里设一个每日自动备份时间；换机器 / 误删时能还原"))
        return
    folder = backup_service.backups_dir()
    size = sum(f["size"] for f in files)
    limit = f"≤ {current['max_mb']} MB" if current["max_mb"] else "不限体积"
    checks.append(_item("backup", "ok", "自动备份",
                        f"每天 {when[0]:02d}:{when[1]:02d} 自动备份，保留最近 {current['keep']} 份 / "
                        f"{current['days']} 天 / 总体积 {limit}；"
                        f"当前 {len(files)} 份，{size / 1024:.0f} KB（目录 {folder}）", ""))


def _tasks(checks: list[dict]) -> None:
    rows = db.all("SELECT id, name, enabled, next_run, retry_at FROM tasks ORDER BY id")
    enabled = [t for t in rows if t["enabled"]]
    waiting = [t for t in enabled if _strip(t["retry_at"])]
    if not enabled:
        checks.append(_item("tasks", "warn", "定时任务", "没有启用中的任务",
                            "签到不会被自动调度；在「任务」页启用或新建一个"))
    else:
        upcoming = [t["next_run"] for t in enabled if _strip(t["next_run"])]
        checks.append(_item("tasks", "ok", "定时任务",
                            f"{len(enabled)} 个任务启用中" + (f"，最近一次 {min(upcoming)}" if upcoming else "，暂无排期"),
                            ""))
    if waiting:
        checks.append(_item("task_retry", "warn", "待补跑",
                            f"{len(waiting)} 个任务在等补跑：{'、'.join(t['name'] for t in waiting[:3])}"
                            + ("等" if len(waiting) > 3 else ""),
                            "确认服务持续运行；补跑时间写在数据库里，重启后不会丢"))
    try:
        # 分子与分母严格是同一人群（同一批 status='active' 账号）：
        # 1) 先取出分母账号集合（单表查询，无子查询——db_scope.rewrite 禁止子查询，
        #    旧写法在 multi 普通用户 owner_scope 下抛 ValueError 被吞掉，导致 today 项消失）；
        # 2) 再取当天全部签到记录，只在分母集合内匹配，并排除换凭据前的过期失败（与看板同口径）。
        accounts = db.all("SELECT id, credential_issued_at FROM accounts WHERE status = 'active'")
        active = len(accounts)
        acct_by_id = {row["id"]: row for row in accounts}
        done_ids: set = set()
        if accounts:
            for rec in db.all("SELECT account_id, result, finished_at FROM checkin_records WHERE checkin_date = ?",
                              (config.today().isoformat(),)):
                aid = rec["account_id"]
                if aid not in acct_by_id or aid in done_ids:
                    continue
                if cs.stale_failure(acct_by_id[aid], rec):
                    continue
                # 当天已跑出真实结论（ok / already / inactive / unsupported / failed / cooldown 等）都算已有结论；
                # 「无签到接口（unsupported）」也是明确结论，不能漏掉，否则与看板「无活动 / 已出结论」口径不一致。
                if rec["result"]:
                    done_ids.add(aid)
        done = len(done_ids)
    except Exception as exc:
        checks.append(_item("today", "warn", "今日签到",
                            f"今日签到数据读取失败：{type(exc).__name__}",
                            f"{exc}"[:200] + "；请检查数据库连接与 checkin_records / accounts 表结构"))
        return
    if active:
        checks.append(_item("today", "ok" if done else "warn", "今日签到",
                            f"{done}/{active} 个活跃账号今天已有结论" if done else f"{active} 个活跃账号今天还没有结论",
                            ("口径：分母与分子都是同一批 status='active' 活跃账号；分子是今天已有有效签到结论的人数"
                             "（含成功/已签/无活动/不支持签到/失败冷却等当天结论，不含换凭据前的过期失败与回收站账号）。"
                             + ("" if done == active else "未出结论的活跃账号如任务还没到点可忽略，到点后仍无结论请检查任务是否启用"))
                            if done else
                            "口径：分母为 status='active' 活跃账号；如果任务还没到点可以忽略；到点后仍为空，检查任务是否启用"))


def _gateway(checks: list[dict]) -> None:
    try:
        enabled = gateway_config.enabled()
        loopback = gateway_config.listen_is_loopback()
        keys = int(db.scalar("SELECT COUNT(*) FROM gateway_keys WHERE enabled = 1") or 0)
    except Exception as e:
        checks.append(_item("gateway", "warn", "API 网关", f"配置读取失败：{type(e).__name__}: {e}", ""))
        return
    if not enabled:
        checks.append(_item("gateway", "ok", "API 网关", "未启用", "需要时在「API 网关」页打开"))
        return
    if not loopback and not keys:
        checks.append(_item("gateway", "fail", "API 网关",
                            f"监听 {config.LISTEN_HOST}（非环回）且没有启用的 Key",
                            "对外监听必须至少启用一个网关 Key，否则 /gateway 请求会被拒绝"))
    elif not loopback:
        checks.append(_item("gateway", "warn", "API 网关",
                            f"监听 {config.LISTEN_HOST}（非环回），已启用 {keys} 个 Key",
                            "确认前面有 TLS 反向代理；明文 HTTP 会把 Key 和对话内容暴露在网络上"))
    elif not keys:
        checks.append(_item("gateway", "warn", "API 网关",
                            "已启用但没有 Key：仅允许本机无鉴权访问",
                            "如果同机其他程序也能访问 127.0.0.1，建议创建一个 Key"))
    else:
        checks.append(_item("gateway", "ok", "API 网关",
                            f"已启用，本机监听，{keys} 个 Key", ""))


def _screenshots(checks: list[dict]) -> None:
    try:
        root = evidence.root()
        if not root.exists():
            checks.append(_item("screenshots", "ok", "截图留证", "还没有截图", ""))
            return
        files = [p for p in root.rglob("*.png") if p.is_file()]
        size = sum(p.stat().st_size for p in files)
    except OSError as e:
        checks.append(_item("screenshots", "warn", "截图留证", f"目录读取失败：{e}", ""))
        return
    level = "warn" if size > SCREENSHOT_WARN_BYTES else "ok"
    checks.append(_item("screenshots", level, "截图留证",
                        f"{len(files)} 张，{size / 1024 / 1024:.1f} MB（目录 {root}）",
                        "超过 500 MB 时检查清理是否正常" if level == "warn" else ""))


def _auth(checks: list[dict]) -> None:
    loopback = str(config.LISTEN_HOST or "127.0.0.1") in ("127.0.0.1", "localhost", "::1")
    if config.AUTH_MODE != "multi":
        checks.append(_item("auth", "ok", "鉴权模式", "single（单用户，无登录页）",
                            "" if loopback or config.API_TOKEN else "single 模式监听非环回地址时必须设置 AICTRL_TOKEN"))
        return
    try:
        users = int(db.scalar("SELECT COUNT(*) FROM users") or 0)
    except Exception:
        users = 0
    if not users:
        hint = "首次访问会要求初始化管理员"
        level = "warn"
    else:
        hint, level = "", "ok"
    if not loopback and not config.SETUP_TOKEN and not users:
        level = "warn"
        hint = ("对外监听且没有设置 AICTRL_SETUP_TOKEN：服务刚启动时可能被别人抢先初始化管理员；"
                "建议设置 SETUP_TOKEN 再启动")
    checks.append(_item("auth", level, "鉴权模式",
                        f"multi（多用户），已有 {users} 个用户" if users else "multi（多用户），还没有管理员", hint))


def _clock(checks: list[dict]) -> None:
    checks.append(_item("clock", "ok", "时区与时间",
                        f"{config.TIMEZONE}，当前 {config.now():%Y-%m-%d %H:%M:%S}",
                        ""))


def _item(key: str, level: str, title: str, message: str, hint: str = "") -> dict:
    return {"key": key, "level": level, "title": title, "message": message, "hint": hint}


def _mode_warn(mode: int) -> bool:
    """F68：POSIX 下密钥文件权限是否过宽（同组或其他用户能读到位）。"""
    return bool(mode & 0o077)


def _permissions(checks: list[dict]) -> None:
    """F68 权限诊断：POSIX 下 .secret.key 应只给属主读写（chmod 600）；Windows 下由用户目录 ACL 保护。"""
    path = config.SECRET_KEY_PATH
    if os.name != "posix":
        checks.append(_item("permissions", "ok", "文件权限",
                            "Windows 下密钥文件位于用户数据目录，访问由用户配置目录 ACL 控制", ""))
        return
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return                                   # 密钥文件不存在时由 secret_key 检查负责报告
    if _mode_warn(mode):
        checks.append(_item("permissions", "warn", "文件权限",
                            f"密钥文件 {path.name} 权限为 {mode:o}，同组或其他用户可读",
                            f"执行 chmod 600 {path}，避免同机其他账号读到凭据加密密钥"))
    else:
        checks.append(_item("permissions", "ok", "文件权限",
                            f"密钥文件 {path.name} 权限 {mode:o}，仅属主可读写", ""))


def _chain_path(line: str) -> str:
    return line.strip().strip('"')


def _macos_privacy(checks: list[dict], *, platform_name: str | None = None, which=None, run=None,
                   home=None, listdir=None) -> None:
    """F68：macOS 钥匙串配置与受保护目录读取权限。

    security 子命令只读取钥匙串配置，不主动请求解锁；受保护目录直接尝试列目录，由系统
    按 TCC 决定是否拒绝，被拒时报 warn 并告诉用户去「完全磁盘访问权限 / 文件与文件夹」授权。
    """
    platform_name = sys.platform if platform_name is None else platform_name
    if platform_name != "darwin":
        return
    which = shutil.which if which is None else which
    run = subprocess.run if run is None else run
    home = Path.home() if home is None else Path(home)
    listdir = os.listdir if listdir is None else listdir

    security = which("security")
    if not security:
        checks.append(_item("macos_keychain", "warn", "macOS 钥匙串",
                            "找不到系统 security 命令，无法读取用户钥匙串配置",
                            "确认命令在 /usr/bin/security；被裁剪的系统环境可能无法读取钥匙串"))
    else:
        try:
            listed = run([security, "list-keychains", "-d", "user"], capture_output=True, text=True, timeout=5)
            default = run([security, "default-keychain", "-d", "user"], capture_output=True, text=True, timeout=5)
            chains = [_chain_path(line) for line in (listed.stdout or "").splitlines() if _chain_path(line)]
            default_chain = _chain_path(default.stdout or "")
            if listed.returncode != 0 or not chains:
                checks.append(_item("macos_keychain", "warn", "macOS 钥匙串",
                                    f"用户钥匙串列表读取失败（退出码 {listed.returncode}）",
                                    (listed.stderr or "").strip()[:200] or "在「钥匙串访问」里确认登录钥匙串仍然存在"))
            elif default.returncode != 0 or not default_chain:
                checks.append(_item("macos_keychain", "warn", "macOS 钥匙串",
                                    f"读到 {len(chains)} 个用户钥匙串，但没有可用的默认钥匙串",
                                    (default.stderr or "").strip()[:200] or "在「钥匙串访问」里设置默认钥匙串"))
            else:
                checks.append(_item("macos_keychain", "ok", "macOS 钥匙串",
                                    f"用户钥匙串配置可读取：{len(chains)} 个，默认 {Path(default_chain).name}",
                                    "doctor 不主动弹解锁框；登录钥匙串锁定时由系统在访问凭据时提示"))
        except (OSError, subprocess.TimeoutExpired) as e:
            checks.append(_item("macos_keychain", "warn", "macOS 钥匙串",
                                f"读取钥匙串配置失败：{type(e).__name__}",
                                "在终端执行 security list-keychains -d user 核对；若是超时，检查系统安全服务是否响应"))

    denied, readable = [], 0
    for name in ("Desktop", "Documents", "Downloads"):
        path = home / name
        try:
            listdir(str(path))
            readable += 1
        except FileNotFoundError:
            continue
        except PermissionError:
            denied.append(name)
        except OSError as e:
            if getattr(e, "errno", None) in (1, 13):       # EPERM / EACCES
                denied.append(name)
    if denied:
        checks.append(_item("disk_access", "warn", "磁盘访问权限",
                            f"无法读取受保护目录：{', '.join(denied)}",
                            "到「系统设置 → 隐私与安全性 → 完全磁盘访问权限」（或「文件与文件夹」）允许运行 aiControl 的桌面壳 / 终端，然后重启程序"))
    elif readable:
        checks.append(_item("disk_access", "ok", "磁盘访问权限",
                            f"{readable} 个受保护目录可读取（桌面 / 文稿 / 下载中存在的）", ""))
    else:
        checks.append(_item("disk_access", "ok", "磁盘访问权限",
                            "没有检到桌面 / 文稿 / 下载目录，跳过磁盘访问探测", ""))


def _migration(checks: list[dict]) -> dict:
    """存量迁移的可见性：最近一次启动算了什么 + 库里还有多少行 owner_id = 0。

    只读：不跑迁移、不改库。启动记录来自 db.last_migration_state()（内存或数据目录的
    migration-state.json）；没有记录时用 db.legacy_backfill_pending() 的只读重算兜底，
    所以「561 行被跳过」这种情形在这里一定看得见，而不是只在某次启动的日志里一闪而过。

    返回向上报告的那份数字（facts）：next_steps 复用它，避免「检查项一套算法、建议另算一遍」的漂移。
    """
    state = db.last_migration_state()
    if state:
        at = state.get("at") or "时间未知"
        if state["applied"]:
            shown = "、".join(state["applied"][:8]) + ("…" if len(state["applied"]) > 8 else "")
            head = f"最近一次迁移 {at}：{shown}"
        else:
            head = f"最近一次迁移 {at}：没有需要补的列或数据"
    else:
        head = "没有最近一次迁移记录（本机还没启动过，或状态文件被删）"
    pending = db.legacy_backfill_pending()
    if pending is None:
        checks.append(_item("migration", "warn", "数据迁移", head,
                            "读不到归属表：数据库还没初始化过？先启动一次服务或跑 python -m app.cli doctor"))
        return {"pending": None}
    # 四张回填表之外，还有一批「同样按 owner 隔离、但 migrate 不会回填」的表
    # （notifications / point_ledgers / checkin_records / action_records / task_runs / 账号自身 …）。
    # 以前只报四表合计，既漏计（真库实测 561 vs 1022），也会在四表清空后把仍有 0 号行的库报成
    # 「没有待归属的存量行」——把没收口当成已收口。这里两个口径一起给：分解仍按四表，总数按全库。
    census = db.owner_zero_census() or {"tables": {}, "total": 0}
    others = {name: count for name, count in census["tables"].items()
              if count and name not in pending["tables"]}
    others_total = sum(others.values())
    if pending["total"]:
        detail = "、".join(f"{name} {count}" for name, count in pending["tables"].items() if count)
        message = (f"{head}；四张回填表仍有 {pending['total']} 行 owner_id=0 待归属"
                   f"（{detail}；账号已删 {pending['no_account']} / 账号仍无主 {pending['no_owner']}）")
    else:
        message = f"{head}；四张回填表没有待归属的存量行"
    # 回填「现在真能收掉多少」：四张回填表按 migrate 的口径，point_ledgers（仅 ref_id != ''）与
    # checkin_records 按 backfill-legacy 的口径。两者都要求「账号 owner_id 已是具体用户」，
    # 所以账号没落定时这里必须说清：跑回填是空转，得先 assign-owner 把账号归属定下来。
    four = db.legacy_backfill_collectable() or {"collectable": 0, "no_account": 0, "no_owner": 0}
    optional = db.optional_backfill_pending() or {
        "collectable": 0, "no_account": 0, "no_owner": 0,
        "backfilled": 0, "merged_into_owner": 0, "same_batch_dup": 0}
    collectable = four["collectable"] + optional["collectable"]
    stuck_no_owner = four["no_owner"] + optional["no_owner"]
    stuck_no_account = four["no_account"] + optional["no_account"]
    if collectable:
        # 以前这里把两批都指给 backfill-legacy：四张回填表其实由启动时 migrate() 收，
        # backfill-legacy 看不到也不会动它们（runbook 9.3）；照那句话跑会以为「跑完就收口了」。
        message += (f"；其中现在可被回填收掉 {collectable} 行"
                    f"（四张回填表 {four['collectable']} + 可选 point_ledgers / checkin_records "
                    f"{optional['collectable']}）：可选两表用 python -m app.cli backfill-legacy 看清逐表明细；"
                    f"四张回填表由启动时 migrate() 收（backfill-legacy 看不到它们，逐表看 preflight-multi 第三节）")
    # 「收掉」的行里混着两种合并：并进库里已有属主行（0 号行内容不保留）与同批互并（彼此是同一笔）。
    # 以前这个数字只有一个合计，读结论的人会把「合并 7」误读成「7 条不同流水被丢掉」；
    # 三分口径与 run_optional_backfill / preflight 第五节一致，只在这里补一句分解。
    optional_merged = int(optional.get("conflicts") or 0)
    if optional_merged:
        message += (f"；可选两表这 {optional.get('collectable', 0)} 行里：转移 {optional.get('backfilled', 0)} / "
                    f"并入已有属主行 {optional.get('merged_into_owner', 0)}（0 号行的内容不保留，属主行才是现行那份）/ "
                    f"同批互并 {optional.get('same_batch_dup', 0)}（彼此是同一笔，最终同样落在属主名下）")
    if stuck_no_owner:
        message += (f"；账号仍无主 {stuck_no_owner} 行现在收不掉——先给账号定归属"
                    f"（用本报告 next_steps 里带库里真实 id 的 assign-owner 命令），"
                    f"否则回填一律按 no_owner 跳过（等于空转）")
    if stuck_no_account:
        message += f"；账号已删 {stuck_no_account} 行回填永远跳过，只能手工处理"
    if others_total:
        top = "、".join(f"{name} {count}" for name, count in
                        sorted(others.items(), key=lambda item: (-item[1], item[0]))[:5])
        more = " 等" if len(others) > 5 else ""
        message += (f"；全部归属表合计 {census['total']} 行 owner_id=0"
                    f"（另有 {others_total} 行不在回填范围：{top}{more}）")
    facts = {"pending": pending, "four": four, "optional": optional, "census": census,
             "others_total": others_total, "collectable": collectable,
             "stuck_no_owner": stuck_no_owner, "stuck_no_account": stuck_no_account}
    if others_total or pending["total"]:
        checks.append(_item("migration", "warn", "数据迁移", message,
                            "single 模式下账号 owner_id 恒为 0，四张回填表按 no_owner 跳过是预期；"
                            "切 multi 前先给账号定 owner_id 再启动，回填会把它们归到账号属主；"
                            "一次改齐账号与子表：用本报告 next_steps 里带库里真实 id 的 assign-owner 命令。"
                            "不在回填范围的 0 号行不会被 migrate 收走：只有创建首位管理员时 initialize() "
                            "才把它们一次性归给该管理员；先跑 python -m app.cli preflight-multi 看会归谁"))
        return facts
    checks.append(_item("migration", "ok", "数据迁移", f"{head}；没有待归属的存量行", ""))
    return facts


NEXT_STEPS_LIMIT = 4
NEXT_STEPS_NOTE = ("这些命令 doctor 一条都没有执行（自检全程只读）；它们都是 dry-run 形态，"
                   "确认后再按 docs/MULTI-SWITCH-RUNBOOK.md 第 5 节人工执行 --apply 或重启服务。")


def _flag(value) -> bool:
    """0 / '0' / 空 → False，其余 → True。脏值（'true'、'on'）当启用：宁可给建议，也不因一个怪值把建议吞掉。"""
    try:
        return int(value or 0) != 0
    except (TypeError, ValueError):
        return True


def _owner_facts() -> dict:
    """下一步建议要用的真实 id：仍无主的账号与可用的目标用户。只读 SELECT，不改任何东西。

    这里直接用 conn().execute 而不走 db.all：建议是系统级自检的一部分，不该因为调用方处在
    owner 作用域里就把 0 号行过滤掉、让建议凭空消失。
    """
    out = {"accounts": [], "owner": None, "users": 0}
    try:
        c = db.conn()
        out["accounts"] = [{"id": int(row["id"]), "alias": str(row["alias"] or ""),
                            "status": str(row["status"] or "")}
                           for row in c.execute("SELECT id, alias, status FROM accounts "
                                                "WHERE owner_id = 0 ORDER BY id")]
        users = c.execute("SELECT id, username, role, disabled FROM users ORDER BY id").fetchall()
    except Exception:
        return out
    out["users"] = len(users)
    for row in users:
        if str(row["role"] or "") == "admin" and not _flag(row["disabled"]):
            out["owner"] = {"id": int(row["id"]), "username": str(row["username"] or "")}
            break
    return out


def _step(key: str, title: str, command: str, expect_exit_code, expect: str, note: str = "") -> dict:
    return {"key": key, "title": title, "command": command,
            "expect_exit_code": expect_exit_code, "expect": expect, "note": note}


def _next_steps(facts: dict) -> list[dict]:
    """按当前库的真实状态给出「下一步跑哪条命令 + 预期退出码 + 跑完应看到什么」。

    只生成文本：不执行命令、不写库、不写审计、不建库、不改 AUTH_MODE。所有 command 都是 dry-run
    形态（assign-owner / backfill-legacy 默认就是 dry-run），绝不出现 --apply——真执行按 runbook 第 5 节。
    参数只用库里查到的真实 id；查不到可用值时，宁可说「先建管理员」也不填占位符。
    """
    pending = facts.get("pending")
    if not pending:
        return []
    steps: list[dict] = []
    owner_facts = _owner_facts()
    live = [item for item in owner_facts["accounts"] if item["status"] != "deleted"]
    parked = [item for item in owner_facts["accounts"] if item["status"] == "deleted"]
    owner = owner_facts["owner"]
    if owner_facts["accounts"]:
        targets = live or parked
        flag = "" if live else " --include-deleted"
        if owner is None:
            steps.append(_step(
                "create_admin",
                "先建管理员：库里没有启用的管理员，assign-owner 没有可填的 --owner",
                "", None,
                "用 AUTH_MODE=multi 启动一次并完成首次管理员初始化（面板会要求创建管理员）；"
                "之后重跑 doctor，这里会给出带库里真实 id 的 assign-owner 命令。"
                "users 为空时 initialize() 会一次性收走全部 owner_id=0 的行（runbook 第 5 节）",
                ("当前 users 表为空" if not owner_facts["users"]
                 else "当前有 %d 个用户，但没有启用的管理员" % owner_facts["users"])))
        else:
            shown = targets[:5]
            accounts = " ".join(f"--account {item['id']}" for item in shown)
            note = "预期退出码 0 = 每个账号都解析成功；某个账号歧义 / 不存在或 --owner 不合法时为 4（参数错）；回收站账号未带 --include-deleted 时为 1。"
            if len(targets) > len(shown):
                note += "另有 %d 个无主账号，逐表核对后再逐个加 --account 参数。" % (len(targets) - len(shown))
            if live and parked:
                note += "回收站里还有 %d 个仍无主的账号，需要时加 --include-deleted。" % len(parked)
            elif not live:
                note += "这些账号都在回收站，所以命令里带了 --include-deleted（默认会跳过它们）。"
            steps.append(_step(
                "assign_owner",
                "先给 %d 个仍无主的账号定归属（账号没落定时回填一律按 no_owner 跳过，等于空转）" % len(targets),
                f"python -m app.cli assign-owner {accounts} --owner {owner['id']}{flag}",
                db.EXIT_OK,
                "逐表打印「共 N 行：将改 X / 已是目标 Y」，accounts 显示 owner 0 → %d；"
                "dry-run 一行都不写。确认后 --apply 按 runbook 第 5 节执行" % owner["id"],
                note))
    optional = facts.get("optional") or {}
    if int(optional.get("collectable") or 0):
        pieces = []
        for table, info in (optional.get("tables") or {}).items():
            if not int(info.get("collectable") or 0):
                continue
            merged = int(info.get("conflicts") or 0)
            moved = int(info["collectable"]) - merged
            piece = "%s：可转移 %d / 合并 %d" % (table, moved, merged)
            if merged:      # 有合并才展开：纯转移时不必多写，读的人也不会以为有坑
                piece += "（并入已有属主行 %d / 同批互并 %d）" % (
                    int(info.get("merged_into_owner") or 0), int(info.get("same_batch_dup") or 0))
            pieces.append(piece)
        steps.append(_step(
            "backfill_optional",
            "看可选回填两张表（point_ledgers / checkin_records）会做什么（默认 dry-run，只报数）",
            "python -m app.cli backfill-legacy",
            db.backfill_exit_code(optional),
            "；".join(pieces)
            + "；无天然键跳过 %d 行保持不动（正常）" % int(optional.get("skipped_no_ref") or 0)
            + "；同批互并的行并进本批先被转走的那条，最终同样落在属主名下（不是留在 0 号）",
            "预期退出码 0 = 能收的都收掉；1 = 有账号仍无主 / 账号已删的行没处理；"
            "2 = 库文件不存在；3 = 整批失败（回滚，一行没动）。确认后 --apply 按 runbook 第 5 节执行"))
    four = facts.get("four") or {}
    four_collectable = int(four.get("collectable") or 0)
    others_total = int(facts.get("others_total") or 0)
    stuck_no_account = int(facts.get("stuck_no_account") or 0)
    if four_collectable or others_total:
        pieces = []
        if four_collectable:
            pieces.append("四张回填表还有 %d 行可收（由启动时 migrate() 归位，backfill-legacy 看不到它们）"
                          % four_collectable)
        if others_total:
            pieces.append("另有 %d 行 owner_id=0 不在回填范围（notifications / tasks / settings 等）" % others_total)
        if stuck_no_account:
            pieces.append("其中 %d 行的账号已删，回填永远跳过（只能导出或手工处理）" % stuck_no_account)
        steps.append(_step(
            "preflight",
            "看这些行切到 multi 之后归谁、还差什么（只读预检）",
            "python -m app.cli preflight-multi",
            db.EXIT_OK,
            "；".join(pieces)
            + "。第三节给四张回填表逐表分解，第五节给可选两表的转移 / 合并；跑完再跑一次本自检，数字应只减不增",
            "预期退出码 0；2 = 库文件不存在（AICTRL_DATA_DIR 指错）。这条只读，不写库也不改 AUTH_MODE。"))
    return steps[:NEXT_STEPS_LIMIT]


def run(include_host: bool = True) -> dict:
    """跑一遍检查。include_host=False 用于测试或不需要探测本机客户端的环境。"""
    checks: list[dict] = []
    _data_dir(checks)
    key_ok = _secret_key(checks)
    _permissions(checks)
    _macos_privacy(checks)
    _database(checks)
    facts = _migration(checks)
    _credentials(checks, key_ok)
    if include_host:
        _host(checks, True)
    _notify(checks)
    _backups(checks)
    _tasks(checks)
    _gateway(checks)
    _screenshots(checks)
    _auth(checks)
    _clock(checks)
    summary = {"ok": 0, "warn": 0, "fail": 0}
    for item in checks:
        summary[item["level"]] = summary.get(item["level"], 0) + 1
    # next_steps / next_steps_note 是纯加法：checks 里的条目一条都没变，旧读取方按 checks / summary 取数不受影响。
    return {"ok": summary["fail"] == 0, "generated_at": db.now(),
            "host": host.form(), "summary": summary, "checks": checks,
            "next_steps": _next_steps(facts), "next_steps_note": NEXT_STEPS_NOTE}
