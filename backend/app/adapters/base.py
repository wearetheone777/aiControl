"""统一适配器接口与结果状态机（docs/PLAN-github-fusion.md §3.2）。

融合调研项目的能力划分：
  probe()      -> 是否登录/登录态有效（credit-board / baidang201 的只读探测）
  capabilities()-> 支持哪些动作
  checkin()    -> 只签到，幂等（Minatoxiaohu / agent-auto-signin 思路）
  claim()      -> 领取任务/奖励，与签到分离
  balance()    -> 只读余额，不写操作
  reconcile()  -> 巡检补签（baidang201 巡检兜底）
  growth()     -> 成长中心，逐项执行、逐项返回结果
所有方法返回统一 AdapterResult，禁止盲目重试（runner 层控制）。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

# ---- 结果状态 ----
# 当日终态：再跑结果也不会变，runner 据此做每日幂等（失败、冷却、登录失效都不是终态，补跑会重试）
TERMINAL_RESULTS = ("ok", "already", "inactive", "device_rejected", "restricted", "channel_blocked", "skipped")
# 计入"成功"的终态：ok / already 是签上了，inactive 是平台本来就没有活动
OK_RESULTS = ("ok", "already", "inactive")
# 账号所在的平台没有这个动作（Trae 没有成长中心之类）：不是失败，当天也不用再试
UNSUPPORTED = "unsupported"
SETTLED_RESULTS = (*TERMINAL_RESULTS, UNSUPPORTED)
# 自动化做不到、只能等平台侧业务条件（真实付费、被邀请人后续行为）的项：既不是失败，也不是瞬时失败。
# 再查一百次也还是同一个「已完成 4/5；未完成：30 日内首次付费」，所以补跑阶梯不重试（见 retryable）；
# 任务结论也不算失败，但会单独报「需平台条件 N 项」（见 task_service._classify）。
MANUAL = "manual"
# 配置问题：再试多少次结果都一样，补跑阶梯不再重试。
# 末尾几个是客户端通道的：没装客户端、宿主不支持、通道被关、客户端里登录的不是这个账号
# 当天不自动重试的失败码：凭据/配置问题，以及豆包 710010702（裸接口被风控拒绝；
# 反复重试可能让会话被平台降权，见 docs/REAL-WORLD-VERIFICATION.md）
# 写请求已发出但没拿到可确认结果（超时 / 连接重置 / 5xx）：结果未知，当天补跑不再自动重发
WRITE_UNKNOWN_CODE = "write_result_unknown"
# rotation 是 Qoder 的「今天轮到别人、明天再领」：确定性结论，当天再试也不会变（2026-12-28
# 与三段式对齐时补进来——它原来走 cooldown 分支，被补跑阶梯一路排到截止时间，每轮空打一次 gate）
NO_RETRY_CODES = ("no_credential", "unimplemented", "intl", "client_missing", "unsupported_host", "channel_disabled",
                  "channel_unsupported", "client_account_mismatch", "client_account_menu", "client_account_missing",
                  "client_switch_failed", "710010702", "rotation", "free_plan", WRITE_UNKNOWN_CODE)


def retryable(result: str, code: str = "") -> bool:
    """补跑阶梯要不要再试：冷却（限流、网络、待确认）和未知失败要；终态、登录失效、凭据配置问题不要。

    不可重试码优先于结果类型：rotation 是 cooldown，但它是「今天不是这个账号」的确定性结论，
    再试结果不会变（2026-12-28 与三段式对齐时发现：原来 cooldown 无条件放行，这个码形同虚设）。
    """
    if str(code or "") in NO_RETRY_CODES:
        return False
    if result == MANUAL:
        return False          # 需平台业务条件：重试结果不会变，别拿补跑次数去空转
    if result == "cooldown":
        return True
    return result == "failed"


@dataclass
class AdapterResult:
    # ok/already/inactive/failed/cooldown/device_rejected/restricted/channel_blocked/
    # no_session/no_entry/unsupported/dry_run
    result: str = "failed"
    points_before: int = 0
    # None = 平台没给、也取不到（未知）；0 是真实余额，两者不能混（2026-12-26 积分显示缺陷）
    points_after: int | None = None
    # 适配器确知本次到账数额时直接给出；余额查不到的平台也能按这个数记账
    gained_points: int = 0
    message: str = ""
    detail: dict = field(default_factory=dict)
    session_valid: bool = True
    streak_days: int = 0
    code: str = ""                  # 平台业务码或 HTTP 状态，落库便于排错
    attempts: int = 1               # 本次调用实际发出的请求数
    retry_after: int = 0            # 秒；>0 表示"到点再试"，runner 不当场重试
    # 平台明确的"下一次可领 / 开窗"时刻（本地时区 ISO，秒精度）。比 retry_after 更准：
    # 存的是绝对时间，进程重启、补跑跨轮都不会飘（F14 的 checkin_after）。
    checkin_after: str = ""
    writes: int = 0                 # 本次调用发出的写请求数（会改变平台状态的那一类），成长中心的每日上限按它累计
    needs_browser: bool = False     # HTTP 通道判断"改走浏览器还有戏"（§3.7 三种条件），runner/通道链据此启用兜底


def write_result_unknown(what: str, *, writes: int = 0, detail: dict | None = None,
                         reason: str = "") -> AdapterResult:
    """写请求已发出但没拿到可确认结果（超时 / 连接重置 / 5xx）的统一结果。

    平台侧可能已经处理成功（领取成功但响应丢失）：结果未知，请到平台确认后再决定是否重试。
    code 进 NO_RETRY_CODES，runner 的补跑阶梯当天不会自动重发这次写请求。
    """
    why = reason or "网络超时 / 连接中断 / 服务端 5xx"
    out = {"write_result": "unknown", "confirm_required": True}
    if detail:
        out.update(detail)
    return AdapterResult(
        result="failed", code=WRITE_UNKNOWN_CODE, writes=writes, detail=out,
        message=f"{what}请求已发出，但没拿到可确认的结果（{why}）：结果未知，请到平台确认后再决定是否重试；本工具不会自动重发写请求")


# ---- 成长中心 ----
# 子项模式：off 不跑；inspect 只发查询、不发写请求；auto 才执行写操作
GROWTH_MODES = ("off", "inspect", "auto")
# 子项目录，键的顺序就是执行顺序（先领奖励，再动不可逆的）。max_writes 是一次运行里这一项最多发几个写请求
GROWTH_ITEMS: dict[str, dict] = {
    "tasks": {"name": "任务领奖", "default": "auto", "irreversible": False, "max_writes": None,
              "hint": "领取已完成任务的奖励，并接下还没接的任务；不伪造任务进度"},
    "mp_tasks": {"name": "小程序任务", "default": "auto", "irreversible": False, "max_writes": None,
                 "hint": "同一组任务接口换小程序渠道头再查一遍：部分任务只在这个渠道下发；账号没开这个通道时自动跳过"},
    "activities": {"name": "活动任务", "default": "auto", "irreversible": False, "max_writes": None,
                   "hint": "活动页里已完成且没入账的任务奖励；只领已完成项，不伪造浏览或对话进度"},
    "gifts": {"name": "礼包与补偿", "default": "auto", "irreversible": False, "max_writes": None,
              "hint": "新手礼包、一次性补偿积分：先查状态，有可领的才发领取请求"},
    "travel": {"name": "Buddy 旅行", "default": "auto", "irreversible": False, "max_writes": 2,
               "hint": "领回已到达的旅行礼物，Buddy 空闲时派去第一个地点"},
    "buddy_adopt": {"name": "领养 Buddy", "default": "inspect", "irreversible": False, "max_writes": 2,
                    "hint": "还没有 Buddy 时同意协议并领养第一只（不伪造活跃上报；门槛未达标时今日跳过）"},
    "buddy_box": {"name": "Buddy 盲盒", "default": "inspect", "irreversible": True, "max_writes": 1,
                  "hint": "用能量开 Buddy 盲盒：能量够才开，每轮最多开一次（消耗能量，不可逆）"},
    "makeup_card": {"name": "补登卡", "default": "inspect", "irreversible": True, "max_writes": 1,
                    "hint": "用补登卡补上本月断签的日子，每次运行最多用一张"},
    "streak_exchange": {"name": "连登兑换", "default": "inspect", "irreversible": True, "max_writes": 3,
                        "hint": "兑换已解锁的连登档位（入门 7 天 / 进阶 14 天 / 巅峰 28 天）"},
    "blind_box": {"name": "开盲盒", "default": "inspect", "irreversible": True, "max_writes": 1,
                  "hint": "用掉一次抽奖机会，每次运行最多开一次"},
}
# 每个账号每天在成长中心最多发多少个写请求（任务和手动执行共用这一个额度）
DEFAULT_WRITE_CAP = 20
MAX_WRITE_CAP = 200


class BaseAdapter(ABC):
    platform_key: str = "base"
    platform_name: str = "基础平台"
    channel: str = "mock"           # http / cdp / gui / mock
    # 已验证能力；未验证平台 supported=False，只占位
    verified: bool = False
    capabilities: tuple[str, ...] = ("probe", "checkin", "balance")

    def __init__(self, credential: str | None = None, dry_run: bool = False):
        self.credential = credential or ""
        self.dry_run = dry_run
        # 账号库里这条凭据的账号 id（channel_service.build 设置）：进程内刷新单飞按它归并
        self.account_id = None
        # 续期归属（§3.9「续期只能有一方」）：客户端正在登录的账号由客户端续期，
        # 这里置 False 后适配器不再主动换 token。由 channel_service.build 按账号绑定关系设置。
        self.allow_refresh = True

    @abstractmethod
    def probe(self) -> AdapterResult:
        ...

    def checkin(self) -> AdapterResult:
        return AdapterResult(result="no_entry", message="该平台签到方法未实装")

    def claim(self, max_writes: int | None = None) -> AdapterResult:
        """领任务奖励。max_writes 是这次调用还能发多少个写请求；None 表示不限。"""
        return AdapterResult(result="no_entry", message="该平台领奖方法未实装")

    def balance(self) -> AdapterResult:
        return AdapterResult(result="failed", message="该平台余额方法未实装")

    def points_detail(self, days: int = 30, limit: int = 30) -> dict:
        """平台真实积分详情默认实现：有余额接口的平台通过 balance() 拿实时余额。

        积分包与逐笔消耗/发放流水只有实现专门接口的平台（如百度搭子）才有；其余平台如实标注
        未提供，不拿本地流水冒充平台流水。任何平台调用这个统一入口都能拿到结构化结果：
        {ok, supported, balance, packages, expiries, usage, charge, fetched_at, error}。
        """
        def clamp(value, low, high, default):
            try:
                return max(low, min(int(value if value else default), high))
            except (TypeError, ValueError):
                return default
        days, limit = clamp(days, 1, 365, 30), clamp(limit, 1, 100, 30)
        from .. import config
        name = self.platform_name or self.platform_key
        fetched = config.now().isoformat(timespec="seconds")

        def missing(kind):
            return {"ok": False, "error": f"{name} 暂未通过公开接口提供逐笔{kind}流水",
                    "items": [], "total_count": 0, "consumed_points": None}

        common = {"supported": True, "days": days, "limit": limit, "fetched_at": fetched,
                  "packages": [], "packages_supported": False, "active_package_count": 0, "credit_legs": [], "expiries": [],
                  "records_supported": False, "usage": missing("消耗"), "charge": {**missing("发放"), "consumed_points": None}}
        common["charge"].pop("consumed_points", None)
        if "balance" not in (self.capabilities or ()):
            return {**common, "ok": False, "code": "no_balance", "balance": None,
                    "error": f"{name} 暂未提供余额接口，积分中心只显示本地记账"}
        result = self.balance()
        if result.result != "ok":
            return {**common, "ok": False, "code": result.code or result.result, "balance": None,
                    "error": result.message or f"{name} 余额查询失败（{result.result}）"}
        detail = result.detail or {}
        points = int(result.points_after or detail.get("points") or 0)
        exact = detail.get("points_exact", points)
        total = detail.get("total_points", detail.get("total"))
        used = detail.get("used_points", detail.get("used"))
        packages = detail.get("packages") if isinstance(detail.get("packages"), list) else []
        active = [p for p in packages if isinstance(p, dict) and (p.get("left") or 0) > 0]
        expiries = detail.get("expiries") if isinstance(detail.get("expiries"), list) else []
        if not expiries and detail.get("expire_at") and points > 0:
            expiries = [{"expire_at": str(detail["expire_at"]), "points": int(points)}]
        return {**common, "ok": True,
                "balance": {"points": points, "points_exact": exact, "total": total, "used": used,
                            "is_subscribed": bool(detail.get("is_subscribed"))},
                "balance_basis": detail.get("balance_basis") or "",
                "expiry_note": str(detail.get("expiry_note") or ""),
                "packages": packages, "packages_supported": bool(packages),
                "credit_legs": detail.get("credit_legs") if isinstance(detail.get("credit_legs"), list) else [],
                "active_package_count": len(active), "expiries": expiries,
                "message": result.message}

    def reconcile(self) -> AdapterResult:
        return AdapterResult(result="no_entry", message="该平台巡检方法未实装")

    def growth(self, items: dict[str, str], max_writes: int | None = None) -> dict[str, AdapterResult]:
        """成长中心：items 是 {子项: 模式}，逐项返回结果。没有成长中心的平台每个子项都是 unsupported。"""
        return {key: AdapterResult(result=UNSUPPORTED, code="unsupported",
                                   message=f"{self.platform_name} 没有成长中心") for key in items}

    def lottery(self, lottery: dict | None = None) -> AdapterResult:
        return AdapterResult(result="no_entry", message="该平台抽奖方法未实装")
