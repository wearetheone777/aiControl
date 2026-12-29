"""登录态切换的六步流程（§3.9）：预检 → 关客户端 → 备份当前 → 清残留并还原 → 重启校验 → 回滚。

进度按步返回 [{stage, status, message}]，调用方（API）直接给面板显示，同时落任务日志。

三条从参考实现（TraeWorkAssistant switcher/mod.rs，MIT）搬来、并在 §3.9 写明的硬规则：

1. **防误覆盖守卫**：备份当前登录态回写账号槽之前，探测到的登录 uid 必须与标记一致；
   不一致或探测不到就只保留 last 备份，不回写 —— 防止把别的账号的现场覆盖掉这个账号的快照。
2. **快照无效回滚链**：主快照还原后校验不过 → 先试 .bak → 再不行还原 last 并重启。
   校验超时只告警，不自动回滚。
3. **失败先拉回客户端**：任何一步失败，只要客户端被关掉了，都尽力重启它再报错，
   不把停在关机状态的现场丢给用户。

流程里的进程与文件操作都通过可注入的钩子（stop_fn / start_fn / probe / verify），
测试里替换成假实现，不打真实客户端。

三个入口（切换 / 建档 / 一键回滚）都跑在「切号互斥」里（mutex.py）：切号期间会改同一批客户端凭据 / 配置的
后台作业不启动新的一轮，流程结束——成功、失败、抛异常都一样——后恢复；另一个切号正在进行时不排队，
直接回 ok=False、code=switch_in_progress。
"""
from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

from ..channels import procs
from . import auto, identity, locator, mutex, profiles, renew, sync, zcode_align
from .profiles import ProfileError

STAGES = ("precheck", "stop", "backup", "restore", "start", "verify", "rollback")

#: spec 里 post_restore / capture_meta 声明的钩子 → 模块。钩子只碰客户端的配置键，不碰会话库。
_HOOKS = {"zcode_align": zcode_align}


def _steps() -> list[dict]:
    return []


def _capture_meta(spec: dict, live_dir: Path) -> dict:
    """建档时按 spec 声明的钩子采集附加信息（ZCode：setting.json 的家族键子集）。拿不到就空。"""
    hook = _HOOKS.get(str(spec.get("capture_meta") or ""))
    if hook is None:
        return {}
    try:
        return hook.capture_meta(Path(live_dir))
    except Exception:
        return {}


def _post_restore(steps: list[dict], key: str, meta_uid: str, spec: dict, live_dir: Path) -> None:
    """还原后按 spec 声明的钩子做键级对齐（ZCode：provider / 家族选择 / 默认模型 / deviceMid）。

    为什么要这一步：ZCode 光换 credentials.json 客户端会显示「未登录」，还得把「认哪个账号」
    的那几个开关一起对齐（CreditDaddy 的价值就在这里）。fail-soft：钩子内部已把单文件失败
    降级成告警，这里再加一层兜底——对齐失败不能把「客户端已经关掉」的现场丢给用户。
    """
    hook = _HOOKS.get(str(spec.get("post_restore") or ""))
    if hook is None:
        return
    try:
        result = hook.apply(spec, Path(live_dir), profiles.read_meta(key, meta_uid))
    except Exception as e:
        _emit(steps, "restore", "warn", f"配置对齐没做完（{type(e).__name__}）：客户端可能显示未登录")
        return
    for warning in result.get("warnings") or []:
        _emit(steps, "restore", "warn", warning)
    changes = len(result.get("changes") or [])
    if changes:
        _emit(steps, "restore", "ok", f"已按账号对齐客户端配置（{changes} 项）")


def _align_provider(steps: list[dict], key: str, uid: str, spec: dict, live_dir: Path) -> dict:
    """切号后按服务端额度对齐 provider 家族（写权威键 + defaultModelSelection）。

    与 post_restore 的 fail-soft 相反：这里写不进去就抛给 switch() 回滚——
    「切了号但指错渠道」比没切更糟（客户端会落到需要真 API Key 的模板 provider 上，
    发消息就报「当前模型未配置 API Key」）。所以失败要么回滚要么明确报错，不许静默吞掉。
    """
    hook = _HOOKS.get(str(spec.get("post_restore_align") or ""))
    if hook is None:
        return {}
    result = hook.align_provider(spec, Path(live_dir), key=key, uid=uid)
    status = str(result.get("status") or "")
    if status == "aligned":
        _emit(steps, "restore", "ok",
              f"已按服务端额度对齐 provider 家族（{result.get('family')} / {result.get('kind')}"
              f" → {result.get('provider_id')}）")
    elif status == "already_aligned":
        _emit(steps, "restore", "ok", "provider 家族与服务端额度已经一致（不用改）")
    elif status == "read_only":
        _emit(steps, "restore", "warn", str(result.get("advice") or "这个账号的来源是只读，没有改客户端配置"))
    elif status == "no_plan":
        _emit(steps, "restore", "warn",
              f"没能从服务端确认这个账号的额度套餐（{result.get('reason') or '原因不明'}）：没有改家族选择")
    elif status == "plan_unavailable":
        # 目标套餐已经从客户端的供应商清单里消失（Start Plan 被官方停用后就是这样）：
        # 不写是对的，但必须说清楚，不能让用户以为「对齐跑过了」
        _emit(steps, "restore", "warn",
              f"没有按服务端额度对齐：{result.get('reason') or '目标套餐在客户端里已不存在'}；"
              "客户端里已经选不到这个套餐，请按「设置 → 模型设置」里现存的选项自己选一次")
    for warning in result.get("warnings") or []:
        _emit(steps, "restore", "warn", str(warning))
    return result


