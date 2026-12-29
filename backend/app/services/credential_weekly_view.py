"""凭据健康周报的只读视图层：接口与面板要的「同一份结论 + 结构化块」。

为什么单独一层（2026-12-29）：周报的取数与排版已经在 services/credential_weekly 里做好（本周 vs 上周、
已修复、即将到期、Top3、未知单列），命令行与将来的日报都引用同一份。面板需要的不是一个 Markdown 字符串，
而是可以按自己的布局摆的四块数据；但**判定不能有第二套**。所以这里只做三件事，一件判定都不重写：

  1) ``week=this|last`` 换算成「哪一刻算现在」（上周 = 上周日 23:59:59，于是周区间是整个上周，
     与 ``python -m app.tools.weekly_credential --at 2026-12-27T23:59:59`` 完全同输入同输出）；
  2) 把 ``credential_weekly.collect()`` 的结果翻成前端能直接摆的块，并给每个标签补上英文
     （英文名一律取自 credential_weekly / cred_alert_center / report_text 的既有词表，不在这里写第二份）；
  3) 返回 Markdown（中英各一份）+ 一句话结论 + 结构化块，字段与 CLI、日报引用的是同一份。

口径（与 credential_weekly 完全一致，本层不改它）：
- **只读**：不写库、不发通知、不碰任何既有实现；
- **未知 / 无数据不当作 0**：``compare.<项>.known`` 只有在「本周和上周都没有数据」时才是 False，
  面板照它写「本周无相关事件」；某个数真的是 0（例如上周 2 个、本周 0 个）照实写 0；
- **不出口任何凭据字段**：只留账号别名 / 平台 / 状态码 / 日期 / 建议，令牌与凭据路径一概不读不印。
"""
from __future__ import annotations

from datetime import datetime, time

from .. import config
from ..adapters import registry
from . import credential_weekly, report_text


def db_iso(value) -> str:
    """库里 / 条目里的时间 → ISO 串（空值给空串，别把 None 漏到面板上）。"""
    text = str(value or "").strip()
    if not text:
        return ""
    return text.replace(" ", "T")[:19]

#: 面板 / 接口认的两个周：本周（周一到今天）、上周（完整周一到周日）
WEEKS = ("this", "last")


def _naive(value: datetime) -> datetime:
    """统一成本地 naive datetime（与 config.now / 库里存的一致）。"""
    return value.replace(tzinfo=None) if value.tzinfo is not None else value


def moment(week: str = "this", at: datetime | None = None) -> datetime:
    """``week`` 对应的「现在」：上周取上周日 23:59:59，于是周区间正好是整个上周。

    取 23:59:59 而不是「今天减 7 天」，是因为后者会让上周变成「上周一 ~ 上周三」这种半个星期，
    和上周日那一列对不上。
    """
    base = _naive(at or config.now())
    if str(week).strip().lower() == "last":
        sunday = credential_weekly.week_bounds(base, 1)["sunday"]
        return datetime.combine(sunday, time(23, 59, 59))
    return base


def _platform_names(platform) -> tuple[str, str]:
    """平台 key → （界面显示名, 英文名）。与日报 / 体检报告用同一份译名（report_text.platform_en）。"""
    raw = str(platform or "")
    name = raw
    try:
        name = registry.platform_name(raw) or raw
    except Exception:                                   # noqa: BLE001 - 认不出平台不影响其余字段
        name = raw
    return name, report_text.platform_en(name)


def _who(entry: dict) -> dict:
    """一条事件 / 一个账号的公共字段：别名、平台（中英两名）、类型与日期。没有令牌。"""
    name, name_en = _platform_names(entry.get("platform"))
    account_id = int(entry.get("account_id") or 0)
    return {
        "account_id": account_id,
        "alias": str(entry.get("alias") or "") or f"#{account_id}",
        "platform": str(entry.get("platform") or ""),
        "platform_name": name,
        "platform_name_en": name_en,
    }


def _account(entry: dict) -> dict:
    """compare 里的一条「本周新增」：谁、哪类、第一次 / 最后一次出现哪天。"""
    out = _who(entry)
    out.update({
        "kinds": list(entry.get("kinds") or []),
        "kind_labels": list(entry.get("kind_labels") or []),
        "kind_labels_en": list(entry.get("kind_labels_en") or []),
        "first_date": str(entry.get("first_date") or ""),
        "last_date": str(entry.get("last_date") or ""),
    })
    return out


