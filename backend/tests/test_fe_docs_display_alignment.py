"""前后端口径契约（2026-12-25 fe-docs 批次）：三处展示口径必须等于后端真实返回。

1. 小浣熊打卡天数：平台累计（platform_checkin）显示「累计打卡 N 天」，不回退成「连续 N 天」；
2. CodeArts 余额：签到记录 detail 的 total / used / points / expiring 展示为 总额 / 已用 / 剩余 / 当日到期额度；
3. 签到来源：小浣熊同步记录 channel=cdp + detail.source=platform_client 时，通道与来源都要标出来。

后端断言走真实服务代码 + 独立临时库；前端断言用 node + vm 加载真实页面 JS 调函数（没装 node 就跳过，同 test_i18n.py）。
"""
import json
import os
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-fecontract")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import config, db, security
from app.adapters import codearts
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.services import checkin_board, checkin_service as cs, xhx_tasks
from helpers import Fake

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")

_LOADER = r"""
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
const fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));
const ctx = {
  console,
  setTimeout: () => 0, clearTimeout: () => 0, setInterval: () => 0, clearInterval: () => 0,
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {} },
};
if (!process.env.FE_NODOC) {
  ctx.document = {
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {},
    createElement: () => ({ style: {}, setAttribute() {}, appendChild() {}, querySelector: () => ({ addEventListener() {} }) }),
  };
}
ctx.window = ctx;
ctx.globalThis = ctx;
ctx.Icon = () => '';
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || 'ui.js').split(',')) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
ctx.fixture = fixture;
const result = vm.runInContext(fs.readFileSync(process.env.FE_BODY, 'utf8'), ctx, { filename: 'body.js' });
process.stdout.write(JSON.stringify(result));
"""


@pytest.fixture(autouse=True)
def clean_db():
    init_db()
    reset_data()
    yield
    reset_data()


def run_node(tmp_path, load, body, fixture=None, *, no_doc=False):
    if NODE is None:
        pytest.skip("没装 node：前端函数是 JS，跑不了")
    fx = tmp_path / "fixture.json"
    fx.write_text(json.dumps(fixture or {}, ensure_ascii=False), encoding="utf-8")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx),
           "FE_BODY": str(bodyf), "FE_LOAD": load, "FE_NODOC": "1" if no_doc else ""}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def add_xhx(alias):
    return db.insert("accounts", {
        "platform": "xiaohuanxiong", "alias": alias, "status": "active",
        "credential_ref": security.encrypt(json.dumps({"cookie": "raccoon_token=x"})),
        "created_at": db.now()})


def insert_xhx_record(account_id, run_date, task_key, status, points=0, detail=None):
    db.insert("xhx_task_records", {
        "account_id": account_id, "run_date": run_date, "task_key": task_key,
        "task_name": xhx_tasks.TASK_BY_KEY.get(task_key, {}).get("name", task_key),
        "status": status, "points": int(points or 0), "message": "", "attempts": 1,
        "detail_json": json.dumps(detail or {}, ensure_ascii=False),
        "started_at": db.now(), "finished_at": db.now(), "updated_at": db.now()})


def test_xhx_streak_days_match_platform_total_in_panel(tmp_path):
    """后端 overview 的平台累计口径要原样落到面板：platform_checkin 是「累计打卡」，不能叫「连续」。"""
    today = config.today()
    plat_id = add_xhx("平台累计号")
    insert_xhx_record(plat_id, (today - timedelta(days=1)).isoformat(), "daily_points", "done", 300)
    insert_xhx_record(plat_id, today.isoformat(), "daily_points", "done", 300)
    insert_xhx_record(plat_id, today.isoformat(), "community_checkin", "done",
                      detail={"today_checked_in": True, "total_checkin_days": 7})
    local_id = add_xhx("本机回退号")
    insert_xhx_record(local_id, today.isoformat(), "daily_points", "done", 300)

    cards = {c["id"]: c for c in xhx_tasks.overview(days=7)["accounts"]}
    plat, local = cards[plat_id], cards[local_id]
    assert (plat["streak_days"], plat["streak_source"], plat["daily_points_streak"]) == (7, "platform_checkin", 2)
    assert (local["streak_days"], local["streak_source"]) == (1, "local_daily_points")

    out = run_node(tmp_path, "ui.js,pages/xhx-tasks.js,pages/accounts.js,pages/checkins.js", """
      (() => {
        const p = fixture.plat, l = fixture.local;
        return {
          xhx_plat: xhxStreakLabel(p),
          xhx_local: xhxStreakLabel(l),
          acct_plat: streakText({streak_days: p.streak_days, streak_source: p.streak_source}),
          acct_local: streakText({streak_days: l.streak_days, streak_source: 'local'}),
          acct_reported: streakText({streak_days: 5, streak_source: 'reported'}),
          ck_plat: ckFacts({has_record: true, streak_days: 7, streak_source: 'platform_checkin',
                            gained_points: 300, points_before: 1000, points_after: 1300, delta: 300,
                            attempts: 1, channel: 'cdp', finished_at: '2026-12-25T08:00:00', detail: {}}),
          ck_local: ckFacts({has_record: true, streak_days: 2, streak_source: 'local',
                             gained_points: 0, points_before: 0, points_after: 0, delta: 0,
                             attempts: 1, finished_at: '2026-12-25T08:00:00', detail: {}}),
        };
      })()
    """, {"plat": plat, "local": local})

    assert out["xhx_plat"] == "累计打卡 7 天"
    assert "连续" not in out["xhx_plat"]
    assert out["xhx_local"] == "本机连续打卡 1 天"
    assert "累计打卡 <b>7</b>" in out["acct_plat"] and "连续 <b>" not in out["acct_plat"]
    assert "本期 <b>1</b>" in out["acct_local"] and "连续 <b>" not in out["acct_local"]
    assert "连续 <b>5</b>" in out["acct_reported"]
    assert "累计打卡" in out["ck_plat"] and "平台累计" in out["ck_plat"] and "连签天数" not in out["ck_plat"]
    assert "本期累计" in out["ck_local"] and "本机统计" in out["ck_local"]


