"""通知历史「时间」列（2026-12-28 真实界面验收发现的缺陷）。

现象：面板通知历史 56 条记录的时间列全是「未知」，渠道 / 标题 / 状态都正常。
实测（生产库只读副本）：52 条记录 status 全是 skipped、channel 全是 none、sent_at 全 NULL。
根因是**落库时就没写时间**：notifier._stamp() 只给 sent / failed 写时间，skipped 一律 None。
不是序列化丢了（serialize.notification 有 sent_at），也不是前端解析不了（ui.js 的 parseDateMs 能解析
带微秒的 ISO，已实测）。

这里钉住四件事（先红后绿；反向验证：把 sent_at 从 serialize.notification 里去掉，①② 立刻变红）：
  ① 新写入的通知（含 skipped）落库就有时间，接口回 ISO 8601；
  ② 前端 nbTimeHtml 走 fmtRel（刚刚 / N 天前），不再是「未知」；
  ③ 旧记录（库里就是 NULL）显示「未知」+「已跳过，无发送时间」（skipped 是从来没发过，
     不是「旧记录没保存时间」；2026-12-28 验收把这句误导文案改准了），绝不拿当前时间伪造；
  ④ 前后端字段名一致：接口给的键就是页面读的键，重投回包的状态 / 时间在 data 里（页面要摊平再读）。

数据目录 AICTRL_DATA_DIR=.testdata-ntime（本文件独占，不碰用户真实 backend/data）；不发真实消息。
"""
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-ntime")
os.environ["AICTRL_SEED"] = "0"

import httpx  # noqa: E402
import pytest  # noqa: E402
from helpers import Fake  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import config, db  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402
from app.services import notifier  # noqa: E402
from app.services import settings as st  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")

HOOK = "https://hooks.example.com/aic"
MSG = notifier.message("签到没成功 · 主号", ["主号 签到没成功：登录失效"], "warn")

# 接口返回的键必须与页面读取的键完全一致（多一个少一个都在这里看得见）
NOTIFY_KEYS = {"id", "channel", "level", "title", "payload", "summary", "status", "error",
               "delivered", "reason", "sent_at", "event", "dedup_key", "retry_at", "retry_count"}
ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?$")


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


@pytest.fixture()
def wire(monkeypatch):
    """通知渠道的 HTTP 接到回放器上；同步重试的等待归零，免得测试真睡一秒。"""
    monkeypatch.setattr(notifier, "RETRY_DELAY", 0)

    def setup(routes):
        fake = Fake(routes)
        monkeypatch.setattr(notifier, "TRANSPORT", httpx.MockTransport(fake))
        return fake

    return setup


def emit_without_channel() -> dict:
    """一个渠道都不配 → emit 落一条 skipped 行（生产库里 52 条历史全是这种）。"""
    out = notifier.emit("checkin_failed", MSG)
    assert out["status"] == "skipped", out
    return db.one("SELECT * FROM notifications ORDER BY id DESC LIMIT 1")


def legacy_row(**extra) -> int:
    """修复前落库的那种行：skipped + channel=none + sent_at 为空。"""
    data = {"channel": "none", "level": "warn", "title": "旧告警", "payload": "旧告警\n正文",
            "status": "skipped", "error": "没有配置通知渠道", "event": "checkin_failed",
            "dedup_key": "k-legacy", "sent_at": None}
    data.update(extra)
    return db.insert("notifications", data)


# ================================================================ ① 新记录必须带时间

def test_new_notification_lands_with_time(client):
    """skipped 行也要有时间：以前是 NULL，面板时间列因此永远「未知」。"""
    row = emit_without_channel()
    assert row["status"] == "skipped"
    assert row["sent_at"], "落库时就得写时间（_stamp 对所有状态都写）"
    stamp = datetime.fromisoformat(row["sent_at"])
    assert abs((config.now() - stamp).total_seconds()) < 120, row["sent_at"]   # 就是刚才那一刻

    api_row = client.get("/api/notify").json()[0]
    assert api_row["sent_at"] == row["sent_at"]
    assert ISO_RE.match(api_row["sent_at"]), api_row["sent_at"]               # ISO 8601，前端 new Date 认