def _metric(block: dict) -> dict:
    """一项对比：本周 / 上周 / 差，加一个 ``known``。

    ``known`` 只在「两边都没有数据」时是 False：那不是「0 个」，是「没有可比的东西」，
    面板据此写「本周无相关事件」而不是 0（任务书 ⑤ 的反向验证打的就是这里）。
    """
    this = int(block.get("this") or 0)
    last = int(block.get("last") or 0)
    return {"this": this, "last": last, "delta": int(block.get("delta") or 0),
            "known": not (this == 0 and last == 0),
            "accounts": [_account(item) for item in block.get("accounts") or []],
            "last_accounts": [_account(item) for item in block.get("last_accounts") or []]}


def _fixed(entry: dict) -> dict:
    out = _who(entry)
    out.update({"kinds": list(entry.get("kinds") or []),
                "kind_labels": list(entry.get("kind_labels") or []),
                "kind_labels_en": list(entry.get("kind_labels_en") or []),
                "last_alert_date": str(entry.get("last_alert_date") or ""),
                "recovered_from": str(entry.get("recovered_from") or ""),
                "recovered_to": str(entry.get("recovered_to") or "")})
    return out


def _upcoming(entry: dict) -> dict:
    out = _who(entry)
    state = str(entry.get("state") or "")
    action = str(entry.get("next_action") or "none")
    out.update({
        "expire_at": str(entry.get("expire_at") or ""),
        "expires_in_hours": entry.get("expires_in_hours"),
        "state": state,
        "state_label": str(entry.get("state_label") or ""),
        # 英文只认登记过的 code，认不出就印 code 本身（不机翻中文标签）
        "state_label_en": credential_weekly.KIND_EN.get(state, state),
        "reason_code": str(entry.get("reason_code") or ""),
        "next_action": action,
        "action_label": str(entry.get("action_label") or ""),
        "action_label_en": credential_weekly.ACTION_EN.get(action, action),
    })
    return out


def _top(entry: dict) -> dict:
    out = _who(entry)
    kind = str(entry.get("kind") or "")
    code = str(entry.get("reason_code") or "")
    action = str(entry.get("next_action") or "none")
    out.update({
        "kind": kind,
        "kind_label": str(entry.get("kind_label") or ""),
        "kind_label_en": credential_weekly.KIND_EN.get(kind, kind),
        "reason_code": code,
        "reason": str(entry.get("reason") or ""),
        "reason_en": credential_weekly.REASON_EN.get(code, f"reason code {code}" if code else ""),
        "expire_at": str(entry.get("expire_at") or ""),
        "expires_in_hours": entry.get("expires_in_hours"),
        "next_action": action,
        "action_label": str(entry.get("action_label") or ""),
        "action_label_en": credential_weekly.ACTION_EN.get(action, action),
        "renew_fail_count": int(entry.get("renew_fail_count") or 0),
        "needs_human": bool(entry.get("needs_human")),
    })
    return out


def _unknown(entry: dict) -> dict:
    """未知段里的一栏：谁 + 状态码。satisfied 不并进失效，所以也不给「恢复」这类字段。"""
    out = _who(entry)
    out.update({"state": str(entry.get("state") or ""),
                "reason_code": str(entry.get("reason_code") or "")})
    return out