def _align_note(result: dict) -> str:
    """对齐没做成时给最终消息补一句说明（不静默）。"""
    status = str((result or {}).get("status") or "")
    if status in ("", "aligned", "already_aligned"):
        return ""
    if status == "read_only":
        return "（这个账号的凭据来源是只读，家族对齐只给了建议、没有改客户端配置）"
    return f"（没能按服务端额度对齐 provider 家族：{(result or {}).get('reason') or '原因不明'}）"


def _emit(steps: list[dict], stage: str, status: str, message: str) -> None:
    steps.append({"stage": stage, "status": status, "message": message})


# ---------------------------------------------------------------- 步骤 2/5 的钩子

def _default_stop(spec: dict) -> tuple[bool, str]:
    """关客户端：先发关闭消息等 8 秒，仍不退再强杀（procs.quit 已含这两步）。"""
    names = spec.get("process") or []
    if not procs.alive(names):
        return True, "客户端没有在运行"
    ok = procs.quit(names)
    return ok, "客户端已关闭" if ok else "客户端仍在运行（强制结束也没退），继续切换有风险"


def _default_start(spec: dict) -> tuple[bool, str]:
    """重启客户端：从定位配置的 exe 候选里找第一个存在的，无窗口拉起。

    找不到可执行文件时返回失败：快照已经还原好了，客户端没拉起来只是需要用户手动打开，
    调用方按"告警不阻断"处理。
    """
    from . import locator
    exe = locator.exe_path(spec)
    if not exe:
        return False, "没找到客户端的可执行文件，请手动打开客户端"
    try:
        subprocess.Popen([exe], **procs.hidden_options())
    except OSError as e:
        return False, f"启动客户端失败：{e}"
    return True, "客户端已启动"


# ---------------------------------------------------------------- 步骤 4 的残留清理

def clean_residue(spec: dict, live_dir: Path) -> list[str]:
    """删掉切换前必须清掉的残留（锁文件、WAL），返回删掉的路径。"""
    removed = []
    for rel in spec.get("residue") or []:
        target = live_dir / rel
        if target.exists():
            try:
                target.unlink()
                removed.append(rel)
            except OSError:
                pass
    return removed


# ---------------------------------------------------------------- 只算不切的预检

def _rel(path: str) -> str:
    return str(path or "").replace("\\", "/").strip("/")


def _under(base: Path, rel: str) -> Path:
    return base.joinpath(*_rel(rel).split("/")) if _rel(rel) else base


def _uid_problem(uid) -> str:
    """uid 不合法时返回给面板看的原因；合法返回空串。"""
    uid = str(uid or "").strip()
    if not uid:
        return "没有给出账号标识（uid）"
    if not profiles.uid_ok(uid):
        return f"账号标识不合法（仅允许字母、数字、下划线、连字符，1~64 位）：{uid!r}"
    return ""