def test_codearts_balance_detail_shows_used_remain_expiring(tmp_path):
    """CodeArts 余额 detail（无 points_detail）要展示 剩余 / 总额 / 已用 / 当日到期额度 / 到期日。"""
    stats_body = {"end_date": "2026-12-26", "metrics": [{
        "name": "usageTotalPackageCredit", "value": 85,
        "package_credit_amount": 350.0, "package_credit_used": 300.0,
        "package_credit_remain": 50.0, "package_credit_expiring_amount": 50.0,
    }]}
    stats = codearts.parse_stats(stats_body)
    assert (stats["remain"], stats["total"], stats["used"], stats["expiring"], stats["end_date"]) == (
        50.0, 350.0, 300.0, 50.0, "2026-12-26")

    fake = Fake({("GET", "/snap-manager/v1/statistics/plugin"): [(200, stats_body)]})
    adapter = get_adapter("codearts", credential=json.dumps(
        {"ak": "AK_TEST123", "sk": "SK_TEST456", "uid": "u-1"}), transport=fake)
    res = adapter.balance()
    assert res.result == "ok"
    detail = res.detail
    assert (detail["points"], detail["total"], detail["used"], detail["expiring"], detail["expire_at"]) == (
        50, 350, 300, 50, "2026-12-26")

    out = run_node(tmp_path, "ui.js,pages/accounts.js", """
      (() => ({ html: checkinBalanceSummary(fixture.detail), empty: checkinBalanceSummary({message: 'x'}) }))()
    """, {"detail": detail})
    html = out["html"]
    assert "剩余 <b>50</b>" in html
    assert "总额 <b>350</b>" in html
    assert "已用 <b>300</b>" in html
    assert "当日到期额度 <b>50</b>" in html
    assert "到期 <b>2026-12-26</b>" in html
    assert out["empty"] == ""


def test_checkin_source_and_streak_contract_from_synced_record(tmp_path):
    """小浣熊同步记录 channel=cdp + detail.source=platform_client：看板与面板要标出通道、来源与平台累计。"""
    aid = add_xhx("来源号")
    day = config.today().isoformat()
    acct = db.one("SELECT * FROM accounts WHERE id = ?", (aid,))
    cs.sync_claim_record(
        acct, day, result="ok", gained=300, points_before=1000, points_after=1300,
        streak_days=7, detail={"source": "platform_client", "source_label": "平台客户端领取",
                               "streak_source": "platform_checkin", "total_checkin_days": 7},
        message="经平台客户端领取成功", code="", channel="cdp",
        started_at=f"{day}T08:30:00", finished_at=f"{day}T08:31:00")

    board = checkin_board.board(day)
    item = next(x for x in board["items"] if x["account_id"] == aid)
    assert item["channel"] == "cdp"
    assert item["detail"]["source"] == "platform_client"
    assert item["detail"]["source_label"] == "平台客户端领取"
    assert (item["streak_days"], item["streak_source"]) == (7, "platform_checkin")

    out = run_node(tmp_path, "ui.js,pages/accounts.js,pages/checkins.js", """
      (() => {
        const x = fixture.item;
        return {
          acct_chip: channelChip(x.channel, x.detail),
          ck_chip: ckChannelChip(x),
          ck_facts: ckFacts(x),
          http_src: signinSourceChip({source: 'http_grant', source_label: ''}),
          none_src: signinSourceChip({}),
        };
      })()
    """, {"item": item})
    for html in (out["acct_chip"], out["ck_chip"]):
        assert "客户端接管" in html and "平台客户端领取" in html
        assert 'data-signin-source="platform_client"' in html
    assert "HTTP 每日积分发放" in out["http_src"]
    assert out["none_src"] == ""
    assert "累计打卡" in out["ck_facts"] and "平台客户端领取" in out["ck_facts"]


def test_i18n_covers_new_alignment_copy(tmp_path):
    out = run_node(tmp_path, "i18n-en.js,i18n.js", """
      (() => {
        const { t } = window.AIC_I18N_CORE;
        return {
          streak: t('累计打卡 7 天'),
          local: t('本机连续打卡 2 天'),
          expiring: t('当日到期额度'),
          breakdown: t('余额口径'),
          platform_total: t('平台累计'),
          source_client: t('平台客户端领取'),
          source_client_readback: t('平台客户端回读已到账'),
          source_http: t('HTTP 每日积分发放'),
          source_failed: t('HTTP 领取失败'),
        };
      })()
    """, {}, no_doc=True)
    assert out == {
        "streak": "7 total check-ins",
        "local": "2-day local streak",
        "expiring": "Expiring today",
        "breakdown": "Balance breakdown",
        "platform_total": "Platform total",
        "source_client": "Claimed via platform client",
        "source_client_readback": "Already credited (read back from platform client)",
        "source_http": "HTTP daily points grant",
        "source_failed": "HTTP claim failed",
    }