def blocks(report: dict) -> dict:
    """把 collect() 的结构摆成面板用得上的一块一块（判定全在 credential_weekly 里）。"""
    compare = report.get("compare") or {}
    fixed = [_fixed(item) for item in report.get("fixed") or []]
    upcoming = [_upcoming(item) for item in report.get("upcoming") or []]
    top = [_top(item) for item in report.get("top") or []]
    unknown = report.get("unknown") or {}
    dead = compare.get("dead") or {}
    # 「没有相关事件」与 credential_weekly 的一句话结论同一口径：本周 / 上周都没有新增到期，
    # 也没有修复、没有即将到期。未知项不进这个判断（未知不是事件，也不是 0）。
    no_events = (int(dead.get("this") or 0) == 0 and int(dead.get("last") or 0) == 0
                 and not fixed and not upcoming)
    return {
        "compare": {name: _metric(compare.get(name) or {})
                    for name in ("dead", "expiring", "renew_failed")},
        "fixed": fixed,
        "upcoming": upcoming,
        "top": top,
        "unknown": {"expiry_unknown": [_unknown(item) for item in unknown.get("expiry_unknown") or []],
                    "expired_unknown": [_unknown(item) for item in unknown.get("expired_unknown") or []],
                    "liveness_unknown": [_who(item) for item in unknown.get("liveness_unknown") or []],
                    "count": int(unknown.get("count") or 0)},
        "snapshot": dict(report.get("snapshot") or {}),
        "counts": {"new_dead": int(dead.get("this") or 0),
                   "last_dead": int(dead.get("last") or 0),
                   "fixed": len(fixed), "upcoming": len(upcoming), "top": len(top),
                   "unknown": int(unknown.get("count") or 0)},
        "no_events": bool(no_events),
    }


def view(week: str = "this", at: datetime | None = None) -> dict:
    """一份周报视图：Markdown（中英各一份）+ 一句话结论 + 四块结构化数据。只读。"""
    week = "last" if str(week).strip().lower() == "last" else "this"
    now = moment(week, at)
    report = credential_weekly.collect(now=now)
    zh = credential_weekly.render(report, "zh")
    en = credential_weekly.render(report, "en")
    window = dict(report.get("week") or {})
    return {
        "ok": True,
        # 来源：live = 现算的实时预览（本周 / 上周）；archive = 定时作业存档的历史周（见 archived_view）
        "source": "live",
        "week": week,
        "as_of": now.isoformat(timespec="seconds"),
        "window": window,
        "generated_at": str(report.get("generated_at") or ""),
        "upcoming_days": int(report.get("upcoming_days") or credential_weekly.UPCOMING_DAYS),
        "markdown": zh,
        "markdown_en": en,
        "chars": {"zh": len(zh), "en": len(en)},
        "headline": credential_weekly.headline(report, "zh"),
        "headline_en": credential_weekly.headline(report, "en"),
        "blocks": blocks(report),
        # 面板 / 日报引用本模块的方式（同一份取数与判定，不另起一套）
        "entry": {"service": "app.services.credential_weekly.collect/render/headline",
                  "cli": "python -m app.tools.weekly_credential"},
    }


def archived_view(entry: dict) -> dict:
    """一份**已存档**的历史周报：内容全部来自存档行，**不按当前库重算**（历史周读的是存档）。

    ``entry`` 是 credential_weekly_job.archived() 读出来的行（含 markdown / headline / report）。
    这里只做摆形状：blocks() 是纯函数（不读库、不联网），所以历史周展示的仍是存档当时的结论——
    今天库里又坏了几张凭据，也不会把上周的周报改写成今天的样子。
    """
    report = entry.get("report") or {}
    state = str(entry.get("state") or "")
    zh = str(entry.get("markdown") or "")
    en = str(entry.get("markdown_en") or "")
    return {
        "ok": True,
        "source": "archive",
        "week": "archive",
        "state": state,
        # 存档状态人话：ok = 已存档、empty = 本周无相关事件（正常态）、failed = 生成失败
        "state_label": str(entry.get("state_label") or ""),
        "no_events": bool(entry.get("no_events")),
        "week_start": str(entry.get("week_start") or ""),
        "week_end": str(entry.get("week_end") or ""),
        "as_of": db_iso(entry.get("generated_at")),
        "window": {"start": str(entry.get("week_start") or ""), "end": str(entry.get("week_end") or ""),
                   "open": False},
        "generated_at": db_iso(entry.get("generated_at")),
        "upcoming_days": int(report.get("upcoming_days") or credential_weekly.UPCOMING_DAYS),
        "markdown": zh,
        "markdown_en": en,
        "chars": {"zh": len(zh), "en": len(en)},
        "headline": str(entry.get("headline") or ""),
        "headline_en": str(entry.get("headline_en") or ""),
        "message": str(entry.get("message") or ""),
        "blocks": blocks(report),
        "entry": {"service": "app.services.credential_weekly_job.archived",
                  "cli": "python -m app.tools.weekly_credential --at <该周周日>23:59:59"},
    }