def preflight(key: str, uid: str, spec: dict, *, probe_fn=identity.probe) -> dict:
    """只算不切的预检（dry-run）：把「真点切换会发生什么」算给面板看，一个文件都不写。

    返回 {"ok", "ready", "code", "message", "client", "target", "current", "files", "untouched", "steps"}。
    ready=False 时 code 是现在提交切换也会被挡住的原因：bad_uid / client_running / no_snapshot /
    bad_snapshot / snapshot_incomplete。ok 说的是「预检自己算完了」，和能不能切是两回事。

    这里只调用只读函数（探测、读快照、看进程、stat 会话库）：不备份、不还原、不写标记，也不关 / 起客户端。
    """
    steps = _steps()
    uid = str(uid or "").strip()
    live_dir = _live_dir(spec)
    names = spec.get("process") or []
    cold = spec.get("requires_stopped") is True
    running = bool(procs.alive(names))
    plan: dict = {
        "ok": True, "ready": False, "code": "", "message": "",
        "client": {"key": key, "name": spec.get("name") or key, "installed": locator.installed(spec),
                   "running": running, "requires_stopped": cold, "live_dir": str(live_dir)},
        "target": {"uid": uid, "name": uid, "snapshot": None, "in_client": False, "restore": "",
                   "bound_account": None},
        "current": {}, "files": [], "untouched": [], "steps": steps, "warnings": [],
    }
    problem = _uid_problem(uid)
    if problem:
        _emit(steps, "precheck", "error", problem)
        return {**plan, "code": "bad_uid", "message": problem}

    live = probe_fn(spec)
    marker = profiles.get_current(key)
    plan["current"] = {"uid": live.uid, "logged_in": bool(live.logged_in), "message": live.message,
                       "marker": marker,
                       "matches_marker": bool(live.logged_in) and (not marker or marker == live.uid)}
    _emit(steps, "precheck", "info" if live.logged_in else "warn",
          f"客户端当前登录：{live.uid or '未识别（或未登录）'}"
          + (f"，面板标记为 {marker}" if marker and marker != live.uid else ""))

    # 目标快照：几代、里面有哪些文件（只读；损坏就按「没有可用快照」算）
    info = profiles.probe(key, uid)
    snapshot_paths: set[str] = set()
    snapshot_error = ""
    if info["exists"]:
        try:
            snapshot_paths = {_rel(item["path"]) for item in profiles.read(key, uid)}
        except ProfileError as e:
            snapshot_error = e.message
    plan["target"]["snapshot"] = {name: info[name] for name in ("exists", "generations", "files", "saved_at", "probed_uid")}
    bound = sync.bindings(key).get(f"{key}|{uid}")
    if bound:
        plan["target"]["bound_account"] = bound
        plan["target"]["name"] = str(bound.get("alias") or uid)

    # 将要改写的文件：snapshot_files 整份替换，merge_files 只动几个键
    hook = _HOOKS.get(str(spec.get("post_restore") or ""))
    merge_keys = [str(k) for k in (getattr(hook, "MERGE_KEYS", None) or [])]
    for rel in (spec.get("snapshot_files") or spec.get("files") or []):
        path = _rel(rel)
        plan["files"].append({"path": path, "mode": "replace", "in_snapshot": path in snapshot_paths,
                              "in_live": _under(live_dir, path).is_file()})
    for rel in spec.get("merge_files") or []:
        path = _rel(rel)
        plan["files"].append({"path": path, "mode": "merge", "in_snapshot": False,
                              "in_live": _under(live_dir, path).is_file(), "keys": merge_keys})

    # 绝不动的文件（会话库 / 任务索引）：原样列出来，带上大小和 mtime，切完可以对照
    home = Path(procs.expand_path_template(str(spec["data_home"]))) if spec.get("data_home") else None
    for rel in spec.get("never_touch") or []:
        target = _under(home, rel) if home else _under(live_dir, rel)
        stat = target.stat() if target.is_file() else None
        plan["untouched"].append({"path": _rel(rel), "abs": str(target), "exists": stat is not None,
                                  "size": stat.st_size if stat else 0,
                                  "mtime_ns": stat.st_mtime_ns if stat else 0})

    # 真点切换会走哪条路（和 switch() 的判断顺序一致，只是不写）
    target_live = bool(live.logged_in and live.uid == uid)
    in_client = identity.has_profile(spec, uid)
    plan["target"]["in_client"] = in_client
    warnings: list[str] = []
    if target_live:
        plan["target"]["restore"] = "none"
    elif in_client:
        plan["target"]["restore"] = "profile"
    elif info["exists"]:
        plan["target"]["restore"] = "snapshot"
    elif renew.enabled(spec):
        plan["target"]["restore"] = "recover"
    elif auto.can_synthesize(key, spec) and auto.credential_for(key, uid):
        plan["target"]["restore"] = "auto_build"
    if not plan["client"]["installed"]:
        warnings.append("没找到客户端的可执行文件：文件照样还原，但客户端需要你手动打开")
    if live.logged_in and marker and marker != live.uid:
        warnings.append(f"探测到当前登录为 {live.uid}，与面板标记 {marker} 不一致：切换时不会回写账号槽，防止误覆盖")

    def finish(ready: bool, code: str, message: str) -> dict:
        return {**plan, "ready": ready, "code": code, "message": message, "warnings": warnings}

    if cold and running:
        _emit(steps, "stop", "error", "客户端正在运行：请先完全退出客户端再切换（这类客户端不替你关）")
        return finish(False, "client_running", "客户端正在运行，请先退出客户端后再切换")
    if cold:
        _emit(steps, "stop", "ok", "客户端没有在运行：不需要关闭，切换后由这里启动")
    if snapshot_error:
        _emit(steps, "precheck", "error", f"账号 {uid} 的快照损坏：{snapshot_error}")
        return finish(False, "bad_snapshot", f"账号 {uid} 的快照不可用，请重新建档")
    if spec.get("snapshot_files") and info["exists"] and not target_live and not in_client:
        absent = [f["path"] for f in plan["files"] if f["mode"] == "replace" and not f["in_snapshot"]]
        if absent:
            _emit(steps, "precheck", "error", f"账号 {uid} 的快照里缺少 {'、'.join(absent)}：还原后登录态可能还是当前账号")
            return finish(False, "snapshot_incomplete", f"账号 {uid} 的快照不完整（缺 {'、'.join(absent)}），请重新建档")
    if plan["target"]["restore"] == "none":
        _emit(steps, "precheck", "ok", f"客户端当前登录的就是账号 {uid}，无需切换")
        return finish(True, "", f"客户端登录着的就是账号 {uid}，不用切换")
    if plan["target"]["restore"] == "snapshot":
        _emit(steps, "precheck", "ok", f"账号 {uid} 已有快照，可以直接切换")
    elif plan["target"]["restore"] == "profile":
        _emit(steps, "precheck", "ok", f"客户端里已保存账号 {uid} 的档案，可以直接切换")
    elif plan["target"]["restore"] in ("recover", "auto_build"):
        _emit(steps, "precheck", "info", "账号没有客户端快照：切换时会自动补建")
    else:
        hint = auto.missing_hint(key, uid, spec, live.uid)
        _emit(steps, "precheck", "error", f"账号 {uid} 没有快照：{hint}")
        return finish(False, "no_snapshot", f"账号 {uid} 没有快照：{hint}")
    for warning in warnings:
        _emit(steps, "precheck", "warn", warning)
    return finish(True, "", f"可以切换到账号 {uid}：改写 {len(plan['files'])} 个文件，会话库不动")


