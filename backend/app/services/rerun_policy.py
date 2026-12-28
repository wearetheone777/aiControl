"""补跑（手动重跑）的准入判定：什么能点、为什么不能点。

只判定、不执行、不落库。签到看板（每一行给不给「重新跑」）、任务列表、单个补跑接口与批量补跑
都读这一份，四处口径不会各说各话。

判定只复用既有结论，不新增策略：
  · base.retryable() —— 再跑一次有没有意义（限流 / 网络 / 平台短暂异常 = 有）；
  · base.TERMINAL_RESULTS / NO_RETRY_CODES —— 平台明确拒绝、设备被占、凭据与配置问题；
  · base.MANUAL —— 待完成条件（须等平台业务条件，如「30 日内首次付费」）。
失败分层与 checkin_history.failure_kind 同口径（那边管展示、这边管能不能再跑），
之所以另写一份而不直接引用：checkin_history → checkin_board → 本模块，直接引用会成环；
两边的一致性由 tests/test_rerun.py::test_failure_layer_matches_history 兜住。

本模块不改退避策略，也不改三态定义。
"""
from __future__ import annotations

from ..adapters import base
from . import result_state

# 拒绝原因码：接口原样带给面板，面板按它决定按钮与文案（不解析中文）
REASON_SUCCESS = "success"
REASON_NO_ACTIVITY = "no_activity"
REASON_MANUAL = "manual"
REASON_RELOGIN = "relogin"
REASON_TERMINAL = "terminal"
REASON_DELETED = "deleted"
REASON_MISSING = "missing"
REASON_NOT_RUN = "not_run"
REASON_NO_RUN = "no_run"
REASON_RUNNING = "running"

#: 失败分层（与 checkin_history.failure_kind 同源）
LAYER_TEMPORARY = "temporary"
LAYER_TERMINAL = "terminal"
LAYER_RELOGIN = "relogin"
LAYER_MANUAL = "manual"      # 只在准入判定里用；checkin_history 把 manual 归到 unknown（那边不算失败）
LAYER_UNKNOWN = "unknown"

SUCCESS_RESULTS = result_state.DONE_RESULTS
NO_ACTIVITY_RESULTS = result_state.NO_ACTIVITY_RESULTS
# 凭据 / 客户端账号类结果码：重试多少次都一样，只能本人重新登录或重新导入
RELOGIN_CODES = ("no_credential", "client_account_mismatch", "client_account_missing")
# 续期 / 鉴权失败里「重试只会更糟」的两类（authfail 三段式）
RELOGIN_AUTH = ("revoked", "expired")


def failure_layer(result, code: str = "", detail: dict | None = None) -> str | None:
    """一条结果属于哪一层；不是失败（成功 / 已领取 / 无活动 / 还没有结果）返回 None。

    判定顺序与 checkin_history.failure_kind 完全一致：
      1. no_session / 凭据·客户端账号码 / authfail 判成 revoked·expired → relogin；
      2. base.retryable（冷却 / 未知失败 / 非终态码的失败）→ temporary；
      3. 终态结果码与 NO_RETRY_CODES → terminal；
      4. 剩下说不清的 → unknown。
    """
    text = str(result or "")
    code = str(code or "")
    detail = detail if isinstance(detail, dict) else {}
    if not text or text in SUCCESS_RESULTS or text in NO_ACTIVITY_RESULTS:
        return None
    if text == "no_session" or code in RELOGIN_CODES:
        return LAYER_RELOGIN
    if str(detail.get("auth_failure") or "") in RELOGIN_AUTH:
        return LAYER_RELOGIN
    if base.retryable(text, code):
        return LAYER_TEMPORARY
    if code in base.NO_RETRY_CODES or text in base.TERMINAL_RESULTS:
        return LAYER_TERMINAL
    return LAYER_UNKNOWN


def _allowed(layer: str, reason: str) -> dict:
    return {"allowed": True, "reason_code": "", "reason": reason, "layer": layer}


def _refuse(reason_code: str, reason: str, layer: str = "") -> dict:
    return {"allowed": False, "reason_code": reason_code, "reason": reason, "layer": layer}


def _tail(message: str) -> str:
    text = " ".join(str(message or "").split())
    return f" —— 平台原话：{text}" if text else ""


