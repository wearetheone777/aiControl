#!/usr/bin/env python3
"""aiControl 跨接口口径只读自检。

对同一批账号 / 同一日期，同时读取签到看板、账号概览、账号 CSV、小浣熊任务中心、积分趋势 /
分平台 / 流水、任务列表与调度器快照，逐字段交叉比对，把不一致项输出成 Markdown 表格。

    python scripts/selfcheck.py
    python scripts/selfcheck.py --date 2026-12-25 --base-url http://127.0.0.1:8123
    python scripts/selfcheck.py --token <X-AIC-Token>

约束：本脚本只发送 HTTP GET，不触发签到 / 领取 / 导入 / 删除 / 过期检查，也不读写数据库。
退出码：0 未发现不一致；1 发现不一致；2 服务不可用 / 参数错误 / 接口返回异常（不打印堆栈）。
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import urllib.error
import urllib.request
from datetime import date, datetime

DEFAULT_BASE_URL = "http://127.0.0.1:8123"
DEFAULT_TIMEOUT = 15.0
LEDGER_PAGE_LIMIT = 500
SUMMARY_STATES = ("success", "already", "failed", "no_activity", "not_run")


class SelfcheckError(RuntimeError):
    """可向用户直接展示的错误（连接失败 / 参数错误 / 接口异常）。"""


# ------------------------------------------------------------------ HTTP（只读 GET）
def _fetch(base_url: str, path: str, token: str, timeout: float) -> bytes:
    url = base_url.rstrip("/") + path
    headers = {"Accept": "application/json, text/csv;q=0.9, */*;q=0.5"}
    if token:
        headers["X-AIC-Token"] = token
    # 明确只发 GET；本脚本不提供任何写请求入口
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            body = exc.read().decode("utf-8", "replace").strip()
            if body:
                detail = "：" + body[:200]
        except Exception:
            pass
        if exc.code in (401, 403):
            raise SelfcheckError(
                f"GET {path} 返回 HTTP {exc.code}{detail}。"
                "若服务启用了 AICTRL_TOKEN，请加 --token；multi 模式还需要登录会话。") from None
        raise SelfcheckError(f"GET {path} 返回 HTTP {exc.code}{detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = str(getattr(exc, "reason", exc)).rstrip("。")
        raise SelfcheckError(
            f"无法连接 aiControl（{url}）：{reason}。请确认服务已启动，或用 --base-url 指定地址。") from None


def _get_json(base_url: str, path: str, token: str, timeout: float):
    raw = _fetch(base_url, path, token, timeout)
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SelfcheckError(f"GET {path} 返回的不是合法 JSON：{exc}") from None


def _get_text(base_url: str, path: str, token: str, timeout: float) -> str:
    raw = _fetch(base_url, path, token, timeout)
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SelfcheckError(f"GET {path} 返回的文本无法按 UTF-8 解码：{exc}") from None


def _parse_date_arg(value: str | None) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    if len(text) != 10:
        raise SelfcheckError("--date 必须是 YYYY-MM-DD")
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise SelfcheckError("--date 必须是 YYYY-MM-DD") from None


def _parse_accounts_csv(text: str) -> dict[int, dict]:
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    out: dict[int, dict] = {}
    for row in reader:
        try:
            aid = int((row.get("ID") or "").strip())
        except ValueError:
            continue
        out[aid] = {
            "status": (row.get("状态") or "").strip(),
            "today_result": (row.get("今日结果") or "").strip() or None,
            "today_gained_raw": (row.get("今日获得积分") or "").strip(),
        }
    return out


def load_sources(base_url: str, date_arg: str | None, token: str = "",
                 timeout: float = DEFAULT_TIMEOUT) -> dict:
    """拉取全部只读来源；任何接口失败都转成 SelfcheckError。"""
    base_url = (base_url or DEFAULT_BASE_URL).strip()
    if date_arg:
        daily = _get_json(base_url, f"/api/checkins/daily?date={date_arg}", token, timeout)
    else:
        daily = _get_json(base_url, "/api/checkins/daily", token, timeout)
        date_arg = daily.get("date") or daily.get("today")
    today = daily.get("today") or daily.get("date") or date_arg
    is_today = date_arg == today

    accounts = _get_json(base_url, "/api/accounts", token, timeout)
    accounts_csv = _parse_accounts_csv(_get_text(base_url, "/api/accounts.csv", token, timeout))
    xhx = _get_json(base_url, "/api/xiaohuanxiong/task-center?days=7", token, timeout)
    ledger = _get_json(base_url, "/api/credits/ledger", token, timeout)
    trend = _get_json(base_url, "/api/credits/trend?days=365", token, timeout)
    by_platform = _get_json(base_url, "/api/credits/by-platform?days=30", token, timeout)
    by_platform_today = (_get_json(base_url, "/api/credits/by-platform?days=1", token, timeout)
                         if is_today else None)
    tasks = _get_json(base_url, "/api/tasks", token, timeout)
    jobs = _get_json(base_url, "/api/tasks/jobs/now", token, timeout)
    dashboard = _get_json(base_url, "/api/dashboard", token, timeout) if is_today else None

    ledger = ledger if isinstance(ledger, list) else []
    ledger_complete = True
    if len(ledger) >= LEDGER_PAGE_LIMIT:
        dates = [str(row.get("ts") or "")[:10] for row in ledger if isinstance(row, dict)]
        oldest = min(dates) if dates else ""
        # 按 id 倒序返回最新 500 条：最早一条早于目标日期，才说明目标日期的行没被截断
        ledger_complete = bool(oldest and oldest < date_arg)

    return {
        "base_url": base_url, "date": date_arg, "today": today, "is_today": is_today,
        "daily": daily, "accounts": accounts if isinstance(accounts, list) else [],
        "accounts_csv": accounts_csv, "xhx": xhx if isinstance(xhx, dict) else {},
        "ledger": ledger, "ledger_complete": ledger_complete,
        "trend": trend if isinstance(trend, dict) else {},
        "by_platform": by_platform if isinstance(by_platform, dict) else {},
        "by_platform_today": by_platform_today,
        "tasks": tasks if isinstance(tasks, list) else [],
        "jobs": jobs if isinstance(jobs, dict) else {},
        "dashboard": dashboard,
    }


# ------------------------------------------------------------------ 比对辅助
def _blank(value):
    if value is None:
        return None
    if isinstance(value, str) and value.strip() == "":
        return None
    return value


def _to_int(value, default=None):
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return int(value)
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _dt_key(value):
    """把 ISO 时间 / 带时区时间统一成不带时区、精确到秒的字符串，便于比较。"""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace(" ", "T"))
        return parsed.replace(tzinfo=None, microsecond=0).isoformat()
    except ValueError:
        return str(value)


class Rows:
    def __init__(self):
        self.items: list[dict] = []

    def add(self, category: str, account, field: str, side_a: str, value_a,
            side_b: str, value_b, note: str = "") -> None:
        self.items.append({
            "category": category, "account": str(account), "field": field,
            "side_a": side_a, "value_a": value_a, "side_b": side_b, "value_b": value_b,
            "note": note,
        })

    def diff(self, category: str, account, field: str, side_a: str, value_a,
             side_b: str, value_b, note: str = "") -> None:
        if _blank(value_a) == _blank(value_b):
            return
        self.add(category, account, field, side_a, value_a, side_b, value_b, note)


def _account_label(aid, acc=None) -> str:
    if acc is None:
        return f"#{aid}"
    alias = acc.get("alias") or ""
    platform = acc.get("platform") or ""
    label = f"#{aid}"
    if alias:
        label += f" {alias}"
    if platform:
        label += f"（{platform}）"
    return label


def _ledger_rows_for(ledger, day: str) -> list[dict]:
    return [row for row in ledger if isinstance(row, dict) and str(row.get("ts") or "")[:10] == day]


def _latest_ledger_by_account(ledger) -> dict[int, dict]:
    latest: dict[int, dict] = {}
    for row in ledger:
        if not isinstance(row, dict):
            continue
        try:
            aid = int(row.get("account_id"))
            rid = int(row.get("id") or 0)
        except (TypeError, ValueError):
            continue
        current = latest.get(aid)
        if current is None or rid >= int(current.get("id") or 0):
            latest[aid] = row
    return latest


def _platform_balances(platforms) -> dict[str, int]:
    out = {}
    for row in platforms or []:
        if not isinstance(row, dict):
            continue
        key = str(row.get("key") or "")
        if key:
            out[key] = _to_int(row.get("balance"), 0) or 0
    return out


def _platform_totals(platforms, field: str) -> dict[str, int]:
    out = {}
    for row in platforms or []:
        if not isinstance(row, dict):
            continue
        key = str(row.get("key") or "")
        if key:
            out[key] = _to_int(row.get(field), 0) or 0
    return out


# ------------------------------------------------------------------ 核心比对
def check_all(s: dict) -> list[dict]:
    rows = Rows()
    target = s["date"]
    today = s["today"]
    is_today = s["is_today"]

    daily = s["daily"]
    items = daily.get("items") or []
    summary = daily.get("summary") or {}
    daily_items = {int(item["account_id"]): item for item in items if isinstance(item, dict)}
    accounts = s["accounts"]
    accounts_by_id = {int(a["id"]): a for a in accounts if isinstance(a, dict)}
    csv_by_id = s["accounts_csv"]
    xhx_cards = {int(c["id"]): c for c in (s["xhx"].get("accounts") or []) if isinstance(c, dict)}

    ledger_today = _ledger_rows_for(s["ledger"], target)
    latest_ledger = _latest_ledger_by_account(s["ledger"])
    trend = s["trend"]
    trend_points = {str(p.get("date")): p for p in (trend.get("points") or []) if isinstance(p, dict)}
    trend_accounts = {int(a["account_id"]): a for a in (trend.get("accounts") or []) if isinstance(a, dict)}

    # 1) 账号覆盖：/api/accounts 里每个账号都应在 daily 与 accounts.csv 出现
    for aid in sorted(accounts_by_id):
        label = _account_label(aid, accounts_by_id[aid])
        if aid not in daily_items:
            rows.add("账号缺行", label, "daily", "/api/accounts", "存在", "/api/checkins/daily", "缺失",
                     "账号列表有、指定日期看板没有该账号行")
        if aid not in csv_by_id:
            rows.add("账号缺行", label, "accounts.csv", "/api/accounts", "存在",
                     "/api/accounts.csv", "缺失", "账号 CSV 没有导出该账号")
    for aid, csv_row in sorted(csv_by_id.items()):
        if aid in accounts_by_id:
            continue
        # CSV 若导出了 /api/accounts 不含的账号：已删除/回收站可能是有意保留，非删除状态则报出
        if (csv_row.get("status") or "") != "deleted":
            rows.add("账号缺行", _account_label(aid), "accounts.csv", "/api/accounts", "缺失",
                     "/api/accounts.csv", "存在", "CSV 多出 /api/accounts 中不存在的非删除账号")

    # 2) 今日逐账号口径（仅目标日 = 服务端今天时可比）
    if is_today:
        for aid in sorted(accounts_by_id):
            acc = accounts_by_id[aid]
            label = _account_label(aid, acc)
            item = daily_items.get(aid)
            csv_row = csv_by_id.get(aid)
            if item is None:
                continue

            has_record = bool(item.get("has_record"))
            daily_result = _blank(item.get("result")) if has_record else None
            acc_result = _blank(acc.get("today_result"))
            csv_result = csv_row.get("today_result") if csv_row else None

            # 今日是否参与 / 签到结果
            rows.diff("今日结果", label, "today_result", "daily", daily_result,
                      "accounts", acc_result)
            if csv_row is not None:
                rows.diff("今日结果", label, "today_result", "daily", daily_result,
                          "accounts.csv", csv_result)
                rows.diff("今日结果", label, "today_result", "accounts", acc_result,
                          "accounts.csv", csv_result)

            # 今日增量
            daily_gained = _to_int(item.get("gained_points"), 0) if has_record else 0
            acc_gained = _to_int(acc.get("today_gained"), 0)
            if csv_row is not None:
                raw_csv_gained = csv_row.get("today_gained_raw")
                csv_gained = _to_int(raw_csv_gained, 0) if raw_csv_gained not in ("", None) else 0
            else:
                csv_gained = None
            rows.diff("今日增量", label, "gained_points", "daily", daily_gained,
                      "accounts", acc_gained)
            if csv_row is not None:
                rows.diff("今日增量", label, "gained_points", "daily", daily_gained,
                          "accounts.csv", csv_gained)
                rows.diff("今日增量", label, "gained_points", "accounts", acc_gained,
                          "accounts.csv", csv_gained)

            # 连签 / 累计天数（daily 无记录时其 streak 0 不代表账号累计，跳过）
            if has_record:
                daily_streak = _to_int(item.get("streak_days"), 0)
                acc_streak = _to_int(acc.get("streak_days"), 0)
                rows.diff("连签", label, "streak_days", "daily", daily_streak,
                          "accounts", acc_streak)
                daily_source = item.get("streak_source") or ""
                acc_source = acc.get("streak_source") or ""
                note = ""
                if not daily_source and acc_source:
                    note = "daily 的 detail_json 未记录 streak_source（旧记录），accounts 回落到默认来源"
                rows.diff("连签", label, "streak_source", "daily", daily_source,
                          "accounts", acc_source, note)

            # 余额
            acc_balance = acc.get("points_after")
            if has_record:
                rows.diff("余额", label, "points_after", "daily", item.get("points_after"),
                          "accounts", acc_balance,
                          "daily 是签到当时余额，accounts 是当前余额（之后流水会变化）")
            latest_row = latest_ledger.get(aid)
            if latest_row is not None:
                rows.diff("余额", label, "balance_after", "accounts", acc_balance,
                          "credits/ledger 最新一条", latest_row.get("balance_after"),
                          "accounts 余额应等于最近一条流水后的余额")
            trend_row = trend_accounts.get(aid)
            if trend_row is not None:
                rows.diff("余额", label, "current", "accounts", acc_balance,
                          "credits/trend.current", trend_row.get("current"),
                          "trend 取余额快照；accounts 可用 ledger 回落或取记录余额")

            # 小浣熊任务中心
            card = xhx_cards.get(aid)
            if card is not None:
                xhx_balance = card.get("balance")
                if xhx_balance is not None:
                    rows.diff("余额", label, "balance", "accounts", acc_balance,
                              "xhx.balance", xhx_balance,
                              "小浣熊面板余额来自当天 points_balance 任务记录，可能落后于账户当前余额")
                    if has_record:
                        rows.diff("余额", label, "points_after", "daily", item.get("points_after"),
                                  "xhx.balance", xhx_balance,
                                  "看板签到当时余额 vs 小浣熊面板任务记录余额")

                xhx_today = _to_int(card.get("today_points"), 0)
                rows.diff("小浣熊任务", label, "today_points", "daily.gained_points", daily_gained,
                          "xhx.today_points", xhx_today)
                rows.diff("小浣熊任务", label, "today_points", "accounts.today_gained", acc_gained,
                          "xhx.today_points", xhx_today)

                checkin_days = card.get("checkin_days")
                xhx_streak = _to_int(card.get("streak_days"), 0)
                xhx_source = card.get("streak_source") or ""
                local_streak = _to_int(card.get("daily_points_streak"), 0)
                if checkin_days is not None:
                    platform_days = _to_int(checkin_days, 0)
                    rows.diff("小浣熊任务", label, "streak_days", "xhx.checkin_days",
                              platform_days, "xhx.streak_days", xhx_streak,
                              "展示口径应等于平台累计打卡天数")
                    if xhx_source != "platform_checkin":
                        rows.add("小浣熊任务", label, "streak_source", "期望",
                                 "platform_checkin", "xhx.streak_source", xhx_source,
                                 "有平台累计打卡天数时应标记 platform_checkin")
                else:
                    if xhx_source != "local_daily_points":
                        rows.add("小浣熊任务", label, "streak_source", "期望",
                                 "local_daily_points", "xhx.streak_source", xhx_source,
                                 "没有社区记录回落时应标记 local_daily_points")
                    rows.diff("小浣熊任务", label, "streak_days", "xhx.daily_points_streak",
                              local_streak, "xhx.streak_days", xhx_streak,
                              "没有平台累计天数时展示本地每日积分连续天数")
                rows.diff("小浣熊任务", label, "streak_days", "xhx.streak_days", xhx_streak,
                          "accounts.streak_days", acc.get("streak_days"),
                          "小浣熊面板连签天数 vs 账号概览连签天数")
                if has_record:
                    rows.diff("小浣熊任务", label, "streak_days", "xhx.streak_days", xhx_streak,
                              "daily.streak_days", item.get("streak_days"),
                              "小浣熊面板连签天数 vs 签到看板连签天数")

    # 3) daily 内部与汇总口径
    state_counts = {key: sum(1 for item in items if item.get("state") == key) for key in SUMMARY_STATES}
    for key in SUMMARY_STATES:
        rows.diff("汇总", "全站", f"summary.{key}", "summary", summary.get(key),
                  "daily.items 现算", state_counts[key], "概览分类之和应等于逐账号行数")
    rows.diff("汇总", "全站", "accounts_total", "summary", summary.get("accounts_total"),
              "daily.items 条数", len(items))
    gained_sum = sum(_to_int(item.get("gained_points"), 0) for item in items
                     if item.get("has_record"))
    rows.diff("汇总", "全站", "gained_points", "summary", summary.get("gained_points"),
              "daily.items 签到得分合计", gained_sum)

    # 4) 积分流水 / trend / by-platform
    ledger_sum = sum(_to_int(row.get("change"), 0) for row in ledger_today)
    ledger_gained = sum(max(0, _to_int(row.get("change"), 0)) for row in ledger_today)
    ledger_spent = sum(max(0, -_to_int(row.get("change"), 0)) for row in ledger_today)
    if s["ledger_complete"]:
        rows.diff("积分接口", "全站", "ledger_points", "daily.summary.ledger_points",
                  summary.get("ledger_points"), "credits/ledger 当日 change 合计", ledger_sum,
                  "账本净增口径应等于流水接口当日合计")
    trend_point = trend_points.get(target)
    if trend_point is not None:
        trend_net = (_to_int(trend_point.get("gained"), 0) or 0) - (_to_int(trend_point.get("spent"), 0) or 0)
        rows.diff("积分接口", "全站", "ledger_points", "daily.summary.ledger_points",
                  summary.get("ledger_points"), "credits/trend 当日 gained-spent", trend_net)
        if s["ledger_complete"]:
            rows.diff("积分接口", "全站", "gained", "credits/ledger 当日正变动合计", ledger_gained,
                      "credits/trend 当日 gained", trend_point.get("gained"))
            rows.diff("积分接口", "全站", "spent", "credits/ledger 当日负变动合计", ledger_spent,
                      "credits/trend 当日 spent", trend_point.get("spent"))
    elif target != today:
        rows.add("积分接口", "全站", "trend.date", "credits/trend", "缺少目标日期",
                 "目标日期", target, "trend 返回的窗口里没有该日期（days=365 仍超出范围）")

    if is_today:
        dash = s["dashboard"] or {}
        dash_today = dash.get("today") or {}
        for key in ("success", "already", "failed", "gained_points", "ledger_points"):
            rows.diff("汇总", "全站", f"dashboard.today.{key}", "dashboard", dash_today.get(key),
                      "daily.summary", summary.get(key), "总览与签到看板同口径")
        acc_sum = sum(_to_int(a.get("today_gained"), 0) for a in accounts if isinstance(a, dict))
        rows.diff("汇总", "全站", "gained_points", "accounts today_gained 合计", acc_sum,
                  "daily.summary.gained_points", summary.get("gained_points"))

        dash_accounts = dash.get("accounts") or {}
        rows.diff("汇总", "全站", "accounts.total", "dashboard", dash_accounts.get("total"),
                  "/api/accounts 条数", len(accounts))
        active_count = sum(1 for a in accounts if isinstance(a, dict) and a.get("status") == "active")
        rows.diff("汇总", "全站", "accounts.active", "dashboard", dash_accounts.get("active"),
                  "/api/accounts active 数", active_count)
        dash_tasks = dash.get("tasks") or {}
        rows.diff("任务调度", "全站", "tasks.total", "dashboard", dash_tasks.get("total"),
                  "/api/tasks 条数", len(s["tasks"]))
        enabled_tasks = sum(1 for t in s["tasks"] if isinstance(t, dict) and t.get("enabled"))
        rows.diff("任务调度", "全站", "tasks.enabled", "dashboard", dash_tasks.get("enabled"),
                  "/api/tasks enabled 数", enabled_tasks)

        by_platform = s["by_platform"]
        bp_total = by_platform.get("total") or {}
        trend_current = trend.get("current")
        rows.diff("积分接口", "全站", "total.balance", "credits/trend.current", trend_current,
                  "credits/by-platform.total.balance", bp_total.get("balance"),
                  "trend 合计余额 vs 分平台余额合计（演示账号 / 回收站账号口径可能不同）")

        if trend_point is not None:
            bpt = s["by_platform_today"] or {}
            bpt_total = bpt.get("total") or {}
            rows.diff("积分接口", "全站", "today.gained", "credits/trend 当日 gained",
                      trend_point.get("gained"), "credits/by-platform?days=1.total.gained",
                      bpt_total.get("gained"), "当日获得积分两种统计口径")
            rows.diff("积分接口", "全站", "today.spent", "credits/trend 当日 spent",
                      trend_point.get("spent"), "credits/by-platform?days=1.total.spent",
                      bpt_total.get("spent"), "当日消耗积分两种统计口径")

        # 分平台余额 / 当日进出：by-platform vs trend 逐账号汇总
        trend_balance_by_platform: dict[str, int] = {}
        trend_gained_by_platform: dict[str, int] = {}
        trend_spent_by_platform: dict[str, int] = {}
        for aid, stat in trend_accounts.items():
            meta = accounts_by_id.get(aid) or {}
            platform = str(meta.get("platform") or stat.get("platform") or "")
            if not platform:
                continue
            if stat.get("current") is not None:
                trend_balance_by_platform[platform] = (
                    trend_balance_by_platform.get(platform, 0) + _to_int(stat.get("current"), 0))
            trend_gained_by_platform[platform] = (
                trend_gained_by_platform.get(platform, 0) + _to_int(stat.get("today_gained"), 0))
            trend_spent_by_platform[platform] = (
                trend_spent_by_platform.get(platform, 0) + _to_int(stat.get("today_spent"), 0))

        bp_balance = _platform_balances((s["by_platform"].get("platforms") or []))
        for platform in sorted(set(bp_balance) | set(trend_balance_by_platform)):
            rows.diff("积分接口", f"平台 {platform}", "balance", "credits/trend 逐账号 current 合计",
                      trend_balance_by_platform.get(platform, 0), "credits/by-platform", bp_balance.get(platform, 0))
        bpt_platforms = (s["by_platform_today"] or {}).get("platforms") or []
        bp_gained = _platform_totals(bpt_platforms, "gained")
        bp_spent = _platform_totals(bpt_platforms, "spent")
        for platform in sorted(set(bp_gained) | set(trend_gained_by_platform)):
            rows.diff("积分接口", f"平台 {platform}", "today.gained",
                      "credits/trend 逐账号 today_gained 合计", trend_gained_by_platform.get(platform, 0),
                      "credits/by-platform?days=1", bp_gained.get(platform, 0))
            rows.diff("积分接口", f"平台 {platform}", "today.spent",
                      "credits/trend 逐账号 today_spent 合计", trend_spent_by_platform.get(platform, 0),
                      "credits/by-platform?days=1", bp_spent.get(platform, 0))

    # 5) 任务中心 next_run / retry_at 与调度器作业快照
    jobs_info = s["jobs"] or {}
    if jobs_info.get("running") is False:
        rows.add("任务调度", "调度器", "running", "GET /api/tasks/jobs/now", "false",
                 "期望", "true", "调度器未运行，tasks.next_run 可能不会刷新")
    jobs_by_id = {j.get("id"): j for j in (jobs_info.get("jobs") or []) if isinstance(j, dict)}
    for task in s["tasks"]:
        if not isinstance(task, dict):
            continue
        tid = task.get("id")
        label = f"task#{tid} {task.get('name') or ''}".strip()
        task_job_id = f"task_{tid}"
        job = jobs_by_id.get(task_job_id)
        if task.get("enabled"):
            if job is None:
                rows.add("任务调度", label, f"job({task_job_id})", "/api/tasks enabled", "true",
                         "/api/tasks/jobs/now", "缺失", "启用任务在调度器快照里没有对应作业")
            elif _dt_key(task.get("next_run")) != _dt_key(job.get("next_run")):
                rows.add("任务调度", label, "next_run", "/api/tasks", task.get("next_run"),
                         "/api/tasks/jobs/now", job.get("next_run"),
                         "任务表 next_run 应与调度器作业真实 next_run 一致")
        elif job is not None:
            rows.add("任务调度", label, f"job({task_job_id})", "/api/tasks enabled", "false",
                     "/api/tasks/jobs/now", "存在", "停用任务仍有调度作业")
        retry_job_id = f"retry_{tid}"
        retry_job = jobs_by_id.get(retry_job_id)
        task_retry = _blank(task.get("retry_at"))
        if task_retry is None:
            if retry_job is not None:
                rows.add("任务调度", label, "retry_at", "/api/tasks", None,
                         "/api/tasks/jobs/now", retry_job.get("next_run"),
                         "任务没有 retry_at，但调度器仍挂着补跑作业")
        elif retry_job is None:
            rows.add("任务调度", label, "retry_at", "/api/tasks", task_retry,
                     "/api/tasks/jobs/now", "缺失", "任务有 retry_at，但调度器没有补跑作业")
        elif _dt_key(task_retry) != _dt_key(retry_job.get("next_run")):
            rows.add("任务调度", label, "retry_at", "/api/tasks", task_retry,
                     "/api/tasks/jobs/now", retry_job.get("next_run"),
                     "任务表 retry_at 与调度器补跑作业时间不一致")

    return rows.items


# ------------------------------------------------------------------ 输出
def _fmt(value) -> str:
    if value is None:
        return "(空)"
    if isinstance(value, str) and value == "":
        return '""'
    return str(value)


def _md_cell(value) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def render_report(s: dict, rows: list[dict]) -> str:
    lines = ["# aiControl 跨接口口径自检", ""]
    lines.append(f"- 服务：{s['base_url']}")
    lines.append(f"- 目标日期：{s['date']}（服务端今天：{s['today']}）")
    if s["is_today"]:
        lines.append("- 比对范围：全部来源（含账号概览 / 账号 CSV / 小浣熊任务中心等今日作用域接口）")
    else:
        lines.append("- 比对范围：历史日期，仅比对 daily 内部、credits/ledger、credits/trend 目标日与任务调度；"
                     "accounts / accounts.csv / xhx / dashboard / trend 逐账号仅代表服务端今天，已跳过")
    ledger_note = "完整" if s["ledger_complete"] else f"返回 {LEDGER_PAGE_LIMIT} 条可能截断目标日期，已跳过当日流水合计核对"
    lines.append(
        f"- 数据源：daily {len(s['daily'].get('items') or [])} 项 / accounts {len(s['accounts'])} 个 / "
        f"accounts.csv {len(s['accounts_csv'])} 行 / xhx {len(s['xhx'].get('accounts') or [])} 个 / "
        f"ledger {len(s['ledger'])} 条（{ledger_note}） / tasks {len(s['tasks'])} 个 / "
        f"jobs {len(s['jobs'].get('jobs') or [])} 个")
    lines.append("")
    if not rows:
        lines.append("未发现跨接口口径不一致。")
        return "\n".join(lines)

    lines.append(f"共发现 {len(rows)} 处不一致：")
    lines.append("")
    lines.append("| # | 类别 | 账号 | 字段 | 来源 A | 取值 A | 来源 B | 取值 B | 说明 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for index, row in enumerate(rows, 1):
        cells = [index, row["category"], row["account"], row["field"], row["side_a"],
                 _fmt(row["value_a"]), row["side_b"], _fmt(row["value_b"]), row["note"]]
        lines.append("| " + " | ".join(_md_cell(cell) for cell in cells) + " |")
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["category"]] = counts.get(row["category"], 0) + 1
    lines.append("")
    lines.append("分类统计：" + "，".join(f"{key} {value}" for key, value in counts.items()))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="aiControl 跨接口口径只读自检（只发 GET）")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help=f"服务地址，默认 {DEFAULT_BASE_URL}")
    parser.add_argument("--date", default=None, help="目标日期 YYYY-MM-DD，缺省取服务端今天")
    parser.add_argument("--token", default="", help="AICTRL_TOKEN 访问令牌（可选，放在 X-AIC-Token 头）")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="单接口请求超时秒数")
    args = parser.parse_args(argv)
    try:
        date_arg = _parse_date_arg(args.date)
        sources = load_sources(args.base_url, date_arg, args.token, args.timeout)
        rows = check_all(sources)
    except SelfcheckError as exc:
        print(f"selfcheck: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # 不把堆栈甩给用户
        print(f"selfcheck: 读取或比对数据失败（{type(exc).__name__}: {exc}）", file=sys.stderr)
        return 2
    print(render_report(sources, rows))
    return 1 if rows else 0


if __name__ == "__main__":
    sys.exit(main())