# ---------------------------------------------------------------- 主流程

def switch(key: str, uid: str, spec: dict, confirm: bool = False, *,
           stop_fn=_default_stop, start_fn=_default_start,
           probe_fn=identity.probe, verify_fn=identity.verify) -> dict:
    """六步切换。返回 {"ok", "steps", "uid", "rolled_back", "message"}。

    confirm 必须为 True（面板弹确认后才提交），否则直接拒绝——会关掉用户正在用的客户端。
    """
    with mutex.suspend(f"切换 {key} → 账号 {uid}") as gate:
        if not gate.held:
            return _busy_steps(uid)
        return _switch_steps(key, uid, spec, confirm, stop_fn=stop_fn, start_fn=start_fn,
                             probe_fn=probe_fn, verify_fn=verify_fn)


def _busy_steps(uid: str | None = None) -> dict:
    """另一个切号正在进行：本次不排队、不碰客户端。"""
    steps = _steps()
    _emit(steps, "precheck", "error", mutex.BUSY_MESSAGE)
    return {"ok": False, "steps": steps, "rolled_back": False,
            "code": "switch_in_progress", "message": mutex.BUSY_MESSAGE,
            **({"uid": uid} if uid is not None else {})}


def _switch_steps(key: str, uid: str, spec: dict, confirm: bool, *, stop_fn, start_fn, probe_fn, verify_fn) -> dict:
    """六步切换本体，在 mutex.suspend() 里面跑（见 switch）。"""
    steps = _steps()
    problem = _uid_problem(uid)
    if problem:
        # 账号标识会拼进快照路径：不合法的在这里就挡回去，不让它变成 500
        _emit(steps, "precheck", "error", problem)
        return {"ok": False, "steps": steps, "uid": uid, "rolled_back": False,
                "code": "bad_uid", "message": "账号标识不合法"}
    live_dir = _live_dir(spec)
    rolled_back = False
    if confirm is not True:
        _emit(steps, "precheck", "error", "切换会关闭并重启客户端，请在面板确认后再提交")
        return {"ok": False, "steps": steps, "uid": uid, "rolled_back": False, "message": "未确认"}

    # ── 0 幂等：客户端登录着的就是目标账号 → 不关、不写、只补标记 ─────────────
    # （CreditDaddy 的 alreadyActive：同一账号再点一次不能重写文件）
    live = probe_fn(spec)
    if spec.get("skip_when_active") and live.logged_in and live.uid == uid:
        _emit(steps, "precheck", "ok", f"客户端当前登录的就是账号 {uid}，无需切换")
        _emit(steps, "verify", "ok", f"校验通过：客户端当前登录的正是账号 {uid}")
        profiles.set_current(key, uid)
        return {"ok": True, "steps": steps, "uid": uid, "rolled_back": False,
                "message": f"已是账号 {uid}，无需切换（没有改动任何文件）"}

    # ── 0b 运行中守卫：这类客户端必须由用户自己先关（requires_stopped） ─────────
    # 客户端会把内存里的旧登录覆盖回文件（本机实测切号后 7 秒就被回写），所以不提供「强制切换」：
    # 在跑就拒绝，零改动。守卫放在任何写入之前——预检里的自动建檔也会读它的现场。
    if spec.get("requires_stopped") is True and procs.alive(spec.get("process") or []):
        _emit(steps, "stop", "error",
              "客户端正在运行：请先完全退出客户端再切换（运行中写它的登录态会被内存里的旧值覆盖）")
        return {"ok": False, "steps": steps, "uid": uid, "rolled_back": False,
                "code": "client_running",
                "message": "客户端正在运行，请先退出客户端后再切换"}

    # ── 1 预检：目标快照存在（或客户端里已保存该账号档案）；没有就自动建档 / 合成（P9 补） ──
    info = profiles.probe(key, uid)
    has_profile = identity.has_profile(spec, uid)
    if not info["exists"] and not has_profile:
        if renew.enabled(spec):
            # 独立会话原则（2026-12-24）：WorkBuddy 的客户端快照不能用账号库凭据合成——
            # 那等于把同一条一次性 refreshToken 交给两个消费者，两边各续一次就互相吊销。
            # 交给下面的 recover_snapshot 走浏览器授权新建一条独立会话。
            _emit(steps, "precheck", "info", "账号没有客户端快照：改用浏览器授权新建一条独立登录会话")
        else:
            built = auto.ensure_slot(key, uid, spec, live_dir=live_dir)
            if not built["ok"]:
                _emit(steps, "precheck", "error", f"账号 {uid} 没有快照：{built['message']}")
                return {"ok": False, "steps": steps, "uid": uid, "rolled_back": False, "message": "没有快照"}
            _emit(steps, "precheck", "ok", f"自动建档：{built['message']}")
        info = profiles.probe(key, uid)
    marker = profiles.get_current(key)
    _emit(steps, "precheck", "info" if live.logged_in else "warn",
          f"客户端当前登录：{live.uid or '未识别（或未登录）'}"
          + (f"，面板标记为 {marker}" if marker and marker != live.uid else ""))

    # ── 1b 目标快照续期校验 + 自动恢复（会话可能已被服务端判失效的客户端，如 WorkBuddy） ──
    # 槽里的登录会话若已经失效，还原后客户端续期会被拒、弹「登录已过期」并要求重新登录。
    # 这里先续期；被拒就依次试账号库凭据、浏览器里现有的登录态（客户端授权页）自动恢复，
    # 任一成功 → 新令牌写回快照再还原；都失败才拒绝切换并说清楚，客户端与当前登录的账号都不动。
    target_live = bool(live.logged_in and live.uid == uid)
    if renew.enabled(spec) and not target_live:
        fresh = renew.recover_snapshot(key, uid, spec)
        if not fresh["ok"]:
            _emit(steps, "precheck", "error",
                  f"账号 {uid} 的登录会话已失效，自动恢复没有成功（{fresh['message']}）。"
                  f"已中止切换（当前登录的账号没有被改动）：请登录一次该账号"
                  f"（客户端登录会弹浏览器授权页，扫码一次即可），之后就能直接切换")
            return {"ok": False, "steps": steps, "uid": uid, "rolled_back": False,
                    "message": f"账号 {uid} 的登录会话已失效，自动恢复没有成功，已中止切换：请登录一次该账号"}
        _emit(steps, "precheck", "ok", fresh["message"])

    # ── 2 关客户端 ──────────────────────────────────────────────────────────
    if spec.get("requires_stopped") is True:
        # requires_stopped 的客户端上面已经确认在跑了就不往下走：这里只补一步「已退出」的进度
        stopped, stop_msg = True, "客户端没有在运行"
    else:
        stopped, stop_msg = stop_fn(spec)
    _emit(steps, "stop", "ok" if stopped else "error", stop_msg)
    if not stopped:
        # 客户端还在跑的时候写它的登录态文件会撞文件锁、也可能被它自己再写回去：
        # 不继续，直接失败（没有动过任何文件，不需要回滚）
        return {"ok": False, "steps": steps, "uid": uid, "rolled_back": False,
                "message": f"{stop_msg}：请手动退出客户端后重试"}

    # ── 3 备份当前：存为 last；探测 uid 与标记一致才回写账号槽 ───────────────
    profiles.backup_last(key, live_dir, probed_uid=live.uid if live.logged_in else marker,
                         snapshot_files=spec.get("snapshot_files"),
                         meta=_capture_meta(spec, live_dir))
    _emit(steps, "backup", "ok", "切换前的现场已备份到 last 快照")
    if live.logged_in and (live.uid == marker or not marker):
        # 标记为空（从没手工建过档）时按探测到的登录 uid 自动建档：写的是这个 uid 自己的槽，
        # 不会拿别的账号的现场覆盖谁；有了这条，"登录过就能切"不再依赖用户先手点建档。
        try:
            profiles.save(key, live.uid, live_dir,
                          meta={**_capture_meta(spec, live_dir),
                                "probed_uid": live.uid, "auto": live.uid != marker},
                          snapshot_files=spec.get("snapshot_files"))
            auto.auto_bind(key, live.uid)
            _emit(steps, "backup", "ok", f"客户端当前登录的账号 {live.uid} 的登录态已"
                  + ("回写其快照" if live.uid == marker else "自动建档为它的快照"))
        except ProfileError as e:
            _emit(steps, "backup", "warn", f"回写账号 {live.uid} 的快照失败（不影响切换）：{e.message}")
    elif live.logged_in and live.uid != marker:
        _emit(steps, "backup", "warn",
              f"探测到当前登录为 {live.uid}，与面板标记 {marker or '（空）'} 不一致，跳过回写账号槽，防止误覆盖")
    else:
        _emit(steps, "backup", "warn", "客户端当前没有可识别的登录会话，跳过回写账号槽")

    # ── 4 清残留 + 切换账号：客户端内已保存目标档案就直接切档案，否则还原目标快照 ──
    removed = clean_residue(spec, live_dir)
    if removed:
        _emit(steps, "restore", "info", f"已清理残留文件：{'、'.join(removed)}")
    target_in_client = identity.has_profile(spec, uid)
    try:
        if target_live and renew.enabled(spec):
            # 客户端登录着的就是目标账号：不用还原（还原反而可能拿旧令牌盖掉客户端刚续期的现场）
            _emit(steps, "restore", "ok", f"客户端当前登录的就是账号 {uid}，无需还原快照")
        elif target_in_client:
            switched = identity.switch_to_profile(spec, uid)
            label = f"（{switched['name']}）" if switched.get("name") else ""
            _emit(steps, "restore", "ok", f"已切换到账号 {uid}{label}（客户端内已保存的账号档案）")
        else:
            result = profiles.restore(key, uid, live_dir)
            _emit(steps, "restore", "ok", f"已还原账号 {uid} 的快照（{result['files']} 个文件）")
    except Exception as e:
        # 快照/档案切换失败：先还原 last（= 切换前现场）再重启，与 §3.9 第 6 步一致
        reason = getattr(e, "message", "") or str(e)
        _emit(steps, "restore", "error", f"切换到账号 {uid} 失败：{reason}")
        try:
            last = profiles.restore_last(key, live_dir)
            _emit(steps, "rollback", "ok", f"已还原切换前的 last 快照（{last['files']} 个文件）")
        except ProfileError as re:
            _emit(steps, "rollback", "warn", f"last 快照也不可用：{re.message}")
        return _fail(steps, uid, stop_fn, start_fn, spec,
                     f"切换到账号 {uid} 失败：{reason}", live_dir=live_dir, key=key)

    # ── 4b 键级对齐：还原完的凭据还得让客户端「认」这个账号（fail-soft） ──────
    _post_restore(steps, key, uid, spec, live_dir)

    # ── 4c 按服务端额度对齐 provider 家族（严格：写不进去就回滚） ──────────────
    # 客户端真正消费的是 setting.json 的 providerFamilyConnectionSelections[family].kind
    # （legacy 迁移的一次性产物，迁移后 modelProviderFamilySelectedKeys 不再被消费）。
    # 家族归属的权威来源是服务端 billing/balance 的 providerId —— 不用本地配置猜。
    try:
        align_result = _align_provider(steps, key, uid, spec, live_dir)
    except Exception as e:
        _emit(steps, "restore", "error", f"按服务端额度对齐 provider 家族失败（{type(e).__name__}：{e}）")
        try:
            last = profiles.restore_last(key, live_dir)
            _emit(steps, "rollback", "ok", f"已还原切换前的 last 快照（{last['files']} 个文件）")
        except ProfileError as re:
            _emit(steps, "rollback", "warn", f"last 快照也不可用：{re.message}")
        return _fail(steps, uid, stop_fn, start_fn, spec,
                     f"切号后按服务端额度对齐 provider 家族失败：{e}", live_dir=live_dir, key=key)
    note = _align_note(align_result)

    # ── 5 重启客户端 ───────────────────────────────────────────────────────
    before = b""
    if renew.enabled(spec):
        try:                        # 还原后的现场字节：客户端自己续期会改写它，比对用
            before = (Path(live_dir) / renew.auth_rel(spec)).read_bytes()
        except OSError:
            before = b""
    started, start_msg = start_fn(spec)
    _emit(steps, "start", "ok" if started else "warn", start_msg)

    # ── 6 校验 + 回滚 ──────────────────────────────────────────────────────
    result = verify_fn(spec, uid)
    if result.uid == uid:
        profiles.set_current(key, uid)
        _emit(steps, "verify", "ok", f"校验通过：客户端当前登录的正是账号 {uid}")
        if renew.enabled(spec):
            # 客户端启动后可能自己续期改写 auth 文件：把新现场回写目标快照，别让槽里的令牌比
            # 客户端现场旧（旧了下次切前还要再向服务端续期一次，多一次失败面）
            captured = renew.capture_after_start(key, uid, spec, live_dir, before, probe=probe_fn)
            _emit(steps, "verify", "ok" if captured["ok"] else "info", captured["message"])
        return {"ok": True, "steps": steps, "uid": uid, "rolled_back": False,
                "message": f"已切换至账号 {uid}" + note}
    # 校验超时/不符：豆包这类没有校验的客户端只确认进程存活；其余告警但不算失败
    _emit(steps, "verify", "warn",
          f"{result.message}（快照已恢复、客户端已启动；如客户端显示不是账号 {uid}，请手动登录后重新建档）")
    state = str(getattr(result, "state", "") or "")
    if spec.get("rollback_on_verify_fail") and state != "file_only":
        # 校验不符说明写进去的凭据客户端没接受（或被回写）：留着不如回去。
        # file_only 不在此列——文件没被覆盖说明确实写进去了，来回抖比让用户看一眼更糟。
        undo = rollback(key, spec, start_fn=start_fn, stop_fn=stop_fn)
        steps.extend(undo["steps"])
        if undo["ok"]:
            return {"ok": False, "steps": steps, "uid": uid, "rolled_back": True,
                    "code": "verify_failed",
                    "message": f"校验未通过：{result.message}；已回滚到切换前的登录态"}
        return {"ok": False, "steps": steps, "uid": uid, "rolled_back": False,
                "code": "verify_failed",
                "message": f"校验未通过：{result.message}；回滚也没成功：{undo['message']}，请手动打开客户端核对"}
    profiles.set_current(key, uid)
    return {"ok": True, "steps": steps, "uid": uid, "rolled_back": False,
            "message": f"已切换至账号 {uid}，但登录身份未确认，请打开客户端核对" + note}