def decide_checkin(*, result, code: str = "", detail: dict | None = None, account_status: str = "active",
                   has_record: bool = True, message: str = "") -> dict:
    """一条签到记录能不能手动重跑：{allowed, reason_code, reason, layer}。

    拒绝的四类：
      · 已成功（ok / already）、无可领（inactive / unsupported / no_entry）——没有可做的事；
      · 待完成条件（manual）——要等平台业务条件（真实付费、被邀请人行为），重跑不会变；
      · 需重新登录（no_session / 凭据与客户端账号码 / 吊销·过期）——只有本人能解开；
      · 终态失败（设备被占、账号受限、渠道拦截、凭据与配置类不可重试码）——再跑结果一样。
    放行的是临时失败（限流 / 网络 / 平台短暂异常 / 说不清的失败）。
    """
    if not has_record:
        return _refuse(REASON_NOT_RUN, "当天没有签到记录：没有可重跑的目标")
    if str(account_status or "active") == "deleted":
        return _refuse(REASON_DELETED, "账号在回收站里：重跑不会执行，先恢复账号")
    text = str(result or "")
    if text in SUCCESS_RESULTS:
        return _refuse(REASON_SUCCESS, "已成功：这条签到记录已经签上了（此前已签过也算），补跑没有可做的事")
    if text in NO_ACTIVITY_RESULTS:
        return _refuse(REASON_NO_ACTIVITY, "无可领：平台本期没有可领的签到项，重跑结果不会变")
    if text == base.MANUAL:
        return _refuse(REASON_MANUAL,
                       "待完成条件：需平台业务条件（例如「30 日内首次付费」）才能完成，重跑不会变" + _tail(message),
                       LAYER_MANUAL)
    layer = failure_layer(text, code, detail)
    if layer == LAYER_RELOGIN:
        return _refuse(REASON_RELOGIN,
                       "需重新登录：登录态已失效，重跑不会变，请重新登录或重新导入凭据" + _tail(message), layer)
    if layer == LAYER_TERMINAL:
        return _refuse(REASON_TERMINAL,
                       "终态失败：平台明确拒绝或凭据 / 配置问题（如凭据被吊销、设备被占用），再跑一次结果也不会变"
                       + _tail(message), layer)
    if layer == LAYER_UNKNOWN:
        return _allowed(LAYER_UNKNOWN, "可重跑：上一次是未分类失败（自动补跑不重试它），这里允许手动重跑一次")
    return _allowed(LAYER_TEMPORARY, "可重跑：上一次是临时失败（限流 / 网络 / 平台短暂异常），手动重跑一次有意义")


def decide_task(*, has_run: bool, run_status: str = "", units=None, message: str = "") -> dict:
    """一个任务能不能手动补跑：看它最近一次运行的结果。

    有可重跑的项（临时失败 / 未分类失败）就放行；其余项照旧不会被这次补跑重新提交（当天已有结论的
    签到、已完成的目标本来就幂等跳过）。一项可重跑的都没有时给出最主要的原因：需重登 > 终态 > 待完成条件。
    """
    if not has_run:
        return _refuse(REASON_NO_RUN, "任务还没有运行记录：没有失败项可重跑（要跑就用「立即运行」）")
    if str(run_status or "") == "running":
        return _refuse(REASON_RUNNING, "上一次运行还没结束：等它跑完再试")
    live = [u for u in (units or []) if isinstance(u, dict) and not u.get("skipped")]
    layers = [failure_layer(u.get("result"), u.get("code") or "", u.get("detail")) for u in live]
    manual = sum(1 for u in live if str(u.get("result") or "") == base.MANUAL)
    rerunnable = [layer for layer in layers if layer in (LAYER_TEMPORARY, LAYER_UNKNOWN)]
    if rerunnable:
        return {"allowed": True, "reason_code": "", "layer": rerunnable[0],
                "rerunnable": len(rerunnable),
                "reason": f"可重跑：上一次运行有 {len(rerunnable)} 项属于临时失败，可以再跑一次"}
    if str(run_status or "") == "success" or (not live and not manual):
        return _refuse(REASON_SUCCESS, "已成功：上一次运行没有失败项，补跑没有可做的事")
    buckets = ((LAYER_RELOGIN, REASON_RELOGIN), (LAYER_TERMINAL, REASON_TERMINAL))
    for layer, code in buckets:
        count = sum(1 for item in layers if item == layer)
        if not count:
            continue
        text = {LAYER_RELOGIN: f"需重新登录：{count} 项登录态已失效，重跑不会变，请重新登录或重新导入凭据",
                LAYER_TERMINAL: f"终态失败：{count} 项被平台明确拒绝或属凭据 / 配置问题，再跑一次结果也不会变"}[layer]
        return _refuse(code, text + _tail(message), layer)
    if manual:
        return _refuse(REASON_MANUAL,
                       f"待完成条件：{manual} 项要等平台业务条件（例如「30 日内首次付费」），重跑不会变"
                       + _tail(message), LAYER_MANUAL)
    return _refuse(REASON_TERMINAL, "没有可重跑的失败项" + _tail(message), LAYER_TERMINAL)
