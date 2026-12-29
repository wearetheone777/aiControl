"""通知：渠道插件 + 事件 + 当日去重 + 日报。

出问题才发，正常时安静：
  - 告警按事件发：登录失效、账号受限、签到没成功、积分将过期、登录凭证将过期。同一账号的同一事件
    当天只发一次，几个任务先后碰到同一个问题也不刷屏。被限流、网络不通这类还会自动补跑的不算问题，
    等当天补跑结束仍没成才报。
  - 每个配置了的渠道各发一份；一个都没配时记一条 skipped，面板里能看到"有告警但没地方发"。
  - 安卓上另发一条系统通知。
  - 每天在设定的时间发一份当天汇总（日报），可关；到点时没开机，下次启动补发。

渠道全是纯 HTTP（邮箱走 SMTP），不引入新依赖。各渠道的请求格式对照 Sitoi/dailycheckin（MIT）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html as html_lib
import json
import re
import smtplib
import threading
import time
import urllib.parse
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from .. import config, db
from ..adapters import registry
from . import device, runlog, settings

TRANSPORT = None      # 测试里换成 httpx.MockTransport
# 飞书卡片标题栏、邮件标题的颜色
_COLORS = {"critical": ("red", "#d00"), "warn": ("orange", "#c96a00"), "info": ("blue", "#333")}
_LEDGER_LABEL = {"signin": "签到", "growth": "成长中心", "claim": "任务奖励", "lottery": "抽奖", "adjust": "余额校准"}


class SendError(Exception):
    """渠道回了"没发出去"。消息就是渠道给的错误说明。

    permanent  渠道自己能判定时传 True（配置类错误，重试也没用）/ False（瞬时，值得重试）；不传按 _permanent_error 看文本。
    """

    def __init__(self, message: str, *, permanent: bool | None = None, retry_after: float = 0.0):
        super().__init__(message)
        self.permanent = permanent
        self.retry_after = max(0.0, float(retry_after or 0))


# ------------------------------------------------------------------ 消息与各格式的正文
def message(title: str, lines, level: str = "warn", **extra) -> dict:
    """一条通知：标题、若干行说明、级别（info / warn / critical）。extra 里可以带 html / card 覆盖默认排版。"""
    return {"title": title, "lines": [str(line) for line in lines if line], "level": level, **extra}


def plain(msg: dict) -> str:
    return "\n".join([msg["title"], *msg["lines"]])


def _escape_md(text: str) -> str:
    return re.sub(r"([*`~])", r"\\\1", text)


def _md(msg: dict) -> str:
    return "\n".join(f"- {_escape_md(line)}" for line in msg["lines"])


def build_html(msg: dict) -> str:
    """邮件正文：标题 + 逐条列表。msg 里带了 html 就用它（过期预警是一张表）。"""
    body = msg.get("html") or ("<ul style='padding-left:18px;margin:10px 0'>" + "".join(
        f"<li style='margin:4px 0'>{html_lib.escape(line)}</li>" for line in msg["lines"]) + "</ul>")
    return (f"<div style='font-family:Arial,sans-serif'>"
            f"<h2 style='color:{_COLORS.get(msg['level'], _COLORS['info'])[1]}'>{html_lib.escape(msg['title'])}</h2>"
            f"{body}<p style='color:#888'>由 aiControl 自动发送 · {config.now():%Y-%m-%d %H:%M}</p></div>")


def build_card(msg: dict) -> dict:
    """飞书 interactive 卡片：标题栏颜色随级别，正文逐条。msg 里带了 card 就用它。"""
    if msg.get("card"):
        return msg["card"]
    elements = [{"tag": "div", "text": {"tag": "lark_md", "content": html_lib.escape(line)}} for line in msg["lines"]]
    elements.append({"tag": "note", "elements": [{"tag": "plain_text",
                                                  "content": f"aiControl · {config.now():%Y-%m-%d %H:%M}"}]})
    return {"msg_type": "interactive",
            "card": {"header": {"title": {"tag": "plain_text", "content": msg["title"]},
                                "color": _COLORS.get(msg["level"], _COLORS["info"])[0]},
                     "elements": elements}}


def build_expire_html(rows: list[dict]) -> str:
    """过期预警 HTML 邮件正文"""
    def cell(row):
        est = "<span style='color:#888'>（估算）</span>" if row.get("estimated") else ""
        return (f"<td>{html_lib.escape(str(row.get('alias', '')))}</td>"
                f"<td>{html_lib.escape(str(row.get('platform', '')))}</td>"
                f"<td style='color:#d00;font-weight:bold'>{int(row.get('points', 0) or 0)}</td>"
                f"<td>{html_lib.escape(str(row.get('expire_at', '')))}{est}</td>"
                f"<td style='color:#d00'>{int(row.get('days_left', 0) or 0)} 天</td>")

    trs = "".join(f"<tr>{cell(r)}</tr>" for r in rows)
    return (
        "<div style='font-family:Arial,sans-serif'><h2 style='color:#d00'>积分即将过期提醒</h2>"
        "<p>以下 AI 账号积分即将过期，请尽快使用：</p>"
        "<table border='1' cellpadding='6' cellspacing='0' style='border-collapse:collapse'>"
        "<tr style='background:#fdd'><th>账号</th><th>平台</th><th>积分</th><th>过期日</th><th>剩余</th></tr>"
        f"{trs}</table><p style='color:#888'>由 aiControl 自动发送 · {config.now():%Y-%m-%d %H:%M}</p></div>"
    )


def build_expire_card(rows: list[dict], level: str = "warn") -> dict:
    """飞书 interactive 卡片（红色 header + 明细字段）"""
    color = "red" if level == "critical" else "orange"

    def line(row):
        est = "（过期日按平台规则估算）" if row.get("estimated") else ""
        return (f"**{html_lib.escape(str(row.get('alias', '')))}**（{html_lib.escape(str(row.get('platform', '')))}）："
                f"<font color='red'>{int(row.get('points', 0) or 0)} 积分</font> 将于 {row.get('expire_at', '')} 过期，"
                f"剩余 {int(row.get('days_left', 0) or 0)} 天{est}")

    elements = [{"tag": "div", "text": {"tag": "lark_md", "content": line(r)}} for r in rows]
    elements.append({"tag": "note", "elements": [{"tag": "plain_text",
                     "content": f"aiControl · {config.now():%Y-%m-%d %H:%M}"}]})
    return {
        "msg_type": "interactive",
        "card": {
            "header": {"title": {"tag": "plain_text", "content": "积分过期预警"}, "color": color},
            "elements": elements,
        },
    }


def expire_message(targets: list[dict], level: str) -> dict:
    lines = [f"{t['alias']}（{t['platform']}）：{t['points']} 积分将于 {t['expire_at']} 过期，剩余 {t['days_left']} 天"
             + ("（过期日按平台积分时效规则估算）" if t.get("estimated") else "")
             for t in targets[:10]]
    if len(targets) > 10:
        lines.append(f"另有 {len(targets) - 10} 项")
    return message(f"积分过期预警：{len(targets)} 项即将过期", lines, level,
                   html=build_expire_html(targets), card=build_expire_card(targets, level),
                   # 多用户下 emit 按它把混在一起的账号拆给各自的主人（不进 payload / 外发正文）
                   targets=targets)


# ------------------------------------------------------------------ 发送与落库
def _post(url: str, *, json_body=None, data=None, content=None, headers=None, proxy=None, transport=None, method="POST"):
    """发一个请求（默认 POST；企业微信取 access_token 是 GET），返回 (状态码, 响应原文, 响应里的 JSON 对象；
    不是 JSON 或响应体为空——比如 Discord 的 204——就是空字典)。网络异常原样抛出。"""
    import httpx

    if transport is not None and not isinstance(transport, httpx.BaseTransport):
        transport = httpx.MockTransport(transport)
    with httpx.Client(timeout=10, transport=transport or TRANSPORT,
                      proxy=None if (transport or TRANSPORT) else proxy) as cli:
        reply = cli.request(method, url, json=json_body, data=data, content=content, headers=headers)
    try:
        body = reply.json()
    except ValueError:
        body = {}
    return reply.status_code, reply.text, body if isinstance(body, dict) else {}


def _sign(secret: str, timestamp) -> str:
    """HMAC-SHA256（密钥和待签串都是 "{时间戳}\\n{密钥}"）的 Base64：飞书和钉钉的加签都是这个算法。"""
    string_to_sign = f"{timestamp}\n{secret}"
    return base64.b64encode(hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()).decode("utf-8")


def _stamp(status: str):
    """落库的「尝试时刻」：**任何状态**都记下当时那一刻（sent / failed / skipped / pending 一律写）。

    这不是结果字段（结果看 status），是「这一行是在什么时候被处理的」，面板的时间列与时间筛选都靠它。
    以前只给 sent / failed 写时间，skipped（当时一个渠道都没配 / 渠道不可用）永远是 NULL——
    真库 52 条历史记录因此全空，面板「通知历史」的时间列清一色「未知」，按时间窗筛也筛不到它们
    （2026-12-28 界面验收发现）。旧库里已经写死的空值不回填、不拿现在的时间去伪造，界面显示「未知」并注明。
    """
    return db.now()


# 未送达必带原因：渠道什么都没说（抛了个没有说明的异常、返回空说明）时也不能留空，
# 否则面板上只看到一个「失败」，用户既不知道卡的哪一步、也没法判断能不能重投。
_NO_REASON = {"failed": "发送失败（渠道没有给出原因）", "skipped": "没有发出去（没有记录原因）"}


def _reason(status: str, error: str) -> str:
    """落库用的失败原因：failed / skipped 一律有话说（没给原因的补一句兜底）。"""
    text = runlog.redact(error)[:500]
    return text if text.strip() else _NO_REASON.get(status, "")


def _insert(c, channel: str, msg: dict, status: str, error: str, key: str, retry_at: str | None = None) -> int:
    cur = c.execute(
        "INSERT INTO notifications (channel, level, title, payload, status, error, event, dedup_key, sent_at, "
        "retry_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (channel, msg["level"], msg["title"], runlog.redact(plain(msg))[:500], status, _reason(status, error),
         msg.get("event", ""), key, _stamp(status), retry_at))
    return int(cur.lastrowid)


def _record(channel: str, msg: dict, status: str, error: str, key: str, row_id: int | None = None,
            retry_at: str | None = None) -> None:
    if row_id:
        changes = {"status": status, "error": _reason(status, error), "sent_at": _stamp(status)}
        if status == "failed":
            changes["retry_at"] = retry_at
        elif status in ("sent", "skipped"):
            changes["retry_at"] = None      # 发出去 / 确定跳过就不再自动重试
        db.update("notifications", row_id, changes)
    else:
        with db.tx() as c:
            _insert(c, channel, msg, status, error, key, retry_at=retry_at)


# 发送失败后的重试：一次瞬时失败（超时 / 连接断开 / 5xx）隔几秒再试一次，仍失败才记 failed。
RETRY_ATTEMPTS = 1
RETRY_DELAY = 1.0        # 测试里会 monkeypatch 成 0
# F24：同步重试也没救回来的瞬时失败，隔 5 分钟由调度器再异步试一次，最多 2 次；
# 4xx 配置类错误不排（重试也不会成）。成功后该行直接变 sent，面板可见。
ASYNC_RETRY_SECONDS = 300
ASYNC_RETRY_MAX = 2


def _async_retry_at(row_id: int | None, delay: float = ASYNC_RETRY_SECONDS) -> str | None:
    """下一次自动重发的时间；次数已用尽返回 None（不再排）。"""
    if row_id:
        current = db.one("SELECT retry_count FROM notifications WHERE id = ?", (row_id,))
        if current is not None and int(current["retry_count"] or 0) >= ASYNC_RETRY_MAX:
            return None
    return (config.now() + timedelta(seconds=delay)).isoformat(timespec="microseconds")


def _permanent_error(error: str) -> bool:
    """4xx / 配置类错误不值得重试：401 鉴权失败、404 地址错、token 无效。"""
    text = (error or "").lower()
    if any(word in text for word in ("unauthorized", "invalid", "token", "不存在", "无权", "格式")):
        return True
    m = re.search(r"\b(4\d\d)\b", text)
    return bool(m and m.group(1) not in ("408", "429"))


def _http_failure(status: int, detail: str) -> SendError:
    """HTTP 状态码不对：4xx（除 408 / 429）是地址、鉴权这些配置错了，重试也没用；5xx 和限流算瞬时。"""
    return SendError(f"HTTP {status}：{detail[:200]}", permanent=400 <= status < 500 and status not in (408, 429))


def retry_due(now: datetime | None = None, transport=None) -> dict:
    """F24：到点的失败通知按原渠道自动重发（调度器每 5 分钟跑一轮）。

    只处理 deliver 里排了 retry_at 的行（瞬时错误），最多 ASYNC_RETRY_MAX 次；
    多用户模式按那条通知的 owner 作用域执行，用他自己的渠道配置与通知内容。
    返回 {"checked", "sent", "failed", "done"}——done 是次数用尽 / 记录消失，不再排重试。
    """
    stamp = (now or config.now()).isoformat(timespec="microseconds")
    with db.owner_scope(None):   # 跨 owner 扫表，逐条再切回各自作用域发送
        rows = db.all("SELECT id, owner_id, retry_count FROM notifications "
                      "WHERE status = 'failed' AND retry_at IS NOT NULL AND retry_at <= ? ORDER BY id LIMIT 20",
                      (stamp,))
    out = {"checked": len(rows), "sent": 0, "failed": 0, "done": 0}
    for row in rows:
        used = int(row["retry_count"] or 0)
        if used >= ASYNC_RETRY_MAX:
            db.update("notifications", row["id"], {"retry_at": None})
            out["done"] += 1
            continue
        db.update("notifications", row["id"], {"retry_count": used + 1})
        owner = row["owner_id"]
        scope = int(owner or 0) if config.AUTH_MODE == "multi" and owner is not None else None
        try:
            with db.owner_scope(scope):
                r = resend_failed(row["id"], transport=transport)
        except LookupError:
            out["done"] += 1          # 行已经被删（用户数据清理）
            continue
        except Exception as e:
            # 重发本身炸了不影响下一轮，但必须留痕：以前这里只把计数 +1，
            # 面板上看不出这条通知为什么一直发不出去（retry_at 由 deliver 更新或保持）。
            out["failed"] += 1
            runlog.warn("notify", f"通知自动重发 #{row['id']} 出错："
                                  f"{type(e).__name__}: {runlog.redact(str(e))[:200]}")
            continue
        # delivered 是给「已经有人发出去过」的情况留的（并发下手动重投先到），不能算失败
        if r.get("ok") or r.get("delivered"):
            out["sent"] += 1
        else:
            out["failed"] += 1
        # 永久错误 / 跳过：deliver 已把 retry_at 清掉；瞬时错误再失败则排上了下一次
    return out


# 手动重投的认领：同一条记录同一时间只允许一条路径真的去发（双击 / 两个标签页 / 手动撞上自动重发）。
# 认领把状态抢成 sending 并记下尝试时刻；卡在 sending 超过这个秒数（进程被 kill 在中间）允许再认领一次。
RESEND_CLAIM_SECONDS = 120
# 通知记录的状态：sending 是手动重投认领中的中间态（界面上显示「正在重投」）
NOTIFY_STATUSES = ("pending", "sending", "sent", "failed", "skipped")
# 允许重投的状态：都是「没送达」。sent 不抢，直接回「已送达」。
UNDELIVERED_STATUSES = ("failed", "skipped", "pending")


def _claim_resend(row_id: int) -> tuple[bool, object]:
    """原子认领一条未送达的记录来重投：抢到 sending 的调用者才真的去发。

    以前是先读状态再发，两个人同时点（或者手动重投撞上 5 分钟的自动重发）会各发一次。
    这里用一条带条件的 UPDATE 抢：rowcount = 1 才算认领到，其余调用者只拿到当前状态。
    """
    now = config.now()
    stamp = now.isoformat(timespec="microseconds")
    stale = (now - timedelta(seconds=RESEND_CLAIM_SECONDS)).isoformat(timespec="microseconds")
    with db.tx() as c:
        cur = c.execute(
            "UPDATE notifications SET status = 'sending', sent_at = ?, retry_at = NULL "
            "WHERE id = ? AND (status IN ('failed', 'skipped', 'pending') "
            "OR (status = 'sending' AND (sent_at IS NULL OR sent_at <= ?)))",
            (stamp, row_id, stale))
        claimed = int(cur.rowcount or 0) == 1
        row = c.execute("SELECT * FROM notifications WHERE id = ?", (row_id,)).fetchone()
    return claimed, row


def _sent_at_of(row_id: int):
    """这条记录当前的尝试时刻（ISO 或 None）：重投成功后就地刷时间列，回包带上它，前端不必再拉整张列表。

    读不到就给 None（时间列退化成「未知」），不影响重投本身的结果。
    """
    try:
        row = db.one("SELECT sent_at FROM notifications WHERE id = ?", (row_id,))
    except Exception:       # noqa: BLE001 —— 读时间失败不该让一次已经成功的重投变成异常
        return None
    return db.iso(row["sent_at"]) if row is not None else None


def _row_message(row) -> dict:
    """把落库的通知还原成一条消息：payload 第一行是标题，剩下的按正文行发。"""
    lines = str(row["payload"] or "").splitlines()
    if lines and lines[0].strip() == str(row["title"] or "").strip():
        lines = lines[1:]
    msg = message(row["title"], lines, row["level"] or "info")
    msg["event"] = row["event"] or ""
    return msg


def _audit(action: str, row, detail: str) -> None:
    """重投留痕：写进运行日志（面板「运行日志」可查，同时落日志文件）——哪条、谁点的、结果如何。"""
    owner = db.current_owner()
    who = f"owner={owner} " if owner is not None else ""
    text = f"通知重投 #{row['id']}（{row['channel']}／{row['title']}）：{action}——{detail}"
    (runlog.info if action == "已送达" else runlog.warn)("notify", who + text)


def resend_failed(row_id: int, transport=None) -> dict:
    """按原渠道重投一条「未送达」的通知；成功后就地改成 sent，不会重复发。

    幂等：状态从 failed / skipped / pending 抢到 sending 的那个调用者才真正发。重复点同一条
    只有第一次发得出去，之后直接回状态说明：已送达 →「已送达，无需重发」，正在发 →「进行中」。
    只改状态 / 错误 / 重试字段，**不改 owner_id**：归属在通知写下的那一刻就定了，重发不能把它
    改成 0 或操作者（那样用户就看不到自己的通知了）。
    """
    claimed, row = _claim_resend(row_id)
    if row is None:
        raise LookupError(row_id)
    if not claimed:
        status = row["status"]
        if status == "sent":
            return {"ok": False, "status": "sent", "delivered": True, "already": True,
                    "sent_at": _sent_at_of(row_id), "message": "已送达，无需重发"}
        if status == "sending":
            return {"ok": False, "status": "sending", "delivered": False, "already": False,
                    "sent_at": _sent_at_of(row_id), "message": "上一次重投还在进行中，请稍候再试"}
        return {"ok": False, "status": status, "delivered": False, "already": False,
                "sent_at": _sent_at_of(row_id), "message": "这条记录不是发送失败状态，无需重发"}
    msg = _row_message(row)
    ch = channel(row["channel"])
    if ch is None:
        note = f"未知渠道：{row['channel']}"
        _record(row["channel"], msg, "failed", note, row["dedup_key"] or "", row_id=row["id"])
        _audit("没发出去", row, note)
        return {"ok": False, "status": "failed", "delivered": False, "already": False, "message": note}
    try:
        result = ch.deliver(msg, event=row["event"] or "", dedup_key=row["dedup_key"] or "",
                            row_id=row["id"], transport=transport)
    except Exception as e:
        # deliver 自己兜住渠道异常；这里是兜它之外的（读设置、写库），异常同样不能让它变成「发过」
        note = f"{type(e).__name__}: {runlog.redact(str(e))[:200]}"
        _record(row["channel"], msg, "failed", note, row["dedup_key"] or "", row_id=row["id"])
        _audit("没发出去", row, note)
        return {"ok": False, "status": "failed", "delivered": False, "already": False, "message": note}
    result["already"] = False
    result["delivered"] = bool(result.get("ok"))
    # 时间列就地刷新用：deliver/_record 已经把这一行的 sent_at 写成刚才那一刻，这里回读真值
    result["sent_at"] = _sent_at_of(row["id"])
    _audit("已送达" if result["ok"] else "没发出去", row, str(result.get("message") or ""))
    return result


def history(*, event: str = "", channel_key: str = "", status: str = "", since: str = "",
            until: str = "", limit: int = 200, offset: int = 0) -> list:
    """通知历史（新的在前），可按事件 / 渠道 / 状态 / 时间窗口筛。

    时间列是 sent_at：这一行被处理（发送 / 尝试发送 / 判定跳过）的时刻，_stamp 对所有状态都写。
    修复前写入的旧记录（skipped 行）没有时间：给了时间窗口就只回有时间的记录——不拿空值去猜它落在哪一段，
    面板对它们显示「未知」并注明是旧记录。
    """
    where, params = [], []
    if event == "alerts":
        where.append("event NOT IN ('daily_report', 'test', 'quota_card')")
    elif event:
        where.append("event = ?")
        params.append(event)
    if channel_key:
        where.append("channel = ?")
        params.append(channel_key)
    if status == "undelivered":
        states = (*UNDELIVERED_STATUSES, "sending")
        where.append("status IN (" + ", ".join("?" * len(states)) + ")")
        params.extend(states)
    elif status:
        where.append("status = ?")
        params.append(status)
    stamp = "substr(replace(COALESCE(sent_at, ''), ' ', 'T'), 1, 19)"
    if since:
        where.append(f"{stamp} >= ?")
        params.append(since)
    if until:
        where.append(f"{stamp} <> '' AND {stamp} <= ?")
        params.append(until)
    sql = "SELECT * FROM notifications"
    if where:
        sql += " WHERE " + " AND ".join(where)
    # id 自增就是写入顺序（= 时间倒序）；同一时刻再按 id 排一次，分页才稳定
    sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
    return db.all(sql, (*params, limit, offset))


class Channel:
    """一个通知渠道。子类只要给出设置项并实现 send()；落库、未配置、异常都由 deliver() 统一处理。"""
    key = ""
    name = ""
    icon = "bell"
    hint = ""
    # (设置键, 标签, 占位提示)
    fields: tuple[tuple[str, str, str], ...] = ()
    # 这些键都有值才算配置好
    required: tuple[str, ...] = ()

    def configured(self) -> bool:
        return all(settings.get(key) for key in self.required)

    def public(self) -> dict:
        """给面板：配置状态和每个设置项（密钥只给是否已设置）。"""
        return {"key": self.key, "name": self.name, "icon": self.icon, "hint": self.hint,
                "configured": self.configured(),
                "fields": [{"key": key, "label": label, "placeholder": placeholder,
                            "secret": key in settings.SECRET_KEYS,
                            "type": "number" if key in settings.RANGES else "text",
                            "set": bool(settings.get(key)),
                            **({} if key in settings.SECRET_KEYS else {"value": settings.get(key)})}
                           for key, label, placeholder in self.fields]}

    def send(self, msg: dict, transport=None) -> str:
        """真正发出去，返回一句结果说明；没发出去抛 SendError 或网络异常。"""
        raise NotImplementedError

    def deliver(self, msg: dict, *, event: str = "", dedup_key: str = "", row_id: int | None = None,
                transport=None) -> dict:
        """发一条并落一条记录。没配置记 skipped，不报错（面板里能看到）。"""
        # F95 补：标题 / 正文行里有平台返回的错误文字，card / html 是它们拼出来的——发出去之前整条脱敏。
        # 落库的 payload / error 在 _insert / _record 里各自脱敏；发送失败的判定仍看原始错误文本。
        msg = runlog.redact_deep({**msg, "event": event})
        if not self.configured():
            note = f"{self.name}未配置"
            _record(self.key, msg, "skipped", note, dedup_key, row_id)
            return {"ok": False, "status": "skipped", "message": note}
        note = error = None
        permanent = False
        retry_after = 0.0
        for attempt in range(RETRY_ATTEMPTS + 1):
            try:
                note = self.send(msg, transport)
                error = None
                break
            except Exception as e:
                error = str(e) if isinstance(e, SendError) else f"{type(e).__name__}: {e}"
                retry_after = e.retry_after if isinstance(e, SendError) else 0.0
                # 渠道自己判定了就听它的（企业微信回的 errcode 光看文本分不出配置错还是系统繁忙）
                permanent = (e.permanent if isinstance(e, SendError) and e.permanent is not None
                             else _permanent_error(error))
                # 失败重试一次（瞬时网络错误 / 5xx 常见）；4xx 类业务错误重试也没用
                # 渠道明确要求等更久（如 Webhook 间隔限制）时不原地睡，直接排到精确时间异步重发
                if attempt < RETRY_ATTEMPTS and not permanent and retry_after <= RETRY_DELAY:
                    time.sleep(max(RETRY_DELAY, retry_after))
                    continue
                break
        if error is not None:
            # 瞬时失败排一次 5 分钟后的自动重发（配置类错误排了也白发；重发次数用尽后不再排）
            retry_at = None if permanent else _async_retry_at(row_id, retry_after or ASYNC_RETRY_SECONDS)
            _record(self.key, msg, "failed", error, dedup_key, row_id, retry_at=retry_at)
            return {"ok": False, "status": "failed", "message": runlog.redact(error),
                    "retry_scheduled": bool(retry_at)}
        _record(self.key, msg, "sent", "", dedup_key, row_id)
        return {"ok": True, "status": "sent", "message": note}


class EmailChannel(Channel):
    key, name, icon = "email", "QQ 邮箱", "mail"
    hint = "HTML 邮件，适合放日报和带明细的预警"
    fields = (("smtp_user", "发件账号", "12345@qq.com"),
              ("smtp_password", "授权码", "QQ 邮箱生成的 SMTP 授权码（不是登录密码）"),
              ("mail_to", "收件人（可选）", "留空发给自己"),
              ("smtp_host", "SMTP 服务器", "smtp.qq.com"),
              ("smtp_port", "端口", "465"))
    required = ("smtp_user", "smtp_password")

    def send(self, msg: dict, transport=None) -> str:
        s = settings.smtp()
        mail = MIMEMultipart("alternative")
        mail["Subject"] = msg["title"]
        mail["From"] = config.MAIL_FROM or s["user"]
        mail["To"] = msg.get("to") or s["mail_to"] or s["user"]
        mail.attach(MIMEText(build_html(msg), "html", "utf-8"))
        with smtplib.SMTP_SSL(s["host"], s["port"], timeout=10) as srv:
            srv.login(s["user"], s["password"])
            srv.sendmail(mail["From"], [mail["To"]], mail.as_string())
        return "邮件已发送"


class FeishuChannel(Channel):
    key, name, icon = "feishu", "飞书机器人", "message"
    hint = "群里的自定义机器人，发卡片消息；机器人开了签名校验就填加签密钥"
    fields = (("feishu_webhook", "Webhook 地址", "https://open.feishu.cn/open-apis/bot/v2/hook/…"),
              ("feishu_secret", "加签密钥（可选）", "机器人开启签名校验时填写"))
    required = ("feishu_webhook",)

    def send(self, msg: dict, transport=None) -> str:
        webhook, secret = settings.feishu()
        card = build_card(msg)
        body = dict(card)
        if secret:
            ts = int(time.time())
            body["timestamp"], body["sign"] = str(ts), _sign(secret, ts)
        status, text, reply = _post(webhook, json_body=body, transport=transport)
        if status != 200 or reply.get("code", 0) != 0:
            raise SendError(text[:200])
        return "飞书消息已发送"


class WecomChannel(Channel):
    key, name, icon = "wecom", "企业微信", "users"
    hint = "群聊里添加的机器人，发 Markdown 消息"
    fields = (("wecom_webhook", "Webhook 地址或 key", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=… 或只填 key"),)
    required = ("wecom_webhook",)

    def send(self, msg: dict, transport=None) -> str:
        value = settings.get("wecom_webhook")
        url = value if "://" in value else f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={value}"
        color = "info" if msg["level"] == "info" else "warning"
        content = f'# <font color="{color}">{msg["title"]}</font>\n' + _md(msg)
        status, text, reply = _post(url, json_body={"msgtype": "markdown", "markdown": {"content": content}},
                                    transport=transport)
        if status != 200 or reply.get("errcode", 1) != 0:
            raise SendError(reply.get("errmsg") or text[:200])
        return "企业微信消息已发送"


class DingTalkChannel(Channel):
    key, name, icon = "dingtalk", "钉钉群机器人", "bell"
    hint = "群里的自定义机器人；安全设置选「加签」时填加签密钥"
    fields = (("dingtalk_access_token", "access_token", "Webhook 地址里 access_token= 后面那一串"),
              ("dingtalk_secret", "加签密钥（可选）", "机器人安全设置选「加签」时填写"))
    required = ("dingtalk_access_token",)

    def send(self, msg: dict, transport=None) -> str:
        url = f"https://oapi.dingtalk.com/robot/send?access_token={settings.get('dingtalk_access_token')}"
        if settings.get("dingtalk_secret"):
            ts = str(round(time.time() * 1000))
            url += f"&timestamp={ts}&sign={urllib.parse.quote_plus(_sign(settings.get('dingtalk_secret'), ts))}"
        content = f"### {msg['title']}\n\n" + _md(msg)
        status, text, reply = _post(url, json_body={"msgtype": "markdown", "markdown": {"title": msg["title"], "text": content}},
                                    headers={"Charset": "UTF-8"}, transport=transport)
        if status != 200 or reply.get("errcode", 1) != 0:
            raise SendError(reply.get("errmsg") or text[:200])
        return "钉钉消息已发送"


class PushPlusChannel(Channel):
    key, name, icon = "pushplus", "PushPlus", "zap"
    hint = "微信里收消息：pushplus.plus 上申请一个 token"
    fields = (("pushplus_token", "token", "pushplus.plus 上复制的 token"),)
    required = ("pushplus_token",)

    def send(self, msg: dict, transport=None) -> str:
        status, text, reply = _post(
            "https://www.pushplus.plus/send",
            json_body={"token": settings.get("pushplus_token"), "title": msg["title"],
                       "content": f"## {msg['title']}\n\n{_md(msg)}", "template": "markdown"},
            transport=transport)
        if status != 200 or reply.get("code") != 200:
            raise SendError(reply.get("msg") or text[:200])
        return "PushPlus 消息已发送"


class ServerChanChannel(Channel):
    key, name, icon = "serverchan", "Server 酱", "zap"
    hint = "微信里收消息：填 Server 酱 Turbo 或 Server 酱³ 的 SendKey"
    fields = (("serverchan_sendkey", "SendKey", "SCT… 或 sctp…t…"),)
    required = ("serverchan_sendkey",)

    def send(self, msg: dict, transport=None) -> str:
        key = settings.get("serverchan_sendkey")
        # SendKey 以 sctp<数字>t 开头的是 Server 酱³，每个用户有自己的数字子域名；其余走 Turbo
        uid = re.match(r"^sctp(\d+)t", key)
        url = (f"https://{uid.group(1)}.push.ft07.com/send/{key}.send" if uid
               else f"https://sctapi.ftqq.com/{key}.send")
        status, text, reply = _post(url, data={"title": msg["title"], "desp": f"### {msg['title']}\n\n{_md(msg)}"},
                                    transport=transport)
        if status != 200 or reply.get("code", 0) != 0:
            raise SendError(reply.get("message") or reply.get("error") or text[:200])
        return "Server 酱消息已发送"


class BarkChannel(Channel):
    key, name, icon = "bark", "Bark", "phone"
    hint = "iPhone 上的 Bark App：填 App 里复制的推送地址，或只填 device_key（用官方服务器）"
    fields = (("bark_url", "推送地址或 device_key", "https://api.day.app/你的device_key"),
              ("bark_group", "分组（可选）", "留空用 aiControl"))
    required = ("bark_url",)

    def send(self, msg: dict, transport=None) -> str:
        value = settings.get("bark_url").rstrip("/")
        url = value if "://" in value else f"https://api.day.app/{value}"
        status, text, reply = _post(
            url, json_body={"title": msg["title"], "body": "\n".join(msg["lines"]),
                            "group": settings.get("bark_group") or "aiControl",
                            "level": "timeSensitive" if msg["level"] == "critical" else "active"},
            transport=transport)
        if status != 200 or reply.get("code") != 200:
            raise SendError(reply.get("message") or text[:200])
        return "Bark 消息已发送"


class TelegramChannel(Channel):
    key, name, icon = "telegram", "Telegram", "send"
    hint = "机器人给指定聊天发消息。国内网络一般要填代理，或者自建反代的 API 域名"
    fields = (("telegram_token", "Bot Token", "找 @BotFather 创建机器人后拿到，形如 123456789:AA…"),
              ("telegram_chat_id", "Chat ID", "纯数字；发到群组时是负数，也可以填 @频道用户名"),
              ("telegram_api_host", "API 域名（可选）", "默认 api.telegram.org；自建反代时填"),
              ("telegram_proxy", "代理（可选）", "http://127.0.0.1:7890"))
    required = ("telegram_token", "telegram_chat_id")

    def send(self, msg: dict, transport=None) -> str:
        host = settings.get("telegram_api_host") or "api.telegram.org"
        text = "\n".join([f"<b>{html_lib.escape(msg['title'])}</b>", *(html_lib.escape(line) for line in msg["lines"])])
        status, raw, reply = _post(
            f"https://{host}/bot{settings.get('telegram_token')}/sendMessage",
            json_body={"chat_id": settings.get("telegram_chat_id"), "text": text, "parse_mode": "HTML",
                       "disable_web_page_preview": True},
            proxy=settings.get("telegram_proxy") or None, transport=transport)
        if status != 200 or reply.get("ok") is not True:
            raise SendError(reply.get("description") or raw[:200])
        return "Telegram 消息已发送"


class WebhookChannel(Channel):
    key, name, icon = "webhook", "自定义 Webhook", "link"
    hint = "POST 一段 JSON 到你的地址（n8n、Home Assistant、自己的服务都行）"
    fields = (("webhook_url", "地址", "https://example.com/hook"),
              ("webhook_token", "Bearer Token（可选）", "填了就随请求头发 Authorization: Bearer …"),
              ("webhook_secret", "签名密钥（可选）", "填了就带 X-AIControl-Timestamp 与 X-AIControl-Signature"),
              ("webhook_min_interval", "最小发送间隔（秒，可选）", "0 = 不限；同一地址两次发送之间至少等这么久"))
    required = ("webhook_url",)

    def send(self, msg: dict, transport=None) -> str:
        interval = int(settings.get("webhook_min_interval") or 0)
        url = settings.get("webhook_url")
        with _WEBHOOK_SEND_LOCK:
            now = time.monotonic()
            last = _WEBHOOK_LAST.get(url)
            if interval > 0 and last is not None and now - last < interval:
                wait = interval - (now - last)
                raise SendError(f"Webhook 发送间隔限制：约 {max(1, int(wait + 0.999))} 秒后再发",
                                permanent=False, retry_after=wait)
            _WEBHOOK_LAST[url] = now            # 先占窗口，阻止并发任务同时发两条
            try:
                note = self._send(msg, transport)
            except Exception:
                if last is None:
                    _WEBHOOK_LAST.pop(url, None)
                else:
                    _WEBHOOK_LAST[url] = last
                raise
            _WEBHOOK_LAST[url] = time.monotonic()
            return note

    def _send(self, msg: dict, transport=None) -> str:
        headers = {"Authorization": f"Bearer {settings.get('webhook_token')}"} if settings.get("webhook_token") else {}
        payload = {"source": "aiControl", "event": msg.get("event", ""), "level": msg["level"],
                   "title": msg["title"], "text": plain(msg), "lines": list(msg["lines"]),
                   "time": config.now().isoformat(timespec="seconds")}
        if msg.get("quota_card") is not None:
            payload["card"] = msg["quota_card"]           # F98 配额卡：结构化字段，签名时一起覆盖
        secret = settings.get("webhook_secret")
        if secret:
            # 接收方必须按收到的原始字节验签；规范化只用于在发送端生成完全一致的字节
            raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            stamp = str(int(time.time()))
            signature = hmac.new(secret.encode("utf-8"), stamp.encode("ascii") + b"." + raw,
                                 hashlib.sha256).hexdigest()
            headers = {**headers, "Content-Type": "application/json", "X-AIControl-Timestamp": stamp,
                       "X-AIControl-Signature": f"sha256={signature}"}
            status, text, _ = _post(settings.get("webhook_url"), content=raw, headers=headers, transport=transport)
        else:
            status, text, _ = _post(settings.get("webhook_url"), json_body=payload, headers=headers, transport=transport)
        if not 200 <= status < 300:
            raise SendError(f"HTTP {status}：{text[:160]}")
        return "Webhook 已调用"


_WEBHOOK_LAST: dict[str, float] = {}
_WEBHOOK_SEND_LOCK = threading.Lock()


# F21：下面四个渠道按同样套路各发各的；HTTP 层面失败一律写成 "HTTP 状态码：说明"，_permanent_error 靠它认出 4xx 配置错
_DISCORD_COLORS = {"critical": 0xDD0000, "warn": 0xC96A00, "info": 0x3498DB}


def _discord_error(reply: dict, text: str) -> str:
    """Discord 的错误体 {"message", "code", "errors"}：errors 是一棵嵌套树，叶子在各级的 _errors 里，拍平成一句话；不是 JSON 给原文开头。"""
    if not reply:
        return text[:200]
    out = str(reply.get("message") or text[:200])
    if reply.get("code") is not None:
        out += f"（code {reply['code']}）"

    def leaves(node, path=""):
        if isinstance(node, list):
            return [s for item in node for s in leaves(item, path)]
        if not isinstance(node, dict):
            return []
        own = [f"{path + '：' if path else ''}{e['message']}" for e in node.get("_errors") or []
               if isinstance(e, dict) and e.get("message")]
        return own + [s for key, value in node.items() if key != "_errors"
                      for s in leaves(value, f"{path}.{key}" if path else key)]

    detail = leaves(reply.get("errors"))
    return "；".join([out, *detail])


class DiscordChannel(Channel):
    key, name, icon = "discord", "Discord", "message"
    hint = "频道设置里「整合 → Webhook」创建的机器人：发一条左侧带级别颜色的卡片消息"
    fields = (("discord_webhook", "Webhook 地址", "https://discord.com/api/webhooks/…/…"),)
    required = ("discord_webhook",)

    def send(self, msg: dict, transport=None) -> str:
        # Discord 限长：content 2000、卡片 description 4096、title 256；日报这类长内容截断，而不是被它回 400
        body = {"content": plain(msg)[:2000],
                "embeds": [{"title": msg["title"][:256], "description": _md(msg)[:4096],
                            "color": _DISCORD_COLORS.get(msg["level"], _DISCORD_COLORS["info"])}]}
        status, text, reply = _post(settings.get("discord_webhook"), json_body=body, transport=transport)
        if status not in (200, 204):        # 成功回 200（带消息 JSON）或 204（空响应体）
            raise _http_failure(status, _discord_error(reply, text))
        return "Discord 消息已发送"


class SlackChannel(Channel):
    key, name, icon = "slack", "Slack", "inbox"
    hint = "Slack 里建的 Incoming Webhook，往指定频道发一条文本消息"
    fields = (("slack_webhook", "Webhook 地址", "https://hooks.slack.com/services/…/…/…"),)
    required = ("slack_webhook",)

    def send(self, msg: dict, transport=None) -> str:
        status, text, _ = _post(settings.get("slack_webhook"), json_body={"text": plain(msg)}, transport=transport)
        # 成功回 200 + 纯文本 ok；失败是 4xx + 一句错误码（no_hook_found / invalid_token / hook_disabled …）
        if status != 200:
            raise _http_failure(status, text)
        if text.strip() != "ok":
            raise SendError(f"Slack 返回了：{text[:160]}")
        return "Slack 消息已发送"


# 企业微信应用的 access_token：有效 2 小时，按 CorpID 缓存在进程里，过期前一分钟作废
_WECOM_API = "https://qyapi.weixin.qq.com/cgi-bin"
_WECOM_TOKENS: dict = {}      # corp_id → [access_token, 过期时刻, secret 的指纹]
_WECOM_LOCK = threading.Lock()
# 发消息回这几个 errcode 说明 access_token 过期 / 作废：丢掉缓存重新取一次再发
_WECOM_TOKEN_BAD = (40014, 42001, 41001, 40001)
_WECOM_BUSY = (-1, 45009)     # 系统繁忙 / 调用频率超限：稍后重试可能就好；其余 errcode 都是配置问题


def _wecom_error(what: str, status: int, reply: dict, text: str) -> SendError:
    """企业微信接口的错误。errcode 光看文本分不出配置错还是系统繁忙，由这里判；没有 errcode（网关 5xx / 不是 JSON）按 HTTP 状态算。"""
    code = reply.get("errcode")
    permanent = (code not in _WECOM_BUSY if code is not None
                 else 400 <= status < 500 and status not in (408, 429))
    where = f"errcode {code}" if code is not None else f"HTTP {status}"
    return SendError(f"企业微信应用{what}（{where}）：{reply.get('errmsg') or text[:200]}", permanent=permanent)


def _wecom_token(transport=None) -> str:
    """取 access_token，按 CorpID 缓存到过期前一分钟。

    取 token 的请求放在锁里发：几个任务同时发消息也只取一次（企业微信那边取太勤，旧 token 会提前作废）。
    secret 改过（指纹变了）就重新取。错误说明里不能带 secret。
    """
    corp, secret = settings.get("wecom_corp_id"), settings.get("wecom_secret")
    mark = hashlib.sha256(secret.encode()).hexdigest()[:16]
    with _WECOM_LOCK:
        cached = _WECOM_TOKENS.get(corp)
        if cached and cached[2] == mark and cached[1] > time.time():
            return cached[0]
        query = urllib.parse.urlencode({"corpid": corp, "corpsecret": secret})
        try:
            status, text, reply = _post(f"{_WECOM_API}/gettoken?{query}", method="GET", transport=transport)
        except Exception as e:      # 网络异常：这个请求的地址里带着 secret，异常原文不能原样进错误说明
            raise SendError(f"{type(e).__name__}: {e}".replace(secret, "***"), permanent=False) from None
        _WECOM_TOKENS.pop(corp, None)
        if status != 200 or reply.get("errcode", 0) != 0 or not reply.get("access_token"):    # 成功时不带 errcode
            raise _wecom_error("取 access_token 失败", status, reply, text)
        _WECOM_TOKENS[corp] = [reply["access_token"], time.time() + max(int(reply.get("expires_in") or 0) - 60, 0), mark]
        return reply["access_token"]


class WecomAppChannel(Channel):
    key, name, icon = "wecom_app", "企业微信应用", "users"
    hint = "企业微信自建应用（不是群机器人）：用 CorpID + AgentId + Secret 取 access_token 后给成员发消息"
    fields = (("wecom_corp_id", "企业 ID（CorpID）", "在「我的企业」页，形如 ww…"),
              ("wecom_agent_id", "应用 AgentId", "纯数字，在应用详情页"),
              ("wecom_secret", "应用 Secret", "应用详情页的 Secret"),
              ("wecom_to_user", "接收人（可选）", "成员 UserID，多个用 | 分隔；留空发给 @all"))
    required = ("wecom_corp_id", "wecom_agent_id", "wecom_secret")

    def send(self, msg: dict, transport=None) -> str:
        body = {"touser": settings.get("wecom_to_user") or "@all", "msgtype": "text",
                "agentid": int(settings.get("wecom_agent_id")), "text": {"content": plain(msg)}}
        for retry in range(2):
            status, text, reply = _post(f"{_WECOM_API}/message/send?access_token={_wecom_token(transport)}",
                                        json_body=body, transport=transport)
            if status == 200 and reply.get("errcode") == 0:
                return "企业微信应用消息已发送"
            if reply.get("errcode") in _WECOM_TOKEN_BAD and not retry:
                _WECOM_TOKENS.pop(settings.get("wecom_corp_id"), None)      # token 过期 / 作废：重新取一次再发
                continue
            raise _wecom_error("消息发送失败", status, reply, text)
        raise AssertionError("unreachable")


class NtfyChannel(Channel):
    key, name, icon = "ntfy", "ntfy", "bell"
    hint = "手机装 ntfy App 订阅同一个话题就能收到：官方服务器填 https://ntfy.sh/话题名，自建填自己的地址"
    fields = (("ntfy_url", "推送地址", "https://ntfy.sh/你的话题名"),
              ("ntfy_token", "访问令牌（可选）", "话题设置了保留、或自建服务器要鉴权时填"))
    required = ("ntfy_url",)

    def send(self, msg: dict, transport=None) -> str:
        headers = {"Authorization": f"Bearer {settings.get('ntfy_token')}"} if settings.get("ntfy_token") else {}
        status, text, reply = _post(
            settings.get("ntfy_url"),
            json_body={"title": msg["title"], "message": "\n".join(msg["lines"]),
                       "tags": ["white_check_mark" if msg["level"] == "info" else "warning"]},
            headers=headers, transport=transport)
        if not 200 <= status < 300:
            raise _http_failure(status, reply.get("error") or text)
        return "ntfy 消息已发送"


# QQ 官方机器人：AppID + AppSecret 换 access_token；群 / 单聊走 v2 OpenID 接口，频道走频道消息接口。
# token 有效期内按 AppID 缓存，Secret 改了会重新换；发送返回 token 失效类错误时重取并重发一次。
_QQ_TOKEN_API = "https://bots.qq.com/app/getAppAccessToken"
_QQ_API = "https://api.sgroup.qq.com"
_QQ_TOKENS: dict = {}         # app_id → [access_token, 过期时刻, secret 的指纹]
_QQ_LOCK = threading.Lock()
_QQ_TOKEN_BAD = (11244, 11245)  # token 无效 / 已过期；发送失败时重新取一次


def _qq_error(what: str, status: int, reply: dict, text: str) -> SendError:
    code = reply.get("code")
    detail = reply.get("message") or reply.get("msg") or text[:200]
    where = f"code {code}" if code is not None else f"HTTP {status}"
    permanent = 400 <= status < 500 and status not in (408, 429)
    return SendError(f"QQ 机器人{what}（{where}）：{detail}", permanent=permanent)


def _qq_token(transport=None) -> str:
    app_id, secret = settings.get("qq_app_id"), settings.get("qq_client_secret")
    mark = hashlib.sha256(secret.encode()).hexdigest()[:16]
    with _QQ_LOCK:
        cached = _QQ_TOKENS.get(app_id)
        if cached and cached[2] == mark and cached[1] > time.time():
            return cached[0]
        body = {"appId": app_id, "clientSecret": secret}
        try:
            status, text, reply = _post(_QQ_TOKEN_API, json_body=body, transport=transport)
        except Exception as e:
            raise SendError(f"{type(e).__name__}: {e}".replace(secret, "***"), permanent=False) from None
        _QQ_TOKENS.pop(app_id, None)
        if status != 200 or not reply.get("access_token"):
            error = _qq_error("取 access_token 失败", status, reply, text)
            raise SendError(str(error).replace(secret, "***"), permanent=error.permanent)
        try:
            expires = max(int(reply.get("expires_in") or 0) - 60, 0)
        except (TypeError, ValueError):
            expires = 0
        _QQ_TOKENS[app_id] = [reply["access_token"], time.time() + expires, mark]
        return reply["access_token"]


class QqBotChannel(Channel):
    key, name, icon = "qq_bot", "QQ 官方机器人", "message"
    hint = "QQ 开放平台机器人：用 AppID / AppSecret 获取令牌，向群、单聊或频道的目标 ID 主动推送"
    fields = (("qq_app_id", "AppID", "QQ 开放平台机器人页面的 AppID"),
              ("qq_client_secret", "AppSecret", "QQ 开放平台机器人页面的 AppSecret"),
              ("qq_target_type", "目标类型", "group（群）/ user（单聊）/ channel（频道），留空为 group"),
              ("qq_target_id", "目标 ID", "群或用户的 OpenID；频道填频道 ID"))
    required = ("qq_app_id", "qq_client_secret", "qq_target_id")

    def send(self, msg: dict, transport=None) -> str:
        kind = settings.get("qq_target_type") or "group"
        target = urllib.parse.quote(settings.get("qq_target_id"), safe="")
        path = {"group": f"/v2/groups/{target}/messages", "user": f"/v2/users/{target}/messages",
                "channel": f"/channels/{target}/messages"}.get(kind)
        if path is None:
            raise SendError(f"QQ 机器人目标类型不支持：{kind}", permanent=True)
        body = {"content": plain(msg)[:2000]}
        if kind != "channel":
            body["msg_type"] = 0
        for retry in range(2):
            token = _qq_token(transport)
            status, text, reply = _post(f"{_QQ_API}{path}", json_body=body,
                                        headers={"Authorization": f"QQBot {token}"}, transport=transport)
            if 200 <= status < 300:
                return "QQ 机器人消息已发送"
            if (status == 401 or reply.get("code") in _QQ_TOKEN_BAD) and not retry:
                _QQ_TOKENS.pop(settings.get("qq_app_id"), None)
                continue
            error = _qq_error("消息发送失败", status, reply, text)
            raise SendError(str(error).replace(token, "***"), permanent=error.permanent)
        raise AssertionError("unreachable")


CHANNELS = (EmailChannel(), FeishuChannel(), WecomChannel(), DingTalkChannel(), PushPlusChannel(),
            ServerChanChannel(), BarkChannel(), TelegramChannel(), WebhookChannel(),
            DiscordChannel(), SlackChannel(), WecomAppChannel(), NtfyChannel(), QqBotChannel())


def channel(key: str) -> Channel | None:
    return next((ch for ch in CHANNELS if ch.key == key), None)


def channel_settings() -> list[dict]:
    return [ch.public() for ch in CHANNELS]


def test_message(name: str) -> dict:
    return message("aiControl 测试通知", [f"「{name}」通道已连通。收到这条消息说明配置可用。"], "info")


def _card_title(card: dict) -> str:
    return card.get("card", {}).get("header", {}).get("title", {}).get("content", "飞书通知")


def send_email(subject: str, html: str, to: str | None = None) -> dict:
    """按现成的 HTML 发邮件。"""
    return channel("email").deliver(message(subject, [], "info", html=html, to=to))


def send_feishu(card: dict) -> dict:
    """按现成的卡片发飞书。"""
    return channel("feishu").deliver(message(_card_title(card), [], "info", card=card))


# ------------------------------------------------------------------ 事件
#: 与既有告警组共用开关的事件：新事件不新开设置组（设置页与备份校验的白名单都按 EVENT_GROUPS 走），
#: 「外部会话快失效了，建议迁移」本来就是「登录凭证将过期」的另一面，跟着同一个开关走。
EVENT_GROUP_ALIASES = {"cred_external_session": "cred_expiring"}


def event_enabled(event: str) -> bool:
    """积分过期的两个事件归「积分将过期」一个开关管；外部会话迁移建议归「登录凭证将过期」。"""
    group = (EVENT_GROUP_ALIASES.get(event)
             or ("expire" if event.startswith("expire_") else ("gateway" if event.startswith("gateway_") else event)))
    return group in settings.enabled_events()


def daily_key(event: str, account_id=None, day: str | None = None) -> str:
    return f"{event}|{account_id or 0}|{day or config.today().isoformat()}"


def _account_owner(account_id) -> int | None:
    """账号归谁（multi）。跨作用域读：调用方可能正处在别的用户或管理员的作用域里。"""
    if config.AUTH_MODE != "multi" or account_id is None:
        return None
    try:
        account_id = int(account_id)
    except (TypeError, ValueError):
        return None
    with db.owner_scope(None):
        row = db.one("SELECT owner_id FROM accounts WHERE id = ?", (account_id,))
    return int(row["owner_id"] or 0) if row is not None else None


def _all_owners() -> list[int]:
    """multi 下所有启用用户（系统级广播扇出用）。"""
    with db.owner_scope(None):
        rows = db.all("SELECT DISTINCT owner_id FROM users WHERE disabled = 0 ORDER BY owner_id")
    return [int(row["owner_id"]) for row in rows if row["owner_id"] is not None]


def _write_owners(account_id=None) -> list[int | None]:
    """这条通知该写到谁名下；返回要逐个投递的作用域列表（None = single 模式，不隔离）。

    归属口径（multi）：
      1. 带 account_id：永远落账号 owner——告警讲的是那个账号，只有主人能处理，与当前作用域无关；
      2. 没有账号但当前有作用域（用户请求 / 任务 / 管理员自己操作）：落当前写入 owner，
         管理员点出来的东西归他自己，不往所有用户渠道里灌；
      3. 都没有（后台线程里的系统级广播）：按启用用户扇出，每人一行、各用自己的渠道与去重键；
      4. single 模式：保持原样（None → 表默认 owner_id=0），不扇出。
    """
    if config.AUTH_MODE != "multi":
        return [None]
    owner = _account_owner(account_id)
    if owner is not None:
        return [owner]
    current = db.write_owner()
    if current is not None:
        return [int(current)]
    return _all_owners() or [0]


def _expire_plans(event: str, msg: dict) -> list[tuple[int, dict]] | None:
    """过期预警一条消息里可能混了几个用户的账号：按账号 owner 拆成每人一条。

    只处理 expire_* 且消息里带 targets（每项含 account_id）的情况；任何一个目标定不到主人，
    就整条按原样发（不猜归属）。返回 None 表示这条消息不按账号拆。
    """
    targets = msg.get("targets")
    if not event.startswith("expire_") or not isinstance(targets, list) or not targets:
        return None
    if config.AUTH_MODE != "multi":
        return None
    groups: dict[int, list[dict]] = {}
    for target in targets:
        owner = _account_owner(target.get("account_id")) if isinstance(target, dict) else None
        if owner is None:
            return None
        groups.setdefault(owner, []).append(target)
    if len(groups) == 1:
        return [(next(iter(groups)), msg)]
    return [(owner, expire_message(subset, msg.get("level") or "warn")) for owner, subset in groups.items()]


def emit(event: str, msg: dict, *, account_id: int | None = None, dedup_key: str | None = None,
         always: bool = False) -> dict:
    """把一件事发到所有配置了的渠道。

    dedup_key  传 None 按"事件 + 账号 + 今天"去重（同一账号同一事件当天只发一次）；传 "" 不去重；
               也可以自己给一个（比如凭证过期按剩余天数分档，每档只发一次）。
    always     跳过"这个事件关着"的检查，面板上手动发日报用。
    返回 {"status": sent | failed | skipped | deduped | disabled, "sent": 是否至少发到一个渠道, "channels": 各渠道结果}。
    """
    # 一条消息可能要在几个作用域里各发一份（系统级广播扇出 / 过期预警按账号拆开）：归属解析见
    # _write_owners，投递本身仍是「在当前作用域里做原来的那套事」，见 _emit_one。
    msg = {**msg, "event": event}
    key = daily_key(event, account_id) if dedup_key is None else dedup_key
    plans = _expire_plans(event, msg) or [(owner, msg) for owner in _write_owners(account_id)]
    results = {}
    for owner, plan in plans:
        if owner is None:
            results[owner] = _emit_one(event, plan, key, always)
        else:
            with db.owner_scope(owner):
                results[owner] = _emit_one(event, plan, key, always)
    channels: dict = {}
    for result in results.values():
        channels.update(result["channels"])
    statuses = {result["status"] for result in results.values()}
    sent = any(result["sent"] for result in results.values())
    status = "sent" if sent else next((s for s in ("failed", "skipped", "deduped") if s in statuses), "disabled")
    # 安卓系统通知整条消息只发一次，不随多用户扇出重复；桌面端静默跳过
    if msg["lines"] and event not in ("daily_report", "quota_card") and statuses & {"sent", "failed", "skipped"}:
        device.notify(msg["title"], "\n".join(msg["lines"])[:300])
    return {"status": status, "sent": sent, "channels": channels, "owners": list(results)}


def _emit_one(event: str, msg: dict, key: str, always: bool) -> dict:
    """在当前作用域里发一次：事件开关 → 去重认领 → 各渠道投递（原 emit 的主体）。"""
    if not always and not event_enabled(event):
        return {"status": "disabled", "sent": False, "channels": {}}
    msg = {k: v for k, v in msg.items() if k != "targets"}   # targets 只用于拆分，不进 payload / 外发正文
    channels = [ch for ch in CHANNELS if ch.configured()]
    # 认领和插记录在同一个写事务里：两个任务同时碰到同一个问题时也只发一次。
    # 没配渠道时连之前的 skipped 也认领（同一条不反复落 skipped 行）；但配了渠道之后，之前因「没配渠道」
    # 被 skipped 的那条不能挡住这次补发——2026-12-27 的两条登录失效告警就是这么永远没发出去的。
    claimed = "('sent', 'pending')" if channels else "('sent', 'skipped', 'pending')"
    with db.tx() as c:
        if key and c.execute(f"SELECT 1 FROM notifications WHERE dedup_key = ? AND status IN {claimed}",
                             (key,)).fetchone():
            return {"status": "deduped", "sent": False, "channels": {}}
        if not channels:
            _insert(c, "none", msg, "skipped", "没有配置通知渠道", key)
            rows = {}
        else:
            rows = {ch.key: _insert(c, ch.key, msg, "pending", "", key) for ch in channels}
    results = {ch.key: ch.deliver(msg, event=event, dedup_key=key, row_id=rows[ch.key]) for ch in channels}
    sent = any(r["ok"] for r in results.values())
    return {"status": "sent" if sent else ("failed" if channels else "skipped"), "sent": sent, "channels": results}


# ------------------------------------------------------------------ 送达核实
def configured_channels() -> list[str]:
    """当前作用域里配置好了的渠道 key；空列表 = 一条告警都发不出去。"""
    return [ch.key for ch in CHANNELS if ch.configured()]


def delivery_verdict(result: dict | None) -> dict:
    """把 emit() 的返回翻成「到底发出去没有」：{"delivered", "status", "problem"}。

    skipped / 渠道全部失败 / 事件被关，都算没发出去，并给出能照着处理的原因；deduped 这里先按「之前发过」算，
    emit_verified 会再核实那条到底发没发。
    """
    result = result if isinstance(result, dict) else {}
    status = str(result.get("status") or "")
    if result.get("sent") or status == "sent":
        return {"delivered": True, "status": "sent", "problem": ""}
    if status == "deduped":
        return {"delivered": True, "status": "deduped", "problem": ""}
    if status == "skipped" or not configured_channels():
        return {"delivered": False, "status": status or "skipped",
                "problem": "没有配置通知渠道：告警一条都没发出去，请在「通知」里至少配置一个能用的渠道"}
    if status == "failed":
        errors = [str(r.get("message") or "") for r in (result.get("channels") or {}).values() if not r.get("ok")]
        return {"delivered": False, "status": "failed",
                "problem": "通知渠道发送失败：" + "；".join(runlog.redact(e)[:80] for e in errors[:3])}
    if status == "disabled":
        return {"delivered": False, "status": "disabled", "problem": "这个事件的通知在设置里是关着的"}
    return {"delivered": False, "status": status or "unknown", "problem": f"通知没有发出（{status or '未知状态'}）"}


def emit_verified(event: str, msg: dict, *, account_id: int | None = None, dedup_key: str | None = None,
                  always: bool = False) -> dict:
    """发一条告警并核实送达：没发出去（没配渠道 / 渠道失败 / 事件关着）就在运行日志里明说，不再默默跳过。

    返回 emit() 的结果，另带 delivered / problem。
    """
    result = emit(event, msg, account_id=account_id, dedup_key=dedup_key, always=always)
    verdict = delivery_verdict(result)
    if verdict["status"] == "deduped":
        key = daily_key(event, account_id) if dedup_key is None else dedup_key
        try:
            sent_row = db.one("SELECT 1 FROM notifications WHERE dedup_key = ? AND status = 'sent' LIMIT 1", (key,))
        except Exception:
            sent_row = None
        verdict = ({"delivered": True, "status": "deduped", "problem": ""} if sent_row
                   else {"delivered": False, "status": "deduped",
                         "problem": "之前的同一条告警也没发出去（没有配置通知渠道）"})
    result["delivered"] = verdict["delivered"]
    result["problem"] = verdict["problem"]
    if not verdict["delivered"]:
        runlog.warn("notify", f"告警没有发出去（{verdict['status']}）：{msg.get('title') or event}；{verdict['problem']}")
    return result


def account_event(event: str, a, reason: str = "") -> dict:
    """账号出了要人处理的事：登录失效 / 账号受限。发出去没有会被核实，没发出去写进运行日志。"""
    kind, advice = {
        "no_session": ("登录失效", "的登录态已经失效，任务不会再调度它。请到「账号详情」重新登录或更新凭据。"),
        "restricted": ("账号受限", "被平台限制了，任务不会再调度它。请先到平台上确认账号状态。"),
    }[event]
    lines = [f"{a['alias']}（{registry.platform_name(a['platform'])}）{advice}"]
    if reason:
        lines.append(f"平台返回：{reason}")
    return emit_verified(event, message(f"{kind}：{a['alias']}", lines, "critical"), account_id=a["id"])


_FAILED_TITLES = {"channel_blocked": "请求被平台拦截", "device_rejected": "设备号已被占用"}


def failed_event(a, items: list[tuple[str, str]], *, result: str = "failed", exhausted: bool = False) -> dict:
    """一个账号有动作没做成。items 是 [(动作名, 原因)]；exhausted 表示今天的自动补跑已经结束。"""
    lines = [f"{label}：{reason}" for label, reason in items[:6]]
    if len(items) > 6:
        lines.append(f"另有 {len(items) - 6} 项")
    if exhausted:
        lines.append("今天的自动补跑已经结束，需要手动处理。")
    return emit("checkin_failed", message(f"{_FAILED_TITLES.get(result, '签到没成功')}：{a['alias']}", lines),
                account_id=a["id"])


def check_credentials(do_notify: bool = True) -> list[dict]:
    """到期后会断掉登录态的凭证，返回名单；do_notify 时逐个发告警。

    两类都算：没有续期令牌的（accessToken 一到期就失效），以及有续期令牌但令牌本身也有寿命的。
    按剩余天数分三档（1 天内 / 3 天内 / 更久），每档每个账号只报一次：越临近越提醒，但不天天刷屏。
    """
    from . import credential_service as creds
    limit = settings.cred_warn_days()
    warned = []
    for a in db.all("SELECT * FROM accounts WHERE status = 'active' ORDER BY id"):
        risk = creds.expiry_risk_detail(a)
        days = risk["days_left"] if risk else None
        if days is None or days > limit:
            continue
        warned.append({"account_id": a["id"], "alias": a["alias"], "days_left": days, "kind": risk["kind"]})
        if not do_notify:
            continue
        name = f"{a['alias']}（{registry.platform_name(a['platform'])}）"
        gone = days <= 0
        what = "续期令牌" if risk["kind"] == "refresh" else "登录凭证"
        why = ("凭据里带了续期令牌，但续期令牌自己也要到期" if risk["kind"] == "refresh"
               else "而且凭据里没有可用的续期凭据")
        emit("cred_expiring", message(
            f"{what}{'已过期' if gone else f'还有 {days} 天过期'}：{a['alias']}",
            [f"{name}的{what}{'已经过期' if gone else f'将在 {days} 天内过期'}，{why}，"
             f"{'签到会失败' if gone else '过期后签到会失败'}。",
             "请到「账号详情」重新登录或重新导入，更新凭据。"],
            "critical" if days <= 1 else "warn"),
            account_id=a["id"], dedup_key=f"cred_expiring|{a['id']}|{'1' if days <= 1 else '3' if days <= 3 else 'more'}")
    return warned


# ------------------------------------------------------------------ 日报
#: 签到结果的标签（日报「需要处理」逐条用的 code；文案在 services/daily_report_text 的词条表里）
_CHECKIN_LABEL_CODE = {"cooldown": "daily.checkin.label.cooldown", "failed": "daily.checkin.label.failed",
                       "device_rejected": "daily.checkin.label.device_rejected",
                       "channel_blocked": "daily.checkin.label.channel_blocked"}
#: 积分来源的标签（同上；认不出的来源按原码透传，不当成中文长句翻译）
_POINTS_REASON_CODE = {"signin": "daily.points.reason.signin", "growth": "daily.points.reason.growth",
                       "claim": "daily.points.reason.claim", "lottery": "daily.points.reason.lottery"}


def report_blocks(now: datetime | None = None) -> dict:
    """日报正文的结构化版本：{title, level, blocks}——每行都是 daily_report_text 的一条 code + 参数。

    为什么（2026-12-29）：英文界面下日报正文中英混排（"Check in: 21 succeeded · 本来已签 3 · 等自动补跑 1"），
    根因是这里只用 f-string 拼中文长句。现在同一份取数结果先落成结构化消息，再由同一套模板渲染两份成品：
    中文逐字等于改动前（tests/test_daily_report_i18n.py 有基线快照守着），英文由同一份参数渲染。
    取数来源、口径与 level 的判定与改动前完全一致，没有换任何一个数据来源。
    """
    from . import checkin_service as cs
    from . import credential_service as creds
    from . import daily_report_text as dtext

    now = now or config.now()
    today = now.date().isoformat()
    # 「还有几天过期」一律按这一份 now 算，不读墙钟：日报的「现在」是参数，不是这台机器的钟
    now_ts = now.timestamp()
    accounts = db.all("SELECT * FROM accounts ORDER BY id")
    active = [a for a in accounts if a["status"] == "active"]
    by_id = {a["id"]: a for a in accounts}

    def label(account):
        """「账号别名（平台名）」：别名与平台名是数据，英文侧只把平台显示名换成英译名。"""
        return dtext.who(account["alias"], registry.platform_name(account["platform"]))

    todo: list[dict] = []
    level = "info"
    for status, what in (("expired", "daily.todo.status.expired"),
                         ("restricted", "daily.todo.status.restricted")):
        names = [a["alias"] for a in accounts if a["status"] == status]
        if names:
            more = dtext.build("daily.todo.accounts.more", n=len(names)) if len(names) > 6 else ""
            todo.append(dtext.build("daily.todo.accounts", what=dtext.msg(what),
                                    names=dtext.mlist(names[:6]), more=more))
            level = "critical"

    recs = db.all("SELECT r.account_id, r.result, r.detail_json, r.finished_at, a.credential_issued_at "
                  "FROM checkin_records r LEFT JOIN accounts a ON a.id = r.account_id "
                  "WHERE r.checkin_date = ?", (today,))
    # 换过凭据后，换之前留下的当天失败记录不算今日失败（与账号概览 / 看板同口径）
    recs = [r for r in recs if not cs.stale_failure(r, r)]
    done = sum(1 for r in recs if r["result"] == "ok")
    already = sum(1 for r in recs if r["result"] == "already")
    waiting = failed = 0
    for r in recs:
        if r["result"] in ("ok", "already", "inactive", "no_session"):
            continue
        if r["result"] == "cooldown":
            waiting += 1
        else:
            failed += 1
            level = "warn"
        reason = db.loads(r["detail_json"], {}).get("message", "")
        todo.append(dtext.build("daily.todo.checkin",
                                what=dtext.msg(_CHECKIN_LABEL_CODE.get(r["result"],
                                                                      "daily.checkin.label.failed")),
                                who=label(by_id[r["account_id"]]), reason=reason,
                                reason_en=dtext.data_en(reason)))
    idle = sum(1 for a in active if a["id"] not in {r["account_id"] for r in recs})

    others = db.all(
        "SELECT r.action, r.target, r.result, r.detail_json, a.alias, a.platform FROM action_records r "
        "JOIN accounts a ON a.id = r.account_id WHERE r.checkin_date = ? "
        "AND r.result NOT IN ('ok', 'already', 'inactive', 'unsupported', 'no_session', 'dry_run') ORDER BY r.id",
        (today,))
    for r in others[:4]:
        detail = db.loads(r["detail_json"], {})
        reason = detail.get("message", "")
        todo.append(dtext.build("daily.todo.action",
                                action=detail.get("name") or r["target"] or r["action"],
                                action_en=dtext.name_en(detail.get("name"), r["target"], r["action"]),
                                what=dtext.msg("daily.todo.action.waiting" if r["result"] == "cooldown"
                                               else "daily.todo.action.failed"),
                                who=dtext.who(r["alias"], registry.platform_name(r["platform"])),
                                reason=reason, reason_en=dtext.data_en(reason)))

    for a in active:
        risk = creds.expiry_risk_detail(a, now=now_ts)
        days = risk["days_left"] if risk else None
        if days is not None and days <= settings.cred_warn_days():
            refresh = risk["kind"] == "refresh"
            gone = days <= 0
            if gone:
                what = dtext.msg("daily.cred.refresh.gone" if refresh else "daily.cred.access.gone")
            else:
                what = dtext.build("daily.cred.refresh.left" if refresh else "daily.cred.access.left", n=days)
            todo.append(dtext.build("daily.todo.credential", what=what, who=label(a),
                                    why=dtext.msg("daily.cred.why.refresh" if refresh
                                                  else "daily.cred.why.access")))
            level = "critical" if days <= 1 else (level if level == "critical" else "warn")

    nodes: list[dict] = []
    nodes.append(dtext.build("daily.checkin", done=done,
                            already=dtext.build("daily.checkin.already", n=already) if already else "",
                            waiting=dtext.build("daily.checkin.waiting", n=waiting) if waiting else "",
                            failed=dtext.build("daily.checkin.failed", n=failed) if failed else "",
                            idle=dtext.build("daily.checkin.idle", n=idle) if idle else "",
                            active=len(active)))
    # 报表口径：回收站（软删除）账号的流水不计——与上面的「启用账号」计数、积分中心合计同一规则。
    # 演示账号照旧计入：日报是「账号活动报告」，MockAdapter 的模拟流水也是它在本机跑出来的活动。
    kept = {int(a["id"]) for a in accounts if a["status"] != "deleted"}
    gains: dict[str, int] = {}
    for r in db.all("SELECT account_id, reason, SUM(change) AS n FROM point_ledgers "
                    "WHERE substr(ts, 1, 10) = ? GROUP BY account_id, reason", (today,)):
        if int(r["account_id"]) not in kept:
            continue
        gains[r["reason"]] = gains.get(r["reason"], 0) + int(r["n"] or 0)
    total = sum(gains.values())
    reason_nodes: list[dict] = []
    for reason, n in sorted(gains.items()):
        if not n or reason == "adjust":
            continue
        reason_nodes.append(dtext.build(_POINTS_REASON_CODE.get(reason, "daily.points.reason.other"),
                                        n=f"{'+' if n > 0 else ''}{n}",
                                        label=_LEDGER_LABEL.get(reason, reason)))
    if gains.get("adjust"):                        # 余额校准固定排在最后（与改动前同序）
        n = gains["adjust"]
        reason_nodes.append(dtext.build("daily.points.reason.adjust", n=f"{'+' if n > 0 else ''}{n}"))
    # 余额优先用快照（平台真实值），从没取到过余额的账号退回本地流水
    from . import credit_service as credits
    known = [credits.latest_balance(a["id"]) for a in active]
    known = [value if value is not None else cs.last_known_points(a["id"])[1]
             for a, value in zip(active, known)]
    balance = sum(known)
    nodes.append(dtext.build("daily.points", total=f"{'+' if total > 0 else ''}{total}",
                             parts=dtext.build("daily.points.parts", items=dtext.mlist(reason_nodes))
                             if reason_nodes else "", balance=balance))

    # F22：近 7 天（含今天）积分进出汇总——只在窗口内真的有流水时出这一行
    week_start = (now.date() - timedelta(days=6)).isoformat()
    # 逐账号汇总再按 kept 过滤：回收站（软删除）账号的流水不计，与「今日积分」同一规则
    gained_7d = spent_7d = 0
    for r in db.all("SELECT account_id, change FROM point_ledgers "
                    "WHERE substr(ts, 1, 10) BETWEEN ? AND ?", (week_start, today)):
        if int(r["account_id"]) not in kept:
            continue
        change = int(r["change"] or 0)
        if change > 0:
            gained_7d += change
        else:
            spent_7d += change      # 与原来一致：消耗记成负数，净额 = 获得 + 消耗
    if gained_7d or spent_7d:
        net = gained_7d + spent_7d
        nodes.append(dtext.build("daily.points.week", gained=gained_7d, spent=spent_7d,
                                 spent_abs=abs(spent_7d), net=f"{'+' if net >= 0 else ''}{net}"))

    # F22：今天已签账号里最长的连登（1 天不算连登，不出这一行）
    streak = db.one(
        "SELECT a.alias, r.streak_days, r.detail_json FROM checkin_records r JOIN accounts a ON a.id = r.account_id "
        "WHERE r.checkin_date = ? AND r.result IN ('ok', 'already') AND r.streak_days > 0 "
        "ORDER BY r.streak_days DESC, r.id ASC LIMIT 1", (today,))
    if streak and int(streak["streak_days"] or 0) > 1:
        streak_source = (db.loads(streak["detail_json"], {}) or {}).get("streak_source", "")
        kind = "daily.streak.platform" if streak_source == "platform_checkin" else "daily.streak.continuous"
        nodes.append(dtext.build("daily.streak", alias=streak["alias"], kind=dtext.msg(kind),
                                 days=int(streak["streak_days"])))

    # F22：最近一次要跑的任务（有等待补跑的优先说补跑）
    upcoming = []
    for task_row in db.all("SELECT name, next_run, retry_at FROM tasks WHERE enabled = 1"):
        next_run, retry_at = str(task_row["next_run"] or ""), str(task_row["retry_at"] or "")
        if not next_run and not retry_at:
            continue
        if retry_at and (not next_run or retry_at <= next_run):
            upcoming.append((retry_at, task_row["name"], True))
        else:
            upcoming.append((next_run, task_row["name"], False))
    if upcoming:
        upcoming.sort(key=lambda item: item[0])
        when, name, is_retry = upcoming[0]
        stamp = f"{when[5:10]} {when[11:16]}" if len(when) >= 16 else when
        nodes.append(dtext.build("daily.upcoming",
                                 what=dtext.msg("daily.upcoming.retry" if is_retry else "daily.upcoming.next"),
                                 name=name, name_en=dtext.task_en(name), stamp=stamp))

    if todo:
        nodes.append(dtext.msg("daily.todo.heading"))
        nodes.extend(todo[:10])
        if len(todo) > 10:
            nodes.append(dtext.build("daily.todo.more", n=len(todo) - 10))
    else:
        nodes.append(dtext.msg("daily.todo.none"))

    warn_days, _ = settings.expire_days()
    expiring = [e for e in cs.expiry_list() if 0 <= e["days_left"] <= warn_days]
    if expiring:
        est = sum(1 for e in expiring if e["estimated"])
        item_nodes = [dtext.build("daily.expiring.item", alias=e["alias"], points=e["points"],
                                  days=e["days_left"]) for e in expiring[:3]]
        nodes.append(dtext.build("daily.expiring", count=len(expiring),
                                 points=sum(e["points"] for e in expiring), days=warn_days,
                                 # 列表连接符两种语言不同（中文「；」/ 英文「; 」），句子仍在词条表里
                                 items=dtext.join(item_nodes, "zh"),
                                 items_en=dtext.join(item_nodes, "en"),
                                 est=dtext.build("daily.expiring.est", n=est) if est else "",
                                 more=dtext.msg("daily.expiring.more") if len(expiring) > 3 else ""))

    growth = db.all("SELECT target, detail_json, SUM(gained_points) AS n FROM action_records "
                    "WHERE checkin_date = ? AND action = 'growth' GROUP BY target ORDER BY MIN(id)", (today,))
    got = []
    for r in growth:
        if not r["n"]:
            continue
        name = db.loads(r["detail_json"], {}).get("name") or r["target"]
        got.append(dtext.build("daily.growth.item", name=name, n=int(r["n"]),
                               name_en=dtext.name_en(name, r["target"], generic="Growth item")))
    if got:
        nodes.append(dtext.build("daily.growth", items=dtext.mlist(got)))
    # 2026-12-29：日报尾部追加三块昨日结论（凭据未读告警 / 备份演练 / 签到与积分）。
    # 只追加：上面这些段落一个字都不改；三块各自的取数与口径在 services/daily_rollup。
    nodes.extend(_rollup_nodes(now))
    # 2026-12-29：最尾再补一行凭据周报摘要（在三块之后，只一行；无事件写「本周无相关事件」）。
    # 只追加：上面这些段落一个字都不改；取数与判定在 services/credential_weekly。
    nodes.extend(_weekly_nodes(now))
    return {"title": dtext.title(now), "level": level, "blocks": nodes}


def report_message(now: datetime | None = None, lang: str = "zh") -> dict:
    """当天汇总：签到、积分、要处理的事、即将过期的积分。全部正常时只有一行"一切正常"。

    F22 增强：近 7 天积分进出（获得 / 消耗 / 净）、最长连登账号与天数、下一次任务（或等待补跑）的时间。

    两种语言（2026-12-29）：lang 决定 title / lines 用哪种语言；不传就是中文，与改动前逐字一致。
    另外一律带上双语成品（title_zh / title_en / lines_zh / lines_en）与结构化 blocks，界面按语言取，
    发到通知渠道的仍是中文（日报是账号活动报告，渠道不跟界面的语言走）。
    """
    from . import daily_report_text as dtext

    built = report_blocks(now)
    title_zh, title_en = dtext.render(built["title"], "zh"), dtext.render(built["title"], "en")
    lines_zh = [line for line in (dtext.render(node, "zh") for node in built["blocks"]) if line]
    lines_en = [line for line in (dtext.render(node, "en") for node in built["blocks"]) if line]
    english = str(lang).lower() == "en"
    return {"title": title_en if english else title_zh, "lines": lines_en if english else lines_zh,
            "level": built["level"], "title_zh": title_zh, "title_en": title_en,
            "lines_zh": lines_zh, "lines_en": lines_en, "blocks": built["blocks"]}


def _rollup_nodes(now) -> list[dict]:
    """三块昨日结论的消息节点（只读）。这一块自己出错也不拖垮整份日报，只写一句「检查出错」。"""
    from . import daily_report_text as dtext
    from . import daily_rollup

    try:
        return dtext.rollup_nodes(daily_rollup.collect(now=now))
    except Exception as e:                          # noqa: BLE001 - 附录坏了不能把整条日报吞掉
        runlog.warn("notify", f"日报昨日结论：整块检查出错（{type(e).__name__}: {e}）")
        return [dtext.build("daily.rollup.heading", line=daily_rollup.ROLLUP_HEADING),
                dtext.build("daily.rollup.failed", error=type(e).__name__,
                            line=f"昨日结论：检查出错（{type(e).__name__}），这三块今天的结论不可信")]


def _weekly_nodes(now) -> list:
    """日报最尾那一行凭据周报摘要（只读：collect 不写库、不发通知、不联网）。

    取不到就整行不写：宁可少一行附录，也不拿 0 或空串冒充「本周没有凭据事件」。
    """
    from . import credential_weekly
    from . import daily_report_text as dtext

    try:
        return [dtext.weekly_line(credential_weekly.collect(now=now))]
    except Exception as e:                          # noqa: BLE001 - 附录坏了不能把整条日报吞掉
        runlog.warn("notify", f"日报凭据周报摘要：整行跳过（{type(e).__name__}: {e}）")
        return []


def report_markdown(now: datetime | None = None, msg: dict | None = None, lang: str = "zh") -> str:
    """把日报排成一份 Markdown（与面板预览 / 通知同一份内容，可以单独粘给人）。

    老段落一行不动，只逐行排成列表（「需要处理：」这种结尾带冒号的行当小标题加粗）；
    追加的三块昨日结论单独成「### 昨日结论」一节。lang="en" 时用同一份内容的英文成品。
    """
    from . import daily_report_text as dtext
    from . import daily_rollup

    english = str(lang).lower() == "en"
    payload = msg or report_message(now, lang=lang)
    lines = [str(line) for line in ((payload.get("lines_en") if english else payload.get("lines_zh"))
                                    or payload.get("lines") or [])]
    # 小标题在两种语言里各一个写法：按标记找它，不再数「最后四行」——2026-12-29 尾部又加了一行
    # 凭据周报摘要，数行数的写法会把它算进正文，于是它不再是附录里的一条。
    marker = dtext.render(dtext.build("daily.rollup.heading", line=daily_rollup.ROLLUP_HEADING),
                          "en" if english else "zh")
    cut = lines.index(marker) if marker in lines else -1
    if cut >= 0:
        body, rollup = lines[:cut], lines[cut + 1:]
    else:
        body, rollup = lines, []
    title = (payload.get("title_en") if english else payload.get("title_zh")) or payload.get("title")
    out = [f"## {title or 'aiControl 日报'}", ""]
    for line in body:
        out.append(f"**{_escape_md(line)}**" if line.endswith(("：", ":")) else f"- {_escape_md(line)}")
    if rollup:
        out.extend(["", "### Yesterday's results" if english else "### 昨日结论", ""])
        out.extend(f"- {_escape_md(line)}" for line in rollup)
    return "\n".join(out)


def daily_report(now: datetime | None = None, force: bool = False) -> dict:
    """发今天的日报。每个渠道每天一份；force 用于面板上的"立即发送"。

    多用户模式下日报按 owner 去重：每个 owner 各一份，不会因为别人先发过就跳过。
    """
    now = now or config.now()
    owner = db.current_owner()
    prefix = f"owner:{owner}|" if config.AUTH_MODE == "multi" and owner is not None else ""
    key = f"daily_report|{prefix}0|{now:%Y-%m-%d}" + (f"|{time.time_ns()}" if force else "")
    return emit("daily_report", report_message(now), dedup_key=key, always=force)


def _report_if_due_one(now: datetime) -> dict:
    if not event_enabled("daily_report"):
        return {"status": "disabled", "sent": False, "channels": {}}
    hour, minute = settings.report_time()
    if (now.hour, now.minute) < (hour, minute):
        return {"status": "not_due", "sent": False, "channels": {}}
    return daily_report(now)


def _report_owners() -> list[int]:
    with db.owner_scope(None):
        rows = db.all("SELECT DISTINCT owner_id FROM users WHERE disabled = 0 ORDER BY owner_id")
    return [int(row["owner_id"]) for row in rows if row["owner_id"] is not None]


def report_if_due(now: datetime | None = None) -> dict:
    """到点了吗：日报时间已过、今天还没发过就发（开机晚了补发）；没到点或已经发过什么都不做。

    多用户模式按 owner 逐个检查：每个用户用自己的通知配置和日报时间，互不影响。
    """
    now = now or config.now()
    if config.AUTH_MODE != "multi":
        return _report_if_due_one(now)
    results = {}
    for owner in _report_owners():
        with db.owner_scope(owner):
            if not any(ch.configured() for ch in CHANNELS):
                results[str(owner)] = {"status": "no_channel", "sent": False, "channels": {}}
                continue
            results[str(owner)] = _report_if_due_one(now)
    return results or {"status": "no_users", "sent": False, "channels": {}}