def _fail(steps: list[dict], uid: str, stop_fn, start_fn, spec: dict, message: str, *,
          live_dir: Path | None = None, key: str = "") -> dict:
    """失败收尾：尽力拉回客户端（回滚快照也由调用方先做），返回失败结果。"""
    if live_dir is not None and key:
        _post_restore(steps, key, "last", spec, live_dir)     # 回滚到 last 后也要按它对齐配置
    started, _ = start_fn(spec)
    _emit(steps, "rollback", "warn" if started else "error",
          f"切换失败，已重启客户端；{message}" + ("" if started else "（客户端没拉起来，请手动打开）"))
    return {"ok": False, "steps": steps, "uid": uid, "rolled_back": True, "message": message}


def rollback(key: str, spec: dict, *, start_fn=_default_start, stop_fn=_default_stop) -> dict:
    """一键回滚：把 last 快照还原回去并重启客户端。

    客户端在运行的话先关掉（回滚也要避免写坏在跑的登录态）；关不掉就中止。
    回滚成功后把面板标记恢复成 last 里记录的"切换前登录身份"（没有记录就保持原样）。
    回滚也在「切号互斥」里跑：切换流程校验失败时会在已持有锁的线程里调到这里，沿用同一把锁。
    """
    with mutex.suspend(f"回滚 {key}") as gate:
        if not gate.held:
            return _busy_steps()
        return _rollback_steps(key, spec, start_fn=start_fn, stop_fn=stop_fn)