def test_time_filter_now_sees_skipped_rows(client):
    """有时间之后，按时间窗筛也能筛到 skipped 行（以前它们对时间筛选是隐形的）。"""
    emit_without_channel()
    day = config.now().strftime("%Y-%m-%d")
    assert [r["title"] for r in client.get("/api/notify", params={"since": day}).json()] == [MSG["title"]]
    assert client.get("/api/notify", params={"since": "2000-01-01", "until": "2000-01-02"}).json() == []


# ================================================================ ④ 字段名：接口键 = 页面读的键

def test_serialized_keys_match_what_the_page_reads(client):
    emit_without_channel()
    api_row = client.get("/api/notify").json()[0]
    assert set(api_row) == NOTIFY_KEYS, set(api_row) ^ NOTIFY_KEYS
    for key in ("sent_at", "status", "channel", "title", "reason"):
        assert key in api_row


def test_resend_response_carries_status_and_sent_at(client, wire):
    """重投回包里状态 / 时间在 data 下（页面要摊平读，不然 status 永远 undefined、时间刷不新）。"""
    st.update({"webhook_url": HOOK})
    wire({("POST", "/aic"): [(500, "boom")]})
    assert notifier.channel("webhook").deliver(MSG, event="test")["status"] == "failed"
    row_id = db.scalar("SELECT id FROM notifications ORDER BY id DESC LIMIT 1")

    wire({("POST", "/aic"): [(200, {"ok": True})]})
    resp = client.post("/api/notify/resend", json={"id": row_id}).json()
    assert resp["ok"] is True, resp
    data = resp["data"]
    assert data["status"] == "sent" and data["delivered"] is True, data
    assert data["sent_at"] and ISO_RE.match(data["sent_at"]), data
    # 重投后那一行的时间就是刚才那一刻，不是旧值
    assert data["sent_at"] == db.iso(db.one("SELECT sent_at FROM notifications WHERE id = ?", (row_id,))["sent_at"])


# ================================================================ ② / ③ 前端渲染
# 加载顺序与 index.html 一致：页面里的 EVENT_NAME（事件名表）住在 pages/settings.js，notify-history 依赖它，
# 少了它就是「未知事件」——真面板里是先加载 settings.js 的，这里照抄真实顺序
PAGE_LOAD = "i18n-en.js,i18n.js,icons.js,ui.js,labels.js,pages/settings.js,pages/notify-history.js"

_LOADER = r'''const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
const ctx = {
  console, URL, URLSearchParams, Date, JSON, Math, Number, String, Object, Array, Promise, Error, RegExp,
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {}, href: 'http://127.0.0.1/', search: '', hash: '' },
  history: { replaceState() {} },
  Icon: () => '',
  document: {
    activeElement: null,
    querySelector: () => null, querySelectorAll: () => [],
    addEventListener() {}, removeEventListener() {},
    getElementById: () => null,
    createElement: () => ({ style: {}, setAttribute() {}, appendChild() {}, remove() {} }),
    body: { appendChild() {} },
  },
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || 'ui.js').split(',')) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
ctx.fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));
const body = '(async () => {' + fs.readFileSync(process.env.FE_BODY, 'utf8') + '\n})()';
const out = vm.runInContext(body, ctx, { filename: 'body.js' });
Promise.resolve(out).then(v => process.stdout.write(JSON.stringify(v)),
  e => { console.error(e && e.stack || e); process.exit(1); });'''


def run_node(tmp_path, body, fixture=None):
    fx = tmp_path / "fixture.json"
    fx.write_text(json.dumps(fixture or {}, ensure_ascii=False), encoding="utf-8")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx), "FE_BODY": str(bodyf),
           "FE_LOAD": PAGE_LOAD}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8",
                         timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@needs_node
def test_page_renders_relative_time_from_the_api_payload(client, tmp_path):
    """真接口的 payload 直接喂给页面函数：时间列走 fmtRel，不再是「未知」。"""
    row = emit_without_channel()
    api_row = client.get("/api/notify").json()[0]
    three_days = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%S.%f")
    out = run_node(tmp_path, r"""
      const rows = fixture.rows;
      return {
        live: nbTimeHtml(rows.live),
        liveRow: nbRowHtml(rows.live, []),
        threeDays: nbTimeHtml({ sent_at: rows.threeDays }),
        sentAt: rows.live.sent_at,
      };
    """, {"rows": {"live": api_row, "threeDays": three_days}})
    assert out["sentAt"] == row["sent_at"]
    live = out["live"]
    assert "未知" not in live, live
    assert "刚刚" in live, live                     # 刚写入的记录就是「刚刚」
    assert out["liveRow"].count("未知") == 0, out["liveRow"]
    assert out["threeDays"] == '<span title="' + out["threeDays"].split('title="')[1]
    assert "3 天前" in out["threeDays"], out["threeDays"]   # 走的是 fmtRel 的判定表


@needs_node
def test_legacy_row_shows_unknown_with_note(client, tmp_path):
    """旧记录：显示「未知」+「已跳过，无发送时间」，且不伪造任何时间。"""
    legacy_row()
    api_row = client.get("/api/notify").json()[0]
    assert api_row["sent_at"] is None                          # 接口不回填、不拿现在的时间顶上
    assert api_row["status"] == "skipped" and api_row["reason"]

    out = run_node(tmp_path, r"""
      const row = fixture.row;
      return { cell: nbTimeHtml(row), full: nbRowHtml(row, []), detail: nbDetailHtml(row) };
    """, {"row": api_row})
    cell = out["cell"]
    assert "未知" in cell, cell
    # skipped 行从来没有发出去过，「没有发送时间」才是准确表述（旧文案「旧记录未保存时间」会让人以为发成功了）
    assert "已跳过，无发送时间" in cell, cell
    assert "旧记录未保存时间" not in cell, cell
    assert not re.search(r"\d{4}-\d{2}-\d{2}", cell), cell    # 没有编出日期
    for word in ("刚刚", "今天", "昨天", "天前"):
        assert word not in cell, (word, cell)
    assert "未配置渠道" in out["full"] and "未送达（已跳过）" in out["full"]


@needs_node
def test_resend_reads_status_from_the_nested_data(client, tmp_path):
    """重投回包是 { ok, message, data }：状态 / 时间在 data 里，页面必须摊平再读。"""
    legacy_row()
    api_row = client.get("/api/notify").json()[0]
    out = run_node(tmp_path, r"""
      const rows = [Object.assign({}, fixture.row)];
      _nbRows = rows;
      const busy = nbApplyResend(fixture.row.id, { ok: false, message: '上一次重投还在进行中，请稍候再试',
        data: { ok: false, status: 'sending', delivered: false, already: false, message: '上一次重投还在进行中，请稍候再试' } });
      _nbRows = [Object.assign({}, fixture.row)];
      const okRes = nbApplyResend(fixture.row.id, { ok: true, message: '已重发',
        data: { ok: true, status: 'sent', delivered: true, already: false, sent_at: fixture.stamp, message: '企业微信已发送' } });
      const after = nbTableHtml(_nbRows, []);
      return { busyTone: busy.tone, busyText: busy.text, okTone: okRes.tone,
               after, cell: nbTimeHtml(_nbRows[0]) };
    """, {"row": api_row, "stamp": datetime.now().strftime("%Y-%m-%dT%H:%M:%S.%f")})
    # 正在重投：以前 status 读不到（在 data 下），会退化成「重投失败」
    assert out["busyTone"] == "orange", out
    assert "进行中" in out["busyText"], out
    assert out["okTone"] == "ok", out
    # 重投成功后：状态就地变已送达，时间列也刷新成真的发送时刻（不再是旧记录的未知）
    assert "已送达" in out["after"], out["after"]
    assert "未知" not in out["cell"], out["cell"]