def _rollback_steps(key: str, spec: dict, *, start_fn, stop_fn) -> dict:
    """一键回滚本体，在 mutex.suspend() 里面跑（见 rollback）。"""
    steps = _steps()
    live_dir = _live_dir(spec)
    names = spec.get("process") or []
    if procs.alive(names):
        stopped, msg = stop_fn(spec)
        _emit(steps, "stop", "ok" if stopped else "error", msg)
        if not stopped:
            return {"ok": False, "steps": steps, "message": f"{msg}：请手动退出客户端后重试"}
    # 残留必须一起清掉：上次掉线时客户端写的登出标记（workbuddy-desktop.info.logged-out）还在，
    # 只还原 auth 文件而不清它，客户端启动会直接命中「logoutMarkerHit」又自行登出。
    removed = clean_residue(spec, live_dir)
    if removed:
        _emit(steps, "restore", "info", f"已清理残留文件：{'、'.join(removed)}")
    try:
        result = profiles.restore_last(key, live_dir)
        _emit(steps, "restore", "ok", f"已从 last 快照回滚（{result['files']} 个文件）")
    except ProfileError as e:
        _emit(steps, "restore", "error", f"回滚失败：{e.message}")
        return {"ok": False, "steps": steps, "message": e.message}
    _post_restore(steps, key, "last", spec, live_dir)
    started, msg = start_fn(spec)
    _emit(steps, "start", "ok" if started else "warn", msg)
    previous = profiles.read_meta(key, "last").get("probed_uid") or ""
    if previous:
        profiles.set_current(key, previous)
    return {"ok": True, "steps": steps, "message": "已回滚到切换前的登录态"}


def save_current(key: str, uid: str, spec: dict, *,
                 probe_fn=identity.probe, stop_fn=_default_stop, start_fn=_default_start) -> dict:
    """建档：为"客户端当前登录的这个账号"建立/更新快照。

    与切换不同，建档要先把客户端关掉再读（防止文件锁下拷贝缺文件生成坏快照），
    关掉后探测到的 uid 必须与传入的 uid 一致才落盘（防误覆盖守卫）。

    requires_stopped 的客户端（ZCode：启动后会把内存里的旧登录写回文件）一律不替用户关：
    在跑就拒绝建档（零调用、零写入），没在跑就不关也不起，现场保持原样。

    建档读的是客户端现场：同样在「切号互斥」里跑，免得读到一半被后台作业回写的令牌。
    """
    with mutex.suspend(f"建档 {key} → 账号 {uid}") as gate:
        if not gate.held:
            return _busy_steps()
        return _save_current_steps(key, uid, spec, probe_fn=probe_fn, stop_fn=stop_fn, start_fn=start_fn)


def _save_current_steps(key: str, uid: str, spec: dict, *, probe_fn, stop_fn, start_fn) -> dict:
    """建档本体，在 mutex.suspend() 里面跑（见 save_current）。"""
    steps = _steps()
    problem = _uid_problem(uid)
    if problem:
        _emit(steps, "precheck", "error", problem)
        return {"ok": False, "steps": steps, "code": "bad_uid", "message": "账号标识不合法"}
    live_dir = _live_dir(spec)
    cold = spec.get("requires_stopped") is True
    if cold:
        if procs.alive(spec.get("process") or []):
            _emit(steps, "stop", "error",
                  "客户端正在运行：请先完全退出客户端再建档（运行中拷它的登录态会缺文件，也拦不住客户端回写）")
            return {"ok": False, "steps": steps, "code": "client_running",
                    "message": "客户端正在运行，请先退出客户端后再建档"}
        _emit(steps, "stop", "ok", "客户端没有在运行：不需要关闭")
    else:
        stopped, msg = stop_fn(spec)
        _emit(steps, "stop", "ok" if stopped else "error", msg)
        if not stopped:
            # 运行中的客户端还在写登录态文件：这时拷贝会缺文件、生成坏快照，直接拒绝
            return {"ok": False, "steps": steps, "message": f"{msg}：请手动退出客户端后重试"}
    live = probe_fn(spec)
    if str(getattr(live, "code", "") or "") in identity.HARD_ERRORS:
        # 登录态文件缺失 / 读不出来：这样的现场存下来还原回去也登不上，还会把已有的好快照挤掉
        _emit(steps, "precheck", "error", f"登录态文件不可用：{live.message}")
        _restart(steps, start_fn, spec, cold)
        return {"ok": False, "steps": steps, "code": str(getattr(live, "code", "") or ""),
                "message": f"登录态文件不可用：{live.message}；没有凭据的快照还原回去也登不上，已拒绝建档"}
    if live.logged_in and live.uid != uid:
        _emit(steps, "precheck", "error",
              f"客户端当前登录的是 {live.uid}，与要建档的账号 {uid} 不一致，已拒绝建档（防止用别的账号的登录态覆盖这个账号的快照）")
        _restart(steps, start_fn, spec, cold)
        return {"ok": False, "steps": steps, "message": "当前登录与目标账号不一致"}
    try:
        result = profiles.save(key, uid, live_dir, meta={"probed_uid": live.uid or uid},
                               snapshot_files=spec.get("snapshot_files"))
        profiles.set_current(key, uid)
        _emit(steps, "backup", "ok",
              f"账号 {uid} 的快照已保存（{result['files']} 个文件，含两代备份）")
    except ProfileError as e:
        _emit(steps, "backup", "error", e.message)
        _restart(steps, start_fn, spec, cold)
        return {"ok": False, "steps": steps, "message": e.message}
    _restart(steps, start_fn, spec, cold)
    return {"ok": True, "steps": steps, "message": f"已为账号 {uid} 建档"}


def _restart(steps: list[dict], start_fn, spec: dict, cold: bool) -> None:
    """建档过程中关过客户端才需要拉起来；冷客户端（requires_stopped）本来就没关，也不替用户起。"""
    if cold:
        return
    _start_quiet(steps, start_fn, spec)


def _start_quiet(steps: list[dict], start_fn, spec: dict) -> None:
    started, msg = start_fn(spec)
    _emit(steps, "start", "ok" if started else "warn", msg)


def _live_dir(spec: dict) -> Path:
    """客户端的登录态数据目录；支持 data_dir_setting（客户端把数据目录挪到别的盘）。"""
    return locator.live_dir(spec)
